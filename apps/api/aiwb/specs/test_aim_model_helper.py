# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Tests for the Kubernetes resources built by AIMModelHelper."""

import importlib
import io
import json
import subprocess
import sys
import uuid
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from robot.api.exceptions import SkipExecution

sys.path.insert(0, str(Path(__file__).parent / "libraries"))
sys.path.insert(0, str(Path(__file__).parents[4] / "testing" / "libraries"))

import AIMModelHelper


def test_fine_tuning_adapter_fixture_references_project_storage_credentials(monkeypatch):
    applied: dict[str, str] = {}

    def capture_yaml(yaml_body: str, namespace: str, error_label: str) -> None:
        applied.update(yaml_body=yaml_body, namespace=namespace, error_label=error_label)

    monkeypatch.setattr(AIMModelHelper, "_apply_yaml", capture_yaml)

    AIMModelHelper.apply_aim_artifact_cr("adapter-one", "project-one")

    manifest = yaml.safe_load(applied["yaml_body"])
    env = {entry["name"]: entry for entry in manifest["spec"]["env"]}
    assert env == {
        "AWS_ACCESS_KEY_ID": {
            "name": "AWS_ACCESS_KEY_ID",
            "valueFrom": {
                "secretKeyRef": {
                    "name": "minio-credentials",
                    "key": "minio-access-key",
                }
            },
        },
        "AWS_SECRET_ACCESS_KEY": {
            "name": "AWS_SECRET_ACCESS_KEY",
            "valueFrom": {
                "secretKeyRef": {
                    "name": "minio-credentials",
                    "key": "minio-secret-key",
                }
            },
        },
        "AWS_ENDPOINT_URL": {
            "name": "AWS_ENDPOINT_URL",
            "value": AIMModelHelper._S3_BUCKET_URL,
        },
    }


def test_fine_tuning_run_output_is_laid_out_like_a_completed_lora_run(monkeypatch):
    """The reclaim scenarios only prove anything if the run folder has the shape a real run leaves."""
    written: list[str] = []

    class RecordingClient:
        def put_object(self, bucket: str, key: str, data: Any, length: int) -> None:
            written.append(key)

    monkeypatch.setattr(AIMModelHelper, "_minio_client", lambda namespace: RecordingClient())

    run_uri = AIMModelHelper.write_fine_tuning_run_output_to_project_storage("project-one", "example-org/base")
    adapter_uri = AIMModelHelper.fine_tuned_adapter_location_in_run(run_uri)

    run_prefix = AIMModelHelper._prefix_from_storage_location(run_uri)
    parts = run_prefix.rstrip("/").split("/")
    assert parts[:2] == ["project-one", "finetuned-models"]
    assert parts[2:-1] == ["example-org", "base"]
    assert str(uuid.UUID(parts[-1])) == parts[-1]
    assert adapter_uri == f"{run_uri}checkpoint-final-adapter"
    assert all(key.startswith(run_prefix) for key in written)
    assert f"{run_prefix}checkpoint-final-adapter/adapter_config.json" in written
    assert f"{run_prefix}checkpoint-final-adapter/adapter_model.safetensors" in written
    assert any("/" not in key.removeprefix(run_prefix) for key in written), "no run-level file beside the weights"


def test_w_series_accelerator_selects_radeon_onboard_family() -> None:
    families = [
        {"familyId": "aim-base", "repository": "amdenterpriseai/aim-base", "tags": ["0.13.1"]},
        {"familyId": "aim-radeon-base", "repository": "amdenterpriseai/aim-radeon-base", "tags": ["0.12"]},
    ]
    accelerators = [{"acceleratorType": "gpu", "acceleratorModel": "W7900", "acceleratorVendor": "amd"}]

    assert (
        AIMModelHelper.resolve_onboard_base_image_family_from_cluster_discovery(families, accelerators)
        == "aim-radeon-base"
    )


def test_alternate_onboard_image_prefers_a_different_family() -> None:
    families = [
        {"familyId": "aim-base", "repository": "amdenterpriseai/aim-base", "tags": ["0.13.1"]},
        {"familyId": "aim-radeon-base", "repository": "amdenterpriseai/aim-radeon-base", "tags": ["0.12"]},
    ]
    accelerators = [{"acceleratorType": "gpu", "acceleratorModel": "MI300X", "acceleratorVendor": "amd"}]

    assert (
        AIMModelHelper.resolve_alternate_onboard_image_from_cluster_discovery(
            families, accelerators, "amdenterpriseai/aim-base:0.13.1"
        )
        == "amdenterpriseai/aim-radeon-base:0.12"
    )


def test_alternate_onboard_image_falls_back_to_another_tag() -> None:
    families = [
        {"familyId": "aim-radeon-base", "repository": "amdenterpriseai/aim-radeon-base", "tags": ["0.11", "0.12"]},
    ]
    accelerators = [{"acceleratorType": "gpu", "acceleratorModel": "W7900", "acceleratorVendor": "amd"}]

    assert (
        AIMModelHelper.resolve_alternate_onboard_image_from_cluster_discovery(
            families, accelerators, "amdenterpriseai/aim-radeon-base:0.12"
        )
        == "amdenterpriseai/aim-radeon-base:0.11"
    )


def test_alternate_onboard_image_skips_when_catalog_has_one_image() -> None:
    families = [
        {"familyId": "aim-radeon-base", "repository": "amdenterpriseai/aim-radeon-base", "tags": ["0.12"]},
    ]
    accelerators = [{"acceleratorType": "gpu", "acceleratorModel": "W7900", "acceleratorVendor": "amd"}]

    with pytest.raises(SkipExecution):
        AIMModelHelper.resolve_alternate_onboard_image_from_cluster_discovery(
            families, accelerators, "amdenterpriseai/aim-radeon-base:0.12"
        )


def test_conflicting_tag_returns_another_tag_of_the_same_family() -> None:
    families = [
        {"familyId": "aim-radeon-base", "repository": "amdenterpriseai/aim-radeon-base", "tags": ["0.11", "0.12"]},
        {"familyId": "aim-base", "repository": "amdenterpriseai/aim-base", "tags": ["0.13.1"]},
    ]

    assert (
        AIMModelHelper.resolve_conflicting_tag_of_onboard_image(families, "amdenterpriseai/aim-radeon-base:0.12")
        == "amdenterpriseai/aim-radeon-base:0.11"
    )


def test_published_base_images_preserve_digest_separator() -> None:
    families = [
        {
            "familyId": "aim-base",
            "repository": "amdenterpriseai/aim-base",
            "tags": ["sha256:abcdef0123456789"],
        }
    ]

    assert AIMModelHelper._published_base_images(families) == [
        ("aim-base", "amdenterpriseai/aim-base@sha256:abcdef0123456789")
    ]
    assert (
        AIMModelHelper.build_catalog_image_ref("amdenterpriseai/aim-base", "sha256:abcdef0123456789")
        == "amdenterpriseai/aim-base@sha256:abcdef0123456789"
    )
    assert AIMModelHelper.build_catalog_image_ref("amdenterpriseai/aim-base", "0.13.1") == (
        "amdenterpriseai/aim-base:0.13.1"
    )


def test_aim_model_spec_image_reads_cluster_scoped_base(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        assert cmd[:4] == ["kubectl", "get", "aimclustermodels", "aim-base-013"]
        assert "-n" not in cmd
        return subprocess.CompletedProcess(
            cmd, 0, stdout=json.dumps({"spec": {"image": "amdenterpriseai/aim-base:0.13"}}), stderr=""
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert (
        AIMModelHelper.aim_model_spec_image("aim-base-013", "project-one", "Cluster") == "amdenterpriseai/aim-base:0.13"
    )


def test_aim_model_should_use_runtime_family_from_cluster_scoped_base(monkeypatch: pytest.MonkeyPatch) -> None:
    expected_image = "amdenterpriseai/aim-base:0.13"

    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        payload: dict[str, Any]
        if "aimclustermodels" in cmd:
            payload = {"spec": {"image": expected_image}}
        else:
            payload = {
                "spec": {
                    "profiles": {
                        "derivedFrom": {"selector": {"modelRef": {"name": "aim-base-013", "scope": "Cluster"}}},
                        "overrides": {"image": expected_image},
                    }
                }
            }
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    AIMModelHelper.aim_model_should_use_runtime_family_from_image("custom-model", "project-one", expected_image)


def test_aim_model_should_use_runtime_family_from_namespaced_base(monkeypatch: pytest.MonkeyPatch) -> None:
    expected_image = "amdenterpriseai/aim-radeon-base:0.12"

    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        assert "aimclustermodels" not in cmd
        payload: dict[str, Any]
        if cmd[:4] == ["kubectl", "get", "aimmodels", "aim-radeon-base"]:
            payload = {"spec": {"image": expected_image}}
        else:
            payload = {
                "spec": {
                    "profiles": {
                        "derivedFrom": {"selector": {"modelRef": {"name": "aim-radeon-base", "scope": "Namespace"}}},
                        "overrides": {"image": expected_image},
                    }
                }
            }
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    AIMModelHelper.aim_model_should_use_runtime_family_from_image("custom-model", "project-one", expected_image)


def test_stuck_finetuned_model_status_names_what_the_engine_reports_as_blocking() -> None:
    """A readiness poll that times out must say why, not only which status it saw: CI has no
    cluster access, so the engine's blocking reason and profile counts are the whole diagnosis."""
    description = AIMModelHelper.describe_finetuned_model_status(
        {
            "status": "Degraded",
            "conditions": [
                {"type": "Ready", "status": "False", "reason": "ComponentsNotReady"},
                {
                    "type": "ProfileSetReady",
                    "status": "False",
                    "reason": "ManagedProfilesPartiallyReady",
                    "message": "Some derived profiles are ready, but others are not available",
                },
                {"type": "DiscoveryReady", "status": "True", "reason": "DiscoveryCacheValid"},
            ],
            "managedProfiles": {"total": 6, "ready": 1, "notAvailable": 5},
        }
    )

    assert description.startswith("Degraded")
    assert "ProfileSetReady=ManagedProfilesPartiallyReady" in description
    assert "Some derived profiles are ready, but others are not available" in description
    assert "ready=1" in description and "total=6" in description
    assert "DiscoveryReady" not in description


def test_cluster_gpu_accelerator_model_picks_first_gpu_model():
    accelerators = [
        {"acceleratorType": "cpu", "acceleratorModel": "EPYC_9654"},
        {"acceleratorType": "gpu", "acceleratorModel": ""},
        {"acceleratorType": "GPU", "acceleratorModel": "MI300X"},
    ]
    assert AIMModelHelper.cluster_gpu_accelerator_model(accelerators) == "MI300X"


def test_cluster_gpu_accelerator_model_is_empty_without_a_gpu():
    assert (
        AIMModelHelper.cluster_gpu_accelerator_model([{"acceleratorType": "cpu", "acceleratorModel": "EPYC_9654"}])
        == ""
    )


def test_cluster_gpu_accelerator_model_ignores_a_whitespace_only_model():
    accelerators = [
        {"acceleratorType": "gpu", "acceleratorModel": "   "},
        {"acceleratorType": "gpu", "acceleratorModel": " MI300X "},
    ]
    assert AIMModelHelper.cluster_gpu_accelerator_model(accelerators) == "MI300X"


def test_cluster_gpu_accelerator_model_matches_the_onboard_image_family_on_a_mixed_cluster():
    accelerators = [
        {"acceleratorType": "gpu", "acceleratorModel": "W7900", "acceleratorVendor": "amd"},
        {"acceleratorType": "gpu", "acceleratorModel": "MI300X", "acceleratorVendor": "amd"},
    ]
    assert (
        AIMModelHelper.cluster_gpu_accelerator_model(accelerators, "docker.io/amdenterpriseai/aim-base:0.13.1")
        == "MI300X"
    )
    assert (
        AIMModelHelper.cluster_gpu_accelerator_model(accelerators, "docker.io/amdenterpriseai/aim-radeon-base:0.13.1")
        == "W7900"
    )


def test_cluster_gpu_accelerator_model_is_empty_when_no_gpu_fits_the_onboard_image_family():
    accelerators = [{"acceleratorType": "gpu", "acceleratorModel": "W7900", "acceleratorVendor": "amd"}]
    assert AIMModelHelper.cluster_gpu_accelerator_model(accelerators, "docker.io/amdenterpriseai/aim-base:1") == ""


def test_deployment_ids_pinning_custom_models_keeps_other_suites_deployments():
    custom_models = [{"metadata": {"name": "qwen-import-1"}}, {"metadata": {"name": "qwen-import-2"}}]
    deployments = [
        {"id": "svc-a", "spec": {"model": {"name": "qwen-import-1"}}},
        {"id": "svc-b", "spec": {"model": {"name": "aim-catalog-model"}}},
        {"id": "svc-c", "spec": {"model": {"name": "qwen-import-2"}}},
        {"id": None, "spec": {"model": {"name": "qwen-import-1"}}},
        {"id": "svc-d", "spec": {}},
    ]
    assert AIMModelHelper.deployment_ids_pinning_custom_models(deployments, custom_models) == ["svc-a", "svc-c"]


def test_deployment_ids_pinning_custom_models_is_empty_without_custom_models():
    deployments = [{"id": "svc-a", "spec": {"model": {"name": ""}}}]
    assert AIMModelHelper.deployment_ids_pinning_custom_models(deployments, []) == []


def _model_stamped(name, run_id=None):
    labels = {"e2e.silogen.ai/run-id": run_id} if run_id is not None else {}
    return {"metadata": {"name": name, "labels": labels}}


def test_models_stamped_by_another_run_selects_only_other_runs_stamps():
    models = [_model_stamped("old", "111-aaaa"), _model_stamped("mine", "222-bbbb"), _model_stamped("bare")]
    selected = AIMModelHelper.models_stamped_by_another_run(models, "222-bbbb")
    assert [m["metadata"]["name"] for m in selected] == ["old"]


def test_models_stamped_by_another_run_never_selects_unstamped_or_empty_stamps():
    models = [_model_stamped("bare"), _model_stamped("blank", ""), {"metadata": {"name": "nolabels"}}, {}]
    assert AIMModelHelper.models_stamped_by_another_run(models, "222-bbbb") == []


def test_models_without_a_run_stamp_lists_what_is_only_reported():
    models = [_model_stamped("old", "111-aaaa"), _model_stamped("bare"), _model_stamped("blank", "")]
    assert [m["metadata"]["name"] for m in AIMModelHelper.models_without_a_run_stamp(models)] == ["bare", "blank"]


def test_new_e2e_run_id_is_unique_per_invocation_and_carries_the_ci_run(monkeypatch):
    monkeypatch.setenv("GITHUB_RUN_ID", "36959181936")
    first, second = AIMModelHelper.new_e2e_run_id(), AIMModelHelper.new_e2e_run_id()
    assert first.startswith("36959181936-") and first != second
    monkeypatch.delenv("GITHUB_RUN_ID")
    assert AIMModelHelper.new_e2e_run_id().startswith("local-")


def test_stamp_aim_model_with_run_id_reports_failure_instead_of_raising(monkeypatch):
    class _Failed:
        returncode = 1
        stderr = "forbidden"

    monkeypatch.setattr(AIMModelHelper.subprocess, "run", lambda *a, **k: _Failed())
    assert AIMModelHelper.stamp_aim_model_with_run_id("m", "ns", "1-a") is False

    def _missing(*a, **k):
        raise FileNotFoundError

    monkeypatch.setattr(AIMModelHelper.subprocess, "run", _missing)
    assert AIMModelHelper.stamp_aim_model_with_run_id("m", "ns", "1-a") is False


def test_stamp_aim_model_with_run_id_labels_the_model_with_kubectl(monkeypatch):
    calls = []

    class _Ok:
        returncode = 0
        stderr = ""

    monkeypatch.setattr(AIMModelHelper.subprocess, "run", lambda cmd, **k: calls.append(cmd) or _Ok())
    assert AIMModelHelper.stamp_aim_model_with_run_id("m", "ns", "1-a") is True
    assert calls == [["kubectl", "label", "aimmodels", "m", "-n", "ns", "e2e.silogen.ai/run-id=1-a", "--overwrite"]]


def _fresh_test_prefix(monkeypatch, *, run_id=None, user="apiserver"):
    TestPrefix = importlib.import_module("TestPrefix")
    monkeypatch.setattr(TestPrefix, "_cached_prefix", None)
    for variable in ("E2E_TEST_PREFIX", "GITHUB_RUN_ID", "CI_RUN_ID"):
        monkeypatch.delenv(variable, raising=False)
    if run_id is not None:
        monkeypatch.setenv("GITHUB_RUN_ID", run_id)
    monkeypatch.setattr(TestPrefix.getpass, "getuser", lambda: user)
    return TestPrefix


def test_shared_test_project_name_in_the_runner_pod_is_the_apiserver_project(monkeypatch):
    # The runner pod carries no CI run id and runs as `apiserver`, so the suite's shared project,
    # which the leftover-model sweep resolves through the same call, is e2e-apiserver-testing.
    assert _fresh_test_prefix(monkeypatch).test_name("testing") == "e2e-apiserver-testing"


def test_shared_test_project_name_follows_the_ci_run_id_when_one_is_set(monkeypatch):
    assert _fresh_test_prefix(monkeypatch, run_id="36959181936").test_name("testing") == "e2e-ci36959181936-testing"


def test_a_local_invocation_never_sweeps_any_models():
    models = [_model_stamped("ci", "111-aaaa"), _model_stamped("local", "local-aaaa")]
    assert AIMModelHelper.models_stamped_by_another_run(models, "local-bbbb") == []
    unswept = AIMModelHelper.models_stamped_by_an_unswept_run(models, "local-bbbb")
    assert [m["metadata"]["name"] for m in unswept] == ["ci", "local"]


def test_a_ci_run_never_sweeps_a_local_invocations_models():
    models = [
        _model_stamped("ci", "111-aaaa"),
        _model_stamped("local", "local-aaaa"),
        _model_stamped("mine", "222-bbbb"),
    ]
    selected = AIMModelHelper.models_stamped_by_another_run(models, "222-bbbb")
    assert [m["metadata"]["name"] for m in selected] == ["ci"]
    unswept = AIMModelHelper.models_stamped_by_an_unswept_run(models, "222-bbbb")
    assert [m["metadata"]["name"] for m in unswept] == ["local"]


def test_run_id_uses_the_ci_run_id_the_workflow_passes_into_the_runner(monkeypatch):
    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    run_id = AIMModelHelper.new_e2e_run_id("36959181936")
    assert run_id.startswith("36959181936-")
    models = [_model_stamped("old", "111-aaaa")]
    assert [m["metadata"]["name"] for m in AIMModelHelper.models_stamped_by_another_run(models, run_id)] == ["old"]


def test_run_id_without_any_ci_id_is_local(monkeypatch):
    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    assert AIMModelHelper.new_e2e_run_id().startswith("local-")


def test_cluster_gpu_accelerator_model_gives_the_epyc_image_no_gpu_override():
    accelerators = [{"acceleratorType": "gpu", "acceleratorModel": "MI300X"}]
    assert AIMModelHelper.cluster_gpu_accelerator_model(accelerators, "ghcr.io/example/aim-epyc-base:1.0") == ""


class _UploadsPage:
    def __init__(self, names, *, truncated=False, next_key=None, next_upload_id=None):
        self.uploads = [type("Upload", (), {"object_name": name})() for name in names]
        self.is_truncated = truncated
        self.next_key_marker = next_key
        self.next_upload_id_marker = next_upload_id


class _PagedUploadsClient:
    """Serves unfinished-upload pages keyed by the (key, upload id) marker the caller sends."""

    def __init__(self, pages):
        self.pages = pages
        self.requested_markers: list[tuple[str | None, str | None]] = []

    def _list_multipart_uploads(self, bucket, key_marker=None, upload_id_marker=None, **_):
        self.requested_markers.append((key_marker, upload_id_marker))
        return self.pages[(key_marker, upload_id_marker)]


def test_unfinished_uploads_check_finds_a_leak_on_a_later_listing_page(monkeypatch):
    client = _PagedUploadsClient(
        {
            (None, None): _UploadsPage(["other/a.bin"], truncated=True, next_key="other/a.bin", next_upload_id="u1"),
            ("other/a.bin", "u1"): _UploadsPage(["project-one/adapters/a/leak.bin"]),
        }
    )
    monkeypatch.setattr(AIMModelHelper, "_minio_client", lambda namespace: client)
    uri = f"s3://{AIMModelHelper._MINIO_BUCKET}/project-one/adapters/a/"

    with pytest.raises(AssertionError, match="leak.bin"):
        AIMModelHelper.adapter_location_should_have_no_unfinished_uploads("project-one", uri)
    assert client.requested_markers == [(None, None), ("other/a.bin", "u1")]


def test_unfinished_uploads_check_ignores_uploads_outside_the_adapter_prefix(monkeypatch):
    client = _PagedUploadsClient({(None, None): _UploadsPage(["project-one/adapters/b/file.bin"])})
    monkeypatch.setattr(AIMModelHelper, "_minio_client", lambda namespace: client)
    uri = f"s3://{AIMModelHelper._MINIO_BUCKET}/project-one/adapters/a/"

    AIMModelHelper.adapter_location_should_have_no_unfinished_uploads("project-one", uri)


def test_unfinished_uploads_check_fails_when_a_truncated_page_cannot_advance(monkeypatch):
    client = _PagedUploadsClient({(None, None): _UploadsPage(["other/a.bin"], truncated=True)})
    monkeypatch.setattr(AIMModelHelper, "_minio_client", lambda namespace: client)
    uri = f"s3://{AIMModelHelper._MINIO_BUCKET}/project-one/adapters/a/"

    with pytest.raises(AssertionError, match="cannot be verified"):
        AIMModelHelper.adapter_location_should_have_no_unfinished_uploads("project-one", uri)


def test_unfinished_uploads_check_fails_when_a_later_truncated_page_drops_its_markers(monkeypatch):
    # The first page's markers are None, so a markerless truncated first page is caught as "markers
    # did not move". Only on a later page does a missing marker differ from the one sent, which is
    # the case the "no marker at all" check exists for.
    client = _PagedUploadsClient(
        {
            (None, None): _UploadsPage(["other/a.bin"], truncated=True, next_key="other/a.bin", next_upload_id="u1"),
            ("other/a.bin", "u1"): _UploadsPage(["other/b.bin"], truncated=True),
        }
    )
    monkeypatch.setattr(AIMModelHelper, "_minio_client", lambda namespace: client)
    uri = f"s3://{AIMModelHelper._MINIO_BUCKET}/project-one/adapters/a/"

    with pytest.raises(AssertionError, match="cannot be verified"):
        AIMModelHelper.adapter_location_should_have_no_unfinished_uploads("project-one", uri)
    assert client.requested_markers == [(None, None), ("other/a.bin", "u1")]


def test_unfinished_uploads_check_fails_when_the_markers_repeat(monkeypatch):
    repeating = _UploadsPage(["other/a.bin"], truncated=True, next_key="other/a.bin", next_upload_id="u1")
    client = _PagedUploadsClient({(None, None): repeating, ("other/a.bin", "u1"): repeating})
    monkeypatch.setattr(AIMModelHelper, "_minio_client", lambda namespace: client)
    uri = f"s3://{AIMModelHelper._MINIO_BUCKET}/project-one/adapters/a/"

    with pytest.raises(AssertionError, match="cannot be verified"):
        AIMModelHelper.adapter_location_should_have_no_unfinished_uploads("project-one", uri)


@pytest.mark.parametrize(
    ("verify_ssl", "expected"),
    [(True, True), (False, False), ("TRUE", True), ("False", False), ("false", False)],
)
def test_multipart_part_upload_honors_the_runs_ssl_verification(monkeypatch, verify_ssl, expected):
    seen: dict[str, Any] = {}

    response = SimpleNamespace(status_code=200, headers={"ETag": '"abc"'})

    def fake_put(url, data, timeout, verify):
        seen["verify"] = verify
        return response

    monkeypatch.setattr(AIMModelHelper.requests, "put", fake_put)

    etag = AIMModelHelper.upload_multipart_part_and_get_etag("https://store.example.com/part", "a.bin", verify_ssl)

    assert etag == "abc"
    assert seen["verify"] is expected


def test_zero_filled_part_is_sent_with_the_requested_length(monkeypatch):
    seen: dict[str, Any] = {}

    def fake_put(url, data, timeout, verify):
        seen["length"] = len(data.read())
        return SimpleNamespace(status_code=200, headers={"ETag": '"big"'})

    monkeypatch.setattr(AIMModelHelper.requests, "put", fake_put)

    etag = AIMModelHelper.upload_zero_filled_multipart_part_and_get_etag(
        "https://store.example.com/part", "a.bin", 4096
    )

    assert etag == "big"
    assert seen["length"] == 4096


def test_multipart_part_upload_verifies_certificates_unless_told_otherwise(monkeypatch):
    seen: dict[str, Any] = {}

    response = SimpleNamespace(status_code=200, headers={"ETag": "abc"})

    monkeypatch.setattr(
        AIMModelHelper.requests, "put", lambda url, data, timeout, verify: seen.update(verify=verify) or response
    )

    AIMModelHelper.upload_multipart_part_and_get_etag("https://store.example.com/part", "a.bin")

    assert seen["verify"] is True


class _FakeCluster:
    """Stamps each applied artifact with the next queued creation time."""

    def __init__(self, earlier_created: str, stamps: list[str]):
        self.created = {"earlier": earlier_created}
        self.stamps = stamps
        self.deleted: list[str] = []

    def apply(self, name: str, namespace: str, **_fields: Any) -> str:
        self.created[name] = self.stamps.pop(0)
        return name

    def run(self, cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        verb, name = cmd[1], cmd[3]
        if verb == "delete":
            self.deleted.append(name)
            del self.created[name]
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout=self.created[name], stderr="")


def _install(monkeypatch: pytest.MonkeyPatch, cluster: _FakeCluster) -> None:
    monkeypatch.setattr(AIMModelHelper, "apply_aim_artifact_cr", cluster.apply)
    monkeypatch.setattr(AIMModelHelper.subprocess, "run", cluster.run)


def test_artifact_created_after_keeps_a_later_first_attempt(monkeypatch):
    cluster = _FakeCluster("2026-10-26T10:00:00Z", ["2026-10-26T10:00:01Z"])
    _install(monkeypatch, cluster)

    kept = AIMModelHelper.apply_aim_artifact_cr_created_after("earlier", "adapter-a", "ns")

    assert kept == "adapter-a"
    assert cluster.deleted == []


def test_artifact_created_after_replaces_artifacts_tied_with_the_earlier_one(monkeypatch):
    tie = "2026-10-26T10:00:00Z"
    cluster = _FakeCluster(tie, [tie, tie, "2026-10-26T10:00:01Z"])
    _install(monkeypatch, cluster)

    kept = AIMModelHelper.apply_aim_artifact_cr_created_after("earlier", "adapter-a", "ns")

    assert kept == "adapter-a2"
    assert cluster.deleted == ["adapter-a", "adapter-a1"]
    assert set(cluster.created) == {"earlier", "adapter-a2"}


def test_artifact_created_after_gives_up_after_its_attempts(monkeypatch):
    tie = "2026-10-26T10:00:00Z"
    cluster = _FakeCluster(tie, [tie] * 3)
    _install(monkeypatch, cluster)

    with pytest.raises(AssertionError, match="same second"):
        AIMModelHelper.apply_aim_artifact_cr_created_after("earlier", "adapter-a", "ns", attempts=3)

    assert set(cluster.created) == {"earlier"}


def _archive_of(*members: tuple[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, payload in members:
            archive.writestr(zipfile.ZipInfo(name), payload)
    return buffer.getvalue()


def test_exported_archive_is_unpacked_without_its_top_level_folder():
    content = _archive_of(
        ("adapter-a/adapter_config.json", b"config"),
        ("adapter-a/extra/notes.md", b"notes"),
    )

    files = AIMModelHelper.unpack_exported_adapter_archive(content, "adapter-a")

    assert files == {"adapter_config.json": b"config", "extra/notes.md": b"notes"}


def test_exported_archive_with_a_repeated_member_is_refused():
    # zipfile warns when a repeated name is written; the archive is still produced, as a hostile one would be.
    with pytest.warns(UserWarning, match="Duplicate name"):
        content = _archive_of(("adapter-a/a.json", b"one"), ("adapter-a/a.json", b"two"))

    with pytest.raises(AssertionError, match="more than once"):
        AIMModelHelper.unpack_exported_adapter_archive(content, "adapter-a")


@pytest.mark.parametrize(
    ("member", "reason"),
    [
        ("/adapter-a/a.json", "absolute path"),
        ("adapter-a\\a.json", "backslash"),
        ("adapter-a//a.json", "empty path segment"),
        ("adapter-a/./a.json", "'.' or '..'"),
        ("adapter-a/../a.json", "'.' or '..'"),
    ],
)
def test_exported_archive_with_an_unsafe_member_name_is_refused(member, reason):
    content = _archive_of((member, b"x"))

    with pytest.raises(AssertionError, match=reason):
        AIMModelHelper.unpack_exported_adapter_archive(content, "adapter-a")


def test_exported_archive_spilling_files_beside_its_folder_is_refused():
    content = _archive_of(("adapter-a/a.json", b"x"), ("stray.json", b"y"))

    with pytest.raises(AssertionError, match="one folder"):
        AIMModelHelper.unpack_exported_adapter_archive(content, "adapter-a")


def test_exported_archive_under_a_folder_named_for_another_adapter_is_refused():
    content = _archive_of(("WRONG/adapter_config.json", b"config"))

    with pytest.raises(AssertionError, match="named 'WRONG', not 'adapter-a'"):
        AIMModelHelper.unpack_exported_adapter_archive(content, "adapter-a")


_STORED_URI = f"s3://{AIMModelHelper._MINIO_BUCKET}/project/adapters/a-1/"
_STORED_KEYS = ["project/adapters/a-1/adapter_config.json", "project/adapters/a-1/adapter_model.safetensors"]


def test_offered_paths_matching_what_storage_holds_pass():
    AIMModelHelper.downloaded_files_should_match_what_storage_holds(
        ["adapter_model.safetensors", "adapter_config.json"], _STORED_KEYS, _STORED_URI
    )


def test_a_download_that_falls_short_is_reported_as_the_download():
    with pytest.raises(AssertionError, match=r"^Download is missing \['adapter_model.safetensors'\]"):
        AIMModelHelper.downloaded_files_should_match_what_storage_holds(
            ["adapter_config.json"], _STORED_KEYS, _STORED_URI
        )


def test_an_archive_that_falls_short_is_reported_as_the_archive():
    with pytest.raises(AssertionError, match=r"^Archive is missing .* and offers unexpected \['stray.json'\]"):
        AIMModelHelper.downloaded_files_should_match_what_storage_holds(
            ["adapter_config.json", "stray.json"], _STORED_KEYS, _STORED_URI, "Archive"
        )


_MANIFEST = {
    "modelId": "org/my-adapter",
    "compatibleWith": ["org/base-model"],
    "rank": 16,
    "displayName": "My adapter",
    "description": "Registered by a test.",
    "hyperparameters": {"batchSize": 2, "epochs": 1, "learningRate": 0.5},
    "trainingDatasets": [{"id": "d-1", "name": "Chats"}],
}
_HYPERPARAMETERS_JSON = '{"batchSize": 2, "epochs": 1, "learningRate": 0.5}'
_DATASETS_JSON = '[{"id": "d-1", "name": "Chats"}]'


def _unpacked_with(manifest: dict | None) -> dict:
    files = {"adapter_config.json": b"{}"}
    if manifest is not None:
        files["adapter-manifest.yaml"] = yaml.safe_dump(manifest).encode()
    return files


def _describe(files: dict, **overrides: Any) -> None:
    arguments = {
        "model_id": "org/my-adapter",
        "compatible_with": ["org/base-model"],
        "rank": 16,
        "display_name": "My adapter",
        "description": "Registered by a test.",
        **overrides,
    }
    AIMModelHelper.exported_manifest_should_describe_the_adapter(files, **arguments)


def test_manifest_matching_what_the_project_records_passes_the_description_check():
    _describe(_unpacked_with(_MANIFEST))


@pytest.mark.parametrize(
    ("field", "wrong", "mentioned"),
    [
        ("model_id", "org/other", "modelId"),
        ("compatible_with", ["org/other-base"], "compatibleWith"),
        ("rank", 8, "rank"),
        ("display_name", "Other", "displayName"),
        ("description", "Other", "description"),
    ],
)
def test_manifest_disagreeing_with_what_the_project_records_fails_the_description_check(field, wrong, mentioned):
    with pytest.raises(AssertionError, match=mentioned):
        _describe(_unpacked_with(_MANIFEST), **{field: wrong})


def test_archive_without_a_manifest_fails_the_description_check():
    with pytest.raises(AssertionError, match="carries no adapter-manifest.yaml"):
        _describe(_unpacked_with(None))


def test_manifest_repeating_the_recorded_provenance_passes_the_training_check():
    AIMModelHelper.exported_manifest_should_record_how_the_adapter_was_trained(
        _unpacked_with(_MANIFEST), _HYPERPARAMETERS_JSON, _DATASETS_JSON
    )


def test_training_check_ignores_how_the_expected_json_is_spaced_and_ordered():
    AIMModelHelper.exported_manifest_should_record_how_the_adapter_was_trained(
        _unpacked_with(_MANIFEST), '{"learningRate":0.5,"epochs":1,"batchSize":2}', _DATASETS_JSON
    )


@pytest.mark.parametrize(
    ("hyperparameters_json", "datasets_json", "mentioned"),
    [
        ('{"batchSize": 3, "epochs": 1, "learningRate": 0.5}', _DATASETS_JSON, "hyperparameters"),
        (_HYPERPARAMETERS_JSON, '[{"id": "d-2", "name": "Chats"}]', "trainingDatasets"),
    ],
)
def test_manifest_provenance_that_differs_fails_the_training_check(hyperparameters_json, datasets_json, mentioned):
    with pytest.raises(AssertionError, match=mentioned):
        AIMModelHelper.exported_manifest_should_record_how_the_adapter_was_trained(
            _unpacked_with(_MANIFEST), hyperparameters_json, datasets_json
        )


def test_manifest_that_is_not_a_mapping_is_refused():
    files = {"adapter-manifest.yaml": b"- just\n- a list\n"}

    with pytest.raises(AssertionError, match="not a mapping"):
        _describe(files)


_ANNOTATION = "aiwb.apps.eai.amd.com/training-hyperparameters"


def test_annotation_holding_the_expected_hyperparameters_passes():
    annotations = {_ANNOTATION: '{"epochs":1,"batchSize":2,"learningRate":0.5}'}

    AIMModelHelper.artifact_should_record_training_hyperparameters(annotations, _HYPERPARAMETERS_JSON)


def test_annotation_holding_other_hyperparameters_fails():
    annotations = {_ANNOTATION: '{"epochs":9,"batchSize":2,"learningRate":0.5}'}

    with pytest.raises(AssertionError, match="recorded training hyperparameters"):
        AIMModelHelper.artifact_should_record_training_hyperparameters(annotations, _HYPERPARAMETERS_JSON)


def test_artifact_without_the_annotation_fails_the_hyperparameters_check():
    with pytest.raises(AssertionError, match="records nothing about how it was trained"):
        AIMModelHelper.artifact_should_record_training_hyperparameters({}, _HYPERPARAMETERS_JSON)
