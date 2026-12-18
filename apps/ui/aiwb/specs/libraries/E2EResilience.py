# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

import math
import time

from robot.libraries.BuiltIn import BuiltIn


class _OutOfTime(Exception):
    """The keyword's time budget is spent."""


class E2EResilience:
    """Keywords whose branching and failure handling would not belong in a suite or resource."""

    @staticmethod
    def click_until_visible(trigger, target, timeout_seconds=40, attempt_seconds=4, stable_seconds=2):
        """Click ``trigger`` until ``target`` has been continuously visible for ``stable_seconds``.

        The form can reset a switch when data it depends on finishes loading after the click, so
        seeing the target once is not enough: it is polled until it has stayed visible for the whole
        window, and the window restarts if it disappears. An already visible target needs no click.
        Any failed attempt is retried until the deadline, and ``timeout_seconds`` bounds the whole
        keyword: every wait is capped to the time left.
        """
        run = BuiltIn().run_keyword
        deadline = time.monotonic() + float(timeout_seconds)

        def budget(seconds):
            # Floored to whole milliseconds: a timeout of 0 disables Playwright's timeout entirely.
            millis = math.floor(min(float(seconds), deadline - time.monotonic()) * 1000)
            if millis < 1:
                raise _OutOfTime
            return f"timeout={millis / 1000:.3f}s"

        def click_within_budget(seconds):
            # Browser's Click takes no timeout of its own; it uses the browser-wide one.
            previous = run("Set Browser Timeout", budget(seconds).removeprefix("timeout="), "Test")
            try:
                run("Click", trigger)
            finally:
                run("Set Browser Timeout", previous, "Test")

        def visible():
            return run("Run Keyword And Return Status", "Wait For Elements State", target, "visible", budget(1))

        last_error = None
        try:
            while True:
                try:
                    run("Wait For Elements State", trigger, "enabled", budget(30))
                    if not visible():
                        click_within_budget(attempt_seconds)
                        run("Wait For Elements State", target, "visible", budget(attempt_seconds))
                    stable_since = time.monotonic()
                    while visible():
                        now = time.monotonic()
                        if now > deadline:
                            raise _OutOfTime
                        if now - stable_since >= float(stable_seconds):
                            return
                    last_error = "it disappeared again after appearing"
                except _OutOfTime:
                    raise
                except Exception as error:  # noqa: BLE001 - any failed attempt is retried until the deadline
                    last_error = error
        except _OutOfTime:
            pass
        raise AssertionError(f"'{target}' did not stay visible after clicking '{trigger}': {last_error}")

    @staticmethod
    def advance_until(advance, arrived, max_steps=3, probe_timeout="2s"):
        """Run keyword ``advance`` until keyword ``arrived`` passes, at most ``max_steps`` times.

        For flows whose step count varies, such as a wizard that inserts an optional step.
        ``arrived`` takes a ``timeout`` and is probed briefly before each advance, so a target
        already reached needs none; after the last advance it runs with its own default timeout
        and its failure is this keyword's.
        """
        run = BuiltIn().run_keyword
        for _ in range(int(max_steps)):
            if run("Run Keyword And Return Status", arrived, f"timeout={probe_timeout}"):
                return
            run(advance)
        run(arrived)

    @staticmethod
    def retry_check_preparing_each_attempt(prepare, check, timeout_seconds=30, retry_seconds=2):
        """Run keyword ``prepare`` then keyword ``check`` until both pass in one attempt.

        State the check reads can be reset by data that loads after ``prepare`` returned, and no
        later assertion can restore it, so every attempt re-establishes the state before reading it.
        """
        run = BuiltIn().run_keyword
        deadline = time.monotonic() + float(timeout_seconds)
        while True:
            try:
                run(prepare)
                run(check)
                return
            except Exception as error:  # noqa: BLE001 - any failed attempt is retried until the deadline
                if time.monotonic() >= deadline:
                    raise AssertionError(f"'{check}' did not pass within {timeout_seconds}s: {error}") from error
            time.sleep(float(retry_seconds))
