# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Robot Framework library that asks the cluster what the platform's own service identities may do.

Answers come from SubjectAccessReviews rather than impersonation: a review reports only the
authorizer's decision, so the test identity learns what the workbench may do without being able
to act as it.
"""

from __future__ import annotations

import json
import subprocess
from typing import Any

from robot.api import logger
from robot.api.deco import keyword

_KUBECTL_TIMEOUT_SECONDS = 20


def _run_kubectl(args: list[str], stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["kubectl", *args],
            input=stdin,
            capture_output=True,
            text=True,
            timeout=_KUBECTL_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise AssertionError(f"kubectl {' '.join(args)} timed out after {_KUBECTL_TIMEOUT_SECONDS}s") from exc


def _kubectl(args: list[str], stdin: str | None = None) -> str:
    result = _run_kubectl(args, stdin)
    if result.returncode != 0:
        raise AssertionError(f"kubectl {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


def probe_pod(privileged: bool) -> dict[str, Any]:
    """A pod that meets every Pod Security level, or the same pod with a privileged container.

    The ordinary pod has to meet "restricted", the strictest level a project may be set to, or the
    control fails on a correctly secured cluster. The privileged one cannot carry those settings:
    the API rejects a privileged container that also disallows privilege escalation.
    """
    container: dict[str, Any] = {"name": "probe", "image": "registry.k8s.io/pause:3.10"}
    if privileged:
        container["securityContext"] = {"privileged": True}
    else:
        container["securityContext"] = {
            "allowPrivilegeEscalation": False,
            "capabilities": {"drop": ["ALL"]},
            "runAsNonRoot": True,
            "runAsUser": 65535,
            "seccompProfile": {"type": "RuntimeDefault"},
        }
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": "pod-security-probe-privileged" if privileged else "pod-security-probe"},
        "spec": {"containers": [container]},
    }


def _dry_run_pod(namespace: str, privileged: bool) -> subprocess.CompletedProcess[str]:
    # A server-side dry run goes through admission, Pod Security included, and stores nothing.
    return _run_kubectl(
        ["create", "-f", "-", "-n", namespace, "--dry-run=server", "-o", "name"],
        stdin=json.dumps(probe_pod(privileged)),
    )


def access_review(
    account_namespace: str, account: str, verb: str, resource: str, namespace: str = "", group: str = ""
) -> dict[str, Any]:
    """The review asking whether a ServiceAccount may perform one action; no namespace asks cluster-wide.

    A ServiceAccount's token also carries these groups, so a grant to any of them reaches the
    account and has to be part of the question.
    """
    attributes = {"verb": verb, "group": group, "resource": resource}
    if namespace:
        attributes["namespace"] = namespace
    return {
        "apiVersion": "authorization.k8s.io/v1",
        "kind": "SubjectAccessReview",
        "spec": {
            "user": f"system:serviceaccount:{account_namespace}:{account}",
            "groups": ["system:serviceaccounts", f"system:serviceaccounts:{account_namespace}", "system:authenticated"],
            "resourceAttributes": attributes,
        },
    }


def _allowed(account_namespace: str, account: str, verb: str, resource: str, namespace: str, group: str) -> bool:
    review = access_review(account_namespace, account, verb, resource, namespace, group)
    status = json.loads(_kubectl(["create", "-f", "-", "-o", "json"], stdin=json.dumps(review))).get("status") or {}
    # The API server always reports the decision. Without one the review did not happen, and
    # reading that as denied would pass the very checks that assert the workbench is confined.
    if "allowed" not in status:
        raise AssertionError(f"The access review returned no decision: {status}")
    allowed = status["allowed"] is True
    where = f"namespace {namespace}" if namespace else "the whole cluster"
    logger.info(
        f"{account_namespace}/{account} {verb} {group or 'core'}/{resource} in {where}: "
        f"{'allowed' if allowed else 'denied'}{' (' + status['reason'] + ')' if status.get('reason') else ''}"
    )
    return allowed


@keyword("Try Privileged Pod")
def try_privileged_pod(namespace: str) -> dict[str, Any]:
    """Ask the cluster to admit an ordinary pod, then a privileged one, without creating either.

    The ordinary pod is the control: if it is refused too, the privileged refusal says nothing
    about Pod Security.
    """
    plain = _dry_run_pod(namespace, privileged=False)
    privileged = _dry_run_pod(namespace, privileged=True)
    return {
        "namespace": namespace,
        "plain_admitted": plain.returncode == 0,
        "plain_error": plain.stderr.strip(),
        "privileged_admitted": privileged.returncode == 0,
        "privileged_error": privileged.stderr.strip(),
    }


@keyword("Privileged Pod Should Have Been Refused By Pod Security")
def privileged_pod_should_have_been_refused_by_pod_security(attempt: dict[str, Any]) -> None:
    namespace = attempt["namespace"]
    if not attempt["plain_admitted"]:
        raise AssertionError(
            f"An ordinary pod was not admitted in {namespace} either, so nothing was tested: {attempt['plain_error']}"
        )
    if attempt["privileged_admitted"]:
        raise AssertionError(f"A privileged pod was admitted in {namespace}")
    if "PodSecurity" not in attempt["privileged_error"]:
        raise AssertionError(
            f"A privileged pod was refused in {namespace}, but not by Pod Security: {attempt['privileged_error']}"
        )
    logger.info(f"Pod Security refused a privileged pod in {namespace}: {attempt['privileged_error']}")


@keyword("Service Account Of Deployment")
def service_account_of_deployment(namespace: str, deployment: str) -> str:
    """The ServiceAccount a Deployment's pods run as, read from the Deployment rather than assumed."""
    name = _kubectl(
        ["get", "deployment", deployment, "-n", namespace, "-o", "jsonpath={.spec.template.spec.serviceAccountName}"]
    ).strip()
    return name or "default"


@keyword("Service Account Should Be Allowed")
def service_account_should_be_allowed(
    account_namespace: str, account: str, verb: str, resource: str, namespace: str = "", group: str = ""
) -> None:
    if not _allowed(account_namespace, account, verb, resource, namespace, group):
        where = f"namespace {namespace}" if namespace else "the whole cluster"
        raise AssertionError(f"{account} cannot {verb} {group or 'core'}/{resource} in {where}")


@keyword("Service Account Should Not Be Allowed")
def service_account_should_not_be_allowed(
    account_namespace: str, account: str, verb: str, resource: str, namespace: str = "", group: str = ""
) -> None:
    if _allowed(account_namespace, account, verb, resource, namespace, group):
        where = f"namespace {namespace}" if namespace else "the whole cluster"
        raise AssertionError(f"{account} can {verb} {group or 'core'}/{resource} in {where}")
