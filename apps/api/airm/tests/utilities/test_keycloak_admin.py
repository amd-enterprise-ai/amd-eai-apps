# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from keycloak import KeycloakAdmin, KeycloakPutError
from keycloak.openid_connection import KeycloakOpenIDConnection
from starlette.datastructures import State

from api_common.exceptions import ExternalServiceError
from app.utilities import keycloak_admin
from tests.async_helpers import eventually  # type: ignore[attr-defined]


@pytest.mark.asyncio
@patch("app.utilities.keycloak_admin.KeycloakAdmin", autospec=True)
async def test_init_keycloak_admin_client(mock_keycloak_admin: MagicMock) -> None:
    mock_client = AsyncMock()
    mock_client.a_get_server_info.return_value = {"systemInfo": {"version": "24.0.0"}}
    mock_keycloak_admin.return_value = mock_client

    result = await keycloak_admin.init_keycloak_admin_client()

    assert result is mock_client
    mock_client.a_get_server_info.assert_awaited_once()


@pytest.mark.asyncio
@patch("app.utilities.keycloak_admin.KeycloakAdmin", autospec=True)
async def test_init_keycloak_admin_client_closes_the_connection_when_the_probe_is_cancelled(
    mock_keycloak_admin: MagicMock,
) -> None:
    """A cancelled readiness probe must not strand the client's HTTP connection pool.

    The client is only handed to the caller once a_get_server_info succeeds, so nothing
    else holds a reference to close it. Cancellation is the realistic trigger: the startup
    retry bounds each attempt with asyncio.timeout, which cancels whatever is in flight.
    """
    mock_client = AsyncMock(spec=KeycloakAdmin)
    mock_client.connection = AsyncMock(spec=KeycloakOpenIDConnection)
    mock_client.a_get_server_info.side_effect = asyncio.CancelledError
    mock_keycloak_admin.return_value = mock_client

    with pytest.raises(asyncio.CancelledError):
        await keycloak_admin.init_keycloak_admin_client()

    # The close is deliberately not awaited by the caller, so let the background
    # task it scheduled actually run before asserting on it.
    await eventually(lambda: mock_client.connection.aclose.await_count >= 1)
    mock_client.connection.aclose.assert_awaited_once()


@pytest.mark.asyncio
@patch("app.utilities.keycloak_admin.KeycloakAdmin", autospec=True)
async def test_init_keycloak_admin_client_closes_the_connection_when_the_probe_fails(
    mock_keycloak_admin: MagicMock,
) -> None:
    """Same leak, ordinary-exception flavour: Keycloak reachable but not yet answering."""
    mock_client = AsyncMock(spec=KeycloakAdmin)
    mock_client.connection = AsyncMock(spec=KeycloakOpenIDConnection)
    mock_client.a_get_server_info.side_effect = ConnectionRefusedError("keycloak still starting")
    mock_keycloak_admin.return_value = mock_client

    with pytest.raises(ConnectionRefusedError):
        await keycloak_admin.init_keycloak_admin_client()

    # The close is deliberately not awaited by the caller, so let the background
    # task it scheduled actually run before asserting on it.
    await eventually(lambda: mock_client.connection.aclose.await_count >= 1)
    mock_client.connection.aclose.assert_awaited_once()


def test_get_kc_admin_client_from_state_raises_when_missing() -> None:
    app_state = State()

    with pytest.raises(RuntimeError, match="Keycloak admin client not available"):
        keycloak_admin.get_kc_admin_client_from_state(app_state)


def test_get_kc_admin_client_from_state_raises_when_none() -> None:
    app_state = State()
    app_state.keycloak_admin_client = None

    with pytest.raises(RuntimeError, match="Keycloak admin client not available"):
        keycloak_admin.get_kc_admin_client_from_state(app_state)


def test_get_kc_admin_client_from_state_returns_client() -> None:
    app_state = State()
    mock_client = MagicMock()
    app_state.keycloak_admin_client = mock_client

    assert keycloak_admin.get_kc_admin_client_from_state(app_state) is mock_client


def test_get_kc_admin_reads_request_state() -> None:
    app_state = State()
    mock_client = MagicMock()
    app_state.keycloak_admin_client = mock_client
    request = SimpleNamespace(app=SimpleNamespace(state=app_state))

    assert keycloak_admin.get_kc_admin(request) is mock_client


def test_get_public_issuer_url_uses_realm() -> None:
    assert keycloak_admin.get_public_issuer_url().endswith(f"/realms/{keycloak_admin.KEYCLOAK_REALM}")


@pytest.mark.asyncio
async def test_keycloak_simple_wrappers_forward_calls() -> None:
    kc_admin = AsyncMock(spec=KeycloakAdmin)
    kc_admin.a_get_realm_role_members.return_value = [{"id": "1"}]
    kc_admin.a_get_user.return_value = {"id": "u1"}
    kc_admin.a_get_realm_roles_of_user.return_value = [{"name": "platform-administrator"}]
    kc_admin.a_create_group.return_value = "group-1"
    kc_admin.a_create_user.return_value = "user-1"
    kc_admin.a_get_users.return_value = [{"id": "x"}]
    kc_admin.a_get_idps.return_value = [{"alias": "idp-1"}]
    kc_admin.a_get_realm.return_value = {"realm": "airm"}
    kc_admin.a_get_user_groups.return_value = [{"id": "g1"}]
    kc_admin.a_get_group_members.return_value = [{"id": "u1"}]
    kc_admin.a_get_client_id.return_value = "client-uuid"
    kc_admin.a_get_client_secrets.return_value = {"value": "secret"}

    assert await keycloak_admin.get_users_in_role(kc_admin, "platform-administrator") == [{"id": "1"}]
    assert await keycloak_admin.get_user(kc_admin, "user-id") == {"id": "u1"}
    assert await keycloak_admin.get_user_realm_roles(kc_admin, "user-id") == [{"name": "platform-administrator"}]
    assert await keycloak_admin.create_group(kc_admin, "project-a") == "group-1"
    assert (
        await keycloak_admin.create_user(kc_admin, exist_ok=True, user_data={"email": "user@example.com"}) == "user-1"
    )
    assert await keycloak_admin.get_users(kc_admin) == [{"id": "x"}]
    assert await keycloak_admin.get_idps(kc_admin) == [{"alias": "idp-1"}]
    assert await keycloak_admin.get_realm(kc_admin) == {"realm": "airm"}
    assert await keycloak_admin.get_user_groups(kc_admin, "user-id") == [{"id": "g1"}]
    assert await keycloak_admin.get_group_members(kc_admin, "group-id") == [{"id": "u1"}]
    assert await keycloak_admin.get_client_uuid(kc_admin, "airm-client") == "client-uuid"
    assert await keycloak_admin.get_client_secret(kc_admin, "client-uuid") == {"value": "secret"}

    kc_admin.a_get_realm_role_members.assert_awaited_once_with(
        role_name="platform-administrator",
        query={"max": -1},
    )
    kc_admin.a_get_user.assert_awaited_once_with("user-id")
    kc_admin.a_get_realm_roles_of_user.assert_awaited_once_with("user-id")
    kc_admin.a_create_group.assert_awaited_once_with({"name": "project-a", "path": "/project-a"})
    kc_admin.a_create_user.assert_awaited_once_with({"email": "user@example.com"}, True)
    kc_admin.a_get_users.assert_awaited_once_with(query={"max": -1})
    kc_admin.a_get_user_groups.assert_awaited_once_with("user-id", query={"max": -1})
    kc_admin.a_get_group_members.assert_awaited_once_with("group-id", query={"max": -1})
    kc_admin.a_get_client_id.assert_awaited_once_with(client_id="airm-client")
    kc_admin.a_get_client_secrets.assert_awaited_once_with(client_id="client-uuid")


@pytest.mark.asyncio
async def test_keycloak_mutating_wrappers_forward_calls() -> None:
    kc_admin = AsyncMock(spec=KeycloakAdmin)

    await keycloak_admin.delete_group(kc_admin, "group-1")
    await keycloak_admin.delete_user(kc_admin, "user-1")
    await keycloak_admin.assign_roles_to_user(kc_admin, "user-1", [{"name": "platform-administrator"}])
    await keycloak_admin.set_temporary_password(kc_admin, "user-1", "temporary-password")
    await keycloak_admin.send_verify_email(kc_admin, "user-1", "https://example.com/callback")
    await keycloak_admin.unassign_roles_to_user(kc_admin, "user-1", [{"name": "platform-administrator"}])
    await keycloak_admin.update_user_details(kc_admin, "user-1", {"firstName": "Alice"})
    await keycloak_admin.get_assigned_roles_to_user(kc_admin, "user-1")
    await keycloak_admin.get_all_available_realm_roles(kc_admin, "user-1")

    kc_admin.a_delete_group.assert_awaited_once_with("group-1")
    kc_admin.a_delete_user.assert_awaited_once_with("user-1")
    kc_admin.a_assign_realm_roles.assert_awaited_once_with("user-1", [{"name": "platform-administrator"}])
    kc_admin.a_set_user_password.assert_awaited_once_with(
        user_id="user-1",
        password="temporary-password",
        temporary=True,
    )
    kc_admin.a_send_verify_email.assert_awaited_once_with(
        user_id="user-1",
        client_id=keycloak_admin.KEYCLOAK_ADMIN_CLIENT_ID,
        redirect_uri="https://example.com/callback",
    )
    kc_admin.a_delete_realm_roles_of_user.assert_awaited_once_with("user-1", [{"name": "platform-administrator"}])
    kc_admin.a_update_user.assert_awaited_once_with("user-1", {"firstName": "Alice"})
    kc_admin.a_get_all_roles_of_user.assert_awaited_once_with("user-1")
    kc_admin.a_get_available_realm_roles_of_user.assert_awaited_once_with("user-1")


@pytest.mark.asyncio
async def test_get_user_by_username_normalizes_case_and_returns_none_when_ambiguous() -> None:
    kc_admin = AsyncMock(spec=KeycloakAdmin)
    kc_admin.a_get_users.return_value = [{"id": "u1"}, {"id": "u2"}]

    result = await keycloak_admin.get_user_by_username(kc_admin, "User@Example.com")

    assert result is None
    kc_admin.a_get_users.assert_awaited_once_with(
        query={"username": "user@example.com", "max": 1, "exact": True},
    )


@pytest.mark.asyncio
async def test_assign_users_to_group_raises_when_any_user_fails() -> None:
    kc_admin = AsyncMock(spec=KeycloakAdmin)
    kc_admin.a_group_user_add.side_effect = [
        None,
        KeycloakPutError("boom", response_code=400),
        None,
    ]

    with pytest.raises(ExternalServiceError, match="Failed to add 1 user\\(s\\)"):
        await keycloak_admin.assign_users_to_group(kc_admin, ["u1", "u2", "u3"], "group-1")


@pytest.mark.asyncio
async def test_unassign_users_from_group_raises_when_any_user_fails() -> None:
    kc_admin = AsyncMock(spec=KeycloakAdmin)
    kc_admin.a_group_user_remove.side_effect = [
        KeycloakPutError("boom", response_code=400),
        None,
    ]

    with pytest.raises(ExternalServiceError, match="Failed to remove 1 user\\(s\\)"):
        await keycloak_admin.unassign_users_from_group(kc_admin, ["u1", "u2"], "group-1")


@pytest.mark.asyncio
@patch("app.utilities.keycloak_admin.KeycloakAdmin", autospec=True)
async def test_init_keycloak_admin_client_closes_the_connection_when_the_response_is_malformed(
    mock_keycloak_admin: MagicMock,
) -> None:
    """A probe can succeed and still hand back a shape we do not expect.

    The client is not the caller's until this function returns, so a KeyError while reading
    the version leaks its connection pool exactly as a refused connection would -- and it
    is the more insidious of the two, because the connection is healthy and nothing looks
    wrong.
    """
    mock_client = AsyncMock(spec=KeycloakAdmin)
    mock_client.connection = AsyncMock(spec=KeycloakOpenIDConnection)
    mock_client.a_get_server_info.return_value = {"unexpected": "shape"}
    mock_keycloak_admin.return_value = mock_client

    with pytest.raises(KeyError):
        await keycloak_admin.init_keycloak_admin_client()

    await eventually(lambda: mock_client.connection.aclose.await_count >= 1)
    mock_client.connection.aclose.assert_awaited_once()
