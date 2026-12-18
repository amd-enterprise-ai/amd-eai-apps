# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

import asyncio
from unittest.mock import ANY, AsyncMock

import pytest
from aio_pika import DeliveryMode
from aio_pika.exceptions import ChannelPreconditionFailed

from app.messaging.connector import init_connection
from app.messaging.publisher import publish_message_to_queue
from app.messaging.queues import configure_queues


@pytest.mark.asyncio
async def test_publish_message_creates_channel_when_not_provided() -> None:
    connection = AsyncMock()
    channel = AsyncMock()
    connection.channel.return_value = channel

    await publish_message_to_queue(connection, "test-queue", "hello", "guest")

    connection.channel.assert_awaited_once()
    channel.default_exchange.publish.assert_awaited_once_with(ANY, routing_key="test-queue")
    message = channel.default_exchange.publish.await_args.args[0]
    assert message.body == b"hello"
    assert message.user_id == "guest"
    assert message.delivery_mode == DeliveryMode.PERSISTENT


@pytest.mark.asyncio
async def test_publish_message_incorrect_user(rabbitmq_service):
    docker_ip, port = rabbitmq_service
    queue_name = "test_queue"

    connection, channel = await init_connection(docker_ip, port, "vh_airm_common", "guest", "guest")
    await configure_queues(channel, queue_name)

    # Allow consumer to initialize
    await asyncio.sleep(1)

    with pytest.raises(ChannelPreconditionFailed) as exc_info:
        await publish_message_to_queue(connection, queue_name, "test message", "new_user", channel)

    assert "user_id property set to" in str(exc_info.value)
    await connection.close()
