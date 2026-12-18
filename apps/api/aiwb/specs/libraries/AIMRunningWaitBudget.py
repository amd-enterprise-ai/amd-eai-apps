# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""How long a wait for an AIM to reach Running may take, across the whole run."""

from __future__ import annotations

from robot.api.deco import keyword, library

FULL_BUDGET_SECONDS = 1200
# Once one wait has timed out the cause is usually the cluster (no free GPU), so later waits, in any suite, only get a
# short grace period: a lane of such waits otherwise outlives its time bound and loses its results.
GRACE_BUDGET_SECONDS = 300
TIMEOUT_MESSAGE_PREFIX = "Timeout waiting"


@library(scope="GLOBAL", auto_keywords=False)
class AIMRunningWaitBudget:
    def __init__(self) -> None:
        self._timed_out = False

    @keyword("Running Wait Budget")
    def budget(self) -> int:
        """Seconds the next wait for Running may take."""
        return GRACE_BUDGET_SECONDS if self._timed_out else FULL_BUDGET_SECONDS

    @keyword("Record Running Wait Failure")
    def record_failure(self, message: str) -> None:
        """Shortens later waits when the failure was the wait timing out, not the AIM failing."""
        if message.startswith(TIMEOUT_MESSAGE_PREFIX):
            self._timed_out = True
