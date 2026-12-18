# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Sizing of the GPU-free quota a CPU/EPYC-served AIM needs, bounded by the cluster's free CPU."""

from __future__ import annotations

from robot.api.deco import keyword


def _field(resources: dict, key: str) -> int:
    value = resources.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"Cluster resources carry no integer {key!r}: {resources!r}")
    return value


@keyword("Free Cluster CPU Millicores")
def free_cluster_cpu_millicores(cluster: dict, current_quota_cpu_millicores: int = 0) -> int:
    """CPU the quota API will still admit for this project.

    Mirrors the AIRM quota validation: the cluster's available CPU minus what every project
    holds, with the project's own current quota given back because an update replaces it.
    """
    available = _field(cluster["availableResources"], "cpuMilliCores")
    allocated = _field(cluster["allocatedResources"], "cpuMilliCores")
    return available - allocated + int(current_quota_cpu_millicores)


@keyword("Size CPU Only Quota Millicores")
def size_cpu_only_quota_millicores(footprint_millicores: int, free_millicores: int) -> int:
    """Return the CPU quota to request: the serving footprint, never more than the free CPU.

    Fails before any request is sent when the cluster cannot hold the footprint, naming both
    numbers, instead of waiting for the quota API to answer with a bare 'CPU'.
    """
    footprint = int(footprint_millicores)
    free = int(free_millicores)
    if footprint < 1:
        raise ValueError(f"CPU serving footprint must be positive, got {footprint} millicores")
    if free < footprint:
        raise AssertionError(
            f"Cluster has too little free CPU for a CPU-served AIM: needs {footprint} millicores "
            f"({footprint / 1000:g} cores), only {max(free, 0)} millicores ({max(free, 0) / 1000:g} cores) "
            f"are unallocated, a shortfall of {footprint - max(free, 0)} millicores"
        )
    return min(footprint, free)
