# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from aio_pika import abc
from aio_pika.exceptions import AMQPConnectionError
from pamqp.exceptions import AMQPInternalError

from app.messaging import connector
from app.messaging.connector import (
    __cluster_connections,
    delete_connection_to_cluster_vhost,
    discard_common_vhost_connection,
    get_connection_to_cluster_vhost,
    get_connection_to_common_vhost,
    init_connection,
)
from app.utilities import cleanup
from tests.async_helpers import eventually  # type: ignore[attr-defined]


@pytest.fixture(autouse=True)
def _reset_connection_cache() -> None:
    __cluster_connections.clear()
    connector.__connection_to_common_vhost = None
    connector.__channel_for_common_vhost = None


@pytest.fixture(autouse=True)
def _drain_pending_closes():
    """Stop one test's in-flight closes leaking into the next test's assertions.

    Mirrors the fixture in tests/utilities/test_cleanup.py. This module deliberately starts
    a close that never finishes, and `_pending_closes` is module-global while the event
    loop is function-scoped. The task happens to be drained today when the loop is torn
    down, but that is incidental: draining it here is what makes the guarantee explicit and
    independent of how a later test, or a different worker, happens to be scheduled.
    """
    yield
    for task in list(cleanup._pending_closes):
        task.cancel()
    cleanup._pending_closes.clear()


@pytest.mark.asyncio
async def test_rabbitmq_connection_successful(rabbitmq_service):
    docker_ip, port = rabbitmq_service
    connection = None
    channel = None

    try:
        connection, channel = await init_connection(
            host=docker_ip, port=port, vhost="vh_airm_common", username="guest", password="guest"
        )

        assert connection is not None
        assert not connection.is_closed
        assert channel is not None
        assert not channel.is_closed

    finally:
        # Cleanup
        if channel and not channel.is_closed:
            await channel.close()
        if connection and not connection.is_closed:
            await connection.close()


@pytest.mark.asyncio
async def test_rabbitmq_connection_invalid_host():
    connection = None
    channel = None

    try:
        with pytest.raises((ConnectionError, AMQPConnectionError)) as exc_info:
            connection, channel = await init_connection(
                host="non_existent_host", port=5672, vhost="vh_airm_common", username="guest", password="guest"
            )
        error_msg = str(exc_info.value).lower()
        assert any(
            x in error_msg
            for x in [
                "nodename nor servname provided",
                "name or service not known",
                "temporary failure in name resolution",
                "no address associated with hostname",
                "getaddrinfo failed",
            ]
        )
        assert connection is None
        assert channel is None
    finally:
        if channel and not channel.is_closed:
            await channel.close()
        if connection and not connection.is_closed:
            await connection.close()


@pytest.mark.asyncio
async def test_rabbitmq_connection_invalid_port(rabbitmq_service):
    docker_ip, _ = rabbitmq_service
    connection = None
    channel = None

    try:
        with pytest.raises((ConnectionError, AMQPConnectionError)) as exc_info:
            connection, channel = await init_connection(
                host=docker_ip, port=9999, vhost="vh_airm_common", username="guest", password="guest"
            )
        error_msg = str(exc_info.value).lower()
        assert any(
            x in error_msg
            for x in [
                "connect call failed",
                "connection refused",
                "errno",
                "remote computer refused the network connection",
                "getaddrinfo failed",
            ]
        )
        assert connection is None
        assert channel is None
    finally:
        if channel and not channel.is_closed:
            await channel.close()
        if connection and not connection.is_closed:
            await connection.close()


@pytest.mark.asyncio
async def test_rabbitmq_connection_invalid_creds(rabbitmq_service):
    docker_ip, port = rabbitmq_service
    connection = None
    channel = None

    try:
        with pytest.raises(AMQPConnectionError) as exc_info:
            connection, channel = await init_connection(
                host=docker_ip, port=port, vhost="vh_airm_common", username="invalid_user", password="invalid_password"
            )
        assert "ACCESS_REFUSED" in str(exc_info.value)
        assert connection is None
        assert channel is None
    finally:
        if channel and not channel.is_closed:
            await channel.close()
        if connection and not connection.is_closed:
            await connection.close()


@pytest.mark.asyncio
async def test_rabbitmq_connection_invalid_vhost(rabbitmq_service):
    """Test connection fails with invalid vhost."""
    docker_ip, port = rabbitmq_service
    connection = None
    channel = None

    try:
        with pytest.raises((AMQPConnectionError, AMQPInternalError)) as exc_info:
            connection, channel = await init_connection(
                host=docker_ip, port=port, vhost="invalid_vhost", username="guest", password="guest"
            )
        # Either exception message is acceptable
        assert any(msg in str(exc_info.value) for msg in ["NOT_FOUND", "Connection.OpenOk"])
        assert connection is None
        assert channel is None
    finally:
        if channel and not channel.is_closed:
            await channel.close()
        if connection and not connection.is_closed:
            await connection.close()


@pytest.mark.asyncio
@patch("app.messaging.connector.init_connection")
async def test_get_connection_to_cluster_vhost(mock_init_connection):
    cluster_id = uuid4()
    mock_connection = AsyncMock(spec=abc.AbstractConnection)
    mock_channel = AsyncMock(spec=abc.AbstractChannel)
    mock_init_connection.return_value = (mock_connection, mock_channel)

    connection, channel = await get_connection_to_cluster_vhost(
        cluster_id, host="localhost", port=5672, username="guest", password="guest"
    )

    assert connection == mock_connection
    assert channel == mock_channel
    mock_init_connection.assert_awaited_once()
    assert cluster_id in __cluster_connections
    assert __cluster_connections[cluster_id] == (mock_connection, mock_channel)


@pytest.mark.asyncio
@patch("app.messaging.connector.init_connection")
async def test_get_connection_to_common_vhost(mock_init_connection):
    cluster_id = uuid4()
    mock_connection = AsyncMock(spec=abc.AbstractConnection)
    mock_channel = AsyncMock(spec=abc.AbstractChannel)
    mock_init_connection.return_value = (mock_connection, mock_channel)

    connection, channel = await get_connection_to_common_vhost(
        host="localhost", port=5672, vhost=f"vh_{cluster_id}", username="guest", password="guest"
    )
    assert connection == mock_connection
    assert channel == mock_channel
    mock_init_connection.assert_awaited_once()


@pytest.mark.asyncio
@patch("app.messaging.connector.init_connection")
async def test_reuse_existing_connection(mock_init_connection):
    cluster_id = uuid4()
    mock_connection = AsyncMock(spec=abc.AbstractConnection)
    mock_channel = AsyncMock(spec=abc.AbstractChannel)
    mock_init_connection.return_value = (mock_connection, mock_channel)

    connection1, channel1 = await get_connection_to_cluster_vhost(
        cluster_id, host="localhost", port=5672, username="guest", password="guest"
    )
    assert connection1 == mock_connection
    assert channel1 == mock_channel
    mock_init_connection.assert_awaited_once()

    mock_connection.is_closed = False
    mock_channel.is_closed = False

    connection2, channel2 = await get_connection_to_cluster_vhost(
        cluster_id, host="localhost", port=5672, username="guest", password="guest"
    )
    assert connection2 == connection1
    assert channel2 == channel1
    mock_init_connection.assert_awaited_once()  # Ensure init_connection is not awaited again

    assert cluster_id in __cluster_connections
    assert __cluster_connections[cluster_id] == (mock_connection, mock_channel)


@pytest.mark.asyncio
@patch("app.messaging.connector.init_connection")
async def test_get_connection_to_common_vhost_reuses_open_connection(mock_init_connection):
    open_connection = AsyncMock(spec=abc.AbstractConnection)
    open_connection.is_closed = False
    open_channel = AsyncMock(spec=abc.AbstractChannel)
    open_channel.is_closed = False
    connector.__connection_to_common_vhost = open_connection
    connector.__channel_for_common_vhost = open_channel

    connection, channel = await get_connection_to_common_vhost(
        host="localhost",
        port=5672,
        vhost="vh_airm_common",
        username="guest",
        password="guest",
    )

    assert connection is open_connection
    assert channel is open_channel
    mock_init_connection.assert_not_called()


@pytest.mark.asyncio
@patch("app.messaging.connector.RobustConnection")
async def test_init_connection_encodes_vhost(mock_robust_connection: MagicMock) -> None:
    fake_channel = AsyncMock(spec=abc.AbstractChannel)
    fake_connection = AsyncMock(spec=abc.AbstractRobustConnection)
    fake_connection.channel = AsyncMock(return_value=fake_channel)
    mock_robust_connection.return_value = fake_connection

    await init_connection(host="localhost", port=5672, vhost="vh/with/slash", username="guest", password="guest")

    mock_robust_connection.assert_called_once_with("amqp://guest:guest@localhost:5672/vh%2Fwith%2Fslash")


@pytest.mark.asyncio
async def test_delete_connection_to_cluster_vhost_closes_and_removes_entry():
    cluster_id = uuid4()
    connection = MagicMock()
    connection.close = AsyncMock()
    channel = MagicMock()
    channel.close = AsyncMock()
    __cluster_connections[cluster_id] = (connection, channel)

    await delete_connection_to_cluster_vhost(cluster_id)

    connection.close.assert_awaited_once()
    channel.close.assert_awaited_once()
    assert cluster_id not in __cluster_connections


@pytest.mark.asyncio
@patch("app.messaging.connector.logger.warning", autospec=True)
async def test_delete_connection_to_cluster_vhost_warns_when_missing(mock_warning):
    cluster_id = uuid4()
    __cluster_connections.pop(cluster_id, None)

    await delete_connection_to_cluster_vhost(cluster_id)

    mock_warning.assert_called_once()


@pytest.mark.asyncio
@patch("app.messaging.connector.logger.error", autospec=True)
async def test_delete_connection_to_cluster_vhost_logs_error_on_exception(mock_error):
    cluster_id = uuid4()
    connection = AsyncMock(spec=abc.AbstractConnection)
    channel = AsyncMock(spec=abc.AbstractChannel)
    connection.close.side_effect = RuntimeError("close failed")
    __cluster_connections[cluster_id] = (connection, channel)

    await delete_connection_to_cluster_vhost(cluster_id)

    mock_error.assert_called_once()


@pytest.mark.asyncio
@patch("app.messaging.connector.init_connection")
async def test_get_connection_to_cluster_vhost_reconnects_when_cached_objects_closed(mock_init_connection):
    cluster_id = uuid4()
    closed_connection = AsyncMock(spec=abc.AbstractConnection)
    closed_connection.is_closed = True
    closed_channel = AsyncMock(spec=abc.AbstractChannel)
    closed_channel.is_closed = True
    __cluster_connections[cluster_id] = (closed_connection, closed_channel)

    fresh_connection = AsyncMock(spec=abc.AbstractConnection)
    fresh_channel = AsyncMock(spec=abc.AbstractChannel)
    mock_init_connection.return_value = (fresh_connection, fresh_channel)

    connection, channel = await get_connection_to_cluster_vhost(
        cluster_id, host="localhost", port=5672, username="guest", password="guest"
    )

    assert connection is fresh_connection
    assert channel is fresh_channel
    mock_init_connection.assert_awaited_once()


@pytest.mark.asyncio
@patch("app.messaging.connector.init_connection")
async def test_get_connection_to_cluster_vhost_does_not_cache_when_connection_is_none(mock_init_connection):
    cluster_id = uuid4()
    mock_channel = AsyncMock(spec=abc.AbstractChannel)
    mock_init_connection.return_value = (None, mock_channel)

    connection, channel = await get_connection_to_cluster_vhost(
        cluster_id, host="localhost", port=5672, username="guest", password="guest"
    )

    assert connection is None
    assert channel is mock_channel
    assert cluster_id not in __cluster_connections


@pytest.mark.asyncio
@patch("app.messaging.connector.RobustConnection")
async def test_init_connection_closes_the_connection_when_the_channel_handshake_is_cancelled(
    mock_robust_connection: MagicMock,
) -> None:
    """A cancelled handshake must not strand a live connection with no owner.

    init_connection only returns the pair once the channel opens, and the caller records it
    only on return -- so a connection created here and then abandoned can never be closed
    by anyone. RobustConnection.connect() has also already started a background reconnect task
    behind it. Cancellation is the realistic trigger: the startup retry bounds each attempt with
    asyncio.timeout, which cancels whatever is in flight.
    """
    mock_connection = AsyncMock(spec=abc.AbstractRobustConnection)
    mock_connection.channel.side_effect = asyncio.CancelledError
    mock_robust_connection.return_value = mock_connection

    with pytest.raises(asyncio.CancelledError):
        await init_connection(host="localhost", port=5672, vhost="vh_airm_common", username="u", password="p")

    # The close is deliberately not awaited by the caller, so let the background
    # task it scheduled actually run before asserting on it.
    await eventually(lambda: mock_connection.close.await_count >= 1)
    mock_connection.close.assert_awaited_once()


@pytest.mark.asyncio
@patch("app.messaging.connector.RobustConnection")
async def test_init_connection_closes_the_connection_when_the_channel_handshake_fails(
    mock_robust_connection: MagicMock,
) -> None:
    """Same leak, ordinary-exception flavour: a broker that accepts TCP then rejects the channel."""
    mock_connection = AsyncMock(spec=abc.AbstractRobustConnection)
    mock_connection.channel.side_effect = AMQPInternalError("channel refused", None)
    mock_robust_connection.return_value = mock_connection

    with pytest.raises(AMQPInternalError):
        await init_connection(host="localhost", port=5672, vhost="vh_airm_common", username="u", password="p")

    # The close is deliberately not awaited by the caller, so let the background
    # task it scheduled actually run before asserting on it.
    await eventually(lambda: mock_connection.close.await_count >= 1)
    mock_connection.close.assert_awaited_once()


@pytest.mark.asyncio
@patch("app.messaging.connector.RobustConnection")
async def test_init_connection_does_not_wait_for_a_hung_close(mock_robust_connection: MagicMock) -> None:
    """Releasing the stranded connection must not extend the attempt being torn down.

    This runs inside a startup attempt that the retry's per-attempt timeout has already
    cancelled, and the shared startup deadline is meant to be exact. Waiting here -- even
    briefly, and even with a bound -- overshoots that deadline once per retried step, so
    the failure must propagate immediately and leave the close running behind it.
    """
    mock_connection = AsyncMock(spec=abc.AbstractRobustConnection)
    mock_connection.channel.side_effect = AMQPInternalError("channel refused", None)

    async def close_hangs() -> None:
        await asyncio.sleep(3600)

    mock_connection.close.side_effect = close_hangs
    mock_robust_connection.return_value = mock_connection

    # The bound is far below the 3600s hang and far above any loaded runner's scheduling
    # delay: awaiting the close times out here, while a prompt failure never comes near it.
    with pytest.raises(AMQPInternalError):
        await asyncio.wait_for(
            init_connection(host="localhost", port=5672, vhost="vh_airm_common", username="u", password="p"),
            timeout=10,
        )

    assert len(cleanup._pending_closes) == 1
    assert not next(iter(cleanup._pending_closes)).done(), "the close must still be running behind the failure"


@pytest.mark.asyncio
@patch("app.messaging.connector.RobustConnection")
async def test_init_connection_closes_the_connection_when_the_connect_itself_is_cancelled(
    mock_robust_connection: MagicMock,
) -> None:
    """Cancelling the connect -- not the channel -- must still release the connection.

    This is the bigger of the two leaks and the one the retry newly triggers.
    `RobustConnection.connect()` starts its background reconnection task *before* it
    awaits, so a cancellation here leaves that task reconnecting forever. Building the
    connection explicitly rather than through `connect_robust` is what makes it reachable:
    the convenience wrapper cannot hand back a connection it did not finish building, so
    the reference would be lost with the exception.

    On the all-attempts-fail path the orphan dies with the process; on the success path --
    attempt 1 hangs, attempt 2 connects -- it would outlive startup in a long-running API
    process, hammering the broker from a task nobody holds.
    """
    mock_connection = AsyncMock(spec=abc.AbstractRobustConnection)
    mock_connection.connect.side_effect = asyncio.CancelledError
    mock_robust_connection.return_value = mock_connection

    with pytest.raises(asyncio.CancelledError):
        await init_connection(host="localhost", port=5672, vhost="vh_airm_common", username="u", password="p")

    await eventually(lambda: mock_connection.close.await_count >= 1)
    mock_connection.close.assert_awaited_once()
    mock_connection.channel.assert_not_called()


@pytest.mark.asyncio
@patch("app.messaging.connector.init_connection", new_callable=AsyncMock)
async def test_get_connection_to_common_vhost_closes_the_superseded_connection(
    mock_init_connection: AsyncMock,
) -> None:
    """A connection replaced because its channel died must not be left open.

    Reached when the channel closed but the connection did not: the globals are about to be
    overwritten, and without this the old connection is stranded with nobody holding it.
    """
    stale_connection = AsyncMock(spec=abc.AbstractRobustConnection)
    stale_connection.is_closed = False
    stale_channel = AsyncMock(spec=abc.AbstractChannel)
    stale_channel.is_closed = True
    connector.__connection_to_common_vhost = stale_connection
    connector.__channel_for_common_vhost = stale_channel

    fresh_connection = AsyncMock(spec=abc.AbstractRobustConnection)
    fresh_channel = AsyncMock(spec=abc.AbstractChannel)
    mock_init_connection.return_value = (fresh_connection, fresh_channel)

    connection, channel = await get_connection_to_common_vhost(
        host="localhost", port=5672, vhost="vh_airm_common", username="u", password="p"
    )

    assert connection is fresh_connection
    assert channel is fresh_channel
    await eventually(lambda: stale_connection.close.await_count >= 1)
    stale_connection.close.assert_awaited_once()


@pytest.mark.asyncio
@patch("app.messaging.connector.init_connection", new_callable=AsyncMock)
async def test_get_connection_to_common_vhost_closes_the_superseded_connection_even_if_the_rebuild_fails(
    mock_init_connection: AsyncMock,
) -> None:
    """Closing only on a successful rebuild leaves the stale connection open while it keeps failing.

    The replacement is what fails here, so the old connection would otherwise stay open for
    the whole retry window -- the window the `finally` removes.
    """
    stale_connection = AsyncMock(spec=abc.AbstractRobustConnection)
    stale_connection.is_closed = False
    stale_channel = AsyncMock(spec=abc.AbstractChannel)
    stale_channel.is_closed = True
    connector.__connection_to_common_vhost = stale_connection
    connector.__channel_for_common_vhost = stale_channel

    mock_init_connection.side_effect = AMQPConnectionError("broker down")

    with pytest.raises(AMQPConnectionError):
        await get_connection_to_common_vhost(
            host="localhost", port=5672, vhost="vh_airm_common", username="u", password="p"
        )

    await eventually(lambda: stale_connection.close.await_count >= 1)
    stale_connection.close.assert_awaited_once()


@pytest.mark.asyncio
@patch("app.messaging.connector.init_connection", new_callable=AsyncMock)
async def test_a_second_failed_rebuild_does_not_close_the_same_connection_twice(
    mock_init_connection: AsyncMock,
) -> None:
    """Giving a connection up must also forget it, or the next attempt gives it up again.

    The close is scheduled, not awaited, so `is_closed` is still False when the next
    rebuild reads the cache. A cache still pointing at that connection therefore reads as
    live, and the connection we already abandoned is handed to a second close.
    """
    stale_connection = AsyncMock(spec=abc.AbstractRobustConnection)
    stale_connection.is_closed = False
    stale_channel = AsyncMock(spec=abc.AbstractChannel)
    stale_channel.is_closed = True
    connector.__connection_to_common_vhost = stale_connection
    connector.__channel_for_common_vhost = stale_channel

    mock_init_connection.side_effect = AMQPConnectionError("broker down")

    for _ in range(2):
        with pytest.raises(AMQPConnectionError):
            await get_connection_to_common_vhost(
                host="localhost", port=5672, vhost="vh_airm_common", username="u", password="p"
            )

    await eventually(lambda: stale_connection.close.await_count >= 1)
    stale_connection.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_discard_common_vhost_connection_clears_the_cache_and_closes_the_connection() -> None:
    """The discard must both forget the pair and release the connection behind it.

    Its two callers in the tests above patch it out, so without this the whole body could
    be replaced by `return` and the suite would stay green -- the function would be
    production code with no executed coverage at all.
    """
    stale_connection = AsyncMock(spec=abc.AbstractRobustConnection)
    stale_connection.is_closed = False
    connector.__connection_to_common_vhost = stale_connection
    connector.__channel_for_common_vhost = AsyncMock(spec=abc.AbstractChannel)

    discard_common_vhost_connection()

    assert connector.__connection_to_common_vhost is None, "the cached connection must be forgotten"
    assert connector.__channel_for_common_vhost is None, "the cached channel must be forgotten"
    await eventually(lambda: stale_connection.close.await_count >= 1)
    stale_connection.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_discard_common_vhost_connection_does_not_close_an_already_closed_connection() -> None:
    """Nothing to release when the connection is already gone; only the cache is cleared."""
    closed_connection = AsyncMock(spec=abc.AbstractRobustConnection)
    closed_connection.is_closed = True
    connector.__connection_to_common_vhost = closed_connection
    connector.__channel_for_common_vhost = AsyncMock(spec=abc.AbstractChannel)

    discard_common_vhost_connection()

    assert connector.__connection_to_common_vhost is None
    await asyncio.sleep(0.05)
    closed_connection.close.assert_not_awaited()


@pytest.mark.asyncio
async def test_discard_common_vhost_connection_is_safe_with_nothing_cached() -> None:
    """Called on a cold cache -- the failure path can run before anything was ever built."""
    connector.__connection_to_common_vhost = None
    connector.__channel_for_common_vhost = None

    discard_common_vhost_connection()

    assert connector.__connection_to_common_vhost is None
