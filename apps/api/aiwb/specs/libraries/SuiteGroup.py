# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Robot pre-run modifier that keeps one of N groups of the top-level AIWB suites.

The full GPU suite runs longer than any bounded CI step, so CI splits it into N groups (run one after another on the API lane, concurrently on the UI lane): ``--prerunmodifier SuiteGroup:<group>:<groups>`` (``group`` is 1-based).
A suite tree without observed runtimes, such as the UI specs, passes ``:tests`` as a
third argument to weight each suite by its number of tests instead, or ``:gpu`` to weight a test that needs a GPU
(``requires-gpu*`` tag: it deploys a model and waits minutes for it) as GPU_TEST_WEIGHT tests, so the suites that
queue for GPUs spread over the groups instead of piling into one. The count is taken before
``--exclude`` runs, so tests a lane then excludes (on a CPU cluster, the gpu-tagged ones) still
weigh in: the groups are balanced for the full suite, and a narrowed run can be uneven.
The partition is computed from the suites Robot actually discovered, so every suite
lands in exactly one group by construction -- including a suite added after the cost
table below was last touched. The table only balances the groups; a missing or stale
entry can make one group longer than the others but can never drop a suite.

The modifier composes with the usual selection options: it runs before ``--suite``,
``--test``, ``--include`` and ``--exclude`` are applied, so those narrow each group
rather than widening it. A group that ends up with no tests needs ``--runemptysuite``.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, NoReturn

# Observed minutes per suite in the default nightly, all tags included. Take them from several nightlies,
# leaning toward the slower one: a suite alone swings by ten minutes or more between runs, so a table built
# from one run leaves a group over its time bound the next night. Refresh an entry when a suite's runtime
# changes substantially, so the groups stay balanced against their budget.
# Suites in OPT_IN_SUITES have no observed runtime: their entries are estimates.
SUITE_MINUTES: dict[str, int] = {
    "ai_gateway": 80,
    "api_keys": 56,
    "aims": 48,
    "custom_models": 48,
    "finetuning": 48,
    "workspaces": 36,
    "adapter_serving": 15,
    "projects": 14,
    "aims_scaling": 13,
    "blueprints": 13,
    "aim_catalog_cleanup": 10,
    # One fresh pod start, bounded by that scenario's own 10-minute timeout.
    "startup": 10,
    "transcription": 10,
    "chat": 9,
    # Three scenarios: an API key check, one workspace deploy and one model deploy with chat; unmeasured.
    "third_party_access_control": 6,
    "adapters": 2,
    "aim_catalog": 1,
    "bundled_workloads": 1,
    "charts": 1,
    "cluster": 1,
    "cluster_access": 1,
    "cross_service": 1,
    "datasets": 1,
    "deleted_project_cleanup": 1,
    "mcp": 1,
    "models": 1,
    "overlays": 1,
    "rbac": 1,
    # A configuration check on the running deployment: nothing to wait for.
    "readiness_probe": 1,
    "secrets": 1,
    "storages": 1,
    "workloads": 1,
}
# Assume a new suite is sizeable until measured: overestimating costs balance, not coverage.
DEFAULT_SUITE_MINUTES = 10


def suite_minutes(name: str) -> int:
    return SUITE_MINUTES.get(name, DEFAULT_SUITE_MINUTES)


# Suites that queue for GPUs. Groups run side by side, so a group holding two of them
# waits on its own suite as well as its siblings'; each goes to a group of its own.
GPU_HEAVY_SUITES = frozenset({"aims", "custom_models", "workspaces"})

# Suites the default nightly does not run: the capability suites are opt-in (transcription, diffusion), the
# disruptive ones run in their own job, and the third-party access control suite skips itself on an
# installation that leaves access control to AIWB. They have no observed runtime, so their entries above
# are estimates. The groups are balanced for the default nightly, with these placed first so they land in
# different groups; a run that enables several of them is not guaranteed to fit a group's time bound at
# four groups (the capability suites alone are estimated at 30 minutes beyond the default nightly).
OPT_IN_SUITES = frozenset(
    {
        "custom_model_transcription",
        "diffusion",
        "readiness_probe",
        "startup",
        "third_party_access_control",
        "transcription",
    }
)


def partition(
    names: list[str],
    groups: int,
    costs: dict[str, int] | None = None,
    apart: frozenset[str] = frozenset(),
    first: frozenset[str] = frozenset(),
) -> list[list[str]]:
    """Split suite names into ``groups`` groups of similar estimated cost.

    Longest suite first onto the currently lightest group; ties resolve by position, so
    the result is deterministic. Each group keeps the suites in their original order.
    ``costs`` overrides the observed-minutes table, e.g. with test counts. Suites in ``apart``
    avoid a group already holding another of them, until there are more of them than groups.
    Suites in ``first`` are placed before all others, so the rest are balanced around them.
    """

    def cost(name: str) -> int:
        return costs[name] if costs is not None else suite_minutes(name)

    position = {name: index for index, name in enumerate(names)}
    loads = [0] * groups
    members: list[list[str]] = [[] for _ in range(groups)]
    for name in sorted(names, key=lambda n: (n not in first, -cost(n), position[n])):
        candidates = list(range(groups))
        if name in apart:
            free = [g for g in candidates if not apart.intersection(members[g])]
            candidates = free or candidates
        lightest = min(candidates, key=lambda g: (loads[g], g))
        members[lightest].append(name)
        loads[lightest] += cost(name)
    return [sorted(group, key=position.__getitem__) for group in members]


def _suite_key(suite: Any) -> str:
    """The suite's file stem (``ai_gateway``), which is what SUITE_MINUTES is keyed on."""
    return Path(suite.source).stem if suite.source else suite.name


# A GPU test deploys a model, which takes minutes; a browser-only test takes seconds. Observed: the GPU-tagged tests of
# the nightly's slow groups took 15-20 minutes each when waiting for a model, against about a minute for the rest.
GPU_TEST_WEIGHT = 10


def _parse_weighting(weighting: object) -> str:
    if weighting not in ("", "minutes", "tests", "gpu"):
        raise ValueError(f"weighting must be 'minutes', 'tests', 'gpu' or empty (the default), got {weighting!r}")
    return str(weighting) or "minutes"


def _needs_gpu(test: Any) -> bool:
    return any(str(tag).lower().startswith("requires-gpu") for tag in test.tags)


def _suite_weight(suite: Any, weighting: str) -> int:
    if weighting == "gpu":
        return sum(GPU_TEST_WEIGHT if _needs_gpu(test) else 1 for test in suite.all_tests) or 1
    return suite.test_count or 1


def _parse_selection(group: object, groups: object) -> tuple[int, int]:
    try:
        selected, total = int(str(group)), int(str(groups))
    except ValueError:
        raise ValueError(f"group and group count must be integers, got {group!r} and {groups!r}") from None
    if total < 1 or not 1 <= selected <= total:
        raise ValueError(f"group must be between 1 and the group count, got {selected} of {total}")
    return selected, total


def balanced_partition(names: list[str], groups: int) -> list[list[str]]:
    """The groups the minutes weighting runs: opt-in suites placed first, GPU-heavy suites apart."""
    return partition(names, groups, None, GPU_HEAVY_SUITES, OPT_IN_SUITES)


class SuiteGroup:
    """Keep only the selected group of the root suite's child suites.

    Deliberately not a ``SuiteVisitor`` subclass: Robot only needs ``visit_suite``, and
    importing nothing from Robot keeps the partition usable by the CI workflow guard.
    """

    def __init__(self, group: str, groups: str, weighting: str = "minutes") -> None:
        # Validation happens in visit_suite, never here: Robot logs a failing modifier
        # constructor and then runs the suite unmodified -- every suite, in every group.
        self._group = group
        self._groups = groups
        self._weighting = weighting

    def visit_suite(self, suite: Any) -> None:
        try:
            group, groups = _parse_selection(self._group, self._groups)
            weighting = _parse_weighting(self._weighting)
            keys = [_suite_key(child) for child in suite.suites]
            if weighting == "minutes":
                members = balanced_partition(keys, groups)
            else:
                costs = {_suite_key(child): _suite_weight(child, weighting) for child in suite.suites}
                members = partition(keys, groups, costs)
            keep = set(members[group - 1])
            suite.suites = [child for child in suite.suites if _suite_key(child) in keep]
        except Exception as error:  # noqa: BLE001 - any failure must stop the run, see below
            _abort_the_run(f"Selecting suite group {self._group} of {self._groups} failed: {error}")
        kept = ", ".join(child.name for child in suite.suites) or "no suites"
        print(f"Suite group {group}/{groups}: {kept}")


def _abort_the_run(message: str) -> NoReturn:
    """Stop Robot before it runs anything, with a non-zero exit status.

    Robot's own handling of a modifier that raises an ordinary exception is to log it and
    run the suite unmodified -- every suite, in every group. A failing test in its place is
    not enough either: --include/--exclude are applied after the modifiers and can filter
    it out, and with --runemptysuite the group would then pass having run nothing. Robot
    only lets SystemExit through its modifier handling; it stops the run before execution
    with its "stopped" status (253), whatever the selection options are.
    """
    print(message, file=sys.stderr)
    raise SystemExit(message)
