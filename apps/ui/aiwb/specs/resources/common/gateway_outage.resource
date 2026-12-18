# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Simulated gateway load shedding for UI E2E tests, plus the shared ways
...                 the UI reports data it could not load.
...                 Faults are injected into the test browser's own API calls by the
...                 gateway_faults.js Browser extension, so the cluster and other users are
...                 unaffected and the fault ends with the browser context.
Resource            ../pages/load_error_page.resource
Library             ../../libraries/OutageCounts.py


*** Variables ***
# The UI's own API paths, matched by the gateway-fault JS extension.
${AIM_CATALOG_API_PATH}             ^/api/inference/models$
${PROJECT_DEPLOYMENTS_API_PATH}     ^/api/projects/[^/]+/inference$
${DEPLOYMENT_DETAILS_API_PATH}     ^/api/projects/[^/]+/inference/[^/]+$
${DATASET_DOWNLOAD_API_PATH}       ^/api/projects/[^/]+/datasets/[^/]+/download$
${CUSTOM_PROFILES_API_PATH}        ^/api/projects/[^/]+/models/[^/]+/profiles$
# react-query retries a failed read three times with backoff before reporting it.
${LOAD_ERROR_TIMEOUT}               45s


*** Keywords ***
# =============================================================================
# Given keywords (outage preconditions)
# =============================================================================

The AIM catalog cannot be read
    [Documentation]    The gateway in front of the catalog sheds load, so every catalog
    ...                read the user's browser makes fails.

    answerRequestsWithBadGateway    ${AIM_CATALOG_API_PATH}

The AIM catalog becomes readable again
    [Documentation]    The gateway stops shedding catalog reads.

    stopAnsweringRequestsWithBadGateway    ${AIM_CATALOG_API_PATH}

Dataset downloads are slow to start
    [Documentation]    The cluster takes a few seconds to serve a dataset download, so the
    ...                user has time to see it being prepared.

    holdRequestsFor    ${DATASET_DOWNLOAD_API_PATH}    4000

The project's deployments cannot be read
    [Documentation]    The gateway sheds load, so every read of the project's model
    ...                deployments the user's browser makes fails.

    answerRequestsWithBadGateway    ${PROJECT_DEPLOYMENTS_API_PATH}

The deployment's details cannot be read
    [Documentation]    The gateway sheds load, so every read of a single deployment fails.

    answerRequestsWithBadGateway    ${DEPLOYMENT_DETAILS_API_PATH}

The deployment's details become readable again
    [Documentation]    The gateway stops shedding reads of a single deployment.

    stopAnsweringRequestsWithBadGateway    ${DEPLOYMENT_DETAILS_API_PATH}

The project's deployments become readable again
    [Documentation]    The gateway stops shedding deployment reads.

    stopAnsweringRequestsWithBadGateway    ${PROJECT_DEPLOYMENTS_API_PATH}

A custom model's profiles cannot be read
    [Documentation]    The gateway sheds load, so every read of a custom model's profiles the
    ...                user's browser makes fails.

    answerRequestsWithBadGateway    ${CUSTOM_PROFILES_API_PATH}

A custom model's profiles become readable again
    [Documentation]    The gateway stops shedding reads of a custom model's profiles.

    stopAnsweringRequestsWithBadGateway    ${CUSTOM_PROFILES_API_PATH}

Failed reads of a custom model's profiles should be at least
    [Documentation]    Fails until the browser has had at least ${count} profile reads refused
    ...                during the current outage.
    [Arguments]    ${count}

    ${refused}=    requestsAnsweredWithBadGateway    ${CUSTOM_PROFILES_API_PATH}
    Refused reads should be at least    ${refused}    ${count}

# =============================================================================
# Shared interactions
# =============================================================================

Wait for load error in
    [Documentation]    Waits for the load-error message inside the element matching ${container}.
    [Arguments]    ${container}

    Load error is visible in    ${container}    timeout=${LOAD_ERROR_TIMEOUT}

Click retry in
    [Documentation]    Clicks the load-error retry button inside ${container} and waits for the
    ...                message to clear, which happens once the retried read returns data.
    [Arguments]    ${container}

    Retry the load in    ${container}
    Load error is gone from    ${container}    timeout=30s

Wait for missing deployments warning
    [Documentation]    Waits for the warning that deployment details could not be loaded. The
    ...                warning stays for as long as the outage does, unlike a toast, so a user
    ...                who arrives late still sees it.

    Deployments warning is visible    timeout=${LOAD_ERROR_TIMEOUT}

Details page should say the workload could not be loaded
    [Documentation]    Waits for the load error, checks the page does not claim the workload
    ...                is missing (a definitive answer it cannot give), and that a retry is
    ...                offered.

    Load error is visible in    body    timeout=${LOAD_ERROR_TIMEOUT}
    ${not_found_count}=    Get workload not found message count
    Should Be Equal As Integers    ${not_found_count}    0
    ...    msg=Page should not say the workload is missing when it could not be read
    ${retry_available}=    Is retry available in    body    timeout=10s
    Should Be True    ${retry_available}    msg=Page should offer a retry

The missing deployments warning should go away
    [Documentation]    Waits for the deployments warning to clear once deployments are readable
    ...                again, so a user is not left with a warning about a problem that ended.

    Deployments warning is gone    timeout=${LOAD_ERROR_TIMEOUT}
