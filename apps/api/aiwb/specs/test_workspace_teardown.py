# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Every test that deploys a workspace must remove it through the workspace endpoint.

Workspaces are limited to one per type per user per project, and suites share a
project. A workspace left behind by one suite makes the next suite's create return
409 and keeps its quota held. The generic tracked-resource cleanup cannot remove a
workspace (the generic workload DELETE no longer exists), so the test that deploys
one needs the workspace teardown, either as its own [Teardown] or the suite's Test
Teardown.
"""

from __future__ import annotations

import pathlib

import pytest
import robot_guards
from robot.parsing.model import blocks
from robot.parsing.model.statements import Teardown

_SPECS = pathlib.Path(__file__).resolve().parent
_WORKSPACE_TEARDOWN = robot_guards.normalize("Clean Up Workspace Test Resources")
_DEPLOY_STEP = robot_guards.normalize("workspace is deployed")


def _deploys_workspace(test: blocks.TestCase) -> bool:
    # Walks IF/FOR/TRY/WHILE/GROUP bodies too: a deploy moved into a branch still deploys.
    return any(_DEPLOY_STEP in name for name in robot_guards.called_names(test))


def _teardown(test: blocks.TestCase, suite_default: robot_guards.Call | None) -> str | None:
    """The teardown the test actually runs; its own [Teardown] wins, NONE runs nothing."""
    own = [item for item in test.body if isinstance(item, Teardown)]
    if own:
        name = own[-1].name
        return None if not name or name.upper() == "NONE" else robot_guards.normalize(name)
    return robot_guards.normalize(suite_default.keyword) if suite_default else None


def _tests_leaving_workspaces(path: pathlib.Path) -> list[str]:
    suite_default = robot_guards.default_test_teardown(path)
    return [
        f"{path.name}: {test.name}"
        for test in robot_guards.test_cases(path)
        if _deploys_workspace(test) and _teardown(test, suite_default) != _WORKSPACE_TEARDOWN
    ]


def test_every_test_that_deploys_a_workspace_removes_it() -> None:
    leaving = [name for path in sorted(_SPECS.glob("*.robot")) for name in _tests_leaving_workspaces(path)]
    assert not leaving, f"tests leave their workspace running for the next suite: {leaving}"


def test_the_guard_sees_the_workspace_suites() -> None:
    """Fails if the deploy-step match drifts and the guard above silently checks nothing."""
    deploying = {
        path.name
        for path in _SPECS.glob("*.robot")
        if any(_deploys_workspace(test) for test in robot_guards.test_cases(path))
    }
    assert {"workspaces.robot", "third_party_access_control.robot"} <= deploying


def _suite(tmp_path: pathlib.Path, settings: str, test_body: str) -> pathlib.Path:
    path = tmp_path / "sample.robot"
    path.write_text(f"*** Settings ***\n{settings}\n\n*** Test Cases ***\nSample\n{test_body}")
    return path


@pytest.mark.parametrize(
    "body",
    [
        "    IF    ${gpu}\n        When JupyterLab workspace is deployed    gpus=1\n    END\n",
        "    FOR    ${n}    IN    0    1\n        JupyterLab workspace is deployed    gpus=${n}\n    END\n",
        "    TRY\n        VSCode workspace is deployed\n    EXCEPT\n        Log    failed\n    END\n",
    ],
    ids=["if", "for", "try"],
)
def test_a_deploy_nested_in_control_flow_without_teardown_is_reported(tmp_path: pathlib.Path, body: str) -> None:
    path = _suite(tmp_path, "", body)
    assert _tests_leaving_workspaces(path) == ["sample.robot: Sample"]


def test_a_test_teardown_none_overrides_the_suite_workspace_teardown(tmp_path: pathlib.Path) -> None:
    path = _suite(
        tmp_path,
        "Test Teardown    Clean Up Workspace Test Resources",
        "    JupyterLab workspace is deployed    gpus=0\n    [Teardown]    NONE\n",
    )
    assert _tests_leaving_workspaces(path) == ["sample.robot: Sample"]


def test_a_suite_test_teardown_none_is_no_teardown(tmp_path: pathlib.Path) -> None:
    path = _suite(tmp_path, "Test Teardown    NONE", "    JupyterLab workspace is deployed    gpus=0\n")
    assert _tests_leaving_workspaces(path) == ["sample.robot: Sample"]


def test_a_nested_deploy_with_the_workspace_teardown_passes(tmp_path: pathlib.Path) -> None:
    path = _suite(
        tmp_path,
        "",
        "    IF    ${gpu}\n        JupyterLab workspace is deployed    gpus=1\n    END\n"
        "    [Teardown]    Clean Up Workspace Test Resources\n",
    )
    assert _tests_leaving_workspaces(path) == []
