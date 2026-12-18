// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

package main

import (
	"context"
	"errors"
	"testing"
	"time"

	"github.com/go-logr/logr"
	agentcommon "github.com/silogen/agent/internal/common"
	"github.com/silogen/agent/internal/kubernetes"
	secretscommon "github.com/silogen/agent/internal/secrets/common"
	storages "github.com/silogen/agent/internal/storages/configmap"
	wlcommon "github.com/silogen/agent/internal/workloads/common"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	corev1 "k8s.io/api/core/v1"
	rbacv1 "k8s.io/api/rbac/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"k8s.io/apimachinery/pkg/types"
	discoveryfake "k8s.io/client-go/discovery/fake"
	"k8s.io/client-go/dynamic"
	dynamicfake "k8s.io/client-go/dynamic/fake"
	k8s "k8s.io/client-go/kubernetes"
	clientsetfake "k8s.io/client-go/kubernetes/fake"
	k8stesting "k8s.io/client-go/testing"
)

func TestDrainTerminatingProjects_ListDenied_IsNotSuccess(t *testing.T) {
	clientset := clientsetfake.NewSimpleClientset()
	clientset.PrependReactor("list", "namespaces", func(k8stesting.Action) (bool, runtime.Object, error) {
		return true, nil, errors.New("forbidden")
	})
	k8sClient := &kubernetes.Client{
		Clientset:     clientset,
		DynamicClient: dynamicfake.NewSimpleDynamicClient(runtime.NewScheme()),
	}

	err := drainTerminatingProjects(context.Background(), k8sClient, logr.Discard(), false)

	require.ErrorContains(t, err, "forbidden")
}

var configMapGVR = schema.GroupVersionResource{Version: "v1", Resource: "configmaps"}

func terminatingProjectWithConfigMap(deleting bool) *kubernetes.Client {
	now := metav1.NewTime(time.Now().UTC())
	namespace := &corev1.Namespace{ObjectMeta: metav1.ObjectMeta{
		Name:              "proj",
		Labels:            map[string]string{agentcommon.ProjectIDLabel: "proj"},
		DeletionTimestamp: &now,
		Finalizers:        []string{"kubernetes"},
	}}
	metadata := map[string]interface{}{
		"name": "storage", "namespace": "proj",
		"finalizers": []interface{}{storages.ConfigMapFinalizer},
	}
	if deleting {
		metadata["deletionTimestamp"] = now.Format(time.RFC3339)
	}
	configMap := &unstructured.Unstructured{Object: map[string]interface{}{
		"apiVersion": "v1", "kind": "ConfigMap", "metadata": metadata,
	}}
	clientset := clientsetfake.NewSimpleClientset(namespace)
	// Discovery has to list something, or the REST mapper reports a discovery failure rather
	// than a kind that is not installed.
	clientset.Discovery().(*discoveryfake.FakeDiscovery).Resources = []*metav1.APIResourceList{
		{GroupVersion: "v1", APIResources: []metav1.APIResource{{Name: "configmaps", Kind: "ConfigMap", Namespaced: true}}},
	}
	return &kubernetes.Client{
		Clientset: clientset,
		DynamicClient: dynamicfake.NewSimpleDynamicClientWithCustomListKinds(runtime.NewScheme(),
			map[schema.GroupVersionResource]string{configMapGVR: "ConfigMapList"}, configMap),
	}
}

func TestDrainUntilDeleting_LeavesObjectsThatAreNotDeletingYet(t *testing.T) {
	k8sClient := terminatingProjectWithConfigMap(false)

	err := drainUntilDeleting(context.Background(), k8sClient, logr.Discard(), false, time.Millisecond, 20*time.Millisecond)

	require.ErrorIs(t, err, agentcommon.ErrFinalizersPending)
	kept, getErr := k8sClient.DynamicClient.Resource(configMapGVR).Namespace("proj").Get(
		context.Background(), "storage", metav1.GetOptions{})
	require.NoError(t, getErr)
	assert.Equal(t, []string{storages.ConfigMapFinalizer}, kept.GetFinalizers(),
		"the live agent would put the finalizer back, so it must not be stripped yet")
}

func TestDrainUntilDeleting_StripsObjectsThatAreDeleting(t *testing.T) {
	k8sClient := terminatingProjectWithConfigMap(true)

	err := drainUntilDeleting(context.Background(), k8sClient, logr.Discard(), false, time.Millisecond, 20*time.Millisecond)

	require.NoError(t, err)
	gone, getErr := k8sClient.DynamicClient.Resource(configMapGVR).Namespace("proj").Get(
		context.Background(), "storage", metav1.GetOptions{})
	require.NoError(t, getErr)
	assert.Empty(t, gone.GetFinalizers())
}

func TestDrainUntilDeleting_RetriesOnceTheObjectStartsDeleting(t *testing.T) {
	k8sClient := terminatingProjectWithConfigMap(false)
	// Workloads and storages each list ConfigMaps once per attempt. The first attempt sees an
	// object that is not deleting; every later list reports it deleting, which is when the
	// namespace controller has marked it.
	lists := 0
	k8sClient.DynamicClient.(*dynamicfake.FakeDynamicClient).PrependReactor("list", "configmaps",
		func(k8stesting.Action) (bool, runtime.Object, error) {
			lists++
			if lists <= 2 {
				return false, nil, nil
			}
			now := metav1.NewTime(time.Now().UTC())
			item := &unstructured.Unstructured{Object: map[string]interface{}{
				"apiVersion": "v1", "kind": "ConfigMap",
				"metadata": map[string]interface{}{
					"name": "storage", "namespace": "proj",
					"finalizers":        []interface{}{storages.ConfigMapFinalizer},
					"deletionTimestamp": now.Format(time.RFC3339),
				},
			}}
			listed := &unstructured.UnstructuredList{}
			listed.SetAPIVersion("v1")
			listed.SetKind("ConfigMapList")
			listed.Items = []unstructured.Unstructured{*item}
			return true, listed, nil
		})

	err := drainUntilDeleting(context.Background(), k8sClient, logr.Discard(), false, time.Millisecond, time.Second)

	require.NoError(t, err)
	assert.Greater(t, lists, 2, "the drain returned before the object started deleting")
	kept, getErr := k8sClient.DynamicClient.Resource(configMapGVR).Namespace("proj").Get(
		context.Background(), "storage", metav1.GetOptions{})
	require.NoError(t, getErr)
	assert.Empty(t, kept.GetFinalizers())
}

func TestDrainUntilDeleting_StopsAtTheDeadline(t *testing.T) {
	k8sClient := terminatingProjectWithConfigMap(false)
	start := time.Now()

	err := drainUntilDeleting(context.Background(), k8sClient, logr.Discard(), false, time.Hour, 0)

	require.ErrorIs(t, err, agentcommon.ErrFinalizersPending)
	assert.Less(t, time.Since(start), time.Second, "the drain waited past its deadline")
}

func TestDrainUntilDeleting_StopsWhenTheContextIsCancelled(t *testing.T) {
	k8sClient := terminatingProjectWithConfigMap(false)
	ctx, cancel := context.WithCancel(context.Background())
	k8sClient.DynamicClient.(*dynamicfake.FakeDynamicClient).PrependReactor("list", "configmaps",
		func(k8stesting.Action) (bool, runtime.Object, error) {
			cancel()
			return false, nil, nil
		})
	start := time.Now()

	// The timeout outlasts the interval, so a drain that is still pending reaches the wait.
	// A canceled context there returns at once; the deadline path is the other test.
	err := drainUntilDeleting(ctx, k8sClient, logr.Discard(), false, 2*time.Second, time.Minute)

	require.ErrorIs(t, err, agentcommon.ErrFinalizersPending)
	assert.Less(t, time.Since(start), time.Second, "the drain kept waiting after it was canceled")
}

func TestRemoveDrainHook_BindingGoesAndTheAccountAndRoleAreOwnedByIt(t *testing.T) {
	const name = "airm-agent-upgrade-drain"
	clientset := clientsetfake.NewSimpleClientset(
		&corev1.ServiceAccount{ObjectMeta: metav1.ObjectMeta{Name: name, Namespace: "airm"}},
		&rbacv1.ClusterRole{ObjectMeta: metav1.ObjectMeta{Name: name}},
		&rbacv1.ClusterRoleBinding{ObjectMeta: metav1.ObjectMeta{Name: name, UID: types.UID("binding-uid")}},
	)

	require.NoError(t, removeDrainHook(context.Background(), clientset, "airm", name))

	_, err := clientset.RbacV1().ClusterRoleBindings().Get(context.Background(), name, metav1.GetOptions{})
	require.True(t, apierrors.IsNotFound(err))

	sa, err := clientset.CoreV1().ServiceAccounts("airm").Get(context.Background(), name, metav1.GetOptions{})
	require.NoError(t, err)
	require.Len(t, sa.OwnerReferences, 1)
	assert.Equal(t, types.UID("binding-uid"), sa.OwnerReferences[0].UID)
	assert.Equal(t, "ClusterRoleBinding", sa.OwnerReferences[0].Kind)

	role, err := clientset.RbacV1().ClusterRoles().Get(context.Background(), name, metav1.GetOptions{})
	require.NoError(t, err)
	require.Len(t, role.OwnerReferences, 1)
	assert.Equal(t, types.UID("binding-uid"), role.OwnerReferences[0].UID)
}

func hookObjects() []runtime.Object {
	const name = "airm-agent-upgrade-drain"
	return []runtime.Object{
		&corev1.ServiceAccount{ObjectMeta: metav1.ObjectMeta{Name: name, Namespace: "airm"}},
		&rbacv1.ClusterRole{ObjectMeta: metav1.ObjectMeta{Name: name}},
		&rbacv1.ClusterRoleBinding{ObjectMeta: metav1.ObjectMeta{Name: name, UID: types.UID("binding-uid")}},
	}
}

func bindingGone(t *testing.T, clientset *clientsetfake.Clientset, name string) bool {
	t.Helper()
	_, err := clientset.RbacV1().ClusterRoleBindings().Get(context.Background(), name, metav1.GetOptions{})
	return apierrors.IsNotFound(err)
}

func TestRemoveDrainHook_AccountUpdateFails_StillDeletesTheBinding(t *testing.T) {
	const name = "airm-agent-upgrade-drain"
	clientset := clientsetfake.NewSimpleClientset(hookObjects()...)
	clientset.PrependReactor("update", "serviceaccounts", func(k8stesting.Action) (bool, runtime.Object, error) {
		return true, nil, errors.New("conflict")
	})

	err := removeDrainHook(context.Background(), clientset, "airm", name)

	require.ErrorContains(t, err, "adopt drain hook account")
	assert.True(t, bindingGone(t, clientset, name), "the binding carries the access and must go whatever else fails")
}

func TestRemoveDrainHook_RoleUpdateFails_StillDeletesTheBinding(t *testing.T) {
	const name = "airm-agent-upgrade-drain"
	clientset := clientsetfake.NewSimpleClientset(hookObjects()...)
	clientset.PrependReactor("update", "clusterroles", func(k8stesting.Action) (bool, runtime.Object, error) {
		return true, nil, errors.New("conflict")
	})

	err := removeDrainHook(context.Background(), clientset, "airm", name)

	require.ErrorContains(t, err, "adopt drain hook role")
	assert.True(t, bindingGone(t, clientset, name))
}

func TestRemoveDrainHook_ReadFails_StillTriesToDeleteTheBinding(t *testing.T) {
	const name = "airm-agent-upgrade-drain"
	clientset := clientsetfake.NewSimpleClientset(hookObjects()...)
	reads := 0
	clientset.PrependReactor("get", "clusterrolebindings", func(k8stesting.Action) (bool, runtime.Object, error) {
		reads++
		if reads == 1 {
			return true, nil, errors.New("apiserver unavailable")
		}
		return false, nil, nil
	})

	err := removeDrainHook(context.Background(), clientset, "airm", name)

	require.ErrorContains(t, err, "read drain hook binding")
	assert.True(t, bindingGone(t, clientset, name))
}

func TestRemoveDrainHook_DeleteFails_IsReported(t *testing.T) {
	const name = "airm-agent-upgrade-drain"
	clientset := clientsetfake.NewSimpleClientset(hookObjects()...)
	clientset.PrependReactor("delete", "clusterrolebindings", func(k8stesting.Action) (bool, runtime.Object, error) {
		return true, nil, errors.New("forbidden")
	})

	err := removeDrainHook(context.Background(), clientset, "airm", name)

	require.ErrorContains(t, err, "delete drain hook binding")
}

func TestRemoveDrainHook_AlreadyGone_IsNotAnError(t *testing.T) {
	require.NoError(t, removeDrainHook(context.Background(), clientsetfake.NewSimpleClientset(), "airm", "airm-agent-upgrade-drain"))
}

func TestRemoveDrainHook_NamedWithoutANamespace_IsAnError(t *testing.T) {
	require.Error(t, removeDrainHook(context.Background(), clientsetfake.NewSimpleClientset(), "", "airm-agent-upgrade-drain"))
}

func TestRunTerminatingOnly_FailedDrain_StillRemovesTheHookAndFails(t *testing.T) {
	drainErr := errors.New("finalizers remain")
	removed := false

	err := runTerminatingOnly(context.Background(), logr.Discard(), false,
		func(context.Context) error { return drainErr },
		func(context.Context) error { removed = true; return nil })

	require.ErrorIs(t, err, drainErr)
	assert.True(t, removed, "a failed drain left the hook's cluster-wide access in place")
}

func TestRunTerminatingOnly_HookRemovalFails_FailsEvenWhenTheDrainSucceeded(t *testing.T) {
	hookErr := errors.New("cannot delete binding")

	err := runTerminatingOnly(context.Background(), logr.Discard(), false,
		func(context.Context) error { return nil },
		func(context.Context) error { return hookErr })

	require.ErrorIs(t, err, hookErr)
}

func TestRunTerminatingOnly_BothFail_ReportsBoth(t *testing.T) {
	drainErr, hookErr := errors.New("finalizers remain"), errors.New("cannot delete binding")

	err := runTerminatingOnly(context.Background(), logr.Discard(), false,
		func(context.Context) error { return drainErr },
		func(context.Context) error { return hookErr })

	require.ErrorIs(t, err, drainErr)
	require.ErrorIs(t, err, hookErr)
}

func TestRunTerminatingOnly_Success_RemovesTheHook(t *testing.T) {
	removed := false

	err := runTerminatingOnly(context.Background(), logr.Discard(), false,
		func(context.Context) error { return nil },
		func(context.Context) error { removed = true; return nil })

	require.NoError(t, err)
	assert.True(t, removed)
}

func TestRunTerminatingOnly_DryRun_ChangesNothing(t *testing.T) {
	err := runTerminatingOnly(context.Background(), logr.Discard(), true,
		func(context.Context) error { return nil },
		func(context.Context) error { t.Error("a dry run removed the hook"); return nil })

	require.NoError(t, err)
}

func TestRunTerminatingOnly_RemovesTheHookEvenAfterTheDrainContextIsCancelled(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	var hookCtxErr error
	called := false

	_ = runTerminatingOnly(ctx, logr.Discard(), false,
		func(ctx context.Context) error { return ctx.Err() },
		func(hookCtx context.Context) error { called = true; hookCtxErr = hookCtx.Err(); return nil })

	require.True(t, called)
	assert.NoError(t, hookCtxErr, "an interrupted drain is when the hook's access most needs to go")
}

func TestRunFullCleanup_NamespaceFinalizersWaitForEveryObjectStep(t *testing.T) {
	k8sClient := &kubernetes.Client{
		Clientset:     clientsetfake.NewSimpleClientset(),
		DynamicClient: dynamicfake.NewSimpleDynamicClient(runtime.NewScheme()),
	}
	ok := func(context.Context, k8s.Interface, dynamic.Interface, logr.Logger, bool) error { return nil }
	boom := errors.New("object cleanup failed")
	failing := func(context.Context, k8s.Interface, dynamic.Interface, logr.Logger, bool) error { return boom }

	ranLater, ranNamespaces := false, false
	later := func(context.Context, k8s.Interface, dynamic.Interface, logr.Logger, bool) error {
		ranLater = true
		return nil
	}
	namespaceStep := func(context.Context, k8s.Interface, dynamic.Interface, logr.Logger, bool) error {
		ranNamespaces = true
		return nil
	}

	err := runFullCleanup(context.Background(), k8sClient, logr.Discard(), false, []cleanupStep{ok, failing, later}, namespaceStep)

	require.ErrorIs(t, err, boom)
	assert.True(t, ranLater, "one failing object step must not stop the others")
	assert.False(t, ranNamespaces, "the grant bindings went while objects still carried finalizers")
}

func TestRunFullCleanup_AllObjectStepsSucceed_ReleasesTheNamespaceFinalizers(t *testing.T) {
	k8sClient := &kubernetes.Client{
		Clientset:     clientsetfake.NewSimpleClientset(),
		DynamicClient: dynamicfake.NewSimpleDynamicClient(runtime.NewScheme()),
	}
	ok := func(context.Context, k8s.Interface, dynamic.Interface, logr.Logger, bool) error { return nil }
	ranNamespaces := false
	namespaceStep := func(context.Context, k8s.Interface, dynamic.Interface, logr.Logger, bool) error {
		ranNamespaces = true
		return nil
	}

	require.NoError(t, runFullCleanup(context.Background(), k8sClient, logr.Discard(), false, []cleanupStep{ok, ok}, namespaceStep))
	assert.True(t, ranNamespaces)
}

func TestRunFullCleanup_NamespaceStepFails_IsAnError(t *testing.T) {
	k8sClient := &kubernetes.Client{
		Clientset:     clientsetfake.NewSimpleClientset(),
		DynamicClient: dynamicfake.NewSimpleDynamicClient(runtime.NewScheme()),
	}
	boom := errors.New("namespace cleanup failed")

	err := runFullCleanup(context.Background(), k8sClient, logr.Discard(), false, nil,
		func(context.Context, k8s.Interface, dynamic.Interface, logr.Logger, bool) error { return boom })

	require.ErrorIs(t, err, boom)
}

func TestRemoveDrainHook_UnsetNameDoesNothing(t *testing.T) {
	clientset := clientsetfake.NewSimpleClientset(
		&rbacv1.ClusterRoleBinding{ObjectMeta: metav1.ObjectMeta{Name: "keep"}},
	)

	require.NoError(t, removeDrainHook(context.Background(), clientset, "", ""))

	_, err := clientset.RbacV1().ClusterRoleBindings().Get(context.Background(), "keep", metav1.GetOptions{})
	require.NoError(t, err)
}

func TestDrainTerminatingProjects_StripsEveryKindOfFinalizer(t *testing.T) {
	now := metav1.Now()
	ns := &corev1.Namespace{ObjectMeta: metav1.ObjectMeta{
		Name: "going", Labels: map[string]string{agentcommon.ProjectIDLabel: "p"},
		DeletionTimestamp: &now, Finalizers: []string{"kubernetes"},
	}}
	held := func(version, kind, name, finalizer string) *unstructured.Unstructured {
		obj := &unstructured.Unstructured{Object: map[string]interface{}{
			"apiVersion": version,
			"kind":       kind,
			"metadata": map[string]interface{}{
				"name": name, "namespace": "going", "finalizers": []interface{}{finalizer},
			},
		}}
		obj.SetDeletionTimestamp(&now)
		return obj
	}
	configMapGVR := schema.GroupVersionResource{Version: "v1", Resource: "configmaps"}
	secretGVR := schema.GroupVersionResource{Version: "v1", Resource: "secrets"}
	dynamicClient := dynamicfake.NewSimpleDynamicClientWithCustomListKinds(runtime.NewScheme(),
		map[schema.GroupVersionResource]string{configMapGVR: "ConfigMapList", secretGVR: "SecretList"},
		held("v1", "ConfigMap", "workload", wlcommon.WorkloadFinalizer),
		held("v1", "ConfigMap", "storage", storages.ConfigMapFinalizer),
		held("v1", "Secret", "credential", secretscommon.SecretFinalizer),
	)
	clientset := clientsetfake.NewSimpleClientset(ns)
	clientset.Discovery().(*discoveryfake.FakeDiscovery).Resources = []*metav1.APIResourceList{{
		GroupVersion: "v1",
		APIResources: []metav1.APIResource{
			{Name: "configmaps", Kind: "ConfigMap", Namespaced: true},
			{Name: "secrets", Kind: "Secret", Namespaced: true},
		},
	}}
	k8sClient := &kubernetes.Client{Clientset: clientset, DynamicClient: dynamicClient}

	require.NoError(t, drainTerminatingProjects(context.Background(), k8sClient, logr.Discard(), false))

	finalizersOf := func(gvr schema.GroupVersionResource, name string) []string {
		got, err := dynamicClient.Resource(gvr).Namespace("going").Get(context.Background(), name, metav1.GetOptions{})
		require.NoError(t, err)
		return got.GetFinalizers()
	}
	assert.Empty(t, finalizersOf(configMapGVR, "workload"), "the workload step was dropped from the drain")
	assert.Empty(t, finalizersOf(configMapGVR, "storage"), "the storage step was dropped from the drain")
	assert.Empty(t, finalizersOf(secretGVR, "credential"), "the secret step was dropped from the drain")
}

func TestObjectCleanups_StripsEveryKindOfFinalizer(t *testing.T) {
	configMapGVR := schema.GroupVersionResource{Version: "v1", Resource: "configmaps"}
	secretGVR := schema.GroupVersionResource{Version: "v1", Resource: "secrets"}
	kaiwoGVR := schema.GroupVersionResource{Group: "kaiwo.silogen.ai", Version: "v1alpha1", Resource: "kaiwoqueueconfigs"}
	held := func(version, kind, namespace, name, finalizer string) *unstructured.Unstructured {
		meta := map[string]interface{}{"name": name, "finalizers": []interface{}{finalizer}}
		if namespace != "" {
			meta["namespace"] = namespace
		}
		return &unstructured.Unstructured{Object: map[string]interface{}{
			"apiVersion": version, "kind": kind, "metadata": meta,
		}}
	}
	dynamicClient := dynamicfake.NewSimpleDynamicClientWithCustomListKinds(runtime.NewScheme(),
		map[schema.GroupVersionResource]string{
			configMapGVR: "ConfigMapList",
			secretGVR:    "SecretList",
			kaiwoGVR:     "KaiwoQueueConfigList",
		},
		held("v1", "ConfigMap", "proj", "workload", wlcommon.WorkloadFinalizer),
		held("v1", "ConfigMap", "proj", "storage", storages.ConfigMapFinalizer),
		held("v1", "Secret", "proj", "credential", secretscommon.SecretFinalizer),
		held("kaiwo.silogen.ai/v1alpha1", "KaiwoQueueConfig", "", "kaiwo", "airm.silogen.ai/kaiwoqueueconfig-finalizer"),
	)
	clientset := clientsetfake.NewSimpleClientset(&corev1.Namespace{ObjectMeta: metav1.ObjectMeta{
		Name: "proj", Labels: map[string]string{agentcommon.ProjectIDLabel: "p"},
	}})
	clientset.Discovery().(*discoveryfake.FakeDiscovery).Resources = []*metav1.APIResourceList{{
		GroupVersion: "v1",
		APIResources: []metav1.APIResource{
			{Name: "configmaps", Kind: "ConfigMap", Namespaced: true},
			{Name: "secrets", Kind: "Secret", Namespaced: true},
		},
	}}
	k8sClient := &kubernetes.Client{Clientset: clientset, DynamicClient: dynamicClient}

	for _, step := range objectCleanups {
		require.NoError(t, step(context.Background(), k8sClient.Clientset, k8sClient.DynamicClient, logr.Discard(), false))
	}

	finalizersOf := func(gvr schema.GroupVersionResource, namespace, name string) []string {
		var client dynamic.ResourceInterface = dynamicClient.Resource(gvr)
		if namespace != "" {
			client = dynamicClient.Resource(gvr).Namespace(namespace)
		}
		got, err := client.Get(context.Background(), name, metav1.GetOptions{})
		require.NoError(t, err)
		return got.GetFinalizers()
	}
	assert.Empty(t, finalizersOf(configMapGVR, "proj", "workload"), "workloads.Cleanup was dropped")
	assert.Empty(t, finalizersOf(secretGVR, "proj", "credential"), "secrets.Cleanup was dropped")
	assert.Empty(t, finalizersOf(configMapGVR, "proj", "storage"), "storages.Cleanup was dropped")
	assert.Empty(t, finalizersOf(kaiwoGVR, "", "kaiwo"), "quotas.Cleanup was dropped")
}
