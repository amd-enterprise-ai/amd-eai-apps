# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID

import pytest

from app.messaging.admin import configure_inbound_vhost, create_vhost_and_user
from app.messaging.config import RABBITMQ_AIRM_COMMON_VHOST, RABBITMQ_MANAGEMENT_URL


@pytest.mark.asyncio
@patch("app.messaging.admin.put_request", autospec=True)
@patch("app.messaging.admin.httpx.AsyncClient", autospec=True)
@patch("app.messaging.admin.token_hex", return_value="super-secret", autospec=True)
async def test_create_vhost_and_user_calls_rabbitmq_admin_api(
    _mock_token_hex: MagicMock,
    mock_async_client: MagicMock,
    mock_put_request: AsyncMock,
) -> None:
    cluster_id = UUID("0bef7545-e5c2-444c-b514-4688149e5fe2")
    vhost_name = f"vh_{cluster_id}"
    queue_user = str(cluster_id)
    client = mock_async_client.return_value.__aenter__.return_value

    result = await create_vhost_and_user(cluster_id)

    assert result == "super-secret"
    mock_put_request.assert_any_await(client, f"{RABBITMQ_MANAGEMENT_URL}/vhosts/{vhost_name}")
    mock_put_request.assert_any_await(
        client,
        f"{RABBITMQ_MANAGEMENT_URL}/users/{queue_user}",
        {"password": "super-secret", "tags": "management"},
    )
    mock_put_request.assert_any_await(
        client,
        f"{RABBITMQ_MANAGEMENT_URL}/permissions/{vhost_name}/{queue_user}",
        {"configure": ".*", "write": "^$", "read": ".*"},
    )
    mock_put_request.assert_any_await(
        client,
        f"{RABBITMQ_MANAGEMENT_URL}/permissions/{RABBITMQ_AIRM_COMMON_VHOST}/{queue_user}",
        {"configure": ".*", "write": ".*", "read": "^$"},
    )
    assert mock_put_request.await_count == 4


@pytest.mark.asyncio
@patch("app.messaging.admin.put_request", autospec=True)
@patch("app.messaging.admin.httpx.AsyncClient", autospec=True)
async def test_configure_inbound_vhost(mock_async_client: MagicMock, mock_put_request: AsyncMock) -> None:
    client = mock_async_client.return_value.__aenter__.return_value

    await configure_inbound_vhost()

    mock_put_request.assert_awaited_once_with(
        client,
        f"{RABBITMQ_MANAGEMENT_URL}/vhosts/{RABBITMQ_AIRM_COMMON_VHOST}",
    )
