# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT
"""Black-box Robot keywords for the cluster environment-check CLI."""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import shutil
import stat
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from robot.api.deco import keyword, library


_ISSUER_HOST = "keycloak-private.test"
# The probe pod the check runs to reach the gateway from inside the cluster (see fake_kubectl).
_IN_CLUSTER_GATEWAY_PROBE = "run e2e-gateway-probe"
_UNTRUSTED_CERTIFICATE = "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get local issuer certificate"
_PROXY_VARIABLES = ("http_proxy", "https_proxy", "all_proxy", "no_proxy")
# A public gateway host this machine has no route to (TEST-NET-3, never routed).
_SILENT_GATEWAY_HOST = "gateway-unrouted.test"
_ADDRESSES = {"unrouted": "203.0.113.9", "private": "10.230.86.173", "unique-local": "fd00::86:173", "loopback": "127.0.0.1", "link-local": "169.254.169.254"}


@library(scope="TEST")
class ClusterEnvironmentCheck:
    """Run the shipped CLI with fixture-backed kubectl responses."""

    def __init__(self) -> None:
        # parents[2] is this suite, which sits outside the skill folder so the catalog does
        # not vendor it; the shipped CLI it drives lives in the matching skill folder.
        suite = Path(__file__).resolve().parents[2]
        self._root = suite.parents[1] / "skills" / suite.name
        self._fixtures = Path(__file__).resolve().parents[1] / "fixtures"
        # The healthy baseline and the fake kubectl live in the skill's own `evals/fixtures`,
        # because `evals/hooks.py` needs them from a vendored copy of the skill and the catalog
        # vendors nothing outside the skill folder. This suite reaches across for them rather
        # than keeping a second copy that could drift.
        self._shared = self._root / "evals" / "fixtures"
        self._temp_dir: Path | None = None
        self._fixture: dict[str, list[Any]] | None = None
        self._result: subprocess.CompletedProcess[str] | None = None
        self._payload: dict[str, Any] | None = None
        self._github: ThreadingHTTPServer | None = None
        self._github_runs: dict[str, str] | None = None
        self._skew_mode: str | None = None
        self._gateway_status: int | None = None
        # Requests the stub gateway drops unanswered before it starts answering.
        self._gateway_drops = 0
        # A gateway this host has no route to: every connection to it times out, as it does from a
        # runner without public egress, rather than being dropped.
        self._gateway_silent = False
        self._gateway: ThreadingHTTPServer | None = None
        self._extra_args: list[str] = []
        self._require_hf_token = False
        self._name_seam: dict[str, str] = {}
        self._keycloak: ThreadingHTTPServer | None = None
        # Discovery requests the stub Keycloak drops unanswered before it starts answering.
        self._keycloak_drops = 0
        self._trusted_hosts: list[str] = []
        # Addresses whose connections time out, as for a host with no route to them.
        self._silent_addresses: set[str] = set()

    @keyword("a cluster whose only problems are outside the E2E namespaces")
    def setup_problems_outside_e2e(self) -> None:
        self._load_fixture("problems_outside_e2e")

    @keyword("a cluster with a faulted volume in an E2E namespace")
    def setup_problem_inside_e2e(self) -> None:
        self._load_fixture("problem_inside_e2e")

    @keyword("a cluster whose volume driver on a node has stopped serving")
    def setup_longhorn_csi_plugin_down(self) -> None:
        self._load_fixture("longhorn_csi_plugin_down")

    @keyword("a cluster where a finished nightly left its test namespace behind")
    def setup_finished_run_namespace_left(self) -> None:
        self._load_fixture("finished_run_namespace_left")
        self._github_runs = {"100": "completed"}

    @keyword("a cluster where a required AIM API version is no longer served")
    def setup_aim_crd_version_unserved(self) -> None:
        self._load_fixture("aim_crd_version_unserved")

    @keyword("a cluster where a required AIM resource definition is missing")
    def setup_aim_crd_missing(self) -> None:
        self._load_fixture("aim_crd_missing")

    @keyword("the operator should be told shared storage cannot serve new volumes")
    def assert_shared_storage_reported(self) -> None:
        check = next(c for c in self._require_payload()["checks"] if c["name"] == "longhorn-components")
        assert check["status"] == "warn" and "cannot reliably attach or mount" in check["verdict"], check

    @keyword("the cluster should be reported as holding a finished nightly's leftovers")
    def assert_leftovers_reported(self) -> None:
        check = next(c for c in self._require_payload()["checks"] if c["name"] == "finished-run-leftovers")
        assert check["status"] == "warn" and "e2e-ci100-testing" in check["verdict"], check

    @keyword("a cluster whose idle volumes are detached")
    def setup_idle_detached_volumes(self) -> None:
        self._load_fixture("idle_detached_volumes")

    @keyword("a cluster whose newly attached volume is still settling")
    def setup_settling_attached_volume(self) -> None:
        self._load_fixture("settling_attached_volume")

    @keyword("a cluster whose attached volume stays unknown")
    def setup_stuck_unknown_attached_volume(self) -> None:
        self._load_fixture("stuck_unknown_attached_volume")

    @keyword("a cluster whose object store has filled its volumes")
    def setup_object_store_full(self) -> None:
        self._load_fixture("object_store_full")

    @keyword("a cluster whose default bucket is full while another bucket can still take writes")
    def setup_default_bucket_full_selected_writable(self) -> None:
        self._load_fixture("object_store_default_bucket_full_selected_writable")

    @keyword("the operator checks whether the E2E suites can run against the bucket ${bucket}")
    def check_for_e2e_with_bucket(self, bucket: str) -> None:
        self._extra_args = ["--mode", "e2e", "--s3-bucket", bucket]
        self.run_environment_check()

    @keyword("a cluster whose object store disks are nearly full")
    def setup_object_store_nearly_full(self) -> None:
        self._load_fixture("object_store_nearly_full")

    @keyword("a cluster that still runs the MinIO tenant instead of SeaweedFS")
    def setup_minio_tenant(self) -> None:
        self._load_fixture("minio_tenant")

    @keyword("a cluster whose SeaweedFS has lost every pod")
    def setup_seaweedfs_down(self) -> None:
        self._load_fixture("seaweedfs_down")

    @keyword("a cluster whose S3 Service has no ready endpoint")
    def setup_s3_service_without_endpoint(self) -> None:
        self._load_fixture("s3_service_no_endpoint")

    @keyword("a cluster whose requested model is not available while another model is Ready")
    def setup_requested_model_not_ready(self) -> None:
        self._load_fixture("requested_model_not_ready")

    @keyword("a cluster with a model the run does not use lacking a profile")
    def setup_unused_model_without_profile(self) -> None:
        self._load_fixture("unused_model_without_profile")

    @keyword("a cluster whose catalog has a model without a profile for its GPUs")
    def setup_catalog_model_without_profile(self) -> None:
        self._load_fixture("catalog_model_without_profile")

    @keyword("a cluster whose catalog also has a model whose profiles are still unresolved")
    def setup_catalog_with_unresolved_profile(self) -> None:
        self._load_fixture("catalog_model_with_unresolved_profile")

    @keyword("a cluster whose catalog has no model with a profile for its GPUs")
    def setup_catalog_without_deployable_model(self) -> None:
        self._load_fixture("catalog_without_deployable_model")

    @keyword("a cluster whose only model with a profile serves no inference")
    def setup_catalog_with_only_a_base_model_profiled(self) -> None:
        self._load_fixture("catalog_with_only_a_base_model_profiled")

    @keyword("a CPU-only cluster whose catalog has a model without a profile")
    def setup_cpu_only_cluster_with_unprofiled_model(self) -> None:
        self._load_fixture("cpu_only_cluster_with_unprofiled_model")

    @keyword("the operator checks whether the E2E suites can run")
    def check_for_e2e(self) -> None:
        self._extra_args = ["--mode", "e2e"]
        self.run_environment_check()

    @keyword("the operator checks whether the E2E suites can run with the model ${model}")
    def check_for_e2e_with_model(self, model: str) -> None:
        self._extra_args = ["--mode", "e2e", "--model", model]
        self.run_environment_check()

    @keyword("the operator checks whether the E2E suites can run in the namespace ${namespace}")
    def check_for_e2e_in_namespace(self, namespace: str) -> None:
        self._extra_args = ["--mode", "e2e", "--test-namespace", namespace]
        self.run_environment_check()

    @keyword("a cluster where an earlier cancelled E2E run left a degraded model in another E2E namespace")
    def setup_leftover_model_in_other_e2e_namespace(self) -> None:
        self._load_fixture("leftover_failed_model_in_another_e2e_namespace")

    @keyword("the operator checks whether the E2E suites can run with the models ${first} and ${second}")
    def check_for_e2e_with_two_models(self, first: str, second: str) -> None:
        self._extra_args = ["--mode", "e2e", "--model", first, "--model", second]
        self.run_environment_check()

    @keyword("a healthy cluster")
    def setup_healthy_cluster(self) -> None:
        self._load_fixture("healthy")

    @keyword("a cluster the operator cannot reach")
    def setup_unreachable_cluster(self) -> None:
        self._load_fixture("unreachable")

    @keyword("a Cilium cluster whose MTU is left to auto-detect")
    def setup_unpinned_cilium(self) -> None:
        self._load_fixture("cilium_unpinned")

    @keyword("a cluster where a model download exceeded its deadline")
    def setup_deadline_exceeded(self) -> None:
        self._load_fixture("deadline_exceeded")

    @keyword("a cluster where a finished job pod once failed to mount its volume")
    def setup_finished_pod_failed_mount(self) -> None:
        self._load_fixture("finished_pod_failed_mount")

    @keyword("a cluster where a pod that once failed to mount its volume has since been deleted")
    def setup_failed_mount_of_a_deleted_pod(self) -> None:
        self._load_fixture("failed_mount_of_a_deleted_pod")

    @keyword("a cluster running a GPU workload with no metrics delivered")
    def setup_active_gpu_without_metrics(self) -> None:
        self._load_fixture("gpu_metrics_active_zero")

    @keyword("a cluster whose collector cannot scrape the GPU metrics exporter")
    def setup_gpu_exporter_scrape_failing(self) -> None:
        self._load_fixture("gpu_exporter_scrape_failing")

    @keyword("a cluster whose collector fails to scrape only an unrelated target")
    def setup_unrelated_scrape_failing(self) -> None:
        self._load_fixture("unrelated_scrape_failing")

    @keyword("a cluster whose collector cannot scrape the GPU metrics exporter on its metrics port")
    def setup_gpu_exporter_port_scrape_failing(self) -> None:
        self._load_fixture("gpu_exporter_port_scrape_failing")

    @keyword("a cluster whose collector fails to scrape another service on the exporter's host")
    def setup_same_host_other_port_scrape_failing(self) -> None:
        self._load_fixture("same_host_other_port_scrape_failing")

    @keyword("an idle cluster with no GPU workload")
    def setup_idle_gpu_cluster(self) -> None:
        self._load_fixture("gpu_metrics_idle_zero")

    @keyword("a cluster whose object storage is SeaweedFS rather than MinIO")
    def setup_seaweed(self) -> None:
        self._load_fixture("seaweed_s3_backend")

    @keyword("a cluster whose UI Service names its port")
    def setup_named_port(self) -> None:
        self._load_fixture("named_port_ui")

    @keyword("a cluster with no end-to-end test namespace yet")
    def setup_no_e2e(self) -> None:
        self._load_fixture("no_e2e_namespace")

    @keyword("a cluster whose only end-to-end namespaces belong to the test runner")
    def setup_runner_only_e2e(self) -> None:
        self._load_fixture("runner_only_e2e_namespaces")

    @keyword("a cluster still tearing down the previous lane's end-to-end namespaces")
    def setup_leftover_lane(self) -> None:
        self._load_fixture("leftover_lane_namespaces")

    @keyword("a cluster whose only end-to-end namespace is a lane's project without a queue")
    def setup_queueless_lane_project(self) -> None:
        self._load_fixture("queueless_lane_project_namespace")

    @keyword("a cluster whose configured test namespace has no queue")
    def setup_configured_namespace_without_queue(self) -> None:
        self._load_fixture("configured_test_namespace_without_queue")

    @keyword("a cluster still tearing down a lane's namespace beside the test namespace")
    def setup_leftover_beside_test_namespace(self) -> None:
        self._load_fixture("terminating_leftover_beside_test_namespace")

    @keyword("a cluster whose namespaces the operator may not list")
    def setup_unreadable_namespaces(self) -> None:
        self._load_fixture("unreadable_namespace_list")

    @keyword("a cluster whose queues the operator may not list")
    def setup_unreadable_queues(self) -> None:
        self._load_fixture("unreadable_queue_list")

    @keyword("a single-node cluster whose network MTU is left to auto-detect")
    def setup_single_node(self) -> None:
        self._load_fixture("single_node_cilium")

    @keyword("a cluster whose storage is only node-local")
    def setup_local_storage(self) -> None:
        self._load_fixture("local_path_storage")

    @keyword("a cluster whose GPU metrics exporter is deployed by the GPU operator")
    def setup_operator_exporter(self) -> None:
        self._load_fixture("operator_metrics_exporter")

    @keyword("a cluster whose end-to-end test namespace has a different name")
    def setup_renamed_e2e(self) -> None:
        self._load_fixture("renamed_e2e_namespace")

    @keyword("a cluster with no GPUs")
    def setup_gpu_less_cluster(self) -> None:
        self._load_fixture("gpu_less_cluster")

    @keyword("a cluster whose inference gateway has no published routes")
    def setup_gateway_without_routes(self) -> None:
        # Envoy answers 404 when no route matches, before ext_authz runs.
        self._load_fixture("gateway_no_routes")
        self._gateway_status = 404

    @keyword("a cluster whose inference gateway cannot reach its published model")
    def setup_gateway_with_route_answering_404(self) -> None:
        self._load_fixture("gateway_route_answers_404")
        self._gateway_status = 404

    @keyword("a cluster whose inference gateway misses the first request but answers the next")
    def setup_gateway_missing_one_request(self) -> None:
        self._load_fixture("healthy")
        self._gateway_status = 401
        self._gateway_drops = 1

    @keyword("a cluster whose inference gateway answers inside the cluster but never answers this host")
    def setup_gateway_answering_only_in_cluster(self) -> None:
        # The runner has no route to the public gateway while a workload inside the cluster does.
        self._load_fixture("healthy")
        assert self._fixture is not None
        self._fixture[_IN_CLUSTER_GATEWAY_PROBE] = [0, '{"status": 401}', ""]
        self._gateway_status = 401
        self._gateway_silent = True

    @keyword("a cluster whose inference gateway answers neither this host nor inside the cluster")
    def setup_gateway_answering_nowhere(self) -> None:
        self._load_fixture("healthy")
        assert self._fixture is not None
        self._fixture[_IN_CLUSTER_GATEWAY_PROBE] = [0, '{"error": "timed out"}', ""]
        self._gateway_status = 401
        self._gateway_silent = True

    def _gateway_silent_here(self, *in_cluster: list[Any]) -> None:
        """The gateway never answers this host; inside the cluster its probes get `in_cluster` in turn."""
        self._load_fixture("healthy")
        assert self._fixture is not None
        self._fixture[_IN_CLUSTER_GATEWAY_PROBE] = {"sequence": list(in_cluster)}  # type: ignore[assignment]
        self._gateway_status = 401
        self._gateway_silent = True

    @keyword("a cluster whose workloads do not trust the inference gateway's certificate, which never answers this host")
    def setup_gateway_untrusted_in_cluster(self) -> None:
        self._gateway_silent_here([0, json.dumps({"error": _UNTRUSTED_CERTIFICATE, "final": True}), ""])

    @keyword("a cluster whose workloads trust the inference gateway's certificate only until a model is called, which never answers this host")
    def setup_gateway_untrusted_on_valid_key(self) -> None:
        self._gateway_silent_here([0, '{"status": 401}', ""],
                                  [0, json.dumps({"error": _UNTRUSTED_CERTIFICATE, "final": True}), ""])

    @keyword("a cluster whose inference gateway never answers this host and that the checking identity may not probe from inside")
    def setup_gateway_in_cluster_forbidden(self) -> None:
        self._gateway_silent_here([1, "", 'Error from server (Forbidden): pods is forbidden: User '
                                   '"system:serviceaccount:default:cluster-reader" cannot create resource "pods" '
                                   'in API group "" in the namespace "e2e-test-runner"'])

    @keyword("a cluster whose inference gateway serves a valid key inside the cluster but never answers this host")
    def setup_gateway_serving_valid_key_in_cluster(self) -> None:
        self._gateway_silent_here([0, '{"status": 401}', ""], [0, '{"status": 200}', ""])

    @keyword("a cluster whose inference gateway refuses an invalid key inside the cluster but never answers a valid one, nor this host")
    def setup_gateway_silent_on_valid_key_in_cluster(self) -> None:
        self._gateway_silent_here([0, '{"status": 401}', ""],
                                  [0, json.dumps({"error": "timed out; timed out; timed out", "final": False}), ""])

    @keyword("the operator validates a gateway key with the environment check")
    def run_environment_check_with_gateway_key(self) -> None:
        self._extra_args = [*self._extra_args, "--gateway-key", "valid-key"]
        self.run_environment_check()

    @keyword("the gateway should have been asked ${count} times from inside the cluster")
    def assert_in_cluster_gateway_probes(self, count: str) -> None:
        assert self._temp_dir is not None, "the environment check has not run"
        digest = hashlib.sha256(_IN_CLUSTER_GATEWAY_PROBE.encode()).hexdigest()[:12]
        counter = self._temp_dir / f"fixture.{digest}.count"
        asked = int(counter.read_text()) if counter.exists() else 0
        assert asked == int(count), f"the gateway was asked {asked} times from inside the cluster, not {count}"

    @keyword("a cluster whose inference gateway never answers")
    def setup_gateway_never_answering(self) -> None:
        self._load_fixture("healthy")
        self._gateway_status = 401
        self._gateway_drops = 1_000

    @keyword("a cluster whose test namespace has no GPU quota")
    def setup_test_namespace_without_gpu_quota(self) -> None:
        self._load_fixture("gpu_queue_zero")

    @keyword("a cluster whose workbench routing coordinates cannot be read")
    def setup_unreadable_route_coordinates(self) -> None:
        self._load_fixture("route_coordinates_unreadable")

    @keyword("a cluster with several known problems")
    def setup_multiple_problems(self) -> None:
        self._load_fixture("multiple_problems")

    @keyword("a cluster where the E2E test identity has no permissions")
    def setup_e2e_rbac_missing(self) -> None:
        self._load_fixture("e2e_rbac_missing")

    @keyword("a cluster where a project is stuck being deleted")
    def setup_airm_project_stuck(self) -> None:
        self._load_fixture("airm_project_stuck")

    @keyword("a cluster whose inference gateway address cannot be read")
    def setup_gateway_address_unreadable(self) -> None:
        self._load_fixture("gateway_address_unreadable")

    @keyword("a cluster whose released UI cannot sign anyone in")
    def setup_broken_sign_in(self) -> None:
        self._load_fixture("broken_sign_in")

    @keyword("a cluster where a product pod restarted moments ago")
    def setup_recent_restart(self) -> None:
        self._load_fixture("recent_restart")

    @keyword("a cluster where a product pod crashed repeatedly during an outage a day ago and has run cleanly since")
    def setup_old_restarts(self) -> None:
        self._load_fixture("old_restarts")

    @keyword("a cluster where one product pod has crashed repeatedly in the last few hours and another only during an outage a day ago")
    def setup_repeated_restarts(self) -> None:
        self._load_fixture("repeated_restarts")

    @keyword("a cluster where a product pod's init step restarted moments ago")
    def setup_init_restart(self) -> None:
        self._load_fixture("init_restart")

    @keyword("a cluster where a UI is installed but nothing routes to it")
    def setup_ui_service_missing(self) -> None:
        self._load_fixture("ui_service_missing")

    @keyword("a cluster whose UI offers no way to sign in")
    def setup_no_sign_in_provider(self) -> None:
        self._load_fixture("no_sign_in_provider")

    @keyword("a cluster whose API gives its Swagger login nowhere to sign in")
    def setup_empty_swagger_discovery(self) -> None:
        self._load_fixture("empty_swagger_discovery")

    @keyword("a cluster whose UI takes its issuer from a setting that its image can silently override")
    def setup_keycloak_issuer_fallback(self) -> None:
        self._load_fixture("keycloak_issuer_fallback")

    @keyword("a cluster whose API hands Swagger a multicast address")
    def setup_swagger_multicast_address(self) -> None:
        self._load_fixture("swagger_multicast_address")

    @keyword("a cluster whose API hands Swagger an address that reaches cloud metadata")
    def setup_swagger_embedded_metadata_address(self) -> None:
        self._load_fixture("swagger_embedded_metadata_address")

    @keyword("a cluster where a product pod reports a malformed image digest")
    def setup_malformed_image_digest(self) -> None:
        self._load_fixture("malformed_image_digest")

    @keyword("a cluster where the API has written no log recently")
    def setup_silent_product_log(self) -> None:
        self._load_fixture("silent_product_log")

    @keyword("a cluster whose API fetches its signing keys from a URL Keycloak does not serve")
    def setup_keycloak_url_trailing_slash(self) -> None:
        self._load_fixture("keycloak_url_trailing_slash")

    @keyword("a GPU cluster where no model is ready to deploy")
    def setup_no_ready_aim(self) -> None:
        self._load_fixture("no_ready_aim")

    @keyword("a cluster whose fine-tuned models are degraded")
    def setup_degraded_models(self) -> None:
        self._load_fixture("degraded_models")

    @keyword("a cluster where a fine-tuned model failed to onboard")
    def setup_failed_model(self) -> None:
        self._load_fixture("failed_model")

    @keyword("a cluster whose GitOps applications track mixed revisions and one is out of sync")
    def setup_argocd_mixed(self) -> None:
        self._load_fixture("argocd_mixed")

    @keyword("a cluster whose healthy GitOps application cannot resolve its target revision")
    def setup_argocd_unresolved_revision(self) -> None:
        self._load_fixture("argocd_unresolved_revision")

    @keyword("a cluster whose GitOps application waits only for a workload to claim its volume")
    def setup_argocd_waiting_for_first_consumer(self) -> None:
        self._load_fixture("argocd_waiting_for_first_consumer")

    @keyword("a cluster whose GitOps application has a Synced secret fetcher that reports no health while it waits for a workload to claim its volume")
    def setup_argocd_waiting_synced_externalsecret(self) -> None:
        self._load_fixture("argocd_waiting_with_synced_externalsecret")

    @keyword("a cluster whose GitOps application has a secret fetcher that is out of sync while it waits for a workload to claim its volume")
    def setup_argocd_waiting_out_of_sync_externalsecret(self) -> None:
        self._load_fixture("argocd_waiting_with_out_of_sync_externalsecret")

    @keyword("a cluster whose GitOps application has a secret fetcher that ran as a hook and succeeded while it waits for a workload to claim its volume")
    def setup_argocd_waiting_externalsecret_hook(self) -> None:
        self._load_fixture("argocd_waiting_with_externalsecret_hook")

    @keyword("a cluster whose GitOps application has a secret fetcher that succeeded as a hook but is out of sync while it waits for a workload to claim its volume")
    def setup_argocd_waiting_out_of_sync_externalsecret_hook(self) -> None:
        self._load_fixture("argocd_waiting_with_out_of_sync_externalsecret_hook")

    @keyword("a cluster whose GitOps application has an unrecognised resource that reports no health while it waits for a workload to claim its volume")
    def setup_argocd_waiting_unknown_kind_without_health(self) -> None:
        self._load_fixture("argocd_waiting_with_unknown_kind_without_health")

    @keyword("a cluster whose queue configuration is stuck failing on a deleted project")
    def setup_kaiwo_queue_config_failed(self) -> None:
        self._load_fixture("kaiwo_queue_config_failed")

    @keyword("a cluster whose ready queue configuration still lists a deleted project")
    def setup_kaiwo_queue_config_orphaned_namespace(self) -> None:
        self._load_fixture("kaiwo_queue_config_orphaned_namespace")

    @keyword("a cluster where the run has no Hugging Face token")
    def setup_no_hf_token(self) -> None:
        self._load_fixture("hf_token_missing")
        self._require_hf_token = True


    @keyword("a cluster whose Keycloak issuer host resolves to a ${kind} address")
    def setup_issuer_host_resolving_to(self, kind: str) -> None:
        self._issuer_host_fixture(_ADDRESSES[kind], swagger_host=_ISSUER_HOST)

    @keyword("a cluster whose Keycloak misses the first discovery request but answers the next")
    def setup_keycloak_missing_one_request(self) -> None:
        self._issuer_host_fixture(_ADDRESSES["private"], swagger_host=_ISSUER_HOST)
        self._keycloak_drops = 1

    @keyword("a cluster whose Keycloak never answers discovery")
    def setup_keycloak_never_answering(self) -> None:
        self._issuer_host_fixture(_ADDRESSES["private"], swagger_host=_ISSUER_HOST)
        self._keycloak_drops = 1_000

    @keyword("the operator vouches for the Keycloak host")
    def operator_vouches_for_keycloak_host(self) -> None:
        self._trusted_hosts.append(_ISSUER_HOST)

    @keyword("a cluster whose Keycloak may not be read in-cluster but answers on its public address")
    def setup_proxy_denied_public_answers(self) -> None:
        # Workloads fetch discovery through the in-cluster Service (so the check goes through the
        # API-server proxy) while their issuer is the public host; the proxy read is refused, as it
        # is for a plain cluster-reader that lacks get services/proxy in the Keycloak namespace.
        self._load_fixture("healthy")
        assert self._fixture is not None
        for key in ("get deploy aiwb-api -n aiwb -o json", "get deploy aiwb-ui -n aiwb -o json",
                    "get deploy airm-ui -n airm -o json", "get deploy airm-api -n airm -o json"):
            rc, out, err = self._fixture[key]
            self._fixture[key] = [rc, out.replace("https://kc.example.com", f"http://{_ISSUER_HOST}"), err]
        self._fixture["get --raw /api/v1/namespaces/keycloak/services/keycloak:8080/proxy/realms/airm/.well-known/openid-configuration"] = [
            1, "", 'Error from server (Forbidden): services "keycloak:8080" is forbidden: User "system:serviceaccount:default:cluster-reader" cannot get resource "services/proxy" in API group "" in the namespace "keycloak"']
        self._name_seam = {_ISSUER_HOST: _ADDRESSES["private"]}

    @keyword("a cluster whose Keycloak may be read in-cluster but whose public address is private to the operator's host")
    def setup_proxy_answers_public_private(self) -> None:
        # Workloads read discovery through the in-cluster Service, which the identity may proxy to;
        # only Swagger's URL is the public one, and that host resolves to a private address from here.
        self._load_fixture("healthy")
        assert self._fixture is not None
        for key in ("get deploy aiwb-api -n aiwb -o json", "get deploy airm-api -n airm -o json"):
            rc, out, err = self._fixture[key]
            out = out.replace(
                "http://keycloak.keycloak.svc.cluster.local:8080/realms/airm/.well-known/openid-configuration",
                "https://kc.example.com/realms/airm/.well-known/openid-configuration",
            )
            self._fixture[key] = [rc, out, err]
        self._name_seam = {"kc.example.com": _ADDRESSES["private"]}

    @keyword("a cluster whose Keycloak may be read in-cluster but whose public address never answers this host")
    def setup_proxy_answers_public_silent(self) -> None:
        # As above, but the public host is one the operator vouches for and it never answers: the
        # runner has no route to it while the in-cluster Service answers.
        self.setup_proxy_answers_public_private()
        self._silent_addresses.add(_ADDRESSES["private"])

    @keyword("the operator vouches for the public Keycloak host")
    def operator_vouches_for_public_keycloak_host(self) -> None:
        self._trusted_hosts.append("kc.example.com")

    @keyword("a cluster whose API hands Swagger another host that resolves to a private address")
    def setup_other_host_resolving_to_private(self) -> None:
        self._issuer_host_fixture(_ADDRESSES["private"], swagger_host="other-host.test")

    def _issuer_host_fixture(self, address: str, swagger_host: str) -> None:
        """Every issuer-bearing Deployment names the cluster's own issuer host and Keycloak's
        discovery agrees; only the Swagger discovery URL is read from the operator's machine, where
        the test's resolver seam answers `address` for both hosts."""
        issuer = f"http://{_ISSUER_HOST}/realms/airm"
        self._load_fixture("healthy")
        assert self._fixture is not None
        for key in ("get deploy aiwb-api -n aiwb -o json", "get deploy airm-api -n airm -o json"):
            rc, out, err = self._fixture[key]
            out = out.replace(
                "http://keycloak.keycloak.svc.cluster.local:8080/realms/airm/.well-known/openid-configuration",
                f"http://{swagger_host}/realms/airm/.well-known/openid-configuration",
            )
            self._fixture[key] = [rc, out, err]
        for key in ("get deploy aiwb-api -n aiwb -o json", "get deploy aiwb-ui -n aiwb -o json",
                    "get deploy airm-ui -n airm -o json", "get deploy airm-api -n airm -o json"):
            rc, out, err = self._fixture[key]
            out = out.replace("https://kc.example.com", f"http://{_ISSUER_HOST}")
            # The in-cluster Service URLs go too: left as Services, the check would read discovery
            # through the API-server proxy and never resolve the issuer host at all.
            out = out.replace("http://keycloak.keycloak.svc.cluster.local:8080", f"http://{_ISSUER_HOST}")
            self._fixture[key] = [rc, out, err]
        self._name_seam = {_ISSUER_HOST: address, "other-host.test": address}

    @keyword("the operator runs the environment check")
    def run_environment_check(self) -> None:
        if self._fixture is None:
            raise AssertionError("A fixture Given step must run before the environment check")
        self._temp_dir = Path(tempfile.mkdtemp(prefix="cluster-check-e2e-"))
        fake_kubectl = self._temp_dir / "kubectl"
        shutil.copy2(self._shared / "fake_kubectl.py", fake_kubectl)
        fake_kubectl.chmod(fake_kubectl.stat().st_mode | stat.S_IXUSR)
        fixture_file = self._temp_dir / "fixture.json"
        fixture_file.write_text(json.dumps(self._fixture))
        env = {
            # Proxy settings are dropped and NO_PROXY covers everything: the stub endpoints and the
            # silent gateway are reached directly, so a scenario's result never depends on whether
            # the machine running it routes through a proxy.
            **{key: value for key, value in os.environ.items()
               if key != "HF_TOKEN" and key.lower() not in _PROXY_VARIABLES},
            "NO_PROXY": "*",
            "no_proxy": "*",
            "PATH": f"{self._temp_dir}{os.pathsep}{os.environ.get('PATH', '')}",
            "CLUSTER_CHECK_FIXTURE": str(fixture_file),
            "ENVIRONMENT_CHECK_LONGHORN_RECHECK_SECONDS": "0",
        }
        github_runs = getattr(self, "_github_runs", None)
        if github_runs is not None:
            env.update({"GITHUB_REPOSITORY": "owner/repo", "GITHUB_TOKEN": "token",
                        "GITHUB_API_URL": self._start_github(github_runs)})
        else:
            for key in ("GITHUB_REPOSITORY", "GITHUB_TOKEN"):
                env.pop(key, None)
        if self._gateway_silent:
            self._name_seam[_SILENT_GATEWAY_HOST] = _ADDRESSES["unrouted"]
            self._silent_addresses.add(_ADDRESSES["unrouted"])
        if self._name_seam:
            env["PYTHONPATH"] = self._install_name_seam(env.get("PYTHONPATH"))
        argv = ["bash", str(self._root / "scripts" / "environment-check.sh"), "--json", *self._extra_args]
        if self._require_hf_token:
            argv.append("--require-hf-token")
        argv += [f"--trusted-private-host={host}" for host in self._trusted_hosts]
        if self._gateway_silent:
            argv += ["--gateway-url", f"https://{_SILENT_GATEWAY_HOST}"]
        elif self._gateway_status is not None:
            argv += ["--gateway-url", self._start_gateway(self._gateway_status, self._gateway_drops)]
        self._result = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
            env=env,
        )
        try:
            self._payload = json.loads(self._result.stdout)
        except json.JSONDecodeError as exc:
            raise AssertionError(
                f"Environment check did not emit JSON. rc={self._result.returncode}; "
                f"stdout={self._result.stdout!r}; stderr={self._result.stderr!r}"
            ) from exc

    def _start_github(self, runs: dict[str, str]) -> str:
        """A local stand-in for GitHub's API that answers each run's status."""
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def do_GET(self) -> None:  # noqa: N802 - http.server API
                status = runs.get(self.path.rsplit("/", 1)[-1])
                body = json.dumps({"status": status} if status else {"message": "Not Found"}).encode()
                self.send_response(200 if status else 404)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self._github = server
        return f"http://127.0.0.1:{server.server_address[1]}"

    # ---- release-spec-skew: build a throwaway core repo, then drive the subcommand ----
    @keyword("a cluster whose deployed products contain the target specifications")
    def setup_skew_compatible(self) -> None:
        self._skew_mode = "compatible"

    @keyword("a cluster whose deployed product predates the target specifications")
    def setup_skew_older(self) -> None:
        self._skew_mode = "older"

    @keyword("a cluster whose deployed revision cannot be established")
    def setup_skew_unresolvable(self) -> None:
        self._skew_mode = "unresolvable"

    @keyword("the operator runs the release-spec-skew check")
    def run_release_spec_skew(self) -> None:
        if self._skew_mode is None:
            raise AssertionError("A release-spec-skew Given step must run first")
        self._temp_dir = Path(tempfile.mkdtemp(prefix="release-spec-skew-e2e-"))
        repo = self._temp_dir / "core"
        repo.mkdir()
        self._git(repo, "init")
        self._git(repo, "config", "user.email", "e2e@example.com")
        self._git(repo, "config", "user.name", "E2E")
        older = self._commit(repo, "deployed product behavior")
        newer = self._commit(repo, "specification behavior")
        # deployed_tag names the immutable release tag the pods advertise; spec_revision is the commit
        # whose specs will run. compatible: deployed == spec. older: deployed predates spec.
        # unresolvable: pods advertise a mutable branch tag that resolves to no commit.
        if self._skew_mode == "compatible":
            self._git(repo, "tag", "2.0.2-rc.3", newer)
            deployed_tag, spec_revision = "2.0.2-rc.3", newer
        elif self._skew_mode == "older":
            self._git(repo, "tag", "2.0.2-rc.2", older)
            deployed_tag, spec_revision = "2.0.2-rc.2", newer
        else:
            deployed_tag, spec_revision = "main", newer

        fixture = self._skew_transcript(deployed_tag)
        fake_kubectl = self._temp_dir / "kubectl"
        shutil.copy2(self._shared / "fake_kubectl.py", fake_kubectl)
        fake_kubectl.chmod(fake_kubectl.stat().st_mode | stat.S_IXUSR)
        fixture_file = self._temp_dir / "fixture.json"
        fixture_file.write_text(json.dumps(fixture))
        env = {
            **os.environ,
            "PATH": f"{self._temp_dir}{os.pathsep}{os.environ.get('PATH', '')}",
            "CLUSTER_CHECK_FIXTURE": str(fixture_file),
        }
        self._result = subprocess.run(
            [
                "bash", str(self._root / "scripts" / "environment-check.sh"),
                "release-spec-skew", spec_revision, "--core-repo", str(repo), "--json",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
            env=env,
        )
        try:
            self._payload = json.loads(self._result.stdout)
        except json.JSONDecodeError as exc:
            raise AssertionError(
                f"release-spec-skew did not emit JSON. rc={self._result.returncode}; "
                f"stdout={self._result.stdout!r}; stderr={self._result.stderr!r}"
            ) from exc

    def _git(self, repo: Path, *args: str) -> str:
        # A throwaway repository: the operator's signing and hook settings must not apply to it.
        no_hooks = repo / ".git" / "no-hooks"  # an empty directory, portable where /dev/null is not
        no_hooks.mkdir(parents=True, exist_ok=True)
        hermetic = ["-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", "-c", f"core.hooksPath={no_hooks}"]
        result = subprocess.run(
            ["git", "-C", str(repo), *hermetic, *args], capture_output=True, text=True, check=True
        )
        return result.stdout.strip()

    def _commit(self, repo: Path, message: str) -> str:
        (repo / "state.txt").write_text(message)
        self._git(repo, "add", "state.txt")
        self._git(repo, "commit", "-m", message)
        return self._git(repo, "rev-parse", "HEAD")

    @staticmethod
    def _skew_transcript(deployed_tag: str) -> dict[str, list[Any]]:
        """kubectl transcript for a completed rollout of both products on one running digest each."""
        transcript: dict[str, list[Any]] = {}
        for product, digest in (("aiwb", "a" * 64), ("airm", "b" * 64)):
            deploy = f"{product}-api"
            transcript[f"get deploy {deploy} -n {product} -o json"] = [
                0,
                json.dumps({
                    "metadata": {"generation": 3},
                    "spec": {"replicas": 1, "selector": {"matchLabels": {"app": deploy}}},
                    "status": {"observedGeneration": 3, "replicas": 1, "updatedReplicas": 1, "readyReplicas": 1,
                               "availableReplicas": 1, "unavailableReplicas": 0},
                }),
                "",
            ]
            transcript[f"get pods -n {product} -l app={deploy} -o json"] = [
                0,
                json.dumps({"items": [{
                    "metadata": {"name": f"{deploy}-1"},
                    "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}],
                               "containerStatuses": [{
                                   "name": product,
                                   "image": f"registry.example.com/{deploy}:{deployed_tag}",
                                   "imageID": f"registry.example.com/{deploy}@sha256:{digest}",
                               }]},
                }]}),
                "",
            ]
        return transcript

    @keyword("the cluster should be reported healthy")
    def assert_cluster_healthy(self) -> None:
        self._assert_overall("ok")

    @keyword("the cluster should not be reported healthy")
    def assert_cluster_not_healthy(self) -> None:
        payload = self._require_payload()
        assert payload["overall"] != "ok", payload

    @keyword("the cluster should be reported unreachable")
    def assert_cluster_unreachable(self) -> None:
        self._assert_overall("unreachable")

    @keyword("the check should report problems")
    def assert_problems(self) -> None:
        self._assert_overall("problems")

    @keyword("the result should name the test namespace")
    def assert_result_names_test_namespace(self) -> None:
        self.assert_result_names("e2e-apiserver-testing")

    @keyword("the result should name the test namespace as missing its queue")
    def assert_result_names_test_namespace_missing_queue(self) -> None:
        self.assert_result_names("e2e-apiserver-testing has no LocalQueue")

    @keyword("the ${name} check should be ${status}")
    def assert_check_status(self, name: str, status: str) -> None:
        payload = self._require_payload()
        match = next((check for check in payload["checks"] if check["name"] == name), None)
        assert match is not None, f"No check named {name!r}: {payload['checks']}"
        assert match["status"] == status, match

    @keyword("the result should name ${text}")
    def assert_result_names(self, text: str) -> None:
        payload = self._require_payload()
        rendered = json.dumps(payload)
        assert text.lower() in rendered.lower(), f"{text!r} not found in {rendered}"

    @keyword("the result should not name ${text}")
    def assert_result_does_not_name(self, text: str) -> None:
        rendered = json.dumps(self._require_payload())
        assert text.lower() not in rendered.lower(), f"{text!r} unexpectedly found in {rendered}"

    @keyword("the operator should be told to set the UI's issuer on its Deployment")
    def assert_told_to_set_ui_issuer(self) -> None:
        self.assert_result_names("set OIDC_ISSUER on the Deployment")

    @keyword("the result should say the API wrote nothing to its log recently")
    def assert_api_log_silent(self) -> None:
        self.assert_result_names("aiwb/aiwb-api logged nothing in that window, so for it only readiness")

    @keyword("the result should point at the key location the API really uses")
    def assert_real_key_location_named(self) -> None:
        # The product keeps a trailing slash on the Keycloak URL, so its key URL has a doubled slash.
        self.assert_result_names("keycloak.keycloak.svc.cluster.local:8080//realms/airm")

    @keyword("the ${name} check should not hold back the E2E run")
    def assert_not_gating(self, name: str) -> None:
        """Passes when the check is informational (gating false) or already OK."""
        payload = self._require_payload()
        match = next((check for check in payload["checks"] if check["name"] == name), None)
        assert match is not None, f"No check named {name!r}: {payload['checks']}"
        assert match.get("gating") is False or match["status"] == "ok", match

    @keyword("the exit code should be ${expected}")
    def assert_exit_code(self, expected: str) -> None:
        result = self._require_result()
        assert result.returncode == int(expected), (
            f"Expected exit {expected}, got {result.returncode}; stderr={result.stderr!r}"
        )

    @keyword("Clean Up Environment Check")
    def cleanup_environment_check(self) -> None:
        """Remove the per-test fake-kubectl directory and stop any stub gateway, including after a
        failed assertion."""
        if self._temp_dir is not None:
            shutil.rmtree(self._temp_dir, ignore_errors=True)
            self._temp_dir = None
        if self._keycloak is not None:
            self._keycloak.shutdown()
            self._keycloak.server_close()
            self._keycloak = None
        if self._gateway is not None:
            self._gateway.shutdown()
            self._gateway.server_close()
            self._gateway = None
        github = self._github
        if github is not None:
            github.shutdown()
            github.server_close()
            self._github = None
        self._github_runs = None

    def _install_name_seam(self, inherited: str | None) -> str:
        """Make the named hosts resolve to the given addresses and answer discovery for them. A
        sitecustomize module in the checked process stands in for DNS and for the network behind a
        private address, so the shipped CLI runs unmodified."""
        assert self._temp_dir is not None
        remaining = [self._keycloak_drops]

        class _Discovery(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 (http.server API)
                if remaining[0] > 0:
                    remaining[0] -= 1
                    self.close_connection = True
                    return
                body = json.dumps({"issuer": f"http://{_ISSUER_HOST}/realms/airm"}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args: Any) -> None:
                pass

        self._keycloak = ThreadingHTTPServer(("127.0.0.1", 0), _Discovery)
        threading.Thread(target=self._keycloak.serve_forever, daemon=True).start()
        seam_dir = self._temp_dir / "seam"
        seam_dir.mkdir()
        (seam_dir / "sitecustomize.py").write_text(
            "import socket\n"
            f"HOSTS = {self._name_seam!r}\n"
            f"STUB = ('127.0.0.1', {self._keycloak.server_address[1]})\n"
            f"SILENT = {sorted(self._silent_addresses)!r}\n"
            "_getaddrinfo, _connect = socket.getaddrinfo, socket.socket.connect\n"
            "SEEN = set()\n"
            "def getaddrinfo(host, port, *a, **k):\n"
            "    if host in HOSTS:\n"
            "        family = socket.AF_INET6 if ':' in HOSTS[host] else socket.AF_INET\n"
            "        SEEN.add(HOSTS[host])\n"
            "        return [(family, socket.SOCK_STREAM, 6, '', (HOSTS[host], port))]\n"
            "    return _getaddrinfo(host, port, *a, **k)\n"
            "def connect(self, address):\n"
            "    if address[0] in SILENT:\n"
            "        raise TimeoutError('timed out')\n"
            "    return _connect(self, STUB if address[0] in SEEN else address)\n"
            "class Socket(socket.socket):\n"
            "    def __init__(self, family=-1, type=-1, proto=-1, fileno=None):\n"
            "        # CI hosts may have no IPv6 stack: the vetting under test is by address, so an\n"
            "        # IPv6 connection is carried over the IPv4 stub instead of needing IPv6 routing.\n"
            "        if fileno is None and family == socket.AF_INET6:\n"
            "            family = socket.AF_INET\n"
            "        super().__init__(family, type, proto, fileno)\n"
            "socket.socket = Socket\n"
            "socket.getaddrinfo, socket.socket.connect = getaddrinfo, connect\n"
        )
        return os.pathsep.join(filter(None, [str(seam_dir), inherited]))

    def _start_gateway(self, status: int, drops: int = 0) -> str:
        """Serve a stub inference gateway that closes the first ``drops`` connections without an
        answer, then answers every request with ``status``, and return its URL. The check probes it
        over real HTTP, so the gateway-auth path runs end to end."""
        remaining = [drops]

        class _Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 (http.server API)
                if remaining[0] > 0:
                    remaining[0] -= 1
                    self.close_connection = True
                    return
                self.send_response(status)
                self.end_headers()

            def log_message(self, *_args: Any) -> None:
                pass

        self._gateway = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=self._gateway.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{self._gateway.server_address[1]}"

    def _load_fixture(self, name: str) -> None:
        baseline = json.loads((self._shared / "healthy.json").read_text())
        if name != "healthy":
            baseline.update(json.loads((self._fixtures / f"{name}.json").read_text()))
        # Timestamps the checks judge by age are stamped against the run's own clock, so a scenario
        # exercises the real window instead of a far-future date that passes any age test.
        now = datetime.datetime.now(datetime.timezone.utc)
        stamps = {"__NOW__": now, "__FIVE_MINUTES_AGO__": now - datetime.timedelta(minutes=5),
                  "__TWO_HOURS_AGO__": now - datetime.timedelta(hours=2), "__A_DAY_AGO__": now - datetime.timedelta(days=1)}
        text = json.dumps(baseline)
        for token, when in stamps.items():
            text = text.replace(token, when.strftime("%Y-%m-%dT%H:%M:%SZ"))
        self._fixture = json.loads(text)

    def _assert_overall(self, expected: str) -> None:
        payload = self._require_payload()
        assert payload["overall"] == expected, payload

    def _require_payload(self) -> dict[str, Any]:
        if self._payload is None:
            raise AssertionError("The environment check has not run")
        return self._payload

    def _require_result(self) -> subprocess.CompletedProcess[str]:
        if self._result is None:
            raise AssertionError("The environment check has not run")
        return self._result
