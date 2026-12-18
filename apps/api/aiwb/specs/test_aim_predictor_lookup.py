# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Contract tests for finding an AIMService's predictor Deployment in Kubernetes.

aim-engine truncates the AIMService name when it names the InferenceService, so
AIMService ``wb-aim-0a1b2c3d`` is served by Deployment ``wb-aim-0a1b2c3-deadbeef-predictor``.
These tests run the real Robot keywords against a fake ``kubectl`` that holds such a
truncated predictor, so a lookup keyed on the AIMService name as a prefix fails them.
"""

import json
import os
import stat
from pathlib import Path

import pytest
import robot
from robot.api import ExecutionResult, get_model
from robot.parsing.model.blocks import Keyword

RESOURCE = Path(__file__).parent / "resources" / "aiwb_aims.resource"

SERVICE = "wb-aim-0a1b2c3d"
TRUNCATED_PREDICTOR = {
    "name": "wb-aim-0a1b2c3-deadbeef-predictor",
    "labels": {"aim.eai.amd.com/service.name": SERVICE, "component": "predictor"},
}
SAME_AIM_TRANSFORMER = {
    "name": "wb-aim-0a1b2c3-deadbeef-transformer",
    "labels": {"aim.eai.amd.com/service.name": SERVICE, "component": "transformer"},
}
OTHER_AIM_PREDICTOR = {
    "name": "wb-aim-0a1b2c3dx-1a2b3c4d-predictor",
    "labels": {"aim.eai.amd.com/service.name": "wb-aim-0a1b2c3dx", "component": "predictor"},
}

# Lists deployment names from deployments.json, honouring an equality-only ``-l`` selector
# the way kubectl does.
_FAKE_KUBECTL = """#!/usr/bin/env python3
import json, sys
from pathlib import Path
args = sys.argv[1:]
deployments = json.loads((Path(__file__).parent / "deployments.json").read_text())
if "-l" in args:
    wanted = dict(term.split("=", 1) for term in args[args.index("-l") + 1].split(","))
    deployments = [d for d in deployments if all(d["labels"].get(k) == v for k, v in wanted.items())]
print("\\n".join(d["name"] for d in deployments))
"""

_FAILING_KUBECTL = "#!/bin/sh\necho forbidden >&2\nexit 1\n"


def _keyword_source(name: str) -> str:
    for section in get_model(RESOURCE).sections:
        for node in section.body:
            if isinstance(node, Keyword) and node.name == name:
                lines = RESOURCE.read_text().splitlines(keepends=True)
                return "".join(lines[node.lineno - 1 : node.end_lineno])
    raise AssertionError(f"{name} keyword not found")


def _run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, deployments: list[dict] | None, step: str) -> str | None:
    """Run one real keyword against a fake cluster (None: kubectl fails); None when it passes, else its failure."""
    kubectl = tmp_path / "kubectl"
    kubectl.write_text(_FAKE_KUBECTL if deployments is not None else _FAILING_KUBECTL)
    kubectl.chmod(kubectl.stat().st_mode | stat.S_IEXEC)
    (tmp_path / "deployments.json").write_text(json.dumps(deployments or []))
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

    suite = tmp_path / "lookup.robot"
    suite.write_text(
        "*** Settings ***\n"
        "Library    Collections\n"
        "Library    Process\n\n"
        "*** Variables ***\n"
        "${TEST_AIM_ID}    aim-id\n\n"
        "*** Test Cases ***\n"
        "Lookup\n"
        f"    {step}\n\n"
        "*** Keywords ***\n"
        "Get AIM Service By ID\n"
        "    [Arguments]    ${service_id}    ${expected_status}=200\n"
        f"    VAR    &{{metadata}}    name={SERVICE}    namespace=ns\n"
        "    VAR    &{body}    metadata=${metadata}\n"
        "    ${response}=    Evaluate    type('R', (), {'status_code': 200, 'json': lambda self, b=$body: b})()\n"
        "    RETURN    ${response}\n\n"
        f"{_keyword_source('AIM deployment should exist in kubernetes')}\n"
        f"{_keyword_source('Verify AIM deployment gone')}\n"
        f"{_keyword_source('Get AIM predictor deployments')}\n"
    )
    output = tmp_path / "output.xml"
    exit_code = robot.run(str(suite), output=str(output), log="NONE", report="NONE", stdout=None, stderr=None)
    assert exit_code in (0, 1), f"robot could not run the suite (exit {exit_code})"
    test = ExecutionResult(str(output)).suite.tests[0]
    return None if test.passed else test.message


STILL_EXISTS = f"Predictor deployment for AIM {SERVICE} still exists in namespace ns"
NOT_FOUND = f"No predictor deployment for AIM {SERVICE} found in namespace ns"


def test_existence_check_finds_a_predictor_whose_name_aim_engine_truncated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _run(tmp_path, monkeypatch, [TRUNCATED_PREDICTOR], "AIM deployment should exist in kubernetes") is None


def test_absence_check_fails_while_a_truncated_predictor_still_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    message = _run(tmp_path, monkeypatch, [TRUNCATED_PREDICTOR], f"Verify AIM deployment gone    {SERVICE}    ns")
    assert message == STILL_EXISTS


def test_absence_check_passes_once_the_predictor_is_gone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _run(tmp_path, monkeypatch, [], f"Verify AIM deployment gone    {SERVICE}    ns") is None


def test_another_aims_predictor_does_not_count_as_this_aims(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _run(tmp_path, monkeypatch, [OTHER_AIM_PREDICTOR], "AIM deployment should exist in kubernetes") == NOT_FOUND
    assert _run(tmp_path, monkeypatch, [OTHER_AIM_PREDICTOR], f"Verify AIM deployment gone    {SERVICE}    ns") is None


def test_a_non_predictor_deployment_of_the_same_aim_is_not_its_predictor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """aim-engine labels every Deployment of the AIM; only the predictor component serves it."""
    assert _run(tmp_path, monkeypatch, [SAME_AIM_TRANSFORMER], "AIM deployment should exist in kubernetes") == NOT_FOUND
    assert _run(tmp_path, monkeypatch, [SAME_AIM_TRANSFORMER], f"Verify AIM deployment gone    {SERVICE}    ns") is None


def test_a_failing_kubectl_is_reported_not_taken_as_absence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # An unreachable or forbidden cluster lists nothing; that must fail, not prove the predictor gone.
    message = _run(tmp_path, monkeypatch, None, f"Verify AIM deployment gone    {SERVICE}    ns")
    assert message is not None and message.startswith("kubectl get deployments failed: forbidden")
