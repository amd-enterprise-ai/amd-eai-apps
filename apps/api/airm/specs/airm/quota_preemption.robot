# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Test scenarios for Kueue quota-based workload preemption.
...
...                 **What this tests:** Projects with guaranteed GPU quotas can reclaim
...                 (preempt) GPUs that were borrowed by projects with zero guaranteed quota.
...
...                 **Test design:** The guaranteed-quota project is created first, so its quota is
...                 in the cohort and lendable before anything borrows. A zero-quota "filler"
...                 project then fills until Kueue will admit no more — the fill is sized from what
...                 the filler's ClusterQueue can admit, its own quota plus what it borrows from the
...                 cohort, not from the cluster's GPU count. The guaranteed project then submits a
...                 workload, and Kueue's reclaimWithinCohort mechanism must take a GPU back from a
...                 filler that was holding one.
...
...                 **Kueue mechanism:** ClusterQueue cohort borrowing with reclaimWithinCohort: Any.
...                 Zero-quota projects can borrow free GPUs, but guaranteed-quota projects can
...                 reclaim those borrowed resources when they need them.
...
...                 **Note:** This is DIFFERENT from priority class preemption (see
...                 priority_class_preemption.robot). Quota preemption is about resource
...                 guarantees, not workload priority.
Resource            ../resources/airm_workloads.resource
Resource            ../resources/airm_projects.resource
Resource            ../resources/airm_clusters.resource
Resource            ../resources/kubectl_priority_class.resource
Resource            resources/common/resource_resolver.resource
Resource            resources/api/common.resource
Resource            resources/authorization.resource
Library             Collections
Library             Process
Test Setup          Initialize Workload Tracking
Test Teardown       Clean up quota preemption test resources


*** Keywords ***
Clean up quota preemption test resources
    [Documentation]    Clean up all resources created during preemption tests.
    ...    Cleans kubectl jobs from all tracked namespaces before project deletion.
    Clean up kubectl jobs in tracked namespaces
    Clean up all created workloads
    Clean Up All Created Projects With Wait

Clean up kubectl jobs in tracked namespaces
    [Documentation]    Deletes all kubectl jobs from the namespaces used during the test, then waits
    ...    for their pods to release the GPUs. These tests fill the whole cluster by borrowing, so
    ...    leaving pods terminating starves whatever suite runs next of the hardware it sizes against.
    @{namespaces}=    Get Variable Value    ${QUOTA_TEST_NAMESPACES}    @{EMPTY}
    FOR    ${namespace}    IN    @{namespaces}
        Run Keyword And Ignore Error
        ...    Run Process    kubectl    delete    jobs    --all    -n    ${namespace}    --ignore-not-found\=true
    END
    FOR    ${namespace}    IN    @{namespaces}
        Namespace should release its GPUs before teardown continues    ${namespace}
    END

Fill cluster from zero-quota filler project
    [Documentation]    Creates a zero-quota filler project and fills the cluster with 1-GPU jobs.
    ...    All jobs borrow GPUs since the project has zero guaranteed quota.
    ...    Uses the same cluster-filling pattern as priority class preemption tests.
    ...    Stores filler namespace and job names for preemption verification.
    [Arguments]    ${project_suffix}

    ${filler_project}=    Test Name    ${project_suffix}
    A fresh project "${filler_project}" with ${0} GPU quota and user access exists
    VAR    ${namespace}    ${TEST_PROJECT}[name]

    # Track namespace for cleanup
    @{namespaces}=    Get Variable Value    ${QUOTA_TEST_NAMESPACES}    @{EMPTY}
    Append To List    ${namespaces}    ${namespace}
    VAR    @{QUOTA_TEST_NAMESPACES}    @{namespaces}    scope=TEST

    # Zero GPU quota — all GPU usage is borrowed from the cohort

    # Fill cluster using the shared exhaustion keyword (submits 1-GPU jobs)
    Cluster GPU resources are exhausted with workloads    priority_class=low

    # Save filler state for preemption assertions. The baseline records which fillers actually
    # held a GPU once the cohort was saturated: the shared fill leaves one filler suspended by
    # construction, so counting suspended fillers would be satisfied before the guaranteed-quota
    # project asks for anything back, and would prove no reclaim at all.
    VAR    ${FILLER_NAMESPACE}    ${namespace}    scope=TEST
    ${baseline}=    Priority class saturation baseline    low
    VAR    ${FILLER_BASELINE}    ${baseline}    scope=TEST

    RETURN    ${namespace}


*** Test Cases ***
Zero-quota project can borrow GPUs when cluster has free capacity
    [Documentation]    Verify that projects with zero GPU quota can still borrow
    ...    free GPU resources via Kueue cohort borrowing.
    ...    This is a precondition for the preemption tests below.
    [Tags]    workload    preemption    quota    requires-gpu    borrowing

    ${project}=    Test Name    borrow-test
    Given a fresh project "${project}" with ${0} GPU quota and user access exists
    VAR    ${namespace}    ${TEST_PROJECT}[name]

    @{namespaces}=    Create List    ${namespace}
    VAR    @{QUOTA_TEST_NAMESPACES}    @{namespaces}    scope=TEST

    And project GPU quota is in force    ${namespace}    ${0}

    ${job_name}=    When submit GPU job with priority class via kubectl
    ...    ${namespace}    ${1}    low    sleep_seconds=${PREEMPTION_WORKLOAD_SLEEP_SECONDS}
    Then kubectl job should be running    ${namespace}    ${job_name}

Guaranteed-quota project preempts zero-quota project via kubectl
    [Documentation]    Verify quota-based preemption via kubectl: a project with guaranteed quota
    ...    reclaims a GPU that a zero-quota project had borrowed.
    [Tags]    workload    preemption    quota    requires-gpu    kubectl

    ${guaranteed_namespace}=    Given a project with guaranteed GPU quota exists
    ...    quota-guaranteed-kctl    ${1}
    And fill cluster from zero-quota filler project    quota-filler-kctl

    And the filler project is still saturated

    ${guaranteed_job}=    When submit GPU job with priority class via kubectl
    ...    ${guaranteed_namespace}    ${1}    low    sleep_seconds=${PREEMPTION_WORKLOAD_SLEEP_SECONDS}

    # Verify: guaranteed job runs, filler jobs preempted
    Then kubectl job should be running    ${guaranteed_namespace}    ${guaranteed_job}
    And the guaranteed project reclaims a GPU from the filler    ${guaranteed_namespace}    ${guaranteed_job}
