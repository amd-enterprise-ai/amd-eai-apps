// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

package workloads

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"

	"github.com/go-logr/logr"
	"github.com/google/uuid"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	apimeta "k8s.io/apimachinery/pkg/api/meta"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/client-go/discovery/cached/memory"
	"k8s.io/client-go/dynamic"
	"k8s.io/client-go/kubernetes"
	"k8s.io/client-go/restmapper"

	agent "github.com/silogen/agent/internal/common"
	"github.com/silogen/agent/internal/messaging"
	common "github.com/silogen/agent/internal/workloads/common"
)

type Handler struct {
	clientset     kubernetes.Interface
	dynamicClient dynamic.Interface
	publisher     messaging.MessagePublisher
	logger        logr.Logger
	mapper        apimeta.RESTMapper
}

func NewWorkloadHandler(clientset kubernetes.Interface, dynamicClient dynamic.Interface, publisher messaging.MessagePublisher, logger logr.Logger) *Handler {
	memCache := memory.NewMemCacheClient(clientset.Discovery())
	return &Handler{
		clientset:     clientset,
		dynamicClient: dynamicClient,
		publisher:     publisher,
		logger:        logger.WithName("workloads-handler"),
		mapper:        restmapper.NewDeferredDiscoveryRESTMapper(memCache),
	}
}

func (h *Handler) HandleCreate(ctx context.Context, msg *messaging.RawMessage) error {
	var createMsg common.WorkloadMessage
	if err := json.Unmarshal(msg.Payload, &createMsg); err != nil {
		return fmt.Errorf("failed to parse WorkloadMessage: %w", err)
	}

	if createMsg.Manifest == "" {
		return fmt.Errorf("workload manifest is required")
	}
	if createMsg.WorkloadID == "" {
		return fmt.Errorf("workload_id is required")
	}
	if _, err := uuid.Parse(createMsg.WorkloadID); err != nil {
		return fmt.Errorf("invalid workload_id: %w", err)
	}

	objs, err := common.DecodeYAMLDocuments(createMsg.Manifest)
	if err != nil {
		return fmt.Errorf("failed to parse workload manifest: %w", err)
	}

	for _, obj := range objs {
		if applyErr := common.ApplyObject(ctx, h.dynamicClient, h.mapper, obj); applyErr != nil {
			h.logger.Error(applyErr, "failed to apply workload object",
				"apiVersion", obj.GetAPIVersion(),
				"kind", obj.GetKind(),
				"namespace", obj.GetNamespace(),
				"name", obj.GetName(),
			)

			componentData, dataErr := common.ExtractComponentData(obj)
			if dataErr != nil {
				h.logger.Error(dataErr, "failed to extract component data for status publish",
					"apiVersion", obj.GetAPIVersion(),
					"kind", obj.GetKind(),
					"namespace", obj.GetNamespace(),
					"name", obj.GetName(),
				)
				continue
			}

			if pubErr := common.PublishStatusMessage(ctx, h.publisher, componentData, "CreateFailed", applyErr.Error()); pubErr != nil {
				h.logger.Error(pubErr, "failed to publish component status",
					"apiVersion", obj.GetAPIVersion(),
					"kind", obj.GetKind(),
					"namespace", obj.GetNamespace(),
					"name", obj.GetName(),
				)
			}
		}
	}

	return nil
}

func (h *Handler) HandleDelete(ctx context.Context, msg *messaging.RawMessage) error {
	deleteMsg, err := common.ParseDeleteWorkloadMessage(msg)
	if err != nil {
		return err
	}

	// Searching one namespace costs a request per resource kind, while searching every project
	// namespace grows with the number of projects and holds up the queue, so use the namespace
	// the message names whenever it has one.
	namespaces, err := h.namespacesToSearch(ctx, deleteMsg.Namespace)
	if err != nil {
		return err
	}

	labelSelector := common.WorkloadIDLabelSelector(deleteMsg.WorkloadID)
	deletedCount, err := DeleteKnownWorkloadComponents(
		ctx,
		h.dynamicClient,
		h.mapper,
		h.publisher,
		namespaces,
		labelSelector,
	)
	// An unsearchable namespace may still hold the workload, so reporting it deleted would
	// acknowledge a deletion that never ran. Failing makes the consumer deliver the message again.
	if err != nil {
		return fmt.Errorf("failed to search for workload %s: %w", deleteMsg.WorkloadID, err)
	}
	if deletedCount > 0 {
		return nil
	}

	reason := fmt.Sprintf("No resources found for deletion: %s", labelSelector)
	if pubErr := common.PublishWorkloadStatus(
		ctx,
		h.publisher,
		deleteMsg.WorkloadID,
		common.WorkloadStatusDeleted,
		reason,
	); pubErr != nil {
		h.logger.Error(pubErr, "failed to publish workload deleted status", "workload_id", deleteMsg.WorkloadID)
	}
	return nil
}

func (h *Handler) HandleUpdate(ctx context.Context, msg *messaging.RawMessage) error {
	return errors.New("update operation not supported")
}

// namespacesToSearch returns the project namespaces a deletion should look in. A namespace that
// is gone, terminating or not a project has nothing left to search: its grants are revoked or were
// never given, so listing there can only fail and, with one message handled at a time, would hold
// the queue behind a message that can never succeed. A failed read is returned as an error and retried.
func (h *Handler) namespacesToSearch(ctx context.Context, namespace string) ([]string, error) {
	if namespace == "" {
		// A failed lookup must not be read as "nothing to delete", which reports the workload gone.
		projects, listErr := h.clientset.CoreV1().Namespaces().List(ctx, metav1.ListOptions{LabelSelector: agent.ProjectIDLabel})
		if listErr != nil {
			return nil, fmt.Errorf("failed to list project namespaces: %w", listErr)
		}
		namespaces := make([]string, 0, len(projects.Items))
		for _, ns := range projects.Items {
			if ns.DeletionTimestamp == nil {
				namespaces = append(namespaces, ns.Name)
			}
		}
		return namespaces, nil
	}

	ns, getErr := h.clientset.CoreV1().Namespaces().Get(ctx, namespace, metav1.GetOptions{})
	if apierrors.IsNotFound(getErr) {
		return nil, nil
	}
	if getErr != nil {
		return nil, fmt.Errorf("failed to read project namespace %s: %w", namespace, getErr)
	}
	if ns.DeletionTimestamp != nil {
		return nil, nil
	}
	if _, isProject := ns.Labels[agent.ProjectIDLabel]; !isProject {
		return nil, nil
	}
	return []string{namespace}, nil
}
