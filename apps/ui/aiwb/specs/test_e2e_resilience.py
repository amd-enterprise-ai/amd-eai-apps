# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

import sys
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).parent / "libraries"))
import E2EResilience as module  # noqa: E402
import pytest  # noqa: E402
from E2EResilience import E2EResilience  # noqa: E402


class Page:
    """A page whose slider shows after a click and may be reset by data that loads later."""

    def __init__(self, visible=False, resets=0, click_failures=0, enabled_failures=0):
        self.visible = visible
        self.resets = resets
        self.click_failures = click_failures
        self.enabled_failures = enabled_failures
        self.clicks = 0
        self.enabled_waits = 0

    def __call__(self, name, *args):
        if name == "Run Keyword And Return Status":
            shown = self.visible
            if shown and self.resets:
                self.resets -= 1
                self.visible = False
            return shown
        if name == "Click":
            self.clicks += 1
            if self.click_failures:
                self.click_failures -= 1
                raise RuntimeError("element detached")
            self.visible = True
            return None
        if name == "Wait For Elements State" and args[1] == "enabled":
            self.enabled_waits += 1
            if self.enabled_failures:
                self.enabled_failures -= 1
                raise RuntimeError("not enabled yet")
            return None
        if name == "Wait For Elements State" and args[1] == "visible" and not self.visible:
            raise AssertionError("not visible")
        return None


@pytest.fixture
def drive(monkeypatch):
    def start(page):
        monkeypatch.setattr(module, "BuiltIn", lambda: MagicMock(run_keyword=page))
        clock = iter(x * 0.5 for x in range(10**6))
        monkeypatch.setattr(module.time, "monotonic", lambda: next(clock))
        return page

    return start


def test_visible_target_is_not_clicked(drive):
    page = drive(Page(visible=True))

    E2EResilience.click_until_visible("#switch", "#slider")

    assert page.clicks == 0


def test_hidden_target_is_clicked_once_and_stays(drive):
    page = drive(Page())

    E2EResilience.click_until_visible("#switch", "#slider")

    assert page.clicks == 1


def test_target_reset_after_it_first_appeared_is_clicked_again(drive):
    page = drive(Page(resets=1))

    E2EResilience.click_until_visible("#switch", "#slider")

    assert page.clicks == 2
    assert page.visible


def test_target_that_disappears_and_reappears_restarts_the_window(monkeypatch):
    now = {"t": 0.0}
    answers = iter([True, True, False] + [True] * 100)
    last_false = {"t": None}

    def run(name, *args):
        if name == "Run Keyword And Return Status":
            now["t"] += 0.5
            shown = next(answers)
            if not shown:
                last_false["t"] = now["t"]
            return shown
        return None

    monkeypatch.setattr(module, "BuiltIn", lambda: MagicMock(run_keyword=run))
    monkeypatch.setattr(module.time, "monotonic", lambda: now["t"])

    E2EResilience.click_until_visible("#switch", "#slider", stable_seconds=2)

    assert now["t"] - last_false["t"] >= 2


def test_transient_click_failure_is_retried(drive):
    page = drive(Page(click_failures=1))

    E2EResilience.click_until_visible("#switch", "#slider")

    assert page.clicks == 2


def test_transient_enabled_wait_failure_is_retried(drive):
    page = drive(Page(enabled_failures=1))

    E2EResilience.click_until_visible("#switch", "#slider")

    assert page.enabled_waits == 2
    assert page.clicks == 1


def test_target_that_keeps_resetting_fails_after_the_deadline(drive):
    page = drive(Page(resets=10**6))

    with pytest.raises(AssertionError, match="did not stay visible"):
        E2EResilience.click_until_visible("#switch", "#slider", timeout_seconds=20)


def test_state_reset_after_preparation_is_prepared_again_before_the_next_check(monkeypatch):
    state = {"prepared": False, "resets": 1, "prepares": 0}

    def run(name, *args):
        if name == "prepare":
            state["prepares"] += 1
            state["prepared"] = True
        elif name == "check":
            if state["resets"]:
                state["resets"] -= 1
                state["prepared"] = False
            assert state["prepared"], "controls were reset"

    now = {"t": 0.0}
    monkeypatch.setattr(module, "BuiltIn", lambda: MagicMock(run_keyword=run))
    monkeypatch.setattr(module.time, "monotonic", lambda: now["t"])
    monkeypatch.setattr(module.time, "sleep", lambda s: now.__setitem__("t", now["t"] + s))

    E2EResilience.retry_check_preparing_each_attempt("prepare", "check", timeout_seconds=30)

    assert state["prepares"] == 2


def test_check_that_never_passes_fails_after_the_deadline(monkeypatch):
    def run(name, *args):
        if name == "check":
            raise AssertionError("mismatch")

    now = {"t": 0.0}
    monkeypatch.setattr(module, "BuiltIn", lambda: MagicMock(run_keyword=run))
    monkeypatch.setattr(module.time, "monotonic", lambda: now["t"])
    monkeypatch.setattr(module.time, "sleep", lambda s: now.__setitem__("t", now["t"] + s))

    with pytest.raises(AssertionError, match="did not pass within"):
        E2EResilience.retry_check_preparing_each_attempt("prepare", "check", timeout_seconds=10)


def test_a_permanently_disabled_trigger_never_waits_past_the_budget(monkeypatch):
    now = {"t": 0.0}
    waits = []

    def run(name, *args):
        if name == "Wait For Elements State" and args[1] == "enabled":
            seconds = float(args[2].removeprefix("timeout=").removesuffix("s"))
            waits.append(seconds)
            now["t"] += seconds
            raise AssertionError("never enabled")
        return None

    monkeypatch.setattr(module, "BuiltIn", lambda: MagicMock(run_keyword=run))
    monkeypatch.setattr(module.time, "monotonic", lambda: now["t"])

    with pytest.raises(AssertionError, match="did not stay visible"):
        E2EResilience.click_until_visible("#switch", "#slider", timeout_seconds=10)

    assert now["t"] <= 10.2
    assert max(waits) <= 10


def test_a_stability_window_longer_than_the_budget_fails_at_the_budget(monkeypatch):
    now = {"t": 0.0}

    def run(name, *args):
        if name == "Run Keyword And Return Status":
            now["t"] += 1.0
            return True
        return None

    monkeypatch.setattr(module, "BuiltIn", lambda: MagicMock(run_keyword=run))
    monkeypatch.setattr(module.time, "monotonic", lambda: now["t"])

    with pytest.raises(AssertionError, match="did not stay visible"):
        E2EResilience.click_until_visible("#switch", "#slider", timeout_seconds=2, stable_seconds=20)

    assert now["t"] <= 3


BROWSER_CLICK_ARGS = ("selector", "button")


def _browser_run(now, clicked_under, active_timeout, on_click=None):
    """A fake keyword runner that, like Browser, rejects a Click argument beyond selector/button."""

    def run(name, *args):
        if name == "Set Browser Timeout":
            previous = active_timeout["v"]
            active_timeout["v"] = float(str(args[0]).removesuffix("s"))
            return f"{previous}s"
        if name == "Click":
            assert len(args) <= len(BROWSER_CLICK_ARGS), f"Click does not accept {args[len(BROWSER_CLICK_ARGS):]}"
            clicked_under.append(active_timeout["v"])
            if on_click:
                on_click()
            raise AssertionError("click timed out")
        if name == "Run Keyword And Return Status":
            now["t"] += 1.0
            return False
        if name == "Wait For Elements State" and args[1] == "visible":
            now["t"] += 1.0
            raise AssertionError("not visible")
        return None

    return run


def test_every_wait_and_click_is_capped_to_the_time_left(monkeypatch):
    now = {"t": 0.0}
    clicked_under = []
    active = {"v": 30.0}
    run = _browser_run(now, clicked_under, active)
    monkeypatch.setattr(module, "BuiltIn", lambda: MagicMock(run_keyword=run))
    monkeypatch.setattr(module.time, "monotonic", lambda: now["t"])

    with pytest.raises(AssertionError):
        E2EResilience.click_until_visible("#switch", "#slider", timeout_seconds=5)

    assert clicked_under, "the click ran under no timeout"
    assert all(t <= 5 for t in clicked_under)
    assert active["v"] == 30.0, "the browser timeout was not restored"


def test_a_click_that_blocks_for_its_whole_timeout_cannot_exceed_the_budget(monkeypatch):
    now = {"t": 0.0}
    active = {"v": 30.0}
    run = _browser_run(now, [], active, on_click=lambda: now.__setitem__("t", now["t"] + active["v"]))
    monkeypatch.setattr(module, "BuiltIn", lambda: MagicMock(run_keyword=run))
    monkeypatch.setattr(module.time, "monotonic", lambda: now["t"])

    with pytest.raises(AssertionError, match="did not stay visible"):
        E2EResilience.click_until_visible("#switch", "#slider", timeout_seconds=3)

    assert now["t"] <= 3.5


def test_a_final_probe_that_consumes_the_last_budget_and_succeeds_is_not_a_success(monkeypatch):
    now = {"t": 0.0}
    probes = {"n": 0}

    def run(name, *args):
        if name == "Run Keyword And Return Status":
            probes["n"] += 1
            # The first probe finds the target at once; the second, the one that would complete the
            # stability window, finishes only after the 5s budget is spent.
            now["t"] += 0.0 if probes["n"] == 1 else 6.0
            return True
        return None

    monkeypatch.setattr(module, "BuiltIn", lambda: MagicMock(run_keyword=run))
    monkeypatch.setattr(module.time, "monotonic", lambda: now["t"])

    with pytest.raises(AssertionError, match="did not stay visible"):
        E2EResilience.click_until_visible("#switch", "#slider", timeout_seconds=5, stable_seconds=4)

    assert probes["n"] == 2


def test_a_wait_is_never_given_more_than_the_time_left(monkeypatch):
    now = {"t": 0.0}
    given = []

    def run(name, *args):
        if name == "Wait For Elements State":
            given.append(float(args[2].removeprefix("timeout=").removesuffix("s")))
            now["t"] += 4.95
        return None

    monkeypatch.setattr(module, "BuiltIn", lambda: MagicMock(run_keyword=run))
    monkeypatch.setattr(module.time, "monotonic", lambda: now["t"])

    with pytest.raises(AssertionError):
        E2EResilience.click_until_visible("#switch", "#slider", timeout_seconds=5)

    assert given[-1] <= 0.05 + 1e-9, f"a wait was given {given[-1]}s with 0.05s left"


def test_a_wait_is_never_given_a_zero_timeout_that_would_disable_it(monkeypatch):
    now = {"t": 0.0}
    given = []

    def run(name, *args):
        if name == "Wait For Elements State":
            given.append(args[2])
            now["t"] += 4.9996
        return None

    monkeypatch.setattr(module, "BuiltIn", lambda: MagicMock(run_keyword=run))
    monkeypatch.setattr(module.time, "monotonic", lambda: now["t"])

    with pytest.raises(AssertionError, match="did not stay visible"):
        E2EResilience.click_until_visible("#switch", "#slider", timeout_seconds=5)

    assert given
    assert all(float(g.removeprefix("timeout=").removesuffix("s")) > 0 for g in given), given


class Wizard:
    """A wizard that reaches its target after ``steps`` advances."""

    def __init__(self, steps):
        self.steps = steps
        self.advances = 0
        self.probes = []

    def __call__(self, name, *args):
        if name == "Run Keyword And Return Status":
            self.probes.append(args)
            return self.advances >= self.steps
        if name == "next":
            self.advances += 1
            return None
        if name == "arrived":
            assert self.advances >= self.steps, "not there"
            return None
        raise AssertionError(f"unexpected keyword {name}")


@pytest.mark.parametrize("steps", [0, 1, 2])
def test_advances_only_as_far_as_the_target(monkeypatch, steps):
    wizard = Wizard(steps)
    monkeypatch.setattr(module, "BuiltIn", lambda: MagicMock(run_keyword=wizard))

    E2EResilience.advance_until("next", "arrived")

    assert wizard.advances == steps
    assert all(probe == ("arrived", "timeout=2s") for probe in wizard.probes)


def test_a_target_never_reached_fails_with_its_own_check(monkeypatch):
    wizard = Wizard(5)
    monkeypatch.setattr(module, "BuiltIn", lambda: MagicMock(run_keyword=wizard))

    with pytest.raises(AssertionError, match="not there"):
        E2EResilience.advance_until("next", "arrived", max_steps=3)

    assert wizard.advances == 3
