// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

package namespaces

import (
	"context"
	"errors"
	"sync"
	"testing"

	agent "github.com/silogen/agent/internal/common"
	"github.com/silogen/agent/internal/testutils"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	authorizationv1 "k8s.io/api/authorization/v1"
	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/types"
	"k8s.io/client-go/kubernetes/fake"
	k8stesting "k8s.io/client-go/testing"
	ctrl "sigs.k8s.io/controller-runtime"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/log/zap"
)

func namespaceObject(name string, project bool) *corev1.Namespace {
	ns := &corev1.Namespace{ObjectMeta: metav1.ObjectMeta{Name: name}}
	if project {
		ns.Labels = map[string]string{agent.ProjectIDLabel: name + "-id"}
	}
	return ns
}

func TestReadableProjectNamespaces_AFailedAccessReviewIsAnError(t *testing.T) {
	clientset := fake.NewSimpleClientset(namespaceObject("proj", true))
	clientset.PrependReactor("create", "selfsubjectaccessreviews", func(k8stesting.Action) (bool, runtime.Object, error) {
		return true, nil, errors.New("unavailable")
	})

	_, err := ReadableProjectNamespaces(context.Background(), clientset)

	require.Error(t, err)
}

func TestReadableProjectNamespaces_LeavesOutProjectsWithoutTheGrant(t *testing.T) {
	clientset := fake.NewSimpleClientset(
		namespaceObject("granted", true),
		namespaceObject("not-granted-yet", true),
		namespaceObject("kube-system", false),
	)
	var (
		asked []string
		mu    sync.Mutex
	)
	clientset.PrependReactor("create", "selfsubjectaccessreviews", func(action k8stesting.Action) (bool, runtime.Object, error) {
		review := action.(k8stesting.CreateAction).GetObject().(*authorizationv1.SelfSubjectAccessReview)
		// A grant binding is what lets an informer sync, so the probe has to ask for the access
		// the controllers' watches need.
		assert.Equal(t, "watch", review.Spec.ResourceAttributes.Verb)
		assert.Equal(t, "secrets", review.Spec.ResourceAttributes.Resource)
		mu.Lock()
		asked = append(asked, review.Spec.ResourceAttributes.Namespace)
		mu.Unlock()
		review.Status.Allowed = review.Spec.ResourceAttributes.Namespace == "granted"
		return true, review, nil
	})
	// The fake ignores label selectors, so filter the way the API server would.
	clientset.PrependReactor("list", "namespaces", func(action k8stesting.Action) (bool, runtime.Object, error) {
		assert.Equal(t, agent.ProjectIDLabel, action.(k8stesting.ListAction).GetListRestrictions().Labels.String())
		return true, &corev1.NamespaceList{Items: []corev1.Namespace{
			*namespaceObject("granted", true), *namespaceObject("not-granted-yet", true),
		}}, nil
	})

	readable, err := ReadableProjectNamespaces(context.Background(), clientset)

	require.NoError(t, err)
	assert.Equal(t, []string{"granted"}, readable)
	assert.ElementsMatch(t, []string{"granted", "not-granted-yet"}, asked)
}

func TestWatchScope_RestartsOnceForAnUnwatchedProject(t *testing.T) {
	restarts := 0
	scope := NewWatchScope([]string{"watched"}, func() { restarts++ })

	scope.ProjectReady("watched")
	assert.False(t, scope.Changed())
	scope.ProjectGone("never-watched")
	assert.False(t, scope.Changed())

	scope.ProjectReady("new-project")
	scope.ProjectReady("another-project")
	scope.ProjectGone("watched")

	assert.True(t, scope.Changed())
	assert.Equal(t, 1, restarts)
}

func TestWatchScope_NilIsANoOp(t *testing.T) {
	var scope *WatchScope
	scope.ProjectReady("anything")
	scope.ProjectGone("anything")
}

func reconcileWithScope(t *testing.T, scope *WatchScope, name string, objects ...*corev1.Namespace) {
	t.Helper()
	initial := make([]client.Object, 0, len(objects))
	for _, ns := range objects {
		initial = append(initial, ns)
	}
	reconciler, _ := setupReconciler(initial...)
	reconciler.Scope = scope
	ctx := ctrl.LoggerInto(context.Background(), zap.New())
	_, err := reconciler.Reconcile(ctx, ctrl.Request{NamespacedName: types.NamespacedName{Name: name}})
	require.NoError(t, err)
}

func TestReconcile_NewProjectNamespace_RestartsTheWatch(t *testing.T) {
	restarted := false
	scope := NewWatchScope(nil, func() { restarted = true })
	ns := namespaceObject("new-project", true)
	ns.Status.Phase = corev1.NamespaceActive

	reconcileWithScope(t, scope, ns.Name, ns)

	assert.True(t, restarted)
}

func TestReconcile_NamespaceOutsideEveryProject_DoesNotRestartTheWatch(t *testing.T) {
	restarted := false
	scope := NewWatchScope(nil, func() { restarted = true })
	ns := namespaceObject("kube-system", false)
	ns.Status.Phase = corev1.NamespaceActive

	reconcileWithScope(t, scope, ns.Name, ns)

	assert.False(t, restarted)
}

func TestReconcile_WatchedNamespaceGone_RestartsTheWatch(t *testing.T) {
	restarted := false
	scope := NewWatchScope([]string{"deleted-project"}, func() { restarted = true })
	deletions := NewDeletionLog()
	deletions.Observe([]string{"deleted-project"})
	// The namespace disappears while the manager is down, so the notice is owed.
	deletions.Observe(nil)
	require.Equal(t, []string{"deleted-project"}, owedNames(deletions))
	reconciler, _ := setupReconciler()
	reconciler.Scope = scope
	reconciler.Deletions = deletions

	_, err := reconciler.Reconcile(ctrl.LoggerInto(context.Background(), zap.New()), ctrl.Request{
		NamespacedName: types.NamespacedName{Name: "deleted-project"},
	})

	require.NoError(t, err)
	assert.True(t, restarted)
	assert.Empty(t, owedNames(deletions), "a published notice is no longer owed")
}

func TestReconcile_LiveProject_IsOwedANoticeIfItDisappearsBeforeTheNextRebuild(t *testing.T) {
	deletions := NewDeletionLog()
	ns := namespaceObject("created-between-rebuilds", true)
	ns.Status.Phase = corev1.NamespaceActive
	reconciler, _ := setupReconciler(ns)
	reconciler.Deletions = deletions

	_, err := reconciler.Reconcile(ctrl.LoggerInto(context.Background(), zap.New()), ctrl.Request{
		NamespacedName: types.NamespacedName{Name: ns.Name},
	})
	require.NoError(t, err)

	// A rebuild lists no namespaces: the one reconciled above is gone, and was never listed.
	deletions.Observe(nil)

	assert.Equal(t, []string{ns.Name}, owedNames(deletions))
}

func TestReconcile_UnlabelledNamespace_IsNotOwedADeletionNotice(t *testing.T) {
	deletions := NewDeletionLog()
	ns := namespaceObject("kube-system", false)
	ns.Status.Phase = corev1.NamespaceActive
	reconciler, _ := setupReconciler(ns)
	reconciler.Deletions = deletions

	_, err := reconciler.Reconcile(ctrl.LoggerInto(context.Background(), zap.New()), ctrl.Request{
		NamespacedName: types.NamespacedName{Name: ns.Name},
	})
	require.NoError(t, err)
	deletions.Observe(nil)

	assert.Empty(t, owedNames(deletions))
}

func TestReconcile_NewProjectNamespace_DoesNotRestartTheWatchWhenStatusPublishFails(t *testing.T) {
	restarted := false
	ns := namespaceObject("new-project", true)
	ns.Status.Phase = corev1.NamespaceActive
	reconciler, _ := setupReconciler(ns)
	reconciler.Publisher = testutils.NewMockFailingPublisher(errors.New("broker unavailable"))
	reconciler.Scope = NewWatchScope(nil, func() { restarted = true })

	_, err := reconciler.Reconcile(ctrl.LoggerInto(context.Background(), zap.New()), ctrl.Request{
		NamespacedName: types.NamespacedName{Name: ns.Name},
	})

	require.Error(t, err)
	assert.False(t, restarted, "the namespace was reported ready to the manager before AIRM was told")
}
