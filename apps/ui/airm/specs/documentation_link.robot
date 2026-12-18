# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Frontend E2E tests for the toolbar Documentation button.
...
...                 The button is part of the app chrome, so it is offered on every page and
...                 always leads to the Resource Manager documentation.

Resource            resources/common/browser_setup.resource
Resource            resources/dashboard.resource
Resource            resources/clusters.resource
Resource            resources/documentation_link.resource

Test Setup          Open test browser
Test Teardown       Close test browser


*** Test Cases ***
Documentation button is available on the dashboard
    [Documentation]    Verify that the dashboard offers a Documentation button that leads
    ...                to the Resource Manager documentation.
    [Tags]    ui    airm    navigation    documentation    smoke

    Given an admin user is logged in
    And the user is on the dashboard
    Then the Documentation button should be visible
    And the Documentation button should lead to the Resource Manager documentation

Documentation button is available on the clusters page
    [Documentation]    Verify that a page deeper in the app offers the same Documentation
    ...                button, leading to the same Resource Manager documentation.
    [Tags]    ui    airm    navigation    documentation    smoke

    Given an admin user is logged in
    And the user is on the clusters page
    Then the Documentation button should be visible
    And the Documentation button should lead to the Resource Manager documentation
