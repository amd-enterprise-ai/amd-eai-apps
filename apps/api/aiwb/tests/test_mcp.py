# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Tests for the lazily built MCP server."""

import asyncio
import socket
import subprocess
import sys
import threading
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from fastapi_mcp import FastApiMCP
from mcp import ClientSession, types
from mcp.client.sse import sse_client

from app import app, mcp  # type: ignore[attr-defined]
from app.artifacts.router import EXPORT_OPERATION_ID
from app.mcp import LazyFastApiMCP


def test_importing_the_app_does_not_build_the_mcp_server() -> None:
    # A fresh interpreter, because another test in this process may already have built it.
    result = subprocess.run(
        [sys.executable, "-c", "import app; print(vars(app.mcp)['_server'] is None)"],
        capture_output=True,
        text=True,
        check=True,
    )

    assert result.stdout.strip().splitlines()[-1] == "True"


def test_importing_the_app_does_not_load_the_mcp_libraries() -> None:
    result = subprocess.run(
        [sys.executable, "-c", "import sys, app; print(sorted(m for m in ('fastapi_mcp', 'mcp') if m in sys.modules))"],
        capture_output=True,
        text=True,
        check=True,
    )

    assert result.stdout.strip().splitlines()[-1] == "[]"


async def _listed_tools(lazy: LazyFastApiMCP) -> set[str]:
    server = await lazy.build_server()
    handler = server.request_handlers[types.ListToolsRequest]
    result = await handler(types.ListToolsRequest(method="tools/list"))
    return {tool.name for tool in result.root.tools}


async def test_mcp_lists_the_same_tools_as_an_eagerly_built_server() -> None:
    eager_tools = {tool.name for tool in FastApiMCP(app, exclude_operations=[EXPORT_OPERATION_ID]).tools}

    listed = await _listed_tools(mcp)

    assert listed == eager_tools
    assert listed, "the MCP server exposes no tools"


async def test_mcp_does_not_offer_the_artifact_export_as_a_tool() -> None:
    """A tool call buffers the whole response, and an export streams a zip of up to gigabytes."""
    offered_without_exclusion = {tool.name for tool in FastApiMCP(app).tools}

    listed = await _listed_tools(mcp)

    assert EXPORT_OPERATION_ID in offered_without_exclusion, "the export is no longer an MCP candidate"
    assert EXPORT_OPERATION_ID not in listed
    assert any("download_artifact" in name for name in listed), "the neighbouring artifact tools are gone"


async def test_operations_named_for_exclusion_are_left_out_of_the_tools() -> None:
    api = FastAPI()
    api.get("/streamed", operation_id="streamed")(lambda: "bytes")
    api.get("/ping", operation_id="ping")(lambda: "pong")

    assert await _listed_tools(LazyFastApiMCP(api, exclude_operations=["streamed"])) == {"ping"}


async def test_mcp_server_is_built_once() -> None:
    lazy = LazyFastApiMCP(app)
    builds: list[int] = []
    real_setup = FastApiMCP.setup_server

    def counting_setup(self: FastApiMCP) -> None:
        builds.append(1)
        real_setup(self)

    with patch.object(FastApiMCP, "setup_server", counting_setup):
        first, second = await asyncio.gather(lazy.build_server(), lazy.build_server())
        third = await lazy.build_server()

    assert third is first

    assert first is second
    assert len(builds) == 1


def test_reading_an_unbuilt_server_refuses_instead_of_blocking() -> None:
    with pytest.raises(RuntimeError, match="build_server"):
        LazyFastApiMCP(app).server


async def test_first_connection_builds_the_server_off_the_event_loop() -> None:
    lazy = LazyFastApiMCP(app)
    loop_thread = threading.get_ident()
    build_threads: list[int] = []
    real_setup = FastApiMCP.setup_server

    def recording_setup(self: FastApiMCP) -> None:
        build_threads.append(threading.get_ident())
        real_setup(self)

    with patch.object(FastApiMCP, "setup_server", recording_setup):
        servers = await asyncio.gather(lazy.build_server(), lazy.build_server())

    assert servers[0] is servers[1]
    assert len(build_threads) == 1, "concurrent first connections built the server more than once"
    assert build_threads[0] != loop_thread, "the server was built on the event loop thread"


async def test_a_cancelled_first_connection_does_not_start_a_second_build() -> None:
    lazy = LazyFastApiMCP(app)
    started = threading.Event()
    release = threading.Event()
    builds: list[int] = []
    real_setup = FastApiMCP.setup_server

    def held_setup(self: FastApiMCP) -> None:
        builds.append(1)
        started.set()
        release.wait(timeout=30)
        real_setup(self)

    with patch.object(FastApiMCP, "setup_server", held_setup):
        first = asyncio.create_task(lazy.build_server())
        await asyncio.to_thread(started.wait, 30)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first

        second = asyncio.create_task(lazy.build_server())
        await asyncio.sleep(0.05)
        release.set()
        server = await second

    assert len(builds) == 1, "a later connection started a second build after the first was cancelled"
    assert server is lazy.server


async def test_a_failed_build_is_retried_by_the_next_connection() -> None:
    lazy = LazyFastApiMCP(app)
    real_setup = FastApiMCP.setup_server
    attempts: list[int] = []

    def flaky_setup(self: FastApiMCP) -> None:
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("schema generation failed")
        real_setup(self)

    with patch.object(FastApiMCP, "setup_server", flaky_setup):
        with pytest.raises(RuntimeError, match="schema generation failed"):
            await lazy.build_server()
        server = await lazy.build_server()

    assert len(attempts) == 2
    assert server is lazy.server


async def test_a_build_that_fails_after_its_only_caller_left_is_retried() -> None:
    lazy = LazyFastApiMCP(app)
    started = threading.Event()
    release = threading.Event()
    attempts: list[int] = []
    real_setup = FastApiMCP.setup_server

    def setup_failing_once(self: FastApiMCP) -> None:
        attempts.append(1)
        if len(attempts) == 1:
            started.set()
            release.wait(timeout=30)
            raise RuntimeError("schema generation failed")
        real_setup(self)

    with patch.object(FastApiMCP, "setup_server", setup_failing_once):
        first = asyncio.create_task(lazy.build_server())
        await asyncio.to_thread(started.wait, 30)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        failed_build = lazy._build_task
        assert failed_build is not None
        release.set()
        await asyncio.wait({failed_build})

        server = await lazy.build_server()

    assert len(attempts) == 2, "the next connection rethrew the cached failure instead of rebuilding"
    assert server is lazy.server


class _BuiltOffLoop(Exception):
    pass


async def test_mcp_connection_waits_for_the_off_loop_build_before_serving() -> None:
    route = next(r for r in app.routes if isinstance(r, APIRoute) and r.path == "/mcp" and "GET" in r.methods)
    request = MagicMock(spec=Request)

    with patch.object(
        LazyFastApiMCP, "build_server", AsyncMock(spec=LazyFastApiMCP.build_server, side_effect=_BuiltOffLoop)
    ):
        with pytest.raises(_BuiltOffLoop):
            await route.endpoint(request)


async def test_an_mcp_client_lists_the_tools_over_the_mounted_endpoints() -> None:
    # A real HTTP round trip: the client opens the SSE stream, then POSTs its requests to
    # the messages URL the stream advertises, so the routes and transport must agree.
    api = FastAPI()

    @api.get("/ping", operation_id="ping")
    async def ping() -> str:
        return "pong"

    LazyFastApiMCP(api).mount()
    # Uvicorn serves the socket bound here, so no other process can take the port between
    # choosing it and listening on it.
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(api, lifespan="off", log_level="warning"))
    serving = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        async with asyncio.timeout(30):
            while not server.started:
                assert not serving.done(), "the server stopped before it started serving"
                await asyncio.sleep(0.01)
        async with sse_client(f"http://127.0.0.1:{port}/mcp") as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await asyncio.wait_for(session.initialize(), 30)
                result = await asyncio.wait_for(session.list_tools(), 30)
    finally:
        server.should_exit = True
        try:
            await asyncio.wait_for(serving, 30)
        finally:
            sock.close()

    assert [tool.name for tool in result.tools] == ["ping"]


@pytest.mark.parametrize(
    ("query", "status"),
    [("?session_id=0123456789abcdef0123456789abcdef", 404), ("", 400), ("?session_id=not-a-session", 400)],
    ids=["unknown session", "missing session id", "malformed session id"],
)
def test_a_message_without_a_connection_is_answered_as_the_transport_would(query: str, status: int) -> None:
    # The same status the transport gives once built, so a client sees no difference
    # between a process that has served MCP and one that has not.
    api = FastAPI()
    lazy = LazyFastApiMCP(api)
    lazy.mount()

    response = TestClient(api).post(f"/mcp/messages/{query}", json={})

    assert response.status_code == status
    assert lazy._build_task is None, "a stray message started the server build"
