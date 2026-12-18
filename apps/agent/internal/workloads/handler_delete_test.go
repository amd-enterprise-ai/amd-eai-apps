// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

package workloads

import (
	"context"
	"fmt"
	"testing"
	"time"

	"github.com/go-logr/logr"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/runtime/schema"
	dynamicfake "k8s.io/client-go/dynamic/fake"
	fakeclientset "k8s.io/client-go/kubernetes/fake"
	k8stesting "k8s.io/client-go/testing"

	agent "github.com/silogen/agent/internal/common"
	"github.com/silogen/agent/internal/messaging"
	common "github.com/silogen/agent/internal/workloads/common"
)

const deleteTestWorkloadID = "11111111-1111-1111-1111-111111111111"

func projectNamespace(name string) *corev1.Namespace {
	return &corev1.Namespace{ObjectMeta: metav1.ObjectMeta{
		Name:   name,
		Labels: map[string]string{agent.ProjectIDLabel: "44444444-4444-4444-4444-444444444444"},
	}}
}

func terminatingProjectNamespace(name string) *corev1.Namespace {
	ns := projectNamespace(name)
	now := metav1.NewTime(time.Now())
	ns.DeletionTimestamp = &now
	ns.Finalizers = []string{"kubernetes"}
	return ns
}

func configMapIn(namespace, name string, labeled bool) *unstructured.Unstructured {
	labels := map[string]interface{}{}
	if labeled {
		labels[common.WorkloadIDLabel] = deleteTestWorkloadID
		labels[common.ComponentIDLabel] = "22222222-2222-2222-2222-222222222222"
		labels[agent.ProjectIDLabel] = "44444444-4444-4444-4444-444444444444"
	}
	return &unstructured.Unstructured{Object: map[string]interface{}{
		"apiVersion": "v1",
		"kind":       common.KindConfigMap,
		"metadata":   map[string]interface{}{"name": name, "namespace": namespace, "labels": labels},
	}}
}

func configMapsOnly(t *testing.T) {
	t.Helper()
	orig := KnownComponentGroupKinds
	KnownComponentGroupKinds = []schema.GroupKind{{Group: "", Kind: common.KindConfigMap}}
	t.Cleanup(func() { KnownComponentGroupKinds = orig })
}

func newDeleteHandler(t *testing.T, clientset *fakeclientset.Clientset, objs ...runtime.Object) (*Handler, *dynamicfake.FakeDynamicClient, *mockPublisher) {
	t.Helper()
	gvr := schema.GroupVersionResource{Version: "v1", Resource: "configmaps"}
	dynamicClient := dynamicfake.NewSimpleDynamicClientWithCustomListKinds(runtime.NewScheme(),
		map[schema.GroupVersionResource]string{gvr: "ConfigMapList"}, objs...)
	pub := &mockPublisher{}
	return &Handler{
		clientset: clientset, dynamicClient: dynamicClient, publisher: pub,
		logger: logr.Discard(), mapper: configMapMapper(clientset),
	}, dynamicClient, pub
}

func deleteMessage(namespace string) *messaging.RawMessage {
	payload := `{"message_type":"delete_workload","workload_id":"` + deleteTestWorkloadID + `"`
	if namespace != "" {
		payload += `,"namespace":"` + namespace + `"`
	}
	return &messaging.RawMessage{Type: messaging.MessageTypeDeleteWorkload, Payload: []byte(payload + "}")}
}

func configMapNames(t *testing.T, client *dynamicfake.FakeDynamicClient, namespace string) []string {
	t.Helper()
	gvr := schema.GroupVersionResource{Version: "v1", Resource: "configmaps"}
	list, err := client.Resource(gvr).Namespace(namespace).List(context.Background(), metav1.ListOptions{})
	require.NoError(t, err)
	names := make([]string, 0, len(list.Items))
	for _, item := range list.Items {
		names = append(names, item.GetName())
	}
	return names
}

func TestWorkloadHandler_HandleDelete_NamedNamespaceDeletesOnlyThatNamespacesLabelledWorkload(t *testing.T) {
	configMapsOnly(t)
	clientset := fakeclientset.NewSimpleClientset(projectNamespace("proj"), projectNamespace("other"))
	h, dynamicClient, pub := newDeleteHandler(t, clientset,
		configMapIn("proj", "mine", true),
		configMapIn("proj", "unrelated", false),
		configMapIn("other", "same-workload-elsewhere", true),
	)

	require.NoError(t, h.HandleDelete(context.Background(), deleteMessage("proj")))

	assert.Equal(t, []string{"unrelated"}, configMapNames(t, dynamicClient, "proj"))
	assert.Equal(t, []string{"same-workload-elsewhere"}, configMapNames(t, dynamicClient, "other"),
		"a message that names a namespace must not reach into another project")
	assert.Empty(t, pub.published, "the controller reports the deletion once the object is gone, not the handler")
}

func TestWorkloadHandler_HandleDelete_WithoutANamespaceSearchesEveryProject(t *testing.T) {
	configMapsOnly(t)
	clientset := fakeclientset.NewSimpleClientset(projectNamespace("proj-a"), projectNamespace("proj-b"),
		&corev1.Namespace{ObjectMeta: metav1.ObjectMeta{Name: "kube-system"}})
	h, dynamicClient, _ := newDeleteHandler(t, clientset,
		configMapIn("proj-a", "a", true),
		configMapIn("proj-b", "b", true),
		configMapIn("proj-b", "unrelated", false),
		configMapIn("kube-system", "outside", true),
	)

	require.NoError(t, h.HandleDelete(context.Background(), deleteMessage("")))

	assert.Empty(t, configMapNames(t, dynamicClient, "proj-a"))
	assert.Equal(t, []string{"unrelated"}, configMapNames(t, dynamicClient, "proj-b"))
	assert.Equal(t, []string{"outside"}, configMapNames(t, dynamicClient, "kube-system"))
}

func TestWorkloadHandler_HandleDelete_TerminatingProjectIsNotSearchedAndReportedDeleted(t *testing.T) {
	for name, message := range map[string]*messaging.RawMessage{
		"named":  deleteMessage("going"),
		"legacy": deleteMessage(""),
	} {
		t.Run(name, func(t *testing.T) {
			configMapsOnly(t)
			clientset := fakeclientset.NewSimpleClientset(terminatingProjectNamespace("going"))
			h, dynamicClient, pub := newDeleteHandler(t, clientset, configMapIn("going", "mine", true))
			dynamicClient.PrependReactor("list", "configmaps", func(k8stesting.Action) (bool, runtime.Object, error) {
				t.Error("searched a namespace that is being deleted, where the grant may already be released")
				return false, nil, nil
			})

			require.NoError(t, h.HandleDelete(context.Background(), message))

			require.Len(t, pub.published, 1)
			status, ok := pub.published[0].(*common.WorkloadStatusMessage)
			require.True(t, ok)
			assert.Equal(t, common.WorkloadStatusDeleted, status.Status)
		})
	}
}

func TestWorkloadHandler_HandleDelete_UnreadableNamedNamespaceIsRetried(t *testing.T) {
	clientset := fakeclientset.NewSimpleClientset()
	clientset.PrependReactor("get", "namespaces", func(k8stesting.Action) (bool, runtime.Object, error) {
		return true, nil, fmt.Errorf("apiserver unavailable")
	})
	pub := &mockPublisher{}
	h := &Handler{clientset: clientset, publisher: pub, logger: logr.Discard(), mapper: newEmptyMapper()}

	err := h.HandleDelete(context.Background(), deleteMessage("proj"))

	require.Error(t, err, "a failed read must not be reported as the workload being deleted")
	assert.Empty(t, pub.published)
}

func TestWorkloadHandler_HandleDelete_NamespaceThatIsNotAProjectIsNotSearched(t *testing.T) {
	configMapsOnly(t)
	clientset := fakeclientset.NewSimpleClientset(&corev1.Namespace{ObjectMeta: metav1.ObjectMeta{Name: "kube-system"}})
	h, dynamicClient, pub := newDeleteHandler(t, clientset, configMapIn("kube-system", "outside", true))
	dynamicClient.PrependReactor("*", "configmaps", func(k8stesting.Action) (bool, runtime.Object, error) {
		t.Error("touched a namespace that is not a project; the agent holds no grant there")
		return false, nil, nil
	})

	require.NoError(t, h.HandleDelete(context.Background(), deleteMessage("kube-system")))

	require.Len(t, pub.published, 1)
}

func TestCleanup_TerminatingOnlyKeepsFinalizersOnObjectsThatAreNotDeleting(t *testing.T) {
	configMapsOnly(t)
	const finalizer = common.WorkloadFinalizer
	now := metav1.NewTime(time.Now())

	deleting := configMapIn("going", "deleting", true)
	deleting.SetFinalizers([]string{finalizer})
	deleting.SetDeletionTimestamp(&now)
	live := configMapIn("going", "live", true)
	live.SetFinalizers([]string{finalizer})
	inLiveProject := configMapIn("alive", "untouched", true)
	inLiveProject.SetFinalizers([]string{finalizer})

	clientset := fakeclientset.NewSimpleClientset(terminatingProjectNamespace("going"), projectNamespace("alive"))
	_, dynamicClient, _ := newDeleteHandler(t, clientset, deleting, live, inLiveProject)
	gvr := schema.GroupVersionResource{Version: "v1", Resource: "configmaps"}

	err := Cleanup(agent.WithTerminatingOnly(context.Background()), clientset, dynamicClient, logr.Discard(), false)

	require.ErrorIs(t, err, agent.ErrFinalizersPending, "an object that is not deleting yet has to be retried, not given up on")
	finalizersOf := func(namespace, name string) []string {
		got, getErr := dynamicClient.Resource(gvr).Namespace(namespace).Get(context.Background(), name, metav1.GetOptions{})
		require.NoError(t, getErr)
		return got.GetFinalizers()
	}
	assert.Empty(t, finalizersOf("going", "deleting"))
	assert.Equal(t, []string{finalizer}, finalizersOf("going", "live"), "a live agent would re-add it, so it must not be stripped")
	assert.Equal(t, []string{finalizer}, finalizersOf("alive", "untouched"), "a project that is not being deleted is out of scope")
}
