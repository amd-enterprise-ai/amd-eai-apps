# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""API-key management is an install-time switch: off, the API serves no key endpoints."""

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app import init_services  # type: ignore[attr-defined]
from app.config import _env_flag

API_ROOT = Path(__file__).resolve().parents[2]


def _api_key_paths(management_enabled: str | None) -> list[str]:
    """Paths the app registers when started with the given environment.

    Routers are mounted when the module is imported, so the switch can only be observed in a
    process that starts with it set.
    """
    env = {**os.environ}
    env.pop("API_KEYS_MANAGEMENT_ENABLED", None)
    if management_enabled is not None:
        env["API_KEYS_MANAGEMENT_ENABLED"] = management_enabled
    script = "import json; from app import app; print(json.dumps(sorted(app.openapi()['paths'])))"
    result = subprocess.run(
        [sys.executable, "-c", script], cwd=API_ROOT, env=env, capture_output=True, text=True, check=True
    )
    paths = json.loads(result.stdout.strip().splitlines()[-1])
    return [path for path in paths if "api-keys" in path]


def test_api_key_endpoints_are_served_by_default() -> None:
    assert _api_key_paths(None)


def test_no_api_key_endpoint_is_served_when_management_is_off() -> None:
    assert _api_key_paths("false") == []


@pytest.mark.parametrize(("value", "expected"), [(None, True), ("true", True), (" True ", True), ("FALSE", False)])
def test_a_switch_reads_true_and_false_in_any_case(
    monkeypatch: pytest.MonkeyPatch, value: str | None, expected: bool
) -> None:
    if value is None:
        monkeypatch.delenv("SOME_SWITCH", raising=False)
    else:
        monkeypatch.setenv("SOME_SWITCH", value)

    assert _env_flag("SOME_SWITCH") is expected


@pytest.mark.parametrize("value", ["0", "no", "off", "flase", ""])
def test_a_switch_fails_on_a_value_it_does_not_recognise(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("SOME_SWITCH", value)

    with pytest.raises(ValueError, match="SOME_SWITCH"):
        _env_flag("SOME_SWITCH")


@pytest.mark.asyncio
@pytest.mark.parametrize("management_enabled", [True, False])
async def test_the_store_is_only_contacted_when_management_is_on(management_enabled: bool) -> None:
    app_state = SimpleNamespace()
    store = MagicMock()

    with (
        patch("app.API_KEYS_MANAGEMENT_ENABLED", management_enabled),
        patch("app.init_minio_client", MagicMock()),
        patch("app.load_k8s_config", AsyncMock()),
        patch("app.init_kube_client", AsyncMock()),
        patch("app.init_prometheus_client", MagicMock()),
        patch("app.init_loki_client", MagicMock()),
        patch("app.bind_orphan_clients", MagicMock()),
        patch("app.init_openbao_client", return_value=store) as init_store,
    ):
        await init_services(app_state)  # type: ignore[arg-type]

    assert init_store.called is management_enabled
    assert app_state.openbao_client is (store if management_enabled else None)
