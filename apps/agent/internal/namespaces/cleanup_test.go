// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

package namespaces

import (
	"context"
	"errors"
	"testing"

	agent "github.com/silogen/agent/internal/common"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/labels"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/runtime/schema"
	dynamicfake "k8s.io/client-go/dynamic/fake"
	fakeclientset "k8s.io/client-go/kubernetes/fake"
	k8stesting "k8s.io/client-go/testing"
	"sigs.k8s.io/controller-runtime/pkg/log/zap"
)

func TestCleanup_AFailedNamespaceListStripsNothing(t *testing.T) {
	namespace := &unstructured.Unstructured{Object: map[string]interface{}{
		"apiVersion": "v1", "kind": "Namespace",
		"metadata": map[string]interface{}{
			"name": "proj", "finalizers": []interface{}{namespaceFinalizer},
		},
	}}
	dynamicClient := dynamicfake.NewSimpleDynamicClientWithCustomListKinds(runtime.NewScheme(),
		map[schema.GroupVersionResource]string{namespaceGVR: "NamespaceList"}, namespace)
	clientset := fakeclientset.NewSimpleClientset()
	clientset.PrependReactor("list", "namespaces", func(k8stesting.Action) (bool, runtime.Object, error) {
		return true, nil, errors.New("unavailable")
	})

	err := Cleanup(context.Background(), clientset, dynamicClient, zap.New(), false)

	require.Error(t, err)
	kept, getErr := dynamicClient.Resource(namespaceGVR).Get(context.Background(), "proj", metav1.GetOptions{})
	require.NoError(t, getErr)
	assert.Equal(t, []string{namespaceFinalizer}, kept.GetFinalizers())
}

func TestCleanup_AFailedGrantStripStillStripsTheNamespaceFinalizer(t *testing.T) {
	namespace := &unstructured.Unstructured{Object: map[string]interface{}{
		"apiVersion": "v1", "kind": "Namespace",
		"metadata": map[string]interface{}{
			"name": "proj", "finalizers": []interface{}{namespaceFinalizer},
		},
	}}
	binding := &unstructured.Unstructured{Object: map[string]interface{}{
		"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "RoleBinding",
		"metadata": map[string]interface{}{
			"name": "grant", "namespace": "proj", "finalizers": []interface{}{projectGrantFinalizer},
		},
	}}
	dynamicClient := dynamicfake.NewSimpleDynamicClientWithCustomListKinds(runtime.NewScheme(),
		map[schema.GroupVersionResource]string{namespaceGVR: "NamespaceList", roleBindingGVR: "RoleBindingList"},
		namespace, binding)
	dynamicClient.PrependReactor("list", "rolebindings", func(k8stesting.Action) (bool, runtime.Object, error) {
		return true, nil, errors.New("forbidden")
	})
	clientset := fakeclientset.NewSimpleClientset(&corev1.Namespace{ObjectMeta: metav1.ObjectMeta{
		Name: "proj", Labels: map[string]string{agent.ProjectIDLabel: "project-1"},
	}})

	err := Cleanup(context.Background(), clientset, dynamicClient, zap.New(), false)

	require.Error(t, err)
	kept, getErr := dynamicClient.Resource(namespaceGVR).Get(context.Background(), "proj", metav1.GetOptions{})
	require.NoError(t, getErr)
	assert.Empty(t, kept.GetFinalizers(), "the namespace finalizer is stripped even when a grant binding cannot be")
}

func TestCleanup_StripsNamespaceFinalizer(t *testing.T) {
	scheme := runtime.NewScheme()

	ns := &unstructured.Unstructured{
		Object: map[string]interface{}{
			"apiVersion": "v1",
			"kind":       "Namespace",
			"metadata": map[string]interface{}{
				"name":       "test-ns",
				"finalizers": []interface{}{namespaceFinalizer},
			},
		},
	}

	dynamicClient := dynamicfake.NewSimpleDynamicClientWithCustomListKinds(scheme,
		map[schema.GroupVersionResource]string{
			namespaceGVR: "NamespaceList",
		},
		ns,
	)
	clientset := fakeclientset.NewSimpleClientset()
	log := zap.New()

	err := Cleanup(context.Background(), clientset, dynamicClient, log, false)
	require.NoError(t, err)

	updated, err := dynamicClient.Resource(namespaceGVR).Get(context.Background(), "test-ns", metav1.GetOptions{})
	require.NoError(t, err)
	assert.Empty(t, updated.GetFinalizers())
}

func TestCleanup_SkipsNamespaceWithoutFinalizer(t *testing.T) {
	scheme := runtime.NewScheme()

	ns := &unstructured.Unstructured{
		Object: map[string]interface{}{
			"apiVersion": "v1",
			"kind":       "Namespace",
			"metadata": map[string]interface{}{
				"name": "test-ns",
			},
		},
	}

	dynamicClient := dynamicfake.NewSimpleDynamicClientWithCustomListKinds(scheme,
		map[schema.GroupVersionResource]string{
			namespaceGVR: "NamespaceList",
		},
		ns,
	)
	clientset := fakeclientset.NewSimpleClientset()
	log := zap.New()

	err := Cleanup(context.Background(), clientset, dynamicClient, log, false)
	require.NoError(t, err)

	updated, err := dynamicClient.Resource(namespaceGVR).Get(context.Background(), "test-ns", metav1.GetOptions{})
	require.NoError(t, err)
	assert.Empty(t, updated.GetFinalizers())
}

func TestCleanup_DryRunDoesNotStrip(t *testing.T) {
	scheme := runtime.NewScheme()

	ns := &unstructured.Unstructured{
		Object: map[string]interface{}{
			"apiVersion": "v1",
			"kind":       "Namespace",
			"metadata": map[string]interface{}{
				"name":       "test-ns",
				"finalizers": []interface{}{namespaceFinalizer},
			},
		},
	}

	dynamicClient := dynamicfake.NewSimpleDynamicClientWithCustomListKinds(scheme,
		map[schema.GroupVersionResource]string{
			namespaceGVR: "NamespaceList",
		},
		ns,
	)
	clientset := fakeclientset.NewSimpleClientset()
	log := zap.New()

	err := Cleanup(context.Background(), clientset, dynamicClient, log, true)
	require.NoError(t, err)

	updated, err := dynamicClient.Resource(namespaceGVR).Get(context.Background(), "test-ns", metav1.GetOptions{})
	require.NoError(t, err)
	assert.Equal(t, []string{namespaceFinalizer}, updated.GetFinalizers())
}

func TestCleanup_PreservesOtherFinalizers(t *testing.T) {
	scheme := runtime.NewScheme()

	otherFinalizer := "other.io/keep-me"
	ns := &unstructured.Unstructured{
		Object: map[string]interface{}{
			"apiVersion": "v1",
			"kind":       "Namespace",
			"metadata": map[string]interface{}{
				"name":       "test-ns",
				"finalizers": []interface{}{namespaceFinalizer, otherFinalizer},
			},
		},
	}

	dynamicClient := dynamicfake.NewSimpleDynamicClientWithCustomListKinds(scheme,
		map[schema.GroupVersionResource]string{
			namespaceGVR: "NamespaceList",
		},
		ns,
	)
	clientset := fakeclientset.NewSimpleClientset()
	log := zap.New()

	err := Cleanup(context.Background(), clientset, dynamicClient, log, false)
	require.NoError(t, err)

	updated, err := dynamicClient.Resource(namespaceGVR).Get(context.Background(), "test-ns", metav1.GetOptions{})
	require.NoError(t, err)
	assert.Equal(t, []string{otherFinalizer}, updated.GetFinalizers())
}

func TestCleanup_NoNamespaces(t *testing.T) {
	scheme := runtime.NewScheme()

	dynamicClient := dynamicfake.NewSimpleDynamicClientWithCustomListKinds(scheme,
		map[schema.GroupVersionResource]string{
			namespaceGVR: "NamespaceList",
		},
	)
	clientset := fakeclientset.NewSimpleClientset()
	log := zap.New()

	err := Cleanup(context.Background(), clientset, dynamicClient, log, false)
	require.NoError(t, err)
}

func TestCleanup_StripsGrantBindingFinalizer(t *testing.T) {
	scheme := runtime.NewScheme()
	binding := &unstructured.Unstructured{
		Object: map[string]interface{}{
			"apiVersion": "rbac.authorization.k8s.io/v1",
			"kind":       "RoleBinding",
			"metadata": map[string]interface{}{
				"name":       "aiwb-project-aiwb-aiwb",
				"namespace":  "proj",
				"finalizers": []interface{}{projectGrantFinalizer, "other.io/keep"},
			},
		},
	}
	untouched := binding.DeepCopy()
	untouched.SetNamespace("kube-system")
	untouched.SetName("left-alone")

	dynamicClient := dynamicfake.NewSimpleDynamicClientWithCustomListKinds(scheme,
		map[schema.GroupVersionResource]string{
			namespaceGVR:   "NamespaceList",
			roleBindingGVR: "RoleBindingList",
		},
		binding, untouched,
	)
	clientset := fakeclientset.NewSimpleClientset(
		&corev1.Namespace{ObjectMeta: metav1.ObjectMeta{
			Name: "proj", Labels: map[string]string{agent.ProjectIDLabel: "project-1"},
		}},
		// Present, and unlabeled, so dropping the project selector would clean it too.
		&corev1.Namespace{ObjectMeta: metav1.ObjectMeta{Name: "kube-system"}},
	)
	clientset.PrependReactor("list", "namespaces", func(action k8stesting.Action) (bool, runtime.Object, error) {
		return namespacesMatchingSelector(clientset, action)
	})
	log := zap.New()

	err := Cleanup(context.Background(), clientset, dynamicClient, log, false)
	require.NoError(t, err)

	updated, err := dynamicClient.Resource(roleBindingGVR).Namespace("proj").Get(
		context.Background(), "aiwb-project-aiwb-aiwb", metav1.GetOptions{},
	)
	require.NoError(t, err)
	assert.Equal(t, []string{"other.io/keep"}, updated.GetFinalizers())

	left, err := dynamicClient.Resource(roleBindingGVR).Namespace("kube-system").Get(
		context.Background(), "left-alone", metav1.GetOptions{},
	)
	require.NoError(t, err)
	assert.Equal(t, []string{projectGrantFinalizer, "other.io/keep"}, left.GetFinalizers())
}

func TestCleanup_GrantBindingDryRun(t *testing.T) {
	scheme := runtime.NewScheme()
	binding := &unstructured.Unstructured{
		Object: map[string]interface{}{
			"apiVersion": "rbac.authorization.k8s.io/v1",
			"kind":       "RoleBinding",
			"metadata": map[string]interface{}{
				"name":       "aiwb-project-aiwb-aiwb",
				"namespace":  "proj",
				"finalizers": []interface{}{projectGrantFinalizer},
			},
		},
	}
	dynamicClient := dynamicfake.NewSimpleDynamicClientWithCustomListKinds(scheme,
		map[schema.GroupVersionResource]string{
			namespaceGVR:   "NamespaceList",
			roleBindingGVR: "RoleBindingList",
		},
		binding,
	)
	clientset := fakeclientset.NewSimpleClientset(&corev1.Namespace{
		ObjectMeta: metav1.ObjectMeta{
			Name:   "proj",
			Labels: map[string]string{agent.ProjectIDLabel: "project-1"},
		},
	})

	err := Cleanup(context.Background(), clientset, dynamicClient, zap.New(), true)
	require.NoError(t, err)

	updated, err := dynamicClient.Resource(roleBindingGVR).Namespace("proj").Get(
		context.Background(), "aiwb-project-aiwb-aiwb", metav1.GetOptions{},
	)
	require.NoError(t, err)
	assert.Equal(t, []string{projectGrantFinalizer}, updated.GetFinalizers())
}

func TestCleanup_UsesCorrectFinalizerAndGVR(t *testing.T) {
	assert.Equal(t, "airm.silogen.ai/namespace-finalizer", namespaceFinalizer)
	assert.Equal(t, "v1", namespaceGVR.Version)
	assert.Equal(t, "namespaces", namespaceGVR.Resource)
	assert.Equal(t, agent.ProjectIDLabel, "airm.silogen.ai/project-id")
}

// namespacesMatchingSelector applies the label selector the list asked for. The fake client does not.
func namespacesMatchingSelector(clientset *fakeclientset.Clientset, action k8stesting.Action) (bool, runtime.Object, error) {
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
