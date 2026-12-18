# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Test scenarios for Kueue WorkloadPriorityClass-based workload preemption.
...
...                 **What this tests:** Workloads with higher priority classes (medium, high)
...                 preempting lower priority workloads (low) once the project's Kueue quota is
...                 exhausted. Quota, not the cluster's GPU count: Kueue admits on quota alone, and
...                 an AIRM project queue may borrow its cohort's idle quota, so a cluster can admit
...                 more single-GPU workloads than it has GPUs.
...
...                 **Kueue mechanism:** WorkloadPriorityClass preemption. Priority is set via
...                 kueue.x-k8s.io/priority-class label on Jobs. Higher priority workloads can
...                 evict lower priority workloads to claim resources.
...
...                 **Note:** This is DIFFERENT from quota preemption (see quota_preemption.robot).
...                 Priority class preemption is about workload priority, not resource guarantees.
Resource            ../resources/airm_workloads.resource
Resource            ../resources/airm_projects.resource
Resource            ../resources/airm_clusters.resource
Resource            resources/common/resource_resolver.resource
Library             Collections
Test Teardown       Run keywords
...                 Clean up kubectl jobs in test project    AND
...                 Clean up all created workloads    AND
...                 Clean Up All Created Projects With Wait


*** Test Cases ***
Medium priority workload preempts low priority workload in same project
    [Documentation]    Verify that a medium priority workload preempts a low priority one once the
    ...    project's Kueue quota is exhausted. Fills the queue with low priority single-GPU
    ...    workloads — one more than it can admit, so the surplus stays suspended — then submits a
    ...    medium priority workload, which should take a GPU from one that was holding it.
    [Tags]    workload    preemption    priority-class    requires-gpu    kubectl

    Given a fresh project with 1 GPU quota and user access exists
    And cluster GPU resources are exhausted with workloads    priority_class=low

    When a "medium" priority GPU workload is submitted    gpu_count=1

    Then workload should be running
    And at least one "low" priority workload should be suspended

High priority workload preempts medium priority workload
    [Documentation]    Verify that a high priority workload preempts a medium priority one once the
    ...    project's Kueue quota is exhausted. Fills the queue with medium priority single-GPU
    ...    workloads, then submits a single-GPU high priority workload, which Kueue can only admit
    ...    by evicting one of them.
    [Tags]    workload    preemption    priority-class    requires-gpu    kubectl

    Given a fresh project with 1 GPU quota and user access exists
    And cluster GPU resources are exhausted with workloads    priority_class=medium

    When a "high" priority GPU workload is submitted    gpu_count=1

    Then workload should be running
    And at least one "medium" priority workload should be suspended

High priority workload preempts low priority workload
    [Documentation]    Verify that a high priority workload preempts a low priority one once the
    ...    project's Kueue quota is exhausted. Fills the queue with low priority single-GPU
    ...    workloads, then submits a high priority workload, which should take a GPU from one that
    ...    was holding it.
    [Tags]    workload    preemption    priority-class    requires-gpu    kubectl

    Given a fresh project with 1 GPU quota and user access exists
    And cluster GPU resources are exhausted with workloads    priority_class=low

    When a "high" priority GPU workload is submitted    gpu_count=1

    Then workload should be running
    And at least one "low" priority workload should be suspended

Same priority workloads do not preempt each other
    [Documentation]    Verify that workloads of the same priority class do not preempt each other.
    ...    Fills the queue with low priority single-GPU workloads — the fill is sized from what the
    ...    project's ClusterQueue can admit, so one more is submitted than fits and stays suspended
    ...    on exhausted quota — then submits another low priority workload. It must be refused a GPU
    ...    and stay refused, and every incumbent holding a GPU must keep it. This is a NEGATIVE
    ...    test: same-priority workloads respect FIFO ordering, unlike higher-priority ones. Both
    ...    halves are held together over one window, because "nothing happened" read immediately is
    ...    also satisfied by Kueue not having acted yet.
    [Tags]    workload    preemption    priority-class    requires-gpu    kubectl

    Given a fresh project with 1 GPU quota and user access exists
    And cluster GPU resources are exhausted with workloads    priority_class=low

    When a "low" priority GPU workload is submitted    gpu_count=1

    Then workload should stay refused while no "low" priority workload is preempted


*** Keywords ***
Clean up kubectl jobs in test project
    [Documentation]    Cleans up all kubectl-created GPU jobs in the test project namespace
    ...    Required because tests reuse the e2e-testing project which doesn't get deleted between tests
    ${project}=    Get Variable Value    ${TEST_PROJECT}    ${None}

    IF    $project == $None
        Log    No test project to clean up    WARN
        RETURN
    END

    # Deletion is async: the pods keep their GPUs until the kubelet finishes terminating them, so
    # wait before handing the cluster to whatever runs next — the quota suite sizes its fill against
    # the GPUs it can borrow, and a suite cannot watch a namespace it does not know about. The Given
    # waits too: it is what protects this suite from residue an earlier suite left in this same
    # shared project, which no teardown of ours ever ran for.
    ${namespace}=    Get From Dictionary    ${project}    name
    ${result}=    Run Process    kubectl    delete    jobs    --all    -n    ${namespace}    --ignore-not-found\=true
    Log    Cleaned up kubectl jobs in namespace ${namespace}: ${result.stdout}    INFO
    Namespace should release its GPUs before teardown continues    ${namespace}
