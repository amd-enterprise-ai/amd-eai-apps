# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT


*** Settings ***
Documentation       Test scenarios for installations that leave access control to a third party.
...
...                 The Workbench can be installed without built-in API key management and without
...                 publishing models and workspaces outside the cluster. These are install-time
...                 choices, so each scenario checks that the installation under test made the choice
...                 it is about and is not run on any other, which is every default installation.
...                 Run them against an installation made that way.
...
...                 The scenarios check what the Workbench offers, not whether something else installed
...                 on the cluster publishes a model on its own.

Resource            resources/aiwb_third_party_access_control.resource
Resource            resources/aiwb_aims.resource
Resource            resources/aiwb_chat.resource
Resource            resources/aiwb_workspaces.resource
Resource            resources/airm_keywords.resource
Resource            resources/airm_projects.resource

Suite Teardown      Run Keywords    AIM deployments created by this suite are removed
...                 AND    Clean Up All Tracked Resources
...                 AND    Release quota held by shared projects


*** Test Cases ***
API keys cannot be managed without built-in API key management
    [Documentation]    On an installation without API key management, the project's API keys are
    ...    not served at all.
    [Tags]    third-party-access-control    api-keys    negative    kubectl    requires-no-api-key-management

    Given the Workbench is installed without API key management
    And a ready project with user access exists
    When API keys are requested
    Then API keys should not be available

Workspace offers only its in-cluster address without external publishing
    [Documentation]    On an installation that does not publish outside the cluster, a workspace
    ...    shows its in-cluster address and no public one.
    [Tags]    third-party-access-control    workspace    jupyterlab    kubectl    requires-no-external-publishing

    Given the Workbench is installed without external publishing
    And a ready project with user access exists
    When JupyterLab workspace is deployed    gpus=0
    Then the workspace should offer only its in-cluster address
    [Teardown]    Clean Up Workspace Test Resources

Model offers only its in-cluster address and is offered for chat without external publishing
    [Documentation]    On an installation that does not publish outside the cluster, a running model
    ...    shows its in-cluster address and no public one, and is still offered for chat.
    [Tags]    third-party-access-control    aims    chat    requires-gpu    needs-aim-images    kubectl
    ...    requires-no-external-publishing

    Given the Workbench is installed without external publishing
    And a ready project with user access exists
    And the project has GPU quota available
    And AIM is deployed and running
    When chattable AIM services are listed
    Then the running AIM should appear in chattable list
    And the running AIM should offer only its in-cluster address
