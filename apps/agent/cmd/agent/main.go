// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

package main

import (
	"context"
	"errors"
	"fmt"
	"os"
	"os/signal"
	"syscall"
	"time"

	aimv1alpha2 "github.com/amd-enterprise-ai/aim-engine/api/v1alpha2"
	"github.com/go-logr/logr"
	"github.com/silogen/agent/internal/secrets"
	"github.com/silogen/agent/internal/workloads"
	"golang.org/x/sync/errgroup"
	rbacv1 "k8s.io/api/rbac/v1"
	"k8s.io/apimachinery/pkg/runtime"
	utilruntime "k8s.io/apimachinery/pkg/util/runtime"
	clientgo "k8s.io/client-go/kubernetes"
	clientgoscheme "k8s.io/client-go/kubernetes/scheme"
	"k8s.io/client-go/rest"
	ctrl "sigs.k8s.io/controller-runtime"
	"sigs.k8s.io/controller-runtime/pkg/cache"
	"sigs.k8s.io/controller-runtime/pkg/client"
	ctrlconfig "sigs.k8s.io/controller-runtime/pkg/config"
	"sigs.k8s.io/controller-runtime/pkg/healthz"
	"sigs.k8s.io/controller-runtime/pkg/log/zap"
	metricsserver "sigs.k8s.io/controller-runtime/pkg/metrics/server"
	gatewayv1 "sigs.k8s.io/gateway-api/apis/v1"

	"github.com/silogen/agent/internal/config"
	"github.com/silogen/agent/internal/handlers"
	"github.com/silogen/agent/internal/heartbeat"
	"github.com/silogen/agent/internal/http"
	"github.com/silogen/agent/internal/kubernetes"
	"github.com/silogen/agent/internal/messaging"
	"github.com/silogen/agent/internal/namespaces"
	"github.com/silogen/agent/internal/nodes"
	"github.com/silogen/agent/internal/quotas"
	storages "github.com/silogen/agent/internal/storages/configmap"
	kaiwov1alpha1 "github.com/silogen/kaiwo/apis/kaiwo/v1alpha1"
)

var (
	scheme = runtime.NewScheme()
)

func init() {
	utilruntime.Must(clientgoscheme.AddToScheme(scheme))
	utilruntime.Must(kaiwov1alpha1.AddToScheme(scheme))
	utilruntime.Must(aimv1alpha2.AddToScheme(scheme))
	utilruntime.Must(gatewayv1.Install(scheme))
}

// startupMessageTimeout bounds initial heartbeat and node publishing so a stalled broker or API
// call fails fast instead of hanging the pod before its health probes start listening.
const startupMessageTimeout = 30 * time.Second

func publishStartupMessages(
	ctx context.Context,
	logger logr.Logger,
	publisher messaging.MessagePublisher,
	k8sClient *kubernetes.Client,
	cfg *config.AgentConfig,
) error {
	logger.Info("sending initial heartbeat on startup")
	heartbeatPub := heartbeat.NewPublisher(publisher, k8sClient, cfg.ClusterName, logger)
	if err := heartbeatPub.Publish(ctx); err != nil {
		logger.Error(err, "failed to send initial heartbeat")
		return err
	}

	logger.Info("sending initial cluster node information on startup")
	if err := nodes.PublishClusterNodes(ctx, publisher, k8sClient, logger); err != nil {
		logger.Error(err, "failed to send initial cluster nodes")
		return err
	}
	return nil
}

func connectAndPublishStartupMessages(
	ctx context.Context,
	timeout time.Duration,
	logger logr.Logger,
	publisher messaging.MessagePublisher,
	k8sClient *kubernetes.Client,
	cfg *config.AgentConfig,
) error {
	startupCtx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	if err := publisher.Connect(startupCtx); err != nil {
		return fmt.Errorf("publisher connect failed: %w", err)
	}
	return publishStartupMessages(startupCtx, logger, publisher, k8sClient, cfg)
}

func setupControllers(
	ctx context.Context,
	k8sClient *kubernetes.Client,
	mgr ctrl.Manager,
	publisher *messaging.Publisher,
	cfg *config.AgentConfig,
	scope *namespaces.WatchScope,
	deletions *namespaces.DeletionLog,
	watchesProjects bool,
	logger logr.Logger,
) error {
	// Setup namespace controller
	logger.Info("initializing component", "component", "namespace-controller")
	drain := namespaces.NewNamespaceDrainer(k8sClient.Clientset, k8sClient.DynamicClient, logger).Drain
	if err := newNamespaceReconciler(mgr.GetClient(), publisher, cfg, drain, scope, deletions).SetupWithManager(mgr); err != nil {
		return err
	}

	logger.Info("initializing component", "component", "kaiwoqueueconfig-controller")
	if err := (&quotas.KaiwoQueueConfigReconciler{
		Client:    mgr.GetClient(),
		Publisher: publisher,
	}).SetupWithManager(mgr); err != nil {
		return err
	}

	// Setup node controller
	logger.Info("initializing component", "component", "node-controller")
	if err := (&nodes.NodeReconciler{
		Client:    mgr.GetClient(),
		Publisher: publisher,
	}).SetupWithManager(mgr); err != nil {
		return err
	}

	// The remaining controllers watch namespaced objects. With no project namespace to watch,
	// the cache would fall back to every namespace, which the agent may not read.
	return startNamespacedControllers(watchesProjects, logger, func() error {
		logger.Info("initializing component", "component", "storages-configmap-controller")
		if err := (&storages.ConfigMapReconciler{
			Client:    mgr.GetClient(),
			Publisher: publisher,
		}).SetupWithManager(mgr); err != nil {
			return err
		}
		if err := workloads.SetupControllers(mgr, publisher, logger); err != nil {
			return err
		}
		if err := secrets.SetupControllers(ctx, mgr, publisher, k8sClient, logger); err != nil {
			return err
		}
		return nil
	})
}

// newNamespaceReconciler carries the configuration the namespace controller's grant, drain and
// pod security behavior depends on.
func newNamespaceReconciler(
	c client.Client,
	publisher messaging.MessagePublisher,
	cfg *config.AgentConfig,
	drain func(context.Context, string) error,
	scope *namespaces.WatchScope,
	deletions *namespaces.DeletionLog,
) *namespaces.NamespaceReconciler {
	return &namespaces.NamespaceReconciler{
		Client:           c,
		Publisher:        publisher,
		Grants:           cfg.ProjectGrants,
		DrainNamespace:   drain,
		PodSecurityLevel: cfg.PodSecurityLevel,
		Scope:            scope,
		Deletions:        deletions,
	}
}

// newRouter hands the configured pod security level to the handler that creates project namespaces.
func newRouter(
	k8sClient *kubernetes.Client, publisher messaging.MessagePublisher, cfg *config.AgentConfig, logger logr.Logger,
) *handlers.Router {
	return handlers.NewRouter(k8sClient.Clientset, k8sClient.DynamicClient, publisher, cfg.PodSecurityLevel, logger)
}

// startNamespacedControllers skips the namespaced controllers when no project namespace is
// watched. Those controllers read every namespace the cache is not limited to, and the agent
// may not have that access.
func startNamespacedControllers(watchesProjects bool, logger logr.Logger, start func() error) error {
	if !watchesProjects {
		logger.Info("no readable project namespaces; namespaced controllers start once one exists")
		return nil
	}
	return start()
}

func projectNamespacesAreWatched(watched []string) bool {
	return len(watched) > 0
}

func setupHealthChecks(mgr ctrl.Manager, logger logr.Logger) error {
	if err := mgr.AddHealthzCheck("healthz", healthz.Ping); err != nil {
		logger.Error(err, "unable to set up health check")
		return err
	}
	if err := mgr.AddReadyzCheck("readyz", healthz.Ping); err != nil {
		logger.Error(err, "unable to set up ready check")
		return err
	}
	return nil
}

func setupHTTPServer(
	logger logr.Logger,
	cfg *config.AgentConfig,
	publisher *messaging.Publisher,
	k8sClient *kubernetes.Client,
) *http.Server {
	logger.Info("initializing component", "component", "http-server")
	httpServer := http.NewServer(cfg, publisher, k8sClient, logger)
	return httpServer
}

// minRestartInterval spaces out manager rebuilds, so a namespace whose grant has not propagated
// yet, and so is left out and reported again, does not rebuild the manager in a tight loop.
const minRestartInterval = 5 * time.Second

// runControllers runs the controller manager over the project namespaces the agent can read.
// Its watches are fixed at start, so when a project namespace appears or disappears the manager
// is stopped and rebuilt over the new set; the message consumer keeps running throughout.
func runControllers(
	ctx context.Context,
	k8sClient *kubernetes.Client,
	publisher *messaging.Publisher,
	cfg *config.AgentConfig,
	logger logr.Logger,
) error {
	return startControllerRun(ctx, publisher, k8sClient.Clientset, logger, minRestartInterval, minRestartInterval,
		func(loopCtx context.Context, watched []string, scope *namespaces.WatchScope, deletions *namespaces.DeletionLog) error {
			mgr, err := newManager(cfg, watched)
			if err != nil {
				return fmt.Errorf("failed to create controller manager: %w", err)
			}
			if err = setupControllers(ctx, k8sClient, mgr, publisher, cfg, scope, deletions, projectNamespacesAreWatched(watched), logger); err != nil {
				return fmt.Errorf("failed to setup controllers: %w", err)
			}
			if err = setupHealthChecks(mgr, logger); err != nil {
				return err
			}
			logger.Info("starting controller manager", "projectNamespaces", len(watched))
			return mgr.Start(loopCtx)
		},
	)
}

// startControllerRun shares one deletion log between the controller loop and a retry that
// publishes owed notices on its own. The log outlives each manager rebuild: the stopped
// controller's queue is discarded, and a namespace that vanished in the gap cannot be listed,
// so its notice is published from here. The retry stays beside the manager rather than inside
// it, because a broker outage must not keep the manager and its health endpoint down: a
// liveness restart would also clear the log. The rebuild wait and the notice retry are separate
// waits: retrying a notice must not by itself rebuild the manager.
// Every project namespace is listed, and only the ones the agent can already read are watched.
func startControllerRun(
	ctx context.Context,
	publisher messaging.MessagePublisher,
	clientset clientgo.Interface,
	logger logr.Logger,
	restartInterval, retryInterval time.Duration,
	pass func(context.Context, []string, *namespaces.WatchScope, *namespaces.DeletionLog) error,
) error {
	deletions := namespaces.NewDeletionLog()
	retryCtx, stopRetry := context.WithCancel(ctx)
	defer stopRetry()
	go namespaces.RetryDeletionNotices(retryCtx, publisher, deletions, retryInterval, func(err error) {
		logger.Error(err, "namespace deletion notices are still owed; retrying")
	})
	return runControllerLoop(ctx, deletions, restartInterval, logger,
		func(ctx context.Context) ([]string, error) {
			return namespaces.ProjectNamespaceNames(ctx, clientset)
		},
		func(ctx context.Context) ([]string, error) {
			return namespaces.ReadableProjectNamespaces(ctx, clientset)
		},
		func(loopCtx context.Context, watched []string, scope *namespaces.WatchScope) error {
			return pass(loopCtx, watched, scope, deletions)
		},
	)
}

// runControllerLoop rebuilds the manager when the watched project namespaces change, and stops
// when ctx ends or a manager stops without that change.
func runControllerLoop(
	ctx context.Context,
	deletions *namespaces.DeletionLog,
	interval time.Duration,
	logger logr.Logger,
	listProjects func(context.Context) ([]string, error),
	listReadable func(context.Context) ([]string, error),
	runOnce func(context.Context, []string, *namespaces.WatchScope) error,
) error {
	for {
		names, err := listProjects(ctx)
		if err != nil {
			return err
		}
		deletions.Observe(names)

		watched, err := listReadable(ctx)
		if err != nil {
			return err
		}

		mgrCtx, stop := context.WithCancel(ctx)
		scope := namespaces.NewWatchScope(watched, stop)
		started := time.Now()
		err = runOnce(mgrCtx, watched, scope)
		stop()
		if ctx.Err() != nil {
			return nil
		}
		if err != nil {
			return err
		}
		if !scope.Changed() {
			return errors.New("controller manager stopped unexpectedly")
		}

		logger.Info("project namespaces changed; restarting controller manager")
		// A shutdown during the spacing must not rebuild the manager.
		if restartAfter(ctx, time.Until(started.Add(interval))) {
			return nil
		}
	}
}

// restartAfter reports whether ctx ended before delay did.
func restartAfter(ctx context.Context, delay time.Duration) bool {
	timer := time.NewTimer(delay)
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return true
	case <-timer.C:
		return false
	}
}

// managerRestConfig raises the controller manager's client rate limit so per-namespace informers
// do not bottleneck on the client-go default during startup or rebuilds.
func managerRestConfig(base *rest.Config) *rest.Config {
	cfg := rest.CopyConfig(base)
	kubernetes.ApplyClientRateLimit(cfg)
	return cfg
}

// newManager builds a manager whose cache watches namespaced objects only in the given project
// namespaces. RoleBindings are the exception: the namespace controller bootstraps them in a new
// project namespace before the manager watches it.
func newManager(cfg *config.AgentConfig, projectNamespaces []string) (ctrl.Manager, error) {
	return ctrl.NewManager(managerRestConfig(ctrl.GetConfigOrDie()), managerOptions(cfg, projectNamespaces))
}

func managerOptions(cfg *config.AgentConfig, projectNamespaces []string) ctrl.Options {
	// Every rebuild registers the same controller names again within this process.
	skipNameValidation := true
	return ctrl.Options{
		Scheme: scheme,
		// Disable leader election (single instance per cluster)
		LeaderElection:         false,
		HealthProbeBindAddress: fmt.Sprintf(":%d", cfg.HealthCheckPort),
		// Disable metrics server
		Metrics: metricsserver.Options{
			BindAddress: "0",
		},
		Cache:      cacheOptionsForProjects(projectNamespaces),
		Controller: ctrlconfig.Controller{SkipNameValidation: &skipNameValidation},
	}
}

// cacheOptionsForProjects limits namespaced watches to the project namespaces. RoleBindings are
// the exception: the namespace controller creates one in a project before that project is watched.
// An empty list does not limit the cache: it then watches every namespace, so the caller keeps the
// namespaced controllers off in that case (startNamespacedControllers).
func cacheOptionsForProjects(projectNamespaces []string) cache.Options {
	defaultNamespaces := make(map[string]cache.Config, len(projectNamespaces))
	for _, name := range projectNamespaces {
		defaultNamespaces[name] = cache.Config{}
	}
	return cache.Options{
		DefaultNamespaces: defaultNamespaces,
		ByObject: map[client.Object]cache.ByObject{
			&rbacv1.RoleBinding{}: {Namespaces: map[string]cache.Config{cache.AllNamespaces: {}}},
		},
	}
}

func main() {
	logger := zap.New(zap.UseDevMode(false))

	cfg, err := config.LoadAgentConfig(logger)
	if err != nil {
		logger.Error(err, "config error")
		os.Exit(1)
	}

	ctx, cancel := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer cancel()

	logger.Info("starting agent")

	ctrl.SetLogger(logger)

	// Initialize Kubernetes client (for legacy components)
	logger.Info("initializing component", "component", "kubernetes-client")
	k8sClient, err := kubernetes.NewClient(logger)
	if err != nil {
		logger.Error(err, "kubernetes client init failed")
		os.Exit(1)
	}

	// Create publisher for common feedback queue
	logger.Info("initializing component", "component", "publisher")
	publisher := messaging.NewPublisher(
		cfg.CommonFeedbackQueue,
		logger,
	)
	defer publisher.Close()

	if err := connectAndPublishStartupMessages(ctx, startupMessageTimeout, logger, publisher, k8sClient, cfg); err != nil {
		logger.Error(err, "startup messaging failed")
		os.Exit(1)
	}

	httpServer := setupHTTPServer(logger, cfg, publisher, k8sClient)

	// Create router with all handlers
	router := newRouter(k8sClient, publisher, cfg, logger)

	// Create consumer with router as the handler
	consumer := messaging.NewConsumer(
		cfg.ClusterQueue,
		router.Handle,
		logger,
	)
	defer consumer.Close()

	// Start components using errgroup for fail-fast behavior
	g, gCtx := errgroup.WithContext(ctx)

	g.Go(func() error {
		if err := runControllers(gCtx, k8sClient, publisher, cfg, logger); err != nil {
			logger.Error(err, "controller manager error")
			return err
		}
		return nil
	})

	// Start HTTP server
	g.Go(func() error {
		if err := httpServer.Start(gCtx); err != nil && err != context.Canceled {
			logger.Error(err, "HTTP server error")
			return err
		}
		return nil
	})

	// Start consumer
	g.Go(func() error {
		if err := consumer.Start(gCtx); err != nil && err != context.Canceled {
			logger.Error(err, "consumer error")
			return err
		}
		return nil
	})

	// Wait for all goroutines to finish (or first error)
	waitErr := g.Wait()
	if waitErr != nil {
		logger.Error(waitErr, "component failed")
	}

	logger.Info("shutdown complete")

	// A component that failed has to fail the process, or the kubelet sees a clean exit and does
	// not restart a pod whose controllers or consumer are no longer running. os.Exit skips the
	// deferred cleanups, so run them first.
	exitIfComponentFailed(waitErr, func() {
		consumer.Close()
		publisher.Close()
		cancel()
	}, os.Exit)
}

func exitIfComponentFailed(err error, cleanup func(), exit func(int)) {
	if err == nil {
		return
	}
	cleanup()
	exit(1)
}
