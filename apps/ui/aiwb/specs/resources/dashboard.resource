# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       BDD keywords for dashboard UI features.
...                 Composes page-level interactions into business-meaningful keywords
...                 suitable for Given-When-Then test cases.
...
...                 Layer: Feature (tests import this, NOT page resources directly)
Resource            common/session.resource
Resource            pages/dashboard_page.resource
Resource            pages/workloads_page.resource
Resource            resources/aiwb_aims.resource


*** Keywords ***
# =============================================================================
# Given keywords (UI preconditions)
# =============================================================================

A workload is running in the project
    [Documentation]    Ensures the project has a deployed model, so the dashboard has a
    ...                workload to list, and waits until it is running so the dashboard's
    ...                workload metrics include it. Sets: TEST_AIM_NAME, TEST_AIM_CANONICAL_NAME.

    AIM is deployed and running

User is on the dashboard page
    [Documentation]    Navigates to the project dashboard (landing page).
    ...                Expects ${UI_BASE_URL} and ${TEST_PROJECT} to be set.

    Navigate to project dashboard    ${UI_BASE_URL}    ${TEST_PROJECT}[name]

# =============================================================================
# When keywords (actions)
# =============================================================================

User switches to project "${project_name}"
    [Documentation]    Switches to a different project using the project selector.

    Select project    ${project_name}

# =============================================================================
# Then keywords (verification)
# =============================================================================

Dashboard should display the overview section
    [Documentation]    Verifies the Overview heading is visible on the dashboard.

    ${text}=    Get overview heading text
    Should Be Equal    ${text}    Overview

Dashboard should display the workloads section
    [Documentation]    Verifies the Workloads heading is visible on the dashboard.

    ${text}=    Get workloads heading text
    Should Be Equal    ${text}    Workloads

Dashboard should show workload stats card
    [Documentation]    Verifies the workloads stats card with project info is displayed.

    ${visible}=    Is workload stats card visible
    Should Be True    ${visible}    msg=Workloads stats card should be visible

Dashboard should show total workloads count
    [Documentation]    Verifies the total workloads label is visible in the stats card.

    ${visible}=    Is total workloads label visible
    Should Be True    ${visible}    msg=Total workloads count label should be visible

Dashboard should show GPU usage charts
    [Documentation]    Verifies both GPU Device Usage and GPU VRAM Usage charts are displayed.

    ${gpu_visible}=    Is GPU device usage chart visible
    Should Be True    ${gpu_visible}    msg=GPU Device Usage chart should be visible
    ${vram_visible}=    Is GPU VRAM usage chart visible
    Should Be True    ${vram_visible}    msg=GPU VRAM Usage chart should be visible

Dashboard should show time range selector
    [Documentation]    Verifies the time range selector is visible for chart periods.

    ${visible}=    Is time range selector visible
    Should Be True    ${visible}    msg=Time range selector should be visible

The chart time range control should be labeled for selection
    [Documentation]    Verifies the shared chart control uses a readable label.

    ${label}=    Get chart time range control label
    Should Be Equal    ${label}    Time range selection

Dashboard should still list the project's workload
    [Documentation]    Waits for the deployed model's row to be shown. Without deployment
    ...                details the table falls back to the name the workload metrics report,
    ...                so either the catalog name or the resource name is accepted. Polls
    ...                because rows fill in after the grid container appears.

    Wait Until Keyword Succeeds    60s    3s    Workloads grid should mention the deployed model

Workloads grid should mention the deployed model
    [Documentation]    Fails until the grid text names the deployed model.

    ${grid_text}=    Get workloads grid text
    ${canonical_listed}=    Run Keyword And Return Status    Should Contain    ${grid_text}    ${TEST_AIM_CANONICAL_NAME}
    ${name_listed}=    Run Keyword And Return Status    Should Contain    ${grid_text}    ${TEST_AIM_NAME}
    Should Be True    ${canonical_listed} or ${name_listed}    msg=Workloads grid does not list the deployed model

User leaves the dashboard and comes back to it
    [Documentation]    Visits another page and returns, so the workloads table refetches
    ...                over the deployments the app already loaded.

    Leave the dashboard through the sidebar    ${TEST_PROJECT}[name]
    Return to the previous page
    Wait for the workloads grid

Dashboard should show the workload's hardware profile
    [Documentation]    Polls until the deployed workload's row shows a profile summary under
    ...                its name. That summary is built only from the deployment list, so it is
    ...                present exactly while deployment details are known.
    ...                Requires: TEST_AIM_ID.

    Wait Until Keyword Succeeds    90s    3s    Workload should show a profile summary

Workload should show a profile summary
    [Documentation]    Fails until the workload's row shows a non-empty profile summary.

    ${summary}=    Get workload profile summary text    ${TEST_AIM_ID}
    Should Not Be Empty    ${summary}    msg=Workload should show a profile summary under its name
    VAR    ${TEST_WORKLOAD_PROFILE_SUMMARY}    ${summary}    scope=SUITE

Dashboard should list the workload without deployment details
    [Documentation]    Verifies the workload is still listed, but no longer shows the profile
    ...                summary it showed while deployment details were known. Polls while the
    ...                table settles. Requires: TEST_AIM_ID.

    Wait Until Keyword Succeeds    60s    3s    Workload row should lack its profile summary

Workload row should lack its profile summary
    [Documentation]    Fails until the workload's row is shown without a profile summary.

    ${count}=    Get workload profile summary count    ${TEST_AIM_ID}
    Should Be Equal As Integers    ${count}    0
    ...    msg=Row should not keep deployment-derived details once they cannot be confirmed
    ${name_cell}=    Get workload name cell text    ${TEST_AIM_ID}
    @{lines}=    Split To Lines    ${TEST_WORKLOAD_PROFILE_SUMMARY}
    FOR    ${line}    IN    @{lines}
        ${detail}=    Strip String    ${line}
        IF    $detail
            Should Not Contain    ${name_cell}    ${detail}
            ...    msg=Row still shows profile detail "${detail}" after deployment details became unknown
        END
    END

Dashboard should say deployment details are missing
    [Documentation]    Verifies the user is told deployment details could not be loaded.

    Wait for missing deployments warning

Dashboard should show workloads table
    [Documentation]    Verifies the workloads table grid is visible below the charts.

    ${visible}=    Is workloads grid visible
    Should Be True    ${visible}    msg=Workloads table should be visible

Dashboard should reflect project "${project_name}"
    [Documentation]    Verifies the project selector shows the expected project name.

    ${selected}=    Get selected project name
    Should Contain    ${selected}    ${project_name}
    Wait for dashboard content
