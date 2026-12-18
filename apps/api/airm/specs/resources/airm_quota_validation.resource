# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Business-logic keywords for the quota validation suite.
Resource            airm_projects.resource
Resource            airm_clusters.resource
Resource            resources/api/common.resource
Resource            airm_keywords.resource
Library             Collections


*** Keywords ***
Quota exceeding cluster CPU capacity is prepared
    [Documentation]    Prepares quota data that exceeds total cluster CPU capacity
    ${cluster}=    Get test cluster
    VAR    ${available_cpu}    ${cluster['availableResources']['cpuMilliCores']}
    VAR    ${allocated_cpu}    ${cluster['allocatedResources']['cpuMilliCores']}

    # Request 10% more than total cluster CPU capacity
    ${excessive_cpu}=    Evaluate    int(${available_cpu} * 1.1)

    ${quota_data}=    Prepare Quota
    ...    cpu_milli_cores=${excessive_cpu}
    ...    memory_bytes=1073741824
    ...    ephemeral_storage_bytes=1073741824
    ...    gpu_count=0

    ${new_total}=    Evaluate    ${allocated_cpu} + ${excessive_cpu}
    Log    Cluster available CPU: ${available_cpu}m, already allocated: ${allocated_cpu}m    DEBUG
    Log    Requesting excessive CPU quota: ${excessive_cpu}m (110% of ${available_cpu}m)    DEBUG
    Log    New total would be: ${allocated_cpu}m + ${excessive_cpu}m = ${new_total}m    DEBUG
    RETURN    ${quota_data}

Quota exceeding cluster memory capacity is prepared
    [Documentation]    Prepares quota data that exceeds total cluster memory capacity
    ${cluster}=    Get test cluster
    VAR    ${available_memory}    ${cluster['availableResources']['memoryBytes']}

    # Request 10% more than total cluster memory capacity
    ${excessive_memory}=    Evaluate    int(${available_memory} * 1.1)

    ${quota_data}=    Prepare Quota
    ...    cpu_milli_cores=1000
    ...    memory_bytes=${excessive_memory}
    ...    ephemeral_storage_bytes=1073741824
    ...    gpu_count=0

    Log    Prepared excessive memory quota: ${excessive_memory} bytes (cluster has ${available_memory})    DEBUG
    RETURN    ${quota_data}

Quota exceeding cluster GPU capacity is prepared
    [Documentation]    Prepares quota data that exceeds total cluster GPU capacity
    ${cluster}=    Get test cluster
    VAR    ${available_gpu}    ${cluster['availableResources']['gpuCount']}

    # Request 2 more GPUs than total cluster capacity
    ${excessive_gpu}=    Evaluate    int(${available_gpu} + 2)

    ${quota_data}=    Prepare Quota
    ...    cpu_milli_cores=1000
    ...    memory_bytes=1073741824
    ...    ephemeral_storage_bytes=1073741824
    ...    gpu_count=${excessive_gpu}

    Log    Prepared excessive GPU quota: ${excessive_gpu} GPUs (cluster has ${available_gpu})    DEBUG
    RETURN    ${quota_data}

Quota exceeding cluster storage capacity is prepared
    [Documentation]    Prepares quota data that exceeds total cluster storage capacity
    ${cluster}=    Get test cluster
    VAR    ${available_storage}    ${cluster['availableResources']['ephemeralStorageBytes']}

    # Request 10% more than total cluster storage capacity
    ${excessive_storage}=    Evaluate    int(${available_storage} * 1.1)

    ${quota_data}=    Prepare Quota
    ...    cpu_milli_cores=1000
    ...    memory_bytes=1073741824
    ...    ephemeral_storage_bytes=${excessive_storage}
    ...    gpu_count=0

    Log    Prepared excessive storage quota: ${excessive_storage} bytes (cluster has ${available_storage})    DEBUG
    RETURN    ${quota_data}

A project exists consuming ${percentage} percent of cluster CPU
    [Documentation]    Creates a project that consumes specified percentage of REMAINING cluster CPU capacity

    ${cluster}=    Get test cluster
    VAR    ${available_cpu}    ${cluster['availableResources']['cpuMilliCores']}
    VAR    ${allocated_cpu}    ${cluster['allocatedResources']['cpuMilliCores']}

    # Calculate remaining capacity
    ${remaining_cpu}=    Evaluate    ${available_cpu} - ${allocated_cpu}

    # Calculate percentage of REMAINING CPU
    ${percentage_decimal}=    Evaluate    ${percentage} / 100.0
    ${quota_cpu}=    Evaluate    int(${remaining_cpu} * ${percentage_decimal})

    ${quota_data}=    Prepare Quota
    ...    cpu_milli_cores=${quota_cpu}
    ...    memory_bytes=1073741824
    ...    ephemeral_storage_bytes=1073741824
    ...    gpu_count=0

    # Create project with this quota
    ${project_name}=    Test Name    quota-val-${percentage}pct
    ${project}=    Create Project With Validation    quota_data=${quota_data}    project_name=${project_name}

    Log    Created project consuming ${percentage}% of remaining CPU (${quota_cpu}m out of ${remaining_cpu}m remaining)    DEBUG
    RETURN    ${project}

Quota consuming ${percentage} percent of cluster CPU is prepared
    [Documentation]    Prepares quota data for specified percentage of REMAINING cluster CPU

    ${cluster}=    Get test cluster
    VAR    ${available_cpu}    ${cluster['availableResources']['cpuMilliCores']}
    VAR    ${allocated_cpu}    ${cluster['allocatedResources']['cpuMilliCores']}

    # Calculate remaining capacity
    ${remaining_cpu}=    Evaluate    ${available_cpu} - ${allocated_cpu}

    # Calculate percentage of REMAINING CPU
    ${percentage_decimal}=    Evaluate    ${percentage} / 100.0
    ${quota_cpu}=    Evaluate    int(${remaining_cpu} * ${percentage_decimal})

    ${quota_data}=    Prepare Quota
    ...    cpu_milli_cores=${quota_cpu}
    ...    memory_bytes=1073741824
    ...    ephemeral_storage_bytes=1073741824
    ...    gpu_count=0

    Log    Prepared quota for ${percentage}% of remaining CPU (${quota_cpu}m out of ${remaining_cpu}m remaining)    DEBUG
    RETURN    ${quota_data}

Create project request with validation is sent
    [Documentation]    Sends create project request for validation tests
    ...    Used for negative validation tests that expect failures (e.g., HTTP 400)
    ...    Does not track project IDs as these requests are expected to fail
    ${response}=    Create project    ${TEST_PROJECT_DATA}    expected_status=any
    Set Test Variable    ${TEST_RESPONSE}    ${response}
    Log    Create project request returned status ${response.status_code}    DEBUG
    RETURN    ${response}

Update project request with validation is sent
    [Documentation]    Sends update project request with specified expected status
    ...    Used for negative validation tests that expect failures (e.g., HTTP 400)
    [Arguments]    ${expected_status}=200
    VAR    ${description}    Updated project description for quota validation test
    ${updated_data}=    Create Dictionary    description=${description}    quota=${TEST_QUOTA_DATA}
    ${response}=    Update project    ${TEST_PROJECT_ID}    ${updated_data}    expected_status=${expected_status}
    Set Test Variable    ${TEST_RESPONSE}    ${response}
    Log    Update project request returned status ${response.status_code}    DEBUG
    RETURN    ${response}

Response text should contain
    [Documentation]    Verifies response text contains expected substring
    ...    Checks response.text for string occurrence (case-sensitive)
    [Arguments]    ${expected_text}
    Should Contain    ${TEST_RESPONSE.text}    ${expected_text}    msg=Response does not contain expected text '${expected_text}'. Actual: ${TEST_RESPONSE.text}

Setup Quota Validation Suite
    [Documentation]    Suite setup that verifies cluster has sufficient resources
    Verify Cluster Has Available Resources    min_cpu_cores=10    min_memory_gb=10    min_storage_gb=10
