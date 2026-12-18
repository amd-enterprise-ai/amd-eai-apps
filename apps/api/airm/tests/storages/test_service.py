# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call, patch
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from api_common.exceptions import ConflictException, NotFoundException, ValidationException
from api_common.secrets import SecretUseCase
from app.projects.enums import ProjectStatus
from app.secrets.enums import ProjectSecretStatus, SecretScope
from app.storages.enums import ProjectStorageStatus, StorageScope, StorageStatus, StorageType
from app.storages.messaging import ProjectStorageUpdateMessage
from app.storages.models import ProjectStorage as ProjectStorageModel
from app.storages.models import Storage as StorageModel
from app.storages.repository import create_project_storage_configmap, get_project_storage, get_storage_by_id
from app.storages.schemas import ProjectStoragesWithParentStorage, S3Spec, StorageIn, Storages
from app.storages.service import (
    _assign_and_get_project_storage,
    assign_projects_to_storage,
    create_storage,
    ensure_organization_scoped_secret_exists,
    get_project_storages_in_project,
    get_storages_with_assigned_project_storages,
    recalculate_storage_status,
    submit_delete_project_storage,
    submit_delete_storage,
    update_configmap_status,
    update_project_storage_assignments,
    update_project_storage_composite_status,
    update_project_storage_secret_status,
    update_storage_overall_status,
)
from app.workloads.enums import ConfigMapStatus
from tests import factory  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_get_storages_with_assigned_project_storages_all_storages(db_session: AsyncSession) -> None:
    """Test retrieving all storages with their project assignments."""
    env = await factory.create_basic_test_environment(db_session)
    secret = await factory.create_secret(db_session)

    await factory.create_storage_with_project_assignment(
        db_session, env.project, secret, name="storage1", storage_status=StorageStatus.SYNCED.value
    )

    await factory.create_storage_with_project_assignment(
        db_session, env.project, secret, name="storage2", storage_status=StorageStatus.SYNCED.value
    )

    result = await get_storages_with_assigned_project_storages(db_session)

    assert isinstance(result, Storages)
    assert len(result.data) == 2
    storage_names = [storage.name for storage in result.data]
    assert "storage1" in storage_names
    assert "storage2" in storage_names

    for secret in result.data:
        assert len(secret.project_storages) == 1
        assert secret.project_storages[0].project.id == env.project.id
        assert secret.project_storages[0].project.name == env.project.name
        assert secret.project_storages[0].project.description == env.project.description
        assert secret.project_storages[0].project.cluster_id == env.project.cluster_id
        assert secret.project_storages[0].project.status == env.project.status


@pytest.mark.asyncio
async def test_get_storages_with_assigned_project_storages_no_storages(db_session: AsyncSession) -> None:
    """Test retrieving storages when none exist."""
    env = await factory.create_basic_test_environment(db_session)
    result = await get_storages_with_assigned_project_storages(db_session)

    assert isinstance(result, Storages)
    assert len(result.data) == 0


@pytest.mark.asyncio
async def test_get_storages_with_no_project_storages(db_session: AsyncSession) -> None:
    """Test retrieving storages that have no project assignments."""
    env = await factory.create_basic_test_environment(db_session)
    secret = await factory.create_secret(db_session)

    await factory.create_storage(
        db_session,
        name="db-password",
        storage_type=StorageType.S3.value,
        status=StorageStatus.PENDING.value,
        secret_id=secret.id,
    )

    result = await get_storages_with_assigned_project_storages(db_session)

    assert isinstance(result, Storages)
    assert len(result.data) == 1
    assert result.data[0].project_storages == []


@pytest.mark.asyncio
async def test_get_project_storages_in_project(db_session: AsyncSession) -> None:
    """Test retrieving project storages for a specific project."""
    env = await factory.create_basic_test_environment(db_session)
    secret = await factory.create_secret(db_session)
    project2 = await factory.create_project(
        db_session, env.cluster, name="project2", project_status=ProjectStatus.READY
    )

    storage = await factory.create_storage_with_project_assignment(
        db_session,
        env.project,
        secret=secret,
        name="new-storage",
        storage_status=StorageStatus.SYNCED.value,
        project_storage_status=ProjectStorageStatus.SYNCED.value,
    )

    await factory.create_project_storage(
        db_session,
        project=project2,
        storage=storage,
        status=ProjectStorageStatus.SYNCED.value,
    )

    result = await get_project_storages_in_project(db_session, env.project)

    assert isinstance(result, ProjectStoragesWithParentStorage)
    assert len(result.data) == 1

    project_storage = result.data[0]
    assert project_storage.project.id == env.project.id
    assert project_storage.project.name == env.project.name
    assert project_storage.project.cluster_id == env.project.cluster_id
    assert project_storage.project.status == env.project.status
    assert project_storage.status == ProjectStorageStatus.SYNCED
    assert project_storage.storage.name == "new-storage"
    assert project_storage.storage.type == StorageType.S3
    assert project_storage.storage.status == StorageStatus.SYNCED
    assert project_storage.storage.scope == StorageScope.ORGANIZATION


@pytest.mark.asyncio
async def test_create_storage_without_projects(db_session: AsyncSession) -> None:
    """Test successful storage creation without project assignments."""
    mock_message_sender = AsyncMock()
    env = await factory.create_basic_test_environment(db_session)
    secret = await factory.create_secret(db_session)

    storage_in = StorageIn(
        name="test-storage",
        type=StorageType.S3,
        scope=StorageScope.ORGANIZATION,
        secret_id=secret.id,
        spec=S3Spec(
            bucket_url="https://some-bucket-name.s3.amazonaws.com/path/",
            access_key_name="accessKeyName",
            secret_key_name="secretKeyName",
        ),
        project_ids=[],
    )

    with (
        patch("app.storages.service.get_organization_secret_assignment") as mock_get_organization_secret_assignment,
        patch(
            "app.storages.service.create_organization_secret_assignment"
        ) as mock_create_organization_secret_assignment,
    ):
        result = await create_storage(db_session, "test", storage_in, message_sender=mock_message_sender)

    assert result is not None
    assert result.name == "test-storage"
    assert result.type == StorageType.S3
    assert result.scope == StorageScope.ORGANIZATION
    assert result.status == StorageStatus.UNASSIGNED
    assert result.project_storages == []

    mock_get_organization_secret_assignment.assert_not_awaited()
    mock_create_organization_secret_assignment.assert_not_awaited()


@pytest.mark.asyncio
async def test_create_storage_with_projects(db_session: AsyncSession) -> None:
    """Test creating storage with project assignments using real database operations."""
    mock_message_sender = AsyncMock()
    env = await factory.create_basic_test_environment(db_session)
    secret = await factory.create_secret(db_session)
    project = await factory.create_project(db_session, env.cluster, name="project1", project_status=ProjectStatus.READY)

    await factory.create_organization_secret_assignment(db_session, project, secret)

    storage_in = StorageIn(
        name="test-storage",
        type=StorageType.S3,
        scope=StorageScope.ORGANIZATION,
        secret_id=secret.id,
        spec=S3Spec(
            bucket_url="https://some-bucket-name.s3.amazonaws.com/path/",
            access_key_name="accessKeyName",
            secret_key_name="secretKeyName",
        ),
        project_ids=[project.id],
    )

    result = await create_storage(db_session, "test@example.com", storage_in, message_sender=mock_message_sender)

    assert result.name == "test-storage"
    assert result.status == StorageStatus.PENDING

    assert mock_message_sender.enqueue.await_count == 1

    stored_storage = await get_storage_by_id(db_session, result.id)
    assert stored_storage is not None
    assert stored_storage.name == "test-storage"


@pytest.mark.asyncio
async def test_create_storage_duplicate_name(db_session: AsyncSession) -> None:
    mock_message_sender = AsyncMock()
    env = await factory.create_basic_test_environment(db_session)
    secret = await factory.create_secret(db_session)
    await factory.create_storage(db_session, secret_id=secret.id, name="duplicate-secret")

    storage_in = StorageIn(
        name="duplicate-secret",
        type=StorageType.S3,
        scope=StorageScope.ORGANIZATION,
        secret_id=secret.id,
        spec=S3Spec(
            bucket_url="https://some-bucket-name.s3.amazonaws.com/path/",
            access_key_name="accessKeyName",
            secret_key_name="secretKeyName",
        ),
        project_ids=[],
    )

    with patch("app.storages.service.get_organization_secret_assignment"):
        with pytest.raises(ConflictException, match=f"A storage with the name '{storage_in.name}' already exists"):
            await create_storage(db_session, "test@example.com", storage_in, message_sender=mock_message_sender)


@pytest.mark.asyncio
async def test_create_storage_secret_not_found(db_session: AsyncSession) -> None:
    """Test creating storage with non-existent secret raises NotFoundException."""
    mock_message_sender = AsyncMock()
    env = await factory.create_basic_test_environment(db_session)
    non_existent_secret_id = uuid4()

    storage_in = StorageIn(
        name="test-storage",
        type=StorageType.S3,
        scope=StorageScope.ORGANIZATION,
        secret_id=non_existent_secret_id,
        spec=S3Spec(
            bucket_url="https://some-bucket-name.s3.amazonaws.com/path/",
            access_key_name="accessKeyName",
            secret_key_name="secretKeyName",
        ),
        project_ids=[],
    )

    with pytest.raises(NotFoundException, match=f"Secret with ID {non_existent_secret_id} not found"):
        await create_storage(db_session, "test@example.com", storage_in, message_sender=mock_message_sender)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "secret_scope,use_case,test_description",
    [
        (SecretScope.PROJECT.value, SecretUseCase.S3.value, "project-scoped secret with S3 use case"),
        (
            SecretScope.ORGANIZATION.value,
            SecretUseCase.HUGGING_FACE.value,
            "organization-scoped secret with HuggingFace use case",
        ),
        (SecretScope.ORGANIZATION.value, None, "organization-scoped secret with no use case"),
    ],
)
async def test_create_storage_invalid_secret_rejected(
    db_session: AsyncSession, secret_scope: str, use_case: str | None, test_description: str
) -> None:
    """Test creating storage with invalid secret configuration raises ValidationException."""
    mock_message_sender = AsyncMock()
    env = await factory.create_basic_test_environment(db_session)
    secret = await factory.create_secret(db_session, secret_scope=secret_scope, use_case=use_case)

    storage_in = StorageIn(
        name="test-storage",
        type=StorageType.S3,
        scope=StorageScope.ORGANIZATION,
        secret_id=secret.id,
        spec=S3Spec(
            bucket_url="https://some-bucket-name.s3.amazonaws.com/path/",
            access_key_name="accessKeyName",
            secret_key_name="secretKeyName",
        ),
        project_ids=[],
    )

    with pytest.raises(
        ValidationException, match="Only organization-scoped secrets with S3 use case can be used for storage"
    ):
        await create_storage(db_session, "test@example.com", storage_in, message_sender=mock_message_sender)


@pytest.mark.asyncio
async def test_submit_delete_storage_pending_state(db_session: AsyncSession) -> None:
    """Test deleting storage in pending state fails."""
    mock_message_sender = AsyncMock()
    env = await factory.create_basic_test_environment(db_session)
    secret = await factory.create_secret(db_session)
    storage = await factory.create_storage(db_session, secret_id=secret.id, status=StorageStatus.PENDING.value)

    user = "test@example.com"
    with pytest.raises(ConflictException, match="Storage is in PENDING state and cannot be deleted"):
        await submit_delete_storage(db_session, storage, user, message_sender=mock_message_sender)


@pytest.mark.asyncio
async def test_submit_delete_storage_already_deleting(db_session: AsyncSession) -> None:
    """Test deleting storage already marked for deletion."""
    mock_message_sender = AsyncMock()
    env = await factory.create_basic_test_environment(db_session)
    secret = await factory.create_secret(db_session)
    storage = await factory.create_storage(db_session, secret_id=secret.id, status=StorageStatus.DELETING.value)

    user = "test@example.com"
    with pytest.raises(ConflictException, match="Storage is already marked for deletion"):
        await submit_delete_storage(db_session, storage, user, message_sender=mock_message_sender)


@pytest.mark.asyncio
async def test_submit_delete_storage_without_project_storages(db_session: AsyncSession) -> None:
    """Test deleting storage without project assignments."""
    mock_message_sender = AsyncMock()
    env = await factory.create_basic_test_environment(db_session)
    secret = await factory.create_secret(db_session)
    storage = await factory.create_storage(db_session, secret_id=secret.id, status=StorageStatus.SYNCED.value)

    user = "test@example.com"

    # Eagerly load the project_storages relationship to avoid lazy loading issues
    stmt = (
        select(StorageModel).where(StorageModel.id == storage.id).options(selectinload(StorageModel.project_storages))
    )
    result = await db_session.execute(stmt)
    storage = result.scalar_one()
    await submit_delete_storage(db_session, storage, user, message_sender=mock_message_sender)

    # Verify the storage was deleted directly since it had no project assignments
    # Check by querying the database since the object may be detached
    deleted_storage = await db_session.get(StorageModel, storage.id)
    assert deleted_storage is None or deleted_storage.status == StorageStatus.DELETED.value


@pytest.mark.asyncio
async def test_submit_delete_storage_with_project_secrets(db_session: AsyncSession) -> None:
    """Test deleting storage with project assignments."""
    mock_message_sender = AsyncMock()
    env = await factory.create_basic_test_environment(db_session)
    secret = await factory.create_secret(db_session)

    storage = await factory.create_storage_with_project_assignment(
        db_session, env.project, secret, name="storage1", storage_status=StorageStatus.SYNCED.value
    )

    user = "test@example.com"

    # Eagerly load the project_storages and their project relationships
    stmt = (
        select(StorageModel)
        .where(StorageModel.id == storage.id)
        .options(selectinload(StorageModel.project_storages).selectinload(ProjectStorageModel.project))
    )
    result = await db_session.execute(stmt)
    storage = result.scalar_one()
    await submit_delete_storage(db_session, storage, user, message_sender=mock_message_sender)

    await db_session.refresh(storage)
    assert storage.status == StorageStatus.DELETING.value

    # Verify project storage status was updated
    project_storage = storage.project_storages[0]
    await db_session.refresh(project_storage)
    assert project_storage.status == ProjectStorageStatus.DELETING.value


@pytest.mark.asyncio
async def test_submit_delete_project_storage_already_deleting(db_session: AsyncSession) -> None:
    """Test deleting project storage already marked for deletion."""
    mock_message_sender = AsyncMock()
    env = await factory.create_basic_test_environment(db_session)
    secret = await factory.create_secret(db_session)

    storage = await factory.create_storage_with_project_assignment(
        db_session, env.project, secret, name="storage1", storage_status=StorageStatus.SYNCED.value
    )

    project_secret = await factory.create_organization_secret_assignment(
        db_session, env.project, secret, status=ProjectSecretStatus.SYNCED.value
    )
    project_storage = await factory.create_project_storage(
        db_session, env.project, storage, status=ProjectStorageStatus.DELETING.value
    )

    user = "test@example.com"
    with pytest.raises(ConflictException, match="Project Storage is already marked for deletion"):
        await submit_delete_project_storage(db_session, project_storage, user, message_sender=mock_message_sender)


@pytest.mark.asyncio
async def test_submit_delete_project_storage_success(db_session: AsyncSession) -> None:
    """Test successful project storage deletion."""
    mock_message_sender = AsyncMock()
    env = await factory.create_basic_test_environment(db_session)
    secret = await factory.create_secret(db_session)

    storage = await factory.create_storage_with_project_assignment(
        db_session, env.project, secret, name="storage1", storage_status=StorageStatus.SYNCED.value
    )

    project_secret = await factory.create_organization_secret_assignment(
        db_session, env.project, secret, status=ProjectSecretStatus.SYNCED.value
    )
    project_storage = await factory.create_project_storage(
        db_session, env.project, storage, status=ProjectStorageStatus.SYNCED.value
    )

    user = "test@example.com"
    await submit_delete_project_storage(db_session, project_storage, user, message_sender=mock_message_sender)

    await db_session.refresh(project_storage)
    assert project_storage.status == ProjectStorageStatus.DELETING.value


@pytest.mark.asyncio
async def test_update_project_storage_assignments_remove_project(db_session: AsyncSession) -> None:
    """Test removing project from storage assignment."""
    mock_message_sender = AsyncMock()
    env = await factory.create_basic_test_environment(db_session)
    secret = await factory.create_secret(db_session)
    storage = await factory.create_storage_with_project_assignment(
        db_session, env.project, secret, storage_status=StorageStatus.SYNCED.value
    )

    stmt = (
        select(StorageModel)
        .where(StorageModel.id == storage.id)
        .options(selectinload(StorageModel.project_storages).selectinload(ProjectStorageModel.project))
    )
    result = await db_session.execute(stmt)
    storage = result.scalar_one()

    user_email = "test@example.com"
    await update_project_storage_assignments(
        session=db_session, user_email=user_email, storage=storage, project_ids=[], message_sender=mock_message_sender
    )

    await db_session.refresh(storage)
    assert storage.project_storages[0].status == ProjectStorageStatus.DELETING.value
    assert storage.status == StorageStatus.PENDING.value


@pytest.mark.asyncio
async def test_update_project_storage_assignments_no_changes(db_session: AsyncSession) -> None:
    """Test updating project assignments with no changes."""
    mock_message_sender = AsyncMock()
    env = await factory.create_basic_test_environment(db_session)
    secret = await factory.create_secret(db_session)
    storage = await factory.create_storage_with_project_assignment(
        db_session, env.project, secret, storage_status=StorageStatus.SYNCED.value
    )

    stmt = (
        select(StorageModel).where(StorageModel.id == storage.id).options(selectinload(StorageModel.project_storages))
    )
    result = await db_session.execute(stmt)
    storage = result.scalar_one()

    with pytest.raises(ValueError, match="No changes in project assignments"):
        await update_project_storage_assignments(
            session=db_session,
            user_email="user@example.com",
            storage=storage,
            project_ids=[env.project.id],
            message_sender=mock_message_sender,
        )


@pytest.mark.asyncio
async def test_update_project_storage_assignments_invalid_status(db_session: AsyncSession) -> None:
    """Test updating project assignments with invalid storage status."""
    mock_message_sender = AsyncMock()
    env = await factory.create_basic_test_environment(db_session)
    secret = await factory.create_secret(db_session, status=StorageStatus.FAILED.value)
    storage = await factory.create_storage(db_session, secret_id=secret.id, status=StorageStatus.SYNCED.value)

    stmt = (
        select(StorageModel).where(StorageModel.id == storage.id).options(selectinload(StorageModel.project_storages))
    )
    result = await db_session.execute(stmt)
    storage = result.scalar_one()

    with pytest.raises(ValidationException, match=f"project id={env.project.id} not READY"):
        await update_project_storage_assignments(
            session=db_session,
            user_email="user@example.com",
            storage=storage,
            project_ids=[env.project.id],
            message_sender=mock_message_sender,
        )


@pytest.mark.asyncio
async def test_update_project_storage_assignments_project_not_ready(db_session: AsyncSession) -> None:
    """Test updating project assignments when project is not ready."""
    mock_message_sender = AsyncMock()
    env = await factory.create_basic_test_environment(db_session)
    project = await factory.create_project(db_session, env.cluster, name="failed-project")
    project.status = ProjectStatus.FAILED.value

    secret = await factory.create_secret(db_session)
    storage = await factory.create_storage(db_session, secret_id=secret.id, status=StorageStatus.SYNCED.value)

    stmt = (
        select(StorageModel).where(StorageModel.id == storage.id).options(selectinload(StorageModel.project_storages))
    )
    result = await db_session.execute(stmt)
    storage = result.scalar_one()

    with pytest.raises(ValidationException, match=f"project id={project.id} not READY"):
        await update_project_storage_assignments(
            session=db_session,
            user_email="user@example.com",
            storage=storage,
            project_ids=[project.id],
            message_sender=mock_message_sender,
        )


@pytest.mark.asyncio
@patch("app.storages.service.update_storage_overall_status")
@patch("app.storages.service.get_configmap_by_project_storage_id")
@patch("app.storages.service.get_project_storage_by_id")
@patch("app.storages.service.delete_project_storage")
@patch("app.storages.service.update_project_storage_configmap_status")
@patch("app.storages.service.update_project_storage_composite_status")
async def test_update_configmap_status_deleted_status(
    mock_update_composite: MagicMock,
    mock_update_configmap: MagicMock,
    mock_delete_project_storage: MagicMock,
    mock_get_project_storage: MagicMock,
    mock_get_configmap: MagicMock,
    mock_update_storage_overall_status: MagicMock,
    db_session: AsyncSession,
) -> None:
    """Test update_configmap_status when status is DELETED."""
    env = await factory.create_basic_test_environment(db_session)
    secret = await factory.create_secret(db_session)
    storage = await factory.create_storage_with_project_assignment(
        db_session, env.project, secret, storage_status=StorageStatus.DELETING.value
    )

    project_storage = await get_project_storage(db_session, storage.id, env.project.id)
    configmap = await create_project_storage_configmap(
        session=db_session, project_storage_id=project_storage.id, user_email="tester@example.com"
    )

    message = ProjectStorageUpdateMessage(
        message_type="project_storage_update",
        project_storage_id=project_storage.id,
        status=ConfigMapStatus.DELETED,
        status_reason="ConfigMap deleted",
        updated_at=datetime.now(UTC),
    )

    mock_get_configmap.return_value = configmap
    mock_get_project_storage.return_value = project_storage

    await update_configmap_status(db_session, env.cluster, message)

    mock_get_configmap.assert_called_once_with(db_session, project_storage.id)
    mock_get_project_storage.assert_called_once_with(db_session, project_storage.id)
    mock_delete_project_storage.assert_called_once_with(db_session, project_storage)
    mock_update_storage_overall_status.assert_called_once_with(db_session, project_storage.storage_id)
    mock_update_configmap.assert_not_called()
    mock_update_composite.assert_not_called()


@pytest.mark.asyncio
@patch("app.storages.service.get_configmap_by_project_storage_id")
@patch("app.storages.service.get_project_storage_by_id")
@patch("app.storages.service.delete_project_storage")
@patch("app.storages.service.update_project_storage_configmap_status")
@patch("app.storages.service.update_project_storage_composite_status")
async def test_update_configmap_status_other_status(
    mock_update_composite: MagicMock,
    mock_update_configmap: MagicMock,
    mock_delete_project_storage: MagicMock,
    mock_get_project_storage: MagicMock,
    mock_get_configmap: MagicMock,
    db_session: AsyncSession,
) -> None:
    """Test update_configmap_status when status is not DELETED."""
    env = await factory.create_basic_test_environment(db_session)
    secret = await factory.create_secret(db_session)
    storage = await factory.create_storage_with_project_assignment(
        db_session, env.project, secret, storage_status=StorageStatus.SYNCED.value
    )

    project_storage = await get_project_storage(db_session, storage.id, env.project.id)
    configmap = await create_project_storage_configmap(
        session=db_session, project_storage_id=project_storage.id, user_email="tester@example.com"
    )

    message = ProjectStorageUpdateMessage(
        message_type="project_storage_update",
        project_storage_id=project_storage.id,
        status=ConfigMapStatus.ADDED,
        status_reason="ConfigMap added",
        updated_at=datetime.now(UTC),
    )

    mock_get_configmap.return_value = configmap
    mock_get_project_storage.return_value = project_storage

    await update_configmap_status(db_session, env.cluster, message)

    mock_get_configmap.assert_called_once_with(db_session, project_storage.id)
    mock_get_project_storage.assert_called_once_with(db_session, project_storage.id)
    mock_delete_project_storage.assert_not_called()
    mock_update_configmap.assert_called_once_with(
        db_session, configmap, ConfigMapStatus.ADDED, "ConfigMap added", "system"
    )
    mock_update_composite.assert_called_once_with(db_session, project_storage)


@pytest.mark.asyncio
@patch("app.storages.service.get_configmap_by_project_storage_id")
async def test_update_configmap_status_configmap_not_found(
    mock_get_configmap: MagicMock, db_session: AsyncSession
) -> None:
    """Test update_configmap_status raises NotFoundException when configmap not found."""
    env = await factory.create_basic_test_environment(db_session)

    message = ProjectStorageUpdateMessage(
        message_type="project_storage_update",
        project_storage_id=uuid4(),
        status=ConfigMapStatus.ADDED,
        status_reason="Test",
        updated_at=datetime.now(UTC),
    )

    mock_get_configmap.return_value = None

    with pytest.raises(NotFoundException, match="ProjectStorageConfigmap for project_storage_id .* not found"):
        await update_configmap_status(db_session, env.cluster, message)


@pytest.mark.asyncio
@patch("app.storages.service.get_configmap_by_project_storage_id")
@patch("app.storages.service.get_project_storage_by_id")
async def test_update_configmap_status_project_storage_not_found(
    mock_get_project_storage: MagicMock, mock_get_configmap: MagicMock, db_session: AsyncSession
) -> None:
    """Test update_configmap_status raises NotFoundException when project_storage not found."""
    env = await factory.create_basic_test_environment(db_session)

    message = ProjectStorageUpdateMessage(
        message_type="project_storage_update",
        project_storage_id=uuid4(),
        status=ConfigMapStatus.ADDED,
        status_reason="Test",
        updated_at=datetime.now(UTC),
    )

    mock_get_configmap.return_value = SimpleNamespace()  # Mock configmap
    mock_get_project_storage.return_value = None

    with pytest.raises(NotFoundException, match="ProjectStorage with id .* not found"):
        await update_configmap_status(db_session, env.cluster, message)


@pytest.mark.asyncio
@patch("app.storages.service.get_storage_by_secret_id")
@patch("app.storages.service.update_project_storage_composite_status")
async def test_update_project_storage_secret_status_success(
    mock_update_composite: MagicMock, mock_get_storage: MagicMock, db_session: AsyncSession
) -> None:
    """Test update_project_storage_secret_status successful execution."""
    env = await factory.create_basic_test_environment(db_session)
    secret = await factory.create_secret(db_session)
    storage = await factory.create_storage_with_project_assignment(
        db_session, env.project, secret, storage_status=StorageStatus.SYNCED.value
    )

    project_storage = await get_project_storage(db_session, storage.id, env.project.id)

    mock_get_storage.return_value = storage

    await update_project_storage_secret_status(db_session, secret.id, project_storage)

    mock_get_storage.assert_called_once_with(db_session, secret.id)
    mock_update_composite.assert_called_once_with(db_session, project_storage)


@pytest.mark.asyncio
@patch("app.storages.service.get_storage_by_secret_id")
async def test_update_project_storage_secret_status_storage_not_found(
    mock_get_storage: MagicMock, db_session: AsyncSession
) -> None:
    """Test update_project_storage_secret_status raises NotFoundException when storage not found."""
    env = await factory.create_basic_test_environment(db_session)
    secret = await factory.create_secret(db_session)
    storage = await factory.create_storage_with_project_assignment(
        db_session, env.project, secret, storage_status=StorageStatus.SYNCED.value
    )

    project_storage = await get_project_storage(db_session, storage.id, env.project.id)

    mock_get_storage.return_value = None

    with pytest.raises(NotFoundException, match="Storage with secret_id .* not found"):
        await update_project_storage_secret_status(db_session, secret.id, project_storage)


@pytest.mark.asyncio
@patch("app.storages.service.get_configmap_by_project_storage_id")
@patch("app.storages.service.get_organization_secret_assignment")
@patch("app.storages.service.resolve_project_storage_composite_status")
@patch("app.storages.service.update_project_storage_status")
async def test_update_project_storage_composite_status_success(
    mock_update_status: MagicMock,
    mock_resolve_status: MagicMock,
    mock_get_project_secret: MagicMock,
    mock_get_configmap: MagicMock,
    db_session: AsyncSession,
) -> None:
    """Test update_project_storage_composite_status successful execution."""
    env = await factory.create_basic_test_environment(db_session)
    secret = await factory.create_secret(db_session)
    storage = await factory.create_storage_with_project_assignment(
        db_session, env.project, secret, storage_status=StorageStatus.SYNCED.value
    )

    project_storage = await get_project_storage(db_session, storage.id, env.project.id)
    configmap = await create_project_storage_configmap(
        session=db_session, project_storage_id=project_storage.id, user_email="tester@example.com"
    )
    project_secret = await factory.create_organization_secret_assignment(db_session, env.project, secret)

    mock_get_configmap.return_value = configmap
    mock_get_project_secret.return_value = project_secret
    mock_resolve_status.return_value = (ProjectStorageStatus.SYNCED, "All components synced")

    await update_project_storage_composite_status(db_session, project_storage)

    mock_get_configmap.assert_called_once_with(db_session, project_storage.id)
    mock_get_project_secret.assert_called_once_with(db_session, secret.id, project_storage.project_id)
    mock_resolve_status.assert_called_once_with(configmap, project_secret)
    mock_update_status.assert_called_once_with(
        db_session, project_storage, ProjectStorageStatus.SYNCED, "All components synced", "system"
    )


@pytest.mark.asyncio
@patch("app.storages.service.get_configmap_by_project_storage_id")
async def test_update_project_storage_composite_status_configmap_not_found(
    mock_get_configmap: MagicMock, db_session: AsyncSession
) -> None:
    """Test update_project_storage_composite_status raises NotFoundException when configmap not found."""
    env = await factory.create_basic_test_environment(db_session)
    secret = await factory.create_secret(db_session)
    storage = await factory.create_storage_with_project_assignment(
        db_session, env.project, secret, storage_status=StorageStatus.SYNCED.value
    )

    project_storage = await get_project_storage(db_session, storage.id, env.project.id)

    mock_get_configmap.return_value = None

    with pytest.raises(NotFoundException, match="ProjectStorageConfigmap for project_storage_id .* not found"):
        await update_project_storage_composite_status(db_session, project_storage)


@pytest.mark.asyncio
@patch("app.storages.service.get_configmap_by_project_storage_id")
@patch("app.storages.service.get_organization_secret_assignment")
async def test_update_project_storage_composite_status_project_secret_not_found(
    mock_get_organization_secret_assignment: MagicMock, mock_get_configmap: MagicMock, db_session: AsyncSession
) -> None:
    """Test update_project_storage_composite_status raises NotFoundException when project_secret not found."""
    env = await factory.create_basic_test_environment(db_session)
    secret = await factory.create_secret(db_session)
    storage = await factory.create_storage_with_project_assignment(
        db_session, env.project, secret, storage_status=StorageStatus.SYNCED.value
    )

    project_storage = await get_project_storage(db_session, storage.id, env.project.id)
    configmap = await create_project_storage_configmap(
        session=db_session, project_storage_id=project_storage.id, user_email="tester@example.com"
    )

    mock_get_configmap.return_value = configmap
    mock_get_organization_secret_assignment.return_value = None

    with pytest.raises(
        NotFoundException, match="OrganizationSecretAssignment for secret_id .* and project_id .* not found"
    ):
        await update_project_storage_composite_status(db_session, project_storage)


@pytest.mark.asyncio
async def test_update_storage_status_storage_not_found(db_session: AsyncSession) -> None:
    """Test updating storage status when storage doesn't exist."""
    env = await factory.create_basic_test_environment(db_session)

    with (
        patch("app.storages.service.get_storage_by_id") as mock_get_storage,
        patch("app.storages.service.resolve_storage_status") as mock_resolve_storage_status,
        patch("app.storages.service.delete_storage_in_db") as mock_delete_storage_in_db,
        patch("app.storages.service.update_storage_status_in_db") as mock_update_storage_status_in_db,
        patch("app.storages.service.logger") as mock_logger,
    ):
        mock_get_storage.return_value = None

        await update_storage_overall_status(db_session, uuid4())

    mock_get_storage.assert_awaited_once()
    mock_logger.error.assert_called_once()
    mock_resolve_storage_status.assert_not_called()
    mock_delete_storage_in_db.assert_not_called()
    mock_update_storage_status_in_db.assert_not_called()


@pytest.mark.asyncio
async def test_update_storage_status_delete__parent(db_session: AsyncSession) -> None:
    """Test deleting storage when last child is deleted."""
    env = await factory.create_basic_test_environment(db_session)

    storage = SimpleNamespace(id=uuid4(), name="my-storage", status=StorageStatus.DELETING.value, project_storages=[])

    with (
        patch("app.storages.service.get_storage_by_id") as mock_get_storage,
        patch("app.storages.service.resolve_storage_status") as mock_resolve_storage_status,
        patch("app.storages.service.delete_storage_in_db") as mock_delete_storage_in_db,
        patch("app.storages.service.update_storage_status_in_db") as mock_update_storage_status_in_db,
    ):
        mock_get_storage.return_value = storage
        mock_resolve_storage_status.return_value = (StorageStatus.DELETED, None)

        await update_storage_overall_status(db_session, storage.id)

    mock_get_storage.assert_awaited_once()
    mock_resolve_storage_status.assert_called_once_with(storage.status, storage.project_storages)
    mock_delete_storage_in_db.assert_awaited_once_with(db_session, storage)
    mock_update_storage_status_in_db.assert_not_called()


@pytest.mark.asyncio
async def test_update_storage_status_child_deleted_parent_unassigned(db_session: AsyncSession) -> None:
    """Test keeping parent secret when other children remain after deletion."""
    env = await factory.create_basic_test_environment(db_session)

    storage = SimpleNamespace(id=uuid4(), name="my-storage", status=StorageStatus.DELETING.value, project_storages=[])

    with (
        patch("app.storages.service.get_storage_by_id") as mock_get_storage,
        patch("app.storages.service.resolve_storage_status") as mock_resolve_storage_status,
        patch("app.storages.service.delete_storage_in_db") as mock_delete_storage_in_db,
        patch("app.storages.service.update_storage_status_in_db") as mock_update_storage_status_in_db,
    ):
        mock_get_storage.return_value = storage
        mock_resolve_storage_status.return_value = (StorageStatus.UNASSIGNED, None)

        await update_storage_overall_status(db_session, storage.id)

    mock_get_storage.assert_awaited_once()
    mock_resolve_storage_status.assert_called_once_with(storage.status, storage.project_storages)
    mock_delete_storage_in_db.assert_not_called()
    mock_update_storage_status_in_db.assert_awaited_once_with(
        db_session, storage, StorageStatus.UNASSIGNED, None, "system"
    )


@pytest.mark.asyncio
async def test_update_storage_overall_status__status_unchanged_does_nothing(db_session: AsyncSession) -> None:
    env = await factory.create_basic_test_environment(db_session)

    storage = SimpleNamespace(
        id="stg-1",
        name="my-storage",
        status=StorageStatus.SYNCED,
        project_storages=[SimpleNamespace(id=uuid4()), SimpleNamespace(id=uuid4())],
    )

    with (
        patch("app.storages.service.get_storage_by_id") as mock_get_storage,
        patch("app.storages.service.resolve_storage_status") as mock_resolve_storage_status,
        patch("app.storages.service.delete_storage_in_db") as mock_delete_storage_in_db,
        patch("app.storages.service.update_storage_status_in_db") as mock_update_storage_status_in_db,
    ):
        mock_get_storage.return_value = storage
        mock_resolve_storage_status.return_value = (StorageStatus.SYNCED, None)

        await update_storage_overall_status(db_session, storage.id)

        mock_delete_storage_in_db.assert_not_called()
        mock_update_storage_status_in_db.assert_not_called()


@pytest.mark.asyncio
async def test_update_storage_overall_status__status_changed_updates(db_session: AsyncSession) -> None:
    env = await factory.create_basic_test_environment(db_session)

    storage = SimpleNamespace(
        id=uuid4(),
        name="my-storage",
        status=StorageStatus.PENDING,
        project_storages=[SimpleNamespace(id=uuid4()), SimpleNamespace(id=uuid4())],
    )
    with (
        patch("app.storages.service.get_storage_by_id") as mock_get_storage,
        patch("app.storages.service.resolve_storage_status") as mock_resolve_storage_status,
        patch("app.storages.service.delete_storage_in_db") as mock_delete_storage_in_db,
        patch("app.storages.service.update_storage_status_in_db") as mock_update_storage_status_in_db,
    ):
        mock_get_storage.return_value = storage
        mock_resolve_storage_status.return_value = (StorageStatus.SYNCED, None)

        await update_storage_overall_status(db_session, storage.id)

        mock_delete_storage_in_db.assert_not_called()
        mock_update_storage_status_in_db.assert_awaited_once_with(
            db_session, storage, StorageStatus.SYNCED, None, "system"
        )


@pytest.mark.asyncio
@patch("app.storages.service.update_storage_status_in_db")
async def test_recalculate_storage_status_does_nothing_when_status_unchanged(
    mock_update_storage_status: AsyncMock,
    db_session: AsyncSession,
) -> None:
    env = await factory.create_basic_test_environment(db_session)
    secret = await factory.create_secret(db_session)
    storage = await factory.create_storage_with_project_assignment(
        db_session, env.project, secret, storage_status=StorageStatus.SYNCED.value
    )
    await db_session.refresh(storage, attribute_names=["project_storages"])

    await recalculate_storage_status(db_session, storage, datetime.now(UTC))

    mock_update_storage_status.assert_not_called()


@pytest.mark.asyncio
@patch("app.storages.service.get_storage_by_id", return_value=None)
async def test_submit_delete_project_storage_storage_not_found(
    _mock_get_storage_by_id: AsyncMock,
    db_session: AsyncSession,
) -> None:
    env = await factory.create_basic_test_environment(db_session)
    secret = await factory.create_secret(db_session)
    storage = await factory.create_storage_with_project_assignment(
        db_session, env.project, secret, name="storage-missing-parent", storage_status=StorageStatus.SYNCED.value
    )
    project_storage = await get_project_storage(db_session, storage.id, env.project.id)

    with pytest.raises(NotFoundException, match="Storage not found"):
        await submit_delete_project_storage(db_session, project_storage, "user@example.com", AsyncMock())


@pytest.mark.asyncio
@patch("app.storages.service.get_project_storage", return_value=None)
async def test_update_project_storage_assignments_raises_when_removed_assignment_missing(
    _mock_get_project_storage: AsyncMock,
    db_session: AsyncSession,
) -> None:
    env = await factory.create_basic_test_environment(db_session)
    secret = await factory.create_secret(db_session)
    storage = await factory.create_storage_with_project_assignment(
        db_session, env.project, secret, storage_status=StorageStatus.SYNCED.value
    )
    await db_session.refresh(storage, ["project_storages"])

    with pytest.raises(ValueError, match="is not assigned to the storage"):
        await update_project_storage_assignments(
            session=db_session,
            user_email="user@example.com",
            storage=storage,
            project_ids=[],
            message_sender=AsyncMock(),
        )


@pytest.mark.asyncio
@patch("app.storages.service.publish_project_secret_creation_message")
@patch("app.storages.service.parse_manifest_yaml_to_model")
@patch("app.storages.service.create_organization_secret_assignment")
@patch("app.storages.service.get_organization_scoped_secret")
@patch("app.storages.service.get_organization_secret_assignment", return_value=None)
async def test_ensure_organization_scoped_secret_exists_creates_assignment_and_publishes(
    _mock_get_assignment: AsyncMock,
    mock_get_org_secret: AsyncMock,
    mock_create_assignment: AsyncMock,
    mock_parse_manifest: AsyncMock,
    mock_publish_message: AsyncMock,
    db_session: AsyncSession,
) -> None:
    env = await factory.create_basic_test_environment(db_session)
    secret = await factory.create_secret(db_session, secret_scope=SecretScope.ORGANIZATION.value)
    org_assignment = await factory.create_organization_secret_assignment(db_session, env.project, secret)
    mock_get_org_secret.return_value = secret
    mock_create_assignment.return_value = org_assignment
    mock_parse_manifest.return_value = {"kind": "ExternalSecret"}
    message_sender = AsyncMock()

    result = await ensure_organization_scoped_secret_exists(
        db_session, secret.id, env.project.id, "user@example.com", message_sender
    )

    mock_create_assignment.assert_awaited_once_with(db_session, secret.id, env.project.id, "user@example.com")
    mock_parse_manifest.assert_called_once_with(secret.manifest, secret.type)
    mock_publish_message.assert_awaited_once_with(
        org_assignment, mock_parse_manifest.return_value, message_sender, parent_secret=secret
    )
    assert result is org_assignment


@pytest.mark.asyncio
@patch("app.storages.service.get_organization_scoped_secret", return_value=None)
@patch("app.storages.service.get_organization_secret_assignment", return_value=None)
async def test_ensure_organization_scoped_secret_exists_raises_when_secret_missing(
    _mock_get_assignment: AsyncMock,
    _mock_get_secret: AsyncMock,
    db_session: AsyncSession,
) -> None:
    with pytest.raises(NotFoundException, match="Organization scoped secret with ID"):
        await ensure_organization_scoped_secret_exists(
            db_session,
            uuid4(),
            uuid4(),
            "user@example.com",
            AsyncMock(),
        )


@pytest.mark.asyncio
@patch("app.storages.service.get_project_storage", return_value=None)
@patch("app.storages.service.assign_storage_to_projects")
async def test_assign_and_get_project_storage_raises_when_assignment_lookup_fails(
    _mock_assign_storage: AsyncMock,
    _mock_get_project_storage: AsyncMock,
    db_session: AsyncSession,
) -> None:
    with pytest.raises(ConflictException, match="Failed to create project storage"):
        await _assign_and_get_project_storage(db_session, uuid4(), uuid4(), "user@example.com")


@pytest.mark.asyncio
@patch("app.storages.service._publish_storage_create")
@patch("app.storages.service._assign_and_get_project_storage")
@patch("app.storages.service.ensure_organization_scoped_secret_exists")
@patch("app.storages.service.verify_projects_ready")
async def test_assign_projects_to_storage_processes_each_project(
    _mock_verify_projects_ready: AsyncMock,
    mock_ensure_secret: AsyncMock,
    mock_assign_and_get_ps: AsyncMock,
    mock_publish_storage_create: AsyncMock,
    db_session: AsyncSession,
) -> None:
    env = await factory.create_basic_test_environment(db_session)
    project2 = await factory.create_project(
        db_session, env.cluster, name="project-two", project_status=ProjectStatus.READY
    )
    secret = await factory.create_secret(
        db_session, secret_scope=SecretScope.ORGANIZATION.value, use_case=SecretUseCase.S3.value
    )
    storage = await factory.create_storage(db_session, secret_id=secret.id, status=StorageStatus.SYNCED.value)

    fake_assignment = MagicMock()
    fake_ps = MagicMock()
    mock_ensure_secret.return_value = fake_assignment
    mock_assign_and_get_ps.return_value = fake_ps
    message_sender = AsyncMock()

    await assign_projects_to_storage(
        db_session,
        storage,
        [env.project.id, project2.id],
        "user@example.com",
        message_sender,
    )

    mock_ensure_secret.assert_has_awaits(
        [
            call(db_session, storage.secret_id, env.project.id, "user@example.com", message_sender),
            call(db_session, storage.secret_id, project2.id, "user@example.com", message_sender),
        ]
    )
    mock_assign_and_get_ps.assert_has_awaits(
        [
            call(db_session, storage.id, env.project.id, "user@example.com"),
            call(db_session, storage.id, project2.id, "user@example.com"),
        ]
    )
    mock_publish_storage_create.assert_has_awaits(
        [
            call(fake_ps, storage, fake_assignment, message_sender),
            call(fake_ps, storage, fake_assignment, message_sender),
        ]
    )
