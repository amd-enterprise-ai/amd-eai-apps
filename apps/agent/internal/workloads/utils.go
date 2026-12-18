// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

package workloads

import (
	"context"
	"errors"
	"fmt"

	"github.com/silogen/agent/internal/messaging"
	common "github.com/silogen/agent/internal/workloads/common"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	apimeta "k8s.io/apimachinery/pkg/api/meta"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/client-go/dynamic"
)

// DeleteKnownWorkloadComponents deletes workload components matching the label selector in the
// given namespaces and returns how many matched. The agent can only read inside project
// namespaces, so it searches the ones it is given rather than the whole cluster.
//
// - It skips resource kinds that are not installed. Any other discovery failure is returned.
// - It only deletes namespaced resources.
// - It publishes a "DeleteFailed" component status message if a deletion call fails (excluding NotFound).
// - It returns an error when a namespace cannot be searched, such as before the agent's grant on
// it exists. A count of zero is then not proof that the workload is gone, so the caller has to retry.
func DeleteKnownWorkloadComponents(
	ctx context.Context,
	dynamicClient dynamic.Interface,
	mapper apimeta.RESTMapper,
	publisher messaging.MessagePublisher,
	namespaces []string,
	labelSelector string,
) (int, error) {
	if len(namespaces) == 0 {
		return 0, nil
	}

	deletedCount := 0
	var errs []error

	for _, gk := range KnownComponentGroupKinds {
		mapping, err := mapper.RESTMapping(gk, "")
		if apimeta.IsNoMatchError(err) {
			continue
		}
		if err != nil {
			// A discovery failure is not proof the kind is absent. A count of zero would
			// publish the workload as deleted while its objects may still be there.
			errs = append(errs, fmt.Errorf("map %s: %w", gk, err))
			continue
		}
		if mapping.Scope.Name() != apimeta.RESTScopeNameNamespace {
			continue
		}

		res := dynamicClient.Resource(mapping.Resource)
		for _, namespace := range namespaces {
			count, err := deleteMatching(ctx, res, publisher, namespace, labelSelector)
			deletedCount += count
			if err != nil {
				errs = append(errs, fmt.Errorf("list %s in %s: %w", mapping.Resource.Resource, namespace, err))
			}
		}
	}

	return deletedCount, errors.Join(errs...)
}

func deleteMatching(
	ctx context.Context,
	res dynamic.NamespaceableResourceInterface,
	publisher messaging.MessagePublisher,
	namespace string,
	labelSelector string,
) (int, error) {
	deletedCount := 0
	list, err := res.Namespace(namespace).List(ctx, metav1.ListOptions{LabelSelector: labelSelector})
	if err != nil {
		if apierrors.IsNotFound(err) {
			return 0, nil
		}
		return 0, err
	}

	for i := range list.Items {
		item := &list.Items[i]
		name := item.GetName()

		deletedCount++
		propagationPolicy := metav1.DeletePropagationForeground
		delErr := res.Namespace(namespace).Delete(ctx, name, metav1.DeleteOptions{
			PropagationPolicy: &propagationPolicy,
		})
		if delErr != nil && !apierrors.IsNotFound(delErr) {
			componentData, err := common.ExtractComponentData(item)
			if err != nil {
				continue
			}

			if pubErr := common.PublishStatusMessage(ctx, publisher, componentData, "DeleteFailed", delErr.Error()); pubErr != nil {
				_ = pubErr
			}
		}
	}

	return deletedCount, nil
}
