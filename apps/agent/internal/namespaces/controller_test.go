// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

package namespaces

import (
	"context"
	"errors"
	"fmt"
	"slices"
	"strings"
	"testing"
	"time"

	agent "github.com/silogen/agent/internal/common"
	"github.com/silogen/agent/internal/config"
	"github.com/silogen/agent/internal/testutils"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	corev1 "k8s.io/api/core/v1"
	rbacv1 "k8s.io/api/rbac/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/types"
	ctrl "sigs.k8s.io/controller-runtime"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/client/fake"
	"sigs.k8s.io/controller-runtime/pkg/client/interceptor"
	"sigs.k8s.io/controller-runtime/pkg/log/zap"
)

func setupReconciler(objects ...client.Object) (*NamespaceReconciler, client.Client) {
	scheme := runtime.NewScheme()
	_ = corev1.AddToScheme(scheme)
	_ = rbacv1.AddToScheme(scheme)

	fakeClient := fake.NewClientBuilder().
		WithScheme(scheme).
		WithObjects(objects...).
		Build()

	reconciler := &NamespaceReconciler{
		Client:    fakeClient,
		Publisher: testutils.NewMockPublisher(),
	}

	return reconciler, fakeClient
}

func TestReconcile_ManagedNamespace_AddsFinalizer(t *testing.T) {
	ns := &corev1.Namespace{
		ObjectMeta: metav1.ObjectMeta{
			Name: "test-namespace",
			Labels: map[string]string{
				agent.ProjectIDLabel: "project-123",
			},
		},
		Status: corev1.NamespaceStatus{
			Phase: corev1.NamespaceActive,
		},
	}

	reconciler, fakeClient := setupReconciler(ns)
	ctx := ctrl.LoggerInto(context.Background(), zap.New())

	result, err := reconciler.Reconcile(ctx, ctrl.Request{
		NamespacedName: types.NamespacedName{Name: "test-namespace"},
	})

	require.NoError(t, err)
	assert.Equal(t, ctrl.Result{}, result)

	// Check finalizer was added
	var updatedNs corev1.Namespace
	err = fakeClient.Get(ctx, types.NamespacedName{Name: "test-namespace"}, &updatedNs)
	require.NoError(t, err)
	assert.Contains(t, updatedNs.Finalizers, namespaceFinalizer)

	// Check status was published
	mockPub := reconciler.Publisher.(*testutils.MockPublisher)
	require.Len(t, mockPub.Published, 1)
	msg, ok := mockPub.Published[0].(*ProjectNamespaceStatusMessage)
	require.True(t, ok)
	assert.Equal(t, "project-123", msg.ProjectID)
	assert.Equal(t, NamespaceStatusActive, msg.Status)
}

func TestReconcile_UnmanagedNamespace_AddsFinalizer(t *testing.T) {
	ns := &corev1.Namespace{
		ObjectMeta: metav1.ObjectMeta{
			Name: "test-namespace",
		},
		Status: corev1.NamespaceStatus{
			Phase: corev1.NamespaceActive,
		},
	}

	reconciler, fakeClient := setupReconciler(ns)
	ctx := ctrl.LoggerInto(context.Background(), zap.New())

	result, err := reconciler.Reconcile(ctx, ctrl.Request{
		NamespacedName: types.NamespacedName{Name: "test-namespace"},
	})

	require.NoError(t, err)
	assert.Equal(t, ctrl.Result{}, result)

	// Check finalizer was added
	var updatedNs corev1.Namespace
	err = fakeClient.Get(ctx, types.NamespacedName{Name: "test-namespace"}, &updatedNs)
	require.NoError(t, err)
	assert.Contains(t, updatedNs.Finalizers, namespaceFinalizer)

	// Check unmanaged status was published
	mockPub := reconciler.Publisher.(*testutils.MockPublisher)
	require.Len(t, mockPub.Published, 1)
	msg, ok := mockPub.Published[0].(*UnmanagedNamespaceMessage)
	require.True(t, ok)
	assert.Equal(t, "test-namespace", msg.NamespaceName)
	assert.Equal(t, NamespaceStatusActive, msg.NamespaceStatus)
}

func TestReconcile_ManagedNamespace_CreatesRoleBinding(t *testing.T) {
	ns := &corev1.Namespace{
		ObjectMeta: metav1.ObjectMeta{
			Name: "test-namespace",
			UID:  types.UID("test-uid"),
			Labels: map[string]string{
				agent.ProjectIDLabel: "project-123",
			},
		},
		Status: corev1.NamespaceStatus{
			Phase: corev1.NamespaceActive,
		},
	}

	reconciler, fakeClient := setupReconciler(ns)
	ctx := ctrl.LoggerInto(context.Background(), zap.New())

	result, err := reconciler.Reconcile(ctx, ctrl.Request{
		NamespacedName: types.NamespacedName{Name: "test-namespace"},
	})

	require.NoError(t, err)
	assert.Equal(t, ctrl.Result{}, result)

	// Check RoleBinding was created
	var rb rbacv1.RoleBinding
	err = fakeClient.Get(ctx, types.NamespacedName{
		Namespace: "test-namespace",
		Name:      "project-member-role-binding",
	}, &rb)
	require.NoError(t, err)
	assert.Equal(t, "test-namespace", rb.Namespace)
	assert.Equal(t, "airm-project-member", rb.RoleRef.Name)
	require.Len(t, rb.Subjects, 2)
	assert.Equal(t, "oidctest-namespace", rb.Subjects[0].Name)
	assert.Equal(t, "oidc:test-namespace", rb.Subjects[1].Name)

	// Check owner reference
	require.Len(t, rb.OwnerReferences, 1)
	assert.Equal(t, "test-namespace", rb.OwnerReferences[0].Name)
	assert.Equal(t, "Namespace", rb.OwnerReferences[0].Kind)
}

func TestReconcile_ManagedNamespace_CreatesGrantRoleBindings(t *testing.T) {
	ns := &corev1.Namespace{
		ObjectMeta: metav1.ObjectMeta{
			Name: "test-namespace",
			UID:  types.UID("test-uid"),
			Labels: map[string]string{
				agent.ProjectIDLabel: "project-123",
			},
		},
		Status: corev1.NamespaceStatus{
			Phase: corev1.NamespaceActive,
		},
	}

	reconciler, fakeClient := setupReconciler(ns)
	reconciler.Grants = []config.ProjectGrant{
		{ServiceAccount: "airm-agent-sa", Namespace: "airm", ClusterRole: "airm-agent-project"},
		{ServiceAccount: "aiwb", Namespace: "aiwb", ClusterRole: "aiwb-project"},
	}
	ctx := ctrl.LoggerInto(context.Background(), zap.New())

	_, err := reconciler.Reconcile(ctx, ctrl.Request{
		NamespacedName: types.NamespacedName{Name: "test-namespace"},
	})
	require.NoError(t, err)

	var rb rbacv1.RoleBinding
	err = fakeClient.Get(ctx, types.NamespacedName{
		Namespace: "test-namespace",
		Name:      "aiwb-project-aiwb-aiwb",
	}, &rb)
	require.NoError(t, err)
	assert.Equal(t, "ClusterRole", rb.RoleRef.Kind)
	assert.Equal(t, "aiwb-project", rb.RoleRef.Name)
	require.Len(t, rb.Subjects, 1)
	assert.Equal(t, rbacv1.Subject{Kind: rbacv1.ServiceAccountKind, Name: "aiwb", Namespace: "aiwb"}, rb.Subjects[0])
	assert.Equal(t, map[string]string{managedGrantLabel: "true"}, rb.Labels)
	assert.Contains(t, rb.Finalizers, projectGrantFinalizer)
	require.Len(t, rb.OwnerReferences, 1)
	owner := rb.OwnerReferences[0]
	assert.Equal(t, "test-namespace", owner.Name)
	assert.Equal(t, "Namespace", owner.Kind)
	assert.Equal(t, coreV1APIVersion, owner.APIVersion)
	assert.Equal(t, types.UID("test-uid"), owner.UID)
	require.NotNil(t, owner.Controller)
	assert.True(t, *owner.Controller)

	err = fakeClient.Get(ctx, types.NamespacedName{
		Namespace: "test-namespace",
		Name:      "airm-agent-project-airm-airm-agent-sa",
	}, &rb)
	require.NoError(t, err)
	assert.Equal(t, "ClusterRole", rb.RoleRef.Kind)
	assert.Equal(t, rbacv1.Subject{Kind: rbacv1.ServiceAccountKind, Name: "airm-agent-sa", Namespace: "airm"}, rb.Subjects[0])

	// Reconcile again: the bindings already exist, so nothing is created and nothing fails.
	_, err = reconciler.Reconcile(ctx, ctrl.Request{
		NamespacedName: types.NamespacedName{Name: "test-namespace"},
	})
	require.NoError(t, err)
	var rbs rbacv1.RoleBindingList
	require.NoError(t, fakeClient.List(ctx, &rbs, client.InNamespace("test-namespace")))
	assert.Len(t, rbs.Items, 3)
}

func TestReconcile_GrantBindingCreateFails_PublishesNothing(t *testing.T) {
	ns := managedTestNamespace()
	creates := 0
	denied := interceptor.Funcs{
		Create: func(ctx context.Context, c client.WithWatch, obj client.Object, opts ...client.CreateOption) error {
			if _, ok := obj.(*rbacv1.RoleBinding); ok {
				creates++
				// The project-member binding is created first. Fail the grant that follows,
				// or this test only shows that the member binding's failure publishes nothing.
				if creates > 1 {
					return apierrors.NewForbidden(rbacv1.Resource("rolebindings"), obj.GetName(), errors.New("denied"))
				}
			}
			return c.Create(ctx, obj, opts...)
		},
	}
	reconciler, fakeClient := setupReconcilerWithInterceptor(ns, denied)
	reconciler.Grants = []config.ProjectGrant{
		{ServiceAccount: "aiwb", Namespace: "aiwb", ClusterRole: "aiwb-project"},
	}
	restarted := false
	reconciler.Scope = NewWatchScope(nil, func() { restarted = true })

	_, err := reconciler.Reconcile(context.Background(), ctrl.Request{
		NamespacedName: types.NamespacedName{Name: ns.Name},
	})

	require.Error(t, err)
	assert.Empty(t, reconciler.Publisher.(*testutils.MockPublisher).Published)
	assert.False(t, restarted, "the manager was told to watch a namespace whose grant is not bound yet")
	require.NoError(t, fakeClient.Get(context.Background(), types.NamespacedName{
		Namespace: ns.Name, Name: "project-member-role-binding",
	}, &rbacv1.RoleBinding{}))
	assert.True(t, apierrors.IsNotFound(fakeClient.Get(context.Background(), types.NamespacedName{
		Namespace: ns.Name, Name: "aiwb-project-aiwb-aiwb",
	}, &rbacv1.RoleBinding{})))
}

func TestReconcile_SecondGrantBindingFails_PublishesNothing(t *testing.T) {
	ns := managedTestNamespace()
	creates := 0
	failSecondGrant := interceptor.Funcs{
		Create: func(ctx context.Context, c client.WithWatch, obj client.Object, opts ...client.CreateOption) error {
			if _, ok := obj.(*rbacv1.RoleBinding); ok {
				creates++
				// The project-member binding is first, then the grants in order.
				if creates > 2 {
					return apierrors.NewForbidden(rbacv1.Resource("rolebindings"), obj.GetName(), errors.New("denied"))
				}
			}
			return c.Create(ctx, obj, opts...)
		},
	}
	reconciler, fakeClient := setupReconcilerWithInterceptor(ns, failSecondGrant)
	reconciler.Grants = []config.ProjectGrant{
		{ServiceAccount: "aiwb", Namespace: "aiwb", ClusterRole: "aiwb-project"},
		{ServiceAccount: "other", Namespace: "aiwb", ClusterRole: "other-project"},
	}

	_, err := reconciler.Reconcile(context.Background(), ctrl.Request{
		NamespacedName: types.NamespacedName{Name: ns.Name},
	})

	require.Error(t, err)
	assert.Empty(t, reconciler.Publisher.(*testutils.MockPublisher).Published)
	require.NoError(t, fakeClient.Get(context.Background(), types.NamespacedName{
		Namespace: ns.Name, Name: "aiwb-project-aiwb-aiwb",
	}, &rbacv1.RoleBinding{}))
	assert.True(t, apierrors.IsNotFound(fakeClient.Get(context.Background(), types.NamespacedName{
		Namespace: ns.Name, Name: "other-project-aiwb-other",
	}, &rbacv1.RoleBinding{})))
}

func TestReconcile_DuplicateGrantNames_PublishesNothing(t *testing.T) {
	ns := managedTestNamespace()
	reconciler, fakeClient := setupReconciler(ns)
	reconciler.Grants = []config.ProjectGrant{
		{ServiceAccount: "d", Namespace: "c", ClusterRole: "a-b"},
		{ServiceAccount: "d", Namespace: "b-c", ClusterRole: "a"},
	}

	_, err := reconciler.Reconcile(context.Background(), ctrl.Request{
		NamespacedName: types.NamespacedName{Name: ns.Name},
	})

	require.Error(t, err)
	assert.Empty(t, reconciler.Publisher.(*testutils.MockPublisher).Published)
	var rbs rbacv1.RoleBindingList
	require.NoError(t, fakeClient.List(context.Background(), &rbs, client.InNamespace(ns.Name)))
	assert.Empty(t, rbs.Items)
}

func TestReconcile_GrantBindingDrift_PublishesNothing(t *testing.T) {
	ns := managedTestNamespace()
	drifted := projectGrantRoleBinding(ns, config.ProjectGrant{
		ServiceAccount: "aiwb", Namespace: "aiwb", ClusterRole: "aiwb-project",
	})
	drifted.Subjects[0].Name = "someone-else"
	reconciler, _ := setupReconciler(ns, drifted)
	reconciler.Grants = []config.ProjectGrant{
		{ServiceAccount: "aiwb", Namespace: "aiwb", ClusterRole: "aiwb-project"},
	}

	_, err := reconciler.Reconcile(context.Background(), ctrl.Request{
		NamespacedName: types.NamespacedName{Name: ns.Name},
	})

	require.Error(t, err)
	assert.Empty(t, reconciler.Publisher.(*testutils.MockPublisher).Published)
}

func TestReconcile_UnlabeledGrantBindingDrift_PublishesNothing(t *testing.T) {
	ns := managedTestNamespace()
	drifted := projectGrantRoleBinding(ns, config.ProjectGrant{
		ServiceAccount: "aiwb", Namespace: "aiwb", ClusterRole: "aiwb-project",
	})
	drifted.Labels = nil
	drifted.Finalizers = nil
	drifted.Subjects[0].Name = "someone-else"
	reconciler, _ := setupReconciler(ns, drifted)
	reconciler.Grants = []config.ProjectGrant{
		{ServiceAccount: "aiwb", Namespace: "aiwb", ClusterRole: "aiwb-project"},
	}

	_, err := reconciler.Reconcile(context.Background(), ctrl.Request{
		NamespacedName: types.NamespacedName{Name: ns.Name},
	})

	require.Error(t, err)
	assert.ErrorContains(t, err, "different role or subject")
	assert.Empty(t, reconciler.Publisher.(*testutils.MockPublisher).Published)
}

func TestReconcile_GrantBindingRoleDrift_PublishesNothing(t *testing.T) {
	ns := managedTestNamespace()
	drifted := projectGrantRoleBinding(ns, config.ProjectGrant{
		ServiceAccount: "aiwb", Namespace: "aiwb", ClusterRole: "aiwb-project",
	})
	drifted.RoleRef.Name = "cluster-admin"
	reconciler, _ := setupReconciler(ns, drifted)
	reconciler.Grants = []config.ProjectGrant{
		{ServiceAccount: "aiwb", Namespace: "aiwb", ClusterRole: "aiwb-project"},
	}

	_, err := reconciler.Reconcile(context.Background(), ctrl.Request{
		NamespacedName: types.NamespacedName{Name: ns.Name},
	})

	require.Error(t, err)
	assert.ErrorContains(t, err, "different role or subject")
	assert.Empty(t, reconciler.Publisher.(*testutils.MockPublisher).Published)
}

func TestReconcile_UnlabeledGrantBindingRoleDrift_PublishesNothing(t *testing.T) {
	ns := managedTestNamespace()
	drifted := projectGrantRoleBinding(ns, config.ProjectGrant{
		ServiceAccount: "aiwb", Namespace: "aiwb", ClusterRole: "aiwb-project",
	})
	drifted.Labels = nil
	drifted.Finalizers = nil
	drifted.RoleRef.Name = "cluster-admin"
	reconciler, _ := setupReconciler(ns, drifted)
	reconciler.Grants = []config.ProjectGrant{
		{ServiceAccount: "aiwb", Namespace: "aiwb", ClusterRole: "aiwb-project"},
	}

	_, err := reconciler.Reconcile(context.Background(), ctrl.Request{
		NamespacedName: types.NamespacedName{Name: ns.Name},
	})

	require.Error(t, err)
	assert.ErrorContains(t, err, "different role or subject")
	assert.Empty(t, reconciler.Publisher.(*testutils.MockPublisher).Published)
}

func TestReconcile_UnlabeledMatchingGrantBinding_IsLeftToItsOwner(t *testing.T) {
	ns := managedTestNamespace()
	existing := projectGrantRoleBinding(ns, config.ProjectGrant{
		ServiceAccount: "aiwb", Namespace: "aiwb", ClusterRole: "aiwb-project",
	})
	existing.Labels = nil
	existing.Finalizers = nil
	reconciler, fakeClient := setupReconciler(ns, existing)
	reconciler.Grants = []config.ProjectGrant{
		{ServiceAccount: "aiwb", Namespace: "aiwb", ClusterRole: "aiwb-project"},
	}

	_, err := reconciler.Reconcile(context.Background(), ctrl.Request{
		NamespacedName: types.NamespacedName{Name: ns.Name},
	})

	require.NoError(t, err)
	var current rbacv1.RoleBinding
	require.NoError(t, fakeClient.Get(context.Background(), types.NamespacedName{
		Namespace: ns.Name, Name: existing.Name,
	}, &current))
	assert.Empty(t, current.Labels)
	assert.Empty(t, current.Finalizers)
	assert.NotEmpty(t, reconciler.Publisher.(*testutils.MockPublisher).Published)
}

func TestReconcile_LabeledGrantBindingWithoutFinalizer_GetsItBack(t *testing.T) {
	ns := managedTestNamespace()
	existing := projectGrantRoleBinding(ns, config.ProjectGrant{
		ServiceAccount: "aiwb", Namespace: "aiwb", ClusterRole: "aiwb-project",
	})
	existing.Finalizers = nil
	reconciler, fakeClient := setupReconciler(ns, existing)
	reconciler.Grants = []config.ProjectGrant{
		{ServiceAccount: "aiwb", Namespace: "aiwb", ClusterRole: "aiwb-project"},
	}

	_, err := reconciler.Reconcile(context.Background(), ctrl.Request{
		NamespacedName: types.NamespacedName{Name: ns.Name},
	})

	require.NoError(t, err)
	var current rbacv1.RoleBinding
	require.NoError(t, fakeClient.Get(context.Background(), types.NamespacedName{
		Namespace: ns.Name, Name: existing.Name,
	}, &current))
	assert.Equal(t, []string{projectGrantFinalizer}, current.Finalizers,
		"without the finalizer the binding can vanish while workload finalizers are still pending")
}

func TestReconcile_LegacyProjectMemberBinding_IsNotValidated(t *testing.T) {
	ns := managedTestNamespace()
	legacy := projectMemberRoleBinding(ns)
	legacy.Subjects[0].Name = "oidc-renamed"
	reconciler, fakeClient := setupReconciler(ns, legacy)

	_, err := reconciler.Reconcile(context.Background(), ctrl.Request{
		NamespacedName: types.NamespacedName{Name: ns.Name},
	})

	require.NoError(t, err)
	var current rbacv1.RoleBinding
	require.NoError(t, fakeClient.Get(context.Background(), types.NamespacedName{
		Namespace: ns.Name, Name: legacy.Name,
	}, &current))
	assert.Equal(t, "oidc-renamed", current.Subjects[0].Name)
	assert.NotEmpty(t, reconciler.Publisher.(*testutils.MockPublisher).Published)
}

func TestReconcile_PruneLeavesUnlabelledBindings(t *testing.T) {
	ns := managedTestNamespace()
	member := projectMemberRoleBinding(ns)
	member.Annotations = map[string]string{"kept": "member"}
	admin := &rbacv1.RoleBinding{
		ObjectMeta: metav1.ObjectMeta{
			Name:        "admin-binding",
			Namespace:   ns.Name,
			Annotations: map[string]string{"kept": "admin"},
		},
		RoleRef: rbacv1.RoleRef{APIGroup: rbacv1.GroupName, Kind: clusterRoleKind, Name: "view"},
		Subjects: []rbacv1.Subject{{
			Kind: rbacv1.UserKind, Name: "someone", APIGroup: rbacv1.GroupName,
		}},
	}
	stale := projectGrantRoleBinding(ns, config.ProjectGrant{
		ServiceAccount: "old", Namespace: "aiwb", ClusterRole: "old-project",
	})
	reconciler, fakeClient := setupReconciler(ns, member, admin, stale)
	reconciler.Grants = []config.ProjectGrant{
		{ServiceAccount: "aiwb", Namespace: "aiwb", ClusterRole: "aiwb-project"},
	}

	_, err := reconciler.Reconcile(context.Background(), ctrl.Request{
		NamespacedName: types.NamespacedName{Name: ns.Name},
	})

	require.NoError(t, err)
	var kept rbacv1.RoleBinding
	require.NoError(t, fakeClient.Get(context.Background(), types.NamespacedName{
		Namespace: ns.Name, Name: member.Name,
	}, &kept))
	assert.Equal(t, "member", kept.Annotations["kept"])
	require.NoError(t, fakeClient.Get(context.Background(), types.NamespacedName{
		Namespace: ns.Name, Name: admin.Name,
	}, &kept))
	assert.Equal(t, "admin", kept.Annotations["kept"])
	assert.True(t, apierrors.IsNotFound(fakeClient.Get(context.Background(), types.NamespacedName{
		Namespace: ns.Name, Name: stale.Name,
	}, &rbacv1.RoleBinding{})))
}

func TestReconcile_RemovedGrant_DeletesBinding(t *testing.T) {
	ns := managedTestNamespace()
	stale := projectGrantRoleBinding(ns, config.ProjectGrant{
		ServiceAccount: "old", Namespace: "aiwb", ClusterRole: "old-project",
	})
	reconciler, fakeClient := setupReconciler(ns, stale)
	reconciler.Grants = []config.ProjectGrant{
		{ServiceAccount: "aiwb", Namespace: "aiwb", ClusterRole: "aiwb-project"},
	}

	_, err := reconciler.Reconcile(context.Background(), ctrl.Request{
		NamespacedName: types.NamespacedName{Name: ns.Name},
	})

	require.NoError(t, err)
	assert.True(t, apierrors.IsNotFound(fakeClient.Get(context.Background(), types.NamespacedName{
		Namespace: ns.Name, Name: stale.Name,
	}, &rbacv1.RoleBinding{})))
	require.NoError(t, fakeClient.Get(context.Background(), types.NamespacedName{
		Namespace: ns.Name, Name: "aiwb-project-aiwb-aiwb",
	}, &rbacv1.RoleBinding{}))
}

// finalizersRemaining sets the condition the namespace controller reports while objects in a
// terminating namespace still carry these finalizers, in its message format.
func finalizersRemaining(ns *corev1.Namespace, finalizers ...string) {
	entries := make([]string, 0, len(finalizers))
	for _, finalizer := range finalizers {
		entries = append(entries, finalizer+" in 1 resource instances")
	}
	ns.Status.Conditions = []corev1.NamespaceCondition{{
		Type:    corev1.NamespaceFinalizersRemaining,
		Status:  corev1.ConditionTrue,
		Reason:  "SomeFinalizersRemain",
		Message: "Some content in the namespace has finalizers remaining: " + strings.Join(entries, ", "),
	}}
}

func TestReconcile_Deletion_DrainsBeforeReleasingGrantBindings(t *testing.T) {
	now := metav1.Now()
	ns := managedTestNamespace()
	ns.Finalizers = []string{namespaceFinalizer}
	ns.DeletionTimestamp = &now
	finalizersRemaining(ns, projectGrantFinalizer)
	binding := projectGrantRoleBinding(ns, config.ProjectGrant{
		ServiceAccount: "aiwb", Namespace: "aiwb", ClusterRole: "aiwb-project",
	})
	reconciler, fakeClient := setupReconciler(ns, binding)

	drained := false
	reconciler.DrainNamespace = func(ctx context.Context, namespace string) error {
		drained = true
		assert.Empty(t, reconciler.Publisher.(*testutils.MockPublisher).Published)
		var current rbacv1.RoleBinding
		require.NoError(t, fakeClient.Get(ctx, types.NamespacedName{Namespace: ns.Name, Name: binding.Name}, &current))
		assert.Contains(t, current.Finalizers, projectGrantFinalizer)
		return nil
	}

	_, err := reconciler.Reconcile(context.Background(), ctrl.Request{
		NamespacedName: types.NamespacedName{Name: ns.Name},
	})

	require.NoError(t, err)
	assert.True(t, drained)
	var current rbacv1.RoleBinding
	require.NoError(t, fakeClient.Get(context.Background(), types.NamespacedName{
		Namespace: ns.Name, Name: binding.Name,
	}, &current))
	assert.NotContains(t, current.Finalizers, projectGrantFinalizer)
}

func terminatingProjectWithGrant(t *testing.T, conditions func(*corev1.Namespace)) (*NamespaceReconciler, client.Client, *rbacv1.RoleBinding) {
	t.Helper()
	now := metav1.Now()
	ns := managedTestNamespace()
	ns.Finalizers = []string{namespaceFinalizer}
	ns.DeletionTimestamp = &now
	if conditions != nil {
		conditions(ns)
	}
	binding := projectGrantRoleBinding(ns, config.ProjectGrant{
		ServiceAccount: "ai-gateway-discovery-sa", Namespace: "envoy-ai-gateway-system", ClusterRole: "ai-gateway-discovery-project",
	})
	reconciler, fakeClient := setupReconciler(ns, binding)
	reconciler.DrainNamespace = func(context.Context, string) error { return nil }
	return reconciler, fakeClient, binding
}

func grantHeld(t *testing.T, c client.Client, binding *rbacv1.RoleBinding) bool {
	t.Helper()
	var current rbacv1.RoleBinding
	require.NoError(t, c.Get(context.Background(), types.NamespacedName{Namespace: binding.Namespace, Name: binding.Name}, &current))
	return slices.Contains(current.Finalizers, projectGrantFinalizer)
}

func TestFinalizersOtherThanGrants_ReadsTheNamespaceControllersMessage(t *testing.T) {
	// Copied from a Kubernetes 1.34 namespace controller, with two objects held by different finalizers.
	ns := &corev1.Namespace{Status: corev1.NamespaceStatus{Conditions: []corev1.NamespaceCondition{{
		Type:   corev1.NamespaceFinalizersRemaining,
		Status: corev1.ConditionTrue,
		Message: "Some content in the namespace has finalizers remaining: " +
			"airm.silogen.ai/project-grant-finalizer in 1 resource instances, example.com/hold in 1 resource instances",
	}}}}
	assert.Equal(t, "example.com/hold", finalizersOtherThanGrants(ns))

	ns.Status.Conditions[0].Message = "Some content in the namespace has finalizers remaining: " +
		"airm.silogen.ai/project-grant-finalizer in 3 resource instances"
	assert.Empty(t, finalizersOtherThanGrants(ns))

	ns.Status.Conditions[0].Status = corev1.ConditionFalse
	assert.Empty(t, finalizersOtherThanGrants(ns))

	ns.Status.Conditions[0].Status = corev1.ConditionTrue
	ns.Status.Conditions[0].Message = "finalizers remaining, but not in the usual form"
	assert.Equal(t, ns.Status.Conditions[0].Message, finalizersOtherThanGrants(ns),
		"a message with no list still names whatever is holding the namespace")
}

func TestReconcile_Deletion_AnotherControllersFinalizer_KeepsItsGrant(t *testing.T) {
	reconciler, fakeClient, binding := terminatingProjectWithGrant(t, func(ns *corev1.Namespace) {
		finalizersRemaining(ns, "aigateway.eai.amd.com/cleanup", projectGrantFinalizer)
	})

	result, err := reconciler.Reconcile(context.Background(), ctrl.Request{NamespacedName: types.NamespacedName{Name: "test-namespace"}})

	require.NoError(t, err)
	assert.Equal(t, 5*time.Second, result.RequeueAfter)
	assert.True(t, grantHeld(t, fakeClient, binding), "the grant the other controller cleans up through was released")
	assert.Empty(t, reconciler.Publisher.(*testutils.MockPublisher).Published)
}

func TestReconcile_Deletion_BeforeTheNamespaceControllerReports_KeepsTheGrant(t *testing.T) {
	reconciler, fakeClient, binding := terminatingProjectWithGrant(t, nil)

	result, err := reconciler.Reconcile(context.Background(), ctrl.Request{NamespacedName: types.NamespacedName{Name: "test-namespace"}})

	require.NoError(t, err)
	assert.Equal(t, 5*time.Second, result.RequeueAfter)
	assert.True(t, grantHeld(t, fakeClient, binding))
}

func TestReconcile_Deletion_AfterTheGrantsAreReleased_FinishesWithoutDraining(t *testing.T) {
	reconciler, fakeClient, binding := terminatingProjectWithGrant(t, nil)
	var current rbacv1.RoleBinding
	require.NoError(t, fakeClient.Get(context.Background(), types.NamespacedName{Namespace: binding.Namespace, Name: binding.Name}, &current))
	require.NoError(t, agent.RemoveFinalizer(context.Background(), fakeClient, &current, projectGrantFinalizer))
	reconciler.DrainNamespace = func(context.Context, string) error {
		t.Error("drained after the grants that allow it were released")
		return errors.New("forbidden")
	}

	_, err := reconciler.Reconcile(context.Background(), ctrl.Request{NamespacedName: types.NamespacedName{Name: "test-namespace"}})

	require.NoError(t, err)
	require.Len(t, reconciler.Publisher.(*testutils.MockPublisher).Published, 1)
	var ns corev1.Namespace
	err = fakeClient.Get(context.Background(), types.NamespacedName{Name: "test-namespace"}, &ns)
	if err == nil {
		assert.NotContains(t, ns.Finalizers, namespaceFinalizer)
	}
}

func TestReconcile_NamespaceGone_PublishFails_KeepsTheWatch(t *testing.T) {
	reconciler, _ := setupReconciler()
	reconciler.Publisher = testutils.NewMockFailingPublisher(errors.New("broker unavailable"))
	restarted := false
	reconciler.Scope = NewWatchScope([]string{"deleted-project"}, func() { restarted = true })
	reconciler.Deletions = NewDeletionLog()

	_, err := reconciler.Reconcile(context.Background(), ctrl.Request{NamespacedName: types.NamespacedName{Name: "deleted-project"}})

	require.Error(t, err)
	assert.False(t, restarted, "the rebuilt manager could not retry the deletion notice")
	assert.Equal(t, []string{"deleted-project"}, owedNames(reconciler.Deletions))
}

func TestReconcile_Deletion_FinalizersStillPending_KeepsGrantBindings(t *testing.T) {
	now := metav1.Now()
	ns := managedTestNamespace()
	ns.Finalizers = []string{namespaceFinalizer}
	ns.DeletionTimestamp = &now
	binding := projectGrantRoleBinding(ns, config.ProjectGrant{
		ServiceAccount: "aiwb", Namespace: "aiwb", ClusterRole: "aiwb-project",
	})
	reconciler, fakeClient := setupReconciler(ns, binding)
	reconciler.DrainNamespace = func(context.Context, string) error {
		return agent.ErrFinalizersPending
	}

	result, err := reconciler.Reconcile(context.Background(), ctrl.Request{
		NamespacedName: types.NamespacedName{Name: ns.Name},
	})

	require.NoError(t, err)
	assert.Equal(t, time.Second, result.RequeueAfter)
	assert.Empty(t, reconciler.Publisher.(*testutils.MockPublisher).Published)
	var currentBinding rbacv1.RoleBinding
	require.NoError(t, fakeClient.Get(context.Background(), types.NamespacedName{
		Namespace: ns.Name, Name: binding.Name,
	}, &currentBinding))
	assert.Contains(t, currentBinding.Finalizers, projectGrantFinalizer)
}

func TestReconcile_Deletion_DrainFailureMixedWithPending_IsAnErrorNotAQuietRetry(t *testing.T) {
	now := metav1.Now()
	ns := managedTestNamespace()
	ns.Finalizers = []string{namespaceFinalizer}
	ns.DeletionTimestamp = &now
	binding := projectGrantRoleBinding(ns, config.ProjectGrant{
		ServiceAccount: "aiwb", Namespace: "aiwb", ClusterRole: "aiwb-project",
	})
	reconciler, fakeClient := setupReconciler(ns, binding)
	// What NamespaceDrainer.Drain returns when one kind is still pending and another failed.
	reconciler.DrainNamespace = func(context.Context, string) error {
		return errors.Join(agent.ErrFinalizersPending, errors.New("list secrets: forbidden"))
	}

	result, err := reconciler.Reconcile(context.Background(), ctrl.Request{NamespacedName: types.NamespacedName{Name: ns.Name}})

	require.Error(t, err, "a real failure was retried as if it were only a wait")
	assert.Zero(t, result.RequeueAfter)
	assert.True(t, grantHeld(t, fakeClient, binding))
}

func TestReconcile_Deletion_OnlyPendingFromEveryKind_WaitsAndRetries(t *testing.T) {
	now := metav1.Now()
	ns := managedTestNamespace()
	ns.Finalizers = []string{namespaceFinalizer}
	ns.DeletionTimestamp = &now
	binding := projectGrantRoleBinding(ns, config.ProjectGrant{
		ServiceAccount: "aiwb", Namespace: "aiwb", ClusterRole: "aiwb-project",
	})
	reconciler, fakeClient := setupReconciler(ns, binding)
	reconciler.DrainNamespace = func(context.Context, string) error {
		return errors.Join(agent.ErrFinalizersPending, agent.ErrFinalizersPending, nil)
	}

	result, err := reconciler.Reconcile(context.Background(), ctrl.Request{NamespacedName: types.NamespacedName{Name: ns.Name}})

	require.NoError(t, err)
	assert.Equal(t, time.Second, result.RequeueAfter)
	assert.True(t, grantHeld(t, fakeClient, binding))
}

func TestOnlyFinalizersPending(t *testing.T) {
	other := errors.New("forbidden")
	cases := map[string]struct {
		err  error
		want bool
	}{
		"nil":                       {nil, false},
		"a plain failure":           {other, false},
		"pending":                   {agent.ErrFinalizersPending, true},
		"wrapped pending":           {fmt.Errorf("strip: %w", agent.ErrFinalizersPending), true},
		"pending from every kind":   {errors.Join(agent.ErrFinalizersPending, agent.ErrFinalizersPending), true},
		"pending beside a failure":  {errors.Join(agent.ErrFinalizersPending, other), false},
		"failure beside pending":    {errors.Join(other, agent.ErrFinalizersPending), false},
		"nested pending and a fail": {errors.Join(errors.Join(agent.ErrFinalizersPending, other), agent.ErrFinalizersPending), false},
		"wrapped join with failure": {fmt.Errorf("drain: %w", errors.Join(agent.ErrFinalizersPending, other)), false},
		"wrapped join all pending":  {fmt.Errorf("drain: %w", errors.Join(agent.ErrFinalizersPending, agent.ErrFinalizersPending)), true},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			assert.Equal(t, tc.want, onlyFinalizersPending(tc.err))
		})
	}
}

func TestReconcile_Deletion_SetsPodSecurityBeforeTeardown(t *testing.T) {
	now := metav1.Now()
	ns := managedTestNamespace()
	ns.Labels[PodSecurityEnforceLabel] = "baseline"
	ns.Finalizers = []string{namespaceFinalizer}
	ns.DeletionTimestamp = &now
	finalizersRemaining(ns, "example.com/hold")
	binding := projectGrantRoleBinding(ns, config.ProjectGrant{
		ServiceAccount: "aiwb", Namespace: "aiwb", ClusterRole: "aiwb-project",
	})
	reconciler, fakeClient := setupReconciler(ns, binding)
	reconciler.PodSecurityLevel = "restricted"
	reconciler.DrainNamespace = func(context.Context, string) error { return nil }

	result, err := reconciler.Reconcile(context.Background(), ctrl.Request{
		NamespacedName: types.NamespacedName{Name: ns.Name},
	})

	require.NoError(t, err)
	assert.Equal(t, 5*time.Second, result.RequeueAfter)
	var updated corev1.Namespace
	require.NoError(t, fakeClient.Get(context.Background(), types.NamespacedName{Name: ns.Name}, &updated))
	assert.Equal(t, "restricted", updated.Labels[PodSecurityEnforceLabel])
	assert.Equal(t, []string{namespaceFinalizer}, updated.Finalizers)
}

func TestReconcile_Deletion_DrainError_KeepsFinalizersAndPublishesNothing(t *testing.T) {
	now := metav1.Now()
	ns := managedTestNamespace()
	ns.Finalizers = []string{namespaceFinalizer}
	ns.DeletionTimestamp = &now
	binding := projectGrantRoleBinding(ns, config.ProjectGrant{
		ServiceAccount: "aiwb", Namespace: "aiwb", ClusterRole: "aiwb-project",
	})
	reconciler, fakeClient := setupReconciler(ns, binding)
	reconciler.DrainNamespace = func(context.Context, string) error {
		return errors.New("drain failed")
	}

	_, err := reconciler.Reconcile(context.Background(), ctrl.Request{
		NamespacedName: types.NamespacedName{Name: ns.Name},
	})

	require.Error(t, err)
	assert.Empty(t, reconciler.Publisher.(*testutils.MockPublisher).Published)
	var current corev1.Namespace
	require.NoError(t, fakeClient.Get(context.Background(), types.NamespacedName{Name: ns.Name}, &current))
	assert.Contains(t, current.Finalizers, namespaceFinalizer)
	var currentBinding rbacv1.RoleBinding
	require.NoError(t, fakeClient.Get(context.Background(), types.NamespacedName{
		Namespace: ns.Name, Name: binding.Name,
	}, &currentBinding))
	assert.Contains(t, currentBinding.Finalizers, projectGrantFinalizer)
}

func TestReconcile_Deletion_ReleasesOtherGrantsBeforeItsOwn(t *testing.T) {
	now := metav1.Now()
	ns := managedTestNamespace()
	ns.Finalizers = []string{namespaceFinalizer}
	ns.DeletionTimestamp = &now
	finalizersRemaining(ns, projectGrantFinalizer)
	own := config.ProjectGrant{ServiceAccount: "airm-agent-sa", Namespace: "airm", ClusterRole: "airm-agent-project", Own: "true"}
	other := config.ProjectGrant{ServiceAccount: "aiwb", Namespace: "aiwb", ClusterRole: "aiwb-project"}
	ownBinding := projectGrantRoleBinding(ns, own)
	otherBinding := projectGrantRoleBinding(ns, other)

	failOther := true
	blocked := interceptor.Funcs{
		Patch: func(ctx context.Context, c client.WithWatch, obj client.Object, patch client.Patch, opts ...client.PatchOption) error {
			if rb, ok := obj.(*rbacv1.RoleBinding); ok && rb.Name == otherBinding.Name && failOther {
				return apierrors.NewConflict(rbacv1.Resource("rolebindings"), rb.Name, errors.New("conflict"))
			}
			return c.Patch(ctx, obj, patch, opts...)
		},
	}
	scheme := runtime.NewScheme()
	require.NoError(t, corev1.AddToScheme(scheme))
	require.NoError(t, rbacv1.AddToScheme(scheme))
	fakeClient := fake.NewClientBuilder().WithScheme(scheme).WithObjects(ns, ownBinding, otherBinding).WithInterceptorFuncs(blocked).Build()
	reconciler := &NamespaceReconciler{
		Client: fakeClient, Publisher: testutils.NewMockPublisher(),
		Grants: []config.ProjectGrant{own, other},
	}
	drains := 0
	reconciler.DrainNamespace = func(context.Context, string) error {
		drains++
		return nil
	}
	request := ctrl.Request{NamespacedName: types.NamespacedName{Name: ns.Name}}

	_, err := reconciler.Reconcile(context.Background(), request)

	require.Error(t, err)
	assert.Equal(t, 1, drains)
	assert.True(t, grantHeld(t, fakeClient, ownBinding), "the agent's own grant was released before the one that failed")
	assert.True(t, grantHeld(t, fakeClient, otherBinding))

	failOther = false
	_, err = reconciler.Reconcile(context.Background(), request)

	require.NoError(t, err)
	assert.Equal(t, 2, drains, "the retry could still read the namespace")
	assert.False(t, grantHeld(t, fakeClient, ownBinding))
	assert.False(t, grantHeld(t, fakeClient, otherBinding))
}

func TestReconcile_Deletion_OwnGrantAlreadyReleased_ReleasesTheRestWithoutDraining(t *testing.T) {
	now := metav1.Now()
	ns := managedTestNamespace()
	ns.Finalizers = []string{namespaceFinalizer}
	ns.DeletionTimestamp = &now
	finalizersRemaining(ns, projectGrantFinalizer)
	own := config.ProjectGrant{ServiceAccount: "airm-agent-sa", Namespace: "airm", ClusterRole: "airm-agent-project", Own: "true"}
	other := config.ProjectGrant{ServiceAccount: "aiwb", Namespace: "aiwb", ClusterRole: "aiwb-project"}
	ownBinding := projectGrantRoleBinding(ns, own)
	ownBinding.Finalizers = nil
	otherBinding := projectGrantRoleBinding(ns, other)
	reconciler, fakeClient := setupReconciler(ns, ownBinding, otherBinding)
	reconciler.Grants = []config.ProjectGrant{own, other}
	reconciler.DrainNamespace = func(context.Context, string) error {
		t.Error("drained a namespace whose own grant, and so its read access, is already gone")
		return errors.New("forbidden")
	}

	_, err := reconciler.Reconcile(context.Background(), ctrl.Request{NamespacedName: types.NamespacedName{Name: ns.Name}})

	require.NoError(t, err)
	assert.False(t, grantHeld(t, fakeClient, otherBinding))
}

func TestReconcile_Deletion_NamespaceOutsideEveryProject_ReadsNoGrantsAndDrainsNothing(t *testing.T) {
	now := metav1.Now()
	ns := &corev1.Namespace{
		ObjectMeta: metav1.ObjectMeta{
			Name: "kube-like", Finalizers: []string{namespaceFinalizer}, DeletionTimestamp: &now,
		},
	}
	grant := config.ProjectGrant{ServiceAccount: "aiwb", Namespace: "aiwb", ClusterRole: "aiwb-project"}
	// A binding that looks like a managed grant: reading grants here would find it held.
	binding := projectGrantRoleBinding(ns, grant)
	reconciler, fakeClient := setupReconciler(ns, binding)
	reconciler.Grants = []config.ProjectGrant{grant}
	reconciler.DrainNamespace = func(context.Context, string) error {
		t.Error("drained a namespace that is not a project")
		return errors.New("unexpected")
	}

	_, err := reconciler.Reconcile(context.Background(), ctrl.Request{NamespacedName: types.NamespacedName{Name: ns.Name}})

	require.NoError(t, err)
	assert.True(t, grantHeld(t, fakeClient, binding), "a binding in a namespace outside every project is not the agent's to release")
}

func TestReconcile_Deletion_OwnGrantReleased_ForeignFinalizerDoesNotBlockTheRest(t *testing.T) {
	now := metav1.Now()
	ns := managedTestNamespace()
	ns.Finalizers = []string{namespaceFinalizer}
	ns.DeletionTimestamp = &now
	finalizersRemaining(ns, "other.io/keep")
	own := config.ProjectGrant{ServiceAccount: "airm-agent-sa", Namespace: "airm", ClusterRole: "airm-agent-project", Own: "true"}
	other := config.ProjectGrant{ServiceAccount: "aiwb", Namespace: "aiwb", ClusterRole: "aiwb-project"}
	ownBinding := projectGrantRoleBinding(ns, own)
	ownBinding.Finalizers = nil
	otherBinding := projectGrantRoleBinding(ns, other)
	reconciler, fakeClient := setupReconciler(ns, ownBinding, otherBinding)
	reconciler.Grants = []config.ProjectGrant{own, other}

	result, err := reconciler.Reconcile(context.Background(), ctrl.Request{NamespacedName: types.NamespacedName{Name: ns.Name}})

	require.NoError(t, err)
	assert.Zero(t, result.RequeueAfter, "the agent's own grant is gone, so waiting can never see the foreign finalizer leave")
	assert.False(t, grantHeld(t, fakeClient, otherBinding), "the grants that remain are released instead of waited on")
}

func managedTestNamespace() *corev1.Namespace {
	return &corev1.Namespace{
		ObjectMeta: metav1.ObjectMeta{
			Name: "test-namespace",
			UID:  types.UID("test-uid"),
			Labels: map[string]string{
				agent.ProjectIDLabel: "project-123",
			},
		},
		Status: corev1.NamespaceStatus{Phase: corev1.NamespaceActive},
	}
}

func setupReconcilerWithInterceptor(ns *corev1.Namespace, funcs interceptor.Funcs) (*NamespaceReconciler, client.Client) {
	scheme := runtime.NewScheme()
	_ = corev1.AddToScheme(scheme)
	_ = rbacv1.AddToScheme(scheme)

	fakeClient := fake.NewClientBuilder().
		WithScheme(scheme).
		WithObjects(ns).
		WithInterceptorFuncs(funcs).
		Build()

	return &NamespaceReconciler{
		Client:    fakeClient,
		Publisher: testutils.NewMockPublisher(),
	}, fakeClient
}

func TestReconcile_PodSecurityPatchFailure_IsAnError(t *testing.T) {
	ns := managedTestNamespace()
	// With its finalizer already in place the reconcile makes no other Namespace patch, so the
	// error can only come from the pod security one. Otherwise the finalizer patch would fail
	// the same way and hide a swallowed pod security error.
	ns.Finalizers = []string{namespaceFinalizer}
	reconciler, _ := setupReconcilerWithInterceptor(ns, interceptor.Funcs{
		Patch: func(ctx context.Context, c client.WithWatch, obj client.Object, patch client.Patch, opts ...client.PatchOption) error {
			if _, ok := obj.(*corev1.Namespace); ok {
				return fmt.Errorf("conflict")
			}
			return c.Patch(ctx, obj, patch, opts...)
		},
	})
	reconciler.PodSecurityLevel = "baseline"

	_, err := reconciler.Reconcile(context.Background(), ctrl.Request{NamespacedName: types.NamespacedName{Name: ns.Name}})

	require.ErrorContains(t, err, "conflict")
	assert.Empty(t, reconciler.Publisher.(*testutils.MockPublisher).Published)
}

func TestReconcile_Deletion_UnreadableGrants_IsAnError(t *testing.T) {
	now := metav1.Now()
	ns := managedTestNamespace()
	ns.DeletionTimestamp = &now
	ns.Finalizers = []string{namespaceFinalizer}
	reconciler, _ := setupReconcilerWithInterceptor(ns, interceptor.Funcs{
		List: func(ctx context.Context, c client.WithWatch, list client.ObjectList, opts ...client.ListOption) error {
			if _, ok := list.(*rbacv1.RoleBindingList); ok {
				return fmt.Errorf("unavailable")
			}
			return c.List(ctx, list, opts...)
		},
	})
	reconciler.Grants = []config.ProjectGrant{
		{ServiceAccount: "airm-agent-sa", Namespace: "airm", ClusterRole: "airm-agent-project", Own: "true"},
	}

	_, err := reconciler.Reconcile(context.Background(), ctrl.Request{NamespacedName: types.NamespacedName{Name: ns.Name}})

	require.Error(t, err)
}

func TestReconcile_UnmanagedNamespace_CreatesNoRoleBindings(t *testing.T) {
	ns := &corev1.Namespace{
		ObjectMeta: metav1.ObjectMeta{Name: "kube-system"},
		Status:     corev1.NamespaceStatus{Phase: corev1.NamespaceActive},
	}

	reconciler, fakeClient := setupReconciler(ns)
	reconciler.Grants = []config.ProjectGrant{
		{ServiceAccount: "airm-agent-sa", Namespace: "airm", ClusterRole: "airm-agent-project"},
	}
	ctx := ctrl.LoggerInto(context.Background(), zap.New())

	_, err := reconciler.Reconcile(ctx, ctrl.Request{
		NamespacedName: types.NamespacedName{Name: "kube-system"},
	})
	require.NoError(t, err)

	var rbs rbacv1.RoleBindingList
	require.NoError(t, fakeClient.List(ctx, &rbs, client.InNamespace("kube-system")))
	assert.Empty(t, rbs.Items)
}

func TestReconcile_RoleBindingAlreadyExists(t *testing.T) {
	ns := &corev1.Namespace{
		ObjectMeta: metav1.ObjectMeta{
			Name: "test-namespace",
			UID:  types.UID("test-uid"),
			Labels: map[string]string{
				agent.ProjectIDLabel: "project-123",
			},
		},
		Status: corev1.NamespaceStatus{
			Phase: corev1.NamespaceActive,
		},
	}

	existingRB := &rbacv1.RoleBinding{
		ObjectMeta: metav1.ObjectMeta{
			Name:      "project-member-role-binding",
			Namespace: "test-namespace",
		},
		RoleRef: rbacv1.RoleRef{
			APIGroup: "rbac.authorization.k8s.io",
			Kind:     "ClusterRole",
			Name:     "existing-role",
		},
	}

	reconciler, fakeClient := setupReconciler(ns, existingRB)
	ctx := ctrl.LoggerInto(context.Background(), zap.New())

	result, err := reconciler.Reconcile(ctx, ctrl.Request{
		NamespacedName: types.NamespacedName{Name: "test-namespace"},
	})

	require.NoError(t, err)
	assert.Equal(t, ctrl.Result{}, result)

	// Check RoleBinding was NOT recreated
	var rb rbacv1.RoleBinding
	err = fakeClient.Get(ctx, types.NamespacedName{
		Namespace: "test-namespace",
		Name:      "project-member-role-binding",
	}, &rb)
	require.NoError(t, err)
	assert.Equal(t, "existing-role", rb.RoleRef.Name) // Still has original role
}

func TestReconcile_NamespaceWithExistingFinalizer(t *testing.T) {
	ns := &corev1.Namespace{
		ObjectMeta: metav1.ObjectMeta{
			Name:       "test-namespace",
			Finalizers: []string{namespaceFinalizer},
			Labels: map[string]string{
				agent.ProjectIDLabel: "project-123",
			},
		},
		Status: corev1.NamespaceStatus{
			Phase: corev1.NamespaceActive,
		},
	}

	reconciler, _ := setupReconciler(ns)
	ctx := ctrl.LoggerInto(context.Background(), zap.New())

	result, err := reconciler.Reconcile(ctx, ctrl.Request{
		NamespacedName: types.NamespacedName{Name: "test-namespace"},
	})

	require.NoError(t, err)
	assert.Equal(t, ctrl.Result{}, result)

	// Should still publish status
	mockPub := reconciler.Publisher.(*testutils.MockPublisher)
	require.Len(t, mockPub.Published, 1)
}

func TestReconcile_NamespaceBeingDeleted_RemovesFinalizer(t *testing.T) {
	now := metav1.Now()
	ns := &corev1.Namespace{
		ObjectMeta: metav1.ObjectMeta{
			Name:              "test-namespace",
			Finalizers:        []string{namespaceFinalizer},
			DeletionTimestamp: &now,
			Labels: map[string]string{
				agent.ProjectIDLabel: "project-123",
			},
		},
		Status: corev1.NamespaceStatus{
			Phase: corev1.NamespaceActive,
		},
	}

	reconciler, _ := setupReconciler(ns)
	ctx := ctrl.LoggerInto(context.Background(), zap.New())

	result, err := reconciler.Reconcile(ctx, ctrl.Request{
		NamespacedName: types.NamespacedName{Name: "test-namespace"},
	})

	require.NoError(t, err)
	assert.Equal(t, ctrl.Result{}, result)

	mockPub := reconciler.Publisher.(*testutils.MockPublisher)
	require.Len(t, mockPub.Published, 1)
	statusMsg, ok := mockPub.Published[0].(*ProjectNamespaceStatusMessage)
	require.True(t, ok)
	assert.Equal(t, NamespaceStatusTerminating, statusMsg.Status)
}

func TestReconcile_NamespaceDeleted(t *testing.T) {
	reconciler, _ := setupReconciler()
	ctx := ctrl.LoggerInto(context.Background(), zap.New())

	result, err := reconciler.Reconcile(ctx, ctrl.Request{
		NamespacedName: types.NamespacedName{Name: "test-namespace"},
	})

	require.NoError(t, err)
	assert.Equal(t, ctrl.Result{}, result)

	mockPub := reconciler.Publisher.(*testutils.MockPublisher)
	require.Len(t, mockPub.Published, 1)

	msg, ok := mockPub.Published[0].(*NamespaceDeletedMessage)
	require.True(t, ok)
	assert.Equal(t, msg.NamespaceName, "test-namespace")
}

func TestReconcile_UnmanagedNamespaceBeingDeleted(t *testing.T) {
	now := metav1.Now()
	ns := &corev1.Namespace{
		ObjectMeta: metav1.ObjectMeta{
			Name:              "test-namespace",
			Finalizers:        []string{namespaceFinalizer},
			DeletionTimestamp: &now,
		},
		Status: corev1.NamespaceStatus{
			Phase: corev1.NamespaceActive,
		},
	}

	reconciler, _ := setupReconciler(ns)
	ctx := ctrl.LoggerInto(context.Background(), zap.New())

	result, err := reconciler.Reconcile(ctx, ctrl.Request{
		NamespacedName: types.NamespacedName{Name: "test-namespace"},
	})

	require.NoError(t, err)
	assert.Equal(t, ctrl.Result{}, result)

	// Check unmanaged deletion status was published
	mockPub := reconciler.Publisher.(*testutils.MockPublisher)
	require.Len(t, mockPub.Published, 1)
	msg, ok := mockPub.Published[0].(*UnmanagedNamespaceMessage)
	require.True(t, ok)
	assert.Equal(t, NamespaceStatusTerminating, msg.NamespaceStatus)
}

func TestReconcile_NamespaceBeingDeleted_WithoutFinalizer(t *testing.T) {
	// Note: Fake client won't allow creating namespace with deletionTimestamp and no finalizers
	// So we test by creating it with finalizer, then calling reconcile
	now := metav1.Now()
	ns := &corev1.Namespace{
		ObjectMeta: metav1.ObjectMeta{
			Name:              "test-namespace",
			Finalizers:        []string{"some-other-finalizer"}, // Different finalizer
			DeletionTimestamp: &now,
			Labels: map[string]string{
				agent.ProjectIDLabel: "project-123",
			},
		},
	}

	reconciler, _ := setupReconciler(ns)
	ctx := ctrl.LoggerInto(context.Background(), zap.New())

	result, err := reconciler.Reconcile(ctx, ctrl.Request{
		NamespacedName: types.NamespacedName{Name: "test-namespace"},
	})

	require.NoError(t, err)
	assert.Equal(t, ctrl.Result{}, result)

	// Should not publish (our finalizer not present)
	mockPub := reconciler.Publisher.(*testutils.MockPublisher)
	assert.Len(t, mockPub.Published, 0)
}

func TestReconcile_PublishError_RequeuesForStatus(t *testing.T) {
	ns := &corev1.Namespace{
		ObjectMeta: metav1.ObjectMeta{
			Name: "test-namespace",
			Labels: map[string]string{
				agent.ProjectIDLabel: "project-123",
			},
		},
		Status: corev1.NamespaceStatus{
			Phase: corev1.NamespaceActive,
		},
	}

	reconciler, _ := setupReconciler(ns)
	mockPub := reconciler.Publisher.(*testutils.MockPublisher)
	mockPub.PublishError = errors.New("publish failed")

	ctx := ctrl.LoggerInto(context.Background(), zap.New())

	result, err := reconciler.Reconcile(ctx, ctrl.Request{
		NamespacedName: types.NamespacedName{Name: "test-namespace"},
	})

	require.Error(t, err)
	assert.Equal(t, ctrl.Result{}, result)
}

func TestReconcile_PublishError_RequeuesForDeletion(t *testing.T) {
	now := metav1.Now()
	ns := &corev1.Namespace{
		ObjectMeta: metav1.ObjectMeta{
			Name:              "test-namespace",
			Finalizers:        []string{namespaceFinalizer},
			DeletionTimestamp: &now,
			Labels: map[string]string{
				agent.ProjectIDLabel: "project-123",
			},
		},
	}

	reconciler, _ := setupReconciler(ns)
	mockPub := reconciler.Publisher.(*testutils.MockPublisher)
	mockPub.PublishError = errors.New("publish failed")

	ctx := ctrl.LoggerInto(context.Background(), zap.New())

	result, err := reconciler.Reconcile(ctx, ctrl.Request{
		NamespacedName: types.NamespacedName{Name: "test-namespace"},
	})

	require.Error(t, err)
	assert.Equal(t, ctrl.Result{}, result)

	// Verify publish was attempted
	assert.Len(t, mockPub.Published, 0) // No messages due to error
}

func TestReconcile_ManagedNamespace_PublishesGpuPreemption(t *testing.T) {
	policy := GpuPreemptionPolicyOnPressure
	ns := &corev1.Namespace{
		ObjectMeta: metav1.ObjectMeta{
			Name: "test-namespace",
			Labels: map[string]string{
				agent.ProjectIDLabel: "project-123",
			},
			Annotations: map[string]string{
				KaiwoGpuPreemptionEnabledKey:     "true",
				KaiwoGpuPreemptionThresholdKey:   "80",
				KaiwoGpuPreemptionGracePeriodKey: "30m",
				KaiwoGpuPreemptionPolicyKey:      string(policy),
			},
		},
		Status: corev1.NamespaceStatus{Phase: corev1.NamespaceActive},
	}

	reconciler, _ := setupReconciler(ns)
	ctx := ctrl.LoggerInto(context.Background(), zap.New())

	_, err := reconciler.Reconcile(ctx, ctrl.Request{
		NamespacedName: types.NamespacedName{Name: "test-namespace"},
	})
	require.NoError(t, err)

	mockPub := reconciler.Publisher.(*testutils.MockPublisher)
	require.Len(t, mockPub.Published, 1)
	msg, ok := mockPub.Published[0].(*ProjectNamespaceStatusMessage)
	require.True(t, ok)

	require.NotNil(t, msg.GpuPreemption)
	assert.True(t, msg.GpuPreemption.Enabled)
	require.NotNil(t, msg.GpuPreemption.Threshold)
	assert.Equal(t, 80, *msg.GpuPreemption.Threshold)
	require.NotNil(t, msg.GpuPreemption.GracePeriod)
	assert.Equal(t, 1800, *msg.GpuPreemption.GracePeriod)
	require.NotNil(t, msg.GpuPreemption.Policy)
	assert.Equal(t, policy, *msg.GpuPreemption.Policy)
}

func TestReconcile_ManagedNamespace_NoGpuAnnotations_PublishesDisabled(t *testing.T) {
	ns := &corev1.Namespace{
		ObjectMeta: metav1.ObjectMeta{
			Name: "test-namespace",
			Labels: map[string]string{
				agent.ProjectIDLabel: "project-123",
			},
		},
		Status: corev1.NamespaceStatus{Phase: corev1.NamespaceActive},
	}

	reconciler, _ := setupReconciler(ns)
	ctx := ctrl.LoggerInto(context.Background(), zap.New())

	_, err := reconciler.Reconcile(ctx, ctrl.Request{
		NamespacedName: types.NamespacedName{Name: "test-namespace"},
	})
	require.NoError(t, err)

	mockPub := reconciler.Publisher.(*testutils.MockPublisher)
	require.Len(t, mockPub.Published, 1)
	msg, ok := mockPub.Published[0].(*ProjectNamespaceStatusMessage)
	require.True(t, ok)

	require.NotNil(t, msg.GpuPreemption)
	assert.False(t, msg.GpuPreemption.Enabled)
	assert.Nil(t, msg.GpuPreemption.Threshold)
	assert.Nil(t, msg.GpuPreemption.GracePeriod)
	assert.Nil(t, msg.GpuPreemption.Policy)
}

func TestReconcile_DifferentPhases(t *testing.T) {
	tests := []struct {
		name           string
		phase          corev1.NamespacePhase
		expectedStatus NamespaceStatus
	}{
		{
			name:           "Active phase",
			phase:          corev1.NamespaceActive,
			expectedStatus: NamespaceStatusActive,
		},
		{
			name:           "Terminating phase",
			phase:          corev1.NamespaceTerminating,
			expectedStatus: NamespaceStatusTerminating,
		},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			ns := &corev1.Namespace{
				ObjectMeta: metav1.ObjectMeta{
					Name: "test-namespace",
					Labels: map[string]string{
						agent.ProjectIDLabel: "project-123",
					},
				},
				Status: corev1.NamespaceStatus{
					Phase: tt.phase,
				},
			}

			reconciler, _ := setupReconciler(ns)
			ctx := ctrl.LoggerInto(context.Background(), zap.New())

			result, err := reconciler.Reconcile(ctx, ctrl.Request{
				NamespacedName: types.NamespacedName{Name: "test-namespace"},
			})

			require.NoError(t, err)
			assert.Equal(t, ctrl.Result{}, result)

			mockPub := reconciler.Publisher.(*testutils.MockPublisher)
			require.Len(t, mockPub.Published, 1)
			msg, ok := mockPub.Published[0].(*ProjectNamespaceStatusMessage)
			require.True(t, ok)
			assert.Equal(t, tt.expectedStatus, msg.Status)
		})
	}
}

// recreateOnPublish records the namespace as live again while the deletion notice is in flight.
type recreateOnPublish struct {
	log  *DeletionLog
	name string
}

func (p *recreateOnPublish) Publish(context.Context, interface{}) error {
	p.log.Seen(p.name)
	return nil
}

func (p *recreateOnPublish) Connect(context.Context) error { return nil }
func (p *recreateOnPublish) Close() error                  { return nil }

func TestReconcile_Deletion_ARecreationDuringPublishIsNotErased(t *testing.T) {
	deletions := NewDeletionLog()
	reconciler, _ := setupReconciler()
	reconciler.Deletions = deletions
	reconciler.Publisher = &recreateOnPublish{log: deletions, name: "proj"}
	ctx := ctrl.LoggerInto(context.Background(), zap.New())

	_, err := reconciler.Reconcile(ctx, ctrl.Request{NamespacedName: types.NamespacedName{Name: "proj"}})

	require.NoError(t, err)
	// The generation was captured before the publish. The recreation during it has a newer one,
	// so acknowledging the deletion notice must leave the recreated namespace recorded.
	deletions.Observe(nil)
	assert.Equal(t, []string{"proj"}, owedNames(deletions))
}
