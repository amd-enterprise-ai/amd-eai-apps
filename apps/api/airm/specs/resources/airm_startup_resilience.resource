# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Business-logic keywords for AIRM API startup dependency resilience.
...
...                 The API reaches its identity provider through a Service. Narrowing that
...                 Service's selector to a label no pod carries takes it out of reach without
...                 stopping it, so the outage starts and ends on the test's command instead
...                 of on a dependency's restart time — which is what makes "became available
...                 again a moment later" a controlled precondition rather than a race.
...
...                 Every keyword that changes the cluster records what it needs to undo
...                 BEFORE it changes anything, so the teardown restores even a run that
...                 failed halfway.
Library             DependencyOutage
Resource            api/health.resource


*** Variables ***
# Defaults match the airm Helm chart (release "airm") and the identity provider it points at
# via airm.keycloak.internalUrl. Override with --variable on a cluster that names them
# differently, e.g. --variable IDENTITY_PROVIDER_NAMESPACE:auth
${AIRM_API_NAMESPACE}                   airm
${AIRM_API_DEPLOYMENT}                  airm-api
${AIRM_API_CONTAINER}                   airm
${IDENTITY_PROVIDER_NAMESPACE}          keycloak
${IDENTITY_PROVIDER_SERVICE}            keycloak

# The message the API logs when an attempt against the identity provider has failed and it is
# going to retry. Waiting for this is what proves a startup attempt actually happened: pod
# status shows "running" from the moment the container command starts, long before the app has
# imported, let alone contacted anything. Kept as a variable so a wording change in the API is
# a one-line fix here.
${IDENTITY_PROVIDER_RETRY_LOG}          Keycloak admin client not ready

# Set to "true" only for a run whose cluster may be disrupted. Left as-is, every scenario
# using the guard below skips with its reason recorded in the report.
${ALLOW_DISRUPTIVE_TESTS}               false


*** Keywords ***
The run must own the cluster
    [Documentation]    Skips the suite unless the run has declared the cluster disposable.
    ...    A disruptive scenario that runs where it was not invited does not fail its own
    ...    assertion — it breaks every other suite sharing the cluster, somewhere else.

    Skip If    '${ALLOW_DISRUPTIVE_TESTS}' != 'true'
    ...    msg=Disruptive: makes a shared dependency unreachable and restarts the API. Re-run with --variable ALLOW_DISRUPTIVE_TESTS:true on a cluster the run owns.

The identity provider is unavailable while the API starts
    [Documentation]    Takes the identity provider out of reach, then restarts the API so it
    ...    starts up against a dependency it cannot contact. Returns only once the API has
    ...    *itself reported a failed attempt* against that dependency.
    ...
    ...    That last part is the whole precondition. "Container running and not ready" begins
    ...    the instant the container command starts — before the interpreter has imported the
    ...    app, and long before any connection is attempted. A step that returned there could
    ...    restore the dependency before the API had ever contacted it, and the scenario would
    ...    then pass against an API with no retry logic at all, which is precisely the
    ...    regression it exists to catch.

    ${routing_rule}=    Service routing rule
    ...    ${IDENTITY_PROVIDER_SERVICE}    ${IDENTITY_PROVIDER_NAMESPACE}
    VAR    ${TEST_IDENTITY_PROVIDER_ROUTING_RULE}    ${routing_rule}    scope=TEST

    Cut off service    ${IDENTITY_PROVIDER_SERVICE}    ${IDENTITY_PROVIDER_NAMESPACE}    ${routing_rule}
    Wait Until Keyword Succeeds    1 min    2 sec
    ...    Service should be unreachable    ${IDENTITY_PROVIDER_SERVICE}    ${IDENTITY_PROVIDER_NAMESPACE}

    ${previous_pods}=    Pod names for deployment    ${AIRM_API_DEPLOYMENT}    ${AIRM_API_NAMESPACE}
    Delete pods for deployment    ${AIRM_API_DEPLOYMENT}    ${AIRM_API_NAMESPACE}

    ${pod}=    Wait Until Keyword Succeeds    3 min    5 sec
    ...    Replacement pod name    ${AIRM_API_DEPLOYMENT}    ${AIRM_API_NAMESPACE}    ${previous_pods}
    VAR    ${TEST_AIRM_API_POD}    ${pod}    scope=TEST

    # Generous: the API's init containers wait for the database, run migrations and wait for
    # the broker before the application process exists at all.
    Wait Until Keyword Succeeds    5 min    5 sec
    ...    Pod container should be running but not serving
    ...    ${pod}    ${AIRM_API_NAMESPACE}    ${AIRM_API_CONTAINER}

    # The outage must still be on at the moment the API is up and not serving, or the state
    # just observed is some unrelated slow start and the scenario proves nothing. Without this
    # the test passes whenever the outage silently failed to take effect.
    Service should be unreachable    ${IDENTITY_PROVIDER_SERVICE}    ${IDENTITY_PROVIDER_NAMESPACE}

    # Necessary and still not enough on its own: the two checks above say the process exists
    # and the outage is real, but nothing yet says the API has *tried* the dependency. Its own
    # retry message is the first externally visible proof of that, and until it appears the
    # outage must not be lifted.
    Wait Until Keyword Succeeds    3 min    5 sec
    ...    Pod log should report
    ...    ${pod}    ${AIRM_API_NAMESPACE}    ${AIRM_API_CONTAINER}    ${IDENTITY_PROVIDER_RETRY_LOG}
    Log    API pod ${pod} has reported a failed attempt against the identity provider    INFO

The identity provider becomes available again a moment later
    [Documentation]    Restores the identity provider and waits only for it to route traffic
    ...    again. The API is given no help beyond that: whether it notices in time is the
    ...    behaviour under test.

    Restore the identity provider
    Wait Until Keyword Succeeds    1 min    2 sec
    ...    Service should be reachable again    ${IDENTITY_PROVIDER_SERVICE}    ${IDENTITY_PROVIDER_NAMESPACE}

The API should serve requests without having been restarted
    [Documentation]    The API serves traffic again, and the process that was waiting on the
    ...    identity provider is the one now serving it. A restart count above zero means the
    ...    API gave up and was replaced by the kubelet instead of riding the outage out —
    ...    which is the regression this scenario exists to catch, and is invisible to a check
    ...    that only asks whether the API is up.

    Wait Until Keyword Succeeds    3 min    5 sec
    ...    Pod container should be serving
    ...    ${TEST_AIRM_API_POD}    ${AIRM_API_NAMESPACE}    ${AIRM_API_CONTAINER}

    ${restarts}=    Pod container restart count
    ...    ${TEST_AIRM_API_POD}    ${AIRM_API_NAMESPACE}    ${AIRM_API_CONTAINER}
    Should Be Equal As Integers    ${restarts}    0
    ...    msg=API pod ${TEST_AIRM_API_POD} restarted ${restarts} time(s) instead of waiting out the outage
    ...    values=False

    Wait Until Keyword Succeeds    2 min    5 sec    Verify AIRM health

The cluster is left as it was found
    [Documentation]    Teardown: puts the identity provider back in reach and confirms the
    ...    platform is usable again before the next suite gets it. Returns immediately when
    ...    nothing was ever disrupted, so a run that failed before touching the cluster fails
    ...    fast instead of waiting out health timeouts it has no reason to doubt.

    ${routing_rule}=    Get Variable Value    ${TEST_IDENTITY_PROVIDER_ROUTING_RULE}    ${None}
    IF    $routing_rule is None
        Log    Identity provider was never taken out of reach; nothing to restore    INFO
        RETURN
    END

    Restore the identity provider
    Wait Until Keyword Succeeds    3 min    5 sec
    ...    Service should be reachable again    ${IDENTITY_PROVIDER_SERVICE}    ${IDENTITY_PROVIDER_NAMESPACE}
    Wait Until Keyword Succeeds    5 min    5 sec    Verify AIRM health

Restore the identity provider
    [Documentation]    Puts the identity provider back in reach, retrying until it takes.
    ...
    ...    Retried because this is the one step whose failure outlives the test: a single
    ...    `kubectl patch` losing to a transient API-server error or client timeout would end
    ...    the run with the selector still narrowed and the identity provider unreachable for
    ...    the whole cluster. Every other failure here costs a red test; this one costs the
    ...    next person's. The patch is idempotent — it writes the captured original selector —
    ...    so repeating it is safe.

    ${routing_rule}=    Get Variable Value    ${TEST_IDENTITY_PROVIDER_ROUTING_RULE}    ${None}
    IF    $routing_rule is None
        Log    Identity provider was never taken out of reach; nothing to restore    INFO
        RETURN
    END
    Wait Until Keyword Succeeds    2 min    5 sec
    ...    Restore service    ${IDENTITY_PROVIDER_SERVICE}    ${IDENTITY_PROVIDER_NAMESPACE}    ${routing_rule}

The API is replaced by a fresh pod
    [Documentation]    Deletes the API pod so the Deployment starts a new one from the image.
    ...    Sets: TEST_AIRM_API_POD

    ${previous_pods}=    Pod names for deployment    ${AIRM_API_DEPLOYMENT}    ${AIRM_API_NAMESPACE}
    Delete pods for deployment    ${AIRM_API_DEPLOYMENT}    ${AIRM_API_NAMESPACE}
    ${pod}=    Wait Until Keyword Succeeds    3 min    5 sec
    ...    Replacement pod name    ${AIRM_API_DEPLOYMENT}    ${AIRM_API_NAMESPACE}    ${previous_pods}
    VAR    ${TEST_AIRM_API_POD}    ${pod}    scope=TEST

The fresh API pod should be serving without installing packages
    [Documentation]    The pod becomes ready on its first start and its log shows no package
    ...    download at boot. Installing dev dependencies at boot is slow enough to fail the
    ...    liveness probe and restart the pod repeatedly.
    ...
    ...    The zero-restart check is the load-bearing one. The "Downloading" log check depends
    ...    on uv's output wording, so a uv change could make it unable to fail; keep both.

    Wait Until Keyword Succeeds    5 min    5 sec
    ...    Pod container should be serving
    ...    ${TEST_AIRM_API_POD}    ${AIRM_API_NAMESPACE}    ${AIRM_API_CONTAINER}
    Pod container should not have restarted
    ...    ${TEST_AIRM_API_POD}    ${AIRM_API_NAMESPACE}    ${AIRM_API_CONTAINER}
    Pod log should not report
    ...    ${TEST_AIRM_API_POD}    ${AIRM_API_NAMESPACE}    ${AIRM_API_CONTAINER}    Downloading
