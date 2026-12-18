# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Blueprint deployment lifecycle.
...
...                 Blueprints are an experimental install-time choice, so these scenarios run
...                 against an installation that turned them on.
Resource            resources/aiwb_blueprints.resource
Resource            resources/airm_projects.resource
Suite Teardown      Run Keywords    Clean Up All Tracked Resources
...                 AND    Release quota held by shared projects
Test Teardown       Clean Up Blueprint Deployments

*** Test Cases ***
A blueprint is deployed and then removed
    [Documentation]    A deployed blueprint is found again in its project and becomes ready, and
    ...    deleting it removes everything it created.
    [Tags]    blueprints    requires-blueprints    deploy    delete    kubectl    requires-gpu-model:MI300X    requires-gpu-total:2    requires-gpu-unallocated:2

    Given a ready project with user access exists
    And the project has quota for the Agentic RAG blueprint
    When the Agentic RAG blueprint is deployed
    Then the blueprint deployment should be found in the project
    And the blueprint deployment should be ready and accessible
    When the blueprint deployment is deleted
    Then the blueprint deployment should no longer be found in the project
    And the blueprint deployment should leave nothing behind in the project
