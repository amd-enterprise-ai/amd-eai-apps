# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       BDD keywords for LoRA folder upload onboarding.
...                 Composes local folder fixtures, the onboarding modal, and the
...                 background upload UI into business-meaningful keywords.
Library             String
Library             libraries/LoraFolderFixtures.py
Resource            common/session.resource
Resource            pages/loras_page.resource
Resource            pages/datasets_page.resource
Resource            resources/aiwb_adapters.resource
Resource            resources/finetune.resource


*** Keywords ***
# =============================================================================
# Given keywords (preconditions)
# =============================================================================

A LoRA-trainable base model exists in the catalog
    [Documentation]    Discovers a real base model this cluster can train a LoRA adapter
    ...    for, so the onboarding modal's compatible-model picker has something to offer.
    ...    Sets LORA_BASE_MODEL.

    A LoRA base model for the cluster's adapter-serving catalog exists

The user has a complete LoRA folder with a valid manifest
    [Documentation]    Builds a local folder whose adapter-manifest.yaml fully describes
    ...    the adapter, the way AIWB's own download-then-reupload round trip does.

    ${suffix}=    Generate Random String    8    [LOWER][NUMBERS]
    VAR    ${TEST_ONBOARD_MODEL_ID}    example-org/e2e-onboard-${suffix}    scope=TEST
    VAR    ${TEST_ONBOARD_DISPLAY_NAME}    e2e-onboard-manifest-${suffix}    scope=TEST
    ${compatible_with}=    Create List    ${ADAPTER_BASE_MODEL_ID}
    ${folder}=    Create LoRA folder described by a manifest
    ...    ${TEST_ONBOARD_MODEL_ID}    ${compatible_with}
    ...    display_name=${TEST_ONBOARD_DISPLAY_NAME}
    VAR    ${TEST_ONBOARD_FOLDER}    ${folder}    scope=TEST

The user has a LoRA folder exported from an adapter the workbench trained
    [Documentation]    Builds a local folder whose manifest records the settings the adapter was
    ...    trained with, the way AIWB's own export writes them. The batch size, epoch count, and
    ...    learning rate are values no other number on the page is likely to equal, so seeing
    ...    them again later can only mean they were read from this folder.

    ${suffix}=    Generate Random String    8    [LOWER][NUMBERS]
    VAR    ${TEST_ONBOARD_MODEL_ID}    example-org/e2e-onboard-${suffix}    scope=TEST
    VAR    ${TEST_ONBOARD_DISPLAY_NAME}    e2e-onboard-exported-${suffix}    scope=TEST
    VAR    ${TEST_ONBOARD_BATCH_SIZE}    12    scope=TEST
    VAR    ${TEST_ONBOARD_EPOCHS}    9    scope=TEST
    VAR    ${TEST_ONBOARD_LEARNING_RATE}    0.35    scope=TEST
    ${compatible_with}=    Create List    ${ADAPTER_BASE_MODEL_ID}
    ${folder}=    Create LoRA folder described by a manifest
    ...    ${TEST_ONBOARD_MODEL_ID}    ${compatible_with}
    ...    display_name=${TEST_ONBOARD_DISPLAY_NAME}
    ...    batch_size=${TEST_ONBOARD_BATCH_SIZE}    epochs=${TEST_ONBOARD_EPOCHS}
    ...    learning_rate=${TEST_ONBOARD_LEARNING_RATE}
    VAR    ${TEST_ONBOARD_FOLDER}    ${folder}    scope=TEST

The user has a complete LoRA folder without a manifest
    [Documentation]    Builds a local folder described only by its PEFT configuration,
    ...    declaring the base model the onboarding modal is expected to match automatically.
    ...    Its rank, alpha, and dropout are values no other number on the page is likely to
    ...    equal, so seeing them again later can only mean they were read from this folder.

    A LoRA-trainable base model exists in the catalog
    VAR    ${TEST_ONBOARD_RANK}    24    scope=TEST
    VAR    ${TEST_ONBOARD_ALPHA}    56    scope=TEST
    VAR    ${TEST_ONBOARD_DROPOUT}    0.07    scope=TEST
    ${folder}=    Create LoRA folder described only by its PEFT configuration    ${LORA_BASE_MODEL}
    ...    rank=${TEST_ONBOARD_RANK}    alpha=${TEST_ONBOARD_ALPHA}    dropout=${TEST_ONBOARD_DROPOUT}
    VAR    ${TEST_ONBOARD_FOLDER}    ${folder}    scope=TEST

The user has a LoRA folder that is missing its weights
    [Documentation]    Builds a local folder with a PEFT config but no adapter weights file.

    ${folder}=    Create LoRA folder missing its weights
    VAR    ${TEST_ONBOARD_FOLDER}    ${folder}    scope=TEST

The user has started onboarding a LoRA folder
    [Documentation]    Submits a PEFT-only folder and parks its part uploads, so the transfer
    ...    stays in progress until a later step lets it finish. The adapter the platform
    ...    registered is located, so its storage is known for later checks and is reclaimed
    ...    at suite teardown even if the scenario ends with the upload still running.

    A LoRA-trainable base model exists in the catalog
    ${folder}=    Create LoRA folder described only by its PEFT configuration    ${LORA_BASE_MODEL}
    VAR    ${TEST_ONBOARD_FOLDER}    ${folder}    scope=TEST
    ${suffix}=    Generate Random String    8    [LOWER][NUMBERS]
    VAR    ${TEST_ONBOARD_MODEL_ID}    example-org/e2e-onboard-${suffix}    scope=TEST
    VAR    ${TEST_ONBOARD_DISPLAY_NAME}    e2e-onboard-${suffix}    scope=TEST
    holdLoRAPartUploads
    User submits the onboarding modal for a PEFT-only folder
    ...    ${TEST_ONBOARD_MODEL_ID}    ${TEST_ONBOARD_DISPLAY_NAME}
    Locate the adapter registered under Adapter ID    ${TEST_ONBOARD_MODEL_ID}

# =============================================================================
# When keywords (actions)
# =============================================================================

User selects the folder and confirms the displayed metadata
    [Documentation]    Opens the onboarding modal, selects the manifest-described folder, and
    ...    confirms the read-only preview without changing anything.

    Open onboard LoRA modal
    Select folder in onboard LoRA modal    ${TEST_ONBOARD_FOLDER}
    Wait for onboard LoRA preview
    Submit onboard LoRA modal
    Locate the adapter registered under Adapter ID    ${TEST_ONBOARD_MODEL_ID}

User selects the folder and supplies the missing adapter identity
    [Documentation]    Opens the onboarding modal, selects the PEFT-only folder, and supplies
    ...    the required Adapter ID and a display name once the matched base model preview is
    ...    ready. Stops short of submitting, so the preview can be checked before it is closed.

    ${suffix}=    Generate Random String    8    [LOWER][NUMBERS]
    VAR    ${TEST_ONBOARD_MODEL_ID}    example-org/e2e-onboard-peft-${suffix}    scope=TEST
    VAR    ${TEST_ONBOARD_DISPLAY_NAME}    e2e-onboard-peft-${suffix}    scope=TEST
    User fills in the onboarding modal for a PEFT-only folder
    ...    ${TEST_ONBOARD_MODEL_ID}    ${TEST_ONBOARD_DISPLAY_NAME}

User onboards the LoRA
    [Documentation]    Submits the filled-in onboarding modal and finds the adapter the platform
    ...    registered, so it is cleaned up with the rest of the suite.

    Submit onboard LoRA modal
    Locate the adapter registered under Adapter ID    ${TEST_ONBOARD_MODEL_ID}

User submits the onboarding modal for a PEFT-only folder
    [Documentation]    Shared submission flow for every PEFT-only (manifest-less) folder: fills
    ...    in the onboarding modal and submits it.
    [Arguments]    ${adapter_id}    ${display_name}

    User fills in the onboarding modal for a PEFT-only folder    ${adapter_id}    ${display_name}
    Submit onboard LoRA modal

User fills in the onboarding modal for a PEFT-only folder
    [Documentation]    Opens the modal, selects the folder, waits for the compatible-model match
    ...    to resolve, and fills in the Adapter ID and display name.
    [Arguments]    ${adapter_id}    ${display_name}

    Open onboard LoRA modal
    Select folder in onboard LoRA modal    ${TEST_ONBOARD_FOLDER}
    Wait for onboard LoRA PEFT fields
    Fill onboard LoRA identity    ${adapter_id}    ${display_name}

User selects the folder
    [Documentation]    Records the current row count, then opens the onboarding modal and
    ...    selects a folder without submitting -- for the rejected-folder scenario.

    Wait for LoRAs table to load
    ${count}=    Get LoRA table row count
    VAR    ${TEST_ONBOARD_ROW_COUNT_BEFORE}    ${count}    scope=TEST
    Open onboard LoRA modal
    Select folder in onboard LoRA modal    ${TEST_ONBOARD_FOLDER}

User moves to another part of the workbench
    [Documentation]    Navigates away from the LoRAs page while an upload is in progress.

    Navigate to datasets page    ${TEST_PROJECT}[name]

User cancels the upload and confirms the cancellation
    [Documentation]    Cancels the in-progress upload from the LoRA row and confirms deletion.

    Open LoRA row actions    ${TEST_ONBOARD_DISPLAY_NAME}
    Click LoRA cancel upload action
    Confirm LoRA upload cancellation

User asks to cancel the upload but does not confirm
    [Documentation]    Opens the cancel confirmation and dismisses it without confirming.

    Open LoRA row actions    ${TEST_ONBOARD_DISPLAY_NAME}
    Click LoRA cancel upload action
    Dismiss LoRA upload cancellation

The upload finishes
    [Documentation]    Lets the parked part uploads through, so the transfer can run to the end.

    releaseHeldLoRAPartUploads

The user views the LoRA details
    [Documentation]    Opens the onboarded adapter's details from its row actions.

    Open LoRA row actions    ${TEST_ONBOARD_DISPLAY_NAME}
    Click LoRA details action

# =============================================================================
# Then keywords (assertions)
# =============================================================================

The LoRA should carry the manifest's base model
    [Documentation]    Verifies the adapter's row names the base model its manifest declared.

    ${row_text}=    Get LoRA row text    ${TEST_ONBOARD_DISPLAY_NAME}
    Should Contain    ${row_text}    ${ADAPTER_BASE_MODEL_ID}

The parsed training characteristics and compatible model are shown
    [Documentation]    Verifies the PEFT preview shows the folder's own rank, alpha, and dropout
    ...    and the automatically matched compatible base model. Must run while the modal
    ...    is still open, since submitting closes it.

    ${preview_text}=    Get onboard LoRA PEFT fields text
    Should Contain    ${preview_text}    ${TEST_ONBOARD_RANK}
    Should Contain    ${preview_text}    ${TEST_ONBOARD_ALPHA}
    Should Contain    ${preview_text}    ${TEST_ONBOARD_DROPOUT}
    Should Contain    ${preview_text}    ${LORA_BASE_MODEL}

The ready LoRA appears in the project with the submitted metadata
    [Documentation]    Verifies the onboarded adapter is listed under the display name that
    ...    was supplied, since a PEFT-only folder has no manifest identity of its own.

    The ready LoRA should appear in the project

The ready LoRA should appear in the project
    [Documentation]    Waits for the onboarded adapter's row to show that it is ready -- either
    ...    because onboarding finished quickly or because an in-progress upload in the
    ...    background eventually completed.

    Wait Until Keyword Succeeds    5 min    3s
    ...    The named row should be present and ready    ${TEST_ONBOARD_DISPLAY_NAME}

The named row should be present and ready
    [Documentation]    Single-poll check: the row exists and its status says the adapter is
    ...    ready, which a pending adapter whose upload is not yet registered as finished
    ...    does not.
    [Arguments]    ${name}

    ${visible}=    LoRA row is visible    ${name}
    Should Be True    ${visible}    msg=No row named '${name}' is visible yet
    ${status}=    Get LoRA status text    ${name}
    Should Contain    ${status}    Complete    msg=The row for '${name}' shows '${status}', not a ready adapter

The modal explains which files are missing
    [Documentation]    Verifies the folder-rejection message names the missing weights file.

    ${text}=    Get onboard LoRA issues text
    Should Contain    ${text}    adapter_model.safetensors

Onboarding remains unavailable
    [Documentation]    Verifies the modal offers no way to proceed with an invalid folder.

    Onboard LoRA submit is disabled

Nothing is uploaded to the project
    [Documentation]    Verifies the invalid folder never registered a new row, by comparing the
    ...    table's row count against the baseline captured before the folder was selected.

    ${count}=    Get LoRA table row count
    Should Be Equal As Integers    ${count}    ${TEST_ONBOARD_ROW_COUNT_BEFORE}

The user checks the upload progress
    [Documentation]    Opens the toolbar's upload progress, reachable from wherever the user has
    ...    navigated to.

    Open LoRA upload progress

The upload progress stays visible
    [Documentation]    Verifies the opened upload progress keeps showing the transfer.

    ${text}=    Get LoRA upload progress text
    Should Contain    ${text}    ${TEST_ONBOARD_DISPLAY_NAME}

The user is told when the LoRA is ready
    [Documentation]    Verifies the success toast appears once the background upload finishes,
    ...    wherever in the app the user has navigated to.

    LoRA ready toast should be visible    ${TEST_ONBOARD_DISPLAY_NAME}

The LoRA no longer appears in the project
    [Documentation]    Verifies the canceled upload's row was removed immediately.

    Wait Until Keyword Succeeds    30s    2s
    ...    LoRA row named "${TEST_ONBOARD_DISPLAY_NAME}" should be absent

LoRA row named "${name}" should be absent
    [Documentation]    Single-poll check used while the cancel request settles.

    ${visible}=    LoRA row is visible    ${name}
    Should Be Equal    ${visible}    ${FALSE}

None of its uploaded files remain in project storage
    [Documentation]    Checks object storage directly, since the UI cannot observe storage, for
    ...    both the files that had arrived and the upload that was still in flight.

    Its weights should no longer occupy project storage
    The adapter should have no unfinished uploads in project storage

The upload continues
    [Documentation]    Verifies dismissing the cancel confirmation left the transfer running.

    ${row_text}=    Get LoRA row text    ${TEST_ONBOARD_DISPLAY_NAME}
    Should Contain    ${row_text}    Uploading

The rank, alpha, and dropout from that configuration are shown
    [Documentation]    Verifies the adapter details modal shows the training hyperparameters
    ...    parsed from adapter_config.json at onboarding time.

    Wait Until Keyword Succeeds    15s    1s    The LoRA details content should show hyperparameters

The LoRA details content should show hyperparameters
    [Documentation]    Single-poll check used while the details modal loads its content.

    ${details}=    Get LoRA details text
    Should Contain    ${details}    ${TEST_ONBOARD_RANK}
    Should Contain    ${details}    ${TEST_ONBOARD_ALPHA}
    Should Contain    ${details}    ${TEST_ONBOARD_DROPOUT}

The training settings recorded in the folder are shown
    [Documentation]    Verifies the adapter details modal shows the batch size, epoch count, and
    ...    learning rate the folder's manifest recorded, not blanks.

    Wait Until Keyword Succeeds    15s    1s    The LoRA details content should show the recorded training settings

The LoRA details content should show the recorded training settings
    [Documentation]    Single-poll check used while the details modal loads its content.

    ${details}=    Get LoRA details text
    Should Contain    ${details}    Batch size: ${TEST_ONBOARD_BATCH_SIZE}
    Should Contain    ${details}    Number of epochs: ${TEST_ONBOARD_EPOCHS}
    Should Contain    ${details}    Learning rate multiplier: ${TEST_ONBOARD_LEARNING_RATE}
