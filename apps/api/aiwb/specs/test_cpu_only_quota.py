# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Tests for sizing the CPU-only quota from the cluster's free CPU."""

import re
import sys
from pathlib import Path

import pytest

SPECS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SPECS_DIR / "libraries"))

import CpuOnlyQuota  # noqa: E402

AIMS_RESOURCE = SPECS_DIR / "resources" / "aiwb_aims.resource"


def _cluster(available: int, allocated: int) -> dict:
    return {
        "availableResources": {"cpuMilliCores": available},
        "allocatedResources": {"cpuMilliCores": allocated},
    }


def test_footprint_within_free_cpu_is_requested_unchanged():
    assert CpuOnlyQuota.size_cpu_only_quota_millicores(188_000, 400_000) == 188_000


def test_footprint_equal_to_free_cpu_is_requested():
    assert CpuOnlyQuota.size_cpu_only_quota_millicores(188_000, 188_000) == 188_000


def test_free_cpu_below_footprint_fails_naming_both_numbers_and_the_shortfall():
    with pytest.raises(AssertionError) as error:
        CpuOnlyQuota.size_cpu_only_quota_millicores(188_000, 20_000)
    message = str(error.value)
    assert "188000" in message and "20000" in message and "168000" in message


def test_exhausted_cluster_reports_zero_free_not_a_negative_number():
    with pytest.raises(AssertionError, match=r"only 0 millicores"):
        CpuOnlyQuota.size_cpu_only_quota_millicores(188_000, -5_000)


def test_free_cpu_is_available_minus_allocated_plus_the_projects_own_quota():
    cluster = _cluster(available=160_000, allocated=160_000)
    assert CpuOnlyQuota.free_cluster_cpu_millicores(cluster) == 0
    assert CpuOnlyQuota.free_cluster_cpu_millicores(cluster, current_quota_cpu_millicores=4_000) == 4_000


def test_int_test_shaped_cluster_cannot_hold_the_old_fixed_200_core_request():
    free = CpuOnlyQuota.free_cluster_cpu_millicores(_cluster(160_000, 159_000))
    with pytest.raises(AssertionError, match="shortfall"):
        CpuOnlyQuota.size_cpu_only_quota_millicores(200_000, free)


def test_non_integer_cluster_resources_are_rejected():
    with pytest.raises(TypeError):
        CpuOnlyQuota.free_cluster_cpu_millicores({"availableResources": {}, "allocatedResources": {}})


def test_cpu_only_step_sizes_from_the_cluster_not_a_fixed_request():
    text = AIMS_RESOURCE.read_text()
    block = re.search(r"^The project has CPU-only quota available\n(.*?)(?=^\S)", text, re.MULTILINE | re.DOTALL).group(
        1
    )
    assert "Size CPU Only Quota Millicores" in block
    assert "Free Cluster CPU Millicores" in block
    assert "cpu_milli_cores=${CPU_ONLY_QUOTA_CPU_MILLICORES}" not in block
