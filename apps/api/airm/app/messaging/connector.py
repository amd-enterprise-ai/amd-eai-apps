# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

import urllib.parse
from uuid import UUID

from aio_pika import abc
from aio_pika.robust_connection import RobustConnection
from loguru import logger

from ..utilities.cleanup import close_in_background

__connection_to_common_vhost: abc.AbstractConnection | None = None
__channel_for_common_vhost: abc.AbstractChannel | None = None

__cluster_connections: dict[UUID, tuple[abc.AbstractConnection, abc.AbstractChannel]] = {}


async def init_connection(
    host: str, port: int, vhost: str, username: str, password: str
) -> tuple[abc.AbstractConnection, abc.AbstractChannel]:
    encoded_vhost = urllib.parse.quote(vhost, safe="")
    url = f"amqp://{username}:{password}@{host}:{port}/{encoded_vhost}"

    # Built explicitly rather than via connect_robust, which cannot hand back a connection
    # it did not finish building. RobustConnection.connect() starts its background
    # reconnection task *before* it awaits, so a cancellation during the connect -- which
    # the retry's per-attempt timeout now injects on every slow attempt -- would discard
    # the connection object while that task keeps reconnecting forever, with nothing left
    # holding it. Holding the reference ourselves is what makes it closeable at all.
    # The chart's `nc -z` init container does not rule this out: it proves the TCP port is
    # listening, not that the AMQP handshake completes.
    # BaseException, not Exception: the interruption this guards against is cancellation.
    # The close is started in the background and not awaited, so cleanup adds nothing to an
    # attempt that has already been cancelled.
    connection: abc.AbstractRobustConnection = RobustConnection(url)
    try:
        await connection.connect()
        channel = await connection.channel()
    except BaseException:
        close_in_background(connection.close(), f"RabbitMQ connection to {host}:{port}")
        raise

    return connection, channel


async def get_connection_to_common_vhost(
    host: str, port: int, vhost: str, username: str, password: str
) -> tuple[abc.AbstractConnection, abc.AbstractChannel]:
    global __connection_to_common_vhost, __channel_for_common_vhost

    common_connection_open = __connection_to_common_vhost and not __connection_to_common_vhost.is_closed
    common_channel_open = __channel_for_common_vhost and not __channel_for_common_vhost.is_closed

    if common_connection_open and common_channel_open:
        logger.info("Reusing existing RabbitMQ common connection")
        return __connection_to_common_vhost, __channel_for_common_vhost
    else:
        logger.info("Channel is not open, creating a new connection and channel")
        # Reached when the channel died but the connection did not -- a connection that is
        # still open and would otherwise be overwritten and stranded here.
        #
        # Closed in `finally` rather than after a successful rebuild: closing only on
        # success leaves the stale connection open for as long as the rebuild keeps
        # failing. A failed rebuild also clears the cache, because the close is only
        # *scheduled* -- `is_closed` has not flipped yet when the next attempt looks, so
        # leaving the reference in place would have that attempt treat a connection we
        # have already given up on as live and schedule a second close on it.
        superseded = __connection_to_common_vhost if common_connection_open else None
        try:
            __connection_to_common_vhost, __channel_for_common_vhost = await init_connection(
                host, port, vhost, username, password
            )
        except BaseException:
            __connection_to_common_vhost = __channel_for_common_vhost = None
            raise
        finally:
            if superseded is not None:
                close_in_background(superseded.close(), f"superseded RabbitMQ connection to {host}:{port}")
        logger.info(f"Connected to RabbitMQ with url {host}:{port}")
        return __connection_to_common_vhost, __channel_for_common_vhost


def discard_common_vhost_connection() -> None:
    """Drop the cached common-vhost pair so the next caller rebuilds it.

    The cache is keyed on `is_closed`, which only answers "did the peer or we close it" --
    not "is this channel still usable". A declaration that is cancelled mid-flight, or
    fails without the broker closing the channel, leaves a pair that still reports open, so
    every later retry would reuse the same wedged channel and never actually reconnect.
    Dropping it is what makes the retry a retry rather than a repeat.
    """
    global __connection_to_common_vhost, __channel_for_common_vhost

    connection = __connection_to_common_vhost
    __connection_to_common_vhost = None
    __channel_for_common_vhost = None

    if connection is not None and not connection.is_closed:
        # Not named with host:port like the sibling call sites: those take them as
        # parameters, and the broker address is not reachable from here without either
        # importing messaging config into this module or caching more global state. The
        # connection object cannot supply it either -- `url` is not part of the
        # `AbstractConnection` interface this module is typed against. There is exactly one
        # common-vhost connection at a time, so "common" identifies it unambiguously.
        close_in_background(connection.close(), "discarded RabbitMQ common connection")


async def get_connection_to_cluster_vhost(
    cluster_id: UUID, host: str, port: int, username: str, password: str
) -> tuple[abc.AbstractConnection, abc.AbstractChannel]:
    user_vhost = f"vh_{cluster_id}"

    if cluster_id in __cluster_connections:
        connection, channel = __cluster_connections[cluster_id]
        if not connection.is_closed and not channel.is_closed:
            logger.info(f"Reusing existing RabbitMQ connection for cluster_id {cluster_id}")
            return connection, channel

    connection, channel = await init_connection(host, port, user_vhost, username, password)
    if connection:
        logger.info(f"Connected to RabbitMQ with url {host}:{port}")
        __cluster_connections[cluster_id] = (connection, channel)

    return connection, channel


async def delete_connection_to_cluster_vhost(cluster_id: UUID) -> None:
    global __cluster_connections

    try:
        if cluster_id in __cluster_connections:
            connection, channel = __cluster_connections[cluster_id]
            await connection.close()
            await channel.close()
            del __cluster_connections[cluster_id]
            logger.info(f"Closed RabbitMQ connection for cluster_id {cluster_id}")
        else:
            logger.warning(f"No RabbitMQ connection found for cluster_id {cluster_id}")
    except Exception as e:
        logger.error(f"Error closing RabbitMQ connection for cluster_id {cluster_id}: {e}")
