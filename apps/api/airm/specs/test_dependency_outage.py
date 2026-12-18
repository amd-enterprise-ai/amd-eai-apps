# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Guards the dependency-outage keywords the startup-resilience suite is built on.

These keywords only ever execute inside a disruptive suite that needs a cluster it may break,
so in practice they almost never run: a mistake in them would sit undetected until the one run
that matters, and would surface as a confusing cluster-state failure rather than a test error.
The kubectl boundary is faked here so the parsing, the selector round trip and the failure
messages are exercised on every CI run instead.

The fake records the argv it was called with, so a test can assert the request that was made
rather than only the value that came back -- for a keyword whose whole job is to mutate a
Service, "what did it send" is the behaviour.
"""

from __future__ import annotations

import importlib.util
import json
import pathlib
import sys
from collections.abc import Callable
from typing import Any

import pytest

_LIBRARY = pathlib.Path(__file__).resolve().parent / "libraries" / "DependencyOutage.py"
_SPEC = importlib.util.spec_from_file_location("DependencyOutage", _LIBRARY)
assert _SPEC is not None and _SPEC.loader is not None
outage = importlib.util.module_from_spec(_SPEC)
sys.modules.setdefault("DependencyOutage", outage)
_SPEC.loader.exec_module(outage)

OUTAGE_LABEL = "e2e.silogen.ai/dependency-outage"
ORIGINAL_SELECTOR = {"app": "keycloak"}


class FakeKubectl:
    """Answers kubectl invocations from a canned map, and remembers every call."""

    def __init__(self, responses: dict[str, Any]) -> None:
        self._responses = responses
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, *args: str) -> str:
        self.calls.append(args)
        for key, value in self._responses.items():
            if key in " ".join(args):
                if isinstance(value, Exception):
                    raise value
                return value if isinstance(value, str) else json.dumps(value)
        return ""

    def call_containing(self, needle: str) -> tuple[str, ...]:
        matches = [call for call in self.calls if needle in " ".join(call)]
        assert len(matches) == 1, f"expected exactly one {needle!r} call, got {matches}"
        return matches[0]


# The fixtures hand back an installer rather than a fake, so each test declares the cluster
# responses it depends on at the point it depends on them.
InstallKubectl = Callable[[dict[str, Any]], FakeKubectl]
InstallPods = Callable[[list[str]], FakeKubectl]


@pytest.fixture
def kubectl(monkeypatch: pytest.MonkeyPatch) -> InstallKubectl:
    def install(responses: dict[str, Any]) -> FakeKubectl:
        fake = FakeKubectl(responses)
        monkeypatch.setattr(outage, "_kubectl", fake)
        return fake

    return install


def _service(selector: dict[str, str] | None) -> dict[str, Any]:
    return {"spec": {} if selector is None else {"selector": selector}}


def _slices(*address_groups: list[str]) -> dict[str, Any]:
    return {"items": [{"endpoints": [{"addresses": group}]} for group in address_groups]}


def _pod(name: str, statuses: list[dict[str, Any]]) -> dict[str, Any]:
    return {"metadata": {"name": name}, "status": {"containerStatuses": statuses}}


def _patch_payload(call: tuple[str, ...]) -> list[dict[str, Any]]:
    return json.loads(call[call.index("-p") + 1])


# --- the selector round trip: the part that can leave a cluster broken ---------------------


def test_the_cut_narrows_the_selector_rather_than_replacing_it(kubectl: InstallKubectl) -> None:
    """The Service must still select its own workload, so the restore is a pure removal."""
    fake = kubectl({})
    outage.cut_off_service("keycloak", "keycloak", ORIGINAL_SELECTOR)

    [operation] = _patch_payload(fake.call_containing("patch"))
    assert operation["path"] == "/spec/selector"
    assert operation["value"] == {**ORIGINAL_SELECTOR, OUTAGE_LABEL: "true"}


def test_the_restore_writes_back_exactly_the_captured_selector(kubectl: InstallKubectl) -> None:
    fake = kubectl({})
    outage.restore_service("keycloak", "keycloak", ORIGINAL_SELECTOR)

    [operation] = _patch_payload(fake.call_containing("patch"))
    assert operation["value"] == ORIGINAL_SELECTOR
    assert OUTAGE_LABEL not in operation["value"]


def test_restoring_is_repeatable(kubectl: InstallKubectl) -> None:
    """The teardown retries this, so a second application must be the same request."""
    fake = kubectl({})
    outage.restore_service("keycloak", "keycloak", ORIGINAL_SELECTOR)
    outage.restore_service("keycloak", "keycloak", ORIGINAL_SELECTOR)

    first, second = (call for call in fake.calls if "patch" in call)
    assert first == second


def test_a_service_still_cut_from_an_earlier_run_is_repaired(kubectl: InstallKubectl) -> None:
    """A killed runner never runs the teardown, so the next run has to be able to heal it.

    Refusing would report the damage and decline to undo it while holding everything needed to
    undo it: the marker is the only key the cut adds, so dropping it reconstructs the original.
    """
    fake = kubectl({"get service": _service({**ORIGINAL_SELECTOR, OUTAGE_LABEL: "true"})})

    assert outage.service_routing_rule("keycloak", "keycloak") == ORIGINAL_SELECTOR

    [operation] = _patch_payload(fake.call_containing("patch"))
    assert operation["value"] == ORIGINAL_SELECTOR


def test_a_selector_that_is_only_the_marker_cannot_be_reconstructed(kubectl: InstallKubectl) -> None:
    """Healing must not invent a selector: an empty one would route the Service to everything."""
    kubectl({"get service": _service({OUTAGE_LABEL: "true"})})

    with pytest.raises(AssertionError, match="cannot be reconstructed"):
        outage.service_routing_rule("keycloak", "keycloak")


def test_a_selectorless_service_is_refused_rather_than_narrowed(kubectl: InstallKubectl) -> None:
    kubectl({"get service": _service(None)})

    with pytest.raises(AssertionError, match="no selector"):
        outage.service_routing_rule("keycloak", "keycloak")


def test_the_captured_selector_is_what_gets_restored(kubectl: InstallKubectl) -> None:
    """The round trip end to end: whatever was read must come back byte for byte."""
    fake = kubectl({"get service": _service(ORIGINAL_SELECTOR)})
    captured = outage.service_routing_rule("keycloak", "keycloak")
    outage.restore_service("keycloak", "keycloak", captured)

    [operation] = _patch_payload(fake.call_containing("patch"))
    assert operation["value"] == ORIGINAL_SELECTOR


# --- reading routing state ------------------------------------------------------------------


def test_addresses_across_several_slices_all_count_as_reachable(kubectl: InstallKubectl) -> None:
    """A Service with more than one EndpointSlice is still routing; only the total is empty."""
    kubectl({"get endpointslices": _slices(["10.0.0.1"], ["10.0.0.2"])})

    with pytest.raises(AssertionError, match="10.0.0.1, 10.0.0.2"):
        outage.service_should_be_unreachable("keycloak", "keycloak")


def test_slices_that_exist_but_hold_no_addresses_are_unreachable(kubectl: InstallKubectl) -> None:
    """The cut empties addresses; it does not delete the slices."""
    kubectl({"get endpointslices": {"items": [{"endpoints": []}, {}]}})

    outage.service_should_be_unreachable("keycloak", "keycloak")
    with pytest.raises(AssertionError, match="routes to nothing"):
        outage.service_should_be_reachable_again("keycloak", "keycloak")


def test_service_routes_to_the_ready_replacement_pod(kubectl: InstallKubectl) -> None:
    kubectl(
        {
            "get endpointslices": {
                "items": [
                    {
                        "endpoints": [
                            {
                                "addresses": ["10.0.0.1"],
                                "conditions": {"ready": False},
                                "targetRef": {"name": "aiwb-api-new"},
                            },
                            {
                                "addresses": ["10.0.0.2"],
                                "conditions": {"ready": True, "terminating": True},
                                "targetRef": {"name": "aiwb-api-old"},
                            },
                            {
                                "addresses": ["10.0.0.3"],
                                "conditions": {"ready": True},
                                "targetRef": {"name": "aiwb-api-new"},
                            },
                        ]
                    }
                ]
            }
        }
    )

    outage.service_should_route_to_pod("aiwb-api", "aiwb", "aiwb-api-new")


def test_service_does_not_route_to_an_unready_or_terminating_pod(kubectl: InstallKubectl) -> None:
    kubectl(
        {
            "get endpointslices": {
                "items": [
                    {
                        "endpoints": [
                            {
                                "conditions": {"ready": False},
                                "targetRef": {"name": "aiwb-api-new"},
                            },
                            {
                                "conditions": {"ready": True, "terminating": True},
                                "targetRef": {"name": "aiwb-api-new"},
                            },
                        ]
                    }
                ]
            }
        }
    )

    with pytest.raises(AssertionError, match="does not route to ready pod aiwb-api-new"):
        outage.service_should_route_to_pod("aiwb-api", "aiwb", "aiwb-api-new")


# --- the readiness probe budget the cluster is actually running ----------------------------


def _deployment_with_probe(probe: dict[str, Any] | None) -> dict[str, Any]:
    container: dict[str, Any] = {"name": "aiwb"}
    if probe is not None:
        container["readinessProbe"] = probe
    return {"spec": {"template": {"spec": {"containers": [container]}}}}


def test_a_probe_with_the_required_budget_is_accepted(kubectl: InstallKubectl) -> None:
    kubectl({"get deployment": _deployment_with_probe({"timeoutSeconds": 10, "failureThreshold": 6})})

    outage.deployment_readiness_probe_should_tolerate("aiwb-api", "aiwb", "aiwb", 10, 6)


@pytest.mark.parametrize(
    "probe",
    [
        {"timeoutSeconds": 3, "failureThreshold": 3},
        {"timeoutSeconds": 10, "failureThreshold": 3},
        {"timeoutSeconds": 3, "failureThreshold": 6},
        {},
    ],
)
def test_a_probe_below_the_required_budget_is_rejected(kubectl: InstallKubectl, probe: dict[str, Any]) -> None:
    kubectl({"get deployment": _deployment_with_probe(probe)})

    with pytest.raises(AssertionError, match="below the required 10 s and 6"):
        outage.deployment_readiness_probe_should_tolerate("aiwb-api", "aiwb", "aiwb", 10, 6)


def test_a_missing_container_is_reported_by_name(kubectl: InstallKubectl) -> None:
    kubectl({"get deployment": _deployment_with_probe(None)})

    with pytest.raises(AssertionError, match="no container named other"):
        outage.deployment_readiness_probe_should_tolerate("aiwb-api", "aiwb", "other", 10, 6)


# --- pinning the replacement pod -------------------------------------------------------------


@pytest.fixture
def deployment_pods(kubectl: InstallKubectl) -> InstallPods:
    def install(pod_names: list[str]) -> FakeKubectl:
        return kubectl(
            {
                "get deployment": {"spec": {"selector": {"matchLabels": {"app": "airm-api"}}}},
                "get pods": {"items": [{"metadata": {"name": name}} for name in pod_names]},
            }
        )

    return install


def test_the_replacement_is_found_while_the_old_pod_is_still_terminating(deployment_pods: InstallPods) -> None:
    """The two coexist; waiting for termination would only slow the scenario down."""
    deployment_pods(["airm-api-old", "airm-api-new"])

    assert outage.replacement_pod_name("airm-api", "airm", ["airm-api-old"]) == "airm-api-new"


def test_no_replacement_yet_is_a_failure_the_caller_can_poll_on(deployment_pods: InstallPods) -> None:
    deployment_pods(["airm-api-old"])

    with pytest.raises(AssertionError, match="exactly one replacement"):
        outage.replacement_pod_name("airm-api", "airm", ["airm-api-old"])


def test_two_replacements_are_refused_rather_than_picked_between(deployment_pods: InstallPods) -> None:
    """Guessing here pins assertions to a pod that may not be the one that rode out the outage."""
    deployment_pods(["airm-api-a", "airm-api-b"])

    with pytest.raises(AssertionError, match="exactly one replacement"):
        outage.replacement_pod_name("airm-api", "airm", [])


def test_pods_are_found_through_the_deployment_selector(deployment_pods: InstallPods) -> None:
    """Hardcoding a label would silently watch the wrong workload on a renamed release."""
    fake = deployment_pods(["airm-api-new"])
    outage.pod_names_for_deployment("airm-api", "airm")

    assert "app=airm-api" in fake.call_containing("get pods")


def test_deleting_pods_never_touches_the_deployment(deployment_pods: InstallPods) -> None:
    """Patching the workload would leave it altered after the test; the ReplicaSet re-creates."""
    fake = deployment_pods(["airm-api-old"])
    outage.delete_pods_for_deployment("airm-api", "airm")

    delete = fake.call_containing("delete")
    assert "deployment" not in " ".join(delete)


def test_every_pod_is_deleted_by_name_rather_than_by_selector(deployment_pods: InstallPods) -> None:
    """The requests must not depend on how kubectl expands a label selector.

    `kubectl delete -l` resolves the selector client-side into per-object DELETEs, so a
    selector would be authorized the same way — the point is not the grant but that this
    keyword's requests are fixed and observable rather than delegated to client behaviour
    no test here can see.
    """
    fake = deployment_pods(["airm-api-a", "airm-api-b"])
    outage.delete_pods_for_deployment("airm-api", "airm")

    deletes = [call for call in fake.calls if call[0] == "delete"]
    assert [call[:3] for call in deletes] == [
        ("delete", "pod", "airm-api-a"),
        ("delete", "pod", "airm-api-b"),
    ]
    assert not any("-l" in call for call in deletes)


# --- container state: the difference between "up" and "rode it out" --------------------------


def test_a_running_container_that_has_not_served_is_the_retry_window(kubectl: InstallKubectl) -> None:
    kubectl({"get pod": _pod("p", [{"name": "airm", "state": {"running": {}}, "ready": False}])})

    outage.pod_container_should_be_running_but_not_serving("p", "airm", "airm")
    with pytest.raises(AssertionError, match="not serving"):
        outage.pod_container_should_be_serving("p", "airm", "airm")


def test_a_waiting_container_is_not_mistaken_for_a_started_one(kubectl: InstallKubectl) -> None:
    """A pod still pulling or in init has not reached the dependency, so it proves nothing."""
    kubectl({"get pod": _pod("p", [{"name": "airm", "state": {"waiting": {}}, "ready": False}])})

    with pytest.raises(AssertionError, match="not running yet"):
        outage.pod_container_should_be_running_but_not_serving("p", "airm", "airm")


def test_the_named_container_is_read_not_the_first_one(kubectl: InstallKubectl) -> None:
    """A sidecar listed first would otherwise supply the restart count the assertion rests on."""
    kubectl(
        {
            "get pod": _pod(
                "p",
                [
                    {"name": "sidecar", "state": {"running": {}}, "ready": True, "restartCount": 0},
                    {"name": "airm", "state": {"running": {}}, "ready": True, "restartCount": 3},
                ],
            )
        }
    )

    assert outage.pod_container_restart_count("p", "airm", "airm") == 3


def test_a_container_name_that_does_not_exist_names_the_ones_that_do(kubectl: InstallKubectl) -> None:
    kubectl({"get pod": _pod("p", [{"name": "airm", "state": {"running": {}}, "ready": True}])})

    with pytest.raises(AssertionError, match="has no container named sidecar .*airm"):
        outage.pod_container_should_be_serving("p", "airm", "sidecar")


def test_a_pod_with_no_container_statuses_fails_rather_than_indexes(kubectl: InstallKubectl) -> None:
    kubectl({"get pod": {"metadata": {"name": "p"}, "status": {}}})

    with pytest.raises(AssertionError, match="no container statuses"):
        outage.pod_container_restart_count("p", "airm", "airm")


# --- the evidence gate -----------------------------------------------------------------------


def test_the_retry_message_is_what_satisfies_the_log_gate(kubectl: InstallKubectl) -> None:
    kubectl({"logs": "INFO starting\nWARNING Keycloak admin client not ready on attempt 1\n"})

    outage.pod_log_should_report("p", "airm", "airm", "Keycloak admin client not ready")


def test_a_log_without_the_message_says_what_that_means(kubectl: InstallKubectl) -> None:
    """The message is the diagnosis: an API that exited reads the same as one that never tried."""
    kubectl({"logs": "INFO starting uvicorn\n"})

    with pytest.raises(AssertionError, match="exited instead of retrying"):
        outage.pod_log_should_report("p", "airm", "airm", "Keycloak admin client not ready")


def test_the_container_is_named_when_reading_logs(kubectl: InstallKubectl) -> None:
    """A multi-container pod would otherwise have kubectl choose, and choose differently."""
    fake = kubectl({"logs": "Keycloak admin client not ready"})
    outage.pod_log_should_report("p", "airm", "airm", "Keycloak admin client not ready")

    assert "-c" in fake.call_containing("logs")


def test_a_log_without_the_unwanted_text_passes(kubectl: InstallKubectl) -> None:
    kubectl({"logs": "INFO starting uvicorn\n"})

    outage.pod_log_should_not_report("p", "airm", "airm", "Downloading")


def test_a_log_containing_the_unwanted_text_fails(kubectl: InstallKubectl) -> None:
    kubectl({"logs": "Downloading debugpy (4.0MiB)\n"})

    with pytest.raises(AssertionError, match="Downloading"):
        outage.pod_log_should_not_report("p", "airm", "airm", "Downloading")


def test_the_container_is_named_when_checking_for_unwanted_log_text(kubectl: InstallKubectl) -> None:
    fake = kubectl({"logs": "INFO starting\n"})
    outage.pod_log_should_not_report("p", "airm", "airm", "Downloading")

    assert "-c" in fake.call_containing("logs")


def test_a_container_that_never_restarted_passes(kubectl: InstallKubectl) -> None:
    kubectl({"get pod": _pod("p", [{"name": "airm", "state": {"running": {}}, "ready": True, "restartCount": 0}])})

    outage.pod_container_should_not_have_restarted("p", "airm", "airm")


def test_a_restarted_container_fails_and_says_how_often(kubectl: InstallKubectl) -> None:
    kubectl({"get pod": _pod("p", [{"name": "airm", "state": {"running": {}}, "ready": True, "restartCount": 6}])})

    with pytest.raises(AssertionError, match="restarted 6 time"):
        outage.pod_container_should_not_have_restarted("p", "airm", "airm")


# --- the kubectl boundary --------------------------------------------------------------------


def test_a_kubectl_failure_reaches_the_report_with_its_own_message(monkeypatch: pytest.MonkeyPatch) -> None:
    """A Forbidden must name the denied call: the live run was diagnosed from exactly this."""

    class _Result:
        returncode = 1
        stdout = ""
        stderr = 'Error from server (Forbidden): services "keycloak" is forbidden\n'

    monkeypatch.setattr(outage.subprocess, "run", lambda *a, **k: _Result())

    with pytest.raises(AssertionError, match="Forbidden.*services"):
        outage.service_routing_rule("keycloak", "keycloak")


def test_kubectl_is_invoked_without_a_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    """A service or pod name is attacker-irrelevant here but shell-quoting bugs are not."""
    seen: dict[str, Any] = {}

    class _Result:
        returncode = 0
        stdout = "{}"
        stderr = ""

    def _run(argv: list[str], **kwargs: Any) -> _Result:
        seen["argv"] = argv
        seen["kwargs"] = kwargs
        return _Result()

    monkeypatch.setattr(outage.subprocess, "run", _run)
    outage._kubectl("get", "service", "keycloak")

    assert seen["argv"][0] == "kubectl"
    assert "shell" not in seen["kwargs"]
    assert seen["kwargs"]["timeout"] > 0
