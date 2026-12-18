# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       High-level cluster testing keywords for AIRM.
...                 Provides business-logic level keywords for working with clusters in tests.
Resource            api/clusters.resource
Resource            resources/api/common.resource
Library             Collections
Library             ../libraries/ClusterUnderTest.py

*** Variables ***
# Pin the cluster under test; unset, the only non-simulated cluster is used and an ambiguous
# choice fails.
${CLUSTER_NAME}     ${EMPTY}
${CLUSTER_ID}       ${EMPTY}


*** Keywords ***
Select test cluster
    [Documentation]    Picks the cluster tests run on: the one named by CLUSTER_ID or CLUSTER_NAME, else the
    ...    only non-simulated cluster. Never chosen by list position, because leaked simulated clusters
    ...    from other suites list before the real one. Health and GPU count are not considered.
    ${response}=    Get clusters    expected_status=200
    ${cluster}=    Select Cluster Under Test    ${response.json()['data']}    ${CLUSTER_NAME}    ${CLUSTER_ID}
    RETURN    ${cluster}

Get test cluster
    [Documentation]    Returns the cluster already chosen for this test (TEST_CLUSTER_ID) with its
    ...    current capacity. Establishes the cluster first when none was chosen yet, so later
    ...    project creation reuses the same cluster.
    ${cluster_id}=    Get Variable Value    ${TEST_CLUSTER_ID}    ${None}
    IF    $cluster_id is None
        A cluster exists in system
        VAR    ${cluster_id}    ${TEST_CLUSTER_ID}
    END
    ${response}=    Get cluster    ${cluster_id}    expected_status=200
    RETURN    ${response.json()}

A cluster exists in system
    [Documentation]    Ensures a cluster exists and sets its ID as a test variable
    ...    Selects a healthy cluster once per test; later calls keep the cluster already chosen.
    ${chosen}=    Get Variable Value    ${TEST_CLUSTER_ID}    ${None}
    IF    $chosen is not None    RETURN
    ${test_cluster}=    Select test cluster

    Set Test Variable    ${TEST_CLUSTER_ID}    ${test_cluster['id']}
    Set Test Variable    ${TEST_CLUSTER_NAME}    ${test_cluster['name']}
    Log    Using cluster: ${TEST_CLUSTER_NAME} (ID: ${TEST_CLUSTER_ID})

Get cluster GPU capacity
    [Documentation]    Returns TOTAL PHYSICAL GPU CAPACITY from the cluster selected for this test (a healthy GPU cluster when available).
    ...    This is the total number of GPUs physically available in the cluster hardware.
    ...
    ...    IMPORTANT: This does NOT account for quotas or workload usage - it's pure hardware capacity.
    ...
    ...    Example: If cluster has 16 physical GPUs, this returns 16 regardless of:
    ...    - How many GPUs are allocated to project quotas (could be 0-16)
    ...    - How many GPUs are currently in use by running workloads (could be 0-16)
    ${cluster}=    Get test cluster

    ${gpu_count}=    Set variable    ${cluster['availableResources']['gpuCount']}
    Log    Cluster ${cluster['name']} has ${gpu_count} total GPUs    INFO
    RETURN    ${gpu_count}

Verify Cluster Has Available Resources
    [Documentation]    Pre-flight check to verify cluster has sufficient QUOTA-UNALLOCATED resources.
    ...    Fails fast with clear message if insufficient quota capacity available.
    ...
    ...    IMPORTANT: This checks QUOTA allocation, not physical workload usage!
    ...    "Remaining" means: total capacity - sum of all project quotas
    ...
    ...    Args:
    ...        min_cpu_cores: Minimum CPU cores needed (default: 5 for quota tests)
    ...        min_memory_gb: Minimum memory in GB needed (default: 5 for quota tests)
    ...        min_storage_gb: Minimum storage in GB needed (default: 5 for quota tests)
    ...
    ...    Calculates: remaining_resources = available_resources - allocated_resources
    ...    Where "allocated" = sum of all project quotas assigned via AIRM API (NOT running workloads)
    ...
    ...    This prevents wasting time on quota tests that will fail because all quota slots
    ...    have been assigned to existing projects, even if those GPUs aren't physically in use.
    [Arguments]    ${min_cpu_cores}=5    ${min_memory_gb}=5    ${min_storage_gb}=5

    ${cluster}=    Select test cluster
    ${available}=    Set Variable    ${cluster['availableResources']}
    ${allocated}=    Set Variable    ${cluster['allocatedResources']}

    # Calculate REMAINING (unallocated) resources
    ${remaining_cpu_milli}=    Evaluate    ${available['cpuMilliCores']} - ${allocated['cpuMilliCores']}
    ${remaining_memory}=    Evaluate    ${available['memoryBytes']} - ${allocated['memoryBytes']}
    ${remaining_storage}=    Evaluate    ${available['ephemeralStorageBytes']} - ${allocated['ephemeralStorageBytes']}
    ${remaining_gpu}=    Evaluate    ${available['gpuCount']} - ${allocated['gpuCount']}

    # Convert to human-readable values
    ${remaining_cpu_cores}=    Evaluate    ${remaining_cpu_milli} / 1000
    ${remaining_memory_gb}=    Evaluate    ${remaining_memory} / 1073741824
    ${remaining_storage_gb}=    Evaluate    ${remaining_storage} / 1073741824

    ${total_cpu_cores}=    Evaluate    ${available['cpuMilliCores']} / 1000
    ${total_memory_gb}=    Evaluate    ${available['memoryBytes']} / 1073741824
    ${total_storage_gb}=    Evaluate    ${available['ephemeralStorageBytes']} / 1073741824

    Log    Cluster total capacity: ${total_cpu_cores} CPU cores, ${total_memory_gb} GB memory, ${total_storage_gb} GB storage, ${available['gpuCount']} GPUs    INFO
    Log    Cluster remaining (unallocated): ${remaining_cpu_cores} CPU cores, ${remaining_memory_gb} GB memory, ${remaining_storage_gb} GB storage, ${remaining_gpu} GPUs    INFO

    # Check if sufficient REMAINING resources available
    ${has_cpu}=    Evaluate    ${remaining_cpu_cores} >= ${min_cpu_cores}
    ${has_memory}=    Evaluate    ${remaining_memory_gb} >= ${min_memory_gb}
    ${has_storage}=    Evaluate    ${remaining_storage_gb} >= ${min_storage_gb}

    # Build error message if insufficient
    ${error_parts}=    Create List
    IF    not ${has_cpu}
        Append To List    ${error_parts}    CPU (need ${min_cpu_cores} cores, remaining ${remaining_cpu_cores})
    END
    IF    not ${has_memory}
        Append To List    ${error_parts}    Memory (need ${min_memory_gb} GB, remaining ${remaining_memory_gb})
    END
    IF    not ${has_storage}
        Append To List    ${error_parts}    Storage (need ${min_storage_gb} GB, remaining ${remaining_storage_gb})
    END

    ${error_count}=    Get Length    ${error_parts}
    IF    ${error_count} > 0
        ${error_msg}=    Catenate    SEPARATOR=, ${SPACE}    @{error_parts}
        Fail    Insufficient REMAINING cluster resources for quota tests: ${error_msg}. Clean up old projects or skip quota tests.
    END

    Log    ✓ Cluster has sufficient remaining resources for quota tests    INFO
