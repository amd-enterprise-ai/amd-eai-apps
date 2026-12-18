# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       E2E coverage for the unified Envoy AI Gateway.
...                 Verifies the single OpenAI-compatible endpoint that serves all
...                 deployed AIMs: model discovery on /v1/models, inference happy
...                 path with API-key auth, auth enforcement, undeploy cleanup,
...                 error mapping for unknown models, and correct
...                 per-backend routing when two AIMs share a model name. The AI
...                 Gateway is the only external entry point for AIM inference (the per-AIM /workbench/{uuid} route is
...                 removed), so this suite is the canonical coverage for that
...                 contract.
...
...                 Suite design mirrors api_keys.robot: a single project is
...                 created once in Suite Setup, the AIM is deployed lazily by
...                 the idempotent precondition keywords and reused across
...                 tests, and the destructive undeploy scenario runs last so
...                 it doesn't tear down state needed by earlier tests.
Resource            resources/aiwb_ai_gateway.resource
Resource            resources/aims/api_keys.resource
Resource            resources/aiwb_aims.resource
Resource            resources/airm_projects.resource

Suite Setup         Initialize AIMS API key test environment
Suite Teardown      Run Keywords    AIM deployments created by this suite are removed
...                 AND    Clean Up All Tracked Resources
...                 AND    Release quota held by shared projects


*** Test Cases ***
Inference works through the AI Gateway for a model served on CPU
    [Documentation]    A cluster without GPUs still serves and answers a small model: deploy the
    ...    smallest AIM with a CPU profile and chat with it through the AI Gateway. Deliberately not
    ...    tagged needs-aim-images or gpu, so a CPU-only cluster runs it. A cluster with no Ready CPU
    ...    AIM profile has nothing to serve and reports it as not applicable. It asks the quota donor for
    ...    its own footprint, so it passes whatever other scenarios already reserved. A CPU model
    ...    is slow over its first request, so the scenario waits that out before timing the chat.
    [Tags]    ai-gateway    inference    api-keys    positive    cpu    requires-hf-token    requires-cpu-aim
    [Teardown]    Remove AIM deployment and project created by this test

    Given a fresh project with user access exists
    And the project has a small CPU-only quota available
    And the AI Gateway endpoint is available
    And a HuggingFace token is available for AIM deployment
    And any CPU-served AIM is deployed and running
    And the running AIM's external endpoint is recorded
    And the running AIM has an API key
    And the running AIM has answered its first chat through the AI Gateway
    When a chat completion request is sent to the AI Gateway for that model
    Then the model returns a successful response

Deployed AIM appears in the unified model listing
    [Documentation]    Verify that an AIM deployed in the user's project shows up in the
    ...    OpenAI-compatible /v1/models response served by the AI Gateway.
    [Tags]    ai-gateway    inference    api-keys    requires-gpu    needs-aim-images    requires-gpu-unallocated:1

    Given a ready project with user access exists
    And the gateway project has GPU quota available
    And the AI Gateway endpoint is available
    And a HuggingFace token is available for AIM deployment
    And an AIM model is running with api key
    When the unified /v1/models endpoint is queried with a valid API key
    Then the deployed AIM is listed among the available models

Inference works through the AI Gateway with a valid API key
    [Documentation]    Verify that a chat completion request routed through the AI
    ...    Gateway with a valid API key reaches the deployed AIM and returns an
    ...    OpenAI-shaped response.
    [Tags]    ai-gateway    inference    api-keys    positive    requires-gpu    needs-aim-images    requires-gpu-unallocated:1

    Given a ready project with user access exists
    And the gateway project has GPU quota available
    And the AI Gateway endpoint is available
    And a HuggingFace token is available for AIM deployment
    And an AIM model is running with api key
    When a chat completion request is sent to the AI Gateway for that model
    Then the model returns a successful response

Inference works through the AI Gateway for a client that names the gateway port
    [Documentation]    Verify that a client whose base URL names the port, and that
    ...    therefore sends the port in the Host header, reaches the deployed AIM like a
    ...    client that sends the bare hostname.
    [Tags]    ai-gateway    inference    api-keys    positive    requires-gpu    needs-aim-images    requires-gpu-unallocated:1

    Given a ready project with user access exists
    And the gateway project has GPU quota available
    And the AI Gateway endpoint is available
    And a HuggingFace token is available for AIM deployment
    And an AIM model is running with api key
    When a chat completion request is sent to the AI Gateway by a client that names the gateway port
    Then the model returns a successful response

Inference is refused for a request addressed to a different hostname
    [Documentation]    Verify that the models of the AI Gateway answer only on the gateway's
    ...    own hostname: a request that the gateway serves on its own hostname is refused
    ...    when it names another hostname of the same domain. The model answers on the
    ...    gateway's hostname first, so the refusal cannot come from an API key that the
    ...    gateway does not accept yet.
    [Tags]    ai-gateway    inference    api-keys    negative    requires-gpu    needs-aim-images    requires-gpu-unallocated:1

    Given a ready project with user access exists
    And the gateway project has GPU quota available
    And the AI Gateway endpoint is available
    And a HuggingFace token is available for AIM deployment
    And an AIM model is running with api key
    And the running AIM has answered its first chat through the AI Gateway
    When a chat completion request is sent to the AI Gateway under a different hostname
    Then the request fails with a client error

Anthropic Messages clients can reach a deployed AIM through the AI Gateway
    [Documentation]    Verify that a client speaking the Anthropic Messages API, such as Claude
    ...    Code, gets an answer from an OpenAI-compatible AIM through the AI Gateway.
    [Tags]    ai-gateway    inference    api-keys    anthropic    positive    requires-gpu    needs-aim-images    requires-gpu-unallocated:1

    Given a ready project with user access exists
    And the gateway project has GPU quota available
    And the AI Gateway endpoint is available
    And a HuggingFace token is available for AIM deployment
    And an AIM model is running with api key
    When an Anthropic Messages request is sent to the AI Gateway for that model
    Then the model returns an Anthropic message

Anthropic clients see the deployed AIM in their model listing
    [Documentation]    Verify that a client speaking the Anthropic API, such as Claude Code, can
    ...    list the models its API key reaches through the AI Gateway, in the Anthropic shape.
    [Tags]    ai-gateway    inference    api-keys    anthropic    positive    requires-gpu    needs-aim-images    requires-gpu-unallocated:1

    Given a ready project with user access exists
    And the gateway project has GPU quota available
    And the AI Gateway endpoint is available
    And a HuggingFace token is available for AIM deployment
    And an AIM model is running with api key
    When an Anthropic client lists the models available through the AI Gateway
    Then the deployed AIM is listed as an Anthropic model

Inference is rejected for an API key authorized for a different model
    [Documentation]    Verify that per-model authorization is enforced even when the API key
    ...    holds valid credentials for another model on the same gateway hostname. Regression
    ...    test: old cluster-auth matched HTTPRoutes by hostname only, so a key
    ...    authorized for model-A could reach model-B because the wrong route was selected.
    [Tags]    ai-gateway    inference    api-keys    negative    requires-gpu    requires-gpu-total:2    needs-aim-images    requires-gpu-unallocated:2

    Given a ready project with user access exists
    And the gateway project has GPU quota available
    And the AI Gateway endpoint is available
    And a HuggingFace token is available for AIM deployment
    And an AIM model is running with api key
    And a valid API key authorized for this model exists
    And another model is available on the gateway
    When a chat completion request is sent to the AI Gateway for the other model with the authorized key
    Then the request is rejected with an authentication error

Multipart inference requests reach the backend instead of being rejected by the gateway
    [Documentation]    Verify that an OpenAI-shaped audio request — multipart/form-data with the
    ...    model as a form field and no routing headers — is parsed and authorized by the
    ...    gateway rather than refused inside it.
    ...
    ...    Regression test for the audio path being unusable: two components on the request path
    ...    JSON-decoded every body in order to read the model, and a multipart body fails that
    ...    decode on the leading "--" of its boundary. The body-aware authorizer answered
    ...    "invalid json body" and the endpoint picker answered "error unmarshaling request
    ...    bodyMap", so no audio endpoint was reachable on any model.
    ...
    ...    The suite's AIM is a chat model, so the backend itself refuses an audio path with an
    ...    OpenAI error saying it does not serve that API. That is the expected outcome: the
    ...    assertion is that the model answered at all, which is what both regressions prevent.
    [Tags]    ai-gateway    inference    api-keys    multipart    requires-gpu    needs-aim-images    requires-gpu-unallocated:1

    Given a ready project with user access exists
    And the gateway project has GPU quota available
    And the AI Gateway endpoint is available
    And a HuggingFace token is available for AIM deployment
    And an AIM model is running with api key
    When a transcription request is sent to the AI Gateway without routing headers
    Then the gateway does not reject the request as malformed

Multipart inference that repeats the model field is refused
    [Documentation]    A multipart body that names the model more than once is refused by the
    ...    gateway rather than authorized on one occurrence of the field, since form parsers
    ...    disagree on which occurrence wins. Here both occurrences name the same model; the
    ...    refusal depends only on the field repeating.
    [Tags]    ai-gateway    inference    api-keys    multipart    negative    requires-gpu    needs-aim-images    requires-gpu-unallocated:1

    Given a ready project with user access exists
    And the gateway project has GPU quota available
    And the AI Gateway endpoint is available
    And a HuggingFace token is available for AIM deployment
    And an AIM model is running with api key
    When a transcription request naming the model twice is sent to the AI Gateway
    Then the request is refused as ambiguous

Multipart inference is rejected for an API key authorized for a different model
    [Documentation]    Verify that per-model authorization holds on the multipart path. The
    ...    multipart body is read by different code than the JSON body, so the authorization
    ...    decision has to be proved separately here.
    ...
    ...    Regression test for a cross-model bypass: an earlier revision inferred the multipart
    ...    boundary from the body when Content-Type was unavailable. RFC 2046 makes a compliant
    ...    reader discard everything before the first real boundary, so a body could open with a
    ...    decoy document naming an allowed model and be authorized on it while every parser
    ...    downstream read a second, forbidden one.
    [Tags]    ai-gateway    inference    api-keys    multipart    negative    requires-gpu    requires-gpu-total:2    needs-aim-images    requires-gpu-unallocated:2

    Given a ready project with user access exists
    And the gateway project has GPU quota available
    And the AI Gateway endpoint is available
    And a HuggingFace token is available for AIM deployment
    And an AIM model is running with api key
    And a valid API key authorized for this model exists
    And another model is available on the gateway
    When a transcription request is sent to the AI Gateway for the other model with the authorized key
    Then the request is rejected with an authentication error

Inference is rejected without an API key
    [Documentation]    Verify that the AI Gateway enforces authentication: a chat
    ...    completion request with no Authorization header is rejected before
    ...    reaching the backend.
    [Tags]    ai-gateway    inference    api-keys    negative    requires-gpu    needs-aim-images    requires-gpu-unallocated:1

    Given a ready project with user access exists
    And the gateway project has GPU quota available
    And the AI Gateway endpoint is available
    And a HuggingFace token is available for AIM deployment
    And an AIM model is running with api key
    When a chat completion request is sent to the AI Gateway without an API key
    Then the request is rejected with an authentication error

Inference is rejected with an invalid API key
    [Documentation]    Verify that the AI Gateway rejects requests carrying an
    ...    unrecognised Bearer token, distinct from the no-header case.
    [Tags]    ai-gateway    inference    api-keys    negative    requires-gpu    needs-aim-images    requires-gpu-unallocated:1

    Given a ready project with user access exists
    And the gateway project has GPU quota available
    And the AI Gateway endpoint is available
    And a HuggingFace token is available for AIM deployment
    And an AIM model is running with api key
    When a chat completion request is sent to the AI Gateway with an invalid API key
    Then the request is rejected with an authentication error

Chat completion request for an unknown model is rejected
    [Documentation]    Verify that the AI Gateway maps an unknown model name to a
    ...    client error (4xx) rather than surfacing a 5xx server failure.
    [Tags]    ai-gateway    inference    api-keys    negative    requires-gpu    needs-aim-images    requires-gpu-unallocated:1

    Given a ready project with user access exists
    And the gateway project has GPU quota available
    And the AI Gateway endpoint is available
    And a HuggingFace token is available for AIM deployment
    And an AIM model is running with api key
    When a chat completion request is sent for a model name that does not exist
    Then the request fails with a client error

Inference routes to the correct backend when two AIMs share a model name
    [Documentation]    When two AIMs serve the same model name (deployed in two projects), a
    ...    request that targets a backend by UUID must reach that exact backend, not the
    ...    co-hosted one. Envoy merges the per-AIM AIGatewayRoutes, and between model-name
    ...    rules of equal specificity the creation timestamp decides, which can pick the
    ...    wrong deployment. The UUID rule (x-ai-eg-backend + x-ai-eg-model) is more specific
    ...    than any model-name rule, so it wins; the client sets both routing headers (see
    ...    Send Chat Completion To AI Gateway).
    ...
    ...    No response field identifies the backend (both echo the same served model name),
    ...    so routing is verified via per-backend generated-token counters (vLLM
    ...    generation_tokens_total, exposed as the raw cumulative `total_tokens` metric scoped
    ...    by workload_id = backend UUID). Both directions are checked: a request targeting B
    ...    must increment only B's counter, and a request targeting A only A's — guarding
    ...    against routing collapsing onto a single backend.
    [Tags]    ai-gateway    inference    routing    metrics    requires-gpu    requires-gpu-total:2    needs-aim-images    requires-gpu-unallocated:2

    Given a ready project with user access exists
    And the gateway project has GPU quota available
    And the AI Gateway endpoint is available
    And a HuggingFace token is available for AIM deployment
    And an AIM model is running with api key
    And the same AIM model is deployed in a second project
    When a chat completion is sent through the AI Gateway targeting backend B
    Then only backend B served the request
    When a chat completion is sent through the AI Gateway targeting backend A
    Then only backend A served the request

Inference through the backend-UUID path without a model header authorizes the correct key
    [Documentation]    Regression test: a request that targets a backend by UUID
    ...    (x-ai-eg-backend) but omits the optional x-ai-eg-model header must still bind to that
    ...    backend's apiKeyAuth and serve. Before the backend-only route rule was added, a
    ...    model-less backend request matched no backend rule and the correct key was wrongly
    ...    rejected on this path.
    [Tags]    ai-gateway    inference    api-keys    routing    positive    requires-gpu    needs-aim-images    requires-gpu-unallocated:1

    Given a ready project with user access exists
    And the gateway project has GPU quota available
    And the AI Gateway endpoint is available
    And a HuggingFace token is available for AIM deployment
    And an AIM model is running with api key
    When a chat completion is sent to the backend by UUID without the model header
    Then the model returns a successful response

Inference through the backend-UUID path without a model header is rejected for an unauthorized key
    [Documentation]    Regression test for an auth bypass: a key not bound to the AIM
    ...    must be rejected on the backend-UUID / no-model-header path. Before the fix this request
    ...    matched no backend rule and was authorized against the wrong policy, letting an
    ...    unauthorized key invoke the model.
    [Tags]    ai-gateway    inference    api-keys    routing    negative    requires-gpu    needs-aim-images    requires-gpu-unallocated:1

    Given a ready project with user access exists
    And the gateway project has GPU quota available
    And the AI Gateway endpoint is available
    And a HuggingFace token is available for AIM deployment
    And an AIM model is running with api key
    And an API key not authorized for this model exists
    When a chat completion is sent to the backend by UUID without the model header using an unauthorized key
    Then the request is rejected with an authentication error

Inference targeting a backend by UUID is authorized against that backend, not a model named in the header
    [Documentation]    Regression test: a request that targets backend A by
    ...    UUID (x-ai-eg-backend) but names a different deployed model B in x-ai-eg-model must be
    ...    authorized against A. A key valid only for B must be rejected — before the wildcard backend
    ...    rule, the mismatched model header pulled the request onto B's route and B's SecurityPolicy
    ...    wrongly authorized a request that x-ai-eg-backend still served from A (cross-model bypass).
    [Tags]    ai-gateway    inference    api-keys    routing    negative    requires-gpu    requires-gpu-total:2    needs-aim-images    requires-gpu-unallocated:2

    Given a ready project with user access exists
    And the gateway project has GPU quota available
    And the AI Gateway endpoint is available
    And a HuggingFace token is available for AIM deployment
    And an AIM model is running with api key
    And a second model with its own key is available
    When a chat completion targets backend A by UUID naming model B, using model B's key
    Then the request is rejected with an authentication error

Inference targeting a backend by UUID with the correct key is served despite a mismatched model header
    [Documentation]    Backend-wins semantics: the same backend-A/UUID request
    ...    naming model B in x-ai-eg-model, but carrying A's key, must be served by A — the backend
    ...    header is authoritative and the mismatched model header is ignored.
    [Tags]    ai-gateway    inference    api-keys    routing    positive    requires-gpu    requires-gpu-total:2    needs-aim-images    requires-gpu-unallocated:2

    Given a ready project with user access exists
    And the gateway project has GPU quota available
    And the AI Gateway endpoint is available
    And a HuggingFace token is available for AIM deployment
    And an AIM model is running with api key
    And a second model with its own key is available
    When a chat completion targets backend A by UUID naming model B, using model A's key
    Then the model returns a successful response

# Destructive — runs last so it doesn't tear down state shared with earlier tests.
Undeploying an AIM keeps workbench endpoints available and removes its route
    [Documentation]    Two post-undeploy guarantees in one flow.
    ...    After an AIM is undeployed, the AIWB inference list, workloads, and
    ...    workload-metrics endpoints must remain available (no HTTP 500).
    ...    The AIM's AI Gateway route must also be removed — verified via kubectl on the
    ...    route's unique backend UUID rather than the /v1/models listing, because model
    ...    names are shared across projects on a multi-tenant cluster and would not
    ...    disappear when only this project's AIM is removed.
    [Tags]    ai-gateway    undeploy    cleanup    regression    kubectl    requires-gpu    needs-aim-images    requires-gpu-unallocated:1

    Given a ready project with user access exists
    And the gateway project has GPU quota available
    And the AI Gateway endpoint is available
    And a HuggingFace token is available for AIM deployment
    And an AIM model is running with api key
    When AIM is undeployed
    Then AIWB workbench endpoints should remain accessible for 6 seconds after undeploy
    And the AIM's AI Gateway route is removed
