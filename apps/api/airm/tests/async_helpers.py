# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

import asyncio
from collections.abc import Callable


async def eventually(predicate: Callable[[], bool], timeout: float = 5.0) -> bool:
    """Yield to the event loop until `predicate` holds, bounded by `timeout`.

    For asserting on work handed to a background task. A fixed `asyncio.sleep` before the
    assertion encodes how quickly the machine happens to schedule that task, so it passes
    on an idle box and fails on a loaded runner -- while still being the right assertion.
    Polling costs one loop iteration in the common case and cannot fail early under load.

    Returns whether the predicate held, so a caller can assert on it directly; callers that
    already have a precise assertion (`assert_awaited_once`, a log-message check) can
    ignore the result and let that assertion produce the failure message.
    """
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            return False
        await asyncio.sleep(0)
    return True
