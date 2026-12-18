# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Low-level keywords for AIWB blueprint deployment endpoints.
Library             RequestsLibrary
Library             Collections
Resource            resources/api/common.resource
Resource            resources/api/external_aim.resource


*** Keywords ***
Get blueprint application
    [Documentation]    Fetch the published application without sending API credentials to it.
    [Arguments]    ${access_url}    ${deployment_id}
    ${session}=    Create AIM external session    ${access_url}    ${deployment_id}
    ${response}=    Get From AIM External Endpoint    ${session}    /
    ...    expected_status=200    timeout=10
    RETURN    ${response}

Blueprint deployments endpoint
    [Documentation]    Return the blueprint deployments collection endpoint URL.
    [Arguments]    ${project}    ${blueprint_id}
    ${endpoint}=    Service API Endpoint    aiwb
    ...    endpoint=projects/${project}/blueprints/${blueprint_id}/deployments
    RETURN    ${endpoint}

Deploy blueprint
    [Documentation]    Create a blueprint deployment via AIWB API.
    [Arguments]    ${project}    ${blueprint_id}    ${platform}=instinct    ${expected_status}=202
    Create api session    aiwb
    ${endpoint}=    Blueprint deployments endpoint    ${project}    ${blueprint_id}
    ${body}=    Create Dictionary    platform=${platform}
    # Deploying renders the chart first, which the API allows up to 120 seconds.
    ${response}=    Safe Post Request    ${endpoint}    json=${body}    expected_status=${expected_status}
    ...    timeout=150
    RETURN    ${response}

List blueprint deployments
    [Documentation]    List blueprint deployments for a project.
    [Arguments]    ${project}    ${blueprint_id}    ${expected_status}=200
    Create api session    aiwb
    ${endpoint}=    Blueprint deployments endpoint    ${project}    ${blueprint_id}
    ${response}=    Safe Get Request    ${endpoint}    expected_status=${expected_status}
    RETURN    ${response}

Get blueprint deployment
    [Documentation]    Get a blueprint deployment by ID.
    [Arguments]    ${project}    ${blueprint_id}    ${deployment_id}    ${expected_status}=200
    Create api session    aiwb
    ${endpoint}=    Blueprint deployments endpoint    ${project}    ${blueprint_id}
    ${response}=    Safe Get Request    ${endpoint}/${deployment_id}    expected_status=${expected_status}
    RETURN    ${response}

Delete blueprint deployment
    [Documentation]    Delete a blueprint deployment and its owned resources.
    [Arguments]    ${project}    ${blueprint_id}    ${deployment_id}    ${expected_status}=204
    Create api session    aiwb
    ${endpoint}=    Blueprint deployments endpoint    ${project}    ${blueprint_id}
    ${response}=    Safe Delete Request    ${endpoint}/${deployment_id}    expected_status=${expected_status}
    RETURN    ${response}
