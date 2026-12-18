# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Removal decisions: what each API status means, and that every removal is attempted."""

import io
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import robot
from robot.errors import ExecutionFailed

sys.path.insert(0, str(Path(__file__).parent / "libraries"))

import AIMDeploymentRemoval


@dataclass
class _Response:
    status_code: int
    body: dict = field(default_factory=dict)
    text: str = ""

    def json(self) -> dict:
        return self.body


class _Cluster:
    """Stands in for the Robot keywords the library runs and records each call."""

    def __init__(self, lookup: int = 200, delete: int = 202) -> None:
        self.lookup = lookup
        self.delete = delete
        self.calls: list[tuple[Any, ...]] = []

    def __call__(self, name: str, *args: Any) -> Any:
        self.calls.append((name, *args))
        if name == "Get AIM Service":
            return _Response(self.lookup, {"metadata": {"name": f"k8s-{args[0]}"}}, "lookup body")
        if name == "Undeploy AIM":
            return _Response(self.delete, text="delete body")
        if name == "Get Project Namespace":
            return "project-ns"
        return None

    def waits(self) -> list[tuple[Any, ...]]:
        return [call[3:] for call in self.calls if call[0] == "Wait Until Keyword Succeeds"]


@pytest.fixture
def cluster(monkeypatch: pytest.MonkeyPatch) -> _Cluster:
    fake = _Cluster()
    monkeypatch.setattr(AIMDeploymentRemoval, "_run_keyword", fake)
    return fake


def test_a_removed_deployment_is_waited_on_until_its_pods_are_gone(cluster: _Cluster) -> None:
    """The API drops a deployment before its predictor pod stops holding the GPU."""
    AIMDeploymentRemoval.recorded_aim_deployment_is_removed("svc-1", "ns")

    assert [call[0] for call in cluster.calls[:2]] == ["Get AIM Service", "Undeploy AIM"]
    assert cluster.waits() == [
        ("AIM deployment should be gone", "svc-1", "ns"),
        ("AIM Service Pods Should Be Gone", "k8s-svc-1", "ns"),
    ]


def test_a_deployment_gone_before_the_delete_is_still_waited_on(cluster: _Cluster) -> None:
    """Found at the lookup, gone by the DELETE: its pods can still be terminating."""
    cluster.delete = 404
    AIMDeploymentRemoval.recorded_aim_deployment_is_removed("svc-1", "ns")

    assert ("AIM Service Pods Should Be Gone", "k8s-svc-1", "ns") in cluster.waits()


def test_a_deployment_already_gone_at_the_lookup_needs_nothing_more(cluster: _Cluster) -> None:
    cluster.lookup = 404
    AIMDeploymentRemoval.recorded_aim_deployment_is_removed("svc-1", "ns")

    assert cluster.calls == [("Get AIM Service", "svc-1", "ns")]


def test_a_failed_lookup_fails_without_deleting(cluster: _Cluster) -> None:
    cluster.lookup = 500
    with pytest.raises(AssertionError, match="Looking up AIM svc-1 returned 500"):
        AIMDeploymentRemoval.recorded_aim_deployment_is_removed("svc-1", "ns")

    assert [call[0] for call in cluster.calls] == ["Get AIM Service"]


def test_a_refused_delete_fails_without_waiting(cluster: _Cluster) -> None:
    cluster.delete = 403
    with pytest.raises(AssertionError, match="Undeploying AIM svc-1 returned 403"):
        AIMDeploymentRemoval.recorded_aim_deployment_is_removed("svc-1", "ns")

    assert cluster.waits() == []


def test_every_deployment_is_attempted_and_all_failures_are_reported_together(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempted: list[str] = []

    def remove(service_id: str, namespace: str, service_name: str | None = None) -> None:
        attempted.append(service_id)
        if service_id in {"a", "c"}:
            raise AssertionError(f"{service_id} still present")

    monkeypatch.setattr(AIMDeploymentRemoval, "recorded_aim_deployment_is_removed", remove)
    deployments = [{"id": name, "namespace": "ns"} for name in ("a", "b", "c")]
    with pytest.raises(AssertionError) as raised:
        AIMDeploymentRemoval.every_aim_deployment_is_removed(deployments)

    assert attempted == ["a", "b", "c"]
    assert str(raised.value) == "2 of 3 AIM deployments were not removed: a: a still present; c: c still present"


def test_every_deployment_removed_passes_when_all_go(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(AIMDeploymentRemoval, "recorded_aim_deployment_is_removed", lambda *_: None)
    AIMDeploymentRemoval.every_aim_deployment_is_removed([{"id": "a", "namespace": "ns"}])
    AIMDeploymentRemoval.every_aim_deployment_is_removed([])


def test_a_test_that_never_deployed_has_nothing_to_remove(monkeypatch: pytest.MonkeyPatch, cluster: _Cluster) -> None:
    monkeypatch.setattr(AIMDeploymentRemoval, "_recorded_aim_id", lambda: None)
    AIMDeploymentRemoval.remove_aim_deployment_if_present_and_wait_until_it_is_gone()

    assert cluster.calls == []


def test_a_test_that_deployed_removes_its_deployment_in_its_project(
    monkeypatch: pytest.MonkeyPatch, cluster: _Cluster
) -> None:
    monkeypatch.setattr(AIMDeploymentRemoval, "_recorded_aim_id", lambda: "svc-9")
    AIMDeploymentRemoval.remove_aim_deployment_if_present_and_wait_until_it_is_gone()

    assert cluster.calls[:2] == [("Get Project Namespace",), ("Get AIM Service", "svc-9", "project-ns")]
    assert ("AIM Service Pods Should Be Gone", "k8s-svc-9", "project-ns") in cluster.waits()


def test_only_deployments_of_the_named_model_are_selected_with_their_project() -> None:
    services = [
        {"id": "a", "spec": {"model": {"name": "my-model"}}},
        {"id": "b", "spec": {"model": {"name": "other"}}},
        {"id": "c", "spec": {}},
        {"id": "d"},
        {"id": "e", "spec": {"model": {"name": "my-model"}}},
    ]
    assert AIMDeploymentRemoval.aim_deployments_serving_model(services, "my-model", "ns") == [
        {"id": "a", "namespace": "ns"},
        {"id": "e", "namespace": "ns"},
    ]


@pytest.mark.parametrize(
    "stop",
    [ExecutionFailed("timed out", test_timeout=True), ExecutionFailed("fatal", exit=True)],
    ids=["timeout", "fatal"],
)
def test_a_run_stop_reported_through_a_keyword_call_is_not_collected(
    monkeypatch: pytest.MonkeyPatch, stop: ExecutionFailed
) -> None:
    def remove(service_id: str, namespace: str, service_name: str | None = None) -> None:
        raise stop

    monkeypatch.setattr(AIMDeploymentRemoval, "recorded_aim_deployment_is_removed", remove)
    with pytest.raises(ExecutionFailed):
        AIMDeploymentRemoval.every_aim_deployment_is_removed([{"id": "a", "namespace": "ns"}])


def test_an_ordinary_keyword_failure_is_collected_not_raised_straight_away(monkeypatch: pytest.MonkeyPatch) -> None:
    attempted: list[str] = []

    def remove(service_id: str, namespace: str, service_name: str | None = None) -> None:
        attempted.append(service_id)
        raise ExecutionFailed("AIM still present")

    monkeypatch.setattr(AIMDeploymentRemoval, "recorded_aim_deployment_is_removed", remove)
    with pytest.raises(AssertionError, match="2 of 2"):
        AIMDeploymentRemoval.every_aim_deployment_is_removed([{"id": n, "namespace": "ns"} for n in ("a", "b")])
    assert attempted == ["a", "b"]


_ROBOT_SUITE = """
*** Settings ***
Library    Collections
Library    AIMDeploymentRemoval

*** Variables ***
@{CALLS}    @{EMPTY}

*** Test Cases ***
Remove
    VAR    @{deployments}    ${{{'id': 'ok', 'namespace': 'ns'}}}    ${{{'id': 'bad', 'namespace': 'ns'}}}
    ...    ${{{'id': 'ok2', 'namespace': 'ns'}}}
    TRY
        Every AIM deployment is removed    ${deployments}
    EXCEPT    1 of 3 AIM deployments were not removed: bad: *    type=GLOB
        No Operation
    END
    [Teardown]    Evaluate    __import__('pathlib').Path(r'RECORD').write_text(' '.join($CALLS))

*** Keywords ***
Get AIM Service
    [Arguments]    ${service_id}    ${namespace}
    Append To List    ${CALLS}    get:${service_id}
    ${seen}=    Evaluate    $CALLS.count('get:' + $service_id)
    IF    ${seen} > 1    RETURN    ${{type('R', (), {'status_code': 404, 'text': ''})()}}
    IF    '${service_id}' == 'bad'    RETURN    ${{type('R', (), {'status_code': 500, 'text': 'boom'})()}}
    VAR    ${body}    ${{{'metadata': {'name': 'k8s-' + $service_id}}}}
    RETURN    ${{type('R', (), {'status_code': 200, 'text': '', 'json': lambda s, b=$body: b})()}}

Undeploy AIM
    [Arguments]    ${service_id}    ${namespace}
    Append To List    ${CALLS}    delete:${service_id}
    RETURN    ${{type('R', (), {'status_code': 202, 'text': ''})()}}

AIM deployment should be gone
    [Arguments]    ${service_id}    ${namespace}
    ${response}=    Get AIM Service    ${service_id}    ${namespace}
    Should Be Equal As Integers    ${response.status_code}    404

AIM Service Pods Should Be Gone
    [Arguments]    ${service_name}    ${namespace}
    Append To List    ${CALLS}    pods:${service_name}
"""


def test_the_keywords_run_in_robot_against_its_own_keywords(tmp_path: Path) -> None:
    """Exercises the real run_keyword path: every removal attempted, the bad one reported."""
    record = tmp_path / "calls.txt"
    suite = tmp_path / "removal.robot"
    suite.write_text(_ROBOT_SUITE.replace("RECORD", str(record)))
    rc = robot.run(
        str(suite),
        output="NONE",
        log="NONE",
        report="NONE",
        stdout=io.StringIO(),
        stderr=io.StringIO(),
        pythonpath=[str(Path(__file__).parent / "libraries")],
    )
    assert rc == 0
    assert record.read_text().split() == [
        "get:ok", "delete:ok", "get:ok", "pods:k8s-ok",
        "get:bad",
        "get:ok2", "delete:ok2", "get:ok2", "pods:k8s-ok2",
    ]  # fmt: skip


def test_a_deployment_the_test_already_deleted_is_waited_on_by_its_recorded_name(cluster: _Cluster) -> None:
    """Deleted in the test body, so the API already answers 404, but its pods may still be terminating."""
    cluster.lookup = 404
    AIMDeploymentRemoval.recorded_aim_deployment_is_removed("svc-1", "ns", "recorded-name")

    assert [call[0] for call in cluster.calls] == ["Get AIM Service", "Wait Until Keyword Succeeds"]
    assert cluster.waits() == [("AIM Service Pods Should Be Gone", "recorded-name", "ns")]


def test_suite_removal_passes_each_recorded_name_on(monkeypatch: pytest.MonkeyPatch) -> None:
    removed: list[tuple[str, str, str | None]] = []
    monkeypatch.setattr(AIMDeploymentRemoval, "recorded_aim_deployment_is_removed", lambda *args: removed.append(args))
    AIMDeploymentRemoval.every_aim_deployment_is_removed(
        [{"id": "a", "namespace": "ns", "name": "k8s-a"}, {"id": "b", "namespace": "ns"}]
    )

    assert removed == [("a", "ns", "k8s-a"), ("b", "ns", None)]


def test_the_kubernetes_name_is_added_to_the_saved_record(cluster: _Cluster) -> None:
    record = {"id": "svc-1", "namespace": "ns"}
    AIMDeploymentRemoval.kubernetes_name_is_added_to_the_aim_deployment_record(record)
    assert record == {"id": "svc-1", "namespace": "ns", "name": "k8s-svc-1"}


def test_an_unreadable_deployment_keeps_its_record_without_a_name(cluster: _Cluster) -> None:
    cluster.lookup = 500
    record = {"id": "svc-1", "namespace": "ns"}
    AIMDeploymentRemoval.kubernetes_name_is_added_to_the_aim_deployment_record(record)
    assert record == {"id": "svc-1", "namespace": "ns"}


def test_a_failing_name_lookup_keeps_the_record(monkeypatch: pytest.MonkeyPatch) -> None:
    def failing(name: str, *args: Any) -> Any:
        raise ExecutionFailed("ConnectionError: API unreachable")

    monkeypatch.setattr(AIMDeploymentRemoval, "_run_keyword", failing)
    record = {"id": "svc-1", "namespace": "ns"}
    AIMDeploymentRemoval.kubernetes_name_is_added_to_the_aim_deployment_record(record)
    assert record == {"id": "svc-1", "namespace": "ns"}


def test_a_run_stop_during_the_name_lookup_still_stops_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    def stopping(name: str, *args: Any) -> Any:
        raise ExecutionFailed("fatal", exit=True)

    monkeypatch.setattr(AIMDeploymentRemoval, "_run_keyword", stopping)
    with pytest.raises(ExecutionFailed):
        AIMDeploymentRemoval.kubernetes_name_is_added_to_the_aim_deployment_record({"id": "a", "namespace": "ns"})


def _resource_keyword(name: str) -> str:
    lines = (Path(__file__).parent / "resources" / "aiwb_aims.resource").read_text().splitlines()
    start = lines.index(name)
    body = [name]
    for line in lines[start + 1 :]:
        if line and not line[0].isspace():
            break
        body.append(line)
    return "\n".join(body) + "\n\n"


_DELETED_IN_TEST_SUITE = """
*** Settings ***
Library    Collections
Library    AIMDeploymentRemoval

*** Variables ***
@{CALLS}    @{EMPTY}
@{AIM_DEPLOYMENTS_CREATED_BY_SUITE}    @{EMPTY}
${DELETED}    ${False}

*** Test Cases ***
Deploy then delete in the test body, then the suite removal runs
    AIM deployment is recorded as created by this suite    svc-1    ns
    VAR    ${DELETED}    ${True}    scope=SUITE
    AIM deployments created by this suite are removed
    [Teardown]    Evaluate    __import__('pathlib').Path(r'RECORD').write_text(' '.join($CALLS))

*** Keywords ***
Get AIM Service
    [Arguments]    ${service_id}    ${namespace}
    Append To List    ${CALLS}    get:${service_id}
    IF    ${DELETED}    RETURN    ${{type('R', (), {'status_code': 404, 'text': ''})()}}
    VAR    ${body}    ${{{'metadata': {'name': 'k8s-' + $service_id}}}}
    RETURN    ${{type('R', (), {'status_code': 200, 'text': '', 'json': lambda s, b=$body: b})()}}

AIM Service Pods Should Be Gone
    [Arguments]    ${service_name}    ${namespace}
    Append To List    ${CALLS}    pods:${service_name}

No project keeps its GPUs for a deployment the suite reuses
    No Operation

"""


def test_a_deployment_deleted_in_the_test_body_is_still_waited_on_at_suite_teardown(tmp_path: Path) -> None:
    """Runs the real recorder and suite removal: the name recorded at deploy time reaches the pod wait."""
    record = tmp_path / "calls.txt"
    suite = tmp_path / "deleted.robot"
    suite.write_text(
        _DELETED_IN_TEST_SUITE.replace("RECORD", str(record))
        + _resource_keyword("AIM deployment is recorded as created by this suite")
        + _resource_keyword("AIM deployments created by this suite")
        + _resource_keyword("AIM deployments created by this suite are removed")
    )
    rc = robot.run(
        str(suite),
        output="NONE",
        log="NONE",
        report="NONE",
        stdout=io.StringIO(),
        stderr=io.StringIO(),
        pythonpath=[str(Path(__file__).parent / "libraries")],
    )
    assert rc == 0
    assert record.read_text().split() == ["get:svc-1", "get:svc-1", "pods:k8s-svc-1"]


_TIMEOUT_SUITE = """
*** Settings ***
Library    Collections
Library    AIMDeploymentRemoval

*** Variables ***
@{CALLS}    @{EMPTY}

*** Test Cases ***
A test timeout during one removal stops the rest
    [Timeout]    1s
    VAR    @{deployments}    ${{{'id': 'slow', 'namespace': 'ns'}}}    ${{{'id': 'next', 'namespace': 'ns'}}}
    Every AIM deployment is removed    ${deployments}
    [Teardown]    Evaluate    __import__('pathlib').Path(r'RECORD').write_text(' '.join($CALLS))

*** Keywords ***
Get AIM Service
    [Arguments]    ${service_id}    ${namespace}
    Append To List    ${CALLS}    get:${service_id}
    Sleep    5s
"""


def test_a_real_test_timeout_stops_the_removals_instead_of_being_reported_as_a_failed_removal(
    tmp_path: Path,
) -> None:
    """The removal must not carry on past the timeout or report it as a failed removal."""
    record = tmp_path / "calls.txt"
    suite = tmp_path / "timeout.robot"
    suite.write_text(_TIMEOUT_SUITE.replace("RECORD", str(record)))
    output = tmp_path / "output.xml"
    robot.run(
        str(suite),
        output=str(output),
        log="NONE",
        report="NONE",
        stdout=io.StringIO(),
        stderr=io.StringIO(),
        pythonpath=[str(Path(__file__).parent / "libraries")],
    )
    assert record.read_text().split() == ["get:slow"]
    assert "Test timeout 1 second exceeded." in output.read_text()
    assert "AIM deployments were not removed" not in output.read_text()


_LOOKUP_FAILS_SUITE = """
*** Settings ***
Library    AIMDeploymentRemoval

*** Variables ***
@{AIM_DEPLOYMENTS_CREATED_BY_SUITE}    @{EMPTY}

*** Test Cases ***
The deployment is recorded although its name cannot be read
    AIM deployment is recorded as created by this suite    svc-1    ns
    ${created}=    AIM deployments created by this suite
    [Teardown]    Evaluate    __import__('pathlib').Path(r'RECORD').write_text(__import__('json').dumps($AIM_DEPLOYMENTS_CREATED_BY_SUITE))

*** Keywords ***
Get AIM Service
    [Arguments]    ${service_id}    ${namespace}
    Fail    ConnectionError: API unreachable

"""


def test_a_failed_name_lookup_never_drops_the_deployment_from_the_cleanup(tmp_path: Path) -> None:
    record = tmp_path / "created.json"
    suite = tmp_path / "lookup.robot"
    suite.write_text(
        _LOOKUP_FAILS_SUITE.replace("RECORD", str(record))
        + _resource_keyword("AIM deployment is recorded as created by this suite")
        + _resource_keyword("AIM deployments created by this suite")
    )
    rc = robot.run(
        str(suite),
        output="NONE",
        log="NONE",
        report="NONE",
        stdout=io.StringIO(),
        stderr=io.StringIO(),
        pythonpath=[str(Path(__file__).parent / "libraries")],
    )
    assert rc == 0
    assert json.loads(record.read_text()) == [{"id": "svc-1", "namespace": "ns"}]


def test_a_test_timeout_during_the_name_lookup_leaves_the_deployment_recorded(tmp_path: Path) -> None:
    """The record is saved before the lookup, so a run stop there cannot hide the deployment from cleanup."""
    record = tmp_path / "created.json"
    suite = tmp_path / "timeout.robot"
    suite.write_text(
        _LOOKUP_FAILS_SUITE.replace("RECORD", str(record))
        .replace("    AIM deployment is recorded", "    [Timeout]    1s\n    AIM deployment is recorded", 1)
        .replace("    Fail    ConnectionError: API unreachable", "    Sleep    5s")
        + _resource_keyword("AIM deployment is recorded as created by this suite")
        + _resource_keyword("AIM deployments created by this suite")
    )
    robot.run(
        str(suite),
        output="NONE",
        log="NONE",
        report="NONE",
        stdout=io.StringIO(),
        stderr=io.StringIO(),
        pythonpath=[str(Path(__file__).parent / "libraries")],
    )
    assert json.loads(record.read_text()) == [{"id": "svc-1", "namespace": "ns"}]
