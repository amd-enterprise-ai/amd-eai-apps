# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, status

from api_common.auth.security import get_user_email
from api_common.exceptions import NotFoundException
from api_common.schemas import ListResponse

from ..common_responses import EXTERNAL_SERVICE_RESPONSES, PROJECT_ACCESS_RESPONSES
from ..projects.security import ensure_access_to_project
from .deployer import HelmOciDeployer, get_blueprint_deployer
from .schemas import (
    BlueprintDeploymentResponse,
    BlueprintDeployRequest,
    BlueprintResponse,
)
from .service import ensure_platform_supported, list_blueprints, require_blueprint

router = APIRouter(tags=["Blueprints"])


@router.get(
    "/projects/{project}/blueprints",
    summary="List blueprints",
    response_model=ListResponse[BlueprintResponse],
    responses=PROJECT_ACCESS_RESPONSES,
)
async def list_blueprints_endpoint(
    project: str = Depends(ensure_access_to_project),
) -> ListResponse[BlueprintResponse]:
    """List blueprints available for deployment in a project."""

    return ListResponse(data=list_blueprints())


@router.get(
    "/projects/{project}/blueprints/{blueprint_id}/deployments",
    summary="List blueprint deployments",
    response_model=ListResponse[BlueprintDeploymentResponse],
    responses={
        **PROJECT_ACCESS_RESPONSES,
        **EXTERNAL_SERVICE_RESPONSES,
        404: {"description": "Blueprint not found."},
    },
)
async def list_blueprint_deployments_endpoint(
    blueprint_id: str,
    deployer: Annotated[HelmOciDeployer, Depends(get_blueprint_deployer)],
    project: str = Depends(ensure_access_to_project),
) -> ListResponse[BlueprintDeploymentResponse]:
    """List blueprint deployments for a project."""

    blueprint = require_blueprint(blueprint_id)
    deployments = await deployer.list(blueprint=blueprint, project=project)
    return ListResponse(data=deployments)


@router.post(
    "/projects/{project}/blueprints/{blueprint_id}/deployments",
    summary="Deploy a blueprint",
    response_model=BlueprintDeploymentResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        **PROJECT_ACCESS_RESPONSES,
        **EXTERNAL_SERVICE_RESPONSES,
        400: {"description": "Platform not supported by the blueprint."},
        404: {"description": "Blueprint not found."},
    },
)
async def deploy_blueprint_endpoint(
    request: BlueprintDeployRequest,
    blueprint_id: str,
    deployer: Annotated[HelmOciDeployer, Depends(get_blueprint_deployer)],
    project: str = Depends(ensure_access_to_project),
    submitter: str = Depends(get_user_email),
) -> BlueprintDeploymentResponse:
    """Deploy a blueprint into a project.

    A project can hold several deployments of the same blueprint. Each gets its own host.
    """

    blueprint = require_blueprint(blueprint_id)
    ensure_platform_supported(blueprint, request.platform)
    return await deployer.deploy(
        blueprint=blueprint,
        project=project,
        platform=request.platform,
        submitter=submitter,
    )


@router.get(
    "/projects/{project}/blueprints/{blueprint_id}/deployments/{deployment_id}",
    summary="Get a blueprint deployment",
    response_model=BlueprintDeploymentResponse,
    responses={
        **PROJECT_ACCESS_RESPONSES,
        **EXTERNAL_SERVICE_RESPONSES,
        404: {"description": "Blueprint deployment not found."},
    },
)
async def get_blueprint_deployment_endpoint(
    blueprint_id: str,
    deployment_id: UUID,
    deployer: Annotated[HelmOciDeployer, Depends(get_blueprint_deployer)],
    project: str = Depends(ensure_access_to_project),
) -> BlueprintDeploymentResponse:
    """Return an accepted blueprint deployment."""

    blueprint = require_blueprint(blueprint_id)
    deployment = await deployer.get(
        blueprint=blueprint,
        project=project,
        deployment_id=deployment_id,
    )
    if deployment is None:
        raise NotFoundException(
            message="Blueprint deployment not found",
            detail=f"No deployment '{deployment_id}' exists for blueprint '{blueprint.id}' in project '{project}'.",
        )
    return deployment


@router.delete(
    "/projects/{project}/blueprints/{blueprint_id}/deployments/{deployment_id}",
    summary="Delete a blueprint deployment",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        **PROJECT_ACCESS_RESPONSES,
        **EXTERNAL_SERVICE_RESPONSES,
        404: {"description": "Blueprint deployment not found."},
    },
)
async def delete_blueprint_deployment_endpoint(
    blueprint_id: str,
    deployment_id: UUID,
    deployer: Annotated[HelmOciDeployer, Depends(get_blueprint_deployer)],
    project: str = Depends(ensure_access_to_project),
) -> None:
    """Delete a blueprint deployment and its owned resources."""

    await deployer.delete(
        blueprint_id=blueprint_id,
        project=project,
        deployment_id=deployment_id,
    )
