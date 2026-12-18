# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Edits to a downloaded profile file, as text in and text out.

The file is treated as opaque YAML from the platform's public contract: nothing here knows how
the backend reads it, only which keys a user would change by hand.
"""

from __future__ import annotations

import json
from typing import Any

import yaml
from robot.api.deco import keyword

_OVERLAY_SERVICE_ANNOTATION = "aim.eai.amd.com/overlay-service"

# Precisions a user could swap to; the first that differs from the file's own is used, so the
# edit is always a real change whatever the catalog profile starts with.
_PRECISIONS = ("bf16", "fp8")


def _load(profile_yaml: str) -> dict[str, Any]:
    document = yaml.safe_load(profile_yaml)
    if not isinstance(document, dict):
        raise TypeError(f"Downloaded profile is not a YAML mapping: {profile_yaml!r}")
    return document


def _dump(document: dict[str, Any]) -> str:
    return yaml.safe_dump(document, sort_keys=False)


@keyword("Profile Yaml With Accelerator Model")
def profile_yaml_with_accelerator_model(profile_yaml: str, accelerator_model: str) -> str:
    document = _load(profile_yaml)
    document.setdefault("metadata", {})["accelerator_model"] = accelerator_model
    return _dump(document)


@keyword("Profile Yaml With Container Env")
def profile_yaml_with_container_env(profile_yaml: str, name: str, value: str) -> str:
    document = _load(profile_yaml)
    document.setdefault("container_env", {})[name] = value
    return _dump(document)


@keyword("Profile Yaml With Secret Container Env")
def profile_yaml_with_secret_container_env(profile_yaml: str, name: str, secret_name: str, secret_key: str) -> str:
    document = _load(profile_yaml)
    document.setdefault("container_env", {})[name] = {
        "valueFrom": {"secretKeyRef": {"name": secret_name, "key": secret_key}}
    }
    return _dump(document)


@keyword("Profile Yaml With Resource Requests")
def profile_yaml_with_resource_requests(profile_yaml: str, cpu: str, memory: str) -> str:
    document = _load(profile_yaml)
    document.setdefault("resources", {}).setdefault("requests", {}).update({"cpu": cpu, "memory": memory})
    return _dump(document)


@keyword("Profile Yaml With Different Precision")
def profile_yaml_with_different_precision(profile_yaml: str) -> str:
    document = _load(profile_yaml)
    metadata = document.setdefault("metadata", {})
    metadata["precision"] = next(p for p in _PRECISIONS if p != metadata.get("precision"))
    return _dump(document)


@keyword("Profile Yaml With Other Aim Id")
def profile_yaml_with_other_aim_id(profile_yaml: str) -> str:
    document = _load(profile_yaml)
    if not document.get("aim_id"):
        # Without a model of its own the file has nothing to disagree with, so the refusal under test
        # could not happen; failing here names the real cause instead of a created deployment.
        raise AssertionError(f"Downloaded profile states no aim_id to change: {profile_yaml!r}")
    document["aim_id"] = f"example/not-{document['aim_id']}"
    return _dump(document)


@keyword("Profile Yaml With Engine Arg")
def profile_yaml_with_engine_arg(profile_yaml: str, name: str, value: str) -> str:
    """Sets an engine flag to the text given, quoted the way a hand edit of the file could."""
    document = _load(profile_yaml)
    engine_args = document.setdefault("engine_args", {})
    # The file may already spell the flag another way (underscores, leading dashes); a second
    # spelling beside it would be refused for that, not for the value under test.
    for existing in [key for key in engine_args if _flag(key) == _flag(name)]:
        del engine_args[existing]
    engine_args[name] = value
    return _dump(document)


@keyword("Profile Yaml With Accelerator Count")
def profile_yaml_with_accelerator_count(profile_yaml: str, count: int) -> str:
    document = _load(profile_yaml)
    document.setdefault("metadata", {})["accelerator_count"] = int(count)
    return _dump(document)


@keyword("Profile Yaml Should Not Set Engine Arg")
def profile_yaml_should_not_set_engine_arg(profile_yaml: str, name: str) -> None:
    flag = _flag(name)
    present = [key for key in _load(profile_yaml).get("engine_args") or {} if _flag(key) == flag]
    if present:
        raise AssertionError(f"Profile should not set {name}, but has {present}:\n{profile_yaml}")


def _flag(name: object) -> str:
    return str(name).lstrip("-").replace("_", "-")


@keyword("Derived Profile Accelerator Model")
def derived_profile_accelerator_model(profiles_json: str, service_name: str) -> str:
    """The accelerator model of the profile the engine derived for one deployment.

    The engine records which deployment a derived profile belongs to in an annotation. A deployment
    whose accelerator no node has never resolves its profile, so reading the derived profile is the
    only way to see what it targets.
    """
    for item in json.loads(profiles_json).get("items", []):
        annotations = item.get("metadata", {}).get("annotations") or {}
        if annotations.get(_OVERLAY_SERVICE_ANNOTATION) == service_name:
            return str(item.get("spec", {}).get("acceleratorModel", ""))
    raise AssertionError(f"No profile derived for deployment {service_name} yet")


@keyword("Profile Yaml Settings Should Match")
def profile_yaml_settings_should_match(expected_yaml: str, actual_yaml: str) -> None:
    expected, actual = _load(expected_yaml), _load(actual_yaml)
    if expected != actual:
        raise AssertionError(f"Profile settings differ.\nExpected:\n{_dump(expected)}\nActual:\n{_dump(actual)}")


@keyword("Profile Yaml Should Set Container Env")
def profile_yaml_should_set_container_env(profile_yaml: str, name: str, value: str) -> None:
    actual = (_load(profile_yaml).get("container_env") or {}).get(name)
    if actual != value:
        raise AssertionError(f"Profile should set container_env {name}={value!r}, has {actual!r}:\n{profile_yaml}")


@keyword("Profile Yaml Should Be Based On Profile")
def profile_yaml_should_be_based_on_profile(profile_yaml: str, profile_name: str) -> None:
    document = _load(profile_yaml)
    base = (document.get("metadata") or {}).get("base_profile")
    if base != profile_name:
        raise AssertionError(f"Profile should be based on {profile_name!r}, is based on {base!r}:\n{profile_yaml}")
    if not document.get("aim_id"):
        raise AssertionError(f"Profile should name its model with aim_id:\n{profile_yaml}")
    if not any(document.get(key) for key in ("engine_args", "env_vars", "container_env", "features")):
        raise AssertionError(f"Profile should carry serving settings:\n{profile_yaml}")


@keyword("Profile Content Of Export Response")
def profile_content_of_export_response(response: Any) -> str:
    """The YAML text an export endpoint returned."""
    return response.json()["content"]


@keyword("Deployment Count Of List Response")
def deployment_count_of_list_response(response: Any) -> int:
    return len(response.json()["data"])


@keyword("Accepted Deployment Id")
def accepted_deployment_id(response: Any) -> str | None:
    """The id of the deployment a deploy response created, or None when the request was refused."""
    return response.json()["id"] if response.status_code == 202 else None
