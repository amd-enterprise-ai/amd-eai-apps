# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Test scenarios for using the workbench through MCP.
Resource            resources/aiwb_mcp.resource


*** Test Cases ***
An MCP client can discover the workbench's tools
    [Documentation]    An AI assistant connecting over MCP is offered one tool per API operation, except
    ...    binary archive downloads such as an adapter export, which a tool call could only return by
    ...    holding the whole archive in memory. Text downloads such as a dataset are still offered.
    [Tags]    mcp    smoke    list

    Given the workbench is available
    When an MCP client connects to the workbench
    Then the client should be offered a tool for every API operation except binary archive downloads

A message sent without an MCP session is rejected as invalid
    [Documentation]    An MCP message must name the session it belongs to.
    [Tags]    mcp    smoke

    Given the workbench is available
    When an MCP message is sent without naming a session
    Then the message should be rejected as invalid

A message for an MCP session that was never opened is rejected as not found
    [Documentation]    Messages are only accepted for a session a client has opened.
    [Tags]    mcp    smoke

    Given the workbench is available
    When an MCP message is sent for a session that was never opened
    Then the message should be rejected as not found
