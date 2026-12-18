// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

package namespaces

import (
	"context"
	"testing"

	agent "github.com/silogen/agent/internal/common"
	"github.com/silogen/agent/internal/messaging"
	"github.com/silogen/agent/internal/testutils"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/types"
	"k8s.io/client-go/kubernetes/fake"
	ctrl "sigs.k8s.io/controller-runtime"
	"sigs.k8s.io/controller-runtime/pkg/log/zap"
)

func projectNamespace(labels map[string]string) *corev1.Namespace {
	all := map[string]string{agent.ProjectIDLabel: "project-123"}
	for key, value := range labels {
		all[key] = value
	}
	return &corev1.Namespace{
		ObjectMeta: metav1.ObjectMeta{Name: "test-namespace", Labels: all},
		Status:     corev1.NamespaceStatus{Phase: corev1.NamespaceActive},
	}
}

func reconcilePodSecurity(t *testing.T, ns *corev1.Namespace, level string) *corev1.Namespace {
	t.Helper()
	reconciler, fakeClient := setupReconciler(ns)
	reconciler.PodSecurityLevel = level
	ctx := ctrl.LoggerInto(context.Background(), zap.New())

	_, err := reconciler.Reconcile(ctx, ctrl.Request{NamespacedName: types.NamespacedName{Name: ns.Name}})
	require.NoError(t, err)

	var updated corev1.Namespace
	require.NoError(t, fakeClient.Get(ctx, types.NamespacedName{Name: ns.Name}, &updated))
	return &updated
}

func TestReconcile_ProjectNamespaceFromBeforeTheLevel_GetsIt(t *testing.T) {
	updated := reconcilePodSecurity(t, projectNamespace(nil), "baseline")

	assert.Equal(t, "baseline", updated.Labels[PodSecurityEnforceLabel])
	assert.Contains(t, updated.Finalizers, namespaceFinalizer)
}

func TestReconcile_LoweredLevel_IsPutBack(t *testing.T) {
	ns := projectNamespace(map[string]string{PodSecurityEnforceLabel: "privileged"})

	updated := reconcilePodSecurity(t, ns, "baseline")

	assert.Equal(t, "baseline", updated.Labels[PodSecurityEnforceLabel])
}

func TestReconcile_NamespaceOutsideEveryProject_KeepsItsLevel(t *testing.T) {
	ns := projectNamespace(map[string]string{PodSecurityEnforceLabel: "privileged"})
	delete(ns.Labels, agent.ProjectIDLabel)

	updated := reconcilePodSecurity(t, ns, "baseline")

	assert.Equal(t, "privileged", updated.Labels[PodSecurityEnforceLabel])
}

func TestReconcile_NoConfiguredLevel_LeavesTheLabelAlone(t *testing.T) {
	ns := projectNamespace(map[string]string{PodSecurityEnforceLabel: "privileged"})

	updated := reconcilePodSecurity(t, ns, "")

	assert.Equal(t, "privileged", updated.Labels[PodSecurityEnforceLabel])
}

func TestNamespaceHandler_HandleCreate_OverridesTheMessagesLevel(t *testing.T) {
	clientset := fake.NewSimpleClientset()
	handler := NewNamespaceHandler(clientset, testutils.NewMockPublisher(), newTestLogger())
	handler.PodSecurityLevel = "baseline"
	msg := &messaging.RawMessage{
		Type: messaging.MessageTypeProjectNamespaceCreate,
		Payload: []byte(`{"message_type":"project_namespace_create","namespace_manifest":{"apiVersion":"v1","kind":"Namespace",` +
			`"metadata":{"name":"test-ns","labels":{"airm.silogen.ai/project-id":"test-project",` +
			`"pod-security.kubernetes.io/enforce":"privileged"}}}}`),
	}

	require.NoError(t, handler.HandleCreate(context.Background(), msg))

	created, err := clientset.CoreV1().Namespaces().Get(context.Background(), "test-ns", metav1.GetOptions{})
	require.NoError(t, err)
	assert.Equal(t, "baseline", created.Labels[PodSecurityEnforceLabel])
}
