# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Priority class-specific kubectl operations for workload preemption tests.
...
...                 Kaiwo's idle GPU pre-emption only applies to Deployment-backed pods — it creates
...                 GpuWorkload resources that track GPU utilization per pod and pre-empts the owning
...                 Deployment when utilization stays below the namespace threshold after the grace period.
...                 Plain batch Jobs are not tracked by Kaiwo and will never be pre-empted this way.
Resource            resources/common/resource_resolver.resource
Resource            resources/api/common.resource
Library             Process
Library             ../libraries/KueueQuota.py
Library             ../libraries/PreemptionJobs.py


*** Keywords ***
Submit GPU job with priority class via kubectl
    [Documentation]    Submits a GPU Job directly via kubectl, optionally with a Kueue priority class label.
    ...    When priority_class is None, the priority-class label is omitted from the Job metadata.
    ...
    ...    ``sleep_seconds`` is also the Job's activeDeadlineSeconds. For a pod that reaches its
    ...    sleep the two are interchangeable — the sleep ends the Job on its own — so the deadline
    ...    changes nothing in the normal case. What it bounds is a Job whose pod never gets that
    ...    far: stuck pulling an image, or crash-looping before the command runs, holding its GPU
    ...    reservation until something deletes it. The clock starts when Kueue admits the Job, so
    ...    a filler the scenario leaves suspended is not covered by it.
    [Arguments]    ${namespace}    ${gpu_count}    ${priority_class}=${None}    ${sleep_seconds}=600

    ${unique_suffix}=    Generate random string    6    [LOWER][NUMBERS]
    IF    $priority_class != $None
        ${job_name}=    Set variable    gpu-job-${priority_class}-${unique_suffix}
        ${priority_label}=    Set variable    ${SPACE}${SPACE}${SPACE}${SPACE}kueue.x-k8s.io/priority-class: ${priority_class}
    ELSE
        ${job_name}=    Set variable    gpu-job-${unique_suffix}
        ${priority_label}=    Set variable    ${EMPTY}
    END

    # The label names the LocalQueue this Job is submitted to, resolved the same way the quota
    # reads resolve it. Hard-coding the namespace here would bind the Job to a queue that may not
    # exist while the sizing read measured a different one.
    ${queues}=    Get queues for namespace    ${namespace}

    ${labels_block}=    Catenate    SEPARATOR=\n
    ...    ${SPACE}${SPACE}labels:
    ...    ${SPACE}${SPACE}${SPACE}${SPACE}kueue.x-k8s.io/queue-name: ${queues}[0]
    IF    "${priority_label}" != ""
        ${labels_block}=    Catenate    SEPARATOR=\n    ${labels_block}    ${priority_label}
    END

    ${job_yaml}=    Catenate    SEPARATOR=\n
    ...    apiVersion: batch/v1
    ...    kind: Job
    ...    metadata:
    ...    ${SPACE}${SPACE}name: ${job_name}
    ...    ${SPACE}${SPACE}namespace: ${namespace}
    ...    ${labels_block}
    ...    spec:
    ...    ${SPACE}${SPACE}ttlSecondsAfterFinished: 300
    ...    ${SPACE}${SPACE}activeDeadlineSeconds: ${sleep_seconds}
    ...    ${SPACE}${SPACE}template:
    ...    ${SPACE}${SPACE}${SPACE}${SPACE}spec:
    ...    ${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}restartPolicy: Never
    ...    ${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}containers:
    ...    ${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}- name: gpu-test
    ...    ${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}image: busybox:latest
    ...    ${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}command: ["sh", "-c", "echo 'GPU job starting' && sleep ${sleep_seconds} && echo 'Completed'"]
    ...    ${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}resources:
    ...    ${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}requests:
    ...    ${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}cpu: 100m
    ...    ${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}memory: 128Mi
    ...    ${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}amd.com/gpu: "${gpu_count}"
    ...    ${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}limits:
    ...    ${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}cpu: 100m
    ...    ${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}memory: 128Mi
    ...    ${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}amd.com/gpu: "${gpu_count}"

    ${result}=    Run process    kubectl    apply    -f    -    stdin=${job_yaml}
    Should be equal as integers    ${result.rc}    0
    ...    msg=Failed to create Job: ${result.stderr}

    Log    Created Job ${job_name} in namespace ${namespace}    INFO
    RETURN    ${job_name}

Submit GPU deployment via kubectl
    [Documentation]    Submits a GPU Deployment directly via kubectl.
    ...    The container sleeps to hold a GPU with zero utilization — the signal Kaiwo uses
    ...    to identify idle workloads eligible for pre-emption.
    ...    Kaiwo tracks Deployment-backed GPU pods via GpuWorkload resources; batch Jobs are not tracked.
    ...
    ...    Unlike the Job keyword above, this holds its GPU until something deletes the Deployment:
    ...    ``replicas: 1`` replaces the pod when the sleep ends, and a Deployment has no
    ...    activeDeadlineSeconds to end it. Teardown is the only bound, so an abandoned run parks
    ...    this GPU until the namespace is cleaned up.
    [Arguments]    ${namespace}    ${gpu_count}=1    ${sleep_seconds}=7200

    ${unique_suffix}=    Generate random string    6    [LOWER][NUMBERS]
    ${deploy_name}=    Set variable    gpu-deploy-${unique_suffix}

    ${deploy_yaml}=    Catenate    SEPARATOR=\n
    ...    apiVersion: apps/v1
    ...    kind: Deployment
    ...    metadata:
    ...    ${SPACE}${SPACE}name: ${deploy_name}
    ...    ${SPACE}${SPACE}namespace: ${namespace}
    ...    spec:
    ...    ${SPACE}${SPACE}replicas: 1
    ...    ${SPACE}${SPACE}selector:
    ...    ${SPACE}${SPACE}${SPACE}${SPACE}matchLabels:
    ...    ${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}app: ${deploy_name}
    ...    ${SPACE}${SPACE}template:
    ...    ${SPACE}${SPACE}${SPACE}${SPACE}metadata:
    ...    ${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}labels:
    ...    ${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}app: ${deploy_name}
    ...    ${SPACE}${SPACE}${SPACE}${SPACE}spec:
    ...    ${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}containers:
    ...    ${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}- name: gpu-idle
    ...    ${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}image: busybox:latest
    ...    ${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}command: ["sh", "-c", "sleep ${sleep_seconds}"]
    ...    ${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}resources:
    ...    ${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}requests:
    ...    ${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}cpu: 100m
    ...    ${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}memory: 128Mi
    ...    ${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}amd.com/gpu: "${gpu_count}"
    ...    ${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}limits:
    ...    ${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}cpu: 100m
    ...    ${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}memory: 128Mi
    ...    ${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}${SPACE}amd.com/gpu: "${gpu_count}"

    ${result}=    Run process    kubectl    apply    -f    -    stdin=${deploy_yaml}
    Should be equal as integers    ${result.rc}    0
    ...    msg=Failed to create Deployment: ${result.stderr}

    Log    Created Deployment ${deploy_name} in namespace ${namespace}    INFO
    RETURN    ${deploy_name}

Kubectl deployment should be running
    [Documentation]    Verifies that a kubectl-submitted Deployment has at least one ready pod
    [Arguments]    ${namespace}    ${deploy_name}    ${timeout}=5 min

    Wait until keyword succeeds    ${timeout}    10 sec
    ...    Verify kubectl deployment running    ${namespace}    ${deploy_name}

Verify kubectl deployment running
    [Documentation]    Helper to verify Deployment has at least 1 ready pod
    [Arguments]    ${namespace}    ${deploy_name}

    ${result}=    Run process    kubectl    get    deployment    ${deploy_name}
    ...    -n    ${namespace}
    ...    -o    jsonpath\={.status.readyReplicas}

    ${ready_count}=    Set variable if    "${result.stdout.strip()}" != ""    ${result.stdout.strip()}    0
    Should be true    ${ready_count} > 0
    ...    msg=Deployment ${deploy_name} has no ready pods (readyReplicas=${ready_count})

    Log    Deployment ${deploy_name} has ${ready_count} ready pods    DEBUG

Get queues for namespace
    [Documentation]    Resolves the LocalQueue that admits workloads submitted from a namespace, and
    ...    the ClusterQueue that holds its quota. Returns both names.
    ...
    ...    Lists rather than fetching by name. AIRM names a project's LocalQueue after the project,
    ...    so that is the queue selected when present, but a namespace whose sole queue is named
    ...    something else is still unambiguous and is accepted. Fetching ``<namespace>`` by name
    ...    would fail there with NotFound, and every quota-sizing poll with it.
    [Arguments]    ${namespace}

    ${result}=    Run process    kubectl    get    localqueues.kueue.x-k8s.io
    ...    -n    ${namespace}    -o    json

    Should be equal as integers    ${result.rc}    0
    ...    msg=Failed to list LocalQueues in namespace ${namespace}: ${result.stderr}

    ${queues}=    Resolve local queue    ${result.stdout}    ${namespace}

    Log    Namespace ${namespace} submits to LocalQueue ${queues}[0], admitted by ClusterQueue ${queues}[1]    DEBUG
    RETURN    ${queues}

Get cluster queue for namespace
    [Documentation]    Returns the name of the ClusterQueue holding the quota for a namespace.
    [Arguments]    ${namespace}

    ${queues}=    Get queues for namespace    ${namespace}
    RETURN    ${queues}[1]

Get cluster queue listing
    [Documentation]    Returns one ``kubectl get clusterqueues -o json`` listing of the cluster.
    ...    The whole listing, because a queue's admissible quota includes what it may borrow from
    ...    its cohort — that depends on every peer queue, not only its own.

    ${result}=    Run process    kubectl    get    clusterqueues.kueue.x-k8s.io    -o    json
    Should be equal as integers    ${result.rc}    0
    ...    msg=Failed to list ClusterQueues: ${result.stderr}

    RETURN    ${result.stdout}

Get GPU exhaustion job count for namespace
    [Documentation]    Returns how many single-GPU Jobs a namespace must submit before Kueue runs out
    ...    of quota and leaves one unadmitted.
    ...
    ...    Derived from the namespace's ClusterQueue quota plus whatever it may borrow from its cohort —
    ...    NOT from the cluster's physical GPU count. Kueue admits on quota alone, and an AIRM project
    ...    queue borrows idle cohort quota, so an 8-GPU cluster readily admits more than 8 single-GPU
    ...    Jobs: the surplus pods just stay unschedulable while every Job counts as admitted.
    ...
    ...    ${expected_gpu_quota} is the GPU quota the test gave AIRM. AIRM reconciles the ClusterQueue
    ...    asynchronously, so the queue can still carry the previous quota; passing it makes this poll
    ...    until the queue has the change, and size from THE SAME listing it checked. Verifying in a
    ...    separate earlier step leaves a window in which the queue can still be re-read stale.
    [Arguments]    ${namespace}    ${expected_gpu_quota}=${None}    ${timeout}=5 min

    # The settle check needs two readings taken inside THIS wait. Discarding any reading left by an
    # earlier one makes that true even when the earlier wait ended by timing out rather than by
    # settling: a leftover sample that happens to match would otherwise let this wait finish on a
    # single read, which is the verdict the check exists to withhold.
    Reset cohort gpu usage tracking

    ${count}=    Wait until keyword succeeds    ${timeout}    5 sec
    ...    Verify GPU exhaustion job count for namespace    ${namespace}    ${expected_gpu_quota}
    RETURN    ${count}

Verify GPU exhaustion job count for namespace
    [Documentation]    Polled helper: resolves the namespace's ClusterQueue, requires its cohort's
    ...    GPU usage to have stopped moving, confirms the queue carries the expected GPU quota when
    ...    one is given, and sizes the fill from the same listing it checked.
    ...
    ...    The size includes what the queue may borrow, which is what its peers would lend if idle.
    ...    A peer that RELEASES GPUs after the fill has settled is the hazard: Kueue then admits the
    ...    workload under test into the freed slot instead of evicting an incumbent, and the
    ...    scenario stops exercising preemption while still looking like it ran.
    ...
    ...    The settle check waits for usage to stop changing, NOT for it to reach zero: these
    ...    projects are shared and some workloads hold a GPU for as long as they are deployed, so
    ...    waiting for an idle cohort never returns. It compares consecutive observations across
    ...    THIS keyword's own retries — the caller's interval is the spacing.
    ...
    ...    An idle cohort settles on the first reading. That is sound for the release hazard and
    ...    keeps the common case cheap, but it does not prove a peer will not ACQUIRE quota after
    ...    the reading — nothing polled here can. That direction only reduces capacity after
    ...    sizing, and the fill's own exhaustion check refuses the resulting baseline rather than
    ...    treating it as ready.
    [Arguments]    ${namespace}    ${expected_gpu_quota}

    ${cluster_queue}=    Get cluster queue for namespace    ${namespace}
    ${listing}=    Get cluster queue listing

    Verify cohort gpu usage settled    ${listing}    ${cluster_queue}

    IF    $expected_gpu_quota is not None
        Assert cluster queue gpu quota    ${listing}    ${cluster_queue}    ${expected_gpu_quota}
    END

    ${count}=    Exhaustion job count    ${listing}    ${cluster_queue}

    Log    ClusterQueue ${cluster_queue} needs ${count} single-GPU Jobs to exhaust its quota    INFO
    RETURN    ${count}

Verify cluster queue GPU quota
    [Documentation]    Polled helper: fails until the namespace's ClusterQueue declares the expected
    ...    amd.com/gpu quota. A queue that does not exist yet, or does not declare the resource yet,
    ...    is reported as such rather than read as zero.
    [Arguments]    ${namespace}    ${expected_gpu_quota}

    ${cluster_queue}=    Get cluster queue for namespace    ${namespace}
    ${listing}=    Get cluster queue listing
    Assert cluster queue gpu quota    ${listing}    ${cluster_queue}    ${expected_gpu_quota}

Get job snapshot in namespace
    [Documentation]    Returns one ``kubectl get jobs -o json`` snapshot of the namespace.
    ...    One read for the whole batch: reading each Job separately observes a different moment
    ...    and produces self-contradictory censuses while Kueue is mid-preemption.
    [Arguments]    ${namespace}

    ${result}=    Run process    kubectl    get    jobs    -n    ${namespace}    -o    json
    Should be equal as integers    ${result.rc}    0
    ...    msg=Failed to list Jobs in namespace ${namespace}: ${result.stderr}

    RETURN    ${result.stdout}

Get pod snapshot in namespace
    [Documentation]    Returns one ``kubectl get pods -o json`` snapshot of the namespace.
    ...    Whether a workload holds a GPU is a property of its pod, not of the Job's counters:
    ...    Job.status.active counts Pending pods too, so it cannot tell a workload that got a GPU
    ...    from one queued for one.
    [Arguments]    ${namespace}

    ${result}=    Run process    kubectl    get    pods    -n    ${namespace}    -o    json
    Should be equal as integers    ${result.rc}    0
    ...    msg=Failed to list Pods in namespace ${namespace}: ${result.stderr}

    RETURN    ${result.stdout}

Get workload snapshot in namespace
    [Documentation]    Returns one ``kubectl get workloads.kueue.x-k8s.io -o json`` snapshot of the namespace.
    [Arguments]    ${namespace}

    ${result}=    Run process    kubectl    get    workloads.kueue.x-k8s.io    -n    ${namespace}    -o    json
    Should be equal as integers    ${result.rc}    0
    ...    msg=Failed to list Workloads in namespace ${namespace}: ${result.stderr}

    RETURN    ${result.stdout}

Challenger Workload should be released
    [Documentation]    Polled helper: fails while Kueue still holds a Workload for the deleted Job.
    [Arguments]    ${namespace}    ${job_name}

    ${workloads}=    Get workload snapshot in namespace    ${namespace}
    Assert challenger workload released    ${workloads}    ${job_name}

Challenger job should be deleted and its quota released
    [Documentation]    Deletes the Job, failing if kubectl refuses, then waits until Kueue has dropped
    ...    its Workload so the quota reservation no longer counts toward saturation.
    [Arguments]    ${namespace}    ${job_name}

    ${deleted}=    Run Process    kubectl    delete    job    ${job_name}    -n    ${namespace}    --ignore-not-found\=true
    Should Be Equal As Integers    ${deleted.rc}    0    msg=Could not delete challenger ${job_name}: ${deleted.stderr}
    Wait Until Keyword Succeeds    2 min    3 sec    Challenger Workload should be released    ${namespace}    ${job_name}

Namespace should release its GPUs
    [Documentation]    Waits until no workload this suite created still occupies a GPU.
    ...    ``kubectl delete`` returns once the API server accepts the deletion, long before the
    ...    kubelet has torn the pods down and released their GPUs. Without this wait a suite hands
    ...    the next test a cluster where its own previous workloads still hold the hardware.
    ...
    ...    ``name_prefix`` scopes it to workloads this suite submits (``gpu-job-*``, ``gpu-deploy-*``).
    ...    These projects are shared, and an AIWB AIM predictor Deployment in the same namespace
    ...    holds a GPU for as long as it is deployed — waiting for that is a guaranteed timeout.
    [Arguments]    ${namespace}    ${name_prefix}=gpu-    ${timeout}=2 min

    Wait until keyword succeeds    ${timeout}    5 sec
    ...    Verify namespace released its GPUs    ${namespace}    ${name_prefix}

Namespace should release its GPUs before teardown continues
    [Documentation]    Teardown-safe form of "Namespace should release its GPUs": waits the same way,
    ...    but a timeout is reported and swallowed rather than raised.
    ...
    ...    In a teardown the wait runs BEFORE the workload and project deletions. Raising there
    ...    cancels them, so the one failure this wait exists to report — the cluster not coming back
    ...    clean — would also leak every project and workload the test created, leaving the next
    ...    suite worse off than if nothing had waited at all. The wait is an early warning, not a
    ...    gate on the rest of teardown.
    [Arguments]    ${namespace}    ${name_prefix}=gpu-    ${timeout}=2 min

    TRY
        Namespace should release its GPUs    ${namespace}    ${name_prefix}    ${timeout}
    EXCEPT    AS    ${error}
        Log    Teardown continued without ${namespace} releasing its GPUs: ${error}    WARN
    END

Verify namespace released its GPUs
    [Documentation]    Single-pass check polled by "Namespace should release its GPUs".
    ...    A namespace that no longer exists is released by definition: teardown paths delete the
    ...    project too, so waiting for pods in a deleted namespace would time out on a cluster that
    ...    has already given the GPUs back.
    [Arguments]    ${namespace}    ${name_prefix}=gpu-

    ${result}=    Run process    kubectl    get    pods    -n    ${namespace}    -o    json
    IF    ${result.rc} != 0
        Should contain    ${result.stderr}    NotFound
        ...    msg=Failed to list Pods in namespace ${namespace}: ${result.stderr}
        Log    Namespace ${namespace} no longer exists, so it holds no GPUs    DEBUG
        RETURN
    END

    ${census}=    Assert namespace released its gpus    ${result.stdout}    ${name_prefix}
    Log    Namespace ${namespace}: ${census}    DEBUG

Kubectl job should be running
    [Documentation]    Verifies that a kubectl-submitted Job has Running pods
    [Arguments]    ${namespace}    ${job_name}    ${timeout}=2 min

    Wait until keyword succeeds    ${timeout}    5 sec
    ...    Verify kubectl job running    ${namespace}    ${job_name}

Verify kubectl job running
    [Documentation]    Helper to verify a Job has a pod that actually started.
    ...    Reads the namespace once per kind and classifies that snapshot, rather than reading the
    ...    Suspended condition and the pod state with separate calls: those observe different
    ...    moments.
    ...
    ...    A Job Kueue admitted but whose pod the scheduler cannot place is NOT running: on a
    ...    cluster whose queue quota exceeds its allocatable GPUs the surplus workloads sit in
    ...    exactly that state, and counting them as running reports a preempting workload as
    ...    started while it is in fact still waiting for a GPU that was never freed.
    ...
    ...    Nor is a pod merely bound to a node. That reserves its GPU, which is the right bar for
    ...    "did this workload take a GPU from someone", but it is only consistent with running —
    ...    a pod still pulling its image has started nothing. This check is the one the scenarios
    ...    read as "the preempting workload ran", so it holds out for a started pod.
    [Arguments]    ${namespace}    ${job_name}

    ${jobs}=    Get job snapshot in namespace    ${namespace}
    ${pods}=    Get pod snapshot in namespace    ${namespace}

    ${state}=    Assert job is running    ${jobs}    ${pods}    ${job_name}

    Log    Job ${job_name} is ${state}    DEBUG
