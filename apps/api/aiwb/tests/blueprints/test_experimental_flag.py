# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Blueprints are an experimental install-time switch: off unless enabled, and off serves nothing."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.config import _env_flag

API_ROOT = Path(__file__).resolve().parents[2]


def _blueprint_paths(blueprints_enabled: str | None) -> list[str]:
    """Paths the app registers when started with the given environment.

    Routers are mounted when the module is imported, so the switch can only be observed in a
    process that starts with it set.
    """
    env = {**os.environ}
    env.pop("BLUEPRINTS_EXPERIMENTAL_ENABLED", None)
    if blueprints_enabled is not None:
        env["BLUEPRINTS_EXPERIMENTAL_ENABLED"] = blueprints_enabled
    script = "import json; from app import app; print(json.dumps(sorted(app.openapi()['paths'])))"
    result = subprocess.run(
        [sys.executable, "-c", script], cwd=API_ROOT, env=env, capture_output=True, text=True, check=True
    )
    paths = json.loads(result.stdout.strip().splitlines()[-1])
    return [path for path in paths if "/blueprints" in path]


def test_no_blueprint_endpoint_is_served_by_default() -> None:
    assert _blueprint_paths(None) == []


def test_no_blueprint_endpoint_is_served_when_blueprints_are_off() -> None:
    assert _blueprint_paths("false") == []


def test_blueprint_endpoints_are_served_when_blueprints_are_on() -> None:
    assert _blueprint_paths("true")


@pytest.mark.parametrize(("value", "expected"), [(None, False), ("true", True), ("FALSE", False)])
def test_a_switch_that_defaults_off_reads_unset_as_off(
    monkeypatch: pytest.MonkeyPatch, value: str | None, expected: bool
) -> None:
    if value is None:
        monkeypatch.delenv("SOME_SWITCH", raising=False)
    else:
        monkeypatch.setenv("SOME_SWITCH", value)

    assert _env_flag("SOME_SWITCH", default=False) is expected


@pytest.mark.parametrize("value", ["1", "yes", "on", ""])
def test_a_switch_that_defaults_off_fails_on_a_value_it_does_not_recognise(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("SOME_SWITCH", value)

    with pytest.raises(ValueError, match="SOME_SWITCH"):
        _env_flag("SOME_SWITCH", default=False)


def test_the_api_refuses_to_start_with_blueprints_on_and_no_domain() -> None:
    env = {**os.environ, "BLUEPRINTS_EXPERIMENTAL_ENABLED": "true"}
    env.pop("BLUEPRINTS_DOMAIN", None)

    result = subprocess.run(
        [sys.executable, "-c", "import app.config"], cwd=API_ROOT, env=env, capture_output=True, text=True, check=False
    )

    assert result.returncode != 0
    assert "BLUEPRINTS_DOMAIN" in result.stderr


def test_the_api_starts_without_a_domain_when_blueprints_are_off() -> None:
    env = {**os.environ, "BLUEPRINTS_EXPERIMENTAL_ENABLED": "false"}
    env.pop("BLUEPRINTS_DOMAIN", None)

    subprocess.run([sys.executable, "-c", "import app.config"], cwd=API_ROOT, env=env, check=True)


def _import_config_with_domain(domain: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "BLUEPRINTS_EXPERIMENTAL_ENABLED": "true", "BLUEPRINTS_DOMAIN": domain}
    return subprocess.run(
        [sys.executable, "-c", "import app.config"], cwd=API_ROOT, env=env, capture_output=True, text=True, check=False
    )


@pytest.mark.parametrize(
    "domain",
    [
        "https://apps.example.com",
        "apps.example.com/",
        "apps.example.com:8443",
        "apps.example.com/path",
        "Apps.Example.com",
    ],
)
def test_the_api_refuses_to_start_with_a_blueprints_domain_that_is_not_a_bare_dns_name(domain: str) -> None:
    result = _import_config_with_domain(domain)

    assert result.returncode != 0
    assert "BLUEPRINTS_DOMAIN must be a bare DNS name" in result.stderr


@pytest.mark.parametrize("domain", ["apps.example.com", "blueprints-1.example.com", "example"])
def test_the_api_starts_with_a_bare_blueprints_domain(domain: str) -> None:
    assert _import_config_with_domain(domain).returncode == 0


def test_the_api_refuses_to_start_with_a_blueprints_domain_too_long_for_a_host() -> None:
    longest = ".".join(["a" * 63, "b" * 63, "c" * 63, "d" * 21])

    assert len(longest) == 213
    assert _import_config_with_domain(longest).returncode == 0
    result = _import_config_with_domain(longest + "d")
    assert result.returncode != 0
    assert "BLUEPRINTS_DOMAIN must be at most 213 characters" in result.stderr
