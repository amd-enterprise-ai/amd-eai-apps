# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

import asyncio
from collections.abc import Coroutine
from typing import Any

from loguru import logger

# How long a background close may run before it is abandoned. Generous, because it bounds
# a task nobody is waiting on -- the caller has long since moved on -- and its only job is
# to stop a hung close from pinning a connection, and the reconnect task behind it, for the
# life of the process.
CLOSE_TIMEOUT_SECONDS = 30.0

# Once the budget has expired the task is cancelled on every tick of this interval, not
# once. A single cancellation only bounds a close that cooperates with it. A close that
# catches `CancelledError` and awaits again survives it, stays pending forever, and keeps
# exactly the connection -- and reconnect task -- this helper exists to release. Each
# repeat lands on that close's next await point, so one that swallows cancellation per
# iteration still terminates rather than outliving the process.
CLOSE_CANCEL_RETRY_SECONDS = 1.0

# Closes in flight are kept referenced until they finish. asyncio holds only a weak
# reference to a running task, so dropping ours could have it collected mid-close --
# which is the resource leak this helper exists to avoid.
_pending_closes: set[asyncio.Task[Any]] = set()


def close_in_background(
    closing: Coroutine[Any, Any, Any], description: str, timeout: float = CLOSE_TIMEOUT_SECONDS
) -> None:
    """Start a bounded best-effort close and return immediately, adding nothing to the caller.

    Cleanup on a failure path must not cost the operation any time. The caller here has
    just been cancelled by its per-attempt timeout, so even a short bounded wait pushes
    that attempt past its cap and past the shared startup deadline the startupProbe is
    sized against. The close therefore runs as an independent task: cancellation follows
    the task tree rather than the call site, so it survives the caller and nobody waits.

    The task is bounded even though the caller is not. Left unbounded, a hung close holds
    its connection -- and, for a RobustConnection, the reconnect task behind it -- for the
    life of the process, so a startup that recovers later runs healthy while orphaned
    reconnectors keep hammering the broker.

    Bounding means cancelling until the close ends, not cancelling once: one cancellation
    only bounds a close that cooperates with it. A close that catches every cancellation,
    or never reaches an await point, is beyond reach -- asyncio has no forceful kill -- and
    is named in the log once instead.

    Whether the budget was exhausted is tracked by our own timer, never inferred from the
    exception type: since Python 3.10 `socket.timeout` *is* `TimeoutError`, so an unrelated
    fast failure would otherwise be reported as a timeout-length hang to whoever is on call.

    Not a coroutine on purpose -- awaiting it would invite exactly the blocking it avoids.
    """
    # Wrapped in a task immediately, before anything can cancel it, and bounded by a timer
    # against that task rather than by an `async with` wrapper: a wrapper coroutine is
    # cancellable before the loop has stepped it once, and then unwinds without ever
    # starting `closing` -- so the resource is never released and CPython reports the
    # un-awaited coroutine from a finalizer.
    #
    # create_task, not ensure_future: `closing` is a coroutine by signature, and
    # create_task says so. ensure_future also accepts futures, which would let a
    # non-coroutine caller through unnoticed.
    task = asyncio.create_task(closing)
    expired = False
    escalated = False
    loop = asyncio.get_running_loop()
    # A one-element cell, because `expire` replaces the handle it is itself scheduled by:
    # the name cannot be `nonlocal`, since its first binding comes after this definition.
    timer: list[asyncio.TimerHandle] = []

    def expire() -> None:
        # Re-arming rather than firing once is the whole bound: see CLOSE_CANCEL_RETRY_SECONDS.
        # The first tick that finds the task still alive means the close ignored a
        # cancellation, which is worth saying out loud -- a dependency whose close cannot be
        # interrupted is an operational fact, not a transient. Said once, though: repeating
        # it every interval would emit a line per second for the life of the process, which
        # floods the log exactly when someone is reading it to find out what is stuck.
        nonlocal expired, escalated
        if expired and not escalated:
            escalated = True
            logger.error(
                "{} ignored a close cancellation and is still running; cancelling it every {}s until it stops",
                description,
                CLOSE_CANCEL_RETRY_SECONDS,
            )
        expired = True
        task.cancel()
        timer[0] = loop.call_later(CLOSE_CANCEL_RETRY_SECONDS, expire)

    timer.append(loop.call_later(timeout, expire))

    _pending_closes.add(task)
    # Reads `timer` when the task ends, so it cancels whichever re-armed timer is current.
    task.add_done_callback(lambda finished: timer[0].cancel())
    task.add_done_callback(_pending_closes.discard)
    task.add_done_callback(lambda finished: _log_close_outcome(finished, description, timeout, expired))


def _log_close_outcome(finished: asyncio.Task[Any], description: str, timeout: float, expired: bool) -> None:
    """Report how the close went, and retrieve its exception so asyncio does not warn."""
    if finished.cancelled():
        if expired:
            logger.warning("{} did not close within {}s; abandoning it", description, timeout)
        else:
            logger.warning("{} close was cancelled before it completed", description)
        return

    error = finished.exception()
    if error is not None:
        logger.warning("{} failed to close: {!r}", description, error)
    elif expired:
        # The timer fired and cancelled the task, yet the task reports completion: the
        # close swallowed its own cancellation. The resource did get released, so this is
        # not a leak, but it overran a budget that exists to bound it -- and without this
        # branch that overrun is the one outcome the helper never reports.
        logger.warning(
            "{} exceeded its {}s close budget and did not observe the cancellation, but completed anyway",
            description,
            timeout,
        )
