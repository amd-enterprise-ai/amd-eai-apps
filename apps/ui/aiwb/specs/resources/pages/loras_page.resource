# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Page object for the AIWB LoRAs page.
...                 Contains selectors and atomic browser interactions only.

Resource            ../common/navigation.resource


*** Variables ***
${LORAS_PATH}                  /fine-tuning/loras
${LORAS_PAGE}                  css=[data-testid="loras-page"]
${LORAS_TABLE}                 css=[data-testid="loras-page"] table
${LORAS_ROWS}                  css=[data-testid="loras-page"] table tbody tr
${LORAS_FIRST_ROW}             css=[data-testid="loras-page"] table tbody tr:first-of-type
${LORAS_STATUS_CELL_SELECTOR}    td:nth-of-type(2)
${LORAS_DEPLOYMENT_COUNT_CELL_SELECTOR}    td:nth-of-type(3)
${LORAS_EMPTY_STATE}           text="This project has no LoRA adapters or active LoRA fine-tuning jobs."
${LORAS_PAGINATION}            css=[data-testid="loras-page"] nav[role="navigation"][data-slot="pagination"]
${LORAS_PAGINATION_NEXT}       css=[data-testid="loras-page"] nav[role="navigation"][data-slot="pagination"] button[aria-label="next page button"]
${LORAS_SEARCH_INPUT}          css=[data-testid="loras-page"] input[placeholder="Search"]
${LORAS_ACTIONS_BUTTON}        css=[data-testid="loras-actions"]
# The Relevant docs block is the only <section> on the page, and its cards are the only
# external links inside it.
${LORAS_RELEVANT_DOCS_LINKS}    css=[data-testid="loras-page"] section a[target="_blank"]
${LORAS_FINETUNE_BUTTON}       css=[data-testid="loras-finetune"]
${LORAS_REFRESH_BUTTON}        css=[data-testid="loras-page"] button[aria-label="Refresh"]
${LORAS_BASE_MODEL_FILTER_TRIGGER}    css=[data-testid="loras-page"] [role="button"][aria-label="Base models"]
${LORAS_BASE_MODEL_FILTER_LISTBOX}    [role="listbox"][aria-label="Base models"]
${LORA_ATTACH_ACTION}          css=[data-testid="attach"]
${LORA_ATTACH_MODAL}           css=[role="dialog"]:has-text("Attach to deployment")
${LORA_ATTACH_EMPTY_STATE}     css=[data-testid="attach-lora-empty-state"]
${LORA_ATTACH_SELECT}          ${LORA_ATTACH_MODAL} [data-slot="select-trigger"]
${LORA_ATTACH_LISTBOX}         css=[role="listbox"]
${LORA_ATTACH_SUBMIT}          ${LORA_ATTACH_MODAL} button:has-text("Attach")
${LORA_DETAILS_ACTION}         css=[data-testid="details"]
${LORA_EXPORT_ACTION}          css=[data-testid="export"]
${LORA_DELETE_ACTION}          css=[data-testid="delete"]
${LORA_DELETE_MODAL}           css=[data-testid="confirmation-modal"]
${LORA_DELETE_CONFIRM}         css=[data-testid="confirm-button"]
${LORA_DETAILS_MODAL}          css=[data-testid="lora-details-modal"]
${LORA_DELETE_SUCCESS}         text="LoRA adapter successfully deleted."
${LORA_CANCEL_SUCCESS}         text="Fine-tuning job canceled successfully."
# The attach success toast also names the adapter and deployment, so it is matched by its
# stable "Attaching" prefix rather than full text.
${LORA_ATTACH_SUCCESS}         css=[data-slot="toast"]:has-text("Attaching")

# Onboard LoRA modal elements
${LORAS_ONBOARD_BUTTON}        css=[data-testid="loras-onboard"]
${ONBOARD_LORA_MODAL}          css=[role="dialog"]:has-text("Onboard a LoRA adapter")
${ONBOARD_LORA_FOLDER_INPUT}   css=[data-testid="onboard-lora-folder-input"]
${ONBOARD_LORA_ISSUES}         css=[data-testid="onboard-lora-issues"]
${ONBOARD_LORA_PREVIEW}    css=[data-testid="onboard-lora-preview"]
${ONBOARD_LORA_PEFT_FIELDS}    css=[data-testid="onboard-lora-peft-fields"]
${ONBOARD_LORA_ADAPTER_ID_INPUT}    ${ONBOARD_LORA_PEFT_FIELDS} >> css=input[name="modelId"]
${ONBOARD_LORA_DISPLAY_NAME_INPUT}    ${ONBOARD_LORA_PEFT_FIELDS} >> css=input[name="displayName"]
${ONBOARD_LORA_SUBMIT_BUTTON}    ${ONBOARD_LORA_MODAL} >> css=button:has-text("Onboard")

# Upload status and cancel elements
${LORA_CANCEL_UPLOAD_ACTION}        css=[data-testid="cancel"]
${LORA_CANCEL_UPLOAD_MODAL}         css=[data-testid="confirmation-modal"]:has-text("Cancel upload?")
${LORA_CANCEL_UPLOAD_CONFIRM}       ${LORA_CANCEL_UPLOAD_MODAL} >> css=[data-testid="confirm-button"]
${LORA_CANCEL_UPLOAD_DISMISS}       ${LORA_CANCEL_UPLOAD_MODAL} >> css=button[aria-label="Close"]
${LORA_UPLOAD_TRIGGER}              css=[data-testid="lora-upload-trigger"]
${LORA_UPLOAD_INDICATOR}            css=[data-testid="lora-upload-indicator"]
${LORA_UPLOAD_READY_TOAST}          css=[data-slot="toast"]:has-text("is ready")
# A refused export shows the API's own message, which names the adapter, so the toast is matched
# by that name. The "Export started" toast does not carry it.
${LORA_EXPORT_REFUSED_TOAST}        css=[data-slot="toast"]

*** Keywords ***
Navigate to LoRAs page
    [Documentation]    Opens the project LoRAs destination through the sidebar.
    [Arguments]    ${project}

    Wait Until Keyword Succeeds    30s    2s    Navigate to LoRAs via sidebar    ${project}

Navigate to LoRAs via sidebar
    [Documentation]    Clicks the sidebar LoRAs link and verifies the table loaded.
    [Arguments]    ${project}

    Expand menu group    Fine-tuning
    VAR    ${sidebar_link}    css=#sidebar-nav-panel a[href="/${project}${LORAS_PATH}"]
    Wait For Elements State    ${sidebar_link}    visible    timeout=5s
    Click    ${sidebar_link}
    Wait For Elements State    ${LORAS_PAGE}    visible    timeout=15s

Narrow LoRAs list to
    [Documentation]    Searches the list for the named adapter so its row is on the page shown. The
    ...    list is paged and sorted by name, and a shared project holds adapters left by earlier
    ...    scenarios, so without the search the row can sit on a later page. The search box is
    ...    shown whether or not the list has adapters, so a missing box fails the lookup rather
    ...    than letting it read page one and report a later-page adapter as absent.
    [Arguments]    ${adapter_name}

    Wait For Elements State    ${LORAS_SEARCH_INPUT}    visible    timeout=15s
    Search LoRAs    ${adapter_name}

LoRA row in current view
    [Documentation]    Returns the locator of the named adapter's row among the rows the list
    ...    shows now. Checks of what a search or filter left visible read rows through this
    ...    without narrowing first, since narrowing would perform the search they verify.
    [Arguments]    ${adapter_name}

    RETURN    ${LORAS_ROWS}:has-text("${adapter_name}")

Get LoRA row text in current view
    [Documentation]    Returns the text of the named adapter's row as the list shows it now.
    [Arguments]    ${adapter_name}

    ${row}=    LoRA row in current view    ${adapter_name}
    Wait For Elements State    ${row}    visible    timeout=15s
    ${text}=    Get Text    ${row}
    RETURN    ${text}

Get LoRA row text
    [Documentation]    Returns the text of the row containing the named adapter.
    [Arguments]    ${adapter_name}

    Narrow LoRAs list to    ${adapter_name}
    ${text}=    Get LoRA row text in current view    ${adapter_name}
    RETURN    ${text}

Get LoRA status text
    [Documentation]    Returns the status cell of the row containing the named adapter.
    [Arguments]    ${adapter_name}

    Narrow LoRAs list to    ${adapter_name}
    ${row}=    LoRA row in current view    ${adapter_name}
    Wait For Elements State    ${row}    visible    timeout=15s
    VAR    ${cell}    ${row} >> css=${LORAS_STATUS_CELL_SELECTOR}
    Wait For Elements State    ${cell}    visible    timeout=15s
    ${text}=    Get Text    ${cell}
    RETURN    ${text}

Get LoRA deployment count text
    [Documentation]    Returns the deployment count shown for the named adapter.
    [Arguments]    ${adapter_name}

    Narrow LoRAs list to    ${adapter_name}
    ${row}=    LoRA row in current view    ${adapter_name}
    Wait For Elements State    ${row}    visible    timeout=15s
    VAR    ${cell}    ${row} >> css=${LORAS_DEPLOYMENT_COUNT_CELL_SELECTOR}
    Wait For Elements State    ${cell}    visible    timeout=15s
    ${text}=    Get Text    ${cell}
    RETURN    ${text}

Get LoRAs table text
    [Documentation]    Returns all visible text in the LoRAs table.

    ${text}=    Get Text    ${LORAS_TABLE}
    RETURN    ${text}

Wait for LoRAs table to load
    [Documentation]    Waits until the LoRAs table's asynchronous data loading is complete.

    Wait For Elements State    ${LORAS_ACTIONS_BUTTON}    enabled    timeout=30s

Get LoRA table row count
    [Documentation]    Returns the number of visible adapter rows.

    ${count}=    Get Element Count    ${LORAS_ROWS}
    RETURN    ${count}

Get first LoRA row text
    [Documentation]    Returns the first visible adapter row text.

    Wait For Elements State    ${LORAS_FIRST_ROW}    visible    timeout=15s
    ${text}=    Get Text    ${LORAS_FIRST_ROW}
    RETURN    ${text}

Search LoRAs
    [Documentation]    Enters a search term in the LoRAs list.
    [Arguments]    ${search_term}

    Fill Text    ${LORAS_SEARCH_INPUT}    ${search_term}

Open fine-tuning wizard from LoRAs
    [Documentation]    Opens the fine-tuning wizard from the LoRAs toolbar.

    Wait For Elements State    ${LORAS_ACTIONS_BUTTON}    visible    timeout=15s
    Click    ${LORAS_ACTIONS_BUTTON}
    Wait For Elements State    ${LORAS_FINETUNE_BUTTON}    visible    timeout=5s
    Click    ${LORAS_FINETUNE_BUTTON}

Open onboard LoRA modal
    [Documentation]    Opens the onboard LoRA modal from the LoRAs toolbar actions menu.

    Wait For Elements State    ${LORAS_ACTIONS_BUTTON}    visible    timeout=15s
    Click    ${LORAS_ACTIONS_BUTTON}
    Wait For Elements State    ${LORAS_ONBOARD_BUTTON}    visible    timeout=5s
    Click    ${LORAS_ONBOARD_BUTTON}

Select folder in onboard LoRA modal
    [Documentation]    Hands a local folder to the open onboard modal's folder picker.
    [Arguments]    ${folder}

    Wait For Elements State    ${ONBOARD_LORA_MODAL}    visible    timeout=10s
    selectFolderInInput    ${ONBOARD_LORA_FOLDER_INPUT}    ${folder}

Wait for onboard LoRA preview
    [Documentation]    Waits for the read-only preview of a folder described by a manifest.

    Wait For Elements State    ${ONBOARD_LORA_PREVIEW}    visible    timeout=15s

Wait for onboard LoRA PEFT fields
    [Documentation]    Waits for the identity fields offered when a folder has no manifest, which
    ...    only appear once the folder's PEFT configuration has been read.

    Wait For Elements State    ${ONBOARD_LORA_PEFT_FIELDS}    visible    timeout=15s

Get onboard LoRA PEFT fields text
    [Documentation]    Returns the text of the identity and training fields shown for a folder
    ...    without a manifest.

    ${text}=    Get Text    ${ONBOARD_LORA_PEFT_FIELDS}
    RETURN    ${text}

Get onboard LoRA issues text
    [Documentation]    Returns the problems the open onboard modal reports about the folder.

    Wait For Elements State    ${ONBOARD_LORA_ISSUES}    visible    timeout=10s
    ${text}=    Get Text    ${ONBOARD_LORA_ISSUES}
    RETURN    ${text}

Fill onboard LoRA identity
    [Documentation]    Enters the Adapter ID and display name a folder without a manifest lacks.
    [Arguments]    ${adapter_id}    ${display_name}

    Fill Text    ${ONBOARD_LORA_ADAPTER_ID_INPUT}    ${adapter_id}
    Fill Text    ${ONBOARD_LORA_DISPLAY_NAME_INPUT}    ${display_name}

Submit onboard LoRA modal
    [Documentation]    Submits the open onboard modal and waits for it to close.

    Wait For Elements State    ${ONBOARD_LORA_SUBMIT_BUTTON}    enabled    timeout=10s
    Click    ${ONBOARD_LORA_SUBMIT_BUTTON}
    Wait For Elements State    ${ONBOARD_LORA_MODAL}    hidden    timeout=10s

Onboard LoRA submit is disabled
    [Documentation]    Waits for the modal's submit control to be present but not usable. The
    ...    control is never removed, so absence is not the signal for "cannot proceed".

    Wait For Elements State    ${ONBOARD_LORA_SUBMIT_BUTTON}    disabled    timeout=10s

Open LoRA upload progress
    [Documentation]    Opens the toolbar's upload progress list unless it is already open. The
    ...    trigger only exists while an upload is tracked, and toggles the list.

    Wait For Elements State    ${LORA_UPLOAD_TRIGGER}    visible    timeout=15s
    ${open}=    Get Element Count    ${LORA_UPLOAD_INDICATOR}
    IF    ${open} == 0    Click    ${LORA_UPLOAD_TRIGGER}
    Wait For Elements State    ${LORA_UPLOAD_INDICATOR}    visible    timeout=10s

Get LoRA upload progress text
    [Documentation]    Returns the text of the open upload progress list.

    ${text}=    Get Text    ${LORA_UPLOAD_INDICATOR}
    RETURN    ${text}

Click LoRA cancel upload action
    [Documentation]    Opens the cancel-upload confirmation from the open row action menu.

    Wait For Elements State    ${LORA_CANCEL_UPLOAD_ACTION}    visible    timeout=10s
    Click    ${LORA_CANCEL_UPLOAD_ACTION}
    Wait For Elements State    ${LORA_CANCEL_UPLOAD_MODAL}    visible    timeout=10s

Confirm LoRA upload cancellation
    [Documentation]    Confirms cancellation in the open cancel-upload confirmation.

    Click    ${LORA_CANCEL_UPLOAD_CONFIRM}

Dismiss LoRA upload cancellation
    [Documentation]    Closes the cancel-upload confirmation without cancelling.

    Click    ${LORA_CANCEL_UPLOAD_DISMISS}
    Wait For Elements State    ${LORA_CANCEL_UPLOAD_MODAL}    hidden    timeout=10s

LoRA ready toast should be visible
    [Documentation]    Waits for the toast announcing the named adapter's background upload
    ...    finished. Matches the adapter's name so another adapter's toast cannot satisfy it.
    [Arguments]    ${adapter_name}

    Wait For Elements State
    ...    ${LORA_UPLOAD_READY_TOAST}:has-text("${adapter_name}")    visible    timeout=5 min

LoRAs pagination is visible
    [Documentation]    Returns whether the LoRAs pagination controls are visible.

    ${visible}=    Run Keyword And Return Status
    ...    Wait For Elements State    ${LORAS_PAGINATION}    visible    timeout=15s
    RETURN    ${visible}

Click next LoRAs page
    [Documentation]    Opens the next page of adapters.

    Wait For Elements State    ${LORAS_PAGINATION_NEXT}    visible    timeout=15s
    Click    ${LORAS_PAGINATION_NEXT}

LoRAs empty state is visible
    [Documentation]    Returns whether the registered-adapter empty state is visible.

    ${visible}=    Run Keyword And Return Status
    ...    Wait For Elements State    ${LORAS_EMPTY_STATE}    visible    timeout=15s
    RETURN    ${visible}

Open LoRA row actions
    [Documentation]    Opens the actions menu for the named adapter row.
    [Arguments]    ${adapter_name}

    Narrow LoRAs list to    ${adapter_name}
    ${row}=    LoRA row in current view    ${adapter_name}
    Wait For Elements State    ${row}    visible    timeout=15s
    Click    ${row} >> css=button[aria-label="Actions"]

Click LoRA details action
    [Documentation]    Opens the selected adapter's details modal.

    Wait For Elements State    ${LORA_DETAILS_ACTION}    visible    timeout=10s
    Click    ${LORA_DETAILS_ACTION}
    Wait For Elements State    ${LORA_DETAILS_MODAL}    visible    timeout=15s

Click LoRA job details action
    [Documentation]    Opens the selected fine-tuning job's Details action, which navigates
    ...    to its workload details page rather than opening a modal.

    Wait For Elements State    ${LORA_DETAILS_ACTION}    visible    timeout=10s
    Click    ${LORA_DETAILS_ACTION}

Click LoRA attach action
    [Documentation]    Opens the selected adapter's deployment attachment modal.

    Wait For Elements State    ${LORA_ATTACH_ACTION}    visible    timeout=10s
    Click    ${LORA_ATTACH_ACTION}
    Wait For Elements State    ${LORA_ATTACH_MODAL}    visible    timeout=15s

Download LoRA export from open row actions
    [Documentation]    Chooses Export in the open row action menu and returns the download the
    ...    browser received once it has been saved in full. The archive is streamed while it is
    ...    being built, so the download only counts as arrived when it has finished.

    Wait For Elements State    ${LORA_EXPORT_ACTION}    visible    timeout=10s
    ${promise}=    Promise To Wait For Download    wait_for_finished=${TRUE}    download_timeout=5 min
    Click    ${LORA_EXPORT_ACTION}
    ${download}=    Wait For    ${promise}
    RETURN    ${download}

Click LoRA export action
    [Documentation]    Chooses Export in the open row action menu without waiting for a download.

    Wait For Elements State    ${LORA_EXPORT_ACTION}    visible    timeout=10s
    Click    ${LORA_EXPORT_ACTION}

LoRA export refusal toast should be visible
    [Documentation]    Waits for the toast that names the given adapter, which is how a refused
    ...    export is reported.
    [Arguments]    ${adapter_name}

    VAR    ${toast}    ${LORA_EXPORT_REFUSED_TOAST}:has-text("${adapter_name}")
    Wait For Elements State    ${toast}    visible    timeout=30s

Get LoRA export action disabled state
    [Documentation]    Returns the open row action menu's Export item aria-disabled value.

    Wait For Elements State    ${LORA_EXPORT_ACTION}    visible    timeout=10s
    ${state}=    Get Attribute    ${LORA_EXPORT_ACTION}    aria-disabled
    RETURN    ${state}

Get LoRA attach action disabled state
    [Documentation]    Returns the open row action menu's Attach item aria-disabled value.

    Wait For Elements State    ${LORA_ATTACH_ACTION}    visible    timeout=10s
    ${state}=    Get Attribute    ${LORA_ATTACH_ACTION}    aria-disabled
    RETURN    ${state}

Open LoRA attachment deployment picker
    [Documentation]    Opens the attachment modal's deployment choices.

    Wait For Elements State    ${LORA_ATTACH_SELECT}    visible    timeout=15s
    Wait Until Keyword Succeeds    45s    3s    Click LoRA attachment picker until it opens

Click LoRA attachment picker until it opens
    [Documentation]    Clicks the deployment picker and waits briefly for its listbox. The modal
    ...    re-renders while deployments and profiles load, which can close a picker opened early.

    ${open}=    Get Element Count    ${LORA_ATTACH_LISTBOX}
    IF    ${open} == 0    Click    ${LORA_ATTACH_SELECT}
    Wait For Elements State    ${LORA_ATTACH_LISTBOX}    visible    timeout=5s

Get LoRA attachment deployment picker text
    [Documentation]    Returns all visible attachment deployment choices and section headings.

    ${text}=    Get Text    ${LORA_ATTACH_LISTBOX}
    RETURN    ${text}

Get LoRA attachment deployment disabled state
    [Documentation]    Returns the disabled state of the named attachment deployment.
    [Arguments]    ${deployment_name}

    VAR    ${option}    ${LORA_ATTACH_LISTBOX} [role="option"]:has-text("${deployment_name}")
    ${disabled}=    Get Attribute    ${option}    aria-disabled
    RETURN    ${disabled}

LoRA attachment deployment has attached marker
    [Documentation]    Returns whether the named deployment carries the accessible attached marker.
    [Arguments]    ${deployment_name}

    VAR    ${marker}    ${LORA_ATTACH_LISTBOX} [role="option"]:has-text("${deployment_name}") [role="img"][aria-label="Already attached"]
    ${count}=    Get Element Count    ${marker}
    RETURN    ${{ $count == 1 }}

Get LoRA attachment empty state text
    [Documentation]    Returns the explanation shown when no deployments can accept the adapter.

    Wait For Elements State    ${LORA_ATTACH_EMPTY_STATE}    visible    timeout=15s
    ${text}=    Get Text    ${LORA_ATTACH_EMPTY_STATE}
    RETURN    ${text}

Select LoRA attachment deployment
    [Documentation]    Picks the named deployment in the open attachment picker.
    [Arguments]    ${deployment_name}

    VAR    ${option}    ${LORA_ATTACH_LISTBOX} [role="option"]:has-text("${deployment_name}")
    Wait For Elements State    ${option}    visible    timeout=15s
    Click    ${option}
    Wait For Elements State    ${LORA_ATTACH_LISTBOX}    detached    timeout=10s

Confirm LoRA attachment
    [Documentation]    Submits the open attachment modal with the currently selected deployment.

    Wait For Elements State    ${LORA_ATTACH_SUBMIT}    enabled    timeout=10s
    Click    ${LORA_ATTACH_SUBMIT}

LoRA attachment success toast should be visible
    [Documentation]    Waits for the toast confirming the attachment request was accepted.

    Wait For Elements State    ${LORA_ATTACH_SUCCESS}    visible    timeout=30s

Click LoRA delete action
    [Documentation]    Opens the selected adapter's delete confirmation.

    Wait For Elements State    ${LORA_DELETE_ACTION}    visible    timeout=10s
    Click    ${LORA_DELETE_ACTION}
    Wait For Elements State    ${LORA_DELETE_MODAL}    visible    timeout=10s

Get LoRA delete action disabled state
    [Documentation]    Returns the open row action menu's Delete item aria-disabled value.

    Wait For Elements State    ${LORA_DELETE_ACTION}    visible    timeout=10s
    ${state}=    Get Attribute    ${LORA_DELETE_ACTION}    aria-disabled
    RETURN    ${state}

Confirm LoRA deletion
    [Documentation]    Confirms deletion in the open confirmation modal.

    Click    ${LORA_DELETE_CONFIRM}

Get LoRA details text
    [Documentation]    Returns the visible adapter details.

    ${text}=    Get Text    ${LORA_DETAILS_MODAL}
    RETURN    ${text}
LoRA row is visible
    [Documentation]    Returns whether the named adapter row is visible.
    [Arguments]    ${adapter_name}

    Narrow LoRAs list to    ${adapter_name}
    ${visible}=    LoRA row is visible in current view    ${adapter_name}
    RETURN    ${visible}

LoRA row is visible in current view
    [Documentation]    Returns whether the named adapter's row is among the rows the list shows now.
    [Arguments]    ${adapter_name}

    ${row}=    LoRA row in current view    ${adapter_name}
    ${visible}=    Run Keyword And Return Status
    ...    Wait For Elements State    ${row}    visible    timeout=5s
    RETURN    ${visible}

LoRA delete success is visible
    [Documentation]    Returns whether the deletion success feedback is visible.

    ${visible}=    Run Keyword And Return Status
    ...    Wait For Elements State    ${LORA_DELETE_SUCCESS}    visible    timeout=30s
    RETURN    ${visible}

LoRA cancel success is visible
    [Documentation]    Returns whether the fine-tuning cancellation feedback is visible.

    ${visible}=    Run Keyword And Return Status
    ...    Wait For Elements State    ${LORA_CANCEL_SUCCESS}    visible    timeout=30s
    RETURN    ${visible}
Click LoRAs refresh
    [Documentation]    Clicks the manual refresh control above the LoRAs table.

    Wait For Elements State    ${LORAS_REFRESH_BUTTON}    enabled    timeout=15s
    Click    ${LORAS_REFRESH_BUTTON}

Filter LoRAs by base model
    [Documentation]    Opens the base model filter and selects the option matching the given model.
    [Arguments]    ${base_model}

    Wait For Elements State    ${LORAS_BASE_MODEL_FILTER_TRIGGER}    visible    timeout=15s
    Click    ${LORAS_BASE_MODEL_FILTER_TRIGGER}
    Wait For Elements State    ${LORAS_BASE_MODEL_FILTER_LISTBOX}    visible    timeout=10s
    VAR    ${option}    ${LORAS_BASE_MODEL_FILTER_LISTBOX} >> css=[role="option"]:has-text("${base_model}")
    Wait For Elements State    ${option}    visible    timeout=10s
    Click    ${option}
    Keyboard Key    press    Escape

Get relevant documentation link hrefs
    [Documentation]    Returns the targets of the documentation cards shown on the page.

    Wait For Elements State    ${LORAS_RELEVANT_DOCS_LINKS} >> nth=0    visible    timeout=15s
    ${hrefs}=    Evaluate JavaScript    ${LORAS_RELEVANT_DOCS_LINKS}
    ...    elements => elements.map(element => element.href)
    ...    all_elements=True
    RETURN    ${hrefs}
