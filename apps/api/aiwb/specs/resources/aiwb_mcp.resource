# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Business-logic keywords for the AIWB MCP server.
Resource            resources/api/mcp.resource
Resource            resources/api/health.resource
Library             Collections


*** Keywords ***
The workbench is available
    [Documentation]    The workbench API answers its health check.
    Verify AIWB health

An MCP client connects to the workbench
    [Documentation]    Connects as an MCP client and lists the tools the workbench offers.
    ...    Sets: TEST_MCP_TOOLS
    ${base_url}=    AIWB base URL
    ${tools}=    List AIWB MCP tools    ${base_url}
    VAR    ${TEST_MCP_TOOLS}    ${tools}    scope=TEST

The client should be offered a tool for every API operation except binary archive downloads
    [Documentation]    The tools must match the operations the API publishes, so an MCP client
    ...    can do everything the API allows and nothing it does not. Operations whose only
    ...    successful reply is a binary file, today the adapter zip export, are the exception: a
    ...    tool call buffers the whole reply, so the workbench does not offer them as tools.
    ...    Downloads documented as text, such as a dataset's JSONL file, are still tools.
    Should Not Be Empty    ${TEST_MCP_TOOLS}    msg=The workbench offered no MCP tools
    ${base_url}=    AIWB base URL
    ${operations}=    List AIWB API operation ids    ${base_url}
    Lists Should Be Equal    ${TEST_MCP_TOOLS}    ${operations}

An MCP message is sent without naming a session
    [Documentation]    Sends an MCP message with no session id.
    ...    Sets: TEST_MCP_MESSAGE_RESPONSE
    ${base_url}=    AIWB base URL
    ${response}=    Send AIWB MCP message    ${base_url}
    VAR    ${TEST_MCP_MESSAGE_RESPONSE}    ${response}    scope=TEST

An MCP message is sent for a session that was never opened
    [Documentation]    Sends an MCP message naming a well-formed session id that no client opened.
    ...    Sets: TEST_MCP_MESSAGE_RESPONSE
    ${base_url}=    AIWB base URL
    ${session_id}=    Unopened MCP session id
    ${response}=    Send AIWB MCP message    ${base_url}    session_id=${session_id}
    VAR    ${TEST_MCP_MESSAGE_RESPONSE}    ${response}    scope=TEST

The message should be rejected as invalid
    [Documentation]    The workbench refuses the message as a malformed request.
    Should Be Equal As Integers    ${TEST_MCP_MESSAGE_RESPONSE.status_code}    400

The message should be rejected as not found
    [Documentation]    The workbench refuses the message because it knows no such session.
    Should Be Equal As Integers    ${TEST_MCP_MESSAGE_RESPONSE.status_code}    404
