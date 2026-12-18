# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Business-logic keywords for blueprint deployment lifecycle tests.
Resource            resources/api/blueprints.resource
Resource            resources/airm_projects.resource
Resource            resources/aiwb_common.resource
Resource            resources/airm_workloads.resource
Resource            resources/gpu_quota_headroom.resource
Library             Process
Library             BlueprintLifecycle


*** Keywords ***
The project has quota for the Agentic RAG blueprint
    [Documentation]    Reserves what the blueprint's model servers request. CPU, memory and storage are
    ...    set first; the GPUs are claimed through the waiting acquisition, so suite groups running side
    ...    by side take turns inside their lane's share instead of each taking GPUs it has no room for.
    project quota is set to
    ...    cpu_milli_cores=${16000}    memory_bytes=${274877906944}    ephemeral_storage_bytes=${107374182400}
    The project is given GPU quota once the cluster can grant it    ${2}    ${16000}    ${274877906944}
    ${namespace}=    Get Project Namespace
    Project GPU quota is in force    ${namespace}    ${2}
