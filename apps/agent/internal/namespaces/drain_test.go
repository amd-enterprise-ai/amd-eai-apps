// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

package namespaces

import (
	"context"
	"testing"
	"time"

	"github.com/go-logr/logr"
	agent "github.com/silogen/agent/internal/common"
	"github.com/silogen/agent/internal/secrets/k8ssecret"
	storageconfigmap "github.com/silogen/agent/internal/storages/configmap"
	workloadcommon "github.com/silogen/agent/internal/workloads/common"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/runtime/schema"
	discoveryfake "k8s.io/client-go/discovery/fake"
	dynamicfake "k8s.io/client-go/dynamic/fake"
	clientsetfake "k8s.io/client-go/kubernetes/fake"
	k8stesting "k8s.io/client-go/testing"
)

var (
	deploymentGVR = schema.GroupVersionResource{Group: "apps", Version: "v1", Resource: "deployments"}
	secretGVR     = schema.GroupVersionResource{Version: "v1", Resource: "secrets"}
	configMapGVR  = schema.GroupVersionResource{Version: "v1", Resource: "configmaps"}
)

func drainObject(apiVersion, kind, name, finalizer string, deleting bool) *unstructured.Unstructured {
	metadata := map[string]interface{}{
		"name": name, "namespace": "proj",
		"finalizers": []interface{}{finalizer},
	}
	if deleting {
		metadata["deletionTimestamp"] = metav1.NewTime(time.Now().UTC()).Format(time.RFC3339)
	}
	return &unstructured.Unstructured{Object: map[string]interface{}{
		"apiVersion": apiVersion, "kind": kind, "metadata": metadata,
	}}
}

func drainerFor(objects ...runtime.Object) (*NamespaceDrainer, *dynamicfake.FakeDynamicClient) {
	clientset := clientsetfake.NewSimpleClientset()
	// Discovery has to list something, or the REST mapper reports a discovery failure rather
	// than a kind that is not installed.
	clientset.Discovery().(*discoveryfake.FakeDiscovery).Resources = []*metav1.APIResourceList{
		{GroupVersion: "apps/v1", APIResources: []metav1.APIResource{{Name: "deployments", Kind: "Deployment", Namespaced: true}}},
		{GroupVersion: "v1", APIResources: []metav1.APIResource{
			{Name: "secrets", Kind: "Secret", Namespaced: true},
			{Name: "configmaps", Kind: "ConfigMap", Namespaced: true},
		}},
	}
	dynamicClient := dynamicfake.NewSimpleDynamicClientWithCustomListKinds(runtime.NewScheme(),
		map[schema.GroupVersionResource]string{
			deploymentGVR: "DeploymentList", secretGVR: "SecretList", configMapGVR: "ConfigMapList",
		}, objects...)
	return NewNamespaceDrainer(clientset, dynamicClient, logr.Discard()), dynamicClient
}

func finalizersOf(t *testing.T, c *dynamicfake.FakeDynamicClient, gvr schema.GroupVersionResource, name string) []string {
	t.Helper()
	got, err := c.Resource(gvr).Namespace("proj").Get(context.Background(), name, metav1.GetOptions{})
	require.NoError(t, err)
	return got.GetFinalizers()
}

func TestNamespaceDrainer_Drain_StripsEveryKindThatIsDeletingAndWaitsForTheRest(t *testing.T) {
	drainer, c := drainerFor(
		drainObject("apps/v1", "Deployment", "dep-deleting", workloadcommon.WorkloadFinalizer, true),
		drainObject("apps/v1", "Deployment", "dep-live", workloadcommon.WorkloadFinalizer, false),
		drainObject("v1", "Secret", "secret-deleting", k8ssecret.Finalizer, true),
		drainObject("v1", "Secret", "secret-live", k8ssecret.Finalizer, false),
		drainObject("v1", "ConfigMap", "storage-deleting", storageconfigmap.ConfigMapFinalizer, true),
		drainObject("v1", "ConfigMap", "storage-live", storageconfigmap.ConfigMapFinalizer, false),
	)

	err := drainer.Drain(context.Background(), "proj")

	require.ErrorIs(t, err, agent.ErrFinalizersPending)
	assert.True(t, onlyFinalizersPending(err), "nothing failed; the live objects are only not deleting yet")
	assert.Empty(t, finalizersOf(t, c, deploymentGVR, "dep-deleting"))
	assert.Empty(t, finalizersOf(t, c, secretGVR, "secret-deleting"))
	assert.Empty(t, finalizersOf(t, c, configMapGVR, "storage-deleting"))
	// The reconciler puts a finalizer back on an object that is not deleting, so it must be left alone.
	assert.Equal(t, []string{workloadcommon.WorkloadFinalizer}, finalizersOf(t, c, deploymentGVR, "dep-live"))
	assert.Equal(t, []string{k8ssecret.Finalizer}, finalizersOf(t, c, secretGVR, "secret-live"))
	assert.Equal(t, []string{storageconfigmap.ConfigMapFinalizer}, finalizersOf(t, c, configMapGVR, "storage-live"))
}

func TestNamespaceDrainer_Drain_NothingLeftIsSuccess(t *testing.T) {
	drainer, c := drainerFor(
		drainObject("apps/v1", "Deployment", "dep-deleting", workloadcommon.WorkloadFinalizer, true),
	)

	require.NoError(t, drainer.Drain(context.Background(), "proj"))
	assert.Empty(t, finalizersOf(t, c, deploymentGVR, "dep-deleting"))
}

func TestNamespaceDrainer_Drain_OneKindFailingDoesNotHideTheOthers(t *testing.T) {
	drainer, c := drainerFor(
		drainObject("apps/v1", "Deployment", "dep-deleting", workloadcommon.WorkloadFinalizer, true),
		drainObject("v1", "Secret", "secret-live", k8ssecret.Finalizer, false),
	)
	c.PrependReactor("list", "configmaps", func(k8stesting.Action) (bool, runtime.Object, error) {
		return true, nil, apierrors.NewForbidden(configMapGVR.GroupResource(), "", assert.AnError)
	})

	err := drainer.Drain(context.Background(), "proj")

	require.Error(t, err)
	assert.ErrorIs(t, err, agent.ErrFinalizersPending, "the secret that is not deleting yet is still reported")
	assert.True(t, apierrors.IsForbidden(err), "the refusal was dropped")
	assert.False(t, onlyFinalizersPending(err), "a refusal mixed with a wait must be an error, not a quiet retry")
	assert.Empty(t, finalizersOf(t, c, deploymentGVR, "dep-deleting"), "one kind failing must not stop the others")
}
