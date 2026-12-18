# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Regression scenarios for project quota provisioning.
Resource            ../resources/airm_quota_provisioning_race.resource
Test Setup          An isolated cluster is ready for a new project
Test Teardown       Clean up orphaned namespace test
Suite Teardown      Cleanup All Port Forwards


*** Test Cases ***
A new project survives an early quota snapshot
    [Documentation]    A project must not fail when the cluster reports allocations before
    ...                the project's quota has reached the cluster.
    [Tags]    quotas    create    regression
    Given a new project is still being provisioned
    When the cluster reports an allocation snapshot without the new project
    Then the project remains in progress and finishes ready instead of failing

A raised quota survives a lagging allocation snapshot
    [Documentation]    A project must not fail when the cluster still reports the previous
    ...                allocation after its quota has been raised.
    [Tags]    quotas    update    regression
    Given a provisioned project with a confirmed quota exists
    When the project quota is raised
    And the cluster reports the previous allocation
    Then the project remains in progress and finishes ready with the raised quota

A quota failure is always explained and stops being reported once it recovers
    [Documentation]    A failure the cluster does not explain must still be explained to the
    ...                user, and a recovered quota must stop reporting it.
    [Tags]    quotas    status    regression
    Given a new project is still being provisioned
    When the cluster reports a quota failure without saying why
    Then the project explains the failure and stops explaining it once the quota recovers

A project whose namespace is gone is no longer allocated quota
    [Documentation]    A quota left behind for a deleted namespace must not be sent to the cluster again,
    ...                or the cluster cannot apply it and rejects every later quota change. The orphaned
    ...                queue disappearing from the cluster is Kaiwo behaviour and is not asserted here.
    [Tags]    quotas    update    regression
    Given a provisioned project whose namespace the cluster then reports as deleted
    And another provisioned project with a confirmed quota exists
    And the orphaned project still holds its original quota
    And the cluster has been sent every allocation up to now
    When the project quota is raised
    Then the cluster receives a new allocation without the orphaned project

A project deletion blocked by the cluster explains why and still completes once it recovers
    [Documentation]    While the cluster cannot apply quotas it never confirms a removed quota, so a
    ...                deleting project cannot finish. It must say why rather than look like a deletion
    ...                in progress, and must still be removed once the cluster recovers.
    [Tags]    quotas    delete    status    regression
    Given a provisioned project with a confirmed quota exists
    When the project is deleted
    And the cluster reports that it cannot apply quotas
    Then the deleting project explains why its deletion cannot finish
    And the project is removed once the cluster confirms the deletion
