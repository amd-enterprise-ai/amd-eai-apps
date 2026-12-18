# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       High-level AIM testing keywords.
...                 Provides business-logic level keywords for testing AIM operations.
...                 Uses the low-level API keywords from api/aims.resource to implement
...                 higher-level testing scenarios.
Resource            api/aims.resource
Resource            api/models.resource
Resource            api/workloads.resource
Resource            api_keys.resource
Resource            aims/api_keys.resource
Resource    resources/airm_workloads.resource
Resource    resources/airm_projects.resource
Resource    resources/kubectl_verification.resource
Resource    resources/common/resource_resolver.resource
Resource    aiwb_common.resource
Resource    gpu_quota_headroom.resource
Library             AIMDeploymentRemoval
Library             AIMModelHelper
Library             AIMPodInspector
Library             ProfileYaml
Library             AIMWaitMemo
Library             AIMRunningWaitBudget
Library             Collections
Library             DateTime
Library             MetricsAssertions
Library             Process
Library             AutoscalingPayload
Library             LoadGenerator
Library             ModelCatalog
Library             CpuOnlyQuota
Library             SuiteDeployments
Library             SetupRetry


*** Variables ***
${TEST_AIM_NAME}            ${None}
${TEST_AIM}                  ${None}
${TEST_AIM_ID}              ${None}
${TEST_AIM_PROFILE_NAME}    ${None}
${TEST_AIM_GPU_COUNT}       ${None}
${TEST_AIM_ACCELERATOR_MODEL}    ${EMPTY}
# Deployments the current suite created; see "AIM deployment is recorded as created by this
# suite". Declared so a misspelt reader fails loudly instead of reading an empty default. Each
# suite re-binds it with scope=SUITE (never mutated in place), so suites never see each other's.
@{AIM_DEPLOYMENTS_CREATED_BY_SUITE}
# Edited-profile scenarios. The accelerator model is one no cluster node carries, so the
# deployment that asks for it stays unschedulable and costs no GPU.
${TEST_PROFILE_YAML}        ${None}
${TEST_FIRST_PROFILE_YAML}    ${None}
${TEST_DEPLOYMENT_COUNT_BEFORE}    ${None}
${PROFILE_UNAVAILABLE_ACCELERATOR_MODEL}    MI999X
${PROFILE_CONTAINER_ENV_NAME}    PROFILE_E2E_MARKER
${PROFILE_CONTAINER_ENV_VALUE}    enabled
${PROFILE_SECRET_ENV_NAME}    PROFILE_E2E_CREDENTIAL
${PROFILE_REQUEST_CPU}      3
${PROFILE_REQUEST_MEMORY}    6Gi
${CUSTOM_PROFILE_ANNOTATION}    aiwb.apps.eai.amd.com/custom-profile
# Starts the failure of an AIM wait that ended because aiwb-api kept failing, not because the AIM
# did not start, so "Wait for the AIM once per suite" can tell the two apart.
${AIWB_API_UNREACHABLE}     aiwb-api unreachable
# CPU/EPYC serving footprint. A vLLM CPU profile has no GPU; it needs core, memory, and
# ephemeral-storage headroom to load and serve weights. Sized from the epycenv EPYC serving
# profile (~188 cores / 80 GiB) with margin. Kept here, not in the scenario, so the Given step
# reads as a behavioral precondition rather than a wall of byte counts. The CPU figure is the
# footprint the cluster must be able to hold, not a request: the Given step checks it against
# the cluster's free CPU and fails fast, naming the shortfall, when it does not fit.
${CPU_ONLY_GPU_COUNT}            ${0}
${CPU_ONLY_FOOTPRINT_CPU_MILLICORES}    ${200000}    # 200 CPU cores
${CPU_ONLY_QUOTA_MEMORY_BYTES}    ${103079215104}    # 96 GiB
${CPU_ONLY_QUOTA_EPHEMERAL_BYTES}    ${21474836480}    # 20 GiB
${CPU_CHAT_QUOTA_CPU_MILLICORES}    ${16000}    # 16 CPU cores
${CPU_CHAT_QUOTA_MEMORY_BYTES}    ${53687091200}    # 50 GiB
${CPU_CHAT_QUOTA_EPHEMERAL_BYTES}    ${1073741824}    # 1 GiB


*** Keywords ***
A required HuggingFace token is available for AIM deployment
    [Documentation]    Provisions the HuggingFace secret and fails immediately when no token was
    ...    provided. Used by scenarios tagged requires-hf-token; open-model callers retain the
    ...    optional shared token keyword.
    A HuggingFace token is available for AIM deployment
    Should Not Be Empty    ${TEST_HF_TOKEN_SECRET}
    ...    msg=HF_TOKEN is required for this scenario. Provide it via the HF_TOKEN env var or --variable "HF_TOKEN: Secret:...".

Smallest deployable AIM resource name, profile and GPU count
    [Documentation]    Returns the resource name, exact profile name, and GPU count for the
    ...    smallest deployable AIM. The returned profile is pinned so quota and runtime demand
    ...    share one source of truth.
    ${aims_list}=    All Ready AIMs
    ${profiles}=    All inference profiles
    ${resource_name}    ${profile_name}    ${gpu_count}=    Get Smallest Deployable Aim With Profile
    ...    ${aims_list}    ${profiles}
    Log    Selected deployable AIM: ${resource_name} (profile: ${profile_name}, ${gpu_count} GPU)    INFO
    RETURN    ${resource_name}    ${profile_name}    ${gpu_count}

Smallest deployable AIM resource name and GPU count
    [Documentation]    Returns model resource name and GPU count for compatibility callers.
    ${resource_name}    ${profile_name}    ${gpu_count}=
    ...    Smallest deployable AIM resource name, profile and GPU count
    RETURN    ${resource_name}    ${gpu_count}

Smallest deployable AIM resource name
    [Documentation]    Returns only the resource name of the smallest deployable AIM.
    ${resource_name}    ${profile_name}    ${gpu_count}=
    ...    Smallest deployable AIM resource name, profile and GPU count
    RETURN    ${resource_name}

Smallest adapter-capable AIM resource name, profile and GPU count
    [Documentation]    Returns metadata.name, profile name, and GPU count for the smallest open,
    ...    Ready AIM with an adapter-capable profile. Unlike automatic selection, this accepts
    ...    manualSelectionOnly profiles because callers pin the returned profile name explicitly.
    ${aims_list}=    All Ready AIMs
    ${profiles}=    All inference profiles
    ${resource_name}    ${profile_name}    ${gpu_count}=    Get Smallest Adapter Capable Aim With GPU Count
    ...    ${aims_list}    ${profiles}
    Log    Selected smallest adapter-capable AIM: ${resource_name} (profile: ${profile_name}, ${gpu_count} GPU)    INFO
    RETURN    ${resource_name}    ${profile_name}    ${gpu_count}

Smallest adapter-capable AIM resource name and profile
    [Documentation]    Returns only the model and profile names for the smallest adapter-capable AIM.
    ${resource_name}    ${profile_name}    ${gpu_count}=
    ...    Smallest adapter-capable AIM resource name, profile and GPU count
    RETURN    ${resource_name}    ${profile_name}

All Ready AIMs
    [Documentation]    Returns the full Ready AIM catalog by paging through the
    ...    inference-model endpoint (max pageSize is 100). Returns a flat list.
    VAR    @{aims}    @{EMPTY}
    VAR    ${page}    ${1}
    WHILE    $True    limit=50
        ${response}=    List AIMs    expected_status=200    status_filter=Ready    page=${page}    page_size=100
        VAR    ${body}    ${response.json()}
        ${data}=    Get From Dictionary    ${body}    data
        ${page_count}=    Get Length    ${data}
        IF    ${page_count} == 0
            BREAK
        END
        Append To List    ${aims}    @{data}
        ${pagination}=    Get From Dictionary    ${body}    pagination    default=&{EMPTY}
        ${total}=    Get From Dictionary    ${pagination}    total    default=${0}
        ${have}=    Get Length    ${aims}
        IF    ${have} >= ${total}
            BREAK
        END
        ${page}=    Evaluate    ${page} + 1
    END
    Should Not Be Empty    ${aims}    msg=No Ready AIMs available in system
    RETURN    ${aims}

Smallest AIM resource name and profile that cannot serve adapters
    [Documentation]    Returns (metadata.name, profile name) for the smallest open, Ready AIM that
    ...    has a Ready profile lacking adapter support -- the inverse of `Smallest adapter-capable
    ...    AIM resource name and profile`, for scenarios that pin serving hardware a request is
    ...    meant to be refused on. Fails with an explanatory message when every Ready profile on
    ...    the cluster declares adapter support, because the refusal cannot be provoked at all
    ...    then and a bare selection error would send the reader looking for the wrong fault.
    ${response}=    List AIMs    expected_status=200    status_filter=Ready    page_size=100
    VAR    ${aims_list}    ${response.json()}[data]
    ${count}=    Get Length    ${aims_list}
    Should Be True    ${count} > 0    msg=No Ready AIMs available in system
    ${profiles}=    All inference profiles
    ${resource_name}    ${profile_name}=    Get Smallest Aim With Adapter Incapable Profile
    ...    ${aims_list}    ${profiles}
    Log    Selected AIM without adapter support: ${resource_name} (profile: ${profile_name})    INFO
    RETURN    ${resource_name}    ${profile_name}

All inference profiles
    [Documentation]    Returns the full list of published inference profiles by
    ...    paging through GET /v1/inference/profiles (max pageSize is 100, and a
    ...    cluster usually has a few hundred profiles). Returns a flat list of
    ...    profile dicts.
    VAR    @{profiles}    @{EMPTY}
    VAR    ${page}    ${1}
    WHILE    $True    limit=50
        ${response}=    List AIM Profiles    page=${page}    page_size=100    expected_status=200
        ${body}=    Set Variable    ${response.json()}
        ${data}=    Get From Dictionary    ${body}    data
        ${page_count}=    Get Length    ${data}
        IF    ${page_count} == 0
            BREAK
        END
        Append To List    ${profiles}    @{data}
        ${pagination}=    Get From Dictionary    ${body}    pagination    default=&{EMPTY}
        ${total}=    Get From Dictionary    ${pagination}    total    default=${0}
        ${have}=    Get Length    ${profiles}
        IF    ${have} >= ${total}
            BREAK
        END
        ${page}=    Evaluate    ${page} + 1
    END
    RETURN    ${profiles}

An AIM exists in system
    [Documentation]    Selects a deployable AIM. ``profile_requirement`` controls the pool:
    ...    "automatic" (default) picks the smallest auto-deployable model; "unoptimized"
    ...    picks one whose Ready profiles are all unoptimized; "cpu" picks the smallest model
    ...    with a CPU/EPYC profile (allowing HF-approval-gated families, since a CPU cluster's
    ...    only servable model is often gated) and records TEST_AIM_PROFILE_NAME so the deploy can
    ...    pin that profile — without pinning, a model that also has a GPU profile would serve on
    ...    GPU. The "cpu" pool requires an HF token in the project and fails fast without one.
    ...    "automatic"/"unoptimized" short-circuit if TEST_AIM_NAME is already set (e.g. from Suite
    ...    Setup); "cpu" never reuses a preselected model, because that model may lack a CPU profile.
    [Arguments]    ${profile_requirement}=automatic

    ${already_set}=         Get Variable Value      ${TEST_AIM_NAME}    ${None}
    IF    $already_set != $None and $profile_requirement not in ("cpu", "any-cpu")
        ${profile_name}=    Get Variable Value    ${TEST_AIM_PROFILE_NAME}    ${None}
        ${gpu_count}=    Get Variable Value    ${TEST_AIM_GPU_COUNT}    ${None}
        # Resolve the exact automatic profile/GPU count once for older callers that preselected
        # only a model. CPU selection never takes this shortcut because it must choose an EPYC profile.
        IF    $profile_name is None and $gpu_count is None and $profile_requirement == "automatic"
            # Cost an already-running service from the profile it actually resolved, not from
            # the catalog's current minimum: availability and ranking can drift over a long
            # suite, but a running service is not re-costed by a newer ranking.
            ${namespace}=    Get Project Namespace
            ${existing}=    Find Existing AIM Service    ${namespace}    ${TEST_AIM_NAME}
            VAR    ${resolved_profile}    ${None}
            IF    $existing != $None
                ${existing_status}=    Get From Dictionary    ${existing}    status
                ${resolved_profile}=    Evaluate    $existing_status.get('resolvedProfile')
            END
            ${profiles}=    All inference profiles
            IF    $resolved_profile is not None
                ${profile_name}=    Get From Dictionary    ${resolved_profile}    name
                ${gpu_count}=    Get Profile Gpu Count    ${profiles}    ${profile_name}
            ELSE
                # No service yet (e.g. a freshly pinned AIM_RESOURCE_OVERRIDE before its first
                # deploy). Tolerate "no auto-selectable profile" instead of raising -- that is
                # exactly the condition the override is documented to support on clusters with
                # incomplete profile provisioning; the deploy payload then omits profileName.
                ${aims_list}=    All Ready AIMs
                ${profile_name}    ${gpu_count}=    Get Deployable Aim Profile Or None
                ...    ${aims_list}    ${profiles}    ${TEST_AIM_NAME}
            END
            IF    $profile_name is not None
                VAR    ${TEST_AIM_PROFILE_NAME}    ${profile_name}    scope=TEST
            END
            # Pinned unconditionally: the lookup always yields a concrete count, and a later
            # dual-AIM quota sum int()s this value even on the no-profile branch.
            VAR    ${TEST_AIM_GPU_COUNT}    ${gpu_count}    scope=TEST
        END
        Log                     AIM already selected: ${TEST_AIM_NAME}    DEBUG
        RETURN
    END

    IF    $profile_requirement == "unoptimized"
        ${aims_list}=           All Ready AIMs
        ${profiles}=            All inference profiles
        ${aim_resource_name}=   Get Aim With Only Unoptimized Profiles    ${aims_list}    ${profiles}
    ELSE IF    $profile_requirement in ("cpu", "any-cpu")
        ${hf_secret}=           Get Variable Value      ${TEST_HF_TOKEN_SECRET}    ${EMPTY}
        Should Not Be Empty     ${hf_secret}
        ...    msg=A CPU-servable AIM requires an HF token: run `A HuggingFace token is available for AIM deployment` first and provide HF_TOKEN.
        ${aims_list}=           All Ready AIMs
        ${profiles}=            All inference profiles
        ${collector_only}=      Evaluate    $profile_requirement == "cpu"
        ${aim_resource_name}    ${cpu_profile}    ${accelerator_model}=    Get Smallest Cpu Servable Aim    ${aims_list}    ${profiles}    allow_gated=${True}    collector_only=${collector_only}    require_chat=${{not $collector_only}}
        VAR    ${TEST_AIM_PROFILE_NAME}    ${cpu_profile}    scope=TEST
        VAR    ${TEST_AIM_ACCELERATOR_MODEL}    ${accelerator_model}    scope=TEST
    ELSE
        ${aim_resource_name}    ${profile_name}    ${gpu_count}=
        ...    Smallest deployable AIM resource name, profile and GPU count
        VAR    ${TEST_AIM_PROFILE_NAME}    ${profile_name}    scope=TEST
        VAR    ${TEST_AIM_GPU_COUNT}    ${gpu_count}    scope=TEST
    END
    Select AIM    ${aim_resource_name}

An AIM that can serve adapters exists in system
    [Documentation]    Selects a model together with a serving profile that declares adapter
    ...    support, and pins that profile. Without the pin the engine resolves a profile of its own
    ...    after the deployment is created, and with the wrong pin a deploy asking for adapters to
    ...    stay changeable is turned away on the hardware -- either way a scenario about the rank
    ...    ceiling would never reach its assertion. Unlike `An AIM exists in system`, whose pool is
    ...    ranked on schedulability alone, this is the narrower pool that can actually take one.
    ...    Sets: TEST_AIM_NAME, TEST_AIM, TEST_AIM_PROFILE_NAME, TEST_AIM_GPU_COUNT
    ${resource_name}    ${profile_name}    ${gpu_count}=
    ...    Smallest adapter-capable AIM resource name, profile and GPU count
    Select AIM    ${resource_name}
    VAR    ${TEST_AIM_PROFILE_NAME}    ${profile_name}    scope=TEST
    VAR    ${TEST_AIM_GPU_COUNT}    ${gpu_count}    scope=TEST

An AIM compatible with runtime profile overrides exists
    [Documentation]    Selects the smallest open catalog AIM with a Ready profile that can
    ...    satisfy the accelerator and precision criteria used by the runtime override fixture.
    ${response}=    List AIMs    expected_status=200    status_filter=Ready    page_size=100
    VAR    ${aims_list}    ${response.json()}[data]
    ${count}=    Get Length    ${aims_list}
    Should Be True    ${count} > 0    msg=No Ready AIMs available in system
    ${profiles}=    All inference profiles
    ${aim_resource_name}=    Get Smallest Aim For Runtime Profile Overrides
    ...    ${aims_list}    ${profiles}    MI300X    ${2}    fp4
    Select AIM    ${aim_resource_name}

Select AIM
    [Documentation]    Populates test state from one catalog AIM resource name.
    [Arguments]    ${aim_resource_name}
    ${response}=            Get AIM                 ${aim_resource_name}    expected_status=200
    ${found_aim}=           Set Variable            ${response.json()}

    ${aim_resource_name}=   Set Variable            ${found_aim['metadata']['name']}
    Log                     Using AIM: ${aim_resource_name}                 INFO
    Set Test Variable       ${TEST_AIM_NAME}                       ${aim_resource_name}
    Set Test Variable       ${TEST_AIM}             ${found_aim}

    # Extract display name (title) and canonical name from AIM image metadata
    ${model_meta}=          Get AIM Model Metadata                         ${found_aim}
    ${display_name}=        Evaluate    $model_meta.get('title') or $aim_resource_name
    Set Test Variable       ${TEST_AIM_DISPLAY_NAME}                        ${display_name}
    Log                     AIM display name: ${display_name}               INFO

    ${canonical_name}=      Evaluate    $model_meta.get('canonicalName') or $aim_resource_name
    Set Test Variable       ${TEST_AIM_CANONICAL_NAME}                      ${canonical_name}
    Log                     AIM canonical name: ${canonical_name}           INFO

Valid AIM deploy data is prepared
    [Documentation]    Prepares and returns valid deployment data for an AIM.
    ...    Opt-in HF token: when ${TEST_HF_TOKEN_SECRET} is set (e.g. by a Suite
    ...    Setup that copied the cluster's HuggingFace secret into the project
    ...    namespace), it is included in the payload so AIM-engine can pull
    ...    gated weights at deploy time. Tests that don't need an HF token leave
    ...    the variable unset and get the legacy payload.
    ${deploy_data}=         Create Dictionary       replicas=1
    ${profile_name}=        Get Variable Value      ${TEST_AIM_PROFILE_NAME}    ${None}
    IF    $profile_name is not None
        Set To Dictionary    ${deploy_data}    profileName=${profile_name}
    END
    ${hf_secret}=           Get Variable Value      ${TEST_HF_TOKEN_SECRET}    ${EMPTY}
    IF    "${hf_secret}" != ""
        Set To Dictionary    ${deploy_data}    hfToken=${hf_secret}
    END
    # Pin a specific profile when one was selected (e.g. the CPU/EPYC profile), so the engine
    # serves on that hardware rather than auto-resolving a different profile of the same model.
    ${profile_name}=        Get Variable Value      ${TEST_AIM_PROFILE_NAME}    ${EMPTY}
    IF    "${profile_name}" != ""
        Set To Dictionary    ${deploy_data}    profileName=${profile_name}
    END
    RETURN                  ${deploy_data}

Valid AIM deploy data with runtime profile overrides is prepared
    [Documentation]    Prepares deployment data with selector criteria and profileOverrides fields.
    ...    Values must stay aligned with ``AIMService CR should have runtime profile overrides in kubernetes``.
    ${engine_args}=         Create Dictionary       max-model-len=${8192}
    ${engine_env_entry}=    Create Dictionary    name=VLLM_LOGGING_LEVEL    value=DEBUG
    ${engine_env}=    Create List    ${engine_env_entry}
    ${container_env_entry}=    Create Dictionary    name=FOO    value=bar
    ${container_env}=       Create List    ${container_env_entry}
    ${deploy_data}=         Create Dictionary
    ...    replicas=${1}
    ...    allowUnoptimized=${True}
    ...    precision=fp4
    ...    gpuModel=MI300X
    ...    gpuCount=${2}
    ...    engineArgs=${engine_args}
    ...    engineEnv=${engine_env}
    ...    containerEnv=${container_env}
    RETURN                  ${deploy_data}

Deploy AIM request is sent with runtime profile overrides
    [Documentation]    Deploys the selected catalog AIM with runtime profile override fields.
    ...    Requires: TEST_AIM_NAME
    ...    Sets: TEST_RESPONSE, TEST_AIM_ID
    ${deploy_data}=         Valid AIM deploy data with runtime profile overrides is prepared
    ${namespace}=           Get Project Namespace
    ${response}=            Deploy AIM              ${TEST_AIM_NAME}                       ${deploy_data}          ${namespace}                            expected_status=202
    VAR    ${TEST_RESPONSE}    ${response}    scope=TEST
    VAR    ${json}    ${response.json()}
    ${service_id}=          Get From Dictionary     ${json}                 id
    VAR    ${TEST_AIM_ID}    ${service_id}    scope=TEST
    AIM deployment is recorded as created by this suite    ${service_id}    ${namespace}

Deploy AIM request is sent with maximum LoRA adapter rank
    [Documentation]    Deploys the selected AIM with the maximum adapter rank the operator chose.
    ...    Requires dynamic adapter mode: the rank ceiling only means something for deployments
    ...    whose adapters are not known at deploy time, and is refused on any other mode.
    [Arguments]    ${max_lora_rank}
    ${deploy_data}=    Valid AIM deploy data is prepared
    ${rank}=    Convert To Integer    ${max_lora_rank}
    Set To Dictionary    ${deploy_data}    maxLoraRank=${rank}    adapterMode=dynamic
    Deploy AIM request with adapter settings is sent    ${deploy_data}    202

Deploy AIM request is sent without a maximum LoRA adapter rank
    [Documentation]    Deploys the selected AIM able to take adapters at runtime, but without
    ...    naming a rank ceiling, so the serving runtime supplies its own.
    ${deploy_data}=    Valid AIM deploy data is prepared
    Set To Dictionary    ${deploy_data}    adapterMode=dynamic
    Deploy AIM request with adapter settings is sent    ${deploy_data}    202

Deploy AIM request is sent with the maximum LoRA adapter rank as an engine argument
    [Documentation]    Spells the rank as the engine's own flag while leaving the field that
    ...    carries it empty, so the spelling is the only thing wrong with the request.
    ...    Requires: TEST_AIM_NAME. Sets: TEST_RESPONSE.
    [Arguments]    ${max_lora_rank}
    ${deploy_data}=    Valid AIM deploy data is prepared
    ${rank}=    Convert To Integer    ${max_lora_rank}
    ${engine_args}=    Create Dictionary    max-lora-rank=${rank}
    Set To Dictionary    ${deploy_data}    engineArgs=${engine_args}    adapterMode=dynamic
    Deploy AIM request with adapter settings is sent    ${deploy_data}    any

Deploy AIM request is sent with an unsupported maximum LoRA adapter rank
    [Documentation]    Asks for a rank between two supported ones, so the request is well formed in
    ...    every other respect and only the value can account for the refusal.
    ...    Requires: TEST_AIM_NAME. Sets: TEST_RESPONSE.
    [Arguments]    ${max_lora_rank}
    ${deploy_data}=    Valid AIM deploy data is prepared
    ${rank}=    Convert To Integer    ${max_lora_rank}
    Set To Dictionary    ${deploy_data}    maxLoraRank=${rank}    adapterMode=dynamic
    Deploy AIM request with adapter settings is sent    ${deploy_data}    any

Deploy AIM request is sent with a maximum LoRA adapter rank that is not a whole number
    [Documentation]    Sends a rank the supported ones would match anyway -- by equality for the
    ...    boolean, by rounding for a fractional part of zero.
    ...    Requires: TEST_AIM_NAME. Sets: TEST_RESPONSE.
    [Arguments]    ${max_lora_rank}
    ${deploy_data}=    Valid AIM deploy data is prepared
    Set To Dictionary    ${deploy_data}    maxLoraRank=${max_lora_rank}    adapterMode=dynamic
    Deploy AIM request with adapter settings is sent    ${deploy_data}    any

A maximum LoRA adapter rank that is not a whole number should be refused
    [Documentation]    One shape of a rank that is not a whole number, sent and checked, so the
    ...    scenario can run every shape it cares about. Requires: TEST_AIM_NAME.
    [Arguments]    ${max_lora_rank}
    Deploy AIM request is sent with a maximum LoRA adapter rank that is not a whole number
    ...    ${max_lora_rank}
    The deploy should be refused as a rank that is not a whole number

Deploy AIM request is sent with a maximum LoRA adapter rank outside dynamic adapter serving
    [Documentation]    Leaves the adapter mode alone, so the deployment serves the fixed set of
    ...    adapters it declares -- the arrangement that derives its own ceiling.
    ...    Requires: TEST_AIM_NAME. Sets: TEST_RESPONSE.
    [Arguments]    ${max_lora_rank}
    ${deploy_data}=    Valid AIM deploy data is prepared
    ${rank}=    Convert To Integer    ${max_lora_rank}
    Set To Dictionary    ${deploy_data}    maxLoraRank=${rank}
    Deploy AIM request with adapter settings is sent    ${deploy_data}    any

Deploy AIM request with adapter settings is sent
    [Documentation]    Sends a prepared deploy request and records the response. Records the new
    ...    deployment id only when one was created, so a refused request leaves nothing for
    ...    teardown to chase.
    ...    Requires: TEST_AIM_NAME
    ...    Sets: TEST_RESPONSE, and TEST_AIM_ID when the deploy is accepted
    [Arguments]    ${deploy_data}    ${expected_status}
    ${namespace}=    Get Project Namespace
    ${response}=    Deploy AIM    ${TEST_AIM_NAME}    ${deploy_data}    ${namespace}
    ...    expected_status=${expected_status}
    VAR    ${TEST_RESPONSE}    ${response}    scope=TEST
    IF    ${response.status_code} == 202
        VAR    ${TEST_AIM_ID}    ${response.json()}[id]    scope=TEST
        AIM deployment is recorded as created by this suite    ${TEST_AIM_ID}    ${namespace}
    END

Valid AIM deploy data with autoscaling is prepared
    [Documentation]    Prepares deployment data for an AIM with autoscaling enabled.
    ...                Creates KEDA-compatible autoscaling policy structure matching
    ...                AIMDeployPayload from apps/ui/aiwb/types/aims.ts.
    ...                Payload structure: top-level minReplicas/maxReplicas/autoScaling (camelCase).
    [Arguments]         ${min_replicas}=1    ${max_replicas}=3    ${metric}=running_requests    ${target_value}=10

    ${metric_query}=    Map Metric To Query    ${metric}

    # MUST match AutoscalingPolicyConfig from types/aims.ts
    ${auto_scaling}=    Create KEDA Policy Config
    ...                 metric_query=${metric_query}
    ...                 operation_over_time=max
    ...                 target_type=Value
    ...                 target_value=${target_value}

    # UI always sends replicas=1 even when autoscaling (see DeployAIMWizard.tsx)
    # IMPORTANT: Convert to int to match API schema (Robot Framework defaults to strings)
    ${min_replicas_int}=    Convert To Integer    ${min_replicas}
    ${max_replicas_int}=    Convert To Integer    ${max_replicas}

    ${deploy_data}=     Create Dictionary
    ...                 replicas=${1}
    ...                 minReplicas=${min_replicas_int}
    ...                 maxReplicas=${max_replicas_int}
    ...                 autoScaling=${auto_scaling}

    RETURN              ${deploy_data}

AIM is deployed with autoscaling
    [Documentation]    Deploys an AIM with autoscaling enabled.
    ...                Idempotent: reuses existing service if present.
    ...                Sets: TEST_AIM_ID
    [Arguments]         ${min_replicas}=1    ${max_replicas}=3    ${metric}=running_requests    ${target_value}=10

    An AIM exists in system
    ${namespace}=       Get Project Namespace

    # Check for existing AIM service
    ${existing}=        Find Existing AIM Service    ${namespace}    ${TEST_AIM_NAME}
    IF    $existing != $None
        ${service_id}=      Get From Dictionary     ${existing}             id
        ${status_dict}=     Get From Dictionary     ${existing}             status
        ${status}=          Get From Dictionary     ${status_dict}          status

        # Check if existing service has matching autoscaling configuration
        ${spec}=            Get From Dictionary     ${existing}             spec        default=${None}
        ${config_matches}=  Set Variable            ${False}
        IF    ${spec} != ${None}
            ${existing_min}=        Get From Dictionary     ${spec}     minReplicas     default=1
            ${existing_max}=        Get From Dictionary     ${spec}     maxReplicas     default=1
            ${config_matches}=      Evaluate    ${existing_min} == ${min_replicas} and ${existing_max} == ${max_replicas}
        END

        ${is_terminal}=     Evaluate                "${status}" in ("Failed", "Degraded", "Deleted")
        IF    ${is_terminal} or not ${config_matches}
            Log    Existing AIM service ${service_id} (status: ${status}, config_matches: ${config_matches}) - redeploying    WARN
            Undeploy AIM        ${service_id}       ${namespace}            expected_status=any
            Sleep    5s
        ELSE
            Log    Reusing existing AIM service ${service_id} with matching config (min=${existing_min}, max=${existing_max})    INFO
            Set Test Variable   ${TEST_AIM_ID}      ${service_id}
            RETURN
        END
    END

    # Deploy with autoscaling
    ${deploy_data}=     Valid AIM deploy data with autoscaling is prepared
    ...                 min_replicas=${min_replicas}
    ...                 max_replicas=${max_replicas}
    ...                 metric=${metric}
    ...                 target_value=${target_value}

    ${response}=        Deploy AIM      ${TEST_AIM_NAME}    ${deploy_data}    ${namespace}    expected_status=202
    ${json}=            Set Variable    ${response.json()}
    ${service_id}=      Get From Dictionary     ${json}     id
    Set Test Variable   ${TEST_AIM_ID}          ${service_id}
    VAR    ${TEST_OWNED_AIM_ID}    ${service_id}    scope=TEST
    VAR    ${TEST_OWNED_AIM_NAMESPACE}    ${namespace}    scope=TEST
    AIM deployment is recorded as created by this suite    ${service_id}    ${namespace}

    # Wait for backend to persist the configuration before UI tests verify it
    Sleep    10s

Deploy AIM request is sent
    [Documentation]    Sends request to deploy an AIM.
    ...    Requires: TEST_AIM_NAME
    ...    Sets: TEST_RESPONSE
    [Arguments]             ${deploy_data}=${None}
    IF    $deploy_data == $None
        ${deploy_data}=         Valid AIM deploy data is prepared
    END
    ${namespace}=           Get Project Namespace
    ${response}=            Deploy AIM              ${TEST_AIM_NAME}                       ${deploy_data}          ${namespace}                            expected_status=any
    Set Test Variable       ${TEST_RESPONSE}             ${response}
    IF    ${response.status_code} == 202
        AIM deployment is recorded as created by this suite    ${response.json()}[id]    ${namespace}
    END

AIM is deployed
    [Documentation]    Ensures an AIM is deployed in the current project.
    ...    Idempotent: if an AIM service already exists for the selected model, reuses it.
    ...    If no service exists, deploys a new one.
    ...    This enables efficient sequential test execution while maintaining test independence.
    ...    Sets: TEST_AIM_ID. A fresh deploy is also recorded via "AIM deployment is recorded as
    ...    created by this suite", for suites that opt into its teardown.
    An AIM exists in system
    ${namespace}=           Get Project Namespace

    # Check for existing AIM service
    ${existing}=            Find Existing AIM Service    ${namespace}    ${TEST_AIM_NAME}
    IF    $existing != $None
        ${service_id}=          Get From Dictionary     ${existing}             id
        ${status_dict}=         Get From Dictionary     ${existing}             status
        ${status}=              Get From Dictionary     ${status_dict}          status
        ${is_terminal}=         Evaluate                "${status}" in ("Failed", "Degraded", "Deleted")
        IF    ${is_terminal}
            # Service in bad state, undeploy and redeploy
            Log    Existing AIM service ${service_id} is ${status}, removing and redeploying    WARN
            Set Test Variable       ${TEST_AIM_ID}                     ${service_id}
            Undeploy AIM            ${service_id}           ${namespace}            expected_status=any
            Wait for AIM workload to reach state    Deleted    timeout=60
        ELSE
            # Service exists in usable state (Running, Pending, Starting, etc.)
            Log    Reusing existing AIM service ${service_id} (status: ${status})    INFO
            Set Test Variable       ${TEST_AIM_ID}                     ${service_id}
            RETURN
        END
    END

    # No usable service found, deploy fresh
    ${deploy_data}=         Valid AIM deploy data is prepared
    ${response}=            Deploy AIM              ${TEST_AIM_NAME}                       ${deploy_data}          ${namespace}                            expected_status=202
    ${json}=                Set Variable            ${response.json()}
    ${service_id}=          Get From Dictionary     ${json}                 id
    Set Test Variable       ${TEST_AIM_ID}                         ${service_id}
    AIM deployment is recorded as created by this suite    ${service_id}    ${namespace}

AIM deployment is recorded as created by this suite
    [Documentation]    Records a deployment this suite just created, for "AIM deployments created
    ...    by this suite are removed". Called with the id from the suite's own deploy response,
    ...    immediately after the deploy is accepted, so ownership never depends on comparing
    ...    before/after listings in a shared project, and a failure in later setup (waiting for
    ...    Running, API-key binding) cannot leave the deployment untracked. Suite-scoped, so each
    ...    suite only ever sees its own deployments.
    ...    The record is saved first and then gets the deployment's Kubernetes name, so a deployment
    ...    a test deletes itself can still be waited on until its pods are gone, and a failed name
    ...    lookup never leaves the deployment out of the cleanup.
    [Arguments]    ${service_id}    ${namespace}
    ${created}=    AIM deployments created by this suite
    VAR    &{deployment}    id=${service_id}    namespace=${namespace}
    VAR    @{created}    @{created}    ${deployment}
    VAR    ${AIM_DEPLOYMENTS_CREATED_BY_SUITE}    ${created}    scope=SUITE
    Kubernetes name is added to the AIM deployment record    ${deployment}

AIM deployments created by this suite
    [Documentation]    The deployments recorded so far in this suite (empty before the first). The
    ...    only reader of AIM_DEPLOYMENTS_CREATED_BY_SUITE, and it reads the declared variable
    ...    directly, so a misspelt name here fails loudly. The recorder's scope=SUITE assignment is
    ...    the one writer; a typo there would bind a different name and go unnoticed, so keep the
    ...    two in step.
    RETURN    ${AIM_DEPLOYMENTS_CREATED_BY_SUITE}

AIM deployments created by this suite are removed
    [Documentation]    Undeploys every deployment recorded by "AIM deployment is
    ...    recorded as created by this suite" and waits until each is gone, so the run releases its
    ...    GPUs even when the suite shares a project that outlives it. Nothing else would remove the
    ...    last deployment: project cleanup does not reach the shared project. Services the suite
    ...    reused are never recorded and so never touched. A 404 means the deployment is already
    ...    gone (a later test replaced it); any other non-2xx DELETE fails the teardown. Takes ids
    ...    and namespaces from the record because the test-scoped project is not set in suite
    ...    teardown. Most scenarios never call it between tests: "AIM is deployed and running" waits
    ...    for a replaced service to be Deleted before redeploying, which is what keeps consecutive
    ...    tests from contending for the GPU. Scenarios that need the project's GPUs free for a
    ...    deployment of their own call it mid-suite instead, ahead of that deployment.
    ...    Assumes no other suite uses the same project concurrently, so a recorded deployment has no
    ...    other user by teardown time: suites in one run execute sequentially, CI chains its product
    ...    suite jobs with needs:, and each run gets its own prefixed project. Running suites in
    ...    parallel against one project would need a lease before this deletes anything.
    ...    Every deployment is attempted, and any failures are reported together in one message with
    ...    a count, rather than as separate teardown errors.
    No project keeps its GPUs for a deployment the suite reuses
    ${created}=    AIM deployments created by this suite
    Every AIM deployment is removed    ${created}

AIM deployment should be gone
    [Documentation]    Passes once the deployment no longer exists (404).
    [Arguments]    ${service_id}    ${namespace}
    ${response}=    Get AIM Service    ${service_id}    ${namespace}
    Should Be Equal As Integers    ${response.status_code}    404
    ...    msg=AIM ${service_id} still present (HTTP ${response.status_code})

AIM is deployed and running
    [Documentation]    Ensures an AIM is deployed and running in the current project, running the
    ...    setup again when the gateway drops a request on a closed aiwb-api connection (see SetupRetry).
    ...    Only ever a precondition, and idempotent, so a repeat finds and reuses what the first made.
    ...    Sets: TEST_AIM_ID
    Run Setup Retrying Gateway Connection Termination    An AIM is ensured deployed and running

An AIM is ensured deployed and running
    [Documentation]    Ensures an AIM is deployed and running in the current project.
    ...    Idempotent: if an AIM service is already running, reuses it immediately.
    ...    If a service is starting up, waits for it to reach Running status.
    ...    If no service exists, deploys one and waits for Running status.
    ...    This makes tests efficient when run sequentially (AIM deployed once, reused
    ...    across tests) while each test remains self-sufficient when run in isolation.
    ...    Sets: TEST_AIM_ID
    An AIM exists in system
    ${namespace}=           Get Project Namespace

    # Check for existing AIM service. When a specific profile is pinned (TEST_AIM_PROFILE_NAME) a
    # service found by model name alone may serve a *different* profile, so it is reused only when
    # it is pinned to that same profile; otherwise it is replaced with a fresh deploy that pins it.
    ${existing}=            Find Existing AIM Service    ${namespace}    ${TEST_AIM_NAME}
    IF    $existing != $None
        ${service_id}=          Get From Dictionary     ${existing}             id
        Set Test Variable       ${TEST_AIM_ID}                         ${service_id}
        ${profile_pinned}=      Get Variable Value      ${TEST_AIM_PROFILE_NAME}    ${None}
        ${action}=              Existing AIM Service Action    ${existing}    ${profile_pinned}
        IF    $action == "reuse"
            Log    AIM service ${service_id} already running, reusing    INFO
            The project keeps its GPUs for a deployment the suite reuses    ${service_id}    ${namespace}
            RETURN
        ELSE IF    $action == "wait"
            Log    AIM service ${service_id} is starting, waiting for Running    INFO
            Wait for the AIM once per suite    ${service_id}
            The project keeps its GPUs for a deployment the suite reuses    ${service_id}    ${namespace}
            RETURN
        END
        # Bad state (Failed, Degraded), or pinned to a profile other than the one selected:
        # undeploy and redeploy.
        Log    Replacing AIM service ${service_id} (status ${existing}[status][status], pinned profile '${profile_pinned}')    WARN
        Undeploy AIM            ${service_id}           ${namespace}            expected_status=any
        Wait for AIM workload to reach state    Deleted    timeout=60
    END

    # No usable service, deploy fresh and wait
    AIM is deployed
    Wait for the AIM once per suite    ${TEST_AIM_ID}
    The project keeps its GPUs for a deployment the suite reuses    ${TEST_AIM_ID}    ${namespace}

Wait for the AIM once per suite
    [Documentation]    Waits for the AIM to be Running, but never pays the deploy timeout twice for the
    ...    same AIM within a suite. The tests of a suite share one AIM, so one that never comes up is found
    ...    again by every later test; each would wait out the full timeout, and a suite of such tests outlives
    ...    the run's time bound and loses its results. A later test fails at once with the first wait's reason.
    ...    Every such failure names the model as a shared prerequisite, so the nightly report can show the one
    ...    model that did not start, with the tests it blocked, instead of a regression per test.
    ...    A wait that ended because aiwb-api itself kept failing says nothing about the AIM, and that
    ...    outage is usually over by the next test, so it is not remembered: the next test waits again.
    [Arguments]    ${service_id}
    VAR    ${prerequisite}    Shared prerequisite 'AIM ${TEST_AIM_NAME}' is unavailable
    ${earlier}=    Earlier Wait Failure For AIM    ${service_id}
    IF    $earlier
        Fail    ${prerequisite}: AIM ${service_id} did not reach Running earlier in this suite, not waiting again: ${earlier}
    END
    TRY
        Wait for AIM workload to be running
    EXCEPT    AS    ${message}
        IF    not $message.startswith($AIWB_API_UNREACHABLE)
            Remember Failed AIM Wait    ${service_id}    ${message}
        END
        Fail    ${prerequisite}: ${message}
    END

AIM deployment is recreated with custom deployment name and running
    [Documentation]    Recreates the current AIM deployment with an explicit display name
    ...    provided by the user and waits for Running. Any existing service for the same
    ...    model is undeployed first so the active deployment reflects that name.
    ...    Requires: TEST_AIM_NAME
    ...    Sets: TEST_AIM_ID, TEST_AIM_DEPLOY_DISPLAY_NAME
    [Arguments]    ${display_name}
    An AIM exists in system
    ${namespace}=           Get Project Namespace
    ${existing}=            Find Existing AIM Service    ${namespace}    ${TEST_AIM_NAME}
    IF    $existing != $None
        ${service_id}=          Get From Dictionary     ${existing}             id
        VAR    ${TEST_AIM_ID}    ${service_id}    scope=TEST
        Undeploy AIM            ${service_id}           ${namespace}            expected_status=any
        Wait for AIM workload to reach state    Deleted    timeout=120
    END
    ${deploy_data}=         Valid AIM deploy data is prepared
    Set To Dictionary       ${deploy_data}             displayName=${display_name}
    ${response}=            Deploy AIM                 ${TEST_AIM_NAME}         ${deploy_data}    ${namespace}    expected_status=202
    VAR    ${json}    ${response.json()}
    ${service_id}=          Get From Dictionary        ${json}                  id
    VAR    ${TEST_AIM_ID}    ${service_id}    scope=TEST
    AIM deployment is recorded as created by this suite    ${service_id}    ${namespace}
    VAR    ${TEST_AIM_DEPLOY_DISPLAY_NAME}    ${display_name}    scope=TEST
    Wait for AIM workload to be running

AIM deployment without custom deployment name is running
    [Documentation]    Ensures the current AIM is deployed without an explicit custom deployment
    ...    name and is Running. A Running deployment made with no options is reused, so tests that
    ...    only look at it share one cold start; one with a custom name, or one another test scaled
    ...    or gave adapters, is replaced (see "The unnamed AIM deployment is reused or deployed fresh").
    ...    Requires: TEST_AIM_NAME
    ...    Sets: TEST_AIM_ID, TEST_AIM_DEPLOY_DISPLAY_NAME
    An AIM exists in system
    VAR    ${TEST_AIM_DEPLOY_DISPLAY_NAME}    ${EMPTY}    scope=TEST
    The unnamed AIM deployment is reused or deployed fresh
    ${namespace}=    Get Project Namespace
    The project keeps its GPUs for a deployment the suite reuses    ${TEST_AIM_ID}    ${namespace}

Any CPU-served AIM is deployed and running
    [Documentation]    Like `An AIM served on CPU/EPYC is deployed and running`, but accepts any Ready
    ...    CPU profile, for scenarios that do not exercise the metrics collector. Sets:
    ...    TEST_AIM_ID, TEST_AIM_PROFILE_NAME.
    An AIM exists in system    profile_requirement=any-cpu
    AIM is deployed and running

The project has a small CPU-only quota available
    [Documentation]    Reserves a CPU footprint sized for one small CPU-served model, small enough to
    ...    fit the headroom a quota donor lends in the nightly.
    # Quota other scenarios still hold (their shared project keeps it until suite teardown) must
    # not decide whether this one is admitted, so the donor is asked for this footprint now.
    Free Quota Headroom For Run    ${QUOTA_HEADROOM_PROJECT}    ${CPU_CHAT_QUOTA_CPU_MILLICORES}    ${CPU_CHAT_QUOTA_MEMORY_BYTES}    ${CPU_CHAT_QUOTA_EPHEMERAL_BYTES}    ${CPU_ONLY_GPU_COUNT}    force=${True}
    project quota is set to
    ...    gpu_count=${CPU_ONLY_GPU_COUNT}
    ...    cpu_milli_cores=${CPU_CHAT_QUOTA_CPU_MILLICORES}
    ...    memory_bytes=${CPU_CHAT_QUOTA_MEMORY_BYTES}
    ...    ephemeral_storage_bytes=${CPU_CHAT_QUOTA_EPHEMERAL_BYTES}

An AIM served on CPU/EPYC is deployed and running
    [Documentation]    Selects the smallest AIM with a CPU/EPYC profile (allowing HF-approval-gated
    ...    families, since a CPU cluster's only servable model is often gated), pins that profile in
    ...    the deploy request, then deploys it and waits for Running. Requires an HF token in the
    ...    project (run `A HuggingFace token is available for AIM deployment` first). Sets:
    ...    TEST_AIM_ID, TEST_AIM_PROFILE_NAME.
    An AIM exists in system    profile_requirement=cpu
    AIM is deployed and running

Undeploy AIM request is sent
    [Documentation]    Sends request to undeploy an AIM.
    ...    Requires: TEST_AIM_ID
    ...    Sets: TEST_RESPONSE
    ${namespace}=           Get Project Namespace
    ${response}=            Undeploy AIM            ${TEST_AIM_ID}                      ${namespace}            expected_status=any
    Set Test Variable       ${TEST_RESPONSE}             ${response}

AIM is undeployed
    [Documentation]    Undeploys the currently running AIM and verifies the 204 response.
    ...    Lives in the AIM business-logic layer so any AIM scenario can use it as a
    ...    Given/When precondition without depending on the API-keys resource.
    ...    Requires: TEST_AIM_ID
    Undeploy AIM request is sent
    Response status should be 204

List AIMs request is sent
    [Documentation]    Sends request to list AIMs.
    ...    Sets: TEST_RESPONSE
    ${response}=            List AIMs               expected_status=any
    Set Test Variable       ${TEST_RESPONSE}             ${response}

List AIMs request is sent with status filter
    [Documentation]    Sends request to list AIMs filtered by a single status.
    ...    Args:
    ...    status_filter (str): AIM status value (for example: Ready)
    ...    Sets: TEST_RESPONSE
    [Arguments]             ${status_filter}
    ${response}=            List AIMs               expected_status=any    status_filter=${status_filter}
    VAR    ${TEST_RESPONSE}    ${response}    scope=TEST

List AIMs request is sent filtered by accelerator type
    [Documentation]    Sends request to list AIMs filtered by accelerator type.
    ...    Args:
    ...    accelerator_type (str): cpu or gpu
    ...    Sets: TEST_RESPONSE
    [Arguments]             ${accelerator_type}
    ${response}=            List AIMs               expected_status=any    accelerator_type=${accelerator_type}
    VAR    ${TEST_RESPONSE}    ${response}    scope=TEST

Each AIM in the catalog should expose accelerator metadata
    [Documentation]    Verifies that every AIM in the cluster catalog payload
    ...    carries a ``status`` dict that includes the ``discoveredProfiles``
    ...    key. The value may be ``null`` (engine has not yet populated it) or
    ...    an object; this keyword asserts the contract (the field's presence
    ...    on ``status``), not its content.
    VAR    ${json}    ${TEST_RESPONSE.json()}
    Dictionary Should Contain Key                   ${json}                 data                    msg=Response should contain 'data' field
    VAR    ${aims_list}    ${json['data']}
    Should Be True          isinstance($aims_list, list)                    msg=Expected 'data' field to be a list
    FOR    ${aim}    IN    @{aims_list}
        Dictionary Should Contain Key               ${aim}                  status                  msg=AIM should expose status field
        ${aim_status}=          Get From Dictionary     ${aim}                  status
        Should Be True          isinstance($aim_status, dict)                msg=AIM status field should be an object
        Dictionary Should Contain Key               ${aim_status}           discoveredProfiles      msg=AIM status should expose discoveredProfiles field
    END

Every returned AIM should have accelerator type
    [Documentation]    Verifies that every AIM in the filtered catalog response has
    ...    at least one entry in ``status.discoveredProfiles.byHardware[]`` whose
    ...    ``acceleratorType`` equals the expected value. The response may be
    ...    empty when no AIMs of that family are installed in the target cluster
    ...    — that's a valid outcome and is treated as a pass.
    [Arguments]             ${expected_accelerator_type}
    VAR    ${json}    ${TEST_RESPONSE.json()}
    Dictionary Should Contain Key                   ${json}                 data                    msg=Response should contain 'data' field
    VAR    ${aims_list}    ${json['data']}
    Should Be True          isinstance($aims_list, list)                    msg=Expected 'data' field to be a list
    FOR    ${aim}    IN    @{aims_list}
        ${by_hardware}=         Get By Hardware From AIM    ${aim}
        VAR    ${match_found}    ${False}
        FOR    ${entry}    IN    @{by_hardware}
            ${entry_type}=          Get From Dictionary     ${entry}                acceleratorType                    default=${None}
            IF    "${entry_type}" == "${expected_accelerator_type}"
                VAR    ${match_found}    ${True}
                BREAK
            END
        END
        Should Be True          ${match_found}      msg=Filtered AIM has no byHardware entry with acceleratorType ${expected_accelerator_type}; byHardware=${by_hardware}
    END

Every returned AIM should have one of the accelerator types
    [Documentation]    Verifies that every AIM in the filtered catalog response has
    ...    at least one entry in ``status.discoveredProfiles.byHardware[]`` whose
    ...    ``acceleratorType`` matches one of the expected values. Used by the
    ...    multi-value filter scenario.
    [Arguments]             @{expected_accelerator_types}
    VAR    ${json}    ${TEST_RESPONSE.json()}
    Dictionary Should Contain Key                   ${json}                 data                    msg=Response should contain 'data' field
    VAR    ${aims_list}    ${json['data']}
    Should Be True          isinstance($aims_list, list)                    msg=Expected 'data' field to be a list
    FOR    ${aim}    IN    @{aims_list}
        ${by_hardware}=         Get By Hardware From AIM    ${aim}
        VAR    ${match_found}    ${False}
        FOR    ${entry}    IN    @{by_hardware}
            ${entry_type}=          Get From Dictionary     ${entry}                acceleratorType                    default=${None}
            ${is_match}=            Evaluate                $entry_type in $expected_accelerator_types
            IF    ${is_match}
                VAR    ${match_found}    ${True}
                BREAK
            END
        END
        Should Be True          ${match_found}      msg=Filtered AIM has no byHardware entry matching ${expected_accelerator_types}; byHardware=${by_hardware}
    END

Get By Hardware From AIM
    [Documentation]    Returns ``status.discoveredProfiles.byHardware`` from an AIM
    ...    payload as a list. Returns an empty list when ``discoveredProfiles`` is
    ...    null or absent, or when ``byHardware`` is missing.
    [Arguments]             ${aim}
    ${aim_status}=          Get From Dictionary     ${aim}                  status                  default=${None}
    IF    $aim_status is None
        RETURN    @{EMPTY}
    END
    ${discovered}=          Get From Dictionary     ${aim_status}           discoveredProfiles      default=${None}
    IF    $discovered is None
        RETURN    @{EMPTY}
    END
    ${by_hardware}=         Get From Dictionary     ${discovered}           byHardware              default=@{EMPTY}
    RETURN    ${by_hardware}

List AIMs request is sent filtered by accelerator types
    [Documentation]    Sends request to list AIMs filtered by multiple accelerator
    ...    types (repeating ``acceleratorType`` query param). Accepts a Robot list
    ...    of values; the API resource forwards them as repeating params.
    ...    Sets: TEST_RESPONSE
    [Arguments]             @{accelerator_types}
    ${response}=            List AIMs               expected_status=any    accelerator_type=${accelerator_types}
    VAR    ${TEST_RESPONSE}    ${response}    scope=TEST

Get AIM request is sent
    [Documentation]    Sends request to get a specific AIM.
    ...    Requires: TEST_AIM_NAME
    ...    Sets: TEST_RESPONSE
    ${response}=            Get AIM                 ${TEST_AIM_NAME}                       expected_status=any
    Set Test Variable       ${TEST_RESPONSE}             ${response}

Resolve Cluster Model aimId
    [Documentation]    Read status.aimId for an AIMClusterModel CR. The cluster
    ...    profile endpoint filters by spec.aimId, which is typically not equal
    ...    to the resource name (e.g. resource `meta-llama-3-8b` vs aimId
    ...    `meta-llama/Meta-Llama-3-8B-Instruct`). Fails when the controller
    ...    has not yet populated status.aimId — profile listing cannot proceed
    ...    until reconciliation completes.
    [Arguments]    ${resource_name}
    ${response}=    Get AIM    ${resource_name}    expected_status=200
    ${status}=    Get From Dictionary    ${response.json()}    status
    ${aim_id}=    Get From Dictionary    ${status}    aimId    default=${None}
    Should Not Be Equal    ${aim_id}    ${None}
    ...    msg=AIMClusterModel ${resource_name} has no status.aimId yet — engine has not reconciled
    RETURN    ${aim_id}

Response should contain AIM list
    [Documentation]    Verifies response contains a list of AIMs
    ${json}=                Set Variable            ${TEST_RESPONSE.json()}
    Dictionary Should Contain Key                   ${json}                 data                    msg=Response should contain 'data' field
    ${aims_list}=           Set Variable            ${json['data']}
    Should Be True          isinstance($aims_list, list)                    msg=Expected 'data' field to be a list
    ${count}=               Get Length              ${aims_list}
    Should Be True          ${count} >= 0

AIMs in list should have required fields
    [Documentation]    Verifies that AIMs in the list have all required fields
    ${json}=                Set Variable            ${TEST_RESPONSE.json()}
    Dictionary Should Contain Key                   ${json}                 data                    msg=Response should contain 'data' field
    ${aims_list}=           Set Variable            ${json['data']}
    Should Be True          isinstance($aims_list, list)                    msg=Expected 'data' field to be a list
    ${count}=               Get Length              ${aims_list}
    Should Be True          ${count} > 0            msg=AIM list should not be empty

    # Verify first AIM has required fields (AIWB uses K8s CRD structure)
    ${first_aim}=           Get From List           ${aims_list}            0
    Dictionary Should Contain Key                   ${first_aim}            metadata                msg=AIM should have metadata field
    Dictionary Should Contain Key                   ${first_aim}            spec                    msg=AIM should have spec field
    Dictionary Should Contain Key                   ${first_aim}            status                  msg=AIM should have status field

Response should contain at least ${expected} AIMs
    [Documentation]    Verifies response contains at least the expected number of AIMs
    ${json}=                Set Variable            ${TEST_RESPONSE.json()}
    Dictionary Should Contain Key                   ${json}                 data                    msg=Response should contain 'data' field
    ${aims_list}=           Set Variable            ${json['data']}
    ${count}=               Get Length              ${aims_list}
    Should Be True          ${count} >= ${expected}                         msg=Expected at least ${expected} AIMs, got ${count}

AIMs in list should all have status
    [Documentation]    Verifies every AIM in response has status.status equal to expected_status.
    [Arguments]             ${expected_status}
    VAR    ${json}    ${TEST_RESPONSE.json()}
    Dictionary Should Contain Key                   ${json}                 data                    msg=Response should contain 'data' field
    VAR    ${aims_list}    ${json['data']}
    Should Be True          isinstance($aims_list, list)                    msg=Expected 'data' field to be a list

    FOR    ${aim}    IN    @{aims_list}
        Dictionary Should Contain Key               ${aim}                  status                  msg=AIM should have status field
        ${status_dict}=         Get From Dictionary     ${aim}                  status
        Dictionary Should Contain Key               ${status_dict}          status                  msg=AIM status should have status value
        ${aim_status}=          Get From Dictionary     ${status_dict}          status
        Should Be Equal         ${aim_status}           ${expected_status}      msg=Filtered list contains AIM with status ${aim_status} instead of ${expected_status}
    END

AIM should have active workload deployment
    [Documentation]    Verifies that the AIM has an active AIMService deployment
    [Arguments]             ${resource_name}=${TEST_AIM_NAME}
    ${namespace}=           Get Project Namespace
    ${response}=            List AIM Services       ${namespace}            expected_status=200
    ${services_data}=       Set Variable            ${response.json()}
    ${services_list}=       Set Variable            ${services_data['data']}

    # Find service for this AIM model
    ${found_service}=       Set Variable            ${None}
    FOR    ${service}    IN    @{services_list}
        ${model}=               Get From Dictionary     ${service['spec']}      model
        ${model_name}=          Get From Dictionary     ${model}                name
        IF    "${model_name}" == "${resource_name}"
            ${found_service}=       Set Variable            ${service}
            BREAK
        END
    END
    Should Not Be Equal     ${found_service}        ${None}                 msg=No active AIMService found for AIM ${resource_name}

AIM should not have active workload deployment
    [Documentation]    Verifies that the AIM does not have an active AIMService deployment.
    ...    Undeploy is asynchronous and the agent can briefly re-publish an auto-discovered
    ...    AIMService for a workload it is still tearing down, so poll for the steady state
    ...    rather than reading the list once.
    [Arguments]             ${resource_name}=${TEST_AIM_ID}
    Wait Until Keyword Succeeds    2 min    5 sec
    ...    No active AIMService for AIM    ${resource_name}

No active AIMService for AIM
    [Documentation]    Single check that the undeployed workload's own AIMService is gone — for polling.
    ...
    ...    Queries the AIMService by its own id (the deploy response id, held in TEST_AIM_ID) rather
    ...    than scanning the deployment list. Several tests in this suite deploy the same catalog
    ...    model, so a list scan risks matching another test's surviving service — and the list is
    ...    paginated, so the target could sit off the first page and read as absent. A direct by-id
    ...    lookup returning 404 is unambiguous and page-count independent.
    [Arguments]             ${resource_name}=${TEST_AIM_ID}
    ${response}=            Get AIM Service By ID    ${resource_name}    expected_status=any
    Should Be Equal As Integers    ${response.status_code}    404
    ...    msg=Undeployed workload ${resource_name} still has an AIMService (HTTP ${response.status_code})

Find Existing AIM Service
    [Documentation]    Finds an existing AIM service for a given model in a namespace.
    ...    Returns the service dictionary if found, ${None} otherwise. Pages through the whole list:
    ...    a match missed on a later page would read as absent and deploy a second AIM for the model.
    [Arguments]             ${namespace}            ${model_resource_name}
    VAR    ${page}    ${1}
    VAR    ${seen}    ${0}
    WHILE    $True    limit=50
        ${services_response}=   List AIM Services       ${namespace}            expected_status=200
        ...                     page=${page}            page_size=100
        VAR    ${body}    ${services_response.json()}
        VAR    ${services_list}    ${body}[data]
        FOR    ${service}    IN    @{services_list}
            ${model}=               Get From Dictionary     ${service['spec']}      model
            ${model_name}=          Get From Dictionary     ${model}                name
            IF    "${model_name}" == "${model_resource_name}"
                RETURN                  ${service}
            END
        END
        ${page_count}=    Get Length    ${services_list}
        ${seen}=    Evaluate    ${seen} + ${page_count}
        ${total}=    Evaluate    $body.get('pagination', {}).get('total', 0)
        IF    ${page_count} == 0 or ${seen} >= ${total}
            BREAK
        END
        ${page}=    Evaluate    ${page} + 1
    END
    RETURN                  ${None}

Get AIM Service By ID
    [Documentation]    Helper to get AIMService by ID using the current project namespace
    [Arguments]             ${service_id}           ${expected_status}=any    ${params}=${None}
    ${namespace}=           Get Project Namespace
    ${response}=            Get AIM Service         ${service_id}           ${namespace}            expected_status=${expected_status}
    RETURN                  ${response}

AIM workload should exist in database
    [Documentation]    Verifies the deployed AIM service exists
    Variable Should Exist                           ${TEST_AIM_ID}                         msg=TEST_AIM_ID is not set
    ${response}=            Get AIM Service By ID    ${TEST_AIM_ID}                         expected_status=200
    Should Not Be Empty     ${response.json()}

Wait for AIM workload to reach state
    [Documentation]    Waits for the AIM workload to reach the specified status
    ...    Polls the workload status every 5 seconds for up to 20 minutes
    ...    Gateway errors (502/503/504) are tolerated as transient control-plane blips and
    ...    retried. So is an HTTP 500: aiwb-api answers 500 when its own call to the Kubernetes
    ...    API drops (connection reset), which the next poll rides out. Both count towards one
    ...    cap, max_transient_errors back to back, so an outage or an API bug that repeats on
    ...    every poll still fails within about a minute instead of after the full timeout.
    [Arguments]             ${target_state}         ${timeout}=1200         ${interval}=5
    ...                     ${max_transient_errors}=12
    Variable Should Exist                           ${TEST_AIM_ID}                         msg=TEST_AIM_ID is not set
    ${start_time}=          Evaluate                time.time()             modules=time
    ${end_time}=            Evaluate                ${start_time} + ${timeout}
    VAR    ${gateway_errors}=               ${0}
    VAR    ${server_errors}=                ${0}
    VAR    ${consecutive_transient_errors}=    ${0}
    VAR    ${last_observation}=             no response received yet

    WHILE    True
        # Small delay before checking to prevent overwhelming the API
        Sleep                   ${interval}s

        # Checked at the top so an expired deadline never buys another poll.
        ${now}=                 Evaluate                time.time()             modules=time
        # A deadline that runs out while aiwb-api is still failing says nothing about the AIM, so
        # it ends as an outage, like the cap below, and is not held against the AIM.
        IF    ${now} >= ${end_time} and ${consecutive_transient_errors} > 0
            Fail    ${AIWB_API_UNREACHABLE}: still failing (${consecutive_transient_errors} polls in a row) when the wait for AIM workload ${TEST_AIM_ID} to reach ${target_state} status timed out. Last observation: ${last_observation}
        END
        IF    ${now} >= ${end_time}
            Fail    Timeout waiting for AIM workload to reach ${target_state} status. Last observation: ${last_observation}. Gateway errors tolerated: ${gateway_errors}. Server errors tolerated: ${server_errors}
        END

        # Force session recreation to avoid connection pool issues
        Set Suite Variable      ${API_SESSION}          ${None}
        Create api session    aiwb

        # For Deleted state, accept 404 as success (resource is gone)
        ${response}=            Get AIM Service By ID    ${TEST_AIM_ID}                         expected_status=any

        # If waiting for Deleted and got 404, the resource is gone - success!
        IF    $target_state == "Deleted" and ${response.status_code} == 404
            Log    AIM workload ${TEST_AIM_ID} successfully deleted (404)    INFO
            Report tolerated gateway errors    ${gateway_errors}    ${server_errors}
            RETURN
        END

        # If got 404 but not waiting for Deleted, that's an error
        IF    ${response.status_code} == 404
            Fail    AIM workload ${TEST_AIM_ID} was deleted unexpectedly
        END

        # Tolerate control-plane blips: while the aiwb-api pod restarts or rolls, Envoy
        # answers with a plain-text "upstream connect error ..." body that is not JSON, so
        # parsing it would abort a run whose workload is progressing normally. A 500 is the
        # API itself raising, which one dropped Kubernetes API call inside aiwb-api also
        # causes. Only an unbroken run of these errors ends the wait, so a backend that stays
        # unreachable, or an API bug that repeats on every poll, still fails fast instead of
        # masquerading as a slow deploy, while interleaved blips of either kind are ridden out.
        IF    ${response.status_code} in [500, 502, 503, 504]
            ${body}=    Evaluate    $response.text[:500]
            IF    ${response.status_code} == 500
                VAR    ${server_errors}=    ${server_errors + 1}
            ELSE
                VAR    ${gateway_errors}=    ${gateway_errors + 1}
            END
            VAR    ${consecutive_transient_errors}=    ${consecutive_transient_errors + 1}
            VAR    ${last_observation}=    HTTP ${response.status_code} from aiwb-api: ${body}
            IF    ${consecutive_transient_errors} >= ${max_transient_errors}
                Fail    ${AIWB_API_UNREACHABLE}: failed ${consecutive_transient_errors} polls in a row while waiting for AIM workload ${TEST_AIM_ID} to reach ${target_state} status (last: HTTP ${response.status_code}). Body: ${body}
            END
            Log    Transient HTTP ${response.status_code} from aiwb-api while polling AIM status, retrying (${consecutive_transient_errors}/${max_transient_errors} consecutive, ${gateway_errors} gateway and ${server_errors} HTTP 500 total). Body: ${body}    WARN
            CONTINUE
        END

        # Any parseable response means the backend is back - only unbroken runs of errors
        # indicate an outage.
        VAR    ${consecutive_transient_errors}=    ${0}

        # Every remaining error status is a real failure. Report it with its status and body
        # instead of falling through to a .json() that raises JSONDecodeError on a plain-text
        # error page.
        IF    ${response.status_code} >= 400
            ${body}=    Evaluate    $response.text[:500]
            Fail    aiwb-api returned HTTP ${response.status_code} while waiting for AIM workload ${TEST_AIM_ID} to reach ${target_state} status. Body: ${body}
        END

        ${json}=                Set Variable            ${response.json()}
        ${status_dict}=         Get From Dictionary     ${json}                 status
        ${status}=              Get From Dictionary     ${status_dict}          status
        VAR    ${last_observation}=    status '${status}'
        Log    DEBUG: status='${status}', target='${target_state}', status_dict='${status_dict}'    level=INFO

        # Check if workload reached target state
        IF    $status == $target_state
            Report tolerated gateway errors    ${gateway_errors}    ${server_errors}
            RETURN
        END

        # Check if workload failed
        IF    $status == "Failed" or $status == "Degraded"
            Fail                    AIM workload ${TEST_AIM_ID} failed to start. Status: ${status}
        END

        # Fail fast on terminal pod states (broken image / crash-loop). The AIMService
        # status can sit at Pending/Deploying while the pod is in ImagePullBackOff, so
        # without this a missing image would wait out the full timeout.
        IF    $target_state != "Deleted"
            ${meta}=    Get From Dictionary    ${json}    metadata
            ${aim_name}=    Get From Dictionary    ${meta}    name
            ${aim_ns}=    Get From Dictionary    ${meta}    namespace
            AIM pods should not be in a terminal image or crash state    ${aim_name}    ${aim_ns}
            AIM Model Download Should Not Be Stuck    ${aim_name}    ${aim_ns}
        END
    END

Report tolerated gateway errors
    [Documentation]    Surfaces swallowed gateway errors on an otherwise green wait, so a run
    ...    that rode out a flapping backend is distinguishable from a clean one without
    ...    digging through the log.
    [Arguments]    ${gateway_errors}    ${server_errors}=${0}
    IF    ${gateway_errors} > 0 or ${server_errors} > 0
        Log    AIM status poll succeeded after tolerating ${gateway_errors} gateway error(s) and ${server_errors} HTTP 500(s) from aiwb-api    WARN
    END

AIM pods should not be in a terminal image or crash state
    [Documentation]    Fail fast when the AIM's pods are stuck in a terminal image or
    ...    crash state (ImagePullBackOff, ErrImagePull, InvalidImageName,
    ...    CrashLoopBackOff, CreateContainerConfigError) so a broken image fails the
    ...    test in seconds instead of waiting out the full deploy timeout. Pods of a
    ...    superseded ReplicaSet are ignored — see the library keyword for why.
    ...    Best-effort, degrading two different ways. Pods unlistable: the check is
    ...    skipped entirely. ReplicaSets unlistable: the check narrows — pods with no
    ...    ReplicaSet owner are still judged and can still fail it, since nothing can
    ...    supersede them, while owned pods are passed over. A degraded run never
    ...    invents a failure, but a missing fail-fast means "could not tell", not
    ...    "pods are healthy". Both cases are logged at DEBUG level.
    [Arguments]    ${name}    ${namespace}
    AIM Pods Should Not Be In A Terminal State    ${name}    ${namespace}

Wait for AIM workload to be running
    [Documentation]    Waits for the AIM workload to reach Running status. Every caller goes through here, so
    ...    the run-wide budget is applied once: after one wait has timed out, the cause is usually the
    ...    cluster (no free GPU), and later waits get a short grace period instead of the full timeout.
    ${budget}=    Running Wait Budget
    TRY
        Wait for AIM workload to reach state    Running    timeout=${budget}
    EXCEPT    AS    ${message}
        Record Running Wait Failure    ${message}
        Fail    ${message}
    END

Deployed AIM reaches ${state} state
    [Documentation]    Waits for the deployed AIM workload to reach the specified state
    ...    Example: Deployed AIM reaches Running state
    ...    Running goes through the shared Running waiter so it honors the run-wide budget.
    IF    $state == "Running"
        Wait for AIM workload to be running
    ELSE
        Wait for AIM workload to reach state            ${state}
    END

AIM workload should be accessible externally
    [Documentation]    Verifies the AIM workload is running, has external_host, and the endpoint is accessible.
    ...    External AIM endpoints require an AIMS API key (not OIDC token).
    ...    Creates an API key, assigns it to the AIM model, then uses it for authentication.
    Variable Should Exist                           ${TEST_AIM_ID}                         msg=TEST_AIM_ID is not set
    ${response}=            Get AIM Service By ID    ${TEST_AIM_ID}                         expected_status=200
    ${json}=                Set Variable            ${response.json()}

    # Verify workload status is Running
    Dictionary Should Contain Key                   ${json}                 status                  msg=Workload should have status field
    ${status_dict}=         Get From Dictionary     ${json}                 status
    ${status}=              Get From Dictionary     ${status_dict}          status
    Should Be Equal         ${status}               Running                 msg=Workload must be in Running state before testing external endpoint. Current status: ${status}

    # Verify external endpoint exists (AIWB uses endpoints.external)
    Dictionary Should Contain Key                   ${json}                 endpoints               msg=Workload should have endpoints field
    ${endpoints}=           Get From Dictionary     ${json}                 endpoints
    Should Not Be Equal     ${endpoints}            ${None}                 msg=Workload endpoints should not be None
    Dictionary Should Contain Key                   ${endpoints}            external                msg=Endpoints should contain external
    ${external_host}=       Get From Dictionary     ${endpoints}            external
    Should Not Be Empty     ${external_host}        msg=external endpoint should not be empty

    # External AIM endpoints require an AIMS API key for authentication
    # Initialize TEST_API_KEYS as a proper list (api_keys.resource tracks created keys for cleanup)
    @{api_keys_list}=    Create List
    Set Test Variable    ${TEST_API_KEYS}    ${api_keys_list}
    Api key exists for user
    Api key is assigned to AIMS model
    Key assignment should succeed
    Api key binding should take effect    host=${external_host}
    ${models}=              List models from external endpoint              ${external_host}        ${TEST_AIM_ID}    ${TEST_API_KEY_VALUE}
    Should Be True          isinstance($models, list)                       msg=Models data should be a list
    ${model_count}=         Get Length              ${models}
    Should Be True          ${model_count} > 0      msg=Endpoint should return at least one model
    RETURN                  ${models}

External endpoint should return available models
    [Documentation]    Verifies that the external endpoint returns available models.
    ...    Re-fetches the model list from the external endpoint to avoid shared state.
    ...    Uses the AIMS API key (TEST_API_KEY_VALUE) set by the preceding accessibility check.
    Variable Should Exist                           ${TEST_AIM_ID}          msg=TEST_AIM_ID is not set
    Variable Should Exist                           ${TEST_API_KEY_VALUE}   msg=TEST_API_KEY_VALUE is not set (call AIM workload should be accessible externally first)
    ${response}=            Get AIM Service By ID    ${TEST_AIM_ID}         expected_status=200
    ${json}=                Set Variable            ${response.json()}
    ${endpoints}=           Get From Dictionary     ${json}                 endpoints
    ${external_host}=       Get From Dictionary     ${endpoints}            external
    ${models}=              List models from external endpoint              ${external_host}        ${TEST_AIM_ID}    ${TEST_API_KEY_VALUE}
    Should Be True          isinstance($models, list)                       msg=Models should be a list
    ${model_count}=         Get Length              ${models}
    Should Be True          ${model_count} > 0      msg=Should have at least one model available

Response should contain workload ID
    [Documentation]    Verifies response contains workload ID and extracts TEST_AIM_ID.
    ...    Sets TEST_AIM_ID from the response so subsequent keywords can reference the workload.
    ${json}=                Set Variable            ${TEST_RESPONSE.json()}
    Dictionary Should Contain Key                   ${json}                 id
    ${workload_id}=         Get From Dictionary     ${json}                 id
    Set Test Variable       ${TEST_AIM_ID}                         ${workload_id}
    RETURN                  ${workload_id}

Deployed workload should be removed
    [Documentation]    Verifies the deployed workload is removed from database and reaches Deleted status
    Variable Should Exist                           ${TEST_AIM_ID}                         msg=TEST_AIM_ID is not set

    # Wait for workload to reach Deleted state or be removed (up to 60 seconds)
    Wait for AIM workload to reach state            Deleted                 timeout=60

    # Verify final state - workload should either be not found (404) or have Deleted status
    ${response}=            Get AIM Service By ID    ${TEST_AIM_ID}                         expected_status=any
    IF    ${response.status_code} == 404
        RETURN
    ELSE IF    ${response.status_code} == 200
        ${json}=                Set Variable            ${response.json()}
        ${status_dict}=         Get From Dictionary     ${json}                 status
        ${status}=              Get From Dictionary     ${status_dict}          status
        Should Be Equal         ${status}               Deleted                 msg=Workload should have Deleted status
    ELSE
        Fail                    Unexpected status code: ${response.status_code}
    END

Response should contain AIM details
    [Documentation]    Verifies response contains AIM details (AIWB K8s CRD structure)
    ${json}=                Set Variable            ${TEST_RESPONSE.json()}
    Dictionary Should Contain Key                   ${json}                 metadata
    Dictionary Should Contain Key                   ${json}                 spec
    Dictionary Should Contain Key                   ${json}                 status

Cleanup AIM After Test
    [Documentation]    Teardown keyword to cleanup deployed AIMServices
    ...
    ...    Note: This keyword performs best-effort undeployment. We rely on namespace/project
    ...    deletion CASCADE behavior which automatically deletes all associated AIMServices.
    TRY
        ${project_id_value}=    Get Variable Value      ${TEST_PROJECT_ID}                              ${None}
        ${service_id_value}=    Get Variable Value      ${TEST_AIM_ID}                      ${None}

        IF    $project_id_value is not None and $service_id_value is not None
            ${namespace}=           Get Project Namespace
            TRY
                ${response}=            Undeploy AIM            ${TEST_AIM_ID}                      ${namespace}            expected_status=any
                Log                     Undeploy request sent for AIMService ${TEST_AIM_ID}          DEBUG
            EXCEPT
                Log                     Failed to undeploy AIMService ${TEST_AIM_ID} (may already be deleted)                    DEBUG
            END
            Log                     AIM undeploy request completed. Namespace deletion will cascade cleanup.     INFO
        END
    EXCEPT
        # Ignore any cleanup errors
        Log                     Cleanup completed with warnings (expected)                      DEBUG
    END

Logs are requested from AIM workload
    [Documentation]    Requests logs from the deployed AIM workload via the
    ...    polymorphic AIWB workloads logs endpoint.
    Variable Should Exist                           ${TEST_AIM_ID}                         msg=TEST_AIM_ID is not set
    ${namespace}=           Get Project Namespace
    # Logs endpoint requires start/end timestamps - use last hour
    ${end_time}=            Get Current Date        result_format=%Y-%m-%dT%H:%M:%SZ
    ${start_time}=          Get Current Date        increment=-1 hour       result_format=%Y-%m-%dT%H:%M:%SZ
    ${params}=              Create Dictionary       start=${start_time}     end=${end_time}          limit=50    direction=forward
    ${response}=            Get AIWB workload logs       ${TEST_AIM_ID}          ${namespace}             params=${params}    expected_status=any
    Set Test Variable       ${TEST_RESPONSE}             ${response}

Response should contain log entries
    [Documentation]    Verifies that the response contains valid log entries with proper structure
    ${json}=                Set Variable            ${TEST_RESPONSE.json()}

    # Verify response structure
    Dictionary Should Contain Key                   ${json}                 data                    msg=Response should contain data field
    Dictionary Should Contain Key                   ${json}                 pagination              msg=Response should contain pagination field

    # Verify data is a list
    ${logs}=                Get From Dictionary     ${json}                 data
    Should Be True          isinstance($logs, list)                         msg=Data should be a list

    # Verify pagination metadata
    ${pagination}=          Get From Dictionary     ${json}                 pagination
    Dictionary Should Contain Key                   ${pagination}           totalReturned          msg=Pagination should have totalReturned
    Dictionary Should Contain Key                   ${pagination}           hasMore                msg=Pagination should have hasMore

    # If there are logs, verify their structure
    ${logs_count}=          Get Length              ${logs}
    IF    ${logs_count} > 0
        ${first_log}=           Get From List           ${logs}                 0
        Dictionary Should Contain Key                   ${first_log}            timestamp               msg=Log entry should have timestamp
        Dictionary Should Contain Key                   ${first_log}            level                   msg=Log entry should have level
        Dictionary Should Contain Key                   ${first_log}            message                 msg=Log entry should have message
    END

Workload details are requested
    [Documentation]    Requests detailed information about the deployed AIM service
    Variable Should Exist                           ${TEST_AIM_ID}                         msg=TEST_AIM_ID is not set
    ${response}=            Get AIM Service By ID    ${TEST_AIM_ID}                         expected_status=200
    Set Test Variable       ${TEST_RESPONSE}             ${response}

AIM workload detail endpoint should be complete
    [Documentation]    Verifies that AIM service detail endpoint contains all required fields
    ${json}=                Set Variable            ${TEST_RESPONSE.json()}

    # Core AIMService fields
    Dictionary Should Contain Key                   ${json}                 id                      msg=Service should have id
    Dictionary Should Contain Key                   ${json}                 statusValue            msg=Service should have statusValue

    # Metadata (contains name, namespace, labels, etc.)
    Dictionary Should Contain Key                   ${json}                 metadata                msg=Service should have metadata
    ${metadata}=            Get From Dictionary     ${json}                 metadata
    Dictionary Should Contain Key                   ${metadata}             name                    msg=Metadata should have name
    Dictionary Should Contain Key                   ${metadata}             namespace               msg=Metadata should have namespace

    # Endpoints
    Dictionary Should Contain Key                   ${json}                 endpoints               msg=Service should have endpoints

    # Spec (contains model, replicas, etc.)
    Dictionary Should Contain Key                   ${json}                 spec                    msg=Service should have spec

    # Status (contains detailed status info)
    Dictionary Should Contain Key                   ${json}                 status                  msg=Service should have status

AIM list endpoint should include workload details
    [Documentation]    Verifies that AIMService list includes complete deployment information
    ...    AIWB separates AIMs (models) from AIMServices (deployments), so we check the services endpoint
    Variable Should Exist                           ${TEST_AIM_NAME}                       msg=TEST_AIM_NAME is not set
    ${namespace}=           Get Project Namespace

    # Get the deployed AIMService
    ${response}=            Get AIM Service         ${TEST_AIM_ID}                      ${namespace}            expected_status=200
    ${service}=             Set Variable            ${response.json()}

    # Verify AIMService has core fields
    Dictionary Should Contain Key                   ${service}              id                      msg=AIMService should have id
    Dictionary Should Contain Key                   ${service}              metadata                msg=AIMService should have metadata
    Dictionary Should Contain Key                   ${service}              spec                    msg=AIMService should have spec
    Dictionary Should Contain Key                   ${service}              status                  msg=AIMService should have status

    # Verify spec contains model reference
    ${spec}=                Get From Dictionary     ${service}              spec
    Dictionary Should Contain Key                   ${spec}                 model                   msg=Spec should have model field
    ${model}=               Get From Dictionary     ${spec}                 model
    Dictionary Should Contain Key                   ${model}                name                    msg=Model should have name field

    # Verify status
    ${status}=              Get From Dictionary     ${service}              status
    Dictionary Should Contain Key                   ${status}               status                  msg=Status should have status field

AIM deployment should exist in kubernetes
    [Documentation]    Verifies AIM workload has deployment in Kubernetes
    ${workload}=    Get AIM Service By ID    ${TEST_AIM_ID}    expected_status=200
    ${data}=    Set variable    ${workload.json()}
    ${metadata}=    Get from dictionary    ${data}    metadata
    ${name}=    Get from dictionary    ${metadata}    name
    ${namespace}=    Get from dictionary    ${metadata}    namespace
    @{matching}=    Get AIM predictor deployments    ${name}    ${namespace}
    ${count}=    Get Length    ${matching}
    Should Be True    ${count} > 0
    ...    msg=No predictor deployment for AIM ${name} found in namespace ${namespace}

AIM deployment should not exist in kubernetes
    [Documentation]    Verifies AIM deployment removed from Kubernetes
    ...    Polls for deployment deletion with timeout
    ${workload}=    Get AIM Service By ID    ${TEST_AIM_ID}    expected_status=any

    IF    ${workload.status_code} == 404
        Log    Workload already deleted from database    DEBUG
        RETURN
    END

    ${data}=    Set variable    ${workload.json()}
    ${metadata}=    Get from dictionary    ${data}    metadata
    ${name}=    Get from dictionary    ${metadata}    name
    ${namespace}=    Get from dictionary    ${metadata}    namespace

    # Poll for deployment to be removed
    Wait Until Keyword Succeeds    2 min    5 sec
    ...    Verify AIM deployment gone    ${name}    ${namespace}

AIM catalog should contain models with image metadata
    [Documentation]    Verifies that the AIM catalog contains models with complete image metadata.
    ...    Checks metadata, status, and imageMetadata fields including title, canonicalName, and tags.
    ${json}=                Set Variable            ${TEST_RESPONSE.json()}
    ${aims_list}=           Set Variable            ${json['data']}
    ${count}=               Get Length              ${aims_list}
    Should Be True          ${count} > 0            msg=AIM catalog should not be empty

    FOR    ${aim}    IN    @{aims_list}
        # Every AIM must have metadata and status
        Dictionary Should Contain Key               ${aim}                  metadata                msg=AIM should have metadata
        Dictionary Should Contain Key               ${aim}                  status                  msg=AIM should have status

        # Verify imageMetadata structure
        ${status}=              Get From Dictionary     ${aim}                  status
        Dictionary Should Contain Key               ${status}               imageMetadata           msg=AIM status should have imageMetadata
        ${image_metadata}=      Get From Dictionary     ${status}               imageMetadata
        Dictionary Should Contain Key               ${image_metadata}       model                   msg=imageMetadata should have model

        ${model}=               Get From Dictionary     ${image_metadata}       model
        Dictionary Should Contain Key               ${model}                title                   msg=model metadata should have title
        Dictionary Should Contain Key               ${model}                canonicalName           msg=model metadata should have canonicalName
        Dictionary Should Contain Key               ${model}                tags                    msg=model metadata should have tags
        Dictionary Should Contain Key               ${model}                variants                msg=model metadata should have variants
    END

List AIM profiles request is sent
    [Documentation]    Sends request to list AIM profiles for the selected model.
    ...    Requires: TEST_AIM_NAME
    ...    Sets: TEST_RESPONSE
    Variable Should Exist                           ${TEST_AIM_NAME}        msg=TEST_AIM_NAME is not set
    # status.aimId is populated asynchronously by the engine — poll until it appears.
    ${aim_id}=              Wait Until Keyword Succeeds    2 min    5 sec
    ...    Resolve Cluster Model aimId    ${TEST_AIM_NAME}
    ${response}=            List AIM Profiles      ${aim_id}                expected_status=any
    Set Test Variable       ${TEST_RESPONSE}             ${response}

Response should contain AIM profiles
    [Documentation]    Verifies that AIM profiles exist for the selected model.
    ...    Profiles provide deployment configurations with GPU requirements.
    ${json}=                Set Variable            ${TEST_RESPONSE.json()}
    Dictionary Should Contain Key                   ${json}                 data                    msg=Response should have data field
    ${profiles}=            Set Variable            ${json['data']}
    Should Be True          isinstance($profiles, list)                     msg=Profiles should be a list
    ${count}=               Get Length              ${profiles}
    Should Be True          ${count} > 0            msg=AIM ${TEST_AIM_NAME} should have at least one profile

    # Verify each profile has required CRD structure
    FOR    ${profile}    IN    @{profiles}
        Dictionary Should Contain Key               ${profile}              metadata                msg=Profile should have metadata
        Dictionary Should Contain Key               ${profile}              spec                    msg=Profile should have spec
        Dictionary Should Contain Key               ${profile}              status                  msg=Profile should have status

        ${metadata}=            Get From Dictionary     ${profile}              metadata
        Dictionary Should Contain Key               ${metadata}             name                    msg=Profile metadata should have name
    END

AIM service should have display name
    [Documentation]    Verifies that the deployed AIM service response includes the expected display name.
    ...    The display name comes from the AIM's imageMetadata.model.title field.
    ...    Requires: TEST_AIM_ID, TEST_AIM_DISPLAY_NAME
    Variable Should Exist                           ${TEST_AIM_ID}          msg=TEST_AIM_ID is not set
    Variable Should Exist                           ${TEST_AIM_DISPLAY_NAME}    msg=TEST_AIM_DISPLAY_NAME is not set

    # Verify the AIM model's title is available from the catalog
    ${response}=            Get AIM                 ${TEST_AIM_NAME}        expected_status=200
    ${aim_data}=            Set Variable            ${response.json()}
    ${status}=              Get From Dictionary     ${aim_data}             status
    ${image_metadata}=      Get From Dictionary     ${status}               imageMetadata
    ${model}=               Get From Dictionary     ${image_metadata}       model
    ${title}=               Get From Dictionary     ${model}                title
    Should Not Be Empty     ${title}                msg=AIM model title (display name) should not be empty
    Should Be Equal         ${title}                ${TEST_AIM_DISPLAY_NAME}
    ...    msg=AIM display name mismatch: expected '${TEST_AIM_DISPLAY_NAME}', got '${title}'

AIM service should have version info
    [Documentation]    Verifies that the deployed AIM service has version information.
    ...    Version info is present in spec.image and in the resolved template.
    ...    Requires: TEST_AIM_ID, TEST_AIM_NAME
    Variable Should Exist                           ${TEST_AIM_ID}          msg=TEST_AIM_ID is not set
    ${response}=            Get AIM Service By ID    ${TEST_AIM_ID}         expected_status=200
    ${json}=                Set Variable            ${response.json()}

    # Verify the AIM model's spec.image contains a version tag
    ${aim_response}=        Get AIM                 ${TEST_AIM_NAME}        expected_status=200
    ${aim_data}=            Set Variable            ${aim_response.json()}
    ${spec}=                Get From Dictionary     ${aim_data}             spec
    ${image_ref}=           Get From Dictionary     ${spec}                 image
    Should Not Be Empty     ${image_ref}            msg=AIM spec.image should not be empty
    Should Contain          ${image_ref}            :                       msg=spec.image should contain version tag separator ':'

    # Verify the AIM service has a resolved profile reference
    ${status}=              Get From Dictionary     ${json}                 status
    ${resolved_profile}=    Evaluate                $status.get('resolvedProfile')
    IF    $resolved_profile is not None
        Dictionary Should Contain Key               ${resolved_profile}     name                    msg=resolvedProfile should have name
        ${profile_name}=        Get From Dictionary     ${resolved_profile}     name
        Should Not Be Empty     ${profile_name}         msg=resolvedProfile name should not be empty
        Log    AIM service resolved profile: ${profile_name}    INFO
    END

The project has GPU quota available
    [Documentation]    Ensures the project has enough quota for the selected deployable AIM.
    An AIM exists in system
    Set project quota for model GPU count    ${TEST_AIM_GPU_COUNT}

The project has GPU quota for that AIM
    [Documentation]    Sizes quota for a model a scenario already chose, for selections narrower
    ...    than the smallest deployable one.
    ...    Requires: TEST_AIM_GPU_COUNT
    Set project quota for model GPU count    ${TEST_AIM_GPU_COUNT}

The project has GPU quota for ${replicas} replicas of that AIM
    [Documentation]    Sizes quota for the selected deployable AIM running the given number of
    ...    replicas at once, so a scaling scenario asks for what its own model needs.
    An AIM exists in system
    ${total}=    Evaluate    int($TEST_AIM_GPU_COUNT) * int($replicas)
    Set project quota for model GPU count    ${total}

The project has runtime-override quota available
    [Documentation]    Reserves the two-GPU footprint requested by runtime profile override tests.
    ...    Earlier scenarios leave their AIMs running in the shared project, and those keep their
    ...    GPUs admitted by the project queue; the override deployment would sit gated for lack of
    ...    quota. They are removed first so the two GPUs are free for this scenario alone.
    AIM deployments created by this suite are removed
    An AIM exists in system
    Set project quota for model GPU count    ${2}

The project has CPU-only quota available
    [Documentation]    Reserves a GPU-free footprint sized for a single CPU/EPYC-served AIM. Does not
    ...    select a model: the CPU serving footprint is fixed core/memory headroom, and model
    ...    selection needs the HF token that a later Given step provides. The CPU share is checked
    ...    against the CPU the cluster can still admit (the figure the quota API validates against)
    ...    and the step fails at once, naming the shortfall, when the cluster cannot hold it.
    ${project}=    Get project    ${TEST_PROJECT_ID}    expected_status=200
    ${cluster_response}=    Get cluster    ${project.json()['clusterId']}    expected_status=200
    ${free_cpu}=    Free Cluster CPU Millicores
    ...    ${cluster_response.json()}
    ...    ${project.json()['quota']['cpuMilliCores']}
    ${cpu_milli_cores}=    Size CPU Only Quota Millicores
    ...    ${CPU_ONLY_FOOTPRINT_CPU_MILLICORES}
    ...    ${free_cpu}
    project quota is set to
    ...    gpu_count=${CPU_ONLY_GPU_COUNT}
    ...    cpu_milli_cores=${cpu_milli_cores}
    ...    memory_bytes=${CPU_ONLY_QUOTA_MEMORY_BYTES}
    ...    ephemeral_storage_bytes=${CPU_ONLY_QUOTA_EPHEMERAL_BYTES}

Set project quota for model GPU count
    [Documentation]    Sizes project GPU, CPU, and memory quota for one or more model workloads.
    ...    Waits, within a budget shared by the whole run, while other projects hold the GPUs.
    [Arguments]    ${gpu_count}
    The project's removed suite deployments stop keeping its GPUs
    ${gpu_count}    ${cpu_milli_cores}    ${memory_bytes}=    Get Model Resource Quota
    ...    ${gpu_count}
    The project is given GPU quota once the cluster can grant it    ${gpu_count}    ${cpu_milli_cores}    ${memory_bytes}
    The project's GPU quota is in force in its queue    ${gpu_count}

The project's removed suite deployments stop keeping its GPUs
    [Documentation]    A test can delete the suite's shared AIM, so the project's held GPUs no longer
    ...    protect anything. Each deployment that is gone, or reported Deleted, ends its protection
    ...    before the next claim, and a project with none left waits its turn like any other.
    Lane GPU Removed Suite Deployments Stop Protecting    ${TEST_PROJECT_ID}

The project's GPU quota is in force in its queue
    [Documentation]    Waits until the project's ClusterQueue carries the GPU quota just set. AIRM
    ...    answers the quota request before it reconciles the queue, so a deployment submitted in
    ...    that window is judged against the previous quota and its predictor stays gated with
    ...    'insufficient unused quota' until the scenario times out.
    [Arguments]    ${gpu_count}
    ${namespace}=    Get Project Namespace
    Project GPU quota is in force    ${namespace}    ${gpu_count}

AIM workload details should include profile information
    [Documentation]    Verifies that the AIM service's resolved profile exposes accessible profile
    ...    metadata (gpu, gpuCount, metric, precision, type) — the fields the UI uses to display
    ...    profile information in the workload details page.

    # resolvedProfile may lag slightly after the AIM reaches running state — poll until it appears
    ${profile_name}=        Wait Until Keyword Succeeds    5 min    10 sec
    ...    Get Resolved Profile Name

    # Profiles are scoped per aimId, not per AIMClusterModel resource name —
    # resolve status.aimId for the model first, then list profiles by that id.
    # status.aimId is populated asynchronously by the engine — poll until it appears.
    ${aim_id}=              Wait Until Keyword Succeeds    2 min    5 sec
    ...    Resolve Cluster Model aimId    ${TEST_AIM_NAME}
    ${profiles_response}=   List AIM Profiles       ${aim_id}                expected_status=200
    VAR    ${profiles}      ${profiles_response.json()['data']}

    # Find the resolved profile in the catalog using standard RF iteration
    VAR    ${profile_entry}    ${None}
    FOR    ${p}    IN    @{profiles}
        ${p_name}=              Evaluate                $p.get('metadata', {}).get('name')
        IF    '${p_name}' == '${profile_name}'
            VAR    ${profile_entry}    ${p}
            BREAK
        END
    END
    Should Not Be Equal     ${profile_entry}        ${None}
    ...    msg=Resolved profile '${profile_name}' not found in catalog profiles

    # Verify profile spec carries the fields the UI displays. v1alpha2 hoists
    # accelerator/metric/precision/type to spec; the v1alpha1
    # status.profile.metadata.* shape no longer exists.
    ${spec}=                Get From Dictionary     ${profile_entry}        spec

    Dictionary Should Contain Key                   ${spec}    acceleratorModel
    ...    msg=Profile spec should have acceleratorModel
    Dictionary Should Contain Key                   ${spec}    acceleratorCount
    ...    msg=Profile spec should have acceleratorCount
    Dictionary Should Contain Key                   ${spec}    metric
    ...    msg=Profile spec should have metric (performance metric type)
    Dictionary Should Contain Key                   ${spec}    precision
    ...    msg=Profile spec should have precision
    Dictionary Should Contain Key                   ${spec}    type
    ...    msg=Profile spec should have type (optimized/preview/unoptimized)

    Should Not Be Empty     ${spec}[acceleratorModel]
    ...    msg=Profile acceleratorModel should not be empty
    Should Be True          ${spec}[acceleratorCount] > 0
    ...    msg=Profile acceleratorCount should be a positive integer
    Should Not Be Empty     ${spec}[metric]         msg=Profile metric should not be empty
    Should Not Be Empty     ${spec}[precision]      msg=Profile precision should not be empty
    Should Not Be Empty     ${spec}[type]           msg=Profile type should not be empty
    Log    Profile: acceleratorModel=${spec}[acceleratorModel], acceleratorCount=${spec}[acceleratorCount], metric=${spec}[metric], precision=${spec}[precision], type=${spec}[type]    INFO

Get Resolved Profile Name
    [Documentation]    Fetches the AIM service and returns the resolvedProfile name from its status.
    ...    Fails if resolvedProfile is not yet present — intended for use with Wait Until Keyword Succeeds.
    ${response}=            Get AIM Service By ID   ${TEST_AIM_ID}          expected_status=200
    VAR    ${json}           ${response.json()}
    VAR    ${status}         ${json}[status]
    ${resolved_profile}=    Evaluate                $status.get('resolvedProfile')
    Should Not Be Equal     ${resolved_profile}     ${None}
    ...    msg=Deployed AIM service should have a resolvedProfile in status
    ${profile_name}=        Get From Dictionary     ${resolved_profile}     name
    Should Not Be Empty     ${profile_name}         msg=resolvedProfile should have a non-empty name
    RETURN    ${profile_name}

Verify AIM deployment gone
    [Documentation]    Helper to verify the AIM's predictor deployment no longer exists
    [Arguments]    ${aim_name}    ${namespace}
    @{matching}=    Get AIM predictor deployments    ${aim_name}    ${namespace}
    ${count}=    Get Length    ${matching}
    Should Be True    ${count} == 0
    ...    msg=Predictor deployment for AIM ${aim_name} still exists in namespace ${namespace}

Get AIM predictor deployments
    [Documentation]    Returns the names of the predictor deployments serving the named AIMService.
    ...    Selects by aim-engine's service label rather than a name prefix: aim-engine
    ...    truncates the AIMService name when it names the InferenceService (to keep
    ...    derived names within DNS limits), so the predictor's name does not reliably
    ...    start with the AIMService name. A prefix match then finds nothing, which makes
    ...    an existence check fail and an absence check pass without checking anything.
    [Arguments]    ${aim_name}    ${namespace}
    ${result}=    Run Process    kubectl    get    deployments
    ...    -n    ${namespace}
    ...    -l    aim.eai.amd.com/service.name\=${aim_name},component\=predictor
    ...    --no-headers    -o    custom-columns\=NAME:.metadata.name
    Should Be Equal As Integers    ${result.rc}    0
    ...    msg=kubectl get deployments failed: ${result.stderr}
    @{matching}=    Evaluate    $result.stdout.split()
    RETURN    @{matching}

Valid AIM scaling policy data is prepared
    [Documentation]    Prepares valid scaling policy configuration for testing.
    ...    Sets TEST_SCALING_DATA with minReplicas, maxReplicas, and autoScaling configuration.
    ...    The metric field uses CRD-native fields: query (for KEDA trigger) and
    ...    metricNames (for OTel collector scraping). The value field is required alongside
    ...    averageValue because aim-engine maps it to InferenceService scaleTarget.
    [Arguments]    ${min_replicas}=1    ${max_replicas}=3    ${target_requests}=1
    VAR    &{target}        type=AverageValue    averageValue=${target_requests}    value=${target_requests}
    VAR    @{metric_names}  vllm:num_requests_running
    VAR    &{metric_cfg}    query=vllm:num_requests_running    metricNames=${metric_names}    operationOverTime=max
    VAR    &{podmetric}     metric=${metric_cfg}    target=${target}
    VAR    &{metric}        type=PodMetric    podmetric=${podmetric}
    VAR    @{metrics}       ${metric}
    VAR    &{autoscaling}   metrics=${metrics}
    VAR    &{scaling_data}  minReplicas=${min_replicas}    maxReplicas=${max_replicas}    autoScaling=${autoscaling}
    Set Test Variable    ${TEST_SCALING_DATA}    ${scaling_data}

Update AIM scaling policy request is sent
    [Documentation]    Sends request to update AIM service scaling policy
    ...    Requires: TEST_AIM_ID, TEST_SCALING_DATA
    ...    Sets: TEST_RESPONSE
    Variable Should Exist    ${TEST_AIM_ID}    msg=TEST_AIM_ID is not set
    Variable Should Exist    ${TEST_SCALING_DATA}    msg=TEST_SCALING_DATA is not set
    ${namespace}=    Get Project Namespace
    ${response}=    Update AIM Service Scaling Policy    ${TEST_AIM_ID}    ${TEST_SCALING_DATA}    ${namespace}    expected_status=any
    Set Test Variable    ${TEST_RESPONSE}    ${response}

AIM service should have scaling policy
    [Documentation]    Verifies that the AIM service has the expected scaling configuration
    [Arguments]    ${expected_min}=${None}    ${expected_max}=${None}
    Variable Should Exist    ${TEST_AIM_ID}    msg=TEST_AIM_ID is not set
    ${response}=    Get AIM Service By ID    ${TEST_AIM_ID}    expected_status=200
    ${json}=    Set Variable    ${response.json()}

    Dictionary Should Contain Key    ${json}    spec    msg=Service should have spec field
    ${spec}=    Get From Dictionary    ${json}    spec

    IF    $expected_min is not None
        Dictionary Should Contain Key    ${spec}    minReplicas    msg=Spec should have minReplicas field
        ${min_replicas}=    Get From Dictionary    ${spec}    minReplicas
        Should Be Equal As Integers    ${min_replicas}    ${expected_min}
        ...    msg=Expected minReplicas=${expected_min}, got ${min_replicas}
    END

    IF    $expected_max is not None
        Dictionary Should Contain Key    ${spec}    maxReplicas    msg=Spec should have maxReplicas field
        ${max_replicas}=    Get From Dictionary    ${spec}    maxReplicas
        Should Be Equal As Integers    ${max_replicas}    ${expected_max}
        ...    msg=Expected maxReplicas=${expected_max}, got ${max_replicas}
    END

AIM service should have autoscaling config
    [Documentation]    Verifies that the AIM service has autoScaling configuration persisted.
    ...    Checks that spec.autoScaling exists and contains metrics.
    ...    Requires: TEST_AIM_ID
    Variable Should Exist    ${TEST_AIM_ID}    msg=TEST_AIM_ID is not set
    ${response}=    Get AIM Service By ID    ${TEST_AIM_ID}    expected_status=200
    ${json}=    Set Variable    ${response.json()}
    ${spec}=    Get From Dictionary    ${json}    spec
    Dictionary Should Contain Key    ${spec}    autoScaling
    ...    msg=Spec should have autoScaling field after scaling policy update
    ${autoscaling}=    Get From Dictionary    ${spec}    autoScaling
    Dictionary Should Contain Key    ${autoscaling}    metrics
    ...    msg=autoScaling should have metrics field
    ${metrics}=    Get From Dictionary    ${autoscaling}    metrics
    ${count}=    Get Length    ${metrics}
    Should Be True    ${count} > 0    msg=autoScaling.metrics should not be empty

AIM service should not retain previous scaling policy
    [Documentation]    Verify that AIM service does not retain the previously configured scaling values.
    ...    Used to verify scaling policy is not persisted across redeploy.
    ...    Fields may be absent, None, or different from the previous values.
    [Arguments]    ${min_replicas}    ${max_replicas}
    Variable Should Exist    ${TEST_AIM_ID}    msg=TEST_AIM_ID is not set

    ${response}=    Get AIM Service By ID    ${TEST_AIM_ID}    expected_status=200
    ${json}=    Set Variable    ${response.json()}
    ${spec}=    Get From Dictionary    ${json}    spec

    # After redeploy, scaling fields may be absent or None — both mean "reset"
    # Avoid naming variables min/max — they shadow Python builtins and break IF expressions
    ${actual_min}=    Evaluate    $spec.get('minReplicas')
    ${actual_max}=    Evaluate    $spec.get('maxReplicas')

    IF    $actual_min is not None
        Should Not Be Equal As Integers    ${actual_min}    ${min_replicas}
        ...    msg=Scaling policy should not be persisted - minReplicas should not be ${min_replicas}
    END

    IF    $actual_max is not None
        Should Not Be Equal As Integers    ${actual_max}    ${max_replicas}
        ...    msg=Scaling policy should not be persisted - maxReplicas should not be ${max_replicas}
    END

AIMService CR should have runtime profile overrides in kubernetes
    [Documentation]    Verifies deploy-time selector criteria and profileOverrides fields
    ...    were written to the AIMService CR (v1alpha2 manifest shape).
    ...    Applies to cluster/catalog deploy and namespace deploy when no Ready
    ...    namespace AIMProfile exists for the model.
    ...    Requires: TEST_AIM_ID
    ...    Expects values from ``Valid AIM deploy data with runtime profile overrides is prepared``.
    Variable Should Exist    ${TEST_AIM_ID}    msg=TEST_AIM_ID is not set

    ${response}=    Get AIM Service By ID    ${TEST_AIM_ID}    expected_status=200
    VAR    ${data}    ${response.json()}
    ${metadata}=    Get From Dictionary    ${data}    metadata
    ${name}=    Get From Dictionary    ${metadata}    name
    ${namespace}=    Get From Dictionary    ${metadata}    namespace

    ${result}=    Run Process    kubectl    get    aimservices    ${name}
    ...    -n    ${namespace}    -o    json    stderr=PIPE
    Should Be Equal As Integers    ${result.rc}    0
    ...    msg=kubectl get aimservices failed: ${result.stderr}

    ${cr}=    Evaluate    json.loads(r'''${result.stdout}''')    modules=json
    ${spec}=    Get From Dictionary    ${cr}    spec
    ${profile}=    Get From Dictionary    ${spec}    profile
    ${selector}=    Get From Dictionary    ${profile}    selector
    Should Be Equal    ${selector}[precision]    fp4
    ...    msg=CR spec.profile.selector.precision should match deploy request
    Should Be Equal    ${selector}[acceleratorModel]    MI300X
    ...    msg=CR spec.profile.selector.acceleratorModel should match deploy request

    ${overrides}=    Get From Dictionary    ${spec}    profileOverrides
    Should Be Equal As Integers    ${overrides}[acceleratorCount]    2
    ...    msg=CR spec.profileOverrides.acceleratorCount should match deploy request
    Dictionary Should Contain Key    ${overrides}[engineArgs]    max-model-len
    ...    msg=CR spec.profileOverrides.engineArgs should include max-model-len
    Should Be Equal As Integers    ${overrides}[engineArgs][max-model-len]    8192
    ...    msg=CR spec.profileOverrides.engineArgs.max-model-len should match deploy request
    Should Be Equal    ${overrides}[engineEnv][VLLM_LOGGING_LEVEL]    DEBUG
    ...    msg=CR spec.profileOverrides.engineEnv should match deploy request
    ${container_env}=    Get From Dictionary    ${overrides}    containerEnv
    ${container_env_len}=    Get Length    ${container_env}
    Should Be Equal As Integers    ${container_env_len}    1
    ...    msg=CR spec.profileOverrides.containerEnv should have one entry
    Should Be Equal    ${container_env}[0][name]    FOO
    ...    msg=CR spec.profileOverrides.containerEnv[0].name should match deploy request
    Should Be Equal    ${container_env}[0][value]    bar
    ...    msg=CR spec.profileOverrides.containerEnv[0].value should match deploy request

The deployment should honor the maximum LoRA adapter rank
    [Documentation]    Verifies the deployment the engine reconciles carries the chosen ceiling on
    ...    spec.adapterRuntime.maxRank.
    [Arguments]    ${expected_rank}
    ${cr}=    The deployed AIMService CR
    Should Be Equal As Integers
    ...    ${cr}[spec][adapterRuntime][maxRank]
    ...    ${expected_rank}
    ...    msg=The AIM deployment should record the selected maximum LoRA rank on adapterRuntime.maxRank

The deployment should leave the maximum LoRA adapter rank to the serving runtime
    [Documentation]    An operator who named no ceiling gets none written onto the deployment, so
    ...    the runtime's own configured limit is what applies. A value appearing here would be one
    ...    the platform chose for them, and it would outlive any later change to that default.
    ${cr}=    The deployed AIMService CR
    Dictionary Should Not Contain Key    ${cr}[spec]    adapterRuntime
    ...    msg=A deployment that named no rank ceiling should carry no adapterRuntime, got: ${cr}[spec]

The deploy should have been refused
    [Documentation]    Shared by the rank refusals below: each is decided on the request itself, so
    ...    none of them may reach the point of creating a deployment.
    ...    Requires: TEST_RESPONSE.
    Should Be Equal As Integers    ${TEST_RESPONSE.status_code}    422
    ...    msg=Expected the deploy to be refused, got ${TEST_RESPONSE.status_code}: ${TEST_RESPONSE.text}

The deploy should be refused as a rank spelled as an engine argument
    [Documentation]    Guards against the engine flag being honoured alongside the field that
    ...    carries the same value, and against a refusal that sends the operator to a field without
    ...    saying what it needs -- one refusal has to name the field, the ranks it takes and the
    ...    adapter mode it needs, or moving the value across earns a second refusal.
    The deploy should have been refused
    Should Contain    ${TEST_RESPONSE.text}    max-lora-rank
    ...    msg=Refusal should name the engine argument at fault, got: ${TEST_RESPONSE.text}
    Should Contain    ${TEST_RESPONSE.text}    use the maxLoraRank field instead
    ...    msg=Refusal should point at the field that carries the value, got: ${TEST_RESPONSE.text}
    Should Contain    ${TEST_RESPONSE.text}    under adapterMode 'dynamic'
    ...    msg=Refusal should name the adapter mode the field needs, got: ${TEST_RESPONSE.text}

The deploy should be refused as an unsupported rank
    [Documentation]    Guards against a rank the serving runtime cannot honour being accepted, and
    ...    against a refusal that withholds the ranks it can -- the operator would have to consult
    ...    the engine's own documentation to correct the value.
    The deploy should have been refused
    Should Contain    ${TEST_RESPONSE.text}    maxLoraRank
    ...    msg=Refusal should name the field at fault, got: ${TEST_RESPONSE.text}
    Should Contain    ${TEST_RESPONSE.text}    512
    ...    msg=Refusal should list the ranks the deployment can serve, got: ${TEST_RESPONSE.text}

The deploy should be refused as a rank outside dynamic adapter serving
    [Documentation]    Guards against a ceiling being accepted onto a deployment that derives its
    ...    own from the adapters it declares, where it would be silently ignored.
    The deploy should have been refused
    Should Contain    ${TEST_RESPONSE.text}    maxLoraRank
    ...    msg=Refusal should name the field at fault, got: ${TEST_RESPONSE.text}
    Should Contain    ${TEST_RESPONSE.text}    requires adapterMode 'dynamic'
    ...    msg=Refusal should say which adapter mode the rank needs, got: ${TEST_RESPONSE.text}

The deploy should be refused as a rank that is not a whole number
    [Documentation]    Without this refusal the deployment would come up at whichever supported
    ...    rank the value passed for, without ever saying so.
    The deploy should have been refused
    Should Contain    ${TEST_RESPONSE.text}    maxLoraRank
    ...    msg=Refusal should name the field at fault, got: ${TEST_RESPONSE.text}
    Should Contain    ${TEST_RESPONSE.text}    must be an integer
    ...    msg=Refusal should say the rank has to be a whole number, got: ${TEST_RESPONSE.text}

The deployed AIMService CR
    [Documentation]    Reads the deployment the engine reconciles, rather than the API's echo of
    ...    the request. Requires: TEST_AIM_ID.
    Variable Should Exist    ${TEST_AIM_ID}    msg=TEST_AIM_ID is not set
    ${response}=    Get AIM Service By ID    ${TEST_AIM_ID}    expected_status=200
    VAR    ${data}    ${response.json()}
    VAR    ${name}    ${data}[metadata][name]
    VAR    ${namespace}    ${data}[metadata][namespace]
    ${result}=    Run Process    kubectl    get    aimservices    ${name}
    ...    -n    ${namespace}    -o    json    stderr=PIPE
    Should Be Equal As Integers    ${result.rc}    0
    ...    msg=kubectl get aimservices failed: ${result.stderr}
    ${cr}=    Evaluate    json.loads(r'''${result.stdout}''')    modules=json
    RETURN    ${cr}

The deployment details should report the maximum LoRA adapter rank
    [Documentation]    The rank ceiling the operator chose is readable back from the deployment
    ...    details, so they can confirm what the deployment will serve without reaching for the
    ...    cluster.
    [Arguments]    ${expected_rank}
    Variable Should Exist    ${TEST_AIM_ID}    msg=TEST_AIM_ID is not set
    ${response}=    Get AIM Service By ID    ${TEST_AIM_ID}    expected_status=200
    VAR    ${data}    ${response.json()}
    Should Be Equal As Integers
    ...    ${data}[spec][adapterRuntime][maxRank]
    ...    ${expected_rank}
    ...    msg=Deployment details should report the maximum LoRA rank the operator chose

AIMService CR should pin namespace profile for model in kubernetes
    [Documentation]    When a Ready namespace AIMProfile exists, fine-tuned deploy pins
    ...    ``spec.profile.name`` to that profile. Deploy requests may still carry
    ...    profile selector/override fields for fine-tuned models, but those must not
    ...    appear on the AIMService CR when the profile is pinned.
    ...    Custom models never use deploy-time profile fields — use
    ...    ``AIMService CR should pin model-settings AIMProfile for custom model in kubernetes``.
    ...    Requires: TEST_AIM_ID
    [Arguments]    ${model_name}
    Variable Should Exist    ${TEST_AIM_ID}    msg=TEST_AIM_ID is not set

    ${response}=    Get AIM Service By ID    ${TEST_AIM_ID}    expected_status=200
    VAR    ${data}    ${response.json()}
    ${metadata}=    Get From Dictionary    ${data}    metadata
    ${name}=    Get From Dictionary    ${metadata}    name
    ${namespace}=    Get From Dictionary    ${metadata}    namespace
    ${expected_profile}=    Get AIMProfile Name For Model    ${model_name}    ${namespace}

    ${result}=    Run Process    kubectl    get    aimservices    ${name}
    ...    -n    ${namespace}    -o    json    stderr=PIPE
    Should Be Equal As Integers    ${result.rc}    0
    ...    msg=kubectl get aimservices failed: ${result.stderr}

    ${cr}=    Evaluate    json.loads(r'''${result.stdout}''')    modules=json
    ${spec}=    Get From Dictionary    ${cr}    spec
    ${profile}=    Get From Dictionary    ${spec}    profile
    Dictionary Should Contain Key    ${profile}    name
    ...    msg=CR spec.profile.name should pin the namespace AIMProfile
    Should Be Equal    ${profile}[name]    ${expected_profile}
    ...    msg=CR spec.profile.name should match the namespace AIMProfile for ${model_name}
    Dictionary Should Not Contain Key    ${profile}    selector
    ...    msg=Deploy-time profile selector must not be written when namespace profile is pinned
    Dictionary Should Not Contain Key    ${spec}    profileOverrides
    ...    msg=Deploy-time profileOverrides must not be written when namespace profile is pinned

AIMService CR should pin model-settings AIMProfile for custom model in kubernetes
    [Documentation]    Custom model deploy pins ``spec.profile.name`` to the namespace
    ...    AIMProfile aim-engine derived from model settings (onboard/edit). Deploy
    ...    sends only non-profile fields such as replicas — runtime configuration
    ...    lives on the AIMProfile manifest, not as deploy-time overrides on AIMService.
    ...    Requires: TEST_AIM_ID, TEST_CUSTOM_MODEL_NAME
    Should Not Be Empty    ${TEST_CUSTOM_MODEL_NAME}
    ...    msg=No custom model name set — call "A custom model is onboarded in the project" first
    AIMService CR should pin namespace profile for model in kubernetes    ${TEST_CUSTOM_MODEL_NAME}

AIMService CR should have scaling policy in kubernetes
    [Documentation]    Verifies that the AIMService Custom Resource in Kubernetes has the
    ...    expected scaling policy fields (spec.minReplicas, spec.maxReplicas).
    ...    Requires: TEST_AIM_ID
    [Arguments]    ${expected_min}    ${expected_max}
    Variable Should Exist    ${TEST_AIM_ID}    msg=TEST_AIM_ID is not set

    ${response}=    Get AIM Service By ID    ${TEST_AIM_ID}    expected_status=200
    ${data}=    Set Variable    ${response.json()}
    ${metadata}=    Get From Dictionary    ${data}    metadata
    ${name}=    Get From Dictionary    ${metadata}    name
    ${namespace}=    Get From Dictionary    ${metadata}    namespace

    ${result}=    Run Process    kubectl    get    aimservices    ${name}
    ...    -n    ${namespace}    -o    json    stderr=PIPE
    Should Be Equal As Integers    ${result.rc}    0
    ...    msg=kubectl get aimservices failed: ${result.stderr}

    ${cr}=    Evaluate    json.loads(r'''${result.stdout}''')    modules=json
    ${spec}=    Get From Dictionary    ${cr}    spec
    ${min_replicas}=    Get From Dictionary    ${spec}    minReplicas
    ${max_replicas}=    Get From Dictionary    ${spec}    maxReplicas
    Should Be Equal As Integers    ${min_replicas}    ${expected_min}
    ...    msg=CR spec.minReplicas: expected ${expected_min}, got ${min_replicas}
    Should Be Equal As Integers    ${max_replicas}    ${expected_max}
    ...    msg=CR spec.maxReplicas: expected ${expected_max}, got ${max_replicas}

AIM should have at least ${expected_replicas:\d+} desired replicas
    [Documentation]    Polls until desiredReplicas >= expected value.
    ...    Requires: TEST_AIM_ID
    [Arguments]    ${timeout}=5 min    ${interval}=10 sec
    Wait Until Keyword Succeeds    ${timeout}    ${interval}
    ...    AIM desired replicas should be at least    ${expected_replicas}

AIM desired replicas should be at least
    [Documentation]    Checks that status.runtime.desiredReplicas >= expected value.
    ...    Requires: TEST_AIM_ID
    [Arguments]    ${minimum}
    ${desired}=    Get AIM desired replicas
    Should Be True    ${desired} >= ${minimum}
    ...    msg=Expected desiredReplicas >= ${minimum}, got ${desired}

Get AIM desired replicas
    [Documentation]    Returns the current desiredReplicas value from the AIM service status.
    ...    Requires: TEST_AIM_ID
    Variable Should Exist    ${TEST_AIM_ID}    msg=TEST_AIM_ID is not set
    ${response}=    Get AIM Service By ID    ${TEST_AIM_ID}    expected_status=200
    ${json}=    Set Variable    ${response.json()}
    ${status}=    Get From Dictionary    ${json}    status
    ${runtime}=    Get From Dictionary    ${status}    runtime
    ${desired}=    Get From Dictionary    ${runtime}    desiredReplicas
    RETURN    ${desired}

AIM should have at least ${expected_count:\d+} running pods
    [Documentation]    Polls until actual Running pod count >= expected value.
    ...    Requires: TEST_AIM_ID
    [Arguments]    ${timeout}=5 min    ${interval}=10 sec
    Wait Until Keyword Succeeds    ${timeout}    ${interval}
    ...    AIM running pod count should be at least    ${expected_count}

AIM running pod count should be at least
    [Documentation]    Checks that Running pod count >= expected value.
    ...    Requires: TEST_AIM_ID
    [Arguments]    ${minimum}
    ${running_count}=    Get AIM running pod count
    Should Be True    ${running_count} >= ${minimum}
    ...    msg=Expected >= ${minimum} Running pods, got ${running_count}

Wait for AIM running pod count
    [Documentation]    Polls until the actual Running pod count matches expected value.
    ...    Uses kubectl to verify real pods, not just the API's desiredReplicas.
    ...    Requires: TEST_AIM_ID
    [Arguments]    ${expected_count}    ${timeout}=5 min    ${interval}=10 sec
    Wait Until Keyword Succeeds    ${timeout}    ${interval}
    ...    AIM running pod count should match    ${expected_count}

AIM running pod count should match
    [Documentation]    Verifies that the number of Running pods matches expected count.
    ...    Helper for polling via Wait Until Keyword Succeeds.
    ...    Requires: TEST_AIM_ID
    [Arguments]    ${expected_count}
    ${running_count}=    Get AIM running pod count
    Should Be Equal As Integers    ${running_count}    ${expected_count}
    ...    msg=Expected ${expected_count} Running pods, got ${running_count}

Get AIM running pod count
    [Documentation]    Returns the number of Running pods for the AIM predictor deployment.
    ...    Uses kubectl to check actual pod state. Shared helper for pod count assertions.
    ...    Requires: TEST_AIM_ID
    Variable Should Exist    ${TEST_AIM_ID}    msg=TEST_AIM_ID is not set
    ${response}=    Get AIM Service By ID    ${TEST_AIM_ID}    expected_status=200
    ${json}=    Set Variable    ${response.json()}
    ${metadata}=    Get From Dictionary    ${json}    metadata
    ${name}=    Get From Dictionary    ${metadata}    name
    ${namespace}=    Get From Dictionary    ${metadata}    namespace
    @{matching}=    Get AIM predictor deployments    ${name}    ${namespace}
    ${deploy_count}=    Get Length    ${matching}
    Should Be True    ${deploy_count} > 0
    ...    msg=No predictor deployment for AIM ${name} found in namespace ${namespace}
    ${deployment_name}=    Get From List    ${matching}    0
    ${pod_result}=    Run Process    kubectl    get    pods
    ...    -n    ${namespace}    --field-selector\=status.phase\=Running
    ...    --no-headers    -o    custom-columns\=NAME:.metadata.name
    ...    stderr=PIPE
    Should Be Equal As Integers    ${pod_result.rc}    0
    ...    msg=kubectl get pods failed: ${pod_result.stderr}
    ${running_pods}=    Evaluate    [p for p in '''${pod_result.stdout}'''.strip().split('\\n') if p.startswith('${deployment_name}-') and p.strip()]
    ${running_count}=    Get Length    ${running_pods}
    Log    Found ${running_count} Running pods for deployment ${deployment_name}    INFO
    RETURN    ${running_count}

Resolve deployed inference service
    [Documentation]    Returns the AIMService resource name and namespace for the
    ...    currently deployed AIM, resolving from the API so pod-inspection keywords
    ...    stay stateless. Requires: TEST_AIM_ID.
    Variable Should Exist    ${TEST_AIM_ID}    msg=TEST_AIM_ID is not set
    ${response}=    Get AIM Service By ID    ${TEST_AIM_ID}    expected_status=200
    VAR    ${data}    ${response.json()}
    ${name}=    Get From Dictionary    ${data}[metadata]    name
    ${namespace}=    Get From Dictionary    ${data}[metadata]    namespace
    RETURN    ${name}    ${namespace}

Remove AIM deployment if present
    [Documentation]    Idempotent teardown: undeploy the AIMService when one was created in
    ...    this test. Tolerates a failure before deploy (no TEST_AIM_ID) and a service that
    ...    is already gone, so teardown never masks the test's own failure.
    ${aim_id}=    Get Variable Value    ${TEST_AIM_ID}    ${None}
    IF    $aim_id is None
        RETURN
    END
    ${namespace}=    Get Project Namespace
    Undeploy AIM    ${aim_id}    ${namespace}    expected_status=any

Remove AIM deployment and project created by this test
    [Documentation]    Teardown for a scenario that made its own project: undeploys the AIM, then
    ...    deletes the project and waits for it to go, so its quota is free for the next scenario.
    ...    Never fails the teardown, so the test's own failure is what gets reported.
    Remove AIM deployment if present
    Delete Project And Forget Its Deployments

Remove AIM deployment created by this test
    [Documentation]    Teardown: removes only a deployment this test deployed fresh (recorded by
    ...    "AIM is deployed with autoscaling") and waits until it is gone, so the GPU is free for
    ...    the next test. A reused service belongs to someone else and is never touched. Does
    ...    nothing when the test failed before deploying.
    ${owned_id}=    Get Variable Value    ${TEST_OWNED_AIM_ID}    ${None}
    IF    $owned_id is None
        RETURN
    END
    Recorded AIM deployment is removed    ${owned_id}    ${TEST_OWNED_AIM_NAMESPACE}

The running inference pod should use image "${expected_image}"
    [Documentation]    Asserts the live inference container runs the expected image —
    ...    the on-pod proof that an image override reached the running model server,
    ...    not just the AIMProfile/AIMService CR. Polls briefly to absorb the gap
    ...    between the API reporting Running and the pod being observable via kubectl.
    ...    Requires: TEST_AIM_ID.
    ${name}    ${namespace}=    Resolve deployed inference service
    Wait Until Keyword Succeeds    2 min    10 sec
    ...    Inference Pod Should Use Image    ${name}    ${namespace}    ${expected_image}

The running inference pod should use image pull secret "${secret_name}"
    [Documentation]    Asserts the live inference pod was given the named registry credential,
    ...    the on-pod proof that a pull secret chosen at deploy time reached the model server.
    ...    Waits for Running first because the predictor pod only exists once scheduled.
    ...    Requires: TEST_AIM_ID.
    Wait for AIM workload to be running
    ${name}    ${namespace}=    Resolve deployed inference service
    Wait Until Keyword Succeeds    2 min    10 sec
    ...    Inference Pod Should Use Image Pull Secrets    ${name}    ${namespace}    ${secret_name}

The selected model has no deployment in the project
    [Documentation]    Undeploys any existing deployment of the selected model so a deployment
    ...    created next can be identified unambiguously. Other scenarios in the same suite
    ...    leave the model deployed for reuse.
    ...    Requires: TEST_AIM_NAME
    ${namespace}=    Get Project Namespace
    ${existing}=    Find Existing AIM Service    ${namespace}    ${TEST_AIM_NAME}
    IF    $existing != $None
        VAR    ${TEST_AIM_ID}    ${existing}[id]    scope=TEST
        Undeploy AIM    ${TEST_AIM_ID}    ${namespace}    expected_status=any
        Wait for AIM workload to reach state    Deleted    timeout=120
    END

The running inference pod should request ${expected_count:\d+} accelerators
    [Documentation]    Asserts the live inference container requests the expected
    ...    accelerator count via its resource limits. Requires: TEST_AIM_ID.
    ${name}    ${namespace}=    Resolve deployed inference service
    Wait Until Keyword Succeeds    2 min    10 sec
    ...    Inference Pod Should Request Accelerator Count    ${name}    ${namespace}    ${expected_count}

The running inference pod should run on "${product}" accelerators
    [Documentation]    Asserts the live inference pod is scheduled onto the expected
    ...    accelerator product (e.g. MI300X) via nodeSelector, node affinity, or the
    ...    scheduled node's labels. Requires: TEST_AIM_ID.
    ${name}    ${namespace}=    Resolve deployed inference service
    Wait Until Keyword Succeeds    2 min    10 sec
    ...    Inference Pod Should Be Scheduled On Accelerator    ${name}    ${namespace}    ${product}

The AIM should be served on CPU/EPYC hardware
    [Documentation]    Proves the deployed AIM requests no GPU and is scheduled on the accelerator
    ...    model declared by the selected CPU profile (for example EPYC_9965), using the pod's node
    ...    selector/affinity or the scheduled node's labels. Requires: TEST_AIM_ID,
    ...    TEST_AIM_ACCELERATOR_MODEL.
    ${name}    ${namespace}=    Resolve deployed inference service
    Wait Until Keyword Succeeds    2 min    10 sec
    ...    Inference Pod Should Request No Accelerators    ${name}    ${namespace}
    Should Not Be Empty    ${TEST_AIM_ACCELERATOR_MODEL}
    ...    msg=Selected CPU profile did not report an acceleratorModel
    Wait Until Keyword Succeeds    2 min    10 sec
    ...    Inference Pod Should Be Scheduled On Accelerator    ${name}    ${namespace}    ${TEST_AIM_ACCELERATOR_MODEL}

The running inference pod should use engine env "${name}" set to "${value}"
    [Documentation]    Asserts the live inference runtime uses the given engine env var —
    ...    the on-pod proof that an engine env override reached the model server through
    ...    the runtime contract selected by the deployed image. Requires: TEST_AIM_ID.
    ${service_name}    ${namespace}=    Resolve deployed inference service
    Wait Until Keyword Succeeds    2 min    10 sec
    ...    Inference Pod Should Use Engine Env    ${service_name}    ${namespace}    ${name}    ${value}

The running inference pod should run with engine argument "${value}"
    [Documentation]    Asserts the given engine argument appears in the live inference
    ...    container's command/args — the on-pod proof that an engineArgs override
    ...    reached the model server. Requires: TEST_AIM_ID.
    ${name}    ${namespace}=    Resolve deployed inference service
    Wait Until Keyword Succeeds    2 min    10 sec
    ...    Inference Pod Should Carry Engine Arg    ${name}    ${namespace}    ${value}

Inference deployments are listed for chat
    [Documentation]    Lists inference deployments in the current project filtered to those
    ...    that support chat. Uses the inference list endpoint's capability filter.
    ...    Sets: TEST_RESPONSE
    ${namespace}=    Get Project Namespace
    ${response}=    List AIM Services    ${namespace}    expected_status=any    capability=chat
    VAR    ${TEST_RESPONSE}    ${response}    scope=TEST

Inference deployments are listed for the project
    [Documentation]    Lists inference deployments in the current project with no filters.
    ...    Sets: TEST_RESPONSE
    ${namespace}=    Get Project Namespace
    ${response}=    List AIM Services    ${namespace}    expected_status=any
    VAR    ${TEST_RESPONSE}    ${response}    scope=TEST

Historical inference deployments are listed
    [Documentation]    Lists DB-persisted historical (undeployed) inference deployments
    ...    in the current project using statusFilter=Deleted. The live K8s catalog
    ...    never emits the Deleted status, so this surfaces the database rows only.
    ...    Sets: TEST_RESPONSE
    ${namespace}=    Get Project Namespace
    ${response}=    List AIM Services    ${namespace}    expected_status=any    status_filter=Deleted    page_size=100
    VAR    ${TEST_RESPONSE}    ${response}    scope=TEST

Historical list should include the undeployed AIM
    [Documentation]    Verifies the historical inference list contains the previously
    ...    deployed AIM marked as Deleted.
    ...    Undeploy is asynchronous and the service passes through Deleting before it
    ...    reaches Deleted, so poll — re-listing each attempt — rather than judging the
    ...    single response captured right after the undeploy call returned.
    ...    Requires: TEST_AIM_ID
    Variable Should Exist    ${TEST_AIM_ID}    msg=TEST_AIM_ID is not set
    Wait Until Keyword Succeeds    2 min    5 sec
    ...    Historical list contains the undeployed AIM

Historical list contains the undeployed AIM
    [Documentation]    Single check of the historical list, re-listing so that polling
    ...    observes fresh state. Requires: TEST_AIM_ID    Sets: TEST_RESPONSE
    Historical inference deployments are listed
    Should Be Equal As Integers    ${TEST_RESPONSE.status_code}    200
    ...    msg=Historical list request should succeed, got ${TEST_RESPONSE.status_code}: ${TEST_RESPONSE.text}
    VAR    ${body}    ${TEST_RESPONSE.json()}
    Dictionary Should Contain Key    ${body}    data    msg=Response should contain data field
    ${services}=    Get From Dictionary    ${body}    data
    VAR    ${found}    ${False}
    FOR    ${service}    IN    @{services}
        ${service_id}=    Get From Dictionary    ${service}    id
        ${service_status}=    Get From Dictionary    ${service}    statusValue
        IF    "${service_id}" == "${TEST_AIM_ID}" and "${service_status}" == "Deleted"
            VAR    ${found}    ${True}
            BREAK
        END
    END
    Should Be True    ${found}
    ...    msg=Undeployed AIM ${TEST_AIM_ID} should appear in historical inference list with status Deleted

Chat-capable list should include the running AIM
    [Documentation]    Verifies the chat-filtered inference list contains the deployed AIM.
    ...    Requires: TEST_AIM_ID, TEST_RESPONSE
    Variable Should Exist    ${TEST_AIM_ID}    msg=TEST_AIM_ID is not set
    Should Be Equal As Integers    ${TEST_RESPONSE.status_code}    200
    ...    msg=Chat-capable list request should succeed, got ${TEST_RESPONSE.status_code}: ${TEST_RESPONSE.text}
    VAR    ${body}    ${TEST_RESPONSE.json()}
    Dictionary Should Contain Key    ${body}    data    msg=Response should contain data field
    ${services}=    Get From Dictionary    ${body}    data
    VAR    ${found}    ${False}
    FOR    ${service}    IN    @{services}
        ${service_id}=    Get From Dictionary    ${service}    id
        IF    "${service_id}" == "${TEST_AIM_ID}"
            VAR    ${found}    ${True}
            BREAK
        END
    END
    Should Be True    ${found}
    ...    msg=Running AIM ${TEST_AIM_ID} should appear in chat-capable inference list

A request metric is requested for the deployed AIM
    [Documentation]    Requests the 'requests' inference metric for the deployed AIM over a
    ...    nominal recent window. The metric endpoint requires a start/end range, so a 1-hour
    ...    window ending now is passed (matching the AI-gateway metric caller).
    ...    Requires: TEST_AIM_ID
    ...    Sets: TEST_RESPONSE
    Variable Should Exist    ${TEST_AIM_ID}    msg=TEST_AIM_ID is not set
    ${namespace}=    Get Project Namespace
    # start and end are required query params on the metrics endpoint, so omitting them is a
    # 422 before the metric is ever read. Ask for the window the deployment has just lived in.
    ${end}=    Get Current Date    time_zone=UTC    result_format=%Y-%m-%dT%H:%M:%SZ
    ${start}=    Get Current Date    time_zone=UTC    increment=-1 hour    result_format=%Y-%m-%dT%H:%M:%SZ
    &{params}=    Create Dictionary    start=${start}    end=${end}
    ${response}=    Get AIM Service Metric    ${TEST_AIM_ID}    requests    ${namespace}
    ...    expected_status=any    params=${params}
    VAR    ${TEST_RESPONSE}    ${response}    scope=TEST

Inference metrics are polled until the collector reports a value
    [Documentation]    When-step action: poll a fresh metric request until the asynchronous
    ...    collector / Prometheus scrape produces a value (a scalar number including 0, or a
    ...    timeseries with at least one non-null datapoint). Re-issues the request each attempt —
    ...    retrying an assertion against one all-null response would never observe a later scrape —
    ...    and leaves the successful response in TEST_RESPONSE for the Then step. Sets: TEST_RESPONSE.
    Wait Until Keyword Succeeds    5 min    10 sec    Inference metric request should return a scraped value

Inference metric request should return a scraped value
    [Documentation]    One poll attempt: issue a fresh metric request and require a scraped value.
    A request metric is requested for the deployed AIM
    Metric response should be a successful scraped value

Inference metric response should contain a value
    [Documentation]    Then-step verification: the last polled metric response succeeded and carries
    ...    a scraped value. Requires: TEST_RESPONSE (set by the When poll step).
    Metric response should be a successful scraped value

Metric response should be a successful scraped value
    [Documentation]    Shared predicate for the metric poll attempt and the Then assertion, so the
    ...    two can never drift apart. Requires: TEST_RESPONSE.
    Should Be Equal As Integers    ${TEST_RESPONSE.status_code}    200
    ...    msg=Metric request should succeed, got ${TEST_RESPONSE.status_code}: ${TEST_RESPONSE.text}
    Metric Response Should Carry A Scraped Value    ${TEST_RESPONSE.json()}

Inference replicas are requested for the deployed AIM
    [Documentation]    Requests per-replica pod data for the deployed AIM via the inference router.
    ...    Requires: TEST_AIM_ID
    ...    Sets: TEST_RESPONSE
    Variable Should Exist    ${TEST_AIM_ID}    msg=TEST_AIM_ID is not set
    ${namespace}=    Get Project Namespace
    ${response}=    Get Inference Replicas    ${TEST_AIM_ID}    ${namespace}    expected_status=any
    VAR    ${TEST_RESPONSE}    ${response}    scope=TEST

Response should contain per-replica pod data
    [Documentation]    Verifies the replicas response is a list of pod records with metadata.name.
    VAR    ${body}    ${TEST_RESPONSE.json()}
    Dictionary Should Contain Key    ${body}    data
    ...    msg=Replicas response should contain a 'data' field; got: ${body}
    VAR    ${replicas}    ${body}[data]
    ${is_list}=    Evaluate    isinstance($replicas, list)
    Should Be True    ${is_list}    msg=Replicas 'data' should be a list; got: ${body}
    Should Not Be Empty    ${replicas}    msg=A running AIM should expose at least one replica
    FOR    ${replica}    IN    @{replicas}
        Dictionary Should Contain Key    ${replica}    metadata
        ...    msg=Replica entry should contain 'metadata'; got: ${replica}
        VAR    ${metadata}    ${replica}[metadata]
        Dictionary Should Contain Key    ${metadata}    name
        ...    msg=Replica metadata should contain 'name'; got: ${metadata}
    END

An API key exists and is assigned to AIM
    [Documentation]    Creates an API key, assigns it to the current AIM, and extracts
    ...    the external endpoint. Combines patterns from aims/api_keys.resource.
    ...    Sets: TEST_API_KEY, TEST_API_KEY_VALUE, TEST_AIM_EXTERNAL_HOST
    ...    Requires: TEST_AIM_ID
    Variable Should Exist    ${TEST_AIM_ID}    msg=TEST_AIM_ID is not set

    # Get external host and auth group from AIM service
    ${response}=    Get AIM Service By ID    ${TEST_AIM_ID}    expected_status=200
    ${json}=    Set Variable    ${response.json()}
    ${endpoints}=    Get From Dictionary    ${json}    endpoints
    ${external_url}=    Get From Dictionary    ${endpoints}    external
    Set Test Variable    ${TEST_AIM_EXTERNAL_HOST}    ${external_url}

    # Initialize API key tracking list (normally done by api_keys suite setup).
    # Resolve with a default first: Evaluate on an undefined ${TEST_API_KEYS} raises
    # "Variable not found" instead of returning False, so this keyword must not assume
    # the suite setup ran (it fails standalone, e.g. in aims_scaling).
    ${existing}=    Get Variable Value    ${TEST_API_KEYS}    ${None}
    ${is_list}=    Evaluate    isinstance($existing, list)
    IF    not $is_list
        @{keys_list}=    Create List
        Set Suite Variable    ${TEST_API_KEYS}    ${keys_list}
    END
    api_keys.Create api key
    Api key should be created successfully

    # Assign to AIM
    Api key is assigned to AIMS model
    Key assignment should succeed
    Api key binding should take effect

AIM autoscaling policy is configured
    [Documentation]    Configures autoscaling policy and waits for the AIM to stabilize.
    ...    After updating the scaling policy, the AIM controller reconfigures the
    ...    InferenceService with KEDA, which temporarily restarts pods.
    ...    Modifies: TEST_RESPONSE (from the PATCH request)
    ...    Requires: TEST_AIM_ID, AIM must be in Running state
    [Arguments]    ${min_replicas}=1    ${max_replicas}=3    ${target_requests}=1
    Valid AIM scaling policy data is prepared
    ...    min_replicas=${min_replicas}    max_replicas=${max_replicas}    target_requests=${target_requests}
    Update AIM scaling policy request is sent
    response status should be 200
    Wait for AIM running pod count    expected_count=1    timeout=5 min

Concurrent inference load is applied
    [Documentation]    Starts background inference load against the AIM endpoint.
    ...    Resolves model ID from the external endpoint, then starts concurrent
    ...    requests via LoadGenerator library. Non-blocking.
    ...    Sets: TEST_LOAD_ID
    ...    Requires: TEST_AIM_EXTERNAL_HOST, TEST_API_KEY_VALUE, TEST_AIM_ID
    [Arguments]    ${concurrent_requests}=10    ${duration_seconds}=300
    Variable Should Exist    ${TEST_AIM_EXTERNAL_HOST}    msg=TEST_AIM_EXTERNAL_HOST is not set
    Variable Should Exist    ${TEST_API_KEY_VALUE}    msg=TEST_API_KEY_VALUE is not set

    # Resolve model ID from the external endpoint
    ${models}=    List models from external endpoint
    ...    ${TEST_AIM_EXTERNAL_HOST}    ${TEST_AIM_ID}    api_key=${TEST_API_KEY_VALUE}
    ${model_count}=    Get Length    ${models}
    Should Be True    ${model_count} > 0    msg=No models available at ${TEST_AIM_EXTERNAL_HOST}
    ${first_model}=    Get From List    ${models}    0
    ${model_id}=    Get From Dictionary    ${first_model}    id
    Log    Starting load against model: ${model_id}    INFO

    ${load_id}=    Start Load
    ...    endpoint_url=${TEST_AIM_EXTERNAL_HOST}
    ...    model_id=${model_id}
    ...    concurrent_requests=${concurrent_requests}
    ...    duration_seconds=${duration_seconds}
    ...    api_key=${TEST_API_KEY_VALUE}
    Set Test Variable    ${TEST_LOAD_ID}    ${load_id}

Stop inference load
    [Documentation]    Stops background inference load and logs results.
    ...    Safe to call in teardown — handles missing load_id gracefully.
    ${load_id}=    Get Variable Value    ${TEST_LOAD_ID}    ${None}
    IF    $load_id is not None
        ${result}=    Stop Load    ${load_id}
        Log    Load results: sent=${result}[total_sent], completed=${result}[total_completed], failed=${result}[total_failed]    INFO
    END

A downloaded profile of a catalog AIM
    [Documentation]    A catalog AIM runs in the project and the profile of that deployment has been
    ...    downloaded, for scenarios that deploy the edited file and need a running deployment to
    ...    compare against. Scenarios that only need the file use `The profile of a catalog AIM is
    ...    downloaded without deploying it`. Each scenario deploys its own, after clearing the
    ...    deployments this suite left behind so the one GPU the scenario needs is free.
    ...    Requires: a ready project with GPU quota for the selected AIM.
    ...    Sets: TEST_AIM_ID, TEST_PROFILE_YAML
    AIM deployments created by this suite are removed
    An AIM exists in system
    ${deploy_data}=    Valid AIM deploy data is prepared
    Deploy AIM request is sent and tracked    ${deploy_data}
    response status should be 202
    Deployed AIM reaches Running state
    The profile of the deployed AIM is downloaded

The profile of a catalog AIM is downloaded without deploying it
    [Documentation]    Downloads the selected catalog profile through the catalog export, so the
    ...    scenario needs no running deployment. Requires: TEST_AIM_PROFILE_NAME (set by
    ...    `An AIM exists in system`). Sets: TEST_PROFILE_YAML
    An AIM exists in system
    The catalog profile of the selected AIM is downloaded

The catalog profile of the selected AIM is downloaded
    [Documentation]    Requires: TEST_AIM_PROFILE_NAME. Sets: TEST_PROFILE_YAML
    ${profile_name}=    Get Variable Value    ${TEST_AIM_PROFILE_NAME}    ${None}
    Should Not Be Equal    ${profile_name}    ${None}
    ...    msg=No catalog profile was selected for the AIM, so there is nothing to download
    ${response}=    Get AIM Catalog Profile Export    ${profile_name}    expected_status=200
    ${content}=    Profile Content Of Export Response    ${response}
    VAR    ${TEST_PROFILE_YAML}    ${content}    scope=TEST

The user downloads the profile of the catalog AIM without deploying it
    The catalog profile of the selected AIM is downloaded

The downloaded profile names the catalog AIM and its serving settings
    [Documentation]    Requires: TEST_PROFILE_YAML, TEST_AIM_PROFILE_NAME.
    Profile Yaml Should Be Based On Profile    ${TEST_PROFILE_YAML}    ${TEST_AIM_PROFILE_NAME}

A running catalog AIM whose profile has been downloaded
    A downloaded profile of a catalog AIM

Deploy AIM request is sent and tracked
    [Documentation]    Deploys the selected AIM and records the deployment for cleanup whenever the
    ...    request is accepted, so a scenario that fails later cannot leave it behind.
    ...    Sets: TEST_RESPONSE, and TEST_AIM_ID when the request is accepted
    [Arguments]    ${deploy_data}
    ${namespace}=    Get Project Namespace
    ${response}=    Deploy AIM    ${TEST_AIM_NAME}    ${deploy_data}    ${namespace}    expected_status=any
    VAR    ${TEST_RESPONSE}    ${response}    scope=TEST
    ${service_id}=    Accepted Deployment Id    ${response}
    IF    $service_id
        VAR    ${TEST_AIM_ID}    ${service_id}    scope=TEST
        AIM deployment is recorded as created by this suite    ${service_id}    ${namespace}
    END

Profile content of AIM deployment
    [Documentation]    Returns the YAML of the profile the deployment resolved. Fails until the engine
    ...    has resolved one, so callers poll it.
    [Arguments]    ${service_id}    ${namespace}
    ${response}=    Get AIM Profile    ${service_id}    ${namespace}    expected_status=200
    ${content}=    Profile Content Of Export Response    ${response}
    RETURN    ${content}

The profile of the deployed AIM is downloaded
    [Documentation]    Downloads the profile of the current deployment, polling because the profile is
    ...    only available once the engine has resolved it.
    ...    Requires: TEST_AIM_ID. Sets: TEST_PROFILE_YAML
    Variable Should Exist    ${TEST_AIM_ID}    msg=TEST_AIM_ID is not set
    ${namespace}=    Get Project Namespace
    ${content}=    Wait Until Keyword Succeeds    5 min    10 sec
    ...    Profile content of AIM deployment    ${TEST_AIM_ID}    ${namespace}
    VAR    ${TEST_PROFILE_YAML}    ${content}    scope=TEST

Deploy AIM request is sent with the edited profile
    [Documentation]    Deploys the selected AIM with the given profile YAML as the whole profile.
    ...    ``release_source`` first removes every deployment the suite made, for scenarios that need
    ...    the new deployment to reach Running on the single GPU the source deployment holds; the
    ...    downloaded profile text is already in hand, so the source is no longer needed.
    ...    Sets: TEST_RESPONSE, TEST_AIM_ID
    [Arguments]    ${profile_yaml}    ${release_source}=${False}
    IF    ${release_source}
        AIM deployments created by this suite are removed
    END
    ${deploy_data}=    Valid AIM deploy data is prepared
    Set To Dictionary    ${deploy_data}    profileYaml=${profile_yaml}
    Deploy AIM request is sent and tracked    ${deploy_data}

Deploy AIM request is sent with the edited profile and the deployments counted
    [Documentation]    For refusals: remembers how many deployments the project has, then sends the
    ...    request, so the scenario can show the refusal created nothing.
    ...    Sets: TEST_DEPLOYMENT_COUNT_BEFORE, TEST_RESPONSE
    [Arguments]    ${profile_yaml}
    ${count}=    Number of deployments in the project
    VAR    ${TEST_DEPLOYMENT_COUNT_BEFORE}    ${count}    scope=TEST
    Deploy AIM request is sent with the edited profile    ${profile_yaml}

Number of deployments in the project
    ${namespace}=    Get Project Namespace
    ${response}=    List AIM Services    ${namespace}    expected_status=200    page_size=100
    ${count}=    Deployment Count Of List Response    ${response}
    RETURN    ${count}

The user changes the accelerator settings in the profile and deploys the model with it
    ${edited}=    Profile Yaml With Accelerator Model
    ...    ${TEST_PROFILE_YAML}    ${PROFILE_UNAVAILABLE_ACCELERATOR_MODEL}
    Deploy AIM request is sent with the edited profile    ${edited}
    response status should be 202

The new deployment targets the accelerator described in the profile
    [Documentation]    The profile the engine derives for the deployment asks for the edited
    ...    accelerator. No node has it, so the deployment never resolves that profile or reaches
    ...    Running; the derived profile is read directly instead. Requires: TEST_AIM_ID.
    ${cr}=    The deployed AIMService CR
    ${model}=    Wait Until Keyword Succeeds    3 min    10 sec
    ...    Accelerator model the engine derived for    ${cr}[metadata][name]    ${cr}[metadata][namespace]
    Should Be Equal    ${model}    ${PROFILE_UNAVAILABLE_ACCELERATOR_MODEL}
    ...    msg=The deployment should target the accelerator named in the profile

Accelerator model the engine derived for
    [Arguments]    ${service_name}    ${namespace}
    ${result}=    Run Process    kubectl    get    aimprofiles    -n    ${namespace}    -o    json    stderr=PIPE
    Should Be Equal As Integers    ${result.rc}    0
    ...    msg=kubectl get aimprofiles failed: ${result.stderr}
    ${model}=    Derived Profile Accelerator Model    ${result.stdout}    ${service_name}
    RETURN    ${model}

The user adds a container environment variable to the profile and deploys with it
    ${edited}=    Profile Yaml With Container Env
    ...    ${TEST_PROFILE_YAML}    ${PROFILE_CONTAINER_ENV_NAME}    ${PROFILE_CONTAINER_ENV_VALUE}
    Deploy AIM request is sent with the edited profile    ${edited}    release_source=${True}
    response status should be 202

The running deployment has that environment variable
    Deployed AIM reaches Running state
    The running inference pod should use engine env "${PROFILE_CONTAINER_ENV_NAME}" set to "${PROFILE_CONTAINER_ENV_VALUE}"

The user sets resource requests in the profile and deploys with it
    ${edited}=    Profile Yaml With Resource Requests
    ...    ${TEST_PROFILE_YAML}    ${PROFILE_REQUEST_CPU}    ${PROFILE_REQUEST_MEMORY}
    Deploy AIM request is sent with the edited profile    ${edited}    release_source=${True}
    response status should be 202

The deployment requests those resources
    Deployed AIM reaches Running state
    ${name}    ${namespace}=    Resolve deployed inference service
    Wait Until Keyword Succeeds    2 min    10 sec
    ...    Inference Pod Should Request Resources    ${name}    ${namespace}    ${PROFILE_REQUEST_CPU}    ${PROFILE_REQUEST_MEMORY}

A deployment created from an edited profile
    [Documentation]    Sets: TEST_AIM_ID of a deployment made from a profile edited by the user.
    A downloaded profile of a catalog AIM
    ${edited}=    Profile Yaml With Container Env
    ...    ${TEST_PROFILE_YAML}    ${PROFILE_CONTAINER_ENV_NAME}    ${PROFILE_CONTAINER_ENV_VALUE}
    Deploy AIM request is sent with the edited profile    ${edited}    release_source=${True}
    response status should be 202

The user downloads its profile and deploys the model with it unchanged
    [Documentation]    Keeps the first deployment's downloaded profile for comparison, then deploys
    ...    that text as it came. Sets: TEST_FIRST_PROFILE_YAML, TEST_AIM_ID
    The profile of the deployed AIM is downloaded
    VAR    ${TEST_FIRST_PROFILE_YAML}    ${TEST_PROFILE_YAML}    scope=TEST
    Deploy AIM request is sent with the edited profile    ${TEST_PROFILE_YAML}    release_source=${True}
    response status should be 202

The downloaded profile carries the edit
    [Documentation]    Without this a deployment that ignored the uploaded file would also download
    ...    the same profile as the first. Requires: TEST_FIRST_PROFILE_YAML.
    Profile Yaml Should Set Container Env
    ...    ${TEST_FIRST_PROFILE_YAML}    ${PROFILE_CONTAINER_ENV_NAME}    ${PROFILE_CONTAINER_ENV_VALUE}

The new deployment has the same settings as the first
    ${namespace}=    Get Project Namespace
    ${content}=    Wait Until Keyword Succeeds    5 min    10 sec
    ...    Profile content of AIM deployment    ${TEST_AIM_ID}    ${namespace}
    Profile Yaml Settings Should Match    ${TEST_FIRST_PROFILE_YAML}    ${content}

The deployment is marked as running a custom profile
    [Documentation]    Checks the custom-profile annotation in the deployment response, which is what
    ...    a client reads to tell that the deployment runs an edited profile; it does not render a
    ...    page. Requires: TEST_AIM_ID.
    ${response}=    Get AIM Service By ID    ${TEST_AIM_ID}    expected_status=200
    ${annotations}=    Evaluate    $response.json()['metadata'].get('annotations') or {}
    Dictionary Should Contain Item    ${annotations}    ${CUSTOM_PROFILE_ANNOTATION}    true
    ...    msg=The deployment should be marked as running a custom profile

The user changes the precision in the profile and tries to deploy with it
    ${edited}=    Profile Yaml With Different Precision    ${TEST_PROFILE_YAML}
    Deploy AIM request is sent with the edited profile and the deployments counted    ${edited}

The user adds a container environment variable that reads a secret and tries to deploy
    ${edited}=    Profile Yaml With Secret Container Env
    ...    ${TEST_PROFILE_YAML}    ${PROFILE_SECRET_ENV_NAME}    example-secret    example-key
    Deploy AIM request is sent with the edited profile and the deployments counted    ${edited}

The deployment is refused with an explanation of what cannot change
    The profile deployment should have been refused
    Should Contain    ${TEST_RESPONSE.text}    precision    ignore_case=True
    ...    msg=Refusal should name the setting at fault, got: ${TEST_RESPONSE.text}
    Should Contain    ${TEST_RESPONSE.text}    cannot be changed    ignore_case=True
    ...    msg=Refusal should say the setting cannot change per deployment, got: ${TEST_RESPONSE.text}

The deployment is refused because secret references are not supported
    [Documentation]    The text asserted is what only the secret-reference refusal says; the variable
    ...    named in the file would appear in any refusal. Requires: TEST_RESPONSE,
    ...    TEST_DEPLOYMENT_COUNT_BEFORE.
    The profile deployment should have been refused
    Should Contain    ${TEST_RESPONSE.text}    secret references are not supported    ignore_case=True
    ...    msg=Refusal should say secret references are not supported, got: ${TEST_RESPONSE.text}
    ${count}=    Number of deployments in the project
    Should Be Equal As Integers    ${count}    ${TEST_DEPLOYMENT_COUNT_BEFORE}
    ...    msg=A refused profile should not create a deployment

The user changes the model in the profile and tries to deploy with it
    ${edited}=    Profile Yaml With Other Aim Id    ${TEST_PROFILE_YAML}
    Deploy AIM request is sent with the edited profile and the deployments counted    ${edited}

The user asks for more GPUs through tensor parallelism than the profile requests and tries to deploy
    [Documentation]    The size is quoted, as a hand edit could leave it, so the check cannot rely on
    ...    the file writing a bare number.
    ${edited}=    Profile Yaml With Engine Arg    ${TEST_PROFILE_YAML}    tensor-parallel-size    64
    Deploy AIM request is sent with the edited profile and the deployments counted    ${edited}

The user sets the LoRA rank ceiling in the profile and tries to deploy
    ${edited}=    Profile Yaml With Engine Arg    ${TEST_PROFILE_YAML}    max_lora_rank    16
    Deploy AIM request is sent with the edited profile and the deployments counted    ${edited}

The user sets the accelerator count in the profile to ${count} and tries to deploy
    ${edited}=    Profile Yaml With Accelerator Count    ${TEST_PROFILE_YAML}    ${count}
    Deploy AIM request is sent with the edited profile and the deployments counted    ${edited}

A running deployment with a LoRA rank ceiling
    [Documentation]    A deployment serving adapters dynamically, whose rank ceiling the platform
    ...    manages. Clears the deployments the suite left behind first, so the one GPU it needs is
    ...    free. Sets: TEST_AIM_ID
    AIM deployments created by this suite are removed
    Deploy AIM request is sent with maximum LoRA adapter rank    ${16}
    response status should be 202
    Deployed AIM reaches Running state
    The deployment should honor the maximum LoRA adapter rank    ${16}

The user downloads the profile of the deployment
    The profile of the deployed AIM is downloaded

The downloaded profile does not set the LoRA rank ceiling
    Profile Yaml Should Not Set Engine Arg    ${TEST_PROFILE_YAML}    max-lora-rank

The deployment is refused and the message mentions "${text}"
    [Documentation]    Refused on the request itself, so nothing is created. Requires: TEST_RESPONSE,
    ...    TEST_DEPLOYMENT_COUNT_BEFORE.
    The profile deployment should have been refused
    Should Contain    ${TEST_RESPONSE.text}    ${text}    ignore_case=True
    ...    msg=Refusal should mention "${text}", got: ${TEST_RESPONSE.text}
    ${count}=    Number of deployments in the project
    Should Be Equal As Integers    ${count}    ${TEST_DEPLOYMENT_COUNT_BEFORE}
    ...    msg=A refused profile should not create a deployment

The profile deployment should have been refused
    [Documentation]    Refusals of the profile text are client errors decided on the request itself.
    ...    Requires: TEST_RESPONSE.
    Should Be True    400 <= ${TEST_RESPONSE.status_code} < 500
    ...    msg=Expected the deploy to be refused with a client error, got ${TEST_RESPONSE.status_code}: ${TEST_RESPONSE.text}
