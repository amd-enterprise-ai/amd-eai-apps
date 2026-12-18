// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

package common

import (
	"context"
	"errors"
	"testing"
	"time"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	corev1 "k8s.io/api/core/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/labels"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/runtime/schema"
	dynamicfake "k8s.io/client-go/dynamic/fake"
	"k8s.io/client-go/kubernetes/fake"
	k8stesting "k8s.io/client-go/testing"
	"sigs.k8s.io/controller-runtime/pkg/log/zap"
)

func TestListManagedNamespaceNames_TerminatingOnlySkipsLiveProjects(t *testing.T) {
	now := metav1.NewTime(time.Now().UTC())
	project := func(name string, deleting bool) *corev1.Namespace {
		ns := &corev1.Namespace{ObjectMeta: metav1.ObjectMeta{Name: name, Labels: map[string]string{ProjectIDLabel: name}}}
		if deleting {
			ns.DeletionTimestamp = &now
			ns.Finalizers = []string{"kubernetes"}
		}
		return ns
	}
	plain := &corev1.Namespace{ObjectMeta: metav1.ObjectMeta{Name: "kube-system"}}
	clientset := fake.NewSimpleClientset(project("live", false), project("going-away", true), plain)
	// The fake ignores a label selector, so the test applies the one the call asked for.
	// kube-system is in the client and stays out of the result only because of that selector.
	clientset.PrependReactor("list", "namespaces", func(action k8stesting.Action) (bool, runtime.Object, error) {
		return namespacesMatching(clientset, action)
	})

	all, err := ListManagedNamespaceNames(context.Background(), clientset)
	require.NoError(t, err)
	assert.ElementsMatch(t, []string{"live", "going-away"}, all)

	terminating, err := ListManagedNamespaceNames(WithTerminatingOnly(context.Background()), clientset)
	require.NoError(t, err)
	assert.Equal(t, []string{"going-away"}, terminating)
}

func TestStripFinalizer_OnlyDeletingLeavesLiveObjects(t *testing.T) {
	gvr := schema.GroupVersionResource{Group: "apps", Version: "v1", Resource: "deployments"}
	finalizer := "airm.silogen.ai/workload-finalizer"
	now := metav1.NewTime(time.Now().UTC())

	live := &unstructured.Unstructured{Object: map[string]interface{}{
		"apiVersion": "apps/v1",
		"kind":       "Deployment",
		"metadata": map[string]interface{}{
			"name": "still-running", "namespace": "proj",
			"finalizers": []interface{}{finalizer},
		},
	}}
	deleting := &unstructured.Unstructured{Object: map[string]interface{}{
		"apiVersion": "apps/v1",
		"kind":       "Deployment",
		"metadata": map[string]interface{}{
			"name": "going-away", "namespace": "proj",
			"finalizers":        []interface{}{finalizer},
			"deletionTimestamp": now.Format(time.RFC3339),
		},
	}}
	client := dynamicfake.NewSimpleDynamicClientWithCustomListKinds(runtime.NewScheme(),
		map[schema.GroupVersionResource]string{gvr: "DeploymentList"},
		live, deleting,
	)

	err := StripFinalizer(context.Background(), client, zap.New(), false, gvr, "proj", finalizer, true)
	require.ErrorIs(t, err, ErrFinalizersPending)

	kept, err := client.Resource(gvr).Namespace("proj").Get(context.Background(), "still-running", metav1.GetOptions{})
	require.NoError(t, err)
	assert.Equal(t, []string{finalizer}, kept.GetFinalizers())

	gone, err := client.Resource(gvr).Namespace("proj").Get(context.Background(), "going-away", metav1.GetOptions{})
	require.NoError(t, err)
	assert.Empty(t, gone.GetFinalizers())
}

func TestStripFinalizer_ForbiddenListIsAFailureEvenForATerminatingOnlyDrain(t *testing.T) {
	gvr := schema.GroupVersionResource{Group: "apps", Version: "v1", Resource: "deployments"}
	client := dynamicfake.NewSimpleDynamicClientWithCustomListKinds(runtime.NewScheme(),
		map[schema.GroupVersionResource]string{gvr: "DeploymentList"},
	)
	client.PrependReactor("list", "deployments", func(k8stesting.Action) (bool, runtime.Object, error) {
		return true, nil, apierrors.NewForbidden(gvr.GroupResource(), "", errors.New("no grant"))
	})
	finalizer := "airm.silogen.ai/workload-finalizer"

	for _, onlyDeleting := range []bool{false, true} {
		err := StripFinalizer(context.Background(), client, zap.New(), false, gvr, "proj", finalizer, onlyDeleting)
		require.Error(t, err, "a refusal cannot show that an earlier drain finished (onlyDeleting=%v)", onlyDeleting)
		assert.True(t, apierrors.IsForbidden(errors.Unwrap(err)))
		assert.NotErrorIs(t, err, ErrFinalizersPending, "a refusal is a failure, not a wait")
	}
}

func TestStripFinalizer_OnlyDeletingWaitsForLiveObjectsWithoutFinalizer(t *testing.T) {
	gvr := schema.GroupVersionResource{Group: "apps", Version: "v1", Resource: "deployments"}
	notYetReconciled := &unstructured.Unstructured{Object: map[string]interface{}{
		"apiVersion": "apps/v1",
		"kind":       "Deployment",
		"metadata":   map[string]interface{}{"name": "new", "namespace": "proj"},
	}}
	client := dynamicfake.NewSimpleDynamicClientWithCustomListKinds(runtime.NewScheme(),
		map[schema.GroupVersionResource]string{gvr: "DeploymentList"},
		notYetReconciled,
	)

	err := StripFinalizer(context.Background(), client, zap.New(), false, gvr, "proj", "airm.silogen.ai/workload-finalizer", true)
	require.ErrorIs(t, err, ErrFinalizersPending)

	err = StripFinalizer(context.Background(), client, zap.New(), false, gvr, "proj", "airm.silogen.ai/workload-finalizer", false)
	require.NoError(t, err)
}

// namespacesMatching applies the label selector the list asked for. The fake client does not.
func namespacesMatching(clientset *fake.Clientset, action k8stesting.Action) (bool, runtime.Object, error) {
	gvr := schema.GroupVersionResource{Version: "v1", Resource: "namespaces"}
	gvk := schema.GroupVersionKind{Version: "v1", Kind: "Namespace"}
	obj, err := clientset.Tracker().List(gvr, gvk, "")
	if err != nil {
		return true, nil, err
	}
	list := obj.(*corev1.NamespaceList)
	selector := action.(k8stesting.ListAction).GetListRestrictions().Labels
	if selector == nil || selector.Empty() {
		return true, list, nil
	}
	filtered := &corev1.NamespaceList{}
	for i := range list.Items {
		if selector.Matches(labels.Set(list.Items[i].Labels)) {
			filtered.Items = append(filtered.Items, list.Items[i])
		}
	}
	return true, filtered, nil
}
