# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Test scenarios for Quota validation.
...                 Verifies that the system correctly rejects invalid quota allocations
...                 that exceed cluster capacity or violate allocation constraints.
...
...                 IMPORTANT: These tests verify quota VALIDATION (not workload limits).
...                 Quotas are guarantees enforced via preemption, not hard limits on resource usage.
...                 These tests ensure the API rejects quota allocations that exceed cluster capacity.
...
...                 The validation is implemented in app/quotas/utils.py:validate_quota_against_available_cluster_resources()
...                 and called during project creation and updates in app/projects/service.py.
...
...                 NOTE: This suite uses Test Teardown (instead of Suite Teardown) to clean up
...                 projects after EACH test. This ensures a clean cluster state for accurate quota
...                 validation, as each test needs to calculate quotas based on current cluster capacity
...                 without interference from previous test projects.
Resource            ../resources/airm_projects.resource
Resource            ../resources/airm_quota_validation.resource
Library             Collections
Suite Setup         Setup Quota Validation Suite
Test Teardown       Clean Up All Created Projects With Wait


*** Test Cases ***
Create project with quota exceeding cluster CPU capacity
    [Documentation]    Verify that creating a project with CPU quota exceeding
    ...    cluster capacity is rejected with HTTP 400 ValidationException.
    ...    Tests the sum validation: all project quotas must not exceed cluster resources.
    [Tags]    quotas    validation    negative    cpu

    Given a cluster exists in system
    And quota exceeding cluster CPU capacity is prepared
    And valid project data with quota is prepared
    When create project request with validation is sent
    Then response status should be 400
    And response text should contain    CPU

Create project with quota exceeding cluster memory capacity
    [Documentation]    Verify that creating a project with memory quota exceeding
    ...    cluster capacity is rejected with HTTP 400 ValidationException.
    ...    Tests the sum validation: all project quotas must not exceed cluster resources.
    [Tags]    quotas    validation    negative    memory

    Given a cluster exists in system
    And quota exceeding cluster memory capacity is prepared
    And valid project data with quota is prepared
    When create project request with validation is sent
    Then response status should be 400
    And response text should contain    memory

Create project with quota exceeding cluster GPU capacity
    [Documentation]    Verify that creating a project with GPU quota exceeding
    ...    cluster capacity is rejected with HTTP 400 ValidationException.
    ...    Tests the sum validation: all project quotas must not exceed cluster resources.
    [Tags]    quotas    validation    negative    requires-gpu

    Given a cluster exists in system
    And quota exceeding cluster GPU capacity is prepared
    And valid project data with quota is prepared
    When create project request with validation is sent
    Then response status should be 400
    And response text should contain    GPU

Create project with quota exceeding cluster storage capacity
    [Documentation]    Verify that creating a project with storage quota exceeding
    ...    cluster capacity is rejected with HTTP 400 ValidationException.
    ...    Tests the sum validation: all project quotas must not exceed cluster resources.
    [Tags]    quotas    validation    negative    storage

    Given a cluster exists in system
    And quota exceeding cluster storage capacity is prepared
    And valid project data with quota is prepared
    When create project request with validation is sent
    Then response status should be 400
    And response text should contain    storage

Update project quota to exceed cluster CPU capacity
    [Documentation]    Verify that updating a project's quota to exceed cluster
    ...    CPU capacity is rejected with HTTP 400 ValidationException.
    [Tags]    quotas    validation    negative    update    cpu

    Given a cluster exists in system
    And a project exists with minimum quota
    And quota exceeding cluster CPU capacity is prepared
    When update project request with validation is sent    expected_status=any
    Then response status should be 400
    And response text should contain    CPU

Sum of project quotas exceeds cluster capacity
    [Documentation]    Verify that when multiple projects exist, creating a new project
    ...    that would cause total allocated quotas to exceed cluster capacity is rejected.
    ...    Tests aggregate validation across all projects.
    [Tags]    quotas    validation    negative    aggregate

    Given a project exists consuming 60 percent of cluster CPU
    And quota consuming 110 percent of cluster CPU is prepared
    And valid project data with quota is prepared
    When create project request with validation is sent
    Then response status should be 400
    And response text should contain    CPU
