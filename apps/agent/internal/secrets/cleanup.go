// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

package secrets

import (
	"context"
	"errors"
	"fmt"

	"github.com/go-logr/logr"
	agent "github.com/silogen/agent/internal/common"
	"github.com/silogen/agent/internal/secrets/externalsecret"
	"github.com/silogen/agent/internal/secrets/k8ssecret"
	apimeta "k8s.io/apimachinery/pkg/api/meta"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"k8s.io/client-go/discovery/cached/memory"
	"k8s.io/client-go/dynamic"
	"k8s.io/client-go/kubernetes"
	"k8s.io/client-go/restmapper"
)

var knownSecretTypes = []struct {
	groupKind schema.GroupKind
	finalizer string
}{
	{k8ssecret.GroupKind, k8ssecret.Finalizer},
	{externalsecret.GroupKind, externalsecret.Finalizer},
}

// Cleanup strips secret-related finalizers from all AIRM-managed secrets.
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

// StripFinalizersInNamespace strips secret-related finalizers from secrets in one namespace.
func StripFinalizersInNamespace(
	ctx context.Context, mapper apimeta.RESTMapper, dynamicClient dynamic.Interface, log logr.Logger,
	namespace string, dryRun, onlyDeleting bool,
) error {
	var errs []error
	for _, st := range knownSecretTypes {
		mapping, err := mapper.RESTMapping(st.groupKind)
		if apimeta.IsNoMatchError(err) {
			log.Info("resource not installed, skipping", "groupKind", st.groupKind.String())
			continue
		}
		if err != nil {
			// A discovery failure is not proof the kind is absent. Reporting success would let
			// the drain release the grant bindings while objects of this kind keep finalizers.
			errs = append(errs, fmt.Errorf("map %s: %w", st.groupKind, err))
			continue
		}
		if err := agent.StripFinalizer(ctx, dynamicClient, log, dryRun, mapping.Resource, namespace, st.finalizer, onlyDeleting); err != nil {
			errs = append(errs, err)
		}
	}
	return errors.Join(errs...)
}
