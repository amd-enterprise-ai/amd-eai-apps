# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Scenarios for the workloads the workbench ships with.
...                 A fresh install must offer every bundled workload complete enough to deploy,
...                 and the fine-tuning workload with the recipes users start a run from. These
...                 hold however the workbench sources and packages its charts, so they guard
...                 any change to that path. None of them needs a project or a GPU.
Resource            resources/aiwb_bundled_workloads.resource


*** Test Cases ***
The workbench offers every bundled workload
    [Documentation]    A user finds the development workspaces, experiment tracking, image
    ...                generation and fine-tuning workloads in the catalog of a fresh install.
    [Tags]    charts    list    smoke

    Given the workbench is installed
    When the user browses the workload catalog
    Then the catalog should offer every bundled workload

Every bundled workload can be deployed from its catalog entry
    [Documentation]    A workload whose entry lacks its manifests or settings still shows in the
    ...                catalog, then fails only when a user tries to deploy it.
    [Tags]    charts    get    smoke

    Given the workbench is installed
    When the user opens each bundled workload
    Then each bundled workload should carry what it needs to deploy

Fine-tuning offers recipes to start from
    [Documentation]    A user starting a fine-tuning run picks from recipes for named base
    ...                models rather than configuring one from scratch.
    [Tags]    charts    finetuning    overlays    smoke

    Given the workbench is installed
    When the user browses the fine-tuning recipes
    Then the fine-tuning workload should offer recipes to start from
