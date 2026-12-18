# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Operation ids the MCP E2E scenario compares the offered tools against."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent / "libraries"))

from McpClient import McpClient  # noqa: E402


@pytest.mark.parametrize(
    ("versioned", "root"),
    [
        ("https://api.example.com/v1", "https://api.example.com"),
        ("https://api.example.com/v1/", "https://api.example.com"),
        ("http://localhost:8000/prefix/v1", "http://localhost:8000/prefix"),
        ("https://api.example.com", "https://api.example.com"),
    ],
)
def test_api_root_drops_only_the_version_prefix(versioned: str, root: str) -> None:
    assert McpClient().api_root_from_versioned_url(versioned) == root


def test_lists_one_id_per_operation_sorted() -> None:
    openapi = {"paths": {"/b": {"get": {"operationId": "list_b"}}, "/a": {"post": {"operationId": "create_a"}}}}

    assert McpClient().operation_ids_from_openapi(openapi) == ["create_a", "list_b"]


def test_ignores_path_level_keys_that_are_not_operations() -> None:
    openapi = {
        "paths": {
            "/a": {
                "summary": "shared summary",
                "parameters": [{"name": "id", "in": "path"}],
                "get": {"operationId": "get_a"},
            }
        }
    }

    assert McpClient().operation_ids_from_openapi(openapi) == ["get_a"]


def test_ignores_path_level_values_that_cannot_hold_an_operation() -> None:
    openapi = {"paths": {"/a": {"x-foo": None, "x-count": 3, "get": {"operationId": "get_a"}}}}

    assert McpClient().operation_ids_from_openapi(openapi) == ["get_a"]


def test_skips_operations_without_an_id() -> None:
    openapi = {"paths": {"/a": {"get": {"summary": "no id"}, "delete": {"operationId": "delete_a"}}}}

    assert McpClient().operation_ids_from_openapi(openapi) == ["delete_a"]


def test_keeps_a_duplicated_id_so_the_tool_comparison_sees_it() -> None:
    openapi = {"paths": {"/a": {"get": {"operationId": "dup"}}, "/b": {"get": {"operationId": "dup"}}}}

    assert McpClient().operation_ids_from_openapi(openapi) == ["dup", "dup"]


def _binary(media_type: str = "application/zip") -> dict:
    return {"content": {media_type: {"schema": {"type": "string", "format": "binary"}}}}


def test_a_file_download_is_not_expected_as_a_tool() -> None:
    # A tool call buffers the whole reply, so the workbench does not offer streamed file downloads as tools.
    openapi = {"paths": {"/a/export": {"get": {"operationId": "export_a", "responses": {"200": _binary(), "404": {}}}}}}

    assert McpClient().operation_ids_from_openapi(openapi) == []


def test_a_file_download_with_a_json_error_is_still_not_expected_as_a_tool() -> None:
    error = {"content": {"application/json": {"schema": {"type": "object"}}}}
    openapi = {
        "paths": {"/a/export": {"get": {"operationId": "export_a", "responses": {"200": _binary(), "409": error}}}}
    }

    assert McpClient().operation_ids_from_openapi(openapi) == []


@pytest.mark.parametrize(
    "responses",
    [
        {},
        {"204": {"description": "no body"}},
        {"200": {"content": {"application/json": {"schema": {"type": "object"}}}}},
        # A JSON reply beside the file still makes the operation usable as a tool.
        {"200": {"content": {**_binary()["content"], "application/json": {"schema": {"type": "object"}}}}},
        # Only successful replies decide; a binary error body does not.
        {"200": {"content": {"application/json": {}}}, "500": _binary("application/octet-stream")},
        # A bodyless success beside the file is not a download.
        {"200": _binary(), "204": {"description": "no body"}},
    ],
)
def test_an_operation_that_replies_with_data_is_expected_as_a_tool(responses: dict) -> None:
    openapi = {"paths": {"/a": {"get": {"operationId": "get_a", "responses": responses}}}}

    assert McpClient().operation_ids_from_openapi(openapi) == ["get_a"]


def test_an_api_without_paths_has_no_operations() -> None:
    assert McpClient().operation_ids_from_openapi({"paths": {}}) == []


def test_a_message_names_the_given_session() -> None:
    request = McpClient().mcp_message_request("abc")

    assert request["params"] == {"session_id": "abc"}
    assert request["json"]["method"] == "initialize"


def test_a_message_without_a_session_names_none() -> None:
    assert McpClient().mcp_message_request()["params"] == {}


def test_unopened_session_ids_are_well_formed_and_distinct() -> None:
    first, second = McpClient().unopened_mcp_session_id(), McpClient().unopened_mcp_session_id()

    assert first != second
    assert len(first) == 32 and int(first, 16) >= 0
