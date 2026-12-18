// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

package main

import (
	"context"
	"errors"
	"fmt"
	"net"
	"testing"
	"time"

	"github.com/go-logr/logr"
	agent "github.com/silogen/agent/internal/common"
	"github.com/silogen/agent/internal/config"
	"github.com/silogen/agent/internal/kubernetes"
	"github.com/silogen/agent/internal/messaging"
	"github.com/silogen/agent/internal/namespaces"
	"github.com/silogen/agent/internal/testutils"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	authorizationv1 "k8s.io/api/authorization/v1"
	corev1 "k8s.io/api/core/v1"
	rbacv1 "k8s.io/api/rbac/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
	dynamicfake "k8s.io/client-go/dynamic/fake"
	fakeclientset "k8s.io/client-go/kubernetes/fake"
	"k8s.io/client-go/rest"
	k8stesting "k8s.io/client-go/testing"
	"sigs.k8s.io/controller-runtime/pkg/cache"
)

func TestStartNamespacedControllers_SkipsWhenNothingIsWatched(t *testing.T) {
	started := false
	err := startNamespacedControllers(false, logr.Discard(), func() error {
		started = true
		return errors.New("should not run")
	})

	require.NoError(t, err)
	assert.False(t, started, "with nothing watched the cache covers every namespace, so these controllers must stay off")
}

func TestStartNamespacedControllers_RunsAndReturnsTheStartError(t *testing.T) {
	boom := errors.New("storages failed")
	err := startNamespacedControllers(true, logr.Discard(), func() error { return boom })

	require.ErrorIs(t, err, boom)
}

func TestNewNamespaceReconciler_CarriesTheGrantDrainAndPodSecurityWiring(t *testing.T) {
	grants := []config.ProjectGrant{
		{ServiceAccount: "agent-sa", Namespace: "airm", ClusterRole: "agent-project", Own: "true"},
	}
	cfg := &config.AgentConfig{ProjectGrants: grants, PodSecurityLevel: "restricted"}
	publisher := testutils.NewMockPublisher()
	scope := namespaces.NewWatchScope(nil, func() {})
	deletions := namespaces.NewDeletionLog()
	drained := ""

	reconciler := newNamespaceReconciler(nil, publisher, cfg,
		func(_ context.Context, namespace string) error { drained = namespace; return nil }, scope, deletions)

	assert.Equal(t, grants, reconciler.Grants)
	assert.Equal(t, "restricted", reconciler.PodSecurityLevel)
	assert.Same(t, publisher, reconciler.Publisher)
	assert.Same(t, scope, reconciler.Scope, "without the scope a new project namespace never restarts the watch")
	assert.Same(t, deletions, reconciler.Deletions, "without the log a deletion interrupted by a rebuild is lost")
	require.NotNil(t, reconciler.DrainNamespace, "without the drain a terminating namespace skips its finalizers")
	require.NoError(t, reconciler.DrainNamespace(context.Background(), "proj"))
	assert.Equal(t, "proj", drained)
}

func TestNewRouter_ProjectNamespacesCreatedThroughItGetTheConfiguredPodSecurityLevel(t *testing.T) {
	clientset := fakeclientset.NewSimpleClientset()
	k8sClient := &kubernetes.Client{Clientset: clientset, DynamicClient: dynamicfake.NewSimpleDynamicClient(runtime.NewScheme())}
	router := newRouter(k8sClient, testutils.NewMockPublisher(), &config.AgentConfig{PodSecurityLevel: "restricted"}, logr.Discard())

	err := router.Handle(context.Background(), &messaging.RawMessage{
		Type: messaging.MessageTypeProjectNamespaceCreate,
		Payload: []byte(`{"message_type":"project_namespace_create","namespace_manifest":{"apiVersion":"v1","kind":"Namespace",` +
			`"metadata":{"name":"proj","labels":{"airm.silogen.ai/project-id":"p"}}}}`),
	})

	require.NoError(t, err)
	created, err := clientset.CoreV1().Namespaces().Get(context.Background(), "proj", metav1.GetOptions{})
	require.NoError(t, err)
	assert.Equal(t, "restricted", created.Labels[namespaces.PodSecurityEnforceLabel])
}

func TestProjectNamespacesAreWatched(t *testing.T) {
	assert.False(t, projectNamespacesAreWatched(nil))
	assert.False(t, projectNamespacesAreWatched([]string{}))
	assert.True(t, projectNamespacesAreWatched([]string{"proj"}))
}

func TestManagerOptions_WatchesOnlyTheProjectNamespacesAndEveryRoleBinding(t *testing.T) {
	opts := managerOptions(&config.AgentConfig{HealthCheckPort: 9090}, []string{"proj-a", "proj-b"})

	assert.Equal(t, ":9090", opts.HealthProbeBindAddress)
	assert.Equal(t, "0", opts.Metrics.BindAddress)
	assert.False(t, opts.LeaderElection)
	require.NotNil(t, opts.Controller.SkipNameValidation)
	assert.True(t, *opts.Controller.SkipNameValidation, "a rebuild registers the same controller names")

	assert.Len(t, opts.Cache.DefaultNamespaces, 2)
	assert.Contains(t, opts.Cache.DefaultNamespaces, "proj-a")
	assert.Contains(t, opts.Cache.DefaultNamespaces, "proj-b")

	var roleBindingsWatchedEverywhere bool
	for obj, by := range opts.Cache.ByObject {
		if _, ok := obj.(*rbacv1.RoleBinding); !ok {
			continue
		}
		_, roleBindingsWatchedEverywhere = by.Namespaces[cache.AllNamespaces]
	}
	assert.True(t, roleBindingsWatchedEverywhere, "grant bindings are created before their namespace is watched")
}

func TestExitIfComponentFailed_AFailureCleansUpThenExits(t *testing.T) {
	var order []string
	exitIfComponentFailed(errors.New("consumer stopped"), func() { order = append(order, "cleanup") }, func(code int) {
		order = append(order, "exit")
		assert.Equal(t, 1, code)
	})

	assert.Equal(t, []string{"cleanup", "exit"}, order, "os.Exit skips deferred cleanup, so it runs first")
}

func TestExitIfComponentFailed_ACleanShutdownDoesNotExit(t *testing.T) {
	exitIfComponentFailed(nil, func() { t.Error("cleaned up a shutdown that succeeded") }, func(int) {
		t.Error("exited a shutdown that succeeded")
	})
}

func TestRestartAfter_ACanceledContextDoesNotWaitOutTheInterval(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	done := make(chan bool, 1)
	go func() {
		done <- restartAfter(ctx, time.Hour)
	}()

	select {
	case ended := <-done:
		assert.True(t, ended)
	case <-time.After(time.Second):
		t.Fatal("the restart wait ignored a canceled context")
	}
}

func TestRestartAfter_WaitsOutTheIntervalWhileTheContextIsActive(t *testing.T) {
	start := time.Now()
	ended := restartAfter(context.Background(), 50*time.Millisecond)

	assert.False(t, ended)
	assert.GreaterOrEqual(t, time.Since(start), 30*time.Millisecond, "the restart did not wait")
}

func TestRunControllerLoop_AProjectListErrorStartsNothing(t *testing.T) {
	boom := errors.New("namespaces unreadable")
	ran := false
	err := runControllerLoop(context.Background(), namespaces.NewDeletionLog(), time.Hour, logr.Discard(),
		func(context.Context) ([]string, error) { return nil, boom },
		func(context.Context) ([]string, error) {
			t.Error("checked access after the project list failed")
			return nil, nil
		},
		func(context.Context, []string, *namespaces.WatchScope) error {
			ran = true
			return nil
		},
	)

	require.ErrorIs(t, err, boom)
	assert.False(t, ran)
}

func TestRunControllerLoop_AnAccessReviewErrorStartsNothing(t *testing.T) {
	boom := errors.New("review failed")
	ran := false
	err := runControllerLoop(context.Background(), namespaces.NewDeletionLog(), time.Hour, logr.Discard(),
		func(context.Context) ([]string, error) { return []string{"proj"}, nil },
		func(context.Context) ([]string, error) { return nil, boom },
		func(context.Context, []string, *namespaces.WatchScope) error {
			ran = true
			return nil
		},
	)

	require.ErrorIs(t, err, boom)
	assert.False(t, ran)
}

func TestRunControllerLoop_APassErrorIsReturned(t *testing.T) {
	boom := errors.New("manager failed")
	err := runControllerLoop(context.Background(), namespaces.NewDeletionLog(), time.Hour, logr.Discard(),
		func(context.Context) ([]string, error) { return nil, nil },
		func(context.Context) ([]string, error) { return []string{"proj"}, nil },
		func(context.Context, []string, *namespaces.WatchScope) error { return boom },
	)

	require.ErrorIs(t, err, boom)
}

func TestRunControllerLoop_AManagerThatStopsOnItsOwnIsAnError(t *testing.T) {
	passes := 0
	err := runControllerLoop(context.Background(), namespaces.NewDeletionLog(), time.Millisecond, logr.Discard(),
		func(context.Context) ([]string, error) { return nil, nil },
		func(context.Context) ([]string, error) { return nil, nil },
		func(context.Context, []string, *namespaces.WatchScope) error {
			passes++
			if passes > 1 {
				return errors.New("rebuilt")
			}
			return nil
		},
	)

	require.ErrorContains(t, err, "controller manager stopped unexpectedly")
	assert.Equal(t, 1, passes, "a manager that stopped on its own was rebuilt")
}

func TestRunControllerLoop_AShutdownDuringAPassIsNotAnError(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	err := runControllerLoop(ctx, namespaces.NewDeletionLog(), time.Hour, logr.Discard(),
		func(context.Context) ([]string, error) { return nil, nil },
		func(context.Context) ([]string, error) { return nil, nil },
		func(context.Context, []string, *namespaces.WatchScope) error {
			cancel()
			return errors.New("the manager context ended")
		},
	)

	require.NoError(t, err)
}

func TestRunControllerLoop_ANewProjectStopsTheRunningManager(t *testing.T) {
	passes := 0
	done := make(chan error, 1)
	go func() {
		done <- runControllerLoop(context.Background(), namespaces.NewDeletionLog(), time.Millisecond, logr.Discard(),
			func(context.Context) ([]string, error) { return nil, nil },
			func(context.Context) ([]string, error) { return nil, nil },
			func(ctx context.Context, _ []string, scope *namespaces.WatchScope) error {
				passes++
				if passes == 1 {
					scope.ProjectReady("x")
					<-ctx.Done()
					return nil
				}
				return errors.New("stop")
			},
		)
	}()

	select {
	case err := <-done:
		require.ErrorContains(t, err, "stop")
	case <-time.After(2 * time.Second):
		t.Fatal("a project namespace that appeared did not stop the running manager")
	}
	assert.Equal(t, 2, passes)
}

func TestRunControllerLoop_AChangedWatchRestartsAfterTheInterval(t *testing.T) {
	passes := 0
	start := time.Now()
	err := runControllerLoop(context.Background(), namespaces.NewDeletionLog(), 50*time.Millisecond, logr.Discard(),
		func(context.Context) ([]string, error) { return nil, nil },
		func(context.Context) ([]string, error) { return nil, nil },
		func(_ context.Context, _ []string, scope *namespaces.WatchScope) error {
			passes++
			if passes == 1 {
				scope.ProjectReady("proj")
				return nil
			}
			return errors.New("stop")
		},
	)

	require.ErrorContains(t, err, "stop")
	assert.Equal(t, 2, passes)
	assert.GreaterOrEqual(t, time.Since(start), 30*time.Millisecond, "the manager was rebuilt without the spacing")
}

func TestRunControllerLoop_ACanceledContextDuringTheRestartWaitStops(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 200*time.Millisecond)
	defer cancel()
	lists := 0
	start := time.Now()

	err := runControllerLoop(ctx, namespaces.NewDeletionLog(), 2*time.Second, logr.Discard(),
		func(context.Context) ([]string, error) {
			lists++
			if lists > 1 {
				return nil, errors.New("listed again after shutdown")
			}
			return nil, nil
		},
		func(context.Context) ([]string, error) { return nil, nil },
		func(_ context.Context, _ []string, scope *namespaces.WatchScope) error {
			scope.ProjectReady("proj")
			return nil
		},
	)

	require.NoError(t, err)
	assert.Equal(t, 1, lists, "the manager was rebuilt after shutdown")
	assert.Less(t, time.Since(start), 5*time.Second, "the restart wait ignored a canceled context")
}

func TestRunControllerLoop_ObservesProjectsBeforeTheNextPass(t *testing.T) {
	log := namespaces.NewDeletionLog()
	lists := 0
	err := runControllerLoop(context.Background(), log, time.Millisecond, logr.Discard(),
		func(context.Context) ([]string, error) {
			lists++
			if lists == 1 {
				return []string{"proj"}, nil
			}
			return nil, errors.New("stop listing")
		},
		func(context.Context) ([]string, error) { return nil, nil },
		func(_ context.Context, _ []string, scope *namespaces.WatchScope) error {
			scope.ProjectReady("other")
			return nil
		},
	)

	require.ErrorContains(t, err, "stop listing")
	log.Observe(nil)
	publisher := testutils.NewMockPublisher()
	require.NoError(t, namespaces.PublishDeletionNotices(context.Background(), publisher, log))
	assert.Len(t, publisher.Published, 1, "a project seen by the loop was forgotten, so its deletion would not be replayed")
}

func TestRunControllerLoop_PassesTheReadableNamespacesToThePass(t *testing.T) {
	var got []string
	err := runControllerLoop(context.Background(), namespaces.NewDeletionLog(), time.Hour, logr.Discard(),
		func(context.Context) ([]string, error) { return []string{"proj", "other"}, nil },
		func(context.Context) ([]string, error) { return []string{"proj"}, nil },
		func(_ context.Context, watched []string, _ *namespaces.WatchScope) error {
			got = watched
			return errors.New("once")
		},
	)

	require.ErrorContains(t, err, "once")
	assert.Equal(t, []string{"proj"}, got)
}

// namesPublisher records the namespace a deletion notice names.
type namesPublisher struct {
	got chan string
}

func (p namesPublisher) Publish(_ context.Context, message interface{}) error {
	if msg, ok := message.(*namespaces.NamespaceDeletedMessage); ok {
		select {
		case p.got <- msg.NamespaceName:
		default:
		}
	}
	return nil
}

func (p namesPublisher) Connect(context.Context) error { return nil }
func (p namesPublisher) Close() error                  { return nil }

// unreadableProject is a project namespace whose access review is denied, so it is listed and
// not watched.
func unreadableProject() *fakeclientset.Clientset {
	clientset := fakeclientset.NewSimpleClientset(&corev1.Namespace{ObjectMeta: metav1.ObjectMeta{
		Name:   "proj",
		Labels: map[string]string{agent.ProjectIDLabel: "p"},
	}})
	clientset.PrependReactor("create", "selfsubjectaccessreviews", func(action k8stesting.Action) (bool, runtime.Object, error) {
		review := action.(k8stesting.CreateAction).GetObject().(*authorizationv1.SelfSubjectAccessReview)
		review.Status.Allowed = false
		return true, review, nil
	})
	return clientset
}

func TestStartControllerRun_ReplaysAVanishedProjectWithoutWatchingAnUnreadableOne(t *testing.T) {
	clientset := unreadableProject()
	publisher := namesPublisher{got: make(chan string, 1)}
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	passes := 0
	done := make(chan error, 1)
	go func() {
		done <- startControllerRun(ctx, publisher, clientset, logr.Discard(), time.Millisecond, time.Millisecond,
			func(ctx context.Context, watched []string, scope *namespaces.WatchScope, deletions *namespaces.DeletionLog) error {
				passes++
				if deletions == nil {
					return errors.New("the deletion log is not connected")
				}
				if passes == 1 {
					if len(watched) != 0 {
						return fmt.Errorf("watched %v, an unreadable project must not be watched", watched)
					}
					// Gone before the next pass, which is what a deletion between rebuilds looks like.
					if err := clientset.CoreV1().Namespaces().Delete(ctx, "proj", metav1.DeleteOptions{}); err != nil {
						return err
					}
					scope.ProjectReady("proj")
					return nil
				}
				<-ctx.Done()
				return nil
			},
		)
	}()

	select {
	case name := <-publisher.got:
		assert.Equal(t, "proj", name)
	case err := <-done:
		t.Fatalf("the run ended before the vanished project was replayed: %v", err)
	case <-time.After(2 * time.Second):
		t.Fatal("the deletion the loop observed was not replayed")
	}
	cancel()
	select {
	case err := <-done:
		require.NoError(t, err)
	case <-time.After(2 * time.Second):
		t.Fatal("the run did not stop")
	}
}

func TestStartControllerRun_ThePassGetsTheLogTheLoopFills(t *testing.T) {
	clientset := unreadableProject()
	// Closed once the second pass starts, so the retry's opening publish, which finds nothing
	// owed yet, is not the notice this test waits for.
	open := make(chan struct{})
	publisher := gatedPublisher{open: open, got: make(chan string, 1)}
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	passes := 0
	done := make(chan error, 1)
	go func() {
		// The retry waits longer than this test, so the notice has to come from the log handed
		// to the pass and not from the retry's next tick.
		done <- startControllerRun(ctx, publisher, clientset, logr.Discard(), time.Millisecond, time.Hour,
			func(ctx context.Context, watched []string, scope *namespaces.WatchScope, deletions *namespaces.DeletionLog) error {
				passes++
				if deletions == nil {
					return errors.New("the deletion log is not connected")
				}
				if passes == 1 {
					if len(watched) != 0 {
						return fmt.Errorf("watched %v, an unreadable project must not be watched", watched)
					}
					if err := clientset.CoreV1().Namespaces().Delete(ctx, "proj", metav1.DeleteOptions{}); err != nil {
						return err
					}
					scope.ProjectReady("proj")
					return nil
				}
				close(open)
				if err := namespaces.PublishDeletionNotices(ctx, publisher, deletions); err != nil {
					return err
				}
				<-ctx.Done()
				return nil
			},
		)
	}()

	select {
	case name := <-publisher.got:
		assert.Equal(t, "proj", name, "the pass was given a log the loop never filled")
	case err := <-done:
		t.Fatalf("the run ended before the pass could publish the vanished project: %v", err)
	case <-time.After(2 * time.Second):
		t.Fatal("the log handed to the pass did not owe the project the loop saw disappear")
	}
	cancel()
	select {
	case err := <-done:
		require.NoError(t, err)
	case <-time.After(2 * time.Second):
		t.Fatal("the run did not stop")
	}
}

// gatedPublisher drops deletion notices until open is closed.
type gatedPublisher struct {
	open chan struct{}
	got  chan string
}

func (p gatedPublisher) Publish(_ context.Context, message interface{}) error {
	select {
	case <-p.open:
	default:
		return nil
	}
	if msg, ok := message.(*namespaces.NamespaceDeletedMessage); ok {
		select {
		case p.got <- msg.NamespaceName:
		default:
		}
	}
	return nil
}

func (p gatedPublisher) Connect(context.Context) error { return nil }
func (p gatedPublisher) Close() error                  { return nil }

func TestManagerRestConfig_RaisesClientRateLimitWithoutMutatingBase(t *testing.T) {
	base := &rest.Config{Host: "https://kubernetes.default.svc"}

	got := managerRestConfig(base)

	assert.Equal(t, "https://kubernetes.default.svc", got.Host)
	assert.Greater(t, got.QPS, float32(5))
	assert.Greater(t, got.Burst, 10)
	assert.Zero(t, base.QPS, "caller's base rest.Config must not be mutated")
	assert.Zero(t, base.Burst, "caller's base rest.Config must not be mutated")
}

func TestConnectAndPublishStartupMessages_FailsWithinTimeoutAgainstSilentBroker(t *testing.T) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	require.NoError(t, err)
	defer ln.Close()

	accepted := make(chan net.Conn, 1)
	go func() {
		conn, acceptErr := ln.Accept()
		if acceptErr == nil {
			accepted <- conn
		}
	}()
	defer func() {
		select {
		case conn := <-accepted:
			_ = conn.Close()
		default:
		}
	}()

	addr := ln.Addr().(*net.TCPAddr)
	publisher := messaging.NewPublisher(config.RabbitMQConfig{
		Host:     "127.0.0.1",
		Port:     addr.Port,
		VHost:    "vh_test",
		Queue:    "test_queue",
		User:     "user",
		Password: "pass",
	}, logr.Discard())
	defer publisher.Close()

	clientset := fakeclientset.NewSimpleClientset()
	k8sClient := &kubernetes.Client{Clientset: clientset}
	cfg := &config.AgentConfig{ClusterName: "test-cluster"}

	start := time.Now()
	err = connectAndPublishStartupMessages(
		context.Background(),
		150*time.Millisecond,
		logr.Discard(),
		publisher,
		k8sClient,
		cfg,
	)

	require.ErrorIs(t, err, context.DeadlineExceeded)
	assert.Less(t, time.Since(start), 2*time.Second)
}
