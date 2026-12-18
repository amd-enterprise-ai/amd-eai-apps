# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Test scenarios for the AIWB API starting from a fresh pod.
...
...                 **Disruptive.** Replaces the AIWB API pod, so it skips itself unless the
...                 run owns the cluster:
...
...                 `uv run --project .. robot --argumentfile arguments.txt --variable ALLOW_DISRUPTIVE_TESTS:true startup.robot`
Resource            resources/aiwb_startup.resource
Suite Setup         The run must own the cluster


*** Test Cases ***
A fresh API pod starts without installing packages
    [Documentation]    Verify that a newly created API pod becomes ready on its first start
    ...    without downloading packages at boot.
    [Tags]    disruptive    kubectl    startup
    [Timeout]    10 minutes

    When the API is replaced by a fresh pod
    Then the fresh API pod should be serving without installing packages
    And the API should be reachable through its Service
