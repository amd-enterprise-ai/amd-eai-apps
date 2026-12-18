# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Workload syncer for polling framework."""

from datetime import UTC, datetime, timedelta

from kubernetes_asyncio.client import ApiException
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from ..dispatch.kube_client import KubernetesClient
from .config import WORKLOAD_UPDATE_GRACE_PERIOD
from .constants import (
    DEPLOYMENT_RESOURCE_PLURAL,
    JOB_RESOURCE_PLURAL,
    WORKLOAD_ID_LABEL,
)
from .enums import WorkloadStatus
from .models import Workload
from .repository import get_workloads
from .utils import derive_deployment_status, derive_job_status

# DELETED is terminal: a deleted workload is never read from the cluster again, even if
# something labelled with its id is still there. Re-reading every deleted row on every pass
# adds two API calls per historical row, and with enough history that delays every live
# workload's status by minutes. Marking a row DELETED is therefore reserved for a confirmed
# absence or an explicit delete.
SYNCED_WORKLOAD_STATUSES: list[WorkloadStatus] = [
    status for status in WorkloadStatus if status != WorkloadStatus.DELETED
]


class WorkloadStatusUnreadable(Exception):
    """The cluster could not be asked about a workload, so its absence is unconfirmed."""


async def _get_workload_status(
    kube_client: KubernetesClient, workload_id: str, namespace: str
) -> tuple[WorkloadStatus | None, str | None]:
    """Get the status from the workload's Deployment or Job in Kubernetes.

    Checks Deployments first (higher precedence), then Jobs.
    Returns a tuple of (status, resource_type) where resource_type is 'deployments' or 'jobs'.
    Returns (None, None) only when the namespace is gone, or both listings answered and neither
    holds the workload; a lookup that fails raises WorkloadStatusUnreadable, because reading a
    failed lookup as "gone" would mark a live workload Deleted, and deleted workloads are never
    synced again.
    """
    label_selector = f"{WORKLOAD_ID_LABEL}={workload_id}"

    # AIWB reads Deployments and Jobs only through the project role inside each project namespace,
    # which goes with the namespace. So a deleted project is recognised from the namespace itself,
    # and the listings below are only asked of a namespace that still exists.
    try:
        await kube_client.core_v1.read_namespace(name=namespace)
    except ApiException as error:
        if error.status == 404:
            return None, None
        raise WorkloadStatusUnreadable(f"cannot read namespace {namespace} for workload {workload_id}") from error
    except Exception as error:
        raise WorkloadStatusUnreadable(f"cannot read namespace {namespace} for workload {workload_id}") from error

    try:
        deployments = await kube_client.apps_v1.list_namespaced_deployment(
            namespace=namespace,
            label_selector=label_selector,
        )
    except Exception as error:
        raise WorkloadStatusUnreadable(f"cannot list deployments for workload {workload_id}") from error
    if deployments.items:
        return derive_deployment_status(deployments.items[0].status), DEPLOYMENT_RESOURCE_PLURAL

    try:
        jobs = await kube_client.batch_v1.list_namespaced_job(
            namespace=namespace,
            label_selector=label_selector,
        )
    except Exception as error:
        raise WorkloadStatusUnreadable(f"cannot list jobs for workload {workload_id}") from error
    if jobs.items:
        return derive_job_status(jobs.items[0].status), JOB_RESOURCE_PLURAL

    return None, None


def _within_creation_grace(workload: Workload) -> bool:
    return datetime.now(UTC) < workload.created_at + timedelta(seconds=WORKLOAD_UPDATE_GRACE_PERIOD)


async def _update_workload_status_from_k8s(
    session: AsyncSession, workload: Workload, kube_client: KubernetesClient
) -> str | None:
    """Update workload status based on Kubernetes resource state.

    Reads status from Deployments/Jobs and updates the database accordingly. A workload with no
    resource is marked DELETED once it is past its creation grace period; one whose lookup
    failed keeps its status, so the next pass can still find it.

    Returns the resource type if a resource was found, None otherwise.
    """
    workload_id = str(workload.id)

    workload = await session.merge(workload)

    try:
        new_status, resource_type = await _get_workload_status(kube_client, workload_id, workload.namespace)
    except WorkloadStatusUnreadable as error:
        # Warning without a traceback: a lasting outage would otherwise log one per workload per pass.
        logger.warning(f"{error} ({error.__cause__!r}); leaving it as {workload.status} until the cluster answers")
        return None

    if new_status:
        try:
            if workload.status != new_status:
                logger.info(
                    f"Updating workload {workload_id} status: {workload.status} -> {new_status} "
                    f"(resource: {resource_type})"
                )
                workload.status = new_status
                await session.flush()
        except Exception as e:
            logger.warning(f"Error updating status for workload {workload_id}: {e}")
        return resource_type
    # Resources are applied after the row is created, so a just-created workload can briefly
    # have none yet; marking it Deleted then would end its syncing for good.
    if _within_creation_grace(workload):
        logger.debug(f"Workload {workload_id} has no resources yet; keeping status as {workload.status}")
        return None
    logger.info(f"Resource not found for workload {workload_id} - marking as DELETED")
    workload.status = WorkloadStatus.DELETED
    await session.flush()
    return None


async def sync_workloads(session: AsyncSession, kube_client: KubernetesClient) -> None:
    """Synchronize workload statuses with Kubernetes cluster state.

    Reads status from Deployments/Jobs and updates the database for every workload that is
    not DELETED. A workload whose resources are confirmed gone past its creation grace period
    is marked DELETED, after which it is no longer synced.
    """
    workloads = await get_workloads(session, status_filter=SYNCED_WORKLOAD_STATUSES)
    if not workloads:
        return

    resource_counts = {DEPLOYMENT_RESOURCE_PLURAL: 0, JOB_RESOURCE_PLURAL: 0}

    for workload in workloads:
        try:
            resource_type = await _update_workload_status_from_k8s(session, workload, kube_client)
            if resource_type:
                resource_counts[resource_type] += 1
        except Exception:
            logger.exception(f"Error synchronizing workload {workload.id}")

    await session.commit()

    logger.debug(
        f"Workload sync: {resource_counts[DEPLOYMENT_RESOURCE_PLURAL]} deployments, "
        f"{resource_counts[JOB_RESOURCE_PLURAL]} jobs in K8s"
    )
