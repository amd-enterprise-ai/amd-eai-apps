# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""How a scenario runs a command inside the API under test."""

from robot.api.deco import keyword


@keyword
def command_that_reaches_the_api(container: str, pod: str, namespace: str, deployment: str) -> list[str]:
    """The exec prefix for the API: a run's own container or pod when it names one, else the chart's deployment.

    A container wins over a pod, since a run names only the one its API actually is.
    """
    if container:
        return ["docker", "exec", container]
    if pod:
        return ["kubectl", "exec", "-n", namespace, pod, "--"]
    return ["kubectl", "exec", "-n", namespace, deployment, "--"]
