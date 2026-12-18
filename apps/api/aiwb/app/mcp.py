# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""MCP endpoint that loads the MCP libraries and builds its tool list on first use."""

import asyncio
from collections.abc import Sequence
from typing import TYPE_CHECKING
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request, Response

if TYPE_CHECKING:
    from fastapi_mcp.transport.sse import FastApiSseTransport
    from mcp.server.lowlevel.server import Server


class LazyFastApiMCP:
    """Serves FastApiMCP over SSE, creating it on the first MCP connection.

    Importing the MCP libraries and building the tools from the OpenAPI schema dominate
    the API's import time. Deferring both to the first connection keeps startup fast and
    also guarantees every route registered after mounting is included in the tool list.

    ``exclude_operations`` are operation IDs left out of the tool list. A tool call is proxied
    through the API and its whole response is buffered in memory before it is returned, so a route
    that streams a large body must not be offered as a tool.
    """

    def __init__(self, fastapi: FastAPI, mount_path: str = "/mcp", exclude_operations: Sequence[str] = ()) -> None:
        self.fastapi = fastapi
        self.mount_path = mount_path
        self.exclude_operations = list(exclude_operations)
        self._server: Server | None = None
        self._transport: FastApiSseTransport | None = None
        self._build_task: asyncio.Future[None] | None = None

    @property
    def server(self) -> "Server":
        # Building synchronously here would block the event loop for seconds; every
        # caller must go through build_server(), which builds off the loop.
        if self._server is None:
            raise RuntimeError("The MCP server is not built yet; await build_server() first")
        return self._server

    def _build(self) -> None:
        # Imported here, not at the top: loading the MCP libraries alone is a measurable
        # share of the API's import time, and most API processes never serve MCP.
        from fastapi_mcp import FastApiMCP  # noqa: PLC0415
        from fastapi_mcp.transport.sse import FastApiSseTransport  # noqa: PLC0415

        built = FastApiMCP(self.fastapi, exclude_operations=self.exclude_operations or None)
        self._transport = FastApiSseTransport(f"{self.mount_path}/messages/")
        # Assigned last: a server that is visible is one whose transport is ready.
        self._server = built.server

    async def build_server(self) -> "Server":
        """Return the server, building it once in a worker thread.

        The build is CPU-bound and takes seconds; running it on the event loop would
        stall every other request the single API worker is serving.
        """
        if self._server is None:
            # One shared build that every caller awaits. It is shielded so that a
            # cancelled caller (a client that disconnects) cannot release a later caller
            # into a second, concurrent build while the first worker thread still runs.
            if self._build_task is None:
                build = asyncio.ensure_future(asyncio.to_thread(self._build))
                build.add_done_callback(self._forget_failed_build)
                self._build_task = build
            await asyncio.shield(self._build_task)
        assert self._server is not None
        return self._server

    def _forget_failed_build(self, build: "asyncio.Future[None]") -> None:
        # Runs when the build finishes, even if every caller waiting on it was
        # cancelled, so the next connection retries instead of rethrowing a cached failure.
        if (build.cancelled() or build.exception() is not None) and self._build_task is build:
            self._build_task = None

    def mount(self) -> None:
        """Register the SSE connection and message endpoints FastApiMCP.mount_sse() would."""

        @self.fastapi.get(self.mount_path, include_in_schema=False, operation_id="mcp_connection")
        async def handle_mcp_connection(request: Request) -> None:
            server = await self.build_server()
            assert self._transport is not None
            async with self._transport.connect_sse(request.scope, request.receive, request._send) as (reader, writer):
                await server.run(
                    reader,
                    writer,
                    server.create_initialization_options(notification_options=None, experimental_capabilities={}),
                    raise_exceptions=False,
                )

        @self.fastapi.post(f"{self.mount_path}/messages/", include_in_schema=False, operation_id="mcp_messages")
        async def handle_post_message(request: Request) -> Response:
            # A message is only valid for a session that a GET connection opened, and that
            # connection built the transport. Without one, answer exactly as the transport
            # would (400 for a missing or malformed session id, 404 for an unknown one)
            # rather than starting a multi-second build.
            if self._transport is None:
                session_id = request.query_params.get("session_id")
                if session_id is None:
                    raise HTTPException(status_code=400, detail="session_id is required")
                try:
                    UUID(hex=session_id)
                except ValueError:
                    raise HTTPException(status_code=400, detail="Invalid session ID") from None
                raise HTTPException(status_code=404, detail="Could not find session")
            return await self._transport.handle_fastapi_post_message(request)
