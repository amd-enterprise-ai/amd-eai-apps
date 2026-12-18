# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       End-to-end coverage for onboarding a custom speech-to-text (STT) model (Stream B):
...                 a Whisper model brought from a model hub is onboarded on an audio-capable
...                 runtime, classified as a transcription model rather than a chat model, served,
...                 and turns audio into text through the shared AI gateway.
...
...                 Requires an audio-capable base image registered in the cluster. Where none is
...                 registered the scenarios skip, so a cluster without one reports skipped rather
...                 than failing.
Resource            resources/aiwb_custom_model_transcription.resource
Resource            resources/aiwb_ai_gateway.resource
Resource            resources/airm_projects.resource
# Stamps the models this run creates and sweeps those a finished run left behind, so a run
# killed before its teardown cannot leave a deployment pinned in the shared project.
Suite Setup         Leftover custom models in the shared test project are swept or reported
Suite Teardown      Run Keywords    AIM deployments created by this suite are removed
...                 AND    Clean Up All Created Custom Models
...                 AND    Clean Up All Tracked Resources
...                 AND    Release quota held by shared projects
Test Tags           custom-models    transcription    needs-aim-images    audio-image


*** Test Cases ***
Onboarded speech-to-text model is identified as speech-to-text from its own metadata
    [Documentation]    A speech-to-text model onboarded from a model hub is classified as a
    ...    transcription model from its own metadata, not defaulted to a chat model.
    [Tags]    onboard
    Given a ready project with user access exists
    And an audio-capable runtime is available for onboarding
    When a speech-to-text model is onboarded from a model hub
    Then the onboarded model should be identified as speech-to-text, not chat

Onboarded speech-to-text model turns audio into text through the AI gateway
    [Documentation]    An onboarded speech-to-text model runs as a transcription service, and a
    ...    stock OpenAI client sending audio to the shared AI gateway gets the text back.
    [Tags]    deploy    requires-gpu    ai-gateway    multipart    requires-gpu-unallocated:1
    Given a ready project with user access exists
    And an audio-capable runtime is available for onboarding
    And a speech-to-text model is onboarded and ready
    And the project has quota for the custom model's Default profile
    And the speech-to-text model is running with an API key
    And the AI Gateway endpoint is available
    When a transcription request is sent to the AI Gateway without routing headers
    Then the transcription response should return text

Onboarded speech-to-text deployment is a transcription capability, not a chat model
    [Documentation]    A running deployment of an onboarded speech-to-text model is discoverable
    ...    as a transcription capability and is not offered as a chat model.
    [Tags]    deploy    requires-gpu    requires-gpu-unallocated:1
    Given a ready project with user access exists
    And an audio-capable runtime is available for onboarding
    And a speech-to-text model is onboarded and ready
    And the project has quota for the custom model's Default profile
    And the speech-to-text model is running with an API key
    When the project's deployments are listed by capability
    Then the running deployment should be listed as transcription-capable
    And the running deployment should not be offered as a chat model

Onboarded speech-to-text deployment stays a transcription capability after its tags are edited
    [Documentation]    A model keeps the capability it was onboarded with. Editing its tags so they
    ...    no longer describe speech-to-text does not turn its running deployment into a chat model.
    [Tags]    deploy    requires-gpu    update
    Given a ready project with user access exists
    And an audio-capable runtime is available for onboarding
    And a speech-to-text model is onboarded and ready
    And the project has quota for the custom model's Default profile
    And the speech-to-text model is running with an API key
    When the user edits the model's tags so they no longer describe speech-to-text
    And the project's deployments are listed by capability
    Then the running deployment should be listed as transcription-capable
    And the running deployment should not be offered as a chat model
    [Teardown]    The model's original tags are restored
