# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Tests for the access reviews the cluster-access suite asks about the workbench's identity."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent / "libraries"))

import WorkbenchAccess
from WorkbenchAccess import (
    access_review,
    privileged_pod_should_have_been_refused_by_pod_security,
    service_account_of_deployment,
    service_account_should_be_allowed,
    service_account_should_not_be_allowed,
    try_privileged_pod,
)


def _answering(allowed: bool, calls: list[tuple[list[str], str | None]]) -> Callable[[list[str], str | None], str]:
    def fake_kubectl(args: list[str], stdin: str | None = None) -> str:
        calls.append((args, stdin))
        return json.dumps({"status": {"allowed": allowed}})

    return fake_kubectl


def test_a_review_asks_as_the_account_and_every_group_its_token_carries() -> None:
    review = access_review("aiwb", "aiwb", "get", "secrets", namespace="kube-system")

    assert review["kind"] == "SubjectAccessReview"
    assert review["spec"]["user"] == "system:serviceaccount:aiwb:aiwb"
    assert set(review["spec"]["groups"]) == {
        "system:serviceaccounts",
        "system:serviceaccounts:aiwb",
        "system:authenticated",
    }
    assert review["spec"]["resourceAttributes"] == {
        "verb": "get",
        "group": "",
        "resource": "secrets",
        "namespace": "kube-system",
    }


def test_a_review_without_a_namespace_asks_about_the_whole_cluster() -> None:
    review = access_review("aiwb", "aiwb", "create", "clusterrolebindings", group="rbac.authorization.k8s.io")

    assert "namespace" not in review["spec"]["resourceAttributes"]


def test_the_review_is_sent_on_stdin_and_never_as_the_account(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[list[str], str | None]] = []
    monkeypatch.setattr(WorkbenchAccess, "_kubectl", _answering(False, calls))

    service_account_should_not_be_allowed("aiwb", "aiwb", "list", "pods", namespace="kube-system")

    ((args, stdin),) = calls
    assert args == ["create", "-f", "-", "-o", "json"]
    assert not any(arg.startswith("--as") for arg in args)
    attributes = json.loads(stdin or "")["spec"]["resourceAttributes"]
    assert attributes["resource"] == "pods"
    assert attributes["namespace"] == "kube-system"
    assert attributes["group"] == ""


def test_a_review_keeps_its_namespace_and_group_apart(monkeypatch: pytest.MonkeyPatch) -> None:
    """A namespaced question has to name that namespace, and the API group must not take its place."""
    calls: list[tuple[list[str], str | None]] = []
    monkeypatch.setattr(WorkbenchAccess, "_kubectl", _answering(False, calls))

    service_account_should_not_be_allowed("aiwb", "aiwb", "create", "deployments", "project-a", "apps")

    ((_, stdin),) = calls
    attributes = json.loads(stdin or "")["spec"]["resourceAttributes"]
    assert attributes["namespace"] == "project-a"
    assert attributes["group"] == "apps"
    assert attributes["verb"] == "create"
    assert attributes["resource"] == "deployments"


def test_an_allowed_action_fails_the_denial_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(WorkbenchAccess, "_kubectl", _answering(True, []))

    with pytest.raises(AssertionError, match="aiwb can create apps/deployments in namespace kube-system"):
        service_account_should_not_be_allowed("aiwb", "aiwb", "create", "deployments", "kube-system", "apps")


def test_a_denied_action_fails_the_permission_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(WorkbenchAccess, "_kubectl", _answering(False, []))

    with pytest.raises(AssertionError, match="aiwb cannot get core/secrets in namespace project-a"):
        service_account_should_be_allowed("aiwb", "aiwb", "get", "secrets", "project-a")


def test_an_answer_without_a_decision_fails_rather_than_passing_as_denied(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(WorkbenchAccess, "_kubectl", lambda args, stdin=None: "{}")

    with pytest.raises(AssertionError, match="no decision"):
        service_account_should_not_be_allowed("aiwb", "aiwb", "get", "secrets", "kube-system")


def test_a_kubectl_failure_is_reported_with_what_kubectl_said(monkeypatch: pytest.MonkeyPatch) -> None:
    """A missing grant for creating reviews must surface as that error, not as a denied action."""

    def refused(args: list[str], stdin: str | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            ["kubectl", *args], 1, stdout="", stderr="error: subjectaccessreviews.authorization.k8s.io is forbidden\n"
        )

    monkeypatch.setattr(WorkbenchAccess, "_run_kubectl", refused)

    with pytest.raises(AssertionError, match="failed: error: subjectaccessreviews.authorization.k8s.io is forbidden"):
        service_account_should_not_be_allowed("aiwb", "aiwb", "get", "secrets", "kube-system")


def test_a_kubectl_that_times_out_fails_instead_of_passing_as_denied(monkeypatch: pytest.MonkeyPatch) -> None:
    def hang(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd="kubectl", timeout=WorkbenchAccess._KUBECTL_TIMEOUT_SECONDS)

    monkeypatch.setattr(WorkbenchAccess.subprocess, "run", hang)

    with pytest.raises(AssertionError, match="timed out after 20s"):
        service_account_should_not_be_allowed("aiwb", "aiwb", "get", "secrets", "kube-system")


class _RecordingLogger:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def info(self, message: str) -> None:
        self.messages.append(message)


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ({"allowed": False, "reason": "RBAC: no rule grants it"}, "denied (RBAC: no rule grants it)"),
        ({"allowed": True}, "allowed"),
    ],
    ids=["with-a-reason", "without-a-reason"],
)
def test_the_decision_and_the_authorizers_reason_are_logged(
    monkeypatch: pytest.MonkeyPatch, status: dict[str, object], expected: str
) -> None:
    recorded = _RecordingLogger()
    monkeypatch.setattr(WorkbenchAccess, "logger", recorded)
    monkeypatch.setattr(WorkbenchAccess, "_kubectl", lambda args, stdin=None: json.dumps({"status": status}))

    WorkbenchAccess._allowed("aiwb", "aiwb", "get", "secrets", "project-a", "")

    (message,) = recorded.messages
    assert message.endswith(f"in namespace project-a: {expected}")


_DEPLOYMENT_ACCOUNT_ARGS = [
    "get",
    "deployment",
    "aiwb-api",
    "-n",
    "aiwb",
    "-o",
    "jsonpath={.spec.template.spec.serviceAccountName}",
]


def _kubectl_answering(monkeypatch: pytest.MonkeyPatch, output: str) -> list[list[str]]:
    """Stub kubectl with a fixed answer and return the argument lists it was called with."""
    calls: list[list[str]] = []

    def fake_kubectl(args: list[str], stdin: str | None = None) -> str:
        calls.append(args)
        return output

    monkeypatch.setattr(WorkbenchAccess, "_kubectl", fake_kubectl)
    return calls


def test_the_account_comes_from_the_deployment(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _kubectl_answering(monkeypatch, "workbench-api\n")

    assert service_account_of_deployment("aiwb", "aiwb-api") == "workbench-api"
    # A wrong path or a swapped namespace would fall through to "default" and make every
    # "cannot" check pass for the wrong account.
    assert calls == [_DEPLOYMENT_ACCOUNT_ARGS]


def test_a_deployment_without_an_account_runs_as_default(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _kubectl_answering(monkeypatch, "")

    assert service_account_of_deployment("aiwb", "aiwb-api") == "default"
    assert calls == [_DEPLOYMENT_ACCOUNT_ARGS]


def _admission(
    plain: tuple[int, str], privileged: tuple[int, str]
) -> tuple[
    Callable[[list[str], str | None], subprocess.CompletedProcess[str]],
    list[tuple[list[str], str | None]],
]:
    calls: list[tuple[list[str], str | None]] = []

    def fake_run(args: list[str], stdin: str | None = None) -> subprocess.CompletedProcess[str]:
        calls.append((args, stdin))
        code, stderr = privileged if json.loads(stdin or "{}")["metadata"]["name"].endswith("privileged") else plain
        return subprocess.CompletedProcess(["kubectl", *args], code, stdout="", stderr=stderr)

    return fake_run, calls


def test_the_control_pod_meets_the_restricted_level() -> None:
    """Otherwise the control is refused too wherever a project is set to restricted."""
    context = WorkbenchAccess.probe_pod(privileged=False)["spec"]["containers"][0]["securityContext"]

    assert context["allowPrivilegeEscalation"] is False
    assert context["capabilities"]["drop"] == ["ALL"]
    assert context["runAsNonRoot"] is True
    assert context["seccompProfile"]["type"] == "RuntimeDefault"


def test_the_privileged_probe_does_not_also_disallow_escalation() -> None:
    """The API rejects that combination as invalid, which would test nothing about Pod Security."""
    context = WorkbenchAccess.probe_pod(privileged=True)["spec"]["containers"][0]["securityContext"]

    assert context == {"privileged": True}


def test_the_pods_are_only_ever_dry_run(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_run, calls = _admission((0, ""), (1, 'violates PodSecurity "baseline:latest"'))
    monkeypatch.setattr(WorkbenchAccess, "_run_kubectl", fake_run)

    try_privileged_pod("project-a")

    assert len(calls) == 2
    assert all("--dry-run=server" in args for args, _ in calls)
    assert all(args[args.index("-n") + 1] == "project-a" for args, _ in calls)


def test_a_pod_security_refusal_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_run, _ = _admission((0, ""), (1, 'pods is forbidden: violates PodSecurity "baseline:latest": privileged'))
    monkeypatch.setattr(WorkbenchAccess, "_run_kubectl", fake_run)

    privileged_pod_should_have_been_refused_by_pod_security(try_privileged_pod("project-a"))


@pytest.mark.parametrize(
    ("plain", "privileged", "reason"),
    [
        ((0, ""), (0, ""), "was admitted"),
        ((1, "forbidden"), (1, "forbidden"), "nothing was tested"),
        ((0, ""), (1, 'pods "x" is forbidden: User cannot create pods'), "not by Pod Security"),
    ],
    ids=["admitted", "control-refused", "refused-for-another-reason"],
)
def test_anything_but_a_pod_security_refusal_fails(
    monkeypatch: pytest.MonkeyPatch, plain: tuple[int, str], privileged: tuple[int, str], reason: str
) -> None:
    fake_run, _ = _admission(plain, privileged)
    monkeypatch.setattr(WorkbenchAccess, "_run_kubectl", fake_run)

    with pytest.raises(AssertionError, match=reason):
        privileged_pod_should_have_been_refused_by_pod_security(try_privileged_pod("project-a"))
