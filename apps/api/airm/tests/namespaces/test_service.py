# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from keycloak import KeycloakAdmin
from sqlalchemy.ext.asyncio import AsyncSession

from api_common.exceptions import NotFoundException
from app.messaging.sender import MessageSender
from app.namespaces.enums import NamespaceStatus
from app.namespaces.messaging import (
    NamespaceDeletedMessage,
    ProjectNamespaceCreateMessage,
    ProjectNamespaceStatusMessage,
    ProjectNamespaceUpdateMessage,
    UnmanagedNamespaceMessage,
)
from app.namespaces.repository import (
    get_namespace_by_name_and_cluster,
    get_namespace_by_project_and_cluster,
)
from app.namespaces.service import (
    create_namespace_for_project,
    delete_namespace_in_cluster,
    handle_namespace_deleted,
    record_unmanaged_namespace,
    send_project_namespace_manifest_update,
    update_project_namespace_status,
)
from app.projects.enums import GpuPreemptionPolicy, ProjectStatus
from app.projects.repository import get_project_by_id
from app.projects.schemas import GpuPreemptionConfig
from app.quotas.enums import QuotaStatus
from app.workloads.constants import PROJECT_ID_LABEL
from tests import factory  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_create_namespace_for_project_success(db_session: AsyncSession) -> None:
    """Test creating namespace for project with real database operations."""
    env = await factory.create_basic_test_environment(db_session)
    user = "test_user@example.com"

    mock_message_sender = AsyncMock()

    namespace = await create_namespace_for_project(db_session, env.project, env.cluster.id, user, mock_message_sender)

    assert namespace.project_id == env.project.id
    assert namespace.name == env.project.name
    assert namespace.cluster_id == env.cluster.id
    assert namespace.status == NamespaceStatus.PENDING
    assert namespace.status_reason == "creating"
    assert namespace.created_by == user
    assert namespace.updated_by == user

    mock_message_sender.enqueue.assert_awaited_once()
    args, kwargs = mock_message_sender.enqueue.call_args
    assert args[0] == env.project.cluster_id
    assert isinstance(args[1], ProjectNamespaceCreateMessage)
    assert args[1].message_type == "project_namespace_create"
    assert args[1].namespace_manifest.metadata.name == namespace.name
    assert args[1].namespace_manifest.metadata.labels is not None
    assert args[1].namespace_manifest.metadata.labels.get(PROJECT_ID_LABEL) == str(env.project.id)

    stored_namespace = await get_namespace_by_project_and_cluster(db_session, env.project.id, env.cluster.id)
    assert stored_namespace is not None
    assert stored_namespace.name == env.project.name


@pytest.mark.asyncio
async def test_create_namespace_for_project_db_error(db_session: AsyncSession) -> None:
    """Test namespace creation with database error."""
    env = await factory.create_basic_test_environment(db_session)
    user = "test_user@example.com"

    mock_message_sender = AsyncMock()

    with patch("app.namespaces.service.create_namespace", side_effect=Exception("Database error")):
        with pytest.raises(Exception) as exc_info:
            await create_namespace_for_project(db_session, env.project, env.cluster.id, user, mock_message_sender)

    assert "Database error" in str(exc_info.value)
    mock_message_sender.enqueue.assert_not_awaited()


@pytest.mark.asyncio
async def test_update_project_namespace_status_success(db_session: AsyncSession) -> None:
    """Test updating project namespace status with real database operations."""
    env = await factory.create_basic_test_environment(db_session)

    namespace = await factory.create_namespace(
        db_session,
        cluster=env.cluster,
        project=env.project,
        status=NamespaceStatus.PENDING.value,
        status_reason="creating",
    )

    message = ProjectNamespaceStatusMessage(
        message_type="project_namespace_status",
        project_id=env.project.id,
        status=NamespaceStatus.ACTIVE,
        status_reason="namespace is ready",
        updated_at=datetime.now(UTC),
    )

    dummy_kc_admin = object()

    with patch("app.projects.service.update_project_status_from_components") as mock_update_project_status:
        await update_project_namespace_status(dummy_kc_admin, db_session, env.cluster, message)

    mock_update_project_status.assert_awaited_once_with(dummy_kc_admin, db_session, env.project)

    updated_namespace = await get_namespace_by_project_and_cluster(db_session, env.project.id, env.cluster.id)
    assert updated_namespace is not None
    assert updated_namespace.status == NamespaceStatus.ACTIVE
    assert updated_namespace.status_reason == "namespace is ready"


@pytest.mark.asyncio
async def test_update_project_namespace_status_namespace_not_found(db_session: AsyncSession) -> None:
    """Test updating namespace status when namespace doesn't exist."""
    env = await factory.create_basic_test_environment(db_session)

    non_existent_project_id = uuid4()
    message = ProjectNamespaceStatusMessage(
        message_type="project_namespace_status",
        project_id=non_existent_project_id,
        status=NamespaceStatus.ACTIVE,
        status_reason="namespace is ready",
        updated_at=datetime.now(UTC),
    )

    dummy_kc_admin = object()

    with pytest.raises(NotFoundException) as exc_info:
        await update_project_namespace_status(dummy_kc_admin, db_session, env.cluster, message)

    assert f"Namespace for project {message.project_id} not found in cluster {env.cluster.id}." in str(exc_info.value)


@pytest.mark.asyncio
async def test_update_project_namespace_status_project_not_found(db_session: AsyncSession) -> None:
    """Test updating namespace status when project doesn't exist."""
    env = await factory.create_basic_test_environment(db_session)

    _ = await factory.create_namespace(
        db_session,
        cluster=env.cluster,
        project=env.project,
        status=NamespaceStatus.PENDING.value,
        status_reason="creating",
    )

    message = ProjectNamespaceStatusMessage(
        message_type="project_namespace_status",
        project_id=env.project.id,
        status=NamespaceStatus.ACTIVE,
        status_reason="namespace is ready",
        updated_at=datetime.now(UTC),
    )

    dummy_kc_admin = object()

    with (
        patch("app.namespaces.service.get_project_by_id", return_value=None),
        pytest.raises(NotFoundException) as exc_info,
    ):
        await update_project_namespace_status(dummy_kc_admin, db_session, env.cluster, message)

    assert f"Project {env.project.id} not found." in str(exc_info.value)


@pytest.mark.asyncio
async def test_delete_namespace_in_cluster_success(db_session: AsyncSession) -> None:
    """Test deleting namespace with real database operations."""
    env = await factory.create_basic_test_environment(db_session)

    _ = await factory.create_namespace(
        db_session,
        cluster=env.cluster,
        project=env.project,
        status=NamespaceStatus.ACTIVE.value,
        status_reason="namespace is ready",
    )

    updater = "test_user@example.com"
    mock_message_sender = AsyncMock()

    await delete_namespace_in_cluster(db_session, env.project, updater, mock_message_sender)

    mock_message_sender.enqueue.assert_awaited_once()
    args, kwargs = mock_message_sender.enqueue.call_args
    assert args[0] == env.project.cluster_id
    assert args[1].message_type == "project_namespace_delete"
    assert args[1].name == env.project.name
    assert args[1].project_id == env.project.id

    updated_namespace = await get_namespace_by_project_and_cluster(db_session, env.project.id, env.cluster.id)
    assert updated_namespace is not None
    assert updated_namespace.status == NamespaceStatus.TERMINATING
    assert updated_namespace.status_reason == "Namespace is being deleted"


@pytest.mark.asyncio
async def test_delete_namespace_in_cluster_namespace_not_found(db_session: AsyncSession) -> None:
    """Test deleting namespace when it doesn't exist."""
    env = await factory.create_basic_test_environment(db_session)

    updater = "test_user@example.com"
    mock_message_sender = AsyncMock()

    with pytest.raises(NotFoundException) as exc_info:
        await delete_namespace_in_cluster(db_session, env.project, updater, mock_message_sender)

    assert f"Namespace for project {env.project.id} not found in cluster {env.project.cluster_id}." in str(
        exc_info.value
    )
    mock_message_sender.enqueue.assert_not_awaited()


@pytest.mark.asyncio
async def test_record_unmanaged_namespace_create_new(db_session: AsyncSession) -> None:
    """Test recording unmanaged namespace creates new namespace when it doesn't exist."""
    env = await factory.create_basic_test_environment(db_session)

    message = UnmanagedNamespaceMessage(
        message_type="unmanaged_namespace", namespace_name="external-namespace", namespace_status=NamespaceStatus.ACTIVE
    )

    await record_unmanaged_namespace(db_session, env.cluster, message)

    created_namespace = await get_namespace_by_name_and_cluster(db_session, env.cluster.id, message.namespace_name)
    assert created_namespace is not None
    assert created_namespace.name == message.namespace_name
    assert created_namespace.cluster_id == env.cluster.id
    assert created_namespace.project_id is None  # Unmanaged
    assert created_namespace.status == NamespaceStatus.ACTIVE
    assert created_namespace.status_reason == "Unmanaged namespace status: Active"


@pytest.mark.asyncio
async def test_record_unmanaged_namespace_update_existing(db_session: AsyncSession) -> None:
    """Test recording unmanaged namespace updates existing namespace when found."""
    env = await factory.create_basic_test_environment(db_session)

    existing_namespace = await factory.create_namespace(
        db_session,
        cluster=env.cluster,
        project=None,
        name="external-namespace",
        status=NamespaceStatus.ACTIVE.value,
        status_reason="Unmanaged namespace",
        creator="system",
    )

    message = UnmanagedNamespaceMessage(
        message_type="unmanaged_namespace",
        namespace_name="external-namespace",
        namespace_status=NamespaceStatus.TERMINATING,
    )

    await record_unmanaged_namespace(db_session, env.cluster, message)

    updated_namespace = await get_namespace_by_name_and_cluster(db_session, env.cluster.id, message.namespace_name)
    assert updated_namespace is not None
    assert updated_namespace.id == existing_namespace.id
    assert updated_namespace.status == NamespaceStatus.TERMINATING


@pytest.mark.asyncio
async def test_record_unmanaged_namespace_ignores_managed_namespace(db_session: AsyncSession) -> None:
    env = await factory.create_basic_test_environment(db_session)
    managed_ns = await factory.create_namespace(
        db_session,
        cluster=env.cluster,
        project=env.project,
        name="managed-namespace",
        status=NamespaceStatus.ACTIVE.value,
        status_reason="Managed namespace",
    )

    message = UnmanagedNamespaceMessage(
        message_type="unmanaged_namespace",
        namespace_name="managed-namespace",
        namespace_status=NamespaceStatus.TERMINATING,
    )
    await record_unmanaged_namespace(db_session, env.cluster, message)

    unchanged = await get_namespace_by_name_and_cluster(db_session, env.cluster.id, managed_ns.name)
    assert unchanged is not None
    assert unchanged.project_id == env.project.id
    assert unchanged.status == NamespaceStatus.ACTIVE


@pytest.mark.asyncio
async def test_handle_namespace_deleted_managed_namespace(db_session: AsyncSession) -> None:
    """Test handling namespace deleted message for a managed namespace, where project is not DELETING."""
    env = await factory.create_basic_test_environment(db_session)

    namespace = await factory.create_namespace(
        db_session,
        cluster=env.cluster,
        project=env.project,
        status=NamespaceStatus.TERMINATING.value,
        status_reason="Namespace is being deleted",
    )

    message = NamespaceDeletedMessage(
        message_type="namespace_deleted",
        namespace_name=namespace.name,
    )

    await handle_namespace_deleted(AsyncMock(spec=KeycloakAdmin), db_session, env.cluster, message)

    updated_namespace = await get_namespace_by_name_and_cluster(db_session, env.cluster.id, namespace.name)
    assert updated_namespace is not None
    assert updated_namespace.status == NamespaceStatus.DELETED
    assert updated_namespace.status_reason == "Namespace deleted"

    project = await get_project_by_id(db_session, env.project.id)
    assert project is not None
    assert project.status == ProjectStatus.FAILED


@patch("app.projects.service.delete_group")
@pytest.mark.asyncio
async def test_handle_namespace_deleted_managed_namespace_deleting_project(
    mock_delete_group: MagicMock, db_session: AsyncSession
) -> None:
    """Test handling namespace deleted message for a managed namespace, where the project is in DELETING status."""
    env = await factory.create_basic_test_environment(db_session, create_project_quota=True)
    env.project.status = ProjectStatus.DELETING
    env.project.quota.status = QuotaStatus.DELETED
    env.project.keycloak_group_id = "test-group-id"
    await db_session.flush()

    namespace = await factory.create_namespace(
        db_session,
        cluster=env.cluster,
        project=env.project,
        status=NamespaceStatus.TERMINATING.value,
        status_reason="Namespace is being deleted",
    )

    message = NamespaceDeletedMessage(
        message_type="namespace_deleted",
        namespace_name=namespace.name,
    )

    dummy_kc_admin = AsyncMock(spec=KeycloakAdmin)

    await handle_namespace_deleted(dummy_kc_admin, db_session, env.cluster, message)

    assert await get_namespace_by_name_and_cluster(db_session, env.cluster.id, namespace.name) is None
    assert await get_project_by_id(db_session, env.project.id) is None

    mock_delete_group.assert_awaited_once_with(dummy_kc_admin, "test-group-id")


@pytest.mark.asyncio
async def test_handle_namespace_deleted_unmanaged_namespace(db_session: AsyncSession) -> None:
    """Test handling namespace deleted message for an unmanaged namespace."""
    env = await factory.create_basic_test_environment(db_session)
    namespace = await factory.create_namespace(
        db_session,
        cluster=env.cluster,
        project=None,
        name="unmanaged-namespace",
        status=NamespaceStatus.TERMINATING.value,
        status_reason="Unmanaged namespace being deleted",
        creator="system",
    )

    message = NamespaceDeletedMessage(
        message_type="namespace_deleted",
        namespace_name=namespace.name,
    )

    await handle_namespace_deleted(AsyncMock(spec=KeycloakAdmin), db_session, env.cluster, message)
    assert await get_namespace_by_name_and_cluster(db_session, env.cluster.id, namespace.name) is None


@pytest.mark.asyncio
async def test_handle_namespace_deleted_namespace_not_found(db_session: AsyncSession) -> None:
    """Test handling namespace deleted message when namespace doesn't exist in database."""
    env = await factory.create_basic_test_environment(db_session)

    message = NamespaceDeletedMessage(
        message_type="namespace_deleted",
        namespace_name="nonexistent-namespace",
    )

    with pytest.raises(NotFoundException):
        await handle_namespace_deleted(AsyncMock(spec=KeycloakAdmin), db_session, env.cluster, message)


@pytest.mark.asyncio
async def test_handle_namespace_deleted_managed_namespace_project_not_found(db_session: AsyncSession) -> None:
    env = await factory.create_basic_test_environment(db_session)
    namespace = await factory.create_namespace(
        db_session,
        cluster=env.cluster,
        project=env.project,
        status=NamespaceStatus.TERMINATING.value,
        status_reason="Namespace is being deleted",
    )
    message = NamespaceDeletedMessage(
        message_type="namespace_deleted",
        namespace_name=namespace.name,
    )

    with (
        patch("app.namespaces.service.get_project_by_id", return_value=None),
        pytest.raises(NotFoundException, match=f"Project {env.project.id} not found."),
    ):
        await handle_namespace_deleted(AsyncMock(spec=KeycloakAdmin), db_session, env.cluster, message)


@pytest.mark.asyncio
async def test_create_namespace_for_project_includes_preemption_annotations(db_session: AsyncSession) -> None:
    """Preemption annotations are embedded in the manifest when the project has gpu preemption enabled."""
    env = await factory.create_basic_test_environment(db_session)
    env.project.gpu_preemption_enabled = True
    env.project.gpu_preemption_threshold = 50
    env.project.gpu_preemption_grace_period = 1800
    env.project.gpu_preemption_policy = GpuPreemptionPolicy.ON_PRESSURE
    await db_session.flush()

    mock_message_sender = AsyncMock(spec=MessageSender)

    await create_namespace_for_project(db_session, env.project, env.cluster.id, "user@test.com", mock_message_sender)

    args, _ = mock_message_sender.enqueue.call_args
    manifest = args[1].namespace_manifest
    annotations = manifest.metadata.annotations
    assert annotations is not None
    assert annotations["kaiwo.silogen.ai/gpu-preemption.enabled"] == "true"
    assert annotations["kaiwo.silogen.ai/gpu-preemption.threshold"] == "50"
    assert annotations["kaiwo.silogen.ai/gpu-preemption.grace-period"] == "1800s"
    assert annotations["kaiwo.silogen.ai/gpu-preemption.policy"] == "OnPressure"


@pytest.mark.asyncio
async def test_send_project_namespace_manifest_update_enabled(db_session: AsyncSession) -> None:
    """send_project_namespace_manifest_update sends a ProjectNamespaceUpdateMessage with all Kaiwo annotations."""
    env = await factory.create_basic_test_environment(db_session)
    gpu_preemption = GpuPreemptionConfig(
        enabled=True, threshold=80, grace_period=900, policy=GpuPreemptionPolicy.ALWAYS
    )
    mock_message_sender = AsyncMock(spec=MessageSender)

    await send_project_namespace_manifest_update(env.project, gpu_preemption, mock_message_sender)

    mock_message_sender.enqueue.assert_awaited_once()
    args, _ = mock_message_sender.enqueue.call_args
    assert args[0] == env.project.cluster_id
    assert isinstance(args[1], ProjectNamespaceUpdateMessage)
    assert args[1].message_type == "project_namespace_update"
    annotations = args[1].namespace_manifest.metadata.annotations
    assert annotations is not None
    assert annotations["kaiwo.silogen.ai/gpu-preemption.enabled"] == "true"
    assert annotations["kaiwo.silogen.ai/gpu-preemption.threshold"] == "80"
    assert annotations["kaiwo.silogen.ai/gpu-preemption.grace-period"] == "900s"
    assert annotations["kaiwo.silogen.ai/gpu-preemption.policy"] == "Always"


@pytest.mark.asyncio
async def test_send_project_namespace_manifest_update_disabled(db_session: AsyncSession) -> None:
    """send_project_namespace_manifest_update sends a manifest with no annotations when disabled."""
    env = await factory.create_basic_test_environment(db_session)
    gpu_preemption = GpuPreemptionConfig(enabled=False)
    mock_message_sender = AsyncMock(spec=MessageSender)

    await send_project_namespace_manifest_update(env.project, gpu_preemption, mock_message_sender)

    mock_message_sender.enqueue.assert_awaited_once()
    args, _ = mock_message_sender.enqueue.call_args
    assert isinstance(args[1], ProjectNamespaceUpdateMessage)
    assert args[1].namespace_manifest.metadata.annotations is None


@pytest.mark.asyncio
async def test_update_project_namespace_status_no_preemption_field_skips_reconciliation(
    db_session: AsyncSession,
) -> None:
    """Status message without gpu_preemption field does not trigger re-apply (old agent backward compat)."""
    env = await factory.create_basic_test_environment(db_session)
    env.project.gpu_preemption_enabled = True
    env.project.gpu_preemption_threshold = 50
    await db_session.flush()

    await factory.create_namespace(
        db_session, cluster=env.cluster, project=env.project, status=NamespaceStatus.PENDING.value
    )

    message = ProjectNamespaceStatusMessage(
        message_type="project_namespace_status",
        project_id=env.project.id,
        status=NamespaceStatus.ACTIVE,
        status_reason=None,
        gpu_preemption=None,
    )

    with patch("app.projects.service.update_project_status_from_components"):
        await update_project_namespace_status(object(), db_session, env.cluster, message)

    updated_namespace = await get_namespace_by_project_and_cluster(db_session, env.project.id, env.cluster.id)
    assert updated_namespace is not None
    assert updated_namespace.status == NamespaceStatus.ACTIVE


@pytest.mark.asyncio
async def test_update_project_namespace_status_matching_preemption_skips_reconciliation(
    db_session: AsyncSession,
) -> None:
    """Status message with gpu_preemption matching DB does not trigger re-apply."""
    env = await factory.create_basic_test_environment(db_session)
    env.project.gpu_preemption_enabled = True
    env.project.gpu_preemption_threshold = 50
    env.project.gpu_preemption_grace_period = 1800
    env.project.gpu_preemption_policy = GpuPreemptionPolicy.ON_PRESSURE
    await db_session.flush()

    await factory.create_namespace(
        db_session, cluster=env.cluster, project=env.project, status=NamespaceStatus.PENDING.value
    )

    observed = GpuPreemptionConfig(
        enabled=True, threshold=50, grace_period=1800, policy=GpuPreemptionPolicy.ON_PRESSURE
    )
    message = ProjectNamespaceStatusMessage(
        message_type="project_namespace_status",
        project_id=env.project.id,
        status=NamespaceStatus.ACTIVE,
        status_reason=None,
        gpu_preemption=observed,
    )

    with patch("app.projects.service.update_project_status_from_components"):
        await update_project_namespace_status(object(), db_session, env.cluster, message)

    updated_namespace = await get_namespace_by_project_and_cluster(db_session, env.project.id, env.cluster.id)
    assert updated_namespace is not None
    assert updated_namespace.status == NamespaceStatus.ACTIVE


@pytest.mark.asyncio
async def test_update_project_namespace_status_mismatched_preemption_fails_namespace(
    db_session: AsyncSession,
) -> None:
    """Status message with gpu_preemption differing from DB marks namespace as FAILED."""
    env = await factory.create_basic_test_environment(db_session)
    env.project.gpu_preemption_enabled = True
    env.project.gpu_preemption_threshold = 80
    env.project.gpu_preemption_grace_period = 900
    env.project.gpu_preemption_policy = GpuPreemptionPolicy.ALWAYS
    await db_session.flush()

    await factory.create_namespace(
        db_session, cluster=env.cluster, project=env.project, status=NamespaceStatus.PENDING.value
    )

    # Agent observed stale config (threshold differs)
    observed = GpuPreemptionConfig(enabled=True, threshold=50, grace_period=900, policy=GpuPreemptionPolicy.ALWAYS)
    message = ProjectNamespaceStatusMessage(
        message_type="project_namespace_status",
        project_id=env.project.id,
        status=NamespaceStatus.ACTIVE,
        status_reason=None,
        gpu_preemption=observed,
    )

    with patch("app.projects.service.update_project_status_from_components"):
        await update_project_namespace_status(object(), db_session, env.cluster, message)

    updated_namespace = await get_namespace_by_project_and_cluster(db_session, env.project.id, env.cluster.id)
    assert updated_namespace is not None
    assert updated_namespace.status == NamespaceStatus.FAILED
    assert updated_namespace.status_reason is not None
    assert "does not match" in updated_namespace.status_reason
