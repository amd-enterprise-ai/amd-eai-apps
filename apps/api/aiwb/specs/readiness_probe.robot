# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Configuration guard for the AIWB API readiness probe.
...
...                 Not a behavioral scenario: it reads the probe the cluster is running and does
...                 not slow the health route. It changes nothing, but it reads the API
...                 Deployment through the grant the disruptive suites install, so it is gated
...                 like them and skips itself unless the run owns the cluster:
...
...                 `uv run --project .. robot --argumentfile arguments.txt --variable ALLOW_DISRUPTIVE_TESTS:true readiness_probe.robot`
Resource            resources/aiwb_startup.resource
Suite Setup         The run must own the cluster


*** Test Cases ***
The API readiness probe tolerates a slow health response
    [Documentation]    A node under load can delay the health route past a short readiness
    ...    timeout and drop the only replica from its Service, so the running probe must allow
    ...    a 10 s response and six consecutive misses.
    [Tags]    disruptive    kubectl    startup

    The API readiness probe should be configured to tolerate a slow health response
