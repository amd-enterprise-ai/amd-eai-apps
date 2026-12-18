# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Robot Framework keywords that judge the counts an outage scenario reads from the browser.

The counts come from the browser-side helpers (refused reads, served lists, notifications
shown); what each count must be is decided here, so the rule and its failure message are
tested on their own rather than only through a live browser.
"""


def refused_reads_should_be_at_least(refused: int, expected: int) -> None:
    """Fails until at least ``expected`` profile reads have been refused during the outage."""
    if int(refused) < int(expected):
        raise AssertionError(f"Only {refused} profile reads were refused so far, expected at least {expected}")


def served_lists_should_be_more_than(served: int, before: int) -> None:
    """Fails until the profiles list has refreshed successfully more than ``before`` times."""
    if int(served) <= int(before):
        raise AssertionError("The profiles list has not refreshed successfully since the service answered again")


def notifications_shown_should_be(shown: int, expected: int) -> None:
    """Fails unless the user was shown exactly ``expected`` load-failure notifications."""
    if int(shown) != int(expected):
        raise AssertionError(f"Expected {expected} load-failure notification(s), the user saw {shown}")
