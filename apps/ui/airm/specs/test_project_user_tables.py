# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Paging behaviour of the project users tab row lookup, against a stub browser."""

import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).parent / "libraries"))
import ProjectUserTables as tables  # noqa: E402

ROW = tables.ROW.format(name="x")


class StubBrowser:
    """An invited table with `pages` pages; the row sits on `row_page` once `appear_after` rescans began."""

    def __init__(self, pages, row_page, appear_after=0):
        self.pages, self.row_page, self.appear_after = pages, row_page, appear_after
        self.page, self.rescans = 1, 0

    def wait_for_elements_state(self, selector, state, timeout):
        if selector == ROW:
            visible = self.rescans >= self.appear_after and self.page == self.row_page
        elif selector == tables.NEXT_PAGE:
            visible = self.page < self.pages
        else:
            visible = self.page > 1
            if not visible:
                self.rescans += 1
        if not visible:
            raise AssertionError(selector)

    def click(self, selector):
        self.page += 1 if selector == tables.NEXT_PAGE else -1


def find(browser, **kwargs):
    with mock.patch.object(tables, "_Browser", return_value=browser), mock.patch.object(tables.time, "sleep"):
        tables.ProjectUserTables().user_should_be_in_project_users_tables("x", **kwargs)


def test_row_on_the_last_of_many_pages_is_found():
    find(StubBrowser(pages=51, row_page=51))


def test_row_added_after_an_earlier_scan_passed_its_page_is_found_on_the_rescan():
    browser = StubBrowser(pages=3, row_page=1, appear_after=2)
    find(browser)
    assert browser.rescans >= 2


def test_missing_row_fails_within_the_timeout():
    with pytest.raises(AssertionError, match="not verified in the members table or the invited users table"):
        find(StubBrowser(pages=3, row_page=99), timeout_seconds=0.2)


def test_the_page_resource_resolves_the_library_in_a_fresh_process_with_the_real_pythonpath(tmp_path):
    """A dry run in a fresh process with the argument file's pythonpath; this module's own sys.path hides failures."""
    root = Path(__file__).parent
    suite = tmp_path / "wiring.robot"
    suite.write_text(
        "*** Settings ***\n"
        f"Resource    {root / 'resources/pages/projects_page.resource'}\n\n"
        "*** Test Cases ***\n"
        "Wiring\n"
        "    User should be in project users tables    x\n"
    )
    paths = [l.strip() for l in (root / "arguments.txt").read_text().splitlines()]
    pythonpath = [paths[i + 1] for i, l in enumerate(paths) if l == "--pythonpath"]
    cmd = [sys.executable, "-m", "robot", "--dryrun", "--output", "NONE", "--log", "NONE", "--report", "NONE"]
    for entry in pythonpath:
        cmd += ["--pythonpath", str((root / entry).resolve())]
    done = subprocess.run(cmd + [str(suite)], cwd=root, capture_output=True, text=True, timeout=120,
                          env={**os.environ, "PYTHONPATH": ""})
    assert done.returncode == 0, done.stdout + done.stderr


def test_the_real_browser_library_accepts_the_arguments_the_keyword_passes(tmp_path):
    """The stub accepts any string; the real Browser library converts 'enabled'/'500ms' only when called through Robot.

    No browser is open, so each wait fails with a Robot error (not a KeyError or TypeError from unconverted
    arguments) and the keyword must end in its own timeout AssertionError.
    """
    root = Path(__file__).parent
    suite = tmp_path / "real_browser.robot"
    suite.write_text(
        "*** Settings ***\n"
        "Library    Browser\n"
        f"Library    {root / 'libraries/ProjectUserTables.py'}\n\n"
        "*** Test Cases ***\n"
        "Real Browser\n"
        "    Run Keyword And Expect Error    *not verified in the members table or the invited users table*\n"
        "    ...    User should be in project users tables    x    timeout_seconds=1\n"
    )
    done = subprocess.run(
        [sys.executable, "-m", "robot", "--output", "NONE", "--log", "NONE", "--report", "NONE", str(suite)],
        cwd=root, capture_output=True, text=True, timeout=180, env={**os.environ, "PYTHONPATH": ""},
    )
    assert done.returncode == 0, done.stdout + done.stderr


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class TimedBrowser(StubBrowser):
    """Charges simulated time: a failed wait costs its timeout, a passed wait 0.05 s, a page change 0.5 s."""

    CLICK_COST = 0.5

    def __init__(self, clock, **kwargs):
        super().__init__(**kwargs)
        self.clock = clock

    def wait_for_elements_state(self, selector, state, timeout):
        seconds = float(timeout.removesuffix("ms")) / 1000 if timeout.endswith("ms") else float(timeout.removesuffix("s"))
        try:
            super().wait_for_elements_state(selector, state, timeout)
        except AssertionError:
            self.clock.now += seconds
            raise
        self.clock.now += 0.05

    def click(self, selector):
        self.clock.now += self.CLICK_COST
        super().click(selector)


def test_every_wait_click_and_the_rewind_stay_within_the_overall_budget():
    """51 pages, row never appears: a full scan ends near 79 s and the 50-page rewind must not run past 80 s."""
    clock = FakeClock()
    browser = TimedBrowser(clock, pages=51, row_page=99)
    with mock.patch.object(tables, "_Browser", return_value=browser), mock.patch.object(tables, "time", clock):
        with pytest.raises(AssertionError, match="not verified"):
            tables.ProjectUserTables().user_should_be_in_project_users_tables("x", timeout_seconds=80)
    assert clock.now <= 80 + TimedBrowser.CLICK_COST, clock.now


class SteppedClock:
    def __init__(self, now=0.0):
        self.now = now

    def monotonic(self):
        return self.now


@pytest.mark.parametrize(
    ("remaining", "expected"),
    [(0.0004, None), (0.001, "0.001s"), (0.0019, "0.001s"), (0.5, "0.500s"), (-1.0, None), (0.0, None)],
)
def test_the_budget_never_hands_out_a_zero_timeout(remaining, expected):
    """Playwright treats a timeout of 0 as 'no timeout', so a sub-millisecond remainder must count as exhausted."""
    clock = SteppedClock()
    with mock.patch.object(tables, "time", clock):
        budget = tables._Budget(remaining)
        if expected is None:
            with pytest.raises(tables._BudgetExhausted):
                budget.timeout(1.0)
            with pytest.raises(tables._BudgetExhausted):
                budget.ensure_time_left()
        else:
            assert budget.timeout(1.0) == expected
            budget.ensure_time_left()


def test_no_wait_is_ever_issued_with_a_timeout_below_one_millisecond():
    """Walk the keyword through every remainder near expiry; each wait must carry at least 0.001s."""
    seen = []

    class Recording(StubBrowser):
        def wait_for_elements_state(self, selector, state, timeout):
            seen.append(float(timeout.removesuffix("s")))
            raise AssertionError(selector)

    clock = SteppedClock()

    class Ticking:
        """Each monotonic() call advances 0.0003 s so the deadline is crossed mid-keyword."""

        def monotonic(self):
            clock.now += 0.0003
            return clock.now

        sleep = staticmethod(lambda seconds: None)

    with mock.patch.object(tables, "_Browser", return_value=Recording(pages=1, row_page=99)), \
            mock.patch.object(tables, "time", Ticking()):
        with pytest.raises(AssertionError, match="not verified"):
            tables.ProjectUserTables().user_should_be_in_project_users_tables("x", timeout_seconds=0.01)
    assert seen and min(seen) >= 0.001, seen
