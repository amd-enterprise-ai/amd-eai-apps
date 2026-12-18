// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

package namespaces

import (
	"context"
	"errors"
	"time"

	agent "github.com/silogen/agent/internal/common"
	"github.com/silogen/agent/internal/config"
	"github.com/silogen/agent/internal/messaging"
	corev1 "k8s.io/api/core/v1"
	rbacv1 "k8s.io/api/rbac/v1"
	ctrl "sigs.k8s.io/controller-runtime"
	"sigs.k8s.io/controller-runtime/pkg/client"
)

// NamespaceReconciler reconciles Namespace objects.
type NamespaceReconciler struct {
	client.Client
	Publisher messaging.MessagePublisher
	Grants    []config.ProjectGrant
	// DrainNamespace strips the agent's finalizers from objects in a namespace that is being
	// deleted, while the grant bindings still exist to allow it. Nil in tests.
	DrainNamespace func(ctx context.Context, namespace string) error
	// PodSecurityLevel is kept on every project namespace, including ones created before it was
	// configured. Empty leaves the label alone.
	PodSecurityLevel string
	// Scope is told about project namespaces that appear or disappear, so the agent can watch
	// them. Nil in tests.
	Scope *WatchScope
	// Deletions outlives a manager rebuild, which drops this controller's retry queue.
	// Nil in tests.
	Deletions *DeletionLog
}

// Reconcile handles namespace events and publishes status updates.
func (r *NamespaceReconciler) Reconcile(ctx context.Context, req ctrl.Request) (ctrl.Result, error) {
	log := ctrl.LoggerFrom(ctx)

	var ns corev1.Namespace
	if err := r.Get(ctx, client.ObjectKey{Name: req.Name}, &ns); err != nil {
		if client.IgnoreNotFound(err) == nil {
			// Publish first. A failure stays owed: this manager retries it, and a rebuild
			// replays it, because the replacement never lists a namespace that is already gone.
			// The generation is captured first, so a namespace recreated while the notice is in
			// flight is not erased by the acknowledgement of the older one.
			gen := r.Deletions.Generation(req.Name)
			if publishErr := handleDeleted(ctx, r.Publisher, req.Name); publishErr != nil {
				r.Deletions.Fail(req.Name, gen)
				return ctrl.Result{}, publishErr
			}
			r.Deletions.Ack(req.Name, gen)
			r.Scope.ProjectGone(req.Name)
			return ctrl.Result{}, nil
		}
		return ctrl.Result{}, err
	}

	projectID := extractProjectIDFromNamespace(&ns)
	if projectID != "" {
		r.Deletions.Seen(ns.Name)
	}

	// Before deletion or any other write. Once the namespace carries a level, the admission
	// policy holds every later update to the configured one, including the finalizer removal
	// that lets a terminating namespace finish. A finalizer is not added on that path:
	// Kubernetes rejects a new one on an object that is already being deleted.
	base := ns.DeepCopy()
	if applyPodSecurityLevel(&ns, r.PodSecurityLevel) {
		if err := r.Patch(ctx, &ns, client.MergeFrom(base)); err != nil {
			log.Error(err, "failed to set pod security level", "namespace", ns.Name)
			return ctrl.Result{}, err
		}
		log.Info("set pod security level", "namespace", ns.Name, "level", r.PodSecurityLevel)
	}

	if !ns.DeletionTimestamp.IsZero() {
		return r.reconcileDeletion(ctx, &ns, projectID)
	}

	if err := agent.AddFinalizerIfNeeded(ctx, r.Client, &ns, namespaceFinalizer); err != nil {
		return ctrl.Result{}, err
	}

	// Bind before reporting the namespace ready: AIRM starts sending workloads once it sees
	// the status, and the grants are the services' only write access inside the namespace.
	if projectID != "" {
		created, err := ensureProjectRoleBindings(ctx, r.Client, &ns, r.Grants)
		for _, name := range created {
			log.Info("created rolebinding", "namespace", ns.Name, "rolebinding", name)
		}
		if err != nil {
			log.Error(err, "failed to ensure rolebindings")
			return ctrl.Result{}, err
		}
	}

	phase := string(ns.Status.Phase)
	status := mapK8sPhaseToNamespaceStatus(phase)
	event := namespaceStatusEvent{
		NamespaceName: ns.Name,
		ProjectID:     projectID,
		Status:        status,
		GpuPreemption: gpuPreemptionStatusFromNamespace(ctx, &ns),
	}
	if err := publishNamespaceStatus(ctx, r.Publisher, event); err != nil {
		log.Error(err, "failed to publish status")
		return ctrl.Result{}, err
	}

	// Last, since a namespace the manager does not watch yet restarts it.
	if projectID != "" {
		r.Scope.ProjectReady(ns.Name)
	}
	return ctrl.Result{}, nil
}

// reconcileDeletion drains object finalizers before releasing the grant bindings. The bindings
// live in the namespace, so namespace teardown deletes them, and the drain loses the write
// access it needs if they are released first. A child that is not yet deleting will have its
// finalizer put back by its own reconciler, so a pending drain waits instead of releasing.
func (r *NamespaceReconciler) reconcileDeletion(ctx context.Context, ns *corev1.Namespace, projectID string) (ctrl.Result, error) {
	log := ctrl.LoggerFrom(ctx)
	// Once the agent's own grant is released it can no longer read the namespace's objects, so a
	// retry drains only while that grant is still held. With no grant marked as its own, any
	// held grant is treated as the access the drain needs.
	own, hasOwn := ownGrant(r.Grants)
	held, ownHeld := false, false
	if projectID != "" {
		var err error
		if held, ownHeld, err = grantBindingsHeld(ctx, r.Client, ns, own, hasOwn); err != nil {
			log.Error(err, "failed to read project grant bindings", "namespace", ns.Name)
			return ctrl.Result{}, err
		}
	}
	canDrain := held && (!hasOwn || ownHeld)
	if canDrain && r.DrainNamespace != nil {
		if err := r.DrainNamespace(ctx, ns.Name); err != nil {
			if onlyFinalizersPending(err) {
				log.Info("waiting for namespace contents to delete before releasing grant bindings", "namespace", ns.Name)
				return ctrl.Result{RequeueAfter: time.Second}, nil
			}
			log.Error(err, "failed to strip finalizers before namespace teardown", "namespace", ns.Name)
			return ctrl.Result{}, err
		}
	}
	if held {
		// Other controllers with a grant here, such as AI Gateway discovery, finish their own
		// finalizers through it; releasing it first would leave their objects, and the namespace,
		// stuck. Once the agent's own grant is already gone the drain cannot run, so the
		// bindings that remain are released instead of retrying a read that will be refused.
		if canDrain {
			if pending := finalizersOtherThanGrants(ns); pending != "" {
				log.Info("waiting for other finalizers before releasing grant bindings", "namespace", ns.Name, "pending", pending)
				return ctrl.Result{RequeueAfter: 5 * time.Second}, nil
			}
		}
		if err := releaseGrantBindings(ctx, r.Client, ns, own, hasOwn); err != nil {
			log.Error(err, "failed to release project grant bindings", "namespace", ns.Name)
			return ctrl.Result{}, err
		}
	}
	if err := HandleDeletion(ctx, r.Client, r.Publisher, ns); err != nil {
		log.Error(err, "failed to handle deletion", "namespace", ns.Name)
		return ctrl.Result{}, err
	}
	return ctrl.Result{}, nil
}

// onlyFinalizersPending reports whether every wrapped error is objects that still have
// finalizers and are not yet deleting. A real failure mixed in must not be retried quietly.
func onlyFinalizersPending(err error) bool {
	if err == nil || !errors.Is(err, agent.ErrFinalizersPending) {
		return false
	}
	switch wrapped := err.(type) {
	case interface{ Unwrap() []error }:
		for _, part := range wrapped.Unwrap() {
			if part != nil && !onlyFinalizersPending(part) {
				return false
			}
		}
		return true
	case interface{ Unwrap() error }:
		// A single wrapper can hide a join beneath it.
		inner := wrapped.Unwrap()
		return inner == nil || onlyFinalizersPending(inner)
	default:
		return true
	}
}

func (r *NamespaceReconciler) SetupWithManager(mgr ctrl.Manager) error {
	return ctrl.NewControllerManagedBy(mgr).
		For(&corev1.Namespace{}).
		Owns(&rbacv1.RoleBinding{}).
		Complete(r)
}
