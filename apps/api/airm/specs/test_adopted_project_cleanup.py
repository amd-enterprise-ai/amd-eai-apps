# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Tests for the adopted-project retention logic of the run-root
Clean Up Adopted Projects teardown.

An id must stay tracked until its deletion is confirmed. The keep/drop decision lives in
ids_pending_confirmed_deletion, the pure function the Robot keyword delegates to — see
libraries/AdoptedProjectCleanup.py for why it cannot be proven from Robot source text — and
most of the cases below exercise that function directly.

The pure function alone is not the whole guarantee, though. Between it and the observable
behaviour sit the keyword's TRY/EXCEPT, the single Run Keyword And Return Status that
produces the confirmation flag, the global-variable update and the final Fail. A regression
in any of those restores the leak while every pure-function case still passes, so the last
test runs the REAL keyword under Robot with stubbed project operations.
"""

import subprocess
import sys
from pathlib import Path

import pytest

SPECS = Path(__file__).resolve().parent
REPO_ROOT = SPECS.parents[3]
sys.path.insert(0, str(SPECS / "libraries"))

import AdoptedProjectCleanup  # noqa: E402
from AdoptedProjectCleanup import (  # noqa: E402
    ids_pending_confirmed_deletion,
    ids_the_teardown_deletes,
    keep_projects_setting,
    record_project_pending_deletion,
    refuse_a_donor_when_projects_are_kept,
)


def test_confirmed_deletions_are_dropped_from_the_pending_list() -> None:
    remaining = ids_pending_confirmed_deletion(["proj-a", "proj-b", "proj-c"], ["proj-a", "proj-c"])
    assert remaining == ["proj-b"]


def test_unconfirmed_ids_are_all_preserved() -> None:
    """No id was successfully deleted/verified this run — every one must stay tracked."""
    remaining = ids_pending_confirmed_deletion(["proj-a", "proj-b"], [])
    assert remaining == ["proj-a", "proj-b"]


def test_one_unconfirmed_id_does_not_keep_the_confirmed_ones_tracked() -> None:
    """A failure partway through the loop must not re-track ids already proven gone."""
    remaining = ids_pending_confirmed_deletion(["proj-a", "proj-b", "proj-c"], ["proj-a", "proj-b"])
    assert remaining == ["proj-c"]


def test_every_id_confirmed_clears_tracking() -> None:
    assert ids_pending_confirmed_deletion(["proj-a", "proj-b"], ["proj-b", "proj-a"]) == []


def test_original_order_is_preserved_for_the_next_run() -> None:
    adopted = ["proj-d", "proj-a", "proj-c", "proj-b"]
    assert ids_pending_confirmed_deletion(adopted, ["proj-c"]) == ["proj-d", "proj-a", "proj-b"]


def test_a_confirmed_id_that_was_never_adopted_is_ignored() -> None:
    """deleted_ids is built by the loop, but an unrelated entry must not drop a tracked id."""
    assert ids_pending_confirmed_deletion(["proj-a"], ["proj-z"]) == ["proj-a"]


_DRAIN_SUITE = """
*** Settings ***
Resource            resources/airm_projects.resource
Library             OperatingSystem
Library             Collections
# Run as a real Suite Teardown, which is where this keyword actually runs. It is not an
# incidental detail: Robot turns continue-on-failure on inside a teardown at every
# keyword-call depth, so statements after a failing one still execute there and nowhere
# else. Calling the keyword from a test body instead makes Fail propagate immediately,
# which hides every defect that only appears once execution continues past it.
Suite Teardown      Run Keywords    Clean Up Adopted Projects    AND    Record Remaining

*** Variables ***
${{CALLS}}            {calls}
${{UNCONFIRMED}}      proj-b

*** Keywords ***
# Local definitions win over the imported resource's, so the real Clean Up Adopted Projects
# body runs against these instead of a cluster.
Delete project
    [Arguments]    ${{project_id}}    ${{expected_status}}=any
    Append To File    ${{CALLS}}    delete:${{project_id}}\\n

Wait Until Project Deleted
    [Arguments]    ${{project_id}}    ${{timeout}}=1 min
    # The timeout is recorded, not just the call: it is the only observable that tells a
    # shared deadline apart from a fresh per-project window.
    Append To File    ${{CALLS}}    wait:${{project_id}}:${{timeout}}\\n
    IF    "${{project_id}}" == "${{UNCONFIRMED}}"
        Fail    simulated: the 404 never arrived for ${{project_id}}
    END

Resource Should Not Exist
    [Arguments]    ${{get_keyword}}    ${{resource_id}}
    Append To File    ${{CALLS}}    read:${{resource_id}}\\n
    IF    "${{resource_id}}" == "${{UNCONFIRMED}}"
        Fail    Resource still exists (status 200): 200 != 404
    END

Settle Project Deletion
    [Arguments]    ${{project_ids}}
    No Operation

Record Remaining
    # The configured budget as Robot resolved it. Reading it here, rather than inferring it
    # from the first granted timeout, keeps elapsed setup time out of the comparison.
    Append To File    ${{CALLS}}    budget:${{ADOPTED_CLEANUP_BUDGET}}\\n
    Append To File    ${{CALLS}}    remaining:${{ADOPTED_PROJECT_IDS}}\\n

*** Test Cases ***
One confirmed deletion, one unconfirmed, one confirmed after the failure
    VAR    @{{adopted}}    proj-a    ${{UNCONFIRMED}}    proj-c
    VAR    ${{ADOPTED_PROJECT_IDS}}    ${{adopted}}    scope=GLOBAL
"""


def test_the_keyword_retries_every_id_and_keeps_the_unconfirmed_one(tmp_path: Path) -> None:
    """The real Robot keyword, not the pure function it delegates to.

    Three adopted projects; the middle one's deletion is never confirmed. All three must
    still be attempted — a failure partway must not abandon the rest — the two confirmed ids
    must be dropped, the unconfirmed one must stay tracked for a later run, and the teardown
    must fail saying so rather than reporting success over a leak.

    It must also not *claim* success. This keyword runs as a teardown, where Robot's
    continue-on-failure is automatically on at every depth, so a statement after `Fail` still
    executes: a trailing success log would print "cleanup complete" on the line right after
    "Project deletion was not confirmed for: [...]". Read from `--debugfile`, Robot's
    plain-text log, rather than output.xml.
    """
    calls = tmp_path / "calls.txt"
    suite = tmp_path / "drain.robot"
    suite.write_text(_DRAIN_SUITE.format(calls=calls))

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "robot",
            "--pythonpath",
            ".",
            "--pythonpath",
            str(REPO_ROOT / "testing"),
            "--pythonpath",
            str(REPO_ROOT / "testing" / "libraries"),
            "--pythonpath",
            "libraries",
            "--outputdir",
            str(tmp_path / "results"),
            "--output",
            "NONE",
            "--log",
            "NONE",
            "--report",
            "NONE",
            "--debugfile",
            "debug.txt",
            str(suite),
        ],
        cwd=SPECS,
        capture_output=True,
        text=True,
        check=False,
    )
    # A failing suite teardown fails the run — that is the point of the Fail, and Robot
    # reports it as a failure of every test in the suite.
    assert result.returncode != 0, f"the teardown did not fail the run:\n{result.stdout}"
    # Named in the words every project cleanup uses, with what the DELETE got and what the wait saw,
    # so the run's reconciliation can recognise a deletion that was accepted but not finished in time.
    assert (
        "Project deletion was not confirmed for: ['proj-b']. Causes: proj-b: DELETE unknown; "
        "simulated: the 404 never arrived for proj-b"
    ) in result.stdout, result.stdout

    recorded = calls.read_text().splitlines()
    # Every id is attempted, including the two after the one that failed — and every delete
    # is issued before any wait. That second clause is the whole point of the two-pass
    # drain: deletion is asynchronous server-side, so batching the deletes lets them drain
    # concurrently and the run pays one confirmation window instead of one per project.
    # Asserted as `max(delete) < min(wait)` rather than a fixed interleaving: it is
    # order-free across ids, so it survives any reordering WITHIN a pass, while a revert to
    # a serial delete-then-wait loop fails it. A weaker per-id rule (each delete before its
    # own wait) is implied by this one and does not distinguish the two shapes.
    attempts = [call for call in recorded if call.startswith(("delete:", "wait:"))]
    waits = {call.split(":")[1]: float(call.split(":")[2]) for call in attempts if call.startswith("wait:")}
    for project_id in ("proj-a", "proj-b", "proj-c"):
        assert f"delete:{project_id}" in attempts, attempts
        assert project_id in waits, attempts
    # len plus membership closes the multiset: no id is deleted or waited on twice.
    assert len(attempts) == 6, attempts
    last_delete = max(index for index, call in enumerate(attempts) if call.startswith("delete:"))
    first_wait = min(index for index, call in enumerate(attempts) if call.startswith("wait:"))
    assert last_delete < first_wait, f"deletes must all be issued before any wait: {attempts}"

    # The waits are sequential, so a fresh per-project window would let N blocked deletions
    # cost N x the budget. They draw down ONE deadline instead, which is observable exactly
    # here: each successive timeout is strictly smaller than the last. A per-project window
    # hands every project the identical full value and fails the strict decrease.
    granted = [waits[project_id] for project_id in ("proj-a", "proj-b", "proj-c")]
    # A floor on the CONFIGURED budget, read as Robot resolved it — not inferred from
    # granted[0], which is the budget minus the setup time elapsed before the first wait, so
    # an exactly-180 budget would grant 179.99 and be wrongly rejected. The budget must not
    # drop below the 3 min this file already gives a project found mid-Deleting: a shared
    # fixed-name project's namespace finalizers routinely outlast a shorter window, and a
    # timeout here fails the whole run, so a shorter budget turns a green lane red while
    # deletion is still proceeding normally. Raising it stays green; this only catches a
    # shortening, and the exact 3 min is itself accepted.
    (budget_line,) = [call for call in recorded if call.startswith("budget:")]
    configured_budget = float(budget_line.split(":", 1)[1])
    normal_deletion_window = 180.0
    assert configured_budget >= normal_deletion_window, (
        f"the confirmation budget must cover a normal fixed-name project deletion: {configured_budget}"
    )
    # The ceiling: the first wait draws from the configured budget, never more. Without it a
    # regression granting extra time per wait still satisfies the floor and the ordering.
    assert granted[0] <= configured_budget, f"the first wait exceeds the shared deadline: {granted}"
    assert granted[0] > granted[1] > granted[2], f"each wait must draw down one shared deadline: {granted}"
    # Only the unconfirmed id survives, so a later run still cleans it up.
    assert recorded[-1] == "remaining:['proj-b']", recorded

    # Robot's debug log records a skipped branch as START/END KEYWORD with no message, so
    # the keyword NAME appears either way. The discriminator is the emitted message line:
    # `- INFO - <text>` with no `START KEYWORD:` prefix. Matching the name alone would pass
    # against both the broken and the fixed keyword, which is no check at all.
    debug = (tmp_path / "results" / "debug.txt").read_text()
    emitted = [
        line.split(" - ", 2)[-1] for line in debug.splitlines() if " - INFO - " in line and "KEYWORD:" not in line
    ]
    assert any("Project deletion was not confirmed for: ['proj-b']" in line for line in debug.splitlines()), debug[
        -2000:
    ]
    # The run that just failed must not also announce that it completed.
    assert "Adopted project cleanup complete" not in emitted, (
        f"the teardown claimed completion after failing on an unconfirmed deletion: {emitted[-5:]}"
    )


def test_an_id_reached_after_the_budget_is_spent_still_gets_one_read(tmp_path: Path) -> None:
    """With the budget gone, each remaining id is still read once, so its failure says what the project was doing.

    A teardown that skipped them reported only that nobody looked, which no reader can tell apart from a
    refused deletion.
    """
    calls = tmp_path / "calls.txt"
    suite = tmp_path / "drain.robot"
    suite.write_text(_DRAIN_SUITE.format(calls=calls))
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "robot",
            "--pythonpath",
            ".",
            "--pythonpath",
            str(REPO_ROOT / "testing"),
            "--pythonpath",
            str(REPO_ROOT / "testing" / "libraries"),
            "--pythonpath",
            "libraries",
            "--variable",
            "ADOPTED_CLEANUP_BUDGET:0",
            "--outputdir",
            str(tmp_path / "results"),
            "--output",
            "NONE",
            "--log",
            "NONE",
            "--report",
            "NONE",
            str(suite),
        ],
        cwd=SPECS,
        capture_output=True,
        text=True,
        check=False,
    )
    attempts = [call for call in calls.read_text().splitlines() if call.startswith(("wait:", "read:"))]
    # One read each and no poll: a poll pauses between attempts, which adds up across every id left.
    assert attempts == ["read:proj-a", "read:proj-b", "read:proj-c"], attempts
    assert "Causes: proj-b: DELETE unknown; Resource still exists (status 200): 200 != 404" in result.stdout, (
        result.stdout
    )
    assert "remaining:['proj-b']" in calls.read_text(), calls.read_text()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("true", True),
        (" Yes ", True),
        ("ON", True),
        ("1", True),
        (True, True),
        ("false", False),
        ("no", False),
        ("off", False),
        ("0", False),
        ("", False),
        (False, False),
    ],
)
def test_the_keep_setting_reads_every_common_spelling(value: object, expected: bool) -> None:
    assert keep_projects_setting(value) is expected


@pytest.mark.parametrize("value", ["maybe", "2", "keep"])
def test_an_unknown_keep_setting_stops_the_run_rather_than_guessing(value: str) -> None:
    with pytest.raises(ValueError, match="must be true or false"):
        keep_projects_setting(value)


class _Variables:
    """Robot's global variable scope, as much of it as the cleanup library uses."""

    def __init__(self) -> None:
        self.values: dict = {}

    def get_variable_value(self, name, default=None):
        return self.values.get(name, default)

    def set_global_variable(self, name, value):
        self.values[name] = value

    def log(self, *_args):
        return None


@pytest.fixture
def variables(monkeypatch: pytest.MonkeyPatch) -> _Variables:
    scope = _Variables()
    monkeypatch.setattr(AdoptedProjectCleanup, "BuiltIn", lambda: scope)
    return scope


def test_a_project_whose_deletion_was_attempted_is_recorded_once(variables: _Variables) -> None:
    for pid in ("proj-a", "proj-b", "proj-a"):
        record_project_pending_deletion(pid)
    assert variables.values["${PROJECTS_PENDING_DELETION}"] == ["proj-a", "proj-b"]


@pytest.mark.parametrize(
    ("keep", "donor", "expected"),
    [
        ("false", "", ["proj-a", "proj-b"]),
        ("true", "", ["proj-b"]),
        # A donor borrowed anyway gets its quota back only once every project is gone.
        ("true", "donor", ["proj-a", "proj-b"]),
    ],
    ids=["not-kept", "kept", "kept-with-donor"],
)
def test_the_teardown_deletes_only_projects_already_being_removed_when_the_run_keeps_them(
    variables: _Variables, keep: str, donor: str, expected: list[str]
) -> None:
    record_project_pending_deletion("proj-b")
    assert ids_the_teardown_deletes(["proj-a", "proj-b"], keep, donor) == expected


def test_a_kept_run_with_nothing_being_removed_deletes_nothing(variables: _Variables) -> None:
    """None, not an empty list: the teardown then also leaves the donor alone."""
    assert ids_the_teardown_deletes(["proj-a"], "true", "") is None


@pytest.mark.parametrize(
    ("keep", "donor", "refused"), [("true", "donor", True), ("true", "", False), ("false", "donor", False)]
)
def test_a_run_that_keeps_its_projects_may_not_borrow_a_donor(keep: str, donor: str, refused: bool) -> None:
    if refused:
        with pytest.raises(AssertionError, match="cannot be combined"):
            refuse_a_donor_when_projects_are_kept(keep, donor)
    else:
        refuse_a_donor_when_projects_are_kept(keep, donor)
