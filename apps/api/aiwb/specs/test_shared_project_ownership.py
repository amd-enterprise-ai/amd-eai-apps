# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Static coverage for AIWB shared-project ownership and MLflow isolation.

Shared fixed-name projects must be adopted (run-scoped cleanup), never tracked as if this
test created them (per-test cleanup) — a per-test teardown deleting a shared project other
tests still use is the regression this guards against. The MLflow uniqueness scenario must
use a fresh project, not a fixed name, so a leftover from an earlier run cannot make its
first create fail.

Read through Robot's parser via :mod:`robot_guards`, so a keyword named in a comment or in
``[Documentation]`` is not a call and cannot satisfy — or falsely trip — any assertion here.
"""

import re
from pathlib import Path

import pytest
import robot_guards
from robot.parsing.model.statements import KeywordCall

SPECS_DIR = Path(__file__).resolve().parent
WORKSPACES_SUITE = SPECS_DIR / "workspaces.robot"
CATALOG_RESOURCE = SPECS_DIR / "resources" / "aim_catalog.resource"

MLFLOW_SCENARIO = "Only one MLflow workspace per project"
CATALOG_TEARDOWN = "Cleanup AIM catalog testing"

# The one-per-user-per-type slot is per user per namespace, so each of these must own its
# project. In the shared project every one of them follows a scenario that leaves a Running
# workspace of the same type, and a Running workspace's pod keeps its Deployment alive for a
# moment after the delete returns -- long enough to refuse this scenario's own setup with 409.
DELETE_SCENARIOS = (
    "Delete JupyterLab workspace",
    "Delete VSCode workspace",
    "Delete ComfyUI workspace",
)


def test_mlflow_uniqueness_scenario_uses_a_fresh_project() -> None:
    """Any fixed project name reintroduces the collision, not just the original one.

    A leftover project from an earlier run makes the first create in this scenario fail,
    so the name has to be generated. Naming the historical value alone would let the
    scenario regress to a different hard-coded name and still pass.

    Both needles are normalised and carry no BDD prefix -- Robot strips a leading
    Given/When/Then/And/But before resolving a keyword and ignores case, spaces and
    underscores, so ``And A Fresh Project With User Access Exists`` is the same call: a
    pure re-prefix must not report a still-correct scenario as unproven, and a reused
    project reached under any prefix must still be caught.
    """
    called = robot_guards.called_names(robot_guards.test_case(WORKSPACES_SUITE, MLFLOW_SCENARIO))

    fresh = robot_guards.normalize("a fresh project with user access exists")
    assert any(fresh in name for name in called), f"the scenario must create its own project: {called}"

    # Any invocation of the reusable-project step, not just one carrying a quoted literal.
    # A variable argument pins a name just as firmly as a literal does and reads nothing
    # like one, so the keyword is what gets rejected rather than the spelling of its argument.
    reusable = robot_guards.normalize("a ready project")
    reused = [name for name in called if reusable in name]
    assert not reused, f"the scenario must create its own project, not reuse a named one: {reused}"


def test_aim_catalog_child_teardown_does_not_drain_adopted_projects() -> None:
    """The drain belongs to the run-root teardown, never to a child suite.

    ``Clean Up Adopted Projects`` removes every project tracked for the whole run, so a
    child suite calling it deletes shared projects its siblings are still using. The
    execution root owns that call — ``AdoptedProjectCleanupModifier`` installs it there,
    including for a standalone ``aim_catalog.robot`` run. This suite still scopes its own
    adopted project through ``Clean Up Catalog Project``, which removes only that one.
    """
    teardown = robot_guards.keyword(CATALOG_RESOURCE, CATALOG_TEARDOWN)

    # Substring over the normalised name, not equality: a call folded into Run Keywords
    # passes the drain as an argument rather than invoking it directly, and that is still
    # a drain. Normalised the way Robot resolves names, so Clean_Up_Adopted_Projects is
    # the same call.
    drain = robot_guards.normalize("Clean Up Adopted Projects")
    drains = [
        call.keyword
        for call in robot_guards.calls(teardown)
        if drain in robot_guards.normalize(call.keyword)
        or any(drain in robot_guards.normalize(argument) for argument in call.args)
    ]
    assert not drains, f"the child suite must not drain run-scoped projects: {drains}"


@pytest.mark.parametrize("scenario", DELETE_SCENARIOS)
def test_workspace_delete_scenarios_own_their_project(scenario: str) -> None:
    """Each delete scenario must create its own project rather than reuse the shared one.

    Guarding all three together, because they share one failure mode and a tidy-up that
    moved any single one back to the shared project would otherwise be silent -- restoring
    the 409 race with nothing turning red.

    Accepts any fresh-project step, including the GPU-quota variant these scenarios use:
    what matters is that the project is this scenario's own, not which overload creates it.
    """
    called = robot_guards.called_names(robot_guards.test_case(WORKSPACES_SUITE, scenario))

    fresh = [name for name in called if name.startswith(robot_guards.normalize("a fresh project"))]
    assert fresh, f"{scenario} must create its own project: {called}"

    reusable = robot_guards.normalize("a ready project")
    reused = [name for name in called if reusable in name]
    assert not reused, f"{scenario} must not reuse the shared project: {reused}"


@pytest.mark.parametrize("scenario", DELETE_SCENARIOS)
def test_gpu_delete_scenarios_bring_their_own_quota(scenario: str) -> None:
    """A fresh project starts at zero quota, so a GPU scenario must ask for its own.

    ``A Fresh Project With User Access Exists`` creates the project with the all-zero
    default quota. The shared project only has GPU quota because sibling suites raise it,
    so moving to a fresh project silently drops the reservation and leaves the workload
    dependent on Kueue cohort borrowing -- which a guaranteed-quota project may reclaim
    (``reclaimWithinCohort: Any``), evicting it mid-scenario. These scenarios deploy
    ``gpus=1`` and wait for Running, so they must create the project with quota.
    """
    calls = robot_guards.calls(robot_guards.test_case(WORKSPACES_SUITE, scenario))
    names = [robot_guards.normalize(call.keyword) for call in calls]

    requests_gpu = any(
        argument.replace(" ", "").startswith("gpus=") and argument.rsplit("=", 1)[-1].strip() not in ("0", "${0}")
        for call in calls
        for argument in call.args
    )
    assert requests_gpu, f"{scenario} no longer deploys a GPU workload; retarget or drop this guard"

    sized = robot_guards.normalize("a fresh project sized for one GPU workspace exists")
    assert sized in names, (
        f"{scenario} deploys a GPU workload from a fresh project without workspace-sized quota: {names}"
    )


def test_the_workspace_quota_covers_every_dimension_the_request_carries() -> None:
    """Sizing only gpuCount moves the borrowing dependency rather than removing it.

    The project must reserve CPU and memory too, from the same variables the deploy
    request carries -- otherwise a workspace asking for 4 vCPU and 128Gi is admitted from
    a 100m/128MiB project purely by borrowing, which is the condition this Given exists
    to avoid.

    Each dimension is traced from the quota call back to its assignment, so a hard-coded
    number in the quota call fails even while the footprint variables are still referenced
    somewhere else in the keyword. Asserting only that the names appear *somewhere* would
    pass exactly that mutation.
    """
    keyword = robot_guards.keyword(
        SPECS_DIR / "resources" / "aiwb_workspaces.resource",
        "A fresh project sized for one GPU workspace exists",
    )
    calls = robot_guards.calls(keyword)
    prepare = [call for call in calls if robot_guards.normalize(call.keyword) == "preparequota"]
    assert len(prepare) == 1, "the sized project must prepare exactly one quota"

    supplied = dict(argument.split("=", 1) for argument in prepare[0].args if "=" in argument)
    for dimension in ("gpu_count", "cpu_milli_cores", "memory_bytes", "ephemeral_storage_bytes"):
        assert dimension in supplied, f"quota leaves {dimension} at zero, so it is borrowed: {prepare[0].args}"

    # What each dimension was assigned from, so the trace can continue past the quota call.
    # robot_guards.Call carries only the keyword and its args, so assignments are read from
    # the parsed statements directly.
    assigned_from = {
        robot_guards.normalize(target).rstrip("="): " ".join(statement.args)
        for statement in keyword.body
        if isinstance(statement, KeywordCall)
        for target in statement.assign
    }

    for dimension, footprint in (
        ("cpu_milli_cores", "WORKSPACE_GPU_CPU_CORES"),
        ("memory_bytes", "WORKSPACE_GPU_MEMORY_GIB"),
    ):
        value: str = supplied[dimension]
        source: str = assigned_from.get(robot_guards.normalize(value), value)
        assert footprint in source, (
            f"quota's {dimension} must derive from ${{{footprint}}}, the value the deploy request "
            f"carries, rather than a number of its own: {dimension}={value} resolves to {source!r}"
        )


def _declared_numbers(resource: Path) -> dict[str, int]:
    """Every `${NAME}    ${N}` declaration in a resource's Variables table, as numbers."""
    declared: dict[str, int] = {}
    for line in resource.read_text().splitlines():
        match = re.match(r"^\$\{(\w+)}\s+\$\{(\d+)}\s*$", line)
        if match:
            declared[match.group(1)] = int(match.group(2))
    return declared


def test_every_workspace_quota_dimension_reserves_something() -> None:
    """A dimension sized to zero reserves nothing, which is the state this Given exists to leave.

    Present-and-derived is not enough: `gpu_count=${0}` satisfies both while giving the
    project exactly the all-zero default it was created to avoid, so the workload falls back
    to borrowing on that dimension. Values are resolved to numbers — through a literal, a
    declared variable, or the footprint variable an expression multiplies — and each must be
    positive.
    """
    workspaces = SPECS_DIR / "resources" / "aiwb_workspaces.resource"
    keyword = robot_guards.keyword(workspaces, "A fresh project sized for one GPU workspace exists")
    declared = _declared_numbers(workspaces)

    calls = robot_guards.calls(keyword)
    prepare = [call for call in calls if robot_guards.normalize(call.keyword) == "preparequota"][0]
    supplied = dict(argument.split("=", 1) for argument in prepare.args if "=" in argument)

    expressions = {
        robot_guards.normalize(target).rstrip("="): " ".join(statement.args)
        for statement in keyword.body
        if isinstance(statement, KeywordCall)
        for target in statement.assign
    }

    def resolve(value: str) -> int | None:
        literal = re.fullmatch(r"\$\{(\d+)}", value)
        if literal:
            return int(literal.group(1))
        name = re.fullmatch(r"\$\{(\w+)}", value)
        if name and name.group(1) in declared:
            return declared[name.group(1)]
        # An expression: positive when every factor it names is declared positive.
        source = expressions.get(robot_guards.normalize(value))
        if source:
            referenced = [declared[n] for n in re.findall(r"\$\{(\w+)}", source) if n in declared]
            if referenced:
                return min(referenced)
        return None

    for dimension in ("gpu_count", "cpu_milli_cores", "memory_bytes", "ephemeral_storage_bytes"):
        resolved = resolve(supplied[dimension])
        assert resolved is not None, (
            f"cannot tell whether quota's {dimension} reserves anything: {supplied[dimension]!r}"
        )
        assert resolved > 0, (
            f"quota's {dimension} is {resolved}, so the project reserves nothing on that dimension "
            f"and the workload borrows it — the condition this Given exists to avoid"
        )
