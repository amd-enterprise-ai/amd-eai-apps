# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Business-logic keywords for the workloads a workbench install ships with.
...                 Scenarios name the workloads by what they are for and never by chart name.
...                 Other suites keep their own chart-name defaults, such as the fine-tuning
...                 recipes and the UI workspaces, so a chart rename must update those too.
Resource            api/charts.resource
Resource            api/overlays.resource
Resource            api/health.resource
Library             libraries/BundledWorkloads.py


*** Variables ***
${FINETUNING_WORKLOAD}      aiworkload-llm-finetune-silogen-engine
@{BUNDLED_WORKLOADS}
...                         aiworkload-dev-workspace-jupyterlab
...                         aiworkload-dev-workspace-vscode
...                         aiworkload-dev-text2image-comfyui
...                         aiworkload-dev-tracking-mlflow
...                         ${FINETUNING_WORKLOAD}
${TEST_CATALOG}             ${None}
${TEST_BUNDLED_CHARTS}      ${None}
${TEST_RECIPES}             ${None}


*** Keywords ***
# --- Given keywords ---

The workbench is installed
    [Documentation]    The workbench answers, which on a fresh install means chart registration
    ...                has already run: it completes before the API starts serving.
    Verify AIWB health

# --- When keywords ---

The user browses the workload catalog
    [Documentation]    Lists every workload the catalog offers.
    ${response}=    List charts request    expected_status=200
    VAR    ${TEST_CATALOG}    ${response.json()['data']}    scope=TEST

The user opens each bundled workload
    [Documentation]    Fetches the full catalog entry of every bundled workload, the same entry
    ...                a deployment is rendered from.
    The user browses the workload catalog
    ${chart_ids}=    Chart Ids For Bundled Workloads    ${TEST_CATALOG}    ${BUNDLED_WORKLOADS}
    ${charts}=    Open Bundled Workloads    ${chart_ids}
    VAR    ${TEST_BUNDLED_CHARTS}    ${charts}    scope=TEST

The user browses the fine-tuning recipes
    [Documentation]    Lists the recipes the fine-tuning workload ships with.
    The user browses the workload catalog
    ${chart_ids}=    Chart Ids For Bundled Workloads    ${TEST_CATALOG}    ${{ [$FINETUNING_WORKLOAD] }}
    ${response}=    List overlays request    chart_id=${chart_ids}[${FINETUNING_WORKLOAD}]    expected_status=200
    VAR    ${TEST_RECIPES}    ${response.json()['data']}    scope=TEST

# --- Then keywords ---

The catalog should offer every bundled workload
    [Documentation]    Fails naming each bundled workload the catalog is missing.
    Chart Ids For Bundled Workloads    ${TEST_CATALOG}    ${BUNDLED_WORKLOADS}

Each bundled workload should carry what it needs to deploy
    [Documentation]    Fails naming each workload whose entry lacks its manifests, default
    ...                values or deployment signature.
    Assert Bundled Workloads Are Deployable    ${TEST_BUNDLED_CHARTS}

The fine-tuning workload should offer recipes to start from
    [Documentation]    At least one recipe targets a named base model.
    Assert Offers Model Recipes    ${TEST_RECIPES}    ${FINETUNING_WORKLOAD}
