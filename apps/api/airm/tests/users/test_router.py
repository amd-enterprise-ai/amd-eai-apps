# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

from datetime import UTC, datetime
from unittest.mock import ANY, AsyncMock, MagicMock, patch
from uuid import UUID

import pytest
from fastapi import status
from fastapi.testclient import TestClient

from api_common.exceptions import ConflictException
from app import app  # type: ignore
from app.users.models import User
from app.users.schemas import (
    InvitedUser,
    InviteUser,
    UserDetailsUpdate,
    UserResponse,
    UserRoleEnum,
    UserRolesUpdate,
    UserWithProjects,
)
from app.utilities.security import Roles
from tests.dependency_overrides import (
    ADMIN_EMAIL_WITH_KC_ADMIN_OVERRIDES,
    ADMIN_FORBIDDEN_OVERRIDES,
    ADMIN_SESSION_OVERRIDES,
    override_dependencies,
)


@pytest.mark.asyncio
@patch(
    "app.users.router.get_users_from_db",
    return_value=[
        UserResponse(
            first_name="John",
            last_name="Doe",
            email="john.doe@example.com",
            id="0aa18e92-002c-45b7-a06e-dcdb0277974c",
            role=Roles.TEAM_MEMBER.value,
            created_at="2023-01-01T00:00:00Z",
            updated_at="2023-01-01T00:00:00Z",
            created_by="test@example.com",
            updated_by="test@example.com",
        )
    ],
)
@override_dependencies(ADMIN_SESSION_OVERRIDES)
async def test_get_users_success(_: MagicMock) -> None:
    with TestClient(app) as client:
        response = client.get("/v1/users")

    assert response.status_code == status.HTTP_200_OK
    assert response.json() == {
        "data": [
            {
                "firstName": "John",
                "lastName": "Doe",
                "email": "john.doe@example.com",
                "id": "0aa18e92-002c-45b7-a06e-dcdb0277974c",
                "role": "Team Member",
                "createdAt": "2023-01-01T00:00:00Z",
                "updatedAt": "2023-01-01T00:00:00Z",
                "createdBy": "test@example.com",
                "updatedBy": "test@example.com",
                "lastActiveAt": None,
            }
        ]
    }


@pytest.mark.asyncio
@override_dependencies(ADMIN_FORBIDDEN_OVERRIDES)
async def test_get_users_not_in_role() -> None:
    with TestClient(app) as client:
        response = client.get("/v1/users")

    assert response.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.asyncio
@patch("app.users.router.get_invited_users_from_db", return_value=[])
@override_dependencies(ADMIN_SESSION_OVERRIDES)
async def test_get_invited_users_success(mock_get_invited_users: AsyncMock) -> None:
    with TestClient(app) as client:
        response = client.get("/v1/invited-users")

    assert response.status_code == status.HTTP_200_OK
    assert response.json() == {"data": []}
    mock_get_invited_users.assert_awaited_once()


@pytest.mark.asyncio
@patch(
    "app.users.router.create_user",
    return_value=InvitedUser(
        id=UUID("0aa18e92-002c-45b7-a06e-dcdb0277974c"),
        email="newuser@example.com",
        role=Roles.TEAM_MEMBER.value,
        invited_at=datetime(2025, 1, 1, 12, 0, 0, tzinfo=UTC),
        invited_by="admin@example.com",
        created_at=datetime(2025, 1, 1, 12, 0, 0, tzinfo=UTC),
        updated_at=datetime(2025, 1, 1, 12, 0, 0, tzinfo=UTC),
        created_by="admin@example.com",
        updated_by="admin@example.com",
    ),
)
@override_dependencies(ADMIN_EMAIL_WITH_KC_ADMIN_OVERRIDES)
async def test_create_user_success(mock_create_user: MagicMock) -> None:
    """Test that create_user endpoint returns 200 OK with InvitedUser response."""
    user_create = InviteUser(email="newuser@example.com", roles=[])

    with TestClient(app) as client:
        response = client.post("/v1/users", json=user_create.model_dump(by_alias=True))

    assert response.status_code == status.HTTP_200_OK

    response_data = response.json()
    assert response_data["id"] == "0aa18e92-002c-45b7-a06e-dcdb0277974c"
    assert response_data["email"] == "newuser@example.com"
    assert response_data["invitedBy"] == "admin@example.com"
    assert response_data["role"] == Roles.TEAM_MEMBER.value
    assert "invitedAt" in response_data

    mock_create_user.assert_called_once()


@pytest.mark.asyncio
@patch(
    "app.users.router.create_user",
    return_value=InvitedUser(
        id=UUID("0aa18e92-002c-45b7-a06e-dcdb0277974c"),
        email="newadmin@example.com",
        role=Roles.PLATFORM_ADMINISTRATOR.value,
        invited_at=datetime(2025, 1, 1, 12, 0, 0, tzinfo=UTC),
        invited_by="admin@example.com",
        created_at=datetime(2025, 1, 1, 12, 0, 0, tzinfo=UTC),
        updated_at=datetime(2025, 1, 1, 12, 0, 0, tzinfo=UTC),
        created_by="admin@example.com",
        updated_by="admin@example.com",
    ),
)
@override_dependencies(ADMIN_EMAIL_WITH_KC_ADMIN_OVERRIDES)
async def test_create_user_as_platform_admin(mock_create_user: MagicMock) -> None:
    """Test that create_user correctly identifies platform admin role."""
    user_create = InviteUser(email="newadmin@example.com", roles=[UserRoleEnum.PLATFORM_ADMIN])

    with TestClient(app) as client:
        response = client.post("/v1/users", json=user_create.model_dump(by_alias=True))

    assert response.status_code == status.HTTP_200_OK

    response_data = response.json()
    assert response_data["email"] == "newadmin@example.com"
    assert response_data["role"] == Roles.PLATFORM_ADMINISTRATOR.value

    mock_create_user.assert_called_once()


@pytest.mark.asyncio
@override_dependencies(ADMIN_FORBIDDEN_OVERRIDES)
async def test_create_user_not_in_role() -> None:
    """Test that create_user returns 403 when user is not platform administrator."""
    user_create = InviteUser(email="newuser@example.com", roles=[UserRoleEnum.PLATFORM_ADMIN])

    with TestClient(app) as client:
        response = client.post("/v1/users", json=user_create.model_dump(by_alias=True))

    assert response.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.asyncio
@patch("app.users.router.create_user")
@override_dependencies(ADMIN_EMAIL_WITH_KC_ADMIN_OVERRIDES)
async def test_create_user_duplicate_email(mock_create_user: MagicMock) -> None:
    """Test that create_user returns 409 when user with email already exists."""
    mock_create_user.side_effect = ConflictException("User with this email already exists.")

    user_create = InviteUser(email="existing@example.com", roles=[UserRoleEnum.PLATFORM_ADMIN])

    with TestClient(app) as client:
        response = client.post("/v1/users", json=user_create.model_dump(by_alias=True))

    assert response.status_code == status.HTTP_409_CONFLICT
    assert response.json() == {"detail": "User with this email already exists."}


@pytest.mark.asyncio
@override_dependencies(ADMIN_EMAIL_WITH_KC_ADMIN_OVERRIDES)
async def test_create_user_invalid_email() -> None:
    """Test that create_user returns 422 for invalid email format."""
    with TestClient(app) as client:
        response = client.post("/v1/users", json={"email": "invalid-email", "roles": []})

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


EXISTING_USER_ID = "3f2b2d8e-5c1a-4f3e-9c7a-1b6d8e4a2c90"


def _stored_user() -> User:
    return User(email="john.doe@example.com", keycloak_user_id="kc-john-doe")


@pytest.mark.asyncio
@patch(
    "app.users.router.get_user_details",
    new_callable=AsyncMock,
    return_value=UserWithProjects(
        id=UUID(EXISTING_USER_ID),
        email="john.doe@example.com",
        role=Roles.TEAM_MEMBER.value,
        first_name="John",
        last_name="Doe",
        created_at=datetime(2025, 1, 1, 12, 0, 0, tzinfo=UTC),
        updated_at=datetime(2025, 1, 1, 12, 0, 0, tzinfo=UTC),
        created_by="admin@example.com",
        updated_by="admin@example.com",
    ),
)
@patch("app.users.router.get_user", new_callable=AsyncMock)
@override_dependencies(ADMIN_EMAIL_WITH_KC_ADMIN_OVERRIDES)
async def test_get_user_returns_profile_of_existing_user(
    mock_get_user: AsyncMock, mock_get_user_details: AsyncMock
) -> None:
    stored_user = _stored_user()
    mock_get_user.return_value = stored_user

    with TestClient(app) as client:
        response = client.get(f"/v1/users/{EXISTING_USER_ID}")

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["email"] == "john.doe@example.com"
    assert response.json()["projects"] == []
    mock_get_user_details.assert_awaited_once_with(ANY, ANY, stored_user)


@pytest.mark.asyncio
@patch("app.users.router.delete_user_service", new_callable=AsyncMock)
@patch("app.users.router.get_user", new_callable=AsyncMock)
@override_dependencies(ADMIN_EMAIL_WITH_KC_ADMIN_OVERRIDES)
async def test_delete_user_removes_the_requested_user(mock_get_user: AsyncMock, mock_delete_user: AsyncMock) -> None:
    stored_user = _stored_user()
    mock_get_user.return_value = stored_user

    with TestClient(app) as client:
        response = client.delete(f"/v1/users/{EXISTING_USER_ID}")

    assert response.status_code == status.HTTP_204_NO_CONTENT
    mock_delete_user.assert_awaited_once_with(ANY, ANY, stored_user)


@pytest.mark.asyncio
@patch("app.users.router.assign_roles_to_user", new_callable=AsyncMock, return_value=None)
@patch("app.users.router.get_user", new_callable=AsyncMock)
@override_dependencies(ADMIN_EMAIL_WITH_KC_ADMIN_OVERRIDES)
async def test_add_user_role_grants_the_requested_roles(mock_get_user: AsyncMock, mock_assign_roles: AsyncMock) -> None:
    stored_user = _stored_user()
    mock_get_user.return_value = stored_user
    roles_update = UserRolesUpdate(roles=[UserRoleEnum.PLATFORM_ADMIN])

    with TestClient(app) as client:
        response = client.put(
            f"/v1/users/{EXISTING_USER_ID}/roles", json=roles_update.model_dump(by_alias=True, mode="json")
        )

    assert response.status_code == status.HTTP_204_NO_CONTENT
    mock_assign_roles.assert_awaited_once_with(ANY, stored_user, roles_update, "admin@example.com")


@pytest.mark.asyncio
@patch("app.users.router.edit_user_details", new_callable=AsyncMock)
@patch("app.users.router.get_user", new_callable=AsyncMock)
@override_dependencies(ADMIN_EMAIL_WITH_KC_ADMIN_OVERRIDES)
async def test_update_user_applies_the_submitted_details(
    mock_get_user: AsyncMock, mock_edit_user_details: AsyncMock
) -> None:
    stored_user = _stored_user()
    mock_get_user.return_value = stored_user
    details = UserDetailsUpdate(first_name="Jane", last_name="Roe")

    with TestClient(app) as client:
        response = client.put(f"/v1/users/{EXISTING_USER_ID}", json=details.model_dump(by_alias=True))

    assert response.status_code == status.HTTP_204_NO_CONTENT
    mock_edit_user_details.assert_awaited_once_with(ANY, stored_user, details, "admin@example.com")


@pytest.mark.asyncio
@patch("app.users.router.resend_invitation", new_callable=AsyncMock)
@patch("app.users.router.get_user", new_callable=AsyncMock)
@override_dependencies(ADMIN_EMAIL_WITH_KC_ADMIN_OVERRIDES)
async def test_resend_invitation_targets_the_requested_user(
    mock_get_user: AsyncMock, mock_resend_invitation: AsyncMock
) -> None:
    stored_user = _stored_user()
    mock_get_user.return_value = stored_user

    with TestClient(app) as client:
        response = client.post(f"/v1/invited-users/{EXISTING_USER_ID}/resend-invitation")

    assert response.status_code == status.HTTP_204_NO_CONTENT
    mock_resend_invitation.assert_awaited_once_with(ANY, stored_user, "admin@example.com")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("get", f"/v1/users/{EXISTING_USER_ID}", None),
        ("delete", f"/v1/users/{EXISTING_USER_ID}", None),
        ("put", f"/v1/users/{EXISTING_USER_ID}/roles", {"roles": [UserRoleEnum.PLATFORM_ADMIN.value]}),
        ("put", f"/v1/users/{EXISTING_USER_ID}", {"firstName": "Jane", "lastName": "Roe"}),
        ("post", f"/v1/invited-users/{EXISTING_USER_ID}/resend-invitation", None),
    ],
)
@patch("app.users.router.get_user", new_callable=AsyncMock, return_value=None)
@override_dependencies(ADMIN_EMAIL_WITH_KC_ADMIN_OVERRIDES)
async def test_user_scoped_endpoints_report_unknown_user(
    _mock_get_user: AsyncMock, method: str, path: str, body: dict | None
) -> None:
    """Every endpoint addressing a single user must refuse rather than act on a missing one."""
    with TestClient(app) as client:
        response = getattr(client, method)(path, json=body) if body else getattr(client, method)(path)

    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert response.json() == {"detail": "User not found"}
