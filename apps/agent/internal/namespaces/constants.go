// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

package namespaces

import "k8s.io/apimachinery/pkg/runtime/schema"

var namespaceGVR = schema.GroupVersionResource{Version: coreV1APIVersion, Resource: "namespaces"}

var roleBindingGVR = schema.GroupVersionResource{
	Group: "rbac.authorization.k8s.io", Version: coreV1APIVersion, Resource: "rolebindings",
}

const (
	coreV1APIVersion = "v1"

	namespaceFinalizer = "airm.silogen.ai/namespace-finalizer"

	// managedGrantLabel marks the RoleBindings the agent created for a project grant, which
	// distinguishes them from the project-member binding and from bindings an administrator
	// created. The admission policy allows the agent to delete only bindings carrying it.
	managedGrantLabel = "airm.silogen.ai/managed-grant"

	// projectGrantFinalizer keeps a grant binding in place while its namespace is terminating.
	// The binding is the agent's only write access there, and the agent needs that access to
	// strip its finalizers from the namespace's objects before the namespace can finish deleting.
	projectGrantFinalizer = "airm.silogen.ai/project-grant-finalizer"

	// labelTrue is the value both the Kueue label and the managed-grant label use when set.
	labelTrue = "true"

	// clusterRoleKind is the RoleRef kind of every binding this package creates. They all
	// point at ClusterRoles; a namespaced Role is never bound here.
	clusterRoleKind = "ClusterRole"

	// PodSecurityEnforceLabel sets the Pod Security Standard every pod in a namespace must meet.
	// Project members and the services granted access can create pods in a project namespace, so
	// without it a privileged or host-mounting pod there reaches the node.
	PodSecurityEnforceLabel = "pod-security.kubernetes.io/enforce"

	KueueManagedLabel = "kueue-managed"

	KaiwoGpuPreemptionEnabledKey     = "kaiwo.silogen.ai/gpu-preemption.enabled"
	KaiwoGpuPreemptionThresholdKey   = "kaiwo.silogen.ai/gpu-preemption.threshold"
	KaiwoGpuPreemptionGracePeriodKey = "kaiwo.silogen.ai/gpu-preemption.grace-period"
	KaiwoGpuPreemptionPolicyKey      = "kaiwo.silogen.ai/gpu-preemption.policy"
)
