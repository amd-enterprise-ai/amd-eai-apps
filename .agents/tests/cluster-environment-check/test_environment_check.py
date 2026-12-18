#!/usr/bin/env python3

# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT
"""Regression tests for the environment-check probe.

The probe's whole job is to never claim a cluster is healthy without actively proving it, so
each case pins a way it could otherwise report a false pass (or misclassify a problem). Tests
stub the probe's single side-effecting primitive — run() — so no cluster, kubectl, or registry
tooling is required and nothing is mutated. Each stub maps a kubectl/tool argv to a canned
(returncode, stdout, stderr), letting a test inject one unhealthy or unreadable signal against
an otherwise-healthy baseline.
"""
from __future__ import annotations

import contextlib
import datetime
import importlib.util
import io
import json
import os
import shutil
import socket
import ssl
import sys
import threading
import time
import types
import unittest
import urllib.error
import urllib.request
from unittest import mock
from pathlib import Path
from typing import Any, Callable, Mapping


def _ts_ago(seconds: int) -> str:
    """RFC3339 timestamp `seconds` in the past, for pod startTime/creationTimestamp fixtures."""
    dt = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=seconds)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")

# The skill folder is a publishing boundary -- everything inside it is vendored to the AMD
# Skills catalog -- so this suite lives beside it rather than in it, and reaches across.
_SUITE_DIR = Path(__file__).resolve().parent
_SKILL_DIR = _SUITE_DIR.parents[1] / "skills" / _SUITE_DIR.name
_SCRIPTS_DIR = _SKILL_DIR / "scripts"
_MOD_PATH = _SCRIPTS_DIR / "environment_check.py"
# The entry module imports its implementation package from beside itself, which is on
# sys.path for every real caller (the wrapper execs it, so Python seeds sys.path[0] with
# its directory). Loading it by file path here does not, so put it there.
sys.path.insert(0, str(_SCRIPTS_DIR))
_spec = importlib.util.spec_from_file_location("environment_check", _MOD_PATH)
assert _spec and _spec.loader
# Typed as Any so mypy does not flag attribute rebinding (run/shutil) done for stubbing.
ec: Any = importlib.util.module_from_spec(_spec)
sys.modules["environment_check"] = ec  # dataclass introspection resolves the module by name
_spec.loader.exec_module(ec)

# The checker is split across modules under `scripts/_envcheck/`, and each imports the
# primitives it needs by name, so every module holds its own binding. Rebinding only the
# entry module would leave the real primitive in place everywhere else, and a test that
# stubs `run` would quietly exercise a live kubectl instead of failing.
_MODULES = [ec] + [m for n, m in sys.modules.items() if n.startswith("_envcheck.")]

# Stubbing rebinds stdlib attributes to callables narrower than the real signatures, which
# does not type-check. These are the same module objects under an Any-typed name, so the
# rebinding passes mypy while reads elsewhere keep their real types. (Before the checker was
# split, stubs reached these through the module object, which is Any for the same reason.)
_shutil: Any = shutil
_socket: Any = socket
_urllib_request: Any = urllib.request


def _bind(name: str, value: Any) -> None:
    """Rebind `name` in every module that holds it."""
    holders = [m for m in _MODULES if hasattr(m, name)]
    assert holders, f"no module defines {name!r}"
    for mod in holders:
        setattr(mod, name, value)


class _Patches:
    """The one stub, as seen across every module that holds a binding for it.

    A call lands on exactly one module's binding, so each assertion totals the mocks rather
    than trusting any single one: asking the first whether it was called would pass whether
    or not another module's binding took the call.
    """

    def __init__(self, mocks: list[Any]) -> None:
        self._mocks = [m for m in mocks if hasattr(m, "call_count")]

    @property
    def call_count(self) -> int:
        return sum(m.call_count for m in self._mocks)

    @property
    def called(self) -> bool:
        return self.call_count > 0

    @property
    def call_args_list(self) -> list[Any]:
        return [c for m in self._mocks for c in m.call_args_list]

    def assert_not_called(self) -> None:
        assert self.call_count == 0, f"expected no calls, got {self.call_args_list}"

    def assert_called_once(self) -> None:
        assert self.call_count == 1, f"expected exactly one call, got {self.call_count}"


@contextlib.contextmanager
def patch_all(name: str, *args: Any, **kwargs: Any) -> Any:
    """mock.patch.object over every module holding `name`."""
    holders = [m for m in _MODULES if hasattr(m, name)]
    assert holders, f"no module defines {name!r}"
    with contextlib.ExitStack() as stack:
        entered = [stack.enter_context(mock.patch.object(mod, name, *args, **kwargs))
                   for mod in holders]
        yield _Patches(entered)


def _jsonlist(items: list[dict[str, Any]]) -> str:
    return json.dumps({"items": items})


# The full rule set the E2E suites exercise as the test identity; the healthy baseline grants it.
_E2E_RULES_COMPLETE = [
    {"apiGroups": ["aim.eai.amd.com"], "resources": ["aimartifacts"], "verbs": ["get", "create", "patch"]},
    {"apiGroups": ["aim.eai.amd.com"], "resources": ["aimprofiles"], "verbs": ["get", "list"]},
    {"apiGroups": ["aim.eai.amd.com"], "resources": ["aimmodels"], "verbs": ["get", "list", "create", "patch", "delete"]},
    {"apiGroups": ["aim.eai.amd.com"], "resources": ["aimmodels/status"], "verbs": ["get", "patch"]},
    {"apiGroups": ["aim.eai.amd.com"], "resources": ["aimservices"], "verbs": ["get", "list", "create", "patch", "delete"]},
]


def _seaweed_pod(name: str, ready: bool = True, data_mount: bool = False) -> dict[str, Any]:
    pod: dict[str, Any] = {"metadata": {"name": name}, "status": {"conditions": [{"type": "Ready", "status": "True" if ready else "False"}]}}
    if data_mount:
        pod["spec"] = {"volumes": [{"name": "mount0", "persistentVolumeClaim": {"claimName": f"mount0-{name}"}}, {"name": "sw-security", "secret": {}}],
                       "containers": [{"volumeMounts": [{"name": "mount0", "mountPath": "/data0/"}, {"name": "sw-security", "mountPath": "/etc/sw-security"}]}]}
    return pod


_SEAWEED_HEALTHY = [_seaweed_pod("seaweed-master-0"), _seaweed_pod("seaweed-filer-0"), _seaweed_pod("seaweed-s3-abc"),
                    *(_seaweed_pod(f"seaweed-volume-{i}", data_mount=True) for i in range(3))]


def _df(pct: int) -> tuple[int, str, str]:
    return (0, f"Filesystem 1024-blocks Used Available Capacity Mounted on\n/dev/x 100 {pct} {100 - pct} {pct}% /data0", "")


_LIMIT_BYTES = 1000 * 1024 * 1024


def _weed_volumes(*, readonly: tuple[bool, ...] = (False,), collection: str = "default-bucket",
                  sizes: tuple[int, ...] | None = None, limit_line: bool = True, free: int | None = None) -> tuple[int, str, str]:
    sizes = sizes or tuple(100 for _ in readonly)
    disk = "" if free is None else f"    Disk hdd(volume:{len(readonly)}/{len(readonly) + free} active:{len(readonly)} free:{free} remote:0) id:0\n"
    lines = [f'      volume id:{i + 1}  size:{sizes[i]}  collection:"{collection}"  file_count:1  version:3 {"read_only:true" if ro else ""}' for i, ro in enumerate(readonly)]
    return (0, ("Topology volumeSizeLimit:1000 MB\n" if limit_line else "Topology\n") + disk + "\n".join(lines), "")


_ISSUER = "https://kc.example.com/realms/airm"
_KC_INTERNAL_REALM = "http://keycloak.keycloak.svc.cluster.local:8080/realms/airm"
# A probe that got no answer at all, as the real helpers classify a timeout.
_SILENT = ec._Silence("timed out")
_IN_CLUSTER_EXEC = "kubectl run e2e-gateway-probe-"
_KC_DISCOVERY_PROXY = "/api/v1/namespaces/keycloak/services/keycloak:8080/proxy/realms/airm/.well-known/openid-configuration"
# NextAuth's /api/auth/providers shape, one entry per configured provider.
_PROVIDERS_BODY = json.dumps({"keycloak": {"id": "keycloak", "name": "Keycloak", "type": "oauth",
                                           "signinUrl": "https://ui.example.com/api/auth/signin/keycloak",
                                           "callbackUrl": "https://ui.example.com/api/auth/callback/keycloak"}})
# A UI whose image's own OIDC_ISSUER default wins over the chart's KEYCLOAK_ISSUER enforces a
# localhost issuer while Keycloak's discovery document names the public one. The line is the UI's own
# message (checkDiscoveryDocument in the shared auth module, logged through winston with its colour
# codes) with placeholder values.
_ISSUER_MISMATCH_LOG = (
    "[pod/airm-ui-6d5f9c7b8-q2x4z/airm-ui] 2026-01-01 09:14:03 \x1b[33mwarn\x1b[39m: OIDC discovery attempt failed, "
    "retrying: Error: OIDC discovery document from http://keycloak.keycloak.svc.cluster.local:8080/realms/airm/"
    ".well-known/openid-configuration names the issuer https://kc.example.com/realms/airm, but OIDC_ISSUER is "
    "http://localhost:8080/realms/airm"
)
# How kubectl renders the UI's 500 on /api/auth/* through the service proxy: client-go turns a 5xx
# whose body is not a Kubernetes Status into InternalError and quotes the body.
_AUTH_500_STDERR = (
    'Error from server (InternalError): an error on the server ("Internal Server Error") has prevented '
    "the request from succeeding"
)


# (namespace, deployment, container, image): product builds serving in the healthy baseline, plus one
# unrelated Deployment that must stay out of the version record.
_SERVING = (
    ("airm", "airm-ui", "airm-ui", "amdenterpriseai/airm-ui:2.0.4-rc.1"),
    ("airm", "airm-api", "airm", "amdenterpriseai/airm-api:2.0.4-rc.1"),
    ("aim-system", "aim-engine-controller-manager", "manager", "ghcr.io/example/aim-engine:v0.9.1"),
    ("kube-system", "coredns", "coredns", "registry.k8s.io/coredns/coredns:v1.11.1"),
)


_ROLLED_OUT = {"observedGeneration": 1, "replicas": 1, "updatedReplicas": 1, "readyReplicas": 1, "availableReplicas": 1}


def _versioned_deploy(ns: str, name: str, container: str, image: str, status: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"metadata": {"namespace": ns, "name": name, "generation": 1},
            "spec": {"replicas": 1, "selector": {"matchLabels": {"app": name}}, "template": {"spec": {"containers": [{"name": container, "image": image}]}}},
            "status": _ROLLED_OUT if status is None else status}


def _serving_pod(ns: str, name: str, container: str, image: str, digest: str = "a" * 64, suffix: str = "x") -> dict[str, Any]:
    return {"metadata": {"namespace": ns, "name": f"{name}-{suffix}", "labels": {"app": name}},
            "spec": {"containers": [{"name": container}]},
            "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}],
                       "containerStatuses": [{"name": container, "image": image, "imageID": f"{image.split(':')[0]}@sha256:{digest}"}]}}


def _deploy(name: str, env: list[dict[str, Any]]) -> str:
    return json.dumps({
        "status": {"conditions": [{"type": "Available", "status": "True"}], "readyReplicas": 1},
        "spec": {"selector": {"matchLabels": {"app": name}}, "template": {"spec": {"containers": [{"name": ec._PRODUCT_CONTAINER[name], "env": env}]}}},
    })


def _baseline() -> dict[str, tuple[int, str, str]]:
    """Return a fresh mapping of 'joined argv' -> (rc, stdout, stderr) for a fully HEALTHY run.

    Keys are matched as substrings of the joined command, longest-key-first, so a test can
    override one behaviour by adding a more specific (or equal) key.
    """
    return {
        # The gateway probe pod's cleanup, issued after every probe whatever kubectl run returned.
        "kubectl delete pod e2e-gateway-probe-": (0, "", ""),
        "kubectl cluster-info": (0, "ok", ""),
        "kubectl get crd ciliumnodes.cilium.io": (0, "", ""),
        "kubectl get configmap cilium-config -n kube-system -o json": (0, json.dumps({"data": {"mtu": "9000"}}), ""),
        "kubectl get crd volumes.longhorn.io": (0, "", ""),
        "kubectl get volumes.longhorn.io -A -o json": (0, _jsonlist([{"metadata": {"name": "v1"}, "status": {"robustness": "healthy", "state": "attached"}}]), ""),
        "kubectl get storageclass -o json": (0, _jsonlist([{"metadata": {"name": "multinode"}, "provisioner": "csi.example.com"}]), ""),
        "kubectl get pods -n longhorn -o json": (0, _jsonlist([{'metadata': {'name': 'longhorn-manager-a', 'labels': {'app': 'longhorn-manager'}}, 'status': {'conditions': [{'type': 'Ready', 'status': 'True'}]}}, {'metadata': {'name': 'instance-manager-a', 'labels': {'longhorn.io/component': 'instance-manager'}}, 'status': {'conditions': [{'type': 'Ready', 'status': 'True'}]}}, {'metadata': {'name': 'longhorn-csi-plugin-a', 'labels': {'app': 'longhorn-csi-plugin'}}, 'status': {'conditions': [{'type': 'Ready', 'status': 'True'}]}}]), ""),
        "kubectl get nodes.longhorn.io -n longhorn -o json": (0, _jsonlist([{'metadata': {'name': 'node-0'}, 'spec': {'allowScheduling': True}, 'status': {'conditions': [{'type': 'Ready', 'status': 'True'}, {'type': 'Schedulable', 'status': 'True'}]}}]), ""),
        "kubectl get daemonsets -n longhorn -o json": (0, _jsonlist([{'metadata': {'name': n}, 'status': {'desiredNumberScheduled': 1, 'numberReady': 1}} for n in ('longhorn-manager', 'longhorn-csi-plugin')]), ""),
        "kubectl get csidrivers.storage.k8s.io -o json": (0, _jsonlist([{"metadata": {"name": "csi.example.com"}}]), ""),
        "kubectl get csinodes.storage.k8s.io -o json": (0, _jsonlist([{"metadata": {"name": "node-0"}, "spec": {"drivers": [{"name": "csi.example.com"}]}}]), ""),
        "kubectl get leases.coordination.k8s.io -A -o json": (0, _jsonlist([{"metadata": {"name": "external-provisioner-leader-csi-example-com", "namespace": "kube-system"}, "spec": {"renewTime": _ts_ago(10)}}]), ""),
        "kubectl get pods -A -l app.kubernetes.io/component=csi-driver -o json": (0, _jsonlist([{"metadata": {"namespace": "kube-system", "name": "csi-0"}, "status": {"conditions": [{"type": "Ready", "status": "True"}]}}]), ""),
        "kubectl get pods -A --field-selector=status.phase=Pending -o json": (0, _jsonlist([]), ""),
        "kubectl get pods -A -o json": (0, _jsonlist([]), ""),
        "kubectl get events -A --field-selector reason=FailedMount -o json": (0, _jsonlist([]), ""),
        "kubectl get events -A --field-selector reason=DeadlineExceeded -o json": (0, _jsonlist([]), ""),
        "kubectl get jobs -A -o json": (0, _jsonlist([]), ""),
        "kubectl get pods -A -l app.kubernetes.io/name in (metrics-exporter,device-metrics-exporter) -o json": (0, _jsonlist([{"metadata": {"namespace": "kube-amd-gpu", "name": "exp-0"}, "status": {"podIP": "10.242.0.197"}}]), ""),
        "kubectl logs -n kube-amd-gpu exp-0 --tail=200": (0, "exporting metrics ok", ""),
        "kubectl get pods -n otel-lgtm-stack -l app.kubernetes.io/component=opentelemetry-collector -o json": (0, _jsonlist([{"metadata": {"name": "otel-0"}}]), ""),
        "kubectl logs -n otel-lgtm-stack otel-0 --tail=200": (0, "scrape ok", ""),
        "kubectl get svc -A -o json": (0, _jsonlist([{"metadata": {"namespace": "otel-lgtm-stack", "name": "lgtm-stack"}, "spec": {"ports": [{"port": 9090}]}}]), ""),
        "kubectl get pods -A --field-selector=status.phase=Running -o json": (0, _jsonlist([
            {"metadata": {"namespace": "proj", "name": "gpu-workload"}, "spec": {"containers": [{"resources": {"requests": {"amd.com/gpu": "1"}}}]}, "status": {"phase": "Running"}},
            *(_serving_pod(*d) for d in _SERVING),
        ]), ""),
        "get --raw": (0, json.dumps({"status": "success", "data": {"resultType": "vector", "result": [{"metric": {}, "value": [1735000000, "8"]}]}}), ""),
        "kubectl get crd aimclustermodels.aim.eai.amd.com": (0, "", ""),
        **{
            f"kubectl get crd {crd} -o json": (0, json.dumps({"spec": {"versions": [{"name": ver, "served": True}]}}), "")
            for crd, ver in ec._REQUIRED_AIM_CRD_VERSIONS
        },
        "kubectl get aimclustermodels.aim.eai.amd.com -A -o json": (0, _jsonlist([{"metadata": {"name": "m1"}, "status": {"status": "Ready", "conditions": [{"type": "ManagedProfilesReady", "status": "True", "reason": "SupportedProfilesFound"}]}}]), ""),
        "kubectl get nodes -o json": (0, _jsonlist([
            {"metadata": {"labels": {"amd.com/gpu.device-id": "7551"}}, "status": {"capacity": {"amd.com/gpu": "8"}, "allocatable": {"amd.com/gpu": "8"}}},
            {"metadata": {"labels": {}}, "status": {"capacity": {}, "allocatable": {}}},
        ]), ""),
        "kubectl get ns minio-tenant-default": (0, "minio-tenant-default", ""),
        "kubectl get service airm-ui -n airm -o json": (0, json.dumps({"spec": {"ports": []}}), ""),
        "kubectl get namespaces -o json": (0, _jsonlist([{"metadata": {"name": "e2e-apiserver-testing"}}, {"metadata": {"name": "proj-a"}}]), ""),
        "kubectl get localqueues.kueue.x-k8s.io -A -o json": (0, _jsonlist([{"metadata": {"namespace": "e2e-apiserver-testing", "name": "default"}}]), ""),
        "kubectl get storageclass -o json": (0, _jsonlist([{"metadata": {"name": "multinode"}, "provisioner": "csi.example.com"}]), ""),
        "kubectl get externalsecret -n aiwb -o json": (0, _jsonlist([{"metadata": {"name": "aiwb-openbao-token"}, "status": {"conditions": [{"type": "Ready", "status": "True"}]}}]), ""),
        "kubectl get pods -n seaweedfs-instance -o json": (0, _jsonlist(_SEAWEED_HEALTHY), ""),
        "kubectl get endpoints filer-s3 -n seaweedfs-instance -o json": (0, json.dumps({"subsets": [{"addresses": [{"ip": "10.0.0.1"}]}]}), ""),
        "kubectl exec -n seaweedfs-instance seaweed-volume-": _df(40),
        "kubectl exec -n seaweedfs-instance seaweed-master-0 -- sh -c echo volume.list | weed shell": _weed_volumes(),
        "kubectl get secret default-minio-tenant-env-configuration -n minio-tenant-default -o name": (0, "secret/default-minio-tenant-env-configuration", ""),
        "kubectl get clustersecretstores.external-secrets.io openbao-secret-store -o json": (0, json.dumps({"status": {"conditions": [{"type": "Ready", "status": "True"}]}}), ""),
        "kubectl get gateway https -n kgateway-system -o json": (0, json.dumps({"spec": {"listeners": [{"name": "l1"}]}}), ""),
        "kubectl get crd aimartifacts.aim.eai.amd.com": (0, "", ""),
        "kubectl auth can-i create aimartifacts.aim.eai.amd.com -n e2e-apiserver-testing": (0, "yes", ""),
        "kubectl get clusterrole e2e-aim-test-author -o json": (0, json.dumps({"rules": _E2E_RULES_COMPLETE}), ""),
        "kubectl get clusterrolebinding e2e-aim-test-author -o json": (0, json.dumps({
            "roleRef": {"kind": "ClusterRole", "name": "e2e-aim-test-author"},
            "subjects": [{"kind": "User", "name": "oidc:devuser@example.com"}],
        }), ""),
        "kubectl get namespaces -l airm.silogen.ai/project-id -o json": (0, _jsonlist([{"metadata": {"name": "proj-a"}}]), ""),
        "kubectl get clusterqueues.kueue.x-k8s.io -o json": (0, _jsonlist([
            {"metadata": {"name": "proj-a"}, "status": {"conditions": [{"type": "Active", "status": "True"}]}},
            {"spec": {"resourceGroups": [{"flavors": [{"resources": [{"name": "amd.com/gpu", "nominalQuota": "8"}]}]}]}},
        ]), ""),
        "kubectl get deploy aiwb-ui -n aiwb -o json": (0, json.dumps({
            "status": {"conditions": [{"type": "Available", "status": "True"}], "readyReplicas": 1},
            "spec": {"selector": {"matchLabels": {"app": "aiwb-ui"}}, "template": {"spec": {"containers": [{"name": "aiwb-ui", "env": [
                {"name": "AI_GATEWAY_URL", "value": "https://ai.example.com"},
                {"name": "OIDC_ISSUER", "value": _ISSUER},
                {"name": "OIDC_ISSUER_INTERNAL_URL", "value": _KC_INTERNAL_REALM},
            ]}]}}},
        }), ""),
        "kubectl get pods -n aiwb -o json": (0, _jsonlist([{"metadata": {"name": "aiwb-api-x"}, "status": {"phase": "Running", "containerStatuses": [{"name": "aiwb", "ready": True, "restartCount": 0, "state": {"running": {}}}]}}]), ""),
        "kubectl get pods -n airm -o json": (0, _jsonlist([{"metadata": {"name": "airm-api-x"}, "status": {"phase": "Running", "containerStatuses": [{"name": "airm", "ready": True, "restartCount": 0, "state": {"running": {}}}]}}]), ""),
        "kubectl get deploy aiwb-api -n aiwb -o json": (0, json.dumps({
            "status": {"conditions": [{"type": "Available", "status": "True"}], "readyReplicas": 1},
            "spec": {"selector": {"matchLabels": {"app": "aiwb-api"}}, "template": {"spec": {"containers": [{"name": "aiwb", "env": [
                {"name": "OIDC_ISSUER", "value": _ISSUER},
                {"name": "OIDC_JWKS_URL", "value": f"{_KC_INTERNAL_REALM}/protocol/openid-connect/certs"},
                {"name": "OPENID_CONFIGURATION_URL", "value": f"{_ISSUER}/.well-known/openid-configuration"},
            ]}]}}},
        }), ""),
        "kubectl get deploy airm-ui -n airm -o json": (0, _deploy("airm-ui", [
            {"name": "OIDC_ISSUER", "value": _ISSUER},
            {"name": "OIDC_ISSUER_INTERNAL_URL", "value": f"{_KC_INTERNAL_REALM}/"},
            {"name": "OIDC_CLIENT_SECRET", "valueFrom": {"secretKeyRef": {"name": "s", "key": "KEYCLOAK_SECRET"}}},
        ]), ""),
        "kubectl get deploy airm-api -n airm -o json": (0, _deploy("airm-api", [
            {"name": "KEYCLOAK_PUBLIC_URL", "value": "https://kc.example.com"},
            {"name": "KEYCLOAK_INTERNAL_URL", "value": "http://keycloak.keycloak.svc.cluster.local:8080"},
            {"name": "KEYCLOAK_REALM", "value": "airm"},
        ]), ""),
        f"kubectl get --raw {_KC_DISCOVERY_PROXY}": (0, json.dumps({"issuer": _ISSUER, "authorization_endpoint": f"{_ISSUER}/protocol/openid-connect/auth"}), ""),
        "kubectl get --raw /api/v1/namespaces/airm/services/airm-ui/proxy/api/auth/providers": (0, _PROVIDERS_BODY, ""),
        "kubectl get --raw /api/v1/namespaces/airm/services/airm-ui/proxy/api/auth/session": (0, "{}", ""),
        "kubectl get --raw /api/v1/namespaces/aiwb/services/aiwb-ui/proxy/api/auth/providers": (0, _PROVIDERS_BODY, ""),
        "kubectl get --raw /api/v1/namespaces/aiwb/services/aiwb-ui/proxy/api/auth/session": (0, "{}", ""),
        "kubectl logs -n airm -l app=airm-ui": (0, "[pod/airm-ui-x/airm-ui] ▲ Next.js 15.5.9\n[pod/airm-ui-x/airm-ui] ✓ Ready in 412ms", ""),
        "kubectl logs -n airm -l app=airm-api": (0, "[pod/airm-api-x/airm] INFO:     Application startup complete.", ""),
        "kubectl logs -n aiwb -l app=aiwb-ui": (0, "[pod/aiwb-ui-x/aiwb-ui] ✓ Ready in 390ms", ""),
        "kubectl logs -n aiwb -l app=aiwb-api": (0, "[pod/aiwb-api-x/aiwb] INFO:     Application startup complete.", ""),
        "kubectl get deploy -A -o json": (0, _jsonlist([_versioned_deploy(*d) for d in _SERVING]), ""),
        "kubectl get crd applications.argoproj.io": (0, "", ""),
        "kubectl get applications.argoproj.io -A -o json": (0, _jsonlist([
            {"metadata": {"name": "airm"}, "spec": {"source": {"repoURL": "https://example.com/repo.git", "targetRevision": "2.0.4-rc.1"}}, "status": {"sync": {"status": "Synced"}, "health": {"status": "Healthy"}}},
        ]), ""),
        "kubectl get crd kaiwoqueueconfigs.kaiwo.silogen.ai": (0, "", ""),
        "kubectl get kaiwoqueueconfigs.kaiwo.silogen.ai -A -o json": (0, _jsonlist([{"metadata": {"name": "kaiwo"}, "status": {"status": "READY"}}]), ""),
        "kubectl get crd aimmodels.aim.eai.amd.com": (0, "", ""),
        "kubectl get aimmodels.aim.eai.amd.com -A -o json": (0, _jsonlist([{"metadata": {"namespace": "proj-a", "name": "ft-1"}, "status": {"status": "Ready"}}]), ""),
        "kubectl get localqueues.kueue.x-k8s.io -n e2e-apiserver-testing -o json": (0, _jsonlist([{"metadata": {"name": "default"}, "spec": {"clusterQueue": "project-queue"}}]), ""),
        "kubectl get clusterqueues.kueue.x-k8s.io project-queue -o json": (0, json.dumps({"metadata": {"name": "project-queue"}, "spec": {"resourceGroups": [{"flavors": [{"resources": [{"name": "amd.com/gpu", "nominalQuota": "8"}]}]}]}}), ""),
    }


_HttpAnswer = tuple[int | None, str]
_WebAnswer = tuple[int | None, str, str]


def _next_answer(answer: Any) -> Any:
    """A list fixture answers successive probes in order and then repeats its last answer, so a test
    can model an endpoint that misses the first probe and answers a retry."""
    if isinstance(answer, list):
        return answer.pop(0) if len(answer) > 1 else answer[0]
    return answer


class ProbeTest(unittest.TestCase):
    def _run(self, overrides: dict[str, Any] | None = None,
             argv: list[str] | None = None,
             which: Callable[[str], str | None] | None = None,
             http: Mapping[str, _HttpAnswer | list[_HttpAnswer]] | None = None,
             web: Mapping[str, _WebAnswer | list[_WebAnswer]] | None = None) -> tuple[int, dict[str, Any]]:
        table = _baseline()
        self.private_allowed: dict[str, bool] = {}
        self.sleeps: list[float] = []
        self.run_statuses: dict[str, str] = getattr(self, "run_statuses", {})
        table.update(overrides or {})
        # Longest key first so a specific override wins over a generic prefix.
        keys = sorted(table, key=len, reverse=True)
        # gateway-auth probes over HTTP rather than kubectl, so it is stubbed separately, keyed by
        # the bearer token: a healthy gateway refuses the invalid key with 401.
        http_table: dict[str, _HttpAnswer | list[_HttpAnswer]] = {"invalid": (401, "")}
        http_table.update(http or {})

        def fake_http(url: str, bearer: str, timeout: int = 20) -> tuple[int | None, str]:
            key = "invalid" if bearer.startswith("environment-check-invalid-key") else bearer
            if key not in http_table:
                raise AssertionError(f"unhandled gateway probe (add a fixture): {url!r} key={key!r}")
            return _next_answer(http_table[key])

        # Unauthenticated GETs of URLs outside the cluster (e.g. a public issuer's discovery document).
        # Keycloak's public discovery document, which the APIs hand their Swagger login.
        web_table: dict[str, _WebAnswer | list[_WebAnswer]] = {
            f"{_ISSUER}/.well-known/openid-configuration": (200, json.dumps({"issuer": _ISSUER}), ""),
        }
        web_table.update(web or {})

        def fake_get(url: str, timeout: int = 20, allow_private: bool = False) -> tuple[int | None, str, str]:
            self.private_allowed[url] = allow_private
            if url not in web_table:
                raise AssertionError(f"unhandled HTTP GET (add a fixture): {url!r}")
            return _next_answer(web_table[url])

        def fake_run(cmd: list[str], timeout: int = 30, stdin: str | None = None) -> tuple[int, str, str]:
            joined = " ".join(cmd)
            for k in keys:
                if k in joined:
                    # A callable answer lets a test model cluster state that changes during the run.
                    answer = table[k]
                    return answer() if callable(answer) else answer
            # Fail fast on an unmodelled kubectl/tool call rather than returning a bland success —
            # a silent (0,"","") default is exactly how a new/changed invocation could slip through
            # and let a check report a false "all green". A test must add the fixture explicitly.
            raise AssertionError(f"unhandled command in stub (add a fixture): {joined!r}")

        orig_run, orig_which, orig_http, orig_get = ec.run, shutil.which, ec._http_status, ec._http_get
        _bind("run", fake_run)
        _shutil.which = which or (lambda _name: None)
        _bind("_http_status", fake_http)
        _bind("_http_get", fake_get)
        orig_runs = ec._github_run_status
        def run_status(run_id: str) -> str | None:
            status = self.run_statuses.get(run_id)
            if status == "lookup-fails":
                raise ec.RunLookupError(f"run {run_id}: HTTP Error 403: rate limit exceeded")
            return status
        _bind("_github_run_status", run_status)
        try:
            out = io.StringIO()
            with contextlib.redirect_stdout(out), mock.patch.object(time, "sleep", self.sleeps.append):
                # Append --json so it routes to the subparser for `image-exists ...` and to the
                # top-level parser for a full run — matching how a caller actually passes it.
                code = ec.main([*(argv or []), "--json"])
            payload = json.loads(out.getvalue())
        finally:
            _bind("run", orig_run)
            _shutil.which = orig_which
            _bind("_http_status", orig_http)
            _bind("_http_get", orig_get)
            _bind("_github_run_status", orig_runs)
        return code, payload

    def _status_of(self, payload: dict[str, Any], name: str) -> str:
        for c in payload["checks"]:
            if c["name"] == name:
                return c["status"]
        self.fail(f"check {name!r} not present in {[c['name'] for c in payload['checks']]}")

    # ---- overall / connectivity ----
    def test_healthy_cluster_is_ok(self) -> None:
        # Every signal is positively confirmed — including GPU series present in the metrics backend
        # and the storage controller/node-plugin live — so the run reaches HEALTHY.
        code, p = self._run()
        self.assertEqual(p["overall"], "ok", p)
        self.assertEqual(code, 0)
        self.assertTrue(all(c["status"] == "ok" for c in p["checks"]), p)

    def test_unreachable_cluster_is_unreachable_not_healthy(self) -> None:
        code, p = self._run({"kubectl cluster-info": (1, "", "connection refused")})
        self.assertEqual(p["overall"], "unreachable")
        self.assertEqual(code, 2)
        self.assertNotEqual(p["overall"], "ok")

    # ---- cilium ----
    def test_cilium_autodetect_is_inconclusive_not_false_ok(self) -> None:
        # Effective per-node MTU is not exposed by the Kubernetes API. With auto-detect enabled,
        # divergence cannot be excluded, so the check must not certify the cluster healthy.
        code, p = self._run({"kubectl get configmap cilium-config -n kube-system -o json": (0, json.dumps({"data": {}}), "")})
        self.assertEqual(self._status_of(p, "cilium-mtu"), "inconclusive")
        self.assertNotEqual(p["overall"], "ok")
        self.assertEqual(code, 3)

    def test_non_cilium_cluster_is_not_applicable_and_ok(self) -> None:
        _, p = self._run({"kubectl get crd ciliumnodes.cilium.io": (1, "", "not found")})
        self.assertEqual(self._status_of(p, "cilium-mtu"), "ok")

    def test_missing_kubectl_binary_is_not_treated_as_crd_absent(self) -> None:
        # run()'s "not found: kubectl" sentinel (missing binary) must NOT read as an absent CRD and
        # send cilium down the "not applicable / OK" path — it is unreadable/inconclusive.
        self.assertFalse(ec._is_not_found("not found: kubectl"))
        _, p = self._run({"kubectl get crd ciliumnodes.cilium.io": (127, "", "not found: kubectl")})
        self.assertEqual(self._status_of(p, "cilium-mtu"), "inconclusive")

    def test_unreadable_cilium_crd_is_inconclusive_not_false_ok(self) -> None:
        # A CRD read that fails for a non-not-found reason (RBAC/timeout) must NOT be reported as
        # "not applicable / OK": a failed read is never a confirmed absence.
        code, p = self._run({"kubectl get crd ciliumnodes.cilium.io": (1, "", "Error from server (Forbidden): crds is forbidden")})
        self.assertEqual(self._status_of(p, "cilium-mtu"), "inconclusive")
        self.assertNotEqual(p["overall"], "ok")

    def test_cilium_autodetect_on_a_single_node_cannot_diverge(self) -> None:
        one_node = _jsonlist([{"metadata": {"labels": {}}, "status": {"capacity": {"amd.com/gpu": "2"}, "allocatable": {"amd.com/gpu": "2"}}}])
        _, p = self._run({"kubectl get configmap cilium-config -n kube-system -o json": (0, json.dumps({"data": {}}), ""),
                          "kubectl get nodes -o json": (0, one_node, "")})
        self.assertEqual(self._status_of(p, "cilium-mtu"), "ok")
        self.assertIn("single-node", self._verdict_of(p, "cilium-mtu"))

    def test_cilium_pinned_is_ok(self) -> None:
        _, p = self._run()
        self.assertEqual(self._status_of(p, "cilium-mtu"), "ok")

    # ---- storage ----
    def _leftovers(self, statuses: dict[str, str]) -> dict[str, Any]:
        self.run_statuses = statuses
        ns = _jsonlist([{"metadata": {"name": n}} for n in ("airm", "e2e-ci100-testing", "e2e-ci200-aim-catalog", "e2e-apiserver-testing")])
        _, p = self._run({"kubectl get namespaces -o json": (0, ns, "")}, argv=["--mode", "e2e"])
        return next(c for c in p["checks"] if c["name"] == "finished-run-leftovers")

    def test_a_namespace_of_a_finished_run_gates_the_e2e_run(self) -> None:
        check = self._leftovers({"100": "completed", "200": "in_progress"})
        self.assertEqual(check["status"], "warn")
        self.assertIn("e2e-ci100-testing", check["verdict"])
        self.assertNotIn("e2e-ci200-aim-catalog", check["verdict"])

    def test_namespaces_of_runs_in_progress_do_not_gate(self) -> None:
        self.assertEqual(self._leftovers({"100": "in_progress", "200": "queued"})["status"], "ok")

    def test_runs_github_cannot_confirm_are_shown_but_not_judged(self) -> None:
        check = self._leftovers({})
        self.assertEqual(check["status"], "ok")
        self.assertIs(check.get("gating"), False)
        self.assertIn("e2e-ci100-testing", check["verdict"])

    def test_a_run_github_fails_to_answer_about_holds_the_e2e_run(self) -> None:
        check = self._leftovers({"100": "lookup-fails", "200": "in_progress"})
        self.assertEqual(check["status"], "inconclusive")
        self.assertIsNot(check.get("gating"), False)
        self.assertIn("e2e-ci100-testing", check["verdict"])
        self.assertIn("403", check["verdict"])

    def test_a_failed_lookup_raises_only_with_ci_credentials(self) -> None:
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        orig = ec._github_run_status
        os.environ.pop("GITHUB_REPOSITORY", None)
        os.environ.pop("GITHUB_TOKEN", None)
        self.assertIsNone(orig("100"))
        os.environ.update({"GITHUB_REPOSITORY": "owner/repo", "GITHUB_TOKEN": "t", "GITHUB_API_URL": "https://127.0.0.1:9"})
        with self.assertRaises(ec.RunLookupError):
            orig("100")

    def test_a_run_github_does_not_know_is_not_judged(self) -> None:
        # A 404 is another repository's run sharing the cluster, or one past retention: the repair
        # leaves it alone too, so gating on it would block every nightly with nothing to clear it.
        server, url = self._github_stub({"100": 404})
        with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY": "owner/repo", "GITHUB_TOKEN": "t", "GITHUB_API_URL": url}):
            self.assertIsNone(ec._github_run_status("100"))
        server.shutdown()

    def test_a_github_error_other_than_404_raises(self) -> None:
        server, url = self._github_stub({"100": 403})
        with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY": "owner/repo", "GITHUB_TOKEN": "t", "GITHUB_API_URL": url}):
            with self.assertRaises(ec.RunLookupError):
                ec._github_run_status("100")
        server.shutdown()

    def _github_stub(self, codes: dict[str, int]) -> tuple[Any, str]:
        import http.server

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 - http.server API
                code = codes.get(self.path.rsplit("/", 1)[1], 404)
                self.send_response(code)
                self.end_headers()
                self.wfile.write(b'{"message": "x"}')

            def log_message(self, *args: Any) -> None:
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        return server, f"http://127.0.0.1:{server.server_address[1]}"

    def test_unreadable_namespaces_are_inconclusive(self) -> None:
        self.run_statuses = {}
        _, p = self._run({"kubectl get namespaces -o json": (1, "", "forbidden")})
        self.assertEqual(self._status_of(p, "finished-run-leftovers"), "inconclusive")

    _LH_PODS = "kubectl get pods -n longhorn -o json"
    _LH_NODES = "kubectl get nodes.longhorn.io -n longhorn -o json"

    @staticmethod
    def _lh_pod(name: str, labels: dict[str, str], ready: bool = True, restarts: int = 0, waiting: str = "") -> dict[str, Any]:
        state = {"waiting": {"reason": waiting}} if waiting else {"running": {}}
        return {"metadata": {"name": name, "labels": labels},
                "status": {"conditions": [{"type": "Ready", "status": "True" if ready else "False"}],
                           "containerStatuses": [{"restartCount": restarts, "state": state}]}}

    def _lh_healthy(self) -> list[dict[str, Any]]:
        return [self._lh_pod("longhorn-manager-a", {"app": "longhorn-manager"}),
                self._lh_pod("instance-manager-a", {"longhorn.io/component": "instance-manager"}),
                self._lh_pod("longhorn-csi-plugin-a", {"app": "longhorn-csi-plugin"})]

    def _components(self, overrides: dict[str, Any], argv: list[str] | None = None) -> dict[str, Any]:
        _, p = self._run(overrides, argv=argv)
        return next(c for c in p["checks"] if c["name"] == "longhorn-components")

    def test_longhorn_components_ready_is_ok(self) -> None:
        self.assertEqual(self._components({})["status"], "ok")

    def test_a_csi_plugin_that_is_not_ready_is_reported(self) -> None:
        pods = self._lh_healthy()
        pods[2] = self._lh_pod("longhorn-csi-plugin-a", {"app": "longhorn-csi-plugin"}, ready=False)
        check = self._components({self._LH_PODS: (0, _jsonlist(pods), "")})
        self.assertEqual(check["status"], "warn")
        self.assertIn("longhorn-csi-plugin not Ready: longhorn-csi-plugin-a", check["verdict"])

    def test_a_missing_component_is_reported(self) -> None:
        check = self._components({self._LH_PODS: (0, _jsonlist(self._lh_healthy()[:2]), "")})
        self.assertEqual(check["status"], "warn")
        self.assertIn("no longhorn-csi-plugin pods", check["verdict"])

    def test_a_node_that_refuses_volumes_is_reported(self) -> None:
        node = {"metadata": {"name": "node-1"}, "spec": {"allowScheduling": True},
                "status": {"conditions": [{"type": "Ready", "status": "True"}, {"type": "Schedulable", "status": "False"}]}}
        check = self._components({self._LH_NODES: (0, _jsonlist([node]), "")})
        self.assertEqual(check["status"], "warn")
        self.assertIn("node-1", check["verdict"])

    def test_longhorn_node_conditions_keyed_by_type_are_read(self) -> None:
        # longhorn.io/v1beta1 keys the conditions by type; v1beta2 (Longhorn 1.8) lists them.
        def node(schedulable: str) -> dict[str, Any]:
            return {"metadata": {"name": "node-0"}, "spec": {"allowScheduling": True},
                    "status": {"conditions": {"Ready": {"status": "True"}, "Schedulable": {"status": schedulable}}}}
        self.assertEqual(self._components({self._LH_NODES: (0, _jsonlist([node("True")]), "")})["status"], "ok")
        self.assertEqual(self._components({self._LH_NODES: (0, _jsonlist([node("False")]), "")})["status"], "warn")

    def test_a_terminating_csi_plugin_is_not_counted_as_ready(self) -> None:
        pods = self._lh_healthy()
        pods.append(self._lh_pod("longhorn-csi-plugin-b", {"app": "longhorn-csi-plugin"}))
        pods[-1]["metadata"]["deletionTimestamp"] = "2026-11-12T17:00:00Z"
        check = self._components({self._LH_PODS: (0, _jsonlist(pods), "")})
        self.assertEqual(check["status"], "warn")
        self.assertIn("longhorn-csi-plugin-b", check["verdict"])

    def test_a_node_without_a_ready_csi_plugin_is_reported(self) -> None:
        ds = [{"metadata": {"name": "longhorn-manager"}, "status": {"desiredNumberScheduled": 4, "numberReady": 4}},
              {"metadata": {"name": "longhorn-csi-plugin"}, "status": {"desiredNumberScheduled": 4, "numberReady": 3}}]
        check = self._components({"kubectl get daemonsets -n longhorn -o json": (0, _jsonlist(ds), "")})
        self.assertEqual(check["status"], "warn")
        self.assertIn("longhorn-csi-plugin Ready on 3 of 4 node(s)", check["verdict"])

    def test_unreadable_longhorn_daemonsets_are_inconclusive(self) -> None:
        self.assertEqual(self._components({"kubectl get daemonsets -n longhorn -o json": (1, "", "forbidden")})["status"], "inconclusive")

    def _looping_share(self, namespace: str) -> dict[str, Any]:
        share = self._lh_pod("share-manager-pvc-x", {"longhorn.io/component": "share-manager", "longhorn.io/share-manager": "pvc-x"},
                             ready=False, restarts=12, waiting="CrashLoopBackOff")
        vols = [{"metadata": {"name": "pvc-x"}, "status": {"robustness": "unknown", "state": "detached", "kubernetesStatus": {"namespace": namespace}}}]
        return {self._LH_PODS: (0, _jsonlist([*self._lh_healthy(), share]), ""), "kubectl get volumes.longhorn.io -A -o json": (0, _jsonlist(vols), "")}

    def test_a_crash_looping_share_manager_in_the_e2e_footprint_gates(self) -> None:
        check = self._components(self._looping_share("e2e-ci1-aim-catalog"), argv=["--mode", "e2e"])
        self.assertEqual(check["status"], "warn")
        self.assertIn("share-manager pvc-x (e2e-ci1-aim-catalog) restarted 12 times", check["verdict"])

    def test_a_crash_looping_share_manager_elsewhere_is_informational_in_e2e_mode(self) -> None:
        check = self._components(self._looping_share("team-a"), argv=["--mode", "e2e"])
        self.assertEqual(check["status"], "ok")
        self.assertIn("not gating", check["verdict"])

    def test_unreadable_longhorn_pods_are_inconclusive(self) -> None:
        self.assertEqual(self._components({self._LH_PODS: (1, "", "forbidden")})["status"], "inconclusive")

    def test_without_longhorn_the_component_check_does_not_apply(self) -> None:
        check = self._components({"kubectl get crd volumes.longhorn.io": (1, "", "not found"),
                                  "kubectl get storageclass -o json": (0, _jsonlist([{"metadata": {"name": "lp"}, "provisioner": "rancher.io/local-path"}]), "")})
        self.assertEqual(check["status"], "ok")

    def test_longhorn_absent_with_only_local_path_storage_is_not_applicable(self) -> None:
        # Observed: no Longhorn CRD, every StorageClass served by rancher.io/local-path.
        classes = _jsonlist([{"metadata": {"name": n}, "provisioner": "rancher.io/local-path"} for n in ("default", "direct", "mlstorage", "multinode")])
        _, p = self._run({"kubectl get crd volumes.longhorn.io": (1, "", "not found"),
                          "kubectl get storageclass -o json": (0, classes, "")})
        self.assertEqual(self._status_of(p, "longhorn-health"), "ok")

    def test_longhorn_absent_with_network_storage_class_stays_inconclusive(self) -> None:
        classes = _jsonlist([{"metadata": {"name": "a"}, "provisioner": "rancher.io/local-path"},
                             {"metadata": {"name": "b"}, "provisioner": "kubernetes.io/nfs"}])
        _, p = self._run({"kubectl get crd volumes.longhorn.io": (1, "", "not found"),
                          "kubectl get storageclass -o json": (0, classes, "")})
        self.assertEqual(self._status_of(p, "longhorn-health"), "inconclusive")

    def test_longhorn_absent_with_lookalike_provisioner_stays_inconclusive(self) -> None:
        classes = _jsonlist([{"metadata": {"name": "n"}, "provisioner": "rancher.io/local-path-network"}])
        _, p = self._run({"kubectl get crd volumes.longhorn.io": (1, "", "not found"),
                          "kubectl get storageclass -o json": (0, classes, "")})
        self.assertEqual(self._status_of(p, "longhorn-health"), "inconclusive")

    def test_longhorn_absent_with_no_provisioner_class_stays_inconclusive(self) -> None:
        # no-provisioner only disables dynamic provisioning; static PVs behind it can be network volumes.
        classes = _jsonlist([{"metadata": {"name": "static"}, "provisioner": "kubernetes.io/no-provisioner"}])
        _, p = self._run({"kubectl get crd volumes.longhorn.io": (1, "", "not found"),
                          "kubectl get storageclass -o json": (0, classes, "")})
        self.assertEqual(self._status_of(p, "longhorn-health"), "inconclusive")

    def test_longhorn_absent_with_a_csi_storage_class_stays_inconclusive(self) -> None:
        _, p = self._run({"kubectl get crd volumes.longhorn.io": (1, "", "not found")})
        self.assertEqual(self._status_of(p, "longhorn-health"), "inconclusive")

    def test_unhealthy_longhorn_is_problem(self) -> None:
        code, p = self._run({"kubectl get volumes.longhorn.io -A -o json": (0, _jsonlist([{"metadata": {"name": "v-a"}, "status": {"robustness": "faulted", "state": "detached"}}]), "")})
        self.assertEqual(self._status_of(p, "longhorn-health"), "warn")
        self.assertEqual(code, 1)

    def _longhorn_run(self, reads: list[Any]) -> tuple[str, list[float], int]:
        """Run with successive volume reads; return (status, sleeps requested, reads consumed)."""
        calls = {"n": 0}

        def answer() -> tuple[int, str, str]:
            r = reads[min(calls["n"], len(reads) - 1)]
            calls["n"] += 1
            return r if isinstance(r, tuple) else (0, _jsonlist([r]), "")

        _, p = self._run({"kubectl get volumes.longhorn.io -A -o json": answer})
        self.last_verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "longhorn-health")
        return self._status_of(p, "longhorn-health"), self.sleeps, calls["n"]

    @staticmethod
    def _lh_vol(robustness: str, state: str) -> dict[str, Any]:
        return {"metadata": {"name": "v-t"}, "status": {"robustness": robustness, "state": state}}

    def test_attached_unknown_then_healthy_is_ok(self) -> None:
        status, sleeps, reads = self._longhorn_run([self._lh_vol("unknown", "attached"), self._lh_vol("healthy", "attached")])
        self.assertEqual((status, reads), ("ok", 2))
        self.assertEqual(len(sleeps), 1)

    def test_attached_unknown_twice_is_warn(self) -> None:
        status, sleeps, reads = self._longhorn_run([self._lh_vol("unknown", "attached")])
        self.assertEqual((status, len(sleeps), reads), ("warn", 1, 2))

    def test_faulted_warns_without_waiting(self) -> None:
        status, sleeps, reads = self._longhorn_run([self._lh_vol("faulted", "detached")])
        self.assertEqual((status, sleeps, reads), ("warn", [], 1))

    def test_degraded_and_blank_robustness_warn_without_waiting(self) -> None:
        for vol in (self._lh_vol("degraded", "attached"), self._lh_vol("", "attached")):
            status, sleeps, reads = self._longhorn_run([vol])
            self.assertEqual((status, sleeps, reads), ("warn", [], 1))

    def test_longhorn_recheck_wait_is_bounded(self) -> None:
        _, sleeps, reads = self._longhorn_run([self._lh_vol("unknown", "attached")])
        self.assertEqual(reads, 2)
        self.assertEqual(len(sleeps), 1)
        self.assertLessEqual(sleeps[0], 60)

    def test_failed_second_read_is_warn(self) -> None:
        reads = [self._lh_vol("unknown", "attached"), (1, "", "boom")]
        status, sleeps, consumed = self._longhorn_run(reads)
        self.assertEqual((status, len(sleeps), consumed), ("warn", 1, 2))
        self.assertIn("re-read failed", self.last_verdict)

    def test_unknown_then_healthy_detached_is_ok(self) -> None:
        status, _, _ = self._longhorn_run([self._lh_vol("unknown", "attached"), self._lh_vol("healthy", "detached")])
        self.assertEqual(status, "ok")

    def test_unknown_then_another_bad_state_still_warns(self) -> None:
        for robustness, state in (("faulted", "attached"), ("degraded", "attached"), ("", "attached"), ("faulted", "detached")):
            status, _, reads = self._longhorn_run([self._lh_vol("unknown", "attached"), self._lh_vol(robustness, state)])
            self.assertEqual((status, reads), ("warn", 2), (robustness, state))
            self.assertIn(f"v-t({robustness or 'unknown'}/{state})", self.last_verdict)

    def test_recheck_seconds_override_is_clamped_and_never_raises(self) -> None:
        cases = {"0": 0.0, "5": 5.0, "3600": 60.0, "-5": 0.0, "abc": 60.0, "": 60.0, "nan": 60.0, "inf": 60.0, "-inf": 60.0}
        for raw, expected in cases.items():
            with mock.patch.dict(os.environ, {"ENVIRONMENT_CHECK_LONGHORN_RECHECK_SECONDS": raw}):
                self.assertEqual(ec._longhorn_recheck_seconds(), expected, raw)

    def _lh_named(self, name: str, robustness: str, state: str, ns: str = "demo") -> dict[str, Any]:
        return {"metadata": {"name": name}, "status": {"robustness": robustness, "state": state, "kubernetesStatus": {"namespace": ns}}}

    def _longhorn_multi(self, reads: list[list[dict[str, Any]]], argv: list[str] | None = None) -> tuple[dict[str, Any], int]:
        calls = {"n": 0}

        def answer() -> tuple[int, str, str]:
            r = reads[min(calls["n"], len(reads) - 1)]
            calls["n"] += 1
            return 0, _jsonlist(r), ""

        _, p = self._run({"kubectl get volumes.longhorn.io -A -o json": answer}, argv=argv)
        return next(c for c in p["checks"] if c["name"] == "longhorn-health"), calls["n"]

    def test_volume_that_turns_bad_only_in_the_second_read_warns(self) -> None:
        for robustness in ("faulted", "degraded", ""):
            check, reads = self._longhorn_multi([
                [self._lh_named("a", "unknown", "attached")],
                [self._lh_named("a", "healthy", "attached"), self._lh_named("new", robustness, "attached")],
            ])
            self.assertEqual((check["status"], reads), ("warn", 2), robustness)
            self.assertIn(f"new({robustness or 'unknown'}/attached)", check["verdict"])
            self.assertNotIn("a(", check["verdict"])

    def test_each_transition_to_another_bad_state_warns_with_the_second_read_state(self) -> None:
        for robustness in ("faulted", "degraded", ""):
            check, _ = self._longhorn_multi([[self._lh_named("a", "unknown", "attached")], [self._lh_named("a", robustness, "attached")]])
            self.assertEqual(check["status"], "warn", robustness)
            self.assertIn(f"a({robustness or 'unknown'}/attached)", check["verdict"])

    def test_two_settling_volumes_one_clears_one_stays_bad(self) -> None:
        check, reads = self._longhorn_multi([
            [self._lh_named("a", "unknown", "attached"), self._lh_named("b", "unknown", "attached")],
            [self._lh_named("a", "healthy", "attached"), self._lh_named("b", "unknown", "attached")],
        ])
        self.assertEqual((check["status"], reads), ("warn", 2))
        self.assertIn("b(unknown/attached)", check["verdict"])
        self.assertNotIn("a(", check["verdict"])

    def test_settling_volume_that_disappears_clears(self) -> None:
        check, _ = self._longhorn_multi([
            [self._lh_named("a", "unknown", "attached"), self._lh_named("b", "healthy", "attached")],
            [self._lh_named("b", "healthy", "attached")],
        ])
        self.assertEqual(check["status"], "ok")

    def test_settling_volume_beside_an_already_bad_volume_gets_no_wait(self) -> None:
        check, reads = self._longhorn_multi([[self._lh_named("a", "unknown", "attached"), self._lh_named("b", "faulted", "attached")]])
        self.assertEqual((check["status"], reads, self.sleeps), ("warn", 1, []))
        self.assertIn("a(unknown/attached)", check["verdict"])

    def test_null_robustness_and_state_render_as_unknown(self) -> None:
        vol = {"metadata": {"name": "n"}, "status": {"robustness": None, "state": None}}
        check, _ = self._longhorn_multi([[vol]])
        self.assertEqual(check["status"], "warn")
        self.assertIn("n(unknown/unknown)", check["verdict"])
        self.assertNotIn("None", check["verdict"])

    def test_recheck_recomputes_outside_scope_note_in_e2e_mode(self) -> None:
        check, reads_used = self._longhorn_multi([
            [self._lh_named("a", "unknown", "attached", "e2e-apiserver-testing")],
            [self._lh_named("a", "healthy", "attached", "e2e-apiserver-testing"), self._lh_named("o", "unknown", "attached", "demo")],
        ], argv=["--mode", "e2e"])
        self.assertEqual((check["status"], reads_used), ("ok", 2))
        self.assertIn("o(unknown/attached)", check["verdict"])
        self.assertIn("outside the E2E namespaces", check["verdict"])

    def test_blank_robustness_longhorn_still_flagged(self) -> None:
        _, p = self._run({"kubectl get volumes.longhorn.io -A -o json": (0, _jsonlist([{"metadata": {"name": "v-b"}, "status": {"robustness": "", "state": "attached"}}]), "")})
        self.assertEqual(self._status_of(p, "longhorn-health"), "warn")

    def test_unreadable_storageclass_is_inconclusive(self) -> None:
        _, p = self._run({"kubectl get storageclass -o json": (1, "", "forbidden")})
        self.assertEqual(self._status_of(p, "storage-provisioner"), "inconclusive")

    def test_storageclass_provisioner_not_registered_is_problem(self) -> None:
        # A StorageClass whose CSI provisioner is not a registered CSIDriver must WARN even if an
        # unrelated CSI pod is Ready (the false-pass this correlation closes).
        _, p = self._run({"kubectl get storageclass -o json": (0, _jsonlist([{"metadata": {"name": "sc-x"}, "provisioner": "absent.csi.driver"}]), "")})
        self.assertEqual(self._status_of(p, "storage-provisioner"), "warn")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "storage-provisioner")
        self.assertIn("absent.csi.driver", verdict)

    def test_csidrivers_unreadable_is_inconclusive(self) -> None:
        _, p = self._run({"kubectl get csidrivers.storage.k8s.io -o json": (1, "", "Error from server (Forbidden)")})
        self.assertEqual(self._status_of(p, "storage-provisioner"), "inconclusive")

    def test_provisioner_node_plugin_not_registered_is_problem(self) -> None:
        # The provisioner is a registered CSIDriver but its node plugin is on no CSINode (not live);
        # an unrelated Ready CSI pod must not cover for it.
        _, p = self._run({"kubectl get csinodes.storage.k8s.io -o json": (0, _jsonlist([{"metadata": {"name": "node-0"}, "spec": {"drivers": [{"name": "some.other.driver"}]}}]), "")})
        self.assertEqual(self._status_of(p, "storage-provisioner"), "warn")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "storage-provisioner")
        self.assertIn("node plugin", verdict)

    def test_csinodes_unreadable_is_inconclusive(self) -> None:
        _, p = self._run({"kubectl get csinodes.storage.k8s.io -o json": (1, "", "Error from server (Forbidden)")})
        self.assertEqual(self._status_of(p, "storage-provisioner"), "inconclusive")

    def test_unrelated_ready_csi_pod_does_not_false_pass(self) -> None:
        # A registered driver whose node plugin is NOT on any node, with only an unrelated Ready CSI
        # pod present, must not return OK — liveness must come from the StorageClass's own driver.
        _, p = self._run({
            "kubectl get storageclass -o json": (0, _jsonlist([{"metadata": {"name": "sc-x"}, "provisioner": "driver.longhorn.io"}]), ""),
            "kubectl get csidrivers.storage.k8s.io -o json": (0, _jsonlist([{"metadata": {"name": "driver.longhorn.io"}}]), ""),
            "kubectl get csinodes.storage.k8s.io -o json": (0, _jsonlist([{"metadata": {"name": "node-0"}, "spec": {"drivers": [{"name": "unrelated.csi.driver"}]}}]), ""),
        })
        self.assertEqual(self._status_of(p, "storage-provisioner"), "warn")

    def test_provisioner_controller_lease_stale_is_problem(self) -> None:
        # Node plugin registered, but the controller's leader lease has not been renewed (not live)
        # -> CreateVolume won't run -> WARN.
        _, p = self._run({"kubectl get leases.coordination.k8s.io -A -o json": (0, _jsonlist([{"metadata": {"name": "external-provisioner-leader-csi-example-com", "namespace": "kube-system"}, "spec": {"renewTime": _ts_ago(3600)}}]), "")})
        self.assertEqual(self._status_of(p, "storage-provisioner"), "warn")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "storage-provisioner")
        self.assertIn("controller", verdict)

    def test_provisioner_controller_no_lease_is_inconclusive(self) -> None:
        # No leader lease for the provisioner -> controller liveness cannot be established -> not OK.
        _, p = self._run({"kubectl get leases.coordination.k8s.io -A -o json": (0, _jsonlist([{"metadata": {"name": "unrelated-lease", "namespace": "kube-system"}, "spec": {"renewTime": _ts_ago(5)}}]), "")})
        self.assertEqual(self._status_of(p, "storage-provisioner"), "inconclusive")

    def test_provisioner_leases_unreadable_is_inconclusive(self) -> None:
        _, p = self._run({"kubectl get leases.coordination.k8s.io -A -o json": (1, "", "Error from server (Forbidden)")})
        self.assertEqual(self._status_of(p, "storage-provisioner"), "inconclusive")

    def test_other_sidecar_lease_not_mistaken_for_provisioner(self) -> None:
        # Only the external-attacher/resizer leases are fresh (no external-provisioner lease). A
        # fresh attacher lease must NOT vouch that the CreateVolume controller is live -> not OK.
        _, p = self._run({"kubectl get leases.coordination.k8s.io -A -o json": (0, _jsonlist([
            {"metadata": {"name": "external-attacher-leader-csi-example-com", "namespace": "kube-system"}, "spec": {"renewTime": _ts_ago(5)}},
            {"metadata": {"name": "external-resizer-csi-example-com", "namespace": "kube-system"}, "spec": {"renewTime": _ts_ago(5)}},
        ]), "")})
        self.assertEqual(self._status_of(p, "storage-provisioner"), "inconclusive")

    def test_bare_driver_name_provisioner_lease_is_accepted(self) -> None:
        # Some drivers (e.g. Longhorn) name the external-provisioner lease with the bare driver name.
        _, p = self._run({"kubectl get leases.coordination.k8s.io -A -o json": (0, _jsonlist([
            {"metadata": {"name": "external-attacher-leader-csi-example-com", "namespace": "kube-system"}, "spec": {"renewTime": _ts_ago(5)}},
            {"metadata": {"name": "csi-example-com", "namespace": "kube-system"}, "spec": {"renewTime": _ts_ago(5)}},
        ]), "")})
        self.assertEqual(self._status_of(p, "storage-provisioner"), "ok")

    def test_duplicate_lease_names_across_namespaces_do_not_mask_liveness(self) -> None:
        # Leases are namespaced: a stale same-named lease in another namespace must not overwrite
        # the fresh provisioner lease and make the controller look dead.
        _, p = self._run({"kubectl get leases.coordination.k8s.io -A -o json": (0, _jsonlist([
            {"metadata": {"name": "external-provisioner-leader-csi-example-com", "namespace": "other-ns"}, "spec": {"renewTime": _ts_ago(9999)}},
            {"metadata": {"name": "external-provisioner-leader-csi-example-com", "namespace": "kube-system"}, "spec": {"renewTime": _ts_ago(5)}},
        ]), "")})
        self.assertEqual(self._status_of(p, "storage-provisioner"), "ok")

    def test_non_csi_provisioner_not_flagged(self) -> None:
        # An in-tree / non-CSI provisioner has no CSIDriver object and must not be flagged unbacked.
        _, p = self._run({"kubectl get storageclass -o json": (0, _jsonlist([{"metadata": {"name": "local"}, "provisioner": "kubernetes.io/no-provisioner"}]), "")})
        self.assertEqual(self._status_of(p, "storage-provisioner"), "ok")

    def test_stuck_pod_is_surfaced(self) -> None:
        # A Pending pod counts only with storage evidence: a scheduling condition pointing at a PVC.
        _, p = self._run({"kubectl get pods -A --field-selector=status.phase=Pending -o json": (0, _jsonlist([{"metadata": {"namespace": "proj", "name": "train-0"}, "status": {"conditions": [{"type": "PodScheduled", "status": "False", "message": "pod has unbound immediate PersistentVolumeClaims"}]}}]), "")})
        self.assertEqual(self._status_of(p, "stuck-storage-pods"), "warn")

    def test_pending_pod_without_storage_evidence_not_flagged(self) -> None:
        # A pod Pending for a non-storage reason (insufficient CPU) is not a storage problem.
        _, p = self._run({"kubectl get pods -A --field-selector=status.phase=Pending -o json": (0, _jsonlist([{"metadata": {"namespace": "proj", "name": "train-0"}, "status": {"conditions": [{"type": "PodScheduled", "status": "False", "message": "0/3 nodes are available: 3 Insufficient cpu"}]}}]), "")})
        self.assertEqual(self._status_of(p, "stuck-storage-pods"), "ok")

    def test_failed_mount_event_is_storage_evidence(self) -> None:
        pod = {"metadata": {"namespace": "proj", "name": "train-0"}, "status": {"phase": "ContainerCreating"}}
        _, p = self._run({
            "kubectl get events -A --field-selector reason=FailedMount -o json": (0, _jsonlist([{"involvedObject": {"namespace": "proj", "name": "train-0"}}]), ""),
            "kubectl get pods -A -o json": (0, _jsonlist([pod]), ""),
        })
        self.assertEqual(self._status_of(p, "stuck-storage-pods"), "warn")

    def _finished_pod_case(self, owner: dict[str, Any] | None, job_conditions: list[dict[str, str]] | None) -> str:
        name = "hf---meta-models-muse-glimmer-30b-5f196fe-adapter-reap-5f3fvrbr"
        ns = "e2e-apiserver-testing"
        meta: dict[str, Any] = {"namespace": ns, "name": name}
        if owner:
            meta["ownerReferences"] = [owner]
        overrides: dict[str, Any] = {
            "kubectl get events -A --field-selector reason=FailedMount -o json": (0, _jsonlist([{"involvedObject": {"namespace": ns, "name": name}}]), ""),
            "kubectl get pods -A -o json": (0, _jsonlist([{"metadata": meta, "status": {"phase": "Succeeded"}}]), ""),
        }
        if job_conditions is not None:
            overrides["kubectl get jobs -A -o json"] = (0, _jsonlist([{"metadata": {"namespace": ns, "name": "reap-job"}, "status": {"conditions": job_conditions}}]), "")
        _, p = self._run(overrides)
        return self._status_of(p, "stuck-storage-pods")

    def test_failed_mount_event_of_a_pod_of_a_complete_job_is_not_stuck_storage(self) -> None:
        # An operator adapter-reap pod retried a mount, then ran to completion (Job Complete 1/1).
        status = self._finished_pod_case({"kind": "Job", "name": "reap-job"}, [{"type": "Complete", "status": "True"}])
        self.assertEqual(status, "ok")

    def test_failed_mount_event_of_an_ownerless_succeeded_pod_is_still_stuck(self) -> None:
        self.assertEqual(self._finished_pod_case(None, None), "warn")

    def test_failed_mount_event_of_a_succeeded_pod_of_a_job_not_complete_is_still_stuck(self) -> None:
        self.assertEqual(self._finished_pod_case({"kind": "Job", "name": "reap-job"}, [{"type": "Failed", "status": "True"}]), "warn")

    def test_failed_mount_event_of_a_succeeded_pod_owned_by_a_non_job_is_still_stuck(self) -> None:
        self.assertEqual(self._finished_pod_case({"kind": "ReplicaSet", "name": "reap-job"}, [{"type": "Complete", "status": "True"}]), "warn")

    def test_unreadable_succeeded_pods_are_inconclusive_not_silent(self) -> None:
        _, p = self._run({"kubectl get pods -A -o json": (1, "", "Error from server (Forbidden)")})
        self.assertEqual(self._status_of(p, "stuck-storage-pods"), "inconclusive")

    def test_failed_mount_event_of_a_pod_that_no_longer_exists_is_not_stuck_storage(self) -> None:
        # Only a pod that exists can be stuck: the operator deletes its adapter-reap pods and the
        # FailedMount event outlives them.
        event = {"involvedObject": {"namespace": "e2e-apiserver-testing", "name": "adapter-reap-gone"}}
        _, p = self._run({"kubectl get events -A --field-selector reason=FailedMount -o json": (0, _jsonlist([event]), "")})
        self.assertEqual(self._status_of(p, "stuck-storage-pods"), "ok")

    def test_pod_created_after_the_events_were_read_is_not_mistaken_for_a_deleted_one(self) -> None:
        # The pod list must be read AFTER the FailedMount events: a pod created (and failing to
        # mount) between the two reads would otherwise be absent from the list and dropped.
        events_read = []
        event = {"involvedObject": {"namespace": "proj", "name": "train-0"}}
        pod = {"metadata": {"namespace": "proj", "name": "train-0"}, "status": {"phase": "ContainerCreating"}}

        def events() -> tuple[int, str, str]:
            events_read.append(True)
            return 0, _jsonlist([event]), ""

        def pods() -> tuple[int, str, str]:
            return 0, _jsonlist([pod] if events_read else []), ""

        _, p = self._run({
            "kubectl get events -A --field-selector reason=FailedMount -o json": events,
            "kubectl get pods -A -o json": pods,
        })
        self.assertEqual(self._status_of(p, "stuck-storage-pods"), "warn")

    def _same_name_pod_case(self, event_uid: str | None, pod_uid: str | None) -> str:
        event = {"involvedObject": {"namespace": "proj", "name": "db-0", **({"uid": event_uid} if event_uid else {})}}
        meta = {"namespace": "proj", "name": "db-0", **({"uid": pod_uid} if pod_uid else {})}
        _, p = self._run({
            "kubectl get events -A --field-selector reason=FailedMount -o json": (0, _jsonlist([event]), ""),
            "kubectl get pods -A -o json": (0, _jsonlist([{"metadata": meta, "status": {"phase": "Running"}}]), ""),
        })
        return self._status_of(p, "stuck-storage-pods")

    def test_failed_mount_of_a_deleted_pod_is_not_blamed_on_its_same_name_replacement(self) -> None:
        # A StatefulSet pod keeps its name: the event of the deleted pod (uid A) is not the live pod's (uid B).
        self.assertEqual(self._same_name_pod_case("uid-a", "uid-b"), "ok")

    def test_failed_mount_event_with_the_live_pods_uid_still_warns(self) -> None:
        self.assertEqual(self._same_name_pod_case("uid-a", "uid-a"), "warn")

    def test_a_uid_less_event_keeps_name_matching_beside_an_event_with_a_uid(self) -> None:
        # Live proj/db-0 is uid B; one retained event names uid A, another carries no uid at all.
        events = [
            {"involvedObject": {"namespace": "proj", "name": "db-0", "uid": "uid-a"}},
            {"involvedObject": {"namespace": "proj", "name": "db-0"}},
        ]
        pod = {"metadata": {"namespace": "proj", "name": "db-0", "uid": "uid-b"}, "status": {"phase": "Running"}}
        _, p = self._run({
            "kubectl get events -A --field-selector reason=FailedMount -o json": (0, _jsonlist(events), ""),
            "kubectl get pods -A -o json": (0, _jsonlist([pod]), ""),
        })
        self.assertEqual(self._status_of(p, "stuck-storage-pods"), "warn")

    def test_failed_mount_event_without_a_uid_falls_back_to_the_name(self) -> None:
        self.assertEqual(self._same_name_pod_case(None, "uid-b"), "warn")

    def test_failed_mount_event_of_a_running_pod_is_still_stuck(self) -> None:
        event = {"involvedObject": {"namespace": "proj", "name": "train-0"}}
        pod = {"metadata": {"namespace": "proj", "name": "train-0"}, "status": {"phase": "Running"}}
        _, p = self._run({
            "kubectl get events -A --field-selector reason=FailedMount -o json": (0, _jsonlist([event]), ""),
            "kubectl get pods -A -o json": (0, _jsonlist([pod]), ""),
        })
        self.assertEqual(self._status_of(p, "stuck-storage-pods"), "warn")

    def test_deadline_exceeded_job_is_model_download_evidence(self) -> None:
        _, p = self._run({"kubectl get jobs -A -o json": (0, _jsonlist([{
            "metadata": {"namespace": "proj", "name": "model-download"},
            "status": {"conditions": [{"type": "Failed", "status": "True", "reason": "DeadlineExceeded"}]},
        }]), "")})
        self.assertEqual(self._status_of(p, "stuck-storage-pods"), "warn")
        result = next(c for c in p["checks"] if c["name"] == "stuck-storage-pods")
        self.assertIn("model-download", result["verdict"])
        self.assertIn("cilium-mtu", result["recommendation"])

    def test_deadline_exceeded_event_is_model_download_evidence(self) -> None:
        _, p = self._run({
            "kubectl get events -A --field-selector reason=DeadlineExceeded -o json": (
                0, _jsonlist([{"involvedObject": {"namespace": "proj", "name": "model-download-abc"}}]), "",
            ),
        })
        self.assertEqual(self._status_of(p, "stuck-storage-pods"), "warn")

    def test_unrelated_deadline_exceeded_job_is_not_flagged(self) -> None:
        # A DeadlineExceeded on an unrelated maintenance Job must not be read as a stalled model
        # download; only work owned by the download path counts.
        _, p = self._run({"kubectl get jobs -A -o json": (0, _jsonlist([{
            "metadata": {"namespace": "maintenance", "name": "database-backup"},
            "status": {"conditions": [{"type": "Failed", "status": "True", "reason": "DeadlineExceeded"}]},
        }]), "")})
        self.assertEqual(self._status_of(p, "stuck-storage-pods"), "ok")

    def test_model_download_job_identified_by_label(self) -> None:
        _, p = self._run({"kubectl get jobs -A -o json": (0, _jsonlist([{
            "metadata": {"namespace": "proj", "name": "job-xyz", "labels": {"app": "model-downloader"}},
            "status": {"conditions": [{"type": "Failed", "status": "True", "reason": "DeadlineExceeded"}]},
        }]), "")})
        self.assertEqual(self._status_of(p, "stuck-storage-pods"), "warn")

    def test_unreadable_jobs_are_inconclusive_not_silent(self) -> None:
        _, p = self._run({"kubectl get jobs -A -o json": (1, "", "Error from server (Forbidden)")})
        self.assertEqual(self._status_of(p, "stuck-storage-pods"), "inconclusive")

    # ---- gpu metrics (anti-silence core) ----
    def test_running_but_failing_exporter_caught(self) -> None:
        _, p = self._run({"kubectl logs -n kube-amd-gpu exp-0 --tail=200": (0, "k8s.go:191 dial tcp 10.243.0.1:443: i/o timeout", "")})
        self.assertEqual(self._status_of(p, "gpu-metrics"), "warn")

    def test_failing_non_first_exporter_pod_caught(self) -> None:
        _, p = self._run({
            "kubectl get pods -A -l app.kubernetes.io/name in (metrics-exporter,device-metrics-exporter) -o json": (0, _jsonlist([
                {"metadata": {"namespace": "kube-amd-gpu", "name": "exp-0"}},
                {"metadata": {"namespace": "kube-amd-gpu", "name": "exp-1"}},
            ]), ""),
            "kubectl logs -n kube-amd-gpu exp-1 --tail=200": (0, "dial tcp 10.243.0.1:443: i/o timeout", ""),
        })
        self.assertEqual(self._status_of(p, "gpu-metrics"), "warn")

    def test_unreadable_collector_logs_inconclusive(self) -> None:
        _, p = self._run({"kubectl logs -n otel-lgtm-stack otel-0 --tail=200": (1, "", "forbidden")})
        self.assertEqual(self._status_of(p, "gpu-metrics"), "inconclusive")

    def test_operator_named_collectors_are_all_found_and_checked(self) -> None:
        # Observed names: the operator suffixes each collector with its CR name, so no pod is called otel-collector.
        names = ["otel-collector-metrics-airm-collector-855d85bdcb-p9x57", "otel-collector-metrics-k8s-collector-6f97855cb-tlrvm"]
        _, ok = self._run({"kubectl get pods -n otel-lgtm-stack -l app.kubernetes.io/component=opentelemetry-collector -o json": (0, _jsonlist([{"metadata": {"name": n}} for n in names]), ""),
                           **{f"kubectl logs -n otel-lgtm-stack {n} --tail=200": (0, "ok", "") for n in names}})
        self.assertEqual(self._status_of(ok, "gpu-metrics"), "ok")
        _, bad = self._run({"kubectl get pods -n otel-lgtm-stack -l app.kubernetes.io/component=opentelemetry-collector -o json": (0, _jsonlist([{"metadata": {"name": n}} for n in names]), ""),
                            f"kubectl logs -n otel-lgtm-stack {names[1]} --tail=200": (0, self._SCRAPE_FAIL % ("10.242.0.197", "gpu-metrics-exporter"), ""),
                            f"kubectl logs -n otel-lgtm-stack {names[0]} --tail=200": (0, "ok", "")})
        self.assertEqual(self._status_of(bad, "gpu-metrics"), "warn")

    def test_absent_collector_inconclusive(self) -> None:
        _, p = self._run({"kubectl get pods -n otel-lgtm-stack -l app.kubernetes.io/component=opentelemetry-collector -o json": (0, _jsonlist([]), "")})
        self.assertEqual(self._status_of(p, "gpu-metrics"), "inconclusive")

    def test_failed_to_watch_signature_reported_verbatim(self) -> None:
        # The verdict must name the matched log signature, not hard-code "i/o timeout".
        _, p = self._run({"kubectl logs -n kube-amd-gpu exp-0 --tail=200": (0, "reflector.go: Failed to watch *v1.Node", "")})
        self.assertEqual(self._status_of(p, "gpu-metrics"), "warn")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "gpu-metrics")
        self.assertIn("Failed to watch", verdict)

    def test_gpu_metrics_confirmed_via_backend_is_ok(self) -> None:
        # A positive count of current GPU series with non-blank workload_id proves delivery -> OK.
        _, p = self._run()
        self.assertEqual(self._status_of(p, "gpu-metrics"), "ok")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "gpu-metrics")
        self.assertIn("non-blank workload_id", verdict)

    def test_gpu_metrics_empty_backend_series_is_problem(self) -> None:
        # Exporter + collector present, no failure signature, but the backend has no GPU series ->
        # the pipeline is not delivering -> WARN.
        _, p = self._run({"get --raw": (0, json.dumps({"status": "success", "data": {"resultType": "vector", "result": []}}), "")})
        self.assertEqual(self._status_of(p, "gpu-metrics"), "warn")

    def test_gpu_metrics_zero_count_vector_is_problem(self) -> None:
        # A vector whose count value is "0" must NOT pass — no series with a non-blank workload_id.
        _, p = self._run({"get --raw": (0, json.dumps({"status": "success", "data": {"resultType": "vector", "result": [{"metric": {}, "value": [1735000000, "0"]}]}}), "")})
        self.assertEqual(self._status_of(p, "gpu-metrics"), "warn")

    def test_gpu_metrics_scalar_zero_is_problem(self) -> None:
        # A Prometheus scalar zero must NOT pass while a GPU workload is active.
        _, p = self._run({"get --raw": (0, json.dumps({"status": "success", "data": {"resultType": "scalar", "result": [1735000000, "0"]}}), "")})
        self.assertEqual(self._status_of(p, "gpu-metrics"), "warn")

    def test_gpu_metrics_zero_series_on_idle_cluster_is_ok(self) -> None:
        _, p = self._run({
            "get --raw": (0, json.dumps({"status": "success", "data": {"resultType": "vector", "result": []}}), ""),
            "kubectl get pods -A --field-selector=status.phase=Running -o json": (0, _jsonlist([]), ""),
        })
        self.assertEqual(self._status_of(p, "gpu-metrics"), "ok")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "gpu-metrics")
        self.assertIn("no active GPU workload", verdict)

    def test_gpu_metrics_zero_series_with_unreadable_workloads_is_inconclusive(self) -> None:
        _, p = self._run({
            "get --raw": (0, json.dumps({"status": "success", "data": {"resultType": "vector", "result": []}}), ""),
            "kubectl get pods -A --field-selector=status.phase=Running -o json": (1, "", "forbidden"),
        })
        self.assertEqual(self._status_of(p, "gpu-metrics"), "inconclusive")

    def test_gpu_metrics_backend_undiscoverable_is_inconclusive(self) -> None:
        # No backend service and none configured -> cannot positively confirm -> INCONCLUSIVE.
        _, p = self._run({"kubectl get svc -A -o json": (0, _jsonlist([]), "")})
        self.assertEqual(self._status_of(p, "gpu-metrics"), "inconclusive")

    def test_gpu_metrics_backend_query_error_is_inconclusive(self) -> None:
        _, p = self._run({"get --raw": (1, "", "error")})
        self.assertEqual(self._status_of(p, "gpu-metrics"), "inconclusive")

    def test_metrics_backend_flag_used(self) -> None:
        # --metrics-backend overrides discovery; the check queries the given target.
        _, p = self._run(argv=["--metrics-backend", "mon/prom:9090"])
        self.assertEqual(self._status_of(p, "gpu-metrics"), "ok")

    _SCRAPE_FAIL = "2026-10-15T14:43:49.191Z\twarn\tinternal/transaction.go:128\tFailed to scrape Prometheus endpoint\t{\"kind\": \"receiver\", \"target_labels\": \"{__name__=\\\"up\\\", instance=\\\"%s:8080\\\", job=\\\"%s\\\"}\"}"

    def test_otel_scrape_failure_is_problem(self) -> None:
        log = self._SCRAPE_FAIL % ("10.242.0.197", "gpu-metrics-exporter")
        _, p = self._run({"kubectl logs -n otel-lgtm-stack otel-0 --tail=200": (0, log, "")})
        self.assertEqual(self._status_of(p, "gpu-metrics"), "warn")

    def test_otel_scrape_failure_of_ipv6_exporter_is_problem(self) -> None:
        # Prometheus targets bracket IPv6 hosts; the pod status stores the bare address.
        log = self._SCRAPE_FAIL.replace('instance=\\"%s:8080', 'instance=\\"[%s]:8080') % ("2001:db8::10", "gpu-metrics-exporter")
        exporters = _jsonlist([{"metadata": {"namespace": "gpu-system", "name": "exporter-example"}, "status": {"podIP": "2001:db8::10"}}])
        _, p = self._run({
            "kubectl get pods -A -l app.kubernetes.io/name in (metrics-exporter,device-metrics-exporter) -o json": (0, exporters, ""),
            "kubectl logs -n gpu-system exporter-example --tail=200": (0, "exporting metrics", ""),
            "kubectl logs -n otel-lgtm-stack otel-0 --tail=200": (0, log, ""),
        })
        self.assertEqual(self._status_of(p, "gpu-metrics"), "warn")

    def test_scrape_failure_of_ipv6_target_sharing_the_exporter_prefix_is_not_a_gpu_pipeline_problem(self) -> None:
        log = self._SCRAPE_FAIL.replace('instance=\\"%s:8080', 'instance=\\"[%s]:8080') % ("2001:db8::10:99", "airm-custom-metrics")
        exporters = _jsonlist([{"metadata": {"namespace": "gpu-system", "name": "exporter-example"}, "status": {"podIP": "2001:db8::10"}}])
        _, p = self._run({
            "kubectl get pods -A -l app.kubernetes.io/name in (metrics-exporter,device-metrics-exporter) -o json": (0, exporters, ""),
            "kubectl logs -n gpu-system exporter-example --tail=200": (0, "exporting metrics", ""),
            "kubectl logs -n otel-lgtm-stack otel-0 --tail=200": (0, log, ""),
        })
        self.assertEqual(self._status_of(p, "gpu-metrics"), "ok")

    def test_otel_scrape_failure_of_secondary_dual_stack_address_is_problem(self) -> None:
        log = self._SCRAPE_FAIL.replace('instance=\\"%s:8080', 'instance=\\"[%s]:8080') % ("2001:db8::10", "gpu-metrics-exporter")
        exporters = _jsonlist([{"metadata": {"namespace": "gpu-system", "name": "exporter-example"},
                                "status": {"podIP": "10.0.0.10", "podIPs": [{"ip": "10.0.0.10"}, {"ip": "2001:db8::10"}]}}])
        _, p = self._run({
            "kubectl get pods -A -l app.kubernetes.io/name in (metrics-exporter,device-metrics-exporter) -o json": (0, exporters, ""),
            "kubectl logs -n gpu-system exporter-example --tail=200": (0, "exporting metrics", ""),
            "kubectl logs -n otel-lgtm-stack otel-0 --tail=200": (0, log, ""),
        })
        self.assertEqual(self._status_of(p, "gpu-metrics"), "warn")

    def _service_scrape(self, host: str) -> str:
        exporters = _jsonlist([{"metadata": {"namespace": "kube-amd-gpu", "name": "exporter-example", "labels": {"app": "exporter"}}, "status": {"podIP": "10.0.0.10"}}])
        svcs = _jsonlist([
            {"metadata": {"namespace": "otel-lgtm-stack", "name": "lgtm-stack"}, "spec": {"ports": [{"port": 9090}]}},
            {"metadata": {"namespace": "kube-amd-gpu", "name": "exporter-svc"}, "spec": {"clusterIP": "10.96.0.50", "selector": {"app": "exporter"}}},
            {"metadata": {"namespace": "other", "name": "unrelated-svc"}, "spec": {"clusterIP": "10.96.0.77", "selector": {"app": "other"}}},
        ])
        log = self._SCRAPE_FAIL % (host, "gpu-metrics-exporter")
        _, p = self._run({
            "kubectl get pods -A -l app.kubernetes.io/name in (metrics-exporter,device-metrics-exporter) -o json": (0, exporters, ""),
            "kubectl logs -n kube-amd-gpu exporter-example --tail=200": (0, "exporting metrics", ""),
            "kubectl get svc -A -o json": (0, svcs, ""),
            "kubectl logs -n otel-lgtm-stack otel-0 --tail=200": (0, log, ""),
        })
        return self._status_of(p, "gpu-metrics")

    def _port_scrape(self, host: str, port: int) -> str:
        exporters = _jsonlist([{"metadata": {"namespace": "kube-amd-gpu", "name": "exporter-example", "labels": {"app": "exporter"}},
                                "spec": {"containers": [{"ports": [{"containerPort": 5000}]}]}, "status": {"podIP": "192.0.2.10"}}])
        svcs = _jsonlist([
            {"metadata": {"namespace": "otel-lgtm-stack", "name": "lgtm-stack"}, "spec": {"ports": [{"port": 9090}]}},
            {"metadata": {"namespace": "kube-amd-gpu", "name": "exporter-svc"}, "spec": {"clusterIP": "10.96.0.50", "selector": {"app": "exporter"}, "ports": [{"port": 80, "targetPort": 5000}]}},
        ])
        log = (self._SCRAPE_FAIL % (host, "some-job")).replace(":8080", f":{port}")
        _, p = self._run({
            "kubectl get pods -A -l app.kubernetes.io/name in (metrics-exporter,device-metrics-exporter) -o json": (0, exporters, ""),
            "kubectl logs -n kube-amd-gpu exporter-example --tail=200": (0, "exporting metrics", ""),
            "kubectl get svc -A -o json": (0, svcs, ""),
            "kubectl logs -n otel-lgtm-stack otel-0 --tail=200": (0, log, ""),
        })
        return self._status_of(p, "gpu-metrics")

    def test_scrape_failure_on_exporter_port_is_problem(self) -> None:
        self.assertEqual(self._port_scrape("192.0.2.10", 5000), "warn")

    def test_scrape_failure_on_shared_host_other_port_is_not_a_gpu_pipeline_problem(self) -> None:
        # hostNetwork pods share the node's IP with unrelated node-level targets.
        self.assertEqual(self._port_scrape("192.0.2.10", 9100), "ok")

    def _multi_container_scrape(self, containers: list[dict[str, Any]], port: int) -> str:
        exporters = _jsonlist([{"metadata": {"namespace": "kube-amd-gpu", "name": "exporter-example"},
                                "spec": {"containers": containers}, "status": {"podIP": "10.0.0.10"}}])
        log = (self._SCRAPE_FAIL % ("10.0.0.10", "some-job")).replace(":8080", f":{port}")
        _, p = self._run({
            "kubectl get pods -A -l app.kubernetes.io/name in (metrics-exporter,device-metrics-exporter) -o json": (0, exporters, ""),
            "kubectl logs -n kube-amd-gpu exporter-example --tail=200": (0, "exporting metrics", ""),
            "kubectl logs -n otel-lgtm-stack otel-0 --tail=200": (0, log, ""),
        })
        return self._status_of(p, "gpu-metrics")

    def _shared_host_scrape(self, pod_ports: list[list[int]], port: int) -> str:
        pods = [{"metadata": {"namespace": "kube-amd-gpu", "name": f"exporter-{i}"},
                 "spec": {"containers": [{"name": "metrics-exporter", "ports": [{"containerPort": c} for c in ports]}]},
                 "status": {"podIP": "10.0.0.10"}} for i, ports in enumerate(pod_ports)]
        log = (self._SCRAPE_FAIL % ("10.0.0.10", "some-job")).replace(":8080", f":{port}")
        overrides = {f"kubectl logs -n kube-amd-gpu exporter-{i} --tail=200": (0, "exporting metrics", "") for i in range(len(pods))}
        _, p = self._run({
            "kubectl get pods -A -l app.kubernetes.io/name in (metrics-exporter,device-metrics-exporter) -o json": (0, _jsonlist(pods), ""),
            "kubectl logs -n otel-lgtm-stack otel-0 --tail=200": (0, log, ""),
            **overrides,
        })
        return self._status_of(p, "gpu-metrics")

    def test_two_exporters_on_one_host_union_their_declared_ports(self) -> None:
        for port, expected in ((5000, "warn"), (6000, "warn"), (9100, "ok")):
            self.assertEqual(self._shared_host_scrape([[5000], [6000]], port), expected, port)

    def test_an_exporter_with_undeclared_ports_makes_its_shared_host_port_agnostic_in_either_order(self) -> None:
        for order in ([[], [5000]], [[5000], []]):
            self.assertEqual(self._shared_host_scrape(order, 9100), "warn", order)

    def _headless_multi_port_scrape(self, port: int) -> str:
        exporters = _jsonlist([{"metadata": {"namespace": "kube-amd-gpu", "name": "exporter-example", "labels": {"app": "exporter"}},
                                "spec": {"containers": [{"name": "metrics-exporter", "ports": [{"containerPort": 5000}]}]}, "status": {"podIP": "192.0.2.10"}}])
        svcs = _jsonlist([
            {"metadata": {"namespace": "otel-lgtm-stack", "name": "lgtm-stack"}, "spec": {"ports": [{"port": 9090}]}},
            {"metadata": {"namespace": "kube-amd-gpu", "name": "exporter-headless"},
             "spec": {"clusterIP": "None", "selector": {"app": "exporter"}, "ports": [{"port": 80, "targetPort": 5000}, {"port": 81, "targetPort": "named"}]}},
        ])
        log = (self._SCRAPE_FAIL % ("exporter-headless.kube-amd-gpu.svc.cluster.local", "some-job")).replace(":8080", f":{port}")
        _, p = self._run({
            "kubectl get pods -A -l app.kubernetes.io/name in (metrics-exporter,device-metrics-exporter) -o json": (0, exporters, ""),
            "kubectl logs -n kube-amd-gpu exporter-example --tail=200": (0, "exporting metrics", ""),
            "kubectl get svc -A -o json": (0, svcs, ""),
            "kubectl logs -n otel-lgtm-stack otel-0 --tail=200": (0, log, ""),
        })
        return self._status_of(p, "gpu-metrics")

    def test_headless_service_with_one_named_target_port_is_port_agnostic_for_all_its_ports(self) -> None:
        # Deliberate: a named target port cannot be resolved here, so no port of that Service is narrowed.
        self.assertEqual(self._headless_multi_port_scrape(5000), "warn")
        self.assertEqual(self._headless_multi_port_scrape(9100), "warn")

    def test_scrape_failure_on_a_sidecar_port_is_not_the_exporters(self) -> None:
        containers: list[dict[str, Any]] = [{"name": "metrics-exporter", "ports": [{"containerPort": 5000}]}, {"name": "sidecar", "ports": [{"containerPort": 9999}]}]
        self.assertEqual(self._multi_container_scrape(containers, 9999), "ok")
        self.assertEqual(self._multi_container_scrape(containers, 5000), "warn")

    def test_exporter_without_declared_ports_stays_port_agnostic_beside_a_sidecar(self) -> None:
        containers: list[dict[str, Any]] = [{"name": "metrics-exporter"}, {"name": "sidecar", "ports": [{"containerPort": 9999}]}]
        self.assertEqual(self._multi_container_scrape(containers, 5000), "warn")

    def test_several_containers_none_named_exporter_stay_port_agnostic(self) -> None:
        containers: list[dict[str, Any]] = [{"name": "a", "ports": [{"containerPort": 1111}]}, {"name": "b", "ports": [{"containerPort": 2222}]}]
        self.assertEqual(self._multi_container_scrape(containers, 5000), "warn")

    def test_scrape_failure_on_the_nodes_host_port_is_not_the_pod_ips(self) -> None:
        # A hostPort belongs to the node address; the pod IP only answers on the container port.
        exporters = _jsonlist([{"metadata": {"namespace": "kube-amd-gpu", "name": "exporter-example"},
                                "spec": {"containers": [{"ports": [{"containerPort": 5000, "hostPort": 9100}]}]}, "status": {"podIP": "10.0.0.10", "hostIP": "192.0.2.10"}}])
        log = (self._SCRAPE_FAIL % ("10.0.0.10", "some-job")).replace(":8080", ":9100")
        _, p = self._run({
            "kubectl get pods -A -l app.kubernetes.io/name in (metrics-exporter,device-metrics-exporter) -o json": (0, exporters, ""),
            "kubectl logs -n kube-amd-gpu exporter-example --tail=200": (0, "exporting metrics", ""),
            "kubectl logs -n otel-lgtm-stack otel-0 --tail=200": (0, log, ""),
        })
        self.assertEqual(self._status_of(p, "gpu-metrics"), "ok")

    def test_scrape_failure_on_exporter_service_port_is_problem(self) -> None:
        self.assertEqual(self._port_scrape("10.96.0.50", 80), "warn")

    def test_scrape_failure_on_exporter_service_other_port_is_not_a_gpu_pipeline_problem(self) -> None:
        self.assertEqual(self._port_scrape("10.96.0.50", 9999), "ok")

    def _headless_scrape(self, port: int, target_port: object = 5000) -> str:
        exporters = _jsonlist([{"metadata": {"namespace": "kube-amd-gpu", "name": "exporter-example", "labels": {"app": "exporter"}},
                                "spec": {"containers": [{"ports": [{"containerPort": 5000}]}]}, "status": {"podIP": "192.0.2.10"}}])
        svcs = _jsonlist([
            {"metadata": {"namespace": "otel-lgtm-stack", "name": "lgtm-stack"}, "spec": {"ports": [{"port": 9090}]}},
            {"metadata": {"namespace": "kube-amd-gpu", "name": "exporter-headless"},
             "spec": {"clusterIP": "None", "selector": {"app": "exporter"}, "ports": [{"port": 80, "targetPort": target_port}]}},
        ])
        log = (self._SCRAPE_FAIL % ("exporter-headless.kube-amd-gpu.svc.cluster.local", "some-job")).replace(":8080", f":{port}")
        _, p = self._run({
            "kubectl get pods -A -l app.kubernetes.io/name in (metrics-exporter,device-metrics-exporter) -o json": (0, exporters, ""),
            "kubectl logs -n kube-amd-gpu exporter-example --tail=200": (0, "exporting metrics", ""),
            "kubectl get svc -A -o json": (0, svcs, ""),
            "kubectl logs -n otel-lgtm-stack otel-0 --tail=200": (0, log, ""),
        })
        return self._status_of(p, "gpu-metrics")

    def test_scrape_failure_on_headless_service_target_port_is_problem(self) -> None:
        self.assertEqual(self._headless_scrape(5000), "warn")

    def test_scrape_failure_on_headless_service_other_port_is_not_a_gpu_pipeline_problem(self) -> None:
        self.assertEqual(self._headless_scrape(9100), "ok")

    def test_headless_service_with_named_target_port_matches_any_port(self) -> None:
        self.assertEqual(self._headless_scrape(9100, "metrics"), "warn")

    def test_unreadable_services_with_scrape_failure_is_inconclusive_not_ok(self) -> None:
        exporters = _jsonlist([{"metadata": {"namespace": "kube-amd-gpu", "name": "exporter-example", "labels": {"app": "exporter"}}, "status": {"podIP": "10.0.0.10"}}])
        log = self._SCRAPE_FAIL % ("10.96.0.50", "gpu-metrics-exporter")
        _, p = self._run({
            "kubectl get pods -A -l app.kubernetes.io/name in (metrics-exporter,device-metrics-exporter) -o json": (0, exporters, ""),
            "kubectl logs -n kube-amd-gpu exporter-example --tail=200": (0, "exporting metrics", ""),
            "kubectl get svc -A -o json": (1, "", "forbidden"),
            "kubectl logs -n otel-lgtm-stack otel-0 --tail=200": (0, log, ""),
        }, argv=["--metrics-backend", "mon/prom:9090"])
        self.assertEqual(self._status_of(p, "gpu-metrics"), "inconclusive")

    def test_unreadable_services_still_warn_on_confirmed_pod_scrape_failure(self) -> None:
        exporters = _jsonlist([{"metadata": {"namespace": "kube-amd-gpu", "name": "exporter-example"}, "status": {"podIP": "10.0.0.10"}}])
        log = self._SCRAPE_FAIL % ("10.0.0.10", "gpu-metrics-exporter")
        _, p = self._run({
            "kubectl get pods -A -l app.kubernetes.io/name in (metrics-exporter,device-metrics-exporter) -o json": (0, exporters, ""),
            "kubectl logs -n kube-amd-gpu exporter-example --tail=200": (0, "exporting metrics", ""),
            "kubectl get svc -A -o json": (1, "", "forbidden"),
            "kubectl logs -n otel-lgtm-stack otel-0 --tail=200": (0, log, ""),
        })
        self.assertEqual(self._status_of(p, "gpu-metrics"), "warn")

    def test_scrape_failure_via_exporter_service_dns_is_problem(self) -> None:
        self.assertEqual(self._service_scrape("exporter-svc.kube-amd-gpu.svc.cluster.local"), "warn")

    def test_scrape_failure_via_exporter_service_cluster_ip_is_problem(self) -> None:
        self.assertEqual(self._service_scrape("10.96.0.50"), "warn")

    def test_scrape_failure_via_unrelated_service_is_not_a_gpu_pipeline_problem(self) -> None:
        self.assertEqual(self._service_scrape("10.96.0.77"), "ok")

    def test_scrape_failure_of_another_target_is_not_a_gpu_pipeline_problem(self) -> None:
        # Observed on a healthy cluster: the AIRM collector fails to scrape its own custom-metrics job.
        log = self._SCRAPE_FAIL % ("10.242.0.18", "airm-custom-metrics")
        _, p = self._run({"kubectl logs -n otel-lgtm-stack otel-0 --tail=200": (0, log, "")})
        self.assertEqual(self._status_of(p, "gpu-metrics"), "ok")

    def test_gpu_operator_exporter_is_found_by_the_combined_selector(self) -> None:
        # The operator labels its exporter metrics-exporter; the one selector must return it and its logs be read.
        _, p = self._run({
            "kubectl get pods -A -l app.kubernetes.io/name in (metrics-exporter,device-metrics-exporter) -o json": (0, _jsonlist([
                {"metadata": {"namespace": "kube-amd-gpu", "name": "gpu-operator-metrics-exporter-pj5gc"}}]), ""),
            "kubectl logs -n kube-amd-gpu gpu-operator-metrics-exporter-pj5gc --tail=200": (0, "exporting metrics ok", ""),
        })
        self.assertEqual(self._status_of(p, "gpu-metrics"), "ok")

    def test_absent_exporter_inconclusive_not_silent_pass(self) -> None:
        _, p = self._run({"kubectl get pods -A -l app.kubernetes.io/name in (metrics-exporter,device-metrics-exporter) -o json": (0, _jsonlist([]), "")})
        self.assertEqual(self._status_of(p, "gpu-metrics"), "inconclusive")

    _NO_EXPORTER = {"kubectl get pods -A -l app.kubernetes.io/name in (metrics-exporter,device-metrics-exporter) -o json": (0, _jsonlist([]), "")}
    _NO_GPU_NODES = {"kubectl get nodes -o json": (0, _jsonlist([{"metadata": {}, "status": {"capacity": {"cpu": "64"}, "allocatable": {"cpu": "64"}}}]), "")}

    def test_absent_exporter_on_gpu_less_cluster_is_not_applicable_ok(self) -> None:
        # No GPUs means no pipeline to prove: not-applicable, settled on node capacity, not on the
        # exporter's absence.
        _, p = self._run({**self._NO_EXPORTER, **self._NO_GPU_NODES})
        self.assertEqual(self._status_of(p, "gpu-metrics"), "ok")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "gpu-metrics")
        self.assertIn("amd.com/gpu capacity is 0", verdict)

    def test_absent_exporter_with_unreadable_nodes_stays_inconclusive(self) -> None:
        # A failed node read is never a confirmed "no GPUs".
        _, p = self._run({**self._NO_EXPORTER, "kubectl get nodes -o json": (1, "", "Error from server (Forbidden)")})
        self.assertEqual(self._status_of(p, "gpu-metrics"), "inconclusive")

    def test_absent_exporter_on_gpu_less_cluster_with_require_gpu_stays_inconclusive(self) -> None:
        # --require-gpu asserts GPUs are expected, so a missing pipeline is unproven, not n/a.
        _, p = self._run({**self._NO_EXPORTER, **self._NO_GPU_NODES}, argv=["--require-gpu"])
        self.assertEqual(self._status_of(p, "gpu-metrics"), "inconclusive")

    # ---- aim profiles ----
    def test_no_supported_profile_is_problem_and_names_gpu(self) -> None:
        _, p = self._run({"kubectl get aimclustermodels.aim.eai.amd.com -A -o json": (0, _jsonlist([{"metadata": {"name": "aim-epyc-llama"}, "status": {"conditions": [{"type": "ManagedProfilesReady", "status": "False", "reason": "NoSupportedProfiles"}]}}]), "")})
        self.assertEqual(self._status_of(p, "aim-profiles"), "warn")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "aim-profiles")
        self.assertIn("7551", verdict)

    def test_missing_managed_profiles_condition_is_inconclusive_not_false_ok(self) -> None:
        _, p = self._run({"kubectl get aimclustermodels.aim.eai.amd.com -A -o json": (0, _jsonlist([{"metadata": {"name": "unreconciled-model"}, "status": {"conditions": []}}]), "")})
        self.assertEqual(self._status_of(p, "aim-profiles"), "inconclusive")

    def test_managed_profiles_false_other_reason_is_inconclusive_not_false_ok(self) -> None:
        _, p = self._run({"kubectl get aimclustermodels.aim.eai.amd.com -A -o json": (0, _jsonlist([{"metadata": {"name": "pending-model"}, "status": {"conditions": [{"type": "ManagedProfilesReady", "status": "False", "reason": "Reconciling"}]}}]), "")})
        self.assertEqual(self._status_of(p, "aim-profiles"), "inconclusive")

    def test_every_model_affirmatively_ready_is_ok(self) -> None:
        _, p = self._run()
        self.assertEqual(self._status_of(p, "aim-profiles"), "ok")

    def test_malformed_model_status_does_not_crash_the_run(self) -> None:
        # status:null / conditions:null / non-dict condition must not raise and abort the whole run
        # (that would break the --json contract). They resolve to inconclusive, not a crash.
        _, p = self._run({"kubectl get aimclustermodels.aim.eai.amd.com -A -o json": (0, _jsonlist([
            {"metadata": {"name": "null-status"}, "status": None},
            {"metadata": {"name": "null-conditions"}, "status": {"conditions": None}},
            {"metadata": {"name": "bad-condition"}, "status": {"conditions": ["not-a-dict"]}},
        ]), "")})
        self.assertEqual(self._status_of(p, "aim-profiles"), "inconclusive")

    # ---- required secrets ----
    def test_unsynced_externalsecret_is_problem(self) -> None:
        _, p = self._run({"kubectl get externalsecret -n aiwb -o json": (0, _jsonlist([{"metadata": {"name": "aiwb-openbao-token"}, "status": {"conditions": [{"type": "Ready", "status": "False", "reason": "SecretSyncedError"}]}}]), "")})
        self.assertEqual(self._status_of(p, "required-secrets"), "warn")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "required-secrets")
        self.assertIn("SecretSyncedError", verdict)

    def test_no_externalsecrets_is_inconclusive_not_ok(self) -> None:
        _, p = self._run({"kubectl get externalsecret -n aiwb -o json": (0, _jsonlist([]), "")})
        self.assertEqual(self._status_of(p, "required-secrets"), "inconclusive")

    def test_unsynced_secret_reports_ready_condition_reason(self) -> None:
        # The reported reason must come from the Ready-type condition, not the first condition,
        # even when an unrelated condition precedes it.
        _, p = self._run({"kubectl get externalsecret -n aiwb -o json": (0, _jsonlist([{"metadata": {"name": "aiwb-openbao-token"}, "status": {"conditions": [
            {"type": "Deleting", "status": "False", "reason": "NotDeleting"},
            {"type": "Ready", "status": "False", "reason": "SecretSyncedError"},
        ]}}]), "")})
        self.assertEqual(self._status_of(p, "required-secrets"), "warn")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "required-secrets")
        self.assertIn("SecretSyncedError", verdict)
        self.assertNotIn("NotDeleting", verdict)

    # ---- object storage ----
    _NO_SEAWEED = {"kubectl get pods -n seaweedfs-instance -o json": (0, _jsonlist([]), ""),
                   "kubectl get ns seaweedfs-instance": (1, "", 'namespaces "seaweedfs-instance" not found'),
                   "kubectl get pods -n minio-tenant-default -o json": (0, _jsonlist([_seaweed_pod("minio-pool-0-0")]), "")}

    def test_minio_tenant_pod_not_ready_is_problem(self) -> None:
        _, p = self._run({**self._NO_SEAWEED,
                          "kubectl get pods -n minio-tenant-default -o json": (0, _jsonlist([_seaweed_pod("minio-pool-0-0", ready=False)]), "")})
        self.assertEqual(self._status_of(p, "object-storage"), "warn")
        self.assertIn("minio-pool-0-0", self._verdict_of(p, "object-storage"))

    def test_seaweedfs_healthy_is_ok(self) -> None:
        _, p = self._run()
        self.assertEqual(self._status_of(p, "object-storage"), "ok")

    def test_minio_tenant_is_not_required_when_seaweedfs_runs(self) -> None:
        _, p = self._run({"kubectl get secret default-minio-tenant-env-configuration -n minio-tenant-default -o name": (1, "", "not found")})
        self.assertEqual(self._status_of(p, "object-storage"), "ok")

    def test_seaweedfs_pod_not_ready_is_problem(self) -> None:
        pods = [*_SEAWEED_HEALTHY[:-1], _seaweed_pod("seaweed-volume-2", ready=False, data_mount=True)]
        _, p = self._run({"kubectl get pods -n seaweedfs-instance -o json": (0, _jsonlist(pods), "")})
        self.assertEqual(self._status_of(p, "object-storage"), "warn")

    def test_seaweedfs_s3_service_without_endpoint_is_problem(self) -> None:
        _, p = self._run({"kubectl get endpoints filer-s3 -n seaweedfs-instance -o json": (0, json.dumps({"subsets": []}), "")})
        self.assertEqual(self._status_of(p, "object-storage"), "warn")

    def test_seaweedfs_s3_service_absent_is_problem(self) -> None:
        _, p = self._run({"kubectl get endpoints filer-s3 -n seaweedfs-instance -o json": (1, "", 'endpoints "filer-s3" not found')})
        self.assertEqual(self._status_of(p, "object-storage"), "warn")

    def test_seaweedfs_s3_endpoints_unreadable_is_inconclusive(self) -> None:
        _, p = self._run({"kubectl get endpoints filer-s3 -n seaweedfs-instance -o json": (1, "", "Error from server (Forbidden)")})
        self.assertEqual(self._status_of(p, "object-storage"), "inconclusive")

    def test_seaweedfs_missing_component_is_problem(self) -> None:
        pods = [x for x in _SEAWEED_HEALTHY if not x["metadata"]["name"].startswith("seaweed-s3")]
        _, p = self._run({"kubectl get pods -n seaweedfs-instance -o json": (0, _jsonlist(pods), "")})
        self.assertEqual(self._status_of(p, "object-storage"), "warn")

    def test_seaweedfs_namespace_unreadable_is_inconclusive_by_identity(self) -> None:
        _, p = self._run({"kubectl get pods -n seaweedfs-instance -o json": (1, "", "Error from server (Forbidden): pods is forbidden")})
        self.assertEqual(self._status_of(p, "object-storage"), "inconclusive")
        self.assertIn("identity", next(c["verdict"] for c in p["checks"] if c["name"] == "object-storage"))

    def test_no_seaweedfs_and_no_minio_is_problem(self) -> None:
        _, p = self._run({**self._NO_SEAWEED,
            "kubectl get secret default-minio-tenant-env-configuration -n minio-tenant-default -o name": (1, "", "not found"),
            "kubectl get ns minio-tenant-default": (1, "", 'namespaces "minio-tenant-default" not found'),
            "kubectl get ns seaweedfs-instance": (1, "", 'namespaces "seaweedfs-instance" not found'),
        })
        self.assertEqual(self._status_of(p, "object-storage"), "warn")

    def test_seaweedfs_installed_with_no_pods_is_problem_not_minio_fallback(self) -> None:
        # A total SeaweedFS outage lists no pods; a leftover MinIO secret must not turn that into OK.
        _, p = self._run({"kubectl get pods -n seaweedfs-instance -o json": (0, _jsonlist([]), ""),
                          "kubectl get ns seaweedfs-instance": (0, "namespace/seaweedfs-instance", "")})
        self.assertEqual(self._status_of(p, "object-storage"), "warn")

    def test_seaweedfs_namespace_unreadable_with_no_pods_is_inconclusive(self) -> None:
        _, p = self._run({"kubectl get pods -n seaweedfs-instance -o json": (0, _jsonlist([]), ""),
                          "kubectl get ns seaweedfs-instance": (1, "", "Error from server (Forbidden): namespaces is forbidden")})
        self.assertEqual(self._status_of(p, "object-storage"), "inconclusive")

    def test_minio_tenant_still_accepted_without_seaweedfs(self) -> None:
        _, p = self._run(self._NO_SEAWEED)
        self.assertEqual(self._status_of(p, "object-storage"), "ok")

    def test_minio_read_error_is_inconclusive_not_problem(self) -> None:
        _, p = self._run({**self._NO_SEAWEED,
            "kubectl get secret default-minio-tenant-env-configuration -n minio-tenant-default -o name": (1, "", "Error from server (Forbidden): secrets is forbidden"),
            "kubectl get ns minio-tenant-default": (0, "minio-tenant-default", ""),
        })
        self.assertEqual(self._status_of(p, "object-storage"), "inconclusive")

    def test_minio_ns_read_error_is_inconclusive(self) -> None:
        _, p = self._run({**self._NO_SEAWEED,
            "kubectl get secret default-minio-tenant-env-configuration -n minio-tenant-default -o name": (1, "", "not found"),
            "kubectl get ns minio-tenant-default": (1, "", "Error from server (Forbidden): namespaces is forbidden"),
        })
        self.assertEqual(self._status_of(p, "object-storage"), "inconclusive")

    # ---- object store fill ----
    _WEED = "kubectl exec -n seaweedfs-instance seaweed-master-0 -- sh -c echo volume.list | weed shell"
    _DF = "kubectl exec -n seaweedfs-instance seaweed-volume-"

    def test_breach_is_kept_when_a_later_volume_server_cannot_be_measured(self) -> None:
        _, p = self._run({self._DF + "0 -- df -P /data0/": _df(96), self._DF + "1 -- df -P /data0/": (1, "", "exec failed")})
        self.assertEqual(self._status_of(p, "object-store-fill"), "warn")
        self.assertIn("unconfirmed", next(c["verdict"] for c in p["checks"] if c["name"] == "object-store-fill"))

    def test_breach_is_kept_when_volume_list_fails(self) -> None:
        _, p = self._run({self._DF: _df(96), self._WEED: (1, "", "exec failed")})
        self.assertEqual(self._status_of(p, "object-store-fill"), "warn")

    def test_unmeasured_probe_without_a_breach_stays_inconclusive(self) -> None:
        _, p = self._run({self._DF + "1 -- df -P /data0/": (1, "", "exec failed")})
        self.assertEqual(self._status_of(p, "object-store-fill"), "inconclusive")

    def test_e2e_longhorn_note_names_the_outside_volumes(self) -> None:
        _, p = self._run({self._LH: (0, _jsonlist([self._vol("old-demo", "demo", "faulted", "detached")]), "")}, argv=["--mode", "e2e"])
        self.assertIn("old-demo", next(c["verdict"] for c in p["checks"] if c["name"] == "longhorn-health"))

    def test_unselected_failed_cluster_model_does_not_block_e2e_model_health(self) -> None:
        items = [{"metadata": {"name": "spare"}, "status": {"status": "Failed"}}, self._cluster_model("llama-used", True)]
        _, p = self._run({self._CLUSTER_MODELS: (0, _jsonlist(items), "")}, argv=["--mode", "e2e", "--model", "llama-used"])
        self.assertEqual(self._status_of(p, "aim-model-health"), "ok")

    def test_selected_failed_cluster_model_blocks_e2e_model_health(self) -> None:
        items = [{"metadata": {"name": "llama-used"}, "status": {"status": "Failed"}}]
        _, p = self._run({self._CLUSTER_MODELS: (0, _jsonlist(items), "")}, argv=["--mode", "e2e", "--model", "llama-used"])
        self.assertEqual(self._status_of(p, "aim-model-health"), "warn")

    def test_failed_cluster_model_gates_e2e_model_health_without_a_model_filter(self) -> None:
        items = [{"metadata": {"name": "any"}, "status": {"status": "Failed"}}]
        _, p = self._run({self._CLUSTER_MODELS: (0, _jsonlist(items), "")}, argv=["--mode", "e2e"])
        self.assertEqual(self._status_of(p, "aim-model-health"), "warn")

    def test_fill_below_warn_is_ok(self) -> None:
        _, p = self._run({self._DF: _df(84)})
        self.assertEqual(self._status_of(p, "object-store-fill"), "ok")

    def test_fill_at_warn_threshold_is_problem(self) -> None:
        _, p = self._run({self._DF: _df(85)})
        self.assertEqual(self._status_of(p, "object-store-fill"), "warn")
        self.assertIn("at or above 85%", next(c["verdict"] for c in p["checks"] if c["name"] == "object-store-fill"))

    def test_fill_at_fail_threshold_is_problem(self) -> None:
        _, p = self._run({self._DF: _df(95)})
        self.assertEqual(self._status_of(p, "object-store-fill"), "warn")
        self.assertIn("at or above 95%", next(c["verdict"] for c in p["checks"] if c["name"] == "object-store-fill"))

    def test_fill_names_the_fullest_volume_server(self) -> None:
        _, p = self._run({self._DF + "1 -- df -P /data0/": _df(99)})
        self.assertEqual(self._status_of(p, "object-store-fill"), "warn")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "object-store-fill")
        self.assertIn("seaweed-volume-1 /data0/ 99%", verdict)

    def test_no_writable_volume_for_the_bucket_is_problem(self) -> None:
        _, p = self._run({self._WEED: _weed_volumes(readonly=(True, True), free=0)})
        self.assertEqual(self._status_of(p, "object-store-fill"), "warn")
        self.assertIn("no writable volume", next(c["verdict"] for c in p["checks"] if c["name"] == "object-store-fill"))

    def test_full_volumes_with_free_slots_roll_over_and_are_not_an_outage(self) -> None:
        _, p = self._run({self._WEED: _weed_volumes(readonly=(True, True), free=4)})
        self.assertEqual(self._status_of(p, "object-store-fill"), "ok")
        self.assertIn("free volume slot", self._verdict_of(p, "object-store-fill"))

    def test_empty_bucket_with_every_allocation_slot_taken_is_an_outage(self) -> None:
        text = "Topology volumeSizeLimit:1000 MB\n    Disk hdd(volume:3/3 active:3 free:0 remote:0) id:0\n" \
               '      volume id:1  size:10  collection:"other"  file_count:1  version:3\n'
        _, p = self._run({self._WEED: (0, text, "")})
        self.assertEqual(self._status_of(p, "object-store-fill"), "warn")

    def test_full_volumes_with_unknown_growth_capacity_are_inconclusive_not_an_outage(self) -> None:
        _, p = self._run({self._WEED: _weed_volumes(readonly=(True, True))})
        self.assertEqual(self._status_of(p, "object-store-fill"), "inconclusive")

    def test_full_volumes_do_not_hide_a_measured_disk_breach(self) -> None:
        _, p = self._run({self._WEED: _weed_volumes(readonly=(True, True), free=4), self._DF + "1 -- df -P /data0/": _df(99)})
        self.assertEqual(self._status_of(p, "object-store-fill"), "warn")

    def test_one_writable_volume_among_readonly_is_ok(self) -> None:
        _, p = self._run({self._WEED: _weed_volumes(readonly=(True, False))})
        self.assertEqual(self._status_of(p, "object-store-fill"), "ok")

    def test_volumes_of_other_collections_do_not_count_as_writable(self) -> None:
        _, p = self._run({self._WEED: _weed_volumes(collection="other")})
        self.assertEqual(self._status_of(p, "object-store-fill"), "inconclusive")
        self.assertIn("0 writable of 0", next(c["verdict"] for c in p["checks"] if c["name"] == "object-store-fill"))

    def test_e2e_footprint_requires_the_hyphen_after_e2e(self) -> None:
        self.assertTrue(ec._in_e2e_footprint("e2e-apiserver-testing", "other-ns"))
        self.assertTrue(ec._in_e2e_footprint("custom-ns", "custom-ns"))
        self.assertFalse(ec._in_e2e_footprint("e2eshared", "other-ns"))
        self.assertFalse(ec._in_e2e_footprint("e2e", "other-ns"))
        self.assertFalse(ec._in_e2e_footprint("demo", "other-ns"))

    def test_platform_namespaces_are_in_the_e2e_footprint(self) -> None:
        for ns in ("aiwb", "airm", "keycloak", "seaweedfs-instance", "minio-tenant-default"):
            self.assertTrue(ec._in_e2e_footprint(ns, "other-ns"), ns)

    def test_faulted_volume_under_a_platform_namespace_gates_in_e2e_mode(self) -> None:
        for namespace in ("aiwb", "minio-tenant-default"):
            _, p = self._run({self._LH: (0, _jsonlist([self._vol("storage", namespace, "faulted", "detached")]), "")}, argv=["--mode", "e2e"])
            self.assertEqual(self._status_of(p, "longhorn-health"), "warn", namespace)

    def test_longhorn_volume_in_a_namespace_only_prefixed_e2e_is_outside_the_footprint(self) -> None:
        _, p = self._run({self._LH: (0, _jsonlist([self._vol("v", "e2eshared", "faulted", "detached")]), "")}, argv=["--mode", "e2e"])
        self.assertEqual(self._status_of(p, "longhorn-health"), "ok")

    def test_fill_exec_forbidden_is_inconclusive_by_identity(self) -> None:
        _, p = self._run({self._DF: (1, "", 'Error from server (Forbidden): pods "x" is forbidden: cannot create resource "pods/exec"')})
        self.assertEqual(self._status_of(p, "object-store-fill"), "inconclusive")
        self.assertIn("identity", next(c["verdict"] for c in p["checks"] if c["name"] == "object-store-fill"))

    def test_fill_unparseable_df_is_inconclusive(self) -> None:
        _, p = self._run({self._DF: (0, "garbage", "")})
        self.assertEqual(self._status_of(p, "object-store-fill"), "inconclusive")

    def test_fill_unreadable_weed_output_is_inconclusive(self) -> None:
        _, p = self._run({self._WEED: (0, "no volumes here", "")})
        self.assertEqual(self._status_of(p, "object-store-fill"), "inconclusive")

    def test_fill_weed_exec_failure_is_inconclusive(self) -> None:
        _, p = self._run({self._WEED: (1, "", "command terminated with exit code 1")})
        self.assertEqual(self._status_of(p, "object-store-fill"), "inconclusive")

    def test_fill_without_seaweedfs_is_nothing_to_measure(self) -> None:
        _, p = self._run(self._NO_SEAWEED)
        self.assertEqual(self._status_of(p, "object-store-fill"), "ok")

    def test_fill_bucket_is_configurable(self) -> None:
        _, p = self._run({self._WEED: _weed_volumes(readonly=(True,), collection="other", free=0)}, argv=["--s3-bucket", "other"])
        self.assertEqual(self._status_of(p, "object-store-fill"), "warn")

    def test_fill_bucket_flag_is_honoured_not_defaulted(self) -> None:
        # A writable volume exists only in "other": honoured => ok; ignored => the default bucket has none.
        weed = {self._WEED: _weed_volumes(readonly=(False,), collection="other")}
        _, honoured = self._run(weed, argv=["--s3-bucket", "other"])
        _, ignored = self._run(weed)
        self.assertEqual(self._status_of(honoured, "object-store-fill"), "ok")
        self.assertNotEqual(self._status_of(ignored, "object-store-fill"), "ok")

    def test_fill_with_installed_seaweedfs_and_no_volume_servers_is_problem(self) -> None:
        _, p = self._run({"kubectl get pods -n seaweedfs-instance -o json": (0, _jsonlist([]), ""),
                          "kubectl get ns seaweedfs-instance": (0, "namespace/seaweedfs-instance", "")})
        self.assertEqual(self._status_of(p, "object-store-fill"), "warn")

    def test_fill_without_seaweedfs_namespace_is_ok_and_unreadable_namespace_inconclusive(self) -> None:
        _, absent = self._run(self._NO_SEAWEED)
        _, unreadable = self._run({"kubectl get pods -n seaweedfs-instance -o json": (0, _jsonlist([]), ""),
                                   "kubectl get ns seaweedfs-instance": (1, "", "Error from server (Forbidden): namespaces is forbidden")})
        self.assertEqual(self._status_of(absent, "object-store-fill"), "ok")
        self.assertEqual(self._status_of(unreadable, "object-store-fill"), "inconclusive")

    # ---- mode: general vs e2e ----
    @staticmethod
    def _vol(name: str, ns: str, robustness: str, state: str) -> dict[str, Any]:
        return {"metadata": {"name": name}, "status": {"robustness": robustness, "state": state, "kubernetesStatus": {"namespace": ns}}}

    _LH = "kubectl get volumes.longhorn.io -A -o json"

    def test_detached_unknown_volume_is_idle_not_unhealthy(self) -> None:
        _, p = self._run({self._LH: (0, _jsonlist([self._vol("v", "demo", "unknown", "detached")]), "")})
        self.assertEqual(self._status_of(p, "longhorn-health"), "ok")

    def test_attached_unknown_volume_stays_unhealthy(self) -> None:
        _, p = self._run({self._LH: (0, _jsonlist([self._vol("v", "demo", "unknown", "attached")]), "")})
        self.assertEqual(self._status_of(p, "longhorn-health"), "warn")

    def test_degraded_detached_volume_stays_unhealthy(self) -> None:
        _, p = self._run({self._LH: (0, _jsonlist([self._vol("v", "demo", "degraded", "detached")]), "")})
        self.assertEqual(self._status_of(p, "longhorn-health"), "warn")

    def test_general_mode_reports_unhealthy_volume_outside_e2e_namespaces(self) -> None:
        code, p = self._run({self._LH: (0, _jsonlist([self._vol("v", "demo", "faulted", "detached")]), "")}, argv=["--mode", "general"])
        self.assertEqual(self._status_of(p, "longhorn-health"), "warn")
        self.assertEqual(p["overall"], "problems")

    def test_e2e_mode_ignores_unhealthy_volume_outside_e2e_namespaces(self) -> None:
        code, p = self._run({self._LH: (0, _jsonlist([self._vol("v", "demo", "faulted", "detached")]), "")}, argv=["--mode", "e2e"])
        self.assertEqual(self._status_of(p, "longhorn-health"), "ok")
        self.assertIn("informational", next(c["verdict"] for c in p["checks"] if c["name"] == "longhorn-health"))
        self.assertEqual(p["overall"], "ok")
        self.assertEqual(code, 0)

    def test_e2e_mode_flags_unhealthy_volume_in_an_e2e_namespace(self) -> None:
        _, p = self._run({self._LH: (0, _jsonlist([self._vol("v", "e2e-apiserver-other", "faulted", "detached")]), "")}, argv=["--mode", "e2e"])
        self.assertEqual(self._status_of(p, "longhorn-health"), "warn")
        self.assertEqual(p["overall"], "problems")

    def test_e2e_mode_flags_unhealthy_volume_in_the_test_namespace(self) -> None:
        _, p = self._run({self._LH: (0, _jsonlist([self._vol("v", "custom-ns", "faulted", "detached")]), ""),
                          "kubectl auth can-i create aimartifacts.aim.eai.amd.com -n custom-ns": (0, "yes", ""),
                          "kubectl get localqueues.kueue.x-k8s.io -n custom-ns -o json": (0, _jsonlist([{"spec": {"clusterQueue": "project-queue"}}]), "")}, argv=["--mode", "e2e", "--test-namespace", "custom-ns"])
        self.assertEqual(self._status_of(p, "longhorn-health"), "warn")

    def _stuck_pod(self, ns: str) -> dict[str, Any]:
        return {"metadata": {"namespace": ns, "name": "p"}, "status": {"conditions": [{"type": "PodScheduled", "status": "False", "message": "unbound immediate PersistentVolumeClaims"}]}}

    _PENDING = "kubectl get pods -A --field-selector=status.phase=Pending -o json"

    def test_general_mode_reports_stuck_pod_anywhere(self) -> None:
        _, p = self._run({self._PENDING: (0, _jsonlist([self._stuck_pod("demo")]), "")})
        self.assertEqual(self._status_of(p, "stuck-storage-pods"), "warn")

    def test_e2e_mode_ignores_stuck_pod_outside_e2e_namespaces(self) -> None:
        _, p = self._run({self._PENDING: (0, _jsonlist([self._stuck_pod("demo")]), "")}, argv=["--mode", "e2e"])
        self.assertEqual(self._status_of(p, "stuck-storage-pods"), "ok")
        self.assertIn("demo/p", next(c["verdict"] for c in p["checks"] if c["name"] == "stuck-storage-pods"))

    def test_e2e_mode_flags_stuck_pod_in_an_e2e_namespace(self) -> None:
        _, p = self._run({self._PENDING: (0, _jsonlist([self._stuck_pod("e2e-apiserver-testing")]), "")}, argv=["--mode", "e2e"])
        self.assertEqual(self._status_of(p, "stuck-storage-pods"), "warn")

    def test_mode_defaults_to_general(self) -> None:
        _, p = self._run({self._LH: (0, _jsonlist([self._vol("v", "demo", "faulted", "detached")]), "")})
        self.assertEqual(p["overall"], "problems")

    def test_volume_at_the_size_limit_is_not_writable(self) -> None:
        # SeaweedFS stops writing to a volume that reached volumeSizeLimit even though it is not read-only.
        _, p = self._run({self._WEED: _weed_volumes(readonly=(False, False), sizes=(_LIMIT_BYTES, _LIMIT_BYTES + 5), free=0)})
        self.assertEqual(self._status_of(p, "object-store-fill"), "warn")
        self.assertIn("0 writable of 2", next(c["verdict"] for c in p["checks"] if c["name"] == "object-store-fill"))

    def test_volume_just_below_the_size_limit_is_writable(self) -> None:
        _, p = self._run({self._WEED: _weed_volumes(readonly=(False,), sizes=(_LIMIT_BYTES - 1,))})
        self.assertEqual(self._status_of(p, "object-store-fill"), "ok")

    def test_one_full_and_one_roomy_volume_is_ok(self) -> None:
        _, p = self._run({self._WEED: _weed_volumes(readonly=(False, False), sizes=(_LIMIT_BYTES, 10))})
        self.assertEqual(self._status_of(p, "object-store-fill"), "ok")

    def test_missing_size_limit_is_inconclusive_not_writable(self) -> None:
        _, p = self._run({self._WEED: _weed_volumes(limit_line=False)})
        self.assertEqual(self._status_of(p, "object-store-fill"), "inconclusive")

    def test_volume_without_a_size_is_inconclusive_not_writable(self) -> None:
        out = '  volume id:1  collection:"default-bucket" file_count:1'
        _, p = self._run({self._WEED: (0, "Topology volumeSizeLimit:1000 MB\n" + out, "")})
        self.assertEqual(self._status_of(p, "object-store-fill"), "inconclusive")

    # ---- mode: informational vs gating, model scope ----
    def test_e2e_mode_does_not_gate_on_cilium_mtu(self) -> None:
        code, p = self._run({"kubectl get configmap cilium-config -n kube-system -o json": (0, json.dumps({"data": {}}), "")}, argv=["--mode", "e2e"])
        entry = next(c for c in p["checks"] if c["name"] == "cilium-mtu")
        self.assertEqual(entry["status"], "inconclusive")
        self.assertIs(entry["gating"], False)
        self.assertEqual(p["overall"], "ok")
        self.assertEqual(code, 0)

    def test_general_mode_still_gates_on_cilium_mtu(self) -> None:
        code, p = self._run({"kubectl get configmap cilium-config -n kube-system -o json": (0, json.dumps({"data": {}}), "")})
        self.assertNotIn("gating", next(c for c in p["checks"] if c["name"] == "cilium-mtu"))
        self.assertEqual(p["overall"], "inconclusive")
        self.assertEqual(code, 3)

    _CLUSTER_MODELS = "kubectl get aimclustermodels.aim.eai.amd.com -A -o json"

    @staticmethod
    def _cluster_model(name: str, ready: bool) -> dict[str, Any]:
        return {"metadata": {"name": name}, "status": {"status": "Ready" if ready else "Failed", "conditions": [
            {"type": "ManagedProfilesReady", "status": "True" if ready else "False", "reason": "SupportedProfilesFound" if ready else "NoSupportedProfiles"}]}}

    def test_unused_model_without_profile_does_not_block_e2e(self) -> None:
        models = {self._CLUSTER_MODELS: (0, _jsonlist([self._cluster_model("llama-used", True), self._cluster_model("qwen-spare", False)]), "")}
        code, p = self._run(models, argv=["--mode", "e2e", "--model", "llama-used"])
        self.assertEqual(self._status_of(p, "aim-profiles"), "ok")
        self.assertIn("informational", next(c["verdict"] for c in p["checks"] if c["name"] == "aim-profiles"))

    def test_used_model_without_profile_blocks_e2e(self) -> None:
        models = {self._CLUSTER_MODELS: (0, _jsonlist([self._cluster_model("llama-used", False)]), "")}
        _, p = self._run(models, argv=["--mode", "e2e", "--model", "llama-used"])
        self.assertEqual(self._status_of(p, "aim-profiles"), "warn")

    def test_e2e_without_model_flag_reports_a_catalog_model_without_profile_without_gating(self) -> None:
        # A release catalog model with no profile for the cluster's GPU id is a hardware-coverage gap.
        gap = {"metadata": {"name": "catalog-model"}, "status": {"status": "Ready", "conditions": [
            {"type": "ManagedProfilesReady", "status": "False", "reason": "NoSupportedProfiles"}]}}
        models = {self._CLUSTER_MODELS: (0, _jsonlist([gap, self._cluster_model("served", True)]), "")}
        code, p = self._run(models, argv=["--mode", "e2e"])
        check = next(c for c in p["checks"] if c["name"] == "aim-profiles")
        self.assertEqual(check["status"], "warn")
        self.assertIs(check["gating"], False)
        self.assertIn("hardware-coverage gap", check["verdict"])
        self.assertIn("catalog-model", check["verdict"])
        self.assertEqual(p["overall"], "ok")
        self.assertEqual(code, 0)

    def test_e2e_mixed_catalog_keeps_unresolved_profile_inconclusive(self) -> None:
        gap = {"metadata": {"name": "catalog-model"}, "status": {"status": "Ready", "conditions": [
            {"type": "ManagedProfilesReady", "status": "False", "reason": "NoSupportedProfiles"}]}}
        unresolved = {"metadata": {"name": "settling-model"}, "status": {"status": "Ready"}}
        models = {self._CLUSTER_MODELS: (0, _jsonlist([gap, unresolved, self._cluster_model("served", True)]), "")}
        code, p = self._run(models, argv=["--mode", "e2e"])
        check = next(c for c in p["checks"] if c["name"] == "aim-profiles")
        self.assertEqual(check["status"], "inconclusive")
        self.assertNotIn("gating", check)
        self.assertIn("settling-model", check["verdict"])
        self.assertIn("catalog-model", check["verdict"])
        self.assertEqual(p["overall"], "inconclusive")
        self.assertEqual(code, 3)

    def test_e2e_catalog_with_no_deployable_model_still_gates(self) -> None:
        gap = {"metadata": {"name": "catalog-model"}, "status": {"status": "Ready", "conditions": [
            {"type": "ManagedProfilesReady", "status": "False", "reason": "NoSupportedProfiles"}]}}
        code, p = self._run({self._CLUSTER_MODELS: (0, _jsonlist([gap]), "")}, argv=["--mode", "e2e"])
        self.assertNotIn("gating", next(c for c in p["checks"] if c["name"] == "aim-profiles"))
        self.assertNotEqual(p["overall"], "ok")
        self.assertNotEqual(code, 0)

    def test_e2e_ready_unsupported_model_beside_a_supported_unready_one_still_gates(self) -> None:
        gap = {"metadata": {"name": "catalog-model"}, "status": {"status": "Ready", "conditions": [
            {"type": "ManagedProfilesReady", "status": "False", "reason": "NoSupportedProfiles"}]}}
        supported_unready = {"metadata": {"name": "supported"}, "status": {"status": "Failed", "conditions": [
            {"type": "ManagedProfilesReady", "status": "True", "reason": "SupportedProfilesFound"}]}}
        code, p = self._run({self._CLUSTER_MODELS: (0, _jsonlist([gap, supported_unready]), "")}, argv=["--mode", "e2e"])
        self.assertNotIn("gating", next(c for c in p["checks"] if c["name"] == "aim-profiles"))
        self.assertNotEqual(p["overall"], "ok")
        self.assertNotEqual(code, 0)

    def test_e2e_profiled_base_only_model_does_not_make_a_catalog_deployable(self) -> None:
        gap = {"metadata": {"name": "catalog-model"}, "status": {"status": "Ready", "conditions": [
            {"type": "ManagedProfilesReady", "status": "False", "reason": "NoSupportedProfiles"}]}}
        base_only = {"metadata": {"name": "base-only"}, "status": {"status": "Ready", "managedProfiles": {"base": 1},
            "conditions": [{"type": "ManagedProfilesReady", "status": "True", "reason": "SupportedProfilesFound"}]}}
        code, p = self._run({self._CLUSTER_MODELS: (0, _jsonlist([gap, base_only]), "")}, argv=["--mode", "e2e"])
        self.assertNotIn("gating", next(c for c in p["checks"] if c["name"] == "aim-profiles"))
        self.assertNotEqual(p["overall"], "ok")
        self.assertNotEqual(code, 0)

    def test_e2e_cpu_only_cluster_does_not_gate_on_a_model_without_profile(self) -> None:
        gap = {"metadata": {"name": "catalog-model"}, "status": {"status": "Ready", "conditions": [
            {"type": "ManagedProfilesReady", "status": "False", "reason": "NoSupportedProfiles"}]}}
        cpu_nodes = {"kubectl get nodes -o json": (0, _jsonlist([{"metadata": {"name": "node-0", "labels": {}}, "status": {"allocatable": {"cpu": "64"}}}]), "")}
        code, p = self._run({**cpu_nodes, self._CLUSTER_MODELS: (0, _jsonlist([gap]), "")}, argv=["--mode", "e2e"])
        check = next(c for c in p["checks"] if c["name"] == "aim-profiles")
        self.assertIs(check["gating"], False)
        self.assertIn("no allocatable GPUs", check["verdict"])

    def test_general_mode_still_gates_on_a_model_without_profile(self) -> None:
        models = {self._CLUSTER_MODELS: (0, _jsonlist([self._cluster_model("any-model", False)]), "")}
        code, p = self._run(models)
        self.assertNotIn("gating", next(c for c in p["checks"] if c["name"] == "aim-profiles"))
        self.assertEqual(p["overall"], "problems")
        self.assertEqual(code, 1)

    def test_e2e_requested_model_without_profile_still_gates(self) -> None:
        models = {self._CLUSTER_MODELS: (0, _jsonlist([self._cluster_model("llama-used", False)]), "")}
        code, p = self._run(models, argv=["--mode", "e2e", "--model", "llama-used"])
        self.assertNotIn("gating", next(c for c in p["checks"] if c["name"] == "aim-profiles"))
        self.assertEqual(code, 1)

    def test_general_mode_ignores_model_flag(self) -> None:
        models = {self._CLUSTER_MODELS: (0, _jsonlist([self._cluster_model("qwen-spare", False)]), "")}
        _, p = self._run(models, argv=["--model", "llama-used"])
        self.assertEqual(self._status_of(p, "aim-profiles"), "warn")

    def test_requested_model_not_ready_is_problem_even_if_another_model_is_ready(self) -> None:
        notavail = {"metadata": {"name": "llama-used"}, "status": {"status": "NotAvailable", "conditions": [
            {"type": "ManagedProfilesReady", "status": "True", "reason": "SupportedProfilesFound"}]}}
        models = {self._CLUSTER_MODELS: (0, _jsonlist([notavail, self._cluster_model("other", True)]), "")}
        _, p = self._run(models, argv=["--mode", "e2e", "--model", "llama-used"])
        self.assertEqual(self._status_of(p, "aim-profiles"), "ok")
        self.assertEqual(self._status_of(p, "aim-ready"), "warn")
        self.assertIn("llama-used(NotAvailable)", next(c["verdict"] for c in p["checks"] if c["name"] == "aim-ready"))

    def test_requested_model_not_ready_is_problem_on_a_gpu_less_cluster(self) -> None:
        notavail = {"metadata": {"name": "llama-used"}, "status": {"status": "NotAvailable", "conditions": [
            {"type": "ManagedProfilesReady", "status": "True", "reason": "SupportedProfilesFound"}]}}
        _, p = self._run({self._CLUSTER_MODELS: (0, _jsonlist([notavail]), ""),
                          "kubectl get nodes -o json": (0, _jsonlist([{"metadata": {"labels": {}}, "status": {"capacity": {"cpu": "8"}, "allocatable": {"cpu": "8"}}}]), "")},
                         argv=["--mode", "e2e", "--model", "llama-used"])
        self.assertEqual(self._status_of(p, "aim-ready"), "warn")

    def test_gpu_less_cluster_without_requested_models_is_still_ok(self) -> None:
        _, p = self._run({"kubectl get nodes -o json": (0, _jsonlist([{"metadata": {"labels": {}}, "status": {"capacity": {"cpu": "8"}, "allocatable": {"cpu": "8"}}}]), "")},
                         argv=["--mode", "e2e"])
        self.assertEqual(self._status_of(p, "aim-ready"), "ok")

    def test_requested_model_ready_satisfies_aim_ready(self) -> None:
        models = {self._CLUSTER_MODELS: (0, _jsonlist([self._cluster_model("llama-used", True)]), "")}
        _, p = self._run(models, argv=["--mode", "e2e", "--model", "llama-used"])
        self.assertEqual(self._status_of(p, "aim-ready"), "ok")

    def test_general_mode_aim_ready_ignores_model_flag(self) -> None:
        models = {self._CLUSTER_MODELS: (0, _jsonlist([self._cluster_model("other", True)]), "")}
        _, p = self._run(models, argv=["--model", "llama-used"])
        self.assertEqual(self._status_of(p, "aim-ready"), "ok")

    def test_requested_model_absent_from_the_cluster_is_problem(self) -> None:
        code, p = self._run(argv=["--mode", "e2e", "--model", "missing-model"])
        self.assertEqual(self._status_of(p, "aim-profiles"), "warn")
        self.assertIn("missing-model", next(c["verdict"] for c in p["checks"] if c["name"] == "aim-profiles"))
        self.assertNotEqual(p["overall"], "ok")

    def test_mixed_present_and_absent_requested_models_is_problem(self) -> None:
        models = {self._CLUSTER_MODELS: (0, _jsonlist([self._cluster_model("llama-used", True)]), "")}
        _, p = self._run(models, argv=["--mode", "e2e", "--model", "llama-used", "--model", "gone"])
        self.assertEqual(self._status_of(p, "aim-profiles"), "warn")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "aim-profiles")
        self.assertIn("gone", verdict)
        self.assertNotIn("llama-used,", verdict)

    def test_requested_model_with_no_cluster_models_at_all_is_problem(self) -> None:
        _, p = self._run({self._CLUSTER_MODELS: (0, _jsonlist([]), "")}, argv=["--mode", "e2e", "--model", "llama-used"])
        self.assertEqual(self._status_of(p, "aim-profiles"), "warn")

    def test_every_requested_model_present_and_ready_is_ok(self) -> None:
        models = {self._CLUSTER_MODELS: (0, _jsonlist([self._cluster_model("llama-used", True), self._cluster_model("qwen-spare", True)]), "")}
        _, p = self._run(models, argv=["--mode", "e2e", "--model", "llama-used", "--model", "qwen-spare"])
        self.assertEqual(self._status_of(p, "aim-profiles"), "ok")

    def test_model_selection_is_by_exact_name(self) -> None:
        models = {self._CLUSTER_MODELS: (0, _jsonlist([self._cluster_model("llama", True), self._cluster_model("llama-old", False)]), "")}
        _, p = self._run(models, argv=["--mode", "e2e", "--model", "llama"])
        self.assertEqual(self._status_of(p, "aim-profiles"), "ok")

    def test_requested_name_only_a_substring_of_a_cluster_model_is_absent(self) -> None:
        models = {self._CLUSTER_MODELS: (0, _jsonlist([self._cluster_model("llama-old", True)]), "")}
        _, p = self._run(models, argv=["--mode", "e2e", "--model", "llama"])
        self.assertEqual(self._status_of(p, "aim-profiles"), "warn")

    def test_requested_failed_namespaced_model_in_e2e_namespace_blocks(self) -> None:
        models = {self._AIMMODELS: (0, _jsonlist([self._aim_model("e2e-apiserver-testing", "llama", "Failed")]), "")}
        _, p = self._run(models, argv=["--mode", "e2e", "--model", "llama"])
        self.assertEqual(self._status_of(p, "aim-model-health"), "warn")

    def test_e2e_longhorn_count_excludes_healthy_volumes_elsewhere(self) -> None:
        vols = [self._vol("a", "demo", "healthy", "attached"), self._vol("b", "demo", "healthy", "attached"), self._vol("c", "e2e-x", "healthy", "attached")]
        _, p = self._run({self._LH: (0, _jsonlist(vols), "")}, argv=["--mode", "e2e"])
        self.assertIn("all 1 Longhorn volume(s) in scope", next(c["verdict"] for c in p["checks"] if c["name"] == "longhorn-health"))

    def test_leftover_degraded_model_in_e2e_namespace_does_not_gate_despite_unrelated_model_filter(self) -> None:
        models = {self._AIMMODELS: (0, _jsonlist([self._aim_model("e2e-apiserver-testing", "broken", "Degraded")]), "")}
        _, p = self._run(models, argv=["--mode", "e2e", "--model", "llama-used"])
        self.assertEqual(self._status_of(p, "aim-model-health"), "ok")

    def test_unbound_unhealthy_longhorn_volume_gates_in_e2e_mode(self) -> None:
        vol = {"metadata": {"name": "v"}, "status": {"robustness": "faulted", "state": "detached", "kubernetesStatus": {}}}
        _, p = self._run({self._LH: (0, _jsonlist([vol]), "")}, argv=["--mode", "e2e"])
        self.assertEqual(self._status_of(p, "longhorn-health"), "warn")

    def test_general_mode_longhorn_verdict_does_not_claim_scope(self) -> None:
        _, p = self._run()
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "longhorn-health")
        self.assertNotIn("in scope", verdict)

    def test_volume_pod_without_a_data_mount_is_inconclusive(self) -> None:
        pods = [*_SEAWEED_HEALTHY[:-1], _seaweed_pod("seaweed-volume-2")]
        _, p = self._run({"kubectl get pods -n seaweedfs-instance -o json": (0, _jsonlist(pods), "")})
        self.assertEqual(self._status_of(p, "object-store-fill"), "inconclusive")

    def test_fill_reads_volume_list_from_the_ready_master_not_a_fixed_name(self) -> None:
        pods = [_seaweed_pod("seaweed-master-0", ready=False), _seaweed_pod("seaweed-master-1"), *_SEAWEED_HEALTHY[1:]]
        _, p = self._run({"kubectl get pods -n seaweedfs-instance -o json": (0, _jsonlist(pods), ""),
                          # The not-Ready master answers with a failure, so only the Ready one can produce OK.
                          self._WEED: (1, "", "unable to upgrade connection: container not found"),
                          "kubectl exec -n seaweedfs-instance seaweed-master-1 -- sh -c echo volume.list | weed shell": _weed_volumes()})
        self.assertEqual(self._status_of(p, "object-store-fill"), "ok")

    def test_minio_only_cluster_with_absent_seaweed_namespace_is_healthy_for_object_store(self) -> None:
        notfound = (1, "", 'Error from server (NotFound): namespaces "seaweedfs-instance" not found')
        _, p = self._run({"kubectl get pods -n seaweedfs-instance -o json": notfound,
                          "kubectl get ns seaweedfs-instance": notfound,
                          "kubectl get pods -n minio-tenant-default -o json": (0, _jsonlist([_seaweed_pod("minio-pool-0-0")]), "")})
        self.assertEqual(self._status_of(p, "object-storage"), "ok")
        self.assertEqual(self._status_of(p, "object-store-fill"), "ok")

    def test_unreadable_seaweed_namespace_stays_inconclusive_for_fill(self) -> None:
        _, p = self._run({"kubectl get pods -n seaweedfs-instance -o json": (1, "", "Error from server (Forbidden): pods is forbidden")})
        self.assertEqual(self._status_of(p, "object-store-fill"), "inconclusive")

    def test_fill_measures_every_data_mount_of_a_volume_server(self) -> None:
        pod = _seaweed_pod("seaweed-volume-0", data_mount=True)
        pod["spec"]["volumes"].append({"name": "mount1", "persistentVolumeClaim": {"claimName": "mount1-v0"}})
        pod["spec"]["containers"][0]["volumeMounts"].append({"name": "mount1", "mountPath": "/data1/"})
        pods = [*_SEAWEED_HEALTHY[:-3], pod, *_SEAWEED_HEALTHY[-2:]]
        _, p = self._run({"kubectl get pods -n seaweedfs-instance -o json": (0, _jsonlist(pods), ""),
                          self._DF + "0 -- df -P /data1/": _df(97)})
        self.assertEqual(self._status_of(p, "object-store-fill"), "warn")
        self.assertIn("seaweed-volume-0 /data1/ 97%", self._verdict_of(p, "object-store-fill"))

    def test_terminating_seaweed_pod_is_not_ready(self) -> None:
        pod = _seaweed_pod("seaweed-s3-abc")
        pod["metadata"]["deletionTimestamp"] = "2026-01-01T00:00:00Z"
        _, p = self._run({"kubectl get pods -n seaweedfs-instance -o json": (0, _jsonlist([*_SEAWEED_HEALTHY[:2], pod, *_SEAWEED_HEALTHY[3:]]), "")})
        self.assertEqual(self._status_of(p, "object-storage"), "warn")

    def test_fill_without_a_ready_master_is_inconclusive(self) -> None:
        pods = [_seaweed_pod("seaweed-master-0", ready=False), *_SEAWEED_HEALTHY[1:]]
        _, p = self._run({"kubectl get pods -n seaweedfs-instance -o json": (0, _jsonlist(pods), "")})
        self.assertEqual(self._status_of(p, "object-store-fill"), "inconclusive")
        self.assertIn("no Ready SeaweedFS master", next(c["verdict"] for c in p["checks"] if c["name"] == "object-store-fill"))

    def test_fresh_topology_with_no_volumes_yet_is_zero_usage(self) -> None:
        self.assertEqual(ec._parse_weed_volume_list("Topology volumeSizeLimit:1000 MB\n", "default-bucket"), (0, 0))
        self.assertIsNone(ec._parse_weed_volume_list("garbage", "default-bucket"))
        _, p = self._run({self._WEED: (0, "Topology volumeSizeLimit:1000 MB\n", "")})
        self.assertEqual(self._status_of(p, "object-store-fill"), "ok")

    def test_a_replicated_volume_with_one_read_only_replica_is_not_writable(self) -> None:
        text = ("Topology volumeSizeLimit:1000 MB\n"
                '  volume id:1  size:10  collection:"default-bucket"  file_count:1  version:3 read_only:true\n'
                '  volume id:1  size:10  collection:"default-bucket"  file_count:1  version:3\n')
        self.assertEqual(ec._parse_weed_volume_list(text, "default-bucket"), (1, 0))
        self.assertEqual(ec._parse_weed_volume_list("\n".join(reversed(text.splitlines())), "default-bucket"), (1, 0))
        healthy = text.replace(" read_only:true", "")
        self.assertEqual(ec._parse_weed_volume_list(healthy, "default-bucket"), (1, 1))

    def test_mixed_collections_in_one_listing_are_told_apart(self) -> None:
        text = ("Topology volumeSizeLimit:1000 MB\n"
                f'  volume id:1  size:{_LIMIT_BYTES}  collection:"default-bucket"  file_count:1\n'
                '  volume id:2  size:10  collection:"other"  file_count:1\n')
        self.assertEqual(ec._parse_weed_volume_list(text, "default-bucket"), (1, 0))
        self.assertEqual(ec._parse_weed_volume_list(text, "other"), (1, 1))

    def test_text_output_marks_a_non_gating_check_informational(self) -> None:
        results = [ec.CheckResult("cilium-mtu", ec.INCONCLUSIVE, "auto-detected", gating=False), ec.CheckResult("x", ec.OK, "fine")]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ec.emit(results, "ok", False)
        lines = out.getvalue().splitlines()
        self.assertIn("[informational in e2e mode, not gating]", next(ln for ln in lines if "cilium-mtu" in ln))
        self.assertNotIn("informational", next(ln for ln in lines if " x:" in ln))
        self.assertIn("SUMMARY: warnings=0 inconclusive=0", out.getvalue())

    _AIMMODELS = "kubectl get aimmodels.aim.eai.amd.com -A -o json"

    @staticmethod
    def _aim_model(ns: str, name: str, status: str) -> dict[str, Any]:
        return {"metadata": {"namespace": ns, "name": name}, "status": {"status": status}}

    def test_failed_model_outside_e2e_namespaces_does_not_block_e2e(self) -> None:
        _, p = self._run({self._AIMMODELS: (0, _jsonlist([self._aim_model("demo", "m", "Failed")]), "")}, argv=["--mode", "e2e"])
        self.assertEqual(self._status_of(p, "aim-model-health"), "ok")

    def test_leftover_failed_model_in_e2e_namespace_does_not_block_e2e(self) -> None:
        _, p = self._run({self._AIMMODELS: (0, _jsonlist([self._aim_model("e2e-apiserver-testing", "m", "Failed")]), "")}, argv=["--mode", "e2e"])
        self.assertEqual(self._status_of(p, "aim-model-health"), "ok")

    def test_failed_model_in_selected_e2e_test_namespace_blocks_e2e(self) -> None:
        _, p = self._run({
            self._AIMMODELS: (0, _jsonlist([self._aim_model("e2e-mine", "m", "Failed")]), ""),
            "kubectl auth can-i create aimartifacts.aim.eai.amd.com -n e2e-mine": (0, "yes", ""),
            "kubectl get localqueues.kueue.x-k8s.io -n e2e-mine -o json": (0, _jsonlist([{"spec": {"clusterQueue": "project-queue"}}]), ""),
        }, argv=["--mode", "e2e", "--test-namespace", "e2e-mine"])
        self.assertEqual(self._status_of(p, "aim-model-health"), "warn")

    def test_failed_model_in_platform_namespace_blocks_e2e(self) -> None:
        _, p = self._run({self._AIMMODELS: (0, _jsonlist([self._aim_model("aiwb", "m", "Failed")]), "")}, argv=["--mode", "e2e"])
        self.assertEqual(self._status_of(p, "aim-model-health"), "warn")

    def test_failed_model_anywhere_blocks_general(self) -> None:
        _, p = self._run({self._AIMMODELS: (0, _jsonlist([self._aim_model("demo", "m", "Failed")]), "")})
        self.assertEqual(self._status_of(p, "aim-model-health"), "warn")

    def test_gpu_exporter_selector_matches_the_operator_label(self) -> None:
        self.assertIn("metrics-exporter", ec._GPU_EXPORTER_SELECTOR.split("(")[1].split(","))
        self.assertIn("device-metrics-exporter", ec._GPU_EXPORTER_SELECTOR)

    def test_minio_seaweed_cluster_with_ready_pods_is_ok(self) -> None:
        # Observed on a real cluster: no minio-tenant-default namespace, SeaweedFS Running in seaweedfs-instance.
        pods = [{"metadata": {"name": n}, "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}]}}
                for n in ("seaweed-filer-0", "seaweed-master-0", "seaweed-s3-78bc5645bf-qs4wh", "seaweed-volume-0")]
        _, p = self._run({
            "kubectl get ns minio-tenant-default": (1, "", 'namespaces "minio-tenant-default" not found'),
            "kubectl get ns seaweedfs-instance": (0, "seaweedfs-instance", ""),
            "kubectl get pods -n seaweedfs-instance -o json": (0, _jsonlist(pods), ""),
        })
        self.assertEqual(self._status_of(p, "object-storage"), "ok")
        self.assertIn("SeaweedFS", self._verdict_of(p, "object-storage"))

    def test_minio_seaweed_cluster_with_unready_pod_is_problem(self) -> None:
        pods = [*_SEAWEED_HEALTHY[:2], _seaweed_pod("seaweed-s3-0", ready=False), *_SEAWEED_HEALTHY[3:]]
        _, p = self._run({
            "kubectl get ns minio-tenant-default": (1, "", 'namespaces "minio-tenant-default" not found'),
            "kubectl get ns seaweedfs-instance": (0, "seaweedfs-instance", ""),
            "kubectl get pods -n seaweedfs-instance -o json": (0, _jsonlist(pods), ""),
        })
        self.assertEqual(self._status_of(p, "object-storage"), "warn")
        self.assertIn("seaweed-s3-0", self._verdict_of(p, "object-storage"))

    def test_aiwb_openbao_store_not_ready_is_problem(self) -> None:
        # minio-credentials is minted per-project at test time from openbao-secret-store,
        # so the pre-run signal is that the store is Ready (not a pre-existing per-ns secret).
        _, p = self._run({"kubectl get clustersecretstores.external-secrets.io openbao-secret-store -o json": (0, json.dumps({"status": {"conditions": [{"type": "Ready", "status": "False"}]}}), "")})
        self.assertEqual(self._status_of(p, "object-storage"), "warn")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "object-storage")
        self.assertIn("openbao-secret-store", verdict)

    def test_aiwb_openbao_store_absent_is_problem(self) -> None:
        _, p = self._run({"kubectl get clustersecretstores.external-secrets.io openbao-secret-store -o json": (1, "", 'clustersecretstores.external-secrets.io "openbao-secret-store" not found')})
        self.assertEqual(self._status_of(p, "object-storage"), "warn")

    def test_aiwb_openbao_store_unreadable_is_inconclusive(self) -> None:
        _, p = self._run({"kubectl get clustersecretstores.external-secrets.io openbao-secret-store -o json": (1, "", "Error from server (Forbidden)")})
        self.assertEqual(self._status_of(p, "object-storage"), "inconclusive")

    # ---- aimartifact rbac ----
    def test_aimartifact_cannot_create_is_problem(self) -> None:
        _, p = self._run({"kubectl auth can-i create aimartifacts.aim.eai.amd.com -n e2e-apiserver-testing": (1, "no", "")})
        self.assertEqual(self._status_of(p, "aimartifact-rbac"), "warn")

    def test_aimartifact_can_create_is_ok(self) -> None:
        _, p = self._run()
        self.assertEqual(self._status_of(p, "aimartifact-rbac"), "ok")

    def test_aimartifact_crd_absent_is_inconclusive(self) -> None:
        _, p = self._run({"kubectl get crd aimartifacts.aim.eai.amd.com": (1, "", "not found")})
        self.assertEqual(self._status_of(p, "aimartifact-rbac"), "inconclusive")

    def test_aimartifact_unevaluable_is_inconclusive(self) -> None:
        # A can-i that errors without a yes/no answer must be inconclusive, not a silent pass.
        _, p = self._run({"kubectl auth can-i create aimartifacts.aim.eai.amd.com -n e2e-apiserver-testing": (1, "", "error: unable to evaluate")})
        self.assertEqual(self._status_of(p, "aimartifact-rbac"), "inconclusive")

    def test_test_namespace_is_discovered_from_existing_e2e_namespaces(self) -> None:
        # Observed: no e2e-apiserver-testing namespace; every real e2e-* namespace has a LocalQueue.
        ns = _jsonlist([{"metadata": {"name": n}} for n in ("airm", "e2e-aaa-no-queue", "e2e-cu-testing", "kube-system")])
        lqs = _jsonlist([{"metadata": {"namespace": "e2e-cu-testing", "name": "e2e-cu-testing"}}])
        _, p = self._run({
            "kubectl get namespaces -o json": (0, ns, ""),
            "kubectl get localqueues.kueue.x-k8s.io -A -o json": (0, lqs, ""),
            "kubectl auth can-i create aimartifacts.aim.eai.amd.com -n e2e-cu-testing": (0, "yes", ""),
            "kubectl get localqueues.kueue.x-k8s.io -n e2e-cu-testing -o json": (0, _jsonlist([{"metadata": {"name": "e2e-cu-testing"}, "spec": {"clusterQueue": "project-queue"}}]), ""),
        })
        self.assertEqual(self._status_of(p, "aimartifact-rbac"), "ok")
        self.assertEqual(self._status_of(p, "gpu-schedulable"), "ok")
        self.assertIn("e2e-cu-testing", self._verdict_of(p, "gpu-schedulable"))

    def test_no_e2e_namespace_means_nothing_to_check_not_a_failure(self) -> None:
        _, p = self._run({"kubectl get namespaces -o json": (0, _jsonlist([{"metadata": {"name": "airm"}}]), "")})
        self.assertEqual(self._status_of(p, "aimartifact-rbac"), "ok")
        self.assertEqual(self._status_of(p, "gpu-schedulable"), "ok")
        self.assertIn("no e2e-* namespace exists", self._verdict_of(p, "gpu-schedulable"))

    def test_runner_own_namespaces_are_not_picked_as_test_namespace(self) -> None:
        ns = _jsonlist([{"metadata": {"name": n}} for n in ("airm", "e2e-runner", "e2e-test-runner")])
        _, p = self._run({"kubectl get namespaces -o json": (0, ns, "")})
        self.assertEqual(self._status_of(p, "gpu-schedulable"), "ok")
        self.assertIn("no e2e-* namespace exists", self._verdict_of(p, "gpu-schedulable"))

    def _discover(self, namespaces: list[dict], queued: list[str]) -> dict:
        # Every namespace not listed in `queued` has an empty LocalQueue list, whatever the default fixtures say.
        ns = _jsonlist(namespaces)
        lqs = _jsonlist([{"metadata": {"namespace": q, "name": q}} for q in queued])
        stubs = {
            "kubectl get namespaces -o json": (0, ns, ""),
            "kubectl get localqueues.kueue.x-k8s.io -A -o json": (0, lqs, ""),
        }
        for q in queued:
            stubs[f"kubectl auth can-i create aimartifacts.aim.eai.amd.com -n {q}"] = (0, "yes", "")
            stubs[f"kubectl get localqueues.kueue.x-k8s.io -n {q} -o json"] = (0, _jsonlist([{"metadata": {"name": q}, "spec": {"clusterQueue": "project-queue"}}]), "")
        for name in [n["metadata"]["name"] for n in namespaces]:
            stubs.setdefault(f"kubectl get localqueues.kueue.x-k8s.io -n {name} -o json", (0, _jsonlist([]), ""))
        _, p = self._run(stubs)
        return p

    @staticmethod
    def _terminating(name: str) -> dict:
        return {"metadata": {"name": name, "deletionTimestamp": "2026-10-23T14:47:00Z"}, "status": {"phase": "Terminating"}}

    def test_terminating_leftover_namespace_is_not_picked_when_another_holds_a_queue(self) -> None:
        p = self._discover(
            [self._terminating("e2e-apiserver-proj-aaa"), {"metadata": {"name": "e2e-runner"}}, {"metadata": {"name": "e2e-apiserver-testing"}}],
            ["e2e-apiserver-proj-aaa", "e2e-runner", "e2e-apiserver-testing"],
        )
        self.assertEqual(self._status_of(p, "gpu-schedulable"), "ok")
        self.assertIn("e2e-apiserver-testing", self._verdict_of(p, "gpu-schedulable"))

    def test_only_terminating_and_runner_namespaces_means_nothing_to_check(self) -> None:
        p = self._discover(
            [self._terminating("e2e-apiserver-proj-aaa"), {"metadata": {"name": "e2e-runner"}}, {"metadata": {"name": "e2e-test-runner"}}],
            ["e2e-runner"],
        )
        self.assertEqual(self._status_of(p, "gpu-schedulable"), "ok")
        self.assertIn("no e2e-* namespace exists", self._verdict_of(p, "gpu-schedulable"))

    def test_lane_project_namespace_without_a_queue_is_not_blamed(self) -> None:
        p = self._discover([{"metadata": {"name": "e2e-apiserver-proj-bbb"}}, {"metadata": {"name": "e2e-runner"}}], [])
        self.assertEqual(self._status_of(p, "gpu-schedulable"), "ok")
        self.assertIn("no e2e-* namespace exists", self._verdict_of(p, "gpu-schedulable"))

    def test_configured_test_namespace_without_a_queue_is_reported(self) -> None:
        p = self._discover([{"metadata": {"name": "e2e-apiserver-proj-bbb"}}, {"metadata": {"name": "e2e-apiserver-testing"}}], [])
        self.assertEqual(self._status_of(p, "gpu-schedulable"), "warn")
        self.assertIn("e2e-apiserver-testing has no LocalQueue", self._verdict_of(p, "gpu-schedulable"))

    def test_unreadable_localqueue_list_is_inconclusive_not_nothing_to_check(self) -> None:
        _, p = self._run({
            "kubectl get namespaces -o json": (0, _jsonlist([{"metadata": {"name": "e2e-cu-testing"}}]), ""),
            "kubectl get localqueues.kueue.x-k8s.io -A -o json": (1, "", "Error from server (Forbidden): localqueues is forbidden"),
        })
        self.assertEqual(self._status_of(p, "gpu-schedulable"), "inconclusive")
        self.assertEqual(self._status_of(p, "aimartifact-rbac"), "inconclusive")

    def test_unreadable_namespace_list_keeps_test_namespace_checks_inconclusive(self) -> None:
        _, p = self._run({"kubectl get namespaces -o json": (1, "", "Error from server (Forbidden): namespaces is forbidden")})
        self.assertEqual(self._status_of(p, "aimartifact-rbac"), "inconclusive")
        self.assertEqual(self._status_of(p, "gpu-schedulable"), "inconclusive")

    def test_aimartifact_respects_test_namespace(self) -> None:
        _, p = self._run(
            {
                "kubectl auth can-i create aimartifacts.aim.eai.amd.com -n custom-ns": (1, "no", ""),
                "kubectl get localqueues.kueue.x-k8s.io -n custom-ns -o json": (0, _jsonlist([{"spec": {"clusterQueue": "project-queue"}}]), ""),
            },
            argv=["--test-namespace", "custom-ns"],
        )
        self.assertEqual(self._status_of(p, "aimartifact-rbac"), "warn")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "aimartifact-rbac")
        self.assertIn("custom-ns", verdict)

    # ---- eai-e2e-rbac ----
    def test_e2e_rbac_complete_is_ok(self) -> None:
        _, p = self._run()
        self.assertEqual(self._status_of(p, "eai-e2e-rbac"), "ok")

    def test_e2e_rbac_missing_collection_list_is_problem(self) -> None:
        # The custom-model precision rounds read both collections back with kubectl to confirm the
        # project is empty before the next round. A role carrying only get reads one named object,
        # so the suite would 403 mid-run on a cluster this check would otherwise call healthy.
        rules = [
            {"apiGroups": ["aim.eai.amd.com"], "resources": ["aimartifacts"], "verbs": ["get", "create", "patch"]},
            {"apiGroups": ["aim.eai.amd.com"], "resources": ["aimprofiles"], "verbs": ["get", "list"]},
            {"apiGroups": ["aim.eai.amd.com"], "resources": ["aimmodels"], "verbs": ["get", "create", "patch", "delete"]},
            {"apiGroups": ["aim.eai.amd.com"], "resources": ["aimmodels/status"], "verbs": ["get", "patch"]},
            {"apiGroups": ["aim.eai.amd.com"], "resources": ["aimservices"], "verbs": ["get", "create", "patch", "delete"]},
        ]
        _, p = self._run({"kubectl get clusterrole e2e-aim-test-author -o json": (0, json.dumps({"rules": rules}), "")})
        self.assertEqual(self._status_of(p, "eai-e2e-rbac"), "warn")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "eai-e2e-rbac")
        self.assertIn("aimmodels missing list", verdict)
        self.assertIn("aimservices missing list", verdict)

    def test_e2e_rbac_role_absent_is_problem(self) -> None:
        # The ~20-failure night: the ClusterRole was simply not applied to the release.
        _, p = self._run({"kubectl get clusterrole e2e-aim-test-author -o json": (1, "", 'clusterroles.rbac.authorization.k8s.io "e2e-aim-test-author" not found')})
        self.assertEqual(self._status_of(p, "eai-e2e-rbac"), "warn")

    def test_e2e_rbac_role_unreadable_is_inconclusive(self) -> None:
        # A forbidden/API error is not proof the role is missing.
        _, p = self._run({"kubectl get clusterrole e2e-aim-test-author -o json": (1, "", "forbidden")})
        self.assertEqual(self._status_of(p, "eai-e2e-rbac"), "inconclusive")

    def test_e2e_rbac_missing_status_subresource_verb_is_problem(self) -> None:
        # aimmodels/status patch is what stages a Ready model for fine-tuning cases; granting
        # aimmodels alone does NOT cover the subresource, and the suite fails mid-run.
        rules = [r for r in _E2E_RULES_COMPLETE if r["resources"] != ["aimmodels/status"]]
        _, p = self._run({"kubectl get clusterrole e2e-aim-test-author -o json": (0, json.dumps({"rules": rules}), "")})
        self.assertEqual(self._status_of(p, "eai-e2e-rbac"), "warn")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "eai-e2e-rbac")
        self.assertIn("aimmodels/status", verdict)

    def test_e2e_rbac_partial_verbs_is_problem(self) -> None:
        # A role that can create but not delete leaves the UI copy suite failing at cleanup.
        rules = [
            dict(r, verbs=["get", "create"]) if r["resources"] == ["aimmodels"] else r
            for r in _E2E_RULES_COMPLETE
        ]
        _, p = self._run({"kubectl get clusterrole e2e-aim-test-author -o json": (0, json.dumps({"rules": rules}), "")})
        self.assertEqual(self._status_of(p, "eai-e2e-rbac"), "warn")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "eai-e2e-rbac")
        self.assertIn("delete", verdict)

    def test_e2e_rbac_missing_aimservices_is_problem(self) -> None:
        # The adapter/custom-model/adapter-serving suites author AIMService CRs as the test identity;
        # granting only the other resources gives a green check while those suites still 403 mid-run.
        rules = [r for r in _E2E_RULES_COMPLETE if r["resources"] != ["aimservices"]]
        _, p = self._run({"kubectl get clusterrole e2e-aim-test-author -o json": (0, json.dumps({"rules": rules}), "")})
        self.assertEqual(self._status_of(p, "eai-e2e-rbac"), "warn")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "eai-e2e-rbac")
        self.assertIn("aimservices", verdict)

    def test_e2e_rbac_wildcard_rule_is_accepted(self) -> None:
        # A cluster granting the group wholesale satisfies every required verb; flagging it would
        # be a false positive.
        rules = [{"apiGroups": ["*"], "resources": ["*"], "verbs": ["*"]}]
        _, p = self._run({"kubectl get clusterrole e2e-aim-test-author -o json": (0, json.dumps({"rules": rules}), "")})
        self.assertEqual(self._status_of(p, "eai-e2e-rbac"), "ok")

    def test_e2e_rbac_star_subresource_wildcard_covers_status(self) -> None:
        # The real RBAC subresource wildcard is "*/status" (grants that subresource on all
        # resources), which the Kubernetes authorizer honours; it satisfies aimmodels/status.
        rules = [
            {"apiGroups": ["aim.eai.amd.com"], "resources": ["aimartifacts"], "verbs": ["get", "create", "patch"]},
            {"apiGroups": ["aim.eai.amd.com"], "resources": ["aimprofiles"], "verbs": ["get", "list"]},
            {"apiGroups": ["aim.eai.amd.com"], "resources": ["aimmodels"], "verbs": ["get", "list", "create", "patch", "delete"]},
            {"apiGroups": ["aim.eai.amd.com"], "resources": ["*/status"], "verbs": ["get", "patch"]},
            {"apiGroups": ["aim.eai.amd.com"], "resources": ["aimservices"], "verbs": ["get", "list", "create", "patch", "delete"]},
        ]
        _, p = self._run({"kubectl get clusterrole e2e-aim-test-author -o json": (0, json.dumps({"rules": rules}), "")})
        self.assertEqual(self._status_of(p, "eai-e2e-rbac"), "ok")

    def test_e2e_rbac_parent_slash_star_does_not_cover_status(self) -> None:
        # "aimmodels/*" is NOT a real RBAC form — the API server would deny aimmodels/status — so the
        # check must NOT treat it as covering the subresource (else a false pass on the headline bug).
        rules = [
            {"apiGroups": ["aim.eai.amd.com"], "resources": ["aimartifacts"], "verbs": ["get", "create", "patch"]},
            {"apiGroups": ["aim.eai.amd.com"], "resources": ["aimprofiles"], "verbs": ["get", "list"]},
            {"apiGroups": ["aim.eai.amd.com"], "resources": ["aimmodels", "aimmodels/*"], "verbs": ["get", "list", "create", "patch", "delete"]},
            {"apiGroups": ["aim.eai.amd.com"], "resources": ["aimservices"], "verbs": ["get", "list", "create", "patch", "delete"]},
        ]
        _, p = self._run({"kubectl get clusterrole e2e-aim-test-author -o json": (0, json.dumps({"rules": rules}), "")})
        self.assertEqual(self._status_of(p, "eai-e2e-rbac"), "warn")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "eai-e2e-rbac")
        self.assertIn("aimmodels/status", verdict)

    def test_e2e_rbac_binding_absent_is_problem(self) -> None:
        # A complete role that is bound to nobody grants nothing.
        _, p = self._run({"kubectl get clusterrolebinding e2e-aim-test-author -o json": (1, "", "not found")})
        self.assertEqual(self._status_of(p, "eai-e2e-rbac"), "warn")

    def test_e2e_rbac_binding_readable_but_errored_is_inconclusive(self) -> None:
        # Role is complete, but the binding read fails for a non-not-found reason (Forbidden/API
        # error): the identity is unconfirmed, so INCONCLUSIVE — never a silent pass.
        _, p = self._run({"kubectl get clusterrolebinding e2e-aim-test-author -o json": (1, "", "Error from server (Forbidden)")})
        self.assertEqual(self._status_of(p, "eai-e2e-rbac"), "inconclusive")

    def test_e2e_rbac_binding_without_oidc_user_is_problem(self) -> None:
        # Bound only to a ServiceAccount, the human OIDC test identity still gets nothing. The
        # message must name the actual subject, not render "(subjects: none)".
        _, p = self._run({"kubectl get clusterrolebinding e2e-aim-test-author -o json": (0, json.dumps({
            "roleRef": {"kind": "ClusterRole", "name": "e2e-aim-test-author"},
            "subjects": [{"kind": "ServiceAccount", "name": "runner", "namespace": "e2e"}],
        }), "")})
        self.assertEqual(self._status_of(p, "eai-e2e-rbac"), "warn")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "eai-e2e-rbac")
        self.assertIn("ServiceAccount/runner", verdict)
        self.assertNotIn("subjects: none", verdict)

    def test_e2e_rbac_binding_to_wrong_role_is_problem(self) -> None:
        _, p = self._run({"kubectl get clusterrolebinding e2e-aim-test-author -o json": (0, json.dumps({
            "roleRef": {"kind": "ClusterRole", "name": "some-other-role"},
            "subjects": [{"kind": "User", "name": "oidc:devuser@example.com"}],
        }), "")})
        self.assertEqual(self._status_of(p, "eai-e2e-rbac"), "warn")

    def test_e2e_rbac_name_restricted_rule_does_not_cover_dynamic_objects(self) -> None:
        # A resourceNames-restricted rule grants only named objects; the suites create arbitrary
        # AIM objects, so it must not count — else the check is OK while the suite 403s.
        rules = [dict(r, resourceNames=["one-fixed-name"]) for r in _E2E_RULES_COMPLETE]
        _, p = self._run({"kubectl get clusterrole e2e-aim-test-author -o json": (0, json.dumps({"rules": rules}), "")})
        self.assertEqual(self._status_of(p, "eai-e2e-rbac"), "warn")

    def test_e2e_rbac_expected_oidc_user_matched_is_ok(self) -> None:
        _, p = self._run(argv=["--e2e-oidc-user", "devuser@example.com"])
        self.assertEqual(self._status_of(p, "eai-e2e-rbac"), "ok")

    def test_e2e_rbac_expected_oidc_user_mismatch_is_problem(self) -> None:
        # A complete binding to a DIFFERENT OIDC user would otherwise pass while the real runner 403s.
        _, p = self._run(argv=["--e2e-oidc-user", "someone-else@example.com"])
        self.assertEqual(self._status_of(p, "eai-e2e-rbac"), "warn")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "eai-e2e-rbac")
        self.assertIn("someone-else@example.com", verdict)

    def test_e2e_rbac_expected_oidc_user_legacy_prefix_matched_is_ok(self) -> None:
        # The chart also binds the legacy no-colon 'oidc<user>' form; either satisfies the match.
        _, p = self._run(
            {"kubectl get clusterrolebinding e2e-aim-test-author -o json": (0, json.dumps({
                "roleRef": {"kind": "ClusterRole", "name": "e2e-aim-test-author"},
                "subjects": [{"kind": "User", "name": "oidcdevuser@example.com"}],
            }), "")},
            argv=["--e2e-oidc-user", "devuser@example.com"],
        )
        self.assertEqual(self._status_of(p, "eai-e2e-rbac"), "ok")

    # ---- airm-quota-health ----
    def test_airm_projects_healthy_is_ok(self) -> None:
        _, p = self._run()
        self.assertEqual(self._status_of(p, "airm-quota-health"), "ok")

    def test_airm_no_projects_is_ok(self) -> None:
        _, p = self._run({"kubectl get namespaces -l airm.silogen.ai/project-id -o json": (0, _jsonlist([]), "")})
        self.assertEqual(self._status_of(p, "airm-quota-health"), "ok")

    def test_airm_project_stuck_terminating_is_problem(self) -> None:
        # The finalizer-race signature: deletion started but an AIRM finalizer still holds it.
        _, p = self._run({"kubectl get namespaces -l airm.silogen.ai/project-id -o json": (0, _jsonlist([
            {"metadata": {"name": "proj-a", "deletionTimestamp": _ts_ago(600),
                          "finalizers": ["airm.silogen.ai/namespace-finalizer"]}},
        ]), "")})
        self.assertEqual(self._status_of(p, "airm-quota-health"), "warn")

    def test_airm_project_recently_deleting_with_airm_finalizer_is_ok(self) -> None:
        # Holding the finalizer is normal during the five-minute deletion grace.
        _, p = self._run({"kubectl get namespaces -l airm.silogen.ai/project-id -o json": (0, _jsonlist([
            {"metadata": {"name": "proj-a", "deletionTimestamp": _ts_ago(5),
                          "finalizers": ["airm.silogen.ai/namespace-finalizer"]}},
        ]), "")})
        self.assertEqual(self._status_of(p, "airm-quota-health"), "ok")

    def test_airm_project_unparseable_deletion_time_is_inconclusive(self) -> None:
        _, p = self._run({"kubectl get namespaces -l airm.silogen.ai/project-id -o json": (0, _jsonlist([
            {"metadata": {"name": "proj-a", "deletionTimestamp": "not-a-time",
                          "finalizers": ["airm.silogen.ai/namespace-finalizer"]}},
        ]), "")})
        self.assertEqual(self._status_of(p, "airm-quota-health"), "inconclusive")

    def test_airm_project_active_zero_quota_can_borrow_from_cohort(self) -> None:
        # AIRM puts every project queue in the kaiwo cohort with borrowing enabled. Zero local
        # nominalQuota means no guarantee, not no admission; quota-preemption.robot verifies this.
        _, p = self._run({"kubectl get clusterqueues.kueue.x-k8s.io -o json": (0, _jsonlist([
            {"metadata": {"name": "proj-a"}, "spec": {"cohort": "kaiwo", "resourceGroups": [{"flavors": [{"resources": [
                {"name": "cpu", "nominalQuota": "0"}, {"name": "memory", "nominalQuota": "0"},
            ]}]}]}, "status": {"conditions": [{"type": "Active", "status": "True"}]}},
        ]), "")})
        self.assertEqual(self._status_of(p, "airm-quota-health"), "ok")

    def test_airm_stuck_deletion_and_missing_quota_reported_together(self) -> None:
        _, p = self._run({
            "kubectl get namespaces -l airm.silogen.ai/project-id -o json": (0, _jsonlist([
                {"metadata": {"name": "old", "deletionTimestamp": _ts_ago(600), "finalizers": ["airm.silogen.ai/namespace-finalizer"]}},
                {"metadata": {"name": "live"}},
            ]), ""),
            "kubectl get clusterqueues.kueue.x-k8s.io -o json": (0, _jsonlist([]), ""),
        })
        self.assertEqual(self._status_of(p, "airm-quota-health"), "warn")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "airm-quota-health")
        self.assertIn("old(stuck deleting", verdict)
        self.assertIn("live(no ClusterQueue)", verdict)

    def test_airm_project_deleting_without_airm_finalizer_is_ok(self) -> None:
        # A namespace mid-deletion held only by Kubernetes' own finalizer is deleting normally.
        _, p = self._run({"kubectl get namespaces -l airm.silogen.ai/project-id -o json": (0, _jsonlist([
            {"metadata": {"name": "proj-a", "deletionTimestamp": _ts_ago(5), "finalizers": ["kubernetes"]}},
        ]), "")})
        self.assertEqual(self._status_of(p, "airm-quota-health"), "ok")

    def test_airm_project_without_clusterqueue_is_problem(self) -> None:
        _, p = self._run({"kubectl get clusterqueues.kueue.x-k8s.io -o json": (0, _jsonlist([
            {"spec": {"resourceGroups": [{"flavors": [{"resources": [{"name": "amd.com/gpu", "nominalQuota": "8"}]}]}]}},
        ]), "")})
        self.assertEqual(self._status_of(p, "airm-quota-health"), "warn")

    def test_airm_project_clusterqueue_not_active_is_problem(self) -> None:
        _, p = self._run({"kubectl get clusterqueues.kueue.x-k8s.io -o json": (0, _jsonlist([
            {"metadata": {"name": "proj-a"}, "status": {"conditions": [{"type": "Active", "status": "False"}]}},
        ]), "")})
        self.assertEqual(self._status_of(p, "airm-quota-health"), "warn")

    def test_airm_namespaces_unreadable_is_inconclusive(self) -> None:
        _, p = self._run({"kubectl get namespaces -l airm.silogen.ai/project-id -o json": (1, "", "forbidden")})
        self.assertEqual(self._status_of(p, "airm-quota-health"), "inconclusive")

    def test_airm_kueue_absent_is_inconclusive_not_pass(self) -> None:
        # Projects exist but Kueue is not installed: quota is unconfirmed, never assumed fine.
        # kubectl reports an unregistered type as "doesn't have a resource type", which _is_not_found
        # now recognises so the verdict is the actionable "Kueue absent", not a generic read error.
        _, p = self._run({"kubectl get clusterqueues.kueue.x-k8s.io -o json": (1, "", "error: the server doesn't have a resource type \"clusterqueues\"")})
        self.assertEqual(self._status_of(p, "airm-quota-health"), "inconclusive")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "airm-quota-health")
        self.assertIn("Kueue", verdict)

    # ---- gateway-auth ----
    def test_gateway_refuses_invalid_key_is_ok(self) -> None:
        _, p = self._run()
        self.assertEqual(self._status_of(p, "gateway-auth"), "ok")

    def test_gateway_5xx_on_invalid_key_is_problem(self) -> None:
        # The stale-certificate breakage: the gateway errors instead of making an auth decision.
        _, p = self._run(http={"invalid": (503, "")})
        self.assertEqual(self._status_of(p, "gateway-auth"), "warn")

    def test_gateway_accepting_invalid_key_is_problem(self) -> None:
        # If a garbage key is admitted, key enforcement is not what the tests assume.
        _, p = self._run(http={"invalid": (200, "")})
        self.assertEqual(self._status_of(p, "gateway-auth"), "warn")

    _AIGW_CRD = "kubectl get crd aigatewayroutes.aigateway.envoyproxy.io"
    _AIGW_ROUTES = "kubectl get aigatewayroutes.aigateway.envoyproxy.io -A -o json"
    _POLICIES = "kubectl get securitypolicies.gateway.envoyproxy.io -A -o json"
    _HTTP_CRD = "kubectl get crd httproutes.gateway.networking.k8s.io"
    _HTTP_ROUTES = "kubectl get httproutes.gateway.networking.k8s.io -A -o json"
    _GRPC_CRD = "kubectl get crd grpcroutes.gateway.networking.k8s.io"
    _GRPC_ROUTES = "kubectl get grpcroutes.gateway.networking.k8s.io -A -o json"
    # The ext_authz policy protecting the inference gateway, shaped like the one on a real cluster.
    # The gateway is deliberately NOT named "ai-gateway": protection is read from the policy target.
    _EXT_AUTHZ_POLICY = {"metadata": {"namespace": "gw-system", "name": "inference-deny"},
                         "spec": {"extAuth": {"http": {}}, "targetRefs": [
                             {"group": "gateway.networking.k8s.io", "kind": "Gateway", "name": "inference"}]}}

    def _no_routes(self, **extra: tuple[int, str, str]) -> dict[str, tuple[int, str, str]]:
        """A cluster whose ext_authz-protected gateway has nothing attached to it."""
        table = {
            self._AIGW_CRD: (0, "", ""),
            self._AIGW_ROUTES: (0, _jsonlist([]), ""),
            self._POLICIES: (0, _jsonlist([self._EXT_AUTHZ_POLICY]), ""),
            self._HTTP_CRD: (0, "", ""),
            # Routes on a different, unprotected gateway do not count.
            self._HTTP_ROUTES: (0, _jsonlist([{"metadata": {"namespace": "aiwb"},
                                               "spec": {"parentRefs": [{"name": "https", "namespace": "gw-system"}]}}]), ""),
            self._GRPC_CRD: (0, "", ""),
            self._GRPC_ROUTES: (0, _jsonlist([]), ""),
        }
        table.update(extra)
        return table

    def test_gateway_404_with_no_published_routes_is_not_applicable_ok(self) -> None:
        # Observed on a CPU-only cluster: no model deployed, so the protected gateway has no routes
        # and Envoy 404s before ext_authz runs. That is nothing-to-protect, not broken enforcement.
        _, p = self._run(self._no_routes(), http={"invalid": (404, "")})
        self.assertEqual(self._status_of(p, "gateway-auth"), "ok")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "gateway-auth")
        self.assertIn("publishes no routes", verdict)

    def test_gateway_404_with_published_aigateway_route_is_problem(self) -> None:
        # A route exists, so the 404 is a real misroute/auth problem — keep warning.
        _, p = self._run(self._no_routes(**{self._AIGW_ROUTES: (0, _jsonlist([{"metadata": {"name": "llama"}}]), "")}),
                         http={"invalid": (404, "")})
        self.assertEqual(self._status_of(p, "gateway-auth"), "warn")

    def test_gateway_404_with_httproute_on_protected_gateway_is_problem(self) -> None:
        # Attached by the policy's real target, in a different namespace than the route — not by name.
        route = {"metadata": {"namespace": "aiwb"},
                 "spec": {"parentRefs": [{"name": "inference", "namespace": "gw-system"}]}}
        _, p = self._run(self._no_routes(**{self._HTTP_ROUTES: (0, _jsonlist([route]), "")}),
                         http={"invalid": (404, "")})
        self.assertEqual(self._status_of(p, "gateway-auth"), "warn")

    def test_gateway_404_with_grpcroute_on_protected_gateway_is_problem(self) -> None:
        route = {"metadata": {"namespace": "gw-system"}, "spec": {"parentRefs": [{"name": "inference"}]}}
        _, p = self._run(self._no_routes(**{self._GRPC_ROUTES: (0, _jsonlist([route]), "")}),
                         http={"invalid": (404, "")})
        self.assertEqual(self._status_of(p, "gateway-auth"), "warn")

    def test_gateway_404_with_route_on_gateway_named_like_ai_gateway_but_unprotected_is_ok(self) -> None:
        # The old heuristic matched any parent named "ai-gateway"; protection now comes from the
        # policy, so a route on an unprotected gateway with that name does not block not-applicable.
        route = {"metadata": {"namespace": "gw-system"}, "spec": {"parentRefs": [{"name": "ai-gateway"}]}}
        _, p = self._run(self._no_routes(**{self._HTTP_ROUTES: (0, _jsonlist([route]), "")}),
                         http={"invalid": (404, "")})
        self.assertEqual(self._status_of(p, "gateway-auth"), "ok")

    def test_gateway_404_without_ext_authz_policy_is_problem(self) -> None:
        # No ext_authz policy means no evidence auth is wired at all: the 404 cannot be explained away.
        _, p = self._run(self._no_routes(**{self._POLICIES: (0, _jsonlist([]), "")}), http={"invalid": (404, "")})
        self.assertEqual(self._status_of(p, "gateway-auth"), "warn")

    def test_gateway_404_with_unreadable_grpcroutes_is_problem_not_silent_pass(self) -> None:
        _, p = self._run(self._no_routes(**{self._GRPC_ROUTES: (1, "", "Error from server (Forbidden)")}),
                         http={"invalid": (404, "")})
        self.assertEqual(self._status_of(p, "gateway-auth"), "warn")

    def test_gateway_404_without_grpcroute_crd_still_ok(self) -> None:
        # A cluster with no GRPCRoute kind installed has no GRPC routes to attach: absence is confirmed.
        _, p = self._run(self._no_routes(**{self._GRPC_CRD: (1, "", 'Error from server (NotFound): customresourcedefinitions "x" not found')}),
                         http={"invalid": (404, "")})
        self.assertEqual(self._status_of(p, "gateway-auth"), "ok")

    def test_gateway_404_with_no_routes_but_supplied_key_is_inconclusive(self) -> None:
        # A supplied key expects a servable gateway; with no routes it cannot be validated, so the
        # check must not report the not-applicable OK that would silently skip the key.
        _, p = self._run(self._no_routes(), argv=["--gateway-key", "real-key"], http={"invalid": (404, "")})
        self.assertEqual(self._status_of(p, "gateway-auth"), "inconclusive")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "gateway-auth")
        self.assertIn("cannot be validated", verdict)

    def test_gateway_404_without_ai_gateway_crd_is_problem(self) -> None:
        # Without the route CRD there is no evidence this cluster routes via the AI gateway, so the
        # 404 cannot be explained away.
        _, p = self._run({self._AIGW_CRD: (1, "", 'Error from server (NotFound): customresourcedefinitions "x" not found')},
                         http={"invalid": (404, "")})
        self.assertEqual(self._status_of(p, "gateway-auth"), "warn")

    def test_gateway_404_with_unreadable_routes_is_problem_not_silent_pass(self) -> None:
        _, p = self._run(self._no_routes(**{self._AIGW_ROUTES: (1, "", "Error from server (Forbidden)")}),
                         http={"invalid": (404, "")})
        self.assertEqual(self._status_of(p, "gateway-auth"), "warn")

    def test_gateway_unreachable_is_inconclusive(self) -> None:
        # The fixture table has no exec entry, so an in-cluster probe would fail the test.
        _, p = self._run(http={"invalid": (None, "connection refused")})
        self.assertEqual(self._status_of(p, "gateway-auth"), "inconclusive")

    def test_gateway_silent_here_and_in_cluster_is_inconclusive(self) -> None:
        _, p = self._run({_IN_CLUSTER_EXEC: (0, json.dumps({"error": "timed out", "final": False}), "")},
                         http={"invalid": (None, _SILENT)})
        self.assertEqual(self._status_of(p, "gateway-auth"), "inconclusive")
        self.assertIn("not from inside the cluster either (timed out)", self._verdict_of(p, "gateway-auth"))

    def test_gateway_failure_beside_a_timeout_is_not_replaced_by_an_in_cluster_answer(self) -> None:
        # A refused or reset attempt is the public route answering badly; an in-cluster 401 must not
        # stand in for it. No exec fixture exists, so probing in-cluster would fail this test.
        for failure in ("connection refused", "[SSL: WRONG_VERSION_NUMBER] wrong version number", "Connection reset by peer"):
            with self.subTest(failure=failure):
                _, p = self._run(http={"invalid": [(None, _SILENT), (None, failure), (None, _SILENT)]})
                self.assertEqual(self._status_of(p, "gateway-auth"), "inconclusive")

    def test_gateway_unanswered_here_is_judged_by_its_in_cluster_answer(self) -> None:
        # A runner without public egress gets silence from a gateway the E2E lanes, inside the
        # cluster, reach fine: that answer decides, and the verdict names where it came from.
        _, p = self._run({_IN_CLUSTER_EXEC: (0, json.dumps({"status": 401}), "")}, http={"invalid": (None, _SILENT)})
        self.assertEqual(self._status_of(p, "gateway-auth"), "ok")
        self.assertIn("answered from inside the cluster (e2e-test-runner/e2e-gateway-probe)", self._verdict_of(p, "gateway-auth"))

    def test_gateway_failing_in_cluster_is_reported_as_a_problem(self) -> None:
        # The in-cluster answer is the gateway's real answer, so a 5xx there is a warning, not a pass.
        _, p = self._run({_IN_CLUSTER_EXEC: (0, json.dumps({"status": 503}), "")}, http={"invalid": (None, _SILENT)})
        self.assertEqual(self._status_of(p, "gateway-auth"), "warn")

    def test_gateway_valid_key_is_sent_from_the_vantage_point_that_answered(self) -> None:
        calls: list[str] = []

        def in_cluster() -> tuple[int, str, str]:
            calls.append("exec")
            return 0, json.dumps({"status": 401 if len(calls) == 1 else 200}), ""

        _, p = self._run({_IN_CLUSTER_EXEC: in_cluster}, argv=["--gateway-key", "good"],
                         http={"invalid": (None, _SILENT)})
        self.assertEqual(self._status_of(p, "gateway-auth"), "ok")
        self.assertEqual(calls, ["exec", "exec"])

    def test_gateway_valid_key_certificate_rejected_in_cluster_is_unproven(self) -> None:
        # Whichever in-cluster call meets the untrusted certificate, the verdict is the same.
        replies = iter([json.dumps({"status": 401}),
                        json.dumps({"error": "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed", "final": True})])
        _, p = self._run({_IN_CLUSTER_EXEC: lambda: (0, next(replies), "")}, argv=["--gateway-key", "good"],
                         http={"invalid": (None, _SILENT)})
        result = next(c for c in p["checks"] if c["name"] == "gateway-auth")
        self.assertEqual(result["status"], "inconclusive")
        self.assertIn("e2e-test-runner/e2e-gateway-probe, which trusts only public CAs, rejected its certificate", result["verdict"])
        self.assertIn("trust that CA", result["recommendation"])

    def test_gateway_valid_key_unanswered_in_cluster_is_sent_once(self) -> None:
        # The in-cluster probe retries inside the workload; wrapping it in the host's retry too would
        # multiply exec calls and backoff for a gateway that does not answer the valid key.
        calls: list[str] = []

        def in_cluster() -> tuple[int, str, str]:
            calls.append("exec")
            if len(calls) == 1:
                return 0, json.dumps({"status": 401}), ""
            return 0, json.dumps({"error": "timed out", "final": False}), ""

        _, p = self._run({_IN_CLUSTER_EXEC: in_cluster}, argv=["--gateway-key", "good"],
                         http={"invalid": (None, _SILENT)})
        self.assertEqual(self._status_of(p, "gateway-auth"), "inconclusive")
        self.assertEqual(calls, ["exec", "exec"])

    def test_in_cluster_probe_reports_only_what_the_host_reads(self) -> None:
        # The host reads status, error and final; anything else in the reply is a classification
        # nothing acts on.
        answer, _ = self._run_in_cluster_script([TimeoutError("timed out")])
        self.assertEqual(set(answer), {"error", "final"})
        self.assertFalse(answer["final"])

    def test_in_cluster_probe_pod_is_removed_even_when_kubectl_run_times_out(self) -> None:
        # A timeout kills kubectl before --rm runs; the pod must still go, and stop on its own deadline.
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], timeout: int = 30, stdin: str | None = None) -> tuple[int, str, str]:
            calls.append(cmd)
            return (124, "", f"timeout after {timeout}s") if cmd[1] == "run" else (0, "", "")

        with patch_all("run", fake_run):
            status, error = ec._in_cluster_http_status("https://gateway.example.com/v1/models", "key")
        self.assertIsNone(status)
        self.assertIn("could not run the probe pod", str(error))
        run_cmd, delete_cmd = calls
        target = run_cmd[2]
        self.assertEqual(delete_cmd, ["kubectl", "delete", "pod", target, "-n", "e2e-test-runner", "--ignore-not-found", "--wait=false"])
        overrides = json.loads(run_cmd[run_cmd.index("--overrides") + 1])
        self.assertGreater(overrides["spec"]["activeDeadlineSeconds"], 180)

    def test_gateway_in_cluster_probe_that_cannot_run_names_the_permission(self) -> None:
        forbidden = (1, "", 'Error from server (Forbidden): pods is forbidden: cannot create resource "pods" in the namespace "e2e-test-runner"')
        _, p = self._run({_IN_CLUSTER_EXEC: forbidden}, http={"invalid": (None, _SILENT)})
        self.assertEqual(self._status_of(p, "gateway-auth"), "inconclusive")
        result = next(c for c in p["checks"] if c["name"] == "gateway-auth")
        self.assertIn("could not run the probe pod e2e-test-runner/e2e-gateway-probe-", result["verdict"])
        self.assertIn("`create pods` and `create pods/attach`", result["recommendation"])

    def test_gateway_certificate_refusal_is_not_probed_in_cluster(self) -> None:
        # An untrusted certificate is an answer about the route, not silence; probing elsewhere would hide it.
        _, p = self._run(http={"invalid": (None, ec._FinalError("certificate verify failed"))})
        self.assertEqual(self._status_of(p, "gateway-auth"), "inconclusive")

    def _run_in_cluster_script(self, outcomes: list[Any]) -> tuple[dict[str, Any], int]:
        """Run the real in-cluster probe script locally, its opener answering `outcomes` in turn
        (an exception to raise, or a status). Returns its JSON line and how many requests it sent."""
        sent = [0]

        def fake_open(*_a: Any, **_k: Any) -> Any:
            outcome = outcomes[min(sent[0], len(outcomes) - 1)]
            sent[0] += 1
            if isinstance(outcome, BaseException):
                raise outcome
            raise urllib.error.HTTPError("https://gw.example.com/v1/models", outcome, "", {}, None)  # type: ignore[arg-type]

        out = io.StringIO()
        script = f"url, bearer, backoff = 'https://gw.example.com/v1/models', 'k', [0, 0]\n{ec._IN_CLUSTER_PROBE_SCRIPT}"
        with mock.patch("urllib.request.OpenerDirector.open", fake_open), contextlib.redirect_stdout(out), \
             contextlib.suppress(SystemExit):
            exec(compile(script, "<in-cluster-probe>", "exec"), {"__name__": "__main__"})  # noqa: S102 (the shipped script)
        return json.loads(out.getvalue().strip().splitlines()[-1]), sent[0]

    def test_in_cluster_probe_retries_silence_until_it_is_answered(self) -> None:
        # Retry parity with the host-side probe: a gateway that misses two requests and answers
        # the third has answered.
        silence = urllib.error.URLError(TimeoutError("timed out"))
        answer, sent = self._run_in_cluster_script([TimeoutError("timed out"), silence, 401])
        self.assertEqual((answer, sent), ({"status": 401}, 3))

    def test_in_cluster_probe_reports_every_unanswered_attempt(self) -> None:
        answer, sent = self._run_in_cluster_script([TimeoutError("timed out")])
        self.assertEqual(sent, 3)
        self.assertFalse(answer["final"])
        self.assertEqual(answer["error"].count("timed out"), 3)

    def test_in_cluster_probe_output_that_is_not_its_answer_is_reported_not_raised(self) -> None:
        # kubectl exec succeeded but the workload's Python printed something else, or nothing.
        for out, expected in (("Traceback (most recent call last): boom", "Traceback (most recent call last): boom"),
                              ("", "no output")):
            with self.subTest(out=out), patch_all("run", return_value=(0, out, "")):
                status, err = ec._in_cluster_http_status("https://gw.example.com/v1/models", "k")
                self.assertIsNone(status)
                self.assertEqual(err, expected)
                self.assertNotIsInstance(err, (ec._FinalError, ec._Silence))

    def test_in_cluster_probe_stops_at_an_untrusted_certificate(self) -> None:
        # A load-balanced gateway with one bad backend: a later 401 from a good one must not hide it.
        bad_cert = urllib.error.URLError(ssl.SSLCertVerificationError(1, "certificate verify failed"))
        answer, sent = self._run_in_cluster_script([bad_cert, 401])
        self.assertEqual(sent, 1)
        self.assertTrue(answer.get("final"))
        self.assertNotIn("status", answer)

    def test_in_cluster_probe_stops_at_a_malformed_url(self) -> None:
        answer, sent = self._run_in_cluster_script([ValueError("unknown url type"), 401])
        self.assertEqual(sent, 1)
        self.assertTrue(answer.get("final"))

    def test_in_cluster_certificate_failure_is_reported_final_and_not_ok(self) -> None:
        reply = (0, json.dumps({"error": "certificate verify failed", "final": True}), "")
        _, p = self._run({_IN_CLUSTER_EXEC: reply}, http={"invalid": (None, _SILENT)})
        self.assertEqual(self._status_of(p, "gateway-auth"), "inconclusive")
        with patch_all("run", return_value=reply):
            self.assertIsInstance(ec._in_cluster_http_status("https://gw.example.com/v1/models", "k")[1], ec._FinalError)

    def test_fetch_failure_before_the_deadline_is_not_silence(self) -> None:
        # The worker met a certificate failure on one address, then hung on the next until the
        # deadline: the result must not be classified as silence, so no in-cluster read replaces it.
        def worker(*args: Any) -> None:
            args[-1].append(("203.0.113.7: [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed", False))
            time.sleep(5)

        with patch_all("_resolve_public", return_value=(["203.0.113.7", "203.0.113.8"], "")), \
             patch_all("_fetch_pinned", worker):
            status, _, err = ec._http_get("https://kc.example.com/realms/airm/.well-known/openid-configuration", timeout=1)
        self.assertIsNone(status)
        self.assertNotIsInstance(err, ec._Silence)
        self.assertIn("CERTIFICATE_VERIFY_FAILED", err)

    def test_fetch_that_only_timed_out_is_silence(self) -> None:
        def worker(*args: Any) -> None:
            args[-1].append(("203.0.113.7: timed out", True))
            time.sleep(5)

        with patch_all("_resolve_public", return_value=(["203.0.113.7", "203.0.113.8"], "")), \
             patch_all("_fetch_pinned", worker):
            _, _, err = ec._http_get("https://kc.example.com/realms/airm/.well-known/openid-configuration", timeout=1)
        self.assertIsInstance(err, ec._Silence)

    def _http_status_with_addresses(self, outcomes: dict[str, BaseException]) -> tuple[int | None, str]:
        """Run the real _http_status against a host resolving to `outcomes`' addresses, in order,
        each address failing its connect with the given exception."""
        addresses = list(outcomes)

        def getaddrinfo(*_a: Any, **_k: Any) -> list[Any]:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, 80)) for a in addresses]

        class FakeSocket:
            def __init__(self, *_a: Any) -> None:
                pass

            def settimeout(self, *_a: Any) -> None:
                pass

            def connect(self, sockaddr: tuple[str, int]) -> None:
                raise outcomes[sockaddr[0]]

            def close(self) -> None:
                pass

        with mock.patch.object(socket, "getaddrinfo", getaddrinfo), mock.patch.object(socket, "socket", FakeSocket):
            return ec._http_status("http://gw.example.com/v1/models", "k")

    def test_a_refused_address_before_one_that_times_out_is_not_silence(self) -> None:
        # urllib keeps only the last address's error; a refusal before a timeout must still count,
        # or gateway-auth would replace a refused public route with an in-cluster answer.
        status, err = self._http_status_with_addresses(
            {"203.0.113.7": ConnectionRefusedError(61, "Connection refused"), "203.0.113.8": TimeoutError("timed out")})
        self.assertIsNone(status)
        self.assertNotIsInstance(err, ec._Silence)
        self.assertIn("Connection refused", err)
        self.assertIn("203.0.113.8: timed out", err)

    def test_gateway_lookup_that_never_answers_is_bounded_and_silent(self) -> None:
        # A hung resolver must not hold the probe past its timeout, and counts as silence so the
        # in-cluster probe can still decide.
        def hung(*_a: Any, **_k: Any) -> Any:
            time.sleep(5)

        started = time.monotonic()
        with mock.patch.object(socket, "getaddrinfo", hung):
            status, err = ec._http_status("http://gw.example.com/v1/models", "k", timeout=1)
        self.assertLess(time.monotonic() - started, 4)
        self.assertIsNone(status)
        self.assertIsInstance(err, ec._Silence)

    def test_gateway_lookup_that_answers_no_such_name_is_not_silent(self) -> None:
        def nxdomain(*_a: Any, **_k: Any) -> Any:
            raise socket.gaierror(8, "nodename nor servname provided, or not known")

        with mock.patch.object(socket, "getaddrinfo", nxdomain):
            status, err = ec._http_status("http://gw.example.com/v1/models", "k", timeout=1)
        self.assertIsNone(status)
        self.assertNotIsInstance(err, ec._Silence)

    def test_gateway_certificate_rejected_in_cluster_is_unproven(self) -> None:
        # This host only timed out and the probe pod rejected the certificate, so the advice must point
        # at the gateway certificate and its callers' CA, never this host's trust store.
        reply = (0, json.dumps({"error": "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed", "final": True}), "")
        _, p = self._run({_IN_CLUSTER_EXEC: reply}, http={"invalid": (None, _SILENT)})
        result = next(c for c in p["checks"] if c["name"] == "gateway-auth")
        # Unproven, not a fault: the probe pod trusts only public CAs, and the gateway may be signed by
        # a private CA its real callers trust.
        self.assertEqual(result["status"], "inconclusive")
        self.assertIn("e2e-test-runner/e2e-gateway-probe, which trusts only public CAs, rejected its certificate", result["verdict"])
        self.assertNotIn("this host does not trust", result["verdict"])
        self.assertIn("trust that CA", result["recommendation"])

    def test_every_address_timing_out_is_silence(self) -> None:
        status, err = self._http_status_with_addresses(
            {"203.0.113.7": TimeoutError("timed out"), "203.0.113.8": TimeoutError("timed out")})
        self.assertIsNone(status)
        self.assertIsInstance(err, ec._Silence)

    def test_gateway_refused_on_one_address_every_attempt_is_not_probed_in_cluster(self) -> None:
        # The fixture table has no exec entry, so an in-cluster probe would fail this test.
        def refused_then_silent(url: str, bearer: str, timeout: int = 20) -> tuple[int | None, str]:
            return self._http_status_with_addresses(
                {"203.0.113.7": ConnectionRefusedError(61, "Connection refused"), "203.0.113.8": TimeoutError("timed out")})

        with mock.patch.object(time, "sleep"):
            status, err = ec._retry_unanswered(lambda: refused_then_silent("u", "k"))
        self.assertIsNone(status)
        self.assertNotIsInstance(err, ec._Silence)

    def test_resolving_that_uses_the_whole_deadline_is_silence_and_is_read_in_cluster(self) -> None:
        # The resolver answered, but only after the fetch's whole budget had gone: nothing was sent,
        # which is as silent as a resolver that never answered.
        internal = _KC_INTERNAL_REALM + "/.well-known/openid-configuration"

        def slow_resolve(*_a: Any, **_k: Any) -> tuple[list[str], str]:
            time.sleep(1.1)
            return ["203.0.113.7"], ""

        with patch_all("_resolve_public", slow_resolve):
            _, _, err = ec._http_get(_ISSUER + "/.well-known/openid-configuration", timeout=1)
        self.assertIsInstance(err, ec._Silence)
        with patch_all("_service_proxy_get", return_value=(200, json.dumps({"issuer": _ISSUER}), "")) as proxy, \
             patch_all("_http_get", return_value=(None, "", err)), mock.patch.object(time, "sleep"):
            found, _ = ec._issuer_at(_ISSUER + "/.well-known/openid-configuration", internal_url=internal)
        self.assertEqual(found, _ISSUER)
        proxy.assert_called_once()

    class _StalledBody:
        """A connection whose server answers 200 and then stops sending its document."""

        def __init__(self, *_a: Any, read: Callable[[], bytes] | None = None) -> None:
            self.sock = None
            self._read = read

        def request(self, *_a: Any) -> None:
            pass

        def getresponse(self) -> Any:
            body = self._read or (lambda: (_ for _ in ()).throw(TimeoutError("timed out")))
            return types.SimpleNamespace(status=200, read1=lambda _n: body())

        def close(self) -> None:
            pass

    class _FailingConnect(_StalledBody):
        """A connection whose request fails before any answer, with the exception given."""

        error: BaseException = TimeoutError("timed out")

        def request(self, *_a: Any) -> None:
            raise self.error

    def _fetch_failing_with(self, *errors: BaseException) -> str:
        outcomes = iter(errors)

        def connection(*a: Any) -> Any:
            conn = self._FailingConnect(*a)
            conn.error = next(outcomes)
            return conn

        addresses = [f"203.0.113.{i}" for i in range(1, len(errors) + 1)]
        status, _, err = ec._fetch_pinned(connection, "kc.example.com", addresses, 443, "/x", time.monotonic() + 5, 5, ec._Sockets())
        self.assertIsNone(status)
        return err

    def test_fetch_that_timed_out_on_every_address_is_silence(self) -> None:
        self.assertIsInstance(self._fetch_failing_with(TimeoutError("timed out"), TimeoutError("timed out")), ec._Silence)

    def test_fetch_with_a_tls_or_refused_address_is_not_silence(self) -> None:
        for other in (ssl.SSLError("handshake failure"), ConnectionRefusedError(61, "Connection refused")):
            with self.subTest(other=other):
                self.assertNotIsInstance(self._fetch_failing_with(TimeoutError("timed out"), other), ec._Silence)

    def test_resolver_with_every_lookup_slot_hung_is_silence(self) -> None:
        # Earlier lookups that never returned hold every slot: the resolver is not answering.
        with patch_all("_RESOLVER_SLOTS", mock.Mock(acquire=mock.Mock(return_value=False))):
            addresses, err = ec._resolve_public("kc.example.com", 443, 1)
        self.assertEqual(addresses, [])
        self.assertIsInstance(err, ec._Silence)

    def test_a_body_that_stops_after_the_answer_is_not_silence(self) -> None:
        # The endpoint answered 200, then stalled mid-document: that is a failing public route, and
        # an in-cluster document must not stand in for it.
        status, _, err = ec._fetch_pinned(self._StalledBody, "kc.example.com", ["203.0.113.7"], 443, "/x",
                                          time.monotonic() + 5, 5, ec._Sockets())
        self.assertIsNone(status)
        self.assertNotIsInstance(err, ec._Silence)
        self.assertIn("answered 200", err)

    def test_a_body_still_arriving_at_the_deadline_is_not_silence(self) -> None:
        def slow_read() -> bytes:
            time.sleep(5)
            return b""

        def stalled(*a: Any) -> Any:
            return self._StalledBody(*a, read=slow_read)

        with patch_all("_resolve_public", return_value=(["203.0.113.7"], "")), \
             patch_all("_PinnedHTTPSConnection", stalled):
            status, _, err = ec._http_get(_ISSUER + "/.well-known/openid-configuration", timeout=1)
        self.assertIsNone(status)
        self.assertNotIsInstance(err, ec._Silence)
        self.assertIn("answered 200", err)

    def _server_stalling_after(self, sent: bytes) -> tuple[str, int]:
        """A local server that sends `sent` to each connection and then says nothing more."""
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(4)
        held: list[socket.socket] = []

        def serve() -> None:
            with contextlib.suppress(OSError):
                while True:
                    conn, _ = listener.accept()
                    held.append(conn)
                    conn.recv(65536)
                    conn.sendall(sent)

        threading.Thread(target=serve, daemon=True).start()
        def close_all() -> None:
            for s in (*held, listener):
                s.close()

        self.addCleanup(close_all)
        return listener.getsockname()

    def test_gateway_probe_completes_over_a_real_connection(self) -> None:
        # Every other gateway test replaces the opener or simulates connect failures; this one lets
        # the per-address connector make a real connection and the gateway answer through it.
        host, port = self._server_stalling_after(b"HTTP/1.1 401 Unauthorized\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        self.assertEqual(ec._http_status(f"http://{host}:{port}/v1/models", "k", timeout=5), (401, ""))

    def test_run_passes_stdin_to_the_command(self) -> None:
        # The in-cluster probe's script reaches the workload only through run()'s stdin.
        rc, out, err = ec.run(["cat"], 10, stdin="url, bearer = 'x', 'y'\n")
        self.assertEqual((rc, out, err), (0, "url, bearer = 'x', 'y'", ""))

    # A complete status line, and a status line that never gets its newline: both are an answer.
    _STALLED_ANSWERS = (b"HTTP/1.1 503 Service Unavailable\r\nContent-Type: text/plain\r\n", b"HTTP/1.1 503")

    def test_gateway_stalling_in_its_headers_is_not_silence(self) -> None:
        # The gateway answered, so an in-cluster answer must not stand in for it.
        for sent in self._STALLED_ANSWERS:
            with self.subTest(sent=sent):
                host, port = self._server_stalling_after(sent)
                status, err = ec._http_status(f"http://{host}:{port}/v1/models", "k", timeout=1)
                self.assertIsNone(status)
                self.assertNotIsInstance(err, ec._Silence)

    def test_gateway_that_never_sends_a_byte_is_silence(self) -> None:
        host, port = self._server_stalling_after(b"")
        _, err = ec._http_status(f"http://{host}:{port}/v1/models", "k", timeout=1)
        self.assertIsInstance(err, ec._Silence)

    def test_discovery_stalling_in_its_headers_is_not_silence(self) -> None:
        # timeout 1 takes the per-read timeout path; timeout 3 the worker deadline path.
        for timeout, sent in ((timeout, sent) for timeout in (1, 3) for sent in self._STALLED_ANSWERS):
            with self.subTest(timeout=timeout, sent=sent):
                host, port = self._server_stalling_after(sent)
                with patch_all("_resolve_public", return_value=([host], "")):
                    status, _, err = ec._http_get(f"http://kc.example.com:{port}/realms/airm/.well-known/openid-configuration",
                                                  timeout=timeout)
                self.assertIsNone(status)
                self.assertNotIsInstance(err, ec._Silence)
                self.assertIn("started answering", err)

    def test_discovery_that_never_sends_a_byte_is_silence(self) -> None:
        host, port = self._server_stalling_after(b"")
        with patch_all("_resolve_public", return_value=([host], "")):
            _, _, err = ec._http_get(f"http://kc.example.com:{port}/realms/airm/.well-known/openid-configuration", timeout=1)
        self.assertIsInstance(err, ec._Silence)

    def test_closing_sockets_at_the_deadline_cannot_add_a_route_failure(self) -> None:
        # A worker blocked in a handshake wakes with an error when its socket is closed. That error
        # is the cleanup's, not the peer's, so it must not turn silence into a route failure.
        def worker(*args: Any) -> None:
            sockets, failures = args[-2], args[-1]
            original = sockets.close_all

            def close_all() -> None:
                # What really happens: closing the socket wakes the blocked handshake, whose error
                # is recorded before close_all returns to the caller.
                original()
                failures.append(("203.0.113.7: [Errno 9] Bad file descriptor", False))

            sockets.close_all = close_all
            time.sleep(5)

        with patch_all("_resolve_public", return_value=(["203.0.113.7"], "")), \
             patch_all("_fetch_pinned", worker):
            _, _, err = ec._http_get(_ISSUER + "/.well-known/openid-configuration", timeout=1)
        self.assertIsInstance(err, ec._Silence)
        self.assertNotIn("Bad file descriptor", err)

    def test_dns_that_never_answers_is_silence_and_is_read_in_cluster(self) -> None:
        # A runner whose resolver never answers for the public Keycloak host has no route to it,
        # exactly the case the in-cluster read exists for.
        internal = _KC_INTERNAL_REALM + "/.well-known/openid-configuration"

        def hung(*_a: Any, **_k: Any) -> Any:
            time.sleep(5)

        with mock.patch.object(socket, "getaddrinfo", hung):
            _, _, err = ec._http_get(_ISSUER + "/.well-known/openid-configuration", timeout=1)
        self.assertIsInstance(err, ec._Silence)
        self.assertIn("no answer within", err)
        with patch_all("_service_proxy_get", return_value=(200, json.dumps({"issuer": _ISSUER}), "")) as proxy, \
             patch_all("_retry_unanswered", return_value=(None, "", ec._Silence("no answer on any of 3 attempts — attempts 1-3: cannot resolve kc.example.com: no answer within 20s"))):
            found, _ = ec._issuer_at(_ISSUER + "/.well-known/openid-configuration", internal_url=internal)
        self.assertEqual(found, _ISSUER)
        proxy.assert_called_once()

    def test_dns_that_answers_no_such_name_is_not_silence(self) -> None:
        def nxdomain(*_a: Any, **_k: Any) -> Any:
            raise socket.gaierror(8, "nodename nor servname provided, or not known")

        with mock.patch.object(socket, "getaddrinfo", nxdomain):
            _, _, err = ec._http_get(_ISSUER + "/.well-known/openid-configuration", timeout=1)
        self.assertNotIsInstance(err, ec._Silence)

    def test_retry_summary_is_silence_only_when_every_attempt_was(self) -> None:
        answers = iter([(None, "", ec._Silence("timed out")), (None, "", "[SSL] handshake failure"), (None, "", ec._Silence("timed out"))])
        with mock.patch.object(time, "sleep"):
            _, _, err = ec._retry_unanswered(lambda: next(answers))
        self.assertNotIsInstance(err, ec._Silence)
        answers = iter([(None, "", ec._Silence("x" * 400))] * 3)
        with mock.patch.object(time, "sleep"):
            _, _, err = ec._retry_unanswered(lambda: next(answers))
        # Truncation of a long error must not lose the classification.
        self.assertIsInstance(err, ec._Silence)

    def test_in_cluster_probe_carries_the_url_and_key_as_literals_on_stdin(self) -> None:
        seen: dict[str, Any] = {}

        def fake_run(cmd: list[str], timeout: int = 30, stdin: str | None = None) -> tuple[int, str, str]:
            if cmd[1] == "run":
                seen.update(cmd=cmd, stdin=stdin)
            return 0, json.dumps({"status": 401}), ""

        hostile = "https://gw.example.com/v1/models'; import os; os.system('id') #"
        with patch_all("run", fake_run):
            self.assertEqual(ec._in_cluster_http_status(hostile, "k'ey"), (401, ""))
        self.assertNotIn(hostile, seen["cmd"])
        self.assertNotIn("k'ey", " ".join(seen["cmd"]))
        self.assertIn(repr(hostile), seen["stdin"])

    def test_gateway_answering_a_retry_after_a_timeout_is_ok(self) -> None:
        # A runner's first request can go unanswered while the gateway answers promptly from
        # elsewhere; one missed probe must not leave a healthy gateway unproven.
        _, p = self._run(http={"invalid": [(None, "timed out"), (401, "")]})
        self.assertEqual(self._status_of(p, "gateway-auth"), "ok")
        self.assertEqual(self.sleeps, [2.0])

    def test_gateway_unanswered_on_every_attempt_is_inconclusive_listing_the_attempts(self) -> None:
        _, p = self._run(http={"invalid": [(None, _SILENT), (None, "connection reset"), (None, _SILENT)]})
        self.assertEqual(self._status_of(p, "gateway-auth"), "inconclusive")
        verdict = self._verdict_of(p, "gateway-auth")
        self.assertIn("no answer on any of 3 attempts", verdict)
        self.assertIn("attempt 2: connection reset", verdict)
        self.assertEqual(self.sleeps, [2.0, 5.0])

    def test_gateway_answered_error_is_not_retried(self) -> None:
        # Any HTTP status is the gateway's real answer: retrying a 503 would only delay the warning.
        _, p = self._run(http={"invalid": [(503, ""), (401, "")]})
        self.assertEqual(self._status_of(p, "gateway-auth"), "warn")
        self.assertEqual(self.sleeps, [])

    def test_gateway_valid_key_answering_a_retry_is_ok(self) -> None:
        _, p = self._run(argv=["--gateway-key", "real-key"], http={"real-key": [(None, "timed out"), (200, "")]})
        self.assertEqual(self._status_of(p, "gateway-auth"), "ok")
        self.assertEqual(self.sleeps, [2.0])

    def test_gateway_untrusted_certificate_is_not_retried(self) -> None:
        # The certificate is judged before any request is sent and fails the same way every time.
        _, p = self._run(http={"invalid": [(None, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed"), (401, "")]})
        self.assertEqual(self._status_of(p, "gateway-auth"), "inconclusive")
        self.assertEqual(self.sleeps, [])

    def _attempts_of(self, probe: Callable[[], tuple[Any, ...]]) -> tuple[tuple[Any, ...], int]:
        calls = {"n": 0}

        def counted() -> tuple[Any, ...]:
            calls["n"] += 1
            return probe()

        with mock.patch.object(time, "sleep", lambda _s: None):
            result = ec._retry_unanswered(counted)
        return result, calls["n"]

    def test_malformed_port_gateway_url_is_tried_once(self) -> None:
        # The real helper rejects a non-numeric port before any connection: a retry fails identically.
        result, attempts = self._attempts_of(lambda: ec._http_status("https://gw.example.com:badport/v1/models", "k"))
        self.assertIsNone(result[0])
        self.assertEqual(attempts, 1)

    def test_malformed_port_discovery_url_is_tried_once(self) -> None:
        result, attempts = self._attempts_of(lambda: ec._http_get("https://issuer.example.com:badport/x"))
        self.assertIsNone(result[0])
        self.assertEqual(attempts, 1)

    def test_real_untrusted_certificate_is_tried_once(self) -> None:
        class _Untrusted:
            def open(self, *_a: Any, **_k: Any) -> Any:
                raise urllib.error.URLError(ssl.SSLCertVerificationError(1, "unable to get local issuer certificate"))

        with patch_all("_NO_REDIRECT_OPENER", _Untrusted()):
            result, attempts = self._attempts_of(lambda: ec._http_status("https://gw.example.com/v1/models", "k"))
        self.assertIsNone(result[0])
        self.assertEqual(attempts, 1)

    def test_every_attempt_survives_a_long_discovery_error(self) -> None:
        # Discovery verdicts are cut to one 300-character line; a realistic DNS error repeated three
        # times must still leave every attempt named.
        url = f"{_ISSUER}/.well-known/openid-configuration"
        dns = "cannot resolve keycloak.public.example.com: [Errno -3] Temporary failure in name resolution"
        _, same = self._run(web={url: (None, "", dns)})
        self.assertIn(f"attempts 1-3: {dns}", self._verdict_of(same, "oidc-issuer-consistency"))
        varied: list[_WebAnswer] = [(None, "", f"{dns} (lookup {i}) " + "x" * 80) for i in (1, 2, 3)]
        _, p = self._run(web={url: varied})
        verdict = self._verdict_of(p, "oidc-issuer-consistency")
        for attempt in ("attempt 1:", "attempt 2:", "attempt 3:"):
            self.assertIn(attempt, verdict)

    def test_gateway_untrusted_certificate_is_inconclusive_naming_the_ambiguity(self) -> None:
        # Observed on a real cluster: curl trusted the gateway (401) where Python did not. A cert
        # this host cannot verify is either a stale gateway cert or a missing local CA — warning
        # would be a false positive, so the verdict must name both possibilities.
        _, p = self._run(http={"invalid": (None, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed")})
        self.assertEqual(self._status_of(p, "gateway-auth"), "inconclusive")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "gateway-auth")
        self.assertIn("certificate", verdict)

    def test_gateway_not_configured_is_not_applicable_ok(self) -> None:
        # A readable aiwb-ui with no AI_GATEWAY_URL is a confirmed "no gateway wired" — nothing to
        # probe, so it is OK (not-applicable), the same shape cilium-mtu uses off a non-Cilium cluster.
        _, p = self._run({"kubectl get deploy aiwb-ui -n aiwb -o json": (0, json.dumps(
            {"status": {"conditions": [{"type": "Available", "status": "True"}], "readyReplicas": 1}}), "")})
        self.assertEqual(self._status_of(p, "gateway-auth"), "ok")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "gateway-auth")
        self.assertIn("no inference gateway is configured", verdict)

    def test_gateway_key_supplied_but_no_url_is_inconclusive(self) -> None:
        # Supplying a key means the caller expects a gateway; not finding one cannot validate it.
        _, p = self._run(
            {"kubectl get deploy aiwb-ui -n aiwb -o json": (0, json.dumps(
                {"status": {"conditions": [{"type": "Available", "status": "True"}], "readyReplicas": 1}}), "")},
            argv=["--gateway-key", "real-key"],
        )
        self.assertEqual(self._status_of(p, "gateway-auth"), "inconclusive")

    def test_gateway_valid_key_accepted_is_ok(self) -> None:
        _, p = self._run(argv=["--gateway-key", "real-key"], http={"real-key": (200, "")})
        self.assertEqual(self._status_of(p, "gateway-auth"), "ok")

    def test_gateway_valid_key_short_circuit_203_is_ok(self) -> None:
        # 203 is the ext_authz short-circuit for an authorised models call.
        _, p = self._run(argv=["--gateway-key", "real-key"], http={"real-key": (203, "")})
        self.assertEqual(self._status_of(p, "gateway-auth"), "ok")

    def test_gateway_valid_key_rejected_is_problem(self) -> None:
        _, p = self._run(argv=["--gateway-key", "real-key"], http={"real-key": (401, "")})
        self.assertEqual(self._status_of(p, "gateway-auth"), "warn")

    def test_gateway_non_http_scheme_is_inconclusive_not_crash(self) -> None:
        # A non-http(s) URL (e.g. file://) must be refused, not handed to the opener — otherwise its
        # FileHandler yields a status-less response and int(None) crashes the whole run.
        _, p = self._run(argv=["--gateway-url", "file:///tmp/gw"])
        self.assertEqual(self._status_of(p, "gateway-auth"), "inconclusive")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "gateway-auth")
        self.assertIn("unsupported scheme", verdict)

    def test_gateway_scheme_less_host_port_is_probed_not_rejected(self) -> None:
        # A bare host:port has no scheme (urlparse would misread "host" as one); it must default to
        # https and be probed, not rejected as an unsupported scheme.
        _, p = self._run(argv=["--gateway-url", "gateway.internal:8443"])
        self.assertEqual(self._status_of(p, "gateway-auth"), "ok")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "gateway-auth")
        self.assertIn("gateway.internal:8443", verdict)
        self.assertNotIn("unsupported scheme", verdict)

    def test_gateway_valid_key_5xx_is_problem(self) -> None:
        _, p = self._run(argv=["--gateway-key", "real-key"], http={"real-key": (503, "")})
        self.assertEqual(self._status_of(p, "gateway-auth"), "warn")

    def test_gateway_valid_key_probe_unreachable_is_inconclusive(self) -> None:
        _, p = self._run(argv=["--gateway-key", "real-key"], http={"real-key": (None, "timeout")})
        self.assertEqual(self._status_of(p, "gateway-auth"), "inconclusive")

    def test_gateway_url_flag_overrides_discovery(self) -> None:
        _, p = self._run(argv=["--gateway-url", "https://gw.example.com"])
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "gateway-auth")
        self.assertIn("gw.example.com", verdict)

    # ---- _http_status (the real function, not the stub) ----
    def test_real_http_status_malformed_url_does_not_raise(self) -> None:
        # A URL with a space raises http.client.InvalidURL (an HTTPException, NOT an OSError). The
        # real function must swallow it and return (None, reason) so an odd gateway endpoint can
        # never abort the eager run_all_checks list and destroy the --json contract.
        status, err = ec._http_status("http://gw.example.com/v1 models", "bogus-key")
        self.assertIsNone(status)
        self.assertTrue(err)

    def test_real_http_status_urlerror_returns_none(self) -> None:
        # A connection/DNS failure is a URLError; the function must return (None, reason), not raise.
        # Patch the opener to fail deterministically so the unit suite never touches the network.
        class _Boom:
            def open(self, *_a: Any, **_k: Any) -> Any:
                raise urllib.error.URLError("name resolution failed")

        orig = ec._NO_REDIRECT_OPENER
        _bind("_NO_REDIRECT_OPENER", _Boom())
        try:
            status, err = ec._http_status("http://gw.example.com/v1/models", "bogus-key")
        finally:
            _bind("_NO_REDIRECT_OPENER", orig)
        self.assertIsNone(status)
        self.assertIn("name resolution failed", err)

    def test_no_redirect_opener_does_not_follow_redirects(self) -> None:
        # The opener must refuse redirects so a bearer key can never cross an origin. Its handler
        # returns None (redirect suppressed), which urllib turns into the 3xx surfacing as a status.
        handler = ec._NoRedirect()
        self.assertIsNone(handler.redirect_request(None, None, 302, "Found", {}, "http://elsewhere.example"))

    # ---- aim-route-hostnames-ready ----
    def test_single_listener_gateway_is_ok(self) -> None:
        _, p = self._run()  # baseline gateway is single-listener
        self.assertEqual(self._status_of(p, "aim-route-hostnames-ready"), "ok")

    def test_multi_listener_missing_hostnames_is_problem(self) -> None:
        _, p = self._run({
            "kubectl get gateway https -n kgateway-system -o json": (0, json.dumps({"spec": {"listeners": [{"name": "l1"}, {"name": "l2"}]}}), ""),
            "kubectl get aimclusterruntimeconfig default -o json": (0, json.dumps({"spec": {"routing": {"enabled": True, "hostnames": []}}}), ""),
        })
        self.assertEqual(self._status_of(p, "aim-route-hostnames-ready"), "warn")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "aim-route-hostnames-ready")
        self.assertIn("RouteHostnameRequired", verdict)

    def test_multi_listener_with_hostnames_is_ok(self) -> None:
        _, p = self._run({
            "kubectl get gateway https -n kgateway-system -o json": (0, json.dumps({"spec": {"listeners": [{"name": "l1"}, {"name": "l2"}]}}), ""),
            "kubectl get aimclusterruntimeconfig default -o json": (0, json.dumps({"spec": {"routing": {"enabled": True, "hostnames": ["workloads.example.com"]}}}), ""),
        })
        self.assertEqual(self._status_of(p, "aim-route-hostnames-ready"), "ok")

    def test_multi_listener_enabled_omitted_no_hostnames_is_inconclusive(self) -> None:
        # routing.enabled omitted: the CRD defaults it to true, so empty hostnames may still break
        # catalog deploys. Never report OK on unconfirmed state (anti-silence).
        _, p = self._run({
            "kubectl get gateway https -n kgateway-system -o json": (0, json.dumps({"spec": {"listeners": [{"name": "l1"}, {"name": "l2"}]}}), ""),
            "kubectl get aimclusterruntimeconfig default -o json": (0, json.dumps({"spec": {"routing": {"hostnames": []}}}), ""),
        })
        self.assertEqual(self._status_of(p, "aim-route-hostnames-ready"), "inconclusive")

    def test_multi_listener_enabled_false_no_hostnames_is_ok(self) -> None:
        # Routing explicitly disabled: empty hostnames cannot break anything.
        _, p = self._run({
            "kubectl get gateway https -n kgateway-system -o json": (0, json.dumps({"spec": {"listeners": [{"name": "l1"}, {"name": "l2"}]}}), ""),
            "kubectl get aimclusterruntimeconfig default -o json": (0, json.dumps({"spec": {"routing": {"enabled": False, "hostnames": []}}}), ""),
        })
        self.assertEqual(self._status_of(p, "aim-route-hostnames-ready"), "ok")

    def test_unreadable_aim_gateway_is_inconclusive(self) -> None:
        _, p = self._run({"kubectl get gateway https -n kgateway-system -o json": (1, "", "Error from server (Forbidden)")})
        self.assertEqual(self._status_of(p, "aim-route-hostnames-ready"), "inconclusive")

    def test_multi_listener_unreadable_runtimeconfig_is_inconclusive(self) -> None:
        _, p = self._run({
            "kubectl get gateway https -n kgateway-system -o json": (0, json.dumps({"spec": {"listeners": [{"name": "l1"}, {"name": "l2"}]}}), ""),
            "kubectl get aimclusterruntimeconfig default -o json": (1, "", 'the server doesn\'t have a resource type "aimclusterruntimeconfig"'),
        })
        self.assertEqual(self._status_of(p, "aim-route-hostnames-ready"), "inconclusive")

    def test_gateway_name_resolved_from_aiwb_api_env(self) -> None:
        # aiwb-api env overrides the gateway coordinates; the check must read the env-named gateway.
        _, p = self._run({
            "kubectl get deploy aiwb-api -n aiwb -o json": (0, json.dumps({"status": {"conditions": [{"type": "Available", "status": "True"}], "readyReplicas": 1}, "spec": {"template": {"spec": {"containers": [{"env": [{"name": "AIM_GATEWAY_NAMESPACE", "value": "custom-gw-ns"}, {"name": "AIM_GATEWAY_NAME", "value": "custom-gw"}]}]}}}}), ""),
            "kubectl get gateway custom-gw -n custom-gw-ns -o json": (0, json.dumps({"spec": {"listeners": [{"name": "l1"}]}}), ""),
        })
        self.assertEqual(self._status_of(p, "aim-route-hostnames-ready"), "ok")

    def test_unreadable_aiwb_api_env_is_inconclusive_not_default_fallback(self) -> None:
        _, p = self._run({
            "kubectl get deploy aiwb-api -n aiwb -o json": (1, "", "Error from server (Forbidden)"),
        })
        self.assertEqual(self._status_of(p, "aim-route-hostnames-ready"), "inconclusive")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "aim-route-hostnames-ready")
        self.assertIn("default coordinates were not assumed", verdict)

    # ---- app-pods-stable ----
    def test_app_pods_all_running_is_ok(self) -> None:
        _, p = self._run()
        self.assertEqual(self._status_of(p, "app-pods-stable"), "ok")

    def test_crashloop_pod_is_problem(self) -> None:
        _, p = self._run({"kubectl get pods -n aiwb -o json": (0, _jsonlist([{"metadata": {"name": "aiwb-api-x"}, "status": {"phase": "Pending", "containerStatuses": [{"name": "aiwb", "ready": False, "restartCount": 7, "state": {"waiting": {"reason": "CrashLoopBackOff"}}}]}}]), "")})
        self.assertEqual(self._status_of(p, "app-pods-stable"), "warn")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "app-pods-stable")
        self.assertIn("CrashLoopBackOff", verdict)

    def test_create_container_config_error_is_problem(self) -> None:
        # The aiwb-api openbao-token block manifests as CreateContainerConfigError.
        _, p = self._run({"kubectl get pods -n aiwb -o json": (0, _jsonlist([{"metadata": {"name": "aiwb-api-x"}, "status": {"phase": "Pending", "containerStatuses": [{"name": "aiwb", "ready": False, "restartCount": 0, "state": {"waiting": {"reason": "CreateContainerConfigError"}}}]}}]), "")})
        self.assertEqual(self._status_of(p, "app-pods-stable"), "warn")

    def test_ready_but_crash_looped_pod_is_problem(self) -> None:
        # A pod Ready NOW but repeatedly restarted was flapping and must still warn — intermittent
        # backend restarts surface to users as sporadic request failures.
        _, p = self._run({"kubectl get pods -n airm -o json": (0, _jsonlist([{"metadata": {"name": "airm-api-x"}, "status": {"phase": "Running", "containerStatuses": [{"name": "airm", "ready": True, "restartCount": 5, "state": {"running": {}}, "lastState": {"terminated": {"reason": "Error"}}}]}}]), "")})
        self.assertEqual(self._status_of(p, "app-pods-stable"), "warn")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "app-pods-stable")
        self.assertIn("5-restarts", verdict)

    def test_ready_with_restarts_below_threshold_is_ok(self) -> None:
        _, p = self._run({"kubectl get pods -n airm -o json": (0, _jsonlist([{"metadata": {"name": "airm-api-x"}, "status": {"phase": "Running", "containerStatuses": [{"name": "airm", "ready": True, "restartCount": 2, "state": {"running": {}}}]}}]), "")})
        self.assertEqual(self._status_of(p, "app-pods-stable"), "ok")

    def test_restart_threshold_is_tunable(self) -> None:
        _, p = self._run(
            {"kubectl get pods -n airm -o json": (0, _jsonlist([{"metadata": {"name": "airm-api-x"}, "status": {"phase": "Running", "containerStatuses": [{"name": "airm", "ready": True, "restartCount": 2, "state": {"running": {}}}]}}]), "")},
            argv=["--restart-threshold", "2"],
        )
        self.assertEqual(self._status_of(p, "app-pods-stable"), "warn")

    def test_completed_job_pod_is_ignored(self) -> None:
        _, p = self._run({"kubectl get pods -n airm -o json": (0, _jsonlist([{"metadata": {"name": "airm-configure-x", "ownerReferences": [{"kind": "Job"}]}, "status": {"phase": "Succeeded", "containerStatuses": [{"name": "c", "ready": False, "restartCount": 0, "state": {"terminated": {"reason": "Completed"}}}]}}]), "")})
        self.assertEqual(self._status_of(p, "app-pods-stable"), "ok")

    def test_unschedulable_pod_is_surfaced_not_skipped(self) -> None:
        # A pod that never got scheduled has NO containerStatuses; skipping it would let the check
        # claim "all app pods Running/Ready" while a workload cannot start at all.
        _, p = self._run({"kubectl get pods -n aiwb -o json": (0, _jsonlist([{"metadata": {"name": "aiwb-job-x"}, "status": {"phase": "Pending", "startTime": _ts_ago(3600), "conditions": [{"type": "PodScheduled", "status": "False", "reason": "Unschedulable", "message": "0/3 nodes are available: insufficient cpu"}]}}]), "")})
        self.assertEqual(self._status_of(p, "app-pods-stable"), "warn")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "app-pods-stable")
        self.assertIn("Unschedulable", verdict)

    def test_recently_created_unscheduled_pod_within_grace_is_ok(self) -> None:
        # Still being scheduled is not yet a fault.
        _, p = self._run({"kubectl get pods -n aiwb -o json": (0, _jsonlist([{"metadata": {"name": "aiwb-job-x"}, "status": {"phase": "Pending", "startTime": _ts_ago(10), "conditions": [{"type": "PodScheduled", "status": "False", "reason": "Unschedulable"}]}}]), "")})
        self.assertEqual(self._status_of(p, "app-pods-stable"), "ok")

    def test_completed_job_pod_without_container_statuses_ignored(self) -> None:
        _, p = self._run({"kubectl get pods -n aiwb -o json": (0, _jsonlist([{"metadata": {"name": "done-x", "ownerReferences": [{"kind": "Job"}]}, "status": {"phase": "Succeeded", "startTime": _ts_ago(3600)}}]), "")})
        self.assertEqual(self._status_of(p, "app-pods-stable"), "ok")

    def test_restart_threshold_boundary(self) -> None:
        # Exactly at the threshold warns; one below does not.
        def pod(restarts: int) -> str:
            return _jsonlist([{"metadata": {"name": "airm-api-x"}, "status": {"phase": "Running", "containerStatuses": [{"name": "airm", "ready": True, "restartCount": restarts, "state": {"running": {}}}]}}])
        _, at = self._run({"kubectl get pods -n airm -o json": (0, pod(3), "")})
        _, below = self._run({"kubectl get pods -n airm -o json": (0, pod(2), "")})
        self.assertEqual(self._status_of(at, "app-pods-stable"), "warn")
        self.assertEqual(self._status_of(below, "app-pods-stable"), "ok")

    def test_lease_freshness_boundary(self) -> None:
        # A lease just inside the freshness window proves liveness; just outside does not.
        def lease(age: int) -> str:
            return _jsonlist([{"metadata": {"name": "external-provisioner-leader-csi-example-com", "namespace": "kube-system"}, "spec": {"renewTime": _ts_ago(age)}}])
        _, fresh = self._run({"kubectl get leases.coordination.k8s.io -A -o json": (0, lease(ec._LEASE_FRESH_SECONDS - 30), "")})
        _, stale = self._run({"kubectl get leases.coordination.k8s.io -A -o json": (0, lease(ec._LEASE_FRESH_SECONDS + 30), "")})
        self.assertEqual(self._status_of(fresh, "storage-provisioner"), "ok")
        self.assertEqual(self._status_of(stale, "storage-provisioner"), "warn")

    def test_storageclass_without_provisioner_is_inconclusive(self) -> None:
        _, p = self._run({"kubectl get storageclass -o json": (0, _jsonlist([{"metadata": {"name": "sc-x"}}]), "")})
        self.assertEqual(self._status_of(p, "storage-provisioner"), "inconclusive")

    def test_blank_provisioner_does_not_mask_unbacked_driver_warn(self) -> None:
        # Report every problem: an unidentifiable StorageClass is only a caveat; a different class
        # whose real driver is not registered is a confirmed WARN and must win.
        _, p = self._run({"kubectl get storageclass -o json": (0, _jsonlist([
            {"metadata": {"name": "blank-sc"}},
            {"metadata": {"name": "broken-sc"}, "provisioner": "missing.csi.driver"},
        ]), "")})
        self.assertEqual(self._status_of(p, "storage-provisioner"), "warn")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "storage-provisioner")
        self.assertIn("missing.csi.driver", verdict)
        self.assertIn("blank-sc", verdict)

    def test_scheduled_init_failure_not_mislabelled_unscheduled(self) -> None:
        # The pod has been scheduled and is stuck in an init container. It should be named by the
        # init failure only, not also as Unscheduled(Pending).
        _, p = self._run({"kubectl get pods -n aiwb -o json": (0, _jsonlist([{
            "metadata": {"name": "aiwb-api-x"},
            "status": {
                "phase": "Pending", "startTime": _ts_ago(3600),
                "conditions": [{"type": "PodScheduled", "status": "True"}],
                "initContainerStatuses": [{"name": "wait-for-db", "state": {"waiting": {"reason": "ImagePullBackOff"}}}],
            },
        }]), "")})
        self.assertEqual(self._status_of(p, "app-pods-stable"), "warn")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "app-pods-stable")
        self.assertIn("init:wait-for-db", verdict)
        self.assertNotIn("Unscheduled", verdict)

    def test_old_pending_pod_without_conditions_is_surfaced(self) -> None:
        # An old Pending pod with no containerStatuses and no PodScheduled condition must not fall
        # through to the all-clear; it is not affirmatively scheduled.
        _, p = self._run({"kubectl get pods -n aiwb -o json": (0, _jsonlist([{"metadata": {"name": "old-pending"}, "status": {"phase": "Pending", "startTime": _ts_ago(3600)}}]), "")})
        self.assertEqual(self._status_of(p, "app-pods-stable"), "warn")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "app-pods-stable")
        self.assertIn("Unscheduled", verdict)

    def test_app_namespaces_absent_is_inconclusive(self) -> None:
        _, p = self._run({
            "kubectl get pods -n aiwb -o json": (1, "", 'namespaces "aiwb" not found'),
            "kubectl get pods -n airm -o json": (1, "", 'namespaces "airm" not found'),
        })
        self.assertEqual(self._status_of(p, "app-pods-stable"), "inconclusive")

    def test_app_pods_unreadable_is_inconclusive(self) -> None:
        _, p = self._run({"kubectl get pods -n aiwb -o json": (1, "", "Error from server (Forbidden)")})
        self.assertEqual(self._status_of(p, "app-pods-stable"), "inconclusive")

    def test_notready_pod_within_startup_grace_is_ok(self) -> None:
        # A freshly-created NotReady pod is a rollout in progress, not a fault — must NOT warn.
        _, p = self._run({"kubectl get pods -n aiwb -o json": (0, _jsonlist([{"metadata": {"name": "aiwb-api-x"}, "status": {"phase": "Running", "startTime": _ts_ago(10), "containerStatuses": [{"name": "aiwb", "ready": False, "restartCount": 0, "state": {"running": {}}}]}}]), "")})
        self.assertEqual(self._status_of(p, "app-pods-stable"), "ok")

    def test_notready_pod_within_grace_fractional_timestamp(self) -> None:
        # A fractional-second (RFC3339Nano) startTime must still parse, so a just-started NotReady
        # pod stays within grace and is not flagged.
        recent = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=10)).strftime("%Y-%m-%dT%H:%M:%S.123456Z")
        _, p = self._run({"kubectl get pods -n aiwb -o json": (0, _jsonlist([{"metadata": {"name": "aiwb-api-x"}, "status": {"phase": "Running", "startTime": recent, "containerStatuses": [{"name": "aiwb", "ready": False, "restartCount": 0, "state": {"running": {}}}]}}]), "")})
        self.assertEqual(self._status_of(p, "app-pods-stable"), "ok")

    def test_notready_pod_past_grace_is_problem(self) -> None:
        _, p = self._run({"kubectl get pods -n aiwb -o json": (0, _jsonlist([{"metadata": {"name": "aiwb-api-x"}, "status": {"phase": "Running", "startTime": _ts_ago(3600), "containerStatuses": [{"name": "aiwb", "ready": False, "restartCount": 0, "state": {"running": {}}}]}}]), "")})
        self.assertEqual(self._status_of(p, "app-pods-stable"), "warn")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "app-pods-stable")
        self.assertIn("NotReady", verdict)

    def test_init_container_imagepull_is_problem(self) -> None:
        # An init container stuck pulling blocks the pod from ever starting — flag it, named init.
        _, p = self._run({"kubectl get pods -n airm -o json": (0, _jsonlist([{"metadata": {"name": "airm-api-x"}, "status": {"phase": "Pending", "startTime": _ts_ago(30), "initContainerStatuses": [{"name": "wait-for-db", "ready": False, "restartCount": 0, "state": {"waiting": {"reason": "ImagePullBackOff"}}}], "containerStatuses": []}}]), "")})
        self.assertEqual(self._status_of(p, "app-pods-stable"), "warn")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "app-pods-stable")
        self.assertIn("init:wait-for-db", verdict)

    def test_aimartifact_answer_after_warning_line_is_read(self) -> None:
        # kubectl may print a warning line before the yes/no answer on stdout; the last line wins.
        _, p = self._run({"kubectl auth can-i create aimartifacts.aim.eai.amd.com -n e2e-apiserver-testing": (0, "Warning: resource requires --subresource\nyes", "")})
        self.assertEqual(self._status_of(p, "aimartifact-rbac"), "ok")

    # ---- aiwb deployments ----
    def test_aiwb_api_not_available_is_problem(self) -> None:
        _, p = self._run({"kubectl get deploy aiwb-api -n aiwb -o json": (0, json.dumps({"status": {"conditions": [{"type": "Available", "status": "False"}], "readyReplicas": 0}}), "")})
        self.assertEqual(self._status_of(p, "aiwb-api-healthy"), "warn")

    def test_aiwb_api_absent_is_inconclusive(self) -> None:
        _, p = self._run({"kubectl get deploy aiwb-api -n aiwb -o json": (1, "", 'deployments.apps "aiwb-api" not found')})
        self.assertEqual(self._status_of(p, "aiwb-api-healthy"), "inconclusive")

    # ---- gpu schedulable ----
    def test_no_gpu_nodes_is_ok_without_require(self) -> None:
        _, p = self._run({"kubectl get nodes -o json": (0, _jsonlist([{"metadata": {"labels": {}}, "status": {"capacity": {}, "allocatable": {}}}]), "")})
        self.assertEqual(self._status_of(p, "gpu-schedulable"), "ok")

    def test_no_gpu_nodes_is_problem_with_require(self) -> None:
        _, p = self._run(
            {"kubectl get nodes -o json": (0, _jsonlist([{"metadata": {"labels": {}}, "status": {"capacity": {}, "allocatable": {}}}]), "")},
            argv=["--require-gpu"],
        )
        self.assertEqual(self._status_of(p, "gpu-schedulable"), "warn")

    def test_gpu_capacity_but_zero_allocatable_is_problem(self) -> None:
        _, p = self._run({"kubectl get nodes -o json": (0, _jsonlist([{"metadata": {"labels": {}}, "status": {"capacity": {"amd.com/gpu": "8"}, "allocatable": {"amd.com/gpu": "0"}}}]), "")})
        self.assertEqual(self._status_of(p, "gpu-schedulable"), "warn")

    def test_gpu_allocatable_but_linked_queue_has_no_quota_is_problem(self) -> None:
        _, p = self._run({
            "kubectl get clusterqueues.kueue.x-k8s.io project-queue -o json": (0, json.dumps({"spec": {"resourceGroups": []}}), ""),
        })
        self.assertEqual(self._status_of(p, "gpu-schedulable"), "warn")

    def test_gpu_zero_quota_but_cohort_borrowing_is_ok(self) -> None:
        # AIRM project queues join the kaiwo cohort with borrowing enabled, so zero local quota still
        # admits GPU jobs. gpu-schedulable must not contradict check_airm_quota_health, which treats
        # this same shape as healthy.
        _, p = self._run({
            "kubectl get clusterqueues.kueue.x-k8s.io project-queue -o json": (0, json.dumps({"spec": {"cohort": "kaiwo", "resourceGroups": []}}), ""),
        })
        self.assertEqual(self._status_of(p, "gpu-schedulable"), "ok")

    def test_gpu_allocatable_unreadable_localqueue_is_inconclusive(self) -> None:
        _, p = self._run({"kubectl get localqueues.kueue.x-k8s.io -n e2e-apiserver-testing -o json": (1, "", "no such CRD")})
        self.assertEqual(self._status_of(p, "gpu-schedulable"), "inconclusive")

    def test_gpu_allocatable_without_localqueue_is_problem(self) -> None:
        _, p = self._run({"kubectl get localqueues.kueue.x-k8s.io -n e2e-apiserver-testing -o json": (0, _jsonlist([]), "")})
        self.assertEqual(self._status_of(p, "gpu-schedulable"), "warn")

    def test_unrelated_clusterqueue_quota_does_not_false_pass(self) -> None:
        _, p = self._run({
            "kubectl get clusterqueues.kueue.x-k8s.io project-queue -o json": (0, json.dumps({"metadata": {"name": "project-queue"}, "spec": {"resourceGroups": []}}), ""),
            "kubectl get clusterqueues.kueue.x-k8s.io -o json": (0, _jsonlist([{"metadata": {"name": "unrelated"}, "spec": {"resourceGroups": [{"flavors": [{"resources": [{"name": "amd.com/gpu", "nominalQuota": "8"}]}]}]}}]), ""),
        })
        self.assertEqual(self._status_of(p, "gpu-schedulable"), "warn")

    def test_missing_linked_clusterqueue_is_problem(self) -> None:
        _, p = self._run({
            "kubectl get clusterqueues.kueue.x-k8s.io project-queue -o json": (1, "", 'clusterqueues.kueue.x-k8s.io "project-queue" not found'),
        })
        self.assertEqual(self._status_of(p, "gpu-schedulable"), "warn")

    def test_multiple_localqueues_selected_by_project_name(self) -> None:
        # The queue named for the project is chosen even when the API lists another first.
        _, p = self._run({
            "kubectl get localqueues.kueue.x-k8s.io -n e2e-apiserver-testing -o json": (0, _jsonlist([
                {"metadata": {"name": "other-queue"}, "spec": {"clusterQueue": "gpu-cq"}},
                {"metadata": {"name": "e2e-apiserver-testing"}, "spec": {"clusterQueue": "project-queue"}},
            ]), ""),
            "kubectl get clusterqueues.kueue.x-k8s.io gpu-cq -o json": (0, json.dumps({"spec": {"resourceGroups": [{"flavors": [{"resources": [{"name": "amd.com/gpu", "nominalQuota": "8"}]}]}]}}), ""),
            "kubectl get clusterqueues.kueue.x-k8s.io project-queue -o json": (0, json.dumps({"spec": {"resourceGroups": []}}), ""),
        })
        # The project queue has no quota, so following the arbitrary first queue would false-pass.
        self.assertEqual(self._status_of(p, "gpu-schedulable"), "warn")

    def test_multiple_unnamed_localqueues_are_ambiguous(self) -> None:
        _, p = self._run({
            "kubectl get localqueues.kueue.x-k8s.io -n e2e-apiserver-testing -o json": (0, _jsonlist([
                {"metadata": {"name": "queue-a"}, "spec": {"clusterQueue": "cq-a"}},
                {"metadata": {"name": "queue-b"}, "spec": {"clusterQueue": "cq-b"}},
            ]), ""),
        })
        self.assertEqual(self._status_of(p, "gpu-schedulable"), "inconclusive")

    def test_test_namespace_selects_its_own_localqueue(self) -> None:
        _, p = self._run(
            {
                "kubectl get localqueues.kueue.x-k8s.io -n custom-ns -o json": (0, _jsonlist([{"spec": {"clusterQueue": "custom-queue"}}]), ""),
                "kubectl get clusterqueues.kueue.x-k8s.io custom-queue -o json": (0, json.dumps({"spec": {"resourceGroups": [{"flavors": [{"resources": [{"name": "amd.com/gpu", "nominalQuota": "4"}]}]}]}}), ""),
                "kubectl auth can-i create aimartifacts.aim.eai.amd.com -n custom-ns": (0, "yes", ""),
            },
            argv=["--test-namespace", "custom-ns"],
        )
        self.assertEqual(self._status_of(p, "gpu-schedulable"), "ok")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "gpu-schedulable")
        self.assertIn("custom-ns", verdict)

    # ---- multiple problems ----
    def test_multiple_problems_all_reported(self) -> None:
        code, p = self._run({
            "kubectl get volumes.longhorn.io -A -o json": (0, _jsonlist([{"metadata": {"name": "v-a"}, "status": {"robustness": "faulted", "state": "detached"}}]), ""),
            "kubectl get pods -A --field-selector=status.phase=Pending -o json": (0, _jsonlist([{"metadata": {"namespace": "proj", "name": "train-0"}, "status": {"conditions": [{"type": "PodScheduled", "status": "False", "message": "pod has unbound immediate PersistentVolumeClaims"}]}}]), ""),
        })
        self.assertEqual(code, 1)
        self.assertEqual(self._status_of(p, "longhorn-health"), "warn")
        self.assertEqual(self._status_of(p, "stuck-storage-pods"), "warn")

    # ---- release-spec-skew (opt-in) ----
    # Fake commit ids the stubbed git resolves tags to. Distinct and hex-shaped.
    _SPEC = "aaaaaaaaaaaa1111"
    _AIWB_DEP = "bbbbbbbbbbbb2222"
    _AIRM_DEP = "cccccccccccc3333"
    # Running-manifest digests (imageID), distinct per product so a uniform digest is proven.
    _AIWB_DIGEST = "sha256:" + "b" * 64
    _AIRM_DIGEST = "sha256:" + "c" * 64

    def _skew_git(self, *, spec_resolves: bool = True,
                  aiwb_tag: str = "2.0.2-rc.2", airm_tag: str = "2.0.2-rc.3",
                  aiwb_commit: str | None = None, airm_commit: str | None = None,
                  aiwb_spec_in_dep: int = 0, airm_spec_in_dep: int = 0,
                  aiwb_dep_in_spec: int = 0, airm_dep_in_spec: int = 0,
                  extra: dict[str, tuple[int, str, str]] | None = None) -> dict[str, tuple[int, str, str]]:
        """Build the git + deployment stub table for a skew scenario.

        *_spec_in_dep / *_dep_in_spec are the `merge-base --is-ancestor` return codes
        (0 = ancestor, 1 = not an ancestor, any other value such as 128 = git error). aiwb_commit /
        airm_commit default to a resolvable commit id; to make a deployed tag unresolvable, override
        its `--verify --quiet refs/tags/<tag>` entry to a non-zero rc (see the unresolvable-tag tests).
        """
        aiwb_commit = self._AIWB_DEP if aiwb_commit is None else aiwb_commit
        airm_commit = self._AIRM_DEP if airm_commit is None else airm_commit
        t: dict[str, tuple[int, str, str]] = {
            "rev-parse --is-inside-work-tree": (0, "true", ""),
            "rev-parse --is-shallow-repository": (0, "false", ""),
            f"rev-parse --verify --quiet {self._SPEC}^{{commit}}": (
                (0, self._SPEC, "") if spec_resolves else (1, "", "")),
            "kubectl get deploy aiwb-api -n aiwb -o json": (0, json.dumps({
                "metadata": {"generation": 4},
                "spec": {"replicas": 1, "selector": {"matchLabels": {"app": "aiwb-api"}}},
                "status": {"observedGeneration": 4, "replicas": 1, "updatedReplicas": 1, "readyReplicas": 1,
                           "availableReplicas": 1, "unavailableReplicas": 0},
            }), ""),
            "kubectl get deploy airm-api -n airm -o json": (0, json.dumps({
                "metadata": {"generation": 7},
                "spec": {"replicas": 1, "selector": {"matchLabels": {"app": "airm-api"}}},
                "status": {"observedGeneration": 7, "replicas": 1, "updatedReplicas": 1, "readyReplicas": 1,
                           "availableReplicas": 1, "unavailableReplicas": 0},
            }), ""),
            "kubectl get pods -n aiwb -l app=aiwb-api -o json": (0, _jsonlist([{
                "metadata": {"name": "aiwb-api-1"},
                "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}],
                           "containerStatuses": [{"name": "aiwb", "image": f"registry.example.com/aiwb-api:{aiwb_tag}",
                                                  "imageID": f"registry.example.com/aiwb-api@{self._AIWB_DIGEST}"}]},
            }]), ""),
            "kubectl get pods -n airm -l app=airm-api -o json": (0, _jsonlist([{
                "metadata": {"name": "airm-api-1"},
                "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}],
                           "containerStatuses": [{"name": "airm", "image": f"registry.example.com/airm-api:{airm_tag}",
                                                  "imageID": f"registry.example.com/airm-api@{self._AIRM_DIGEST}"}]},
            }]), ""),
        }
        # Each product's release tag resolves to its commit, plus both ancestry comparisons. A test
        # that wants an unresolvable tag overrides the matching refs/tags entry to a non-zero rc.
        t[f"--verify --quiet refs/tags/{aiwb_tag}^{{commit}}"] = (0, aiwb_commit, "")
        t[f"--verify --quiet refs/tags/{airm_tag}^{{commit}}"] = (0, airm_commit, "")
        t[f"merge-base --is-ancestor {self._SPEC} {aiwb_commit}"] = (aiwb_spec_in_dep, "", "")
        t[f"merge-base --is-ancestor {aiwb_commit} {self._SPEC}"] = (aiwb_dep_in_spec, "", "")
        t[f"merge-base --is-ancestor {self._SPEC} {airm_commit}"] = (airm_spec_in_dep, "", "")
        t[f"merge-base --is-ancestor {airm_commit} {self._SPEC}"] = (airm_dep_in_spec, "", "")
        t.update(extra or {})
        return t

    def _skew_argv(self) -> list[str]:
        return ["--spec-revision", self._SPEC, "--core-repo", "/core"]

    def test_skew_not_run_without_spec_revision(self) -> None:
        # The check is opt-in: an ordinary run must not include it (and must not touch git).
        _, p = self._run()
        names = [c["name"] for c in p["checks"]]
        self.assertNotIn("release-spec-skew", names)

    def test_skew_focused_subcommand_returns_one_check(self) -> None:
        code, p = self._run(
            self._skew_git(aiwb_spec_in_dep=0, airm_spec_in_dep=0),
            argv=["release-spec-skew", self._SPEC, "--core-repo", "/core"],
        )
        self.assertEqual(code, 0)
        self.assertEqual([c["name"] for c in p["checks"]], ["release-spec-skew"])

    def _capture_skew_args(self, argv: list[str]) -> dict[str, str]:
        """Run main() with the skew check stubbed, capturing the (spec_revision, core_repo) it wires."""
        captured: dict[str, str] = {}

        def fake(spec_revision: str, core_repo: str) -> Any:
            captured["spec"] = spec_revision
            captured["repo"] = core_repo
            return ec.CheckResult("release-spec-skew", ec.OK, "stub")

        orig = ec.check_release_spec_skew
        _bind("check_release_spec_skew", fake)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                ec.main([*argv, "--json"])
        finally:
            _bind("check_release_spec_skew", orig)
        return captured

    def test_skew_core_repo_before_subcommand_is_honored(self) -> None:
        # Regression: --core-repo passed BEFORE the subcommand must reach the check, not be clobbered
        # by the subparser's default (the argparse shared-dest footgun).
        captured = self._capture_skew_args(["--core-repo", "/before", "release-spec-skew", "abc123"])
        self.assertEqual(captured["repo"], "/before")
        self.assertEqual(captured["spec"], "abc123")

    def test_skew_core_repo_after_subcommand_is_honored(self) -> None:
        captured = self._capture_skew_args(["release-spec-skew", "abc123", "--core-repo", "/after"])
        self.assertEqual(captured["repo"], "/after")

    def test_skew_core_repo_defaults_to_cwd_when_unset(self) -> None:
        captured = self._capture_skew_args(["release-spec-skew", "abc123"])
        self.assertEqual(captured["repo"], ".")

    def test_skew_deployed_contains_spec_is_ok(self) -> None:
        # Both deployed products contain the spec revision (spec is an ancestor of each deployed commit).
        _, p = self._run(self._skew_git(aiwb_spec_in_dep=0, airm_spec_in_dep=0), argv=self._skew_argv())
        self.assertEqual(self._status_of(p, "release-spec-skew"), "ok")

    def test_skew_deployed_predates_spec_is_problem(self) -> None:
        # aiwb deployed predates the spec: spec not ancestor of deployed (1), deployed ancestor of spec (0).
        _, p = self._run(self._skew_git(aiwb_spec_in_dep=1, aiwb_dep_in_spec=0), argv=self._skew_argv())
        self.assertEqual(self._status_of(p, "release-spec-skew"), "warn")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "release-spec-skew")
        self.assertIn("aiwb", verdict)
        self.assertIn("predates", verdict)

    def test_skew_diverged_deployment_is_problem(self) -> None:
        # Neither ancestor relation holds -> diverged -> WARN (deployment lacks the specs' behaviour).
        _, p = self._run(self._skew_git(airm_spec_in_dep=1, airm_dep_in_spec=1), argv=self._skew_argv())
        self.assertEqual(self._status_of(p, "release-spec-skew"), "warn")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "release-spec-skew")
        self.assertIn("diverged", verdict)

    def test_skew_main_sha_tag_resolves_via_trailing_sha(self) -> None:
        # A main-<sha> tag with no matching release tag falls back to the trailing git short SHA.
        git = self._skew_git(airm_tag="main-fdb389c", airm_commit=None)
        git["--verify --quiet refs/tags/main-fdb389c^{commit}"] = (1, "", "")
        git["--verify --quiet fdb389c^{commit}"] = (0, "fdb389c" + "1" * 33, "")
        git[f"merge-base --is-ancestor {self._SPEC} {'fdb389c' + '1' * 33}"] = (0, "", "")
        _, p = self._run(git, argv=self._skew_argv())
        self.assertEqual(self._status_of(p, "release-spec-skew"), "ok")

    def test_skew_calendar_rc_release_tag_resolves(self) -> None:
        _, p = self._run(
            self._skew_git(aiwb_tag="v2025.08-rc.21", aiwb_spec_in_dep=0, airm_spec_in_dep=0),
            argv=self._skew_argv(),
        )
        self.assertEqual(self._status_of(p, "release-spec-skew"), "ok")

    def test_skew_calendar_final_release_tag_resolves(self) -> None:
        _, p = self._run(
            self._skew_git(airm_tag="v2025.08.002", aiwb_spec_in_dep=0, airm_spec_in_dep=0),
            argv=self._skew_argv(),
        )
        self.assertEqual(self._status_of(p, "release-spec-skew"), "ok")

    def test_skew_unresolvable_tag_is_inconclusive(self) -> None:
        # A deployed tag that matches neither a release tag nor a trailing SHA cannot be placed.
        git = self._skew_git(airm_tag="weird-opaque", airm_commit=None)
        git["--verify --quiet refs/tags/weird-opaque^{commit}"] = (1, "", "")
        _, p = self._run(git, argv=self._skew_argv())
        self.assertEqual(self._status_of(p, "release-spec-skew"), "inconclusive")

    def test_skew_mutable_branch_tag_is_inconclusive(self) -> None:
        # A bare image tag `main` must not resolve through refs/heads/main or even a moving tag of the
        # same name; it is not one of the established immutable release-name families.
        _, p = self._run(self._skew_git(airm_tag="main", airm_commit=None), argv=self._skew_argv())
        self.assertEqual(self._status_of(p, "release-spec-skew"), "inconclusive")

    def test_skew_branch_like_calendar_tag_is_inconclusive(self) -> None:
        # Calendar-looking branch names do not become releases without one of the exact known forms.
        _, p = self._run(self._skew_git(airm_tag="v2025.08-main", airm_commit=None), argv=self._skew_argv())
        self.assertEqual(self._status_of(p, "release-spec-skew"), "inconclusive")

    def test_skew_spec_revision_unresolvable_is_inconclusive(self) -> None:
        _, p = self._run(self._skew_git(spec_resolves=False), argv=self._skew_argv())
        self.assertEqual(self._status_of(p, "release-spec-skew"), "inconclusive")

    def test_skew_bad_core_repo_is_inconclusive(self) -> None:
        git = self._skew_git()
        git["rev-parse --is-inside-work-tree"] = (128, "", "not a git repository")
        _, p = self._run(git, argv=self._skew_argv())
        self.assertEqual(self._status_of(p, "release-spec-skew"), "inconclusive")

    def test_skew_absent_deployment_is_inconclusive_not_ok(self) -> None:
        # A product not deployed cannot be confirmed compatible; with the other one OK it stays INCONCLUSIVE.
        git = self._skew_git(aiwb_spec_in_dep=0)
        git["kubectl get deploy airm-api -n airm -o json"] = (1, "", 'deployments.apps "airm-api" not found')
        _, p = self._run(git, argv=self._skew_argv())
        self.assertEqual(self._status_of(p, "release-spec-skew"), "inconclusive")

    def test_skew_digest_only_image_is_inconclusive(self) -> None:
        git = self._skew_git(aiwb_spec_in_dep=0)
        git["kubectl get pods -n airm -l app=airm-api -o json"] = (0, _jsonlist([{
            "metadata": {"name": "airm-api-1"},
            "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}],
                       "containerStatuses": [{"name": "airm", "image": "registry.example.com/airm-api@sha256:" + "a" * 64,
                                              "imageID": f"registry.example.com/airm-api@{self._AIRM_DIGEST}"}]},
        }]), "")
        _, p = self._run(git, argv=self._skew_argv())
        self.assertEqual(self._status_of(p, "release-spec-skew"), "inconclusive")

    def test_skew_tag_plus_digest_is_inconclusive(self) -> None:
        # OCI selects the digest, not the optional tag before it. Without trusted digest provenance,
        # the tag cannot establish which source commit is running.
        git = self._skew_git(aiwb_spec_in_dep=0)
        git["kubectl get pods -n airm -l app=airm-api -o json"] = (0, _jsonlist([{
            "metadata": {"name": "airm-api-1"},
            "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}],
                       "containerStatuses": [{"name": "airm", "image": "registry.example.com/airm-api:2.0.2-rc.3@sha256:" + "a" * 64,
                                              "imageID": f"registry.example.com/airm-api@{self._AIRM_DIGEST}"}]},
        }]), "")
        _, p = self._run(git, argv=self._skew_argv())
        self.assertEqual(self._status_of(p, "release-spec-skew"), "inconclusive")

    def test_skew_incomplete_rollout_is_inconclusive(self) -> None:
        git = self._skew_git(aiwb_spec_in_dep=0)
        git["kubectl get deploy airm-api -n airm -o json"] = (0, json.dumps({
            "metadata": {"generation": 8},
            "spec": {"replicas": 1, "selector": {"matchLabels": {"app": "airm-api"}}},
            "status": {"observedGeneration": 8, "replicas": 1, "updatedReplicas": 1, "readyReplicas": 1,
                       "availableReplicas": 1, "unavailableReplicas": 1},
        }), "")
        _, p = self._run(git, argv=self._skew_argv())
        self.assertEqual(self._status_of(p, "release-spec-skew"), "inconclusive")

    def test_skew_mixed_ready_pod_images_are_inconclusive(self) -> None:
        git = self._skew_git(aiwb_spec_in_dep=0)
        git["kubectl get deploy airm-api -n airm -o json"] = (0, json.dumps({
            "metadata": {"generation": 8},
            "spec": {"replicas": 2, "selector": {"matchLabels": {"app": "airm-api"}}},
            "status": {"observedGeneration": 8, "replicas": 2, "updatedReplicas": 2, "readyReplicas": 2,
                       "availableReplicas": 2, "unavailableReplicas": 0},
        }), "")
        git["kubectl get pods -n airm -l app=airm-api -o json"] = (0, _jsonlist([
            {"metadata": {"name": "airm-api-old"}, "status": {"phase": "Running",
             "conditions": [{"type": "Ready", "status": "True"}], "containerStatuses": [
                 {"name": "airm", "image": "registry.example.com/airm-api:2.0.2-rc.2",
                  "imageID": f"registry.example.com/airm-api@{self._AIRM_DIGEST}"}]}},
            {"metadata": {"name": "airm-api-new"}, "status": {"phase": "Running",
             "conditions": [{"type": "Ready", "status": "True"}], "containerStatuses": [
                 {"name": "airm", "image": "registry.example.com/airm-api:2.0.2-rc.3",
                  "imageID": f"registry.example.com/airm-api@{self._AIRM_DIGEST}"}]}},
        ]), "")
        _, p = self._run(git, argv=self._skew_argv())
        self.assertEqual(self._status_of(p, "release-spec-skew"), "inconclusive")

    def test_skew_mixed_running_digests_under_one_tag_is_inconclusive(self) -> None:
        # The partial-retarget case: both Ready pods advertise the same tag text, but their running
        # imageID manifests differ — some pods serve an older build. Never OK/WARN.
        git = self._skew_git(aiwb_spec_in_dep=0)
        git["kubectl get deploy airm-api -n airm -o json"] = (0, json.dumps({
            "metadata": {"generation": 8},
            "spec": {"replicas": 2, "selector": {"matchLabels": {"app": "airm-api"}}},
            "status": {"observedGeneration": 8, "replicas": 2, "updatedReplicas": 2, "readyReplicas": 2,
                       "availableReplicas": 2, "unavailableReplicas": 0},
        }), "")
        git["kubectl get pods -n airm -l app=airm-api -o json"] = (0, _jsonlist([
            {"metadata": {"name": "airm-api-a"}, "status": {"phase": "Running",
             "conditions": [{"type": "Ready", "status": "True"}], "containerStatuses": [
                 {"name": "airm", "image": "registry.example.com/airm-api:2.0.2-rc.3",
                  "imageID": "registry.example.com/airm-api@sha256:" + "1" * 64}]}},
            {"metadata": {"name": "airm-api-b"}, "status": {"phase": "Running",
             "conditions": [{"type": "Ready", "status": "True"}], "containerStatuses": [
                 {"name": "airm", "image": "registry.example.com/airm-api:2.0.2-rc.3",
                  "imageID": "registry.example.com/airm-api@sha256:" + "2" * 64}]}},
        ]), "")
        _, p = self._run(git, argv=self._skew_argv())
        self.assertEqual(self._status_of(p, "release-spec-skew"), "inconclusive")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "release-spec-skew")
        self.assertIn("different running manifests", verdict)

    def test_skew_missing_running_digest_is_inconclusive(self) -> None:
        # imageID absent (never pulled / status not populated): the serving manifest is unknown.
        git = self._skew_git(aiwb_spec_in_dep=0)
        git["kubectl get pods -n airm -l app=airm-api -o json"] = (0, _jsonlist([{
            "metadata": {"name": "airm-api-1"},
            "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}],
                       "containerStatuses": [{"name": "airm", "image": "registry.example.com/airm-api:2.0.2-rc.3"}]},
        }]), "")
        _, p = self._run(git, argv=self._skew_argv())
        self.assertEqual(self._status_of(p, "release-spec-skew"), "inconclusive")

    def test_skew_missing_product_container_is_inconclusive_not_sidecar(self) -> None:
        # Never fall back to a sidecar when the chart's explicit product container is absent.
        git = self._skew_git(aiwb_spec_in_dep=0)
        git["kubectl get pods -n airm -l app=airm-api -o json"] = (0, _jsonlist([{
            "metadata": {"name": "airm-api-1"},
            "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}],
                       "containerStatuses": [{"name": "metrics-sidecar", "image": "example.com/sidecar:2.0.2-rc.3"}]},
        }]), "")
        _, p = self._run(git, argv=self._skew_argv())
        self.assertEqual(self._status_of(p, "release-spec-skew"), "inconclusive")

    def test_skew_problem_wins_over_unconfirmed(self) -> None:
        # A confirmed older product WARNs even if the other product is unreadable (report the problem).
        git = self._skew_git(aiwb_spec_in_dep=1, aiwb_dep_in_spec=0)
        git["kubectl get deploy airm-api -n airm -o json"] = (1, "", "Error from server (Forbidden)")
        _, p = self._run(git, argv=self._skew_argv())
        self.assertEqual(self._status_of(p, "release-spec-skew"), "warn")

    def test_skew_git_comparison_error_is_inconclusive(self) -> None:
        # merge-base returning a non 0/1 code (e.g. bad object) is not a definitive answer.
        _, p = self._run(self._skew_git(aiwb_spec_in_dep=128, airm_spec_in_dep=0), argv=self._skew_argv())
        self.assertEqual(self._status_of(p, "release-spec-skew"), "inconclusive")

    def test_skew_second_git_comparison_error_is_inconclusive_not_diverged(self) -> None:
        # The first comparison definitively says the deployment does not contain the specs, but the
        # reverse comparison errors. That does NOT prove divergence; it remains INCONCLUSIVE.
        _, p = self._run(
            self._skew_git(aiwb_spec_in_dep=1, aiwb_dep_in_spec=128, airm_spec_in_dep=0),
            argv=self._skew_argv(),
        )
        self.assertEqual(self._status_of(p, "release-spec-skew"), "inconclusive")
        verdict = next(c["verdict"] for c in p["checks"] if c["name"] == "release-spec-skew")
        self.assertNotIn("diverged", verdict)

    def test_skew_negative_ancestry_in_shallow_repo_is_inconclusive(self) -> None:
        # A real ancestor may sit beyond the shallow boundary, where merge-base returns 1. Never
        # turn that absence-from-fetched-history into a WARN.
        git = self._skew_git(aiwb_spec_in_dep=1, aiwb_dep_in_spec=0, airm_spec_in_dep=0)
        git["rev-parse --is-shallow-repository"] = (0, "true", "")
        _, p = self._run(git, argv=self._skew_argv())
        self.assertEqual(self._status_of(p, "release-spec-skew"), "inconclusive")

    def test_skew_unreadable_shallow_state_is_inconclusive(self) -> None:
        git = self._skew_git()
        git["rev-parse --is-shallow-repository"] = (128, "", "git error")
        _, p = self._run(git, argv=self._skew_argv())
        self.assertEqual(self._status_of(p, "release-spec-skew"), "inconclusive")

    # ---- image-exists subcommand ----
    def test_image_exists_not_found_via_skopeo_is_problem(self) -> None:
        code, p = self._run(
            {"skopeo inspect docker://reg/repo:tag": (1, "", "manifest unknown: manifest tagged tag not found")},
            argv=["image-exists", "reg/repo:tag"],
            which=lambda name: "/usr/bin/skopeo" if name == "skopeo" else None,
        )
        self.assertEqual(p["overall"], "problems")
        self.assertEqual(code, 1)
        self.assertEqual(p["checks"][0]["status"], "warn")

    def test_image_exists_auth_required_is_inconclusive_not_problem(self) -> None:
        code, p = self._run(
            {"skopeo inspect docker://reg/private:tag": (1, "", "unauthorized: authentication required")},
            argv=["image-exists", "reg/private:tag"],
            which=lambda name: "/usr/bin/skopeo" if name == "skopeo" else None,
        )
        self.assertEqual(p["overall"], "inconclusive")
        self.assertEqual(code, 3)
        self.assertEqual(p["checks"][0]["status"], "inconclusive")

    def test_official_image_maps_to_library_on_hub(self) -> None:
        # An owner-less official image (ubuntu:latest) is checkable via the Hub library/<name> path
        # even with no inspection tool present. Patch which->None and urlopen so no network is hit.
        captured: dict[str, str] = {}

        class _Resp:
            status = 200

            def __enter__(self) -> _Resp:
                return self

            def __exit__(self, *a: object) -> None:
                return None

        def fake_urlopen(url: str, timeout: int = 15) -> _Resp:
            captured["url"] = url
            return _Resp()

        orig_which, orig_open = shutil.which, urllib.request.urlopen
        _shutil.which = lambda _n: None
        _urllib_request.urlopen = fake_urlopen
        try:
            status, detail = ec.image_exists("ubuntu:latest")
        finally:
            shutil.which, urllib.request.urlopen = orig_which, orig_open
        self.assertIn("library/ubuntu/tags/latest", captured.get("url", ""))
        self.assertEqual(status, "ok")

    def test_digest_ref_not_routed_to_hub_tag_api(self) -> None:
        # A digest ref (name@sha256:...) can't be validated by the Hub tag API; with no inspection
        # tool present it must stay inconclusive, not build a bogus tag URL.
        orig_which, orig_open = shutil.which, urllib.request.urlopen

        def _boom(*_a: object, **_k: object) -> None:
            raise AssertionError("urlopen must not be called for a digest ref")

        _shutil.which = lambda _n: None
        _urllib_request.urlopen = _boom
        try:
            status, detail = ec.image_exists("ubuntu@sha256:" + "a" * 64)
        finally:
            shutil.which, urllib.request.urlopen = orig_which, orig_open
        self.assertEqual(status, "inconclusive")

    def test_host_port_registry_not_routed_to_hub(self) -> None:
        # With no inspection tool available, a host:port registry ref (localhost:5000/repo:tag) must
        # NOT be treated as a Docker Hub owner and hit the Hub tag API — it stays inconclusive.
        code, p = self._run(
            {},  # no skopeo/crane/docker on PATH (which defaults to None)
            argv=["image-exists", "localhost:5000/repo:tag"],
        )
        self.assertEqual(p["checks"][0]["status"], "inconclusive")
        self.assertNotIn("hub api", p["checks"][0]["verdict"].lower())
        self.assertEqual(code, 3)

    def test_image_exists_present_is_ok(self) -> None:
        code, p = self._run(
            {"skopeo inspect docker://reg/repo:good": (0, "{}", "")},
            argv=["image-exists", "reg/repo:good"],
            which=lambda name: "/usr/bin/skopeo" if name == "skopeo" else None,
        )
        self.assertEqual(code, 0)
        self.assertEqual(p["checks"][0]["status"], "ok")

    # ---- optional image in a full run ----
    def test_full_run_with_image_flag_includes_image_check(self) -> None:
        _, p = self._run(
            {"skopeo inspect docker://reg/repo:tag": (0, "{}", "")},
            argv=["--image", "reg/repo:tag"],
            which=lambda name: "/usr/bin/skopeo" if name == "skopeo" else None,
        )
        self.assertEqual(self._status_of(p, "image-exists:reg/repo:tag"), "ok")

    def test_json_flag_works_before_the_subcommand(self) -> None:
        # `--json image-exists REF` must emit JSON too (the shared parent parser fix); previously a
        # subparser-local --json shadowed the parent value by argument order.
        def fake_run(cmd: list[str], timeout: int = 30) -> tuple[int, str, str]:
            return (0, "{}", "") if "skopeo inspect docker://reg/repo:good" in " ".join(cmd) else (1, "", "no")
        orig_run, orig_which = ec.run, shutil.which
        _bind("run", fake_run)
        _shutil.which = lambda name: "/usr/bin/skopeo" if name == "skopeo" else None
        try:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = ec.main(["--json", "image-exists", "reg/repo:good"])
            payload = json.loads(out.getvalue())
        finally:
            _bind("run", orig_run)
        _shutil.which = orig_which
        self.assertEqual(code, 0)
        self.assertEqual(payload["checks"][0]["status"], "ok")

    # ---- null-safety: malformed kubectl JSON must never crash the run (--json always returns) ----
    def test_null_conditions_across_checks_do_not_crash(self) -> None:
        # status:null / conditions:null on the resources that scan conditions must resolve to a
        # verdict, not raise and abort the whole run.
        code, p = self._run({
            "kubectl get externalsecret -n aiwb -o json": (0, _jsonlist([{"metadata": {"name": "es"}, "status": None}]), ""),
            "kubectl get clustersecretstores.external-secrets.io openbao-secret-store -o json": (0, json.dumps({"status": {"conditions": None}}), ""),
            "kubectl get deploy aiwb-api -n aiwb -o json": (0, json.dumps({"status": {"conditions": None, "readyReplicas": None}}), ""),
            "kubectl get pods -A -l app.kubernetes.io/component=csi-driver -o json": (0, _jsonlist([{"metadata": {"namespace": "ns", "name": "csi"}, "status": {"conditions": None}}]), ""),
            "kubectl get pods -n aiwb -o json": (0, _jsonlist([{"metadata": {"name": "p"}, "status": None}]), ""),
        })
        # The run completes and returns a valid overall verdict rather than crashing.
        self.assertIn(p["overall"], {"ok", "problems", "inconclusive", "unreachable"})
        # required-secrets: a not-Ready (null-status) secret is a problem, not a crash.
        self.assertEqual(self._status_of(p, "required-secrets"), "warn")

    def test_unreadable_crd_distinct_from_absent_across_checks(self) -> None:
        # A forbidden CRD read must be reported as unreadable/unconfirmed, not "not detected".
        for crd, check in [
            ("volumes.longhorn.io", "longhorn-health"),
            ("aimclustermodels.aim.eai.amd.com", "aim-profiles"),
            ("aimartifacts.aim.eai.amd.com", "aimartifact-rbac"),
        ]:
            _, p = self._run({f"kubectl get crd {crd}": (1, "", "Error from server (Forbidden): crds is forbidden")})
            self.assertEqual(self._status_of(p, check), "inconclusive")
            verdict = next(c["verdict"] for c in p["checks"] if c["name"] == check)
            self.assertIn("cannot read", verdict.lower())

    # ---- deployed-release checks: what the running release does, not only whether it is up ----
    def _verdict_of(self, payload: dict[str, Any], name: str) -> str:
        return next(c["verdict"] for c in payload["checks"] if c["name"] == name)

    _AIRM_UI = "kubectl get deploy airm-ui -n airm -o json"
    _AIRM_UI_PROVIDERS = "kubectl get --raw /api/v1/namespaces/airm/services/airm-ui/proxy/api/auth/providers"
    _AIRM_UI_SESSION = "kubectl get --raw /api/v1/namespaces/airm/services/airm-ui/proxy/api/auth/session"
    _AIWB_UI_PROVIDERS = "kubectl get --raw /api/v1/namespaces/aiwb/services/aiwb-ui/proxy/api/auth/providers"
    _AIWB_UI_SESSION = "kubectl get --raw /api/v1/namespaces/aiwb/services/aiwb-ui/proxy/api/auth/session"

    def _broken_sign_in_release(self) -> dict[str, tuple[int, str, str]]:
        """A release with broken sign-in: the chart gives airm-ui only KEYCLOAK_ISSUER, the image's
        localhost OIDC_ISSUER wins, and every /api/auth/* call answers 500 while the pod is Running."""
        return {
            self._AIRM_UI: (0, _deploy("airm-ui", [
                {"name": "KEYCLOAK_ISSUER", "value": _ISSUER},
                {"name": "KEYCLOAK_ISSUER_INTERNAL_URL", "value": f"{_KC_INTERNAL_REALM}/"},
            ]), ""),
            self._AIRM_UI_PROVIDERS: (1, "", _AUTH_500_STDERR),
            self._AIRM_UI_SESSION: (1, "", _AUTH_500_STDERR),
            "kubectl logs -n airm -l app=airm-ui": (0, _ISSUER_MISMATCH_LOG, ""),
        }

    def test_release_with_broken_sign_in_is_problems_not_healthy(self) -> None:
        code, p = self._run(self._broken_sign_in_release())
        self.assertEqual(p["overall"], "problems")
        self.assertEqual(code, 1)
        for check in ("ui-auth-endpoints", "oidc-issuer-consistency", "app-startup-errors"):
            self.assertEqual(self._status_of(p, check), "warn", check)

    # ui-auth-endpoints
    def test_ui_auth_endpoint_server_error_is_problem(self) -> None:
        _, p = self._run({self._AIRM_UI_PROVIDERS: (1, "", _AUTH_500_STDERR)})
        self.assertEqual(self._status_of(p, "ui-auth-endpoints"), "warn")
        verdict = self._verdict_of(p, "ui-auth-endpoints")
        # kubectl names only some 5xx codes; the rest, this 500 included, arrive as InternalError.
        self.assertIn("airm/airm-ui/api/auth/providers answered a server error (5xx)", verdict)

    def test_ui_auth_endpoint_service_unavailable_is_problem(self) -> None:
        stderr = "Error from server (ServiceUnavailable): the server is currently unable to handle the request"
        _, p = self._run({self._AIWB_UI_SESSION: (1, "", stderr)})
        self.assertEqual(self._status_of(p, "ui-auth-endpoints"), "warn")
        self.assertIn("answered 503", self._verdict_of(p, "ui-auth-endpoints"))

    def test_ui_auth_undelivered_request_is_inconclusive_not_a_verdict_on_the_ui(self) -> None:
        # The API server's own refusals say nothing about how the UI answers sign-in.
        for stderr in (
            'Error from server (ServiceUnavailable): no endpoints available for service "airm-ui"',
            # A dial failure to the pod arrives as InternalError, the same reason as a real UI 500.
            'Error from server (InternalError): an error on the server ("error trying to reach service: dial tcp 10.0.0.5:8000: connect: connection refused") has prevented the request from succeeding',
            "Error from server (InternalError): an error on the server (\"Error: 'dial tcp 10.0.0.5:8000: i/o timeout'\\nTrying to reach: 'http://10.0.0.5:8000/api/auth/providers'\") has prevented the request from succeeding",
            # A bare dial failure, with none of the proxy's other wording.
            'Error from server (InternalError): an error on the server ("dial tcp 10.0.0.5:8000: connect: no route to host") has prevented the request from succeeding',
            # An RBAC refusal (kubectl's wording for a cluster-reader account) is not the UI's answer.
            'Error from server (Forbidden): services "airm-ui" is forbidden: User "system:serviceaccount:default:cluster-reader" cannot get resource "services/proxy" in API group "" in the namespace "airm"',
        ):
            _, p = self._run({self._AIRM_UI_PROVIDERS: (1, "", stderr), self._AIRM_UI_SESSION: (1, "", stderr)})
            self.assertEqual(self._status_of(p, "ui-auth-endpoints"), "inconclusive", stderr)

    def test_ui_auth_names_the_service_port_when_the_bare_name_finds_no_endpoint(self) -> None:
        # Observed: airm-ui's port is named `web`; the proxy without a port answers "no endpoints
        # available" although the Endpoints are populated and the pod is Running.
        no_endpoints = 'Error from server (ServiceUnavailable): no endpoints available for service "airm-ui"'
        svc = json.dumps({"spec": {"ports": [{"name": "web", "port": 80, "protocol": "TCP", "targetPort": 8000}]}})
        _, p = self._run({
            self._AIRM_UI_PROVIDERS: (1, "", no_endpoints), self._AIRM_UI_SESSION: (1, "", no_endpoints),
            "kubectl get service airm-ui -n airm -o json": (0, svc, ""),
            "kubectl get --raw /api/v1/namespaces/airm/services/airm-ui:web/proxy/api/auth/providers": (0, _PROVIDERS_BODY, ""),
            "kubectl get --raw /api/v1/namespaces/airm/services/airm-ui:web/proxy/api/auth/session": (0, "{}", ""),
        })
        self.assertEqual(self._status_of(p, "ui-auth-endpoints"), "ok")

    def test_ui_auth_without_endpoints_even_on_the_named_port_stays_inconclusive(self) -> None:
        no_endpoints = 'Error from server (ServiceUnavailable): no endpoints available for service "airm-ui"'
        svc = json.dumps({"spec": {"ports": [{"name": "web", "port": 80}]}})
        _, p = self._run({
            self._AIRM_UI_PROVIDERS: (1, "", no_endpoints), self._AIRM_UI_SESSION: (1, "", no_endpoints),
            "kubectl get service airm-ui -n airm -o json": (0, svc, ""),
            "kubectl get --raw /api/v1/namespaces/airm/services/airm-ui:web/proxy/api/auth/providers": (1, "", no_endpoints),
            "kubectl get --raw /api/v1/namespaces/airm/services/airm-ui:web/proxy/api/auth/session": (1, "", no_endpoints),
        })
        self.assertEqual(self._status_of(p, "ui-auth-endpoints"), "inconclusive")

    def test_ui_auth_bad_gateway_is_problem(self) -> None:
        # client-go renders a 502 without a Status body as InternalError, like any 5xx it has no name for.
        bad_gateway = 'Error from server (InternalError): an error on the server ("<html><body>502 Bad Gateway</body></html>") has prevented the request from succeeding'
        _, p = self._run({self._AIRM_UI_PROVIDERS: (1, "", bad_gateway)})
        self.assertEqual(self._status_of(p, "ui-auth-endpoints"), "warn")

    def test_ui_auth_success_without_nextauth_json_is_problem(self) -> None:
        # kubectl hides which 2xx it got; a 204 or an HTML page is not NextAuth answering.
        for body in ("", "<html>maintenance</html>"):
            _, p = self._run({self._AIRM_UI_SESSION: (0, body, "")})
            self.assertEqual(self._status_of(p, "ui-auth-endpoints"), "warn", body)
            self.assertIn("airm/airm-ui/api/auth/session answered success without the JSON object NextAuth sends", self._verdict_of(p, "ui-auth-endpoints"))

    def test_ui_auth_providers_listing_no_provider_is_problem(self) -> None:
        # A signed-out session is `{}`, but a sign-in page with no provider cannot sign anyone in;
        # nor can one handed some other JSON object, such as an error payload.
        blank = {"keycloak": {"id": "keycloak", "name": "Keycloak", "type": "oauth", "signinUrl": " "}}
        for body in ("{}", '{"error": "temporarily unavailable"}', json.dumps(blank)):
            _, p = self._run({self._AIRM_UI_PROVIDERS: (0, body, "")})
            self.assertEqual(self._status_of(p, "ui-auth-endpoints"), "warn", body)
            self.assertIn("airm/airm-ui/api/auth/providers answered success but lists no sign-in provider", self._verdict_of(p, "ui-auth-endpoints"))

    def test_ui_auth_status_kubectl_has_no_name_for_is_still_an_answer(self) -> None:
        # client-go names only some codes; the rest arrive as "status code N" or as a less common
        # reason, and both are the UI's answer, not an undelivered request.
        for stderr, code in (("Error from server: the server responded with the status code 410 but did not return more information", "410"),
                             ("Error from server (Gone): the resource is gone", "410"),
                             ("Error from server (ServerTimeout): the server cannot complete the requested operation at this time", "504")):
            _, p = self._run({self._AIRM_UI_PROVIDERS: (1, "", stderr)})
            self.assertEqual(self._status_of(p, "ui-auth-endpoints"), "warn", stderr)
            self.assertIn(f"airm/airm-ui/api/auth/providers answered {code}", self._verdict_of(p, "ui-auth-endpoints"))

    def test_ui_auth_route_answering_4xx_is_problem(self) -> None:
        missing = 'Error from server (NotFound): the server could not find the requested resource'
        _, p = self._run({self._AIRM_UI_PROVIDERS: (1, "", missing)})
        self.assertEqual(self._status_of(p, "ui-auth-endpoints"), "warn")
        self.assertIn("airm/airm-ui/api/auth/providers answered 404", self._verdict_of(p, "ui-auth-endpoints"))

    def test_ui_auth_one_ui_not_installed_checks_the_other(self) -> None:
        absent = 'Error from server (NotFound): services "aiwb-ui" not found'
        _, p = self._run({self._AIWB_UI_PROVIDERS: (1, "", absent), self._AIWB_UI_SESSION: (1, "", absent),
                          "kubectl get deploy aiwb-ui -n aiwb -o json": (1, "", 'Error from server (NotFound): deployments.apps "aiwb-ui" not found')})
        self.assertEqual(self._status_of(p, "ui-auth-endpoints"), "ok")
        self.assertNotIn("aiwb-ui", self._verdict_of(p, "ui-auth-endpoints"))

    def test_ui_deployment_without_its_service_is_problem(self) -> None:
        absent = 'Error from server (NotFound): services "aiwb-ui" not found'
        _, p = self._run({self._AIWB_UI_PROVIDERS: (1, "", absent), self._AIWB_UI_SESSION: (1, "", absent)})
        self.assertEqual(self._status_of(p, "ui-auth-endpoints"), "warn")
        check = next(c for c in p["checks"] if c["name"] == "ui-auth-endpoints")
        self.assertIn("its Service is missing, so nothing reaches it: aiwb/aiwb-ui", check["verdict"])
        # Nothing answered, so the verdict and advice must not describe an error answer or its causes.
        self.assertNotIn("answer with an error", check["verdict"])
        self.assertNotIn("OIDC", check["recommendation"])

    def test_ui_auth_no_ui_installed_is_inconclusive(self) -> None:
        overrides = {}
        for ns, ui, key_p, key_s in (("airm", "airm-ui", self._AIRM_UI_PROVIDERS, self._AIRM_UI_SESSION),
                                     ("aiwb", "aiwb-ui", self._AIWB_UI_PROVIDERS, self._AIWB_UI_SESSION)):
            absent = f'Error from server (NotFound): services "{ui}" not found'
            overrides[key_p] = (1, "", absent)
            overrides[key_s] = (1, "", absent)
            overrides[f"kubectl get deploy {ui} -n {ns} -o json"] = (1, "", f'Error from server (NotFound): deployments.apps "{ui}" not found')
        _, p = self._run(overrides)
        self.assertEqual(self._status_of(p, "ui-auth-endpoints"), "inconclusive")

    # oidc-issuer-consistency
    def test_ui_on_the_keycloak_issuer_fallback_is_never_confirmed(self) -> None:
        # The image's own OIDC_ISSUER (and internal URL) may point at another, self-consistent
        # server that logs no mismatch; a quiet log cannot certify which issuer the UI enforces.
        _, p = self._run({self._AIRM_UI: self._broken_sign_in_release()[self._AIRM_UI]})
        self.assertEqual(self._status_of(p, "oidc-issuer-consistency"), "inconclusive")
        self.assertIn("airm/airm-ui: relies on KEYCLOAK_ISSUER, which the image's own OIDC_ISSUER overrides unseen", self._verdict_of(p, "oidc-issuer-consistency"))
        advice = next(c["recommendation"] for c in p["checks"] if c["name"] == "oidc-issuer-consistency")
        self.assertIn("Set OIDC_ISSUER on each UI Deployment that relies on KEYCLOAK_ISSUER", advice)

    def test_ui_image_overriding_the_fallback_is_caught_from_its_log(self) -> None:
        # The Deployment's KEYCLOAK_ISSUER matches Keycloak, but the UI reports enforcing localhost.
        release = self._broken_sign_in_release()
        _, p = self._run({self._AIRM_UI: release[self._AIRM_UI], "kubectl logs -n airm -l app=airm-ui": release["kubectl logs -n airm -l app=airm-ui"]})
        self.assertEqual(self._status_of(p, "oidc-issuer-consistency"), "warn")
        verdict = self._verdict_of(p, "oidc-issuer-consistency")
        self.assertIn(f"airm/airm-ui logs that it enforces issuer http://localhost:8080/realms/airm while Keycloak's discovery document names {_ISSUER}", verdict)
        self.assertIn("overrides the Deployment's KEYCLOAK_ISSUER", verdict)

    def test_image_override_is_caught_when_nobody_signed_in_before_the_run(self) -> None:
        # The UI only logs its issuer mismatch once something asks it to sign in; the check's own
        # auth probe is that first request, so the log must be read after the probe.
        release = self._broken_sign_in_release()
        probed: list[str] = []

        def providers() -> tuple[int, str, str]:
            probed.append("providers")
            return release[self._AIRM_UI_PROVIDERS]

        def log() -> tuple[int, str, str]:
            return (0, _ISSUER_MISMATCH_LOG, "") if probed else (0, "[pod/airm-ui-x/airm-ui] ✓ Ready in 412ms", "")

        _, p = self._run({self._AIRM_UI: release[self._AIRM_UI], self._AIRM_UI_PROVIDERS: providers,
                          "kubectl logs -n airm -l app=airm-ui": log})
        self.assertEqual(self._status_of(p, "oidc-issuer-consistency"), "warn")
        self.assertIn("overrides the Deployment's KEYCLOAK_ISSUER", self._verdict_of(p, "oidc-issuer-consistency"))

    def test_discovery_issuer_with_a_trailing_slash_differs_only_for_an_api(self) -> None:
        # Keycloak publishing `.../realms/airm/` is still the UIs' issuer (they trim both sides), but
        # an API compares its configured issuer with the token's `iss` exactly.
        slashed = (0, json.dumps({"issuer": f"{_ISSUER}/", "authorization_endpoint": f"{_ISSUER}/protocol/openid-connect/auth"}), "")
        _, p = self._run({f"kubectl get --raw {_KC_DISCOVERY_PROXY}": slashed})
        self.assertEqual(self._status_of(p, "oidc-issuer-consistency"), "warn")
        verdict = self._verdict_of(p, "oidc-issuer-consistency")
        self.assertIn(f"aiwb/aiwb-api enforces issuer {_ISSUER} but Keycloak's discovery document names {_ISSUER}/", verdict)
        self.assertNotIn("airm-ui enforces", verdict)

    def test_api_swagger_login_on_another_realm_is_problem(self) -> None:
        # The issuer is right, but Swagger is handed a discovery document; what matters is the issuer
        # that document names, not whether its URL is spelled like the issuer's.
        base = [{"name": "KEYCLOAK_PUBLIC_URL", "value": "https://kc.example.com"},
                {"name": "KEYCLOAK_INTERNAL_URL", "value": "http://keycloak.keycloak.svc.cluster.local:8080"},
                {"name": "KEYCLOAK_REALM", "value": "airm"}]
        old = "https://kc.example.com/realms/old/.well-known/openid-configuration"
        alias = "https://login.example.com/realms/airm/.well-known/openid-configuration"
        web: dict[str, tuple[int | None, str, str]] = {old: (200, json.dumps({"issuer": "https://kc.example.com/realms/old"}), ""),
               alias: (200, json.dumps({"issuer": _ISSUER}), "")}

        def run_with(url: str) -> dict[str, Any]:
            env = base + [{"name": "OPENID_CONFIGURATION_URL", "value": url}]
            return self._run({"kubectl get deploy airm-api -n airm -o json": (0, _deploy("airm-api", env), "")}, web=web)[1]

        stale, same_issuer = run_with(old), run_with(alias)
        self.assertEqual(self._status_of(stale, "oidc-issuer-consistency"), "warn")
        self.assertIn(f"airm/airm-api points Swagger's login at {old}, whose issuer is https://kc.example.com/realms/old", self._verdict_of(stale, "oidc-issuer-consistency"))
        # The advice must name what fixes Swagger: its issuer settings are already right here.
        advice = next(c["recommendation"] for c in stale["checks"] if c["name"] == "oidc-issuer-consistency")
        self.assertIn("Set OPENID_CONFIGURATION_URL on the API", advice)
        self.assertNotIn("Make each workload enforce", advice)
        self.assertEqual(self._status_of(same_issuer, "oidc-issuer-consistency"), "ok")

    def test_api_swagger_document_is_read_even_at_the_issuer_url(self) -> None:
        # The token check reads the realm in-cluster; Swagger reads the public URL. A public proxy
        # that answers with another realm's document breaks Swagger even though the URL looks right.
        wrong = (200, json.dumps({"issuer": "https://kc.example.com/realms/other"}), "")
        _, p = self._run(web={f"{_ISSUER}/.well-known/openid-configuration": wrong})
        self.assertEqual(self._status_of(p, "oidc-issuer-consistency"), "warn")
        self.assertIn(f"points Swagger's login at {_ISSUER}/.well-known/openid-configuration, whose issuer is https://kc.example.com/realms/other",
                      self._verdict_of(p, "oidc-issuer-consistency"))
        _, down = self._run(web={f"{_ISSUER}/.well-known/openid-configuration": (502, "", "")})
        self.assertEqual(self._status_of(down, "oidc-issuer-consistency"), "inconclusive")
        self.assertIn("cannot read the discovery document it hands Swagger", self._verdict_of(down, "oidc-issuer-consistency"))

    def test_api_swagger_document_answering_a_retry_after_a_timeout_is_ok(self) -> None:
        # Observed on a nightly runner: Keycloak's public discovery went unanswered for 20s once
        # while answering in under a second from elsewhere. A retry that is answered settles it.
        url = f"{_ISSUER}/.well-known/openid-configuration"
        _, p = self._run(web={url: [(None, "", "no complete answer within 20s"), (200, json.dumps({"issuer": _ISSUER}), "")]})
        self.assertEqual(self._status_of(p, "oidc-issuer-consistency"), "ok")
        self.assertIn(2.0, self.sleeps)

    def test_api_swagger_document_unanswered_on_every_attempt_is_inconclusive_listing_the_attempts(self) -> None:
        # Unanswered publicly and undeliverable in-cluster: nothing was read, so nothing is certified.
        url = f"{_ISSUER}/.well-known/openid-configuration"
        undelivered = (1, "", 'Error from server (ServiceUnavailable): no endpoints available for service "keycloak:8080"')
        _, p = self._run(overrides={f"kubectl get --raw {_KC_DISCOVERY_PROXY}": undelivered}, web={url: (None, "", ec._Silence("no complete answer within 20s"))})
        self.assertEqual(self._status_of(p, "oidc-issuer-consistency"), "inconclusive")
        verdict = self._verdict_of(p, "oidc-issuer-consistency")
        self.assertIn("no answer on any of 3 attempts", verdict)
        self.assertIn("attempts 1-3: no complete answer within 20s", verdict)

    def test_api_swagger_document_unanswered_from_here_is_read_in_cluster(self) -> None:
        # A runner without a route to the public Keycloak gets silence; the workloads read the realm
        # in-cluster, so that document decides, and the verdict says the public route went unchecked.
        url = f"{_ISSUER}/.well-known/openid-configuration"
        _, p = self._run(web={url: (None, "", ec._Silence("no complete answer within 20s"))})
        self.assertEqual(self._status_of(p, "oidc-issuer-consistency"), "ok")
        self.assertIn("so the in-cluster document was read instead", self._verdict_of(p, "oidc-issuer-consistency"))

    def test_api_swagger_login_on_the_localhost_default_is_problem(self) -> None:
        # Without KEYCLOAK_PUBLIC_URL or OPENID_CONFIGURATION_URL, Swagger gets the product's
        # localhost default even when the token issuer itself is set correctly.
        env = [{"name": "OIDC_ISSUER", "value": _ISSUER},
               {"name": "OIDC_JWKS_URL", "value": f"{_KC_INTERNAL_REALM}/protocol/openid-connect/certs"}]
        _, p = self._run({"kubectl get deploy aiwb-api -n aiwb -o json": (0, _deploy("aiwb-api", env), "")})
        self.assertEqual(self._status_of(p, "oidc-issuer-consistency"), "warn")
        self.assertIn("aiwb/aiwb-api points Swagger's login at http://localhost:8080/realms/platform/.well-known/openid-configuration",
                      self._verdict_of(p, "oidc-issuer-consistency"))

    def test_api_keycloak_setting_left_empty_is_problem(self) -> None:
        # KEYCLOAK_REALM="" is used verbatim (issuer ".../realms/"), not replaced by "platform".
        env = [{"name": "KEYCLOAK_PUBLIC_URL", "value": "https://kc.example.com"},
               {"name": "KEYCLOAK_INTERNAL_URL", "value": "http://keycloak.keycloak.svc.cluster.local:8080"},
               {"name": "KEYCLOAK_REALM", "value": ""}]
        _, p = self._run({"kubectl get deploy aiwb-api -n aiwb -o json": (0, _deploy("aiwb-api", env), "")})
        self.assertEqual(self._status_of(p, "oidc-issuer-consistency"), "warn")
        self.assertIn("aiwb/aiwb-api sets KEYCLOAK_REALM to an empty value", self._verdict_of(p, "oidc-issuer-consistency"))

    def test_api_empty_keycloak_settings_unused_by_its_token_check_are_not_blamed(self) -> None:
        # With OIDC_ISSUER and OIDC_JWKS_URL set, AIWB's token check never reads KEYCLOAK_*; only
        # Swagger's default discovery URL would, and an explicit one replaces that too.
        env = [{"name": "OIDC_ISSUER", "value": _ISSUER},
               {"name": "OIDC_JWKS_URL", "value": f"{_KC_INTERNAL_REALM}/protocol/openid-connect/certs"},
               {"name": "OPENID_CONFIGURATION_URL", "value": f"{_ISSUER}/.well-known/openid-configuration"},
               {"name": "KEYCLOAK_PUBLIC_URL", "value": ""}, {"name": "KEYCLOAK_INTERNAL_URL", "value": ""},
               {"name": "KEYCLOAK_REALM", "value": ""}]
        _, p = self._run({"kubectl get deploy aiwb-api -n aiwb -o json": (0, _deploy("aiwb-api", env), "")})
        self.assertEqual(self._status_of(p, "oidc-issuer-consistency"), "ok", self._verdict_of(p, "oidc-issuer-consistency"))

    def test_hung_lookups_do_not_accumulate_threads(self) -> None:
        release = threading.Event()
        orig = socket.getaddrinfo
        try:
            _socket.getaddrinfo = lambda *_a, **_k: release.wait(10) and []
            before = threading.active_count()
            errors = [ec._resolve_public("issuer.example.com", 443, 0.05)[1] for _ in range(8)]
            self.assertLessEqual(threading.active_count() - before, 4)
            self.assertIn("earlier lookups are still hung", errors[-1])
        finally:
            release.set()
            _socket.getaddrinfo = orig
            time.sleep(0.1)

    def test_api_swagger_login_with_an_empty_discovery_url_is_problem(self) -> None:
        # The API reads OPENID_CONFIGURATION_URL with a default that only applies when it is unset:
        # set to "" (or listed without a value) Swagger gets no discovery URL at all.
        env = [{"name": "OIDC_ISSUER", "value": _ISSUER},
               {"name": "KEYCLOAK_PUBLIC_URL", "value": "https://kc.example.com"},
               {"name": "OIDC_JWKS_URL", "value": f"{_KC_INTERNAL_REALM}/protocol/openid-connect/certs"}]
        # A URL Python cannot even parse (unmatched IPv6 bracket) is unusable, not a crash.
        for empty in ({"name": "OPENID_CONFIGURATION_URL", "value": ""}, {"name": "OPENID_CONFIGURATION_URL"},
                      {"name": "OPENID_CONFIGURATION_URL", "value": "https://[::1/realms/airm"}):
            _, p = self._run({"kubectl get deploy aiwb-api -n aiwb -o json": (0, _deploy("aiwb-api", env + [empty]), "")})
            self.assertEqual(self._status_of(p, "oidc-issuer-consistency"), "warn", empty)
            self.assertIn("aiwb/aiwb-api hands Swagger's login no usable discovery URL", self._verdict_of(p, "oidc-issuer-consistency"))

    def test_discovery_fetch_connects_to_the_vetted_address_only(self) -> None:
        # DNS rebinding: a name that answers public first and private next must still be reached at
        # the public address, and a name that cannot be resolved is refused, not let through.
        answers = iter(["93.184.215.14", "10.0.0.7"])
        dialled: list[tuple[str, int]] = []

        def dial(address: tuple[str, int], *_a: Any, **_k: Any) -> Any:
            dialled.append(address)
            raise OSError("stop before any bytes are sent")

        orig_resolve, orig_dial = socket.getaddrinfo, ec._dial
        try:
            _socket.getaddrinfo = lambda *_a, **_k: [(0, 0, 0, "", (next(answers), 0))]
            _bind("_dial", dial)
            status, _, _ = ec._http_get("https://issuer.example.com/realms/airm/.well-known/openid-configuration")
            self.assertIsNone(status)
            self.assertEqual(dialled, [("93.184.215.14", 443)])

            def unresolvable(*_a: Any, **_k: Any) -> Any:
                raise OSError("Name or service not known")
            _socket.getaddrinfo = unresolvable
            status, _, err = ec._http_get("https://issuer.example.com/realms/airm/.well-known/openid-configuration")
            self.assertIsNone(status)
            self.assertIn("cannot resolve issuer.example.com", err)
            self.assertEqual(len(dialled), 1)
        finally:
            _socket.getaddrinfo = orig_resolve
            _bind("_dial", orig_dial)

    def test_private_address_is_allowed_only_for_operator_trusted_hosts(self) -> None:
        # The issuer host comes from cluster-controlled Deployment values, so the cluster cannot vouch
        # for it: only a host the operator names may be read at a private address.
        url = f"{_ISSUER}/.well-known/openid-configuration"
        self._run()
        self.assertFalse(self.private_allowed[url])
        self._run(argv=["--trusted-private-host", "other.example.org"])
        self.assertFalse(self.private_allowed[url])
        self._run(argv=["--trusted-private-host", "KC.example.com"])
        self.assertTrue(self.private_allowed[url])

    def test_discovery_fetch_allows_private_unicast_only_when_asked(self) -> None:
        orig = socket.getaddrinfo
        try:
            _socket.getaddrinfo = lambda *_a, **_k: [(0, 0, 0, "", ("10.230.86.173", 0))]
            self.assertEqual(ec._resolve_public("kc.example.com", 443, 5)[0], [])
            self.assertEqual(ec._resolve_public("kc.example.com", 443, 5, allow_private=True), (["10.230.86.173"], ""))
            for address in ("169.254.169.254", "127.0.0.1", "224.0.0.1", "0.0.0.0", "240.0.0.1", "192.0.2.1", "2001:db8::1"):
                _socket.getaddrinfo = lambda *_a, _ip=address, **_k: [(0, 0, 0, "", (_ip, 0))]
                self.assertEqual(ec._resolve_public("kc.example.com", 443, 5, allow_private=True)[0], [], address)
        finally:
            _socket.getaddrinfo = orig

    def test_discovery_fetch_refuses_addresses_that_are_not_public_unicast(self) -> None:
        orig = socket.getaddrinfo
        try:
            # Multicast, and IPv6 forms that reach an embedded non-public IPv4 address (cloud metadata).
            for multicast in ("224.0.0.1", "ff0e::1", "::169.254.169.254", "64:ff9b::169.254.169.254"):
                _socket.getaddrinfo = lambda *_a, _m=multicast, **_k: [(0, 0, 0, "", (_m, 0))]
                addresses, err = ec._resolve_public("issuer.example.com", 443, 5)
                self.assertEqual(addresses, [], multicast)
                self.assertIn(f"non-public address {multicast}", err)
        finally:
            _socket.getaddrinfo = orig

    def test_discovery_fetch_falls_back_to_the_next_vetted_address(self) -> None:
        # An unreachable first address (say IPv6 on an IPv4-only host) must not hide a reachable issuer.
        dialled: list[str] = []

        def dial(address: tuple[str, int], *_a: Any, **_k: Any) -> Any:
            dialled.append(address[0])
            raise OSError("unreachable")

        orig_resolve, orig_dial = socket.getaddrinfo, ec._dial
        try:
            _socket.getaddrinfo = lambda *_a, **_k: [(0, 0, 0, "", ("2606:4700::6810:84e5", 0)), (0, 0, 0, "", ("93.184.215.14", 0))]
            _bind("_dial", dial)
            status, _, err = ec._http_get("https://issuer.example.com/realms/airm/.well-known/openid-configuration")
            self.assertIsNone(status)
            self.assertEqual(dialled, ["2606:4700::6810:84e5", "93.184.215.14"])
            self.assertIn("93.184.215.14: unreachable", err)
        finally:
            _socket.getaddrinfo = orig_resolve
            _bind("_dial", orig_dial)

    def test_only_cluster_service_hosts_go_through_the_service_proxy(self) -> None:
        self.assertEqual(ec._cluster_service_target("http://keycloak.keycloak.svc:8080/realms/airm"), ("keycloak", "keycloak:8080", "/realms/airm"))
        self.assertEqual(ec._cluster_service_target("https://keycloak.keycloak.svc.cluster.local/realms/airm"), ("keycloak", "https:keycloak", "/realms/airm"))
        # The proxy segment is [scheme:]name[:port], so an explicit port follows the name.
        self.assertEqual(ec._cluster_service_target("https://keycloak.keycloak.svc:8443/realms/airm"), ("keycloak", "https:keycloak:8443", "/realms/airm"))
        for url in ("https://login.corp.svc.example.com/realms/airm", "ftp://keycloak.keycloak.svc/realms/airm"):
            self.assertIsNone(ec._cluster_service_target(url), url)
        # A cluster with its own DNS domain, and a query string that must reach the Service intact.
        self.assertEqual(ec._cluster_service_target("http://keycloak.keycloak.svc.corp.internal:8080/realms/airm?x=1", "corp.internal"),
                         ("keycloak", "keycloak:8080", "/realms/airm?x=1"))
        self.assertIsNone(ec._cluster_service_target("http://keycloak.keycloak.svc.corp.internal:8080/realms/airm"))

    def test_discovery_deadline_covers_name_resolution(self) -> None:
        # A hung resolver is abandoned at the deadline; time spent resolving is not given back to
        # the connection.
        orig = socket.getaddrinfo, ec._dial, time.monotonic
        try:
            _socket.getaddrinfo = lambda *_a, **_k: time.sleep(5)
            started = time.monotonic()
            status, _, err = ec._http_get("https://issuer.example.com/x", timeout=1)
            self.assertIsNone(status)
            self.assertIn("no answer within 1s", err)
            self.assertLess(time.monotonic() - started, 3)

            clock = [0.0]
            dialled: list[Any] = []

            def slow_resolve(*_a: Any, **_k: Any) -> Any:
                clock[0] += 30  # resolution took longer than the whole budget
                return [(0, 0, 0, "", ("93.184.215.14", 0))]

            _socket.getaddrinfo = slow_resolve
            _bind("_dial", lambda *a, **_k: dialled.append(a))
            time.monotonic = lambda: clock[0]
            status, _, err = ec._http_get("https://issuer.example.com/x", timeout=20)
            self.assertIsNone(status)
            self.assertEqual(dialled, [])
            self.assertIn("deadline had passed", err)
        finally:
            _socket.getaddrinfo, time.monotonic = orig[0], orig[2]
            _bind("_dial", orig[1])

    def test_discovery_deadline_holds_against_a_trickling_server(self) -> None:
        # Every byte arrives inside the socket timeout, so only an overall deadline ends the fetch.
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]
        stop = threading.Event()

        def trickle() -> None:
            conn, _ = server.accept()
            with conn:
                conn.recv(4096)
                conn.sendall(b"HTTP/1.1 200 OK\r\n")
                while not stop.wait(0.2):
                    try:
                        conn.sendall(b"X-Slow: 1\r\n")
                    except OSError:
                        return

        threading.Thread(target=trickle, daemon=True).start()
        orig = ec._resolve_public
        try:
            _bind("_resolve_public", lambda *_a: (["127.0.0.1"], ""))
            started = time.monotonic()
            status, _, err = ec._http_get(f"http://issuer.example.com:{port}/x", timeout=1)
            self.assertIsNone(status)
            # Whether the worker or the caller notices the deadline first is a race; both say so.
            self.assertRegex(err, "deadline passed|no complete answer within 1s")
            self.assertLess(time.monotonic() - started, 2)
        finally:
            _bind("_resolve_public", orig)
            stop.set()
            server.close()

    def test_discovery_addresses_share_one_deadline(self) -> None:
        # Each unreachable address burns its timeout; the next one is not tried past the deadline.
        clock = [0.0]
        dialled: list[str] = []

        def dial(address: tuple[str, int], timeout: float, *_a: Any, **_k: Any) -> Any:
            dialled.append(address[0])
            clock[0] += timeout
            raise OSError("timed out")

        orig = socket.getaddrinfo, ec._dial, time.monotonic
        try:
            _socket.getaddrinfo = lambda *_a, **_k: [(0, 0, 0, "", ("93.184.215.14", 0)), (0, 0, 0, "", ("93.184.215.15", 0))]
            _bind("_dial", dial)
            time.monotonic = lambda: clock[0]
            status, _, err = ec._http_get("https://issuer.example.com/realms/airm/.well-known/openid-configuration", timeout=20)
            self.assertIsNone(status)
            self.assertEqual(dialled, ["93.184.215.14"])
            self.assertIn("deadline had passed", err)
        finally:
            _socket.getaddrinfo, time.monotonic = orig[0], orig[2]
            _bind("_dial", orig[1])

    def test_issuer_discovery_on_localhost_is_problem_without_probing_the_operator_host(self) -> None:
        # The pod's localhost is the pod; the check must not fetch the operator's localhost instead.
        env = [{"name": "OIDC_ISSUER", "value": "http://localhost:8080/realms/airm"}]
        _, p = self._run({self._AIRM_UI: (0, _deploy("airm-ui", env), "")})
        self.assertEqual(self._status_of(p, "oidc-issuer-consistency"), "warn")
        self.assertIn("airm/airm-ui fetches its issuer's discovery document from http://localhost:8080/realms/airm, which inside the pod is the pod itself",
                      self._verdict_of(p, "oidc-issuer-consistency"))

    def test_discovery_fetch_refuses_non_public_addresses(self) -> None:
        # A cluster-configured issuer must not make the operator's host probe metadata or private ranges.
        orig = socket.getaddrinfo
        try:
            for address in ("169.254.169.254", "10.0.0.7", "127.0.0.1", "fd00::1"):
                _socket.getaddrinfo = lambda *_a, _ip=address, **_k: [(0, 0, 0, "", (_ip, 0))]
                status, _, err = ec._http_get("https://issuer.example.com/realms/airm/.well-known/openid-configuration")
                self.assertIsNone(status, address)
                self.assertIn(f"non-public address {address}", err)
        finally:
            _socket.getaddrinfo = orig

    def test_ui_setting_no_issuer_is_problem(self) -> None:
        _, p = self._run({self._AIRM_UI: (0, _deploy("airm-ui", []), "")})
        self.assertEqual(self._status_of(p, "oidc-issuer-consistency"), "warn")
        self.assertIn("sets neither OIDC_ISSUER nor KEYCLOAK_ISSUER", self._verdict_of(p, "oidc-issuer-consistency"))

    def test_ui_issuer_disagreeing_with_discovery_is_problem(self) -> None:
        _, p = self._run({self._AIRM_UI: (0, _deploy("airm-ui", [
            {"name": "OIDC_ISSUER", "value": "http://localhost:8080/realms/airm"},
            {"name": "OIDC_ISSUER_INTERNAL_URL", "value": _KC_INTERNAL_REALM},
        ]), "")})
        self.assertEqual(self._status_of(p, "oidc-issuer-consistency"), "warn")
        verdict = self._verdict_of(p, "oidc-issuer-consistency")
        self.assertIn(f"enforces issuer http://localhost:8080/realms/airm but Keycloak's discovery document names {_ISSUER}", verdict)

    def test_api_issuer_derived_from_keycloak_values_is_compared(self) -> None:
        _, p = self._run({"kubectl get deploy airm-api -n airm -o json": (0, _deploy("airm-api", [
            {"name": "KEYCLOAK_PUBLIC_URL", "value": "https://kc.other.example.com"},
            {"name": "KEYCLOAK_INTERNAL_URL", "value": "http://keycloak.keycloak.svc.cluster.local:8080"},
            {"name": "KEYCLOAK_REALM", "value": "airm"},
        ]), "")})
        self.assertEqual(self._status_of(p, "oidc-issuer-consistency"), "warn")
        self.assertIn("airm/airm-api hands clients issuer https://kc.other.example.com/realms/airm", self._verdict_of(p, "oidc-issuer-consistency"))

    def test_airm_api_ignores_oidc_values_it_does_not_read(self) -> None:
        # AIRM validates through its own Keycloak client; a stale OIDC_ISSUER/OIDC_JWKS_URL on it
        # decides nothing, in either direction.
        keycloak = [
            {"name": "KEYCLOAK_INTERNAL_URL", "value": "http://keycloak.keycloak.svc.cluster.local:8080"},
            {"name": "KEYCLOAK_REALM", "value": "airm"},
        ]
        stale_oidc = [{"name": "OIDC_ISSUER", "value": "http://localhost:8080/realms/airm"},
                      {"name": "OIDC_JWKS_URL", "value": "http://nowhere.example.com/protocol/openid-connect/certs"}]
        right_public = [{"name": "KEYCLOAK_PUBLIC_URL", "value": "https://kc.example.com"}]
        wrong_public = [{"name": "KEYCLOAK_PUBLIC_URL", "value": "https://kc.other.example.com"}]
        matching_oidc = [{"name": "OIDC_ISSUER", "value": _ISSUER}]
        _, ok = self._run({"kubectl get deploy airm-api -n airm -o json": (0, _deploy("airm-api", keycloak + right_public + stale_oidc), "")})
        _, bad = self._run({"kubectl get deploy airm-api -n airm -o json": (0, _deploy("airm-api", keycloak + wrong_public + matching_oidc), "")})
        self.assertEqual(self._status_of(ok, "oidc-issuer-consistency"), "ok")
        self.assertEqual(self._status_of(bad, "oidc-issuer-consistency"), "warn")

    def test_api_without_issuer_settings_uses_localhost_default_and_is_problem(self) -> None:
        _, aiwb = self._run({"kubectl get deploy aiwb-api -n aiwb -o json": (0, _deploy("aiwb-api", []), "")})
        _, airm = self._run({"kubectl get deploy airm-api -n airm -o json": (0, _deploy("airm-api", []), "")})
        self.assertEqual(self._status_of(aiwb, "oidc-issuer-consistency"), "warn")
        self.assertIn("http://localhost:8080/realms/platform", self._verdict_of(aiwb, "oidc-issuer-consistency"))
        self.assertEqual(self._status_of(airm, "oidc-issuer-consistency"), "warn")
        self.assertIn("built-in default http://localhost:8080", self._verdict_of(airm, "oidc-issuer-consistency"))

    def test_aiwb_api_signing_keys_follow_product_defaults_not_the_issuer(self) -> None:
        # With OIDC_ISSUER alone, the API still trusts keys from its localhost/platform default realm.
        _, only_issuer = self._run({"kubectl get deploy aiwb-api -n aiwb -o json": (0, _deploy("aiwb-api", [{"name": "OIDC_ISSUER", "value": _ISSUER}]), "")})
        self.assertEqual(self._status_of(only_issuer, "oidc-issuer-consistency"), "warn")
        self.assertIn("fetches signing keys from its built-in default http://localhost:8080/realms/platform", self._verdict_of(only_issuer, "oidc-issuer-consistency"))
        # KEYCLOAK_INTERNAL_URL without a realm resolves to the product's default realm, platform.
        platform = "/api/v1/namespaces/keycloak/services/keycloak:8080/proxy/realms/platform/.well-known/openid-configuration"
        _, default_realm = self._run({
            "kubectl get deploy aiwb-api -n aiwb -o json": (0, _deploy("aiwb-api", [
                {"name": "OIDC_ISSUER", "value": _ISSUER},
                {"name": "KEYCLOAK_INTERNAL_URL", "value": "http://keycloak.keycloak.svc.cluster.local:8080"},
            ]), ""),
            f"kubectl get --raw {platform}": (0, json.dumps({"issuer": "https://kc.example.com/realms/platform"}), ""),
        })
        self.assertEqual(self._status_of(default_realm, "oidc-issuer-consistency"), "warn")
        self.assertIn("names https://kc.example.com/realms/platform", self._verdict_of(default_realm, "oidc-issuer-consistency"))

    def test_non_keycloak_signing_keys_leave_the_issuer_unproven(self) -> None:
        _, p = self._run({"kubectl get deploy aiwb-api -n aiwb -o json": (0, _deploy("aiwb-api", [
            {"name": "OIDC_ISSUER", "value": "https://dex.example.com"}, {"name": "OIDC_JWKS_URL", "value": "http://dex.dex.svc:5556/keys"},
        ]), "")})
        self.assertEqual(self._status_of(p, "oidc-issuer-consistency"), "inconclusive")

    def test_malformed_issuer_url_is_inconclusive_not_a_crash(self) -> None:
        bad = "http://keycloak.keycloak.svc.cluster.local:notaport/realms/airm"
        _, p = self._run({self._AIRM_UI: (0, _deploy("airm-ui", [
            {"name": "OIDC_ISSUER", "value": _ISSUER}, {"name": "OIDC_ISSUER_INTERNAL_URL", "value": bad},
        ]), "")}, web={f"{bad}/.well-known/openid-configuration": (None, "", "nonnumeric port: 'notaport'")})
        self.assertEqual(self._status_of(p, "oidc-issuer-consistency"), "inconclusive")

    def test_issuer_trailing_slash_is_the_same_issuer(self) -> None:
        _, p = self._run({self._AIRM_UI: (0, _deploy("airm-ui", [
            {"name": "OIDC_ISSUER", "value": f"{_ISSUER}/"},
            {"name": "OIDC_ISSUER_INTERNAL_URL", "value": _KC_INTERNAL_REALM},
        ]), "")})
        self.assertEqual(self._status_of(p, "oidc-issuer-consistency"), "ok")
        # The record names every workload it confirmed and the issuer Keycloak published.
        self.assertIn(f"airm/airm-ui, aiwb/aiwb-ui, airm/airm-api, aiwb/aiwb-api enforce the issuer Keycloak's discovery names ({_ISSUER})",
                      self._verdict_of(p, "oidc-issuer-consistency"))

    def test_api_trusting_keys_outside_a_keycloak_realm_is_unproven(self) -> None:
        # A non-Keycloak JWKS URL (e.g. Dex's) names no realm whose discovery document to compare.
        env = [{"name": "OIDC_ISSUER", "value": _ISSUER}, {"name": "OIDC_JWKS_URL", "value": "https://dex.example.com/keys"}]
        _, p = self._run({"kubectl get deploy aiwb-api -n aiwb -o json": (0, _deploy("aiwb-api", env), "")})
        self.assertEqual(self._status_of(p, "oidc-issuer-consistency"), "inconclusive")
        self.assertIn("aiwb/aiwb-api: its signing-key URL is not a Keycloak realm URL", self._verdict_of(p, "oidc-issuer-consistency"))

    def test_api_issuer_with_a_trailing_slash_is_another_issuer(self) -> None:
        # The API compares its configured issuer with the token's `iss` exactly; only the UIs trim.
        env = [{"name": "OIDC_ISSUER", "value": f"{_ISSUER}/"},
               {"name": "OIDC_JWKS_URL", "value": f"{_KC_INTERNAL_REALM}/protocol/openid-connect/certs"}]
        _, p = self._run({"kubectl get deploy aiwb-api -n aiwb -o json": (0, _deploy("aiwb-api", env), "")})
        self.assertEqual(self._status_of(p, "oidc-issuer-consistency"), "warn")
        self.assertIn(f"aiwb/aiwb-api enforces issuer {_ISSUER}/ but", self._verdict_of(p, "oidc-issuer-consistency"))

    def _two_container_api(self, product_issuer: str, sidecar_issuer: str, product_name: str = "aiwb") -> str:
        jwks = {"name": "OIDC_JWKS_URL", "value": f"{_KC_INTERNAL_REALM}/protocol/openid-connect/certs"}
        swagger = {"name": "OPENID_CONFIGURATION_URL", "value": f"{_ISSUER}/.well-known/openid-configuration"}
        return json.dumps({"spec": {"selector": {"matchLabels": {"app": "aiwb-api"}}, "template": {"spec": {"containers": [
            {"name": "proxy", "env": [{"name": "OIDC_ISSUER", "value": sidecar_issuer}, jwks, swagger]},
            {"name": product_name, "env": [{"name": "OIDC_ISSUER", "value": product_issuer}, jwks, swagger]},
        ]}}}})

    def test_only_the_product_container_configures_the_issuer(self) -> None:
        key = "kubectl get deploy aiwb-api -n aiwb -o json"
        _, broken = self._run({key: (0, self._two_container_api("https://kc.other.example.com/realms/airm", _ISSUER), "")})
        _, fine = self._run({key: (0, self._two_container_api(_ISSUER, "https://kc.other.example.com/realms/airm"), "")})
        _, unknown = self._run({key: (0, self._two_container_api(_ISSUER, _ISSUER, product_name="app"), "")})
        self.assertEqual(self._status_of(broken, "oidc-issuer-consistency"), "warn")
        self.assertEqual(self._status_of(fine, "oidc-issuer-consistency"), "ok")
        self.assertEqual(self._status_of(unknown, "oidc-issuer-consistency"), "inconclusive")

    def test_a_lone_container_not_named_as_the_product_is_not_read_as_the_product(self) -> None:
        # A Deployment left with only a sidecar must not have the sidecar's env certified.
        env = [{"name": "OIDC_ISSUER", "value": _ISSUER},
               {"name": "OIDC_JWKS_URL", "value": f"{_KC_INTERNAL_REALM}/protocol/openid-connect/certs"}]
        lone = json.dumps({"spec": {"selector": {"matchLabels": {"app": "aiwb-api"}}, "template": {"spec": {"containers": [
            {"name": "proxy", "env": env}]}}}})
        _, p = self._run({"kubectl get deploy aiwb-api -n aiwb -o json": (0, lone, "")})
        self.assertEqual(self._status_of(p, "oidc-issuer-consistency"), "inconclusive")
        self.assertIn("no single container named 'aiwb'", self._verdict_of(p, "oidc-issuer-consistency"))

    def test_fallback_ui_with_a_log_over_the_line_cap_is_unproven(self) -> None:
        busy = "\n".join(f"[pod/airm-ui-x/airm-ui] GET /api/health 200 #{i}" for i in range(ec._LOG_TAIL_LINES))
        _, p = self._run({self._AIRM_UI: self._broken_sign_in_release()[self._AIRM_UI], "kubectl logs -n airm -l app=airm-ui": (0, busy, "")})
        self.assertEqual(self._status_of(p, "oidc-issuer-consistency"), "inconclusive")
        self.assertIn("exceeds", self._verdict_of(p, "oidc-issuer-consistency"))

    def test_one_container_over_the_line_cap_leaves_the_log_incomplete(self) -> None:
        # A quiet sidecar beside a truncated UI container must not make the whole log look complete.
        busy = "\n".join(f"[pod/airm-ui-x/airm-ui] GET /api/health 200 #{i}" for i in range(ec._LOG_TAIL_LINES))
        mixed = busy + "\n[pod/airm-ui-x/proxy] started"
        _, p = self._run({self._AIRM_UI: self._broken_sign_in_release()[self._AIRM_UI], "kubectl logs -n airm -l app=airm-ui": (0, mixed, "")})
        self.assertIn("exceeds", self._verdict_of(p, "oidc-issuer-consistency"))

    _PROXY_FORBIDDEN = 'Error from server (Forbidden): services "keycloak:8080" is forbidden: User "system:serviceaccount:default:cluster-reader" cannot get resource "services/proxy" in API group "" in the namespace "keycloak"'
    _PUBLIC_DISCOVERY = f"{_ISSUER}/.well-known/openid-configuration"

    def test_denied_proxy_falls_back_to_the_public_issuer_document(self) -> None:
        # An account that may not proxy to Keycloak still gets a verdict from the public discovery document.
        _, p = self._run({f"kubectl get --raw {_KC_DISCOVERY_PROXY}": (1, "", self._PROXY_FORBIDDEN)})
        self.assertEqual(self._status_of(p, "oidc-issuer-consistency"), "ok")

    def test_denied_proxy_and_unreadable_public_document_is_inconclusive(self) -> None:
        _, p = self._run({f"kubectl get --raw {_KC_DISCOVERY_PROXY}": (1, "", self._PROXY_FORBIDDEN)},
                         web={self._PUBLIC_DISCOVERY: (None, "", "no address")})
        self.assertEqual(self._status_of(p, "oidc-issuer-consistency"), "inconclusive")
        self.assertIn("public issuer URL", self._verdict_of(p, "oidc-issuer-consistency"))

    def test_both_failures_stay_visible_in_the_diagnostic(self) -> None:
        _, p = self._run({f"kubectl get --raw {_KC_DISCOVERY_PROXY}": (1, "", self._PROXY_FORBIDDEN)},
                         web={self._PUBLIC_DISCOVERY: (None, "", "name resolution failed for kc.example.com")})
        self.assertIn("name resolution failed for kc.example.com", self._verdict_of(p, "oidc-issuer-consistency"))

    def test_malformed_public_issuer_url_is_inconclusive_not_a_crash(self) -> None:
        with patch_all("_service_proxy_get", return_value=(None, "", self._PROXY_FORBIDDEN)):
            found, err = ec._issuer_at("http://keycloak.keycloak.svc.cluster.local:8080/realms/airm/.well-known/openid-configuration",
                                       public_url="https://[invalid/realms/airm/.well-known/openid-configuration")
        self.assertIsNone(found)
        self.assertIn("could not be read", err)
        self.assertIn("not a valid URL", err)
        self.assertIn("forbidden", err)

    def test_swagger_url_on_another_realm_is_not_replaced_by_the_expected_issuers_document(self) -> None:
        calls: list[str] = []

        def fetch(u: str, **_: Any) -> tuple[int, str, str]:
            calls.append(u)
            return 200, json.dumps({"issuer": _ISSUER}), ""

        with patch_all("_service_proxy_get", return_value=(None, "", self._PROXY_FORBIDDEN)), \
             patch_all("_http_get", side_effect=fetch):
            found, _ = ec._issuer_at("http://keycloak.keycloak.svc.cluster.local:8080/realms/old/.well-known/openid-configuration", public_url=_ISSUER + "/.well-known/openid-configuration")
        self.assertIsNone(found)
        self.assertEqual(calls, [])

    _REFUSED = "refused to fetch it from the operator's host: kc.example.com resolves to non-public address 10.230.86.173"

    def test_swagger_public_url_unfetchable_is_read_through_the_in_cluster_service(self) -> None:
        # Observed with an admin identity: the proxy read works, only the public fetch is refused.
        # The in-cluster proxy answers for the Swagger realm; the public host is never fetchable.
        _, p = self._run({}, web={f"{_ISSUER}/.well-known/openid-configuration": (None, "", self._REFUSED)})
        self.assertEqual(self._status_of(p, "oidc-issuer-consistency"), "ok")

    def test_swagger_public_url_unfetchable_and_proxy_denied_stays_inconclusive(self) -> None:
        _, p = self._run({f"kubectl get --raw {_KC_DISCOVERY_PROXY}": (1, "", self._PROXY_FORBIDDEN)},
                         web={f"{_ISSUER}/.well-known/openid-configuration": (None, "", self._REFUSED)})
        self.assertEqual(self._status_of(p, "oidc-issuer-consistency"), "inconclusive")

    def test_unrelated_swagger_host_with_a_matching_realm_path_is_not_read_in_cluster(self) -> None:
        typo = "https://typo.example.com/realms/airm/.well-known/openid-configuration"
        refused = "refused to fetch it from the operator's host: typo.example.com resolves to non-public address 10.230.86.173"
        with patch_all("_service_proxy_get", return_value=(200, json.dumps({"issuer": _ISSUER}), "")) as proxy, \
             patch_all("_http_get", return_value=(None, "", refused)):
            problem, unproven = ec._swagger_discovery("airm-api", {"OPENID_CONFIGURATION_URL": typo}, _ISSUER,
                                                      internal_url=_KC_INTERNAL_REALM + "/.well-known/openid-configuration")
        self.assertIsNone(problem)
        self.assertIn("typo.example.com", unproven or "")
        proxy.assert_not_called()

    def test_only_a_private_unicast_refusal_is_read_in_cluster(self) -> None:
        internal = _KC_INTERNAL_REALM + "/.well-known/openid-configuration"
        for failure in ("cannot resolve kc.example.com: [Errno 8] nodename nor servname provided",
                        "TLS handshake failed",
                        "refused to fetch it from the operator's host: kc.example.com resolves to non-public address 169.254.169.254",
                        "refused to fetch it from the operator's host: kc.example.com resolves to non-public address 224.0.0.1"):
            with self.subTest(failure=failure), \
                 patch_all("_service_proxy_get", return_value=(200, json.dumps({"issuer": _ISSUER}), "")) as proxy, \
                 patch_all("_http_get", return_value=(None, "", failure)):
                found, err = ec._issuer_at(_ISSUER + "/.well-known/openid-configuration", internal_url=internal)
            self.assertIsNone(found)
            self.assertIn(failure, err)
            proxy.assert_not_called()

    def test_a_bad_answer_beside_a_timeout_is_not_read_in_cluster(self) -> None:
        # Silence on one address or attempt does not excuse a certificate, lookup or refusal on
        # another: those are answers about the public route, and reading in-cluster would hide them.
        internal = _KC_INTERNAL_REALM + "/.well-known/openid-configuration"
        for failure in ("no answer on any of 3 attempts — attempt 1: 203.0.113.7: [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed; attempts 2-3: no complete answer within 20s",
                        "no answer on any of 3 attempts — attempt 1: cannot resolve kc.example.com: [Errno 8] nodename nor servname provided; attempts 2-3: timed out",
                        "203.0.113.7: [Errno 61] Connection refused; 2001:db8::7: timed out"):
            with self.subTest(failure=failure), \
                 patch_all("_service_proxy_get", return_value=(200, json.dumps({"issuer": _ISSUER}), "")) as proxy, \
                 patch_all("_retry_unanswered", return_value=(None, "", failure)):
                found, err = ec._issuer_at(_ISSUER + "/.well-known/openid-configuration", internal_url=internal)
            self.assertIsNone(found)
            proxy.assert_not_called()

    def test_mixed_dns_answers_are_classified_as_a_set_in_either_order(self) -> None:
        internal = _KC_INTERNAL_REALM + "/.well-known/openid-configuration"
        orig = socket.getaddrinfo
        try:
            for answers, readable in ((("10.0.0.1", "169.254.169.254"), False), (("169.254.169.254", "10.0.0.1"), False),
                                      (("10.0.0.1", "224.0.0.1"), False), (("127.0.0.1", "10.0.0.1"), False),
                                      (("10.0.0.1", "10.0.0.2"), True)):
                _socket.getaddrinfo = lambda *_a, _ips=answers, **_k: [(0, 0, 0, "", (ip, 0)) for ip in _ips]
                with self.subTest(answers=answers), \
                     patch_all("_service_proxy_get", return_value=(200, json.dumps({"issuer": _ISSUER}), "")) as proxy:
                    found, _ = ec._issuer_at(_ISSUER + "/.well-known/openid-configuration", internal_url=internal)
                    self.assertEqual(found, _ISSUER if readable else None)
                    self.assertEqual(proxy.called, readable)
        finally:
            _socket.getaddrinfo = orig

    def test_embedded_private_ipv4_refusals_are_read_in_cluster(self) -> None:
        for address in ("64:ff9b::a00:1", "::a00:1", "::ffff:10.0.0.1"):
            refused = f"refused to fetch it from the operator's host: kc.example.com resolves to non-public address {address}"
            with self.subTest(address=address), \
                 patch_all("_service_proxy_get", return_value=(200, json.dumps({"issuer": _ISSUER}), "")), \
                 patch_all("_http_get", return_value=(None, "", refused)):
                found, _ = ec._issuer_at(_ISSUER + "/.well-known/openid-configuration",
                                         internal_url=_KC_INTERNAL_REALM + "/.well-known/openid-configuration")
            self.assertEqual(found, _ISSUER)

    def test_swagger_in_cluster_substitution_is_worded_as_unchecked_public_route(self) -> None:
        _, p = self._run({}, web={f"{_ISSUER}/.well-known/openid-configuration": (None, "", self._REFUSED)})
        check = next(c for c in p["checks"] if c["name"] == "oidc-issuer-consistency")
        self.assertEqual(check["status"], "ok")
        self.assertIn("public route Swagger uses was not checked", json.dumps(check))

    def test_mixed_in_cluster_and_public_confirmations_report_both(self) -> None:
        other = "kubectl get --raw /api/v1/namespaces/keycloak/services/kc2:8080/proxy/realms/airm/.well-known/openid-configuration"
        _, p = self._run({"kubectl get deploy airm-api -n airm -o json": (0, _deploy("airm-api", [
                              {"name": "KEYCLOAK_PUBLIC_URL", "value": "https://kc.example.com"},
                              {"name": "KEYCLOAK_INTERNAL_URL", "value": "http://kc2.keycloak.svc.cluster.local:8080"},
                              {"name": "KEYCLOAK_REALM", "value": "airm"}]), ""),
                          other: (1, "", self._PROXY_FORBIDDEN)})
        text = json.dumps(next(c for c in p["checks"] if c["name"] == "oidc-issuer-consistency"))
        self.assertIn("enforce the issuer Keycloak's discovery names", text)
        self.assertIn("no contradiction found", text)
        self.assertIn("airm/airm-api: no contradiction found", text.replace("\\", ""))

    def test_in_cluster_document_without_an_issuer_names_the_in_cluster_url(self) -> None:
        internal = _KC_INTERNAL_REALM + "/.well-known/openid-configuration"
        with patch_all("_service_proxy_get", return_value=(200, "{}", "")), \
             patch_all("_http_get", return_value=(None, "", self._REFUSED)):
            found, err = ec._issuer_at(_ISSUER + "/.well-known/openid-configuration", internal_url=internal)
        self.assertIsNone(found)
        self.assertIn(internal, err)

    def test_public_only_confirmation_is_worded_as_no_contradiction(self) -> None:
        _, p = self._run({f"kubectl get --raw {_KC_DISCOVERY_PROXY}": (1, "", self._PROXY_FORBIDDEN)})
        check = next(c for c in p["checks"] if c["name"] == "oidc-issuer-consistency")
        self.assertEqual(check["status"], "ok")
        self.assertIn("no contradiction found", check["verdict"] if "verdict" in check else json.dumps(check))
        self.assertNotIn("enforce the issuer Keycloak's discovery names", json.dumps(check))

    def test_failed_in_cluster_read_keeps_the_missing_permission_in_the_diagnostic(self) -> None:
        with patch_all("_service_proxy_get", return_value=(None, "", self._PROXY_FORBIDDEN)), \
             patch_all("_http_get", return_value=(None, "", self._REFUSED)):
            found, err = ec._issuer_at(_ISSUER + "/.well-known/openid-configuration",
                                       internal_url=_KC_INTERNAL_REALM + "/.well-known/openid-configuration")
        self.assertIsNone(found)
        self.assertIn("10.230.86.173", err)
        self.assertIn('cannot get resource "services/proxy"', err)

    def test_in_cluster_document_naming_another_issuer_is_a_swagger_problem(self) -> None:
        with patch_all("_service_proxy_get", return_value=(200, json.dumps({"issuer": "https://other.example.com/realms/airm"}), "")), \
             patch_all("_http_get", return_value=(None, "", self._REFUSED)):
            found, _ = ec._issuer_at(_ISSUER + "/.well-known/openid-configuration",
                                     internal_url=_KC_INTERNAL_REALM + "/.well-known/openid-configuration")
        self.assertEqual(found, "https://other.example.com/realms/airm")

    def test_private_public_host_inconclusive_names_the_trusted_private_host_flag(self) -> None:
        # Observed on two clusters: the Keycloak host resolves to a private address from the operator's host.
        refused = "refused to fetch it from the operator's host: kc.example.com resolves to non-public address 10.230.86.173"
        _, p = self._run({f"kubectl get --raw {_KC_DISCOVERY_PROXY}": (1, "", self._PROXY_FORBIDDEN)},
                         web={self._PUBLIC_DISCOVERY: (None, "", refused)})
        check = next(c for c in p["checks"] if c["name"] == "oidc-issuer-consistency")
        self.assertEqual(check["status"], "inconclusive")
        self.assertIn("--trusted-private-host kc.example.com", check["recommendation"])

    def test_denied_proxy_with_a_public_document_naming_another_issuer_is_a_problem(self) -> None:
        _, p = self._run({f"kubectl get --raw {_KC_DISCOVERY_PROXY}": (1, "", self._PROXY_FORBIDDEN)},
                         web={self._PUBLIC_DISCOVERY: (200, json.dumps({"issuer": "https://kc.example.com/realms/other"}), "")})
        self.assertEqual(self._status_of(p, "oidc-issuer-consistency"), "warn")

    def test_answered_proxy_read_never_falls_back_to_the_public_document(self) -> None:
        # Keycloak answered in-cluster (a 404 here): that answer is the verdict, not a reason to ask the public URL.
        _, p = self._run({f"kubectl get --raw {_KC_DISCOVERY_PROXY}": (1, "", 'Error from server (NotFound): the server could not find the requested resource')})
        self.assertEqual(self._status_of(p, "oidc-issuer-consistency"), "inconclusive")

    def test_issuer_set_by_reference_is_inconclusive_not_a_missing_issuer(self) -> None:
        _, p = self._run({self._AIRM_UI: (0, _deploy("airm-ui", [
            {"name": "OIDC_ISSUER", "valueFrom": {"configMapKeyRef": {"name": "oidc", "key": "issuer"}}},
        ]), "")})
        self.assertEqual(self._status_of(p, "oidc-issuer-consistency"), "inconclusive")

    def test_fallback_ui_with_unreadable_log_is_unproven(self) -> None:
        # Only the UI log can reveal an image OIDC_ISSUER overriding KEYCLOAK_ISSUER.
        forbidden = (1, "", 'Error from server (Forbidden): pods "airm-ui-x" is forbidden: User "reader" cannot get resource "pods/log"')
        fallback = self._broken_sign_in_release()[self._AIRM_UI]
        _, on_fallback = self._run({self._AIRM_UI: fallback, "kubectl logs -n airm -l app=airm-ui": forbidden})
        _, explicit = self._run({"kubectl logs -n airm -l app=airm-ui": forbidden})
        self.assertEqual(self._status_of(on_fallback, "oidc-issuer-consistency"), "inconclusive")
        self.assertIn("relies on KEYCLOAK_ISSUER", self._verdict_of(on_fallback, "oidc-issuer-consistency"))
        self.assertEqual(self._status_of(explicit, "oidc-issuer-consistency"), "ok")

    def test_env_from_leaves_unset_issuer_inputs_unproven(self) -> None:
        # envFrom could supply the internal discovery URL even though OIDC_ISSUER is literal.
        def ui(env: list[dict[str, Any]]) -> str:
            obj = json.loads(_deploy("airm-ui", env))
            obj["spec"]["template"]["spec"]["containers"][0]["envFrom"] = [{"configMapRef": {"name": "oidc"}}]
            return json.dumps(obj)
        partial = [{"name": "OIDC_ISSUER", "value": _ISSUER}]
        full = partial + [{"name": "KEYCLOAK_ISSUER", "value": _ISSUER},
                          {"name": "OIDC_ISSUER_INTERNAL_URL", "value": _KC_INTERNAL_REALM},
                          {"name": "KEYCLOAK_ISSUER_INTERNAL_URL", "value": _KC_INTERNAL_REALM}]
        _, unproven = self._run({self._AIRM_UI: (0, ui(partial), "")})
        _, literal = self._run({self._AIRM_UI: (0, ui(full), "")})
        self.assertEqual(self._status_of(unproven, "oidc-issuer-consistency"), "inconclusive")
        self.assertIn("envFrom may set", self._verdict_of(unproven, "oidc-issuer-consistency"))
        self.assertEqual(self._status_of(literal, "oidc-issuer-consistency"), "ok")

        # A valueFrom input beside envFrom-reachable ones: the operator is told about both.
        both = partial + [{"name": "OIDC_ISSUER_INTERNAL_URL", "valueFrom": {"secretKeyRef": {"name": "oidc", "key": "url"}}}]
        _, mixed = self._run({self._AIRM_UI: (0, ui(both), "")})
        verdict = self._verdict_of(mixed, "oidc-issuer-consistency")
        self.assertIn("(OIDC_ISSUER_INTERNAL_URL; envFrom may set KEYCLOAK_ISSUER, KEYCLOAK_ISSUER_INTERNAL_URL)", verdict)

    def test_public_issuer_discovery_is_fetched_over_http(self) -> None:
        # With no in-cluster URL the discovery document is read where the issuer publishes it.
        public = "https://login.example.com/realms/airm"
        env = [{"name": "OIDC_ISSUER", "value": public}]
        _, ok = self._run({self._AIRM_UI: (0, _deploy("airm-ui", env), "")},
                          web={f"{public}/.well-known/openid-configuration": (200, json.dumps({"issuer": public}), "")})
        _, bad = self._run({self._AIRM_UI: (0, _deploy("airm-ui", env), "")},
                           web={f"{public}/.well-known/openid-configuration": (200, json.dumps({"issuer": "https://other.example.com/realms/airm"}), "")})
        self.assertEqual(self._status_of(ok, "oidc-issuer-consistency"), "ok")
        self.assertEqual(self._status_of(bad, "oidc-issuer-consistency"), "warn")

    # app-startup-errors
    def test_issuer_mismatch_log_line_is_problem(self) -> None:
        _, p = self._run({"kubectl logs -n airm -l app=airm-ui": (0, _ISSUER_MISMATCH_LOG, "")})
        self.assertEqual(self._status_of(p, "app-startup-errors"), "warn")
        verdict = self._verdict_of(p, "app-startup-errors")
        self.assertIn("names the issuer https://kc.example.com/realms/airm, but OIDC_ISSUER is http://localhost:8080/realms/airm", verdict)
        self.assertNotIn("\x1b", verdict)

    def test_api_rejecting_token_issuer_is_problem_only_when_it_recurs(self) -> None:
        # One rejection can be a client with another realm's token; a wrong API issuer rejects them all.
        line = "[pod/aiwb-api-x/aiwb] WARNING:app.auth:Token rejected: Invalid issuer"
        _, once = self._run({"kubectl logs -n aiwb -l app=aiwb-api": (0, line, "")})
        _, recurring = self._run({"kubectl logs -n aiwb -l app=aiwb-api": (0, "\n".join([line] * ec._REPEATED_ISSUER_REJECTION_MIN), "")})
        self.assertEqual(self._status_of(once, "app-startup-errors"), "ok")
        self.assertEqual(self._status_of(recurring, "app-startup-errors"), "warn")

    def test_repeated_unhandled_errors_boundary(self) -> None:
        def logs(count: int) -> str:
            return "\n".join(f"[pod/aiwb-ui-x/aiwb-ui] ⨯ unhandledRejection: TypeError: fetch failed #{i}" for i in range(count))
        _, below = self._run({"kubectl logs -n aiwb -l app=aiwb-ui": (0, logs(ec._REPEATED_UNHANDLED_MIN - 1), "")})
        _, at = self._run({"kubectl logs -n aiwb -l app=aiwb-ui": (0, logs(ec._REPEATED_UNHANDLED_MIN), "")})
        self.assertEqual(self._status_of(below, "app-startup-errors"), "ok")
        self.assertEqual(self._status_of(at, "app-startup-errors"), "warn")

    def test_benign_discovery_messages_are_not_sign_in_errors(self) -> None:
        # The UIs' own non-failure discovery messages: a retried fetch that later succeeds, an endpoint
        # outside the issuer, and logout ending the session locally when Keycloak is briefly down.
        logs = "\n".join([
            "[pod/aiwb-ui-x/aiwb-ui] 2026-01-01 09:00:00 warn: OIDC discovery attempt failed, retrying: Error: OIDC discovery failed: 503 from http://keycloak.keycloak.svc.cluster.local:8080/realms/airm/.well-known/openid-configuration",
            "[pod/aiwb-ui-x/aiwb-ui] 2026-01-01 09:00:01 warn: OIDC discovery gave userinfo_endpoint as https://id.example.com/userinfo, which is not under the issuer https://kc.example.com/realms/airm. The Pod calls it as it is.",
            "[pod/aiwb-ui-x/aiwb-ui] 2026-01-01 09:00:02 warn: OIDC discovery failed on logout, the session ends locally: TypeError: fetch failed",
        ])
        _, p = self._run({"kubectl logs -n aiwb -l app=aiwb-ui": (0, logs, "")})
        self.assertEqual(self._status_of(p, "app-startup-errors"), "ok")

    def test_unreadable_logs_are_inconclusive(self) -> None:
        _, p = self._run({"kubectl logs -n airm -l app=airm-api": (1, "", "Error from server (Forbidden): pods is forbidden")})
        self.assertEqual(self._status_of(p, "app-startup-errors"), "inconclusive")

    # app-pods-stable: a restart inside the recent window
    def _pod_with_restart(self, restarts: int, finished_ago: int) -> str:
        return _jsonlist([{"metadata": {"name": "airm-api-x"}, "status": {"phase": "Running", "containerStatuses": [{
            "name": "airm", "ready": True, "restartCount": restarts, "state": {"running": {}},
            "lastState": {"terminated": {"reason": "Error", "exitCode": 1, "finishedAt": _ts_ago(finished_ago)}},
        }]}}])

    def test_restart_within_recent_window_is_problem_below_threshold(self) -> None:
        _, recent = self._run({"kubectl get pods -n airm -o json": (0, self._pod_with_restart(1, 5 * 60), "")})
        _, old = self._run({"kubectl get pods -n airm -o json": (0, self._pod_with_restart(1, 2 * 3600), "")})
        self.assertEqual(self._status_of(recent, "app-pods-stable"), "warn")
        self.assertIn("restarted-within-30m(Error", self._verdict_of(recent, "app-pods-stable"))
        self.assertEqual(self._status_of(old, "app-pods-stable"), "ok")

    def test_restarts_that_all_predate_the_history_window_are_ok(self) -> None:
        # A node outage a day ago restarted the pod 7 times; it has run cleanly since, so the
        # lifetime count alone must not hold a run back.
        _, p = self._run({"kubectl get pods -n airm -o json": (0, self._pod_with_restart(7, ec._RESTART_HISTORY_SECONDS + 3600), "")})
        self.assertEqual(self._status_of(p, "app-pods-stable"), "ok")

    def _pods_by_last_crash(self, finished_at: dict[str, str]) -> str:
        """One Ready pod with 7 restarts per name, each last terminated at the given time."""
        pods = []
        for name, when in finished_at.items():
            pod = json.loads(self._pod_with_restart(7, 0))["items"][0]
            pod["metadata"]["name"] = name
            pod["status"]["containerStatuses"][0]["lastState"]["terminated"]["finishedAt"] = when
            pods.append(pod)
        return _jsonlist(pods)

    def test_history_window_separates_flapping_from_recovered_pods(self) -> None:
        # Same count; only the last crash's age decides. The flapping pod's crash is older than
        # --recent-minutes, so only the count rule can flag it.
        pods = self._pods_by_last_crash({
            "airm-flapping": _ts_ago(ec._RESTART_HISTORY_SECONDS - 3600),
            "airm-recovered": _ts_ago(ec._RESTART_HISTORY_SECONDS + 3600),
        })
        _, p = self._run({"kubectl get pods -n airm -o json": (0, pods, "")})
        self.assertEqual(self._status_of(p, "app-pods-stable"), "warn")
        verdict = self._verdict_of(p, "app-pods-stable")
        self.assertIn("airm/airm-flapping[airm]=Ready-but-7-restarts(Error)", verdict)
        self.assertNotIn("airm-recovered", verdict)

    def test_unreadable_termination_time_keeps_the_count_rule_while_a_known_old_one_passes(self) -> None:
        # Without a parseable last termination time nothing proves the restarts are old.
        pods = self._pods_by_last_crash({
            "airm-unreadable": "not-a-time",
            "airm-recovered": _ts_ago(ec._RESTART_HISTORY_SECONDS + 3600),
        })
        _, p = self._run({"kubectl get pods -n airm -o json": (0, pods, "")})
        self.assertEqual(self._status_of(p, "app-pods-stable"), "warn")
        verdict = self._verdict_of(p, "app-pods-stable")
        self.assertIn("airm/airm-unreadable[airm]=Ready-but-7-restarts", verdict)
        self.assertNotIn("airm-recovered", verdict)

    def test_init_container_restart_within_recent_window_is_problem(self) -> None:
        pod = _jsonlist([{"metadata": {"name": "airm-api-x"}, "status": {"phase": "Running",
            "initContainerStatuses": [{"name": "wait-db", "ready": True, "restartCount": 2, "state": {"terminated": {"reason": "Completed"}},
                                       "lastState": {"terminated": {"reason": "Error", "exitCode": 1, "finishedAt": _ts_ago(5 * 60)}}}],
            "containerStatuses": [{"name": "airm", "ready": True, "restartCount": 0, "state": {"running": {}}}]}}])
        _, p = self._run({"kubectl get pods -n airm -o json": (0, pod, "")})
        self.assertEqual(self._status_of(p, "app-pods-stable"), "warn")
        self.assertIn("[init:wait-db]=restarted-within-30m(Error", self._verdict_of(p, "app-pods-stable"))

    def test_log_of_a_deployment_with_no_pods_is_not_certified_clean(self) -> None:
        _, p = self._run({"kubectl logs -n aiwb -l app=aiwb-api": (0, "", "No resources found in aiwb namespace.")})
        self.assertEqual(self._status_of(p, "app-startup-errors"), "inconclusive")
        self.assertIn("aiwb/aiwb-api: cannot read logs (no pod matches app=aiwb-api)", self._verdict_of(p, "app-startup-errors"))

    def test_quiet_but_ready_deployment_is_clean_with_the_limit_stated(self) -> None:
        # An idle pod that logged nothing in the window has nothing to scan; it is ready, so the
        # check passes, and the verdict says only readiness was checked for it.
        _, p = self._run({"kubectl logs -n aiwb -l app=aiwb-api": (0, "", "")})
        self.assertEqual(self._status_of(p, "app-startup-errors"), "ok")
        self.assertIn("aiwb/aiwb-api logged nothing in that window, so for it only readiness, not its log, was checked",
                      self._verdict_of(p, "app-startup-errors"))

    def test_quiet_and_not_ready_deployment_is_not_certified_clean(self) -> None:
        deploy = json.loads(_deploy("aiwb-api", []))
        deploy["status"] = {"conditions": [{"type": "Available", "status": "False"}], "readyReplicas": 0}
        _, p = self._run({"kubectl logs -n aiwb -l app=aiwb-api": (0, "", ""),
                          "kubectl get deploy aiwb-api -n aiwb -o json": (0, json.dumps(deploy), "")})
        self.assertEqual(self._status_of(p, "app-startup-errors"), "inconclusive")
        self.assertIn("no log line in the last 30m and no ready replica", self._verdict_of(p, "app-startup-errors"))

    def test_api_key_url_keeps_a_trailing_slash_as_the_product_does(self) -> None:
        # api_common builds f"{KEYCLOAK_INTERNAL_URL}/realms/..." without stripping, so the discovery
        # document is located where the workload's key URL really points.
        env = {"OIDC_ISSUER": _ISSUER, "KEYCLOAK_INTERNAL_URL": "http://keycloak.keycloak.svc.cluster.local:8080/", "KEYCLOAK_REALM": "airm"}
        _, base, problem = ec._effective_issuer("api", env)
        self.assertIsNone(problem)
        self.assertEqual(base, "http://keycloak.keycloak.svc.cluster.local:8080//realms/airm")

    def test_log_over_the_line_cap_is_not_certified_clean(self) -> None:
        busy = "\n".join(f"[pod/aiwb-api-x/aiwb] INFO GET /health 200 #{i}" for i in range(ec._LOG_TAIL_LINES))
        _, p = self._run({"kubectl logs -n aiwb -l app=aiwb-api": (0, busy, "")})
        self.assertEqual(self._status_of(p, "app-startup-errors"), "inconclusive")
        self.assertIn("aiwb/aiwb-api: a container logged over", self._verdict_of(p, "app-startup-errors"))

    def test_provisioner_lease_renewed_in_the_future_does_not_vouch(self) -> None:
        lease = lambda ago: (0, _jsonlist([{"metadata": {"name": "external-provisioner-leader-csi-example-com", "namespace": "kube-system"}, "spec": {"renewTime": _ts_ago(ago)}}]), "")
        _, skewed = self._run({"kubectl get leases.coordination.k8s.io -A -o json": lease(-30)})
        _, future = self._run({"kubectl get leases.coordination.k8s.io -A -o json": lease(-86400)})
        self.assertEqual(self._status_of(skewed, "storage-provisioner"), "ok")
        self.assertNotEqual(self._status_of(future, "storage-provisioner"), "ok")

    def test_restart_timestamp_in_the_future_is_not_recent(self) -> None:
        # Clock skew of a few seconds still counts; a far-future time is a bad timestamp.
        _, skewed = self._run({"kubectl get pods -n airm -o json": (0, self._pod_with_restart(1, -30), "")})
        _, future = self._run({"kubectl get pods -n airm -o json": (0, self._pod_with_restart(1, -86400), "")})
        self.assertEqual(self._status_of(skewed, "app-pods-stable"), "warn")
        self.assertEqual(self._status_of(future, "app-pods-stable"), "ok")

    def test_recent_window_is_tunable(self) -> None:
        pods = {"kubectl get pods -n airm -o json": (0, self._pod_with_restart(1, 20 * 60), "")}
        _, narrow = self._run(pods, argv=["--recent-minutes", "10"])
        _, wide = self._run(pods, argv=["--recent-minutes", "30"])
        self.assertEqual(self._status_of(narrow, "app-pods-stable"), "ok")
        self.assertEqual(self._status_of(wide, "app-pods-stable"), "warn")

    # aim-ready
    def _cluster_models(self, *models: dict[str, Any]) -> dict[str, tuple[int, str, str]]:
        return {"kubectl get aimclustermodels.aim.eai.amd.com -A -o json": (0, _jsonlist(list(models)), "")}

    def _model(self, name: str, status: str, **extra: Any) -> dict[str, Any]:
        return {"metadata": {"name": name}, "status": {"status": status, "conditions": [{"type": "ManagedProfilesReady", "status": "True"}], **extra}}

    def test_gpu_cluster_with_no_ready_aim_is_problem(self) -> None:
        _, p = self._run(self._cluster_models(self._model("llama", "NotAvailable"), self._model("qwen", "Pending")))
        self.assertEqual(self._status_of(p, "aim-ready"), "warn")
        self.assertIn("NotAvailable (1), Pending (1)", self._verdict_of(p, "aim-ready"))

    def test_base_only_ready_model_is_not_a_deployable_aim(self) -> None:
        # The inference catalog leaves base-only models out, so their being Ready serves nothing.
        base_only = self._model("base", "Ready", managedProfiles={"base": 2, "ready": 2, "total": 2})
        _, p = self._run(self._cluster_models(base_only, self._model("llama", "Pending")))
        self.assertEqual(self._status_of(p, "aim-ready"), "warn")
        _, ok = self._run(self._cluster_models(base_only, self._model("llama", "Ready", managedProfiles={"base": 1, "optimized": 1})))
        self.assertEqual(self._status_of(ok, "aim-ready"), "ok")

    def test_gpu_cluster_with_empty_catalog_is_problem(self) -> None:
        _, p = self._run(self._cluster_models())
        self.assertEqual(self._status_of(p, "aim-ready"), "warn")
        self.assertIn("the catalog is empty", self._verdict_of(p, "aim-ready"))

    def test_cluster_without_gpus_expects_no_ready_aim(self) -> None:
        overrides = self._cluster_models()
        overrides["kubectl get nodes -o json"] = (0, _jsonlist([{"metadata": {"labels": {}}, "status": {"capacity": {}, "allocatable": {}}}]), "")
        _, p = self._run(overrides)
        self.assertEqual(self._status_of(p, "aim-ready"), "ok")

    def test_gpu_cluster_without_aim_installed_is_inconclusive(self) -> None:
        _, p = self._run({"kubectl get crd aimclustermodels.aim.eai.amd.com": (1, "", 'customresourcedefinitions "aimclustermodels.aim.eai.amd.com" not found')})
        self.assertEqual(self._status_of(p, "aim-ready"), "inconclusive")

    # aim-model-health
    def test_degraded_models_are_problem(self) -> None:
        models = _jsonlist([
            {"metadata": {"namespace": "proj-a", "name": f"ft-{i}"}, "status": {"status": "Degraded", "conditions": [
                {"type": "ManagedProfilesReady", "status": "False", "reason": "ManagedProfilesDegraded"}]}}
            for i in range(4)
        ] + [{"metadata": {"namespace": "proj-a", "name": "base"}, "status": {"status": "Ready"}}])
        _, p = self._run({"kubectl get aimmodels.aim.eai.amd.com -A -o json": (0, models, "")})
        self.assertEqual(self._status_of(p, "aim-model-health"), "warn")
        verdict = self._verdict_of(p, "aim-model-health")
        self.assertIn("4 AIM model(s) Degraded, Failed or Error", verdict)
        self.assertIn("proj-a/ft-0=Degraded(ManagedProfilesDegraded)", verdict)
        self.assertNotIn("base", verdict)

    def test_degraded_cluster_model_is_problem(self) -> None:
        models = _jsonlist([{"metadata": {"name": "m1"}, "status": {"status": "Degraded", "conditions": [{"type": "ManagedProfilesReady", "status": "True"}]}}])
        _, p = self._run({"kubectl get aimclustermodels.aim.eai.amd.com -A -o json": (0, models, "")})
        self.assertEqual(self._status_of(p, "aim-model-health"), "warn")

    def test_failed_and_error_models_are_problems_beside_a_ready_one(self) -> None:
        # One Ready model satisfies aim-ready, so only this check can surface the broken ones.
        models = _jsonlist([
            {"metadata": {"namespace": "proj-a", "name": "ft-pull"}, "status": {"status": "Failed"}},
            {"metadata": {"namespace": "proj-a", "name": "ft-import"}, "status": {"status": "Error"}},
            {"metadata": {"namespace": "proj-a", "name": "base"}, "status": {"status": "Ready"}},
        ])
        _, p = self._run({"kubectl get aimmodels.aim.eai.amd.com -A -o json": (0, models, "")})
        self.assertEqual(self._status_of(p, "aim-model-health"), "warn")
        verdict = self._verdict_of(p, "aim-model-health")
        self.assertIn("proj-a/ft-pull=Failed", verdict)
        self.assertIn("proj-a/ft-import=Error", verdict)
        self.assertNotIn("base", verdict)

    def test_model_without_a_known_status_is_not_certified_healthy(self) -> None:
        statuses: tuple[dict[str, Any], ...] = ({}, {"status": "Bogus"})
        for status in statuses:
            models = _jsonlist([{"metadata": {"namespace": "proj-a", "name": "ft-new"}, "status": status}])
            _, p = self._run({"kubectl get aimmodels.aim.eai.amd.com -A -o json": (0, models, "")})
            self.assertEqual(self._status_of(p, "aim-model-health"), "inconclusive", status)
            self.assertIn("proj-a/ft-new reports no known status", self._verdict_of(p, "aim-model-health"))

    def test_model_health_without_aim_is_inconclusive(self) -> None:
        absent = (1, "", "not found")
        _, p = self._run({"kubectl get crd aimmodels.aim.eai.amd.com": absent, "kubectl get crd aimclustermodels.aim.eai.amd.com": absent})
        self.assertEqual(self._status_of(p, "aim-model-health"), "inconclusive")

    # kaiwo-queue-config
    def test_failed_kaiwo_queue_config_is_problem_naming_the_event(self) -> None:
        configs = _jsonlist([{"metadata": {"name": "kaiwo"}, "status": {"status": "FAILED"}}])
        events = _jsonlist([
            {"involvedObject": {"kind": "KaiwoQueueConfig", "name": "kaiwo"}, "reason": "KaiwoQueueConfigLocalQueueCreateFailed",
             "message": "namespaces project-example not found", "lastTimestamp": "2026-10-20T01:00:00Z"},
        ])
        _, p = self._run({
            "kubectl get kaiwoqueueconfigs.kaiwo.silogen.ai -A -o json": (0, configs, ""),
            "kubectl get events -A --field-selector involvedObject.kind=KaiwoQueueConfig -o json": (0, events, ""),
        })
        self.assertEqual(self._status_of(p, "kaiwo-queue-config"), "warn")
        verdict = self._verdict_of(p, "kaiwo-queue-config")
        self.assertIn("kaiwo=FAILED", verdict)
        self.assertIn("namespaces project-example not found", verdict)

    def test_failed_kaiwo_queue_config_without_readable_events_is_still_problem(self) -> None:
        configs = _jsonlist([{"metadata": {"name": "kaiwo"}, "status": {"status": "FAILED"}}])
        _, p = self._run({
            "kubectl get kaiwoqueueconfigs.kaiwo.silogen.ai -A -o json": (0, configs, ""),
            "kubectl get events -A --field-selector involvedObject.kind=KaiwoQueueConfig -o json": (1, "", "forbidden"),
        })
        self.assertEqual(self._status_of(p, "kaiwo-queue-config"), "warn")
        self.assertIn("kaiwo=FAILED", self._verdict_of(p, "kaiwo-queue-config"))

    def test_events_of_a_deleted_config_with_the_same_name_are_ignored(self) -> None:
        configs = _jsonlist([{"metadata": {"name": "kaiwo", "uid": "new"}, "status": {"status": "FAILED"}}])
        events = _jsonlist([
            {"involvedObject": {"kind": "KaiwoQueueConfig", "name": "kaiwo", "uid": "old"}, "reason": "OldFailure",
             "message": "from the deleted object", "lastTimestamp": "2026-10-21T00:00:00Z"},
            {"involvedObject": {"kind": "KaiwoQueueConfig", "name": "kaiwo", "uid": "new"}, "reason": "NewFailure",
             "message": "from the current object", "lastTimestamp": "2026-10-20T00:00:00Z"},
        ])
        _, p = self._run({
            "kubectl get kaiwoqueueconfigs.kaiwo.silogen.ai -A -o json": (0, configs, ""),
            "kubectl get events -A --field-selector involvedObject.kind=KaiwoQueueConfig -o json": (0, events, ""),
        })
        verdict = self._verdict_of(p, "kaiwo-queue-config")
        self.assertIn("NewFailure", verdict)
        self.assertNotIn("OldFailure", verdict)

    def test_recurring_event_series_beats_an_older_one_off(self) -> None:
        configs = _jsonlist([{"metadata": {"name": "kaiwo", "uid": "u1"}, "status": {"status": "FAILED"}}])
        base = {"kind": "KaiwoQueueConfig", "name": "kaiwo", "uid": "u1"}
        events = _jsonlist([
            {"involvedObject": base, "reason": "OneOff", "message": "older single", "eventTime": "2026-10-20T12:00:00Z"},
            {"involvedObject": base, "reason": "Recurring", "message": "still failing", "eventTime": "2026-10-19T00:00:00Z",
             "series": {"lastObservedTime": "2026-10-21T00:00:00.000000Z"}},
            {"involvedObject": base, "reason": "Legacy", "message": "legacy shape", "lastTimestamp": "2026-10-20T00:00:00Z"},
        ])
        _, p = self._run({
            "kubectl get kaiwoqueueconfigs.kaiwo.silogen.ai -A -o json": (0, configs, ""),
            "kubectl get events -A --field-selector involvedObject.kind=KaiwoQueueConfig -o json": (0, events, ""),
        })
        verdict = self._verdict_of(p, "kaiwo-queue-config")
        self.assertIn("Recurring: still failing", verdict)
        self.assertNotIn("OneOff", verdict)

    def test_queue_entry_for_a_missing_namespace_is_problem(self) -> None:
        configs = _jsonlist([{"metadata": {"name": "kaiwo"}, "status": {"status": "READY"}, "spec": {"clusterQueues": [
            {"name": "proj-a", "namespaces": ["proj-a"]}, {"name": "gone", "namespaces": ["project-example"]}]}}])
        _, p = self._run({"kubectl get kaiwoqueueconfigs.kaiwo.silogen.ai -A -o json": (0, configs, "")})
        self.assertEqual(self._status_of(p, "kaiwo-queue-config"), "warn")
        verdict = self._verdict_of(p, "kaiwo-queue-config")
        self.assertIn("lists missing namespace project-example", verdict)
        self.assertNotIn("namespace proj-a", verdict)

    def test_queue_entries_with_unreadable_namespaces_are_inconclusive(self) -> None:
        configs = _jsonlist([{"metadata": {"name": "kaiwo"}, "status": {"status": "READY"}, "spec": {"clusterQueues": [
            {"name": "proj-a", "namespaces": ["proj-a"]}]}}])
        _, p = self._run({
            "kubectl get kaiwoqueueconfigs.kaiwo.silogen.ai -A -o json": (0, configs, ""),
            "kubectl get namespaces -o json": (1, "", "forbidden"),
        })
        self.assertEqual(self._status_of(p, "kaiwo-queue-config"), "inconclusive")

    def test_ready_kaiwo_queue_config_is_ok(self) -> None:
        _, p = self._run()
        self.assertEqual(self._status_of(p, "kaiwo-queue-config"), "ok")

    def test_kaiwo_queue_config_without_kaiwo_is_ok(self) -> None:
        _, p = self._run({"kubectl get crd kaiwoqueueconfigs.kaiwo.silogen.ai": (1, "", "not found")})
        self.assertEqual(self._status_of(p, "kaiwo-queue-config"), "ok")

    def test_unreadable_kaiwo_queue_config_is_inconclusive(self) -> None:
        _, p = self._run({"kubectl get kaiwoqueueconfigs.kaiwo.silogen.ai -A -o json": (1, "", "forbidden")})
        self.assertEqual(self._status_of(p, "kaiwo-queue-config"), "inconclusive")

    # aim-crd-versions
    def test_aim_crd_versions_all_served_is_ok(self) -> None:
        _, p = self._run()
        self.assertEqual(self._status_of(p, "aim-crd-versions"), "ok")
        self.assertIn(f"all {len(ec._REQUIRED_AIM_CRD_VERSIONS)} required", self._verdict_of(p, "aim-crd-versions"))

    def test_aim_crd_versions_served_false_is_warn_naming_crd_and_version(self) -> None:
        crd_body = json.dumps({"spec": {"versions": [
            {"name": "v1alpha1", "served": True},
            {"name": "v1alpha2", "served": False},
        ]}})
        rc, p = self._run({"kubectl get crd aimservices.aim.eai.amd.com -o json": (0, crd_body, "")})
        self.assertEqual(rc, 1)
        self.assertEqual(self._status_of(p, "aim-crd-versions"), "warn")
        verdict = self._verdict_of(p, "aim-crd-versions")
        self.assertIn("aimservices.aim.eai.amd.com", verdict)
        self.assertIn("v1alpha2 served=false", verdict)
        self.assertIn("served: v1alpha1", verdict)

    def test_aim_crd_versions_legacy_v1alpha1_served_false_is_warn(self) -> None:
        crd_body = json.dumps({"spec": {"versions": [{"name": "v1alpha1", "served": False}]}})
        _, p = self._run({"kubectl get crd aimartifacts.aim.eai.amd.com -o json": (0, crd_body, "")})
        self.assertEqual(self._status_of(p, "aim-crd-versions"), "warn")
        verdict = self._verdict_of(p, "aim-crd-versions")
        self.assertIn("aimartifacts.aim.eai.amd.com", verdict)
        self.assertIn("v1alpha1 served=false", verdict)

    def test_aim_crd_versions_required_version_not_listed_is_warn(self) -> None:
        crd_body = json.dumps({"spec": {"versions": [{"name": "v1alpha1", "served": True}]}})
        _, p = self._run({"kubectl get crd aimmodels.aim.eai.amd.com -o json": (0, crd_body, "")})
        self.assertEqual(self._status_of(p, "aim-crd-versions"), "warn")
        verdict = self._verdict_of(p, "aim-crd-versions")
        self.assertIn("aimmodels.aim.eai.amd.com", verdict)
        self.assertIn("requires v1alpha2, not listed", verdict)

    def test_aim_crd_versions_single_missing_crd_is_warn(self) -> None:
        _, p = self._run({
            "kubectl get crd aimclustermodels.aim.eai.amd.com -o json": (
                1, "", 'Error from server (NotFound): customresourcedefinitions.apiextensions.k8s.io "aimclustermodels.aim.eai.amd.com" not found',
            ),
        })
        self.assertEqual(self._status_of(p, "aim-crd-versions"), "warn")
        verdict = self._verdict_of(p, "aim-crd-versions")
        self.assertIn("aimclustermodels.aim.eai.amd.com", verdict)
        self.assertIn("requires v1alpha2", verdict)

    def test_aim_crd_versions_all_missing_is_inconclusive(self) -> None:
        stubs = {
            f"kubectl get crd {crd} -o json": (
                1, "", f'Error from server (NotFound): customresourcedefinitions.apiextensions.k8s.io "{crd}" not found',
            )
            for crd, _ in ec._REQUIRED_AIM_CRD_VERSIONS
        }
        _, p = self._run(stubs)
        self.assertEqual(self._status_of(p, "aim-crd-versions"), "inconclusive")
        self.assertIn("AIM CRDs not installed", self._verdict_of(p, "aim-crd-versions"))

    def test_aim_crd_versions_forbidden_read_is_inconclusive(self) -> None:
        _, p = self._run({
            "kubectl get crd aimservices.aim.eai.amd.com -o json": (1, "", "Error from server (Forbidden): customresourcedefinitions is forbidden"),
        })
        self.assertEqual(self._status_of(p, "aim-crd-versions"), "inconclusive")
        chk = next(c for c in p["checks"] if c["name"] == "aim-crd-versions")
        self.assertIn("aimservices.aim.eai.amd.com", chk["verdict"])
        self.assertIn("Grant get permission", chk["recommendation"])

    def test_aim_crd_versions_unauthorized_recommends_credential_recovery(self) -> None:
        for label, err in (
            ("unauthorized", "error: You must be logged in to the server (Unauthorized)"),
            ("login-required", "error: You must be logged in to the server (the server has asked for the client to provide credentials)"),
        ):
            with self.subTest(case=label):
                _, p = self._run({"kubectl get crd aimservices.aim.eai.amd.com -o json": (1, "", err)})
                self.assertEqual(self._status_of(p, "aim-crd-versions"), "inconclusive")
                chk = next(c for c in p["checks"] if c["name"] == "aim-crd-versions")
                self.assertNotIn("Grant get permission", chk["recommendation"])
                self.assertNotIn("reachability", chk["recommendation"])
                self.assertIn("authentication credentials", chk["recommendation"])

    def test_aim_crd_versions_endpoint_404_is_unreadable_not_absent_crds(self) -> None:
        for label, err_fn in (
            ("generic-404", lambda _crd: "Error from server (NotFound): the server could not find the requested resource"),
            ("resource-404", lambda crd: f"the server could not find the requested resource (get customresourcedefinitions.apiextensions.k8s.io {crd})"),
            ("proxy-404", lambda _crd: "404 page not found"),
        ):
            with self.subTest(case=label):
                stubs = {
                    f"kubectl get crd {crd} -o json": (1, "", err_fn(crd))
                    for crd, _ in ec._REQUIRED_AIM_CRD_VERSIONS
                }
                _, p = self._run(stubs)
                self.assertEqual(self._status_of(p, "aim-crd-versions"), "inconclusive")
                chk = next(c for c in p["checks"] if c["name"] == "aim-crd-versions")
                self.assertNotIn("AIM CRDs not installed", chk["verdict"])
                self.assertNotIn("Install aim-engine", chk["recommendation"])
                self.assertIn("reachability", chk["recommendation"])

    def test_aim_crd_versions_missing_credential_plugin_is_not_absent_crds(self) -> None:
        plugin_err = 'Unable to connect to the server: getting credentials: exec: "kubectl-oidc_login": executable file not found in $PATH'
        stubs = {
            f"kubectl get crd {crd} -o json": (1, "", plugin_err)
            for crd, _ in ec._REQUIRED_AIM_CRD_VERSIONS
        }
        _, p = self._run(stubs)
        self.assertEqual(self._status_of(p, "aim-crd-versions"), "inconclusive")
        chk = next(c for c in p["checks"] if c["name"] == "aim-crd-versions")
        self.assertNotIn("AIM CRDs not installed", chk["verdict"])
        self.assertNotIn("Install aim-engine", chk["recommendation"])
        self.assertIn("authentication credentials", chk["recommendation"])

    def test_aim_crd_versions_timeout_is_inconclusive_without_rbac_advice(self) -> None:
        _, p = self._run({
            "kubectl get crd aimservices.aim.eai.amd.com -o json": (1, "", "Unable to connect to the server: net/http: TLS handshake timeout"),
        })
        self.assertEqual(self._status_of(p, "aim-crd-versions"), "inconclusive")
        chk = next(c for c in p["checks"] if c["name"] == "aim-crd-versions")
        self.assertNotIn("Grant get permission", chk["recommendation"])
        self.assertIn("reachability", chk["recommendation"])

    def test_aim_crd_versions_malformed_json_or_missing_versions_is_inconclusive(self) -> None:
        for label, body in (
            ("bad-json", "not json"),
            ("empty-versions", json.dumps({"spec": {"versions": []}})),
            ("missing-served", json.dumps({"spec": {"versions": [{"name": "v1alpha2"}]}})),
            ("nameless-version", json.dumps({"spec": {"versions": [{"served": True}]}})),
            ("nameless-with-other", json.dumps({"spec": {"versions": [{"name": "v1alpha1", "served": True}, {"served": True}]}})),
            ("non-dict-version", json.dumps({"spec": {"versions": ["v1alpha2", {"name": "v1alpha1", "served": True}]}})),
        ):
            with self.subTest(case=label):
                _, p = self._run({"kubectl get crd aimservices.aim.eai.amd.com -o json": (0, body, "")})
                self.assertEqual(self._status_of(p, "aim-crd-versions"), "inconclusive")
                chk = next(c for c in p["checks"] if c["name"] == "aim-crd-versions")
                self.assertNotIn("Grant get permission", chk["recommendation"])
                self.assertIn("spec.versions", chk["recommendation"])

    def test_aim_crd_versions_missing_profile_cache_crd_is_warn(self) -> None:
        _, p = self._run({
            "kubectl get crd aimprofilecaches.aim.eai.amd.com -o json": (
                1, "", 'Error from server (NotFound): customresourcedefinitions.apiextensions.k8s.io "aimprofilecaches.aim.eai.amd.com" not found',
            ),
        })
        self.assertEqual(self._status_of(p, "aim-crd-versions"), "warn")
        self.assertIn("aimprofilecaches.aim.eai.amd.com", self._verdict_of(p, "aim-crd-versions"))

    def test_aim_crd_versions_unserved_not_masked_by_unreadable_sibling(self) -> None:
        crd_body = json.dumps({"spec": {"versions": [{"name": "v1alpha2", "served": False}]}})
        _, p = self._run({
            "kubectl get crd aimservices.aim.eai.amd.com -o json": (0, crd_body, ""),
            "kubectl get crd aimmodels.aim.eai.amd.com -o json": (1, "", "Error from server (Forbidden): forbidden"),
        })
        self.assertEqual(self._status_of(p, "aim-crd-versions"), "warn")
        verdict = self._verdict_of(p, "aim-crd-versions")
        self.assertIn("aimservices.aim.eai.amd.com", verdict)
        self.assertIn("aimmodels.aim.eai.amd.com", verdict)

    def test_aim_crd_versions_zero_present_with_missing_and_forbidden_is_inconclusive(self) -> None:
        stubs = {
            f"kubectl get crd {crd} -o json": (
                1, "", f'Error from server (NotFound): customresourcedefinitions.apiextensions.k8s.io "{crd}" not found',
            )
            for crd, _ in ec._REQUIRED_AIM_CRD_VERSIONS
        }
        stubs["kubectl get crd aimservices.aim.eai.amd.com -o json"] = (1, "", "Error from server (Forbidden): forbidden")
        _, p = self._run(stubs)
        self.assertEqual(self._status_of(p, "aim-crd-versions"), "inconclusive")

    # argocd-apps
    def _app(self, name: str, revision: str | None, sync: str = "Synced", health: str = "Healthy") -> dict[str, Any]:
        source = {"repoURL": "https://example.com/repo.git", **({"targetRevision": revision} if revision is not None else {})}
        return {"metadata": {"name": name}, "spec": {"source": source}, "status": {"sync": {"status": sync}, "health": {"status": health}}}

    def test_argocd_revision_mix_is_reported_and_branch_tracking_named(self) -> None:
        apps = _jsonlist([self._app("airm", "release/v2.4.x"), self._app("aiwb", "release/v2.4.x"),
                          self._app("aim-engine", "main"), self._app("cluster-values", "0.0.0-dev")])
        _, p = self._run({"kubectl get applications.argoproj.io -A -o json": (0, apps, "")})
        self.assertEqual(self._status_of(p, "argocd-apps"), "ok")
        verdict = self._verdict_of(p, "argocd-apps")
        self.assertIn("targetRevision mix: release/v2.4.x (2), 0.0.0-dev (1), main (1)", verdict)
        # Every branch is named, including a release branch; exact versions are pinned.
        self.assertIn("not pinned to a release or commit: aim-engine, airm, aiwb", verdict)
        self.assertNotIn("cluster-values", verdict.split("not pinned")[1])

    def test_argocd_commit_and_version_pins_are_not_moving(self) -> None:
        apps = _jsonlist([self._app("a", "v2.0.4"), self._app("b", "4f2c9e1"), self._app("c", "1.2.*"), self._app("d", None)])
        _, p = self._run({"kubectl get applications.argoproj.io -A -o json": (0, apps, "")})
        self.assertIn("not pinned to a release or commit: c, d", self._verdict_of(p, "argocd-apps"))

    def test_argocd_multi_source_app_counts_each_revision(self) -> None:
        app = {"metadata": {"name": "airm"}, "spec": {"sources": [{"repoURL": "https://example.com/chart.git", "targetRevision": "2.0.4-rc.1"}, {"repoURL": "https://example.com/values.git", "ref": "values"}]},
               "status": {"sync": {"status": "Synced"}, "health": {"status": "Healthy"}}}
        _, p = self._run({"kubectl get applications.argoproj.io -A -o json": (0, _jsonlist([app]), "")})
        verdict = self._verdict_of(p, "argocd-apps")
        self.assertIn("2.0.4-rc.1 (1)", verdict)
        self.assertIn("not pinned to a release or commit: airm", verdict)  # a source with no targetRevision follows HEAD

    def test_argocd_out_of_sync_or_degraded_app_is_problem(self) -> None:
        apps = _jsonlist([self._app("airm", "2.0.4-rc.1", sync="OutOfSync"), self._app("aiwb", "2.0.4-rc.1", health="Degraded"),
                          self._app("minio", "2.0.4-rc.1")])
        _, p = self._run({"kubectl get applications.argoproj.io -A -o json": (0, apps, "")})
        self.assertEqual(self._status_of(p, "argocd-apps"), "warn")
        verdict = self._verdict_of(p, "argocd-apps")
        self.assertIn("2 of 3", verdict)
        self.assertIn("airm=OutOfSync/Healthy", verdict)
        self.assertIn("aiwb=Synced/Degraded", verdict)

    def test_argocd_unresolved_revision_on_healthy_app_is_a_reported_warning_that_does_not_fail(self) -> None:
        msg = "unable to resolve release/2.5.x to a commit SHA"
        stuck = self._app("airm", "release/2.5.x", sync="Unknown")
        stuck["status"]["conditions"] = [{"type": "ComparisonError", "message": msg.replace("resolve ", "resolve '").replace(" to a", "' to a")}]
        apps = _jsonlist([stuck, self._app("aiwb", "2.0.4")])
        _, p = self._run({"kubectl get applications.argoproj.io -A -o json": (0, apps, "")})
        self.assertEqual(self._status_of(p, "argocd-apps"), "ok")
        self.assertEqual(p["overall"], "ok")
        verdict = self._verdict_of(p, "argocd-apps")
        self.assertIn("WARNING", verdict)
        self.assertIn("airm: ComparisonError".replace("ComparisonError", "unable to resolve 'release/2.5.x'"), verdict)
        self.assertIn("not a problem", verdict)
        self.assertNotIn("airm=Unknown/Healthy", verdict)

    def test_argocd_unresolved_revision_on_degraded_app_stays_a_problem(self) -> None:
        stuck = self._app("airm", "release/2.5.x", sync="Unknown", health="Degraded")
        stuck["status"]["conditions"] = [{"message": "unable to resolve 'release/2.5.x' to a commit SHA"}]
        _, p = self._run({"kubectl get applications.argoproj.io -A -o json": (0, _jsonlist([stuck]), "")})
        self.assertIn("airm=Unknown/Degraded", self._verdict_of(p, "argocd-apps"))

    def _unresolved_app(self, name: str = "airm", **kw: Any) -> dict[str, Any]:
        app = self._app(name, "release/2.5.x", sync="Unknown", **kw)
        app["status"]["conditions"] = [{"message": "unable to resolve 'release/2.5.x' to a commit SHA"}]
        return app

    def test_argocd_unresolved_revision_beside_a_degraded_app_is_not_said_to_pass_the_check(self) -> None:
        apps = _jsonlist([self._unresolved_app(), self._app("aiwb", "2.0.4", health="Degraded")])
        _, p = self._run({"kubectl get applications.argoproj.io -A -o json": (0, apps, "")})
        verdict = self._verdict_of(p, "argocd-apps")
        self.assertEqual(self._status_of(p, "argocd-apps"), "warn")
        self.assertIn("unable to resolve 'release/2.5.x'", verdict)
        self.assertNotIn("the check still passes", verdict)

    def test_argocd_unresolved_revision_beside_a_sourceless_app_is_still_named(self) -> None:
        odd = {"metadata": {"name": "odd"}, "spec": {}, "status": {"sync": {"status": "Synced"}, "health": {"status": "Healthy"}}}
        _, p = self._run({"kubectl get applications.argoproj.io -A -o json": (0, _jsonlist([self._unresolved_app(), odd]), "")})
        self.assertEqual(self._status_of(p, "argocd-apps"), "inconclusive")
        self.assertIn("unable to resolve 'release/2.5.x'", self._verdict_of(p, "argocd-apps"))

    def test_argocd_unresolved_revision_summary_does_not_claim_synced(self) -> None:
        _, p = self._run({"kubectl get applications.argoproj.io -A -o json": (0, _jsonlist([self._unresolved_app()]), "")})
        verdict = self._verdict_of(p, "argocd-apps")
        self.assertNotIn("all 1", verdict)
        self.assertIn("0 of 1", verdict)

    def test_argocd_unresolved_revision_beside_a_waiting_app_does_not_claim_all_synced(self) -> None:
        reads = self._wffc_reads(_jsonlist([self._wffc_app(), self._unresolved_app()]), "Pending", "WaitForFirstConsumer")
        _, p = self._run(reads)
        verdict = self._verdict_of(p, "argocd-apps")
        self.assertEqual(self._status_of(p, "argocd-apps"), "ok")
        self.assertIn("1 of 2", verdict)
        self.assertIn("kaiwo-config", verdict)

    def _wffc_app(self) -> dict[str, Any]:
        app = self._app("kaiwo-config", "2.0.4-rc.1", health="Progressing")
        app["spec"]["destination"] = {"server": "https://kubernetes.default.svc", "namespace": "kaiwo-system"}
        app["status"]["resources"] = [{"kind": "PersistentVolumeClaim", "namespace": "kaiwo-system", "name": "pvc-user-demo", "status": "Synced"}]
        return app

    def _wffc_reads(self, apps: Any, phase: str, binding: str) -> dict[str, Any]:
        pvc = {"metadata": {"namespace": "kaiwo-system", "name": "pvc-user-demo"}, "spec": {"storageClassName": "multinode"}, "status": {"phase": phase}}
        return {"kubectl get applications.argoproj.io -A -o json": (0, apps, ""),
                "kubectl get pvc -A -o json": (0, _jsonlist([pvc]), ""),
                "kubectl get storageclass -o json": (0, _jsonlist([{"metadata": {"name": "multinode"}, "provisioner": "rancher.io/local-path", "volumeBindingMode": binding}]), "")}

    def test_argocd_app_waiting_only_on_first_consumer_pvc_is_healthy(self) -> None:
        _, p = self._run(self._wffc_reads(_jsonlist([self._wffc_app()]), "Pending", "WaitForFirstConsumer"))
        self.assertEqual(self._status_of(p, "argocd-apps"), "ok")

    def test_argocd_app_with_pending_pvc_on_immediate_class_is_still_a_problem(self) -> None:
        _, p = self._run(self._wffc_reads(_jsonlist([self._wffc_app()]), "Pending", "Immediate"))
        self.assertEqual(self._status_of(p, "argocd-apps"), "warn")
        self.assertIn("kaiwo-config=Synced/Progressing", self._verdict_of(p, "argocd-apps"))

    def test_argocd_wait_for_first_consumer_verdict_names_the_waiting_app(self) -> None:
        _, p = self._run(self._wffc_reads(_jsonlist([self._wffc_app()]), "Pending", "WaitForFirstConsumer"))
        verdict = self._verdict_of(p, "argocd-apps")
        self.assertIn("kaiwo-config", verdict)
        self.assertNotIn("Synced+Healthy", verdict)

    def test_argocd_app_whose_claim_already_has_a_selected_node_is_still_a_problem(self) -> None:
        reads = self._wffc_reads(_jsonlist([self._wffc_app()]), "Pending", "WaitForFirstConsumer")
        pvc = {"metadata": {"namespace": "kaiwo-system", "name": "pvc-user-demo", "annotations": {"volume.kubernetes.io/selected-node": "n1"}},
               "spec": {"storageClassName": "multinode"}, "status": {"phase": "Pending"}}
        reads["kubectl get pvc -A -o json"] = (0, _jsonlist([pvc]), "")
        _, p = self._run(reads)
        self.assertEqual(self._status_of(p, "argocd-apps"), "warn")

    def test_argocd_app_with_a_workload_reporting_no_health_is_still_a_problem(self) -> None:
        app = self._wffc_app()
        app["status"]["resources"].append({"kind": "Deployment", "namespace": "kaiwo-system", "name": "x", "status": "Synced"})
        _, p = self._run(self._wffc_reads(_jsonlist([app]), "Pending", "WaitForFirstConsumer"))
        self.assertEqual(self._status_of(p, "argocd-apps"), "warn")

    def test_argocd_app_beside_a_resource_kind_without_health_is_still_waiting(self) -> None:
        app = self._wffc_app()
        app["status"]["resources"].append({"kind": "ConfigMap", "namespace": "kaiwo-system", "name": "c", "status": "Synced"})
        _, p = self._run(self._wffc_reads(_jsonlist([app]), "Pending", "WaitForFirstConsumer"))
        self.assertEqual(self._status_of(p, "argocd-apps"), "ok")

    def _es_app(self, es: dict[str, Any], hook_phase: str | None = None, operation: str = "Succeeded") -> dict[str, Any]:
        app = self._wffc_app()
        base = {"group": "external-secrets.io", "kind": "ExternalSecret", "namespace": "kaiwo-system", "name": "minio-credentials-fetcher"}
        app["status"]["resources"].append({**base, **es})
        if hook_phase:
            app["status"]["operationState"] = {"phase": operation, "syncResult": {"resources": [{**base, "hookPhase": hook_phase}]}}
        return app

    def _wffc_with(self, app: dict[str, Any]) -> Any:
        _, p = self._run(self._wffc_reads(_jsonlist([app]), "Pending", "WaitForFirstConsumer"))
        return self._status_of(p, "argocd-apps")

    def test_argocd_app_with_a_synced_externalsecret_without_health_is_still_waiting(self) -> None:
        self.assertEqual(self._wffc_with(self._es_app({"status": "Synced"})), "ok")

    def test_argocd_app_with_a_succeeded_externalsecret_hook_is_still_waiting(self) -> None:
        # Shape seen on a real kaiwo-config: a PreSync hook, no status, no health.
        self.assertEqual(self._wffc_with(self._es_app({"hook": True, "requiresPruning": True, "version": "v1beta1"}, "Succeeded")), "ok")

    def test_argocd_app_with_an_out_of_sync_externalsecret_is_still_a_problem(self) -> None:
        self.assertEqual(self._wffc_with(self._es_app({"status": "OutOfSync"})), "warn")

    def test_argocd_app_with_an_externalsecret_of_unknown_state_is_still_a_problem(self) -> None:
        self.assertEqual(self._wffc_with(self._es_app({})), "warn")
        self.assertEqual(self._wffc_with(self._es_app({"hook": True}, "Failed")), "warn")
        self.assertEqual(self._wffc_with(self._es_app({"hook": True}, "Succeeded", operation="Failed")), "warn")

    def test_argocd_app_whose_succeeded_hook_belongs_to_another_resource_is_still_a_problem(self) -> None:
        base = {"group": "external-secrets.io", "kind": "ExternalSecret", "namespace": "kaiwo-system", "name": "minio-credentials-fetcher"}
        for other in ({"name": "other-secret"}, {"namespace": "other-ns"}, {"kind": "SecretStore"}, {"group": "example.com"}):
            app = self._es_app({"hook": True})
            app["status"]["operationState"] = {"phase": "Succeeded", "syncResult": {"resources": [{**base, **other, "hookPhase": "Succeeded"}]}}
            self.assertEqual(self._wffc_with(app), "warn", other)

    def test_argocd_app_with_an_out_of_sync_externalsecret_hook_is_still_a_problem(self) -> None:
        self.assertEqual(self._wffc_with(self._es_app({"hook": True, "status": "OutOfSync"}, "Succeeded")), "warn")

    def test_argocd_app_with_an_unknown_kind_without_health_is_still_a_problem(self) -> None:
        app = self._wffc_app()
        app["status"]["resources"].append({"kind": "SomethingNew", "namespace": "kaiwo-system", "name": "x", "status": "Synced"})
        self.assertEqual(self._wffc_with(app), "warn")

    def test_argocd_app_managing_its_namespace_beside_a_waiting_claim_is_still_waiting(self) -> None:
        app = self._wffc_app()
        app["status"]["resources"].append({"kind": "Namespace", "name": "kaiwo-system", "status": "Synced"})
        _, p = self._run(self._wffc_reads(_jsonlist([app]), "Pending", "WaitForFirstConsumer"))
        self.assertEqual(self._status_of(p, "argocd-apps"), "ok")

    def test_argocd_app_whose_waiting_claim_is_terminating_is_still_a_problem(self) -> None:
        reads = self._wffc_reads(_jsonlist([self._wffc_app()]), "Pending", "WaitForFirstConsumer")
        pvc = {"metadata": {"namespace": "kaiwo-system", "name": "pvc-user-demo", "deletionTimestamp": "2026-10-19T00:00:00Z"},
               "spec": {"storageClassName": "multinode"}, "status": {"phase": "Pending"}}
        reads["kubectl get pvc -A -o json"] = (0, _jsonlist([pvc]), "")
        _, p = self._run(reads)
        self.assertEqual(self._status_of(p, "argocd-apps"), "warn")

    def test_argocd_app_with_a_terminating_bound_claim_beside_a_waiting_one_is_still_a_problem(self) -> None:
        app = self._wffc_app()
        app["status"]["resources"].append({"kind": "PersistentVolumeClaim", "namespace": "kaiwo-system", "name": "pvc-old", "status": "Synced"})
        reads = self._wffc_reads(_jsonlist([app]), "Pending", "WaitForFirstConsumer")
        waiting = {"metadata": {"namespace": "kaiwo-system", "name": "pvc-user-demo"}, "spec": {"storageClassName": "multinode"}, "status": {"phase": "Pending"}}
        old = {"metadata": {"namespace": "kaiwo-system", "name": "pvc-old", "deletionTimestamp": "2026-10-19T00:00:00Z"},
               "spec": {"storageClassName": "multinode", "volumeName": "pv-old"}, "status": {"phase": "Bound"}}
        reads["kubectl get pvc -A -o json"] = (0, _jsonlist([waiting, old]), "")
        _, p = self._run(reads)
        self.assertEqual(self._status_of(p, "argocd-apps"), "warn")

    def test_argocd_app_targeting_another_cluster_is_still_a_problem_despite_a_matching_local_claim(self) -> None:
        app = self._wffc_app()
        app["spec"]["destination"] = {"server": "https://remote.example.com", "namespace": "kaiwo-system"}
        _, p = self._run(self._wffc_reads(_jsonlist([app]), "Pending", "WaitForFirstConsumer"))
        self.assertEqual(self._status_of(p, "argocd-apps"), "warn")

    def test_argocd_app_with_no_destination_is_still_a_problem_despite_a_matching_local_claim(self) -> None:
        app = self._wffc_app()
        del app["spec"]["destination"]
        _, p = self._run(self._wffc_reads(_jsonlist([app]), "Pending", "WaitForFirstConsumer"))
        self.assertEqual(self._status_of(p, "argocd-apps"), "warn")

    def test_argocd_app_targeting_the_in_cluster_name_is_still_waiting(self) -> None:
        app = self._wffc_app()
        app["spec"]["destination"] = {"name": "in-cluster", "namespace": "kaiwo-system"}
        _, p = self._run(self._wffc_reads(_jsonlist([app]), "Pending", "WaitForFirstConsumer"))
        self.assertEqual(self._status_of(p, "argocd-apps"), "ok")

    def test_argocd_app_whose_pending_claim_names_a_volume_is_still_a_problem(self) -> None:
        reads = self._wffc_reads(_jsonlist([self._wffc_app()]), "Pending", "WaitForFirstConsumer")
        pvc = {"metadata": {"namespace": "kaiwo-system", "name": "pvc-user-demo"},
               "spec": {"storageClassName": "multinode", "volumeName": "pv-gone"}, "status": {"phase": "Pending"}}
        reads["kubectl get pvc -A -o json"] = (0, _jsonlist([pvc]), "")
        _, p = self._run(reads)
        self.assertEqual(self._status_of(p, "argocd-apps"), "warn")

    def test_argocd_claim_and_storageclass_inventories_are_read_once_for_many_waiting_apps(self) -> None:
        second = self._app("kaiwo-two", "2.0.4-rc.1", health="Progressing")
        second["spec"]["destination"] = {"server": "https://kubernetes.default.svc", "namespace": "kaiwo-system"}
        second["status"]["resources"] = [{"kind": "PersistentVolumeClaim", "namespace": "kaiwo-system", "name": "pvc-user-demo", "status": "Synced"}]
        counts = {"kubectl get pvc -A -o json": 0, "kubectl get storageclass -o json": 0}

        def reads_for(apps: list[dict[str, Any]]) -> dict[str, Any]:
            reads = self._wffc_reads(_jsonlist(apps), "Pending", "WaitForFirstConsumer")
            for key in counts:
                answer = reads[key]

                def read(key: str = key, answer: Any = answer) -> Any:
                    counts[key] += 1
                    return answer
                reads[key] = read
            return reads

        self._run(reads_for([self._wffc_app()]))
        one_app = dict(counts)
        for key in counts:
            counts[key] = 0
        _, p = self._run(reads_for([self._wffc_app(), second]))
        self.assertEqual(self._status_of(p, "argocd-apps"), "ok")
        self.assertEqual(counts, one_app)

    def test_argocd_app_with_a_tracked_claim_missing_from_the_cluster_is_still_a_problem(self) -> None:
        app = self._wffc_app()
        app["status"]["resources"].append({"kind": "PersistentVolumeClaim", "namespace": "kaiwo-system", "name": "gone", "status": "Synced"})
        _, p = self._run(self._wffc_reads(_jsonlist([app]), "Pending", "WaitForFirstConsumer"))
        self.assertEqual(self._status_of(p, "argocd-apps"), "warn")

    def test_argocd_progressing_app_with_other_unhealthy_resource_is_still_a_problem(self) -> None:
        app = self._wffc_app()
        app["status"]["resources"].append({"kind": "Deployment", "namespace": "kaiwo-system", "name": "x", "status": "Synced", "health": {"status": "Progressing"}})
        _, p = self._run(self._wffc_reads(_jsonlist([app]), "Pending", "WaitForFirstConsumer"))
        self.assertEqual(self._status_of(p, "argocd-apps"), "warn")

    def test_argocd_malformed_source_beside_a_valid_one_is_not_hidden(self) -> None:
        app = {"metadata": {"name": "airm"}, "spec": {"sources": [{"repoURL": "https://example.com/chart.git", "targetRevision": "2.0.4"}, {"ref": "values"}]},
               "status": {"sync": {"status": "Synced"}, "health": {"status": "Healthy"}}}
        _, p = self._run({"kubectl get applications.argoproj.io -A -o json": (0, _jsonlist([app]), "")})
        self.assertEqual(self._status_of(p, "argocd-apps"), "inconclusive")
        self.assertIn("the revision of airm is unknown", self._verdict_of(p, "argocd-apps"))

    def test_argocd_malformed_source_is_named_beside_an_unhealthy_app(self) -> None:
        odd = {"metadata": {"name": "odd"}, "spec": {"source": {"targetRevision": "2.0.4"}},
               "status": {"sync": {"status": "Synced"}, "health": {"status": "Healthy"}}}
        _, p = self._run({"kubectl get applications.argoproj.io -A -o json": (0, _jsonlist([self._app("airm", "2.0.4", sync="OutOfSync"), odd]), "")})
        self.assertEqual(self._status_of(p, "argocd-apps"), "warn")
        self.assertIn("revision unknown (no readable source): odd", self._verdict_of(p, "argocd-apps"))

    def test_argocd_app_without_a_source_is_not_certified(self) -> None:
        specs: tuple[dict[str, Any], ...] = ({}, {"source": {}})
        for spec in specs:
            apps = _jsonlist([self._app("airm", "2.0.4"), {"metadata": {"name": "odd"}, "spec": spec,
                                                          "status": {"sync": {"status": "Synced"}, "health": {"status": "Healthy"}}}])
            _, p = self._run({"kubectl get applications.argoproj.io -A -o json": (0, apps, "")})
            self.assertEqual(self._status_of(p, "argocd-apps"), "inconclusive", spec)
            self.assertIn("the revision of odd is unknown", self._verdict_of(p, "argocd-apps"))

    def test_argocd_absent_is_not_applicable(self) -> None:
        _, p = self._run({"kubectl get crd applications.argoproj.io": (1, "", 'customresourcedefinitions "applications.argoproj.io" not found')})
        self.assertEqual(self._status_of(p, "argocd-apps"), "ok")

    def test_argocd_unreadable_is_inconclusive(self) -> None:
        _, p = self._run({"kubectl get applications.argoproj.io -A -o json": (1, "", "Error from server (Forbidden)")})
        self.assertEqual(self._status_of(p, "argocd-apps"), "inconclusive")

    # deployed-versions
    def test_deployed_versions_record_product_and_engine_images_only(self) -> None:
        _, p = self._run()
        self.assertEqual(self._status_of(p, "deployed-versions"), "ok")
        verdict = self._verdict_of(p, "deployed-versions")
        self.assertIn("airm/airm-ui[airm-ui]=amdenterpriseai/airm-ui:2.0.4-rc.1 (sha256:aaaaaaaaaaaa)", verdict)
        self.assertIn("aim-system/aim-engine-controller-manager[manager]=ghcr.io/example/aim-engine:v0.9.1", verdict)
        self.assertNotIn("coredns", verdict)

    def _versions_with(self, pods: list[dict[str, Any]], template: str = "amdenterpriseai/airm-api:2.0.5") -> dict[str, Any]:
        deploys = [_versioned_deploy("airm", "airm-api", "airm", template)]
        _, p = self._run({"kubectl get deploy -A -o json": (0, _jsonlist(deploys), ""),
                          "kubectl get pods -A --field-selector=status.phase=Running -o json": (0, _jsonlist(pods), "")})
        return p

    def test_deployed_versions_unconfirmed_when_a_desired_replica_is_not_serving(self) -> None:
        # The Deployment status says 2/2 rolled out, but one pod is terminating: one serves.
        deploy = _versioned_deploy("airm", "airm-api", "airm", "amdenterpriseai/airm-api:2.0.5",
                                   status=dict(_ROLLED_OUT, replicas=2, updatedReplicas=2, readyReplicas=2, availableReplicas=2))
        deploy["spec"]["replicas"] = 2
        leaving = _serving_pod("airm", "airm-api", "airm", "amdenterpriseai/airm-api:2.0.5", suffix="b")
        leaving["metadata"]["deletionTimestamp"] = "2026-01-01T00:00:00Z"
        _, p = self._run({"kubectl get deploy -A -o json": (0, _jsonlist([deploy]), ""),
                          "kubectl get pods -A --field-selector=status.phase=Running -o json": (0, _jsonlist([
                              _serving_pod("airm", "airm-api", "airm", "amdenterpriseai/airm-api:2.0.5", suffix="a"), leaving]), "")})
        self.assertEqual(self._status_of(p, "deployed-versions"), "inconclusive")
        self.assertIn("airm/airm-api[airm]: 1 Ready pod(s) serve it, expected 2", self._verdict_of(p, "deployed-versions"))

    def test_non_positive_windows_and_thresholds_are_rejected(self) -> None:
        for flag in ("--recent-minutes", "--restart-threshold"):
            for value in ("0", "-5"):
                err = io.StringIO()
                with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as exit_:
                    ec.main([flag, value, "--json"])
                self.assertEqual(exit_.exception.code, 2, f"{flag} {value}")
                # The refusal must be about the value, not an unknown option.
                self.assertIn(f"argument {flag}: must be at least 1", err.getvalue())

    def test_deployed_versions_unconfirmed_while_a_surge_pod_is_still_old(self) -> None:
        # maxSurge: the new pod is updated and Ready, the old one still runs, so status counts two.
        surging = dict(_ROLLED_OUT, replicas=2)
        deploys = [_versioned_deploy("airm", "airm-api", "airm", "amdenterpriseai/airm-api:2.0.5", status=surging)]
        _, p = self._run({"kubectl get deploy -A -o json": (0, _jsonlist(deploys), ""),
                          "kubectl get pods -A --field-selector=status.phase=Running -o json": (0, _jsonlist([
                              _serving_pod("airm", "airm-api", "airm", "amdenterpriseai/airm-api:2.0.4")]), "")})
        self.assertEqual(self._status_of(p, "deployed-versions"), "inconclusive")
        self.assertIn("rollout incomplete", self._verdict_of(p, "deployed-versions"))

    def test_deployed_versions_unconfirmed_when_a_pod_lacks_the_product_container(self) -> None:
        other = _serving_pod("airm", "airm-api", "sidecar", "registry.example.com/proxy:1", suffix="b")
        deploy = _versioned_deploy("airm", "airm-api", "airm", "amdenterpriseai/airm-api:2.0.5",
                                   status=dict(_ROLLED_OUT, replicas=2, updatedReplicas=2, readyReplicas=2, availableReplicas=2))
        deploy["spec"]["replicas"] = 2
        _, p = self._run({"kubectl get deploy -A -o json": (0, _jsonlist([deploy]), ""),
                          "kubectl get pods -A --field-selector=status.phase=Running -o json": (0, _jsonlist([
                              _serving_pod("airm", "airm-api", "airm", "amdenterpriseai/airm-api:2.0.5", suffix="a"), other]), "")})
        self.assertEqual(self._status_of(p, "deployed-versions"), "inconclusive")
        self.assertIn("Ready pod airm-api-b shows 0 'airm' container(s)", self._verdict_of(p, "deployed-versions"))

    def test_deployed_versions_unconfirmed_for_a_selector_with_expressions(self) -> None:
        # Labels alone would also match pods the expressions exclude.
        deploy = _versioned_deploy("airm", "airm-api", "airm", "amdenterpriseai/airm-api:2.0.5")
        deploy["spec"]["selector"]["matchExpressions"] = [{"key": "track", "operator": "NotIn", "values": ["canary"]}]
        _, p = self._run({"kubectl get deploy -A -o json": (0, _jsonlist([deploy]), ""),
                          "kubectl get pods -A --field-selector=status.phase=Running -o json": (0, _jsonlist([
                              _serving_pod("airm", "airm-api", "airm", "amdenterpriseai/airm-api:2.0.5")]), "")})
        self.assertEqual(self._status_of(p, "deployed-versions"), "inconclusive")
        self.assertIn("its pod selector is not plain matchLabels", self._verdict_of(p, "deployed-versions"))

    def test_deployed_versions_unconfirmed_while_rolling_out(self) -> None:
        # The only Ready pod is the old build; the new one is not up yet.
        rolling = dict(_ROLLED_OUT, updatedReplicas=0)
        deploys = [_versioned_deploy("airm", "airm-api", "airm", "amdenterpriseai/airm-api:2.0.5", status=rolling)]
        _, p = self._run({"kubectl get deploy -A -o json": (0, _jsonlist(deploys), ""),
                          "kubectl get pods -A --field-selector=status.phase=Running -o json": (0, _jsonlist([
                              _serving_pod("airm", "airm-api", "airm", "amdenterpriseai/airm-api:2.0.4")]), "")})
        self.assertEqual(self._status_of(p, "deployed-versions"), "inconclusive")
        self.assertIn("airm/airm-api[airm]: rollout incomplete", self._verdict_of(p, "deployed-versions"))

    def test_deployed_versions_record_what_serves_not_the_template(self) -> None:
        # Mid-rollout the template names the new tag while the Ready pod still serves the old one.
        p = self._versions_with([_serving_pod("airm", "airm-api", "airm", "amdenterpriseai/airm-api:2.0.4")])
        self.assertEqual(self._status_of(p, "deployed-versions"), "ok")
        verdict = self._verdict_of(p, "deployed-versions")
        self.assertIn("airm-api:2.0.4 (", verdict)
        self.assertNotIn("2.0.5", verdict)

    def test_deployed_versions_distinct_manifests_sharing_a_digest_prefix_are_two_builds(self) -> None:
        p = self._versions_with([
            _serving_pod("airm", "airm-api", "airm", "amdenterpriseai/airm-api:2.0.4", digest="a" * 12 + "1" * 52, suffix="a"),
            _serving_pod("airm", "airm-api", "airm", "amdenterpriseai/airm-api:2.0.4", digest="a" * 12 + "2" * 52, suffix="b"),
        ])
        self.assertEqual(self._status_of(p, "deployed-versions"), "inconclusive")
        self.assertIn("serve 2 builds", self._verdict_of(p, "deployed-versions"))

    def test_deployed_versions_unconfirmed_without_a_running_digest(self) -> None:
        # No digest, or a value that is not a canonical sha256 digest, names no manifest.
        for image_id in ("", "registry.example.com/airm-api@sha256:not-a-digest",
                         "registry.example.com/airm-api@sha256:" + "a" * 63, "registry.example.com/airm-api@sha256:" + "A" * 64):
            pod = _serving_pod("airm", "airm-api", "airm", "amdenterpriseai/airm-api:2.0.4")
            pod["status"]["containerStatuses"][0]["imageID"] = image_id
            p = self._versions_with([pod])
            self.assertEqual(self._status_of(p, "deployed-versions"), "inconclusive", image_id)
            self.assertIn("exposes no running image digest", self._verdict_of(p, "deployed-versions"))

    def test_deployed_versions_unconfirmed_without_one_serving_build(self) -> None:
        none_ready = self._versions_with([])
        mixed = self._versions_with([
            _serving_pod("airm", "airm-api", "airm", "amdenterpriseai/airm-api:2.0.4", suffix="a"),
            _serving_pod("airm", "airm-api", "airm", "amdenterpriseai/airm-api:2.0.5", digest="b" * 64, suffix="b"),
        ])
        self.assertEqual(self._status_of(none_ready, "deployed-versions"), "inconclusive")
        self.assertIn("no Ready pod serves it", self._verdict_of(none_ready, "deployed-versions"))
        self.assertEqual(self._status_of(mixed, "deployed-versions"), "inconclusive")
        self.assertIn("serve 2 builds", self._verdict_of(mixed, "deployed-versions"))

    def test_deployed_versions_before_install_is_inconclusive(self) -> None:
        _, p = self._run({"kubectl get deploy -A -o json": (0, _jsonlist([]), "")})
        self.assertEqual(self._status_of(p, "deployed-versions"), "inconclusive")

    def test_hf_token_check_runs_only_when_requested(self) -> None:
        orig = ec.check_finetuning_hf_token
        _bind("check_finetuning_hf_token", lambda: ec.CheckResult("finetuning-hf-token", "warn", "no token"))
        try:
            _, without = self._run()
            _, with_flag = self._run(argv=["--require-hf-token"])
        finally:
            _bind("check_finetuning_hf_token", orig)
        self.assertNotIn("finetuning-hf-token", [c["name"] for c in without["checks"]])
        self.assertEqual(self._status_of(with_flag, "finetuning-hf-token"), "warn")
        self.assertEqual(with_flag["overall"], "problems")

    # ---- JSON contract shape ----
    def test_json_contract_shape(self) -> None:
        _, p = self._run()
        self.assertIn("overall", p)
        self.assertIn("checks", p)
        for c in p["checks"]:
            self.assertEqual(set(c.keys()), {"name", "status", "verdict", "recommendation"})
            self.assertIn(c["status"], {"ok", "warn", "inconclusive"})
        self.assertIn(p["overall"], {"ok", "problems", "inconclusive", "unreachable"})


class FinetuningHfTokenTest(unittest.TestCase):
    """finetuning-hf-token: every network and kubectl read is mocked; the token is a fixed dummy."""

    TOKEN = "hf_dummy_token_value"
    GATED = "example/gated-model"

    def test_hf_get_sends_the_supplied_token_in_the_authorization_header(self) -> None:
        seen: list[Any] = []

        class _Response:
            status = 200

            def __enter__(self) -> "_Response":
                return self

            def __exit__(self, *exc: object) -> None:
                return None

            def read(self, _size: int) -> bytes:
                return b"{}"

        class _Opener:
            def open(self, request: Any, timeout: int) -> _Response:
                seen.append(request)
                return _Response()

        orig = ec._NO_REDIRECT_OPENER
        _bind("_NO_REDIRECT_OPENER", _Opener())
        try:
            status, _, error = ec._hf_get("https://huggingface.co/api/whoami-v2", self.TOKEN)
        finally:
            _bind("_NO_REDIRECT_OPENER", orig)
        self.assertEqual((status, error), (200, ""))
        self.assertEqual(seen[0].get_header("Authorization"), f"Bearer {self.TOKEN}")

    MODELS = json.dumps({"data": [
        {"canonicalName": "example/open-model", "hfTokenRequired": False},
        {"canonicalName": GATED, "hfTokenRequired": True},
    ]})

    def _check(self, env_token: str | None = TOKEN, secret: tuple[int, str, str] | None = None,
               hf: dict[str, tuple[int | None, str, str]] | None = None,
               models: tuple[int | None, str, str] = (200, MODELS, "")) -> ec.CheckResult:
        hf_table: dict[str, tuple[int | None, str, str]] = {
            "https://huggingface.co/api/whoami-v2": (200, "{}", ""),
            f"https://huggingface.co/api/models/{self.GATED}": (200, "{}", ""),
            f"https://huggingface.co/api/models/{self.GATED}/auth-check": (200, "{}", ""),
        }
        hf_table.update(hf or {})
        seen: list[tuple[str, str]] = []

        def fake_hf(url: str, token: str) -> tuple[int | None, str, str]:
            seen.append((url, token))
            return hf_table[url]

        orig = (ec.run, ec._hf_get, ec._service_proxy_get, dict(os.environ))
        _bind("run", lambda cmd, timeout=30: secret or (1, "", 'Error from server (NotFound): secrets "e2e-hf-token" not found'))
        _bind("_hf_get", fake_hf)
        _bind("_service_proxy_get", lambda *_args: models)
        ec._RUN_CACHE.clear()
        os.environ.pop("HF_TOKEN", None)
        if env_token is not None:
            os.environ["HF_TOKEN"] = env_token
        try:
            result = ec.check_finetuning_hf_token()
        finally:
            _bind("run", orig[0])
            _bind("_hf_get", orig[1])
            _bind("_service_proxy_get", orig[2])
            os.environ.clear()
            os.environ.update(orig[3])
        self.assertNotIn(self.TOKEN, json.dumps(result.__dict__))
        return result

    def test_public_metadata_does_not_prove_access_when_auth_check_denies(self) -> None:
        result = self._check(hf={f"https://huggingface.co/api/models/{self.GATED}/auth-check": (403, "", "")})
        self.assertEqual(result.status, ec.WARN)
        self.assertIn(f"no access to {self.GATED}", result.verdict)

    def test_malformed_http_response_is_inconclusive_not_a_crash(self) -> None:
        import http.client

        class Opener:
            def open(self, *_args: Any, **_kwargs: Any) -> Any:
                raise http.client.BadStatusLine("garbled")

        orig = ec._NO_REDIRECT_OPENER
        _bind("_NO_REDIRECT_OPENER", Opener())
        try:
            status, _, error = ec._hf_get("https://huggingface.co/api/whoami-v2", self.TOKEN)
        finally:
            _bind("_NO_REDIRECT_OPENER", orig)
        self.assertIsNone(status)
        self.assertNotIn(self.TOKEN, error)

    def test_accepted_token_with_access_to_every_gated_model_is_ok(self) -> None:
        self.assertEqual(self._check().status, "ok")

    def test_missing_token_is_a_problem_naming_no_token(self) -> None:
        result = self._check(env_token=None)
        self.assertEqual(result.status, "warn")
        self.assertEqual(result.verdict, "no token")

    def test_runner_secret_supplies_the_token_when_env_is_unset(self) -> None:
        import base64
        secret = json.dumps({"data": {"token": base64.b64encode(self.TOKEN.encode()).decode()}})
        self.assertEqual(self._check(env_token=None, secret=(0, secret, "")).status, "ok")

    def test_rejected_token_is_a_problem_naming_rejection(self) -> None:
        result = self._check(hf={"https://huggingface.co/api/whoami-v2": (401, "", "")})
        self.assertEqual(result.status, "warn")
        self.assertEqual(result.verdict, "token rejected")

    def test_token_without_access_to_a_gated_model_names_that_model(self) -> None:
        result = self._check(hf={f"https://huggingface.co/api/models/{self.GATED}/auth-check": (403, "", "")})
        self.assertEqual(result.status, "warn")
        self.assertEqual(result.verdict, f"no access to {self.GATED}")

    def test_unreadable_model_list_is_inconclusive_not_ok(self) -> None:
        self.assertEqual(self._check(models=(None, "", "no endpoint")).status, "inconclusive")

    def test_unreachable_hugging_face_is_inconclusive_not_ok(self) -> None:
        result = self._check(hf={"https://huggingface.co/api/whoami-v2": (None, "", "timed out")})
        self.assertEqual(result.status, "inconclusive")

    def test_malformed_model_list_is_inconclusive_not_ok(self) -> None:
        for body in ('{"data": {}}', '{"data": [null]}', '{"data": "x"}', "[]", '{"data": [1, 2]}'):
            with self.subTest(body=body):
                self.assertEqual(self._check(models=(200, body, "")).status, "inconclusive")

    def test_setup_module_with_a_dataclass_loads(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "tooling" / "e2e"
            target.mkdir(parents=True)
            (target / "setup_e2e_prerequisites.py").write_text(
                "from dataclasses import dataclass\n\n@dataclass\nclass Item:\n    name: str = 'x'\n"
            )
            module = ec._load_setup_module(tmp)
            self.assertEqual(module.Item().name, "x")
            self.assertNotIn("setup_e2e_prerequisites", sys.modules)


class E2EPrerequisiteTest(unittest.TestCase):
    """The --e2e-prerequisites checks; every cluster and network read is mocked."""

    LQ = "kubectl get localqueues.kueue.x-k8s.io -n e2e-apiserver-testing"
    AIMS = "kubectl get aimclustermodels.aim.eai.amd.com -A"

    def _call(self, check: Any, *args: Any, run: dict[str, tuple[int, str, str]] | None = None,
              models: tuple[int | None, str, str] | None = None) -> ec.CheckResult:
        table = run or {}

        def fake_run(cmd: list[str], timeout: int = 30) -> tuple[int, str, str]:
            joined = " ".join(cmd)
            for key in sorted(table, key=len, reverse=True):
                if key in joined:
                    return table[key]
            raise AssertionError(f"unhandled command: {joined}")

        orig = (ec.run, ec._service_proxy_get)
        _bind("run", fake_run)
        _bind("_service_proxy_get", lambda *_a: models or (200, json.dumps({"data": []}), ""))
        ec._RUN_CACHE.clear()
        try:
            return check(*args)
        finally:
            _bind("run", orig[0])
            _bind("_service_proxy_get", orig[1])
            ec._RUN_CACHE.clear()

    def test_missing_local_queue_names_the_namespace(self) -> None:
        r = self._call(ec.check_e2e_local_queues, "e2e-apiserver-testing", run={self.LQ: (0, '{"items": []}', "")})
        self.assertEqual(r.status, "warn")
        self.assertIn("e2e-apiserver-testing has no Kueue LocalQueue", r.verdict)

    def test_missing_e2e_namespace_is_a_no_op(self) -> None:
        result = self._call(
            ec.check_e2e_local_queues,
            None,
            run={"kubectl get namespaces": (0, '{"items": []}', "")},
        )
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.verdict, ec._NO_E2E_NAMESPACE)

    def test_present_local_queue_is_ok_and_unreadable_is_inconclusive(self) -> None:
        ok = self._call(ec.check_e2e_local_queues, "e2e-apiserver-testing", run={self.LQ: (0, '{"items": [{"metadata": {"name": "q"}}]}', "")})
        self.assertEqual(ok.status, "ok")
        bad = self._call(ec.check_e2e_local_queues, "e2e-apiserver-testing", run={self.LQ: (1, "", "forbidden")})
        self.assertEqual(bad.status, "inconclusive")

    def test_empty_model_list_is_a_problem(self) -> None:
        self.assertEqual(self._call(ec.check_fine_tuning_models).status, "warn")

    def test_model_list_reports_which_entries_need_a_token(self) -> None:
        body = json.dumps({"data": [{"canonicalName": "a/open", "hfTokenRequired": False}, {"canonicalName": "b/gated", "hfTokenRequired": True}]})
        r = self._call(ec.check_fine_tuning_models, models=(200, body, ""))
        self.assertEqual(r.status, "ok")
        self.assertIn("hfTokenRequired: b/gated", r.verdict)
        self.assertNotIn("a/open", r.verdict)

    def test_unreadable_model_list_is_inconclusive(self) -> None:
        self.assertEqual(self._call(ec.check_fine_tuning_models, models=(None, "", "no endpoint")).status, "inconclusive")

    def _capabilities(self, models: list[dict[str, Any]], *tag_sets: list[str]) -> ec.CheckResult:
        items = [{"metadata": {"name": f"m{i}"}, "status": {"imageMetadata": {"model": {"tags": tags}}}} for i, tags in enumerate(tag_sets)]
        return self._call(ec.check_optional_capability_prerequisites, models=(200, json.dumps({"data": models}), ""),
                          run={self.AIMS: (0, json.dumps({"items": items}), "")})

    def test_lora_recipe_transcription_and_diffusion_aims_present_is_ok(self) -> None:
        r = self._capabilities([{"canonicalName": "x", "trainingType": "lora"}], ["automatic-speech-recognition"], ["text-to-video", "diffusion"])
        self.assertEqual(r.status, "ok")

    def test_missing_lora_recipe_is_named(self) -> None:
        r = self._capabilities([{"canonicalName": "x", "trainingType": "full"}], ["transcription"], ["diffusion"])
        self.assertEqual(r.status, "warn")
        self.assertIn("no LoRA-capable fine-tuning recipe", r.verdict)
        self.assertNotIn("Whisper", r.verdict)
        self.assertNotIn("diffusion", r.verdict)

    def test_missing_transcription_aim_is_named(self) -> None:
        r = self._capabilities([{"canonicalName": "x", "trainingType": "lora"}], ["chat"], ["text-to-video"])
        self.assertEqual(r.status, "warn")
        self.assertIn("no Whisper/speech-to-text AIM", r.verdict)
        self.assertNotIn("LoRA", r.verdict)
        self.assertNotIn("diffusion", r.verdict)

    def test_missing_diffusion_aim_is_named(self) -> None:
        r = self._capabilities([{"canonicalName": "x", "trainingType": "lora"}], ["transcription"], ["chat"])
        self.assertEqual(r.status, "warn")
        self.assertIn("no diffusion-only (text-to-video) AIM", r.verdict)
        self.assertIn("run_capability_tests", r.verdict)
        self.assertNotIn("Whisper", r.verdict)
        self.assertNotIn("LoRA", r.verdict)

    def test_a_diffusion_aim_also_tagged_for_another_capability_does_not_count(self) -> None:
        for other in ("chat", "transcription"):
            r = self._capabilities([{"canonicalName": "x", "trainingType": "lora"}], ["speech-to-text"], ["diffusion", other])
            self.assertEqual(r.status, "warn", other)
            self.assertIn("no diffusion-only (text-to-video) AIM", r.verdict)

    def _sign_in(self, *, config_problems: list[Any] | None = None, grant: list[Any] | None = None, load_error: bool = False) -> ec.CheckResult:
        problem = lambda what: type("P", (), {"what": what, "fix": "fix it"})()
        setup = type("Setup", (), {
            "RUNNER_NAMESPACE": "e2e-test-runner",
            "verify_runner_config": staticmethod(lambda ns: (config_problems or [], {"E2E_USERNAME": "a@example.com"})),
            "verify_credentials": staticmethod(lambda ns: ([], {"E2E_PASSWORD": "dummy-password"})),
            "verify_team_member": staticmethod(lambda config, credentials: [problem(w) for w in (grant or [])]),
        })
        orig = ec._load_setup_module

        def load(_repo: str) -> Any:
            if load_error:
                raise ImportError("boom")
            return setup

        _bind("_load_setup_module", load)
        try:
            return ec.check_team_member_sign_in(".")
        finally:
            _bind("_load_setup_module", orig)

    def test_team_member_that_signs_in_is_ok(self) -> None:
        self.assertEqual(self._sign_in().status, "ok")

    def test_team_member_that_cannot_sign_in_names_the_account_and_never_the_password(self) -> None:
        r = self._sign_in(grant=["the team member account teammember@example.com cannot log in (Keycloak: invalid_grant)"])
        self.assertEqual(r.status, "warn")
        self.assertIn("teammember@example.com cannot log in", r.verdict)
        self.assertNotIn("dummy-password", json.dumps(r.__dict__))

    def test_unloadable_setup_helper_is_inconclusive_not_ok(self) -> None:
        self.assertEqual(self._sign_in(load_error=True).status, "inconclusive")

    def test_flag_adds_the_four_checks_only_when_requested(self) -> None:
        names = ("e2e-local-queues", "fine-tuning-models", "optional-capability-prerequisites", "team-member-sign-in")
        orig = (ec.check_e2e_local_queues, ec.check_fine_tuning_models, ec.check_optional_capability_prerequisites, ec.check_team_member_sign_in)
        ec.check_e2e_local_queues = lambda ns: ec.CheckResult(names[0], "warn", "stub")
        _bind("check_fine_tuning_models", lambda: ec.CheckResult(names[1], "warn", "stub"))
        _bind("check_optional_capability_prerequisites", lambda: ec.CheckResult(names[2], "warn", "stub"))
        _bind("check_team_member_sign_in", lambda repo: ec.CheckResult(names[3], "warn", "stub"))
        try:
            probe = ProbeTest()
            _, without = probe._run()
            _, with_flag = probe._run(argv=["--e2e-prerequisites"])
        finally:
            (ec.check_e2e_local_queues, ec.check_fine_tuning_models, ec.check_optional_capability_prerequisites, ec.check_team_member_sign_in) = orig
        got = [c["name"] for c in without["checks"]]
        self.assertTrue(all(n not in got for n in names))
        self.assertTrue(all(n in [c["name"] for c in with_flag["checks"]] for n in names))

    def test_a_progress_line_from_the_sign_in_helper_does_not_break_the_json_document(self) -> None:
        def chatty(config: Any, credentials: Any) -> list[Any]:
            print("  team member a@example.com authenticates against https://example.com")
            return []

        setup = type("Setup", (), {
            "RUNNER_NAMESPACE": "e2e-test-runner",
            "verify_runner_config": staticmethod(lambda ns: ([], {})),
            "verify_credentials": staticmethod(lambda ns: ([], {})),
            "verify_team_member": staticmethod(chatty),
        })
        orig = (ec._load_setup_module, ec.check_e2e_local_queues, ec.check_fine_tuning_models, ec.check_optional_capability_prerequisites)
        _bind("_load_setup_module", lambda _repo: setup)
        ec.check_e2e_local_queues = lambda ns: ec.CheckResult("e2e-local-queues", "ok", "stub")
        _bind("check_fine_tuning_models", lambda: ec.CheckResult("fine-tuning-models", "ok", "stub"))
        _bind("check_optional_capability_prerequisites", lambda: ec.CheckResult("optional-capability-prerequisites", "ok", "stub"))
        try:
            # ProbeTest._run json-loads the whole of stdout, so a leaked progress line raises here.
            _, payload = ProbeTest()._run(argv=["--e2e-prerequisites"])
        finally:
            (ec._load_setup_module, ec.check_e2e_local_queues, ec.check_fine_tuning_models, ec.check_optional_capability_prerequisites) = orig
        self.assertEqual(self._status_of_name(payload, "team-member-sign-in"), "ok")

    @staticmethod
    def _status_of_name(payload: dict[str, Any], name: str) -> str:
        return next(c["status"] for c in payload["checks"] if c["name"] == name)


if __name__ == "__main__":
    unittest.main(verbosity=2)
