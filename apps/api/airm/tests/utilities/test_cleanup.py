# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

import asyncio
import gc
import warnings

import pytest
from _pytest.logging import LogCaptureFixture

from app.utilities import cleanup
from app.utilities.cleanup import close_in_background
from tests.async_helpers import eventually  # type: ignore[attr-defined]


@pytest.fixture(autouse=True)
def drain_pending_closes():
    """Stop one test's in-flight closes leaking into the next test's assertions.

    `_pending_closes` is module-global while the event loop is function-scoped, so a task
    left pending here is one loop teardown away from outliving its own test. At the pinned
    pytest-asyncio and loop scope it does not: `Runner.close()` cancels outstanding tasks
    unconditionally, so the drain below is insurance rather than a fix for a live leak.

    Kept explicit anyway, because this module deliberately starts closes that never finish,
    and "the runner happens to cancel them" is a property of the test harness rather than
    of anything asserted here. The distinction is worth stating precisely: a docstring that
    claims a live leak invites someone to go hunting for one that is not there.
    """
    yield
    for task in list(cleanup._pending_closes):
        task.cancel()
    cleanup._pending_closes.clear()


@pytest.mark.asyncio
async def test_close_in_background_does_not_wait_for_the_close() -> None:
    """Cleanup must add nothing at all to its caller, not merely a bounded amount.

    The caller is inside a startup attempt that has just been cancelled by its per-attempt
    timeout, and the shared startup deadline is supposed to be exact. Even a short fixed
    wait here overshoots that deadline once per retried step.
    """
    started = asyncio.get_running_loop().time()

    async def never_finishes() -> None:
        await asyncio.sleep(3600)

    close_in_background(never_finishes(), "hung dependency", timeout=0.05)

    elapsed = asyncio.get_running_loop().time() - started
    assert elapsed < 0.05, f"cleanup cost its caller {elapsed:.3f}s; it must cost nothing"


@pytest.mark.asyncio
async def test_close_in_background_still_closes_when_the_caller_is_cancelled() -> None:
    """The close must survive the cancellation that triggered it.

    This is the normal path: cleanup is reached because asyncio.timeout cancelled the
    attempt. If the close shared the caller's cancellation scope it would die before
    running, and the resource would leak exactly when it matters most.
    """
    closed = asyncio.Event()

    async def close() -> None:
        closed.set()

    async def caller() -> None:
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            close_in_background(close(), "dependency")
            raise

    task = asyncio.ensure_future(caller())
    await asyncio.sleep(0)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    await asyncio.wait_for(closed.wait(), timeout=5)


@pytest.mark.asyncio
async def test_close_in_background_keeps_an_in_flight_close_referenced() -> None:
    """An in-flight close must be strongly referenced by the helper, not just by the loop.

    asyncio keeps only a weak reference to a running task, so a caller that keeps none --
    which is every caller here, since the whole point is not to wait -- risks the close
    being collected mid-flight and the resource leaking anyway.

    This asserts the tracking invariant directly rather than staging a collection race.
    A collection race cannot distinguish the two: a task awaiting a timer is kept alive by
    the loop's own handle whether or not the helper holds a strong reference, so dropping
    the reference and forcing `gc.collect()` passes either way. Membership in the helper's
    own set is the observable that actually separates them.
    """
    closed = asyncio.Event()

    async def close() -> None:
        await asyncio.sleep(0.05)
        closed.set()

    close_in_background(close(), "dependency")

    # Nothing in this frame refers to the task; only the helper's own set should.
    gc.collect()
    assert len(cleanup._pending_closes) == 1, "an in-flight close is not being kept referenced"

    await asyncio.wait_for(closed.wait(), timeout=5)


@pytest.mark.asyncio
async def test_close_in_background_stops_tracking_finished_closes() -> None:
    """The strong reference is released once the close is done, so it is not a leak itself."""
    done = asyncio.Event()

    async def close() -> None:
        done.set()

    close_in_background(close(), "dependency")
    await asyncio.wait_for(done.wait(), timeout=5)
    await asyncio.sleep(0)

    assert cleanup._pending_closes == set(), "finished closes must not accumulate"


@pytest.mark.asyncio
async def test_close_in_background_reports_a_failing_close(caplog: LogCaptureFixture) -> None:
    """A failed close is swallowed but never silent.

    The caller re-raises its own failure, so this must not surface as an exception -- but
    it must still be visible, and the exception must be retrieved from the task so asyncio
    does not report it as never-retrieved at some unrelated later moment.
    """
    failed = asyncio.Event()

    async def fails() -> None:
        failed.set()
        raise RuntimeError("broker refused the close")

    close_in_background(fails(), "stranded dependency")

    await asyncio.wait_for(failed.wait(), timeout=5)
    await asyncio.sleep(0)

    messages = [record.message for record in caplog.get_records("call")]
    assert any("stranded dependency" in message and "failed to close" in message for message in messages), (
        f"the failed close was not reported: {messages}"
    )


@pytest.mark.asyncio
async def test_close_in_background_reports_a_cancelled_close(caplog: LogCaptureFixture) -> None:
    """A close cancelled before it completed is reported rather than passing as success."""

    async def never_finishes() -> None:
        await asyncio.sleep(3600)

    close_in_background(never_finishes(), "slow dependency")

    pending = next(iter(cleanup._pending_closes))
    pending.cancel()
    await eventually(lambda: any("slow dependency" in r.message for r in caplog.get_records("call")))

    messages = [record.message for record in caplog.get_records("call")]
    assert any("slow dependency" in message and "cancelled" in message for message in messages), (
        f"the cancelled close was not reported: {messages}"
    )


@pytest.mark.asyncio
async def test_close_in_background_abandons_a_close_that_never_finishes(caplog: LogCaptureFixture) -> None:
    """A hung close must not pin its connection for the life of the process.

    The caller is unaffected either way -- it never waits -- so this bound is about the
    background task alone. Left unbounded, a hung close keeps its connection and, for a
    RobustConnection, the reconnect task behind it; a startup that recovers on a later
    attempt would then run healthy while orphaned reconnectors kept hammering the broker.
    """

    async def never_finishes() -> None:
        await asyncio.sleep(3600)

    close_in_background(never_finishes(), "wedged dependency", timeout=0.1)

    await eventually(
        lambda: any(
            "wedged dependency" in r.message and "abandoning it" in r.message for r in caplog.get_records("call")
        )
    )

    assert cleanup._pending_closes == set(), "the abandoned close is still pinned"
    messages = [record.message for record in caplog.get_records("call")]
    assert any("wedged dependency" in m and "abandoning it" in m for m in messages), (
        f"the abandoned close was not reported: {messages}"
    )


@pytest.mark.asyncio
async def test_close_in_background_handles_cancellation_before_the_first_step() -> None:
    """Cancelling before the loop has stepped the task must not strand the coroutine.

    The close is owned by a task from the moment it is scheduled, so even a cancellation
    that lands before any of its body runs still counts as awaited. Wrapping it in a helper
    coroutine instead leaves `closing` unstarted when the wrapper unwinds, and CPython
    reports it as never awaited.

    The warning is asserted on directly because the weaker observables cannot detect the
    regression: with the close stranded, "the close never started" and "the pending set
    drained" are both still true, so only the warning separates a task-owned close from a
    wrapper-owned one. `catch_warnings` is needed because the warning is raised from the
    coroutine's finaliser, so it does not propagate as an exception here.

    The cancellation must land before the loop steps the task: any `await` between
    scheduling and cancelling steps it once and hides the stranding entirely.

    Left unguarded, a stranded coroutine is also a cross-test hazard here: pytest's
    `unraisableexception` plugin turns CPython's finalizer complaint into
    `PytestUnraisableExceptionWarning`, `filterwarnings = error` escalates it, and because
    finalizers run at a non-deterministic moment it fails whichever test happens to be
    running rather than the one that caused it.
    """
    started = False

    async def close() -> None:
        nonlocal started
        started = True

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")

        close_in_background(close(), "dependency")

        pending = next(iter(cleanup._pending_closes))
        pending.cancel()
        await eventually(lambda: not cleanup._pending_closes)

        # Force the coroutine's finaliser to run while the warning is still being recorded.
        del pending
        gc.collect()

    never_awaited = [w for w in caught if "never awaited" in str(w.message)]
    assert not never_awaited, f"the close coroutine was stranded unstarted: {never_awaited}"
    assert not started, "the close never ran, which is the race under test"
    assert cleanup._pending_closes == set()


@pytest.mark.asyncio
async def test_close_in_background_does_not_claim_a_timeout_for_an_unrelated_failure(
    caplog: LogCaptureFixture,
) -> None:
    """A fast failure that happens to be a TimeoutError is not an exhausted budget.

    Since Python 3.10 `socket.timeout` *is* `TimeoutError`, so deciding the budget was
    exhausted from the exception type tells an on-call reader the broker hung for thirty
    seconds when it actually failed in milliseconds. Only our own timer firing means the
    budget was spent.
    """

    async def fails_immediately() -> None:
        raise TimeoutError("connection reset while closing")

    close_in_background(fails_immediately(), "brisk dependency", timeout=30.0)
    await eventually(lambda: any("brisk dependency" in r.message for r in caplog.get_records("call")))

    messages = [record.message for record in caplog.get_records("call")]
    assert any("brisk dependency" in m and "failed to close" in m for m in messages), (
        f"the failure was not reported as a failure: {messages}"
    )
    assert not any("did not close within" in m for m in messages), (
        f"a millisecond-long failure was reported as an exhausted budget: {messages}"
    )


@pytest.mark.asyncio
async def test_close_in_background_reports_a_close_that_outlives_its_budget(
    caplog: LogCaptureFixture,
) -> None:
    """A close that swallows its own cancellation must still report the overrun.

    The timer cancels the task, but a close that catches CancelledError and finishes
    anyway reports completion rather than cancellation. The resource is released, so it is
    not a leak -- but the budget was blown, and that is worth knowing about a dependency
    whose close is meant to be bounded.
    """

    async def close_that_ignores_cancellation() -> None:
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            pass

    close_in_background(close_that_ignores_cancellation(), "stubborn dependency", timeout=0.05)
    await eventually(
        lambda: any("stubborn dependency" in r.message and "budget" in r.message for r in caplog.get_records("call"))
    )

    messages = [record.message for record in caplog.get_records("call")]
    assert any("stubborn dependency" in m and "budget" in m for m in messages), (
        f"a close that overran its budget was not reported at all: {messages}"
    )


@pytest.mark.asyncio
async def test_close_in_background_terminates_a_close_that_shrugs_off_cancellation(
    caplog: LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A close that survives one cancellation must still be ended, not merely cancelled at.

    This is the difference between bounding a close and asking it nicely to stop. A close
    that catches `CancelledError` per iteration -- a retry loop around a socket is the
    everyday shape -- outlives a single cancel and keeps its connection and reconnect task
    for the life of the process, which is the exact leak the budget exists to prevent.
    """

    # The production interval is a second; nothing here depends on its value, and
    # `eventually` polls hot, so waiting out the real one would burn a second of CPU.
    monkeypatch.setattr(cleanup, "CLOSE_CANCEL_RETRY_SECONDS", 0.05)

    async def swallows_the_first_cancellation() -> None:
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            pass
        # Back to waiting, holding the connection, with its one cancellation already spent.
        await asyncio.sleep(3600)

    close_in_background(swallows_the_first_cancellation(), "obstinate dependency", timeout=0.05)

    assert await eventually(lambda: not cleanup._pending_closes, timeout=5.0), (
        "the close survived its cancellation and is still pinning its connection"
    )

    messages = [record.message for record in caplog.get_records("call")]
    assert any("obstinate dependency" in m and "ignored a close cancellation" in m for m in messages), (
        f"a close that ignored cancellation was not reported: {messages}"
    )


@pytest.mark.asyncio
async def test_close_in_background_reports_an_uncancellable_close_only_once(
    caplog: LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The escalation is news the first time and noise every time after.

    A close that ignores every cancellation is re-cancelled forever, so logging on each
    attempt emits a line per interval for the life of the process. That is a log flood
    arriving exactly when an operator is reading the log to find out what is stuck, and it
    buries the one line that says which dependency it was.
    """
    monkeypatch.setattr(cleanup, "CLOSE_CANCEL_RETRY_SECONDS", 0.01)

    # Stubborn on demand rather than forever: a close that truly never yields would still
    # be pending at loop teardown, and the runner cancels outstanding tasks by waiting for
    # them -- so an unkillable one would hang the suite instead of failing it.
    relents = False

    async def ignores_cancellation_until_told() -> None:
        while True:
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                if relents:
                    raise

    close_in_background(ignores_cancellation_until_told(), "immovable dependency", timeout=0.01)

    def escalations() -> list[str]:
        return [
            record.message
            for record in caplog.get_records("call")
            if "immovable dependency" in record.message and "ignored a close cancellation" in record.message
        ]

    try:
        assert await eventually(lambda: len(escalations()) >= 1), "the ignored cancellation was never reported"

        # Many further ticks at the shortened interval. Their whole point is that they say
        # nothing, and silence is the one thing that cannot be polled for.
        await asyncio.sleep(0.3)

        assert len(escalations()) == 1, (
            f"an uncancellable close logged {len(escalations())} times, not once: a line per "
            f"{cleanup.CLOSE_CANCEL_RETRY_SECONDS}s for the life of the process"
        )
    finally:
        # Unconditionally, including when an assertion above fails: the close only stops
        # ignoring cancellation once this is set, and a still-running one would hang the
        # runner at loop teardown instead of letting the failure be reported.
        relents = True

    assert await eventually(lambda: not cleanup._pending_closes, timeout=5.0), "the close never ended"
