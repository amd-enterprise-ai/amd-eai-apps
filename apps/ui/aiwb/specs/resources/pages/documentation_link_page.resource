# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Page object for the Documentation button in the global toolbar.
...                 Contains selectors and atomic browser interactions only.
...                 Business logic and assertions belong in feature resources.


*** Variables ***
# Matched by exact text and external target so documentation cards rendered inside a
# page, which have their own headings and links, are not mistaken for the toolbar button.
${DOCUMENTATION_BUTTON_SELECTOR}    a[target="_blank"]:text-is("Documentation")


*** Keywords ***
Wait for documentation button
    [Documentation]    Waits until the toolbar Documentation button is visible.

    Wait For Elements State    css=${DOCUMENTATION_BUTTON_SELECTOR}    visible    timeout=10s

Get documentation button href
    [Documentation]    Returns the link target of the toolbar Documentation button.

    Wait for documentation button
    ${href}=    Get Attribute    css=${DOCUMENTATION_BUTTON_SELECTOR}    href
    RETURN    ${href}
