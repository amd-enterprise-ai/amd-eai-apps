# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Direct unit tests for GatewayAuthRetry."""

from __future__ import annotations

import pathlib
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

LIBRARIES_DIR = str(pathlib.Path(__file__).resolve().parent / "libraries")
if LIBRARIES_DIR not in sys.path:
    sys.path.insert(0, LIBRARIES_DIR)

from GatewayAuthRetry import GatewayAuthRetry  # noqa: E402


def _response(status_code: int, text: str = "") -> SimpleNamespace:
    return SimpleNamespace(status_code=status_code, text=text)


def test_200_returns_response_on_first_attempt():
    lib = GatewayAuthRetry()
    ok = _response(200, '{"choices": []}')
    builtin = MagicMock(spec=["run_keyword"])
    builtin.run_keyword.return_value = ok

    with patch("GatewayAuthRetry.BuiltIn", return_value=builtin):
        result = lib.attempt_authorized_request(
            "Send Chat Completion To AI Gateway",
            "https://ai.example.com",
            "model-1",
            api_key="key-1",
            backend="aim-1",
            expected_status="any",
        )

    assert lib.unwrap_authorized_response(result) is ok
    builtin.run_keyword.assert_called_once_with(
        "Send Chat Completion To AI Gateway",
        "https://ai.example.com",
        "model-1",
        "api_key=key-1",
        "backend=aim-1",
        "expected_status=any",
    )


def test_401_raises_for_retry_then_succeeds_on_200():
    lib = GatewayAuthRetry()
    ok = _response(200, '{"choices": []}')
    builtin = MagicMock(spec=["run_keyword"])
    builtin.run_keyword.side_effect = [
        _response(401, "Client authentication failed."),
        ok,
    ]

    with patch("GatewayAuthRetry.BuiltIn", return_value=builtin):
        with pytest.raises(AssertionError, match="got 401: Client authentication failed."):
            lib.attempt_authorized_request("Send Chat Completion To AI Gateway", "https://ai.example.com")

        result = lib.attempt_authorized_request("Send Chat Completion To AI Gateway", "https://ai.example.com")

    assert lib.unwrap_authorized_response(result) is ok
    assert builtin.run_keyword.call_count == 2


def test_persistent_401_keeps_raising_assertion_error():
    lib = GatewayAuthRetry()
    builtin = MagicMock(spec=["run_keyword"])
    builtin.run_keyword.return_value = _response(401, "Client authentication failed.")

    with patch("GatewayAuthRetry.BuiltIn", return_value=builtin):
        for _ in range(3):
            with pytest.raises(AssertionError, match="got 401: Client authentication failed."):
                lib.attempt_authorized_request("Send Chat Completion To AI Gateway", "https://ai.example.com")

    assert builtin.run_keyword.call_count == 3


def test_non_401_http_error_returns_immediately_without_retrying():
    lib = GatewayAuthRetry()
    server_error = _response(500, "Internal Server Error")
    builtin = MagicMock(spec=["run_keyword"])
    builtin.run_keyword.return_value = server_error

    with patch("GatewayAuthRetry.BuiltIn", return_value=builtin):
        result = lib.attempt_authorized_request("Send Chat Completion To AI Gateway", "https://ai.example.com")

    assert lib.unwrap_authorized_response(result) is server_error
    assert builtin.run_keyword.call_count == 1


def test_transport_error_is_captured_and_reraised_on_unwrap():
    lib = GatewayAuthRetry()
    timeout_err = TimeoutError("read timed out")
    builtin = MagicMock(spec=["run_keyword"])
    builtin.run_keyword.side_effect = timeout_err

    with patch("GatewayAuthRetry.BuiltIn", return_value=builtin):
        result = lib.attempt_authorized_request("Send Chat Completion To AI Gateway", "https://ai.example.com")

    assert result == (None, timeout_err)
    with pytest.raises(TimeoutError, match="read timed out"):
        lib.unwrap_authorized_response(result)
    assert builtin.run_keyword.call_count == 1
