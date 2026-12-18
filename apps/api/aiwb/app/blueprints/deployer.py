# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

import asyncio
import subprocess
from typing import Any
from uuid import UUID, uuid4

import yaml
from loguru import logger

from api_common.exceptions import ExternalServiceError, InconsistentStateException, NotFoundException

from ..aims.config import AIM_GATEWAY_NAME, AIM_GATEWAY_NAMESPACE
from ..config import BLUEPRINTS_DOMAIN, EAI_APPS_METADATA_PREFIX, SUBMITTER_ANNOTATION
from . import gateway
from .crds import BlueprintAnchor
from .schemas import (
    BlueprintDeploymentResponse,
    BlueprintDeploymentStatus,
    BlueprintPlatform,
    BlueprintResponse,
)

BLUEPRINT_DEPLOYMENT_ID_LABEL = f"{EAI_APPS_METADATA_PREFIX}/blueprint-deployment-id"
BLUEPRINT_ID_LABEL = f"{EAI_APPS_METADATA_PREFIX}/blueprint-id"
BLUEPRINT_PLATFORM_LABEL = f"{EAI_APPS_METADATA_PREFIX}/blueprint-platform"
BLUEPRINT_ACCESS_URL_ANNOTATION = f"{EAI_APPS_METADATA_PREFIX}/blueprint-access-url"
# Rendering pulls the chart from an OCI registry, so a stalled registry would otherwise hold the
# request open indefinitely.
HELM_RENDER_TIMEOUT_SECONDS = 120
# Each render pulls and unpacks a chart (about 60 MB) inside the API pod, whose memory limit is
# small, so concurrent deploys would otherwise add up to an out-of-memory kill.
_HELM_RENDER_SLOTS = asyncio.Semaphore(4)

# Charts are rendered from a third-party registry and applied with the API's own credentials, so
# only the kinds the catalog's charts need are accepted; anything else could reach beyond the
# project or the blueprint's own workload.
ALLOWED_KINDS = frozenset(
    {
        ("apps/v1", "Deployment"),
        ("gateway.networking.k8s.io/v1", "HTTPRoute"),
        ("v1", "Service"),
        ("v1", "ConfigMap"),
        ("v1", "PersistentVolumeClaim"),
    }
)
_HOST_ACCESS_POD_FIELDS = ("hostNetwork", "hostPID", "hostIPC")


class HelmOciDeployer:
    """Render and apply pinned OCI blueprint charts."""

    async def deploy(
        self,
        *,
        blueprint: BlueprintResponse,
        project: str,
        platform: BlueprintPlatform,
        submitter: str,
    ) -> BlueprintDeploymentResponse:
        deployment_id = uuid4()
        # The release name becomes the chart's fullnameOverride, which charts extend with their own
        # suffixes; a name built from the blueprint id pushes some Service names past the
        # 63-character DNS label limit. The blueprint-id label on the anchor identifies the
        # blueprint instead.
        release_name = _release_name(deployment_id)
        hostname = _blueprint_hostname(deployment_id)
        access_url = f"https://{hostname}/"
        manifest = await _render_chart(
            blueprint=blueprint,
            release_name=release_name,
            namespace=project,
            platform=platform,
        )
        documents = [document for document in yaml.safe_load_all(manifest) if document]
        await _ensure_publishable(documents)
        create = asyncio.ensure_future(
            _create_anchor(
                namespace=project,
                anchor_name=_anchor_name(deployment_id),
                blueprint=blueprint,
                deployment_id=deployment_id,
                platform=platform,
                submitter=submitter,
                access_url=access_url,
            )
        )
        try:
            anchor = await asyncio.shield(create)
        except asyncio.CancelledError:
            # The create keeps running after the cancel and may still succeed; without waiting
            # for it the anchor would be stranded with nobody holding it.
            (created,) = await asyncio.gather(create, return_exceptions=True)
            if isinstance(created, BlueprintAnchor):
                await _withdraw_anchor(project, created)
            raise
        try:
            await _apply_documents(
                documents=documents,
                namespace=project,
                deployment_id=deployment_id,
                submitter=submitter,
                hostname=hostname,
                owner_reference=_owner_reference(anchor),
            )
        except BaseException:
            # Also on cancellation: a client that disconnects mid-apply must not strand resources.
            await _withdraw_anchor(project, anchor)
            raise
        # Readiness is left to get and list: the resources are installed by now, and a failed
        # lookup here would report an error for a deployment that exists.
        return _deployment_response(project, anchor, ready=False)

    async def list(
        self,
        *,
        blueprint: BlueprintResponse,
        project: str,
    ) -> list[BlueprintDeploymentResponse]:
        anchors = await gateway.list_anchors(
            namespace=project,
            # Only anchors carry the blueprint id; the chart's own resources carry the deployment id.
            label_selector=f"{BLUEPRINT_ID_LABEL}={blueprint.id}",
        )
        # Each anchor costs independent cluster reads, so they run together instead of adding up.
        return list(await asyncio.gather(*(_resolve_anchor(project, anchor) for anchor in anchors)))

    async def get(
        self,
        *,
        blueprint: BlueprintResponse,
        project: str,
        deployment_id: UUID,
    ) -> BlueprintDeploymentResponse | None:
        anchor = await _find_anchor(project, blueprint.id, deployment_id)
        if anchor is None:
            return None
        return await _resolve_anchor(project, anchor)

    async def delete(
        self,
        *,
        blueprint_id: str,
        project: str,
        deployment_id: UUID,
    ) -> None:
        # Deleting is how a partial or broken deployment is cleared, so it reads only the anchor
        # and never the Deployments whose readiness the anchor describes. It takes the blueprint
        # id rather than a catalog entry so deployments of a blueprint dropped from the catalog
        # can still be removed.
        anchor = await _find_anchor(project, blueprint_id, deployment_id)
        if anchor is None:
            raise NotFoundException(
                message="Blueprint deployment not found",
                detail=f"No deployment '{deployment_id}' exists for blueprint '{blueprint_id}' in project '{project}'.",
            )
        await gateway.delete_anchor(namespace=project, anchor_name=anchor.metadata.name, uid=anchor.metadata.uid)


def _release_name(deployment_id: UUID) -> str:
    """Helm release name and fullnameOverride; short because charts append suffixes to it."""
    return f"bp-{str(deployment_id)[:8]}"


def _anchor_name(deployment_id: UUID) -> str:
    """Name of the anchor ConfigMap.

    Kept apart from the release name because some charts render a ConfigMap named exactly as the
    release, which would collide with the anchor. The full id keeps it unique within the project.
    """
    return f"blueprint-anchor-{deployment_id}"


async def _find_anchor(project: str, blueprint_id: str, deployment_id: UUID) -> BlueprintAnchor | None:
    """Return the anchor of this deployment, ignoring an unrelated ConfigMap that shares its name."""
    anchor = await gateway.get_anchor(namespace=project, anchor_name=_anchor_name(deployment_id))
    if anchor is None:
        return None
    labels = anchor.metadata.labels
    is_this_deployment = (
        labels.get(BLUEPRINT_DEPLOYMENT_ID_LABEL) == str(deployment_id)
        and labels.get(BLUEPRINT_ID_LABEL) == blueprint_id
    )
    return anchor if is_this_deployment else None


async def _withdraw_anchor(project: str, anchor: BlueprintAnchor) -> None:
    """Delete the anchor of a failed deployment without hiding the failure that led here.

    Shielded so a cancelled request still finishes the cleanup. A cleanup that fails is logged,
    since raising it would replace the original error; the leftover stays pending until deleted.
    """
    try:
        await asyncio.shield(
            gateway.delete_anchor(namespace=project, anchor_name=anchor.metadata.name, uid=anchor.metadata.uid)
        )
    except Exception:
        logger.exception(f"Could not withdraw blueprint deployment {anchor.metadata.name} in {project}")


def _owner_reference(anchor: BlueprintAnchor) -> dict[str, Any]:
    metadata = anchor.metadata
    # Garbage collection needs only the reference. blockOwnerDeletion is left out because setting
    # it makes some clusters require an extra permission on the owner, and deletion here is
    # background propagation, which does not wait for dependents.
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "name": metadata.name,
        "uid": metadata.uid,
        "controller": True,
    }


def _anchor_deployment_id(anchor: BlueprintAnchor) -> UUID:
    return UUID(anchor.metadata.labels[BLUEPRINT_DEPLOYMENT_ID_LABEL])


async def _deployment_ready(namespace: str, deployment_id: UUID) -> bool:
    """Ready once the deployment has Deployments and every one has all replicas available."""
    deployments = await gateway.list_deployments(
        namespace, label_selector=f"{BLUEPRINT_DEPLOYMENT_ID_LABEL}={deployment_id}"
    )
    return bool(deployments) and all(
        (deployment.status.available_replicas or 0) >= deployment.spec.replicas for deployment in deployments
    )


async def _resolve_anchor(namespace: str, anchor: BlueprintAnchor) -> BlueprintDeploymentResponse:
    ready = await _deployment_ready(namespace, _anchor_deployment_id(anchor))
    return _deployment_response(namespace, anchor, ready=ready)


def _deployment_response(namespace: str, anchor: BlueprintAnchor, *, ready: bool) -> BlueprintDeploymentResponse:
    metadata = anchor.metadata
    labels = metadata.labels
    annotations = metadata.annotations
    deployment_id = _anchor_deployment_id(anchor)
    return BlueprintDeploymentResponse(
        id=deployment_id,
        blueprint_id=labels[BLUEPRINT_ID_LABEL],
        project=namespace,
        platform=BlueprintPlatform(labels[BLUEPRINT_PLATFORM_LABEL]),
        status=BlueprintDeploymentStatus.READY if ready else BlueprintDeploymentStatus.PENDING,
        access_url=annotations.get(BLUEPRINT_ACCESS_URL_ANNOTATION),
    )


def _blueprint_hostname(deployment_id: UUID) -> str:
    """Give each deployment its own host under `BLUEPRINTS_DOMAIN`.

    Blueprint web UIs break under a path prefix, so unlike workspaces they cannot share one host.
    A `bp-<id>.<domain>` host needs a one-label wildcard DNS record and certificate for the domain,
    which the operator provides when turning blueprints on. Hosts are unique cluster-wide while a
    short id prefix is unique only within a namespace, so the host carries the full id.
    """
    return f"bp-{deployment_id}.{BLUEPRINTS_DOMAIN}"


async def _create_anchor(
    *,
    namespace: str,
    anchor_name: str,
    blueprint: BlueprintResponse,
    deployment_id: UUID,
    platform: BlueprintPlatform,
    submitter: str,
    access_url: str,
) -> BlueprintAnchor:
    body = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {
            "name": anchor_name,
            "namespace": namespace,
            "labels": {
                BLUEPRINT_DEPLOYMENT_ID_LABEL: str(deployment_id),
                BLUEPRINT_ID_LABEL: blueprint.id,
                BLUEPRINT_PLATFORM_LABEL: platform.value,
            },
            "annotations": {
                SUBMITTER_ANNOTATION: submitter,
                BLUEPRINT_ACCESS_URL_ANNOTATION: access_url,
            },
        },
    }
    return await gateway.create_anchor(namespace, body)


async def _render_chart(
    *,
    blueprint: BlueprintResponse,
    release_name: str,
    namespace: str,
    platform: BlueprintPlatform,
) -> str:
    command = [
        "helm",
        "template",
        release_name,
        blueprint.chart.repository,
        # Hook resources would otherwise be applied as ordinary resources, running install-time
        # jobs at the wrong time and never removing them.
        "--no-hooks",
        "--version",
        blueprint.chart.version,
        "--namespace",
        namespace,
        "--set",
        f"fullnameOverride={release_name}",
        "--set",
        f"global.platform={platform.value}",
        "--set",
        "http_route.enabled=true",
        "--set",
        f"http_route.gateway.name={AIM_GATEWAY_NAME}",
        "--set",
        f"http_route.gateway.namespace={AIM_GATEWAY_NAMESPACE}",
    ]
    async with _HELM_RENDER_SLOTS:
        process = await asyncio.create_subprocess_exec(
            *command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=HELM_RENDER_TIMEOUT_SECONDS)
        except asyncio.CancelledError:
            # A cancelled request (client gone, server shutting down) must not leave helm pulling.
            process.kill()
            await asyncio.shield(process.wait())
            raise
        except TimeoutError:
            process.kill()
            await process.wait()
            raise ExternalServiceError(
                message="Timed out rendering blueprint chart",
                detail=f"helm did not finish within {HELM_RENDER_TIMEOUT_SECONDS} seconds for {blueprint.chart.repository}.",
            ) from None
    if process.returncode:
        # The registry address and paths in helm's message are not for callers.
        logger.error(f"helm template failed for {blueprint.chart.repository}: {stderr.decode()}")
        raise ExternalServiceError(
            message="Failed to render blueprint chart",
            detail=f"helm could not render {blueprint.chart.repository} {blueprint.chart.version}; see the API log.",
        )
    return stdout.decode()


async def _ensure_publishable(documents: list[dict[str, Any]]) -> None:
    """Refuse a chart that cannot be opened or that reaches outside its own workload, before creating anything."""
    for document in documents:
        kind = (document.get("apiVersion"), document.get("kind"))
        if kind not in ALLOWED_KINDS:
            raise InconsistentStateException(
                message="Blueprint chart contains a resource kind that is not allowed",
                detail=f"{kind[1]} ({kind[0]}) is not allowed.",
            )
        if kind == ("apps/v1", "Deployment") and (violation := _pod_template_violation(document)):
            raise InconsistentStateException(
                message="Blueprint chart requests host access that is not allowed",
                detail=f"Deployment/{document['metadata']['name']} uses {violation}.",
            )
    route = next((document for document in documents if document["kind"] == "HTTPRoute"), None)
    if route is None:
        raise InconsistentStateException(
            message="Blueprint chart did not produce an HTTPRoute",
            detail="The deployed blueprint cannot be opened without an HTTPRoute.",
        )
    # Gateway API is an optional install, so its absence is the one missing kind worth a clear
    # error; the other allowed kinds are part of every cluster. One cheap lookup, not one per kind.
    if not await gateway.serves_kind(route["apiVersion"], route["kind"]):
        raise ExternalServiceError(
            message="The cluster does not serve a resource the blueprint chart renders",
            detail=f"{route['kind']} ({route['apiVersion']}) is not available on this cluster.",
        )


def _pod_template_violation(deployment: dict[str, Any]) -> str | None:
    """Name the first host-level access a Deployment's pod template asks for, if any.

    Added capabilities are deliberately not refused: a catalog blueprint needs them for file
    ownership, and they do not give access to the node.
    """
    pod_spec = ((deployment.get("spec") or {}).get("template") or {}).get("spec") or {}
    for field in _HOST_ACCESS_POD_FIELDS:
        if pod_spec.get(field) is True:
            return field
    if any("hostPath" in volume for volume in pod_spec.get("volumes") or []):
        return "a hostPath volume"
    for container in [*(pod_spec.get("containers") or []), *(pod_spec.get("initContainers") or [])]:
        if (container.get("securityContext") or {}).get("privileged") is True:
            return "a privileged container"
    return None


async def _apply_documents(
    *,
    documents: list[dict[str, Any]],
    namespace: str,
    deployment_id: UUID,
    submitter: str,
    hostname: str,
    owner_reference: dict[str, Any],
) -> None:
    for document in documents:
        metadata = document["metadata"]
        metadata["namespace"] = namespace
        metadata.setdefault("labels", {})[BLUEPRINT_DEPLOYMENT_ID_LABEL] = str(deployment_id)
        metadata.setdefault("annotations", {})[SUBMITTER_ANNOTATION] = submitter
        metadata["ownerReferences"] = [owner_reference]
        if document["kind"] == "HTTPRoute":
            spec = document.setdefault("spec", {})
            spec["hostnames"] = [hostname]
            # The chart's release-derived Host match conflicts with the assigned access URL.
            # HTTPRoute hostnames already enforce the host; retain all other match conditions.
            for rule in spec.get("rules", []):
                for match in rule.get("matches", []):
                    if "headers" in match:
                        headers = [header for header in match["headers"] if header["name"].lower() != "host"]
                        if headers:
                            match["headers"] = headers
                        else:
                            del match["headers"]

    await gateway.create_resources(namespace, documents)


_deployer = HelmOciDeployer()


def get_blueprint_deployer() -> HelmOciDeployer:
    """Return the Kubernetes-backed blueprint deployer."""

    return _deployer
