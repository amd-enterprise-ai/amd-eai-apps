# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       BDD keywords for installs that leave access control to a third party.
...
...                 The Workbench can be installed without API key management and without
...                 publishing workspaces and models outside the cluster. Those are install-time
...                 choices, so a scenario cannot switch them: it checks that the install under test
...                 made the choice it is about; any other install reports it as not applicable.
...
...                 Layer: Feature (tests import this, NOT page resources directly)
Resource            common/navigation.resource
Resource            resources/aiwb_common.resource
Resource            pages/api_keys_page.resource
Resource            pages/workspaces_page.resource
# The same install-choice reader the not-applicable check uses, so both judge the install alike.
Library             InstallChoices


*** Variables ***
${AIWB_NAMESPACE}               aiwb
${AIWB_API_DEPLOYMENT}          aiwb-api
# The workspaces catalog lists a deployed workspace under its catalog name.
${JUPYTERLAB_CATALOG_NAME}      JupyterLab
# A link to the details of an API key that was saved while the installation still had them.
${SAVED_API_KEY_ID}             00000000-0000-0000-0000-000000000000


*** Keywords ***
The Workbench is installed without API key management
    [Documentation]    Confirms the installation turned API key management off. A scenario that
    ...                needs this carries the requires-no-api-key-management tag, so any other
    ...                installation reports it as not applicable before it runs; reaching here on
    ...                one that offers it fails.

    ${offered}=    API key management enabled    ${AIWB_NAMESPACE}    ${AIWB_API_DEPLOYMENT}
    Should Not Be True    ${offered}
    ...    msg=This installation offers API key management, yet the scenario was not reported as not applicable.

The Workbench is installed without external publishing
    [Documentation]    Confirms the installation publishes nothing outside the cluster. A scenario
    ...                that needs this carries the requires-no-external-publishing tag, so any other
    ...                installation reports it as not applicable before it runs; reaching here on
    ...                one that publishes fails.

    ${publishing}=    External publishing enabled    ${AIWB_NAMESPACE}    ${AIWB_API_DEPLOYMENT}
    Should Not Be True    ${publishing}
    ...    msg=This installation publishes models or workspaces, yet the scenario was not reported as not applicable.

User opens the API Keys page by its address
    [Documentation]    Opens the API Keys page without going through the menu.
    ...                Expects ${UI_BASE_URL} and ${TEST_PROJECT} to be set.

    Open API keys page by address    ${UI_BASE_URL}    ${TEST_PROJECT}[name]

User opens the details link of a saved API key
    [Documentation]    Opens the details page of an API key by its address, as a saved link would.
    ...                Expects ${UI_BASE_URL} and ${TEST_PROJECT} to be set.

    Open API key details page by address    ${UI_BASE_URL}    ${TEST_PROJECT}[name]    ${SAVED_API_KEY_ID}

The page should say API key management is not available
    [Documentation]    Verifies the page shows the notice and offers none of the key operations.
    ...                The notice only shows once the installation's configuration has been read,
    ...                so it also tells that anything the page decides from that configuration,
    ...                the menu included, has been decided.

    Wait Until Keyword Succeeds    30s    2s    API keys disabled notice should be shown
    ${create_buttons}=    Get Create API key button count
    Should Be Equal As Integers    ${create_buttons}    0
    ...    msg=The page should not offer creating an API key on this installation.
    ${metrics}=    Get API key metrics header count
    Should Be Equal As Integers    ${metrics}    0
    ...    msg=The page should not show an API key's details on this installation.

API keys disabled notice should be shown
    [Documentation]    Polls helper: the notice appears after the installation's configuration loads.

    ${notices}=    Get API keys disabled notice count
    Should Be Equal As Integers    ${notices}    1
    ...    msg=The page does not say API key management is not available.

API Keys should not be offered in the menu
    [Documentation]    Verifies the sidebar is fully shown, then that it has no API Keys entry.
    ...                Call it after "the page should say API key management is not available",
    ...                which is what shows the configuration the menu depends on has been read.

    Wait for menu page    Dashboard
    ${count}=    Get menu page count    API Keys
    Should Be Equal As Integers    ${count}    0
    ...    msg=The menu should not offer API Keys on this installation.

Workspace should not be offered for launching
    [Documentation]    Verifies the JupyterLab workspace's card shows no Launch action.
    ...                Waits for that card to show the workspace as deployed first, so the
    ...                check does not pass on a card that has not loaded yet.

    Wait Until Keyword Succeeds    60s    2s    Workspace card should show the workspace as deployed
    ${launch_buttons}=    Get Launch Button Count On Workspace Card    ${JUPYTERLAB_CATALOG_NAME}
    Should Be Equal As Integers    ${launch_buttons}    0
    ...    msg=The catalog should not offer launching a workspace on this installation.

The workspace's actions should still be offered
    [Documentation]    Verifies the JupyterLab card still offers its other actions, such as
    ...                details and undeploy, under a labelled Actions button.
    ...                Call it after "workspace should not be offered for launching", which waits
    ...                for the card to show the workspace as deployed.

    ${actions_buttons}=    Get Actions Button Count On Workspace Card    ${JUPYTERLAB_CATALOG_NAME}
    Should Be Equal As Integers    ${actions_buttons}    1
    ...    msg=The ${JUPYTERLAB_CATALOG_NAME} card should offer its actions under an Actions button.

Workspace card should show the workspace as deployed
    [Documentation]    Polls helper: the workspace is already running, so once its card has the
    ...                deployment, the card no longer offers Deploy. Only the workspace's own card
    ...                counts, since an unrelated card may lack Deploy for other reasons.

    ${cards}=    Get Workspace Card Count By Name    ${JUPYTERLAB_CATALOG_NAME}
    Should Be Equal As Integers    ${cards}    1
    ...    msg=Expected one ${JUPYTERLAB_CATALOG_NAME} card, found ${cards}.
    ${deploy_buttons}=    Get Deploy Button Count On Workspace Card    ${JUPYTERLAB_CATALOG_NAME}
    Should Be Equal As Integers    ${deploy_buttons}    0
    ...    msg=The ${JUPYTERLAB_CATALOG_NAME} card still offers Deploy.
