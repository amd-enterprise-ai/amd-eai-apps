// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

package namespaces

import (
	"context"
	"errors"

	"github.com/go-logr/logr"
	"github.com/silogen/agent/internal/secrets"
	storageconfigmap "github.com/silogen/agent/internal/storages/configmap"
	"github.com/silogen/agent/internal/workloads"
	"k8s.io/client-go/discovery/cached/memory"
	"k8s.io/client-go/dynamic"
	"k8s.io/client-go/kubernetes"
	"k8s.io/client-go/restmapper"
)

// NamespaceDrainer strips the finalizers the agent adds to objects in a project namespace.
// Namespace deletion removes the RoleBindings that grant the agent write access, so the
// finalizers have to come off while those bindings still exist.
type NamespaceDrainer struct {
	clientset kubernetes.Interface
	dynamic   dynamic.Interface
	log       logr.Logger
}

// NewNamespaceDrainer builds a drainer from the agent's Kubernetes clients.
func NewNamespaceDrainer(clientset kubernetes.Interface, dynamicClient dynamic.Interface, log logr.Logger) *NamespaceDrainer {
	return &NamespaceDrainer{clientset: clientset, dynamic: dynamicClient, log: log}
}

// Drain strips the agent's finalizers from the workload, secret and storage objects in namespace.
func (d *NamespaceDrainer) Drain(ctx context.Context, namespace string) error {
	log := d.log.WithValues("namespace", namespace)
	mapper := restmapper.NewDeferredDiscoveryRESTMapper(
		memory.NewMemCacheClient(d.clientset.Discovery()),
	)
	// onlyDeleting: a reconciler puts the finalizer back on any object that is not yet
	// deleting, and the grant bindings are what give this drain its write access. Leave
	// those objects alone and report them, so the caller retries before releasing the grants.
	return errors.Join(
		workloads.StripFinalizersInNamespace(ctx, mapper, d.dynamic, log, namespace, false, true),
		secrets.StripFinalizersInNamespace(ctx, mapper, d.dynamic, log, namespace, false, true),
		storageconfigmap.StripFinalizersInNamespace(ctx, d.dynamic, log, namespace, false, true),
	)
}
