# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""A wait that already failed is not paid again: the shared custom model and workspace waits."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest
from robot.running import TestSuite as RobotTestSuite
from robot.running.resourcemodel import ResourceFile as RobotResourceFile

LIBRARIES = Path(__file__).parent / "libraries"
CUSTOM_MODELS_RESOURCE = Path(__file__).parent / "resources" / "aiwb_custom_models.resource"
sys.path.insert(0, str(LIBRARIES))

from WorkspaceStatusWait import POST_TIMEOUT_BUDGET_SECONDS, WorkspaceStatusWait  # noqa: E402

# The wait is bounded by attempts, not time, so the number of polls does not depend on how loaded the worker is.
READY_WAIT_ATTEMPTS = 3
READY_KEYWORD = 'Custom model onboarding status should be "${target_status}"'


def _ready_suite(name: str, tests: int) -> RobotTestSuite:
    """A suite of ``tests`` Robot tests each running the real Ready wait against a model that never gets there."""
    ready = next(
        kw for kw in RobotResourceFile.from_file_system(CUSTOM_MODELS_RESOURCE).keywords if kw.name == READY_KEYWORD
    )
    suite = RobotTestSuite(name=name)
    suite.resource.imports.library("Collections")
    suite.resource.imports.library("AIMModelHelper")
    suite.resource.imports.library("AIMWaitMemo")
    suite.resource.keywords.append(ready.deepcopy())
    suite.resource.keywords.create(name="Get Project Namespace").body.create_return(["ns"])
    status = suite.resource.keywords.create(
        name="Custom model status should be", args=["${ns}", "${name}", "${target}"]
    )
    status.body.create_keyword("Append To List", args=["${POLLS}", "poll"])
    status.body.create_keyword("Fail", args=["model is Pending"])
    prepare = suite.resource.keywords.create(name="Prepare suite")
    prepare.body.create_keyword("Set Suite Variable", args=["${POLLS}", "${{ [] }}"])
    prepare.body.create_keyword("Set Suite Variable", args=["${ERRORS}", "${{ [] }}"])
    prepare.body.create_keyword("Set Suite Variable", args=["${TEST_CUSTOM_MODEL_NAME}", "model-1"])
    prepare.body.create_keyword("Set Suite Variable", args=["${CUSTOM_MODEL_STATUS_TIMEOUT}", "3x"])
    prepare.body.create_keyword("Set Suite Variable", args=["${CUSTOM_MODEL_STATUS_INTERVAL}", "10 ms"])
    suite.setup.config(name="Prepare suite")
    for number in range(tests):
        test = suite.tests.create(name=f"ready {number}")
        attempt = test.body.create_try()
        attempt.body.create_branch("TRY").body.create_keyword(READY_KEYWORD.replace("${target_status}", "Ready"))
        attempt.body.create_branch("EXCEPT", assign="${message}").body.create_keyword(
            "Append To List", args=["${ERRORS}", "${message}"]
        )
    report = suite.resource.keywords.create(name="Report suite")
    report.body.create_keyword(
        "Set Suite Metadata",
        args=["observed", "${{ json.dumps({'polls': len($POLLS), 'errors': $ERRORS}) }}"],
    )
    suite.teardown.config(name="Report suite")
    return suite


def _run_ready(suites: int, tests: int) -> list[dict]:
    root = RobotTestSuite(name="Ready waits")
    for number in range(suites):
        root.suites.append(_ready_suite(f"Suite {number}", tests))
    result = root.run(output=None, log=None, report=None, stdout=io.StringIO(), pythonpath=[str(LIBRARIES)])
    return [json.loads(child.metadata["observed"]) for child in result.suite.suites]


def test_a_later_test_does_not_wait_again_for_a_custom_model_that_never_became_ready() -> None:
    (observed,) = _run_ready(suites=1, tests=3)

    assert observed["polls"] == READY_WAIT_ATTEMPTS
    assert len(observed["errors"]) == 3, "every test needing the model must fail, not pass or skip"
    assert "model is Pending" in observed["errors"][0]
    assert "not waiting again" in observed["errors"][1]
    assert "model is Pending" in observed["errors"][1]


def test_another_suite_waits_for_the_same_custom_model_itself() -> None:
    observed = _run_ready(suites=2, tests=2)

    assert [o["polls"] for o in observed] == [READY_WAIT_ATTEMPTS] * 2


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _wait(waiter: WorkspaceStatusWait, status: str, timeout: float = 1200) -> float:
    clock = _Clock()
    waiter.wait(lambda: status, "Running", timeout, 10, clock=clock, sleep=clock.sleep)
    return clock.now


def test_workspace_waits_after_a_timeout_get_a_short_budget() -> None:
    waiter = WorkspaceStatusWait()
    with pytest.raises(AssertionError, match="Timed out after 1200s"):
        _wait(waiter, "Pending")

    with pytest.raises(AssertionError, match=f"Timed out after {POST_TIMEOUT_BUDGET_SECONDS}s"):
        _wait(waiter, "Pending")


def test_a_failed_workspace_does_not_shorten_later_waits() -> None:
    waiter = WorkspaceStatusWait()
    with pytest.raises(AssertionError, match="Failed for"):
        _wait(waiter, "Failed")

    with pytest.raises(AssertionError, match="Timed out after 1200s"):
        _wait(waiter, "Pending")


def test_a_short_budget_does_not_end_a_workspace_that_comes_up_inside_it() -> None:
    waiter = WorkspaceStatusWait()
    with pytest.raises(AssertionError):
        _wait(waiter, "Pending")
    clock = _Clock()
    polls = [0]

    def read() -> str:
        polls[0] += 1
        # Running only from the 21st poll (200 s at a 10 s interval): beyond the first polls, inside the 300 s budget.
        return "Running" if polls[0] > 20 else "Pending"

    waiter.wait(read, "Running", 1200, 10, clock=clock, sleep=clock.sleep)

    assert clock.now == 200
    assert clock.now < POST_TIMEOUT_BUDGET_SECONDS
