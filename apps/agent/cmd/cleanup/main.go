// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"os"
	"os/signal"
	"syscall"
	"time"

	"github.com/go-logr/logr"
	agentcommon "github.com/silogen/agent/internal/common"
	"github.com/silogen/agent/internal/kubernetes"
	"github.com/silogen/agent/internal/namespaces"
	"github.com/silogen/agent/internal/quotas"
	"github.com/silogen/agent/internal/secrets"
	storages "github.com/silogen/agent/internal/storages/configmap"
	"github.com/silogen/agent/internal/workloads"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/client-go/dynamic"
	k8s "k8s.io/client-go/kubernetes"
	"sigs.k8s.io/controller-runtime/pkg/log/zap"
)

func main() {
	var dryRun, terminatingOnly bool

	flag.BoolVar(&dryRun, "dry-run", false, "Print actions without executing them")
	flag.BoolVar(&terminatingOnly, "terminating-only", false,
		"Only strip object finalizers in project namespaces that are already being deleted, and leave "+
			"the namespace and grant-binding finalizers to the agent. Run before an upgrade that removes "+
			"the agent's cluster-wide access, while that access can still reach those objects.")
	flag.Usage = func() {
		fmt.Fprintf(os.Stderr, "Usage: %s [OPTIONS]\n\n", os.Args[0])
		fmt.Fprintln(os.Stderr, "Clean uninstall of agent-created AIRM resources.")
		fmt.Fprintln(os.Stderr, "Strips all AIRM finalizers so resources are not stuck in Terminating.")
		fmt.Fprintln(os.Stderr, "Options:")
		flag.PrintDefaults()
	}
	flag.Parse()

	logger := zap.New(zap.UseDevMode(false))

	ctx, cancel := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer cancel()

	k8sClient, err := kubernetes.NewClient(logger)
	if err != nil {
		logger.Error(err, "failed to initialize kubernetes client")
		os.Exit(1)
	}

	logger.Info("starting AIRM agent cleanup", "dry_run", dryRun, "terminating_only", terminatingOnly)

	if terminatingOnly {
		drain := func(ctx context.Context) error {
			return drainUntilDeleting(ctx, k8sClient, logger, dryRun, drainRetryInterval, drainTimeout)
		}
		hook := drainHook{
			clientset: k8sClient.Clientset,
			namespace: os.Getenv("DRAIN_HOOK_NAMESPACE"),
			name:      os.Getenv("DRAIN_HOOK_NAME"),
		}
		if err := runTerminatingOnly(ctx, logger, dryRun, drain, hook.remove); err != nil {
			os.Exit(1)
		}
		return
	}

	if err := runFullCleanup(ctx, k8sClient, logger, dryRun, objectCleanups, namespaces.Cleanup); err != nil {
		logger.Info("AIRM agent cleanup finished with errors")
		os.Exit(1)
	}
	logger.Info("AIRM agent cleanup complete")
}

type cleanupStep func(context.Context, k8s.Interface, dynamic.Interface, logr.Logger, bool) error

// objectCleanups strip the finalizers on objects inside project namespaces.
var objectCleanups = []cleanupStep{
	workloads.Cleanup,
	secrets.Cleanup,
	storages.Cleanup,
	quotas.Cleanup,
}

// runFullCleanup strips object finalizers first. The grant bindings and the namespace finalizer
// go last, and only once every object step succeeded: while a namespace is already terminating,
// dropping them earlier lets it take the bindings before the objects that still carry
// finalizers are cleared, and the cleanup loses the access to finish.
func runFullCleanup(
	ctx context.Context, k8sClient *kubernetes.Client, logger logr.Logger, dryRun bool,
	objectSteps []cleanupStep, namespaceStep cleanupStep,
) error {
	var errs []error
	for _, step := range objectSteps {
		if err := step(ctx, k8sClient.Clientset, k8sClient.DynamicClient, logger, dryRun); err != nil {
			logger.Error(err, "cleanup failed")
			errs = append(errs, err)
		}
	}
	if len(errs) > 0 {
		logger.Info("keeping namespace and grant binding finalizers until object cleanup succeeds; rerun cleanup")
		return errors.Join(errs...)
	}
	if err := namespaceStep(ctx, k8sClient.Clientset, k8sClient.DynamicClient, logger, dryRun); err != nil {
		logger.Error(err, "cleanup failed")
		return err
	}
	return nil
}

// runTerminatingOnly is the pre-upgrade hook. A successful exit is what tells Helm the drain
// finished, so a failed drain must fail the run: succeeding would let the upgrade remove the
// cluster-wide access those objects still need. The hook's own access is removed either way,
// because a Helm that deletes only the hook that failed would otherwise leave its binding
// behind. A failure to remove it is also a failure of the run.
func runTerminatingOnly(
	ctx context.Context, logger logr.Logger, dryRun bool,
	drain func(context.Context) error, removeHook func(context.Context) error,
) error {
	err := drain(ctx)
	if err != nil {
		logger.Error(err, "terminating project namespaces still have finalizers")
	}
	if dryRun {
		return err
	}
	// A fresh context: the drain's context may already be canceled or past its deadline, which
	// is when the hook's access most needs to go.
	hookCtx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	if hookErr := removeHook(hookCtx); hookErr != nil {
		logger.Error(hookErr, "drain hook access was not removed")
		err = errors.Join(err, hookErr)
	}
	return err
}

const (
	drainRetryInterval = 5 * time.Second
	// drainTimeout stays under the hook Job's active deadline, so the drain reports what is left
	// itself instead of being killed.
	drainTimeout = 2 * time.Minute
)

// drainUntilDeleting runs drainTerminatingProjects again while objects in a terminating namespace
// are not yet deleting. The namespace controller marks them within moments, and the live agent
// would put a finalizer back on any object stripped before then.
func drainUntilDeleting(
	ctx context.Context, k8sClient *kubernetes.Client, logger logr.Logger, dryRun bool,
	interval, timeout time.Duration,
) error {
	deadline := time.Now().Add(timeout)
	for {
		err := drainTerminatingProjects(ctx, k8sClient, logger, dryRun)
		if !errors.Is(err, agentcommon.ErrFinalizersPending) || !time.Now().Add(interval).Before(deadline) {
			return err
		}
		logger.Info("objects in a terminating namespace are not deleting yet; retrying", "after", interval.String())
		select {
		case <-ctx.Done():
			return err
		case <-time.After(interval):
		}
	}
}

// drainTerminatingProjects strips the agent's object finalizers in project namespaces that are
// already being deleted. An agent from before project grants can only reach those objects through
// its cluster-wide access, and Kubernetes refuses the grant binding it would need once a namespace
// is terminating. It returns every failure so the upgrade hook stops before that access is
// removed; /cleanup can be run by hand against whatever the error names, and the upgrade retried.
func drainTerminatingProjects(ctx context.Context, k8sClient *kubernetes.Client, logger logr.Logger, dryRun bool) error {
	ctx = agentcommon.WithTerminatingOnly(ctx)
	var errs []error
	for _, fn := range []func(context.Context, k8s.Interface, dynamic.Interface, logr.Logger, bool) error{
		workloads.Cleanup,
		secrets.Cleanup,
		storages.Cleanup,
	} {
		if err := fn(ctx, k8sClient.Clientset, k8sClient.DynamicClient, logger, dryRun); err != nil {
			logger.Error(err, "could not strip finalizers in a terminating project namespace")
			errs = append(errs, err)
		}
	}
	if err := errors.Join(errs...); err != nil {
		return err
	}
	logger.Info("terminating project namespaces drained")
	return nil
}

// drainHook names the ServiceAccount, ClusterRole and ClusterRoleBinding the pre-upgrade Job
// runs with. An empty name means this run is not the hook.
type drainHook struct {
	clientset k8s.Interface
	namespace string
	name      string
}

func (h drainHook) remove(ctx context.Context) error {
	return removeDrainHook(ctx, h.clientset, h.namespace, h.name)
}

// removeDrainHook deletes the pre-upgrade drain's ClusterRoleBinding, which is what carries its
// cluster-wide access, before the process exits. Helm deletes the earlier hook resources after
// a later hook fails only in newer releases, so a failed Job would otherwise keep it. The
// binding is deleted whatever else goes wrong: the account and role are made dependents of it
// first so garbage collection takes them too, but they hold no access without it, so failing to
// adopt them is reported and does not keep the binding.
func removeDrainHook(ctx context.Context, clientset k8s.Interface, namespace, name string) error {
	if name == "" {
		return nil
	}
	if namespace == "" {
		return fmt.Errorf("drain hook %s has no namespace", name)
	}
	var errs []error
	bindings := clientset.RbacV1().ClusterRoleBindings()
	binding, err := bindings.Get(ctx, name, metav1.GetOptions{})
	switch {
	case apierrors.IsNotFound(err):
		return nil
	case err != nil:
		// Without the UID the dependents cannot be adopted, but the binding can still go.
		errs = append(errs, fmt.Errorf("read drain hook binding: %w", err))
	default:
		controller := true
		ref := metav1.OwnerReference{
			APIVersion: "rbac.authorization.k8s.io/v1",
			Kind:       "ClusterRoleBinding",
			Name:       binding.Name,
			UID:        binding.UID,
			Controller: &controller,
		}
		errs = append(errs,
			adoptServiceAccount(ctx, clientset, namespace, name, ref),
			adoptClusterRole(ctx, clientset, name, ref),
		)
	}
	if err := bindings.Delete(ctx, name, metav1.DeleteOptions{}); err != nil && !apierrors.IsNotFound(err) {
		errs = append(errs, fmt.Errorf("delete drain hook binding: %w", err))
	}
	return errors.Join(errs...)
}

func adoptServiceAccount(ctx context.Context, clientset k8s.Interface, namespace, name string, ref metav1.OwnerReference) error {
	sa, err := clientset.CoreV1().ServiceAccounts(namespace).Get(ctx, name, metav1.GetOptions{})
	if apierrors.IsNotFound(err) {
		return nil
	}
	if err != nil {
		return fmt.Errorf("read drain hook account: %w", err)
	}
	sa.OwnerReferences = withOwner(sa.OwnerReferences, ref)
	if _, err := clientset.CoreV1().ServiceAccounts(namespace).Update(ctx, sa, metav1.UpdateOptions{}); err != nil {
		return fmt.Errorf("adopt drain hook account: %w", err)
	}
	return nil
}

func adoptClusterRole(ctx context.Context, clientset k8s.Interface, name string, ref metav1.OwnerReference) error {
	role, err := clientset.RbacV1().ClusterRoles().Get(ctx, name, metav1.GetOptions{})
	if apierrors.IsNotFound(err) {
		return nil
	}
	if err != nil {
		return fmt.Errorf("read drain hook role: %w", err)
	}
	role.OwnerReferences = withOwner(role.OwnerReferences, ref)
	if _, err := clientset.RbacV1().ClusterRoles().Update(ctx, role, metav1.UpdateOptions{}); err != nil {
		return fmt.Errorf("adopt drain hook role: %w", err)
	}
	return nil
}

func withOwner(refs []metav1.OwnerReference, ref metav1.OwnerReference) []metav1.OwnerReference {
	for _, existing := range refs {
		if existing.UID == ref.UID {
			return refs
		}
	}
	return append(refs, ref)
}
