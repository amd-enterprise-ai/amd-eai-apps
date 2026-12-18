# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Wiring checks for the preemption suites' wait-for-deletion project teardown."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
import robot
from robot.api import ExecutionResult, get_model
from robot.parsing.model import statements as robot_statements
from robot.parsing.model.blocks import Keyword

SPECS = Path(__file__).resolve().parent
RESOURCE = SPECS / "resources" / "airm_projects.resource"
WAITING_CLEANUP = "Clean Up All Created Projects With Wait"
LIBRARY = SPECS / "libraries" / "ProjectDeletion.py"
PREEMPTION_SUITES = ["quota_preemption.robot", "priority_class_preemption.robot"]


def _normalize(name: str) -> str:
    return name.replace(" ", "").replace("_", "").lower()


GENERIC_RESOURCE = SPECS / "resources" / "common" / "airm_resource_cleanup.resource"


def _keyword_block(name: str, resource: Path = RESOURCE) -> Keyword:
    for section in get_model(resource).sections:
        for block in getattr(section, "body", []):
            if isinstance(block, Keyword) and block.name == name:
                return block
    raise AssertionError(f"{name} not found in {resource.name}")


def _waiting_cleanup() -> Keyword:
    return _keyword_block(WAITING_CLEANUP)


def _source(keyword: Keyword, resource: Path = RESOURCE) -> str:
    return "".join(resource.read_text().splitlines(keepends=True)[keyword.lineno - 1 : keyword.end_lineno])


def _walk(block: Any) -> list[Any]:
    found: list[Any] = []
    for item in getattr(block, "body", []):
        found.append(item)
        found.extend(_walk(item))
    return found


LIFECYCLE = SPECS.parents[3] / "testing" / "resources" / "common" / "resource_lifecycle.resource"
OBSERVED_PROJECT_ID = "a9f80dcb-31d0-4554-9f7a-22e58323045c"


API_RESOURCE = SPECS / "resources" / "api" / "projects.resource"
TRACKING_RESOURCE = SPECS.parents[3] / "testing" / "resources" / "resource_tracking.resource"


def _write_project_api_stub(tmp_path: Path) -> Path:
    """The project API below the real ``Delete project``: ${DELETE_STATUS} answers a DELETE (None: no answer, a
    transport error) and ${SERVED_STATUS} answers a GET of an id in ${STUCK}."""
    stub_library = tmp_path / "ProjectApiStub.py"
    stub_library.write_text(
        "from types import SimpleNamespace\n"
        "from robot.api.deco import keyword\n"
        "from robot.libraries.BuiltIn import BuiltIn\n\n"
        "class ProjectApiStub:\n"
        "    @keyword('Create api session')\n"
        "    def create_api_session(self, name):\n"
        "        return None\n\n"
        "    @keyword('Projects endpoint')\n"
        "    def projects_endpoint(self):\n"
        "        return '/projects'\n\n"
        "    @keyword('Safe Delete Request')\n"
        "    def safe_delete_request(self, url, expected_status=None):\n"
        "        status = BuiltIn().get_variable_value('${DELETE_STATUS}')\n"
        "        if status is None:\n"
        "            raise ConnectionError('connection reset by peer')\n"
        "        return SimpleNamespace(status_code=int(status))\n\n"
        "    @keyword('Get project')\n"
        "    def get_project(self, project_id, expected_status=None):\n"
        "        stuck = BuiltIn().get_variable_value('${STUCK}')\n"
        "        served = BuiltIn().get_variable_value('${SERVED_STATUS}')\n"
        "        return SimpleNamespace(status_code=int(served) if project_id in stuck else 404)\n",
        encoding="utf-8",
    )
    return stub_library


def _delete_project_source() -> str:
    return _source(_keyword_block("Delete project", API_RESOURCE), API_RESOURCE)


def _run_cleanup(
    tmp_path: Path, stuck_project_ids: list[str], *, served_status: int | None = None, delete_status: int | None = 204
) -> Any:
    """Run the real cleanup keyword as a Test Teardown against stubbed project deletion; return the test.

    By default the wait is a stub that fails for the stuck ids. With ``served_status`` the real
    ``Wait Until Project Deleted`` and ``Resource Should Not Exist`` run against a project API that
    answers that status for the stuck ids, so the failure text is what the real teardown raises.
    """
    real_wait = served_status is not None
    confirm = _source(_keyword_block("Confirm And Settle Project Deletion"))
    if real_wait:
        # Only the wait budget is shortened; the keywords that raise the failure are the real ones.
        confirm = confirm.replace("Wait Until Project Deleted\n", "Wait Until Project Deleted    1 second\n")
        assert "1 second" in confirm
    keyword_source = _source(_waiting_cleanup()) + "\n" + confirm
    stub_library = _write_project_api_stub(tmp_path)
    wait_source = (
        _source(_keyword_block("Wait Until Project Deleted"))
        if real_wait
        else "Wait Until Project Deleted\n"
        "    [Arguments]    ${project_id}    ${timeout}=1 min\n"
        "    IF    $project_id in $STUCK    Fail    ${project_id} still exists\n"
    )
    suite = tmp_path / "cleanup.robot"
    suite.write_text(
        "*** Settings ***\n"
        "Library    Collections\n"
        "Library    OperatingSystem\n"
        "Library    TrackedCleanup\n"
        f"Library    {LIBRARY}\n"
        f"Library    {stub_library}\n"
        + (f"Resource    {LIFECYCLE}\n" if real_wait else "")
        + "Test Teardown    Clean Up All Created Projects With Wait\n"
        f"Suite Teardown    Create File    {tmp_path / 'ids.txt'}    ${{CREATED_PROJECT_IDS}}\n\n"
        "*** Variables ***\n"
        f"${{DELETE_STATUS}}    {delete_status if delete_status is not None else '${None}'}\n"
        f"${{SERVED_STATUS}}    {served_status if served_status is not None else 404}\n\n"
        "*** Test Cases ***\n"
        "Cleanup\n"
        f"    VAR    @{{CREATED_PROJECT_IDS}}    {'    '.join(['p1', 'p2', 'p3'] if not real_wait else [OBSERVED_PROJECT_ID, 'p-other'])}    scope=SUITE\n"
        f"    VAR    @{{STUCK}}    {'    '.join(stuck_project_ids)}    scope=SUITE\n"
        "    Log    test body done\n\n"
        "*** Keywords ***\n"
        f"{_delete_project_source()}\n"
        f"{wait_source}\n"
        "Settle Project Deletion\n"
        "    [Arguments]    ${project_ids}\n"
        "    No Operation\n\n"
        f"{keyword_source}\n"
    )
    output = tmp_path / "output.xml"
    exit_code = robot.run(
        str(suite),
        output=str(output),
        log="NONE",
        report="NONE",
        stdout=None,
        stderr=None,
        pythonpath=[str(SPECS.parents[3] / "testing" / "libraries")],
    )
    assert exit_code in (0, 1), f"robot could not run the suite (exit {exit_code})"
    return ExecutionResult(str(output)).suite.tests[0]


def _run_generic_cleanup(
    tmp_path: Path, *, served_status: int, delete_status: int | None, tracked: bool = False
) -> Any:
    """Run a per-suite project cleanup with no confirmation wait, then the real settlement, as a Test Teardown.

    The Deleted Project Cleanup suite tears down with ``Clean Up All Project Resources`` and the Projects suite
    with the shared ``Clean Up All Tracked Resources`` (``tracked``); either way the failure is the
    settlement's own, wrapped by the tracked-id bookkeeping. Namespaces and queues read as absent (a
    ``kubectl`` that finds nothing), so only the project API decides what is left behind.
    """
    names = ["Settle Project Deletion", "Project Should Be Gone Within Read Budget"]
    if not tracked:
        names.insert(0, "Clean Up All Project Resources")
    sources = "\n".join(_source(_keyword_block(name, GENERIC_RESOURCE), GENERIC_RESOURCE) for name in names)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "kubectl").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (bin_dir / "kubectl").chmod(0o755)
    stub_library = _write_project_api_stub(tmp_path)
    suite = tmp_path / "generic.robot"
    suite.write_text(
        "*** Settings ***\n"
        "Library    Collections\n"
        "Library    TrackedCleanup\n"
        f"Library    {LIBRARY}\n"
        f"Library    {stub_library}\n"
        + (f"Resource    {TRACKING_RESOURCE}\n" if tracked else "")
        + f"Test Teardown    {'Clean Up All Tracked Resources' if tracked else 'Clean Up All Project Resources'}\n\n"
        "*** Variables ***\n"
        "${PROJECT_DELETE_SETTLE_SECONDS}    ${1}\n"
        "${PROJECT_DELETE_SETTLE_TIMEOUT}    ${3}\n"
        f"${{DELETE_STATUS}}    {delete_status if delete_status is not None else '${None}'}\n"
        f"${{SERVED_STATUS}}    {served_status}\n\n"
        "*** Test Cases ***\n"
        "Cleanup\n"
        f"    VAR    @{{CREATED_PROJECT_IDS}}    {OBSERVED_PROJECT_ID}    scope=SUITE\n"
        + ("    VAR    @{TRACKED_RESOURCE_TYPES}    PROJECT    scope=SUITE\n" if tracked else "")
        + f"    VAR    @{{STUCK}}    {OBSERVED_PROJECT_ID}    scope=SUITE\n"
        f"    Remember Project Name    {OBSERVED_PROJECT_ID}    reused-name\n\n"
        "*** Keywords ***\n"
        f"{_delete_project_source()}\n"
        f"{sources}\n"
    )
    output = tmp_path / "output.xml"
    path = os.environ["PATH"]
    os.environ["PATH"] = f"{bin_dir}{os.pathsep}{path}"
    try:
        exit_code = robot.run(
            str(suite),
            output=str(output),
            log="NONE",
            report="NONE",
            stdout=None,
            stderr=None,
            pythonpath=[str(SPECS.parents[3] / "testing" / "libraries")],
        )
    finally:
        os.environ["PATH"] = path
    assert exit_code in (0, 1), f"robot could not run the suite (exit {exit_code})"
    return ExecutionResult(str(output)).suite.tests[0]


def _all_messages(item: Any) -> list[str]:
    found = [message.message for message in getattr(item, "messages", [])]
    for child in getattr(item, "body", []):
        found.extend(_all_messages(child))
    teardown = getattr(item, "teardown", None)
    if teardown:
        found.extend(_all_messages(teardown))
    return found


def test_unconfirmed_project_deletion_fails_the_teardown(tmp_path: Path) -> None:
    """A stuck deletion fails the teardown after every project was attempted, with no success log.

    Swallowing the verification error lets the next suite start against a half-deleted project
    (a ClusterQueue without its namespace) behind a green teardown.
    """
    test = _run_cleanup(tmp_path, stuck_project_ids=["p2"])
    messages = _all_messages(test)

    assert test.status == "FAIL"
    assert "p2" in test.message
    assert "p1" not in test.message and "p3" not in test.message
    assert "Project cleanup complete" not in messages


def test_unconfirmed_project_deletion_says_why_the_wait_gave_up(tmp_path: Path) -> None:
    """The failure carries the wait's own last error, so a blocked deletion reads apart from an unreadable one."""
    test = _run_cleanup(tmp_path, stuck_project_ids=["p2"])

    assert test.status == "FAIL"
    assert "Project deletion was not confirmed for: ['p2']. Causes: p2: DELETE 204; p2 still exists" in test.message


def test_confirmed_project_deletion_passes_the_teardown(tmp_path: Path) -> None:
    """When every deletion is confirmed the teardown passes and reports completion."""
    test = _run_cleanup(tmp_path, stuck_project_ids=[])

    assert test.status == "PASS", test.message
    assert "Project cleanup complete" in _all_messages(test)


def _reachable_keyword_names(model: Any) -> set[str]:
    """Names reachable from the suite's configured Test Teardown through its own keywords.

    Starts at the actual teardown (including ``Run Keywords`` arguments) and follows calls into
    keywords defined in the same file, so an unused local keyword cannot supply a name.
    """
    local: dict[str, Any] = {}
    teardown_tokens: list[str] = []
    for section in model.sections:
        for block in getattr(section, "body", []):
            if isinstance(block, Keyword):
                local[_normalize(block.name)] = block
            elif isinstance(block, robot_statements.TestTeardown):
                teardown_tokens = [block.name, *block.args]

    reached: set[str] = set()
    pending = [_normalize(name) for name in teardown_tokens if name]
    while pending:
        name = pending.pop()
        if name in reached:
            continue
        reached.add(name)
        if name in local:
            for call in _walk(local[name]):
                if not isinstance(call, robot_statements.KeywordCall):
                    continue
                pending.append(_normalize(call.keyword))
                if _normalize(call.keyword) == "runkeywords":
                    pending += [_normalize(arg) for arg in call.args]
    return reached


def _suite_model(text: str) -> Any:
    return get_model(text)


@pytest.mark.parametrize("suite", PREEMPTION_SUITES)
def test_preemption_suite_teardown_waits_for_project_deletion(suite: str) -> None:
    """Each preemption suite's Test Teardown reaches the waiting cleanup, not the fire-and-forget one."""
    reached = _reachable_keyword_names(get_model(SPECS / "airm" / suite))

    assert _normalize(WAITING_CLEANUP) in reached
    assert _normalize("Clean up all created projects") not in reached


def test_teardown_check_fails_when_the_teardown_is_disconnected() -> None:
    """An unused local keyword calling the waiting cleanup must not satisfy the check."""
    reached = _reachable_keyword_names(
        _suite_model(
            "*** Settings ***\n"
            "Test Teardown    No Operation\n\n"
            "*** Keywords ***\n"
            "Unused cleanup\n"
            f"    {WAITING_CLEANUP}\n"
        )
    )

    assert _normalize(WAITING_CLEANUP) not in reached


def test_teardown_check_follows_run_keywords_and_local_keywords() -> None:
    """The waiting cleanup is reached through Run Keywords arguments and through a local keyword."""
    reached = _reachable_keyword_names(
        _suite_model(
            "*** Settings ***\n"
            "Test Teardown    Run Keywords    First step    AND    Local cleanup\n\n"
            "*** Keywords ***\n"
            "Local cleanup\n"
            f"    {WAITING_CLEANUP}\n"
        )
    )

    assert _normalize(WAITING_CLEANUP) in reached


def test_unconfirmed_deletion_keeps_the_ids_tracked_for_retry(tmp_path: Path) -> None:
    """A failed confirmation leaves every id tracked: a teardown continues past a failing keyword."""
    _run_cleanup(tmp_path, stuck_project_ids=["p2"])

    assert (tmp_path / "ids.txt").read_text() == "['p1', 'p2', 'p3']"


def test_confirmed_deletion_clears_the_tracked_ids(tmp_path: Path) -> None:
    _run_cleanup(tmp_path, stuck_project_ids=[])

    assert (tmp_path / "ids.txt").read_text() == "[]"


def test_delete_project_forgets_the_earlier_status_before_anything_that_can_raise() -> None:
    """A retry that fails in session or token setup must not leave a previous attempt's DELETE status behind."""
    calls = [
        item.keyword
        for item in _walk(_keyword_block("Delete project", API_RESOURCE))
        if isinstance(item, robot_statements.KeywordCall)
    ]

    assert calls[0] == "Forget Project Delete Status"
    assert calls.index("Forget Project Delete Status") < calls.index("Create api session")
    assert calls.index("Safe Delete Request") < calls.index("Record Project Delete Status")
