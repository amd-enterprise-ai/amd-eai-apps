# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Tests for the adopted-project confirmed-deletion logic in Clean Up Adopted Projects.

The run-root teardown must not drop an id from ADOPTED_PROJECT_IDS until that project's deletion
is confirmed (a bounded wait for 404). If it drops one anyway, a project whose delete or verify
failed is forgotten and never cleaned up by a later run — silently leaking a shared project into
the cluster.

Two layers, because the decision and the wiring around it fail differently:

* the decisions are Python and exercised directly: ``confirm_deletions_within_budget`` (which ids
  were confirmed, against one shared deadline, with a single read once it is spent),
  ``ids_pending_confirmed_deletion`` and ``adopted_cleanup_outcome``;
* the Robot keyword's data flow is pinned over the parsed model: the confirmed ids must be the
  ones the Python keyword returned, never recorded by Robot statements around a wait, because
  Robot's teardown continue-on-failure runs statements after a failing one. Asserted over the
  parsed model rather than the source text so a keyword named in a comment or in
  ``[Documentation]`` cannot satisfy — or falsely trip — any assertion here.
"""

from __future__ import annotations

import importlib.util
import pathlib
import sys
from collections.abc import Callable, Iterable
from typing import Any

from robot.api import get_resource_model
from robot.parsing.model.blocks import For, If, Keyword, Try
from robot.parsing.model.statements import KeywordCall, Var

_SPECS = pathlib.Path(__file__).resolve().parent
_LIBRARY = _SPECS / "libraries" / "AdoptedProjectCleanup.py"
_SPEC = importlib.util.spec_from_file_location("AdoptedProjectCleanup", _LIBRARY)
assert _SPEC is not None and _SPEC.loader is not None
adopted_project_cleanup = importlib.util.module_from_spec(_SPEC)
sys.modules.setdefault("AdoptedProjectCleanup", adopted_project_cleanup)
_SPEC.loader.exec_module(adopted_project_cleanup)

ids_pending_confirmed_deletion = adopted_project_cleanup.ids_pending_confirmed_deletion
adopted_cleanup_outcome = adopted_project_cleanup.adopted_cleanup_outcome

_DELETION_SPEC = importlib.util.spec_from_file_location(
    "ProjectDeletion", pathlib.Path(__file__).resolve().parent / "libraries" / "ProjectDeletion.py"
)
assert _DELETION_SPEC is not None and _DELETION_SPEC.loader is not None
project_deletion = importlib.util.module_from_spec(_DELETION_SPEC)
_DELETION_SPEC.loader.exec_module(project_deletion)
confirm_deletions_within_budget = project_deletion.confirm_deletions_within_budget

_PROJECTS_RESOURCE = _SPECS / "resources" / "airm_projects.resource"
_CLEANUP_KEYWORD = "Clean Up Adopted Projects"


def _normalize(name: str) -> str:
    """Collapses a keyword name the way Robot compares them: no case, space or underscore."""
    return (name or "").replace(" ", "").replace("_", "").lower()


def _keyword(resource: pathlib.Path, name: str) -> Keyword:
    model = get_resource_model(resource)
    for section in model.sections:
        for node in section.body:
            if isinstance(node, Keyword) and node.name == name:
                return node
    raise AssertionError(f"{name!r} not found in {resource.name}")


def _calls(body: Iterable[Any]) -> list[KeywordCall]:
    """Every KeywordCall in a body, descending into FOR, IF and TRY branches.

    Robot links IF chains through .orelse but TRY chains through .next, so a walk
    following only one attribute stops at the block body and never sees the branches —
    which is exactly where a relocated statement would hide from these guards.
    """
    found: list[KeywordCall] = []
    for child in body:
        if isinstance(child, KeywordCall):
            found.append(child)
        elif isinstance(child, (For, If, Try)):
            branch: Any = child
            while branch is not None:
                found.extend(_calls(branch.body))
                branch = getattr(branch, "orelse", None) or getattr(branch, "next", None)
    return found


def _if_blocks(body: Iterable[Any]) -> list[If]:
    """Every IF block in a body, at any depth, including ones inside other branches."""
    found: list[If] = []
    for child in body:
        if isinstance(child, If):
            found.append(child)
        if isinstance(child, (For, If, Try)):
            branch: Any = child
            while branch is not None:
                found.extend(_if_blocks(branch.body))
                branch = getattr(branch, "orelse", None) or getattr(branch, "next", None)
    return found


def _bare(name: str) -> str:
    """A variable reference reduced to its name, ignoring sigil and decoration.

    ``@{deleted_ids}`` at the assignment and ``${deleted_ids}`` at the use site are the
    same variable; comparing the raw spellings would report a false mismatch.
    """
    return _normalize(name).rstrip("=").lstrip("$@&").strip("{}")


def _assigned_by(calls: list[KeywordCall], keyword_name: str, argument: str | None = None) -> str:
    """The single variable the named keyword assigns, reduced to a bare name.

    Resolving by data flow rather than by spelling: an assertion that named
    ``${confirmed}`` or ``${adopted}`` literally would pass a rename while missing the
    swap it exists to catch. ``argument`` disambiguates when the same keyword is called
    more than once, by naming what that call must have been given.
    """
    matches = [call for call in calls if _normalize(call.keyword) == keyword_name]
    if argument is not None:
        matches = [call for call in matches if any(_bare(a) == argument for a in call.args)]
    assert len(matches) == 1, (
        f"expected exactly one {keyword_name!r} call{'' if argument is None else f' on {argument}'}, found {len(matches)}"
    )
    targets = [_bare(target) for target in matches[0].assign]
    assert len(targets) == 1, f"{keyword_name!r} must assign exactly one variable: {matches[0].assign}"
    return targets[0]


def test_any_unconfirmed_deletion_fails_the_teardown():
    """The teardown fails whenever the Python decision reports a failure, never on a size threshold.

    A single unconfirmed deletion is already a leaked shared project. The failures come from
    ``adopted_cleanup_outcome`` (one for any pending id), so the Robot branch must key on them
    rather than on a count a later edit could raise above zero.
    """
    keyword = _keyword(_PROJECTS_RESOURCE, _CLEANUP_KEYWORD)
    calls = _calls(keyword.body)
    assert "adoptedcleanupoutcome" in [_normalize(call.keyword) for call in calls], (
        "the tracking, donor and failure decision must come from adopted_cleanup_outcome"
    )

    failing = [
        block
        for block in _if_blocks(keyword.body)
        if any(_normalize(call.keyword) == "fail" for call in _calls(block.body))
    ]
    assert len(failing) == 1, f"exactly one branch may fail the teardown, found {len(failing)}"
    assert _normalize(failing[0].condition or "") == _normalize("$outcome['failures']"), (
        f"the teardown must fail on the decision's failure text: condition={failing[0].condition!r}"
    )


def test_an_unconfirmed_id_always_produces_a_failure_in_the_decision():
    """Any pending id, and any settle error, yields its own failure."""
    assert len(adopted_cleanup_outcome(["a"], ["a"], "")["failures"]) == 1
    assert adopted_cleanup_outcome(["a"], [], "queue left")["failures"] == ["queue left"]
    assert len(adopted_cleanup_outcome(["a"], ["a"], "queue left")["failures"]) == 2
    assert not adopted_cleanup_outcome(["a"], [], "")["failures"]


def test_the_tracking_list_is_rewritten_from_the_decision_not_emptied():
    """The write-back must carry the decision's ids, not a freshly emptied list.

    The pending-ids helper still feeds the decision, and ADOPTED_PROJECT_IDS is rewritten only from
    the decision's ``still_adopted``, so swapping in an empty list cannot pass.
    """
    calls = _calls(_keyword(_PROJECTS_RESOURCE, _CLEANUP_KEYWORD).body)

    pending = [call for call in calls if _normalize(call.keyword) == "idspendingconfirmeddeletion"]
    assert len(pending) == 1, "the pending-ids decision must be made exactly once"
    decision = [call for call in calls if _normalize(call.keyword) == "adoptedcleanupoutcome"]
    assert len(decision) == 1, "the outcome decision must be made exactly once"
    fed = _bare(pending[0].assign[0]) if pending[0].assign else ""
    assert any(_bare(a) == fed for a in decision[0].args), "the decision must be fed the pending ids"

    setters = [call for call in calls if _normalize(call.keyword) in ("setglobalvariable", "setsuitevariable")]
    tracking = _normalize("${ADOPTED_PROJECT_IDS}")
    written = [call for call in setters if any(_normalize(a) == tracking for a in call.args)]
    assert written, f"ADOPTED_PROJECT_IDS must still be written back: {[c.args for c in setters]}"
    for call in written:
        assert any("outcome" in a and "still_adopted" in a for a in call.args[1:]), (
            f"ADOPTED_PROJECT_IDS must be rewritten from the decision, got {call.args}"
        )


def test_confirmed_ids_are_dropped_from_tracking():
    """A project whose deletion was confirmed is no longer tracked."""
    assert ids_pending_confirmed_deletion(["a", "b"], ["a", "b"]) == []


def test_unconfirmed_id_stays_tracked_so_a_later_run_retries_it():
    """An id missing from the confirmed list survives, whatever happened to its peers."""
    assert ids_pending_confirmed_deletion(["a", "b", "c"], ["a", "c"]) == ["b"]


def test_every_id_stays_tracked_when_nothing_was_confirmed():
    """A teardown that confirmed no deletion at all forgets nothing."""
    assert ids_pending_confirmed_deletion(["a", "b"], []) == ["a", "b"]


def test_pending_ids_keep_their_original_order():
    """Order is preserved so the retry attempts projects in the order they were adopted."""
    assert ids_pending_confirmed_deletion(["c", "a", "b"], []) == ["c", "a", "b"]


def test_a_confirmed_id_that_was_never_tracked_is_ignored():
    """Confirmations for untracked ids neither appear in nor disturb the result."""
    assert ids_pending_confirmed_deletion(["a"], ["a", "stranger"]) == []


def test_nothing_tracked_yields_nothing_pending():
    """An empty tracking list is already fully drained."""
    assert ids_pending_confirmed_deletion([], ["a"]) == []


def _var_source(keyword: Keyword, name: str) -> str:
    """What the keyword's ``VAR`` statement for ``name`` is built from, normalized."""
    for node in keyword.body:
        if isinstance(node, Var) and _bare(node.name) == _bare(name):
            return _normalize(" ".join(node.value))
    raise AssertionError(f"no VAR for {name} in {keyword.name}")


def test_the_confirmed_ids_come_from_the_python_confirmation_not_from_robot_statements():
    """Robot's teardown continue-on-failure runs statements after a failing wait, so a Robot-side append could
    record a deletion that never completed. The confirmed ids must be what the Python keyword returned, and the
    pending ids must be (tracked minus confirmed), in that order: swapped, every id would be dropped from tracking."""
    keyword = _keyword(_PROJECTS_RESOURCE, _CLEANUP_KEYWORD)
    calls = _calls(keyword.body)
    names = [_normalize(call.keyword) for call in calls]
    assert "appendtolist" not in names and "waituntilprojectdeleted" not in names, names
    confirmation = _assigned_by(calls, "confirmprojectdeletionswithinbudget")
    assert _var_source(keyword, "deleted_ids") == _normalize(f"@{{{confirmation}}}[confirmed]")

    tracked = _assigned_by(calls, "getvariablevalue")
    pending = [call for call in calls if _normalize(call.keyword) == "idspendingconfirmeddeletion"]
    assert len(pending) == 1, "the pending-ids decision must be made exactly once"
    assert [_bare(argument) for argument in pending[0].args] == [tracked, _bare("deleted_ids")]
    assert "fail" in names, f"an unconfirmed deletion must fail the teardown: {names}"


def _checker(gone: set[str], clock: list[float], cost: float = 0.0) -> tuple[list[tuple[str, float | None]], Callable]:
    seen: list[tuple[str, float | None]] = []

    def check(project_id: str, timeout: float | None) -> tuple[bool, str]:
        seen.append((project_id, timeout))
        clock[0] += cost
        return project_id in gone, "" if project_id in gone else "Resource still exists (status 200): 200 != 404"

    return seen, check


def test_only_a_confirmed_deletion_is_recorded_and_every_id_is_attempted():
    clock = [0.0]
    seen, check = _checker({"a", "c"}, clock)
    confirmed, causes = confirm_deletions_within_budget(["a", "b", "c"], 600, check, lambda: clock[0])
    assert confirmed == ["a", "c"]
    assert [project_id for project_id, _ in seen] == ["a", "b", "c"]
    assert causes == ["b: DELETE unknown; Resource still exists (status 200): 200 != 404"]


def test_every_check_draws_down_one_shared_deadline():
    """A window per project would let N blocked deletions cost N x the budget."""
    clock = [0.0]
    seen, check = _checker(set(), clock, cost=250.0)
    confirm_deletions_within_budget(["a", "b", "c", "d"], 600, check, lambda: clock[0])
    assert seen == [("a", 600.0), ("b", 350.0), ("c", 100.0), ("d", None)]


def test_an_id_reached_after_the_budget_is_spent_is_read_once_not_polled():
    clock = [0.0]
    seen, check = _checker({"b"}, clock)
    confirmed, causes = confirm_deletions_within_budget(["a", "b"], 0, check, lambda: clock[0])
    assert seen == [("a", None), ("b", None)]
    assert confirmed == ["b"] and len(causes) == 1
