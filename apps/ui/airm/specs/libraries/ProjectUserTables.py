# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Locate a user row in the project users tab tables, paging the table that has no search box."""

import math
import time

from robot.api import logger
from robot.errors import ExecutionFailed
from robot.libraries.BuiltIn import BuiltIn

ROW = 'css=[role="grid"] [role="row"]:has-text("{name}")'
NEXT_PAGE = 'css=button[aria-label="next page button"] >> nth=-1'
PREVIOUS_PAGE = 'css=button[aria-label="previous page button"] >> nth=-1'


class _Browser:
    """Dispatches through Robot so the Browser library converts string arguments to its typed ones."""

    @staticmethod
    def wait_for_elements_state(selector: str, state: str, timeout: str) -> None:
        BuiltIn().run_keyword("Wait For Elements State", selector, state, timeout)

    @staticmethod
    def click(selector: str) -> None:
        BuiltIn().run_keyword("Click", selector)


class _BudgetExhausted(Exception):
    """Not an AssertionError, so the helpers' own failure handling cannot swallow it."""


class _Budget:
    """The overall time left; every wait, click and sleep draws from it."""

    def __init__(self, seconds: float) -> None:
        self._deadline = time.monotonic() + seconds

    def remaining(self) -> float:
        return self._deadline - time.monotonic()

    def timeout(self, cap_seconds: float) -> str:
        # Floored to whole milliseconds: a Playwright timeout of 0 disables it entirely, so a
        # sub-millisecond remainder counts as exhausted instead of being rounded to "0.000s".
        millis = math.floor(min(cap_seconds, self.remaining()) * 1000)
        if millis < 1:
            raise _BudgetExhausted
        return f"{millis / 1000:.3f}s"

    def ensure_time_left(self) -> None:
        self.timeout(float("inf"))

    def sleep(self, seconds: float) -> None:
        time.sleep(max(0.0, min(seconds, self.remaining())))


class ProjectUserTables:
    ROBOT_LIBRARY_SCOPE = "SUITE"

    def user_should_be_in_project_users_tables(self, name: str, timeout_seconds: float = 120.0) -> None:
        """Fail unless a row for `name` is in the members or the invited users table.

        Every attempt starts on the first page of the invited table, because a slow refetch can
        add the row to a page an earlier attempt already passed. Paging ends at the last page or
        when the overall budget is spent, never after a fixed number of pages. Every wait, click,
        sleep and the rewind to page 1 is bounded by what is left of the budget, so the keyword
        returns or fails within `timeout_seconds` (plus the one click in flight).
        """
        browser = _Browser()
        budget = _Budget(timeout_seconds)
        row = ROW.format(name=name)
        try:
            while True:
                self._return_to_first_page(browser, budget)
                while True:
                    if self._visible(browser, row, budget):
                        return
                    if not self._click_next(browser, budget):
                        break
                logger.info(f"{name} not found on any page yet; rescanning from the first page")
                budget.sleep(2)
        except _BudgetExhausted:
            raise AssertionError(
                f"{name} not verified in the members table or the invited users table within {timeout_seconds}s"
            ) from None

    @staticmethod
    def _visible(browser: _Browser, selector: str, budget: _Budget) -> bool:
        timeout = budget.timeout(1.0)
        try:
            browser.wait_for_elements_state(selector, "visible", timeout)
            return True
        except (AssertionError, ExecutionFailed):
            return False

    @staticmethod
    def _click_next(browser: _Browser, budget: _Budget) -> bool:
        timeout = budget.timeout(0.5)
        try:
            browser.wait_for_elements_state(NEXT_PAGE, "enabled", timeout)
        except (AssertionError, ExecutionFailed):
            return False
        budget.ensure_time_left()
        browser.click(NEXT_PAGE)
        return True

    @staticmethod
    def _return_to_first_page(browser: _Browser, budget: _Budget) -> None:
        while True:
            timeout = budget.timeout(0.5)
            try:
                browser.wait_for_elements_state(PREVIOUS_PAGE, "enabled", timeout)
            except (AssertionError, ExecutionFailed):
                return
            budget.ensure_time_left()
            browser.click(PREVIOUS_PAGE)
