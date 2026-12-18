# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       High-level keywords for the custom speech-to-text (STT) onboarding flow:
...                 onboarding a speech-to-text model from a model hub on an audio-capable
...                 runtime, serving it, and checking that it is classified as a transcription
...                 model rather than a chat model.

Resource            aiwb_custom_models.resource
Resource            aiwb_transcription.resource
Resource            aims/api_keys.resource
Resource            api/cluster.resource
Resource            api/custom_models.resource
Library             Collections
Library             SpeechToText


*** Variables ***
# A public Whisper checkpoint that serves on the audio-capable base image.
${CUSTOM_STT_MODEL_REPO}    openai/whisper-large-v3-turbo
# Extra audio-capable base repositories, comma-separated, as the API's
# AIM_AUDIO_CAPABLE_BASE_REPOSITORIES. Empty reads them from the deployed API.
${AUDIO_CAPABLE_BASE_REPOSITORIES}    ${EMPTY}


*** Keywords ***
# Given-step keywords

An audio-capable runtime is available for onboarding
    [Documentation]    Picks the newest image of a registered base image that ships the audio
    ...    runtime a speech-to-text model needs. Skips when the cluster registers none, so a
    ...    cluster without an audio base image reports skipped rather than failing.
    ...    Sets: TEST_AUDIO_RUNTIME_IMAGE, TEST_AUDIO_RUNTIME
    ${response}=    List aim image families    expected_status=200
    ${configured}=    Audio-capable base repositories configured on the API
    ${runtime}=    Audio Capable Base Image    ${response.json()}[data]    ${configured}
    Skip If    $runtime is None
    ...    No audio-capable base image is registered in this cluster — register one to run this test.
    VAR    ${TEST_AUDIO_RUNTIME}    ${runtime}    scope=TEST
    VAR    ${TEST_AUDIO_RUNTIME_IMAGE}    ${runtime}[image]    scope=TEST

Audio-capable base repositories configured on the API
    [Documentation]    The audio-capable repositories the deployed API accepts as exceptions to
    ...    its naming pattern, so the image chosen here is one onboarding accepts on this install.
    ...    Order: ${AUDIO_CAPABLE_BASE_REPOSITORIES} override → AIM_AUDIO_CAPABLE_BASE_REPOSITORIES
    ...    on the aiwb-api deployment (the value the API itself reads) → none.
    IF    "${AUDIO_CAPABLE_BASE_REPOSITORIES}" != ""
        RETURN    ${AUDIO_CAPABLE_BASE_REPOSITORIES}
    END
    ${namespace}=    Get Variable Value    ${AIWB_NAMESPACE}    aiwb
    ${configured}=    Configured Audio Capable Base Repositories    ${namespace}
    RETURN    ${configured}

The audio runtime's accelerator model
    [Documentation]    The cluster GPU model the chosen audio image has profiles for, as the import
    ...    wizard narrows to, so every derived profile can run here. Empty when the image reports
    ...    none yet, which onboards without an accelerator override.
    ...    Requires: TEST_AUDIO_RUNTIME
    ${namespace}=    Get Project Namespace
    ${options}=    Get Runtime Profile Options By Image    ${namespace}
    ...    ${TEST_AUDIO_RUNTIME}[repository]    ${TEST_AUDIO_RUNTIME}[tag]    expected_status=200
    ${accelerators}=    List cluster accelerators    expected_status=200
    ${accelerator}=    Accelerator Model Supported By Base Image
    ...    ${accelerators.json()}[data]    ${options.json()}
    RETURN    ${accelerator}

A speech-to-text model is onboarded and ready
    [Documentation]    Onboards the speech-to-text model and waits until it can be deployed.
    ...    Requires: TEST_AUDIO_RUNTIME, TEST_AUDIO_RUNTIME_IMAGE
    ...    Sets: TEST_CUSTOM_MODEL_NAME
    A speech-to-text model is onboarded from a model hub
    Custom model onboarding status should be "Ready"

The speech-to-text model is running with an API key
    [Documentation]    Deploys the onboarded model, waits for Running, and binds an API key. The
    ...    project's quota is set by the scenario beforehand. An existing deployment of the model
    ...    is reused rather than replaced; only a deployment this run creates is removed at the end.
    ...    Requires: TEST_CUSTOM_MODEL_NAME
    ...    Sets: TEST_AIM_ID, TEST_AIM_EXTERNAL_HOST, TEST_API_KEY_VALUE, TEST_AIM_MODEL_ID
    Custom model is deployed as an AIM service
    Deployed AIM reaches Running state
    The running AIM's external endpoint is recorded
    The running AIM has an API key

# When-step keywords

A speech-to-text model is onboarded from a model hub
    [Documentation]    Onboards the public Whisper checkpoint on the audio-capable runtime, for an
    ...    accelerator that runtime supports, as the import wizard does.
    ...    Requires: TEST_AUDIO_RUNTIME, TEST_AUDIO_RUNTIME_IMAGE
    ...    Sets: TEST_CUSTOM_MODEL_NAME
    ${accelerator}=    The audio runtime's accelerator model
    Onboard custom model "${CUSTOM_STT_MODEL_REPO}" on image "${TEST_AUDIO_RUNTIME_IMAGE}" with accelerator "${accelerator}"

The project's deployments are listed by capability
    [Documentation]    Lists the project's inference deployments filtered to transcription and to
    ...    chat, so both sides of the classification can be checked. Reads every page, so a
    ...    deployment on a later page of a busy shared project cannot pass the "not offered as
    ...    chat" check by accident.
    ...    Sets: TEST_TRANSCRIPTION_DEPLOYMENT_IDS, TEST_CHAT_DEPLOYMENT_IDS
    ${namespace}=    Get Project Namespace
    ${transcription_ids}=    Ids Of Deployments With Capability    ${namespace}    transcription
    ${chat_ids}=    Ids Of Deployments With Capability    ${namespace}    chat
    VAR    ${TEST_TRANSCRIPTION_DEPLOYMENT_IDS}    ${transcription_ids}    scope=TEST
    VAR    ${TEST_CHAT_DEPLOYMENT_IDS}    ${chat_ids}    scope=TEST

The user edits the model's tags so they no longer describe speech-to-text
    [Documentation]    Replaces the model's tags with a text-generation one, as the model's edit
    ...    form does, and confirms the edit took, so a later check cannot pass on unedited tags.
    ...    The model is shared with other scenarios, so its tags are kept for restoring.
    ...    Requires: TEST_CUSTOM_MODEL_NAME
    ...    Sets: TEST_ORIGINAL_MODEL_TAGS
    ${namespace}=    Get Project Namespace
    ${original}=    Custom Model Tags    ${namespace}    ${TEST_CUSTOM_MODEL_NAME}
    VAR    ${TEST_ORIGINAL_MODEL_TAGS}    ${original}    scope=TEST
    Replace Custom Model Tags    ${namespace}    ${TEST_CUSTOM_MODEL_NAME}    text-generation

# Then-step keywords

The onboarded model should be identified as speech-to-text, not chat
    [Documentation]    The model's own metadata, not a default, classifies it as transcription.
    ...    Requires: TEST_CUSTOM_MODEL_NAME
    ${namespace}=    Get Project Namespace
    ${response}=    Get Custom Model    ${namespace}    ${TEST_CUSTOM_MODEL_NAME}    expected_status=200
    ${capability}=    Get From Dictionary    ${response.json()}    capability    default=${None}
    Should Be Equal    ${capability}    transcription
    ...    msg=Onboarded speech-to-text model ${TEST_CUSTOM_MODEL_NAME} should be classified as transcription, got ${capability}

The running deployment should be listed as transcription-capable
    [Documentation]    Requires: TEST_AIM_ID, TEST_TRANSCRIPTION_DEPLOYMENT_IDS
    List Should Contain Value    ${TEST_TRANSCRIPTION_DEPLOYMENT_IDS}    ${TEST_AIM_ID}
    ...    msg=Custom speech-to-text deployment ${TEST_AIM_ID} should be listed as transcription-capable

The running deployment should not be offered as a chat model
    [Documentation]    Requires: TEST_AIM_ID, TEST_CHAT_DEPLOYMENT_IDS
    List Should Not Contain Value    ${TEST_CHAT_DEPLOYMENT_IDS}    ${TEST_AIM_ID}
    ...    msg=Custom speech-to-text deployment ${TEST_AIM_ID} should not be offered as a chat model

# Teardown keywords

The model's original tags are restored
    [Documentation]    Puts back the tags an edit replaced, so later scenarios sharing the model
    ...    see it as onboarded. Does nothing when no edit was made.
    ${model}=    Get Variable Value    ${TEST_CUSTOM_MODEL_NAME}
    ${original}=    Get Variable Value    ${TEST_ORIGINAL_MODEL_TAGS}
    Restore Custom Model Tags    ${model}    ${original}
