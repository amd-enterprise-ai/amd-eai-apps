# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Selects the per-GPU memory and CPU a workspace deploy request carries."""


class WorkspaceFootprint:
    ROBOT_LIBRARY_SCOPE = "GLOBAL"

    def select_workspace_resource_footprint(
        self, gpus: int, gpu_memory_gib: int, gpu_cpu_cores: int, cpu_only_memory_gib: int, cpu_only_cpu_cores: int
    ) -> dict:
        """GPU footprint when the workspace has GPUs, the CPU-sized one when it has none."""
        if int(gpus) > 0:
            return {"memory": int(gpu_memory_gib), "cpu": int(gpu_cpu_cores)}
        return {"memory": int(cpu_only_memory_gib), "cpu": int(cpu_only_cpu_cores)}

    def cores_to_milli_cores(self, cores: int) -> int:
        """Quota takes CPU in milli-cores, while a workspace request carries whole cores."""
        return int(cores) * 1000

    def gib_to_bytes(self, gib: int) -> int:
        """Quota takes memory in bytes, while a workspace request carries GiB."""
        return int(gib) * 1024**3
