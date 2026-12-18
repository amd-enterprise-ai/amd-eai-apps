# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""A workspace without GPUs must not request the GPU footprint; one with GPUs must keep it."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent / "libraries"))

from WorkspaceFootprint import WorkspaceFootprint  # noqa: E402

GPU = {"gpu_memory_gib": 128, "gpu_cpu_cores": 4}
CPU_ONLY = {"cpu_only_memory_gib": 20, "cpu_only_cpu_cores": 1}


def select(gpus: int | str) -> dict:
    return WorkspaceFootprint().select_workspace_resource_footprint(gpus, **GPU, **CPU_ONLY)


@pytest.mark.parametrize("gpus", [0, "0"])
def test_workspace_without_gpus_requests_the_cpu_footprint(gpus: int | str) -> None:
    assert select(gpus) == {"memory": 20, "cpu": 1}


@pytest.mark.parametrize("gpus", [1, 4, "1"])
def test_workspace_with_gpus_keeps_the_gpu_footprint(gpus: int | str) -> None:
    assert select(gpus) == {"memory": 128, "cpu": 4}


def test_resource_variables_feed_the_selector() -> None:
    resource = (Path(__file__).parent / "resources" / "aiwb_workspaces.resource").read_text()
    assert "${WORKSPACE_CPU_ONLY_MEMORY_GIB}    ${20}" in resource
    assert "${WORKSPACE_CPU_ONLY_CPU_CORES}     ${1}" in resource
    assert "${WORKSPACE_GPU_MEMORY_GIB}     ${128}" in resource
    assert "${WORKSPACE_GPU_CPU_CORES}      ${4}" in resource


def test_quota_is_expressed_in_milli_cores_and_bytes() -> None:
    footprint = WorkspaceFootprint()
    assert footprint.cores_to_milli_cores(4) == 4000
    assert footprint.gib_to_bytes(128) == 128 * 1024**3


def test_quota_units_accept_robot_string_arguments() -> None:
    footprint = WorkspaceFootprint()
    assert footprint.cores_to_milli_cores("1") == 1000
    assert footprint.gib_to_bytes("20") == 20 * 1024**3
