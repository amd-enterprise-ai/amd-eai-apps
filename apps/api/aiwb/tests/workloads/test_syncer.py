# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from kubernetes_asyncio.client import (
    ApiException,
    AppsV1Api,
    BatchV1Api,
    CoreV1Api,
    V1Deployment,
    V1DeploymentList,
    V1DeploymentStatus,
    V1Job,
    V1JobList,
    V1JobStatus,
    V1Namespace,
)
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from app.dispatch.kube_client import KubernetesClient
from app.workloads.config import WORKLOAD_UPDATE_GRACE_PERIOD
from app.workloads.enums import WorkloadStatus
from app.workloads.models import Workload
from app.workloads.syncer import WorkloadStatusUnreadable, _get_workload_status, sync_workloads
from tests import factory

from .conftest import make_condition


@pytest_asyncio.fixture
async def session(engine_and_session_maker: tuple[Any, Any]) -> AsyncGenerator[AsyncSession]:
    """A real session whose commits stay inside one outer transaction that is rolled back.

    The syncer commits its pass, and with the shared db_session that commit would end the
    test's transaction and make its rows permanent, leaking them into later tests of the
    same namespace. Binding the session to a connection with its own outer transaction and
    joining it with savepoints keeps the syncer's real commit while the rollback still
    discards everything.
    """
    engine, _ = engine_and_session_maker
    async with engine.connect() as connection:
        outer = await connection.begin()
        test_session = AsyncSession(bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=True)
        try:
            yield test_session
        finally:
            await test_session.close()
            await outer.rollback()


def _kube_client(
    *, deployments: list | Exception, jobs: list | Exception, namespace: Exception | None = None
) -> MagicMock:
    def listing(method: Any, result: list | Exception, list_type: type) -> AsyncMock:
        if isinstance(result, Exception):
            return AsyncMock(spec=method, side_effect=result)
        return AsyncMock(spec=method, return_value=MagicMock(spec=list_type, items=result))

    kube_client = MagicMock(spec=KubernetesClient)
    kube_client.core_v1 = MagicMock(spec=CoreV1Api)
    kube_client.core_v1.read_namespace = AsyncMock(
        spec=CoreV1Api.read_namespace, side_effect=namespace, return_value=MagicMock(spec=V1Namespace)
    )
    kube_client.apps_v1 = MagicMock(spec=AppsV1Api)
    kube_client.batch_v1 = MagicMock(spec=BatchV1Api)
    kube_client.apps_v1.list_namespaced_deployment = listing(
        AppsV1Api.list_namespaced_deployment, deployments, V1DeploymentList
    )
    kube_client.batch_v1.list_namespaced_job = listing(BatchV1Api.list_namespaced_job, jobs, V1JobList)
    return kube_client


def _available_deployment() -> MagicMock:
    deployment = MagicMock(spec=V1Deployment)
    deployment.status = MagicMock(spec=V1DeploymentStatus)
    deployment.status.conditions = [make_condition("Available", "True")]
    return deployment


def _job(condition: str) -> MagicMock:
    job = MagicMock(spec=V1Job)
    job.status = MagicMock(spec=V1JobStatus)
    job.status.conditions = [make_condition(condition, "True")]
    return job


def _kube_client_with_available_deployment() -> MagicMock:
    return _kube_client(deployments=[_available_deployment()], jobs=[])


def _kube_client_listing_nothing() -> MagicMock:
    return _kube_client(deployments=[], jobs=[])


async def _workload(session: AsyncSession, status: WorkloadStatus, *, aged: bool = False) -> Workload:
    workload = await factory.create_workload(session, status=status, include_isolation_data=False)
    if aged:
        workload.created_at = datetime.now(UTC) - timedelta(seconds=WORKLOAD_UPDATE_GRACE_PERIOD + 60)
        await session.flush()
    return workload


def _queried_workload_ids(kube_client: MagicMock) -> set[str]:
    calls = kube_client.apps_v1.list_namespaced_deployment.call_args_list
    return {call.kwargs["label_selector"].split("=", 1)[1] for call in calls}


@pytest.mark.asyncio
async def test_sync_reads_only_workloads_that_are_not_deleted(session: AsyncSession) -> None:
    """Deleted workloads are history: reading each from the cluster on every pass only slows the pass.

    Every other status is live, or on its way out, and must still be read.
    """
    chart = await factory.create_chart(session)
    by_status = {
        status: await factory.create_workload(session, chart=chart, status=status, include_isolation_data=False)
        for status in WorkloadStatus
    }
    expected = {str(workload.id) for status, workload in by_status.items() if status != WorkloadStatus.DELETED}
    deleted_id = str(by_status[WorkloadStatus.DELETED].id)
    kube_client = _kube_client_with_available_deployment()

    await sync_workloads(session, kube_client)

    queried = _queried_workload_ids(kube_client)
    assert queried == expected
    assert deleted_id not in queried


@pytest.mark.asyncio
async def test_a_namespace_that_cannot_be_read_is_not_treated_as_gone(session: AsyncSession) -> None:
    """A transport error is not a missing namespace, so the workload stays live and nothing else is asked."""
    workload = await _workload(session, WorkloadStatus.PENDING, aged=True)
    kube_client = _kube_client(deployments=[_available_deployment()], jobs=[], namespace=TimeoutError())

    await sync_workloads(session, kube_client)

    await session.refresh(workload)
    assert workload.status == WorkloadStatus.PENDING
    kube_client.apps_v1.list_namespaced_deployment.assert_not_called()


@pytest.mark.asyncio
async def test_a_failed_namespace_lookup_is_unreadable() -> None:
    """A lookup that fails raises, so the caller cannot treat the failure as a missing workload."""
    kube_client = _kube_client(deployments=[], jobs=[], namespace=TimeoutError())

    with pytest.raises(WorkloadStatusUnreadable):
        await _get_workload_status(kube_client, "workload-id", "proj")


@pytest.mark.asyncio
async def test_sync_leaves_a_deleted_workload_deleted(session: AsyncSession) -> None:
    workload = await _workload(session, WorkloadStatus.DELETED)

    await sync_workloads(session, _kube_client_with_available_deployment())

    await session.refresh(workload)
    assert workload.status == WorkloadStatus.DELETED


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("deployments", "jobs"),
    [
        pytest.param(TimeoutError(), [], id="deployments-unreadable"),
        pytest.param([], TimeoutError(), id="jobs-unreadable"),
    ],
)
async def test_a_workload_the_cluster_cannot_be_asked_about_is_still_synced_once_it_answers(
    session: AsyncSession, deployments: list | Exception, jobs: list | Exception
) -> None:
    """An unanswered lookup is not proof of absence; marking the workload Deleted would end its syncing."""
    workload = await _workload(session, WorkloadStatus.PENDING, aged=True)

    records: list[dict] = []
    sink = logger.add(lambda message: records.append(message.record), level="WARNING")
    try:
        await sync_workloads(session, _kube_client(deployments=deployments, jobs=jobs))
    finally:
        logger.remove(sink)
    await session.refresh(workload)
    assert workload.status == WorkloadStatus.PENDING
    # One warning without a traceback per unreadable workload: a lasting outage must not log a
    # stack trace for every workload on every pass.
    assert [(r["level"].name, r["exception"]) for r in records] == [("WARNING", None)]
    assert str(workload.id) in records[0]["message"]

    await sync_workloads(session, _kube_client_with_available_deployment())
    await session.refresh(workload)
    assert workload.status == WorkloadStatus.RUNNING


@pytest.mark.asyncio
async def test_a_just_created_workload_without_resources_yet_is_not_marked_deleted(session: AsyncSession) -> None:
    workload = await _workload(session, WorkloadStatus.PENDING)

    await sync_workloads(session, _kube_client_listing_nothing())

    await session.refresh(workload)
    assert workload.status == WorkloadStatus.PENDING


@pytest.mark.asyncio
async def test_a_workload_whose_resources_are_gone_is_marked_deleted(session: AsyncSession) -> None:
    workload = await _workload(session, WorkloadStatus.RUNNING, aged=True)

    await sync_workloads(session, _kube_client_listing_nothing())

    await session.refresh(workload)
    assert workload.status == WorkloadStatus.DELETED


@pytest.mark.asyncio
async def test_a_workload_whose_project_is_gone_is_marked_deleted_without_reading_it(session: AsyncSession) -> None:
    """The project role went with the namespace, so listing its workloads would be refused."""
    workload = await _workload(session, WorkloadStatus.RUNNING, aged=True)
    kube_client = _kube_client(deployments=[], jobs=[], namespace=ApiException(status=404))

    await sync_workloads(session, kube_client)

    await session.refresh(workload)
    assert workload.status == WorkloadStatus.DELETED
    kube_client.apps_v1.list_namespaced_deployment.assert_not_called()


@pytest.mark.asyncio
async def test_a_project_that_cannot_be_read_keeps_the_workload_s_status(session: AsyncSession) -> None:
    workload = await _workload(session, WorkloadStatus.RUNNING, aged=True)

    await sync_workloads(session, _kube_client(deployments=[], jobs=[], namespace=ApiException(status=403)))

    await session.refresh(workload)
    assert workload.status == WorkloadStatus.RUNNING


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("condition", "expected"),
    [("Complete", WorkloadStatus.COMPLETE), ("Failed", WorkloadStatus.FAILED)],
)
async def test_a_workload_run_as_a_job_takes_the_job_s_outcome(
    session: AsyncSession, condition: str, expected: WorkloadStatus
) -> None:
    """A workload with no Deployment is a Job, such as a fine-tuning run, and ends with it."""
    workload = await _workload(session, WorkloadStatus.RUNNING, aged=True)

    await sync_workloads(session, _kube_client(deployments=[], jobs=[_job(condition)]))

    await session.refresh(workload)
    assert workload.status == expected
