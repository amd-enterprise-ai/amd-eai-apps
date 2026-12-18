# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""A client must never be told a write succeeded before that write is committed.

Otherwise the next request (e.g. binding a just-created API key) can race the commit and 404.
"""

from collections.abc import AsyncGenerator
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import pytest
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute, iter_route_contexts
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.types import Message, Receive, Scope, Send

from api_common.database import get_session
from app import app  # type: ignore[attr-defined]
from app.apikeys.schemas import ApiKeyWithFullKey
from tests.dependency_overrides import APIKEY_OVERRIDES, runtime_dependency_overrides


@pytest.mark.asyncio
async def test_api_key_creation_is_committed_before_the_client_is_answered() -> None:
    events: list[str] = []

    async def recording_session() -> AsyncGenerator[AsyncMock]:
        yield AsyncMock(spec=AsyncSession)
        events.append("commit")

    async def app_recording_response(scope: Scope, receive: Receive, send: Send) -> None:
        async def spy(message: Message) -> None:
            if message["type"] == "http.response.start":
                events.append("response")
            await send(message)

        await app(scope, receive, spy)

    created = ApiKeyWithFullKey(
        id=uuid4(),
        display_name="New Key",
        truncated_key="amd_aim_api_key_••••••••5678",
        namespace="test-project",
        expires_at=None,
        ttl=None,
        created_at="2025-01-01T00:00:00Z",
        updated_at="2025-01-01T00:00:00Z",
        created_by="test@example.com",
        updated_by="test@example.com",
        full_key="amd_aim_api_key_hvs.7a3f9b2e1d4c8a6f5e9b2d1c3a7f5678",
    )
    overrides = {**APIKEY_OVERRIDES, get_session: recording_session}

    with (
        runtime_dependency_overrides(overrides),
        patch("app.apikeys.router.create_api_key_in_store", autospec=True, return_value=created),
    ):
        transport = httpx.ASGITransport(app=app_recording_response)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post("/v1/projects/test-project/api-keys", json={"displayName": "New Key"})

    assert response.status_code == 200
    assert events == ["commit", "response"]


def _session_dependencies(dependant: Dependant) -> list[Dependant]:
    found = [dependant] if dependant.call is get_session else []
    for sub in dependant.dependencies:
        found.extend(_session_dependencies(sub))
    return found


def test_every_endpoint_commits_before_it_responds() -> None:
    """Covers endpoints the ordering test above does not drive; a new route must opt in too."""
    sessions = [
        (f"{sorted(context.methods)} {context.path}", session.scope)
        for context in iter_route_contexts(app.routes)
        if isinstance(context.route, APIRoute)
        # The context's own dependant also carries dependencies declared where a router is included.
        for session in _session_dependencies(context.dependant)
    ]
    answered_before_commit = [endpoint for endpoint, scope in sessions if scope != "function"]

    assert sessions, "no endpoint uses the database session; this check has nothing to guard"
    assert answered_before_commit == []
