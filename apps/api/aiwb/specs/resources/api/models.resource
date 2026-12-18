# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Low-level keywords for Catalog API models endpoints.
...                 Provides direct API operation wrappers for the /models endpoints.
...                 This is part of the API layer that handles raw HTTP requests/responses.
...                 Higher-level test logic should use aiwb_models.resource instead.
Library             RequestsLibrary
Library             Collections
Library             OperatingSystem
Library             ChatAssertions
Resource            resources/api/common.resource
Resource            resources/api/aims.resource
Resource            resources/api/external_aim.resource


*** Variables ***
${HEADERS}      Content-Type=application/json
# Output budget for the probe that asserts a final answer. Larger than the reachability
# probe's 64: a family that cannot suppress its reasoning pass spends part of this budget
# before answering, and this probe treats an empty answer as a failure.
${CHAT_PROBE_MAX_TOKENS}    ${128}


*** Keywords ***
Models endpoint
    [Documentation]    Return the full models endpoint url
    ${endpoint}=            Service API Endpoint    aiwb    endpoint=models
    RETURN                  ${endpoint}

Create model
    [Documentation]    Create a new model using the provided data
    ...
    ...    Args:
    ...    model_data (dict): Model creation parameters including:
    ...    - name: Model name
    ...    - type: Model type (BaseModel or MergedModel)
    ...    - modelWeightsPath: Optional path to weights
    ...    - base_model_id: Required for MergedModel type
    ...
    ...    Return:
    ...    response: API response containing the created model
    ...
    ...    Raise:
    ...    HTTPError: If the API request fails
    [Arguments]             ${model_data}           ${expected_status}=any                          ${params}=${None}
    Create api session    aiwb
    TRY
        ${endpoint}=            Models endpoint
        ${headers}=             Create Dictionary       Content-Type=application/json
        Log                     POST ${endpoint} with data: ${model_data}       DEBUG
        ${response}=            Safe Post Request        ${endpoint}             json=${model_data}      headers=${headers}      expected_status=${expected_status}              params=${params}
        Log                     Model creation response: status=${response.status_code}                 DEBUG
        IF    ${response.status_code} in [200, 201]
            ${response_json}=       Set Variable            ${response.json()}
            ${model_id}=        Get From Dictionary     ${response_json}        id
            ${model_name}=      Get From Dictionary     ${response_json}        name
            Log                     Created model ${model_id} (${model_name})     INFO
        END
        RETURN                  ${response}
    EXCEPT    HTTPError    AS    ${error}
        Log                     Failed to create model: ${error}                ERROR                   console=yes
        FAIL                    Model creation failed: ${error}
    END

Get model
    [Documentation]    Retrieve a specific fine-tuned model by name using the
    ...                project-scoped fine-tuning capability endpoint:
    ...                GET /projects/{project}/fine-tuning/models/{model_id}
    ...
    ...                Args:
    ...                model_id (str): AIMModel CR name or workload UUID
    ...                expected_status (str): Expected HTTP status code (default: any)
    ...                namespace (str): Project namespace for the request (required)
    ...                project_id: DEPRECATED - kept for backward compatibility but ignored
    ...
    ...                Return:
    ...                response: API response containing the model details
    ...
    ...                Raise:
    ...                HTTPError: If the model is not found or request fails
    [Arguments]             ${model_id}             ${namespace}            ${expected_status}=any
    ...                     ${project_id}=${None}
    Create api session    aiwb

    # Verify that namespace is not None
    IF    $namespace == $None
        FAIL                    namespace cannot be None when calling Get model
    END

    ${endpoint}=            Service API Endpoint    aiwb    endpoint=projects/${namespace}/fine-tuning/models/${model_id}

    Log                     GET ${endpoint}         DEBUG
    ${response}=            Safe Get Request        ${endpoint}             expected_status=${expected_status}
    Log                     Get model response: status=${response.status_code}                      DEBUG
    RETURN                  ${response}

Get models
    [Documentation]    List fine-tuned models in a project via the fine-tuning
    ...                capability endpoint:
    ...                GET /projects/{project}/fine-tuning/models
    ...
    ...                Returns AIMModel CRs in the namespace.
    ...
    ...                Response shape per model follows the AIMModel CRD: metadata (name,
    ...                labels, annotations, creationTimestamp), spec (aimId, image,
    ...                modelSources, custom, env), and status (status, conditions,
    ...                imageMetadata, sourceType).
    ...
    ...                Args:
    ...                namespace (str): Project namespace for the request (required)
    ...                expected_status (str): Expected HTTP status code (default: any)
    ...                project_id: DEPRECATED - ignored
    ...                page (int, optional): Page number (default 1)
    ...                page_size (int, optional): Page size (default 10, max 100)
    ...
    ...                Returns:
    ...                response: API response containing list of AIMModelResource objects (in 'data' array)
    ...
    ...                Raises:
    ...                HTTPError: If the API request fails
    [Arguments]             ${namespace}            ${expected_status}=any    ${project_id}=${None}
    ...                     ${page}=${None}         ${page_size}=${None}
    Create api session    aiwb

    # Verify that namespace is not None
    IF    $namespace == $None
        FAIL                    namespace cannot be None when calling Get models
    END

    ${endpoint}=            Service API Endpoint    aiwb    endpoint=projects/${namespace}/fine-tuning/models
    ${params}=              Create Dictionary
    IF    $page is not None
        Set To Dictionary       ${params}    page=${page}
    END
    IF    $page_size is not None
        Set To Dictionary       ${params}    pageSize=${page_size}
    END

    Log                     GET ${endpoint} with params: ${params}         DEBUG
    ${response}=            Safe Get Request        ${endpoint}             params=${params}    expected_status=${expected_status}
    Log                     List models response: status=${response.status_code}                    DEBUG
    RETURN                  ${response}

Modify model
    [Documentation]    Update an existing model.
    ...
    ...    Args:
    ...    model_id (str): UUID of the model to modify
    ...    model_data (dict): Updated model parameters
    ...
    ...    Returns:
    ...    response: API response containing the updated model
    ...
    ...    Raises:
    ...    HTTPError: If the model is not found or update fails
    [Arguments]             ${model_id}             ${model_data}           ${namespace}            ${expected_status}=any
    Create api session    aiwb

    IF    $namespace == $None
        FAIL                    namespace cannot be None when calling Modify model
    END

    ${endpoint}=            Service API Endpoint    aiwb    endpoint=namespaces/${namespace}/aims/models/${model_id}
    TRY
        Log                     PUT ${endpoint} with data: ${model_data}                               DEBUG
        ${response}=            Safe Put Request        ${endpoint}             json=${model_data}      expected_status=${expected_status}
        Log                     Modify model response: status=${response.status_code}                   DEBUG
        IF    ${response.status_code} == 200
            Log                     Modified model ${model_id}      INFO
        END
        RETURN                  ${response}
    EXCEPT    HTTPError    AS    ${error}
        Log                     Failed to modify model ${model_id}: ${error}    ERROR
        FAIL                    Model modification failed: ${error}
    END

Delete model
    [Documentation]    Delete a specific model using namespace-based routing.
    ...                Pattern: /namespaces/{namespace}/aims/models/{model_id}
    ...
    ...    Args:
    ...    model_id (str): AIMModel CR name (not a DB UUID)
    ...    expected_status (str): Expected HTTP status code (default: any)
    ...    namespace (str): Namespace for the request (required)
    ...    force (bool): When True, cascade-deletes active AIMServices (default: False)
    ...    project_id: DEPRECATED - kept for backward compatibility but ignored
    ...
    ...    Returns:
    ...    response: API response (empty on success, 204; 409 when active deployments exist and force=False)
    ...
    ...    Raises:
    ...    HTTPError: If the model is not found or deletion fails
    [Arguments]             ${model_id}             ${namespace}            ${expected_status}=any
    ...                     ${force}=${False}        ${project_id}=${None}
    Create api session    aiwb

    # Verify that namespace is not None
    IF    $namespace == $None
        FAIL                    namespace cannot be None when calling Delete model
    END

    ${endpoint}=            Service API Endpoint    aiwb    endpoint=projects/${namespace}/fine-tuning/models/${model_id}

    # force=true query param is only set when requested; ${None} means no params sent
    VAR    ${params}    ${None}
    IF    $force
        ${params}=    Create Dictionary    force=true
    END

    Log                     DELETE ${endpoint} (force=${force})      DEBUG
    ${response}=            Safe Delete Request     ${endpoint}             expected_status=${expected_status}    params=${params}
    Log                     Delete model response: status=${response.status_code}                   DEBUG
    IF    ${response.status_code} == 204
        Log                     Deleted model ${model_id}       INFO
    END
    RETURN                  ${response}

Send chat completion request to external endpoint
    [Documentation]    Sends a chat completion request to an external endpoint.
    ...    Returns the raw response without validation.
    [Arguments]    ${external_host}    ${model_id}    ${api_key}=${None}    ${expected_status}=any

    ${session_name}=    Create AIM external session    ${external_host}
    ...    session_name=aim_external_chat_${model_id}

    ${headers}=    Create dictionary    Content-Type=application/json
    IF    "${api_key}" != "${None}"
        Set to dictionary    ${headers}    Authorization=Bearer ${api_key}
    END

    ${messages}=    Evaluate    [{"role": "user", "content": "Hello"}]
    # The reasoning control is family-specific: enable_thinking is a Qwen-style chat-template
    # variable that other families silently drop. This probe never inspects the response body,
    # so it takes only the request fields and owes no suppression proof.
    ${reasoning_fields}=    Reasoning Request Fields    ${model_id}
    ${request_data}=    Create dictionary
    ...    model=${model_id}
    ...    messages=${messages}
    ...    max_tokens=64
    Set To Dictionary    ${request_data}    &{reasoning_fields}

    ${response}=    Post To AIM External Endpoint    ${session_name}    /v1/chat/completions
    ...    json=${request_data}    headers=${headers}    expected_status=${expected_status}

    RETURN    ${response}

List models from external endpoint
    [Documentation]    Lists models from an external LLM inference endpoint
    ...    Makes an HTTP GET request to /v1/models to verify compatibility with standard LLM API format
    ...    Validates that the response contains a "data" field with the list of available models
    [Arguments]             ${external_host}        ${workload_id}=${None}    ${api_key}=${None}
    ...                     ${timeout}=180
    ${identifier}=          Set Variable If         $workload_id is not None        ${workload_id}    temp
    ${session_name}=        Create AIM external session    ${external_host}    identifier=${identifier}

    # Add Authorization header if API key provided
    ${headers}=             Create Dictionary
    IF    "${api_key}" != "${None}"
        Set To Dictionary   ${headers}              Authorization=Bearer ${api_key}
        Log                 Using API key authentication for external endpoint    DEBUG
    END

    ${response}=            Get From AIM External Endpoint    ${session_name}    /v1/models
    ...                     headers=${headers}      expected_status=200     timeout=${timeout}

    # Verify the response follows standard LLM API format with "data" field containing model list
    ${json}=                Set Variable            ${response.json()}
    Dictionary Should Contain Key                   ${json}                 data                    msg=Response should contain 'data' field with model list

    # Extract and return the models list
    ${models}=              Get From Dictionary     ${json}                 data
    ${model_count}=         Get Length              ${models}
    RETURN                  ${models}

Get models response from external endpoint
    [Documentation]    GET /v1/models on an external endpoint and return the raw response
    ...    WITHOUT asserting the status. Lets callers distinguish a 200 listing from an
    ...    expected auth denial (401/403/404) versus unexpected errors.
    [Arguments]             ${external_host}        ${workload_id}=${None}    ${api_key}=${None}
    ...                     ${timeout}=180
    ${identifier}=          Set Variable If         $workload_id is not None        ${workload_id}    temp
    ${session_name}=        Create AIM external session    ${external_host}    identifier=${identifier}
    ${headers}=             Create Dictionary
    IF    "${api_key}" != "${None}"
        Set To Dictionary   ${headers}              Authorization=Bearer ${api_key}
    END
    ${response}=            Get From AIM External Endpoint    ${session_name}    /v1/models
    ...                     headers=${headers}      expected_status=any     timeout=${timeout}
    RETURN                  ${response}

Get AIM Model Metadata
    [Documentation]    Single source of truth for reading an AIM's catalog model metadata.
    ...                Returns the status.imageMetadata.model dict from an AIM API response
    ...                body (title, canonicalName, tags, ...), or {} when absent. aim-engine
    ...                populates it from the image's com.amd.aim.* labels.
    [Arguments]    ${aim_data}
    ${model}=    Evaluate    $aim_data.get('status', {}).get('imageMetadata', {}).get('model', {}) or {}
    RETURN    ${model}

Get AIM Original Labels
    [Documentation]    The raw image labels aim-engine recorded, from the same AIM API
    ...                response body, or {} when absent. Distinct from Get AIM Model
    ...                Metadata: those are the parsed com.amd.aim.model.* values, these
    ...                are what the image actually declared — comparing the two is how
    ...                Chat Support From Tags tells a missing label apart from a
    ...                malformed one.
    [Arguments]    ${aim_data}
    ${labels}=    Evaluate    $aim_data.get('status', {}).get('imageMetadata', {}).get('originalLabels', {}) or {}
    RETURN    ${labels}

Model Supports Chat
    [Documentation]    Checks if a model supports chat interface based on its catalog tags.
    ...                Returns ${True} if model supports chat, ${False} otherwise.
    ...                Classifies on exactly the platform's own predicate ("chat" in tags, matching
    ...                _model_tags_match_capability in app/aims/gateway.py) via Chat Support From
    ...                Tags — a probe that classified more generously would report a chat endpoint
    ...                green for an AIM the platform never lists as chattable.
    ...                Reads the tags from status.imageMetadata.model.tags, sourced from the image
    ...                label com.amd.aim.model.tags, and surfaces the two ways that classification
    ...                can be wrong for a metadata reason rather than a deliberate one.
    [Arguments]    ${aim_id}

    ${response}=    Get AIM    ${aim_id}    expected_status=200
    ${aim_data}=    Set Variable    ${response.json()}
    ${model}=    Get AIM Model Metadata    ${aim_data}
    ${original_labels}=    Get AIM Original Labels    ${aim_data}
    ${supports_chat}    ${tags_missing}    ${tags_near_miss}=
    ...    Chat Support From Tags    ${model}    ${original_labels}

    # Each message is built into a single variable first. Robot's "..." continuation joins
    # CELLS, not prose, so a message split across two rows becomes two positional arguments
    # and the level lands in Log's third parameter -- which raises "Invalid log level"
    # instead of warning, on exactly the cluster states these branches exist to surface.
    IF    ${tags_missing}
        VAR    ${diagnosis}    Model ${aim_id} has no com.amd.aim.model.tags label at all — the chat endpoint goes untested because of a metadata gap, not a deliberate non-chat classification
        Log    ${diagnosis}    WARN
    ELSE IF    ${tags_near_miss}
        VAR    ${diagnosis}    Model ${aim_id} carries a tag that means chat only after stripping/lowercasing, so the platform will not list it as chattable: ${model.get('tags', [])}
        Log    ${diagnosis}    WARN
    END

    Log    Model ${aim_id} tags: ${model.get('tags', [])} (supports chat: ${supports_chat})    INFO
    RETURN    ${supports_chat}

Run Chat Inference
    [Documentation]    Runs a chat inference request using /v1/chat/completions endpoint.
    ...                Uses OpenAI-compatible chat completions API format.
    ...                Tests instruction-following capability (chat models should follow instructions).
    [Arguments]    ${external_host}    ${model_id}    ${workload_id}    ${api_key}=${None}

    ${identifier}=    Set Variable If    $workload_id is not None    ${workload_id}    temp
    ${session_name}=    Create AIM external session    ${external_host}    identifier=${identifier}

    ${headers}=    Create Dictionary    Content-Type=application/json

    # Add Authorization header if API key provided
    IF    "${api_key}" != "${None}"
        Set To Dictionary    ${headers}    Authorization=Bearer ${api_key}
        Log    Using API key authentication for chat inference    DEBUG
    END

    # Chat API uses messages array - test instruction following
    ${messages}=    Create List
    ${user_message}=    Create Dictionary    role=user    content=Say hello and stop
    Append To List    ${messages}    ${user_message}

    # This probe tests endpoint reachability and instruction following, not reasoning. Hold the
    # reasoning pass back with the control the model's own family honors — enable_thinking is a
    # Qwen-style chat-template variable that other families silently drop, so sending it to
    # everything would assert a contract the model never agreed to.
    #
    # The budget is ${CHAT_PROBE_MAX_TOKENS} rather than the 64 the reachability probe uses,
    # because not every family can be silenced: GPT-OSS takes only a reasoning effort level and
    # DeepSeek-R1 offers no control at all, so both spend output tokens reasoning whatever is
    # sent. This probe then requires a non-empty final answer (Chat Answer Content), so a budget
    # consumed by an unsuppressible reasoning pass is a hard failure, not a truncated pass.
    ${reasoning_fields}    ${supports_suppression}=    Reasoning Controls    ${model_id}
    ${body}=    Create Dictionary
    ...    model=${model_id}
    ...    messages=${messages}
    ...    max_tokens=${CHAT_PROBE_MAX_TOKENS}
    ...    temperature=0.7
    Set To Dictionary    ${body}    &{reasoning_fields}

    ${response}=    Post To AIM External Endpoint    ${session_name}    /v1/chat/completions
    ...    headers=${headers}    json=${body}    expected_status=200    timeout=120
    ${json}=    Set Variable    ${response.json()}

    # Verify response structure (OpenAI chat completions format)
    Dictionary Should Contain Key    ${json}    choices    msg=Response should contain choices array
    ${choices}=    Get From Dictionary    ${json}    choices
    Should Be True    isinstance($choices, list)    msg=Choices should be a list
    Should Not Be Empty    ${choices}    msg=Choices array should not be empty

    ${first_choice}=    Get From List    ${choices}    0
    Dictionary Should Contain Key    ${first_choice}    message    msg=Choice should contain message
    ${message}=    Get From Dictionary    ${first_choice}    message

    # A family with a real off-switch must prove the control took effect, and no family may leak
    # its reasoning trace inline into content.
    Assert Reasoning Suppressed    ${message}    ${supports_suppression}

    # Judge instruction-following on the final answer only: reasoning-only or null content is not
    # an answer, so it must not satisfy this probe.
    ${content}=    Chat Answer Content    ${message}
    Log    Chat inference response: ${content}    INFO

    # Verify the response contains "hello" (case-insensitive)
    Should Contain    ${content.lower()}    hello    msg=Chat model should respond with 'hello' when instructed to say hello

    RETURN    ${content}

Run Completion Inference
    [Documentation]    Runs a completion inference request using /v1/completions endpoint.
    ...                Uses OpenAI-compatible completions API format.
    ...                Tests text continuation capability with HTML structure.
    ...                Uses HTML prompt to avoid language-specific issues.
    [Arguments]    ${external_host}    ${model_id}    ${workload_id}    ${api_key}=${None}

    ${identifier}=    Set Variable If    $workload_id is not None    ${workload_id}    temp
    ${session_name}=    Create AIM external session    ${external_host}    identifier=${identifier}

    ${headers}=    Create Dictionary    Content-Type=application/json

    # Add Authorization header if API key provided
    IF    "${api_key}" != "${None}"
        Set To Dictionary    ${headers}    Authorization=Bearer ${api_key}
        Log    Using API key authentication for completion inference    DEBUG
    END

    # Completion API uses prompt string - test HTML continuation (language-agnostic)
    # Incomplete HTML list that should be continued with more list items
    ${body}=    Create Dictionary
    ...    model=${model_id}
    ...    prompt=<html><body><ul><li>Item 1</li><li>Item 2</li><li>Item
    ...    max_tokens=30
    ...    temperature=0.7

    ${response}=    Post To AIM External Endpoint    ${session_name}    /v1/completions
    ...    headers=${headers}    json=${body}    expected_status=200    timeout=120
    ${json}=    Set Variable    ${response.json()}

    # Verify response structure (OpenAI completions format)
    Dictionary Should Contain Key    ${json}    choices    msg=Response should contain choices array
    ${choices}=    Get From Dictionary    ${json}    choices
    Should Be True    isinstance($choices, list)    msg=Choices should be a list
    Should Not Be Empty    ${choices}    msg=Choices array should not be empty

    ${first_choice}=    Get From List    ${choices}    0
    Dictionary Should Contain Key    ${first_choice}    text    msg=Choice should contain text field

    ${text}=    Get From Dictionary    ${first_choice}    text
    Log    Completion inference response: ${text}    INFO

    # Verify the response contains HTML tags (continuation of HTML structure)
    # Check for common HTML closing tags or continuation patterns
    ${text_lower}=    Convert To Lower Case    ${text}
    ${has_li}=    Run Keyword And Return Status    Should Contain    ${text_lower}    </li>
    ${has_ul}=    Run Keyword And Return Status    Should Contain    ${text_lower}    </ul>
    ${has_html_tag}=    Evaluate    ${has_li} or ${has_ul}
    Should Be True    ${has_html_tag}    msg=Completion model should continue HTML structure with tags like </li> or </ul>

    RETURN    ${text}

Get finetunable models
    [Documentation]    GET /v1/fine-tuning/models — returns GPU-compatible finetunable
    ...                base model objects from the fine-tuning capability catalog.
    [Arguments]    ${expected_status}=any
    Create api session    aiwb
    ${endpoint}=    Service API Endpoint    aiwb    endpoint=fine-tuning/models
    ${response}=    Safe Get Request    ${endpoint}    expected_status=${expected_status}
    RETURN    ${response}
