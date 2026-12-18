# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Settlement wait after a project delete: an orphan ClusterQueue must fail the teardown, bounded in time."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "libraries"))

import AdoptedProjectCleanup  # noqa: E402
import robot  # noqa: E402
from AdoptedProjectCleanup import adopted_cleanup_outcome  # noqa: E402
from ProjectDeletion import (  # noqa: E402
    assert_resources_settle_absent,
    cluster_queue_should_be_absent_now,
    cluster_queue_should_settle_absent,
    project_leftover_after_read,
    queue_configuration_should_be_ready_now,
    queue_configuration_should_settle_ready,
    read_resource_leftover,
    settle_registered_project_deletion,
    unconfirmed_deletion_failure,
)
from robot.api import ExecutionResult  # noqa: E402


class FakeWorld:
    """Fake clock plus a fake API whose ClusterQueue list changes over time."""

    def __init__(self, queue_present_between: tuple[float, float] | None = None, queue_from: float | None = None):
        self.now = 0.0
        self.polls = 0
        self.queue_present_between = queue_present_between
        self.queue_from = queue_from

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def leftovers(self, time_left: Callable[[], float] | None = None) -> list[str]:
        self.polls += 1
        if self.queue_present_between and self.queue_present_between[0] <= self.now < self.queue_present_between[1]:
            return ["ClusterQueue proj-a"]
        if self.queue_from is not None and self.now >= self.queue_from:
            return ["ClusterQueue proj-a", "LocalQueue proj-a in namespace proj-a"]
        return []


def run(world: FakeWorld, settle: float = 30, timeout: float = 120, poll: float = 2) -> None:
    assert_resources_settle_absent(world.leftovers, settle, timeout, poll, clock=world.clock, sleep=world.sleep)


def test_absent_for_the_whole_window_passes() -> None:
    world = FakeWorld()
    run(world)
    assert 30 <= world.now < 40


def test_orphan_recreated_after_namespace_deletion_fails_naming_the_queue() -> None:
    world = FakeWorld(queue_from=12)
    with pytest.raises(AssertionError) as error:
        run(world)
    assert "ClusterQueue proj-a" in str(error.value)
    assert "LocalQueue proj-a in namespace proj-a" in str(error.value)
    assert "120s" in str(error.value)
    assert world.now <= 120


def test_orphan_that_disappears_restarts_the_settle_window() -> None:
    world = FakeWorld(queue_present_between=(5, 20))
    run(world)
    assert world.now >= 20 + 30


def test_wait_never_exceeds_the_timeout_budget() -> None:
    world = FakeWorld(queue_from=0)
    with pytest.raises(AssertionError):
        run(world, timeout=50, poll=7)
    assert world.now == 50


def test_deadline_before_the_settle_window_fails_even_when_resources_are_absent() -> None:
    world = FakeWorld()
    with pytest.raises(AssertionError, match="did not remain absent for the full settle window"):
        run(world, settle=100, timeout=20)
    assert world.now == 20


def test_stalled_kubectl_read_is_killed_inside_the_remaining_budget() -> None:
    seen: dict[str, float] = {}

    def stalled(command: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        seen["timeout"] = float(kwargs["timeout"])  # type: ignore[arg-type]
        assert any(arg.startswith("--request-timeout=") for arg in command)
        raise subprocess.TimeoutExpired(command, seen["timeout"])

    result = read_resource_leftover(
        "ClusterQueue proj-a", ["get", "clusterqueues.kueue.x-k8s.io", "proj-a"], lambda: 4.0, runner=stalled
    )

    assert seen["timeout"] == 4.0
    assert result is not None and "ClusterQueue proj-a" in result and "not verified" in result


def test_exhausted_budget_never_starts_a_read_and_reads_as_not_verified() -> None:
    def forbidden(*args: object, **kwargs: object) -> subprocess.CompletedProcess:
        raise AssertionError("kubectl must not run once the budget is spent")

    result = read_resource_leftover("namespace proj-a", ["get", "namespace", "proj-a"], lambda: 0.0, runner=forbidden)

    assert result is not None and "namespace proj-a" in result


def test_unreadable_resource_is_never_reported_as_absent() -> None:
    def failing(command: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="connection refused")

    assert read_resource_leftover("ClusterQueue proj-a", ["get", "x"], lambda: 5.0, runner=failing) is not None


def test_empty_listing_means_absent_and_a_name_means_present() -> None:
    def listing(stdout: str) -> Callable[..., subprocess.CompletedProcess]:
        return lambda command, **kwargs: subprocess.CompletedProcess(command, 0, stdout=stdout, stderr="")

    assert read_resource_leftover("ClusterQueue proj-a", ["get", "x"], lambda: 5.0, runner=listing("")) is None
    assert (
        read_resource_leftover(
            "ClusterQueue proj-a", ["get", "x"], lambda: 5.0, runner=listing("clusterqueue/proj-a\n")
        )
        == "ClusterQueue proj-a"
    )


SPECS = Path(__file__).resolve().parent
STANDARD_CLEANUP_SUITE = """
*** Settings ***
Resource            {resource}
Library             OperatingSystem
Test Teardown       Clean Up All Created Projects
Suite Teardown      Create File    {ids_file}    ${{CREATED_PROJECT_IDS}}

*** Test Cases ***
Bulk cleanup
    VAR    @{{CREATED_PROJECT_IDS}}    p1    scope=SUITE
    Remember Project Name    p1    proj-a

*** Keywords ***
Delete project
    [Arguments]    ${{project_id}}    ${{expected_status}}=any
    No Operation

Get project
    [Arguments]    ${{project_id}}    ${{expected_status}}=any
    VAR    ${{response}}    ${{{{type('R', (), {{'status_code': 404}})()}}}}
    RETURN    ${{response}}
"""


def run_standard_cleanup(tmp_path: Path, orphan: bool) -> Any:
    """Run the real standard teardown; the ids still tracked afterwards are left in tmp_path/ids.txt."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    kubectl = bin_dir / "kubectl"
    queue_output = "clusterqueue.kueue.x-k8s.io/proj-a" if orphan else ""
    kubectl.write_text(f'#!/bin/sh\ncase "$*" in *clusterqueues*) echo "{queue_output}";; esac\nexit 0\n')
    kubectl.chmod(kubectl.stat().st_mode | stat.S_IEXEC)
    suite = tmp_path / "bulk.robot"
    suite.write_text(
        STANDARD_CLEANUP_SUITE.format(
            resource=SPECS / "resources" / "common" / "airm_resource_cleanup.resource", ids_file=tmp_path / "ids.txt"
        )
    )
    output = tmp_path / "output.xml"
    old_path = os.environ["PATH"]
    os.environ["PATH"] = f"{bin_dir}:{old_path}"
    try:
        robot.run(
            str(suite),
            output=str(output),
            log="NONE",
            report="NONE",
            stdout=None,
            stderr=None,
            variable=["PROJECT_DELETE_SETTLE_SECONDS:1", "PROJECT_DELETE_SETTLE_TIMEOUT:4"],
            pythonpath=[
                str(SPECS),
                str(SPECS.parents[3] / "testing"),
                str(SPECS.parents[3] / "testing" / "libraries"),
                str(SPECS / "libraries"),
            ],
        )
    finally:
        os.environ["PATH"] = old_path
    return ExecutionResult(str(output)).suite.tests[0]


def all_messages(item: Any) -> list[str]:
    found = [message.message for message in getattr(item, "messages", [])]
    for child in getattr(item, "body", []):
        found.extend(all_messages(child))
    if getattr(item, "teardown", None):
        found.extend(all_messages(item.teardown))
    return found


def test_standard_cleanup_path_fails_naming_an_orphan_cluster_queue(tmp_path: Path) -> None:
    test = run_standard_cleanup(tmp_path, orphan=True)

    assert test.status == "FAIL"
    assert "ClusterQueue proj-a" in test.message


def test_failed_settlement_keeps_the_ids_and_never_logs_completion(tmp_path: Path) -> None:
    test = run_standard_cleanup(tmp_path, orphan=True)
    messages = all_messages(test)

    assert "ids kept for retry: ['p1']" in test.message
    assert "Project cleanup complete" not in messages
    assert (tmp_path / "ids.txt").read_text() == "['p1']"


def test_standard_cleanup_path_passes_when_nothing_is_left(tmp_path: Path) -> None:
    test = run_standard_cleanup(tmp_path, orphan=False)

    assert test.status == "PASS", test.message
    assert "Project cleanup complete" in all_messages(test)
    assert (tmp_path / "ids.txt").read_text() == "[]"


ADOPTED_CLEANUP_SUITE = """
*** Settings ***
Resource            {resource}
Library             OperatingSystem
Suite Teardown      Clean Up Adopted Projects

*** Test Cases ***
Parent suite teardown after a child suite adopted a project
    No Operation

*** Keywords ***
Delete project
    [Arguments]    ${{project_id}}    ${{expected_status}}=any
    Append To File    {deletes_file}    deleted\\n

Get project
    [Arguments]    ${{project_id}}    ${{expected_status}}=any
    VAR    ${{response}}    ${{{{type('R', (), {{'status_code': 404}})()}}}}
    RETURN    ${{response}}

Restore Quota Headroom After Run
    [Arguments]    ${{project}}
    Append To File    {calls_file}    restored\\n

Record Quota Headroom Evidence
    [Arguments]    ${{project}}
    Append To File    {calls_file}    evidence\\n
"""

CHILD_SUITE = """
*** Settings ***
Resource            {resource}

*** Test Cases ***
Child suite adopts a project
    Remember Project Name    p1    proj-a
    Track Adopted Project For Suite Cleanup    p1
"""


def run_parent_child(
    tmp_path: Path,
    orphan: bool,
    variables: tuple[str, ...] = (),
    child_suite: str | None = None,
    cleanup_suite: str = ADOPTED_CLEANUP_SUITE,
) -> Any:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    kubectl = bin_dir / "kubectl"
    queue_output = "clusterqueue.kueue.x-k8s.io/proj-a" if orphan else ""
    kubectl.write_text(f'#!/bin/sh\ncase "$*" in *clusterqueues*) echo "{queue_output}";; esac\nexit 0\n')
    kubectl.chmod(kubectl.stat().st_mode | stat.S_IEXEC)
    root = tmp_path / "root"
    root.mkdir()
    resource = SPECS / "resources" / "airm_projects.resource"
    (root / "child.robot").write_text((child_suite or CHILD_SUITE).format(resource=resource))
    init = cleanup_suite.format(
        resource=resource, calls_file=tmp_path / "calls.txt", deletes_file=tmp_path / "deletes.txt"
    )
    head, rest = init.split("*** Test Cases ***")
    (root / "__init__.robot").write_text(head + "*** Keywords ***" + rest.split("*** Keywords ***")[1])
    output = tmp_path / "output.xml"
    old_path = os.environ["PATH"]
    os.environ["PATH"] = f"{bin_dir}:{old_path}"
    try:
        robot.run(
            str(root),
            output=str(output),
            log="NONE",
            report="NONE",
            stdout=None,
            stderr=None,
            variable=["PROJECT_DELETE_SETTLE_SECONDS:1", "PROJECT_DELETE_SETTLE_TIMEOUT:4", *variables],
            pythonpath=[
                str(SPECS),
                str(SPECS.parents[3] / "testing"),
                str(SPECS.parents[3] / "testing" / "libraries"),
                str(SPECS / "libraries"),
            ],
        )
    finally:
        os.environ["PATH"] = old_path
    return ExecutionResult(str(output)).suite


def test_adopted_cleanup_at_run_root_sees_a_child_suite_project_and_fails_naming_its_orphan(tmp_path: Path) -> None:
    suite = run_parent_child(tmp_path, orphan=True)

    assert suite.status == "FAIL"
    assert "ClusterQueue proj-a" in suite.message


def test_adopted_cleanup_at_run_root_passes_when_the_child_suite_project_left_nothing(tmp_path: Path) -> None:
    suite = run_parent_child(tmp_path, orphan=False)

    assert suite.status == "PASS", suite.message


def test_queue_reads_use_list_verbs_the_e2e_identity_is_granted() -> None:
    """The E2E ClusterRole grants only list on queues, so a named get would read as Forbidden after a healthy delete."""
    source = (SPECS / "libraries" / "ProjectDeletion.py").read_text()

    assert '"clusterqueues.kueue.x-k8s.io", name' not in source
    assert "--field-selector=metadata.name=" in source


def test_stalled_project_api_read_is_reported_not_verified_instead_of_aborting() -> None:
    def stalled(*args: object) -> None:
        raise RuntimeError("Keyword timeout 4 seconds exceeded.")

    note = project_leftover_after_read(stalled, "p1", 4.0)

    assert note is not None and "project p1" in note and "not verified" in note and "timeout" in note


def test_project_that_reads_as_deleted_has_no_leftover() -> None:
    assert project_leftover_after_read(lambda *args: None, "p1", 4.0) is None


def test_deadline_reports_the_last_observed_orphan_not_an_exhausted_budget() -> None:
    world = FakeWorld(queue_from=0)

    def observing(time_left: Callable[[], float]) -> list[str]:
        if time_left() <= 0:
            return ["namespace proj-a (not verified: settle budget exhausted)"]
        return world.leftovers()

    with pytest.raises(AssertionError) as error:
        assert_resources_settle_absent(observing, 30, 20, 7, clock=world.clock, sleep=world.sleep)

    assert "ClusterQueue proj-a" in str(error.value)
    assert "exhausted" not in str(error.value)


def test_orphan_after_every_api_deletion_is_confirmed_still_restores_the_donor_quota(tmp_path: Path) -> None:
    suite = run_parent_child(tmp_path, orphan=True)

    assert suite.status == "FAIL"
    calls = (tmp_path / "calls.txt").read_text().split()
    assert calls == ["restored"]


def test_project_read_timeout_never_exceeds_the_remaining_budget() -> None:
    seen: list[str] = []

    project_leftover_after_read(lambda *args: seen.append(args[2]), "p1", 0.25)

    assert seen == ["250 milliseconds"]


def test_clean_poll_that_finishes_after_the_deadline_is_not_accepted() -> None:
    world = FakeWorld()

    def slow_clean_poll(time_left: Callable[[], float]) -> list[str]:
        world.now += 21
        return []

    with pytest.raises(AssertionError, match="not verified: the last poll finished 1s past the 20s budget"):
        assert_resources_settle_absent(slow_clean_poll, 0, 20, 2, clock=world.clock, sleep=world.sleep)


def test_orphan_seen_by_a_poll_that_finishes_late_is_still_named() -> None:
    world = FakeWorld()

    def slow_orphan_poll(time_left: Callable[[], float]) -> list[str]:
        world.now += 21
        return ["ClusterQueue proj-a"]

    with pytest.raises(AssertionError, match="ClusterQueue proj-a"):
        assert_resources_settle_absent(slow_orphan_poll, 0, 20, 2, clock=world.clock, sleep=world.sleep)


def test_project_read_keyword_is_flattened_to_keep_poll_trees_out_of_the_result() -> None:
    source = (SPECS / "resources" / "common" / "airm_resource_cleanup.resource").read_text()
    block = source.split("Project Should Be Gone Within Read Budget\n", 1)[1].split("\n\n", 1)[0]

    assert "robot:flatten" in block


def test_tracked_project_with_no_registered_name_is_reported_unverified_not_settled() -> None:
    with pytest.raises(
        AssertionError, match=r"not verified: no name was registered for tracked project\(s\) \['never-remembered'\]"
    ):
        settle_registered_project_deletion(["never-remembered"], settle_seconds=0, timeout_seconds=1)


def test_ui_project_tracking_registers_the_name_it_tracks() -> None:
    source = (SPECS.parents[2] / "ui" / "airm" / "specs" / "resources" / "projects.resource").read_text()
    block = source.split("Track created project for cleanup\n", 1)[1][:900]

    assert "Track Project For Cleanup" in block
    assert "Remember Project Name    ${project_id}    ${project_name}" in block


def test_second_clean_poll_completing_at_21s_with_a_20s_budget_is_rejected() -> None:
    world = FakeWorld()
    polls = [0]

    def poll(time_left: Callable[[], float]) -> list[str]:
        polls[0] += 1
        if polls[0] == 2:
            world.now = 21
        return []

    with pytest.raises(AssertionError, match="not verified"):
        assert_resources_settle_absent(poll, 10, 20, 2, clock=world.clock, sleep=world.sleep)


GENERIC_DISPATCHER_SUITE = """
*** Settings ***
Resource            {resource}
Library             OperatingSystem
Suite Teardown      Create File    {ids_file}    ${{CREATED_PROJECT_IDS}}

*** Variables ***
${{ORPHAN}}           {orphan}

*** Test Cases ***
Tracked project is cleaned up twice
    Track Project For Cleanup    p1
    Run Keyword And Ignore Error    Clean Up All Tracked Resources
    Append To File    {ids_file}.after_first    ${{CREATED_PROJECT_IDS}}
    VAR    ${{ORPHAN}}    ${{False}}    scope=SUITE
    Clean Up All Tracked Resources

*** Keywords ***
Delete project
    [Arguments]    ${{project_id}}    ${{expected_status}}=any
    No Operation

Settle Project Deletion
    [Arguments]    ${{project_ids}}
    IF    ${{ORPHAN}}    Fail    ClusterQueue proj-a exists
"""


LIBRARY_PATHS = [str(SPECS.parents[3] / "testing" / "libraries")]


def run_generic_dispatcher(tmp_path: Path, orphan: bool) -> Any:
    suite = tmp_path / "generic.robot"
    resource = SPECS.parents[3] / "testing" / "resources" / "resource_tracking.resource"
    suite.write_text(GENERIC_DISPATCHER_SUITE.format(resource=resource, ids_file=tmp_path / "ids.txt", orphan=orphan))
    output = tmp_path / "output.xml"
    robot.run(
        str(suite), output=str(output), log="NONE", report="NONE", stdout=None, stderr=None, pythonpath=LIBRARY_PATHS
    )
    return ExecutionResult(str(output)).suite.tests[0]


def test_generic_dispatcher_keeps_ids_when_settlement_fails_and_retries_them(tmp_path: Path) -> None:
    test = run_generic_dispatcher(tmp_path, orphan=True)
    messages = all_messages(test)

    assert (tmp_path / "ids.txt.after_first").read_text() == "['p1']"
    assert "PROJECT cleanup complete" in messages
    assert test.status == "PASS", test.message
    assert (tmp_path / "ids.txt").read_text() == "[]"


def test_generic_dispatcher_fails_the_teardown_naming_the_orphan(tmp_path: Path) -> None:
    suite = tmp_path / "generic_fail.robot"
    resource = SPECS.parents[3] / "testing" / "resources" / "resource_tracking.resource"
    suite.write_text(
        "*** Settings ***\n"
        f"Resource    {resource}\n"
        "Test Teardown    Clean Up All Tracked Resources\n\n"
        "*** Test Cases ***\n"
        "Orphan\n"
        "    Track Project For Cleanup    p1\n\n"
        "*** Keywords ***\n"
        "Delete project\n"
        "    [Arguments]    ${project_id}    ${expected_status}=any\n"
        "    No Operation\n\n"
        "Settle Project Deletion\n"
        "    [Arguments]    ${project_ids}\n"
        "    Fail    ClusterQueue proj-a exists\n"
    )
    output = tmp_path / "output.xml"
    robot.run(
        str(suite), output=str(output), log="NONE", report="NONE", stdout=None, stderr=None, pythonpath=LIBRARY_PATHS
    )
    test = ExecutionResult(str(output)).suite.tests[0]

    assert test.status == "FAIL"
    assert "ClusterQueue proj-a" in test.message
    assert "ids kept for retry: ['p1']" in test.message
    assert "Project cleanup complete" not in all_messages(test)


def test_adopted_outcome_keeps_every_id_on_a_settle_failure_but_restores_the_donor() -> None:
    outcome = adopted_cleanup_outcome(["a", "b"], [], "ClusterQueue proj-a exists")

    assert outcome["still_adopted"] == ["a", "b"]
    assert outcome["restore_donor"] is True and outcome["record_evidence"] is False
    assert outcome["failures"] == ["ClusterQueue proj-a exists"]


def test_adopted_outcome_keeps_the_donor_lowered_while_an_api_deletion_is_pending() -> None:
    outcome = adopted_cleanup_outcome(["a", "b"], ["b"], "")

    assert outcome["still_adopted"] == ["b"]
    assert outcome["restore_donor"] is False and outcome["record_evidence"] is True


def test_adopted_outcome_is_clean_when_everything_is_confirmed_and_settled() -> None:
    outcome = adopted_cleanup_outcome(["a"], [], "")

    assert outcome == {"still_adopted": [], "restore_donor": True, "record_evidence": False, "failures": []}


def test_adopted_outcome_reports_a_pending_deletion_in_the_words_every_project_cleanup_uses() -> None:
    """The run reconciler recognises the slow-deletion race by this text, so it must not drift from the shared one."""
    causes = ["b: DELETE 204; Resource still exists (status 200): 200 != 404"]
    outcome = adopted_cleanup_outcome(["a", "b"], ["b"], "", causes)

    assert outcome["failures"] == [unconfirmed_deletion_failure(["b"], causes)]


seen_runner: list = []


def _kubectl_returning(
    monkeypatch: pytest.MonkeyPatch, *, returncode: int = 0, stdout: str = "", stderr: str = ""
) -> list[dict]:
    seen: list[dict] = []

    def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        seen.append({"command": command, **kwargs})
        return subprocess.CompletedProcess(command, returncode, stdout, stderr)

    monkeypatch.setattr(subprocess, "run", fake_run)
    seen_runner.append(fake_run)
    return seen


def test_a_cluster_queue_that_reads_as_gone_passes_with_a_bounded_read(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _kubectl_returning(monkeypatch)

    cluster_queue_should_be_absent_now("proj-a", runner=seen_runner[-1])

    assert seen[0]["timeout"] > 0 and any(arg.startswith("--request-timeout") for arg in seen[0]["command"])


def test_a_cluster_queue_that_still_exists_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    _kubectl_returning(monkeypatch, stdout="clusterqueue.kueue.x-k8s.io/proj-a\n")

    with pytest.raises(AssertionError, match="ClusterQueue proj-a"):
        cluster_queue_should_be_absent_now("proj-a", runner=seen_runner[-1])


def test_an_unreadable_cluster_is_never_taken_for_an_absent_cluster_queue(monkeypatch: pytest.MonkeyPatch) -> None:
    _kubectl_returning(monkeypatch, returncode=1, stderr="Forbidden")

    with pytest.raises(AssertionError, match="not verified"):
        cluster_queue_should_be_absent_now("proj-a", runner=seen_runner[-1])


def test_a_ready_queue_configuration_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _kubectl_returning(monkeypatch, stdout="READY")

    queue_configuration_should_be_ready_now()

    assert seen[0]["timeout"] > 0


@pytest.mark.parametrize(
    ("returncode", "stdout", "message"),
    [(0, "FAILED", "FAILED, not READY"), (0, "", "empty, not READY"), (1, "", "Cannot read")],
)
def test_a_queue_configuration_that_is_not_ready_or_unreadable_fails(
    monkeypatch: pytest.MonkeyPatch, returncode: int, stdout: str, message: str
) -> None:
    _kubectl_returning(monkeypatch, returncode=returncode, stdout=stdout, stderr="Forbidden")

    with pytest.raises(AssertionError, match=message):
        queue_configuration_should_be_ready_now()


def test_a_stalled_queue_configuration_read_is_killed(monkeypatch: pytest.MonkeyPatch) -> None:
    def stalled(command: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        raise subprocess.TimeoutExpired(command, float(kwargs["timeout"]))  # type: ignore[arg-type]

    monkeypatch.setattr(subprocess, "run", stalled)

    with pytest.raises(AssertionError, match="Cannot read the queue configuration"):
        queue_configuration_should_be_ready_now()


def _timeout_recording_runner(timeouts: list[float], stdout: str) -> Callable[..., subprocess.CompletedProcess]:
    def runner(command: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        timeouts.append(float(kwargs["timeout"]))  # type: ignore[arg-type]
        return subprocess.CompletedProcess(command, 0, stdout, "")

    return runner


def test_a_cluster_queue_read_is_capped_by_the_remaining_settle_budget() -> None:
    timeouts: list[float] = []

    cluster_queue_should_be_absent_now("proj-a", _timeout_recording_runner(timeouts, ""), lambda: 3.0)

    assert timeouts == [3.0]


def test_a_queue_configuration_read_is_capped_by_the_remaining_settle_budget() -> None:
    timeouts: list[float] = []

    queue_configuration_should_be_ready_now(_timeout_recording_runner(timeouts, "READY"), lambda: 3.0)

    assert timeouts == [3.0]


def test_a_queue_configuration_read_with_no_budget_left_is_not_started() -> None:
    timeouts: list[float] = []

    with pytest.raises(AssertionError, match="budget exhausted"):
        queue_configuration_should_be_ready_now(_timeout_recording_runner(timeouts, "READY"), lambda: 0.0)

    assert timeouts == []


def test_no_queue_configuration_read_in_the_settle_wait_outlives_its_deadline() -> None:
    world = FakeWorld()
    timeouts: list[float] = []

    with pytest.raises(AssertionError):
        queue_configuration_should_settle_ready(
            30, 25, 7, clock=world.clock, sleep=world.sleep, runner=_timeout_recording_runner(timeouts, "READY")
        )

    assert timeouts and all(t <= 10.0 for t in timeouts) and timeouts[-1] < 10.0


def _scripted_kubectl(
    monkeypatch: pytest.MonkeyPatch, outputs: list[str]
) -> tuple[list[float], Callable[..., subprocess.CompletedProcess]]:
    reads: list[float] = []

    def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        reads.append(0)
        return subprocess.CompletedProcess(command, 0, outputs[min(len(reads) - 1, len(outputs) - 1)], "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    return reads, fake_run


def test_a_cluster_queue_recreated_after_one_clean_read_fails_the_settle_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    world = FakeWorld()
    _, runner = _scripted_kubectl(monkeypatch, ["", "clusterqueue.kueue.x-k8s.io/proj-a\n"])

    with pytest.raises(AssertionError, match="ClusterQueue proj-a"):
        cluster_queue_should_settle_absent("proj-a", 30, 60, 2, clock=world.clock, sleep=world.sleep, runner=runner)


def test_a_cluster_queue_that_stays_absent_passes_the_settle_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    world = FakeWorld()
    reads, runner = _scripted_kubectl(monkeypatch, [""])

    cluster_queue_should_settle_absent("proj-a", 30, 120, 2, clock=world.clock, sleep=world.sleep, runner=runner)

    assert len(reads) > 1 and world.now >= 30


def test_a_queue_configuration_that_turns_failed_inside_the_window_fails_the_settle_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = FakeWorld()
    _scripted_kubectl(monkeypatch, ["READY", "READY", "FAILED"])

    with pytest.raises(AssertionError, match="FAILED"):
        queue_configuration_should_settle_ready(30, 40, 2, clock=world.clock, sleep=world.sleep)


def test_a_queue_configuration_that_stays_ready_passes_the_settle_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    world = FakeWorld()
    _scripted_kubectl(monkeypatch, ["READY"])

    queue_configuration_should_settle_ready(30, 120, 2, clock=world.clock, sleep=world.sleep)

    assert world.now >= 30


def test_a_standing_environment_keeps_its_adopted_projects_and_restores_no_donor(tmp_path: Path) -> None:
    suite = run_parent_child(tmp_path, orphan=False, variables=("KEEP_ADOPTED_PROJECTS:True",))

    assert suite.status == "PASS", suite.message
    assert not (tmp_path / "deletes.txt").exists(), "a kept project was deleted"
    assert not (tmp_path / "calls.txt").exists(), "the donor's quota was restored while kept projects hold theirs"


def test_a_donor_configured_alongside_kept_projects_still_gets_its_quota_back(tmp_path: Path) -> None:
    """Teardown never strands a lowered donor: with one configured it deletes the projects and restores it.

    The exception to keeping projects, so it guards only the donor check in that decision: it expects
    what teardown did before projects could be kept, and so passes with the keeping reverted too.
    """
    suite = run_parent_child(
        tmp_path, orphan=False, variables=("KEEP_ADOPTED_PROJECTS:True", "QUOTA_HEADROOM_PROJECT:donor")
    )

    assert suite.status == "PASS", suite.message
    assert (tmp_path / "deletes.txt").read_text().split() == ["deleted"]
    assert (tmp_path / "calls.txt").read_text().split() == ["restored"]


HEADROOM_SETUP_SUITE = """
*** Settings ***
Resource            {resource}
Library             OperatingSystem
Suite Setup         Free quota headroom for this run

*** Test Cases ***
A run starts
    No Operation

*** Keywords ***
Free Quota Headroom For Run
    [Arguments]    @{{arguments}}
    Append To File    {calls_file}    lowered\\n
"""


def run_headroom_setup(tmp_path: Path, variables: tuple[str, ...]) -> Any:
    suite_file = tmp_path / "setup.robot"
    suite_file.write_text(
        HEADROOM_SETUP_SUITE.format(
            resource=SPECS / "resources" / "airm_projects.resource", calls_file=tmp_path / "calls.txt"
        )
    )
    output = tmp_path / "output.xml"
    robot.run(
        str(suite_file),
        output=str(output),
        log="NONE",
        report="NONE",
        stdout=None,
        stderr=None,
        variable=list(variables),
        pythonpath=[
            str(SPECS),
            str(SPECS.parents[3] / "testing"),
            str(SPECS.parents[3] / "testing" / "libraries"),
            str(SPECS / "libraries"),
        ],
    )
    return ExecutionResult(str(output)).suite


def test_a_run_that_keeps_its_projects_refuses_to_lower_a_donor_before_touching_it(tmp_path: Path) -> None:
    suite = run_headroom_setup(tmp_path, ("KEEP_ADOPTED_PROJECTS:True", "QUOTA_HEADROOM_PROJECT:donor"))

    assert suite.status == "FAIL"
    assert "cannot be combined" in suite.setup.message
    assert not (tmp_path / "calls.txt").exists(), "the donor was lowered before the refusal"


DIRECT_HEADROOM_SUITE = """
*** Settings ***
Resource            {resource}

*** Test Cases ***
A scenario asks the donor for its own footprint
    Free Quota Headroom For Run    ${{QUOTA_HEADROOM_PROJECT}}    100    100    100    0    force=${{True}}

*** Keywords ***
Get projects
    [Arguments]    &{{ignored}}
    Fail    the donor was read: it would have been lowered
"""


def test_a_scenario_that_lowers_the_donor_itself_is_refused_when_the_run_keeps_its_projects(tmp_path: Path) -> None:
    """The refusal lives in the keyword that lowers the donor, so a caller that skips the setup still gets it."""
    suite_file = tmp_path / "direct.robot"
    suite_file.write_text(DIRECT_HEADROOM_SUITE.format(resource=SPECS / "resources" / "airm_projects.resource"))
    output = tmp_path / "output.xml"
    robot.run(
        str(suite_file),
        output=str(output),
        log="NONE",
        report="NONE",
        stdout=None,
        stderr=None,
        variable=["KEEP_ADOPTED_PROJECTS:True", "QUOTA_HEADROOM_PROJECT:donor"],
        pythonpath=[
            str(SPECS),
            str(SPECS.parents[3] / "testing"),
            str(SPECS.parents[3] / "testing" / "libraries"),
            str(SPECS / "libraries"),
        ],
    )
    test = ExecutionResult(str(output)).suite.tests[0]
    assert test.status == "FAIL"
    assert "cannot be combined" in test.message, test.message


@pytest.mark.parametrize(
    "variables",
    [("QUOTA_HEADROOM_PROJECT:donor",), ("KEEP_ADOPTED_PROJECTS:True",)],
    ids=["donor-without-keeping", "keeping-without-donor"],
)
def test_either_option_alone_lets_the_run_start(tmp_path: Path, variables: tuple[str, ...]) -> None:
    suite = run_headroom_setup(tmp_path, variables)

    assert suite.status == "PASS", suite.setup.message
    assert (tmp_path / "calls.txt").read_text().split() == ["lowered"]


@pytest.mark.parametrize(
    ("value", "kept"),
    [
        ("True", True),
        ("true", True),
        ("yes", True),
        ("on", True),
        ("1", True),
        ("False", False),
        ("false", False),
        ("no", False),
        ("off", False),
        ("0", False),
        ("", False),
    ],
)
def test_keeping_projects_reads_any_common_spelling_of_true_or_false(tmp_path: Path, value: str, kept: bool) -> None:
    """A lowercase "false" from a shell must not stop the run, and "0" must not keep the projects."""
    suite = run_parent_child(tmp_path, orphan=False, variables=(f"KEEP_ADOPTED_PROJECTS:{value}",))

    assert suite.status == "PASS", suite.message
    assert (tmp_path / "deletes.txt").exists() is not kept


def test_a_keep_value_that_is_neither_true_nor_false_stops_the_run_rather_than_guessing(tmp_path: Path) -> None:
    suite = run_headroom_setup(tmp_path, ("KEEP_ADOPTED_PROJECTS:maybe",))

    assert suite.status == "FAIL"
    assert "must be true or false" in suite.setup.message


EXPLICIT_DONOR_SUITE = DIRECT_HEADROOM_SUITE.replace("${{QUOTA_HEADROOM_PROJECT}}", "demo")


def test_a_donor_named_directly_is_refused_when_the_run_keeps_its_projects_and_configures_none(
    tmp_path: Path,
) -> None:
    """Teardown restores only the configured donor, so a loan from a donor named directly would never come back."""
    assert EXPLICIT_DONOR_SUITE != DIRECT_HEADROOM_SUITE
    suite_file = tmp_path / "explicit.robot"
    suite_file.write_text(EXPLICIT_DONOR_SUITE.format(resource=SPECS / "resources" / "airm_projects.resource"))
    output = tmp_path / "output.xml"
    robot.run(
        str(suite_file),
        output=str(output),
        log="NONE",
        report="NONE",
        stdout=None,
        stderr=None,
        variable=["KEEP_ADOPTED_PROJECTS:True", "QUOTA_HEADROOM_PROJECT:"],
        pythonpath=[
            str(SPECS),
            str(SPECS.parents[3] / "testing"),
            str(SPECS.parents[3] / "testing" / "libraries"),
            str(SPECS / "libraries"),
        ],
    )
    test = ExecutionResult(str(output)).suite.tests[0]
    assert test.status == "FAIL"
    assert "cannot be combined" in test.message, test.message


CATALOG_SETUP_SUITE = """
*** Settings ***
Resource            {resource}
Library             OperatingSystem
Suite Setup         Setup AIM catalog testing

*** Test Cases ***
A catalog run starts
    No Operation

*** Keywords ***
Get projects
    [Arguments]    &{{ignored}}
    Fail    no API here: the stale-project sweep tolerates it

Free Quota Headroom For Run
    [Arguments]    @{{arguments}}
    Append To File    {calls_file}    lowered\\n
    Fail    stop here: only the order up to the donor matters
"""


def test_the_catalog_suite_on_its_own_refuses_a_donor_before_touching_it_when_projects_are_kept(
    tmp_path: Path,
) -> None:
    """The catalog suite lowers the donor itself, before the run-level setup would refuse."""
    aiwb_specs = SPECS.parents[1] / "aiwb" / "specs"
    suite_file = tmp_path / "catalog.robot"
    suite_file.write_text(
        CATALOG_SETUP_SUITE.format(
            resource=aiwb_specs / "resources" / "aim_catalog.resource", calls_file=tmp_path / "calls.txt"
        )
    )
    output = tmp_path / "output.xml"
    robot.run(
        str(suite_file),
        output=str(output),
        log="NONE",
        report="NONE",
        stdout=None,
        stderr=None,
        variable=["KEEP_ADOPTED_PROJECTS:True", "QUOTA_HEADROOM_PROJECT:donor"],
        pythonpath=[
            str(aiwb_specs),
            str(SPECS),
            str(SPECS.parents[3] / "testing"),
            str(SPECS.parents[3] / "testing" / "libraries"),
            str(aiwb_specs / "libraries"),
            str(SPECS / "libraries"),
        ],
    )
    suite = ExecutionResult(str(output)).suite
    assert suite.status == "FAIL"
    assert "cannot be combined" in suite.setup.message, suite.setup.message
    assert not (tmp_path / "calls.txt").exists(), "the donor was lowered before the refusal"


PENDING_CHILD_SUITE = """
*** Settings ***
Resource            {resource}

*** Test Cases ***
Child suite leaves a project whose deletion it could not confirm
    Remember Project Name    p1    proj-a
    Track Project Pending Deletion    p1
"""


def test_a_run_that_keeps_its_projects_still_fails_on_a_project_left_mid_deletion(tmp_path: Path) -> None:
    """Keeping applies to shared fixtures; an unconfirmed deletion is still the run's own result."""
    suite = run_parent_child(
        tmp_path, orphan=True, variables=("KEEP_ADOPTED_PROJECTS:True",), child_suite=PENDING_CHILD_SUITE
    )

    assert suite.status == "FAIL"
    assert "ClusterQueue proj-a" in suite.message
    assert (tmp_path / "deletes.txt").read_text().split() == ["deleted"]


def test_a_run_that_keeps_its_projects_finishes_a_pending_deletion_and_passes(tmp_path: Path) -> None:
    suite = run_parent_child(
        tmp_path, orphan=False, variables=("KEEP_ADOPTED_PROJECTS:True",), child_suite=PENDING_CHILD_SUITE
    )

    assert suite.status == "PASS", suite.message
    assert (tmp_path / "deletes.txt").read_text().split() == ["deleted"]


DELETED_SHARED_PROJECT_CHILD_SUITE = """
*** Settings ***
Resource            {resource}

*** Test Cases ***
Child suite deletes a shared project it adopted
    Remember Project Name    p1    proj-a
    Track Adopted Project For Suite Cleanup    p1
    VAR    ${{TEST_PROJECT_ID}}    p1    scope=TEST
    Delete project request is sent

*** Keywords ***
Delete project
    [Arguments]    ${{project_id}}    ${{expected_status}}=any
    VAR    ${{response}}    ${{{{type('R', (), {{'status_code': 204}})()}}}}
    RETURN    ${{response}}
"""


def test_a_run_that_keeps_its_projects_still_verifies_the_cleanup_of_a_shared_project_a_test_deleted(
    tmp_path: Path,
) -> None:
    """A deleted shared project is no longer a fixture to keep, so its leftover queue still fails the run."""
    suite = run_parent_child(
        tmp_path, orphan=True, variables=("KEEP_ADOPTED_PROJECTS:True",), child_suite=DELETED_SHARED_PROJECT_CHILD_SUITE
    )

    assert suite.status == "FAIL"
    assert "ClusterQueue proj-a" in suite.message


TWO_ADOPTED_ONE_PENDING_CHILD_SUITE = """
*** Settings ***
Resource            {resource}

*** Test Cases ***
Child suite adopts two projects and leaves one mid-deletion
    Remember Project Name    p1    proj-a
    Track Adopted Project For Suite Cleanup    p1
    Remember Project Name    p2    proj-b
    Track Adopted Project For Suite Cleanup    p2
    Track Project Pending Deletion    p2
"""


def test_a_run_that_keeps_its_projects_deletes_only_the_one_left_mid_deletion(tmp_path: Path) -> None:
    """The kept projects are shared fixtures; only the deletion the run itself started is finished."""
    cleanup_suite = ADOPTED_CLEANUP_SUITE.replace("deleted\\n", "${{project_id}}\\n")
    assert cleanup_suite != ADOPTED_CLEANUP_SUITE
    suite = run_parent_child(
        tmp_path,
        orphan=False,
        variables=("KEEP_ADOPTED_PROJECTS:True",),
        child_suite=TWO_ADOPTED_ONE_PENDING_CHILD_SUITE,
        cleanup_suite=cleanup_suite,
    )

    assert suite.status == "PASS", suite.message
    assert (tmp_path / "deletes.txt").read_text().split() == ["p2"]


class _RunVariables:
    """The run's global variables, as BuiltIn reads and sets them."""

    def __init__(self, **variables: Any) -> None:
        self.variables = {f"${{{name}}}": value for name, value in variables.items()}

    def get_variable_value(self, name: str, default: Any = None) -> Any:
        return self.variables.get(name, default)

    def set_global_variable(self, name: str, value: Any) -> None:
        self.variables[name] = value


@pytest.mark.parametrize(
    ("project_id", "status", "adopted", "pending"),
    [
        ("p1", 204, ["p1"], ["p1"]),
        ("p1", 202, ["p1"], ["p1"]),
        ("p1", 403, ["p1"], None),
        ("p1", 404, ["p1"], None),
        ("p1", 409, ["p1"], None),
        ("p2", 204, ["p1"], None),
        ("p1", 204, None, None),
    ],
    ids=["accepted", "accepted-async", "forbidden", "not-found", "conflict", "not-adopted", "nothing-adopted"],
)
def test_only_an_accepted_deletion_of_an_adopted_project_is_recorded_as_pending(
    monkeypatch: pytest.MonkeyPatch, project_id: str, status: int, adopted: list[str] | None, pending: list[str] | None
) -> None:
    """A refused delete leaves the project a fixture to keep; one this run never adopted is not its to settle."""
    run = _RunVariables(ADOPTED_PROJECT_IDS=adopted)
    monkeypatch.setattr(AdoptedProjectCleanup, "BuiltIn", lambda: run)
    AdoptedProjectCleanup.record_accepted_deletion_of_adopted_project(project_id, status)
    AdoptedProjectCleanup.record_accepted_deletion_of_adopted_project(project_id, status)
    assert run.get_variable_value("${PROJECTS_PENDING_DELETION}") == pending
