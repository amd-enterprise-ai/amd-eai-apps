# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""A workload chart is applied with AIWB's credentials, so it may only create its own workload."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
import yaml

from api_common.exceptions import InconsistentStateException
from app.workloads.enums import WorkloadType
from app.workloads.models import Workload
from app.workloads.utils import apply_manifest, ensure_workload_manifest_allowed, get_dynamic_client

NAMESPACE = "project-a"

# The shape the fine-tuning chart renders when it applies its own AIMModel.
FINETUNING_MANIFEST = """
apiVersion: v1
kind: ServiceAccount
metadata:
  name: ft-sa
---
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata:
  name: ft-role
rules:
- apiGroups: ["aim.eai.amd.com"]
  resources: ["aimmodels"]
  verbs: ["create", "get", "list", "patch", "update"]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata:
  name: ft-rolebinding
roleRef:
  apiGroup: rbac.authorization.k8s.io
  kind: Role
  name: ft-role
subjects:
- kind: ServiceAccount
  name: ft-sa
---
apiVersion: v1
kind: ConfigMap
metadata:
  name: ft-config
data:
  config.yaml: "hostNetwork: true"
---
apiVersion: batch/v1
kind: Job
metadata:
  name: ft-job
spec:
  template:
    spec:
      serviceAccountName: ft-sa
      containers:
      - name: trainer
        image: example.com/trainer:latest
        securityContext:
          capabilities:
            add: ["SYS_PTRACE"]
---
apiVersion: kaiwo.silogen.ai/v1alpha1
kind: KaiwoJob
metadata:
  name: ft-kaiwojob
spec:
  job:
    spec:
      template:
        spec:
          containers:
          - name: trainer
            image: example.com/trainer:latest
"""

# The documents every workspace chart renders. A claim is separate: the project role can create
# one only when blueprints are enabled, so it is not part of the shape a default install accepts.
WORKSPACE_MANIFEST = """
apiVersion: apps/v1
kind: Deployment
metadata:
  name: ws
spec:
  template:
    spec:
      containers:
      - name: ide
        image: example.com/ide:latest
---
apiVersion: v1
kind: Service
metadata:
  name: ws
---
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: ws
---
apiVersion: gateway.networking.k8s.io/v1
kind: HTTPRoute
metadata:
  name: ws
"""

WORKSPACE_CLAIM = {"apiVersion": "v1", "kind": "PersistentVolumeClaim", "metadata": {"name": "ws-data"}}


def _docs(manifest: str) -> list[dict[str, Any]]:
    return [doc for doc in yaml.safe_load_all(manifest) if doc]


def _pod(spec: dict[str, Any]) -> dict[str, Any]:
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "web"},
        "spec": {"template": {"spec": {"containers": [{"name": "c", "image": "example.com/c"}], **spec}}},
    }


def _binding(role_ref_kind: str = "Role", subjects: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "apiVersion": "rbac.authorization.k8s.io/v1",
        "kind": "RoleBinding",
        "metadata": {"name": "rb"},
        "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": role_ref_kind, "name": "r"},
        "subjects": subjects if subjects is not None else [{"kind": "ServiceAccount", "name": "sa"}],
    }


@pytest.mark.parametrize("manifest", [FINETUNING_MANIFEST, WORKSPACE_MANIFEST], ids=["finetuning", "workspace"])
def test_the_shipped_chart_shapes_are_allowed(manifest: str) -> None:
    ensure_workload_manifest_allowed(_docs(manifest), NAMESPACE)


@pytest.mark.parametrize(
    "doc",
    [
        {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "s"}},
        {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "n"}},
        {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "ClusterRoleBinding", "metadata": {"name": "c"}},
        {"apiVersion": "external-secrets.io/v1beta1", "kind": "ExternalSecret", "metadata": {"name": "e"}},
        {"apiVersion": "aim.eai.amd.com/v1alpha2", "kind": "AIMService", "metadata": {"name": "a"}},
    ],
    ids=lambda doc: doc["kind"],
)
def test_a_kind_outside_the_workload_set_is_refused(doc: dict[str, Any]) -> None:
    with pytest.raises(InconsistentStateException, match="kind that is not allowed"):
        ensure_workload_manifest_allowed([doc], NAMESPACE)


@pytest.mark.parametrize(
    "doc",
    [
        {"apiVersion": "foo.io/v1", "kind": "Deployment", "metadata": {"name": "d"}},
        {"apiVersion": "foo.io/v1", "kind": "Role", "metadata": {"name": "r"}},
    ],
    ids=["deployment", "role"],
)
def test_the_same_kind_from_another_group_is_refused(doc: dict[str, Any]) -> None:
    """The allowlist key is the group and the kind, so a lookalike from elsewhere is refused."""
    with pytest.raises(InconsistentStateException, match="kind that is not allowed"):
        ensure_workload_manifest_allowed([doc], NAMESPACE)


@pytest.mark.parametrize(
    ("doc", "violation"),
    [
        (_pod({"hostNetwork": True}), "hostNetwork"),
        (_pod({"hostPID": True}), "hostPID"),
        (_pod({"hostIPC": True}), "hostIPC"),
        (_pod({"volumes": [{"name": "root", "hostPath": {"path": "/"}}]}), "hostPath"),
        (
            _pod(
                {"initContainers": [{"name": "i", "image": "example.com/i", "securityContext": {"privileged": True}}]}
            ),
            "privileged",
        ),
        (
            {
                "apiVersion": "batch/v1",
                "kind": "CronJob",
                "metadata": {"name": "cron"},
                "spec": {"jobTemplate": {"spec": {"template": {"spec": {"hostNetwork": True}}}}},
            },
            "hostNetwork",
        ),
        (
            {
                "apiVersion": "kaiwo.silogen.ai/v1alpha1",
                "kind": "KaiwoService",
                "metadata": {"name": "k"},
                "spec": {"deployment": {"spec": {"template": {"spec": {"hostPID": True}}}}},
            },
            "hostPID",
        ),
    ],
    ids=["hostNetwork", "hostPID", "hostIPC", "hostPath", "privileged", "cronjob", "kaiwo"],
)
def test_host_access_anywhere_in_a_pod_is_refused(doc: dict[str, Any], violation: str) -> None:
    with pytest.raises(InconsistentStateException, match="host access") as raised:
        ensure_workload_manifest_allowed([doc], NAMESPACE)
    assert violation in raised.value.detail


@pytest.mark.parametrize(
    ("doc", "violation"),
    [
        (_binding(role_ref_kind="ClusterRole"), "instead of a Role"),
        (_binding(subjects=[{"kind": "User", "name": "someone@example.com"}]), "binds User"),
        (_binding(subjects=[{"kind": "Group", "name": "system:authenticated"}]), "binds Group"),
        (
            _binding(subjects=[{"kind": "ServiceAccount", "name": "default", "namespace": "kube-system"}]),
            "from namespace 'kube-system'",
        ),
        (
            _binding(
                subjects=[
                    {"kind": "ServiceAccount", "name": "sa", "namespace": NAMESPACE},
                    {"kind": "User", "name": "someone@example.com"},
                ]
            ),
            "binds User",
        ),
    ],
    ids=["cluster-role", "user", "group", "foreign-service-account", "allowed-then-foreign"],
)
def test_a_binding_beyond_the_projects_service_accounts_is_refused(doc: dict[str, Any], violation: str) -> None:
    with pytest.raises(InconsistentStateException, match="grants access") as raised:
        ensure_workload_manifest_allowed([doc], NAMESPACE)
    assert violation in raised.value.detail


@pytest.mark.parametrize(
    "spec",
    [
        {"hostNetwork": False},
        {"hostPID": False},
        {"securityContext": {"privileged": False}},
        {"hostNetwork": "true"},
    ],
    ids=["hostNetwork-false", "hostPID-false", "privileged-false", "string-true"],
)
def test_a_pod_that_does_not_request_host_access_is_allowed(spec: dict[str, Any]) -> None:
    """Only a boolean true counts, so an unset field or a string stays allowed."""
    ensure_workload_manifest_allowed([_pod(spec)], NAMESPACE)


def test_a_binding_naming_the_project_namespace_explicitly_is_allowed() -> None:
    doc = _binding(subjects=[{"kind": "ServiceAccount", "name": "sa", "namespace": NAMESPACE}])
    ensure_workload_manifest_allowed([doc], NAMESPACE)


def test_a_claim_is_refused_when_the_install_cannot_create_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """A default install has no PVC create grant, so the claim is refused before anything is created."""
    monkeypatch.setattr("app.workloads.utils.BLUEPRINTS_EXPERIMENTAL_ENABLED", False)
    with pytest.raises(InconsistentStateException, match="kind that is not allowed"):
        ensure_workload_manifest_allowed([WORKSPACE_CLAIM], NAMESPACE)


def test_a_claim_is_allowed_when_blueprints_are_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    """Blueprints are what render the create grant, so the same claim is then part of an allowed chart."""
    monkeypatch.setattr("app.workloads.utils.BLUEPRINTS_EXPERIMENTAL_ENABLED", True)
    ensure_workload_manifest_allowed([WORKSPACE_CLAIM], NAMESPACE)


@pytest.mark.parametrize(
    ("doc", "detail"),
    [
        ({"apiVersion": ["v1"], "kind": "ConfigMap"}, "apiVersion must be a string"),
        ({"apiVersion": "v1", "kind": ["ConfigMap"]}, "kind must be a string"),
        ({"apiVersion": "v1", "kind": "ConfigMap", "metadata": ["not-an-object"]}, "metadata must be an object"),
        (
            {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "RoleBinding", "roleRef": ["Role"]},
            "roleRef must be an object",
        ),
        (
            {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "RoleBinding", "subjects": {"kind": "User"}},
            "subjects must be a list",
        ),
        (
            {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "RoleBinding", "subjects": ["sa"]},
            "each subject must be an object",
        ),
    ],
    ids=["apiVersion", "kind", "metadata", "roleRef", "subjects", "subject"],
)
def test_a_document_that_is_not_a_resource_is_refused(doc: dict[str, Any], detail: str) -> None:
    """A field of the wrong type is a refusal, so it does not surface as an unhandled error."""
    with pytest.raises(InconsistentStateException, match="not a valid resource") as raised:
        ensure_workload_manifest_allowed([doc], NAMESPACE)
    assert detail in raised.value.detail


def test_a_service_account_with_an_empty_namespace_is_the_projects_own() -> None:
    """An empty namespace means the subject is in the binding's own namespace, the project."""
    doc = _binding(subjects=[{"kind": "ServiceAccount", "name": "sa", "namespace": ""}])
    ensure_workload_manifest_allowed([doc], NAMESPACE)


@pytest.mark.asyncio
async def test_a_refused_manifest_creates_nothing() -> None:
    """The refused resource comes last, so a per-document check would already have created the rest."""
    manifest = WORKSPACE_MANIFEST + "---\napiVersion: v1\nkind: Secret\nmetadata:\n  name: stolen\n"
    workload = MagicMock(spec=Workload)
    workload.id = uuid4()
    workload.chart_id = uuid4()
    workload.type = WorkloadType.WORKSPACE
    workload.display_name = "ws"
    workload.dataset_id = None
    api_resource = MagicMock(namespaced=True, create=MagicMock())
    dyn_client = MagicMock()
    dyn_client.resources.get.return_value = api_resource

    with (
        patch("app.workloads.utils.get_dynamic_client", spec=get_dynamic_client, return_value=dyn_client),
        pytest.raises(InconsistentStateException),
    ):
        await apply_manifest(AsyncMock(), manifest, workload, NAMESPACE, "user@example.com")

    api_resource.create.assert_not_called()
