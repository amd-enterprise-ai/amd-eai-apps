# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

import asyncio
import json
from typing import Any

from kubernetes.client import V1DeleteOptions, V1Preconditions
from kubernetes.client.exceptions import ApiException
from kubernetes.dynamic.exceptions import ResourceNotFoundError
from loguru import logger

from api_common.exceptions import ExternalServiceError

from ..dispatch.kube_client import get_dynamic_client
from .crds import BlueprintAnchor, BlueprintWorkload


async def _configmap_api() -> Any:
    dynamic_client = await asyncio.to_thread(get_dynamic_client)
    return await asyncio.to_thread(dynamic_client.resources.get, api_version="v1", kind="ConfigMap")


async def create_anchor(namespace: str, body: dict[str, Any]) -> BlueprintAnchor:
    configmap_api = await _configmap_api()
    try:
        created = await asyncio.to_thread(configmap_api.create, body=body, namespace=namespace)
    except ApiException as error:
        raise _cluster_error("Failed to create blueprint deployment anchor", error) from error
    return BlueprintAnchor.model_validate(_resource_to_dict(created))


async def get_anchor(namespace: str, anchor_name: str) -> BlueprintAnchor | None:
    configmap_api = await _configmap_api()
    try:
        anchor = await asyncio.to_thread(configmap_api.get, name=anchor_name, namespace=namespace)
    except ApiException as error:
        if error.status == 404:
            return None
        raise _cluster_error(f"Failed to read blueprint deployment anchor {anchor_name}", error) from error
    return BlueprintAnchor.model_validate(_resource_to_dict(anchor))


async def list_anchors(namespace: str, label_selector: str) -> list[BlueprintAnchor]:
    configmap_api = await _configmap_api()
    try:
        result = await asyncio.to_thread(
            configmap_api.get,
            namespace=namespace,
            label_selector=label_selector,
        )
    except ApiException as error:
        raise _cluster_error("Failed to list blueprint deployment anchors", error) from error
    return [BlueprintAnchor.model_validate(_resource_to_dict(item)) for item in result.items or []]


async def delete_anchor(namespace: str, anchor_name: str, uid: str) -> None:
    configmap_api = await _configmap_api()
    try:
        await asyncio.to_thread(
            configmap_api.delete,
            name=anchor_name,
            namespace=namespace,
            body=V1DeleteOptions(propagation_policy="Background", preconditions=V1Preconditions(uid=uid)),
        )
    except ApiException as error:
        # A failed UID precondition means the observed owner is gone and a replacement must survive.
        if error.status in (404, 409):
            return
        raise _cluster_error(f"Failed to delete blueprint deployment anchor {anchor_name}", error) from error


def _cluster_error(message: str, error: ApiException) -> ExternalServiceError:
    """Surface why the cluster refused a request instead of a generic server error.

    The Kubernetes status message names the missing permission or the rejected field, which is
    what whoever installs the platform needs; without it the failure reads as an opaque 500.
    """
    reason = error.reason or "Kubernetes API request failed"
    try:
        reason = json.loads(error.body)["message"]
    except (TypeError, ValueError, KeyError):
        pass
    return ExternalServiceError(message=message, detail=f"{error.status}: {reason}")


def _resource_to_dict(resource: Any) -> dict[str, Any]:
    if isinstance(resource, dict):
        return resource
    if hasattr(resource, "to_dict"):
        return resource.to_dict()
    raise TypeError("Unexpected Kubernetes resource type")


async def list_deployments(namespace: str, label_selector: str) -> list[BlueprintWorkload]:
    dynamic_client = await asyncio.to_thread(get_dynamic_client)
    deployment_api = await asyncio.to_thread(
        dynamic_client.resources.get,
        api_version="apps/v1",
        kind="Deployment",
    )
    try:
        result = await asyncio.to_thread(
            deployment_api.get,
            namespace=namespace,
            label_selector=label_selector,
        )
    except ApiException as error:
        raise _cluster_error("Failed to list blueprint Deployments", error) from error
    return [BlueprintWorkload.model_validate(_resource_to_dict(item)) for item in result.items or []]


async def serves_kind(api_version: str, kind: str) -> bool:
    """Whether the cluster serves `kind`, such as when an optional CRD is not installed."""
    dynamic_client = await asyncio.to_thread(get_dynamic_client)
    try:
        await asyncio.to_thread(dynamic_client.resources.get, api_version=api_version, kind=kind)
    except ResourceNotFoundError:
        return False
    return True


async def create_resources(namespace: str, documents: list[dict[str, Any]]) -> None:
    dynamic_client = await asyncio.to_thread(get_dynamic_client)
    for document in documents:
        kind = document["kind"]
        name = document["metadata"]["name"]
        api_resource = await asyncio.to_thread(
            dynamic_client.resources.get,
            api_version=document["apiVersion"],
            kind=kind,
        )
        try:
            await asyncio.to_thread(
                api_resource.create,
                body=document,
                namespace=namespace,
            )
            logger.debug(f"Created blueprint resource {kind}/{name}")
        except ApiException as error:
            raise _cluster_error(f"Failed to create blueprint resource {kind}/{name}", error) from error
