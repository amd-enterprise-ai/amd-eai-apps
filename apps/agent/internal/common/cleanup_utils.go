// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

package common

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"

	"github.com/go-logr/logr"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"k8s.io/apimachinery/pkg/types"
	"k8s.io/client-go/dynamic"
	"k8s.io/client-go/kubernetes"
)

type terminatingOnlyKey struct{}

// WithTerminatingOnly limits the cleanup run in ctx to project namespaces that are already being
// deleted, leaving live projects and their finalizers alone.
func WithTerminatingOnly(ctx context.Context) context.Context {
	return context.WithValue(ctx, terminatingOnlyKey{}, true)
}

// TerminatingOnly reports whether ctx carries WithTerminatingOnly.
func TerminatingOnly(ctx context.Context) bool {
	only, ok := ctx.Value(terminatingOnlyKey{}).(bool)
	return ok && only
}

// ListManagedNamespaceNames returns the names of all namespaces labeled with ProjectIDLabel, or
// only the terminating ones when ctx carries WithTerminatingOnly.
func ListManagedNamespaceNames(ctx context.Context, clientset kubernetes.Interface) ([]string, error) {
	nsList, err := clientset.CoreV1().Namespaces().List(ctx, metav1.ListOptions{
		LabelSelector: ProjectIDLabel,
	})
	if err != nil {
		return nil, fmt.Errorf("list managed namespaces: %w", err)
	}
	names := make([]string, 0, len(nsList.Items))
	for i := range nsList.Items {
		if TerminatingOnly(ctx) && nsList.Items[i].DeletionTimestamp.IsZero() {
			continue
		}
		names = append(names, nsList.Items[i].Name)
	}
	return names, nil
}

// ErrFinalizersPending means at least one object is not deleting yet. Its reconciler adds the
// finalizer whenever the deletion timestamp is empty, including to an object that has none
// at the time of the list, so the caller has to retry before giving up the access needed to
// remove it.
var ErrFinalizersPending = errors.New("objects are not yet deleting and may still gain finalizers")

// StripFinalizer removes finalizer from resources matching gvr in the given namespace.
// Pass empty namespace for cluster-scoped resources. With onlyDeleting set, any object that
// is not yet deleting is left untouched and ErrFinalizersPending is returned, whether or not
// it carries the finalizer yet.
func StripFinalizer(
	ctx context.Context, dynamicClient dynamic.Interface, log logr.Logger, dryRun bool,
	gvr schema.GroupVersionResource, namespace, finalizer string, onlyDeleting bool,
) error {
	client := resourceClient(dynamicClient, gvr, namespace)

	list, err := client.List(ctx, metav1.ListOptions{})
	if err != nil {
		if apierrors.IsNotFound(err) {
			log.Info("resource type not installed, skipping", "gvr", gvr.String())
			return nil
		}
		// A refusal is not evidence that the objects are gone: a missing grant is refused the
		// same way while they still carry finalizers, so it has to fail the caller.
		return fmt.Errorf("list %s in %s: %w", gvr.Resource, namespace, err)
	}

	var errs []error
	pending := false
	for i := range list.Items {
		item := &list.Items[i]
		if onlyDeleting && item.GetDeletionTimestamp().IsZero() {
			pending = true
			continue
		}
		if !containsFinalizer(item.GetFinalizers(), finalizer) {
			continue
		}

		if dryRun {
			log.Info("[dry-run] would strip finalizer",
				"gvr", gvr.String(), "namespace", item.GetNamespace(), "name", item.GetName(), "finalizer", finalizer)
			continue
		}

		newFinalizers := removeFinalizer(item.GetFinalizers(), finalizer)
		patch, err := json.Marshal(map[string]interface{}{
			"metadata": map[string]interface{}{
				"finalizers": newFinalizers,
			},
		})
		if err != nil {
			errs = append(errs, fmt.Errorf("marshal patch for %s/%s: %w", item.GetNamespace(), item.GetName(), err))
			continue
		}
		if _, err := client.Patch(ctx, item.GetName(), types.MergePatchType, patch, metav1.PatchOptions{}); err != nil {
			if apierrors.IsNotFound(err) {
				continue
			}
			errs = append(errs, fmt.Errorf("patch %s/%s: %w", item.GetNamespace(), item.GetName(), err))
			continue
		}
		log.Info("stripped finalizer",
			"gvr", gvr.String(), "namespace", item.GetNamespace(), "name", item.GetName(), "finalizer", finalizer)
	}
	if pending {
		errs = append(errs, ErrFinalizersPending)
	}
	return errors.Join(errs...)
}

func resourceClient(dynamicClient dynamic.Interface, gvr schema.GroupVersionResource, namespace string) dynamic.ResourceInterface {
	if namespace == "" {
		return dynamicClient.Resource(gvr)
	}
	return dynamicClient.Resource(gvr).Namespace(namespace)
}

func containsFinalizer(finalizers []string, target string) bool {
	for _, f := range finalizers {
		if f == target {
			return true
		}
	}
	return false
}

func removeFinalizer(finalizers []string, target string) []string {
	var result []string
	for _, f := range finalizers {
		if f != target {
			result = append(result, f)
		}
	}
	return result
}
