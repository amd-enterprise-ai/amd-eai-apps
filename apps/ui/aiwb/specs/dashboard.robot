# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Frontend E2E tests for the AIWB project dashboard page.
...
...                 These tests verify the dashboard layout, stats display, GPU usage charts,
...                 workloads table, and project switching behavior. The dashboard is the
...                 project landing page shown at /${project}/.
...
...                 Suite Efficiency Design:
...                 Uses Suite Teardown for project cleanup. Each test handles its own
...                 preconditions via Given steps and creates isolated browser sessions.

# UI resources (feature layer + browser setup)
Resource            resources/common/browser_setup.resource
Resource            resources/dashboard.resource
Resource            resources/workloads.resource

# API resources (infrastructure preconditions, resolved via pythonpath)
Resource            resources/airm_projects.resource

Suite Teardown      Run Keywords    AIM deployments created by this suite are removed    AND    Clean Up All Created Projects
Test Setup          Open test browser
Test Teardown       Close test browser


*** Test Cases ***
# =============================================================================
# Dashboard Layout
# =============================================================================

Dashboard displays overview and workloads sections
    [Documentation]    Verify that the project dashboard loads and displays the two main
    ...                content sections: the Overview area with stats and charts, and the
    ...                Workloads area with the workloads table.
    [Tags]    ui    dashboard    smoke

    Given a ready project with user access exists
    And user is logged in
    And project "${TEST_PROJECT}[name]" is selected
    And user is on the dashboard page
    Then dashboard should display the overview section
    And dashboard should display the workloads section

Shared component labels on the dashboard show readable text
    [Documentation]    Verify that shared chart controls show human-readable labels
    ...                instead of untranslated key strings.
    [Tags]    ui    dashboard    i18n    shared-components    smoke

    Given a ready project with user access exists
    And user is logged in
    And project "${TEST_PROJECT}[name]" is selected
    And user is on the dashboard page
    Then the chart time range control should be labeled for selection

Dashboard keeps listing workloads when deployment details cannot be read
    [Documentation]    When the gateway sheds load, the dashboard workloads table must stay
    ...                usable and say deployment details are missing, not fail silently.
    [Tags]    ui    dashboard    errors    requires-gpu    needs-aim-images    requires-gpu-unallocated:1

    Given a ready project with user access exists
    And the project has GPU quota available
    And a workload is running in the project
    And the project's deployments cannot be read
    And user is logged in
    And project "${TEST_PROJECT}[name]" is selected
    When user is on the dashboard page
    Then dashboard should say deployment details are missing
    And dashboard should still list the project's workload

Dashboard drops deployment details when a later refresh of them fails
    [Documentation]    A user who already saw deployment-derived details keeps seeing the
    ...                workload, but must not keep seeing details that can no longer be
    ...                confirmed once refreshing the deployments fails.
    [Tags]    ui    dashboard    errors    requires-gpu    needs-aim-images    requires-gpu-unallocated:1

    Given a ready project with user access exists
    And the project has GPU quota available
    And a workload is running in the project
    And user is logged in
    And project "${TEST_PROJECT}[name]" is selected
    And user is on the dashboard page
    And dashboard should show the workload's hardware profile
    And the project's deployments cannot be read
    When user leaves the dashboard and comes back to it
    Then dashboard should say deployment details are missing
    And dashboard should list the workload without deployment details
    And the workload's chat and connect actions should be unavailable
    When the project's deployments become readable again
    And user leaves the dashboard and comes back to it
    Then the missing deployments warning should go away
    And dashboard should show the workload's hardware profile
    And the workload's connect action should be available

# =============================================================================
# Dashboard Stats
# =============================================================================

Dashboard shows workload stats and counts
    [Documentation]    Verify that the dashboard displays the workloads stats card with
    ...                total count, GPU usage charts, time range selector, and the
    ...                workloads table.
    [Tags]    ui    dashboard    stats

    Given a ready project with user access exists
    And user is logged in
    And project "${TEST_PROJECT}[name]" is selected
    And user is on the dashboard page
    Then dashboard should show workload stats card
    And dashboard should show total workloads count
    And dashboard should show GPU usage charts
    And dashboard should show time range selector
    And dashboard should show workloads table

# =============================================================================
# Project Navigation
# =============================================================================

Switching projects updates dashboard content
    [Documentation]    Verify that switching between projects via the project selector
    ...                updates the dashboard to reflect the selected project's data.
    [Tags]    ui    dashboard    projects    navigation

    ${first_project}=    Test Name    testing
    ${second_project}=    Test Name    testing-2
    Given a ready project "${first_project}" with user access exists
    And a ready project "${second_project}" with user access exists
    And user is logged in
    And project "${second_project}" is selected
    And user is on the dashboard page
    When user switches to project "${first_project}"
    Then dashboard should reflect project "${first_project}"
    And dashboard should display the overview section
    And dashboard should display the workloads section

Switching projects while on workload details page redirects to dashboard
    [Documentation]    Verify that switching to a different project while viewing a workload's
    ...                details page redirects the user to the new project's dashboard instead
    ...                of showing an error page.
    [Tags]    ui    dashboard    workloads    projects    navigation

    ${first_project}=    Test Name    testing
    ${second_project}=    Test Name    testing-2
    Given a ready project "${first_project}" with user access exists
    And a ready project "${second_project}" with user access exists
    And user is logged in
    And project "${first_project}" is selected
    And user is on workload details page for project "${first_project}"
    When user switches to project "${second_project}"
    Then dashboard should reflect project "${second_project}"
    And dashboard should display the overview section
    And dashboard should display the workloads section
