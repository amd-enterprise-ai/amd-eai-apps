# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Robot Framework library for asserting on API key responses."""

from datetime import datetime

from robot.api.deco import keyword

# An expiry this close to creation means the TTL was dropped and the creation time reported instead.
_MIN_TTL_SECONDS = 60


@keyword("Api Key Expiry Should Reflect Its TTL")
def api_key_expiry_should_reflect_its_ttl(created: dict, details: dict) -> None:
    """Assert the created key expires a TTL after creation and its details report that same expiry.

    ``created`` is the create response body; ``details`` is the key read back, as the edit view does.
    """
    if not created.get("expiresAt"):
        raise AssertionError("Created API key has no expiresAt")
    expires = datetime.fromisoformat(created["expiresAt"])
    ttl = (expires - datetime.fromisoformat(created["createdAt"])).total_seconds()
    if ttl < _MIN_TTL_SECONDS:
        raise AssertionError(
            f"expiresAt {created['expiresAt']} is only {ttl:.0f}s after createdAt {created['createdAt']}; "
            "the TTL was not applied"
        )
    if not details.get("expiresAt") or datetime.fromisoformat(details["expiresAt"]) != expires:
        raise AssertionError(
            f"API key details report expiresAt {details.get('expiresAt')}, but creation reported {created['expiresAt']}"
        )
