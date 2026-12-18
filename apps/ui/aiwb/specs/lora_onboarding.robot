# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Frontend E2E tests for LoRA folder upload onboarding.
Resource            resources/common/browser_setup.resource
Resource            resources/loras.resource
Resource            resources/lora_onboarding.resource
Resource            resources/airm_projects.resource
Suite Teardown      Run Keywords
...                 Clean Up All Created Adapter Artifacts
...                 AND
...                 Clean Up All Created Adapter Weights
...                 AND
...                 Clean Up All Created Projects
...                 AND
...                 Remove LoRA folder fixtures
Test Setup          Open test browser
Test Teardown       Close test browser


*** Test Cases ***
Onboard a LoRA described by its manifest
    [Documentation]    Verify a user can onboard a LoRA folder whose adapter-manifest.yaml
    ...    fully describes it, and see it appear ready in the project.
    [Tags]    ui    loras    onboard    kubectl

    Given a ready project with user access exists
    And the project can store adapter weights
    And user is logged in
    And project "${TEST_PROJECT}[name]" is selected
    And user is on LoRAs page
    And the user has a complete LoRA folder with a valid manifest
    When user selects the folder and confirms the displayed metadata
    Then the ready LoRA should appear in the project
    And the LoRA should carry the manifest's base model

Onboard a LoRA described by its PEFT configuration
    [Documentation]    Verify a user can onboard a LoRA folder that has no manifest by
    ...    supplying the missing Adapter ID, see the parsed hyperparameters and matched base
    ...    model, and later see those same hyperparameters on the onboarded LoRA's details.
    [Tags]    ui    loras    onboard    details    kubectl    needs-aim-images    lora-recipe    open-lora-recipe

    Given a ready project with user access exists
    And the project can store adapter weights
    And user is logged in
    And project "${TEST_PROJECT}[name]" is selected
    And user is on LoRAs page
    And the user has a complete LoRA folder without a manifest
    When user selects the folder and supplies the missing adapter identity
    Then the parsed training characteristics and compatible model are shown
    When user onboards the LoRA
    Then the ready LoRA appears in the project with the submitted metadata
    When the user views the LoRA details
    Then the rank, alpha, and dropout from that configuration are shown

Exported adapter keeps its training settings when onboarded from its folder
    [Documentation]    Verify a LoRA folder exported from an adapter the workbench trained
    ...    carries the settings it was trained with into the onboarded LoRA, so they show on
    ...    its details instead of being lost.
    [Tags]    ui    loras    onboard    export    details    kubectl

    Given a ready project with user access exists
    And the project can store adapter weights
    And user is logged in
    And the project is selected
    And user is on LoRAs page
    And the user has a LoRA folder exported from an adapter the workbench trained
    When user selects the folder and confirms the displayed metadata
    Then the ready LoRA should appear in the project
    When the user views the LoRA details
    Then the training settings recorded in the folder are shown

Reject an incomplete LoRA folder before uploading
    [Documentation]    Verify a folder missing its weights is rejected locally, with nothing
    ...    uploaded and no way to proceed.
    [Tags]    ui    loras    onboard    negative

    Given a ready project with user access exists
    And user is logged in
    And project "${TEST_PROJECT}[name]" is selected
    And user is on LoRAs page
    And the user has a LoRA folder that is missing its weights
    When user selects the folder
    Then the modal explains which files are missing
    And onboarding remains unavailable
    And nothing is uploaded to the project

Keep working while a LoRA uploads
    [Documentation]    Verify the upload progress stays visible, and the user is told when
    ...    the LoRA is ready, while working elsewhere in the workbench.
    [Tags]    ui    loras    onboard    background    kubectl    needs-aim-images    lora-recipe    open-lora-recipe

    Given a ready project with user access exists
    And the project can store adapter weights
    And user is logged in
    And project "${TEST_PROJECT}[name]" is selected
    And user is on LoRAs page
    And the user has started onboarding a LoRA folder
    When user moves to another part of the workbench
    And the user checks the upload progress
    Then the upload progress stays visible
    When the upload finishes
    Then the user is told when the LoRA is ready

Cancel an in-progress LoRA upload
    [Documentation]    Verify canceling and confirming removes the LoRA from the project at
    ...    once and leaves no uploaded files behind in storage.
    [Tags]    ui    loras    onboard    cancel    kubectl    needs-aim-images    lora-recipe    open-lora-recipe

    Given a ready project with user access exists
    And the project can store adapter weights
    And user is logged in
    And project "${TEST_PROJECT}[name]" is selected
    And user is on LoRAs page
    And the user has started onboarding a LoRA folder
    When user cancels the upload and confirms the cancellation
    Then the LoRA no longer appears in the project
    And none of its uploaded files remain in project storage

Keep uploading when the user changes their mind about cancelling
    [Documentation]    Verify dismissing the cancel confirmation leaves the upload running
    ...    and the LoRA still reaches ready.
    [Tags]    ui    loras    onboard    cancel    kubectl    needs-aim-images    lora-recipe    open-lora-recipe

    Given a ready project with user access exists
    And the project can store adapter weights
    And user is logged in
    And project "${TEST_PROJECT}[name]" is selected
    And user is on LoRAs page
    And the user has started onboarding a LoRA folder
    When user asks to cancel the upload but does not confirm
    Then the upload continues
    When the upload finishes
    Then the ready LoRA should appear in the project
