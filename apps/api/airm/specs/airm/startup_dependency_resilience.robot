# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Test scenarios for the AIRM API surviving a startup outage of a dependency.
...
...                 The API needs its identity provider before it can serve anything. When that
...                 dependency is briefly out of reach as the API starts, the API is expected to
...                 wait for it rather than give up — giving up costs a full cold start, and with
...                 a single replica and no disruption budget that is a total API outage, seen by
...                 everything else as "fetch failed".
...
...                 **Disruptive.** Reproducing the behaviour means making the identity provider
...                 unreachable for everything on the cluster for the duration, and restarting
...                 the API. That is only acceptable on a cluster the run owns, so the suite
...                 skips itself unless the run says it owns one:
...
...                 `uv run --project .. robot --argumentfile arguments.txt --variable ALLOW_DISRUPTIVE_TESTS:true airm/startup_dependency_resilience.robot`
...
...                 It skips rather than being excluded by tag so that `--dryrun` still validates
...                 every keyword it uses.
...
...                 **It also needs RBAC the e2e identity does not hold by default.** Patching
...                 the identity provider's Service is denied to the test user unless the
...                 eai-e2e chart was installed with `disruptiveTests.enabled=true`, which
...                 grants it only in the two namespaces below. Enabling the suite without the
...                 chart value fails on the first call with a Forbidden from the API server.
...
...                 Only the identity provider is covered here. The same change also tolerates an
...                 outage of the message broker's management interface, but the broker's data
...                 port gates the API in an init container, so the API never reaches the
...                 behaviour under test while the broker is out of reach. That half stays with
...                 the unit tests in `apps/api/airm/tests/test_app_entrypoints.py`.
Resource            ../resources/airm_startup_resilience.resource
Suite Setup         The run must own the cluster
Test Teardown       The cluster is left as it was found


*** Test Cases ***
The API rides out an identity provider outage that ends while it is starting
    [Documentation]    Verify that a dependency which recovers during startup costs the API
    ...    some waiting, not a restart.
    [Tags]    disruptive    kubectl    resilience    startup
    [Timeout]    20 minutes

    Given the identity provider is unavailable while the API starts
    When the identity provider becomes available again a moment later
    Then the API should serve requests without having been restarted

A fresh API pod starts without installing packages
    [Documentation]    Verify that a newly created API pod becomes ready on its first start
    ...    without downloading packages at boot.
    [Tags]    disruptive    kubectl    startup
    [Timeout]    10 minutes

    When the API is replaced by a fresh pod
    Then the fresh API pod should be serving without installing packages
