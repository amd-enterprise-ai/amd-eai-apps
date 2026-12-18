# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Feature-layer BDD keywords for the toolbar Documentation button.
...                 Composes page-level interactions into business-meaningful keywords
...                 suitable for Given-When-Then test cases.
Resource            pages/documentation_link_page.resource


*** Variables ***
# The full index URL is asserted on purpose: the button must land on the product's docs index
# from every page, so a page-specific destination inside the same product must fail the check.
${RESOURCE_MANAGER_DOCS_INDEX}    https://enterprise-ai.docs.amd.com/en/latest/resource-manager/overview.html


*** Keywords ***
The Documentation button should be visible
    [Documentation]    Verifies the toolbar offers a Documentation button on the current page.

    Wait for documentation button

The Documentation button should lead to the Resource Manager documentation
    [Documentation]    Verifies the button opens the Resource Manager documentation index, the same
    ...                destination from every page.

    ${href}=    Get documentation button href
    Should Be Equal    ${href}    ${RESOURCE_MANAGER_DOCS_INDEX}
