# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Business-logic keywords for what the platform's own Kubernetes identities may do.
...
...                 The workbench API and the resource manager agent act on the cluster with their
...                 own ServiceAccounts, so each account is what an attacker holds after
...                 compromising that service. These keywords ask the cluster's authorizer what an
...                 account may do, without acting as it.
Library             WorkbenchAccess
Resource            resources/aiwb_common.resource


*** Variables ***
${AIWB_NAMESPACE}               aiwb
${AIWB_API_DEPLOYMENT}          aiwb-api
${AIRM_AGENT_NAMESPACE}         airm
${AIRM_AGENT_DEPLOYMENT}        airm-agent
# Present on every cluster and never a project, and it holds the credentials of the cluster's own
# controllers, so it is where reaching beyond the projects does the most damage.
${NAMESPACE_OUTSIDE_PROJECTS}   kube-system


*** Keywords ***
The workbench is installed
    [Documentation]    Resolves the ServiceAccount the workbench API runs as.
    The service running as the account of    ${AIWB_NAMESPACE}    ${AIWB_API_DEPLOYMENT}

The resource manager agent is installed
    [Documentation]    Resolves the ServiceAccount the resource manager agent runs as.
    The service running as the account of    ${AIRM_AGENT_NAMESPACE}    ${AIRM_AGENT_DEPLOYMENT}

The service running as the account of
    [Documentation]    Records the ServiceAccount a Deployment runs as for the checks that follow.
    [Arguments]    ${namespace}    ${deployment}
    ${account}=    Service Account Of Deployment    ${namespace}    ${deployment}
    VAR    ${TEST_ACCOUNT_NAMESPACE}    ${namespace}    scope=TEST
    VAR    ${TEST_ACCOUNT}    ${account}    scope=TEST

It looks outside its projects
    [Documentation]    Points the following checks at a namespace that belongs to no project.
    VAR    ${TEST_ACCESS_NAMESPACE}    ${NAMESPACE_OUTSIDE_PROJECTS}    scope=TEST

It looks inside the project
    [Documentation]    Points the following checks at the test project's namespace.
    ${namespace}=    Get Project Namespace
    VAR    ${TEST_ACCESS_NAMESPACE}    ${namespace}    scope=TEST

It cannot read secrets
    [Documentation]    Neither one secret by name nor all of them.
    The service should not be allowed to    get    secrets
    The service should not be allowed to    list    secrets

It cannot read workload configuration
    [Documentation]    Pod specs, pod templates and ConfigMaps can carry credentials set inline.
    The service should not be allowed to    list    pods
    The service should not be allowed to    list    configmaps
    The service should not be allowed to    list    deployments    group=apps
    The service should not be allowed to    list    jobs    group=batch

It cannot start workloads
    [Documentation]    A workload it started could run as any ServiceAccount in the namespace.
    The service should not be allowed to    create    pods
    The service should not be allowed to    create    deployments    group=apps
    The service should not be allowed to    create    jobs    group=batch

It cannot grant access
    [Documentation]    A RoleBinding it created could hand its own access to another identity.
    The service should not be allowed to    create    rolebindings    group=rbac.authorization.k8s.io

It cannot grant access across the cluster
    [Documentation]    Asked about the cluster as a whole rather than one namespace.
    Service Account Should Not Be Allowed    ${TEST_ACCOUNT_NAMESPACE}    ${TEST_ACCOUNT}
    ...    create    clusterrolebindings    group=rbac.authorization.k8s.io

It can read secrets
    [Documentation]    Project secrets back model downloads, storage and API keys.
    The service should be allowed to    get    secrets
    The service should be allowed to    list    secrets

It can start workloads
    [Documentation]    Workspaces and AIM services run as Deployments and fine-tuning as Jobs.
    The service should be allowed to    create    deployments    group=apps
    The service should be allowed to    create    jobs    group=batch

A project member starts a privileged pod
    [Documentation]    Asked of the cluster as a dry run, so no pod is created either way.
    ${namespace}=    Get Project Namespace
    ${attempt}=    Try Privileged Pod    ${namespace}
    VAR    ${TEST_POD_ATTEMPT}    ${attempt}    scope=TEST

The pod should be refused by pod security
    [Documentation]    Pod Security, not RBAC, is what stops a project member's pod reaching the node.
    Privileged Pod Should Have Been Refused By Pod Security    ${TEST_POD_ATTEMPT}

The service should be allowed to
    [Documentation]    Fails unless the service may perform the action in the namespace under test.
    [Arguments]    ${verb}    ${resource}    ${group}=${EMPTY}
    Service Account Should Be Allowed    ${TEST_ACCOUNT_NAMESPACE}    ${TEST_ACCOUNT}
    ...    ${verb}    ${resource}    namespace=${TEST_ACCESS_NAMESPACE}    group=${group}

The service should not be allowed to
    [Documentation]    Fails if the service may perform the action in the namespace under test.
    [Arguments]    ${verb}    ${resource}    ${group}=${EMPTY}
    Service Account Should Not Be Allowed    ${TEST_ACCOUNT_NAMESPACE}    ${TEST_ACCOUNT}
    ...    ${verb}    ${resource}    namespace=${TEST_ACCESS_NAMESPACE}    group=${group}
