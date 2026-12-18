# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT
from uuid import UUID

from api_common.exceptions import ConflictException

from ..clusters.schemas import ClusterResponse, ClusterWithResources
from ..namespaces.enums import NamespaceStatus
from ..namespaces.models import Namespace
from ..quotas.enums import QuotaStatus
from ..quotas.models import Quota
from ..quotas.schemas import QuotaResponse
from .enums import ProjectStatus
from .models import Project
from .schemas import (
    GpuPreemptionConfig,
    ProjectResponse,
    ProjectsWithResourceAllocation,
    ProjectWithClusterAndQuota,
    ProjectWithResourceAllocation,
)


def flatten_gpu_preemption(config: GpuPreemptionConfig) -> dict:
    """Flatten a GpuPreemptionConfig into column names matching the Project model."""
    return {
        "gpu_preemption_enabled": config.enabled,
        "gpu_preemption_threshold": config.threshold,
        "gpu_preemption_grace_period": config.grace_period,
        "gpu_preemption_policy": config.policy,
    }


def extract_gpu_preemption_config(project: Project) -> GpuPreemptionConfig:
    return GpuPreemptionConfig(
        enabled=project.gpu_preemption_enabled,
        threshold=project.gpu_preemption_threshold,
        grace_period=project.gpu_preemption_grace_period,
        policy=project.gpu_preemption_policy,
    )


def has_gpu_preemption_changed(current: GpuPreemptionConfig, updated: GpuPreemptionConfig) -> bool:
    current_fields = current.model_dump()
    return any(v != current_fields.get(k) for k, v in updated.model_dump().items())


def map_to_project_response(project: Project) -> ProjectResponse:
    """Map a SQLAlchemy Project to a ProjectResponse, assembling the nested gpu_preemption config."""
    return ProjectResponse.model_validate(project).model_copy(
        update={"gpu_preemption": extract_gpu_preemption_config(project)}
    )


def map_to_project_with_cluster_and_quota(
    project: Project,
) -> ProjectWithClusterAndQuota:
    return ProjectWithClusterAndQuota(
        **map_to_project_response(project).model_dump(),
        quota=QuotaResponse.model_validate(project.quota),
        cluster=ClusterResponse.model_validate(project.cluster),
    )


def ensure_project_safe_to_delete(project):
    if project.status == ProjectStatus.DELETING:
        raise ConflictException("Project is already marked for deletion")


def resolve_project_status(namespace: Namespace, quota: Quota, project: Project) -> tuple[ProjectStatus, str]:
    # Build reason text from components
    reasons = []
    if namespace.status_reason:
        reasons.append(f"namespace: {namespace.status_reason}")
    if quota.status_reason:
        reasons.append(f"quota: {quota.status_reason}")
    reason_text = "; ".join(reasons)

    if project.status == ProjectStatus.DELETING:
        # A deletion that cannot finish (e.g. the cluster cannot remove the quota) must say why.
        return ProjectStatus.DELETING, f"Project is being deleted. {reason_text}".strip()

    component_states = [("namespace", namespace.status), ("quota", quota.status)]

    # Priority 1: Any component failed -> Project failed
    if namespace.status == NamespaceStatus.FAILED or quota.status == QuotaStatus.FAILED:
        failed_components = [
            component
            for component, status in component_states
            if status in (NamespaceStatus.FAILED, QuotaStatus.FAILED)
        ]
        return ProjectStatus.FAILED, f"Failed components: {', '.join(failed_components)}. {reason_text}"

    # Priority 2: All components ready -> Project ready
    if namespace.status == NamespaceStatus.ACTIVE and quota.status == QuotaStatus.READY:
        return ProjectStatus.READY, f"All components ready. {reason_text}"

    # Priority 3: All components pending -> Project pending
    if namespace.status == NamespaceStatus.PENDING and quota.status == QuotaStatus.PENDING:
        return ProjectStatus.PENDING, f"All components pending. {reason_text}"

    # Priority 4: Mixed states (some ready, some pending) -> Partially ready
    ready_components = [
        name for name, status in component_states if status in (NamespaceStatus.ACTIVE, QuotaStatus.READY)
    ]
    pending_components = [
        name for name, status in component_states if status in (NamespaceStatus.PENDING, QuotaStatus.PENDING)
    ]

    if ready_components and pending_components:
        return (
            ProjectStatus.PARTIALLY_READY,
            f"Ready: {', '.join(ready_components)}; Pending: {', '.join(pending_components)}. {reason_text}",
        )

    # Default: Unknown/unexpected state -> Failed
    return ProjectStatus.FAILED, f"Unknown component states detected. {reason_text}"


def build_projects_with_allocations(
    projects: list[Project], clusters_with_resources: dict[UUID, ClusterWithResources]
) -> ProjectsWithResourceAllocation:
    projects_list = []
    for project in projects:
        project_response = map_to_project_response(project)
        project_with_allocation = ProjectWithResourceAllocation(
            **project_response.model_dump(),
            quota=QuotaResponse.model_validate(project.quota),
            cluster=clusters_with_resources[project.cluster.id],
        )
        projects_list.append(project_with_allocation)

    return ProjectsWithResourceAllocation(data=projects_list)
