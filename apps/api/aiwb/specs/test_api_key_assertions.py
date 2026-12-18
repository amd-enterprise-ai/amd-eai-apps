# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Tests for the API key expiry assertion."""

import pytest
from ApiKeyAssertions import api_key_expiry_should_reflect_its_ttl

CREATED_AT = "2026-01-01T12:00:00.123456Z"
EXPIRES_AT = "2026-01-01T13:00:00.123456Z"


def _created(expires_at: str | None = EXPIRES_AT) -> dict:
    return {"createdAt": CREATED_AT, "expiresAt": expires_at}


def test_ttl_applied_and_details_match_passes():
    api_key_expiry_should_reflect_its_ttl(_created(), {"expiresAt": EXPIRES_AT})


def test_details_in_another_offset_for_the_same_instant_passes():
    api_key_expiry_should_reflect_its_ttl(_created(), {"expiresAt": "2026-01-01T14:00:00.123456+01:00"})


def test_expiry_equal_to_creation_fails():
    with pytest.raises(AssertionError, match="TTL was not applied"):
        api_key_expiry_should_reflect_its_ttl(_created(CREATED_AT), {"expiresAt": CREATED_AT})


def test_missing_expiry_fails():
    with pytest.raises(AssertionError, match="no expiresAt"):
        api_key_expiry_should_reflect_its_ttl(_created(None), {"expiresAt": None})


def test_details_reporting_a_different_expiry_fails():
    with pytest.raises(AssertionError, match="creation reported"):
        api_key_expiry_should_reflect_its_ttl(_created(), {"expiresAt": CREATED_AT})
