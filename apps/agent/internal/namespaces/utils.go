// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

package namespaces

import (
	"context"
	"fmt"
	"reflect"
	"strconv"
	"strings"
	"time"

	agent "github.com/silogen/agent/internal/common"
	"github.com/silogen/agent/internal/config"
	"github.com/silogen/agent/internal/messaging"
	corev1 "k8s.io/api/core/v1"
	rbacv1 "k8s.io/api/rbac/v1"
	"k8s.io/apimachinery/pkg/api/errors"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	ctrl "sigs.k8s.io/controller-runtime"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/controller/controllerutil"
)

type namespaceStatusEvent struct {
	NamespaceName string
	ProjectID     string
	Status        NamespaceStatus
	GpuPreemption *GpuPreemptionStatus
}

func extractProjectIDFromNamespace(ns *corev1.Namespace) string {
	if ns == nil || ns.Labels == nil {
		return ""
	}
	return ns.Labels[agent.ProjectIDLabel]
}

// mapK8sPhaseToNamespaceStatus maps Kubernetes namespace phase to NamespaceStatus.
func mapK8sPhaseToNamespaceStatus(phase string) NamespaceStatus {
	if phase == "" {
		return NamespaceStatusFailed
	}

	switch phase {
	case "Active":
		return NamespaceStatusActive
	case "Terminating":
		return NamespaceStatusTerminating
	case "Pending":
		return NamespaceStatusPending
	default:
		return NamespaceStatusFailed
	}
}

// applyPodSecurityLevel sets a project namespace's Pod Security level, overriding whatever the
// namespace carried, and reports whether it changed anything. An empty level leaves the label to
// whoever enforces pod security on the cluster instead.
func applyPodSecurityLevel(ns *corev1.Namespace, level string) bool {
	if level == "" || extractProjectIDFromNamespace(ns) == "" || ns.Labels[PodSecurityEnforceLabel] == level {
		return false
	}
	// A project id only exists when Labels is set, so the assignment cannot panic.
	ns.Labels[PodSecurityEnforceLabel] = level
	return true
}

// BuildNamespaceManifest creates a Kubernetes namespace manifest with required labels.
func BuildNamespaceManifest(name, projectID string) *corev1.Namespace {
	return &corev1.Namespace{
		ObjectMeta: metav1.ObjectMeta{
			Name: name,
			Labels: map[string]string{
				agent.ProjectIDLabel: projectID,
				KueueManagedLabel:    labelTrue,
			},
		},
	}
}

// GetNamespaceStatusReason returns a human-readable reason for the namespace status.
func GetNamespaceStatusReason(status NamespaceStatus) string {
	switch status {
	case NamespaceStatusDeleted:
		return "Namespace has been deleted"
	case NamespaceStatusActive:
		return "Namespace is active"
	case NamespaceStatusTerminating:
		return "Namespace is terminating"
	case NamespaceStatusPending:
		return "Namespace is pending"
	case NamespaceStatusDeleteFailed:
		return "Namespace deletion failed"
	case NamespaceStatusFailed:
		return "Unknown namespace phase: Unknown"
	default:
		return "Unknown namespace status"
	}
}

// HandleDeletion publishes a terminating status and removes the namespace finalizer.
//
// The caller must check that the object is being deleted before calling this function.
// If publishing fails, it returns the publish error and leaves the finalizer in place so the controller will retry.
func HandleDeletion(
	ctx context.Context,
	c client.Client,
	publisher messaging.MessagePublisher,
	obj client.Object,
) error {
	if !controllerutil.ContainsFinalizer(obj, namespaceFinalizer) {
		return nil
	}

	projectID := ""
	if labels := obj.GetLabels(); labels != nil {
		projectID = labels[agent.ProjectIDLabel]
	}

	event := namespaceStatusEvent{
		NamespaceName: obj.GetName(),
		ProjectID:     projectID,
		Status:        NamespaceStatusTerminating,
	}
	if err := publishNamespaceStatus(ctx, publisher, event); err != nil {
		return err
	}

	return agent.RemoveFinalizer(ctx, c, obj, namespaceFinalizer)
}

func gpuPreemptionStatusFromNamespace(ctx context.Context, ns *corev1.Namespace) *GpuPreemptionStatus {
	log := ctrl.LoggerFrom(ctx)
	s := &GpuPreemptionStatus{}
	if ns == nil || ns.Annotations == nil {
		return s
	}
	ann := ns.Annotations
	if v, ok := ann[KaiwoGpuPreemptionEnabledKey]; ok {
		if enabled, err := strconv.ParseBool(v); err == nil {
			s.Enabled = enabled
		} else {
			log.Info("ignoring unparseable gpu-preemption.enabled annotation",
				"namespace", ns.Name, "value", v)
		}
	}
	if v, ok := ann[KaiwoGpuPreemptionThresholdKey]; ok {
		if n, err := strconv.Atoi(v); err != nil {
			log.Info("ignoring unparseable gpu-preemption.threshold annotation",
				"namespace", ns.Name, "value", v)
		} else {
			s.Threshold = &n
		}
	}
	if v, ok := ann[KaiwoGpuPreemptionGracePeriodKey]; ok {
		if d, err := time.ParseDuration(v); err != nil {
			log.Info("ignoring unparseable gpu-preemption.grace-period annotation (expected Go duration e.g. 1800s)",
				"namespace", ns.Name, "value", v)
		} else {
			seconds := int(d / time.Second)
			s.GracePeriod = &seconds
		}
	}
	if v, ok := ann[KaiwoGpuPreemptionPolicyKey]; ok {
		var matched *GpuPreemptionPolicy
		for _, candidate := range AllGpuPreemptionPolicies {
			if strings.EqualFold(v, string(candidate)) {
				matched = &candidate
				break
			}
		}
		if matched != nil {
			s.Policy = matched
		} else {
			log.Info("ignoring unrecognized gpu-preemption.policy annotation (must be OnPressure or Always)",
				"namespace", ns.Name, "value", v)
		}
	}
	return s
}

func mergeKaiwoAnnotations(existing, manifestAnnotations map[string]string) map[string]string {
	const kaiwoPrefix = "kaiwo.silogen.ai/"
	out := make(map[string]string)
	for k, v := range existing {
		out[k] = v
	}
	for k, v := range manifestAnnotations {
		if strings.HasPrefix(k, kaiwoPrefix) {
			out[k] = v
		}
	}
	for k := range existing {
		if strings.HasPrefix(k, kaiwoPrefix) {
			if _, ok := manifestAnnotations[k]; !ok {
				delete(out, k)
			}
		}
	}
	return out
}

func publishNamespaceStatus(
	ctx context.Context,
	publisher messaging.MessagePublisher,
	event namespaceStatusEvent,
) error {
	log := ctrl.LoggerFrom(ctx)
	if event.ProjectID == "" {
		msg := &UnmanagedNamespaceMessage{
			MessageType:     messaging.MessageTypeUnmanagedNamespace,
			NamespaceName:   event.NamespaceName,
			NamespaceStatus: event.Status,
		}
		if err := publisher.Publish(ctx, msg); err != nil {
			return err
		}
		log.Info("published unmanaged namespace status",
			"namespace", event.NamespaceName,
			"status", event.Status,
		)
		return nil
	}

	reason := GetNamespaceStatusReason(event.Status)
	msg := &ProjectNamespaceStatusMessage{
		MessageType:   messaging.MessageTypeProjectNamespaceStatus,
		ProjectID:     event.ProjectID,
		Status:        event.Status,
		StatusReason:  &reason,
		GpuPreemption: event.GpuPreemption,
	}
	if err := publisher.Publish(ctx, msg); err != nil {
		return err
	}
	log.Info("published namespace status",
		"namespace", event.NamespaceName,
		"project_id", event.ProjectID,
		"status", event.Status,
	)
	return nil
}

func handleDeleted(ctx context.Context, publisher messaging.MessagePublisher, namespaceName string) error {
	log := ctrl.LoggerFrom(ctx)

	log.Info("namespace completely deleted from cluster", "namespace", namespaceName)
	if err := publishNamespaceDeletedMessage(ctx, publisher, namespaceName); err != nil {
		log.Error(err, "failed to publish deletion status")
		return err
	}

	log.Info("namespace deletion status published successfully", "namespace", namespaceName)
	return nil
}

func publishNamespaceDeletedMessage(ctx context.Context, publisher messaging.MessagePublisher, namespaceName string) error {
	log := ctrl.LoggerFrom(ctx)

	msg := &NamespaceDeletedMessage{
		MessageType:   messaging.MessageTypeNamespaceDeleted,
		NamespaceName: namespaceName,
	}
	if err := publisher.Publish(ctx, msg); err != nil {
		return err
	}
	log.Info("published namespace deletion by name",
		"namespace", namespaceName,
	)
	return nil
}

// ensureProjectRoleBindings creates the project-member binding and one binding per grant in a
// project namespace, deletes grant bindings whose grant was removed, and returns the names of
// the bindings it created.
func ensureProjectRoleBindings(
	ctx context.Context, c client.Client, ns *corev1.Namespace, grants []config.ProjectGrant,
) ([]string, error) {
	desired := desiredProjectRoleBindings(ns, grants)
	if err := duplicateBindingNames(desired); err != nil {
		return nil, err
	}

	// Remove stale grants before creating, so a grant whose new name collides with a binding
	// that is about to be pruned fails on the leftover instead of silently keeping it.
	if err := pruneGrantBindings(ctx, c, ns, desired); err != nil {
		return nil, err
	}

	var created []string
	for _, rb := range desired {
		ok, err := ensureRoleBinding(ctx, c, rb)
		if err != nil {
			return created, err
		}
		if ok {
			created = append(created, rb.Name)
		}
	}
	return created, nil
}

func desiredProjectRoleBindings(ns *corev1.Namespace, grants []config.ProjectGrant) []*rbacv1.RoleBinding {
	bindings := make([]*rbacv1.RoleBinding, 0, len(grants)+1)
	bindings = append(bindings, projectMemberRoleBinding(ns))
	for _, grant := range grants {
		bindings = append(bindings, projectGrantRoleBinding(ns, grant))
	}
	return bindings
}

// duplicateBindingNames reports two grants that produce the same RoleBinding name. The name is
// the fields joined with hyphens, so a hyphen inside a field can make different grants collide.
func duplicateBindingNames(bindings []*rbacv1.RoleBinding) error {
	seen := map[string]bool{}
	for _, rb := range bindings {
		if seen[rb.Name] {
			return fmt.Errorf("two project grants produce the same RoleBinding name %q", rb.Name)
		}
		seen[rb.Name] = true
	}
	return nil
}

// pruneGrantBindings deletes grant bindings in the namespace that are no longer configured.
// Only bindings carrying the agent's label are considered, so the project-member binding and
// bindings created by an administrator are left alone.
func pruneGrantBindings(
	ctx context.Context, c client.Client, ns *corev1.Namespace, desired []*rbacv1.RoleBinding,
) error {
	keep := map[string]bool{}
	for _, rb := range desired {
		if rb.Labels[managedGrantLabel] == labelTrue {
			keep[rb.Name] = true
		}
	}

	var existing rbacv1.RoleBindingList
	if err := c.List(ctx, &existing, client.InNamespace(ns.Name), client.MatchingLabels{managedGrantLabel: labelTrue}); err != nil {
		return fmt.Errorf("list project grant bindings: %w", err)
	}
	for i := range existing.Items {
		rb := &existing.Items[i]
		if keep[rb.Name] {
			continue
		}
		if err := releaseGrantBinding(ctx, c, rb); err != nil {
			return err
		}
	}
	return nil
}

// grantBindingsHeld reports whether any grant binding in the namespace still carries the agent's
// finalizer, which is what keeps it, and the access it grants, through namespace teardown.
// ownHeld reports the same for the agent's own grant. A retry can still read the namespace
// only while that one remains.
func grantBindingsHeld(
	ctx context.Context, c client.Client, ns *corev1.Namespace, own config.ProjectGrant, hasOwn bool,
) (anyHeld, ownHeld bool, err error) {
	var existing rbacv1.RoleBindingList
	if err = c.List(ctx, &existing, client.InNamespace(ns.Name), client.MatchingLabels{managedGrantLabel: labelTrue}); err != nil {
		return false, false, fmt.Errorf("list project grant bindings: %w", err)
	}
	for i := range existing.Items {
		if !controllerutil.ContainsFinalizer(&existing.Items[i], projectGrantFinalizer) {
			continue
		}
		anyHeld = true
		if hasOwn && bindingIsOwn(&existing.Items[i], own) {
			ownHeld = true
		}
	}
	return anyHeld, ownHeld, nil
}

// bindingIsOwn reports whether the binding is the agent's own grant, matched by subject rather
// than by name: the name joins several fields and is not a reliable identity.
func bindingIsOwn(rb *rbacv1.RoleBinding, own config.ProjectGrant) bool {
	for i := range rb.Subjects {
		subject := rb.Subjects[i]
		if subject.Kind == rbacv1.ServiceAccountKind &&
			subject.Name == own.ServiceAccount && subject.Namespace == own.Namespace {
			return true
		}
	}
	return false
}

// ownGrant returns the grant the agent uses itself, when one is marked.
func ownGrant(grants []config.ProjectGrant) (config.ProjectGrant, bool) {
	for _, grant := range grants {
		if grant.Own == "true" {
			return grant, true
		}
	}
	return config.ProjectGrant{}, false
}

// finalizersOtherThanGrants names the finalizers, other than the grant bindings' own, that still
// hold objects in a terminating namespace, as the namespace controller reports them. The agent
// cannot list other controllers' kinds, but the namespace controller sees every one. Until it
// has reported, the namespace's contents are unknown and the answer is to wait.
func finalizersOtherThanGrants(ns *corev1.Namespace) string {
	for _, condition := range ns.Status.Conditions {
		if condition.Type != corev1.NamespaceFinalizersRemaining {
			continue
		}
		if condition.Status != corev1.ConditionTrue {
			return ""
		}
		_, list, found := strings.Cut(condition.Message, ": ")
		if !found {
			return condition.Message
		}
		var others []string
		for _, entry := range strings.Split(list, ", ") {
			finalizer, _, _ := strings.Cut(entry, " in ")
			if finalizer != projectGrantFinalizer {
				others = append(others, finalizer)
			}
		}
		return strings.Join(others, ", ")
	}
	return "not yet reported by the namespace controller"
}

// releaseGrantBindings removes the finalizer from every grant binding in the namespace, which
// lets a terminating namespace take the bindings with it. The caller's own grant goes last:
// releasing it first, then failing on another binding, leaves a retry that can no longer read
// the namespace and so never reaches the bindings that remain.
func releaseGrantBindings(
	ctx context.Context, c client.Client, ns *corev1.Namespace, own config.ProjectGrant, hasOwn bool,
) error {
	var existing rbacv1.RoleBindingList
	if err := c.List(ctx, &existing, client.InNamespace(ns.Name), client.MatchingLabels{managedGrantLabel: labelTrue}); err != nil {
		return fmt.Errorf("list project grant bindings: %w", err)
	}
	release := func(rb *rbacv1.RoleBinding) error {
		if !controllerutil.ContainsFinalizer(rb, projectGrantFinalizer) {
			return nil
		}
		if err := agent.RemoveFinalizer(ctx, c, rb, projectGrantFinalizer); err != nil {
			return fmt.Errorf("release project grant binding %s: %w", rb.Name, err)
		}
		return nil
	}
	for i := range existing.Items {
		rb := &existing.Items[i]
		if hasOwn && bindingIsOwn(rb, own) {
			continue
		}
		if err := release(rb); err != nil {
			return err
		}
	}
	if !hasOwn {
		return nil
	}
	for i := range existing.Items {
		if err := release(&existing.Items[i]); err != nil {
			return err
		}
	}
	return nil
}

// releaseGrantBinding drops the binding's finalizer and deletes it.
func releaseGrantBinding(ctx context.Context, c client.Client, rb *rbacv1.RoleBinding) error {
	if controllerutil.ContainsFinalizer(rb, projectGrantFinalizer) {
		if err := agent.RemoveFinalizer(ctx, c, rb, projectGrantFinalizer); err != nil {
			return fmt.Errorf("release project grant binding %s: %w", rb.Name, err)
		}
	}
	if err := c.Delete(ctx, rb); err != nil && !errors.IsNotFound(err) {
		return fmt.Errorf("delete project grant binding %s: %w", rb.Name, err)
	}
	return nil
}

func namespaceOwnedObjectMeta(ns *corev1.Namespace, name string) metav1.ObjectMeta {
	return metav1.ObjectMeta{
		Name:      name,
		Namespace: ns.Name,
		OwnerReferences: []metav1.OwnerReference{{
			APIVersion:         coreV1APIVersion,
			Kind:               "Namespace",
			Name:               ns.Name,
			UID:                ns.UID,
			Controller:         boolPtr(true),
			BlockOwnerDeletion: boolPtr(true),
		}},
	}
}

func boolPtr(b bool) *bool {
	return &b
}

func projectMemberRoleBinding(ns *corev1.Namespace) *rbacv1.RoleBinding {
	return &rbacv1.RoleBinding{
		ObjectMeta: namespaceOwnedObjectMeta(ns, "project-member-role-binding"),
		RoleRef: rbacv1.RoleRef{
			APIGroup: rbacv1.GroupName,
			Kind:     clusterRoleKind,
			Name:     "airm-project-member",
		},
		Subjects: []rbacv1.Subject{
			// Backwards compatibility, since the prefix was previously 'oidc'
			{
				Kind:     rbacv1.GroupKind,
				Name:     "oidc" + ns.Name,
				APIGroup: rbacv1.GroupName,
			},
			// The kubernetes cluster applies an OIDC prefix of 'oidc:', so we adjust the group to expect that
			{
				Kind:     rbacv1.GroupKind,
				Name:     "oidc:" + ns.Name,
				APIGroup: rbacv1.GroupName,
			},
		},
	}
}

// projectGrantRoleBinding names the binding after its role and subject, so changing a grant
// creates a new binding and the previous one, under its old name, is pruned. The name joins the
// fields with hyphens, which is ambiguous when a field itself contains a hyphen;
// duplicateBindingNames rejects that instead of keeping the wrong grant.
func projectGrantRoleBinding(ns *corev1.Namespace, grant config.ProjectGrant) *rbacv1.RoleBinding {
	meta := namespaceOwnedObjectMeta(ns, grant.BindingName())
	meta.Labels = map[string]string{managedGrantLabel: labelTrue}
	meta.Finalizers = []string{projectGrantFinalizer}
	return &rbacv1.RoleBinding{
		ObjectMeta: meta,
		RoleRef:    grantRoleRef(grant.ClusterRole),
		Subjects:   []rbacv1.Subject{grantSubject(grant)},
	}
}

func grantRoleRef(clusterRole string) rbacv1.RoleRef {
	return rbacv1.RoleRef{
		APIGroup: rbacv1.GroupName,
		Kind:     clusterRoleKind,
		Name:     clusterRole,
	}
}

func grantSubject(grant config.ProjectGrant) rbacv1.Subject {
	return rbacv1.Subject{
		Kind:      rbacv1.ServiceAccountKind,
		Name:      grant.ServiceAccount,
		Namespace: grant.Namespace,
	}
}

// ensureRoleBinding creates rb unless a binding with its name already exists, reporting
// whether it created one. A grant binding that already exists with a different role or subject
// is an error: roleRef is immutable, so the reconciler cannot repair it.
func ensureRoleBinding(ctx context.Context, c client.Client, rb *rbacv1.RoleBinding) (bool, error) {
	existing := &rbacv1.RoleBinding{}
	err := c.Get(ctx, client.ObjectKey{Namespace: rb.Namespace, Name: rb.Name}, existing)
	if err == nil {
		// The desired binding decides. The project-member binding carries no managed label,
		// so a pre-existing copy of it keeps its legacy subjects. A grant binding is checked
		// even when the object already in the cluster is unlabeled. A matching unlabeled one
		// was made by an administrator and stays theirs: the rolebinding admission guard
		// rejects the agent adding its label, and a label would let the agent delete it.
		if rb.Labels[managedGrantLabel] == labelTrue && !grantBindingMatches(existing, rb) {
			return false, fmt.Errorf(
				"RoleBinding %s/%s exists with a different role or subject and cannot be updated",
				rb.Namespace, rb.Name,
			)
		}
		return false, restoreGrantFinalizer(ctx, c, existing)
	}
	if !errors.IsNotFound(err) {
		return false, err
	}

	if err := c.Create(ctx, rb); err != nil {
		if errors.IsAlreadyExists(err) {
			return false, nil
		}
		return false, err
	}
	return true, nil
}

// restoreGrantFinalizer puts the grant finalizer back on a binding the agent created, such as one
// from before the finalizer existed. Without it the binding can be deleted from under the project
// teardown, which would take the agent's access away while workload finalizers are still pending.
// A binding already being deleted cannot gain a finalizer.
func restoreGrantFinalizer(ctx context.Context, c client.Client, existing *rbacv1.RoleBinding) error {
	if existing.Labels[managedGrantLabel] != labelTrue || !existing.DeletionTimestamp.IsZero() ||
		controllerutil.ContainsFinalizer(existing, projectGrantFinalizer) {
		return nil
	}
	patch := client.MergeFrom(existing.DeepCopy())
	controllerutil.AddFinalizer(existing, projectGrantFinalizer)
	if err := c.Patch(ctx, existing, patch); err != nil && !errors.IsNotFound(err) {
		return fmt.Errorf("restore finalizer on RoleBinding %s/%s: %w", existing.Namespace, existing.Name, err)
	}
	return nil
}

func grantBindingMatches(existing, desired *rbacv1.RoleBinding) bool {
	return existing.RoleRef == desired.RoleRef && reflect.DeepEqual(existing.Subjects, desired.Subjects)
}
