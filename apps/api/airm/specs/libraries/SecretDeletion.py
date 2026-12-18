# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Secret deletion assertions for Robot Framework E2E keywords."""

from typing import Any

from robot.api import logger
from robot.api.deco import keyword


@keyword("Assert Secret Deleting Or Gone")
def assert_secret_deleting_or_gone(secret_id: str, response: Any) -> None:
    """Pass when the secret is absent (404) or reports Deleting; raise otherwise so a caller can retry."""
    if response.status_code == 404:
        logger.info(f"Secret {secret_id} already deleted (not found)")
        return
    if response.status_code != 200:
        raise AssertionError(f"Unexpected response status for secret {secret_id}: {response.status_code}")
    status = response.json().get("status")
    if status != "Deleting":
        raise AssertionError(f"Expected secret status to be Deleting, but got {status}")
    logger.info(f"Secret {secret_id} status: {status} (will be fully deleted soon)")
