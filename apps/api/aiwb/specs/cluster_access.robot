# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       What the platform's own services may do on the cluster.
...
...                 The workbench API and the resource manager agent work on the cluster under
...                 their own identities, so whoever compromises one of them holds that identity.
...                 Each must be able to manage workloads and secrets inside projects, and nothing
...                 outside them: no reading other namespaces' credentials, no starting workloads
...                 there and no granting access, any of which would hand over the whole cluster.
...
...                 The agent's RoleBinding creates outside projects are refused by an admission
...                 policy rather than by its role, which the authorizer cannot report, so its
...                 scenario checks reads and workloads only.
Resource            resources/aiwb_cluster_access.resource
Resource            resources/airm_projects.resource

Suite Teardown      Clean Up All Tracked Resources

Test Tags           security    rbac    kubectl    smoke


*** Test Cases ***
The workbench cannot reach beyond its projects
    [Documentation]    A compromised workbench must not be able to read credentials, start
    ...    workloads or grant access in a namespace that belongs to no project.

    Given the workbench is installed
    When it looks outside its projects
    Then it cannot read secrets
    And it cannot read workload configuration
    And it cannot start workloads
    And it cannot grant access
    And it cannot grant access across the cluster

The workbench can manage workloads inside a project
    [Documentation]    Confining the workbench must not take away what it needs inside the
    ...    projects it serves.

    Given the workbench is installed
    And a ready project with user access exists
    When it looks inside the project
    Then it can read secrets
    And it can start workloads

The resource manager agent cannot reach beyond its projects
    [Documentation]    A compromised agent must not be able to read credentials or start
    ...    workloads in a namespace that belongs to no project.

    Given the resource manager agent is installed
    When it looks outside its projects
    Then it cannot read secrets
    And it cannot read workload configuration
    And it cannot start workloads
    And it cannot grant access across the cluster

The resource manager agent can manage workloads inside a project
    [Documentation]    The agent applies a project's workloads and secrets, so confining it must
    ...    not take that away.

    Given the resource manager agent is installed
    And a ready project with user access exists
    When it looks inside the project
    Then it can read secrets
    And it can start workloads

A project cannot run a privileged pod
    [Documentation]    Project members can create pods in their project; a privileged one would
    ...    reach the node, and through it the cluster.

    Given a ready project with user access exists
    When a project member starts a privileged pod
    Then the pod should be refused by pod security
