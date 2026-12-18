# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Shared UI session keywords for login and project selection.
...                 These cross-cutting concerns are used by all feature resources.
Resource            login.resource
Resource            navigation.resource
Resource            ui_endpoint.resource
Resource            gateway_outage.resource
Resource            resources/common/resource_resolver.resource


*** Keywords ***
User is logged in
    [Documentation]    Logs in to AIWB via Keycloak and sets the base URL for navigation.
    ...                Expects a browser to already be open (via Test Setup).

    ${url}=    AIWB UI endpoint
    Set Test Variable    ${UI_BASE_URL}    ${url}
    Log in via Keycloak    ${url}

Project "${project_name}" is selected
    [Documentation]    Makes the given project the one the user is working in. Switching projects
    ...                through the header selector is what "user switches to project" exercises.

    Open project    ${UI_BASE_URL}    ${project_name}

The project is selected
    [Documentation]    Makes the project created for this test the one the user works in.

    ${project}=    The project object
    Project "${project}[name]" is selected
