# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       High-level workload testing keywords for AIRM.
...                 Provides business-logic level keywords for testing workload operations.
...                 Uses low-level kubectl and API keywords to implement higher-level testing scenarios.
Resource            kubectl_workloads.resource
Resource            kubectl_verification.resource
Resource            kubectl_priority_class.resource
Resource            api/workloads.resource
Resource            resources/api/common.resource
Resource            airm_projects.resource
Resource            airm_clusters.resource
Resource            common/airm_resource_cleanup.resource
Resource            resources/common/resource_lifecycle.resource
Resource            resources/common/resource_resolver.resource
Library             Collections
Library             String
Library             BuiltIn
Library             OperatingSystem


*** Variables ***
# Preemption workloads must outlive every wait the scenarios perform on them: settlement, the
# 3-minute admission and preemption polls, and the 2-minute negative observation windows. At the
# submit keyword's 600 s default a filler can run out its sleep mid-scenario, and a completed Job
# is then TTL-reaped into nothing — which reads as an incumbent that stopped holding its GPU, or
# vanished, in exactly the checks that exist to notice that.
${PREEMPTION_WORKLOAD_SLEEP_SECONDS}    ${3600}
# CREATED_WORKLOAD_IDS is lazy-initialized by Track Workload For Cleanup
@{CREATED_HELM_RELEASES}        # List to track helm releases for cleanup
${TEST_WORKLOAD_RELEASE_NAME}   ${EMPTY}
${TEST_WORKLOAD_ID}             ${EMPTY}


*** Keywords ***
Initialize Workload Tracking
    [Documentation]    Initializes helm release tracking list.
    ...    Workload IDs are lazy-initialized by Track Workload For Cleanup.
    @{empty_releases}=    Create List
    Set Suite Variable    ${CREATED_HELM_RELEASES}    ${empty_releases}
    Log    Helm release tracking initialized    DEBUG

# Given keywords - Setup and data preparation

A simple test workload is prepared
    [Documentation]    Prepares a simple test workload configuration.
    ...    Optional sleep_duration overrides the default 10s sleep in the job.
    ...    Returns: config dict with release_name, chart_path, type, and optional sleep_duration.
    [Arguments]    ${sleep_duration}=${NONE}
    ${unique_suffix}=    Generate Random String    6    [LOWER][NUMBERS]
    ${config}=    Create Dictionary
    ...    release_name=test-job-${unique_suffix}
    ...    chart_path=${CURDIR}/../test_workloads/simple-job
    ...    type=simple-job
    IF    $sleep_duration is not None
        Set To Dictionary    ${config}    sleep_duration=${sleep_duration}
    END
    RETURN    ${config}

A long-running workload is prepared
    [Documentation]    Prepares a long-running test workload configuration.
    ...    Returns: config dict with release_name, chart_path, type, and sleep_duration.
    ${unique_suffix}=    Generate Random String    6    [LOWER][NUMBERS]
    ${config}=    Create Dictionary
    ...    release_name=test-longrun-${unique_suffix}
    ...    chart_path=${CURDIR}/../test_workloads/long-running
    ...    type=long-running
    ...    sleep_duration=300
    RETURN    ${config}

A failing workload is prepared
    [Documentation]    Prepares a workload that will fail intentionally.
    ...    Returns: config dict with release_name, chart_path, and type.
    ${unique_suffix}=    Generate Random String    6    [LOWER][NUMBERS]
    ${config}=    Create Dictionary
    ...    release_name=test-fail-${unique_suffix}
    ...    chart_path=${CURDIR}/../test_workloads/failing-job
    ...    type=failing-job
    RETURN    ${config}

A GPU workload is prepared
    [Documentation]    Prepares a GPU test workload configuration.
    ...    Returns: config dict with release_name, chart_path, type, and gpu_count.
    [Arguments]    ${gpu_count}=2
    ${unique_suffix}=    Generate Random String    6    [LOWER][NUMBERS]
    ${config}=    Create Dictionary
    ...    release_name=test-gpu-${unique_suffix}
    ...    chart_path=${CURDIR}/../test_workloads/gpu-job
    ...    type=gpu-job
    ...    gpu_count=${gpu_count}
    RETURN    ${config}

# When keywords - Actions

Test workload is submitted via helm
    [Documentation]    Submits a test workload via helm to project namespace.
    ...    Accepts a config dict from a prepare keyword.
    ...    When wait_for_airm is True (default), polls AIRM API until workload appears.
    ...    When False, only submits to K8s without waiting for AIRM discovery.
    ...    Requires: config dict (from prepare keyword), TEST_PROJECT
    ...    Sets: TEST_WORKLOAD_RELEASE_NAME (always), TEST_WORKLOAD_ID (only when wait_for_airm=True)
    [Arguments]    ${config}    ${wait_for_airm}=${TRUE}
    ${chart_path}=    Get From Dictionary    ${config}    chart_path
    ${release_name}=    Get From Dictionary    ${config}    release_name
    ${type}=    Get From Dictionary    ${config}    type

    # Set test variable so downstream verification keywords work
    Set Test Variable    ${TEST_WORKLOAD_RELEASE_NAME}    ${release_name}

    ${values}=    Create Dictionary

    IF    '${type}' == 'gpu-job'
        ${gpu_count}=    Get From Dictionary    ${config}    gpu_count
        Set To Dictionary    ${values}    resources.requests.amd\.com/gpu=${gpu_count}
        Set To Dictionary    ${values}    resources.limits.amd\.com/gpu=${gpu_count}
    ELSE IF    '${type}' == 'cpu-limited'
        ${cpu_limit}=    Get From Dictionary    ${config}    cpu_limit
        Set To Dictionary    ${values}    resources.requests.cpu=${cpu_limit}
        Set To Dictionary    ${values}    resources.limits.cpu=${cpu_limit}
    ELSE IF    '${type}' == 'memory-limited'
        ${memory_limit}=    Get From Dictionary    ${config}    memory_limit
        Set To Dictionary    ${values}    resources.requests.memory=${memory_limit}
        Set To Dictionary    ${values}    resources.limits.memory=${memory_limit}
    END

    # Override sleep duration if specified in config
    ${has_sleep}=    Run Keyword And Return Status
    ...    Dictionary Should Contain Key    ${config}    sleep_duration
    IF    ${has_sleep}
        ${sleep}=    Get From Dictionary    ${config}    sleep_duration
        Set To Dictionary    ${values}    sleepDuration=${sleep}
    END

    ${release_result}=    Install workload via helm
    ...    ${chart_path}
    ...    ${release_name}
    ...    ${TEST_PROJECT}[name]
    ...    ${values}

    Append To List    ${CREATED_HELM_RELEASES}    ${release_name}:::${TEST_PROJECT}[name]
    Log    Submitted workload ${release_name} to namespace ${TEST_PROJECT}[name]    INFO

    IF    ${wait_for_airm}
        Wait Until Keyword Succeeds    2 min    5 sec
        ...    Find workload in AIRM API    ${release_name}
    END

    RETURN    ${TEST_WORKLOAD_ID}

Find workload in AIRM API
    [Documentation]    Find workload by release name in AIRM API (used with polling)
    ...    Matches workloads by display_name field (primary) based on API schema
    [Arguments]    ${release_name}

    Log    Polling for workload ${release_name} in AIRM API    TRACE
    ${response}=    Get workloads    expected_status=200
    ${response_json}=    Set variable    ${response.json()}
    ${workloads}=    Set variable    ${response_json['data']}

    FOR    ${workload}    IN    @{workloads}
        ${workload_id}=    Get From Dictionary    ${workload}    id
        ${display_name}=    Get From Dictionary    ${workload}    displayName    default=${EMPTY}

        # Match by display_name (this is the correct field per API schema)
        IF    '${display_name}' == '${release_name}'
            Set Test Variable    ${TEST_WORKLOAD_ID}    ${workload_id}
            Track Workload For Cleanup    ${workload_id}
            Log    Discovered workload ${release_name} in AIRM API with ID: ${workload_id}    INFO
            RETURN
        END
    END

    FAIL    Workload ${release_name} not found in AIRM API yet

Workload is deleted via kubectl
    [Documentation]    Deletes workload via helm uninstall.
    ...    Only performs the K8s deletion (helm uninstall). AIRM state verification
    ...    is a separate concern — use "workload should not exist in AIRM" if needed.
    ...    Uses TEST_WORKLOAD_RELEASE_NAME by default, or explicit release_name if provided.
    [Arguments]    ${release_name}=${TEST_WORKLOAD_RELEASE_NAME}
    Log    Deleting workload ${release_name} via helm    DEBUG
    ${success}=    Uninstall workload via helm    ${release_name}    ${TEST_PROJECT}[name]

    Should Be True    ${success}    msg=Failed to uninstall helm release
    Log    Deleted workload ${release_name} via kubectl    INFO

Verify workload deleted in AIRM
    [Documentation]    Verify workload is deleted in AIRM API (used with polling)
    Log    Polling for workload ${TEST_WORKLOAD_ID} deletion status    TRACE
    TRY
        ${response}=    Get workload    ${TEST_WORKLOAD_ID}    expected_status=any
        IF    ${response.status_code} == 404
            RETURN
        END
        ${status}=    Set Variable    ${response.json()['status']}
        Should Be Equal    ${status}    Deleted    msg=Workload not deleted yet: ${status}
    EXCEPT
        Log    Workload ${TEST_WORKLOAD_ID} not found (deleted)    DEBUG
    END

Workload is terminated
    [Documentation]    Terminates a running workload by deleting it
    Workload is deleted via kubectl

# Then keywords - Assertions

Workload status in AIRM should be "${expected_status}"
    [Documentation]    Verifies workload status matches expected value
    ...    Polls GET /workloads/{id} with periodic intervals
    Wait For Resource Status    Get workload    ${TEST_WORKLOAD_ID}    ${expected_status}    timeout=1 min    interval=2 sec

Verify workload status in AIRM
    [Documentation]    Helper to verify workload status (used with polling)
    [Arguments]    ${expected_status}    ${workload_id}=${None}

    ${id}=    Set Variable If    '${workload_id}' != '${None}'    ${workload_id}    ${TEST_WORKLOAD_ID}

    Verify Resource Status    Get workload    ${id}    ${expected_status}

Workload status should transition to "${expected_status}"
    [Documentation]    Waits for workload to transition to expected status.
    ...    Default timeout is 90 sec. Use longer timeout for preemption scenarios
    ...    where Kueue rescheduling and AIRM sync add latency.
    [Arguments]    ${workload_id}=${None}    ${timeout}=90 sec

    ${id}=    The workload    id=${workload_id}

    Wait For Resource Status    Get workload    ${id}    ${expected_status}    timeout=${timeout}    interval=3 sec

Workload should be preempted
    [Documentation]    Verifies workload was preempted/suspended
    ...    Waits for preemption to occur as it may take time for K8s to react
    [Arguments]    ${workload_id}=${None}    ${timeout}=2 min

    ${id}=    The workload    id=${workload_id}

    # Wait for workload to be preempted - give K8s time to react to quota pressure
    Wait Until Keyword Succeeds    ${timeout}    5 sec
    ...    Verify workload is preempted    ${id}

Verify workload is preempted
    [Documentation]    Helper to verify workload has been preempted
    [Arguments]    ${workload_id}

    ${response}=    Get workload    ${workload_id}    expected_status=200
    ${status}=    Set variable    ${response.json()['status']}
    Log    Checking workload ${workload_id} preemption status: ${status}    DEBUG

    # Preempted workloads should be Pending (waiting for resources)
    Should be true    '${status}' in ['Preempted', 'Suspended', 'Pending']
    ...    msg=Expected workload to be preempted but status is ${status}

Workload should be pending due to quota
    [Documentation]    Verifies workload is pending in AIRM due to quota enforcement
    ...    NOTE: We use AIRM API verification here because the test user doesn't have
    ...    permissions to query K8s resources directly (ResourceQuotas, Pod conditions, etc.)
    ...    The AIRM service monitors K8s quota enforcement and reflects it in workload status

    Wait For Resource Status    Get workload    ${TEST_WORKLOAD_ID}    Pending    timeout=1 min    interval=2 sec

Workload should exist in AIRM
    [Documentation]    Verifies workload exists in AIRM API
    ...    First discovers the workload by release name, then verifies it exists
    ...    NOTE: Extended timeout to allow for AIRM auto-discovery latency
    [Arguments]    ${workload_id}=${None}

    Wait Until Keyword Succeeds    3 min    1 sec
    ...    Find workload in AIRM API    ${TEST_WORKLOAD_RELEASE_NAME}
    Wait Until Keyword Succeeds    1 min    2 sec
    ...    Verify workload exists    ${workload_id}

Verify workload exists
    [Documentation]    Helper to verify workload exists (used with polling)
    [Arguments]    ${workload_id}=${None}

    ${id}=    The workload    id=${workload_id}

    Log    Polling for workload ${id} existence    TRACE
    ${response}=    Get workload    ${id}    expected_status=200
    Dictionary Should Contain Key    ${response.json()}    id
    Dictionary Should Contain Key    ${response.json()}    status
    Log    Verified workload ${id} exists    DEBUG

Workload should be displayed under the deployed name
    [Documentation]    The auto-discovered workload must appear under the name the user
    ...    deployed (the Helm release / Deployment name), never a hash-suffixed ReplicaSet or
    ...    Pod name generated by Kubernetes. Discovery messages for a Deployment and its
    ...    children race, so this asserts the display name converges on the owning name.
    ...    Uses TEST_WORKLOAD_ID and TEST_WORKLOAD_RELEASE_NAME.
    ${id}=    The workload
    ${response}=    Get workload    ${id}    expected_status=200
    ${display_name}=    Get From Dictionary    ${response.json()}    displayName
    Should Be Equal    ${display_name}    ${TEST_WORKLOAD_RELEASE_NAME}
    ...    msg=Workload shown as ${display_name}, expected the deployed name ${TEST_WORKLOAD_RELEASE_NAME}

Workload should not exist in AIRM
    [Documentation]    Verifies workload does not exist in AIRM API
    Wait For Resource Deletion    Get workload    ${TEST_WORKLOAD_ID}    timeout=1 min    interval=2 sec
    Log    Verified workload ${TEST_WORKLOAD_ID} does not exist    INFO

Verify workload not found
    [Documentation]    Helper to verify workload doesn't exist (used with polling)
    Resource Should Not Exist    Get workload    ${TEST_WORKLOAD_ID}

# Cleanup keywords
# Clean Up All Created Workloads is defined in airm_resource_cleanup.resource
#     ${workload_count}=    Get Length    ${CREATED_WORKLOAD_IDS}
#     ${release_count}=    Get Length    ${CREATED_HELM_RELEASES}
#
#     Log    Cleaning up ${release_count} helm releases and ${workload_count} AIRM workloads    INFO
#
#     FOR    ${release_info}    IN    @{CREATED_HELM_RELEASES}
#         ${parts}=    Split String    ${release_info}    :::
#         ${release_name}=    Get From List    ${parts}    0
#         ${namespace}=    Get From List    ${parts}    1
#
#         TRY
#             Log    Deleting helm release ${release_name} in namespace ${namespace}    DEBUG
#             Uninstall workload via helm    ${release_name}    ${namespace}
#             Log    Deleted helm release ${release_name}    INFO
#         EXCEPT    AS    ${error}
#             Log    Failed to delete helm release ${release_name}: ${error}    WARN
#         END
#     END
#
#     Clean Up All Created Workloads Via API
#
#     @{empty_releases}=    Create List
#     Set Suite Variable    ${CREATED_HELM_RELEASES}    ${empty_releases}
#     Log    Workload cleanup complete    INFO

# Kubernetes Resource Verification Keywords

Job should exist in project namespace
    [Documentation]    Verifies that the workload Job exists in the project namespace
    ...    This is the PRIMARY verification - the actual K8s resource must exist
    ${job}=    Job should exist in namespace    ${TEST_WORKLOAD_RELEASE_NAME}    ${TEST_PROJECT}[name]
    Log    Job ${TEST_WORKLOAD_RELEASE_NAME} exists in namespace ${TEST_PROJECT}[name]    INFO
    RETURN    ${job}

Deployment should exist in project namespace
    [Documentation]    Verifies that the workload Deployment exists in the project namespace
    ${deployment}=    Deployment should exist in namespace    ${TEST_WORKLOAD_RELEASE_NAME}    ${TEST_PROJECT}[name]
    Log    Deployment ${TEST_WORKLOAD_RELEASE_NAME} exists in namespace ${TEST_PROJECT}[name]    INFO
    RETURN    ${deployment}

Pod should exist for Job
    [Documentation]    Verifies that a Pod was created for the Job
    ${pod}=    kubectl_verification.Pod should exist for Job    ${TEST_WORKLOAD_RELEASE_NAME}    ${TEST_PROJECT}[name]
    Log    Pod exists for Job ${TEST_WORKLOAD_RELEASE_NAME}    INFO
    RETURN    ${pod}

Pod should exist for Deployment
    [Documentation]    Verifies that Pods were created for the Deployment
    ${pods}=    kubectl_verification.Pods should exist for Deployment    ${TEST_WORKLOAD_RELEASE_NAME}    ${TEST_PROJECT}[name]
    ${count}=    Get Length    ${pods}
    Log    ${count} Pod(s) exist for Deployment ${TEST_WORKLOAD_RELEASE_NAME}    INFO
    RETURN    ${pods}

Pod should transition to "Running"
    [Documentation]    Waits for the Job Pod to reach Running status
    kubectl_verification.Wait for Pod status    ${TEST_WORKLOAD_RELEASE_NAME}    ${TEST_PROJECT}[name]    Running    timeout=2 min
    Log    Pod for Job ${TEST_WORKLOAD_RELEASE_NAME} is Running    INFO

Deployment Pod should transition to "Running"
    [Documentation]    Waits for at least one Deployment Pod to reach Running status
    kubectl_verification.Wait for Deployment Pod status    ${TEST_WORKLOAD_RELEASE_NAME}    ${TEST_PROJECT}[name]    Running    timeout=2 min
    Log    At least one Pod for Deployment ${TEST_WORKLOAD_RELEASE_NAME} is Running    INFO

Job should complete successfully
    [Documentation]    Waits for the Job to complete successfully
    kubectl_verification.Job should complete successfully    ${TEST_WORKLOAD_RELEASE_NAME}    ${TEST_PROJECT}[name]    timeout=5 min
    Log    Job ${TEST_WORKLOAD_RELEASE_NAME} completed successfully    INFO

Job should fail
    [Documentation]    Waits for the Job to fail
    kubectl_verification.Job should fail    ${TEST_WORKLOAD_RELEASE_NAME}    ${TEST_PROJECT}[name]    timeout=5 min
    Log    Job ${TEST_WORKLOAD_RELEASE_NAME} failed as expected    INFO

Verify GPU capacity is exhausted
    [Documentation]    Polled helper: fails until Kueue has run out of quota, every admitted filler
    ...    could actually be placed, and no filler can still change state. Returns that settled
    ...    census of every filler Job — the baseline later preemption assertions are measured
    ...    against.
    ...    ``require_suspended=${False}`` is for a caller that already proved no quota remains, so
    ...    every filler may be admitted with none suspended.
    [Arguments]    ${job_names}    ${namespace}=${TEST_PROJECT}[name]    ${require_suspended}=${True}

    ${jobs}=    Get job snapshot in namespace    ${namespace}
    ${pods}=    Get pod snapshot in namespace    ${namespace}
    ${baseline}=    Assert quota is exhausted    ${jobs}    ${pods}    ${job_names}    ${require_suspended}
    RETURN    ${baseline}

At least "${expected_count}" workloads holding a GPU should be preempted
    [Documentation]    Then keyword: Verifies Kueue preempted ``expected_count`` workloads that were
    ...    actually holding a GPU, measured against a saturation baseline.
    ...
    ...    Takes the namespace and baseline explicitly so a scenario whose incumbents live in a
    ...    different project than the reclaiming one (quota preemption) uses the same assertion as
    ...    one where they share it (priority-class preemption).
    [Arguments]    ${namespace}    ${baseline}    ${description}=workload    ${timeout}=3 min

    ${preempted}=    Wait Until Keyword Succeeds    ${timeout}    5 sec
    ...    Verify workloads holding a GPU were preempted
    ...    ${namespace}    ${baseline}    ${description}    ${expected_count}
    RETURN    ${preempted}

Verify workloads holding a GPU were preempted
    [Documentation]    Polled helper for "At least N workloads holding a GPU should be preempted".
    [Arguments]    ${namespace}    ${baseline}    ${description}    ${expected_count}

    ${jobs}=    Get job snapshot in namespace    ${namespace}
    ${pods}=    Get pod snapshot in namespace    ${namespace}
    ${preempted}=    Assert gpu holding workloads were preempted
    ...    ${jobs}    ${pods}    ${baseline}    ${description}    ${expected_count}
    Log    Preempted ${description} workload(s): ${preempted}    INFO

    RETURN    ${preempted}

Project GPU quota is in force
    [Documentation]    Given keyword: Waits until the project's GPU quota actually governs what the
    ...    project may schedule, not merely what AIRM reports back.
    ...
    ...    Implemented as a wait for the namespace's ClusterQueue to carry the quota AIRM was given.
    ...
    ...    "Project quota is set to" polls the AIRM project response only; AIRM reconciles the
    ...    ClusterQueue afterwards. Anything that depends on the new quota being in force — not just
    ...    reading it — must wait for that second step, or Kueue judges the workload against the
    ...    previous quota and suspends it.
    ...
    ...    The fill path does not use this: it folds the same check into the read it sizes from, so
    ...    no window exists between checking and reading. Here the next operation is a workload
    ...    submission rather than a read, so a separate wait is the whole of what can be done — and
    ...    it is sound because a quota only moves toward the requested value.
    [Arguments]    ${namespace}    ${expected_gpu_quota}    ${timeout}=2 min

    Wait Until Keyword Succeeds    ${timeout}    5 sec
    ...    Verify cluster queue GPU quota    ${namespace}    ${expected_gpu_quota}

    Log    ClusterQueue for ${namespace} carries ${expected_gpu_quota} GPU(s)    INFO

A project with guaranteed GPU quota exists
    [Documentation]    Given keyword: Creates a project whose GPU quota is guaranteed to it, and
    ...    returns its namespace once that quota actually governs scheduling.
    ...
    ...    Must run before anything saturates the cohort, which is why it is a separate Given rather
    ...    than setup folded into the scenario. Quota that joins the cohort AFTER a filler has
    ...    saturated it becomes idle capacity the filler may borrow, so Kueue admits the filler the
    ...    fill deliberately leaves suspended — onto a cluster with no free GPU, leaving it admitted
    ...    but unplaceable. The reclaim can then take that workload rather than one holding a GPU,
    ...    and the guaranteed workload waits for hardware nobody freed.
    [Arguments]    ${project_suffix}    ${gpu_count}

    ${project}=    Test Name    ${project_suffix}
    A fresh project "${project}" with ${gpu_count} GPU quota and user access exists
    VAR    ${namespace}    ${TEST_PROJECT}[name]

    # Track namespace for cleanup
    @{namespaces}=    Get Variable Value    ${QUOTA_TEST_NAMESPACES}    @{EMPTY}
    Append To List    ${namespaces}    ${namespace}
    VAR    @{QUOTA_TEST_NAMESPACES}    @{namespaces}    scope=TEST

    # Kueue judges a submission against the ClusterQueue, and AIRM reconciles that after it answers
    # the quota request. Returning before the queue carries it lets Kueue see the old quota and
    # suspend the guaranteed workload, so the reclaim under test never happens.
    Project GPU quota is in force    ${namespace}    ${gpu_count}

    RETURN    ${namespace}

# Unified BDD-style Keywords for Priority Class Testing

Cluster GPU resources are exhausted with workloads
    [Documentation]    Given keyword: Saturates the project's Kueue quota with workloads of the
    ...    given priority, so the next workload cannot be admitted without preempting one of them.
    ...
    ...    The fill size is read from the project's ClusterQueue — its own GPU quota plus everything
    ...    it may borrow from its cohort — and one Job more is submitted so at least one stays
    ...    suspended. Kueue admits on quota alone, never on node capacity, so a fill sized from the
    ...    cluster's GPU count cannot guarantee the queue is saturated.
    [Arguments]    ${priority_class}=low

    # Start from a namespace whose earlier workloads have actually released their GPUs. Every test
    # in the suite fills this same namespace and teardown only deletes, which returns while the pods
    # are still terminating. Filling on top of them saturates the queue's quota with workloads the
    # scheduler cannot place, and preempting a workload that holds no GPU frees quota without
    # freeing hardware — so the workload under test is admitted and still never gets a GPU.
    Namespace should release its GPUs    ${TEST_PROJECT}[name]

    # The fill size is read from the ClusterQueue, and AIRM reconciles a quota change into Kueue
    # asynchronously — "Project quota is set to" only confirms AIRM's own view of it. Hand the
    # requested quota to the sizing read so it polls until the queue carries it and sizes from the
    # same listing; checking in a separate earlier step leaves a window to re-read a stale queue.
    ${quota}=    Get Variable Value    ${TEST_QUOTA_DATA}    ${None}
    IF    $quota is not None
        VAR    ${expected_gpu_quota}    ${quota}[gpuCount]
    ELSE
        VAR    ${expected_gpu_quota}    ${None}
    END

    ${job_target_count}=    Get GPU exhaustion job count for namespace
    ...    ${TEST_PROJECT}[name]    ${expected_gpu_quota}

    @{job_names}=    Create List

    FOR    ${i}    IN RANGE    ${job_target_count}
        ${job_name}=    Submit GPU job with priority class via kubectl
        ...    ${TEST_PROJECT}[name]    ${1}    ${priority_class}
        ...    sleep_seconds=${PREEMPTION_WORKLOAD_SLEEP_SECONDS}
        Append To List    ${job_names}    ${job_name}
        Log    Submitted ${priority_class} priority job ${i+1}/${job_target_count}: ${job_name}    INFO
    END

    # Wait for Kueue to admit jobs until the queue's quota is exhausted, and capture the state of
    # every filler at that moment. Preemption is only observable as a transition out of the set
    # holding a GPU: the jobs the fill itself suspended were never running, so asserting on a
    # suspended count would be satisfied before the preempting workload is even submitted.
    ${baseline}=    Wait Until Keyword Succeeds    3 min    5 sec
    ...    Verify GPU capacity is exhausted    ${job_names}

    # Store the saturation baseline for later verification.
    IF    "${priority_class}" == "low"
        Set test variable    ${TEST_LOW_PRIORITY_BASELINE}    ${baseline}
    ELSE IF    "${priority_class}" == "medium"
        Set test variable    ${TEST_MEDIUM_PRIORITY_BASELINE}    ${baseline}
    ELSE IF    "${priority_class}" == "high"
        Set test variable    ${TEST_HIGH_PRIORITY_BASELINE}    ${baseline}
    END

    Set test variable    ${TEST_FILLER_JOB_NAMES}    ${job_names}
    Set test variable    ${TEST_FILLER_NAMESPACE}    ${TEST_PROJECT}[name]
    Set test variable    ${TEST_FILLER_PRIORITY}    ${priority_class}

    ${running}=    Gpu holding jobs    ${baseline}
    ${running_count}=    Get Length    ${running}
    Log    Project quota exhausted (${job_target_count} ${priority_class} priority single-GPU jobs, ${running_count} holding a GPU)    INFO

A "${priority_class}" priority GPU workload is submitted
    [Documentation]    When keyword: Submits a GPU workload with specified priority class.
    ...    Returns immediately after kubectl job creation.
    ...    Subsequent verification steps poll for job status and preemption.
    ...    Returns the job name for explicit variable passing.
    [Arguments]    ${gpu_count}=1

    Filler fill still exhausts the queue

    ${job_name}=    Submit GPU job with priority class via kubectl
    ...    ${TEST_PROJECT}[name]    ${gpu_count}    ${priority_class}
    ...    sleep_seconds=${PREEMPTION_WORKLOAD_SLEEP_SECONDS}

    # Store job name in both generic and priority-specific variables
    Set test variable    ${TEST_JOB_NAME}    ${job_name}
    VAR    ${TEST_CHALLENGER_PRIORITY}    ${priority_class}    scope=TEST
    VAR    ${TEST_CHALLENGER_GPU_COUNT}    ${gpu_count}    scope=TEST
    IF    "${priority_class}" == "low"
        Set test variable    ${TEST_LOW_PRIORITY_JOB_NAME}    ${job_name}
    ELSE IF    "${priority_class}" == "medium"
        Set test variable    ${TEST_MEDIUM_PRIORITY_JOB_NAME}    ${job_name}
    ELSE IF    "${priority_class}" == "high"
        Set test variable    ${TEST_HIGH_PRIORITY_JOB_NAME}    ${job_name}
    END

    Log    Submitted ${priority_class} priority workload: ${job_name}    INFO
    RETURN    ${job_name}

Filler fill still exhausts the queue
    [Documentation]    Re-asserts saturation immediately before the challenger is submitted, and
    ...    tops the fill up if the queue can admit more. "A filler is suspended" proves saturation at
    ...    one instant only: the cohort can gain capacity afterwards, and a challenger submitted then
    ...    is admitted by borrowing it instead of preempting anyone — a scenario that stops
    ...    exercising preemption while looking like it ran. Does nothing when no fill was made.

    ${names}=    Get Variable Value    ${TEST_FILLER_JOB_NAMES}    ${None}
    IF    $names is None    RETURN
    ${filler_priority}=    Get Variable Value    ${TEST_FILLER_PRIORITY}    low
    # The fill's own project, which is not the challenger's when the two live in different
    # projects (quota preemption).
    ${namespace}=    Get Variable Value    ${TEST_FILLER_NAMESPACE}

    # Each pass tops the fill up and re-settles; the loop is bounded so a queue that keeps gaining
    # capacity fails visibly. The read after the last pass lets a refill that just saturated the
    # queue return instead of failing.
    FOR    ${attempt}    IN RANGE    3
        ${extra}=    Filler top up count    ${namespace}    ${names}
        IF    ${extra} == 0
            ${baseline}=    Wait Until Keyword Succeeds    3 min    5 sec
            ...    Verify GPU capacity is exhausted    ${names}    ${namespace}    require_suspended=${False}
            VAR    ${TEST_${filler_priority.upper()}_PRIORITY_BASELINE}    ${baseline}    scope=TEST
            RETURN
        END
        Log    Queue gained capacity after saturation; submitting ${extra} more ${filler_priority} fillers    WARN
        FOR    ${i}    IN RANGE    ${extra}
            ${filler}=    Submit GPU job with priority class via kubectl
            ...    ${namespace}    ${1}    ${filler_priority}
            ...    sleep_seconds=${PREEMPTION_WORKLOAD_SLEEP_SECONDS}
            Append To List    ${names}    ${filler}
        END
        ${baseline}=    Wait Until Keyword Succeeds    3 min    5 sec
        ...    Verify GPU capacity is exhausted    ${names}    ${namespace}
        VAR    ${TEST_${filler_priority.upper()}_PRIORITY_BASELINE}    ${baseline}    scope=TEST
    END
    ${extra}=    Filler top up count    ${namespace}    ${names}
    IF    ${extra} == 0    RETURN
    Fail    Queue kept gaining capacity; could not hold it saturated before submitting the challenger

Filler top up count
    [Documentation]    Returns how many more fillers the filler project's queue needs to be
    ...    saturated, zero when it already is. The decision and the cap on the cumulative fill live
    ...    in the library so they are unit-tested.
    [Arguments]    ${namespace}    ${filler_names}

    ${cluster_queue}=    Get cluster queue for namespace    ${namespace}
    ${listing}=    Get cluster queue listing
    ${filler_count}=    Get Length    ${filler_names}
    ${extra}=    Top up job count    ${listing}    ${cluster_queue}    ${filler_count}
    RETURN    ${extra}

The filler project is still saturated
    [Documentation]    Re-asserts saturation right before the guaranteed project asks for its GPU,
    ...    and refreshes the stored baseline if the fill had to be topped up. A cohort peer can
    ...    release a GPU after the fill settled, and the reclaim is then satisfied by that slot
    ...    instead of by evicting a filler.

    Filler fill still exhausts the queue
    ${baseline}=    Priority class saturation baseline    low
    VAR    ${FILLER_BASELINE}    ${baseline}    scope=TEST

Workload should be running
    [Documentation]    Then keyword: Verifies that a workload reaches Running state.
    ...    Polls because admission is asynchronous: after a higher-priority workload is submitted,
    ...    Kueue must preempt the incumbent, admit this workload, and the pod must schedule and start.
    ...    That cycle takes tens of seconds, so a single-pass check races Kueue's preemption latency.
    ...    Uses TEST_JOB_NAME by default, or explicit job_name if provided.
    ...
    ...    The 3 min default deliberately exceeds the 2 min default of the polling keyword it
    ...    calls: that one is sized for an ordinary admission, while this check is reached after
    ...    a preemption, which adds an eviction and a re-admission to the same wait. Callers
    ...    passing an explicit timeout are unaffected either way.
    [Arguments]    ${job_name}=${None}    ${timeout}=3 min

    IF    $job_name != $None
        VAR    ${resolved_name}    ${job_name}
    ELSE
        VAR    ${resolved_name}    ${TEST_JOB_NAME}
    END
    Kubectl job should be running    ${TEST_PROJECT}[name]    ${resolved_name}    timeout=${timeout}
    Log    Workload ${resolved_name} is running    INFO

At least one "${priority_class}" priority workload should be suspended
    [Documentation]    Then keyword: Verifies a workload of the given priority that was HOLDING A GPU
    ...    got preempted.
    ...
    ...    Checked against the set captured when the queue was saturated, not against a suspended
    ...    count. Saturating the queue is itself what suspends a workload, so a count is already
    ...    satisfied before the preempting workload is submitted and the assertion proves nothing.
    ...
    ...    Polls because Kueue writes the Suspended condition asynchronously after eviction;
    ...    a single-pass check races that preemption latency.
    [Arguments]    ${timeout}=3 min

    VAR    ${PREEMPTION_PRIORITY_CLASS}    ${priority_class}    scope=TEST
    VAR    ${PREEMPTION_TIMEOUT}    ${timeout}    scope=TEST
    Retry when contention premise is lost    ${TEST_PROJECT}[name]
    ...    Priority challenger baseline    Priority challenger preempted a workload    Recreate the priority challenger

Priority challenger baseline
    ${baseline}=    Priority class saturation baseline    ${PREEMPTION_PRIORITY_CLASS}
    RETURN    ${baseline}

Priority challenger preempted a workload
    [Arguments]    ${baseline}

    At least "${1}" workloads holding a GPU should be preempted
    ...    ${TEST_PROJECT}[name]    ${baseline}    ${PREEMPTION_PRIORITY_CLASS} priority    timeout=${PREEMPTION_TIMEOUT}

Recreate the priority challenger
    [Documentation]    Replaces a challenger admitted without preempting anyone and verifies the
    ...    replacement runs, so an admission failure is not mistaken for lost contention.

    Challenger job should be deleted and its quota released    ${TEST_PROJECT}[name]    ${TEST_JOB_NAME}
    Filler fill still exhausts the queue
    ${challenger}=    Get Variable Value    ${TEST_CHALLENGER_PRIORITY}    ${None}
    ${gpu_count}=    Get Variable Value    ${TEST_CHALLENGER_GPU_COUNT}    ${1}
    ${job_name}=    Submit GPU job with priority class via kubectl
    ...    ${TEST_PROJECT}[name]    ${gpu_count}    ${challenger}
    ...    sleep_seconds=${PREEMPTION_WORKLOAD_SLEEP_SECONDS}
    VAR    ${TEST_JOB_NAME}    ${job_name}    scope=TEST
    Kubectl job should be running    ${TEST_PROJECT}[name]    ${job_name}    timeout=${PREEMPTION_TIMEOUT}

The guaranteed project reclaims a GPU from the filler
    [Documentation]    Verifies the guaranteed project's workload took a GPU by preempting a filler,
    ...    re-creating the contention (bounded) when the cohort gained capacity and the workload was
    ...    admitted by borrowing it. Any other failure, and the last attempt, fail as they are.
    ...    The priority class and GPU count are those the guaranteed workload was submitted with, so
    ...    the replacement asks for exactly what the scenario asked for.
    [Arguments]    ${guaranteed_namespace}    ${guaranteed_job}    ${priority_class}=low    ${gpu_count}=${1}

    VAR    ${GUARANTEED_NAMESPACE}    ${guaranteed_namespace}    scope=TEST
    VAR    ${GUARANTEED_JOB}    ${guaranteed_job}    scope=TEST
    VAR    ${GUARANTEED_PRIORITY}    ${priority_class}    scope=TEST
    VAR    ${GUARANTEED_GPU_COUNT}    ${gpu_count}    scope=TEST
    Retry when contention premise is lost    ${FILLER_NAMESPACE}
    ...    Quota filler baseline    Fillers were reclaimed    Recreate the guaranteed workload

Quota filler baseline
    RETURN    ${FILLER_BASELINE}

Fillers were reclaimed
    [Arguments]    ${baseline}

    At least "${1}" workloads holding a GPU should be preempted
    ...    ${FILLER_NAMESPACE}    ${baseline}    filler

Recreate the guaranteed workload
    Challenger job should be deleted and its quota released    ${GUARANTEED_NAMESPACE}    ${GUARANTEED_JOB}
    The filler project is still saturated
    ${job}=    Submit GPU job with priority class via kubectl
    ...    ${GUARANTEED_NAMESPACE}    ${GUARANTEED_GPU_COUNT}    ${GUARANTEED_PRIORITY}
    ...    sleep_seconds=${PREEMPTION_WORKLOAD_SLEEP_SECONDS}
    VAR    ${GUARANTEED_JOB}    ${job}    scope=TEST
    Kubectl job should be running    ${GUARANTEED_NAMESPACE}    ${job}    timeout=3 min

Priority class saturation baseline
    [Documentation]    Returns the state every filler Job was in once the queue was saturated.
    ...    Preemption assertions compare against this, because only a transition out of the set
    ...    that held a GPU distinguishes preemption from the workloads the fill itself suspended.
    [Arguments]    ${priority_class}

    VAR    ${baseline_var}    TEST_${priority_class.upper()}_PRIORITY_BASELINE
    ${baseline}=    Get Variable Value    \${${baseline_var}}    ${None}

    IF    ${baseline} is ${None}
        Fail    No ${priority_class} priority workloads found. TEST variable ${baseline_var} not set.
    END

    RETURN    ${baseline}

Workload should stay refused while no "${priority_class}" priority workload is preempted
    [Documentation]    Then keyword: Holds both halves of the negative claim over ONE window — the
    ...    submitted workload is refused a GPU and stays refused, and every incumbent that held a
    ...    GPU when the batch settled still holds one.
    ...    Uses TEST_JOB_NAME by default, or explicit job_name if provided.
    ...
    ...    "Refused" specifically, not "does not have one": the workload must be suspended, which is
    ...    how Kueue declines admission. A workload the scheduler has not ruled on may take a GPU
    ...    moments later, so accepting that would conclude "not admitted" from "we do not know yet".
    ...    An admitted workload whose pod cannot be placed is not a refusal either — its quota is
    ...    already spent, so the queue had room and this scenario's premise did not hold.
    ...
    ...    Incumbents are measured against the set occupying a GPU when the batch settled — pods
    ...    bound to a node, whether or not their containers have started — and only a transition to
    ...    Suspended counts as preemption. Counting suspended workloads cannot express this: the
    ...    fill itself suspends one, so a count is satisfied by the setup's own leftovers. An
    ...    incumbent that ended on its own is not a victim, and one that has vanished is reported
    ...    separately as unobservable.
    ...
    ...    Both are claims about the SAME period, so they share one window and one pair of
    ...    snapshots per sample. Observed in sequence instead, each would be unwatched while the
    ...    other ran: a workload admitted after its own window closed would pass. Reading both from
    ...    one snapshot pair also stops them describing different moments.
    ...
    ...    Held over a window rather than sampled once, because a negative assertion read
    ...    immediately is satisfied by Kueue not having acted YET — it would pass on a cluster where
    ...    a same-priority workload does preempt, just more slowly than the read. Two minutes is
    ...    shorter than the positive checks' 3-minute wait on purpose: those wait for something to
    ...    happen and must not give up early, while this one pays its full duration on every run.
    [Arguments]    ${job_name}=${None}    ${observe}=2 min    ${interval}=10 sec

    Clear latched violation
    IF    $job_name != $None
        VAR    ${resolved_name}    ${job_name}
    ELSE
        VAR    ${resolved_name}    ${TEST_JOB_NAME}
    END
    ${baseline}=    Priority class saturation baseline    ${priority_class}
    ${deadline}=    Observation deadline    ${observe}
    ${budget}=    Observation retry budget    ${observe}    ${interval}

    Wait Until Keyword Succeeds    ${budget}    ${interval}
    ...    Verify refusal and incumbents held until
    ...    ${deadline}    ${resolved_name}    ${baseline}    ${priority_class} priority

    ${running}=    Gpu holding jobs    ${baseline}
    ${count}=    Get Length    ${running}
    ${summary}=    Catenate    Workload ${resolved_name} stayed unadmitted across ${observe}, and all
    ...    ${count} ${priority_class} priority workloads that held a GPU still hold one
    Log    ${summary}    INFO

Verify refusal and incumbents held until
    [Documentation]    One observation of both negative invariants, plus the window check that makes
    ...    the enclosing Wait Until Keyword Succeeds hold them rather than wait for them.
    ...
    ...    A violation is LATCHED, not merely raised. Wait Until Keyword Succeeds forgives a failure
    ...    that a later retry does not repeat, so without the latch a workload that took a GPU and
    ...    then lost it again inside the window would leave the hold passing. The invariant is
    ...    "never violated during the window", not "not violated at the end of it".
    ...
    ...    Both invariants are read from the same two snapshots, so a sample cannot report a
    ...    refusal and an eviction that were true at different instants.
    [Arguments]    ${deadline}    ${job_name}    ${baseline}    ${description}

    Observed violation should not be latched

    ${jobs}=    Get job snapshot in namespace    ${TEST_PROJECT}[name]
    ${pods}=    Get pod snapshot in namespace    ${TEST_PROJECT}[name]

    ${refusal_verdict}    ${refusal_message}=    Observe workload refusal    ${jobs}    ${pods}    ${job_name}
    ${incumbent_verdict}    ${incumbent_message}=    Observe incumbents kept their gpus
    ...    ${jobs}    ${pods}    ${baseline}    ${description}

    # Both verdicts are read from the snapshot pair before either can fail this sample. Failing on
    # the first one abandons the second: an undecided refusal — a workload with no pod yet — would
    # discard an eviction the same snapshot already shows, and the latch that makes the hold an
    # invariant would never record it.
    Latch a violation    ${refusal_verdict}    ${refusal_message}
    Latch a violation    ${incumbent_verdict}    ${incumbent_message}
    Observed violation should not be latched

    Sample should be decided    ${refusal_verdict}    ${refusal_message}
    Sample should be decided    ${incumbent_verdict}    ${incumbent_message}

    Observation window should have closed    ${deadline}

Clear latched violation
    [Documentation]    Starts an observation window with no violation carried over from an earlier one.
    VAR    ${OBSERVED_VIOLATION}    ${None}    scope=TEST

Observed violation should not be latched
    [Documentation]    Re-raises a violation seen earlier in this observation window.
    ...    Without this, Wait Until Keyword Succeeds would forgive a breach that a later sample does
    ...    not repeat, and the hold would pass despite the invariant having been broken.
    ${latched}=    Get Variable Value    ${OBSERVED_VIOLATION}    ${None}
    IF    $latched is not None
        Fail    ${latched}
    END

Latch a violation
    [Documentation]    Records a VIOLATED verdict WITHOUT failing the sample, so a sibling
    ...    observation taken from the same snapshot is still evaluated. Whatever is latched here is
    ...    raised by "Observed violation should not be latched".
    ...
    ...    Latching rather than raising is what makes the hold an invariant: Wait Until Keyword
    ...    Succeeds forgives a failure that a later retry does not repeat, so a workload that took a
    ...    GPU and then lost it again inside the window would otherwise leave the hold passing. The
    ...    invariant is "never violated during the window", not "not violated at the end of it".
    ...
    ...    The FIRST breach wins. A later one does not overwrite it, so the reported failure is the
    ...    one that broke the hold rather than whichever observation happened to run last.
    [Arguments]    ${verdict}    ${message}

    ${violated}=    Is violation    ${verdict}
    ${latched}=    Get Variable Value    ${OBSERVED_VIOLATION}    ${None}
    IF    ${violated} and $latched is None
        VAR    ${OBSERVED_VIOLATION}    ${message}    scope=TEST
    END

Sample should be decided
    [Documentation]    Fails WITHOUT latching when an observation could not rule either way, so the
    ...    wrapper keeps polling. Right after submission a workload has no pod yet, and latching that
    ...    first sample would doom the window before the cluster has answered — the scenario would
    ...    then fail every run regardless of what the product does.
    ...
    ...    Call only after latched violations have been raised: a violated verdict is also "not
    ...    satisfied", so reaching here with one would report a breach as a mere retry.
    [Arguments]    ${verdict}    ${message}

    ${satisfied}=    Is satisfied    ${verdict}
    IF    not ${satisfied}
        Fail    ${message}
    END

Observation deadline
    [Documentation]    Returns the monotonic instant an observation window closes.
    [Arguments]    ${observe}

    ${deadline}=    Evaluate
    ...    time.monotonic() + robot.utils.timestr_to_secs($observe)    modules=time, robot.utils
    RETURN    ${deadline}

Observation retry budget
    [Documentation]    Seconds the enclosing Wait Until Keyword Succeeds may spend: the observation
    ...    window plus two intervals of slack, so the last sample after the deadline still lands.
    [Arguments]    ${observe}    ${interval}

    ${budget}=    Evaluate
    ...    robot.utils.timestr_to_secs($observe) + 2 * robot.utils.timestr_to_secs($interval)    modules=robot.utils
    RETURN    ${budget}

Observation window should have closed
    [Documentation]    Fails while an observation window is still open, so the enclosing Wait Until
    ...    Keyword Succeeds keeps re-checking the invariant instead of accepting the first sample.
    [Arguments]    ${deadline}

    ${remaining}=    Evaluate    max(0, ${deadline} - time.monotonic())    modules=time
    Should Be True    ${remaining} <= 0
    ...    msg=Invariant still holds, but the observation window has ${remaining} s left to run

# API-based workload keywords (merged from former catalog_workloads.resource)

Workload is submitted with manifest via AIRM API
    [Documentation]    Submits a workload via AIRM API using POST /workloads with direct manifest.
    ...    This is the preferred method for testing workload submission without charts.
    ...    Requires: TEST_PROJECT_ID
    ...    Sets: TEST_WORKLOAD_ID, TEST_RESPONSE
    [Arguments]             ${manifest_path}=${CURDIR}/../test_data/manifests/test-deployment.yaml    ${display_name}=test-workload    ${workload_type}=CUSTOM

    # Verify project exists
    Should Not Be Equal     ${TEST_PROJECT_ID}    ${None}    msg=TEST_PROJECT_ID not set. Create a project first.

    # Submit workload with manifest
    ${response}=            Submit workload with manifest
    ...                     manifest_path=${manifest_path}
    ...                     project_id=${TEST_PROJECT_ID}
    ...                     display_name=${display_name}
    ...                     workload_type=${workload_type}
    ...                     expected_status=200

    # Verify creation succeeded
    Should Be Equal As Integers    ${response.status_code}    200
    ...    msg=Failed to submit workload with manifest. Status: ${response.status_code}, Body: ${response.text}

    ${json}=                Set Variable    ${response.json()}
    Dictionary Should Contain Key    ${json}    id    msg=Workload response missing 'id' field
    ${workload_id}=         Get From Dictionary    ${json}    id
    Set Test Variable       ${TEST_WORKLOAD_ID}    ${workload_id}
    Set Test Variable       ${TEST_RESPONSE}    ${response}

    Track Workload For Cleanup    ${workload_id}

    Log                     Submitted workload with manifest via AIRM API, ID: ${workload_id}    INFO
    RETURN    ${response}

Workload should be visible via API
    [Documentation]    Verifies that the workload is visible via GET /workloads/{id}
    ...    Polls for workload to appear in database to handle async operations
    Should Not Be Equal     ${TEST_WORKLOAD_ID}    ${None}    msg=TEST_WORKLOAD_ID not set. Submit workload first.

    Wait Until Keyword Succeeds    10 sec    1 sec
    ...    Workload is in database

    Log                     Workload ${TEST_WORKLOAD_ID} is visible via API    INFO

Workload is in database
    [Documentation]    Verifies workload exists in database via API
    ...    Used with polling to wait for async workload creation
    Log                     Polling for workload ${TEST_WORKLOAD_ID} in database    TRACE
    ${response}=            Get workload    ${TEST_WORKLOAD_ID}    expected_status=200
    Set Test Variable       ${TEST_RESPONSE}    ${response}

Workload should have valid ID and status via API
    [Documentation]    Verifies workload response contains valid id and status fields
    Should Not Be Equal     ${TEST_RESPONSE}    ${None}    msg=Response not set. Call 'workload should be visible via API' first.

    ${json}=                Set Variable    ${TEST_RESPONSE.json()}
    Dictionary Should Contain Key    ${json}    id
    Dictionary Should Contain Key    ${json}    status

    ${workload_id}=         Get From Dictionary    ${json}    id
    ${status}=              Get From Dictionary    ${json}    status

    Log                     Workload has valid ID: ${workload_id}, Status: ${status}    INFO

"${count}" workloads should be visible via API list endpoint
    [Documentation]    Verifies that the specified number of workloads are visible via GET /workloads in the current project
    ...    Uses TEST_PROJECT_ID to filter workloads from this test only
    ${count_int}=           Convert To Integer    ${count}

    # Get all workloads and count those in current project
    ${response}=            Get workloads    expected_status=200
    ${all_workloads}=       Set Variable    ${response.json()['data']}

    # Count workloads belonging to current project
    ${project_workload_count}=    Set Variable    ${0}
    FOR    ${workload}    IN    @{all_workloads}
        IF    "${workload['projectId']}" == "${TEST_PROJECT_ID}"
            ${project_workload_count}=    Evaluate    ${project_workload_count} + 1
        END
    END

    Should Be Equal As Integers    ${project_workload_count}    ${count_int}
    ...    msg=Expected ${count_int} workloads in project ${TEST_PROJECT_ID}, found ${project_workload_count}

    Log                     Found ${project_workload_count} workloads in project ${TEST_PROJECT_ID} via API    INFO

Workload is deleted via AIRM API
    [Documentation]    Deletes the workload via DELETE /workloads/{id}
    Should Not Be Equal     ${TEST_WORKLOAD_ID}    ${None}    msg=TEST_WORKLOAD_ID not set. Submit workload first.

    ${response}=            Delete workload    ${TEST_WORKLOAD_ID}    expected_status=204

    Log                     Deleted workload ${TEST_WORKLOAD_ID} via AIRM API    INFO

Workload should report a deletion status via API
    [Documentation]    Waits until an out-of-band workload deletion reaches AIRM's soft-delete state.
    ...    AIRM reconciles helm/kubectl deletion asynchronously, so a single immediate GET races
    ...    the reconciler. Poll until the workload reports Deleting or Deleted.
    Should Not Be Equal    ${TEST_WORKLOAD_ID}    ${None}    msg=TEST_WORKLOAD_ID not set.
    Wait Until Keyword Succeeds    2 min    5 sec
    ...    Workload status should be Deleting or Deleted via API

Workload status should be Deleting or Deleted via API
    [Documentation]    One polling attempt for "Workload should report a deletion status via API".
    ${response}=    Get workload    ${TEST_WORKLOAD_ID}    expected_status=200
    VAR    ${json}    ${response.json()}
    Dictionary Should Contain Key    ${json}    status
    ${status}=    Get From Dictionary    ${json}    status
    Should Match Regexp    ${status}    ^(Deleting|Deleted)$
    ...    msg=Expected workload status to be Deleting or Deleted, but got ${status}
    Log    Workload ${TEST_WORKLOAD_ID} has deletion status: ${status}    INFO

# Workload Status Verification Keywords (API-based)

Workload status in response should be "${expected_status}"
    [Documentation]    Verifies the workload response has the expected status
    ...    Checks the response (either from creation or from a GET request)
    ${json}=                Set Variable    ${TEST_RESPONSE.json()}
    Dictionary Should Contain Key    ${json}    status
    ${status}=              Get From Dictionary    ${json}    status
    Should Be Equal         ${status}    ${expected_status}
    ...    msg=Expected workload status to be ${expected_status}, but got ${status}
    Log                     Workload status: ${status}    INFO

Workload should transition to "${expected_status}"
    [Documentation]    Waits for workload to transition to expected status
    ...    Polls the workload endpoint until status becomes expected value.
    ...    Fetches fresh state after success so ${TEST_RESPONSE} is up to date.
    Wait For Resource Status    Get workload    ${TEST_WORKLOAD_ID}    ${expected_status}
    ${response}=    Get workload    ${TEST_WORKLOAD_ID}    expected_status=200
    Set Test Variable    ${TEST_RESPONSE}    ${response}

Verify workload has status "${expected_status}"
    [Documentation]    Helper keyword to verify workload status (used with polling)
    Verify Resource Status    Get workload    ${TEST_WORKLOAD_ID}    ${expected_status}
