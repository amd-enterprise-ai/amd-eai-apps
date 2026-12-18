# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Page object for the shared load-error message (Unable to load data with a
...                 retry button) that any data view can show inside its own container.
...
...                 Layer: Page (selectors and atomic browser interactions live here).


*** Variables ***
# Shared load-error message (components/shared/PageErrorHandler/ErrorMessage).
${LOAD_ERROR_TITLE}             Unable to load data
${LOAD_ERROR_RETRY_LABEL}       Try again
# Message the details page shows when the workload cannot be found.
${WORKLOAD_NOT_FOUND_TITLE}      The workload is not found
# Warning shown beside views that keep their own rows while deployments cannot be read.
${DEPLOYMENTS_MISSING_WARNING}      [data-testid="deployments-unavailable-alert"]


*** Keywords ***
Load error is visible in
    [Documentation]    Waits for the load-error message inside the element matching ${container}.
    [Arguments]    ${container}    ${timeout}

    Wait For Elements State    css=${container} >> text=${LOAD_ERROR_TITLE}    visible    timeout=${timeout}

Retry the load in
    [Documentation]    Clicks the load-error retry button inside ${container}.
    [Arguments]    ${container}

    Click    css=${container} >> role=button[name="${LOAD_ERROR_RETRY_LABEL}"]

Load error is gone from
    [Documentation]    Waits for the load-error message inside ${container} to disappear.
    [Arguments]    ${container}    ${timeout}

    Wait For Elements State    css=${container} >> text=${LOAD_ERROR_TITLE}    detached    timeout=${timeout}

Deployments warning is visible
    [Documentation]    Waits for the notice that deployment details could not be loaded.
    [Arguments]    ${timeout}

    Wait For Elements State    css=${DEPLOYMENTS_MISSING_WARNING}    visible    timeout=${timeout}

Get workload not found message count
    [Documentation]    Returns how many "workload is not found" messages the page shows.

    ${count}=    Get Element Count    text=${WORKLOAD_NOT_FOUND_TITLE}
    RETURN    ${count}

Is retry available in
    [Documentation]    Returns whether the load-error retry button inside ${container} is
    ...                visible and enabled.
    [Arguments]    ${container}    ${timeout}

    VAR    ${button}    css=${container} >> role=button[name="${LOAD_ERROR_RETRY_LABEL}"]
    ${shown}=    Run Keyword And Return Status
    ...    Wait For Elements State    ${button}    visible    timeout=${timeout}
    ${enabled}=    Run Keyword And Return Status
    ...    Wait For Elements State    ${button}    enabled    timeout=${timeout}
    ${available}=    Evaluate    $shown and $enabled
    RETURN    ${available}

Deployments warning is gone
    [Documentation]    Waits for the deployments warning to disappear.
    [Arguments]    ${timeout}

    Wait For Elements State    css=${DEPLOYMENTS_MISSING_WARNING}    detached    timeout=${timeout}
