# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Suite-start check that the cluster's Kaiwo queue configuration can accept this run's projects.

A FAILED KaiwoQueueConfig rejects every later quota change, so each project then fails to delete
and the whole run fails slowly and confusingly. Failing at the start names the cause instead.
"""

import json
import subprocess
from collections.abc import Callable

from robot.api.deco import keyword

CATCH_ALL_QUEUE = "kaiwo"
READ_TIMEOUT_SECONDS = 20


def queue_config_problem(status: str, queue_names: list[str], namespace_names: list[str]) -> str:
    """Return a failure message when the queue config is FAILED, else an empty string.

    The message lists the queues whose same-named namespace is missing, as they are the usual cause.
    """
    if status != "FAILED":
        return ""
    existing = set(namespace_names)
    orphans = sorted(name for name in queue_names if name != CATCH_ALL_QUEUE and name not in existing)
    cause = (
        f"ClusterQueues without a namespace: {', '.join(orphans)}"
        if orphans
        else "no ClusterQueue without a namespace was found"
    )
    return f"KaiwoQueueConfig status is FAILED, so project quotas cannot be applied ({cause})"


def _kubectl_json(args: list[str], runner: Callable[..., subprocess.CompletedProcess]) -> dict:
    result = runner(
        ["kubectl", *args, "-o", "json", f"--request-timeout={READ_TIMEOUT_SECONDS}s"],
        capture_output=True,
        text=True,
        timeout=READ_TIMEOUT_SECONDS + 5,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or f"kubectl exited {result.returncode}")
    return json.loads(result.stdout)


@keyword("Queue Config Should Be Usable")
def queue_config_should_be_usable(runner: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> None:
    """Fail naming the cause when the KaiwoQueueConfig is FAILED; an unreadable cluster state is not a failure."""
    try:
        config = _kubectl_json(["get", "kaiwoqueueconfigs.kaiwo.silogen.ai", "kaiwo"], runner)
    except (RuntimeError, OSError, subprocess.TimeoutExpired, ValueError):
        return
    status = config.get("status", {}).get("status", "")
    if status != "FAILED":
        return
    try:
        queues = _kubectl_json(["get", "clusterqueues.kueue.x-k8s.io"], runner)["items"]
        namespaces = _kubectl_json(["get", "namespaces"], runner)["items"]
    except (RuntimeError, OSError, subprocess.TimeoutExpired, ValueError, KeyError):
        raise AssertionError(
            "KaiwoQueueConfig status is FAILED, so project quotas cannot be applied (the ClusterQueues and "
            "namespaces could not be read to name the cause)"
        ) from None
    problem = queue_config_problem(
        status, [queue["metadata"]["name"] for queue in queues], [ns["metadata"]["name"] for ns in namespaces]
    )
    if problem:
        raise AssertionError(problem)
