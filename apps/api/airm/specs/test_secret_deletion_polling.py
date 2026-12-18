# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Guards the assigned-secret deletion assertion against a reconciliation race."""

from __future__ import annotations

import importlib.util
import pathlib
import sys
from types import SimpleNamespace

import pytest

_SPECS = pathlib.Path(__file__).resolve().parent
RESOURCE = _SPECS / "resources" / "airm_secrets.resource"

_SPEC = importlib.util.spec_from_file_location("SecretDeletion", _SPECS / "libraries" / "SecretDeletion.py")
assert _SPEC is not None and _SPEC.loader is not None
secret_deletion = importlib.util.module_from_spec(_SPEC)
sys.modules.setdefault("SecretDeletion", secret_deletion)
_SPEC.loader.exec_module(secret_deletion)


def _keyword_block(text: str, name: str) -> str:
    lines = text.splitlines()
    start = lines.index(name)
    end = next((i for i in range(start + 1, len(lines)) if lines[i] and not lines[i][0].isspace()), len(lines))
    return "\n".join(lines[start:end])


def _response(status_code: int, body: dict | None = None) -> SimpleNamespace:
    return SimpleNamespace(status_code=status_code, json=lambda: body or {})


def test_secret_deleting_status_is_polled() -> None:
    """The controller leaves Synced asynchronously, so one immediate GET is a race."""
    block = _keyword_block(RESOURCE.read_text(), "Secret should be deleted or deleting")

    assert "Wait Until Keyword Succeeds    2 min    2 sec" in block
    assert "Secret status should be Deleting or gone" in block
    assert "Get secret" not in block, "the public keyword must poll through the one-attempt helper"


def test_polling_attempt_fetches_secret_and_delegates_to_python_keyword() -> None:
    block = _keyword_block(RESOURCE.read_text(), "Secret status should be Deleting or gone")

    assert "Get secret    ${TEST_SECRET_ID}    expected_status=any" in block
    assert "Assert Secret Deleting Or Gone    ${TEST_SECRET_ID}    ${secret_response}" in block
    assert "IF" not in block, "response branching belongs in the Python library"


def test_secret_deleting_or_gone_accepts_deleting() -> None:
    secret_deletion.assert_secret_deleting_or_gone("s1", _response(200, {"status": "Deleting"}))


def test_secret_deleting_or_gone_accepts_not_found() -> None:
    secret_deletion.assert_secret_deleting_or_gone("s1", _response(404))


@pytest.mark.parametrize("status", ["Synced", "Unassigned", "SyncedError", None])
def test_secret_deleting_or_gone_rejects_other_status_so_the_poll_retries(status: str | None) -> None:
    with pytest.raises(AssertionError, match="Expected secret status to be Deleting"):
        secret_deletion.assert_secret_deleting_or_gone("s1", _response(200, {"status": status}))


def test_secret_deleting_or_gone_rejects_unexpected_http_status() -> None:
    with pytest.raises(AssertionError, match="Unexpected response status"):
        secret_deletion.assert_secret_deleting_or_gone("s1", _response(500))
