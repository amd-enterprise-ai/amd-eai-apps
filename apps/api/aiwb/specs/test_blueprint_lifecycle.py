# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import BlueprintLifecycle
import pytest


class Keywords:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.deployment = {"id": "example-id", "accessUrl": "https://blueprint.example.com/", "status": "ready"}
        self.delete_status = 204
        self.process = SimpleNamespace(rc=0, stdout="", stderr="")

    def run_keyword(self, name: str, *args: Any) -> Any:
        self.calls.append((name, *args))
        if name == "Get Project Namespace":
            return "example-project"
        if name in ("Deploy blueprint", "Get blueprint deployment"):
            return SimpleNamespace(json=lambda: self.deployment)
        if name == "List blueprint deployments":
            return SimpleNamespace(json=lambda: {"data": [self.deployment]})
        if name == "Delete blueprint deployment":
            return SimpleNamespace(status_code=self.delete_status, text="deletion result")
        if name == "Run Process":
            return self.process
        return None


@pytest.fixture
def lifecycle(monkeypatch: pytest.MonkeyPatch) -> tuple[BlueprintLifecycle.BlueprintLifecycle, Keywords]:
    keywords = Keywords()
    monkeypatch.setattr(BlueprintLifecycle, "BuiltIn", lambda: keywords)
    return BlueprintLifecycle.BlueprintLifecycle(), keywords


def test_readiness_precedes_application_access(lifecycle: tuple) -> None:
    library, keywords = lifecycle
    library.deploy()
    keywords.deployment["status"] = "pending"
    with pytest.raises(AssertionError, match="not ready"):
        library.application_should_respond()
    assert not any(call[0] == "Get blueprint application" for call in keywords.calls)
    keywords.deployment["status"] = "ready"
    library.application_should_respond()
    assert keywords.calls[-1] == ("Get blueprint application", "https://blueprint.example.com/", "example-id")


@pytest.mark.parametrize("delete_status", [204, 404, 500])
def test_cleanup_reports_failed_deletion_and_waits_for_success(lifecycle: tuple, delete_status: int) -> None:
    library, keywords = lifecycle
    library.deploy()
    keywords.delete_status = delete_status
    if delete_status == 500:
        with pytest.raises(AssertionError, match="Deletion returned 500"):
            library.cleanup()
        assert not any(call[0] == "Wait Until Keyword Succeeds" for call in keywords.calls)
    else:
        library.cleanup()
        assert keywords.calls[-1][-3:] == ("Blueprint resources should be gone", "example-project", "example-id")


def test_cleanup_keeps_accepted_deployment_when_url_is_missing(lifecycle: tuple) -> None:
    library, keywords = lifecycle
    keywords.deployment.pop("accessUrl")
    with pytest.raises(KeyError):
        library.deploy()
    library.cleanup()
    assert (
        "Delete blueprint deployment",
        "example-project",
        "agentic-rag",
        "example-id",
        "expected_status=any",
    ) in keywords.calls


@pytest.mark.parametrize("rc,stdout,stderr", [(1, "", "Forbidden"), (0, "pod/application", ""), (0, "", "")])
def test_cleanup_inspection_rejects_errors_and_remaining_resources(
    lifecycle: tuple, rc: int, stdout: str, stderr: str
) -> None:
    library, keywords = lifecycle
    keywords.process = SimpleNamespace(rc=rc, stdout=stdout, stderr=stderr)
    if rc or stdout:
        with pytest.raises(AssertionError, match="Forbidden|pod/application"):
            library.resources_should_be_gone("example-project", "example-id")
    else:
        library.resources_should_be_gone("example-project", "example-id")


def test_cleanup_inspection_passes_the_label_selector_as_a_positional_argument(lifecycle: tuple) -> None:
    library, keywords = lifecycle
    library.resources_should_be_gone("example-project", "example-id")
    (process_call,) = [call for call in keywords.calls if call[0] == "Run Process"]
    assert r"airm.silogen.ai/blueprint-deployment-id\=example-id" in process_call


def test_cleanup_inspection_names_kinds_instead_of_the_all_category(lifecycle: tuple) -> None:
    library, keywords = lifecycle
    library.resources_should_be_gone("example-project", "example-id")
    (process_call,) = [call for call in keywords.calls if call[0] == "Run Process"]
    kinds = process_call[process_call.index("get") + 1].split(",")
    assert "all" not in kinds
    assert {"deployment", "service", "configmap", "pvc", "httproute"} <= set(kinds)
    # Kinds a project member can list; anything else turns a clean namespace into Forbidden.
    assert set(kinds) <= {"deployment", "replicaset", "pod", "service", "configmap", "pvc", "httproute"}


def test_cleanup_state_is_independent_between_tests(lifecycle: tuple) -> None:
    first, keywords = lifecycle
    first.deploy()
    second = BlueprintLifecycle.BlueprintLifecycle()
    second.cleanup()
    assert not any(call[0] == "Delete blueprint deployment" for call in keywords.calls)


SPECS = Path(__file__).resolve().parent
LIBRARY_SOURCE = SPECS / "libraries" / "BlueprintLifecycle.py"


def test_every_keyword_the_library_runs_by_name_resolves_through_the_suite_imports(tmp_path: Path) -> None:
    """The library runs keywords by name, so a missing import only shows up when a scenario runs.

    The fake above answers every name, which cannot catch that. A Robot Framework run that asks
    whether each name exists resolves it through the resources the blueprint suite imports.
    """
    names = sorted(set(re.findall(r'self\._run\(\s*"([^"]+)"', LIBRARY_SOURCE.read_text())))
    assert "Get Project Namespace" in names
    checks = "\n".join(f"    Keyword Should Exist    {name}" for name in names)
    probe = tmp_path / "probe.robot"
    probe.write_text(
        f"*** Settings ***\nResource    {SPECS / 'resources/aiwb_blueprints.resource'}\n\n"
        f"*** Test Cases ***\nProbe\n{checks}\n"
    )
    command = [sys.executable, "-m", "robot", "--output", "NONE", "--log", "NONE", "--report", "NONE"]
    for path in [".", "../../../../testing", "../../../../testing/libraries", "../../airm/specs", "libraries"]:
        command += ["--pythonpath", str((SPECS / path).resolve())]

    result = subprocess.run([*command, str(probe)], cwd=SPECS, capture_output=True, text=True, check=False)

    assert result.returncode == 0, result.stdout
