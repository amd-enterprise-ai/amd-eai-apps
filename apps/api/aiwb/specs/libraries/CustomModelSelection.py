# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Selection and policy decisions for the custom-model and secret E2E keywords.

Pure functions over data the Robot resources fetch, so each branch can be unit tested without a
cluster. The resources keep fetching, deleting and TEST-scoped state.
"""

from typing import Any

from robot.api.deco import keyword

_DISPLAY_NAME_ANNOTATION = "aiwb.apps.eai.amd.com/model-display-name"
_CANONICAL_REPO_ANNOTATION = "aiwb.apps.eai.amd.com/canonical-repo-id"
_CATALOG_DEPENDENT_TAG = "needs-aim-images"


@keyword("Select Custom Model For Source")
def select_custom_model_for_source(
    models: list[dict[str, Any]], source: str, onboarded_display_name: str = ""
) -> dict[str, Any] | None:
    """The custom AIMModel onboarded from ``source``, or None when there is none.

    Suites share one namespace in CI, so another suite's model of the same source can exist.
    With ``onboarded_display_name`` only the model carrying that display name qualifies; without
    one (an onboard that recorded no name) the most recently created match wins.
    """
    newest = None
    for model in models:
        metadata = model.get("metadata", {})
        annotations = metadata.get("annotations") or {}
        if onboarded_display_name and annotations.get(_DISPLAY_NAME_ANNOTATION, "") != onboarded_display_name:
            continue
        if annotations.get(_CANONICAL_REPO_ANNOTATION, "") != source:
            continue
        if newest is None or metadata.get("creationTimestamp", "") > newest["metadata"].get("creationTimestamp", ""):
            newest = model
    return newest


@keyword("Secret Names With Display Name")
def secret_names_with_display_name(secrets: list[dict[str, Any]], display_name: str) -> list[str]:
    """Kubernetes names of the secrets whose display name equals ``display_name`` exactly."""
    return [s["metadata"]["name"] for s in secrets if s.get("displayName") == display_name]


@keyword("Id Of Service Named")
def id_of_service_named(services: list[dict[str, Any]], service_name: str) -> str:
    """Workbench id of the listed AIMService whose resource name is ``service_name``.

    Fails while the service is not listed yet, so callers can poll it.
    """
    for service in services:
        if service.get("metadata", {}).get("name") == service_name:
            return service["id"]
    raise AssertionError(f"No deployment named {service_name} is listed yet")


@keyword("Onboard Image Resolution Step")
def onboard_image_resolution_step(resolved: bool, catalog_missing_error: str, test_tags: list[str]) -> str:
    """What the onboard-image resolver does next: done, discover, fail or keep_default.

    A resolved image is final. An unresolved one is discovered once per suite; when discovery
    found no catalog (``catalog_missing_error``) that outcome is remembered, and scenarios
    tagged ``needs-aim-images`` fail with it every time while the others keep the default image.
    """
    if resolved:
        return "done"
    if not catalog_missing_error:
        return "discover"
    if _CATALOG_DEPENDENT_TAG in test_tags:
        return "fail"
    return "keep_default"
