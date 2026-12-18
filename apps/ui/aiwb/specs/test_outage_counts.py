# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "libraries"))
import pytest  # noqa: E402
from OutageCounts import (  # noqa: E402
    notifications_shown_should_be,
    refused_reads_should_be_at_least,
    served_lists_should_be_more_than,
)


@pytest.mark.parametrize(("refused", "expected"), [(3, 3), (4, 3), ("5", "3")])
def test_enough_refused_reads_pass(refused, expected):
    refused_reads_should_be_at_least(refused, expected)


def test_too_few_refused_reads_fail_naming_both_counts():
    with pytest.raises(AssertionError, match="Only 2 profile reads were refused so far, expected at least 3"):
        refused_reads_should_be_at_least(2, 3)


@pytest.mark.parametrize(("served", "before"), [(5, 4), ("2", "1")])
def test_a_list_served_since_recovery_passes(served, before):
    served_lists_should_be_more_than(served, before)


@pytest.mark.parametrize("served", [4, 3])
def test_no_list_served_since_recovery_fails(served):
    with pytest.raises(AssertionError, match="has not refreshed successfully"):
        served_lists_should_be_more_than(served, 4)


@pytest.mark.parametrize(("shown", "expected"), [(1, 1), ("1", "1"), (0, 0)])
def test_the_expected_number_of_notifications_passes(shown, expected):
    notifications_shown_should_be(shown, expected)


@pytest.mark.parametrize("shown", [0, 2])
def test_any_other_number_of_notifications_fails(shown):
    with pytest.raises(AssertionError, match=f"Expected 1 load-failure notification\\(s\\), the user saw {shown}"):
        notifications_shown_should_be(shown, 1)
