# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Primitives for putting a dependency out of reach and observing how a workload copes.

Two groups of keywords:

* **Reachability** — a Service is cut off by narrowing its selector to a label no pod
  carries, which makes the EndpointSlice controller reconcile it down to no endpoints while
  the backing pods keep running. Putting the original selector back restores service within
  about a second. Two alternatives were rejected: scaling the dependency down restarts it, so
  coming back would take longer than the startup window this exists to test; and *removing*
  the selector outright leaves the controller no longer managing the Service at all, so its
  existing EndpointSlices are orphaned with their addresses intact and traffic keeps flowing.
* **Pod lifecycle** — the observations needed to tell "recovered in process" from
  "was killed and came back": which pod replaced which, whether its container is up but not
  yet serving, and how many times the kubelet has restarted it.

Nothing here waits or retries. Callers poll with ``Wait Until Keyword Succeeds`` so a
timeout is reported by Robot with the usual diagnostics instead of inside a Python loop.
"""

import json
import subprocess
from typing import Any

from robot.api import logger
from robot.api.deco import keyword

_KUBECTL_TIMEOUT_SECONDS = 30

# Added to a Service's selector to take it out of reach. No pod carries it, and its presence
# on a Service is therefore the signature of an outage an earlier run never undid.
_OUTAGE_LABEL = "e2e.silogen.ai/dependency-outage"


def _kubectl(*args: str) -> str:
    """Run kubectl and return stdout, raising with kubectl's own stderr on failure."""
    result = subprocess.run(
        ["kubectl", *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=_KUBECTL_TIMEOUT_SECONDS,
    )
    if result.returncode != 0:
        raise AssertionError(f"kubectl {' '.join(args)} failed (rc={result.returncode}): {result.stderr.strip()}")
    return result.stdout


def _deployment(name: str, namespace: str) -> dict[str, Any]:
    return json.loads(_kubectl("get", "deployment", name, "-n", namespace, "-o", "json"))


def _label_selector(deployment: dict[str, Any]) -> str:
    match_labels = deployment["spec"]["selector"]["matchLabels"]
    return ",".join(f"{key}={value}" for key, value in match_labels.items())


def _pod(pod_name: str, namespace: str) -> dict[str, Any]:
    return json.loads(_kubectl("get", "pod", pod_name, "-n", namespace, "-o", "json"))


def _container_status(pod: dict[str, Any], container: str | None) -> dict[str, Any]:
    statuses = pod.get("status", {}).get("containerStatuses") or []
    if not statuses:
        raise AssertionError(f"Pod {pod['metadata']['name']} reports no container statuses yet")
    if not container:
        return statuses[0]
    for status in statuses:
        if status["name"] == container:
            return status
    named = ", ".join(status["name"] for status in statuses) or "none"
    raise AssertionError(f"Pod {pod['metadata']['name']} has no container named {container} (has: {named})")


@keyword("Service routing rule")
def service_routing_rule(service_name: str, namespace: str) -> dict[str, str]:
    """Return the Service's pod selector, so a caller can narrow it and put it back exactly.

    A Service still carrying the outage marker is **repaired**, not refused. The marker is the
    only key the cut adds, so removing it reconstructs the original selector exactly — and a
    run that can reconstruct it should, because the alternative leaves the dependency
    unreachable for the whole cluster until a person notices.

    That state is reachable without anyone making a mistake: the teardown runs in the Robot
    process, so a runner pod killed between the cut and the restore never executes it. Refusing
    there would be the tidier-looking behaviour and the worse one — it reports the damage and
    then declines to undo it, while holding everything needed to undo it.
    """
    service = json.loads(_kubectl("get", "service", service_name, "-n", namespace, "-o", "json"))
    selector = service["spec"].get("selector")
    if not selector:
        raise AssertionError(f"Service {service_name} in {namespace} has no selector to narrow")
    if _OUTAGE_LABEL in selector:
        selector = {key: value for key, value in selector.items() if key != _OUTAGE_LABEL}
        if not selector:
            raise AssertionError(
                f"Service {service_name} in {namespace} carries only the {_OUTAGE_LABEL} marker, "
                "so its original selector cannot be reconstructed; restore it by hand"
            )
        logger.warn(
            f"Service {service_name} in {namespace} was left cut off by an interrupted run; "
            f"dropping {_OUTAGE_LABEL} and continuing with the recovered selector"
        )
        restore_service(service_name, namespace, selector)
    return selector


@keyword("Cut off service")
def cut_off_service(service_name: str, namespace: str, selector: dict[str, str]) -> None:
    """Make the Service route to nothing by adding a label no pod carries to its selector.

    ``selector`` is the Service's current selector, which is narrowed rather than replaced so
    the Service still selects the same workload — it simply matches none of it.

    Needs the `patch` verb on services in ``namespace``; without it this fails with the API
    server's own RBAC message rather than a misleading downstream timeout.
    """
    unreachable = dict(selector) | {_OUTAGE_LABEL: "true"}
    _kubectl(
        "patch",
        "service",
        service_name,
        "-n",
        namespace,
        "--type=json",
        "-p",
        json.dumps([{"op": "replace", "path": "/spec/selector", "value": unreachable}]),
    )


@keyword("Restore service")
def restore_service(service_name: str, namespace: str, selector: dict[str, str]) -> None:
    """Put the Service's original selector back. Idempotent, so the recovery step and the
    teardown can both run it."""
    _kubectl(
        "patch",
        "service",
        service_name,
        "-n",
        namespace,
        "--type=json",
        "-p",
        json.dumps([{"op": "replace", "path": "/spec/selector", "value": dict(selector)}]),
    )


def _endpoint_addresses(service_name: str, namespace: str) -> list[str]:
    slices = json.loads(
        _kubectl(
            "get",
            "endpointslices",
            "-n",
            namespace,
            "-l",
            f"kubernetes.io/service-name={service_name}",
            "-o",
            "json",
        )
    )
    return [
        address
        for slice_ in slices["items"]
        for endpoint in slice_.get("endpoints") or []
        for address in endpoint.get("addresses") or []
    ]


@keyword("Service should be unreachable")
def service_should_be_unreachable(service_name: str, namespace: str) -> None:
    """Fail unless the Service currently routes to nothing."""
    addresses = _endpoint_addresses(service_name, namespace)
    if addresses:
        raise AssertionError(f"Service {service_name} still routes to {', '.join(addresses)}")


@keyword("Service should be reachable again")
def service_should_be_reachable_again(service_name: str, namespace: str) -> None:
    """Fail unless the Service routes to at least one backend again."""
    if not _endpoint_addresses(service_name, namespace):
        raise AssertionError(f"Service {service_name} in {namespace} still routes to nothing")


@keyword("Service should route to pod")
def service_should_route_to_pod(service_name: str, namespace: str, pod_name: str) -> None:
    """Fail unless the Service has a ready, non-terminating endpoint for the named Pod."""
    slices = json.loads(
        _kubectl(
            "get",
            "endpointslices",
            "-n",
            namespace,
            "-l",
            f"kubernetes.io/service-name={service_name}",
            "-o",
            "json",
        )
    )
    for slice_ in slices["items"]:
        for endpoint in slice_.get("endpoints") or []:
            conditions = endpoint.get("conditions") or {}
            target_ref = endpoint.get("targetRef") or {}
            if (
                target_ref.get("name") == pod_name
                and conditions.get("ready") is True
                and conditions.get("terminating") is not True
            ):
                return
    raise AssertionError(f"Service {service_name} in {namespace} does not route to ready pod {pod_name}")


@keyword("Deployment readiness probe should tolerate")
def deployment_readiness_probe_should_tolerate(
    deployment_name: str, namespace: str, container: str, timeout_seconds: int, failure_threshold: int
) -> None:
    """Fail unless the container's live readiness probe allows at least the given timeout and failures.

    Reads the probe the cluster is running, so it fails on a cluster still serving a chart whose
    probe drops a loaded pod from its Service, which no pod-status check can show.
    """
    containers = _deployment(deployment_name, namespace)["spec"]["template"]["spec"]["containers"]
    probe = next((c.get("readinessProbe") or {} for c in containers if c["name"] == container), None)
    if probe is None:
        raise AssertionError(f"Deployment {deployment_name} in {namespace} has no container named {container}")
    actual_timeout = probe.get("timeoutSeconds", 1)
    actual_failures = probe.get("failureThreshold", 3)
    if actual_timeout < timeout_seconds or actual_failures < failure_threshold:
        raise AssertionError(
            f"Readiness probe of {container} in {deployment_name} allows {actual_timeout} s and "
            f"{actual_failures} failures, below the required {timeout_seconds} s and {failure_threshold}"
        )


@keyword("Pod names for deployment")
def pod_names_for_deployment(deployment_name: str, namespace: str) -> list[str]:
    """Return the names of every Pod currently matching the Deployment's selector."""
    selector = _label_selector(_deployment(deployment_name, namespace))
    listing = json.loads(_kubectl("get", "pods", "-n", namespace, "-l", selector, "-o", "json"))
    return [pod["metadata"]["name"] for pod in listing["items"]]


@keyword("Delete pods for deployment")
def delete_pods_for_deployment(deployment_name: str, namespace: str) -> None:
    """Delete every Pod of the Deployment, by name, so the ReplicaSet recreates them.

    Two deliberate choices, both about staying inside the narrowest grant that works:

    `kubectl rollout restart` is avoided because it patches the Deployment, which would need
    a write verb on the workload and would leave its pod template rewritten after the test.

    The pods are named individually rather than passed as a label selector. Not because a
    selector would need a wider grant — `kubectl delete -l` resolves the selector client-side
    and issues one ordinary DELETE per object, so `delete` covers it and `deletecollection`
    never enters into it. The reason is narrower: the pods are already listed on the line
    above, so naming them costs nothing and makes the requests this keyword sends independent
    of how kubectl chooses to expand a selector, which is a client-side detail that no test
    here can observe.
    """
    for pod_name in pod_names_for_deployment(deployment_name, namespace):
        _kubectl("delete", "pod", pod_name, "-n", namespace, "--wait=false")


@keyword("Replacement pod name")
def replacement_pod_name(deployment_name: str, namespace: str, previous_pod_names: list[str]) -> str:
    """Return the one Pod of the Deployment that is not in ``previous_pod_names``.

    Does **not** wait for the old Pod to finish terminating — the two can coexist, and a
    terminating pod is irrelevant to what the caller needs. It fails only while *no* new pod
    has appeared, or while more than one has, so a polling caller ends up with exactly one
    replacement and every later assertion names it. Naming it matters: restart counts belong
    to a pod, and asserting on "the current pod" would silently move to a fresh pod with a
    fresh count of zero — the very failure being tested for.
    """
    current = pod_names_for_deployment(deployment_name, namespace)
    replacements = [name for name in current if name not in previous_pod_names]
    if len(replacements) != 1:
        raise AssertionError(
            f"Expected exactly one replacement pod for {deployment_name}; "
            f"current={current or 'none'}, previous={list(previous_pod_names) or 'none'}"
        )
    return replacements[0]


@keyword("Pod container should be running but not serving")
def pod_container_should_be_running_but_not_serving(pod_name: str, namespace: str, container: str = "") -> None:
    """Fail unless the container process is up and still failing its readiness check.

    Necessary but **far from sufficient** as evidence that the application is waiting on a
    dependency: the kubelet reports `running` the moment the container command starts, long
    before the interpreter has imported the app, let alone contacted anything. Pair it with
    `Pod log should report` against the application's own retry message, which is the first
    point at which an attempt is known to have been made and to have failed.
    """
    status = _container_status(_pod(pod_name, namespace), container)
    if "running" not in status.get("state", {}):
        raise AssertionError(f"Container {status['name']} in {pod_name} is not running yet: {status.get('state')}")
    if status.get("ready"):
        raise AssertionError(f"Container {status['name']} in {pod_name} is already serving")


@keyword("Pod container should be serving")
def pod_container_should_be_serving(pod_name: str, namespace: str, container: str = "") -> None:
    """Fail unless the container is passing its readiness check."""
    status = _container_status(_pod(pod_name, namespace), container)
    if not status.get("ready"):
        raise AssertionError(f"Container {status['name']} in {pod_name} is not serving: {status.get('state')}")


@keyword("Pod container restart count")
def pod_container_restart_count(pod_name: str, namespace: str, container: str = "") -> int:
    """Return how many times the kubelet has restarted the container in this Pod."""
    return int(_container_status(_pod(pod_name, namespace), container)["restartCount"])


@keyword("Pod log should report")
def pod_log_should_report(pod_name: str, namespace: str, container: str, expected: str) -> None:
    """Fail unless the container's log contains ``expected``.

    Used to establish that the application itself reached a dependency and failed — something
    no pod-status field can show. The kubelet's `running` + not-ready state begins when the
    container command starts, so a test that waits only for that can restore the dependency
    before a single connection was ever attempted, and then pass against an application that
    has no retry at all.

    Reading the log couples this to a message the application emits. That coupling is the
    point: the message is the only externally visible evidence that an attempt was made and
    failed. The expected text is a caller-supplied variable so a wording change is a one-line
    fix rather than a hunt through keywords.
    """
    args = ["logs", pod_name, "-n", namespace]
    if container:
        args += ["-c", container]
    log = _kubectl(*args)
    if expected not in log:
        raise AssertionError(
            f"Pod {pod_name} never logged {expected!r}. The application has not reported a failed "
            f"attempt against the dependency, so nothing has established it is waiting on one: it may "
            f"not have reached the dependency yet, or it may have exited instead of retrying."
        )


@keyword("Pod log should not report")
def pod_log_should_not_report(pod_name: str, namespace: str, container: str, unexpected: str) -> None:
    """Fail if the container's log contains ``unexpected``."""
    args = ["logs", pod_name, "-n", namespace]
    if container:
        args += ["-c", container]
    if unexpected in _kubectl(*args):
        raise AssertionError(f"Pod {pod_name} logged {unexpected!r}")


@keyword("Pod container should not have restarted")
def pod_container_should_not_have_restarted(pod_name: str, namespace: str, container: str = "") -> None:
    """Fail if the kubelet has restarted the container in this Pod."""
    restarts = pod_container_restart_count(pod_name, namespace, container)
    if restarts != 0:
        raise AssertionError(f"Pod {pod_name} restarted {restarts} time(s) while starting")
