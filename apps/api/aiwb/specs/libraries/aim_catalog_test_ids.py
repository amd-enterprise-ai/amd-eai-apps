# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Stable names for Robot tests dynamically generated from AIM catalog models."""

from __future__ import annotations

AIM_CATALOG_TEST_NAMES_BY_ROLE = {
    "deploy": "Deploy {model}",
    "running_state": "Verify {model} reaches Running state",
    "inference": "Run inference with {model}",
    "metrics": "Verify metrics for {model}",
    "undeploy": "Undeploy {model}",
}
AIM_CATALOG_TEST_NAMES = tuple(AIM_CATALOG_TEST_NAMES_BY_ROLE.values())
AIM_CATALOG_DISCOVERY_TEST_NAME = "AIM catalog discovery"


def aim_catalog_test_id(name: str) -> str:
    """Return the validator-visible ID for a generated AIM catalog test name."""
    return f"Aim Catalog.{name}"
