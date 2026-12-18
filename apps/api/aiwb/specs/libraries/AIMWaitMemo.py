# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Remembers, per suite, the AIMs whose wait for Running already failed."""

from __future__ import annotations

from robot.api.deco import keyword, library
from robot.errors import ExecutionFailed
from robot.libraries.BuiltIn import BuiltIn


@library(scope="SUITE", auto_keywords=False)
class AIMWaitMemo:
    """One instance per suite, so a failure is remembered by the suite that saw it and by no other."""

    def __init__(self) -> None:
        self._failures: dict[str, str] = {}

    @keyword("Earlier Wait Failure For AIM")
    def earlier_wait_failure(self, service_id: str) -> str:
        """Returns the reason the AIM's wait failed earlier in this suite, or an empty string."""
        return self._failures.get(service_id, "")

    @keyword("Remember Failed AIM Wait")
    def remember_failure(self, service_id: str, reason: str) -> None:
        self._failures.setdefault(service_id, reason)

    @keyword("Wait Once Per Suite")
    def wait_once(self, key: str, description: str, *wait: str) -> None:
        """Runs the wait keyword ``wait``, but fails at once with the first failure's reason if ``key`` already failed."""
        earlier = self.earlier_wait_failure(key)
        if earlier:
            raise AssertionError(f"{description} did not succeed earlier in this suite, not waiting again: {earlier}")
        try:
            BuiltIn().run_keyword(*wait)
        except ExecutionFailed as error:
            if error.dont_continue or error.skip:
                raise
            self.remember_failure(key, str(error))
            raise
