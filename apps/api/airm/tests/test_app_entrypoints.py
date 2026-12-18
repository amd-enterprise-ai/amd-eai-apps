# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

import asyncio
import importlib
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml
from starlette.datastructures import State

import app as app_module

# Captured at import, before the autouse fixture below shrinks it for speed. The chart
# coupling must be checked against the value production actually runs with.
#
# Reached through getattr for the same reason every other access in this file is: the
# monorepo has several packages named `app`, and mypy resolves the bare import to a
# different one than pytest does, so a direct attribute access fails the mypy hook.
PRODUCTION_STARTUP_RETRY_MAX_SECONDS = getattr(app_module, "STARTUP_RETRY_MAX_SECONDS")


@pytest.fixture(autouse=True)
def restore_consumer_task(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the module-global consumer_task, which startup_event assigns and no test resets.

    monkeypatch.setattr records the current value and restores it on teardown, so assigning the
    value back over itself is what arms that restore.
    """
    monkeypatch.setattr(app_module, "consumer_task", getattr(app_module, "consumer_task", None))


@pytest.fixture(autouse=True)
def fast_startup_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    """Shrink the startup retry budget so the suite does not spend it in real time.

    Only the durations shrink. The retry still runs, still shares one deadline across
    steps, and still gives up when the deadline passes, so every behaviour asserted below
    is the production one at a smaller scale.
    """
    monkeypatch.setattr(app_module, "STARTUP_RETRY_MAX_SECONDS", 0.5)
    monkeypatch.setattr(app_module, "STARTUP_RETRY_ATTEMPT_TIMEOUT_SECONDS", 0.5)
    monkeypatch.setattr(app_module, "STARTUP_RETRY_INITIAL_BACKOFF_SECONDS", 0.01)
    monkeypatch.setattr(app_module, "STARTUP_RETRY_MAX_BACKOFF_SECONDS", 0.01)


def test_main_module_runs_uvicorn() -> None:
    with patch("uvicorn.run", autospec=True) as mock_run:
        sys.modules.pop("app.__main__", None)
        importlib.import_module("app.__main__")

    mock_run.assert_called_once()


@pytest.mark.asyncio
@patch("app.dispose_db", new_callable=AsyncMock)
async def test_shutdown_event_without_consumer_task(
    mock_dispose_db: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app_module, "consumer_task", None)

    await getattr(app_module, "shutdown_event")(SimpleNamespace(state=State()))

    mock_dispose_db.assert_awaited_once()


@pytest.mark.asyncio
@patch("app.dispose_db", new_callable=AsyncMock)
async def test_shutdown_event_cancels_consumer_task_and_handles_cancelled_error(
    mock_dispose_db: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _CancelledTask:
        def __init__(self) -> None:
            self.cancel = MagicMock()

        def __await__(self):
            async def _raise_cancelled():
                raise asyncio.CancelledError()

            return _raise_cancelled().__await__()

    consumer_task = _CancelledTask()
    monkeypatch.setattr(app_module, "consumer_task", consumer_task)

    await getattr(app_module, "shutdown_event")(SimpleNamespace(state=State()))

    consumer_task.cancel.assert_called_once()
    mock_dispose_db.assert_awaited_once()


@pytest.mark.asyncio
@patch("app.start_metrics_server")
@patch("app.start_consuming_from_common_feedback_queue")
@patch("app.configure_queues_for_common_vhost", new_callable=AsyncMock)
@patch("app.configure_inbound_vhost", new_callable=AsyncMock)
@patch("app.init_prometheus_client")
@patch("app.init_keycloak_admin_client", new_callable=AsyncMock)
@patch("app.init_db")
async def test_startup_event_success(
    mock_init_db: MagicMock,
    mock_init_keycloak_admin_client: AsyncMock,
    mock_init_prometheus_client: MagicMock,
    mock_configure_inbound_vhost: AsyncMock,
    mock_configure_queues_for_common_vhost: AsyncMock,
    mock_start_consuming_from_common_feedback_queue: MagicMock,
    mock_start_metrics_server: MagicMock,
) -> None:
    app_lifespan = SimpleNamespace(state=State())
    mock_kc_client = MagicMock()
    mock_prom_client = MagicMock()
    mock_consumer_task = MagicMock()
    mock_init_keycloak_admin_client.return_value = mock_kc_client
    mock_init_prometheus_client.return_value = mock_prom_client
    mock_start_consuming_from_common_feedback_queue.return_value = mock_consumer_task

    await getattr(app_module, "startup_event")(app_lifespan)

    assert app_lifespan.state.keycloak_admin_client is mock_kc_client
    assert app_lifespan.state.prometheus_client is mock_prom_client
    mock_init_db.assert_called_once()
    mock_configure_inbound_vhost.assert_awaited_once()
    mock_configure_queues_for_common_vhost.assert_awaited_once()
    mock_start_metrics_server.assert_called_once()
    assert getattr(app_module, "consumer_task") is mock_consumer_task


@pytest.mark.asyncio
@patch("app.sys.exit", side_effect=SystemExit(1))
@patch("app.init_db", side_effect=Exception("db down"))
async def test_startup_event_exits_when_db_init_fails(mock_init_db: MagicMock, mock_exit: MagicMock) -> None:
    with pytest.raises(SystemExit):
        await getattr(app_module, "startup_event")(SimpleNamespace(state=State()))

    mock_init_db.assert_called_once()
    mock_exit.assert_called_once_with(1)


@pytest.mark.asyncio
@patch("app.sys.exit", side_effect=SystemExit(1))
@patch("app.init_keycloak_admin_client", new_callable=AsyncMock, side_effect=Exception("kc down"))
@patch("app.init_db")
async def test_startup_event_exits_when_keycloak_init_fails(
    mock_init_db: MagicMock,
    mock_init_keycloak_admin_client: AsyncMock,
    mock_exit: MagicMock,
) -> None:
    with pytest.raises(SystemExit):
        await getattr(app_module, "startup_event")(SimpleNamespace(state=State()))

    mock_init_db.assert_called_once()
    assert mock_init_keycloak_admin_client.await_count >= 2, "a dependency that stays down must be retried"
    mock_exit.assert_called_once_with(1)


@pytest.mark.asyncio
@patch("app.start_metrics_server")
@patch("app.start_consuming_from_common_feedback_queue")
@patch("app.configure_queues_for_common_vhost", new_callable=AsyncMock)
@patch("app.configure_inbound_vhost", new_callable=AsyncMock)
@patch("app.init_prometheus_client", side_effect=Exception("prom fail"))
@patch("app.init_keycloak_admin_client", new_callable=AsyncMock)
@patch("app.init_db")
async def test_startup_event_continues_when_prometheus_init_fails(
    mock_init_db: MagicMock,
    mock_init_keycloak_admin_client: AsyncMock,
    mock_init_prometheus_client: MagicMock,
    mock_configure_inbound_vhost: AsyncMock,
    mock_configure_queues_for_common_vhost: AsyncMock,
    _mock_start_consuming_from_common_feedback_queue: MagicMock,
    _mock_start_metrics_server: MagicMock,
) -> None:
    app_lifespan = SimpleNamespace(state=State())

    await getattr(app_module, "startup_event")(app_lifespan)

    mock_init_db.assert_called_once()
    mock_init_keycloak_admin_client.assert_awaited_once()
    mock_init_prometheus_client.assert_called_once()
    mock_configure_inbound_vhost.assert_awaited_once()
    mock_configure_queues_for_common_vhost.assert_awaited_once()


@pytest.mark.asyncio
@patch("app.sys.exit", side_effect=SystemExit(1))
@patch("app.configure_queues_for_common_vhost", new_callable=AsyncMock, side_effect=Exception("queue fail"))
@patch("app.configure_inbound_vhost", new_callable=AsyncMock)
@patch("app.init_prometheus_client")
@patch("app.init_keycloak_admin_client", new_callable=AsyncMock)
@patch("app.init_db")
async def test_startup_event_exits_when_queue_setup_fails(
    mock_init_db: MagicMock,
    mock_init_keycloak_admin_client: AsyncMock,
    mock_init_prometheus_client: MagicMock,
    mock_configure_inbound_vhost: AsyncMock,
    mock_configure_queues_for_common_vhost: AsyncMock,
    mock_exit: MagicMock,
) -> None:
    with pytest.raises(SystemExit):
        await getattr(app_module, "startup_event")(SimpleNamespace(state=State()))

    mock_init_db.assert_called_once()
    mock_init_keycloak_admin_client.assert_awaited_once()
    mock_init_prometheus_client.assert_called_once()
    mock_configure_inbound_vhost.assert_awaited_once()
    assert mock_configure_queues_for_common_vhost.await_count >= 2, "a dependency that stays down must be retried"
    mock_exit.assert_called_once_with(1)


@pytest.mark.asyncio
@patch("app.sys.exit", side_effect=SystemExit(1))
@patch("app.start_metrics_server", side_effect=Exception("metrics fail"))
@patch("app.start_consuming_from_common_feedback_queue")
@patch("app.configure_queues_for_common_vhost", new_callable=AsyncMock)
@patch("app.configure_inbound_vhost", new_callable=AsyncMock)
@patch("app.init_prometheus_client")
@patch("app.init_keycloak_admin_client", new_callable=AsyncMock)
@patch("app.init_db")
async def test_startup_event_exits_when_metrics_server_fails(
    mock_init_db: MagicMock,
    mock_init_keycloak_admin_client: AsyncMock,
    mock_init_prometheus_client: MagicMock,
    mock_configure_inbound_vhost: AsyncMock,
    mock_configure_queues_for_common_vhost: AsyncMock,
    _mock_start_consuming_from_common_feedback_queue: MagicMock,
    mock_start_metrics_server: MagicMock,
    mock_exit: MagicMock,
) -> None:
    with pytest.raises(SystemExit):
        await getattr(app_module, "startup_event")(SimpleNamespace(state=State()))

    mock_init_db.assert_called_once()
    mock_init_keycloak_admin_client.assert_awaited_once()
    mock_init_prometheus_client.assert_called_once()
    mock_configure_inbound_vhost.assert_awaited_once()
    mock_configure_queues_for_common_vhost.assert_awaited_once()
    mock_start_metrics_server.assert_called_once()
    mock_exit.assert_called_once_with(1)


@pytest.mark.asyncio
@patch("app.start_metrics_server")
@patch("app.start_consuming_from_common_feedback_queue")
@patch("app.configure_queues_for_common_vhost", new_callable=AsyncMock)
@patch("app.configure_inbound_vhost", new_callable=AsyncMock)
@patch("app.init_prometheus_client")
@patch("app.init_keycloak_admin_client", new_callable=AsyncMock)
@patch("app.init_db")
async def test_startup_event_survives_a_keycloak_that_is_still_starting(
    mock_init_db: MagicMock,
    mock_init_keycloak_admin_client: AsyncMock,
    mock_init_prometheus_client: MagicMock,
    mock_configure_inbound_vhost: AsyncMock,
    mock_configure_queues_for_common_vhost: AsyncMock,
    mock_start_consuming_from_common_feedback_queue: MagicMock,
    mock_start_metrics_server: MagicMock,
) -> None:
    """Keycloak has no init-container gate, so a blip must not exit the process.

    sys.exit is deliberately left unpatched: a regression to fatal-on-transient-failure
    escapes as SystemExit and fails this test.
    """
    mock_kc_client = MagicMock()
    mock_init_keycloak_admin_client.side_effect = [ConnectionError("keycloak still starting"), mock_kc_client]
    app_lifespan = SimpleNamespace(state=State())

    await getattr(app_module, "startup_event")(app_lifespan)

    assert app_lifespan.state.keycloak_admin_client is mock_kc_client
    assert mock_init_keycloak_admin_client.await_count == 2
    mock_start_metrics_server.assert_called_once()


@pytest.mark.asyncio
@patch("app.start_metrics_server")
@patch("app.start_consuming_from_common_feedback_queue")
@patch("app.configure_queues_for_common_vhost", new_callable=AsyncMock)
@patch("app.configure_inbound_vhost", new_callable=AsyncMock)
@patch("app.init_prometheus_client")
@patch("app.init_keycloak_admin_client", new_callable=AsyncMock)
@patch("app.init_db")
async def test_startup_event_survives_a_rabbitmq_management_api_that_is_still_starting(
    mock_init_db: MagicMock,
    mock_init_keycloak_admin_client: AsyncMock,
    mock_init_prometheus_client: MagicMock,
    mock_configure_inbound_vhost: AsyncMock,
    mock_configure_queues_for_common_vhost: AsyncMock,
    mock_start_consuming_from_common_feedback_queue: MagicMock,
    mock_start_metrics_server: MagicMock,
) -> None:
    """The chart waits on RabbitMQ's AMQP port only; the management API can lag behind it."""
    mock_configure_inbound_vhost.side_effect = [ConnectionError("management api still starting"), None]
    mock_consumer_task = MagicMock()
    mock_start_consuming_from_common_feedback_queue.return_value = mock_consumer_task

    await getattr(app_module, "startup_event")(SimpleNamespace(state=State()))

    assert mock_configure_inbound_vhost.await_count == 2
    mock_configure_queues_for_common_vhost.assert_awaited_once()
    assert getattr(app_module, "consumer_task") is mock_consumer_task


@pytest.mark.asyncio
@patch("app.configure_queues_for_common_vhost", new_callable=AsyncMock)
@patch("app.configure_inbound_vhost", new_callable=AsyncMock)
@patch("app.init_prometheus_client")
@patch("app.init_keycloak_admin_client", new_callable=AsyncMock)
@patch("app.init_db")
async def test_startup_retry_budget_is_shared_across_dependencies(
    mock_init_db: MagicMock,
    mock_init_keycloak_admin_client: AsyncMock,
    mock_init_prometheus_client: MagicMock,
    mock_configure_inbound_vhost: AsyncMock,
    mock_configure_queues_for_common_vhost: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Total retry time is bounded by one budget, not by budget * number of retried steps.

    A per-step budget multiplies, and the kubelet kills the container once elapsed startup
    passes the chart's startupProbe budget -- which makes the retry worse than useless,
    because it converts a fast restart into a slow one.

    Asserted on the deadline every retried step is handed, not on how long the suite took
    to get there. A wall-clock bound has to sit between one budget and two, so it is a
    proxy for the real property that a loaded runner can push across the line; this is the
    property itself, and it holds at any scheduling speed. The broker's attempt count is
    asserted too, because a deadline nobody retries against proves nothing.

    The budget is generous and the backoff tiny so the outcome never depends on scheduling
    speed: the broker step fails once, provably retries, and the second attempt ends the
    run with SystemExit instead of waiting for the budget to run out.
    """
    monkeypatch.setattr(app_module, "STARTUP_RETRY_MAX_SECONDS", 30.0)
    monkeypatch.setattr(app_module, "STARTUP_RETRY_ATTEMPT_TIMEOUT_SECONDS", 30.0)
    monkeypatch.setattr(app_module, "STARTUP_RETRY_INITIAL_BACKOFF_SECONDS", 0.001)
    monkeypatch.setattr(app_module, "STARTUP_RETRY_MAX_BACKOFF_SECONDS", 0.001)
    mock_configure_inbound_vhost.side_effect = [ConnectionError("down"), SystemExit(1)]

    deadlines: list[float] = []
    real_retry = getattr(app_module, "retry_startup_dependency")

    async def recording_retry(description: str, step: object, deadline: float) -> object:
        deadlines.append(deadline)
        return await real_retry(description, step, deadline)

    monkeypatch.setattr(app_module, "retry_startup_dependency", recording_retry)

    with pytest.raises(SystemExit):
        await getattr(app_module, "startup_event")(SimpleNamespace(state=State()))

    assert mock_init_keycloak_admin_client.await_count == 1
    assert mock_configure_inbound_vhost.await_count == 2, (
        "the second step must have actually retried against that deadline"
    )
    assert len(deadlines) >= 2, f"only {len(deadlines)} step(s) went through the retry at all"
    assert len(set(deadlines)) == 1, (
        f"each step got its own deadline {deadlines}; a per-step budget multiplies by the "
        f"number of steps and overruns the startupProbe window"
    )


def test_chart_retry_budget_default_matches_the_app_default() -> None:
    """The chart's retry budget default and the app's must be the same number.

    `helm/INSTALL.md` quotes one figure ("90s by default") for both, and the chart passes
    its value to the container, so a drift here makes the operator docs wrong for whichever
    side moved.

    Only the defaults are compared. Whether the rendered pod actually receives that value,
    and whether its startupProbe outlasts it, are properties of the rendered manifest --
    asserted against real `helm template` output in CI,
    because a values file cannot show a mis-wired env or a mis-derived probe.
    """
    chart_values = Path(__file__).resolve().parents[4] / "helm/airm/charts/airm-api/values.yaml"
    backend = yaml.safe_load(chart_values.read_text())["airm"]["backend"]

    assert backend["startupRetryMaxSeconds"] == PRODUCTION_STARTUP_RETRY_MAX_SECONDS, (
        f"chart default is {backend['startupRetryMaxSeconds']}s but the app default is "
        f"{PRODUCTION_STARTUP_RETRY_MAX_SECONDS}s; helm/INSTALL.md quotes one number for both"
    )


@pytest.mark.asyncio
async def test_retry_reports_the_last_dependency_failure_when_the_budget_expires(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Running out of budget must not swallow what the dependency actually said.

    "not ready within the startup retry budget" on its own is indistinguishable between a
    refused connection, rejected credentials and a host that never answered -- and the
    startup log is the only diagnostic an operator gets for a container that exited.

    The backoff is set above the budget on purpose, so the first sleep is clamped to the
    remaining budget and the loop deterministically leaves through the deadline branch
    rather than the immediately-after-an-attempt branch, which re-raises directly.
    """
    budget = 0.5
    monkeypatch.setattr(app_module, "STARTUP_RETRY_INITIAL_BACKOFF_SECONDS", budget * 10)
    monkeypatch.setattr(app_module, "STARTUP_RETRY_ATTEMPT_TIMEOUT_SECONDS", budget * 10)
    failure = ConnectionRefusedError("keycloak refused the connection")

    async def always_failing() -> None:
        raise failure

    deadline = asyncio.get_running_loop().time() + budget

    with pytest.raises(TimeoutError) as raised:
        await getattr(app_module, "retry_startup_dependency")("Keycloak admin client", always_failing, deadline)

    assert raised.value.__cause__ is failure, "the deadline error must carry the dependency's own failure"
    assert "Keycloak admin client" in str(raised.value)


@pytest.mark.asyncio
async def test_retry_reports_the_last_dependency_failure_when_the_final_attempt_hangs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A hung final attempt must not escape as asyncio.timeout's own bare TimeoutError.

    This is the case the retry exists for -- a dependency that accepts the connection and
    never answers. Both diagnostics must survive it: the descriptive message naming the
    dependency, and the attempt's own error as __cause__. It leaves through the
    clamped-sleep branch, not the deadline branch, which is why the fast-failure test
    above does not cover it.
    """
    budget = 0.4
    monkeypatch.setattr(app_module, "STARTUP_RETRY_MAX_SECONDS", budget)
    monkeypatch.setattr(app_module, "STARTUP_RETRY_ATTEMPT_TIMEOUT_SECONDS", budget * 10)
    monkeypatch.setattr(app_module, "STARTUP_RETRY_INITIAL_BACKOFF_SECONDS", budget * 10)

    async def hangs_forever() -> None:
        await asyncio.sleep(3600)

    deadline = asyncio.get_running_loop().time() + budget

    with pytest.raises(TimeoutError) as raised:
        await getattr(app_module, "retry_startup_dependency")("RabbitMQ management API", hangs_forever, deadline)

    assert "RabbitMQ management API" in str(raised.value), "the failing dependency must be named"
    assert "attempts" in str(raised.value), "the descriptive deadline message must survive"
    assert isinstance(raised.value.__cause__, TimeoutError), "the hung attempt's own error must be chained"


@pytest.mark.asyncio
async def test_retry_never_sleeps_past_the_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    """The backoff sleep is clamped to the remaining budget.

    Unclamped, a backoff longer than the budget overshoots it wholesale: the startupProbe
    is sized against STARTUP_RETRY_MAX_SECONDS, so an overshoot is exactly the mid-retry
    kill the budget exists to prevent.
    """
    budget = 0.3
    monkeypatch.setattr(app_module, "STARTUP_RETRY_MAX_SECONDS", budget)
    monkeypatch.setattr(app_module, "STARTUP_RETRY_ATTEMPT_TIMEOUT_SECONDS", budget)
    monkeypatch.setattr(app_module, "STARTUP_RETRY_INITIAL_BACKOFF_SECONDS", budget * 20)
    monkeypatch.setattr(app_module, "STARTUP_RETRY_MAX_BACKOFF_SECONDS", budget * 20)

    async def fails_fast() -> None:
        raise ConnectionRefusedError("down")

    loop = asyncio.get_running_loop()
    started = loop.time()

    with pytest.raises(TimeoutError):
        await getattr(app_module, "retry_startup_dependency")("Keycloak admin client", fails_fast, started + budget)

    elapsed = loop.time() - started
    assert elapsed < budget * 3, f"slept {elapsed:.2f}s against a {budget:.2f}s budget; the backoff was not clamped"


@pytest.mark.asyncio
async def test_retry_never_lets_one_attempt_outlive_the_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    """The per-attempt timeout is clamped to the remaining budget.

    Unclamped, a hung attempt runs for the whole attempt timeout regardless of how little
    budget is left, so the deadline is overshot by up to that timeout.
    """
    budget = 0.3
    monkeypatch.setattr(app_module, "STARTUP_RETRY_MAX_SECONDS", budget)
    monkeypatch.setattr(app_module, "STARTUP_RETRY_ATTEMPT_TIMEOUT_SECONDS", budget * 20)
    monkeypatch.setattr(app_module, "STARTUP_RETRY_INITIAL_BACKOFF_SECONDS", 0.01)

    async def hangs_forever() -> None:
        await asyncio.sleep(3600)

    loop = asyncio.get_running_loop()
    started = loop.time()

    with pytest.raises(TimeoutError):
        await getattr(app_module, "retry_startup_dependency")("Keycloak admin client", hangs_forever, started + budget)

    elapsed = loop.time() - started
    assert elapsed < budget * 3, (
        f"one attempt ran {elapsed:.2f}s against a {budget:.2f}s budget; the attempt timeout was not clamped"
    )


@pytest.mark.asyncio
async def test_retry_backs_off_exponentially_up_to_the_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    """Successive waits double and then hold at the cap, instead of hammering a sick host.

    asyncio.sleep is replaced so the schedule is asserted directly rather than inferred
    from wall-clock timing, which would make the test both slow and flaky.
    """
    monkeypatch.setattr(app_module, "STARTUP_RETRY_INITIAL_BACKOFF_SECONDS", 1.0)
    monkeypatch.setattr(app_module, "STARTUP_RETRY_MAX_BACKOFF_SECONDS", 4.0)
    monkeypatch.setattr(app_module, "STARTUP_RETRY_ATTEMPT_TIMEOUT_SECONDS", 100.0)
    slept: list[float] = []

    class EnoughSamples(Exception):
        """Stops the retry loop from inside the sleep, once the schedule is known."""

    async def record_sleep(seconds: float) -> None:
        slept.append(seconds)
        if len(slept) == 5:
            raise EnoughSamples

    monkeypatch.setattr(asyncio, "sleep", record_sleep)

    async def fails_fast() -> None:
        raise ConnectionRefusedError("down")

    # A generous deadline so the schedule, not the budget, decides each wait.
    deadline = asyncio.get_running_loop().time() + 100.0

    with pytest.raises(EnoughSamples):
        await getattr(app_module, "retry_startup_dependency")("Keycloak admin client", fails_fast, deadline)

    assert slept == [1.0, 2.0, 4.0, 4.0, 4.0], f"unexpected backoff schedule: {slept}"


@pytest.mark.asyncio
async def test_retry_does_not_blame_a_dependency_it_never_contacted() -> None:
    """A step starved by an earlier one must not be reported as "not ready".

    The budget is shared, so the last step can find it already spent and never make a
    single call. Reporting that as "was not ready ... after 0 attempts" blames a host
    nobody has spoken to and sends whoever reads the startup log after the wrong
    component -- the opposite of what the chained diagnostics exist for.
    """
    called = False

    async def never_called() -> None:
        nonlocal called
        called = True

    already_spent = asyncio.get_running_loop().time() - 1

    with pytest.raises(TimeoutError) as raised:
        await getattr(app_module, "retry_startup_dependency")("RabbitMQ management API", never_called, already_spent)

    assert not called, "the step must not have been attempted at all"
    assert "never attempted" in str(raised.value), f"misleading message: {raised.value}"
    assert "earlier dependency" in str(raised.value)
    assert raised.value.__cause__ is None, "there is no failure to chain: nothing was contacted"


@pytest.mark.parametrize("value", ["inf", "-inf", "nan", "0", "-5", "90s", ""])
def test_startup_timing_rejects_values_that_cannot_bound_a_deadline(
    value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A budget that cannot expire must fail the import, not hang the pod.

    `inf` and `nan` both make `remaining <= 0` false forever, so the retry loop never
    reaches its deadline branch and startup runs past the probe window -- the failure the
    retry exists to prevent. A non-positive budget disables the retry silently instead.

    Asserted against the reader rather than through `importlib.reload`: a reload that
    raises part-way leaves this module half-built, which breaks whichever unrelated test
    runs next.
    """
    monkeypatch.setenv("STARTUP_RETRY_MAX_SECONDS", value)

    with pytest.raises(ValueError, match="STARTUP_RETRY_MAX_SECONDS must be a positive, finite number"):
        getattr(app_module, "_startup_seconds")("STARTUP_RETRY_MAX_SECONDS", "90")


@pytest.mark.parametrize("value", ["90", "90.5", "0.5"])
def test_startup_timing_accepts_any_positive_finite_budget(value: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The guard must reject only what cannot bound a deadline, not merely unusual values.

    Asserted against the reader directly rather than through a module reload: reloading
    re-registers this module's Prometheus collectors, so it can only be used where the
    reload is expected to fail before reaching them.
    """
    monkeypatch.setenv("STARTUP_RETRY_MAX_SECONDS", value)

    assert getattr(app_module, "_startup_seconds")("STARTUP_RETRY_MAX_SECONDS", "90") == float(value)


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("STARTUP_RETRY_MAX_SECONDS", "inf"),
        ("STARTUP_RETRY_ATTEMPT_TIMEOUT_SECONDS", "90s"),
    ],
)
def test_a_misconfigured_budget_kills_the_process_at_import(variable: str, value: str) -> None:
    """The guard has to fail the *import*, which is the only thing that kills a bad pod.

    Calling the reader proves the reader. It does not prove the module actually runs it on
    the way up, and a guard wired to nothing is indistinguishable from a guard that works
    right until the pod it was written for hangs instead of dying. Importing for real is
    the only assertion that covers the wiring, so it happens in a subprocess: the failure
    being asserted is a half-initialised module, which is precisely what must not be left
    behind in this one.
    """
    result = subprocess.run(
        [sys.executable, "-c", "import app"],
        cwd=Path(__file__).resolve().parent.parent,
        env={**os.environ, variable: value},
        capture_output=True,
        text=True,
    )

    assert result.returncode != 0, f"a {value!r} budget started the app instead of killing it: {result.stdout}"
    assert f"{variable} must be a positive, finite number of seconds" in result.stderr, (
        f"the import failed without naming the offending variable: {result.stderr[-2000:]}"
    )
