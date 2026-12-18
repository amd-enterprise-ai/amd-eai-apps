// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

package configmap

import (
	"context"
	"errors"

	"github.com/go-logr/logr"
	agent "github.com/silogen/agent/internal/common"
	"k8s.io/client-go/dynamic"
	"k8s.io/client-go/kubernetes"
)

// Cleanup strips the storage configmap finalizer from AIRM storage configmaps in managed namespaces.
func Cleanup(ctx context.Context, clientset kubernetes.Interface, dynamicClient dynamic.Interface, log logr.Logger, dryRun bool) error {
	namespaces, err := agent.ListManagedNamespaceNames(ctx, clientset)
	if err != nil {
		return err
	}
	// A terminating-only run shares its namespaces with a live agent, which re-adds a finalizer
	// to any object that is not yet deleting, so those objects have to be left for a retry.
	onlyDeleting := agent.TerminatingOnly(ctx)
	var errs []error
	for _, ns := range namespaces {
		if err := StripFinalizersInNamespace(ctx, dynamicClient, log, ns, dryRun, onlyDeleting); err != nil {
			errs = append(errs, err)
		}
	}
	return errors.Join(errs...)
}

// StripFinalizersInNamespace strips the storage configmap finalizer from configmaps in one namespace.
func StripFinalizersInNamespace(
	ctx context.Context, dynamicClient dynamic.Interface, log logr.Logger, namespace string, dryRun, onlyDeleting bool,
) error {
	return agent.StripFinalizer(ctx, dynamicClient, log, dryRun, configMapGVR, namespace, ConfigMapFinalizer, onlyDeleting)
}
