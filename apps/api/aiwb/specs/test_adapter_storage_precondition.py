# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Every scenario that reaches project storage must state the storage precondition itself.

Adapter weight upload and read resolve the platform's `minio-credentials` secret from the
project namespace, and a freshly provisioned E2E project is never assigned the
organization S3 secret. Without the precondition the scenario fails with
"Secret 'minio-credentials' not found in namespace ...".

The precondition is stated in the scenario rather than hidden inside the seeding keywords,
per the suite convention: "Every test must explicitly state its infrastructure preconditions — never
hide project setup inside other keywords". Every comparable precondition in this suite tree
is written that way (`Minio credentials and project S3 storage are ready for custom model
tests` across custom_models.robot, `Finetuning storage credentials are available to the
project` across finetuning.robot, `secret "minio-credentials-fetcher" is assigned to
project` across workspaces.robot), so the adapter suites follow the same shape.

Stating it in the scenario removes the automatic supply, so a scenario that needs it and
does not say so fails on a cluster rather than here. That is what this guard prevents —
and it only works if "needs it" is computed the way Robot resolves calls, i.e. through
the keyword graph.

**Anchored on the library keywords that actually touch MinIO, then resolved
transitively.** An earlier version of this guard listed the seeding keywords by name
instead. That version was blind to a scenario whose Given delegates one level down
(`an adapter onboarded from storage the user already owned` →
`Adapter weights that no artifact claims exist in the project storage`), so it reported
green on two scenarios that were genuinely missing the precondition. Listing leaf names
cannot express the rule: the property is "reaches storage", which is reachability, not
membership. The roots below are the keywords whose Python implementation resolves MinIO
credentials, so a new intermediate keyword is covered the moment it calls one.

Note the roots include read-only checks (`Objects Stored At Adapter Location` and
friends): those build a MinIO client too, so a Then-step that only inspects storage needs
the credentials just as a seeding step does.

Read through Robot's parser via :mod:`robot_guards`, so a keyword named in a comment or in
``[Documentation]`` is neither a storage call nor a precondition.
"""

from pathlib import Path

import pytest
import robot_guards

# Aliased, not `from ... import TestCase`: pytest would try to collect a top-level name
# starting with "Test" as a test class.
from robot.api import get_model, get_resource_model
from robot.parsing.model.blocks import Keyword
from robot.parsing.model.blocks import TestCase as RobotTestCase

SPECS_DIR = Path(__file__).resolve().parent
AIRM_RESOURCES = SPECS_DIR.parents[1] / "airm" / "specs" / "resources"

# The AIMModelHelper keywords that resolve minio-credentials, directly or through
# `_minio_client`. Anything reaching one of these needs the secret in the namespace.
STORAGE_ROOTS = (
    "Write Adapter Weights To Project Storage",
    "Write Adapter Files To Project Storage",
    "Write Fine-Tuning Run Output To Project Storage",
    "Objects Stored At Adapter Location",
    "Objects Stored At Storage Locations",
    "Adapter Location Should Hold Exactly",
    "Adapter Location Should Have No Unfinished Uploads",
    "Remove Adapter Weights At Storage Location",
    "Storage Locations Should Be Empty",
    "Stored Object Keys Should Be Removed",
)

PRECONDITION = "The project can store adapter weights"

SUITES = ("adapters.robot", "adapter_serving.robot")


def _keyword_graph() -> dict[str, set[str]]:
    """Normalised name -> the names it calls, across both specs trees' resource files."""
    graph: dict[str, set[str]] = {}
    for directory in (SPECS_DIR / "resources", AIRM_RESOURCES):
        for resource in sorted(directory.rglob("*.resource")):
            model = get_resource_model(str(resource))
            for section in model.sections:
                for node in section.body:
                    if isinstance(node, Keyword):
                        graph[robot_guards.normalize(node.name)] = set(robot_guards.called_names(node))
    return graph


def _reaches_storage(graph: dict[str, set[str]]) -> set[str]:
    """Every keyword that transitively calls one of STORAGE_ROOTS."""
    reached = {robot_guards.normalize(name) for name in STORAGE_ROOTS}
    changed = True
    while changed:
        changed = False
        for name, called in graph.items():
            if name not in reached and (called & reached):
                reached.add(name)
                changed = True
    return reached


def _test_cases(suite: Path) -> list[RobotTestCase]:
    model = get_model(str(suite))
    return [node for section in model.sections for node in section.body if isinstance(node, RobotTestCase)]


def _scenarios_touching_storage(suite_name: str) -> list[tuple[str, bool]]:
    """(scenario name, states the precondition) for every scenario that reaches storage.

    A scenario's DIRECT calls are intersected with the closure, with no second walk here:
    ``_reaches_storage`` is already closed under "calls something already reached", so a
    wrapper is in the set whenever the keyword it delegates to is. A per-scenario walk on
    top could never add a scenario the intersection missed, and carrying two mechanisms
    for one property meant neither could be pinned — deleting either left the guard green.
    """
    graph = _keyword_graph()
    storage = _reaches_storage(graph)
    precondition = robot_guards.normalize(PRECONDITION)

    found = []
    for scenario in _test_cases(SPECS_DIR / suite_name):
        called = robot_guards.called_names(scenario)
        if set(called) & storage:
            found.append((scenario.name, precondition in called))
    return found


@pytest.mark.parametrize("suite_name", SUITES)
def test_storage_touching_scenarios_state_the_precondition(suite_name: str) -> None:
    """A scenario that reaches project storage must say so in its own Givens."""
    missing = [name for name, states in _scenarios_touching_storage(suite_name) if not states]

    assert not missing, (
        f"{suite_name}: these scenarios reach project storage without stating '{PRECONDITION}': {missing}"
    )


@pytest.mark.parametrize("suite_name", SUITES)
def test_the_guard_resolves_calls_transitively(suite_name: str) -> None:
    """The reachability walk must see past a Given that delegates one level down.

    Pinned because the guard was previously written against leaf keyword names and
    silently passed two scenarios whose Given delegates to a storage keyword. A guard
    that stops at the top level reports green exactly when it matters.
    """
    covered = {name for name, _ in _scenarios_touching_storage(suite_name)}
    assert covered, f"{suite_name}: no scenario reaches storage — STORAGE_ROOTS is stale"

    if suite_name == "adapters.robot":
        # Both reach storage only through an intermediate keyword.
        for delegating in (
            "Registering stored weights that record no rank keeps the rank it was given",
            "Deleting an onboarded adapter leaves the user's own files intact",
        ):
            assert delegating in covered, (
                f"the walk no longer resolves calls transitively: {delegating!r} reaches storage "
                f"through an intermediate keyword but was not detected"
            )


def test_storage_roots_all_exist() -> None:
    """A renamed library keyword must not silently shrink what this guard covers."""
    graph = _keyword_graph()
    callable_names = set(graph)
    for called in graph.values():
        callable_names |= called

    missing = [name for name in STORAGE_ROOTS if robot_guards.normalize(name) not in callable_names]
    assert not missing, f"STORAGE_ROOTS names nothing any resource calls — renamed?: {missing}"


def test_seeding_keywords_do_not_supply_the_precondition_themselves() -> None:
    """The precondition must not drift back inside the seeding keywords.

    Restoring it there would re-hide infrastructure setup one level below the visible
    Given, and would silently make the scenario-level guard unnecessary — so the next
    missed scenario would pass here and fail on a cluster instead.
    """
    precondition = robot_guards.normalize(PRECONDITION)
    checked = 0

    for resource_name in ("aiwb_adapters.resource", "aiwb_adapter_serving.resource"):
        resource = SPECS_DIR / "resources" / resource_name
        model = get_resource_model(str(resource))
        for section in model.sections:
            for node in section.body:
                if not isinstance(node, Keyword):
                    continue
                if robot_guards.normalize(node.name) == precondition:
                    continue
                checked += 1
                assert precondition not in robot_guards.called_names(node), (
                    f"{resource_name}: '{node.name}' calls '{PRECONDITION}' internally; state it in "
                    f"the scenario's Givens instead"
                )

    assert checked, "no keywords were found to check"
