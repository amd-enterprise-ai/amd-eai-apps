# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       End-to-end coverage for the catalog speech-to-text (STT) flow: deploy a
...                 published Whisper-style AIM from the catalog, confirm it is discoverable as
...                 a transcription capability, and exercise the audio transcription and
...                 translation endpoints on the deployment's own external endpoint, plus a
...                 transcription through the shared AI gateway with no routing headers (the path a
...                 stock OpenAI client takes), and the API-key usage metering of transcriptions
...                 routed through the gateway. Verifies Stream A end-to-end.
...
...                 Requires a transcription-tagged AIM image in the cluster catalog. Where none
...                 is published the scenarios skip (the model selector skips, and the whole suite
...                 is gated by needs-aim-images), so a cluster without a Whisper AIM reports
...                 skipped rather than failing.
Resource            resources/aiwb_transcription.resource
Resource            resources/aiwb_ai_gateway.resource
Resource            resources/aiwb_aims.resource
Resource            resources/airm_keywords.resource
Resource            resources/airm_projects.resource
Suite Teardown      Run Keywords    AIM deployments created by this suite are removed
...                 AND    Clean Up All Tracked Resources
...                 AND    Release quota held by shared projects
Test Tags           aims    transcription    requires-gpu    needs-aim-images    requires-gpu-unallocated:1


*** Test Cases ***
Catalog speech-to-text deployment is discoverable as a transcription capability
    [Documentation]    A deployed catalog Whisper AIM is surfaced by the inference list filtered
    ...    to capability=transcription.
    Given a ready project with user access exists
    And a transcription-capable AIM exists in the catalog
    And the project has GPU quota available
    And the transcription AIM is deployed and running with an API key
    When transcription-capable AIM services are listed
    Then response status should be 200
    And the running AIM should appear in the transcription list

Catalog speech-to-text deployment transcribes audio to text
    [Documentation]    Uploading audio to /v1/audio/transcriptions on the deployment returns text.
    Given a ready project with user access exists
    And a transcription-capable AIM exists in the catalog
    And the project has GPU quota available
    And the transcription AIM is deployed and running with an API key
    When audio is transcribed via the external endpoint
    Then the transcription response should return text

Catalog speech-to-text deployment translates audio to English
    [Documentation]    Uploading audio to /v1/audio/translations on the deployment returns text.
    Given a ready project with user access exists
    And a transcription-capable AIM exists in the catalog
    And the project has GPU quota available
    And the transcription AIM is deployed and running with an API key
    When audio is translated to English via the external endpoint
    Then the translation response should return text

Catalog speech-to-text deployment transcribes audio through the shared AI gateway
    [Documentation]    A stock OpenAI client sends audio to the shared AI gateway with no routing
    ...    headers, naming the model only in the form body. The gateway must authorize that body
    ...    and route it to the transcription model, which returns text.
    [Tags]    ai-gateway    multipart    needs-aim-images
    Given a ready project with user access exists
    And a transcription-capable AIM exists in the catalog
    And the project has GPU quota available
    And the transcription AIM is deployed and running with an API key
    And the AI Gateway endpoint is available
    When a transcription request is sent to the AI Gateway without routing headers
    Then the transcription response should return text

Catalog speech-to-text deployment transcribes a long recording through the shared AI gateway
    [Documentation]    A recording of several megabytes sent through the shared AI gateway the way
    ...    the UI's connection snippets send it reaches the model and returns text.
    [Tags]    ai-gateway    multipart    needs-aim-images
    Given a ready project with user access exists
    And a transcription-capable AIM exists in the catalog
    And the project has GPU quota available
    And the transcription AIM is deployed and running with an API key
    And the AI Gateway endpoint is available
    When a long recording is transcribed through the AI Gateway
    Then the transcription response should return text

Speech-to-text gateway traffic is counted in the api key usage metrics
    [Documentation]    Audio sent through the shared AI gateway the way the UI's connection
    ...    snippets send it is attributed to the caller's API key, so the key's usage page shows
    ...    the requests. Audio transcription carries no token usage, so only requests are counted.
    [Tags]    ai-gateway    api-keys    metrics    needs-aim-images
    Given a ready project with user access exists
    And a transcription-capable AIM exists in the catalog
    And the project has GPU quota available
    And the transcription AIM is deployed and running with an API key
    And the AI Gateway endpoint is available
    When 3 transcription requests are made through the AI Gateway with the api key
    Then the api key usage metrics should count the requests
