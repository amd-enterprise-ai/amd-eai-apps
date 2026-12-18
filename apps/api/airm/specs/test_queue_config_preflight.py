# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Suite-start queue config check: a FAILED config is reported with the queues that lack a namespace."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "libraries"))

from QueueConfigPreflight import queue_config_problem, queue_config_should_be_usable  # noqa: E402


def _kubectl(status: str, queues: list[str], namespaces: list[str]) -> Callable[..., subprocess.CompletedProcess]:
    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        resource = command[2]
        if resource.startswith("kaiwoqueueconfigs"):
            body: dict[str, Any] = {"status": {"status": status}}
        elif resource.startswith("clusterqueues"):
            body = {"items": [{"metadata": {"name": name}} for name in queues]}
        else:
            body = {"items": [{"metadata": {"name": name}} for name in namespaces]}
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(body), stderr="")

    return run


def test_failed_config_names_the_queue_whose_namespace_is_gone() -> None:
    message = queue_config_problem("FAILED", ["demo", "kaiwo", "proj-gone"], ["demo"])

    assert "proj-gone" in message and "demo" not in message.split(":", 1)[1]
    assert "kaiwo," not in message


def test_ready_config_is_not_a_problem() -> None:
    assert queue_config_problem("READY", ["proj-gone"], []) == ""


def test_failed_config_without_an_orphan_queue_still_fails_with_a_cause() -> None:
    assert "no ClusterQueue without a namespace" in queue_config_problem("FAILED", ["demo"], ["demo"])


def test_keyword_fails_naming_the_orphan_when_the_config_is_failed() -> None:
    with pytest.raises(AssertionError, match="proj-gone"):
        queue_config_should_be_usable(_kubectl("FAILED", ["demo", "proj-gone"], ["demo"]))


def test_keyword_passes_when_the_config_is_ready() -> None:
    queue_config_should_be_usable(_kubectl("READY", ["proj-gone"], []))


def test_unreadable_cluster_state_does_not_fail_the_run() -> None:
    def forbidden(command: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="Forbidden")

    queue_config_should_be_usable(forbidden)


def test_failed_config_still_fails_when_the_diagnostic_reads_are_unreadable() -> None:
    healthy_read = _kubectl("FAILED", [], [])

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        if command[2].startswith("kaiwoqueueconfigs"):
            return healthy_read(command, **kwargs)
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="Forbidden")

    with pytest.raises(AssertionError, match="status is FAILED"):
        queue_config_should_be_usable(run)
