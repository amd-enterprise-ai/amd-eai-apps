# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Low-level keywords for the unified Envoy AI Gateway endpoint.
...                 Stateless HTTP wrappers for OpenAI-compatible /v1/models and
...                 /v1/chat/completions routes published by ai-gateway-discovery.
...                 All inputs are explicit arguments —
...                 callers in the business-logic layer own TEST_* state and
...                 resolve the gateway URL.
...
...                 SSL verification follows the suite-wide ${VERIFY_SSL} convention.
...                 Sessions are created via Create AI Gateway
...                 session so verify= is honored on every request.
Resource            resources/api/external_aim.resource
Library             RequestsLibrary
Library             Collections
Library             GatewayAddress
Library             SpeechToText


*** Variables ***
# A reasoning model (gpt-oss) spends output tokens thinking before it emits content, so the
# 10-token budget the chat probe uses ends the Anthropic reply as stop_reason max_tokens with
# null content. This request asserts a content-bearing message, so it needs room to answer.
${ANTHROPIC_MESSAGE_MAX_TOKENS}    ${512}


*** Keywords ***
Create AI Gateway session
    [Documentation]    Creates a RequestsLibrary session for the AI Gateway base URL
    ...    with ${VERIFY_SSL} honored. Reuses the AIM external session helper since
    ...    the gateway is the same kind of cluster-external HTTPS endpoint.
    [Arguments]    ${gateway_url}    ${session_name}=ai_gateway
    ${name}=    Create AIM external session    ${gateway_url}    session_name=${session_name}
    RETURN    ${name}

Get Models From AI Gateway
    [Documentation]    GET /v1/models on the unified AI Gateway endpoint.
    ...    By default the endpoint follows the OpenAI listing contract: {"data": [{"id": ...}, ...]}.
    ...    Set ${anthropic_version} to list models as an Anthropic client does; the gateway then
    ...    answers in the Anthropic listing shape. ${path} is where that client's base URL puts it.
    ...    Returns the raw RequestsLibrary response so callers can inspect status and body.
    [Arguments]    ${gateway_url}    ${api_key}=${None}    ${path}=/v1/models
    ...    ${anthropic_version}=${None}    ${expected_status}=any    ${timeout}=60

    ${session}=    Create AI Gateway session    ${gateway_url}
    ${headers}=    Create Dictionary
    IF    "${api_key}" != "${None}"
        Set To Dictionary    ${headers}    Authorization=Bearer ${api_key}
    END
    IF    "${anthropic_version}" != "${None}"
        Set To Dictionary    ${headers}    anthropic-version=${anthropic_version}
    END

    ${response}=    Get From AIM External Endpoint    ${session}    ${path}
    ...    headers=${headers}    expected_status=${expected_status}    timeout=${timeout}
    RETURN    ${response}

Send Transcription To AI Gateway
    [Documentation]    POST /v1/audio/transcriptions on the unified AI Gateway endpoint as
    ...    multipart/form-data — the shape the OpenAI SDK uses for audio, where the model is a
    ...    form field rather than a JSON key.
    ...
    ...    Content-Type is deliberately NOT set here. RequestsLibrary sets it, with the
    ...    generated boundary, when files= is passed. That matters: the gateway's body-aware
    ...    authorizer takes the multipart boundary from Content-Type and refuses to infer one
    ...    from the body, so a hand-set header without a matching boundary would not exercise
    ...    the real path.
    ...
    ...    Set ${backend} to the AIM's UUID to send x-ai-eg-backend alongside x-ai-eg-model, which
    ...    is what the UI's connection snippets send. That request matches the AIM's own route and
    ...    is authorized by its per-model API-key policy without the body being read.
    ...
    ...    Set ${set_model_header}=${False} to omit x-ai-eg-model entirely, which is what a
    ...    stock OpenAI client sends. That request carries no routing header at all, so it
    ...    falls to the gateway's catch-all rule and is authorized on the body.
    ...
    ...    Set ${repeat_model}=${True} to send the model form field twice (same value both times).
    ...
    ...    Set ${audio_bytes} to size the audio sample data, for uploads that must cross a body limit.
    [Arguments]    ${gateway_url}    ${model_name}    ${api_key}=${None}
    ...    ${set_model_header}=${True}    ${expected_status}=any    ${timeout}=120
    ...    ${repeat_model}=${False}    ${backend}=${None}    ${audio_bytes}=1600

    ${session}=    Create AI Gateway session    ${gateway_url}
    ${headers}=    Create Dictionary
    IF    "${api_key}" != "${None}"
        Set To Dictionary    ${headers}    Authorization=Bearer ${api_key}
    END
    IF    "${backend}" != "${None}"
        Set To Dictionary    ${headers}    x-ai-eg-backend=${backend}
    END
    IF    ${set_model_header}
        Set To Dictionary    ${headers}    x-ai-eg-model=${model_name}
    END

    ${audio}=    Silent WAV bytes    ${audio_bytes}
    ${files}=    Evaluate    {"file": ("sample.wav", $audio, "audio/wav")}
    # A list of pairs rather than a dict, so the model field can appear twice.
    VAR    @{form}    ${{("model", $model_name)}}
    IF    ${repeat_model}
        VAR    @{form}    @{form}    ${{("model", $model_name)}}
    END
    VAR    @{form}    @{form}    ${{("response_format", "json")}}

    ${response}=    POST On Session    ${session}    /v1/audio/transcriptions
    ...    data=${form}    files=${files}    headers=${headers}
    ...    expected_status=${expected_status}    timeout=${timeout}    verify=${VERIFY_SSL}
    RETURN    ${response}

Send Chat Completion To AI Gateway
    [Documentation]    POST /v1/chat/completions on the unified AI Gateway endpoint.
    ...    Sends a minimal OpenAI-compatible chat completion request and returns
    ...    the raw response. Callers handle status assertions and body parsing.
    ...    When ${backend} is set, the AIM is selected by its UUID so routing is
    ...    unambiguous even when the same model name is deployed in another project.
    ...    Without it, the gateway routes by model name.
    ...
    ...    Backend-targeted routing requires the client to set BOTH routing headers
    ...    explicitly — x-ai-eg-backend AND x-ai-eg-model — so the AIM's two-header
    ...    route (x-ai-eg-backend + x-ai-eg-model) is matched at routing time and wins
    ...    by specificity over any model-name fallback. The model must also stay in the
    ...    body for the backend. Relying on the gateway's Lua to derive x-ai-eg-model
    ...    from the body is NOT enough for UUID routing: the Lua-set header is not
    ...    present when the two-header rule is evaluated, so only the one-header
    ...    model-name rule matches and the request can be mis-routed to an older
    ...    co-hosted backend of the same model.
    ...
    ...    Set ${set_model_header}=${False} to send x-ai-eg-backend WITHOUT x-ai-eg-model
    ...    (the model still travels in the body). This exercises the backend-only route
    ...    rule (x-ai-eg-backend): a backend-targeted request that omits the optional
    ...    model header must still bind to that backend's apiKeyAuth.
    ...
    ...    Set ${model_header} to send a specific x-ai-eg-model value that differs from the body
    ...    model — used to prove x-ai-eg-backend is authoritative when the model header names a
    ...    DIFFERENT model (the cross-model bypass check). Overrides ${set_model_header}.
    ...
    ...    Set ${host_header} to send that Host header instead of the one the HTTP library
    ...    derives from ${gateway_url}. The library drops a default port from the header, so
    ...    this is the only way to send the "host:443" form a client with the port in its
    ...    base URL may send. The connection still goes to ${gateway_url}.
    [Arguments]    ${gateway_url}    ${model_name}    ${api_key}=${None}
    ...    ${backend}=${None}    ${set_model_header}=${True}    ${model_header}=${None}
    ...    ${host_header}=${None}    ${expected_status}=any    ${timeout}=120

    ${session}=    Create AI Gateway session    ${gateway_url}
    ${headers}=    Create Dictionary    Content-Type=application/json
    IF    "${api_key}" != "${None}"
        Set To Dictionary    ${headers}    Authorization=Bearer ${api_key}
    END
    IF    "${backend}" != "${None}"
        Set To Dictionary    ${headers}    x-ai-eg-backend=${backend}
        IF    "${model_header}" != "${None}"
            Set To Dictionary    ${headers}    x-ai-eg-model=${model_header}
        ELSE IF    ${set_model_header}
            Set To Dictionary    ${headers}    x-ai-eg-model=${model_name}
        END
    END
    ${headers}=    Headers Addressed To    ${headers}    ${host_header}

    ${messages}=    Evaluate    [{"role": "user", "content": "Hello"}]
    # max_tokens MUST be an integer. Create Dictionary stringifies "10", and the
    # AI Gateway ext-proc rejects a quoted number as malformed JSON (BadRequest),
    # unlike vLLM directly which coerces it.
    ${body}=    Create Dictionary
    ...    model=${model_name}
    ...    messages=${messages}
    ...    max_tokens=${10}

    ${response}=    Post To AIM External Endpoint    ${session}    /v1/chat/completions
    ...    json=${body}    headers=${headers}    expected_status=${expected_status}    timeout=${timeout}
    RETURN    ${response}

Send Anthropic Message To AI Gateway
    [Documentation]    POST an Anthropic Messages request on the unified AI Gateway endpoint — the
    ...    shape Claude Code and the Anthropic SDKs send. The gateway translates it to a chat
    ...    completion for the OpenAI-compatible backend and the reply back to an Anthropic message.
    ...
    ...    ${path} defaults to /anthropic/v1/messages, where Envoy AI Gateway serves the Anthropic
    ...    schema unless its endpointConfig.anthropic prefix is overridden.
    ...
    ...    The key goes in Authorization: Bearer, not the x-api-key header Anthropic SDKs use by
    ...    default, because the gateway authorizes only bearer tokens. Both routing headers are set
    ...    for the same reason as in Send Chat Completion To AI Gateway.
    [Arguments]    ${gateway_url}    ${model_name}    ${api_key}    ${backend}
    ...    ${path}=/anthropic/v1/messages    ${expected_status}=any    ${timeout}=120

    ${session}=    Create AI Gateway session    ${gateway_url}
    ${headers}=    Create Dictionary    Content-Type=application/json
    ...    Authorization=Bearer ${api_key}    anthropic-version=2023-06-01
    ...    x-ai-eg-backend=${backend}    x-ai-eg-model=${model_name}

    ${messages}=    Evaluate    [{"role": "user", "content": "Hello"}]
    ${body}=    Create Dictionary
    ...    model=${model_name}
    ...    messages=${messages}
    ...    max_tokens=${ANTHROPIC_MESSAGE_MAX_TOKENS}

    ${response}=    Post To AIM External Endpoint    ${session}    ${path}
    ...    json=${body}    headers=${headers}    expected_status=${expected_status}    timeout=${timeout}
    RETURN    ${response}
