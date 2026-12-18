# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Frontend E2E tests for the toolbar Documentation button.
...
...                 The button is part of the app chrome, so it is offered on every page and
...                 always leads to the AI Workbench documentation.

# UI resources (feature layer + browser setup)
Resource            resources/common/browser_setup.resource
Resource            resources/aims.resource
Resource            resources/dashboard.resource
Resource            resources/documentation_link.resource

# API resources (infrastructure preconditions, resolved via pythonpath)
Resource            resources/airm_projects.resource

Suite Teardown      Clean Up All Created Projects
Test Setup          Open test browser
Test Teardown       Close test browser


*** Test Cases ***
Documentation button is available on the dashboard
    [Documentation]    Verify that the dashboard offers a Documentation button that leads
    ...                to the AI Workbench documentation.
    [Tags]    ui    navigation    documentation    smoke

    Given a ready project with user access exists
    And user is logged in
    And project "${TEST_PROJECT}[name]" is selected
    And user is on the dashboard page
    Then the Documentation button should be visible
    And the Documentation button should lead to the AI Workbench documentation

Documentation button is available on a model page
    [Documentation]    Verify that a page deeper in the app offers the same Documentation
    ...                button, leading to the same AI Workbench documentation.
    [Tags]    ui    navigation    documentation    models    smoke

    Given a ready project with user access exists
    And user is logged in
    And project "${TEST_PROJECT}[name]" is selected
    And user is on deployed models page
    Then the Documentation button should be visible
    And the Documentation button should lead to the AI Workbench documentation
