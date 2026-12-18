// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

package namespaces

import (
	"context"
	"errors"

	"github.com/go-logr/logr"
	agent "github.com/silogen/agent/internal/common"
	"k8s.io/client-go/dynamic"
	"k8s.io/client-go/kubernetes"
)

// Cleanup strips the grant-binding finalizer from managed namespaces, then the namespace
// finalizer. Callers drain object finalizers first: a terminating namespace deletes a
// binding once its finalizer is gone, and that binding is the write access those objects need.
func Cleanup(ctx context.Context, clientset kubernetes.Interface, dynamicClient dynamic.Interface, log logr.Logger, dryRun bool) error {
	managed, err := agent.ListManagedNamespaceNames(ctx, clientset)
	if err != nil {
		return err
	}
	var errs []error
	for _, ns := range managed {
		if err := agent.StripFinalizer(ctx, dynamicClient, log, dryRun, roleBindingGVR, ns, projectGrantFinalizer, false); err != nil {
			errs = append(errs, err)
		}
	}
	if err := agent.StripFinalizer(ctx, dynamicClient, log, dryRun, namespaceGVR, "", namespaceFinalizer, false); err != nil {
		errs = append(errs, err)
	}
	return errors.Join(errs...)
}
