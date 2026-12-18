# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Robot Framework library that talks to the workbench as an MCP client would."""

import asyncio
import uuid
from typing import Any

import httpx
from mcp import ClientSession
from mcp.client.sse import sse_client


class McpClient:
    """Lists the tools the workbench's MCP server offers, over its SSE transport."""

    ROBOT_LIBRARY_SCOPE = "GLOBAL"

    def list_mcp_tool_names(self, base_url: str, token: str, verify_ssl: bool = False) -> list[str]:
        """Connect to <base_url>/mcp, initialize a session and return the offered tool names, sorted."""
        return asyncio.run(self._list_tool_names(base_url.rstrip("/"), token, bool(verify_ssl)))

    def api_root_from_versioned_url(self, versioned_url: str) -> str:
        """Return the API root for a URL ending in its /v1 prefix; MCP and OpenAPI live at the root."""
        return versioned_url.rstrip("/").removesuffix("/v1")

    def unopened_mcp_session_id(self) -> str:
        """Return a well-formed MCP session id that no client has opened."""
        return uuid.uuid4().hex

    def mcp_message_request(self, session_id: str | None = None) -> dict[str, Any]:
        """Return the query parameters and JSON body of an MCP initialize message.

        Without a session id the request names no session, as a client that never connected would send it.
        """
        params = {} if session_id is None else {"session_id": session_id}
        return {"params": params, "json": {"jsonrpc": "2.0", "id": 1, "method": "initialize"}}

    def operation_ids_from_openapi(self, openapi: dict[str, Any]) -> list[str]:
        """Return the sorted operation ids an MCP client should be offered as tools, one per API operation.

        An operation whose successful reply is only a binary file is left out: a tool call buffers the
        whole reply in memory before returning it, so the workbench does not offer file downloads as tools.
        """
        return sorted(
            operation["operationId"]
            for path in openapi["paths"].values()
            for operation in path.values()
            if isinstance(operation, dict) and "operationId" in operation and not _replies_with_a_file(operation)
        )

    async def _list_tool_names(self, base_url: str, token: str, verify_ssl: bool) -> list[str]:
        def client_factory(
            headers: dict[str, str] | None = None,
            timeout: httpx.Timeout | None = None,
            auth: httpx.Auth | None = None,
        ) -> httpx.AsyncClient:
            return httpx.AsyncClient(headers=headers, timeout=timeout, auth=auth, verify=verify_ssl)

        headers = {"Authorization": f"Bearer {token}"}
        async with sse_client(f"{base_url}/mcp", headers=headers, timeout=30, httpx_client_factory=client_factory) as (
            read,
            write,
        ):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await session.list_tools()
        return sorted(tool.name for tool in result.tools)


def _replies_with_a_file(operation: dict[str, Any]) -> bool:
    """Whether every successful reply the operation documents is a binary body.

    A successful reply with no body (a 204, say) is not a file, so it keeps the operation a tool.
    """
    successes = [
        response
        for status, response in operation.get("responses", {}).items()
        if str(status).startswith("2") and isinstance(response, dict)
    ]
    return bool(successes) and all(
        response.get("content")
        and all(
            isinstance(media, dict) and media.get("schema", {}).get("format") == "binary"
            for media in response["content"].values()
        )
        for response in successes
    )
