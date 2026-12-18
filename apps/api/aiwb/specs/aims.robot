# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation       Test scenarios for AIWB API AIMs endpoints.
...                 Verifies AIM deployment, listing, undeployment and management operations.
...
...                 Suite Efficiency Design:
...                 Most scenarios reuse one project, deleted at suite teardown, avoiding costly
...                 per-test project cleanup and the ~8-10 minute namespace termination wait for
...                 active workloads. The CPU/EPYC metrics scenario is intentionally isolated in a
...                 fresh CPU-only project; its test teardown undeploys the AIM before suite teardown
...                 deletes that project. Each test still declares its preconditions via Given steps.
...
...                 The AIM precondition keywords ("AIM is deployed", "AIM is deployed and
...                 running") are idempotent: they check if an AIM service already exists in the
...                 namespace and reuse it, only deploying when needed. This means running the
...                 full suite deploys the AIM once and reuses it across tests.
...
...                 Test ordering is intentional:
...                 1. Non-GPU tests (list, get, catalog) run first with no AIM deployment needed
...                 2. Deploy test creates the initial AIM deployment
...                 3. Deployment verification tests (display name, version) run once AIM is running
...                 4. Operational tests (accessibility, listing, logs, details) reuse the running AIM
...                 5. Undeploy test runs last and cleans up the AIM
Resource            resources/aiwb_aims.resource
Resource            resources/airm_keywords.resource
Resource            resources/airm_projects.resource
Suite Teardown      Run Keywords    AIM deployments created by this suite are removed
...                 AND    Clean Up All Tracked Resources
...                 AND    Release quota held by shared projects


*** Test Cases ***
List available AIMs
    [Documentation]    Verify that users can see a list of available AIMs with proper structure
    [Tags]                  aims                    list                    smoke                   needs-aim-images                   skip-in-ci

    Given a ready project with user access exists
    When List AIMs request is sent
    Then response status should be 200
    And Response should contain AIM list
    And Response should contain at least 1 AIMs
    And AIMs in list should have required fields

List available AIMs with Ready status filter
    [Documentation]    Verify that listing AIMs with statusFilter returns only models in Ready status.
    [Tags]                  aims                    list                    catalog                 smoke                   needs-aim-images                   skip-in-ci

    Given a ready project with user access exists
    When List AIMs request is sent with status filter    Ready
    Then response status should be 200
    And Response should contain AIM list
    And AIMs in list should all have status    Ready

Get specific AIM by ID
    [Documentation]    Verify that a specific AIM can be retrieved by its ID
    [Tags]                  aims                    get                     needs-aim-images                     skip-in-ci

    Given a ready project with user access exists
    And an AIM exists in system
    When Get AIM request is sent
    Then response status should be 200
    And Response should contain AIM details

AIM catalog returns models with image metadata
    [Documentation]    Verify that the AIM catalog returns models with complete image metadata
    ...    Tests that each AIM in the catalog has status, imageMetadata with model title,
    ...    canonicalName, tags, and variants fields.
    [Tags]                  aims                    catalog                 smoke                   needs-aim-images                   skip-in-ci

    Given a ready project with user access exists
    When List AIMs request is sent
    Then response status should be 200
    And AIM catalog should contain models with image metadata

AIM catalog exposes hardware footprints for each AIM
    [Documentation]    Verifies that the AIM catalog surfaces each AIM's
    ...    accelerator footprints so the UI can render the AIM's runtime
    ...    options (CPU, or GPU with counts like 1x/2x/8x) without an
    ...    additional lookup. The footprint information may be unpublished
    ...    on clusters whose engine has not yet emitted it.
    [Tags]                  aims                    catalog                 smoke                   needs-aim-images                   skip-in-ci

    Given a ready project with user access exists
    When List AIMs request is sent
    Then response status should be 200
    And Each AIM in the catalog should expose accelerator metadata

User filters the AIM catalog by accelerator type
    [Documentation]    Verifies that the user can filter the AIM catalog by
    ...    accelerator family and receive only AIMs that support that family.
    ...    If the cluster hosts no AIMs supporting the requested family, an
    ...    empty catalog is the correct outcome.
    [Tags]                  aims                    catalog                 smoke                   needs-aim-images                   skip-in-ci

    Given a ready project with user access exists
    When List AIMs request is sent filtered by accelerator type    cpu
    Then response status should be 200
    And Every returned AIM should have accelerator type    cpu

User filters the AIM catalog by multiple accelerator types
    [Documentation]    Verifies that the user can filter the AIM catalog by
    ...    several accelerator families at once and receive every AIM that
    ...    supports at least one of them. An empty catalog is the correct
    ...    outcome when the cluster hosts no AIMs supporting any of the
    ...    requested families.
    [Tags]                  aims                    catalog                 smoke                   needs-aim-images                   skip-in-ci

    Given a ready project with user access exists
    When List AIMs request is sent filtered by accelerator types    cpu    gpu
    Then response status should be 200
    And Every returned AIM should have one of the accelerator types    cpu    gpu

AIM catalog returns profiles for a model
    [Documentation]    Verify that the AIM profiles endpoint returns deployment configurations
    ...    Tests that profiles exist for a given AIM model and have proper CRD structure.
    [Tags]                  aims                    catalog                 smoke                   needs-aim-images                   skip-in-ci

    Given a ready project with user access exists
    And an AIM exists in system
    When List AIM profiles request is sent
    Then response status should be 200
    And Response should contain AIM profiles

User can browse the inference base model catalog page by page
    [Documentation]    The cluster's inference base model catalog is served in
    ...                pages so the UI can paginate as the catalog grows with
    ...                custom AIM onboarding.
    [Tags]                  aims                    catalog                 pagination              skip-in-ci

    Given a ready project with user access exists
    When List AIMs request is sent
    Then the result is returned page by page

Deploy AIM creates workload
    [Documentation]    Verify that deploying an AIM creates a workload and returns workload ID
    ...    Tests that the deployment request is accepted and a workload is created in the database.
    ...    This test intentionally runs before other GPU tests so no AIM is deployed yet.
    [Tags]                  aims                    deploy                  smoke                   requires-gpu    needs-aim-images    requires-gpu-unallocated:1

    Given a ready project with user access exists
    And the project has GPU quota available
    And an AIM exists in system
    ${deploy_data}=         Valid AIM deploy data is prepared
    When Deploy AIM request is sent    ${deploy_data}
    Then response status should be 202
    And Response should contain workload ID
    And AIM workload should exist in database

Deploy AIM with runtime profile overrides persists on AIMService CR
    [Documentation]    Deploy-time selector criteria and profile override fields from the
    ...    request are written to the AIMService CR manifest.
    [Tags]                  aims                    deploy                  requires-gpu-model:MI300X    requires-gpu-count:2    kubectl    needs-aim-images    requires-gpu-unallocated:2

    Given a ready project with user access exists
    And the project has runtime-override quota available
    And an AIM compatible with runtime profile overrides exists
    When Deploy AIM request is sent with runtime profile overrides
    Then response status should be 202
    And AIMService CR should have runtime profile overrides in kubernetes

Deploy-time profile overrides reach the catalog AIM inference pod
    [Documentation]    The partitioned-cluster use case end-to-end: deploy a catalog AIM with
    ...    runtime profile overrides, let it reach Running, and confirm the live inference pod
    ...    runs with the requested accelerator product and count and the requested engine
    ...    argument and env var. Precision and selector criteria are asserted on the AIMService
    ...    CR (deploy-time selector); the pod assertions prove the overrides reached the
    ...    running model server, not just the manifest. Teardown removes the deployment so a
    ...    mid-test failure cannot leave an AIMService behind.
    [Tags]                  aims                    deploy                  profile                 requires-gpu-model:MI300X    requires-gpu-count:2    kubectl    needs-aim-images    requires-gpu-unallocated:2
    [Teardown]              Remove AIM deployment if present
    Given a ready project with user access exists
    And the project has runtime-override quota available
    And an AIM compatible with runtime profile overrides exists
    When Deploy AIM request is sent with runtime profile overrides
    Then response status should be 202
    And AIMService CR should have runtime profile overrides in kubernetes
    And Deployed AIM reaches Running state
    And the running inference pod should request 2 accelerators
    And the running inference pod should run on "MI300X" accelerators
    And the running inference pod should use engine env "VLLM_LOGGING_LEVEL" set to "DEBUG"
    And the running inference pod should run with engine argument "8192"

Hardware settings from the profile are applied
    [Documentation]    Editing the accelerator in a downloaded profile changes which accelerator the
    ...    new deployment asks for. The edited accelerator exists on no node, so the deployment stays
    ...    unschedulable; what is checked is what it targets, on the deployment the engine reconciles.
    [Tags]                  aims                    deploy                  profile                 kubectl                 requires-gpu-model:MI300X    requires-gpu-count:1    needs-aim-images    requires-gpu-unallocated:1
    [Teardown]              AIM deployments created by this suite are removed
    Given a ready project with user access exists
    And the project has GPU quota available
    And a running catalog AIM whose profile has been downloaded
    When the user changes the accelerator settings in the profile and deploys the model with it
    Then the new deployment targets the accelerator described in the profile

Container environment from the profile is applied
    [Documentation]    A container environment variable added to a downloaded profile reaches the
    ...    running inference pod of the new deployment.
    [Tags]                  aims                    deploy                  profile                 kubectl                 requires-gpu-model:MI300X    requires-gpu-count:1    needs-aim-images    requires-gpu-unallocated:1
    [Teardown]              AIM deployments created by this suite are removed
    Given a ready project with user access exists
    And the project has GPU quota available
    And a downloaded profile of a catalog AIM
    When the user adds a container environment variable to the profile and deploys with it
    Then the running deployment has that environment variable

Resource requests from the profile are applied
    [Documentation]    Resource requests set in a downloaded profile are the ones the running inference
    ...    pod of the new deployment carries.
    [Tags]                  aims                    deploy                  profile                 kubectl                 requires-gpu-model:MI300X    requires-gpu-count:1    needs-aim-images    requires-gpu-unallocated:1
    [Teardown]              AIM deployments created by this suite are removed
    Given a ready project with user access exists
    And the project has GPU quota available
    And a downloaded profile of a catalog AIM
    When the user sets resource requests in the profile and deploys with it
    Then the deployment requests those resources

A downloaded profile redeploys unchanged
    [Documentation]    Downloading the profile of a deployment made from an edited profile and deploying
    ...    it untouched gives a deployment with the same settings, and the deployment is marked as
    ...    running a custom profile.
    [Tags]                  aims                    deploy                  profile                 kubectl                 requires-gpu-model:MI300X    requires-gpu-count:1    needs-aim-images    requires-gpu-unallocated:1
    [Teardown]              AIM deployments created by this suite are removed
    Given a ready project with user access exists
    And the project has GPU quota available
    And a deployment created from an edited profile
    When the user downloads its profile and deploys the model with it unchanged
    Then the downloaded profile carries the edit
    And the new deployment has the same settings as the first
    And the deployment is marked as running a custom profile

A catalog profile can be downloaded without deploying the model
    [Documentation]    Before anything is deployed, the profile of a catalog AIM can be downloaded as
    ...    a file that names the model and the serving settings, ready to be edited.
    [Tags]                  aims                    profile                 needs-aim-images
    Given an AIM exists in system
    When the user downloads the profile of the catalog AIM without deploying it
    Then the downloaded profile names the catalog AIM and its serving settings

Settings the platform cannot change per deployment are refused
    [Documentation]    A profile whose precision differs from its catalog profile is turned away with
    ...    a message naming what cannot change, instead of silently running something else.
    [Tags]                  aims                    deploy                  profile                 needs-aim-images
    [Teardown]              AIM deployments created by this suite are removed
    Given a ready project with user access exists
    And the profile of a catalog AIM is downloaded without deploying it
    When the user changes the precision in the profile and tries to deploy with it
    Then the deployment is refused with an explanation of what cannot change

Secret references in the profile are refused
    [Documentation]    A profile file cannot carry a secret reference; the request is refused and no
    ...    deployment is created for it.
    [Tags]                  aims                    deploy                  profile                 needs-aim-images
    [Teardown]              AIM deployments created by this suite are removed
    Given a ready project with user access exists
    And the profile of a catalog AIM is downloaded without deploying it
    When the user adds a container environment variable that reads a secret and tries to deploy
    Then the deployment is refused because secret references are not supported

A profile downloaded from another model is refused
    [Documentation]    A profile file belongs to the model it was downloaded from; deploying a different
    ...    model with it is turned away with a message saying so, and nothing is created.
    [Tags]                  aims                    deploy                  profile                 needs-aim-images
    [Teardown]              AIM deployments created by this suite are removed
    Given a ready project with user access exists
    And the profile of a catalog AIM is downloaded without deploying it
    When the user changes the model in the profile and tries to deploy with it
    Then the deployment is refused and the message mentions "another model"

Tensor parallelism beyond the requested GPUs is refused
    [Documentation]    A profile that spreads the model over more GPUs than it requests could never be
    ...    scheduled, so it is turned away with a message saying so instead of leaving a pending pod.
    [Tags]                  aims                    deploy                  profile                 needs-aim-images
    [Teardown]              AIM deployments created by this suite are removed
    Given a ready project with user access exists
    And the profile of a catalog AIM is downloaded without deploying it
    When the user asks for more GPUs through tensor parallelism than the profile requests and tries to deploy
    Then the deployment is refused and the message mentions "needs more GPUs"

An accelerator count that cannot be requested is refused
    [Documentation]    A profile that asks for no GPUs on a deployment that runs on them cannot be
    ...    scheduled as written, so it is turned away with a message saying so, and nothing is created.
    [Tags]                  aims                    deploy                  profile                 needs-aim-images
    [Teardown]              AIM deployments created by this suite are removed
    Given a ready project with user access exists
    And the profile of a catalog AIM is downloaded without deploying it
    When the user sets the accelerator count in the profile to ${0} and tries to deploy
    Then the deployment is refused and the message mentions "accelerator_count"

A profile downloaded from a deployment with a LoRA rank ceiling leaves the ceiling out
    [Documentation]    The platform manages the highest LoRA rank a deployment serves, so the profile
    ...    it exports does not carry it, although the running deployment does.
    [Tags]                  aims                    deploy                  profile                 lora                    requires-gpu                     kubectl    needs-aim-images    requires-gpu-unallocated:1
    [Teardown]              AIM deployments created by this suite are removed
    Given a ready project with user access exists
    And an AIM that can serve adapters exists in system
    And the project has GPU quota for that AIM
    And a running deployment with a LoRA rank ceiling
    When the user downloads the profile of the deployment
    Then the downloaded profile does not set the LoRA rank ceiling

The LoRA rank ceiling cannot be set in a profile
    [Documentation]    The platform manages the highest LoRA rank a deployment serves, so a profile that
    ...    sets it is turned away with a message saying so, and nothing is created.
    [Tags]                  aims                    deploy                  profile                 needs-aim-images
    [Teardown]              AIM deployments created by this suite are removed
    Given a ready project with user access exists
    And the profile of a catalog AIM is downloaded without deploying it
    When the user sets the LoRA rank ceiling in the profile and tries to deploy
    Then the deployment is refused and the message mentions "LoRA rank ceiling"

Set and read back the maximum LoRA adapter rank for a deployment
    [Documentation]    Guards that a chosen rank ceiling survives the whole trip: it reaches the
    ...    deployment the engine reconciles, and it reads back from the deployment details.
    [Tags]                  aims                    deploy                  lora                    requires-gpu                     kubectl    needs-aim-images    requires-gpu-unallocated:1
    [Teardown]              Remove AIM deployment if present
    Given a ready project with user access exists
    And an AIM that can serve adapters exists in system
    And the project has GPU quota for that AIM
    When Deploy AIM request is sent with maximum LoRA adapter rank    ${16}
    Then response status should be 202
    And the deployment should honor the maximum LoRA adapter rank    ${16}
    And the deployment details should report the maximum LoRA adapter rank    ${16}

Deploy without a maximum LoRA adapter rank
    [Documentation]    Guards against the platform filling in a ceiling nobody asked for, which
    ...    would outlive any later change to the runtime's own default. Read off the deployment the
    ...    engine reconciles, since an echo of the request cannot show a value added further down.
    [Tags]                  aims                    deploy                  lora                    requires-gpu                     kubectl    needs-aim-images    requires-gpu-unallocated:1
    [Teardown]              Remove AIM deployment if present
    Given a ready project with user access exists
    And an AIM that can serve adapters exists in system
    And the project has GPU quota for that AIM
    When Deploy AIM request is sent without a maximum LoRA adapter rank
    Then response status should be 202
    And the deployment should leave the maximum LoRA adapter rank to the serving runtime

Reject the maximum LoRA adapter rank given as an engine argument
    [Documentation]    Guards against the engine flag being accepted as a second way to set the
    ...    rank, which would leave two spellings with no defined winner.
    [Tags]                  aims                    deploy                  lora    needs-aim-images
    Given a ready project with user access exists
    And an AIM exists in system
    When Deploy AIM request is sent with the maximum LoRA adapter rank as an engine argument    ${32}
    Then the deploy should be refused as a rank spelled as an engine argument

Reject an unsupported maximum LoRA adapter rank
    [Documentation]    Guards against a rank the serving runtime cannot honour reaching a
    ...    deployment, where it would surface only once the model server refuses it.
    [Tags]                  aims                    deploy                  lora    needs-aim-images
    Given a ready project with user access exists
    And an AIM exists in system
    When Deploy AIM request is sent with an unsupported maximum LoRA adapter rank    ${33}
    Then the deploy should be refused as an unsupported rank

Reject a maximum LoRA adapter rank that is not a whole number
    [Documentation]    Neither shape below is a whole number, yet each passes for one: the boolean
    ...    equals the smallest supported rank, and a rank written with a fractional part of zero
    ...    rounds onto a supported one. Either way the deployment would come up at a rank nobody
    ...    asked for, so both are refused for the same reason and are one scenario over the shapes.
    [Tags]                  aims                    deploy                  lora    needs-aim-images
    [Setup]    Run Keywords    Given a ready project with user access exists
    ...    AND    an AIM exists in system
    [Template]    A maximum LoRA adapter rank that is not a whole number should be refused
    ${True}
    ${32.0}

Reject a maximum LoRA adapter rank outside dynamic adapter serving
    [Documentation]    Guards against a hand-picked ceiling on a deployment that derives its own
    ...    from the adapters it declares, where the operator would never see it applied.
    [Tags]                  aims                    deploy                  lora    needs-aim-images
    Given a ready project with user access exists
    And an AIM exists in system
    When Deploy AIM request is sent with a maximum LoRA adapter rank outside dynamic adapter serving    ${32}
    Then the deploy should be refused as a rank outside dynamic adapter serving

Deployed AIM starts running
    [Documentation]    Verify that a deployed AIM workload reaches Running status
    [Tags]                  aims                    deploy                  status                  requires-gpu    needs-aim-images    requires-gpu-unallocated:1

    Given a ready project with user access exists
    And the project has GPU quota available
    And AIM is deployed
    Then Deployed AIM reaches Running state

Deployed AIM has correct display name
    [Documentation]    Verify that the deployed AIM has a display name from image metadata
    ...    The display name (title) is part of the AIM's imageMetadata and should be
    ...    consistent between the catalog and the deployed service.
    [Tags]                  aims                    deploy                  details                 requires-gpu    needs-aim-images    requires-gpu-unallocated:1

    Given a ready project with user access exists
    And the project has GPU quota available
    And AIM is deployed and running
    Then AIM service should have display name

Deployed AIM service shows version info
    [Documentation]    Verify that the deployed AIM service has version information
    ...    Tests that the AIM has a versioned image reference and a resolved template.
    [Tags]                  aims                    deploy                  details                 requires-gpu    needs-aim-images    requires-gpu-unallocated:1

    Given a ready project with user access exists
    And the project has GPU quota available
    And AIM is deployed and running
    Then AIM service should have version info

Deployed AIM service profile is visible via resolved template
    [Documentation]    Verify that the deployed AIM service has a resolved template with accessible
    ...    profile metadata (GPU model, GPU count, metric, precision, type).
    ...    This validates the data chain the UI uses to display profile information
    ...    in the workload details page.
    [Tags]    aims    deploy    profile    requires-gpu    needs-aim-images    requires-gpu-unallocated:1

    Given a ready project with user access exists
    And the project has GPU quota available
    And AIM is deployed and running
    Then AIM workload details should include profile information

Deployed AIM is accessible externally
    [Documentation]    Verify that a running AIM workload has external endpoint and is accessible
    ...    Tests that:
    ...    - Workload has external_host
    ...    - External endpoint responds with AIMS API key authentication
    ...    - Endpoint follows standard LLM API format (/v1/models)
    ...
    ...    NOTE: External AIM endpoints require an AIMS API key (not OIDC token).
    ...    The test creates an API key, assigns it to the AIM model, then uses it.
    [Tags]                  aims                    deploy                  external                requires-gpu    needs-aim-images    requires-gpu-unallocated:1

    Given a ready project with user access exists
    And the project has GPU quota available
    And AIM is deployed and running
    Then AIM workload should be accessible externally
    And External endpoint should return available models

List AIMs shows deployed AIM with correct fields
    [Documentation]    Verify that listing AIMs shows deployed AIM with complete information
    ...    Tests that deployed AIMs include AIM details, workload deployment info, and resource metrics in the list view
    [Tags]                  aims                    list                    deployment-status       requires-gpu    needs-aim-images    requires-gpu-unallocated:1

    Given a ready project with user access exists
    And the project has GPU quota available
    And AIM is deployed and running
    When List AIMs request is sent
    Then response status should be 200
    And Response should contain AIM list
    And AIM should have active workload deployment
    And AIM list endpoint should include workload details

View deployed AIM workload logs
    [Documentation]    Verify that users can view logs for a running AIM workload
    ...    Tests that logs have proper structure with timestamp, level, and message
    [Tags]                  aims                    workload                logs                    requires-gpu    needs-aim-images    requires-gpu-unallocated:1

    Given a ready project with user access exists
    And the project has GPU quota available
    And AIM is deployed and running
    When logs are requested from AIM workload
    Then response status should be 200
    And Response should contain log entries

Logs for a still-starting AIM workload return an empty state rather than an error
    [Documentation]    While an AIM is still starting (before any pods exist or logs are
    ...    produced), requesting workload logs should return 200 with a valid response
    ...    (often empty), rather than a not-found error. This avoids false negatives during
    ...    the startup window.
    [Tags]                  aims                    workload                logs                    requires-gpu    needs-aim-images    requires-gpu-unallocated:1

    Given a ready project with user access exists
    And the project has GPU quota available
    And AIM is deployed
    When logs are requested from AIM workload
    Then response status should be 200
    And Response should contain log entries

View deployed AIM workload details
    [Documentation]    Verify that users can view detailed information about a running AIM workload
    ...    Tests that workload details include status, output, allocated resources (GPU count, VRAM), and AIM-specific fields
    [Tags]                  aims                    workload                details                 requires-gpu    needs-aim-images    requires-gpu-unallocated:1

    Given a ready project with user access exists
    And the project has GPU quota available
    And AIM is deployed and running
    When workload details are requested
    Then response status should be 200
    And AIM workload detail endpoint should be complete

List inference deployments filtered to chat-capable models
    [Documentation]    Verify that listing inference deployments with the chat capability
    ...    filter returns only deployments whose model supports chat and whose serving
    ...    stack is fully ready. A running AIM with a chat-capable model should appear.
    [Tags]                  aims                    list                    inference                capability             requires-gpu    needs-aim-images    requires-gpu-unallocated:1

    Given a ready project with user access exists
    And the project has GPU quota available
    And AIM is deployed and running
    When Inference deployments are listed for chat
    Then response status should be 200
    And Chat-capable list should include the running AIM

User can browse inference deployments page by page
    [Documentation]    Inference deployments in a project are served in pages
    ...                rather than as one flat list.
    [Tags]                  aims                    list                    inference                pagination             skip-in-ci

    Given a ready project with user access exists
    When Inference deployments are listed for the project
    Then the result is returned page by page

Inference metric is available for a deployed AIM
    [Documentation]    Verify that an inference metric can be retrieved for a deployed AIM.
    ...    The metrics endpoint returns Prometheus-backed values scoped to the deployment.
    [Tags]                  aims                    inference                metrics                 requires-gpu    needs-aim-images    requires-gpu-unallocated:1

    Given a ready project with user access exists
    And the project has GPU quota available
    And AIM is deployed and running
    When inference metrics are polled until the collector reports a value
    Then Inference metric response should contain a value

Inference metric is available for an AIM served on CPU/EPYC
    [Documentation]    An AIM served on a CPU/EPYC node exposes inference metrics just like a
    ...    GPU-served one. Serve an AIM on CPU/EPYC, then verify it is actually placed on CPU/EPYC
    ...    hardware and that its metric endpoint returns a value.
    [Tags]                  aims                    inference                metrics                 cpu                    kubectl                    requires-hf-token          needs-aim-images          skip-in-ci          requires-cpu-total:200
    [Teardown]              Remove AIM deployment if present

    Given a fresh project with user access exists
    And the project has CPU-only quota available
    And a required HuggingFace token is available for AIM deployment
    And an AIM served on CPU/EPYC is deployed and running
    And the AIM should be served on CPU/EPYC hardware
    When inference metrics are polled until the collector reports a value
    Then Inference metric response should contain a value

Inference replicas are available for a deployed AIM
    [Documentation]    Verify that per-replica pod data can be retrieved for a deployed AIM.
    ...    Each entry should expose the pod name and observable status.
    [Tags]                  aims                    inference                replicas                requires-gpu    needs-aim-images    requires-gpu-unallocated:1

    Given a ready project with user access exists
    And the project has GPU quota available
    And AIM is deployed and running
    When Inference replicas are requested for the deployed AIM
    Then response status should be 200
    And Response should contain per-replica pod data

Undeploy deployed AIM
    [Documentation]    Verify that a deployed AIM can be undeployed
    ...    Tests that the AIM workload is removed from database AND Kubernetes.
    ...    This test runs last in the single-replica suite to avoid forcing redeployment for other tests.
    [Tags]                  aims                    undeploy                kubectl                 requires-gpu    needs-aim-images    requires-gpu-unallocated:1

    Given a ready project with user access exists
    And the project has GPU quota available
    And AIM is deployed and running
    And AIM deployment should exist in kubernetes
    When Undeploy AIM request is sent
    Then response status should be 204
    And Deployed workload should be removed
    And AIM deployment should not exist in kubernetes
    And AIM should not have active workload deployment

Undeployed AIM appears in historical inference list
    [Documentation]    Verify that an AIM that has been undeployed is still
    ...    surfaced by the inference list endpoint when the Deleted status
    ...    filter is applied. This powers the historical-services panel on
    ...    the AIM detail page that survived the removal of the legacy
    ...    /aims/services/history route.
    [Tags]                  aims                    list                    inference               history                 requires-gpu    needs-aim-images    requires-gpu-unallocated:1

    Given a ready project with user access exists
    And the project has GPU quota available
    And AIM is deployed and running
    And AIM is undeployed
    When Historical inference deployments are listed
    Then response status should be 200
    And Historical list should include the undeployed AIM

# Degraded status is not tested in E2E. The AIM engine controller sets Degraded when
# current_replicas < desired_replicas, but K8s ReplicaSet replaces deleted pods within
# seconds -- too fast to reliably observe via API polling. The PATCH endpoint only
# supports autoscaling policy changes (minReplicas/maxReplicas/autoScaling together),
# not direct replica count manipulation, so there is no API-level way to force a
# sustained replica mismatch without invasive cluster operations (e.g., node cordoning).
