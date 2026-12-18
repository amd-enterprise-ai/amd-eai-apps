// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

package workloads

import (
	"context"
	"errors"
	"fmt"

	"github.com/go-logr/logr"
	agent "github.com/silogen/agent/internal/common"
	common "github.com/silogen/agent/internal/workloads/common"
	apimeta "k8s.io/apimachinery/pkg/api/meta"
	"k8s.io/client-go/discovery/cached/memory"
	"k8s.io/client-go/dynamic"
	"k8s.io/client-go/kubernetes"
	"k8s.io/client-go/restmapper"
)

// Cleanup strips the workload finalizer from all workload resources in AIRM-managed namespaces.
func Cleanup(ctx context.Context, clientset kubernetes.Interface, dynamicClient dynamic.Interface, log logr.Logger, dryRun bool) error {
	mapper := restmapper.NewDeferredDiscoveryRESTMapper(
		memory.NewMemCacheClient(clientset.Discovery()),
	)

	namespaces, err := agent.ListManagedNamespaceNames(ctx, clientset)
	if err != nil {
		return err
	}

	// A terminating-only run shares its namespaces with a live agent, which re-adds a finalizer
	// to any object that is not yet deleting, so those objects have to be left for a retry.
	onlyDeleting := agent.TerminatingOnly(ctx)
	var errs []error
	for _, ns := range namespaces {
		if err := StripFinalizersInNamespace(ctx, mapper, dynamicClient, log, ns, dryRun, onlyDeleting); err != nil {
			errs = append(errs, err)
		}
	}
	return errors.Join(errs...)
}

// StripFinalizersInNamespace strips the workload finalizer from workload resources in one namespace.
func StripFinalizersInNamespace(
	ctx context.Context, mapper apimeta.RESTMapper, dynamicClient dynamic.Interface, log logr.Logger,
	namespace string, dryRun, onlyDeleting bool,
) error {
	var errs []error
	for _, gk := range KnownComponentGroupKinds {
		mapping, err := mapper.RESTMapping(gk, "")
		if apimeta.IsNoMatchError(err) {
			log.Info("resource not installed, skipping", "groupKind", gk.String())
			continue
		}
		if err != nil {
			// A discovery failure is not proof the kind is absent. Reporting success would let
			// the drain release the grant bindings while objects of this kind keep finalizers.
			errs = append(errs, fmt.Errorf("map %s: %w", gk, err))
			continue
		}
		if mapping.Scope.Name() != apimeta.RESTScopeNameNamespace {
			continue
		}
		if err := agent.StripFinalizer(ctx, dynamicClient, log, dryRun, mapping.Resource, namespace, common.WorkloadFinalizer, onlyDeleting); err != nil {
			errs = append(errs, err)
		}
	}
	return errors.Join(errs...)
}
