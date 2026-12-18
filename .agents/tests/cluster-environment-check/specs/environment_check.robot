# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation    Black-box executable specifications for the operator cluster environment check.
Resource         resources/environment_check.resource

Test Teardown    Clean Up Environment Check

Test Tags        cluster-environment-check    e2e


*** Test Cases ***
Scenario 1: A healthy cluster reports all clear
    [Tags]    smoke
    Given a healthy cluster
    When the operator runs the environment check
    Then the cluster should be reported healthy
    And the exit code should be 0

Scenario 2: No cluster access is not reported healthy
    Given a cluster the operator cannot reach
    When the operator runs the environment check
    Then the cluster should be reported unreachable
    And the cluster should not be reported healthy
    And the exit code should be 2

Scenario 3: Unverified Cilium MTU is not reported healthy
    Given a Cilium cluster whose MTU is left to auto-detect
    When the operator runs the environment check
    Then the cilium-mtu check should be inconclusive
    And the cluster should not be reported healthy
    And the exit code should be 3

Scenario 4: A model download that exceeded its deadline is surfaced
    Given a cluster where a model download exceeded its deadline
    When the operator runs the environment check
    Then the stuck-storage-pods check should be warn
    And the result should name DeadlineExceeded
    And the check should report problems
    And the exit code should be 1

Scenario 5: Missing GPU metrics are reported for an active workload
    Given a cluster running a GPU workload with no metrics delivered
    When the operator runs the environment check
    Then the gpu-metrics check should be warn
    And the check should report problems
    And the exit code should be 1

Scenario 6: An idle cluster does not report missing GPU metrics
    Given an idle cluster with no GPU workload
    When the operator runs the environment check
    Then the gpu-metrics check should be ok

Scenario 6a: A collector that cannot scrape the GPU exporter is reported
    Given a cluster whose collector cannot scrape the GPU metrics exporter
    When the operator runs the environment check
    Then the gpu-metrics check should be warn
    And the check should report problems

Scenario 6c: A collector failing on an unrelated target is not reported
    Given a cluster whose collector fails to scrape only an unrelated target
    When the operator runs the environment check
    Then the gpu-metrics check should be ok

Scenario 6j: A collector that cannot scrape the exporter's metrics port is reported
    Given a cluster whose collector cannot scrape the GPU metrics exporter on its metrics port
    When the operator runs the environment check
    Then the gpu-metrics check should be warn
    And the check should report problems

Scenario 6k: A collector failing on another service of the exporter's host is not reported
    Given a cluster whose collector fails to scrape another service on the exporter's host
    When the operator runs the environment check
    Then the gpu-metrics check should be ok

Scenario 6b: A cluster with no GPUs does not report a missing GPU metrics pipeline
    Given a cluster with no GPUs
    When the operator runs the environment check
    Then the gpu-metrics check should be ok
    And the gpu-schedulable check should be ok

Scenario 6c: A GPU operator's metrics exporter is recognised
    Given a cluster whose GPU metrics exporter is deployed by the GPU operator
    When the operator runs the environment check
    Then the gpu-metrics check should be ok

Scenario 6d: A single-node cluster cannot have diverging network MTUs
    Given a single-node cluster whose network MTU is left to auto-detect
    When the operator runs the environment check
    Then the cilium-mtu check should be ok

Scenario 6e: A cluster with only node-local storage has no shared storage to check
    Given a cluster whose storage is only node-local
    When the operator runs the environment check
    Then the longhorn-health check should be ok

Scenario 6f: SeaweedFS is accepted as the object store
    Given a cluster whose object storage is SeaweedFS rather than MinIO
    When the operator runs the environment check
    Then the object-storage check should be ok
    And the result should name SeaweedFS ready

Scenario 6g: A UI whose Service names its port can be signed in to
    Given a cluster whose UI Service names its port
    When the operator runs the environment check
    Then the ui-auth-endpoints check should be ok

Scenario 6h: A cluster with no end-to-end test namespace has nothing to check there
    Given a cluster with no end-to-end test namespace yet
    When the operator runs the environment check
    Then the aimartifact-rbac check should be ok
    And the gpu-schedulable check should be ok
    And the result should name no e2e-* namespace exists

Scenario 6h2: The test runner's own namespaces are not mistaken for the test namespace
    Given a cluster whose only end-to-end namespaces belong to the test runner
    When the operator runs the environment check
    Then the gpu-schedulable check should be ok
    And the result should name no e2e-* namespace exists

Scenario 6h3: Namespaces the previous lane is still tearing down are not mistaken for the test namespace
    Given a cluster still tearing down the previous lane's end-to-end namespaces
    When the operator runs the environment check
    Then the gpu-schedulable check should be ok
    And the result should name no e2e-* namespace exists

Scenario 6h4: A lane's project namespace without a queue is not mistaken for the test namespace
    Given a cluster whose only end-to-end namespace is a lane's project without a queue
    When the operator runs the environment check
    Then the gpu-schedulable check should be ok
    And the result should name no e2e-* namespace exists

Scenario 6h5: The configured test namespace is reported when it has no queue
    Given a cluster whose configured test namespace has no queue
    When the operator runs the environment check
    Then the gpu-schedulable check should be warn
    And the result should name the test namespace as missing its queue

Scenario 6h6: A namespace the previous lane is tearing down does not displace the test namespace
    Given a cluster still tearing down a lane's namespace beside the test namespace
    When the operator runs the environment check
    Then the gpu-schedulable check should be ok
    And the result should name the test namespace

Scenario 6h7: Namespaces the operator may not list leave the test namespace checks inconclusive
    Given a cluster whose namespaces the operator may not list
    When the operator runs the environment check
    Then the aimartifact-rbac check should be inconclusive
    And the gpu-schedulable check should be inconclusive

Scenario 6h8: Queues the operator may not list leave the test namespace checks inconclusive
    Given a cluster whose queues the operator may not list
    When the operator runs the environment check
    Then the aimartifact-rbac check should be inconclusive
    And the gpu-schedulable check should be inconclusive

Scenario 6i: The end-to-end namespace is found under whatever name the runs gave it
    Given a cluster whose end-to-end test namespace has a different name
    When the operator runs the environment check
    Then the aimartifact-rbac check should be ok
    And the gpu-schedulable check should be ok
    And the result should name e2e-cu-testing

Scenario 7: The test namespace must have usable GPU quota
    Given a cluster whose test namespace has no GPU quota
    When the operator runs the environment check
    Then the gpu-schedulable check should be warn
    And the check should report problems

Scenario 8: Unreadable routing coordinates do not fall back silently
    Given a cluster whose workbench routing coordinates cannot be read
    When the operator runs the environment check
    Then the aim-route-hostnames-ready check should be inconclusive
    And the cluster should not be reported healthy

Scenario 9: Several problems are reported together
    Given a cluster with several known problems
    When the operator runs the environment check
    Then the longhorn-health check should be warn
    And the stuck-storage-pods check should be warn
    And the check should report problems

Scenario 10: The E2E test identity missing its permissions is surfaced
    Given a cluster where the E2E test identity has no permissions
    When the operator runs the environment check
    Then the eai-e2e-rbac check should be warn
    And the check should report problems

Scenario 11: A project stuck being deleted is surfaced
    Given a cluster where a project is stuck being deleted
    When the operator runs the environment check
    Then the airm-quota-health check should be warn
    And the check should report problems

Scenario 12: The inference gateway is not reported healthy when its address cannot be read
    Given a cluster whose inference gateway address cannot be read
    When the operator runs the environment check
    Then the gateway-auth check should be inconclusive
    And the cluster should not be reported healthy

Scenario 12b: A gateway with nothing published to protect is not reported as broken auth
    Given a cluster whose inference gateway has no published routes
    When the operator runs the environment check
    Then the gateway-auth check should be ok
    And the result should name publishes no routes

Scenario 12c: A gateway that cannot reach its published model is surfaced
    Given a cluster whose inference gateway cannot reach its published model
    When the operator runs the environment check
    Then the gateway problem should be reported
    And the check should report problems

Scenario 12d: A gateway that misses one request but answers the next is not held against the cluster
    Given a cluster whose inference gateway misses the first request but answers the next
    When the operator runs the environment check
    Then the gateway-auth check should be ok
    And the cluster should be reported healthy

Scenario 12e: A gateway that never answers is still not reported healthy
    Given a cluster whose inference gateway never answers
    When the operator runs the environment check
    Then the gateway-auth check should be inconclusive
    And the result should name no answer on any of 3 attempts
    And the cluster should not be reported healthy

Scenario 12f: A gateway this host cannot reach is judged by its answer from inside the cluster
    Given a cluster whose inference gateway answers inside the cluster but never answers this host
    When the operator runs the environment check
    Then the gateway-auth check should be ok
    And the result should name answered from inside the cluster
    And the cluster should be reported healthy

Scenario 12g: A gateway that answers neither this host nor the cluster is still not reported healthy
    Given a cluster whose inference gateway answers neither this host nor inside the cluster
    When the operator runs the environment check
    Then the gateway-auth check should be inconclusive
    And the result should name not from inside the cluster either
    And the cluster should not be reported healthy

Scenario 12h: A gateway certificate the in-cluster probe rejects is reported as unproven
    Given a cluster whose workloads do not trust the inference gateway's certificate, which never answers this host
    When the operator runs the environment check
    Then the gateway-auth check should be inconclusive
    And the result should name trusts only public CAs
    And the cluster should not be reported healthy

Scenario 12i: A valid key the in-cluster probe cannot send because of the gateway's certificate is reported as unproven
    Given a cluster whose workloads trust the inference gateway's certificate only until a model is called, which never answers this host
    When the operator validates a gateway key with the environment check
    Then the gateway-auth check should be inconclusive
    And the result should name on the valid-key call
    And the cluster should not be reported healthy

Scenario 12j: A gateway that cannot be probed from inside the cluster names the permission it needs
    Given a cluster whose inference gateway never answers this host and that the checking identity may not probe from inside
    When the operator runs the environment check
    Then the gateway-auth check should be inconclusive
    And the result should name create pods/attach
    And the cluster should not be reported healthy

Scenario 12k: A valid key is judged once, from wherever the gateway answered
    Given a cluster whose inference gateway serves a valid key inside the cluster but never answers this host
    When the operator validates a gateway key with the environment check
    Then the gateway-auth check should be ok
    And the result should name serves a valid one
    And the gateway should have been asked 2 times from inside the cluster
    And the cluster should be reported healthy

Scenario 12l: A valid key that goes unanswered inside the cluster is not asked again
    Given a cluster whose inference gateway refuses an invalid key inside the cluster but never answers a valid one, nor this host
    When the operator validates a gateway key with the environment check
    Then the gateway-auth check should be inconclusive
    And the result should name the valid-key probe could not reach
    And the gateway should have been asked 2 times from inside the cluster
    And the cluster should not be reported healthy

Scenario 13: Deployed products that contain the target specifications are compatible
    Given a cluster whose deployed products contain the target specifications
    When the operator runs the release-spec-skew check
    Then the release-spec-skew check should be ok
    And the exit code should be 0

Scenario 14: A deployed product that predates the target specifications is surfaced
    Given a cluster whose deployed product predates the target specifications
    When the operator runs the release-spec-skew check
    Then the release-spec-skew check should be warn
    And the check should report problems
    And the exit code should be 1

Scenario 15: An unresolvable deployed revision is not reported compatible
    Given a cluster whose deployed revision cannot be established
    When the operator runs the release-spec-skew check
    Then the release-spec-skew check should be inconclusive
    And the cluster should not be reported healthy
    And the exit code should be 3

Scenario 16: A released UI that cannot sign anyone in is not reported healthy
    Given a cluster whose released UI cannot sign anyone in
    When the operator runs the environment check
    Then the ui-auth-endpoints check should be warn
    And the oidc-issuer-consistency check should be warn
    And the app-startup-errors check should be warn
    And the check should report problems
    And the exit code should be 1

Scenario 17: A product pod that restarted recently is surfaced
    Given a cluster where a product pod restarted moments ago
    When the operator runs the environment check
    Then the app-pods-stable check should be warn
    And the check should report problems

Scenario 18: A product pod whose init step restarted recently is surfaced
    Given a cluster where a product pod's init step restarted moments ago
    When the operator runs the environment check
    Then the app-pods-stable check should be warn
    And the result should name wait-for-db
    And the check should report problems

Scenario 19: A UI that nothing routes to is surfaced as a routing failure
    Given a cluster where a UI is installed but nothing routes to it
    When the operator runs the environment check
    Then the ui-auth-endpoints check should be warn
    And the result should name aiwb-ui
    And the check should report problems

Scenario 20: A GPU cluster with no model ready to deploy is surfaced
    Given a GPU cluster where no model is ready to deploy
    When the operator runs the environment check
    Then the aim-ready check should be warn
    And the check should report problems

Scenario 21: Degraded models are surfaced
    Given a cluster whose fine-tuned models are degraded
    When the operator runs the environment check
    Then the aim-model-health check should be warn
    And the result should name fine-tuned-3
    And the check should report problems

Scenario 22: A model that failed to onboard is surfaced
    Given a cluster where a fine-tuned model failed to onboard
    When the operator runs the environment check
    Then the aim-model-health check should be warn
    And the result should name fine-tuned-failed
    And the check should report problems

Scenario 23: An out-of-sync application is surfaced and applications following a branch are named
    Given a cluster whose GitOps applications track mixed revisions and one is out of sync
    When the operator runs the environment check
    Then the argocd-apps check should be warn
    And the result should name not pinned to a release or commit: engine, workbench
    And the check should report problems

Scenario 24: The run records which product versions were tested
    Given a healthy cluster
    When the operator runs the environment check
    Then the deployed-versions check should be ok
    And the result should name airm-api:2.0.4-rc.1

Scenario 25: A UI that offers no way to sign in is not reported healthy
    Given a cluster whose UI offers no way to sign in
    When the operator runs the environment check
    Then the ui-auth-endpoints check should be warn
    And the result should name lists no sign-in provider
    And the check should report problems

Scenario 26: An API whose Swagger login has nowhere to sign in is not reported healthy
    Given a cluster whose API gives its Swagger login nowhere to sign in
    When the operator runs the environment check
    Then the oidc-issuer-consistency check should be warn
    And the result should name no usable discovery URL
    And the check should report problems

Scenario 27: A UI whose issuer can be silently overridden by its image is not certified
    Given a cluster whose UI takes its issuer from a setting that its image can silently override
    When the operator runs the environment check
    Then the oidc-issuer-consistency check should be inconclusive
    And the operator should be told to set the UI's issuer on its Deployment
    And the cluster should not be reported healthy

Scenario 28: The check refuses to send a request from the operator's machine to a multicast address
    Given a cluster whose API hands Swagger a multicast address
    When the operator runs the environment check
    Then the oidc-issuer-consistency check should be inconclusive
    And the result should name non-public address 224.0.0.1
    And the cluster should not be reported healthy

Scenario 29: The check refuses an IPv6 address that reaches cloud metadata
    Given a cluster whose API hands Swagger an address that reaches cloud metadata
    When the operator runs the environment check
    Then the oidc-issuer-consistency check should be inconclusive
    And the result should name non-public address 64:ff9b::a9fe:a9fe
    And the cluster should not be reported healthy

Scenario 30: A build that cannot be identified is not recorded as tested
    Given a cluster where a product pod reports a malformed image digest
    When the operator runs the environment check
    Then the deployed-versions check should be inconclusive
    And the result should name exposes no running image digest
    And the cluster should not be reported healthy

Scenario 31: A ready product that has written no recent log is passed on readiness and the limit is stated
    Given a cluster where the API has written no log recently
    When the operator runs the environment check
    Then the app-startup-errors check should be ok
    And the result should say the API wrote nothing to its log recently

Scenario 32: An API that fetches its signing keys from a URL Keycloak does not serve is not certified
    Given a cluster whose API fetches its signing keys from a URL Keycloak does not serve
    When the operator runs the environment check
    Then the oidc-issuer-consistency check should be inconclusive
    And the result should point at the key location the API really uses
    And the cluster should not be reported healthy

Scenario 33: A cluster whose Keycloak sits at a private address is read and certified
    Given a cluster whose Keycloak issuer host resolves to a private address
    And the operator vouches for the Keycloak host
    When the operator runs the environment check
    Then the oidc-issuer-consistency check should be ok

Scenario 33c: A cluster whose Keycloak sits at an IPv6 unique-local address is read and certified
    Given a cluster whose Keycloak issuer host resolves to a unique-local address
    And the operator vouches for the Keycloak host
    When the operator runs the environment check
    Then the oidc-issuer-consistency check should be ok

Scenario 33f: A Keycloak that misses one discovery request but answers the next is not held against the cluster
    Given a cluster whose Keycloak misses the first discovery request but answers the next
    And the operator vouches for the Keycloak host
    When the operator runs the environment check
    Then the oidc-issuer-consistency check should be ok

Scenario 33g: A Keycloak that never answers discovery is still not reported healthy
    Given a cluster whose Keycloak never answers discovery
    And the operator vouches for the Keycloak host
    When the operator runs the environment check
    Then the oidc-issuer-consistency check should be inconclusive
    And the result should name no answer on any of 3 attempts
    And the cluster should not be reported healthy

Scenario 33h: A Keycloak whose public address never answers this host is judged from the in-cluster document
    Given a cluster whose Keycloak may be read in-cluster but whose public address never answers this host
    And the operator vouches for the public Keycloak host
    When the operator runs the environment check
    Then the oidc-issuer-consistency check should be ok
    And the result should name could not be reached from here

Scenario 33b: A private Keycloak address is refused unless the operator vouches for the host
    Given a cluster whose Keycloak issuer host resolves to a private address
    When the operator runs the environment check
    Then the oidc-issuer-consistency check should be inconclusive
    And the result should name non-public address 10.230.86.173
    And the cluster should not be reported healthy

Scenario 33d: A Keycloak the checking identity may not read in-cluster is judged from its public address
    Given a cluster whose Keycloak may not be read in-cluster but answers on its public address
    And the operator vouches for the Keycloak host
    When the operator runs the environment check
    Then the oidc-issuer-consistency check should be ok

Scenario 33e: A Keycloak whose public address is private to the operator's host is judged from the in-cluster document
    Given a cluster whose Keycloak may be read in-cluster but whose public address is private to the operator's host
    When the operator runs the environment check
    Then the oidc-issuer-consistency check should be ok

Scenario 34: The check refuses a Keycloak host that resolves to the operator's own machine
    Given a cluster whose Keycloak issuer host resolves to a loopback address
    And the operator vouches for the Keycloak host
    When the operator runs the environment check
    Then the oidc-issuer-consistency check should be inconclusive
    And the result should name non-public address 127.0.0.1
    And the cluster should not be reported healthy

Scenario 35: The check refuses a Keycloak host that resolves to cloud metadata
    Given a cluster whose Keycloak issuer host resolves to a link-local address
    And the operator vouches for the Keycloak host
    When the operator runs the environment check
    Then the oidc-issuer-consistency check should be inconclusive
    And the result should name non-public address 169.254.169.254
    And the cluster should not be reported healthy

Scenario 36: A private address is not trusted for a host other than the cluster's own issuer
    Given a cluster whose API hands Swagger another host that resolves to a private address
    And the operator vouches for the Keycloak host
    When the operator runs the environment check
    Then the oidc-issuer-consistency check should be inconclusive
    And the result should name non-public address 10.230.86.173
    And the cluster should not be reported healthy

Scenario 37: A run with no Hugging Face token is not certified for gated fine-tuning
    Given a cluster where the run has no Hugging Face token
    When the operator runs the environment check
    Then the finetuning-hf-token check should be warn
    And the result should name no token
    And the cluster should not be reported healthy


Scenario 38: Problems outside the E2E namespaces do not hold back an E2E run
    Given a cluster whose only problems are outside the E2E namespaces
    When the operator checks whether the E2E suites can run
    Then the cluster should be reported healthy
    And the longhorn-health check should not hold back the E2E run
    And the stuck-storage-pods check should not hold back the E2E run
    And the cilium-mtu check should not hold back the E2E run

Scenario 39: The same problems are all reported in a general health check
    Given a cluster whose only problems are outside the E2E namespaces
    When the operator runs the environment check
    Then the longhorn-health check should be warn
    And the stuck-storage-pods check should be warn
    And the aim-model-health check should be warn
    And the check should report problems

Scenario 40: Idle detached volumes are not reported as unhealthy storage
    Given a cluster whose idle volumes are detached
    When the operator runs the environment check
    Then the longhorn-health check should be ok

Scenario 40b: A newly attached volume that settles is not reported as unhealthy storage
    Given a cluster whose newly attached volume is still settling
    When the operator runs the environment check
    Then the longhorn-health check should be ok

Scenario 40c: An attached volume that stays unknown is reported as unhealthy storage
    Given a cluster whose attached volume stays unknown
    When the operator runs the environment check
    Then the longhorn-health check should be warn

Scenario 40d: Shared storage that cannot mount new volumes is not reported healthy
    Given a cluster whose volume driver on a node has stopped serving
    When the operator checks whether the E2E suites can run
    Then the operator should be told shared storage cannot serve new volumes
    And the cluster should not be reported healthy

Scenario 40e: A finished nightly's leftover namespace holds the next run back
    Given a cluster where a finished nightly left its test namespace behind
    When the operator checks whether the E2E suites can run
    Then the cluster should be reported as holding a finished nightly's leftovers
    And the cluster should not be reported healthy

Scenario 41: A full object store is reported although every pod is ready
    Given a cluster whose object store has filled its volumes
    When the operator checks whether the E2E suites can run
    Then the object-store-fill check should be warn
    And the result should name no writable volume
    And the cluster should not be reported healthy

Scenario 42: A nearly full object store is reported before it fails writes
    Given a cluster whose object store disks are nearly full
    When the operator checks whether the E2E suites can run
    Then the object-store-fill check should be warn
    And the result should name seaweed-volume-0 /data0/ 90%
    And the result should name at or above 85%

Scenario 42a: The object store check judges the bucket the run uses, not the default one
    Given a cluster whose default bucket is full while another bucket can still take writes
    When the operator checks whether the E2E suites can run against the bucket selected-bucket
    Then the object-store-fill check should be ok

Scenario 42b: A full default bucket is still reported when the run uses it
    Given a cluster whose default bucket is full while another bucket can still take writes
    When the operator checks whether the E2E suites can run
    Then the object-store-fill check should be warn
    And the result should name no writable volume

Scenario 43: A cluster that still runs the MinIO tenant keeps passing its object storage check
    Given a cluster that still runs the MinIO tenant instead of SeaweedFS
    When the operator runs the environment check
    Then the object-storage check should be ok

Scenario 44: A model the run does not use does not hold back an E2E run
    Given a cluster with a model the run does not use lacking a profile
    When the operator checks whether the E2E suites can run with the model llama-used
    Then the aim-profiles check should be ok

Scenario 45: A model the run uses is held to its profile
    Given a cluster with a model the run does not use lacking a profile
    When the operator checks whether the E2E suites can run with the model qwen-spare
    Then the aim-profiles check should be warn
    And the cluster should not be reported healthy

Scenario 46: A model the run needs that the cluster does not have is reported
    Given a cluster with a model the run does not use lacking a profile
    When the operator checks whether the E2E suites can run with the model missing-model
    Then the aim-profiles check should be warn
    And the result should name missing-model
    And the cluster should not be reported healthy

Scenario 47: One absent model among several requested is not hidden by the present one
    Given a cluster with a model the run does not use lacking a profile
    When the operator checks whether the E2E suites can run with the models llama-used and gone
    Then the aim-profiles check should be warn
    And the result should name gone
    And the cluster should not be reported healthy

Scenario 48: A lost SeaweedFS is not mistaken for a MinIO cluster
    Given a cluster whose SeaweedFS has lost every pod
    When the operator runs the environment check
    Then the object-storage check should be warn
    And the cluster should not be reported healthy

Scenario 49: Ready SeaweedFS pods behind a Service with no endpoint are not certified
    Given a cluster whose S3 Service has no ready endpoint
    When the operator runs the environment check
    Then the object-storage check should be warn
    And the cluster should not be reported healthy

Scenario 50: An unrelated Ready model does not stand in for a requested model that is not Ready
    Given a cluster whose requested model is not available while another model is Ready
    When the operator checks whether the E2E suites can run with the model llama-used
    Then the aim-ready check should be warn
    And the cluster should not be reported healthy

Scenario 51: A problem inside the E2E namespaces still holds back an E2E run
    Given a cluster with a faulted volume in an E2E namespace
    When the operator checks whether the E2E suites can run
    Then the longhorn-health check should be warn
    And the cluster should not be reported healthy

Scenario 52: An application waiting only for a workload to claim its volume is healthy
    Given a cluster whose GitOps application waits only for a workload to claim its volume
    When the operator runs the environment check
    Then the argocd-apps check should be ok

Scenario 53: An application waiting for a volume is healthy when its secret fetcher is synced
    Given a cluster whose GitOps application has a Synced secret fetcher that reports no health while it waits for a workload to claim its volume
    When the operator runs the environment check
    Then the argocd-apps check should be ok

Scenario 54: An application waiting for a volume is not healthy when its secret fetcher is out of sync
    Given a cluster whose GitOps application has a secret fetcher that is out of sync while it waits for a workload to claim its volume
    When the operator runs the environment check
    Then the argocd-apps check should be warn

Scenario 55: An application waiting for a volume is healthy when its secret fetcher ran as a hook that succeeded
    Given a cluster whose GitOps application has a secret fetcher that ran as a hook and succeeded while it waits for a workload to claim its volume
    When the operator runs the environment check
    Then the argocd-apps check should be ok

Scenario 56: An out-of-sync secret fetcher is not excused by a succeeded hook
    Given a cluster whose GitOps application has a secret fetcher that succeeded as a hook but is out of sync while it waits for a workload to claim its volume
    When the operator runs the environment check
    Then the argocd-apps check should be warn

Scenario 57: An unrecognised resource without health still holds back an application waiting for a volume
    Given a cluster whose GitOps application has an unrecognised resource that reports no health while it waits for a workload to claim its volume
    When the operator runs the environment check
    Then the argocd-apps check should be warn

Scenario 58: A queue configuration stuck failing on a deleted project holds the cluster back
    Given a cluster whose queue configuration is stuck failing on a deleted project
    When the operator runs the environment check
    Then the kaiwo-queue-config check should be warn
    And the check should report problems
    And the cluster should not be reported healthy

Scenario 59: A ready queue configuration that still lists a deleted project holds the cluster back
    Given a cluster whose ready queue configuration still lists a deleted project
    When the operator runs the environment check
    Then the kaiwo-queue-config check should be warn
    And the check should report problems
    And the cluster should not be reported healthy

Scenario 60: A finished job pod that once failed to mount its volume is not reported as stuck
    Given a cluster where a finished job pod once failed to mount its volume
    When the operator runs the environment check
    Then the stuck-storage-pods check should be ok

Scenario 61: A catalog model without a profile for the cluster's GPUs does not hold back an E2E run
    Given a cluster whose catalog has a model without a profile for its GPUs
    When the operator checks whether the E2E suites can run
    Then the aim-profiles check should be warn
    And the aim-profiles check should not hold back the E2E run
    And the cluster should be reported healthy

Scenario 62: A catalog model without a profile for the cluster's GPUs holds back a general check
    Given a cluster whose catalog has a model without a profile for its GPUs
    When the operator runs the environment check
    Then the aim-profiles check should be warn
    And the cluster should not be reported healthy

Scenario 63: An unresolved model profile is not hidden by a catalog model without a profile
    Given a cluster whose catalog also has a model whose profiles are still unresolved
    When the operator checks whether the E2E suites can run
    Then the aim-profiles check should be inconclusive
    And the cluster should not be reported healthy

Scenario 64: A cluster that can deploy no catalog model is not ready for an E2E run
    Given a cluster whose catalog has no model with a profile for its GPUs
    When the operator checks whether the E2E suites can run
    Then the aim-profiles check should be warn
    And the cluster should not be reported healthy

Scenario 65: A model that serves no inference does not make the cluster ready for an E2E run
    Given a cluster whose only model with a profile serves no inference
    When the operator checks whether the E2E suites can run
    Then the aim-profiles check should be warn
    And the cluster should not be reported healthy

Scenario 66: A cluster without GPUs is not held back by a catalog model without a profile
    Given a CPU-only cluster whose catalog has a model without a profile
    When the operator checks whether the E2E suites can run
    Then the aim-profiles check should not hold back the E2E run

Scenario 67: A pod that once failed to mount its volume and has since been deleted is not reported as stuck
    Given a cluster where a pod that once failed to mount its volume has since been deleted
    When the operator runs the environment check
    Then the stuck-storage-pods check should be ok

Scenario 68: A model left behind by an earlier E2E run does not hold back a new one
    Given a cluster where an earlier cancelled E2E run left a degraded model in another E2E namespace
    When the operator checks whether the E2E suites can run
    Then the aim-model-health check should be ok
    And the cluster should be reported healthy

Scenario 69: A leftover model the run explicitly uses is still held to its health
    Given a cluster where an earlier cancelled E2E run left a degraded model in another E2E namespace
    When the operator checks whether the E2E suites can run with the model leftover-model
    Then the aim-model-health check should be warn

Scenario 70: A degraded model in the namespace the run is testing in holds it back
    Given a cluster where an earlier cancelled E2E run left a degraded model in another E2E namespace
    When the operator checks whether the E2E suites can run in the namespace e2e-earlier-run
    Then the aim-model-health check should be warn

Scenario 71: A leftover model is still reported in a general health check
    Given a cluster where an earlier cancelled E2E run left a degraded model in another E2E namespace
    When the operator runs the environment check
    Then the aim-model-health check should be warn

Scenario 72: A healthy application whose target revision cannot be resolved is warned about, not failed
    Given a cluster whose healthy GitOps application cannot resolve its target revision
    When the operator runs the environment check
    Then the argocd-apps check should be ok
    And the result should name unable to resolve 'release/2.5.x' to a commit SHA
    And the cluster should be reported healthy

Scenario 73: A product pod that crashed only during a past outage does not hold a run back
    Given a cluster where a product pod crashed repeatedly during an outage a day ago and has run cleanly since
    When the operator runs the environment check
    Then the app-pods-stable check should be ok
    And the cluster should be reported healthy

Scenario 74: A product pod that keeps crashing is surfaced even between crashes, apart from one that only crashed long ago
    Given a cluster where one product pod has crashed repeatedly in the last few hours and another only during an outage a day ago
    When the operator runs the environment check
    Then the app-pods-stable check should be warn
    And the result should name airm-agent-flapping
    And the result should not name airm-agent-recovered
    And the check should report problems

Scenario 75: An unserved required AIM API version holds the cluster back
    Given a cluster where a required AIM API version is no longer served
    When the operator runs the environment check
    Then the aim-crd-versions check should be warn
    And the check should report problems
    And the cluster should not be reported healthy

Scenario 76: A missing required AIM resource definition holds the cluster back
    Given a cluster where a required AIM resource definition is missing
    When the operator runs the environment check
    Then the aim-crd-versions check should be warn
    And the check should report problems
    And the cluster should not be reported healthy
