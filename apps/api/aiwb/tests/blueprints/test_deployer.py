# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

import asyncio
import re
from typing import Any
from uuid import UUID

import pytest
from kubernetes.client import V1DeleteOptions
from kubernetes.client.exceptions import ApiException
from kubernetes.dynamic.exceptions import ResourceNotFoundError

from api_common.exceptions import (
    ExternalServiceError,
    InconsistentStateException,
    NotFoundException,
)
from app.blueprints import deployer, gateway
from app.blueprints.deployer import HelmOciDeployer
from app.blueprints.schemas import (
    BlueprintChart,
    BlueprintDeploymentStatus,
    BlueprintPlatform,
    BlueprintResponse,
)

DEPLOYMENT_ID = UUID("84200000-0000-4000-8000-000000000001")
ANCHOR_NAME = f"blueprint-anchor-{DEPLOYMENT_ID}"
BLUEPRINT = BlueprintResponse(
    id="agentic-rag",
    name="Agentic RAG",
    description="Test blueprint",
    chart=BlueprintChart(
        repository="oci://example.com/charts/agentic-rag",
        version="0.6.4",
    ),
    docs_url="https://example.com/docs",
    platforms=[BlueprintPlatform.INSTINCT, BlueprintPlatform.RADEON],
)


class FakeResource:
    def __init__(self, *, namespaced: bool) -> None:
        self.namespaced = namespaced
        self.created: list[dict] = []
        self.deleted: list[dict] = []
        self.stored: dict[str, dict] = {}

    def create(self, *, body: dict, namespace: str) -> dict:
        name = body["metadata"]["name"]
        if name in self.stored:
            raise ApiException(status=409)
        stored = {**body, "metadata": {**body["metadata"], "uid": f"{name}-uid-{len(self.created) + 1}"}}
        self.stored[name] = stored
        self.created.append({"body": body, "namespace": namespace})
        return stored

    def get(self, *, name: str | None = None, namespace: str, label_selector: str | None = None) -> object:
        if name is not None:
            if name not in self.stored:
                raise ApiException(status=404)
            return self.stored[name]
        items = [
            item
            for item in self.stored.values()
            if item["metadata"]["namespace"] == namespace and _matches_selector(item, label_selector)
        ]
        return type("List", (), {"items": items})()

    def delete(
        self,
        *,
        name: str,
        namespace: str,
        body: V1DeleteOptions | None = None,
    ) -> None:
        if name not in self.stored:
            raise ApiException(status=404)
        if body and body.preconditions and body.preconditions.uid != self.stored[name]["metadata"]["uid"]:
            raise ApiException(status=409, reason="UID precondition failed")
        self.deleted.append({"name": name, "namespace": namespace, "body": body})
        del self.stored[name]


class FakeResources:
    def __init__(self, resources: dict[str, FakeResource]) -> None:
        self._resources = resources

    def get(self, *, api_version: str, kind: str) -> FakeResource:
        if kind not in self._resources:
            raise ResourceNotFoundError(f"No matches found for {api_version}/{kind}")
        return self._resources[kind]


class FakeDynamicClient:
    def __init__(self, resources: dict[str, FakeResource]) -> None:
        self.resources = FakeResources(resources)


def _matches_selector(item: dict, label_selector: str | None) -> bool:
    if not label_selector:
        return True
    labels = item["metadata"].get("labels", {})
    for part in label_selector.split(","):
        key, value = part.split("=", 1)
        if labels.get(key) != value:
            return False
    return True


async def _deploy_manifest(monkeypatch: pytest.MonkeyPatch, manifest: str, *, project: str) -> Any:
    """Deploy a rendered chart through `deploy()`, so the tests cover the order of its steps."""
    monkeypatch.setattr(deployer, "BLUEPRINTS_DOMAIN", "apps.example.com")

    async def render(**_: Any) -> str:
        return manifest

    monkeypatch.setattr(deployer, "_render_chart", render)
    return await HelmOciDeployer().deploy(
        blueprint=BLUEPRINT, project=project, platform=BlueprintPlatform.INSTINCT, submitter="user@example.com"
    )


async def test_deploy_names_release_independently_of_blueprint_id(monkeypatch: pytest.MonkeyPatch) -> None:
    config_map = FakeResource(namespaced=True)
    route = FakeResource(namespaced=True)
    deployment = FakeResource(namespaced=True)
    client = FakeDynamicClient({"ConfigMap": config_map, "HTTPRoute": route, "Deployment": deployment})
    monkeypatch.setattr(gateway, "get_dynamic_client", lambda: client)
    monkeypatch.setattr(deployer, "BLUEPRINTS_DOMAIN", "apps.example.com")
    rendered: dict[str, Any] = {}

    async def fake_render_chart(**kwargs: Any) -> str:
        rendered.update(kwargs)
        return f"""
apiVersion: gateway.networking.k8s.io/v1
kind: HTTPRoute
metadata:
  name: {kwargs["release_name"]}
spec: {{}}
"""

    monkeypatch.setattr(deployer, "_render_chart", fake_render_chart)
    long_blueprint = BLUEPRINT.model_copy(update={"id": "video-search-and-summarization"})

    result = await HelmOciDeployer().deploy(
        blueprint=long_blueprint,
        project="workbench",
        platform=BlueprintPlatform.INSTINCT,
        submitter="user@example.com",
    )

    release_name = rendered["release_name"]
    anchor_name = f"blueprint-anchor-{result.id}"
    hostname = f"bp-{result.id}.apps.example.com"
    assert re.fullmatch(r"bp-[0-9a-f]{8}", release_name)
    assert str(result.id).startswith(release_name.removeprefix("bp-"))
    assert result.blueprint_id == "video-search-and-summarization"
    assert result.access_url == f"https://{hostname}/"
    assert route.created[0]["body"]["spec"]["hostnames"] == [hostname]
    # Garbage collection of the rendered resources hangs on this reference matching the stored anchor.
    anchor_uid = config_map.stored[anchor_name]["metadata"]["uid"]
    assert route.created[0]["body"]["metadata"]["ownerReferences"] == [
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "name": anchor_name,
            "uid": anchor_uid,
            "controller": True,
        }
    ]
    anchor_labels = config_map.stored[anchor_name]["metadata"]["labels"]
    assert anchor_labels[deployer.BLUEPRINT_PLATFORM_LABEL] == "instinct"
    assert anchor_labels[deployer.BLUEPRINT_DEPLOYMENT_ID_LABEL] == str(result.id)
    anchor = config_map.stored[anchor_name]["metadata"]["annotations"]
    assert anchor[deployer.SUBMITTER_ANNOTATION] == "user@example.com"
    assert rendered["namespace"] == "workbench"
    assert rendered["platform"] == BlueprintPlatform.INSTINCT


async def test_deploy_scopes_and_stamps_resources(monkeypatch: pytest.MonkeyPatch) -> None:
    config_map = FakeResource(namespaced=True)
    route = FakeResource(namespaced=True)
    client = FakeDynamicClient({"ConfigMap": config_map, "HTTPRoute": route})
    monkeypatch.setattr(gateway, "get_dynamic_client", lambda: client)

    result = await _deploy_manifest(
        monkeypatch,
        """
apiVersion: v1
kind: ConfigMap
metadata:
  name: blueprint-config
---
apiVersion: gateway.networking.k8s.io/v1
kind: HTTPRoute
metadata:
  name: blueprint-route
spec:
  rules:
  - matches:
    - headers:
      - name: Host
        type: RegularExpression
        value: blueprint-agent-app\\..*
      - name: X-Tenant
        value: example
      path:
        type: PathPrefix
        value: /
    - headers:
      - name: hOsT
        value: stale.example.com
      path:
        type: Exact
        value: /health
    backendRefs:
    - name: blueprint-agent-app
      port: 80
""",
        project="example-project",
    )

    anchor_name = f"blueprint-anchor-{result.id}"
    owner_uid = config_map.stored[anchor_name]["metadata"]["uid"]
    # The anchor is created first; the chart's own resources follow it.
    assert config_map.created[0]["body"]["metadata"]["name"] == anchor_name
    for resource, index in ((config_map, 1), (route, 0)):
        created = resource.created[index]
        assert created["namespace"] == "example-project"
        assert created["body"]["metadata"]["namespace"] == "example-project"
        assert created["body"]["metadata"]["labels"][deployer.BLUEPRINT_DEPLOYMENT_ID_LABEL] == str(result.id)
        assert created["body"]["metadata"]["annotations"][deployer.SUBMITTER_ANNOTATION] == "user@example.com"
        owners = created["body"]["metadata"]["ownerReferences"]
        assert [(owner["kind"], owner["name"], owner["uid"]) for owner in owners] == [
            ("ConfigMap", anchor_name, owner_uid)
        ]
    spec = route.created[0]["body"]["spec"]
    assert spec["hostnames"] == [f"bp-{result.id}.apps.example.com"]
    assert spec["rules"] == [
        {
            "matches": [
                {"headers": [{"name": "X-Tenant", "value": "example"}], "path": {"type": "PathPrefix", "value": "/"}},
                {"path": {"type": "Exact", "value": "/health"}},
            ],
            "backendRefs": [{"name": "blueprint-agent-app", "port": 80}],
        }
    ]


async def test_deploy_reports_why_the_cluster_refused_a_resource(monkeypatch: pytest.MonkeyPatch) -> None:
    class ForbiddenResource(FakeResource):
        def create(self, *, body: dict, namespace: str) -> dict:
            raise ApiException(
                status=403,
                reason="Forbidden",
                http_resp=type(
                    "Response",
                    (),
                    {
                        "status": 403,
                        "reason": "Forbidden",
                        "data": b'{"message": "persistentvolumeclaims is forbidden: cannot create resource"}',
                        "getheaders": lambda self: {},
                    },
                )(),
            )

    client = FakeDynamicClient(
        {
            "ConfigMap": FakeResource(namespaced=True),
            "PersistentVolumeClaim": ForbiddenResource(namespaced=True),
            "HTTPRoute": FakeResource(namespaced=True),
        }
    )
    monkeypatch.setattr(gateway, "get_dynamic_client", lambda: client)

    with pytest.raises(ExternalServiceError) as raised:
        await _deploy_manifest(
            monkeypatch,
            """
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: blueprint-data
---
apiVersion: gateway.networking.k8s.io/v1
kind: HTTPRoute
metadata:
  name: blueprint-route
spec: {}
""",
            project="example-project",
        )

    assert raised.value.message == "Failed to create blueprint resource PersistentVolumeClaim/blueprint-data"
    assert raised.value.detail == "403: persistentvolumeclaims is forbidden: cannot create resource"


@pytest.mark.parametrize(
    ("api_version", "kind"),
    [
        ("v1", "Namespace"),
        ("v1", "Secret"),
        ("rbac.authorization.k8s.io/v1", "ClusterRole"),
        ("apps/v1", "StatefulSet"),
        ("batch/v1", "Job"),
        ("apps/v1", "DaemonSet"),
        ("example.com/v1", "Widget"),
    ],
)
async def test_deploy_refuses_a_resource_kind_outside_the_allowlist_before_creating(
    monkeypatch: pytest.MonkeyPatch, api_version: str, kind: str
) -> None:
    cluster = _cluster_for_deploys(monkeypatch)

    async def render(**kwargs: Any) -> str:
        return HTTP_ROUTE_CHART.format(name=kwargs["release_name"]) + (
            f"---\napiVersion: {api_version}\nkind: {kind}\nmetadata:\n  name: forbidden\n"
        )

    monkeypatch.setattr(deployer, "_render_chart", render)

    with pytest.raises(InconsistentStateException, match="not allowed") as raised:
        await _deploy()

    assert kind in raised.value.detail
    assert cluster["ConfigMap"].created == []
    assert cluster["HTTPRoute"].created == []


async def test_list_and_get_reconstruct_deployment_from_anchor(monkeypatch: pytest.MonkeyPatch) -> None:
    config_map = FakeResource(namespaced=True)
    deployment = FakeResource(namespaced=True)
    client = FakeDynamicClient({"ConfigMap": config_map, "Deployment": deployment})
    monkeypatch.setattr(gateway, "get_dynamic_client", lambda: client)
    await deployer._create_anchor(
        namespace="workbench",
        anchor_name=ANCHOR_NAME,
        blueprint=BLUEPRINT,
        deployment_id=DEPLOYMENT_ID,
        platform=BlueprintPlatform.INSTINCT,
        submitter="user@example.com",
        access_url="https://agentic-rag.example.com/",
    )
    deployer_instance = HelmOciDeployer()

    deployments = await deployer_instance.list(blueprint=BLUEPRINT, project="workbench")
    assert len(deployments) == 1
    assert deployments[0].id == DEPLOYMENT_ID
    assert deployments[0].access_url == "https://agentic-rag.example.com/"
    assert deployments[0].status == BlueprintDeploymentStatus.PENDING

    fetched = await deployer_instance.get(
        blueprint=BLUEPRINT,
        project="workbench",
        deployment_id=DEPLOYMENT_ID,
    )
    assert fetched is not None
    assert fetched.blueprint_id == "agentic-rag"


async def test_delete_removes_anchor_with_background_propagation(monkeypatch: pytest.MonkeyPatch) -> None:
    config_map = FakeResource(namespaced=True)
    deployment = FakeResource(namespaced=True)
    client = FakeDynamicClient({"ConfigMap": config_map, "Deployment": deployment})
    monkeypatch.setattr(gateway, "get_dynamic_client", lambda: client)
    await deployer._create_anchor(
        namespace="workbench",
        anchor_name=ANCHOR_NAME,
        blueprint=BLUEPRINT,
        deployment_id=DEPLOYMENT_ID,
        platform=BlueprintPlatform.INSTINCT,
        submitter="user@example.com",
        access_url="https://agentic-rag.example.com/",
    )
    deployer_instance = HelmOciDeployer()

    await deployer_instance.delete(
        blueprint_id=BLUEPRINT.id,
        project="workbench",
        deployment_id=DEPLOYMENT_ID,
    )

    assert config_map.deleted[0]["name"] == ANCHOR_NAME
    assert config_map.deleted[0]["body"].propagation_policy == "Background"
    assert config_map.deleted[0]["body"].preconditions.uid == f"{ANCHOR_NAME}-uid-1"
    assert await deployer_instance.list(blueprint=BLUEPRINT, project="workbench") == []


def _deployment_resource(
    *,
    name: str,
    namespace: str,
    deployment_id: UUID,
    replicas: int,
    available_replicas: int,
) -> dict:
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {
            "name": name,
            "namespace": namespace,
            "labels": {deployer.BLUEPRINT_DEPLOYMENT_ID_LABEL: str(deployment_id)},
        },
        "spec": {"replicas": replicas},
        "status": {"availableReplicas": available_replicas},
    }


async def test_deployment_ready_returns_false_when_no_deployments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    deployment = FakeResource(namespaced=True)
    client = FakeDynamicClient({"Deployment": deployment})
    monkeypatch.setattr(gateway, "get_dynamic_client", lambda: client)

    ready = await deployer._deployment_ready("workbench", DEPLOYMENT_ID)
    assert ready is False


async def test_deployment_ready_returns_false_when_some_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    deployment = FakeResource(namespaced=True)
    deployment.stored["agent-app"] = _deployment_resource(
        name="agent-app",
        namespace="workbench",
        deployment_id=DEPLOYMENT_ID,
        replicas=1,
        available_replicas=1,
    )
    deployment.stored["embedding"] = _deployment_resource(
        name="embedding",
        namespace="workbench",
        deployment_id=DEPLOYMENT_ID,
        replicas=1,
        available_replicas=0,
    )
    client = FakeDynamicClient({"Deployment": deployment})
    monkeypatch.setattr(gateway, "get_dynamic_client", lambda: client)

    ready = await deployer._deployment_ready("workbench", DEPLOYMENT_ID)
    assert ready is False


async def test_deployment_ready_returns_true_when_all_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    deployment = FakeResource(namespaced=True)
    deployment.stored["agent-app"] = _deployment_resource(
        name="agent-app",
        namespace="workbench",
        deployment_id=DEPLOYMENT_ID,
        replicas=1,
        available_replicas=1,
    )
    deployment.stored["embedding"] = _deployment_resource(
        name="embedding",
        namespace="workbench",
        deployment_id=DEPLOYMENT_ID,
        replicas=2,
        available_replicas=2,
    )
    client = FakeDynamicClient({"Deployment": deployment})
    monkeypatch.setattr(gateway, "get_dynamic_client", lambda: client)

    ready = await deployer._deployment_ready("workbench", DEPLOYMENT_ID)
    assert ready is True


async def test_list_and_get_reports_ready_when_deployments_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config_map = FakeResource(namespaced=True)
    deployment = FakeResource(namespaced=True)
    deployment.stored["agent-app"] = _deployment_resource(
        name="agent-app",
        namespace="workbench",
        deployment_id=DEPLOYMENT_ID,
        replicas=1,
        available_replicas=1,
    )
    client = FakeDynamicClient({"ConfigMap": config_map, "Deployment": deployment})
    monkeypatch.setattr(gateway, "get_dynamic_client", lambda: client)
    await deployer._create_anchor(
        namespace="workbench",
        anchor_name=ANCHOR_NAME,
        blueprint=BLUEPRINT,
        deployment_id=DEPLOYMENT_ID,
        platform=BlueprintPlatform.INSTINCT,
        submitter="user@example.com",
        access_url="https://agentic-rag.example.com/",
    )
    deployer_instance = HelmOciDeployer()

    deployments = await deployer_instance.list(blueprint=BLUEPRINT, project="workbench")
    assert deployments[0].status == BlueprintDeploymentStatus.READY
    current = await deployer_instance.get(blueprint=BLUEPRINT, project="workbench", deployment_id=DEPLOYMENT_ID)
    assert current is not None
    assert current.status == BlueprintDeploymentStatus.READY


async def test_delete_rejects_unknown_deployment_id(monkeypatch: pytest.MonkeyPatch) -> None:
    config_map = FakeResource(namespaced=True)
    deployment = FakeResource(namespaced=True)
    client = FakeDynamicClient({"ConfigMap": config_map, "Deployment": deployment})
    monkeypatch.setattr(gateway, "get_dynamic_client", lambda: client)
    await deployer._create_anchor(
        namespace="workbench",
        anchor_name=ANCHOR_NAME,
        blueprint=BLUEPRINT,
        deployment_id=DEPLOYMENT_ID,
        platform=BlueprintPlatform.INSTINCT,
        submitter="user@example.com",
        access_url="https://agentic-rag.example.com/",
    )
    deployer_instance = HelmOciDeployer()

    with pytest.raises(NotFoundException, match="not found"):
        await deployer_instance.delete(
            blueprint_id=BLUEPRINT.id,
            project="workbench",
            deployment_id=UUID("84200000-0000-4000-8000-000000000099"),
        )


def test_hostname_sits_under_the_blueprints_domain(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(deployer, "BLUEPRINTS_DOMAIN", "apps.example.com")

    assert deployer._blueprint_hostname(DEPLOYMENT_ID) == f"bp-{DEPLOYMENT_ID}.apps.example.com"


class FakeHelmProcess:
    def __init__(self, *, stdout: bytes = b"", stderr: bytes = b"", returncode: int = 0, hang: bool = False) -> None:
        self._stdout = stdout
        self._stderr = stderr
        self._hang = hang
        self.returncode: int | None = returncode
        self.killed = False

    async def communicate(self) -> tuple[bytes, bytes]:
        if self._hang:
            await asyncio.Event().wait()
        return self._stdout, self._stderr

    def kill(self) -> None:
        self.killed = True

    async def wait(self) -> int:
        return -9


async def test_render_chart_pins_release_name_platform_and_gateway(monkeypatch: pytest.MonkeyPatch) -> None:
    commands: list[tuple[str, ...]] = []

    async def fake_exec(*command: str, **_: Any) -> FakeHelmProcess:
        commands.append(command)
        return FakeHelmProcess(stdout=b"rendered")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    manifest = await deployer._render_chart(
        blueprint=BLUEPRINT,
        release_name="bp-12345678",
        namespace="workbench",
        platform=BlueprintPlatform.RADEON,
    )

    assert manifest == "rendered"
    command = commands[0]
    assert command[:3] == ("helm", "template", "bp-12345678")
    assert command[3] == BLUEPRINT.chart.repository
    assert command[command.index("--version") + 1] == BLUEPRINT.chart.version
    assert command[command.index("--namespace") + 1] == "workbench"
    values = {command[index + 1] for index, argument in enumerate(command) if argument == "--set"}
    assert "--no-hooks" in command
    assert {
        "fullnameOverride=bp-12345678",
        "global.platform=radeon",
        "http_route.enabled=true",
        f"http_route.gateway.name={deployer.AIM_GATEWAY_NAME}",
        f"http_route.gateway.namespace={deployer.AIM_GATEWAY_NAMESPACE}",
    } <= values


async def test_render_chart_reports_helm_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_exec(*_: str, **__: Any) -> FakeHelmProcess:
        return FakeHelmProcess(stderr=b"chart not found", returncode=1)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    with pytest.raises(ExternalServiceError) as raised:
        await deployer._render_chart(
            blueprint=BLUEPRINT,
            release_name="bp-12345678",
            namespace="workbench",
            platform=BlueprintPlatform.INSTINCT,
        )

    # helm's own message can carry registry addresses, so it goes to the log and not to the caller.
    assert "chart not found" not in raised.value.detail
    assert BLUEPRINT.chart.repository in raised.value.detail


async def test_render_chart_gives_up_on_a_stalled_helm(monkeypatch: pytest.MonkeyPatch) -> None:
    process = FakeHelmProcess(hang=True)

    async def fake_exec(*_: str, **__: Any) -> FakeHelmProcess:
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(deployer, "HELM_RENDER_TIMEOUT_SECONDS", 0.01)

    with pytest.raises(ExternalServiceError, match="Timed out"):
        await deployer._render_chart(
            blueprint=BLUEPRINT,
            release_name="bp-12345678",
            namespace="workbench",
            platform=BlueprintPlatform.INSTINCT,
        )

    assert process.killed


async def test_deploy_withdraws_the_anchor_when_a_resource_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    class RefusingRoute(FakeResource):
        def create(self, *, body: dict, namespace: str) -> dict:
            raise ApiException(status=403, reason="Forbidden")

    config_map = FakeResource(namespaced=True)
    client = FakeDynamicClient({"ConfigMap": config_map, "HTTPRoute": RefusingRoute(namespaced=True)})
    monkeypatch.setattr(gateway, "get_dynamic_client", lambda: client)
    monkeypatch.setattr(deployer, "BLUEPRINTS_DOMAIN", "apps.example.com")

    async def fake_render_chart(**kwargs: Any) -> str:
        return f"""
apiVersion: gateway.networking.k8s.io/v1
kind: HTTPRoute
metadata:
  name: {kwargs["release_name"]}
spec: {{}}
"""

    monkeypatch.setattr(deployer, "_render_chart", fake_render_chart)

    with pytest.raises(ExternalServiceError):
        await HelmOciDeployer().deploy(
            blueprint=BLUEPRINT,
            project="workbench",
            platform=BlueprintPlatform.INSTINCT,
            submitter="user@example.com",
        )

    # A failed deploy leaves no record behind.
    assert config_map.stored == {}


@pytest.mark.parametrize("cleanup", ["delete", "rollback"])
async def test_obsolete_cleanup_preserves_a_replacement_anchor(monkeypatch: pytest.MonkeyPatch, cleanup: str) -> None:
    class ReplacingAnchor(FakeResource):
        def delete(self, *, name: str, namespace: str, body: V1DeleteOptions | None = None) -> None:
            current = self.stored[name]
            self.stored[name] = {
                **current,
                "metadata": {
                    **current["metadata"],
                    "uid": "replacement-uid",
                    "labels": {
                        **current["metadata"]["labels"],
                        deployer.BLUEPRINT_DEPLOYMENT_ID_LABEL: str(UUID(int=2)),
                    },
                },
            }
            super().delete(name=name, namespace=namespace, body=body)

    config_map = ReplacingAnchor(namespaced=True)
    client = FakeDynamicClient(
        {
            "ConfigMap": config_map,
            "Deployment": FakeResource(namespaced=True),
            "HTTPRoute": FakeResource(namespaced=True),
        }
    )
    monkeypatch.setattr(gateway, "get_dynamic_client", lambda: client)
    monkeypatch.setattr(deployer, "BLUEPRINTS_DOMAIN", "apps.example.com")
    if cleanup == "delete":
        await deployer._create_anchor(
            namespace="workbench",
            anchor_name=ANCHOR_NAME,
            blueprint=BLUEPRINT,
            deployment_id=DEPLOYMENT_ID,
            platform=BlueprintPlatform.INSTINCT,
            submitter="user@example.com",
            access_url="https://blueprint.example.com/",
        )
        await HelmOciDeployer().delete(blueprint_id=BLUEPRINT.id, project="workbench", deployment_id=DEPLOYMENT_ID)
    else:

        async def render(**kwargs: Any) -> str:
            return "apiVersion: gateway.networking.k8s.io/v1\nkind: HTTPRoute\nmetadata:\n  name: unused\n"

        async def fail_apply(**kwargs: Any) -> None:
            raise ExternalServiceError(message="Resource refused")

        monkeypatch.setattr(deployer, "_render_chart", render)
        monkeypatch.setattr(deployer, "_apply_documents", fail_apply)
        with pytest.raises(ExternalServiceError, match="Resource refused"):
            await HelmOciDeployer().deploy(
                blueprint=BLUEPRINT,
                project="workbench",
                platform=BlueprintPlatform.INSTINCT,
                submitter="user@example.com",
            )
    (replacement,) = config_map.stored.values()
    assert replacement["metadata"]["uid"] == "replacement-uid"
    assert replacement["metadata"]["labels"][deployer.BLUEPRINT_DEPLOYMENT_ID_LABEL] == str(UUID(int=2))
    assert config_map.deleted == []


async def test_delete_does_not_depend_on_reading_deployments(monkeypatch: pytest.MonkeyPatch) -> None:
    class UnreadableDeployments(FakeResource):
        def get(self, **kwargs: Any) -> object:
            raise ApiException(status=403, reason="Forbidden")

    config_map = FakeResource(namespaced=True)
    client = FakeDynamicClient({"ConfigMap": config_map, "Deployment": UnreadableDeployments(namespaced=True)})
    monkeypatch.setattr(gateway, "get_dynamic_client", lambda: client)
    await deployer._create_anchor(
        namespace="workbench",
        anchor_name=ANCHOR_NAME,
        blueprint=BLUEPRINT,
        deployment_id=DEPLOYMENT_ID,
        platform=BlueprintPlatform.INSTINCT,
        submitter="user@example.com",
        access_url="https://agentic-rag.example.com/",
    )

    await HelmOciDeployer().delete(blueprint_id=BLUEPRINT.id, project="workbench", deployment_id=DEPLOYMENT_ID)

    assert config_map.stored == {}


async def _anchored(monkeypatch: pytest.MonkeyPatch, *, labels: dict[str, str] | None = None) -> FakeResource:
    """Put a deployment anchor in the fake cluster, optionally replacing its labels."""
    config_map = FakeResource(namespaced=True)
    client = FakeDynamicClient({"ConfigMap": config_map, "Deployment": FakeResource(namespaced=True)})
    monkeypatch.setattr(gateway, "get_dynamic_client", lambda: client)
    await deployer._create_anchor(
        namespace="workbench",
        anchor_name=ANCHOR_NAME,
        blueprint=BLUEPRINT,
        deployment_id=DEPLOYMENT_ID,
        platform=BlueprintPlatform.INSTINCT,
        submitter="user@example.com",
        access_url="https://agentic-rag.example.com/",
    )
    if labels is not None:
        config_map.stored[ANCHOR_NAME]["metadata"]["labels"] = labels
    return config_map


async def test_get_and_delete_ignore_a_config_map_that_is_not_a_deployment_anchor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config_map = await _anchored(monkeypatch, labels={"app": "someone-elses"})

    assert await HelmOciDeployer().get(blueprint=BLUEPRINT, project="workbench", deployment_id=DEPLOYMENT_ID) is None
    with pytest.raises(NotFoundException):
        await HelmOciDeployer().delete(blueprint_id=BLUEPRINT.id, project="workbench", deployment_id=DEPLOYMENT_ID)
    assert ANCHOR_NAME in config_map.stored


async def test_get_and_delete_report_a_missing_deployment(monkeypatch: pytest.MonkeyPatch) -> None:
    config_map = await _anchored(monkeypatch)
    config_map.stored.clear()

    assert await HelmOciDeployer().get(blueprint=BLUEPRINT, project="workbench", deployment_id=DEPLOYMENT_ID) is None
    with pytest.raises(NotFoundException, match="not found"):
        await HelmOciDeployer().delete(blueprint_id=BLUEPRINT.id, project="workbench", deployment_id=DEPLOYMENT_ID)


async def test_get_does_not_return_a_deployment_for_another_id_or_blueprint(monkeypatch: pytest.MonkeyPatch) -> None:
    config_map = await _anchored(monkeypatch)
    other_id = UUID("84200000-0000-4000-8000-000000000099")

    assert await HelmOciDeployer().get(blueprint=BLUEPRINT, project="workbench", deployment_id=other_id) is None

    config_map.stored[ANCHOR_NAME]["metadata"]["labels"][deployer.BLUEPRINT_ID_LABEL] = "another-blueprint"
    assert await HelmOciDeployer().get(blueprint=BLUEPRINT, project="workbench", deployment_id=DEPLOYMENT_ID) is None


async def test_list_returns_only_the_deployments_of_the_requested_blueprint(monkeypatch: pytest.MonkeyPatch) -> None:
    config_map = await _anchored(monkeypatch)
    other = BLUEPRINT.model_copy(update={"id": "other-blueprint"})
    await deployer._create_anchor(
        namespace="workbench",
        anchor_name=deployer._anchor_name(UUID(int=7)),
        blueprint=other,
        deployment_id=UUID(int=7),
        platform=BlueprintPlatform.RADEON,
        submitter="user@example.com",
        access_url="https://other.example.com/",
    )
    assert len(config_map.stored) == 2

    listed = await HelmOciDeployer().list(blueprint=BLUEPRINT, project="workbench")

    assert [deployment.id for deployment in listed] == [DEPLOYMENT_ID]


def test_release_name_is_short_and_anchor_name_carries_the_full_id() -> None:
    assert deployer._release_name(DEPLOYMENT_ID) == "bp-84200000"
    assert deployer._anchor_name(DEPLOYMENT_ID) == f"blueprint-anchor-{DEPLOYMENT_ID}"


async def test_a_chart_config_map_named_like_the_release_does_not_collide_with_the_anchor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cluster = _cluster_for_deploys(monkeypatch)

    async def render(**kwargs: Any) -> str:
        return (
            HTTP_ROUTE_CHART.format(name=kwargs["release_name"])
            + f"---\napiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: {kwargs['release_name']}\n"
        )

    monkeypatch.setattr(deployer, "_render_chart", render)

    result = await _deploy()

    release_name = deployer._release_name(result.id)
    assert deployer._anchor_name(result.id) != release_name
    assert set(cluster["ConfigMap"].stored) == {release_name, deployer._anchor_name(result.id)}


async def test_deploy_refuses_a_chart_without_a_route_before_creating_anything(monkeypatch: pytest.MonkeyPatch) -> None:
    config_map = FakeResource(namespaced=True)
    client = FakeDynamicClient({"ConfigMap": config_map})
    monkeypatch.setattr(gateway, "get_dynamic_client", lambda: client)
    monkeypatch.setattr(deployer, "BLUEPRINTS_DOMAIN", "apps.example.com")

    async def render(**kwargs: Any) -> str:
        return "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: only-config\n"

    monkeypatch.setattr(deployer, "_render_chart", render)

    with pytest.raises(InconsistentStateException, match="HTTPRoute"):
        await HelmOciDeployer().deploy(
            blueprint=BLUEPRINT,
            project="workbench",
            platform=BlueprintPlatform.INSTINCT,
            submitter="user@example.com",
        )

    assert config_map.created == []


HTTP_ROUTE_CHART = """
apiVersion: apps/v1
kind: Deployment
metadata:
  name: {name}-app
---
apiVersion: gateway.networking.k8s.io/v1
kind: HTTPRoute
metadata:
  name: {name}
spec: {{}}
"""


def _cluster_for_deploys(monkeypatch: pytest.MonkeyPatch) -> dict[str, FakeResource]:
    resources = {
        "ConfigMap": FakeResource(namespaced=True),
        "Deployment": FakeResource(namespaced=True),
        "HTTPRoute": FakeResource(namespaced=True),
    }
    client = FakeDynamicClient(resources)
    monkeypatch.setattr(gateway, "get_dynamic_client", lambda: client)
    monkeypatch.setattr(deployer, "BLUEPRINTS_DOMAIN", "apps.example.com")

    async def render(**kwargs: Any) -> str:
        return HTTP_ROUTE_CHART.format(name=kwargs["release_name"])

    monkeypatch.setattr(deployer, "_render_chart", render)
    return resources


async def _deploy(blueprint: BlueprintResponse = BLUEPRINT) -> Any:
    return await HelmOciDeployer().deploy(
        blueprint=blueprint,
        project="workbench",
        platform=BlueprintPlatform.INSTINCT,
        submitter="user@example.com",
    )


async def test_a_project_can_run_several_deployments_of_one_blueprint(monkeypatch: pytest.MonkeyPatch) -> None:
    cluster = _cluster_for_deploys(monkeypatch)

    first = await _deploy()
    second = await _deploy()

    assert first.id != second.id
    assert first.access_url != second.access_url
    assert len(cluster["ConfigMap"].stored) == 2
    listed = await HelmOciDeployer().list(blueprint=BLUEPRINT, project="workbench")
    assert {deployment.id for deployment in listed} == {first.id, second.id}

    await HelmOciDeployer().delete(blueprint_id=BLUEPRINT.id, project="workbench", deployment_id=first.id)

    remaining = await HelmOciDeployer().list(blueprint=BLUEPRINT, project="workbench")
    assert [deployment.id for deployment in remaining] == [second.id]
    assert await HelmOciDeployer().get(blueprint=BLUEPRINT, project="workbench", deployment_id=first.id) is None


async def test_deploy_withdraws_the_anchor_when_applying_raises_cancellation(monkeypatch: pytest.MonkeyPatch) -> None:
    cluster = _cluster_for_deploys(monkeypatch)

    async def cancelled(**kwargs: Any) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(deployer, "_apply_documents", cancelled)

    with pytest.raises(asyncio.CancelledError):
        await _deploy()

    assert cluster["ConfigMap"].stored == {}


async def test_a_failed_cleanup_does_not_replace_the_error_that_caused_it(monkeypatch: pytest.MonkeyPatch) -> None:
    _cluster_for_deploys(monkeypatch)

    async def refuse_apply(**kwargs: Any) -> None:
        raise ExternalServiceError(message="Resource refused")

    async def refuse_delete(**kwargs: Any) -> None:
        raise ExternalServiceError(message="Delete refused")

    monkeypatch.setattr(deployer, "_apply_documents", refuse_apply)
    monkeypatch.setattr(gateway, "delete_anchor", refuse_delete)

    with pytest.raises(ExternalServiceError, match="Resource refused"):
        await _deploy()


async def test_deploy_refuses_a_chart_when_the_cluster_does_not_serve_http_routes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cluster = _cluster_for_deploys(monkeypatch)
    del cluster["HTTPRoute"]
    monkeypatch.setattr(gateway, "get_dynamic_client", lambda: FakeDynamicClient(cluster))

    with pytest.raises(ExternalServiceError, match="does not serve"):
        await _deploy()

    assert cluster["ConfigMap"].created == []


def _deployment_with_pod_spec(pod_spec: str) -> str:
    return f"""
apiVersion: apps/v1
kind: Deployment
metadata:
  name: blueprint-app
spec:
  template:
    spec:
{pod_spec}
"""


@pytest.mark.parametrize(
    "pod_spec",
    [
        "      hostNetwork: true",
        "      hostPID: true",
        "      hostIPC: true",
        "      volumes:\n      - name: devices\n        hostPath:\n          path: /dev/kfd",
        "      containers:\n      - name: app\n        securityContext:\n          privileged: true",
        "      initContainers:\n      - name: init\n        securityContext:\n          privileged: true",
    ],
)
async def test_deploy_refuses_a_pod_template_with_host_access_before_creating(
    monkeypatch: pytest.MonkeyPatch, pod_spec: str
) -> None:
    cluster = _cluster_for_deploys(monkeypatch)

    async def render(**kwargs: Any) -> str:
        return HTTP_ROUTE_CHART.format(name=kwargs["release_name"]) + "---" + _deployment_with_pod_spec(pod_spec)

    monkeypatch.setattr(deployer, "_render_chart", render)

    with pytest.raises(InconsistentStateException, match="host access"):
        await _deploy()

    assert cluster["ConfigMap"].created == []
    assert cluster["Deployment"].created == []


async def test_deploy_allows_added_capabilities_and_unprivileged_host_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    cluster = _cluster_for_deploys(monkeypatch)
    pod_spec = (
        "      hostNetwork: false\n"
        "      volumes:\n      - name: data\n        emptyDir: {}\n"
        "      initContainers:\n      - name: init\n        securityContext:\n"
        "          privileged: false\n          capabilities:\n            add: [DAC_OVERRIDE, FOWNER]"
    )

    async def render(**kwargs: Any) -> str:
        return HTTP_ROUTE_CHART.format(name=kwargs["release_name"]) + "---" + _deployment_with_pod_spec(pod_spec)

    monkeypatch.setattr(deployer, "_render_chart", render)

    await _deploy()

    assert len(cluster["Deployment"].created) == 2


async def test_deploy_withdraws_the_anchor_even_when_cancelled_again_during_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cluster = _cluster_for_deploys(monkeypatch)
    applying = asyncio.Event()
    deleting = asyncio.Event()
    release = asyncio.Event()
    deleted: list[str] = []

    async def block_apply(**kwargs: Any) -> None:
        applying.set()
        await asyncio.Event().wait()

    async def slow_delete(*, namespace: str, anchor_name: str, uid: str) -> None:
        deleting.set()
        await release.wait()
        deleted.append(anchor_name)

    monkeypatch.setattr(deployer, "_apply_documents", block_apply)
    monkeypatch.setattr(gateway, "delete_anchor", slow_delete)
    task = asyncio.create_task(_deploy())
    await applying.wait()
    task.cancel()
    await deleting.wait()
    # A server shutting down can cancel again while the cleanup is running; the shield is what
    # lets the delete finish anyway.
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    for _ in range(3):
        await asyncio.sleep(0)

    assert len(deleted) == 1
    assert deleted[0].startswith("blueprint-anchor-")
    assert len(cluster["ConfigMap"].stored) == 1


async def test_deploy_withdraws_the_anchor_when_cancelled_while_creating_it(monkeypatch: pytest.MonkeyPatch) -> None:
    cluster = _cluster_for_deploys(monkeypatch)
    creating = asyncio.Event()
    release = asyncio.Event()
    create_anchor = gateway.create_anchor

    async def slow_create(namespace: str, body: dict) -> Any:
        creating.set()
        await release.wait()
        return await create_anchor(namespace, body)

    monkeypatch.setattr(gateway, "create_anchor", slow_create)
    task = asyncio.create_task(_deploy())
    await creating.wait()
    task.cancel()
    release.set()

    with pytest.raises(asyncio.CancelledError):
        await task

    config_map = cluster["ConfigMap"]
    assert len(config_map.created) == 1
    assert len(config_map.deleted) == 1
    assert config_map.stored == {}
    assert cluster["HTTPRoute"].created == []


@pytest.mark.parametrize("listing", ["anchors", "deployments"])
async def test_listing_failures_surface_why_the_cluster_refused(monkeypatch: pytest.MonkeyPatch, listing: str) -> None:
    class Refusing(FakeResource):
        def get(self, **kwargs: Any) -> object:
            raise ApiException(status=403, reason="Forbidden")

    client = FakeDynamicClient({"ConfigMap": Refusing(namespaced=True), "Deployment": Refusing(namespaced=True)})
    monkeypatch.setattr(gateway, "get_dynamic_client", lambda: client)

    with pytest.raises(ExternalServiceError) as raised:
        if listing == "anchors":
            await gateway.list_anchors("workbench", "a=b")
        else:
            await gateway.list_deployments("workbench", "a=b")

    assert raised.value.detail.startswith("403")


async def test_render_chart_stops_helm_when_the_request_is_cancelled(monkeypatch: pytest.MonkeyPatch) -> None:
    process = FakeHelmProcess(hang=True)

    async def fake_exec(*_: str, **__: Any) -> FakeHelmProcess:
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    task = asyncio.create_task(
        deployer._render_chart(
            blueprint=BLUEPRINT,
            release_name="bp-12345678",
            namespace="workbench",
            platform=BlueprintPlatform.INSTINCT,
        )
    )
    await asyncio.sleep(0)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert process.killed


async def test_deploy_answers_pending_even_when_readiness_cannot_be_read(monkeypatch: pytest.MonkeyPatch) -> None:
    config_map = FakeResource(namespaced=True)
    client = FakeDynamicClient({"ConfigMap": config_map, "HTTPRoute": FakeResource(namespaced=True)})
    monkeypatch.setattr(gateway, "get_dynamic_client", lambda: client)
    monkeypatch.setattr(deployer, "BLUEPRINTS_DOMAIN", "apps.example.com")

    async def render(**kwargs: Any) -> str:
        return f"""
apiVersion: gateway.networking.k8s.io/v1
kind: HTTPRoute
metadata:
  name: {kwargs["release_name"]}
spec: {{}}
"""

    async def unreadable(*_: Any, **__: Any) -> bool:
        raise ApiException(status=500, reason="boom")

    monkeypatch.setattr(deployer, "_render_chart", render)
    monkeypatch.setattr(deployer, "_deployment_ready", unreadable)

    result = await HelmOciDeployer().deploy(
        blueprint=BLUEPRINT,
        project="workbench",
        platform=BlueprintPlatform.INSTINCT,
        submitter="user@example.com",
    )

    assert result.status == BlueprintDeploymentStatus.PENDING
    assert len(config_map.stored) == 1


async def test_list_reads_readiness_of_all_deployments_together(monkeypatch: pytest.MonkeyPatch) -> None:
    await _anchored(monkeypatch)
    in_flight = 0
    peak = 0

    async def slow_ready(*_: Any, **__: Any) -> bool:
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        await asyncio.sleep(0.01)
        in_flight -= 1
        return True

    monkeypatch.setattr(deployer, "_deployment_ready", slow_ready)
    other_id = UUID("84200001-0000-4000-8000-000000000001")
    config_map = gateway.get_dynamic_client().resources.get(api_version="v1", kind="ConfigMap")
    other_anchor = f"blueprint-anchor-{other_id}"
    config_map.stored[other_anchor] = {
        **config_map.stored[ANCHOR_NAME],
        "metadata": {
            **config_map.stored[ANCHOR_NAME]["metadata"],
            "name": other_anchor,
            "uid": "uid-2",
            "labels": {
                **config_map.stored[ANCHOR_NAME]["metadata"]["labels"],
                deployer.BLUEPRINT_DEPLOYMENT_ID_LABEL: str(other_id),
            },
            "annotations": {
                **config_map.stored[ANCHOR_NAME]["metadata"]["annotations"],
            },
        },
    }

    listed = await HelmOciDeployer().list(blueprint=BLUEPRINT, project="workbench")

    assert len(listed) == 2
    assert peak == 2


@pytest.mark.parametrize("neighbour_available", [0, 1])
async def test_readiness_counts_only_the_deployments_own_workloads(
    monkeypatch: pytest.MonkeyPatch, neighbour_available: int
) -> None:
    deployment = FakeResource(namespaced=True)
    deployment.stored["agent-app"] = _deployment_resource(
        name="agent-app", namespace="workbench", deployment_id=DEPLOYMENT_ID, replicas=1, available_replicas=1
    )
    deployment.stored["neighbour"] = _deployment_resource(
        name="neighbour",
        namespace="workbench",
        deployment_id=UUID(int=9),
        replicas=1,
        available_replicas=neighbour_available,
    )
    monkeypatch.setattr(gateway, "get_dynamic_client", lambda: FakeDynamicClient({"Deployment": deployment}))

    assert await deployer._deployment_ready("workbench", DEPLOYMENT_ID) is True
    assert await deployer._deployment_ready("workbench", UUID(int=8)) is False
