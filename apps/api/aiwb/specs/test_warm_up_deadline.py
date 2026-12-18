# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Tests for the CPU warm-up deadline: each attempt is capped to the time left, and the
retry loop ends at the deadline instead of starting a full-length attempt after it."""

import pytest
import WarmUpDeadline
from WarmUpDeadline import remaining_warm_up_budget, warm_up_deadline


@pytest.fixture
def clock(monkeypatch):
    now = {"t": 1000.0}
    monkeypatch.setattr(WarmUpDeadline.time, "monotonic", lambda: now["t"])
    return now


def test_a_fresh_deadline_gives_the_first_attempt_the_whole_window(clock):
    deadline = warm_up_deadline("600")
    assert remaining_warm_up_budget(deadline) == pytest.approx(600)


def test_a_later_attempt_gets_only_the_time_left(clock):
    deadline = warm_up_deadline(600)
    clock["t"] += 595
    assert remaining_warm_up_budget(str(deadline)) == pytest.approx(5)


def test_no_attempt_starts_once_the_deadline_has_passed(clock):
    deadline = warm_up_deadline(600)
    clock["t"] += 600
    with pytest.raises(AssertionError, match="deadline has passed"):
        remaining_warm_up_budget(deadline)


def test_no_attempt_starts_with_too_little_time_for_a_request(clock):
    deadline = warm_up_deadline(600)
    clock["t"] += 599.5
    with pytest.raises(AssertionError):
        remaining_warm_up_budget(deadline)
