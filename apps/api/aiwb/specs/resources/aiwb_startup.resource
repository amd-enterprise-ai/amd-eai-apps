# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Business-logic keywords for AIWB API startup behaviour.
...
...                 Reuses the Kubernetes pod helpers from the AIRM specs' DependencyOutage
...                 library, which is on the Python path through arguments.txt.
Library             DependencyOutage


*** Variables ***
${AIWB_API_NAMESPACE}       aiwb
${AIWB_API_DEPLOYMENT}      aiwb-api
${AIWB_API_CONTAINER}       aiwb
${AIWB_API_INIT_CONTAINER}  charts-registration
${ALLOW_DISRUPTIVE_TESTS}   false


*** Keywords ***
The run must own the cluster
    [Documentation]    Skips the suite unless the run has declared the cluster disposable,
    ...    because replacing the API pod interrupts everything else using it.

    Skip If    '${ALLOW_DISRUPTIVE_TESTS}' != 'true'
    ...    msg=Disruptive: replaces the AIWB API pod. Re-run with --variable ALLOW_DISRUPTIVE_TESTS:true on a cluster the run owns.

The API is replaced by a fresh pod
    [Documentation]    Deletes the API pod so the Deployment starts a new one from the image.
    ...    Sets: TEST_AIWB_API_POD

    ${previous_pods}=    Pod names for deployment    ${AIWB_API_DEPLOYMENT}    ${AIWB_API_NAMESPACE}
    Delete pods for deployment    ${AIWB_API_DEPLOYMENT}    ${AIWB_API_NAMESPACE}
    ${pod}=    Wait Until Keyword Succeeds    3 min    5 sec
    ...    Replacement pod name    ${AIWB_API_DEPLOYMENT}    ${AIWB_API_NAMESPACE}    ${previous_pods}
    VAR    ${TEST_AIWB_API_POD}    ${pod}    scope=TEST

The fresh API pod should be serving without installing packages
    [Documentation]    The pod becomes ready on its first start and its log shows no package
    ...    download at boot. Installing dev dependencies at boot is slow enough to fail the
    ...    liveness probe and restart the pod repeatedly.
    ...
    ...    The charts-registration init container runs the same image, so its log is checked too.
    ...
    ...    The zero-restart check is the load-bearing one. The "Downloading" log check depends
    ...    on uv's output wording, so a uv change could make it unable to fail; keep both.

    Wait Until Keyword Succeeds    5 min    5 sec
    ...    Pod container should be serving
    ...    ${TEST_AIWB_API_POD}    ${AIWB_API_NAMESPACE}    ${AIWB_API_CONTAINER}
    Pod container should not have restarted
    ...    ${TEST_AIWB_API_POD}    ${AIWB_API_NAMESPACE}    ${AIWB_API_CONTAINER}
    Pod log should not report
    ...    ${TEST_AIWB_API_POD}    ${AIWB_API_NAMESPACE}    ${AIWB_API_CONTAINER}    Downloading
    Pod log should not report
    ...    ${TEST_AIWB_API_POD}    ${AIWB_API_NAMESPACE}    ${AIWB_API_INIT_CONTAINER}    Downloading

The API should be reachable through its Service
    [Documentation]    A serving pod only helps clients once its Service routes to it. The
    ...    Service's own endpoints are read rather than the health route, because a
    ...    port-forward to the Service picks a pod directly and would pass even when the
    ...    readiness probe has dropped the pod from the Service.

    Wait Until Keyword Succeeds    2 min    5 sec
    ...    Service should route to pod    ${AIWB_API_DEPLOYMENT}    ${AIWB_API_NAMESPACE}    ${TEST_AIWB_API_POD}

The API readiness probe should be configured to tolerate a slow health response
    [Documentation]    Configuration check, not a load test: it reads the readiness probe the
    ...    cluster is running and requires a 10 s timeout and six tolerated failures, because a
    ...    node under load can delay the health route past a short timeout and drop the only
    ...    replica from its Service. A chart with the earlier 3 s and three failures fails here.
    ...    It does not slow the health route, so it cannot show the Service staying routed under load.

    Deployment readiness probe should tolerate
    ...    ${AIWB_API_DEPLOYMENT}    ${AIWB_API_NAMESPACE}    ${AIWB_API_CONTAINER}    10    6
