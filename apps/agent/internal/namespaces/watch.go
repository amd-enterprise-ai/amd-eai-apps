// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

package namespaces

import (
	"context"
	"fmt"
	"sort"
	"sync"

	"golang.org/x/sync/errgroup"
	authorizationv1 "k8s.io/api/authorization/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/client-go/kubernetes"

	agent "github.com/silogen/agent/internal/common"
)

// accessReviewConcurrency is how many namespace access reviews run at once. The client's rate
// limit is what bounds the requests; this only keeps a large cluster from starting one
// goroutine per namespace.
const accessReviewConcurrency = 32

// ProjectNamespaceNames lists every project namespace, including one the agent cannot
// read yet. A rebuild compares this list with the previous one to notice a deletion
// the stopped controller can no longer see.
func ProjectNamespaceNames(ctx context.Context, clientset kubernetes.Interface) ([]string, error) {
	list, err := clientset.CoreV1().Namespaces().List(ctx, metav1.ListOptions{LabelSelector: agent.ProjectIDLabel})
	if err != nil {
		return nil, fmt.Errorf("failed to list project namespaces: %w", err)
	}
	names := make([]string, 0, len(list.Items))
	for i := range list.Items {
		names = append(names, list.Items[i].Name)
	}
	sort.Strings(names)
	return names, nil
}

// ReadableProjectNamespaces lists the project namespaces the agent can already read in. The
// agent's namespaced reads come only from the grant binding it creates in each project
// namespace, so an informer started in a namespace without one never syncs; such a namespace
// is left out until the agent has bound its grant there, at which point WatchScope reports it.
func ReadableProjectNamespaces(ctx context.Context, clientset kubernetes.Interface) ([]string, error) {
	names, err := ProjectNamespaceNames(ctx, clientset)
	if err != nil {
		return nil, err
	}
	allowed := make([]bool, len(names))
	group, groupCtx := errgroup.WithContext(ctx)
	group.SetLimit(accessReviewConcurrency)
	for i, name := range names {
		group.Go(func() error {
			ok, err := canWatchSecrets(groupCtx, clientset, name)
			if err != nil {
				return err
			}
			allowed[i] = ok
			return nil
		})
	}
	if err := group.Wait(); err != nil {
		return nil, err
	}
	var readable []string
	for i, name := range names {
		if allowed[i] {
			readable = append(readable, name)
		}
	}
	return readable, nil
}

func canWatchSecrets(ctx context.Context, clientset kubernetes.Interface, namespace string) (bool, error) {
	review := &authorizationv1.SelfSubjectAccessReview{
		Spec: authorizationv1.SelfSubjectAccessReviewSpec{
			ResourceAttributes: &authorizationv1.ResourceAttributes{
				Namespace: namespace, Verb: "watch", Resource: "secrets",
			},
		},
	}
	answer, err := clientset.AuthorizationV1().SelfSubjectAccessReviews().Create(ctx, review, metav1.CreateOptions{})
	if err != nil {
		return false, fmt.Errorf("failed to check access to namespace %s: %w", namespace, err)
	}
	return answer.Status.Allowed, nil
}

// WatchScope is the set of project namespaces the running controller manager watches. The
// manager's watches are fixed when it starts, so the first project namespace that appears or
// disappears calls Restart once; the caller rebuilds the manager with the new set.
type WatchScope struct {
	watched map[string]bool
	restart func()
	once    sync.Once
	changed bool
	mu      sync.Mutex
}

// NewWatchScope records the namespaces a manager was started with.
func NewWatchScope(watched []string, restart func()) *WatchScope {
	set := make(map[string]bool, len(watched))
	for _, name := range watched {
		set[name] = true
	}
	return &WatchScope{watched: set, restart: restart}
}

// ProjectReady reports a project namespace whose grant bindings exist. Nil-safe.
func (s *WatchScope) ProjectReady(name string) {
	if s != nil && !s.watched[name] {
		s.trigger()
	}
}

// ProjectGone reports a namespace that no longer exists. Nil-safe.
func (s *WatchScope) ProjectGone(name string) {
	if s != nil && s.watched[name] {
		s.trigger()
	}
}

// Changed reports whether the watched set no longer matches the cluster.
func (s *WatchScope) Changed() bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.changed
}

func (s *WatchScope) trigger() {
	s.mu.Lock()
	s.changed = true
	s.mu.Unlock()
	s.once.Do(s.restart)
}
