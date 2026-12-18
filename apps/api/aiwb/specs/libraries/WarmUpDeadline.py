# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""An absolute deadline for a warm-up that retries slow requests.

A retry keyword checks its window only between attempts, so an attempt that started just
before the window closed could still run for its full HTTP timeout. Capping every attempt
to the time left on one shared deadline keeps the whole warm-up inside the window.
"""

import time

# Below this, an attempt cannot finish a real request, so it fails at once instead.
MINIMUM_ATTEMPT_SECONDS = 1.0


def warm_up_deadline(window_seconds: float | str) -> float:
    """Return the monotonic time at which a warm-up of ``window_seconds`` must stop."""
    return time.monotonic() + float(window_seconds)


def remaining_warm_up_budget(deadline: float | str) -> float:
    """Return the seconds left before ``deadline``, to use as the next attempt's timeout.

    Fails when too little is left for a request, so the retry loop ends at the deadline.
    """
    remaining = float(deadline) - time.monotonic()
    if remaining < MINIMUM_ATTEMPT_SECONDS:
        raise AssertionError("The warm-up deadline has passed with no successful request")
    return remaining
