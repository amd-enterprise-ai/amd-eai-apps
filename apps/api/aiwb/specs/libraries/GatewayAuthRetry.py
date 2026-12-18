# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Python keyword helpers for retrying transient HTTP 401s on AI Gateway inference.

After an API key is bound to an AIM, ``Api key binding should take effect`` waits for
the per-workload ``https`` gateway to accept it, but the separate ``ai-gateway`` Envoy
pods receive their per-model ``SecurityPolicy`` update over their own xDS stream.
Positive AI Gateway inference steps use ``Wait Until Keyword Succeeds`` with these
keywords so explicit HTTP 401 responses are retried while transport errors (such as a
read timeout after inference reached the backend) propagate immediately without retrying.
"""

from __future__ import annotations

from typing import Any

from robot.api.deco import keyword, library
from robot.libraries.BuiltIn import BuiltIn


@library(scope="GLOBAL", auto_keywords=False)
class GatewayAuthRetry:
    """Separates retryable HTTP 401s from non-retryable transport errors for Robot."""

    @keyword("Attempt Authorized AI Gateway Request")
    def attempt_authorized_request(self, keyword_name: str, *args: Any, **kwargs: Any) -> tuple[Any, Exception | None]:
        """Run ``keyword_name`` once; raise on HTTP 401 so Robot retries, capture transport errors."""
        forwarded = (*args, *(f"{name}={value}" for name, value in kwargs.items()))
        try:
            response = BuiltIn().run_keyword(keyword_name, *forwarded)
        except Exception as error:  # noqa: BLE001 — return any transport/keyword error so WUKs stops
            return (None, error)

        if response.status_code == 401:
            raise AssertionError(f"AI Gateway has not accepted the bound API key yet (got 401: {response.text})")
        return (response, None)

    @keyword("Unwrap Authorized AI Gateway Response")
    def unwrap_authorized_response(self, result: tuple[Any, Exception | None]) -> Any:
        """Re-raise a captured transport error or return the HTTP response."""
        response, error = result
        if error is not None:
            raise error
        return response
