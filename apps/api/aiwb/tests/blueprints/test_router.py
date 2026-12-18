# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from fastapi import status
from fastapi.testclient import TestClient

from api_common.exceptions import ForbiddenException, NotFoundException
from app import app  # type: ignore[attr-defined]
from app.blueprints import service
from app.blueprints.deployer import HelmOciDeployer, get_blueprint_deployer
from app.blueprints.schemas import (
    BlueprintChart,
    BlueprintDeploymentResponse,
    BlueprintDeploymentStatus,
    BlueprintPlatform,
    BlueprintResponse,
)
from app.projects.security import ensure_access_to_project
from tests.dependency_overrides import SESSION_OVERRIDES, runtime_dependency_overrides

DEPLOYMENT_ID = UUID("84200000-0000-4000-8000-000000000001")
DEPLOYMENT = BlueprintDeploymentResponse(
    id=DEPLOYMENT_ID,
    blueprint_id="agentic-rag",
    project="workbench",
    platform=BlueprintPlatform.INSTINCT,
    status=BlueprintDeploymentStatus.READY,
    access_url="https://agentic-rag.example.com/",
)
BLUEPRINT = BlueprintResponse(
    id="agentic-rag",
    name="Agentic RAG",
    description="Test blueprint",
    chart=BlueprintChart(repository="oci://example.com/charts/agentic-rag", version="0.6.4"),
    docs_url="https://example.com/docs",
    platforms=[BlueprintPlatform.INSTINCT, BlueprintPlatform.RADEON],
)
INSTINCT_ONLY_BLUEPRINT = BLUEPRINT.model_copy(
    update={"id": "instinct-only", "platforms": [BlueprintPlatform.INSTINCT]}
)
DEPLOYMENTS_PATH = "/v1/projects/workbench/blueprints/{blueprint_id}/deployments"


@pytest.fixture(autouse=True)
def fixed_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    """Serve a fixed catalog so these tests do not change when the generated catalog does."""
    monkeypatch.setattr(service, "BLUEPRINTS", [BLUEPRINT, INSTINCT_ONLY_BLUEPRINT])


@pytest.fixture
def deployer() -> AsyncMock:
    fake_deployer = AsyncMock(spec=HelmOciDeployer)
    fake_deployer.deploy.return_value = DEPLOYMENT
    fake_deployer.list.return_value = [DEPLOYMENT]
    fake_deployer.get.return_value = DEPLOYMENT
    return fake_deployer


def _client_overrides(fake_deployer: AsyncMock) -> dict:
    return {**SESSION_OVERRIDES, get_blueprint_deployer: lambda: fake_deployer}


def test_list_blueprints_returns_catalog() -> None:
    with runtime_dependency_overrides(SESSION_OVERRIDES), TestClient(app) as client:
        response = client.get("/v1/projects/workbench/blueprints")

    assert response.status_code == status.HTTP_200_OK
    blueprints = {blueprint["id"]: blueprint for blueprint in response.json()["data"]}
    agentic_rag = blueprints["agentic-rag"]
    assert set(agentic_rag) == {"id", "name", "description", "chart", "docsUrl", "platforms"}
    assert set(agentic_rag["chart"]) == {"repository", "version"}
    assert agentic_rag["platforms"] == ["instinct", "radeon"]


def test_list_blueprint_deployments(deployer: AsyncMock) -> None:
    with runtime_dependency_overrides(_client_overrides(deployer)), TestClient(app) as client:
        response = client.get(DEPLOYMENTS_PATH.format(blueprint_id="agentic-rag"))

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["data"][0]["id"] == str(DEPLOYMENT_ID)
    deployer.list.assert_awaited_once_with(blueprint=BLUEPRINT, project="test-namespace")


def test_list_blueprint_deployments_of_unknown_blueprint_is_not_found(deployer: AsyncMock) -> None:
    with runtime_dependency_overrides(_client_overrides(deployer)), TestClient(app) as client:
        response = client.get(DEPLOYMENTS_PATH.format(blueprint_id="unknown-blueprint"))

    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert response.json()["detail"] == "Blueprint not found"
    deployer.list.assert_not_awaited()


def test_deploy_blueprint_is_accepted_for_the_callers_project(deployer: AsyncMock) -> None:
    with runtime_dependency_overrides(_client_overrides(deployer)), TestClient(app) as client:
        response = client.post(DEPLOYMENTS_PATH.format(blueprint_id="agentic-rag"), json={"platform": "radeon"})

    assert response.status_code == status.HTTP_202_ACCEPTED
    assert response.json()["id"] == str(DEPLOYMENT_ID)
    deployer.deploy.assert_awaited_once_with(
        blueprint=BLUEPRINT,
        project="test-namespace",
        platform=BlueprintPlatform.RADEON,
        submitter="test@example.com",
    )


def test_deploy_blueprint_rejects_a_platform_the_blueprint_does_not_support(deployer: AsyncMock) -> None:
    with runtime_dependency_overrides(_client_overrides(deployer)), TestClient(app) as client:
        response = client.post(DEPLOYMENTS_PATH.format(blueprint_id="instinct-only"), json={"platform": "radeon"})

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    deployer.deploy.assert_not_awaited()


def test_deploy_unknown_blueprint_is_not_found(deployer: AsyncMock) -> None:
    with runtime_dependency_overrides(_client_overrides(deployer)), TestClient(app) as client:
        response = client.post(DEPLOYMENTS_PATH.format(blueprint_id="unknown-blueprint"), json={"platform": "instinct"})

    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert response.json()["detail"] == "Blueprint not found"
    deployer.deploy.assert_not_awaited()


def test_get_blueprint_deployment(deployer: AsyncMock) -> None:
    path = f"{DEPLOYMENTS_PATH.format(blueprint_id='agentic-rag')}/{DEPLOYMENT_ID}"

    with runtime_dependency_overrides(_client_overrides(deployer)), TestClient(app) as client:
        response = client.get(path)

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["status"] == "ready"
    assert response.json()["accessUrl"] == "https://agentic-rag.example.com/"
    deployer.get.assert_awaited_once_with(blueprint=BLUEPRINT, project="test-namespace", deployment_id=DEPLOYMENT_ID)


def test_get_missing_blueprint_deployment_is_not_found(deployer: AsyncMock) -> None:
    deployer.get.return_value = None
    path = f"{DEPLOYMENTS_PATH.format(blueprint_id='agentic-rag')}/{DEPLOYMENT_ID}"

    with runtime_dependency_overrides(_client_overrides(deployer)), TestClient(app) as client:
        response = client.get(path)

    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert response.json()["detail"] == "Blueprint deployment not found"
    deployer.get.assert_awaited_once_with(blueprint=BLUEPRINT, project="test-namespace", deployment_id=DEPLOYMENT_ID)


def test_delete_blueprint_deployment(deployer: AsyncMock) -> None:
    path = f"{DEPLOYMENTS_PATH.format(blueprint_id='agentic-rag')}/{DEPLOYMENT_ID}"

    with runtime_dependency_overrides(_client_overrides(deployer)), TestClient(app) as client:
        response = client.delete(path)

    assert response.status_code == status.HTTP_204_NO_CONTENT
    deployer.delete.assert_awaited_once_with(
        blueprint_id="agentic-rag", project="test-namespace", deployment_id=DEPLOYMENT_ID
    )


def test_delete_blueprint_deployment_not_found(deployer: AsyncMock) -> None:
    deployer.delete.side_effect = NotFoundException(message="Blueprint deployment not found", detail="missing")
    path = f"{DEPLOYMENTS_PATH.format(blueprint_id='agentic-rag')}/{DEPLOYMENT_ID}"

    with runtime_dependency_overrides(_client_overrides(deployer)), TestClient(app) as client:
        response = client.delete(path)

    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert response.json()["detail"] == "Blueprint deployment not found"
    deployer.delete.assert_awaited_once_with(
        blueprint_id="agentic-rag", project="test-namespace", deployment_id=DEPLOYMENT_ID
    )


def _refuse_project_access() -> str:
    raise ForbiddenException(message="No access to the project")


ENDPOINTS = [
    ("get", "/v1/projects/workbench/blueprints", None),
    ("get", DEPLOYMENTS_PATH.format(blueprint_id="agentic-rag"), None),
    ("post", DEPLOYMENTS_PATH.format(blueprint_id="agentic-rag"), {"platform": "instinct"}),
    ("get", DEPLOYMENTS_PATH.format(blueprint_id="agentic-rag") + f"/{DEPLOYMENT_ID}", None),
    ("delete", DEPLOYMENTS_PATH.format(blueprint_id="agentic-rag") + f"/{DEPLOYMENT_ID}", None),
]


@pytest.mark.parametrize(("method", "path", "body"), ENDPOINTS)
def test_every_blueprint_endpoint_rejects_an_unauthenticated_request(
    deployer: AsyncMock, method: str, path: str, body: dict | None
) -> None:
    with runtime_dependency_overrides({get_blueprint_deployer: lambda: deployer}), TestClient(app) as client:
        response = client.request(method, path, json=body)

    assert response.status_code == status.HTTP_401_UNAUTHORIZED
    for call in (deployer.list, deployer.deploy, deployer.get, deployer.delete):
        call.assert_not_awaited()


@pytest.mark.parametrize(("method", "path", "body"), ENDPOINTS)
def test_every_blueprint_endpoint_requires_access_to_the_project(
    deployer: AsyncMock, method: str, path: str, body: dict | None
) -> None:
    overrides = {**_client_overrides(deployer), ensure_access_to_project: _refuse_project_access}

    with runtime_dependency_overrides(overrides), TestClient(app) as client:
        response = client.request(method, path, json=body)

    assert response.status_code == status.HTTP_403_FORBIDDEN
    for call in (deployer.list, deployer.deploy, deployer.get, deployer.delete):
        call.assert_not_awaited()


def test_delete_blueprint_deployment_of_a_blueprint_missing_from_the_catalog(deployer: AsyncMock) -> None:
    path = f"{DEPLOYMENTS_PATH.format(blueprint_id='retired-blueprint')}/{DEPLOYMENT_ID}"

    with runtime_dependency_overrides(_client_overrides(deployer)), TestClient(app) as client:
        response = client.delete(path)

    assert response.status_code == status.HTTP_204_NO_CONTENT
    deployer.delete.assert_awaited_once_with(
        blueprint_id="retired-blueprint", project="test-namespace", deployment_id=DEPLOYMENT_ID
    )
