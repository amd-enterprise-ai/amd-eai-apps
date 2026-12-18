# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Frontend E2E tests for installs that leave access control to a third party.
...
...                 The Workbench can be installed without built-in API key management and without
...                 publishing workspaces and models outside the cluster. These are install-time
...                 choices, so each scenario checks that the installation under test made the choice
...                 it is about and is not run on any other, which is every default installation.
...                 Run them against an installation made that way.

# UI resources (feature layer + browser setup)
Resource            resources/common/browser_setup.resource
Resource            resources/third_party_access_control.resource
Resource            resources/workspaces.resource

# API resources (infrastructure preconditions, resolved via pythonpath)
Resource            resources/aiwb_workspaces.resource
Resource            resources/airm_projects.resource

Suite Teardown      Run Keywords    Clean Up Workspace Test Resources    AND    Clean Up All Created Projects
Test Setup          Open test browser
Test Teardown       Tear down workspace test


*** Test Cases ***
API Keys section is not available without built-in API key management
    [Documentation]    On an installation without API key management, the sidebar does not offer
    ...                an API Keys section, and opening the page by its address only explains
    ...                that API key management is not available.
    [Tags]    ui    third-party-access-control    api-keys    navigation    requires-no-api-key-management

    Given a ready project with user access exists
    And the Workbench is installed without API key management
    And user is logged in
    And the project is selected
    When user opens the API Keys page by its address
    Then the page should say API key management is not available
    And API Keys should not be offered in the menu

A saved API key link is not usable without built-in API key management
    [Documentation]    On an installation without API key management, a saved link to an API
    ...                key's details explains that API key management is not available instead
    ...                of showing the key.
    [Tags]    ui    third-party-access-control    api-keys    details    requires-no-api-key-management

    Given a ready project with user access exists
    And the Workbench is installed without API key management
    And user is logged in
    And the project is selected
    When user opens the details link of a saved API key
    Then the page should say API key management is not available

Workspace is not offered for launching without external publishing
    [Documentation]    On an installation that does not publish outside the cluster, a running
    ...                workspace has no address a browser can open, so the workspace catalog
    ...                offers no Launch action for it. Its other actions stay under an Actions
    ...                button.
    [Tags]    ui    third-party-access-control    workspace    launch    jupyterlab    kubectl
    ...    requires-no-external-publishing

    Given the Workbench is installed without external publishing
    And a fresh project sized for one CPU-only workspace exists
    And JupyterLab workspace is deployed    gpus=0
    And workspace transitions to "Running"
    And user is logged in
    And the project is selected
    When user is on workspaces page
    Then workspace should not be offered for launching
    And the workspace's actions should still be offered
