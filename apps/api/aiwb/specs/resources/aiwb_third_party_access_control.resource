# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       LAYER 2: Business Logic - installs that leave access control to a third party.
...
...                 The Workbench can be installed without built-in API key management and without
...                 publishing models and workspaces outside the cluster. Those are install-time
...                 choices, so a scenario cannot switch them: it checks that the install under test
...                 made the choice it is about; any other install reports it as not applicable.

Resource            api/api_keys_api.resource
Resource            aiwb_aims.resource
Resource            aiwb_common.resource
Library             Collections
Library             InstallChoices


*** Variables ***
${AIWB_NAMESPACE}           aiwb
${AIWB_API_DEPLOYMENT}      aiwb-api


*** Keywords ***
The Workbench is installed without API key management
    [Documentation]    Confirms the installation turned API key management off for the API. A scenario
    ...    that needs this carries the requires-no-api-key-management tag, so any other installation
    ...    reports it as not applicable before it runs; reaching here on one that offers it fails.
    ...    Reads the choice the installation made, so a regression that serves the endpoints anyway
    ...    still fails the scenario.
    ${offered}=    API key management enabled    ${AIWB_NAMESPACE}    ${AIWB_API_DEPLOYMENT}
    Should Not Be True    ${offered}
    ...    msg=This installation offers API key management, yet the scenario was not reported as not applicable.

The Workbench is installed without external publishing
    [Documentation]    Confirms the installation publishes nothing outside the cluster, neither by the
    ...    API's own choice nor by the cluster's AIM runtime. A scenario that needs this carries the
    ...    requires-no-external-publishing tag, so any other installation reports it as not applicable
    ...    before it runs; reaching here on one that publishes is a contradiction, and fails.
    ${publishing}=    External publishing enabled    ${AIWB_NAMESPACE}    ${AIWB_API_DEPLOYMENT}
    Should Not Be True    ${publishing}
    ...    msg=This installation publishes models or workspaces, yet the scenario was not reported as not applicable.

API keys are requested
    [Documentation]    Asks for the project's API keys, the first thing the API Keys section does.
    ...    Sets: TEST_RESPONSE
    ${project}=    Get Project Namespace
    ${response}=    api_keys_api.List api keys    ${project}
    VAR    ${TEST_RESPONSE}    ${response}    scope=TEST

API keys should not be available
    [Documentation]    Verifies the request was answered as though there were no such feature.
    Should Be Equal As Integers    ${TEST_RESPONSE.status_code}    404
    ...    msg=API keys should not be available, got status ${TEST_RESPONSE.status_code}

The workspace should offer only its in-cluster address
    [Documentation]    Verifies the workspace shows its in-cluster address and nothing outside it.
    ...    Requires: TEST_WORKSPACE_ID
    ${namespace}=    Get Project Namespace
    ${response}=    Get AIWB workload    ${TEST_WORKSPACE_ID}    namespace=${namespace}    expected_status=200
    ${endpoints}=    Get From Dictionary    ${response.json()}    endpoints
    Dictionary Should Contain Key    ${endpoints}    internal
    Dictionary Should Not Contain Key    ${endpoints}    external
    ...    msg=Workspace should not be published outside the cluster: ${endpoints}

The running AIM should offer only its in-cluster address
    [Documentation]    Verifies the model shows its in-cluster address and nothing outside it.
    ...    Requires: TEST_AIM_ID
    ${response}=    Get AIM Service By ID    ${TEST_AIM_ID}    expected_status=200
    ${endpoints}=    Get From Dictionary    ${response.json()}    endpoints
    Dictionary Should Contain Key    ${endpoints}    internal
    Dictionary Should Not Contain Key    ${endpoints}    external
    ...    msg=Model should not be published outside the cluster: ${endpoints}
