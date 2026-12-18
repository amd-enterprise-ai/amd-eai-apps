# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Tests for AIMPodInspector runtime-profile resolution."""

import json
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent / "libraries"))

import AIMPodInspector


def _pod(*, profile_id: str | None = None, env: list[dict] | None = None, args: list[str] | None = None) -> dict:
    container_env = list(env or [])
    volumes = []
    volume_mounts = []
    if profile_id is not None:
        container_env.append({"name": "AIM_PROFILE_ID", "value": profile_id})
        volumes.append({"name": "aim-profile", "configMap": {"name": "runtime-profile"}})
        volume_mounts.append(
            {
                "name": "aim-profile",
                "mountPath": "/workspace/aim-runtime/profiles/custom/example/model",
            }
        )
    return {
        "metadata": {"name": "service-predictor-pod"},
        "spec": {
            "volumes": volumes,
            "containers": [
                {
                    "name": "kserve-container",
                    "env": container_env,
                    "args": args or [],
                    "volumeMounts": volume_mounts,
                    "resources": {"limits": {"amd.com/gpu": "2"}},
                }
            ],
        },
    }


def _patch_pod(monkeypatch: pytest.MonkeyPatch, pod: dict) -> None:
    monkeypatch.setattr(AIMPodInspector, "_predictor_pod", lambda service_name, namespace: pod)


def test_runtime_config_reads_engine_settings_from_mounted_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    pod = _pod(profile_id="custom/example/model/vllm-mi300x-fp4-tp2-latency")
    _patch_pod(monkeypatch, pod)
    profile = {
        "env_vars": {"VLLM_LOGGING_LEVEL": "DEBUG"},
        "engine_args": {"max-model-len": 8192},
    }

    def fake_kubectl(args: list[str], action: str) -> str:
        assert args == ["get", "configmap", "runtime-profile", "-n", "project", "-o", "json"]
        assert "runtime profile ConfigMap" in action
        return json.dumps(
            {
                "data": {
                    "vllm-mi300x-fp4-tp2-latency.yaml": AIMPodInspector.yaml.safe_dump(profile),
                }
            }
        )

    monkeypatch.setattr(AIMPodInspector, "_run_kubectl", fake_kubectl)

    config = AIMPodInspector.get_inference_pod_runtime_config("service", "project")

    assert config["env"]["VLLM_LOGGING_LEVEL"] == "DEBUG"
    assert config["engineArgs"] == {"max-model-len": 8192}
    assert config["argTokens"] == []


def test_mounted_engine_env_wins_over_container_env(monkeypatch: pytest.MonkeyPatch) -> None:
    pod = _pod(
        profile_id="custom/example/model/vllm-mi300x-fp4-tp2-latency",
        env=[{"name": "VLLM_LOGGING_LEVEL", "value": "INFO"}],
    )
    _patch_pod(monkeypatch, pod)
    monkeypatch.setattr(
        AIMPodInspector,
        "_run_kubectl",
        lambda args, action: json.dumps(
            {
                "data": {
                    "vllm-mi300x-fp4-tp2-latency.yaml": """
engine_args: {}
env_vars:
  VLLM_LOGGING_LEVEL: DEBUG
""",
                }
            }
        ),
    )

    config = AIMPodInspector.get_inference_pod_runtime_config("service", "project")

    assert config["env"]["VLLM_LOGGING_LEVEL"] == "DEBUG"


def test_runtime_assertions_support_mounted_aim_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    pod = _pod(profile_id="custom/example/model/vllm-mi300x-fp4-tp2-latency")
    _patch_pod(monkeypatch, pod)
    monkeypatch.setattr(
        AIMPodInspector,
        "_run_kubectl",
        lambda args, action: json.dumps(
            {
                "data": {
                    "vllm-mi300x-fp4-tp2-latency.yaml": """
engine_args:
  max-model-len: 8192
env_vars:
  VLLM_LOGGING_LEVEL: DEBUG
""",
                }
            }
        ),
    )

    AIMPodInspector.inference_pod_should_use_engine_env("service", "project", "VLLM_LOGGING_LEVEL", "DEBUG")
    AIMPodInspector.inference_pod_should_carry_engine_arg("service", "project", "8192")


def test_runtime_assertions_preserve_direct_engine_env_and_args(monkeypatch: pytest.MonkeyPatch) -> None:
    pod = _pod(
        env=[{"name": "VLLM_LOGGING_LEVEL", "value": "DEBUG"}],
        args=["--max-model-len=8192"],
    )
    _patch_pod(monkeypatch, pod)
    monkeypatch.setattr(
        AIMPodInspector,
        "_run_kubectl",
        lambda args, action: pytest.fail(f"direct engine must not read a profile ConfigMap: {args} ({action})"),
    )

    AIMPodInspector.inference_pod_should_use_engine_env("service", "project", "VLLM_LOGGING_LEVEL", "DEBUG")
    AIMPodInspector.inference_pod_should_carry_engine_arg("service", "project", "8192")


def test_image_pull_secrets_assertion_accepts_selected_among_cluster_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    pod = _pod()
    pod["spec"]["imagePullSecrets"] = [{"name": "cluster-default"}, {"name": "wb-secret-a"}, {"name": "wb-secret-b"}]
    _patch_pod(monkeypatch, pod)

    AIMPodInspector.inference_pod_should_use_image_pull_secrets("service", "project", "wb-secret-a", "wb-secret-b")


def test_image_pull_secrets_assertion_names_missing_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    pod = _pod()
    pod["spec"]["imagePullSecrets"] = [{"name": "wb-secret-a"}]
    _patch_pod(monkeypatch, pod)

    with pytest.raises(AssertionError, match=r"missing image pull secrets \['wb-secret-b'\]"):
        AIMPodInspector.inference_pod_should_use_image_pull_secrets("service", "project", "wb-secret-a", "wb-secret-b")


def test_image_pull_secrets_assertion_fails_when_pod_has_none(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_pod(monkeypatch, _pod())

    with pytest.raises(AssertionError, match="missing image pull secrets"):
        AIMPodInspector.inference_pod_should_use_image_pull_secrets("service", "project", "wb-secret-a")


def test_image_pull_secrets_assertion_tolerates_null_list_and_unnamed_entries(monkeypatch: pytest.MonkeyPatch) -> None:
    pod = _pod()
    pod["spec"]["imagePullSecrets"] = None
    _patch_pod(monkeypatch, pod)

    with pytest.raises(AssertionError, match=r"it uses \[\]"):
        AIMPodInspector.inference_pod_should_use_image_pull_secrets("service", "project", "wb-secret-a")

    pod["spec"]["imagePullSecrets"] = [{}, {"name": "wb-secret-b"}]

    with pytest.raises(AssertionError, match=r"it uses \['wb-secret-b'\]"):
        AIMPodInspector.inference_pod_should_use_image_pull_secrets("service", "project", "wb-secret-a")


def test_image_pull_secrets_assertion_requires_an_expected_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_pod(monkeypatch, _pod())

    with pytest.raises(ValueError, match="At least one expected image pull secret"):
        AIMPodInspector.inference_pod_should_use_image_pull_secrets("service", "project")


def test_runtime_profile_must_contain_selected_key(monkeypatch: pytest.MonkeyPatch) -> None:
    pod = _pod(profile_id="custom/example/model/selected-profile")
    _patch_pod(monkeypatch, pod)
    monkeypatch.setattr(
        AIMPodInspector,
        "_run_kubectl",
        lambda args, action: json.dumps({"data": {"different-profile.yaml": "engine_args: {}"}}),
    )

    with pytest.raises(AssertionError, match="selected-profile.yaml.*absent"):
        AIMPodInspector.get_inference_pod_runtime_config("service", "project")


def _fake_cluster(deployments: list[dict], pods: list[dict]) -> Callable[[list[str], str], str]:
    """kubectl stub that honours an equality ``-l`` selector on deployments, as kubectl does."""

    def fake_kubectl(args: list[str], action: str) -> str:
        if args[:2] == ["get", "deployments"]:
            items = deployments
            if "-l" in args:
                wanted = dict(term.split("=", 1) for term in args[args.index("-l") + 1].split(","))
                items = [d for d in items if all(d["metadata"]["labels"].get(k) == v for k, v in wanted.items())]
            return json.dumps({"items": items})
        return json.dumps({"items": pods})

    return fake_kubectl


def _predictor(name: str, service: str) -> dict:
    return {
        "metadata": {
            "name": name,
            "labels": {"aim.eai.amd.com/service.name": service, "component": "predictor"},
        }
    }


def test_predictor_pod_is_found_when_aim_engine_truncated_its_name(monkeypatch: pytest.MonkeyPatch) -> None:
    """aim-engine truncates the AIMService name when naming the predictor Deployment."""
    deployment = "wb-aim-0a1b2c3-deadbeef-predictor"
    pod = {"metadata": {"name": f"{deployment}-abc123-xyz", "creationTimestamp": "2026-10-31T12:09:04Z"}}
    monkeypatch.setattr(
        AIMPodInspector, "_run_kubectl", _fake_cluster([_predictor(deployment, "wb-aim-0a1b2c3d")], [pod])
    )

    assert AIMPodInspector._predictor_pod("wb-aim-0a1b2c3d", "ns") == pod


def test_predictor_pod_ignores_another_aims_predictor(monkeypatch: pytest.MonkeyPatch) -> None:
    deployment = "wb-aim-0a1b2c3d-x-1a2b3c4d-predictor"
    pod = {"metadata": {"name": f"{deployment}-abc-def", "creationTimestamp": "2026-10-31T12:09:04Z"}}
    monkeypatch.setattr(
        AIMPodInspector, "_run_kubectl", _fake_cluster([_predictor(deployment, "wb-aim-0a1b2c3d-x")], [pod])
    )

    with pytest.raises(AssertionError, match="No predictor Deployment for AIM wb-aim-0a1b2c3d found"):
        AIMPodInspector._predictor_pod("wb-aim-0a1b2c3d", "ns")


def test_predictor_pod_ignores_a_non_predictor_deployment_of_the_same_aim(monkeypatch: pytest.MonkeyPatch) -> None:
    """aim-engine labels every Deployment of the AIM; only the predictor component serves it."""
    other = {
        "metadata": {
            "name": "wb-aim-0a1b2c3-deadbeef-transformer",
            "labels": {"aim.eai.amd.com/service.name": "wb-aim-0a1b2c3d", "component": "transformer"},
        }
    }
    pod = {"metadata": {"name": "wb-aim-0a1b2c3-deadbeef-transformer-abc-def", "creationTimestamp": "2026-10-31"}}
    monkeypatch.setattr(AIMPodInspector, "_run_kubectl", _fake_cluster([other], [pod]))

    with pytest.raises(AssertionError, match="No predictor Deployment for AIM wb-aim-0a1b2c3d found"):
        AIMPodInspector._predictor_pod("wb-aim-0a1b2c3d", "ns")


def test_predictor_pod_follows_the_newest_rollout(monkeypatch: pytest.MonkeyPatch) -> None:
    """During a rollout the old and new predictor pods both run; assertions must read the new one."""
    deployment = "wb-aim-0a1b2c3-deadbeef-predictor"
    old = {"metadata": {"name": f"{deployment}-old-a", "creationTimestamp": "2026-10-31T12:00:00Z"}}
    new = {"metadata": {"name": f"{deployment}-new-b", "creationTimestamp": "2026-10-31T12:30:00Z"}}
    monkeypatch.setattr(
        AIMPodInspector, "_run_kubectl", _fake_cluster([_predictor(deployment, "wb-aim-0a1b2c3d")], [new, old])
    )

    assert AIMPodInspector._predictor_pod("wb-aim-0a1b2c3d", "ns") == new


def test_service_pods_gone_lists_only_that_services_pods_and_passes_when_none_remain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []

    def fake_kubectl(args: list[str], action: str) -> str:
        calls.append(args)
        return json.dumps({"items": []})

    monkeypatch.setattr(AIMPodInspector, "_run_kubectl", fake_kubectl)
    AIMPodInspector.aim_service_pods_should_be_gone("wb-aim-0a1b2c3d", "project-ns")
    assert calls == [
        ["get", "pods", "-n", "project-ns", "-l", "aim.eai.amd.com/service.name=wb-aim-0a1b2c3d", "-o", "json"]
    ]


def test_service_pods_gone_fails_while_a_terminating_pod_still_exists(monkeypatch: pytest.MonkeyPatch) -> None:
    """A Terminating pod still holds its GPU, so its presence alone must fail the check."""
    terminating = {
        "metadata": {"name": "wb-aim-0a1b2c3-deadbeef-predictor-abc", "deletionTimestamp": "2026-11-02T12:00:00Z"},
        "status": {"phase": "Running"},
    }
    monkeypatch.setattr(AIMPodInspector, "_run_kubectl", lambda args, action: json.dumps({"items": [terminating]}))
    with pytest.raises(AssertionError, match="still has 1 pod"):
        AIMPodInspector.aim_service_pods_should_be_gone("wb-aim-0a1b2c3d", "project-ns")


def _pods_of_service(monkeypatch: pytest.MonkeyPatch, *pods: dict) -> None:
    monkeypatch.setattr(AIMPodInspector, "_run_kubectl", lambda args, action: json.dumps({"items": list(pods)}))


@pytest.mark.parametrize("phase", ["Succeeded", "Failed"])
def test_service_pods_gone_ignores_a_finished_download_pod(monkeypatch: pytest.MonkeyPatch, phase: str) -> None:
    """A completed model-download pod holds no GPU and lingers until garbage-collected."""
    _pods_of_service(monkeypatch, {"metadata": {"name": "model-download-abc"}, "status": {"phase": phase}})
    AIMPodInspector.aim_service_pods_should_be_gone("wb-aim-0a1b2c3d", "project-ns")


def test_service_pods_gone_fails_while_a_predictor_is_running(monkeypatch: pytest.MonkeyPatch) -> None:
    _pods_of_service(
        monkeypatch,
        {"metadata": {"name": "model-download-abc"}, "status": {"phase": "Succeeded"}},
        {"metadata": {"name": "predictor-abc"}, "status": {"phase": "Running"}},
    )
    with pytest.raises(AssertionError, match=r"still has 1 pod.*predictor-abc"):
        AIMPodInspector.aim_service_pods_should_be_gone("wb-aim-0a1b2c3d", "project-ns")


def test_service_pods_gone_fails_for_a_finished_pod_that_is_still_being_deleted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _pods_of_service(
        monkeypatch,
        {
            "metadata": {"name": "download-abc", "deletionTimestamp": "2026-11-02T12:00:00Z"},
            "status": {"phase": "Succeeded"},
        },
    )
    with pytest.raises(AssertionError, match="still has 1 pod"):
        AIMPodInspector.aim_service_pods_should_be_gone("wb-aim-0a1b2c3d", "project-ns")


def test_service_pods_gone_refuses_an_empty_service_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(AIMPodInspector, "_run_kubectl", lambda args, action: pytest.fail("kubectl must not run"))
    with pytest.raises(ValueError):
        AIMPodInspector.aim_service_pods_should_be_gone("", "project-ns")


def test_service_pods_gone_fails_when_kubectl_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unreadable cluster must not pass as 'no pods left'."""

    def failing(args: list[str], action: str) -> str:
        raise RuntimeError("kubectl failed")

    monkeypatch.setattr(AIMPodInspector, "_run_kubectl", failing)
    with pytest.raises(RuntimeError):
        AIMPodInspector.aim_service_pods_should_be_gone("wb-aim-0a1b2c3d", "project-ns")


def test_resource_requests_assertion_accepts_matching_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    pod = _pod()
    pod["spec"]["containers"][0]["resources"]["requests"] = {"cpu": "3", "memory": "6Gi"}
    _patch_pod(monkeypatch, pod)

    AIMPodInspector.inference_pod_should_request_resources("service", "project", "3", "6Gi")


def test_resource_requests_assertion_names_what_the_pod_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    pod = _pod()
    pod["spec"]["containers"][0]["resources"]["requests"] = {"cpu": "1", "memory": "2Gi"}
    _patch_pod(monkeypatch, pod)

    with pytest.raises(AssertionError, match="memory': '2Gi'"):
        AIMPodInspector.inference_pod_should_request_resources("service", "project", "3", "6Gi")
