# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Waits for a workspace to reach a status, giving up early on one that stays Failed."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from robot.api.deco import keyword, library
from robot.libraries.BuiltIn import BuiltIn

# A Failed workload can recover (the controller retries a ReplicaFailure or a missed progress deadline), so Failed
# only ends the wait once it has been seen continuously for this long.
FAILED_GRACE_SECONDS = 180
# Once one wait has timed out the cause is usually the cluster (no free GPU or a stuck image pull), so later waits in
# the run only get a short budget: a lane of such waits otherwise outlives its time bound and loses its results.
POST_TIMEOUT_BUDGET_SECONDS = 300


TIMEOUT_MESSAGE_PREFIX = "Timed out after"


def wait_for_status(
    read_status: Callable[[], str],
    expected: str,
    timeout: float,
    interval: float,
    failed_grace: float = FAILED_GRACE_SECONDS,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Poll ``read_status`` until it equals ``expected`` (case-insensitive); raise AssertionError on timeout or a lasting Failed."""
    deadline = clock() + timeout
    failed_since: float | None = None
    last = "no status read yet"
    while True:
        try:
            status = read_status()
        except Exception as error:
            if getattr(error, "dont_continue", False) or getattr(error, "skip", False):
                raise
            status = f"unreadable ({error})"
        last = status
        now = clock()
        if status.lower() == expected.lower():
            return
        if status.lower() == "failed" and expected.lower() != "failed":
            failed_since = now if failed_since is None else failed_since
            if now - failed_since >= failed_grace:
                raise AssertionError(
                    f"Workspace has been Failed for {int(now - failed_since)}s and will not reach '{expected}'"
                )
        else:
            failed_since = None
        if now >= deadline:
            raise AssertionError(
                f"{TIMEOUT_MESSAGE_PREFIX} {int(timeout)}s waiting for workspace to reach '{expected}', last status '{last}'"
            )
        sleep(interval)


@library(scope="GLOBAL", auto_keywords=False)
class WorkspaceStatusWait:
    def __init__(self) -> None:
        self._timed_out = False

    def wait(self, read: Callable[[], str], expected: str, timeout: float, interval: float, **clock: Any) -> None:
        budget = min(timeout, POST_TIMEOUT_BUDGET_SECONDS) if self._timed_out else timeout
        try:
            wait_for_status(read, expected, budget, interval, **clock)
        except AssertionError as error:
            if str(error).startswith(TIMEOUT_MESSAGE_PREFIX):
                self._timed_out = True
            raise

    @keyword("Wait For Workspace Status")
    def wait_for_workspace_status(
        self,
        get_keyword: str,
        workspace_id: str,
        expected: str,
        namespace: str,
        timeout: float = 1200,
        interval: float = 10,
    ) -> None:
        builtin = BuiltIn()

        def read() -> str:
            response = builtin.run_keyword(get_keyword, workspace_id, f"namespace={namespace}", "expected_status=200")
            return str(response.json().get("status"))

        self.wait(read, expected, float(timeout), float(interval))
