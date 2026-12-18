# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Low-level keywords for the AIWB MCP server and the API description it is built from.
Library             McpClient
Resource            resources/api/common.resource
Resource            resources/authorization.resource


*** Keywords ***
AIWB base URL
    [Documentation]    Return the AIWB API root URL, without the /v1 prefix.
    ${v1}=    Service API Endpoint    aiwb
    ${base}=    API Root From Versioned URL    ${v1}
    RETURN    ${base}

List AIWB MCP tools
    [Documentation]    Connect to the AIWB MCP server as an MCP client and return the offered tool names.
    [Arguments]    ${base_url}
    ${token}=    Authorization token
    ${names}=    List MCP Tool Names    ${base_url}    ${token}    verify_ssl=${VERIFY_SSL}
    RETURN    ${names}

List AIWB API operation ids
    [Documentation]    Return the operation ids the AIWB API publishes in its OpenAPI description that an
    ...    MCP client should be offered as tools (every operation except those whose only successful reply is a binary file), sorted.
    [Arguments]    ${base_url}
    Create api session    aiwb
    ${response}=    Safe Get Request    ${base_url}/openapi.json    expected_status=200
    ${operation_ids}=    Operation Ids From OpenAPI    ${response.json()}
    RETURN    ${operation_ids}

Send AIWB MCP message
    [Documentation]    POST an MCP initialize message to the AIWB MCP messages endpoint and return the response.
    ...    Without ${session_id} the request names no session.
    [Arguments]    ${base_url}    ${session_id}=${None}
    Create api session    aiwb
    ${request}=    MCP Message Request    ${session_id}
    ${response}=    Safe Post Request    ${base_url}/mcp/messages/    &{request}
    RETURN    ${response}
