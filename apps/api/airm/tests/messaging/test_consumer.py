# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT
import asyncio
import datetime
from collections.abc import Callable
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from starlette.datastructures import State

from app.clusters.messaging import (
    ClusterNode,
    ClusterNodeDeleteMessage,
    ClusterNodesMessage,
    ClusterNodeUpdateMessage,
    HeartbeatMessage,
)
from app.clusters.models import Cluster
from app.messaging.connector import init_connection
from app.messaging.constants import DEAD_LETTER_QUEUE_NAME
from app.messaging.consumer import __process_message, start_consuming_from_common_feedback_queue, start_queue_consumer
from app.messaging.publisher import publish_message_to_queue
from app.messaging.queues import configure_queues
from app.namespaces.messaging import NamespaceDeletedMessage, ProjectNamespaceStatusMessage, UnmanagedNamespaceMessage
from app.quotas.messaging import ClusterQuotasFailureMessage, ClusterQuotasStatusMessage
from app.secrets.enums import ProjectSecretStatus, SecretKind, SecretScope
from app.secrets.messaging import AutoDiscoveredSecretMessage, ProjectSecretsUpdateMessage
from app.storages.messaging import ProjectStorageUpdateMessage
from app.utilities.keycloak_admin import KeycloakAdmin
from app.workloads.enums import WorkloadComponentKind, WorkloadType
from app.workloads.messaging import (
    AutoDiscoveredWorkloadComponentMessage,
    WorkloadComponentStatusMessage,
    WorkloadStatusMessage,
)


@pytest.mark.asyncio
async def test_start_queue_consumer_message_processing_successful(rabbitmq_service):
    docker_ip, port = rabbitmq_service
    processed_messages = []

    queue_name = "test_queue"

    async def process_message(message):
        processed_messages.append(message)
        await message.ack()

    connection, channel = await init_connection(docker_ip, port, "vh_airm_common", "guest", "guest")
    await configure_queues(channel, queue_name)

    task = asyncio.create_task(
        start_queue_consumer(
            host=docker_ip,
            port=port,
            vhost="vh_airm_common",
            queue_name=queue_name,
            username="guest",
            password="guest",
            process_message=process_message,
        )
    )

    # Allow consumer to initialize
    await asyncio.sleep(1)

    try:
        await publish_message_to_queue(connection, queue_name, "test message", "guest", channel)

        # Wait for message processing
        await asyncio.sleep(1)

        assert len(processed_messages) == 1
        assert processed_messages[0].body == b"test message"

    finally:
        await connection.close()

    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


async def _wait_until(predicate: Callable[[], bool], consumer: asyncio.Task, timeout: float = 30.0) -> bool:
    """Poll until `predicate` holds, bounded by `timeout`. False if it never does.

    The consumer task is raced alongside it: if the consumer dies, whatever is being
    counted stops arriving, and polling alone would spend the whole timeout and then blame
    the count. Re-raising the consumer's own exception reports the actual fault instead.
    """
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if consumer.done():
            consumer.result()
            raise AssertionError("the consumer stopped before the expected messages arrived")
        if asyncio.get_running_loop().time() >= deadline:
            return False
        await asyncio.sleep(0.05)
    return True


async def _stop(consumer: asyncio.Task | None) -> None:
    """Cancel and await a consumer without raising.

    This runs in `finally`, where re-raising is actively harmful: a consumer that already
    failed would replace the real assertion error with its own and abort the rest of the
    cleanup, leaving the other consumer and the connection open -- the leak the `finally`
    exists to prevent. Surfacing a consumer failure is the wait path's job; this only
    releases it.
    """
    if consumer is None:
        return
    consumer.cancel()
    await asyncio.wait([consumer])
    if not consumer.cancelled():
        # Retrieved so asyncio does not warn about a never-retrieved exception.
        consumer.exception()


@pytest.mark.asyncio
async def test_consumer_dead_letter_queue(rabbitmq_service):
    docker_ip, port = rabbitmq_service
    queue_name = "test_queue"

    count = 0

    async def process_message(message):
        async with message.process(requeue=True):
            nonlocal count
            count += 1
            raise Exception("Test exception")

    connection, channel = await init_connection(docker_ip, port, "vh_airm_common", "guest", "guest")
    task: asyncio.Task | None = None
    dead_letter_task: asyncio.Task | None = None
    processed_messages = []

    async def process_dl_message(message):
        async with message.process(requeue=True):
            processed_messages.append(message)

    try:
        await configure_queues(channel, queue_name)

        task = asyncio.create_task(
            start_queue_consumer(
                host=docker_ip,
                port=port,
                vhost="vh_airm_common",
                queue_name=queue_name,
                username="guest",
                password="guest",
                process_message=process_message,
            )
        )
        await asyncio.sleep(1)
        await publish_message_to_queue(connection, queue_name, "test message", "guest", channel)

        # How many redeliveries fit inside a fixed sleep is a property of the machine, not
        # of the retry policy under test: 21 broker round trips in one second is
        # comfortable on an idle box and not on a loaded CI runner, where "still
        # redelivering" would be reported as the wrong retry count. Wait for the
        # observable, then let it settle and assert the count is exactly 21 -- which still
        # fails if the policy redelivers forever.
        assert await _wait_until(lambda: count >= 21, task), f"only {count} of 21 deliveries arrived"
        await asyncio.sleep(0.2)
        assert count == 21

        await _stop(task)
        task = None

        dead_letter_task = asyncio.create_task(
            start_queue_consumer(
                host=docker_ip,
                port=port,
                vhost="vh_airm_common",
                queue_name=DEAD_LETTER_QUEUE_NAME,
                username="guest",
                password="guest",
                process_message=process_dl_message,
            )
        )

        assert await _wait_until(lambda: len(processed_messages) == 1, dead_letter_task), (
            f"the dead-lettered message never arrived; got {len(processed_messages)}"
        )
        assert processed_messages[0].body == b"test message"
    finally:
        # A failed assertion must not leave a consumer or its connection behind: the queues
        # are shared across tests in this module, so a survivor competes for the next
        # test's messages and turns one failure into several.
        await _stop(task)
        await _stop(dead_letter_task)
        await connection.close()


@pytest.mark.asyncio
@patch("app.messaging.consumer.session_scope")
@patch("app.messaging.consumer.message_sender_scope")
@patch(
    "app.messaging.consumer.get_cluster_by_id",
    return_value=Cluster(name="New Test Cluster2", id="f33bf805-2a5f-4f01-8e3b-339fd8c9e093"),
)
@patch("app.messaging.consumer.update_last_heartbeat")
async def test_process_message_update_last_heartbeat(
    mock_update_last_heartbeat: AsyncMock,
    mock_get_cluster: MagicMock,
    mock_sender_scope: MagicMock,
    mock_session_scope: MagicMock,
) -> None:
    mock_session_scope.return_value.__aenter__.return_value = AsyncMock()
    mock_sender_scope.return_value.__aenter__.return_value = AsyncMock()

    mock_message = AsyncMock()
    mock_message.process = MagicMock()
    message = HeartbeatMessage(
        message_type="heartbeat",
        cluster_name="test_cluster",
        last_heartbeat_at=datetime.datetime(2025, 1, 1, tzinfo=datetime.UTC),
    )
    mock_message.body.decode = lambda: message.json()

    await __process_message(mock_message, State())

    mock_update_last_heartbeat.assert_awaited_once_with(
        mock_session_scope.return_value.__aenter__.return_value,
        cluster=mock_get_cluster.return_value,
        message=message,
    )


@pytest.mark.asyncio
@patch("app.messaging.consumer.session_scope")
@patch("app.messaging.consumer.message_sender_scope")
@patch(
    "app.messaging.consumer.get_cluster_by_id",
    return_value=Cluster(name="New Test Cluster2", id="f33bf805-2a5f-4f01-8e3b-339fd8c9e093"),
)
@patch("app.messaging.consumer.update_workload_status")
async def test_process_message_update_workload_status(
    update_workload_status: AsyncMock,
    mock_get_cluster: MagicMock,
    mock_sender_scope: MagicMock,
    mock_session_scope: MagicMock,
) -> None:
    mock_session_scope.return_value.__aenter__.return_value = AsyncMock()
    mock_sender_scope.return_value.__aenter__.return_value = AsyncMock()

    mock_message = AsyncMock()
    mock_message.process = MagicMock()
    message = WorkloadStatusMessage(
        message_type="workload_status_update",
        status="Running",
        workload_id=uuid4(),
        updated_at=datetime.datetime(2025, 1, 1, tzinfo=datetime.UTC),
        status_reason="a reason",
    )
    mock_message.body.decode = lambda: message.json()

    await __process_message(mock_message, State())

    update_workload_status.assert_awaited_once_with(
        mock_session_scope.return_value.__aenter__.return_value,
        cluster=mock_get_cluster.return_value,
        workload_status=message,
    )


@pytest.mark.asyncio
@patch("app.messaging.consumer.session_scope")
@patch("app.messaging.consumer.message_sender_scope")
@patch(
    "app.messaging.consumer.get_cluster_by_id",
    return_value=Cluster(name="New Test Cluster2", id="f33bf805-2a5f-4f01-8e3b-339fd8c9e093"),
)
@patch("app.messaging.consumer.update_cluster_nodes")
async def test_process_message_update_cluster_nodes(
    update_cluster_nodes: AsyncMock,
    mock_get_cluster: MagicMock,
    mock_sender_scope: MagicMock,
    mock_session_scope: MagicMock,
) -> None:
    mock_session_scope.return_value.__aenter__.return_value = AsyncMock()
    mock_sender_scope.return_value.__aenter__.return_value = AsyncMock()

    mock_message = AsyncMock()
    mock_message.process = MagicMock()
    message = ClusterNodesMessage(
        message_type="cluster_nodes", cluster_nodes=[], updated_at=datetime.datetime(2025, 1, 1, tzinfo=datetime.UTC)
    )
    mock_message.body.decode = lambda: message.json()

    await __process_message(mock_message, State())

    update_cluster_nodes.assert_awaited_once_with(
        mock_session_scope.return_value.__aenter__.return_value,
        cluster=mock_get_cluster.return_value,
        message=message,
        message_sender=mock_sender_scope.return_value.__aenter__.return_value,
    )


@pytest.mark.asyncio
@patch("app.messaging.consumer.session_scope")
@patch("app.messaging.consumer.message_sender_scope")
@patch(
    "app.messaging.consumer.get_cluster_by_id",
    return_value=Cluster(name="New Test Cluster2", id="f33bf805-2a5f-4f01-8e3b-339fd8c9e093"),
)
@patch("app.messaging.consumer.get_kc_admin_client_from_state", return_value=AsyncMock(spec=KeycloakAdmin))
@patch("app.messaging.consumer.update_cluster_quotas_from_allocations")
async def test_process_message_update_cluster_quotas_from_allocations(
    update_cluster_quotas_from_allocations: AsyncMock,
    mock_get_kc_admin: MagicMock,
    mock_get_cluster: MagicMock,
    mock_sender_scope: MagicMock,
    mock_session_scope: MagicMock,
) -> None:
    mock_session_scope.return_value.__aenter__.return_value = AsyncMock()
    mock_sender_scope.return_value.__aenter__.return_value = AsyncMock()

    mock_message = AsyncMock()
    mock_message.process = MagicMock()
    message = ClusterQuotasStatusMessage(
        message_type="cluster_quotas_status",
        status="READY",
        quota_allocations=[],
        updated_at=datetime.datetime(2025, 1, 1, tzinfo=datetime.UTC),
    )
    mock_message.body.decode = lambda: message.json()

    await __process_message(mock_message, State())

    update_cluster_quotas_from_allocations.assert_awaited_once()


@pytest.mark.asyncio
@patch("app.messaging.consumer.session_scope")
@patch("app.messaging.consumer.message_sender_scope")
@patch(
    "app.messaging.consumer.get_cluster_by_id",
    return_value=Cluster(name="New Test Cluster2", id="f33bf805-2a5f-4f01-8e3b-339fd8c9e093"),
)
@patch("app.messaging.consumer.get_kc_admin_client_from_state", return_value=AsyncMock(spec=KeycloakAdmin))
@patch("app.messaging.consumer.update_pending_quotas_to_failed")
async def test_process_message_update_pending_quotas_to_failed(
    mock_update_pending_quotas_to_failed: AsyncMock,
    mock_get_kc_admin: MagicMock,
    mock_get_cluster: MagicMock,
    mock_sender_scope: MagicMock,
    mock_session_scope: MagicMock,
) -> None:
    mock_session_scope.return_value.__aenter__.return_value = AsyncMock()
    mock_sender_scope.return_value.__aenter__.return_value = AsyncMock()

    mock_message = AsyncMock()
    mock_message.process = MagicMock()
    message = ClusterQuotasFailureMessage(
        message_type="cluster_quotas_failure", updated_at=datetime.datetime.now(datetime.UTC)
    )
    mock_message.body.decode = lambda: message.json()

    await __process_message(mock_message, State())

    mock_update_pending_quotas_to_failed.assert_awaited_once()


@pytest.mark.asyncio
@patch("app.messaging.consumer.session_scope")
@patch("app.messaging.consumer.message_sender_scope")
@patch(
    "app.messaging.consumer.get_cluster_by_id",
    return_value=Cluster(name="New Test Cluster2", id="f33bf805-2a5f-4f01-8e3b-339fd8c9e093"),
)
@patch("app.messaging.consumer.update_project_secret_status")
async def test_process_message_update_project_secret_status(
    mock_update_project_secret_status: AsyncMock,
    mock_get_cluster: MagicMock,
    mock_sender_scope: MagicMock,
    mock_session_scope: MagicMock,
) -> None:
    mock_session_scope.return_value.__aenter__.return_value = AsyncMock()
    mock_sender_scope.return_value.__aenter__.return_value = AsyncMock()

    mock_message = AsyncMock()
    mock_message.process = MagicMock()
    message = ProjectSecretsUpdateMessage(
        message_type="project_secrets_update",
        project_secret_id=uuid4(),
        secret_scope=SecretScope.PROJECT,
        status=ProjectSecretStatus.SYNCED.value,
        reason="The reason for the update",
        updated_at=datetime.datetime.now(datetime.UTC),
    )
    mock_message.body.decode = lambda: message.json()

    await __process_message(mock_message, State())

    mock_update_project_secret_status.assert_awaited_once()


@pytest.mark.asyncio
@patch("app.messaging.consumer.session_scope")
@patch("app.messaging.consumer.message_sender_scope")
@patch(
    "app.messaging.consumer.get_cluster_by_id",
    return_value=Cluster(name="New Test Cluster2", id="f33bf805-2a5f-4f01-8e3b-339fd8c9e093"),
)
@patch("app.messaging.consumer.get_kc_admin_client_from_state", return_value=AsyncMock(spec=KeycloakAdmin))
@patch("app.messaging.consumer.update_project_namespace_status")
async def test_process_message_update_project_namespace_status(
    mock_update_project_namespace_status: AsyncMock,
    mock_get_kc_admin: MagicMock,
    mock_get_cluster: MagicMock,
    mock_sender_scope: MagicMock,
    mock_session_scope: MagicMock,
) -> None:
    mock_session_scope.return_value.__aenter__.return_value = AsyncMock()
    mock_sender_scope.return_value.__aenter__.return_value = AsyncMock()

    mock_message = AsyncMock()
    mock_message.process = MagicMock()
    message = ProjectNamespaceStatusMessage(
        message_type="project_namespace_status",
        project_id=uuid4(),
        status="Active",
        status_reason="namespace is ready",
        updated_at=datetime.datetime.now(datetime.UTC),
    )
    mock_message.body.decode = lambda: message.json()

    await __process_message(mock_message, State())

    mock_update_project_namespace_status.assert_awaited_once()


@pytest.mark.asyncio
@patch("app.messaging.consumer.session_scope")
@patch("app.messaging.consumer.message_sender_scope")
@patch(
    "app.messaging.consumer.get_cluster_by_id",
    return_value=Cluster(name="New Test Cluster2", id="f33bf805-2a5f-4f01-8e3b-339fd8c9e093"),
)
@patch("app.messaging.consumer.update_configmap_status")
async def test_process_message_update_configmap_status(
    mock_update_configmap_status: AsyncMock,
    mock_get_cluster: MagicMock,
    mock_sender_scope: MagicMock,
    mock_session_scope: MagicMock,
) -> None:
    mock_session_scope.return_value.__aenter__.return_value = AsyncMock()
    mock_sender_scope.return_value.__aenter__.return_value = AsyncMock()

    mock_message = AsyncMock()
    mock_message.process = MagicMock()

    project_storage_id = uuid4()
    message = ProjectStorageUpdateMessage(
        message_type="project_storage_update",
        project_storage_id=project_storage_id,
        status="Added",
        status_reason="Storage configmap successfully created",
        updated_at=datetime.datetime.now(datetime.UTC),
    )
    mock_message.body.decode = lambda: message.json()

    await __process_message(mock_message, State())

    mock_update_configmap_status.assert_awaited_once()


@pytest.mark.asyncio
@patch("app.messaging.consumer.session_scope")
@patch("app.messaging.consumer.message_sender_scope")
@patch("app.messaging.consumer.update_last_heartbeat")
async def test_process_message_ignores_unauthenticated_cluster(
    mock_update_last_heartbeat: AsyncMock,
    mock_sender_scope: MagicMock,
    mock_session_scope: MagicMock,
) -> None:
    mock_session_scope.return_value.__aenter__.return_value = AsyncMock()
    mock_sender_scope.return_value.__aenter__.return_value = AsyncMock()
    mock_message = AsyncMock()
    mock_message.process = MagicMock()
    mock_message.user_id = None
    message = HeartbeatMessage(
        message_type="heartbeat",
        cluster_name="test_cluster",
        last_heartbeat_at=datetime.datetime(2025, 1, 1, tzinfo=datetime.UTC),
    )
    mock_message.body.decode = lambda: message.json()

    await __process_message(mock_message, State())

    mock_update_last_heartbeat.assert_not_called()


@pytest.mark.asyncio
@patch("app.messaging.consumer.session_scope")
@patch("app.messaging.consumer.message_sender_scope")
@patch("app.messaging.consumer.get_cluster_by_id", return_value=None)
@patch("app.messaging.consumer.update_last_heartbeat")
async def test_process_message_ignores_missing_cluster(
    mock_update_last_heartbeat: AsyncMock,
    _mock_get_cluster: MagicMock,
    mock_sender_scope: MagicMock,
    mock_session_scope: MagicMock,
) -> None:
    mock_session_scope.return_value.__aenter__.return_value = AsyncMock()
    mock_sender_scope.return_value.__aenter__.return_value = AsyncMock()
    mock_message = AsyncMock()
    mock_message.process = MagicMock()
    mock_message.user_id = "f33bf805-2a5f-4f01-8e3b-339fd8c9e093"
    message = HeartbeatMessage(
        message_type="heartbeat",
        cluster_name="test_cluster",
        last_heartbeat_at=datetime.datetime(2025, 1, 1, tzinfo=datetime.UTC),
    )
    mock_message.body.decode = lambda: message.json()

    await __process_message(mock_message, State())

    mock_update_last_heartbeat.assert_not_called()


@pytest.mark.asyncio
@patch("app.messaging.consumer.session_scope")
@patch("app.messaging.consumer.message_sender_scope")
@patch(
    "app.messaging.consumer.get_cluster_by_id",
    return_value=Cluster(name="cluster", id="f33bf805-2a5f-4f01-8e3b-339fd8c9e093"),
)
@patch("app.messaging.consumer.update_cluster_node")
async def test_process_message_update_cluster_node(
    mock_update_cluster_node: AsyncMock,
    _mock_get_cluster: MagicMock,
    mock_sender_scope: MagicMock,
    mock_session_scope: MagicMock,
) -> None:
    mock_session_scope.return_value.__aenter__.return_value = AsyncMock()
    mock_sender_scope.return_value.__aenter__.return_value = AsyncMock()
    mock_message = AsyncMock()
    mock_message.process = MagicMock()
    mock_message.user_id = "f33bf805-2a5f-4f01-8e3b-339fd8c9e093"
    message = ClusterNodeUpdateMessage(
        message_type="cluster_node_update",
        cluster_node=ClusterNode(
            name="node-1",
            cpu_milli_cores=1000,
            memory_bytes=1024,
            ephemeral_storage_bytes=1024,
            gpu_information=None,
            status="Ready",
            is_ready=True,
        ),
        updated_at=datetime.datetime(2025, 1, 1, tzinfo=datetime.UTC),
    )
    mock_message.body.decode = lambda: message.json()

    await __process_message(mock_message, State())

    mock_update_cluster_node.assert_awaited_once()


@pytest.mark.asyncio
@patch("app.messaging.consumer.session_scope")
@patch("app.messaging.consumer.message_sender_scope")
@patch(
    "app.messaging.consumer.get_cluster_by_id",
    return_value=Cluster(name="cluster", id="f33bf805-2a5f-4f01-8e3b-339fd8c9e093"),
)
@patch("app.messaging.consumer.delete_cluster_node")
async def test_process_message_delete_cluster_node(
    mock_delete_cluster_node: AsyncMock,
    _mock_get_cluster: MagicMock,
    mock_sender_scope: MagicMock,
    mock_session_scope: MagicMock,
) -> None:
    mock_session_scope.return_value.__aenter__.return_value = AsyncMock()
    mock_sender_scope.return_value.__aenter__.return_value = AsyncMock()
    mock_message = AsyncMock()
    mock_message.process = MagicMock()
    mock_message.user_id = "f33bf805-2a5f-4f01-8e3b-339fd8c9e093"
    message = ClusterNodeDeleteMessage(
        message_type="cluster_node_delete",
        name="node-1",
        updated_at=datetime.datetime(2025, 1, 1, tzinfo=datetime.UTC),
    )
    mock_message.body.decode = lambda: message.json()

    await __process_message(mock_message, State())

    mock_delete_cluster_node.assert_awaited_once()


@pytest.mark.asyncio
@patch("app.messaging.consumer.session_scope")
@patch("app.messaging.consumer.message_sender_scope")
@patch(
    "app.messaging.consumer.get_cluster_by_id",
    return_value=Cluster(name="cluster", id="f33bf805-2a5f-4f01-8e3b-339fd8c9e093"),
)
@patch("app.messaging.consumer.update_workload_component_status")
async def test_process_message_update_workload_component_status(
    mock_update_component_status: AsyncMock,
    _mock_get_cluster: MagicMock,
    mock_sender_scope: MagicMock,
    mock_session_scope: MagicMock,
) -> None:
    mock_session_scope.return_value.__aenter__.return_value = AsyncMock()
    mock_sender_scope.return_value.__aenter__.return_value = AsyncMock()
    mock_message = AsyncMock()
    mock_message.process = MagicMock()
    mock_message.user_id = "f33bf805-2a5f-4f01-8e3b-339fd8c9e093"
    message = WorkloadComponentStatusMessage(
        message_type="workload_component_status_update",
        id=uuid4(),
        name="component-a",
        kind=WorkloadComponentKind.DEPLOYMENT,
        api_version="apps/v1",
        workload_id=uuid4(),
        status="Running",
        status_reason=None,
        updated_at=datetime.datetime(2025, 1, 1, tzinfo=datetime.UTC),
    )
    mock_message.body.decode = lambda: message.json()

    await __process_message(mock_message, State())

    mock_update_component_status.assert_awaited_once()


@pytest.mark.asyncio
@patch("app.messaging.consumer.session_scope")
@patch("app.messaging.consumer.message_sender_scope")
@patch(
    "app.messaging.consumer.get_cluster_by_id",
    return_value=Cluster(name="cluster", id="f33bf805-2a5f-4f01-8e3b-339fd8c9e093"),
)
@patch("app.messaging.consumer.record_unmanaged_namespace")
async def test_process_message_record_unmanaged_namespace(
    mock_record_unmanaged_namespace: AsyncMock,
    _mock_get_cluster: MagicMock,
    mock_sender_scope: MagicMock,
    mock_session_scope: MagicMock,
) -> None:
    mock_session_scope.return_value.__aenter__.return_value = AsyncMock()
    mock_sender_scope.return_value.__aenter__.return_value = AsyncMock()
    mock_message = AsyncMock()
    mock_message.process = MagicMock()
    mock_message.user_id = "f33bf805-2a5f-4f01-8e3b-339fd8c9e093"
    message = UnmanagedNamespaceMessage(
        message_type="unmanaged_namespace",
        namespace_name="legacy-ns",
        namespace_status="Active",
    )
    mock_message.body.decode = lambda: message.json()

    await __process_message(mock_message, State())

    mock_record_unmanaged_namespace.assert_awaited_once()


@pytest.mark.asyncio
@patch("app.messaging.consumer.session_scope")
@patch("app.messaging.consumer.message_sender_scope")
@patch(
    "app.messaging.consumer.get_cluster_by_id",
    return_value=Cluster(name="cluster", id="f33bf805-2a5f-4f01-8e3b-339fd8c9e093"),
)
@patch("app.messaging.consumer.get_kc_admin_client_from_state", return_value=AsyncMock(spec=KeycloakAdmin))
@patch("app.messaging.consumer.handle_namespace_deleted")
async def test_process_message_handle_namespace_deleted(
    mock_handle_namespace_deleted: AsyncMock,
    _mock_get_kc_admin: MagicMock,
    _mock_get_cluster: MagicMock,
    mock_sender_scope: MagicMock,
    mock_session_scope: MagicMock,
) -> None:
    mock_session_scope.return_value.__aenter__.return_value = AsyncMock()
    mock_sender_scope.return_value.__aenter__.return_value = AsyncMock()
    mock_message = AsyncMock()
    mock_message.process = MagicMock()
    mock_message.user_id = "f33bf805-2a5f-4f01-8e3b-339fd8c9e093"
    message = NamespaceDeletedMessage(
        message_type="namespace_deleted",
        namespace_name="stale-ns",
    )
    mock_message.body.decode = lambda: message.json()

    await __process_message(mock_message, State())

    mock_handle_namespace_deleted.assert_awaited_once()


@pytest.mark.asyncio
@patch("app.messaging.consumer.session_scope")
@patch("app.messaging.consumer.message_sender_scope")
@patch(
    "app.messaging.consumer.get_cluster_by_id",
    return_value=Cluster(name="cluster", id="f33bf805-2a5f-4f01-8e3b-339fd8c9e093"),
)
@patch("app.messaging.consumer.register_auto_discovered_workload_component")
async def test_process_message_register_auto_discovered_workload_component(
    mock_register_component: AsyncMock,
    _mock_get_cluster: MagicMock,
    mock_sender_scope: MagicMock,
    mock_session_scope: MagicMock,
) -> None:
    mock_session_scope.return_value.__aenter__.return_value = AsyncMock()
    mock_sender_scope.return_value.__aenter__.return_value = AsyncMock()
    mock_message = AsyncMock()
    mock_message.process = MagicMock()
    mock_message.user_id = "f33bf805-2a5f-4f01-8e3b-339fd8c9e093"
    message = AutoDiscoveredWorkloadComponentMessage(
        message_type="auto_discovered_workload_component",
        project_id=uuid4(),
        workload_id=uuid4(),
        component_id=uuid4(),
        name="component-x",
        kind=WorkloadComponentKind.DEPLOYMENT,
        api_version="apps/v1",
        updated_at=datetime.datetime(2025, 1, 1, tzinfo=datetime.UTC),
        submitter="user@example.com",
        workload_type=WorkloadType.CUSTOM,
    )
    mock_message.body.decode = lambda: message.json()

    await __process_message(mock_message, State())

    mock_register_component.assert_awaited_once()


@pytest.mark.asyncio
@patch("app.messaging.consumer.session_scope")
@patch("app.messaging.consumer.message_sender_scope")
@patch(
    "app.messaging.consumer.get_cluster_by_id",
    return_value=Cluster(name="cluster", id="f33bf805-2a5f-4f01-8e3b-339fd8c9e093"),
)
@patch("app.messaging.consumer.register_auto_discovered_secret")
async def test_process_message_register_auto_discovered_secret(
    mock_register_secret: AsyncMock,
    _mock_get_cluster: MagicMock,
    mock_sender_scope: MagicMock,
    mock_session_scope: MagicMock,
) -> None:
    mock_session_scope.return_value.__aenter__.return_value = AsyncMock()
    mock_sender_scope.return_value.__aenter__.return_value = AsyncMock()
    mock_message = AsyncMock()
    mock_message.process = MagicMock()
    mock_message.user_id = "f33bf805-2a5f-4f01-8e3b-339fd8c9e093"
    message = AutoDiscoveredSecretMessage(
        message_type="auto_discovered_secret",
        project_id=uuid4(),
        secret_id=uuid4(),
        name="secret-x",
        kind=SecretKind.KUBERNETES_SECRET,
        updated_at=datetime.datetime(2025, 1, 1, tzinfo=datetime.UTC),
    )
    mock_message.body.decode = lambda: message.json()

    await __process_message(mock_message, State())

    mock_register_secret.assert_awaited_once()


@pytest.mark.asyncio
@patch("app.messaging.consumer.logger.exception")
@patch("app.messaging.consumer.MessageAdapter.validate_json", return_value=object())
@patch("app.messaging.consumer.session_scope")
@patch("app.messaging.consumer.message_sender_scope")
@patch(
    "app.messaging.consumer.get_cluster_by_id",
    return_value=Cluster(name="cluster", id="f33bf805-2a5f-4f01-8e3b-339fd8c9e093"),
)
async def test_process_message_logs_exception_for_unexpected_payload(
    _mock_get_cluster: MagicMock,
    mock_sender_scope: MagicMock,
    mock_session_scope: MagicMock,
    _mock_validate_json: MagicMock,
    mock_logger_exception: MagicMock,
) -> None:
    mock_session_scope.return_value.__aenter__.return_value = AsyncMock()
    mock_sender_scope.return_value.__aenter__.return_value = AsyncMock()
    mock_message = AsyncMock()
    mock_message.process = MagicMock()
    mock_message.user_id = "f33bf805-2a5f-4f01-8e3b-339fd8c9e093"
    mock_message.body.decode = lambda: '{"message_type":"unknown"}'

    await __process_message(mock_message, State())

    mock_logger_exception.assert_called_once()


@pytest.mark.asyncio
@patch("app.messaging.consumer.asyncio.create_task", autospec=True)
async def test_start_consuming_from_common_feedback_queue_creates_named_task(
    mock_create_task: MagicMock,
) -> None:
    app_state = State()
    created_task = MagicMock()
    mock_create_task.return_value = created_task

    result = start_consuming_from_common_feedback_queue(app_state)

    assert result is created_task
    assert mock_create_task.call_args.kwargs["name"] == "mq_message_consumer"
    queued_coroutine = mock_create_task.call_args.args[0]
    queued_coroutine.close()


@pytest.mark.asyncio
@patch("app.messaging.consumer.init_connection", side_effect=RuntimeError("connect failed"))
async def test_start_queue_consumer_closes_nothing_when_connection_setup_fails(
    _mock_init_connection: AsyncMock,
) -> None:
    with pytest.raises(RuntimeError, match="connect failed"):
        await start_queue_consumer(
            host="localhost",
            port=5672,
            vhost="vh_airm_common",
            queue_name="queue",
            username="guest",
            password="guest",
            process_message=AsyncMock(),
        )
