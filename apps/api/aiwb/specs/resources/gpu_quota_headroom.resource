# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Gets a project the GPU quota a scenario needs, waiting while other projects hold it.
...                 Relies on the caller importing the AIRM project and cluster keywords.
Library             Collections
Library             GpuQuotaHeadroom

*** Variables ***
# Without a lane share: long enough for a concurrent suite group to finish its GPU scenarios and hand
# its quota back.
${GPU_QUOTA_HEADROOM_WAIT}    15 min
# Under a lane share a wait lasts as long as the run allows, unless the lane's GPUs stop changing
# hands for this long. Longer than one GPU scenario that deploys a model, about 20 minutes, so a turn
# that is merely slow never counts as a stall.
${GPU_QUOTA_LANE_STALL}    30 min
${GPU_QUOTA_HEADROOM_POLL}    30 sec
# How long a just-written quota may stay pending in AIRM before the queue mark is left to expire.
${GPU_QUOTA_SETTLE_WAIT}    2 min

*** Keywords ***
A fresh project is created with its quota once the lane can grant its GPUs
    [Documentation]    Creates the scenario's own project holding ${quota_data}. The project is created
    ...    without GPUs and then claims them like any other scenario, waiting while sibling suite groups
    ...    or other projects hold them: AIRM refuses a GPU quota it cannot grant at creation rather than
    ...    queueing it, and suite groups run side by side whether or not their lane has a fixed share.
    ...    The queue is checked to carry the GPUs before any workload is submitted.
    [Arguments]    ${quota_data}
    ${without_gpus}=    Copy Dictionary    ${quota_data}
    Set To Dictionary    ${without_gpus}    gpuCount=${0}
    Create Project With User Access    quota_data=${without_gpus}    project_name=${None}
    The project is given GPU quota once the cluster can grant it
    ...    ${quota_data}[gpuCount]    ${quota_data}[cpuMilliCores]    ${quota_data}[memoryBytes]
    ${namespace}=    Get Project Namespace
    Project GPU quota is in force    ${namespace}    ${quota_data}[gpuCount]

The project is given GPU quota once the cluster can grant it
    [Documentation]    Requests the quota, retrying while other projects hold the GPUs: under a lane
    ...    share until the run's own time is nearly spent or the lane's GPUs stop changing hands for
    ...    ${GPU_QUOTA_LANE_STALL}, otherwise for up to ${GPU_QUOTA_HEADROOM_WAIT} (less once the run's
    ...    shared budget runs low). AIRM refuses a request it cannot grant rather than queueing it, and
    ...    two projects can see the same free GPUs at once, so the request itself is retried, not only
    ...    the check before it.
    [Arguments]    ${gpu_count}    ${cpu_milli_cores}    ${memory_bytes}
    Lane GPU Share Should Cover    ${gpu_count}
    ${limit}=    Start GPU Quota Wait    ${GPU_QUOTA_HEADROOM_WAIT}
    TRY
        Keep Claiming GPU Quota    ${limit}    ${GPU_QUOTA_HEADROOM_POLL}    ${GPU_QUOTA_LANE_STALL}
        ...    The project is given GPU quota or keeps its place    ${gpu_count}    ${cpu_milli_cores}    ${memory_bytes}
        Lane GPU Claim Is Checked    ${TEST_PROJECT_ID}
    FINALLY
        End GPU Quota Wait
        The project leaves the lane GPU queue
    END

The project is given GPU quota or keeps its place
    [Documentation]    One attempt that, when it fails for any reason, leaves the project queued for its
    ...    turn under a lane share, so a wait on the cluster's other projects keeps its place too.
    [Arguments]    ${gpu_count}    ${cpu_milli_cores}    ${memory_bytes}
    TRY
        The project is given GPU quota    ${gpu_count}    ${cpu_milli_cores}    ${memory_bytes}
    EXCEPT    AS    ${error}
        ${share}=    Lane GPU Share
        IF    $share is not None
            The project keeps its place in the lane GPU queue    ${gpu_count}
        END
        Fail    ${error}
    END

The project is given GPU quota
    [Documentation]    One attempt: fails, naming the shortfall, while the lane's share or the cluster
    ...    cannot grant the GPUs, otherwise requests the quota. Under a lane share the request is a
    ...    claim checked after it is written: two groups can each read the share as free, but the later
    ...    of two writes always sees the earlier one, so at most the claims that fit are kept. A claim
    ...    that does not fit hands back every GPU the project holds before it waits, so two groups never
    ...    each keep part of the share while waiting for the rest.
    [Arguments]    ${gpu_count}    ${cpu_milli_cores}    ${memory_bytes}
    ${share}=    Lane GPU Share
    ${project}=    Get project    ${TEST_PROJECT_ID}    expected_status=200
    ${held_before}=    Lane GPU Claim Baseline    ${TEST_PROJECT_ID}    ${project.json()['quota']['gpuCount']}
    IF    $share is not None
        The lane claim fits or the project's GPUs are handed back
        ...    ${gpu_count}    ${cpu_milli_cores}    ${memory_bytes}    ${project.json()['quota']['gpuCount']}
        ...    ${held_before}
    END
    ${cluster}=    Get cluster    ${project.json()['clusterId']}    expected_status=200
    ${free}=    Free Cluster GPU Count    ${cluster.json()}    ${project.json()['quota']['gpuCount']}
    GPU Quota Should Fit    ${gpu_count}    ${free}
    project quota is set to
    ...    gpu_count=${gpu_count}
    ...    cpu_milli_cores=${cpu_milli_cores}
    ...    memory_bytes=${memory_bytes}
    IF    $share is not None
        The lane claim fits or the project's GPUs are handed back
        ...    ${gpu_count}    ${cpu_milli_cores}    ${memory_bytes}    ${gpu_count}    ${held_before}
    END

The project keeps its GPUs for a deployment the suite reuses
    [Documentation]    The project runs a deployment that later tests of the suite reuse, so a re-claim of
    ...    GPUs it already holds is not made to wait behind queued scenarios: handing them back would
    ...    evict that deployment. Any other project waits its turn like a new claim.
    [Arguments]    ${deployment_id}    ${namespace}
    Lane GPU Project Serves A Suite Deployment    ${TEST_PROJECT_ID}    ${deployment_id}    ${namespace}

No project keeps its GPUs for a deployment the suite reuses
    [Documentation]    The suite's shared deployments are being removed, so every later claim waits its turn.
    Lane GPU Suite Deployments Are Removed

The lane claim fits or the project's GPUs are handed back
    [Documentation]    Fails while the lane's other projects, and the scenarios queued before this one,
    ...    leave too little of its share. A project holding GPUs then hands them back first, and waits
    ...    a random moment so two groups that collided do not collide again on the next attempt.
    ...    ${held_before} is what the project held before this attempt wrote its claim: only GPUs
    ...    beyond it have to leave room for the scenarios queued ahead.
    [Arguments]    ${gpu_count}    ${cpu_milli_cores}    ${memory_bytes}    ${held_gpu_count}    ${held_before}
    ${projects}=    Get projects    expected_status=200
    ${shortfall}=    Lane GPU Quota Shortfall    ${projects.json()}    ${TEST_PROJECT_ID}    ${gpu_count}
    ...    ${held_before}
    IF    $shortfall
        IF    int($held_gpu_count) > 0
            project quota is set to
            ...    gpu_count=${0}
            ...    cpu_milli_cores=${cpu_milli_cores}
            ...    memory_bytes=${memory_bytes}
        END
        Back Off Before The Next GPU Claim
        Fail    ${shortfall}
    END

The project keeps its place in the lane GPU queue
    [Documentation]    Marks the project as waiting for ${gpu_count} GPUs since its first failed claim,
    ...    refreshing the mark so sibling groups see the place is still held. Written only while the
    ...    quota is Ready: AIRM sets an unchanged quota straight to Ready on any project edit, which
    ...    would hide a pending hand-back or a failure. A skipped refresh is made on a later attempt.
    [Arguments]    ${gpu_count}
    ${project}=    Get project    ${TEST_PROJECT_ID}    expected_status=200
    IF    $project.json()['quota'].get('status', 'Ready') != 'Ready'    RETURN
    ${description}=    Lane GPU Queue Entry    ${project.json()['description']}    ${gpu_count}
    The project description is set to    ${project.json()}    ${description}

The project leaves the lane GPU queue
    [Documentation]    Removes the waiting mark once the scenario has its GPUs or gives up waiting, so
    ...    the scenarios behind it are not held back for GPUs it no longer wants.
    ...    The quota just written is first given time to settle, for the reason the mark is written
    ...    only while it is Ready; a mark left behind on a project that holds its GPUs reserves none.
    ...    A quota that never settles, or a failed write, leaves the mark for staleness to expire rather
    ...    than failing a scenario that already has its GPUs.
    ${queued}=    Is In Lane GPU Queue
    IF    not $queued    RETURN
    Forget Lane GPU Queue Place
    TRY
        ${project}=    Wait Until Keyword Succeeds    ${GPU_QUOTA_SETTLE_WAIT}    5 sec    The project quota has settled
    EXCEPT    AS    ${error}
        Log    Left the lane GPU queue without clearing the mark: ${error}    WARN
        RETURN
    END
    ${description}=    Lane GPU Queue Exit    ${project}[description]
    IF    $project['quota'].get('status', 'Ready') == 'Ready'
        TRY
            The project description is set to    ${project}    ${description}
        EXCEPT    AS    ${error}
            Log    Left the lane GPU queue without clearing the mark: ${error}    WARN
        END
    END

The project quota has settled
    [Documentation]    Returns the project once AIRM no longer reports its quota as pending.
    ${project}=    Get project    ${TEST_PROJECT_ID}    expected_status=200
    Should Not Be Equal    ${project.json()['quota'].get('status')}    Pending
    ...    msg=The project's quota is still pending in AIRM
    RETURN    ${project.json()}

The project description is set to
    [Documentation]    Rewrites the description and keeps the quota and GPU preemption as they are:
    ...    AIRM edits a project only as a whole.
    [Arguments]    ${project}    ${description}
    ${quota}=    Create Dictionary
    ...    cpuMilliCores=${project}[quota][cpuMilliCores]
    ...    memoryBytes=${project}[quota][memoryBytes]
    ...    ephemeralStorageBytes=${project}[quota][ephemeralStorageBytes]
    ...    gpuCount=${project}[quota][gpuCount]
    ${body}=    Create Dictionary    description=${description}    quota=${quota}
    IF    'gpuPreemption' in $project
        Set To Dictionary    ${body}    gpuPreemption=${project}[gpuPreemption]
    END
    Update project    ${TEST_PROJECT_ID}    ${body}    expected_status=200
