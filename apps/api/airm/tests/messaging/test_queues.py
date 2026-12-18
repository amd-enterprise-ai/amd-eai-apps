# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from aio_pika import abc

from app.messaging.config import RABBITMQ_AIRM_COMMON_QUEUE
from app.messaging.constants import (
    DEAD_LETTER_EXCHANGE,
    DEAD_LETTER_QUEUE_NAME,
    DEAD_LETTER_ROUTING_KEY,
    DEFAULT_QUEUE_ARGUMENTS,
)
from app.messaging.queues import configure_queues, configure_queues_for_cluster, configure_queues_for_common_vhost


@pytest.mark.asyncio
async def test_configure_queues_declares_dead_letter_and_message_queue() -> None:
    channel = AsyncMock(spec=abc.AbstractChannel)
    dead_letter_exchange = AsyncMock()
    dead_letter_queue = AsyncMock()
    channel.declare_exchange.return_value = dead_letter_exchange
    channel.declare_queue.side_effect = [dead_letter_queue, AsyncMock()]

    await configure_queues(channel, "workloads")

    channel.declare_exchange.assert_awaited_once_with(DEAD_LETTER_EXCHANGE, "direct")
    channel.declare_queue.assert_any_await(DEAD_LETTER_QUEUE_NAME, durable=True, auto_delete=False)
    channel.declare_queue.assert_any_await(
        "workloads", durable=True, auto_delete=False, arguments=DEFAULT_QUEUE_ARGUMENTS
    )
    dead_letter_queue.bind.assert_awaited_once_with(dead_letter_exchange, DEAD_LETTER_ROUTING_KEY)


@pytest.mark.asyncio
@patch("app.messaging.queues.configure_queues", autospec=True)
@patch("app.messaging.queues.get_connection_to_cluster_vhost", autospec=True)
async def test_configure_queues_for_cluster(
    mock_get_connection: AsyncMock,
    mock_configure_queues: AsyncMock,
) -> None:
    cluster_id = uuid4()
    connection = AsyncMock(spec=abc.AbstractConnection)
    channel = AsyncMock(spec=abc.AbstractChannel)
    mock_get_connection.return_value = (connection, channel)

    await configure_queues_for_cluster(cluster_id)

    mock_get_connection.assert_awaited_once()
    mock_configure_queues.assert_awaited_once_with(channel, str(cluster_id))


@pytest.mark.asyncio
@patch("app.messaging.queues.configure_queues", autospec=True)
@patch("app.messaging.queues.get_connection_to_common_vhost", autospec=True)
async def test_configure_queues_for_common_vhost(
    mock_get_connection: AsyncMock,
    mock_configure_queues: AsyncMock,
) -> None:
    connection = AsyncMock(spec=abc.AbstractConnection)
    channel = AsyncMock(spec=abc.AbstractChannel)
    mock_get_connection.return_value = (connection, channel)

    await configure_queues_for_common_vhost()

    mock_get_connection.assert_awaited_once()
    mock_configure_queues.assert_awaited_once_with(channel, RABBITMQ_AIRM_COMMON_QUEUE)


@pytest.mark.asyncio
@patch("app.messaging.queues.discard_common_vhost_connection")
@patch("app.messaging.queues.configure_queues", new_callable=AsyncMock)
@patch("app.messaging.queues.get_connection_to_common_vhost", new_callable=AsyncMock)
async def test_configure_queues_for_common_vhost_discards_the_cache_when_a_declaration_is_cancelled(
    mock_get_connection: AsyncMock,
    mock_configure_queues: AsyncMock,
    mock_discard: MagicMock,
) -> None:
    """A cancelled declaration must invalidate the cached pair, not leave it to be reused.

    The cache is keyed on `is_closed`, which does not answer "is this channel still
    usable". A declaration cancelled by the startup retry's per-attempt timeout can leave
    a channel wedged but still reporting open, so every later attempt would reuse it and
    the retry would repeat rather than reconnect.
    """
    mock_get_connection.return_value = (AsyncMock(), AsyncMock())
    mock_configure_queues.side_effect = asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await configure_queues_for_common_vhost()

    mock_discard.assert_called_once()


@pytest.mark.asyncio
@patch("app.messaging.queues.discard_common_vhost_connection")
@patch("app.messaging.queues.configure_queues", new_callable=AsyncMock)
@patch("app.messaging.queues.get_connection_to_common_vhost", new_callable=AsyncMock)
async def test_configure_queues_for_common_vhost_keeps_the_cache_on_success(
    mock_get_connection: AsyncMock,
    mock_configure_queues: AsyncMock,
    mock_discard: MagicMock,
) -> None:
    """The healthy path must not throw the connection away on every startup."""
    mock_get_connection.return_value = (AsyncMock(), AsyncMock())

    await configure_queues_for_common_vhost()

    mock_discard.assert_not_called()
