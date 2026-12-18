# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Workspaces service tests."""

from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from api_common.exceptions import ConflictException, NotFoundException
from app.workloads.enums import WorkloadStatus, WorkloadType
from app.workloads.repository import get_workloads
from app.workspaces.enums import WorkspaceType, workspace_type_chart_name_mapping
from app.workspaces.schemas import DevelopmentWorkspaceRequest
from app.workspaces.service import (
    create_development_workspace,
    delete_development_workspace,
    get_chart_by_workspace_type,
)
from app.workspaces.utils import check_workspace_availability_per_namespace
from tests import factory


@pytest.mark.asyncio
async def test_get_chart_by_workspace_type_success(db_session: AsyncSession) -> None:
    """Test getting chart by workspace type."""
    chart_name = workspace_type_chart_name_mapping[WorkspaceType.VSCODE]
    workspace_chart = await factory.create_chart(db_session, name=chart_name, chart_type=WorkloadType.WORKSPACE)

    result = await get_chart_by_workspace_type(db_session, WorkspaceType.VSCODE)

    assert result is not None
    assert result.id == workspace_chart.id
    assert result.name == chart_name


@pytest.mark.asyncio
async def test_create_development_workspace_success(db_session: AsyncSession, mock_kube_client: AsyncMock) -> None:
    """Test successful workspace creation with mocked external dependencies."""
    chart_name = workspace_type_chart_name_mapping[WorkspaceType.VSCODE]
    chart = await factory.create_chart(
        db_session, name=chart_name, display_name="VS Code", chart_type=WorkloadType.WORKSPACE
    )

    request = DevelopmentWorkspaceRequest(
        workspace_type=WorkspaceType.VSCODE,
        image="test/image:latest",
        gpus=1,
        memory_per_gpu=8.0,
        cpu_per_gpu=2.0,
        image_pull_secrets=["secret"],
    )

    with (
        patch("app.workspaces.service.render_helm_template", autospec=True) as mock_render,
        patch("app.workspaces.service.apply_manifest", autospec=True) as mock_apply,
    ):
        mock_render.return_value = "manifest"
        mock_apply.return_value = None

        result = await create_development_workspace(
            session=db_session,
            kube_client=mock_kube_client,
            submitter="test@example.com",
            namespace="test-namespace",
            request=request,
            workspace_type=WorkspaceType.VSCODE,
        )

        assert result.id is not None
        assert result.type == WorkloadType.WORKSPACE
        assert result.chart_id == chart.id
        assert result.name is not None
        assert result.name.startswith("wb-")  # New naming convention
        assert result.display_name == "VS Code"

        mock_apply.assert_called_once()


@pytest.mark.asyncio
async def test_create_development_workspace_mlflow_conflict(
    db_session: AsyncSession, mock_kube_client: AsyncMock
) -> None:
    """Test MLFlow workspace creation blocked by existing running workspace."""
    chart_name = workspace_type_chart_name_mapping[WorkspaceType.MLFLOW]
    chart = await factory.create_chart(db_session, name=chart_name, chart_type=WorkloadType.WORKSPACE)

    # Create existing running MLFlow workspace
    await factory.create_workload(
        db_session,
        chart=chart,
        namespace="test-namespace",
        workload_type=WorkloadType.WORKSPACE,
        status=WorkloadStatus.RUNNING,
    )

    request = DevelopmentWorkspaceRequest(workspace_type=WorkspaceType.MLFLOW)

    with pytest.raises(ConflictException, match="workspace already running"):
        await create_development_workspace(
            session=db_session,
            kube_client=mock_kube_client,
            submitter="test@example.com",
            namespace="test-namespace",
            request=request,
            workspace_type=WorkspaceType.MLFLOW,
        )


@pytest.mark.asyncio
async def test_create_development_workspace_mlflow_success(
    db_session: AsyncSession, mock_kube_client: AsyncMock
) -> None:
    """Test successful MLFlow workspace creation without conflicts."""
    chart_name = workspace_type_chart_name_mapping[WorkspaceType.MLFLOW]
    chart = await factory.create_chart(db_session, name=chart_name, chart_type=WorkloadType.WORKSPACE)

    request = DevelopmentWorkspaceRequest(workspace_type=WorkspaceType.MLFLOW)

    with (
        patch("app.workspaces.service.render_helm_template", autospec=True) as mock_render,
        patch("app.workspaces.service.apply_manifest", autospec=True) as mock_apply,
    ):
        mock_render.return_value = "manifest"
        mock_apply.return_value = None

        result = await create_development_workspace(
            session=db_session,
            kube_client=mock_kube_client,
            submitter="test@example.com",
            namespace="test-namespace",
            request=request,
            workspace_type=WorkspaceType.MLFLOW,
        )

        assert result.id is not None
        assert result.type == WorkloadType.WORKSPACE


@pytest.mark.asyncio
async def test_check_workspace_availability_namespace_scoped_running_blocks(
    db_session: AsyncSession,
) -> None:
    """Test that running MLFlow workspace blocks new MLFlow creation."""
    chart_name = workspace_type_chart_name_mapping[WorkspaceType.MLFLOW]
    mlflow_chart = await factory.create_chart(db_session, name=chart_name, chart_type=WorkloadType.WORKSPACE)

    # Create running MLFlow workspace
    await factory.create_workload(
        db_session,
        chart=mlflow_chart,
        namespace="test-namespace",
        workload_type=WorkloadType.WORKSPACE,
        status=WorkloadStatus.RUNNING,
    )

    # MLFlow should not be available now
    result = await check_workspace_availability_per_namespace(
        db_session, "test-namespace", WorkspaceType.MLFLOW, "test@example.com"
    )
    assert result is False


@pytest.mark.asyncio
async def test_check_workspace_availability_namespace_scoped_deleted_allows(
    db_session: AsyncSession,
) -> None:
    """Test that deleted MLFlow workspace allows new MLFlow creation."""
    chart_name = workspace_type_chart_name_mapping[WorkspaceType.MLFLOW]
    mlflow_chart = await factory.create_chart(db_session, name=chart_name, chart_type=WorkloadType.WORKSPACE)

    # Create deleted MLFlow workspace
    await factory.create_workload(
        db_session,
        chart=mlflow_chart,
        namespace="test-namespace",
        workload_type=WorkloadType.WORKSPACE,
        status=WorkloadStatus.DELETED,
    )

    # MLFlow should be available since previous one is deleted
    result = await check_workspace_availability_per_namespace(
        db_session, "test-namespace", WorkspaceType.MLFLOW, "test@example.com"
    )
    assert result is True


@pytest.mark.asyncio
async def test_check_workspace_availability_namespace_scoped_failed_blocks(
    db_session: AsyncSession,
) -> None:
    """Test that failed MLFlow workspace blocks new MLFlow creation (must delete first)."""
    chart_name = workspace_type_chart_name_mapping[WorkspaceType.MLFLOW]
    mlflow_chart = await factory.create_chart(db_session, name=chart_name, chart_type=WorkloadType.WORKSPACE)

    # Create failed MLFlow workspace
    await factory.create_workload(
        db_session,
        chart=mlflow_chart,
        namespace="test-namespace",
        workload_type=WorkloadType.WORKSPACE,
        status=WorkloadStatus.FAILED,
    )

    # MLFlow should NOT be available - user must delete failed workspace first
    result = await check_workspace_availability_per_namespace(
        db_session, "test-namespace", WorkspaceType.MLFLOW, "test@example.com"
    )
    assert result is False


@pytest.mark.asyncio
async def test_create_development_workspace_vscode_user_conflict(
    db_session: AsyncSession, mock_kube_client: AsyncMock
) -> None:
    """Test VSCode workspace creation blocked by existing user workspace."""
    chart_name = workspace_type_chart_name_mapping[WorkspaceType.VSCODE]
    chart = await factory.create_chart(db_session, name=chart_name, chart_type=WorkloadType.WORKSPACE)

    # Create existing VSCode workspace for same user
    await factory.create_workload(
        db_session,
        chart=chart,
        namespace="test-namespace",
        workload_type=WorkloadType.WORKSPACE,
        status=WorkloadStatus.RUNNING,
        submitter="test@example.com",
    )

    request = DevelopmentWorkspaceRequest(workspace_type=WorkspaceType.VSCODE)

    with pytest.raises(ConflictException, match="already have a.*workspace running"):
        await create_development_workspace(
            session=db_session,
            kube_client=mock_kube_client,
            submitter="test@example.com",
            namespace="test-namespace",
            request=request,
            workspace_type=WorkspaceType.VSCODE,
        )


@pytest.mark.asyncio
async def test_create_development_workspace_vscode_success(
    db_session: AsyncSession, mock_kube_client: AsyncMock
) -> None:
    """Test successful VSCode workspace creation."""
    chart_name = workspace_type_chart_name_mapping[WorkspaceType.VSCODE]
    chart = await factory.create_chart(db_session, name=chart_name, chart_type=WorkloadType.WORKSPACE)

    request = DevelopmentWorkspaceRequest(
        workspace_type=WorkspaceType.VSCODE, gpus=2, memory_per_gpu=64.0, cpu_per_gpu=8.0
    )

    with (
        patch("app.workspaces.service.render_helm_template", autospec=True) as mock_render,
        patch("app.workspaces.service.apply_manifest", autospec=True) as mock_apply,
    ):
        mock_render.return_value = "manifest"
        mock_apply.return_value = None

        result = await create_development_workspace(
            session=db_session,
            kube_client=mock_kube_client,
            submitter="test@example.com",
            namespace="test-namespace",
            request=request,
            workspace_type=WorkspaceType.VSCODE,
        )

        assert result.id is not None
        assert result.type == WorkloadType.WORKSPACE
        assert result.chart_id == chart.id
        assert result.status == WorkloadStatus.PENDING


@pytest.mark.asyncio
async def test_create_development_workspace_jupyterlab_success(
    db_session: AsyncSession, mock_kube_client: AsyncMock
) -> None:
    """Test JupyterLab workspace creation uses the chart's display name when set."""
    chart_name = workspace_type_chart_name_mapping[WorkspaceType.JUPYTERLAB]
    chart = await factory.create_chart(
        db_session, name=chart_name, display_name="JupyterLab", chart_type=WorkloadType.WORKSPACE
    )

    request = DevelopmentWorkspaceRequest(workspace_type=WorkspaceType.JUPYTERLAB, gpus=1, memory_per_gpu=32.0)

    with (
        patch("app.workspaces.service.render_helm_template", autospec=True) as mock_render,
        patch("app.workspaces.service.apply_manifest", autospec=True) as mock_apply,
    ):
        mock_render.return_value = "manifest"
        mock_apply.return_value = None

        result = await create_development_workspace(
            session=db_session,
            kube_client=mock_kube_client,
            submitter="test@example.com",
            namespace="test-namespace",
            request=request,
            workspace_type=WorkspaceType.JUPYTERLAB,
        )

        assert result.id is not None
        assert result.type == WorkloadType.WORKSPACE
        assert result.display_name == "JupyterLab"


@pytest.mark.asyncio
async def test_create_development_workspace_falls_back_to_generic_name_when_chart_has_no_display_name(
    db_session: AsyncSession, mock_kube_client: AsyncMock
) -> None:
    """Generic name is used when neither an explicit display name nor a chart display name is set."""
    chart_name = workspace_type_chart_name_mapping[WorkspaceType.JUPYTERLAB]
    chart = await factory.create_chart(db_session, name=chart_name, chart_type=WorkloadType.WORKSPACE)
    # chart.display_name is nullable; clear it to exercise the generic fallback.
    chart.display_name = None
    await db_session.flush()

    request = DevelopmentWorkspaceRequest(workspace_type=WorkspaceType.JUPYTERLAB)

    with (
        patch("app.workspaces.service.render_helm_template", autospec=True) as mock_render,
        patch("app.workspaces.service.apply_manifest", autospec=True) as mock_apply,
    ):
        mock_render.return_value = "manifest"
        mock_apply.return_value = None

        result = await create_development_workspace(
            session=db_session,
            kube_client=mock_kube_client,
            submitter="test@example.com",
            namespace="test-namespace",
            request=request,
            workspace_type=WorkspaceType.JUPYTERLAB,
        )

        assert result.display_name == "Jupyterlab Workspace"


@pytest.mark.asyncio
async def test_create_development_workspace_jupyterlab_user_conflict(
    db_session: AsyncSession, mock_kube_client: AsyncMock
) -> None:
    """Test JupyterLab workspace creation blocked by existing user workspace."""
    chart_name = workspace_type_chart_name_mapping[WorkspaceType.JUPYTERLAB]
    chart = await factory.create_chart(db_session, name=chart_name, chart_type=WorkloadType.WORKSPACE)

    # Create existing JupyterLab workspace for same user
    await factory.create_workload(
        db_session,
        chart=chart,
        namespace="test-namespace",
        workload_type=WorkloadType.WORKSPACE,
        status=WorkloadStatus.PENDING,
        submitter="test@example.com",
    )

    request = DevelopmentWorkspaceRequest(workspace_type=WorkspaceType.JUPYTERLAB)

    with pytest.raises(ConflictException, match="already have a.*workspace running"):
        await create_development_workspace(
            session=db_session,
            kube_client=mock_kube_client,
            submitter="test@example.com",
            namespace="test-namespace",
            request=request,
            workspace_type=WorkspaceType.JUPYTERLAB,
        )


@pytest.mark.asyncio
async def test_create_development_workspace_comfyui_success(
    db_session: AsyncSession, mock_kube_client: AsyncMock
) -> None:
    """Test successful ComfyUI workspace creation."""
    chart_name = workspace_type_chart_name_mapping[WorkspaceType.COMFYUI]
    chart = await factory.create_chart(
        db_session, name=chart_name, display_name="ComfyUI", chart_type=WorkloadType.WORKSPACE
    )

    request = DevelopmentWorkspaceRequest(
        workspace_type=WorkspaceType.COMFYUI, gpus=4, memory_per_gpu=128.0, cpu_per_gpu=16.0
    )

    with (
        patch("app.workspaces.service.render_helm_template", autospec=True) as mock_render,
        patch("app.workspaces.service.apply_manifest", autospec=True) as mock_apply,
    ):
        mock_render.return_value = "manifest"
        mock_apply.return_value = None

        result = await create_development_workspace(
            session=db_session,
            kube_client=mock_kube_client,
            submitter="test@example.com",
            namespace="test-namespace",
            request=request,
            workspace_type=WorkspaceType.COMFYUI,
        )

        assert result.id is not None
        assert result.type == WorkloadType.WORKSPACE
        assert result.display_name == "ComfyUI"


@pytest.mark.asyncio
async def test_create_development_workspace_deployment_failure(
    db_session: AsyncSession, mock_kube_client: AsyncMock
) -> None:
    """Test workspace creation handles deployment failure correctly."""
    chart_name = workspace_type_chart_name_mapping[WorkspaceType.VSCODE]
    chart = await factory.create_chart(db_session, name=chart_name, chart_type=WorkloadType.WORKSPACE)

    request = DevelopmentWorkspaceRequest(workspace_type=WorkspaceType.VSCODE)

    with (
        patch("app.workspaces.service.render_helm_template", autospec=True) as mock_render,
        patch("app.workspaces.service.apply_manifest", autospec=True) as mock_apply,
    ):
        mock_render.return_value = "manifest"
        mock_apply.side_effect = Exception("Kubernetes API error")

        with pytest.raises(Exception, match="Kubernetes API error"):
            await create_development_workspace(
                session=db_session,
                kube_client=mock_kube_client,
                submitter="test@example.com",
                namespace="test-namespace",
                request=request,
                workspace_type=WorkspaceType.VSCODE,
            )

        # Verify workload was created but marked as FAILED

        workloads = await get_workloads(session=db_session, namespace="test-namespace")
        assert len(workloads) == 1
        assert workloads[0].status == WorkloadStatus.FAILED


@pytest.mark.asyncio
async def test_create_development_workspace_custom_display_name(
    db_session: AsyncSession, mock_kube_client: AsyncMock
) -> None:
    """Test workspace creation with custom display name."""
    chart_name = workspace_type_chart_name_mapping[WorkspaceType.VSCODE]
    chart = await factory.create_chart(db_session, name=chart_name, chart_type=WorkloadType.WORKSPACE)

    request = DevelopmentWorkspaceRequest(workspace_type=WorkspaceType.VSCODE)

    with (
        patch("app.workspaces.service.render_helm_template", autospec=True) as mock_render,
        patch("app.workspaces.service.apply_manifest", autospec=True) as mock_apply,
    ):
        mock_render.return_value = "manifest"
        mock_apply.return_value = None

        result = await create_development_workspace(
            session=db_session,
            kube_client=mock_kube_client,
            submitter="test@example.com",
            namespace="test-namespace",
            request=request,
            workspace_type=WorkspaceType.VSCODE,
            display_name="My Custom Dev Environment",
        )

        assert result.display_name == "My Custom Dev Environment"


@pytest.mark.asyncio
async def test_get_chart_by_workspace_type_jupyterlab(db_session: AsyncSession) -> None:
    """Test getting chart by workspace type for JupyterLab."""
    chart_name = workspace_type_chart_name_mapping[WorkspaceType.JUPYTERLAB]
    workspace_chart = await factory.create_chart(db_session, name=chart_name, chart_type=WorkloadType.WORKSPACE)

    result = await get_chart_by_workspace_type(db_session, WorkspaceType.JUPYTERLAB)

    assert result is not None
    assert result.id == workspace_chart.id
    assert result.name == chart_name


@pytest.mark.asyncio
async def test_get_chart_by_workspace_type_comfyui(db_session: AsyncSession) -> None:
    """Test getting chart by workspace type for ComfyUI."""
    chart_name = workspace_type_chart_name_mapping[WorkspaceType.COMFYUI]
    workspace_chart = await factory.create_chart(db_session, name=chart_name, chart_type=WorkloadType.WORKSPACE)

    result = await get_chart_by_workspace_type(db_session, WorkspaceType.COMFYUI)

    assert result is not None
    assert result.id == workspace_chart.id
    assert result.name == chart_name


@pytest.mark.asyncio
async def test_get_chart_by_workspace_type_mlflow(db_session: AsyncSession) -> None:
    """Test getting chart by workspace type for MLFlow."""
    chart_name = workspace_type_chart_name_mapping[WorkspaceType.MLFLOW]
    workspace_chart = await factory.create_chart(db_session, name=chart_name, chart_type=WorkloadType.WORKSPACE)

    result = await get_chart_by_workspace_type(db_session, WorkspaceType.MLFLOW)

    assert result is not None
    assert result.id == workspace_chart.id
    assert result.name == chart_name


@pytest.mark.asyncio
async def test_create_development_workspace_with_image_pull_secrets(
    db_session: AsyncSession, mock_kube_client: AsyncMock
) -> None:
    """Test workspace creation with image pull secrets converts to camelCase for Helm."""
    chart_name = workspace_type_chart_name_mapping[WorkspaceType.VSCODE]
    chart = await factory.create_chart(db_session, name=chart_name, chart_type=WorkloadType.WORKSPACE)

    request = DevelopmentWorkspaceRequest(
        workspace_type=WorkspaceType.VSCODE,
        image="private-registry/my-image:latest",
        image_pull_secrets=["docker-registry-secret", "ecr-secret"],
    )

    with (
        patch("app.workspaces.service.render_helm_template", autospec=True) as mock_render,
        patch("app.workspaces.service.apply_manifest", autospec=True) as mock_apply,
    ):
        mock_render.return_value = "manifest"
        mock_apply.return_value = None

        result = await create_development_workspace(
            session=db_session,
            kube_client=mock_kube_client,
            submitter="test@example.com",
            namespace="test-namespace",
            request=request,
            workspace_type=WorkspaceType.VSCODE,
        )

        assert result.id is not None

        # Verify render_helm_template was called with imagePullSecrets in camelCase
        mock_render.assert_called_once()
        call_args = mock_render.call_args
        overlays_values = call_args.kwargs["overlays_values"]
        assert len(overlays_values) > 0

        # imagePullSecrets should be in camelCase for Helm template compatibility
        assert "imagePullSecrets" in overlays_values[0]
        assert overlays_values[0]["imagePullSecrets"] == ["docker-registry-secret", "ecr-secret"]

        # Ensure snake_case version is not present
        assert "image_pull_secrets" not in overlays_values[0]


@pytest.mark.asyncio
async def test_create_development_workspace_without_image_pull_secrets(
    db_session: AsyncSession, mock_kube_client: AsyncMock
) -> None:
    """Test workspace creation without image pull secrets doesn't include the field."""
    chart_name = workspace_type_chart_name_mapping[WorkspaceType.VSCODE]
    chart = await factory.create_chart(db_session, name=chart_name, chart_type=WorkloadType.WORKSPACE)

    request = DevelopmentWorkspaceRequest(workspace_type=WorkspaceType.VSCODE, image="public-image:latest")

    with (
        patch("app.workspaces.service.render_helm_template", autospec=True) as mock_render,
        patch("app.workspaces.service.apply_manifest", autospec=True) as mock_apply,
    ):
        mock_render.return_value = "manifest"
        mock_apply.return_value = None

        result = await create_development_workspace(
            session=db_session,
            kube_client=mock_kube_client,
            submitter="test@example.com",
            namespace="test-namespace",
            request=request,
            workspace_type=WorkspaceType.VSCODE,
        )

        assert result.id is not None

        # Verify that imagePullSecrets is not in the helm values when not provided
        mock_render.assert_called_once()
        call_args = mock_render.call_args
        overlays_values = call_args.kwargs["overlays_values"]
        assert len(overlays_values) > 0

        # Neither camelCase nor snake_case should be present
        assert "imagePullSecrets" not in overlays_values[0]
        assert "image_pull_secrets" not in overlays_values[0]


@pytest.mark.asyncio
async def test_delete_development_workspace_success(db_session: AsyncSession) -> None:
    """Workspace deletion delegates to delete_workload_components with namespace and id."""
    chart_name = workspace_type_chart_name_mapping[WorkspaceType.VSCODE]
    chart = await factory.create_chart(db_session, name=chart_name, chart_type=WorkloadType.WORKSPACE)
    workload = await factory.create_workload(
        db_session,
        chart=chart,
        namespace="test-namespace",
        workload_type=WorkloadType.WORKSPACE,
        status=WorkloadStatus.RUNNING,
        include_isolation_data=False,
    )

    with patch("app.workspaces.service.delete_workload_components", autospec=True) as mock_delete:
        mock_delete.return_value = None

        await delete_development_workspace(
            session=db_session,
            namespace="test-namespace",
            workload_id=workload.id,
        )

        mock_delete.assert_called_once_with("test-namespace", workload.id, db_session, workload=workload)


@pytest.mark.asyncio
async def test_delete_development_workspace_rejects_non_workspace(db_session: AsyncSession) -> None:
    """Non-workspace workloads cannot be deleted via the workspace endpoint."""
    chart = await factory.create_chart(db_session, name="some-inference-chart", chart_type=WorkloadType.INFERENCE)
    workload = await factory.create_workload(
        db_session,
        chart=chart,
        namespace="test-namespace",
        workload_type=WorkloadType.INFERENCE,
        status=WorkloadStatus.RUNNING,
        include_isolation_data=False,
    )

    with patch("app.workspaces.service.delete_workload_components", autospec=True) as mock_delete:
        with pytest.raises(NotFoundException, match="not found"):
            await delete_development_workspace(
                session=db_session,
                namespace="test-namespace",
                workload_id=workload.id,
            )

        mock_delete.assert_not_called()


@pytest.mark.asyncio
async def test_delete_development_workspace_missing_workload(db_session: AsyncSession) -> None:
    """Deleting an unknown workload id raises NotFoundException."""
    missing_id = uuid4()

    with patch("app.workspaces.service.delete_workload_components", autospec=True) as mock_delete:
        with pytest.raises(NotFoundException, match="not found"):
            await delete_development_workspace(
                session=db_session,
                namespace="test-namespace",
                workload_id=missing_id,
            )

        mock_delete.assert_not_called()


_ROUTED_MANIFEST = (
    "apiVersion: v1\nkind: Service\nmetadata:\n  name: svc\n"
    "---\napiVersion: gateway.networking.k8s.io/v1\nkind: HTTPRoute\nmetadata:\n  name: route\n"
)


@pytest.mark.asyncio
@pytest.mark.parametrize("routing_enabled", [True, False])
async def test_create_development_workspace_publishes_a_route_only_when_routing_is_on(
    db_session: AsyncSession, mock_kube_client: AsyncMock, routing_enabled: bool
) -> None:
    chart_name = workspace_type_chart_name_mapping[WorkspaceType.VSCODE]
    await factory.create_chart(db_session, name=chart_name, chart_type=WorkloadType.WORKSPACE)
    request = DevelopmentWorkspaceRequest(
        workspace_type=WorkspaceType.VSCODE, gpus=1, memory_per_gpu=64.0, cpu_per_gpu=8.0
    )

    with (
        patch("app.workspaces.service.AIM_ROUTING_ENABLED", routing_enabled),
        patch("app.workspaces.utils.get_workspaces_hostname", return_value="workspaces.test.example"),
        patch("app.workspaces.service.render_helm_template", autospec=True, return_value=_ROUTED_MANIFEST),
        patch("app.workspaces.service.apply_manifest", autospec=True) as mock_apply,
    ):
        result = await create_development_workspace(
            session=db_session,
            kube_client=mock_kube_client,
            submitter="test@example.com",
            namespace="test-namespace",
            request=request,
            workspace_type=WorkspaceType.VSCODE,
        )

    # What is applied and what is stored must agree: the external address is read from the stored copy.
    assert mock_apply.await_args is not None
    applied = mock_apply.await_args.args[1]
    assert applied == result.manifest
    assert ("kind: HTTPRoute" in applied) is routing_enabled
    assert ("workspaces.test.example" in applied) is routing_enabled
