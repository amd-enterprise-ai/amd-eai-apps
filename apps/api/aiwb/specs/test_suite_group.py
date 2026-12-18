# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Behaviour of the SuiteGroup pre-run modifier that splits the AIWB run across CI invocations.

The defect it exists to prevent is a test that never runs: a suite left out of every
group, or a group selection that silently falls back to something else. So these run
real Robot invocations over a synthetic suite tree and compare what actually executed.
"""

import io
import sys
from collections import Counter
from pathlib import Path

import pytest
from robot import run
from robot.api import ExecutionResult

SPECS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SPECS_DIR / "libraries"))

from SuiteGroup import (  # noqa: E402
    OPT_IN_SUITES,
    SUITE_MINUTES,
    SuiteGroup,
    balanced_partition,
    partition,
    suite_minutes,
)

KNOWN_SUITES = ["adapters", "ai_gateway", "aims", "chat", "finetuning"]
UNKNOWN_SUITE = "suite_nobody_has_measured"


@pytest.fixture
def specs(tmp_path: Path) -> Path:
    root = tmp_path / "specs"
    root.mkdir()
    (root / "__init__.robot").write_text("*** Settings ***\nSuite Setup    Log    root setup\n")
    for name in [*KNOWN_SUITES, UNKNOWN_SUITE]:
        (root / f"{name}.robot").write_text(
            f"*** Test Cases ***\n{name} first\n    [Tags]    requires-gpu\n    Log    ran\n{name} second\n    Log    ran\n"
        )
    return root


def run_group(
    specs: Path, out: Path, group: object, groups: object, weighting: str = "", **options: str
) -> tuple[int, list[str]]:
    """Run one group the way CI does; return Robot's rc and the tests that executed."""
    output = out / f"group-{group}-of-{groups}.xml"
    rc = run(
        str(specs),
        pythonpath=[str(SPECS_DIR / "libraries")],
        prerunmodifier=f"SuiteGroup:{group}:{groups}" + (f":{weighting}" if weighting else ""),
        runemptysuite=True,
        output=str(output),
        log="NONE",
        report="NONE",
        stdout=io.StringIO(),
        stderr=io.StringIO(),
        **options,
    )
    if not output.exists():
        return rc, []
    return rc, [test.name for test in ExecutionResult(str(output)).suite.all_tests]


def all_tests(names: list[str]) -> list[str]:
    return [f"{name} {which}" for name in names for which in ("first", "second")]


# Minutes each suite took in two nightly runs on a GPU cluster (suites under a minute are left out).
MEASURED_NIGHTLY_MINUTES: dict[str, tuple[float, float]] = {
    "ai_gateway": (83.0, 75.5),
    "api_keys": (62.1, 46.0),
    "finetuning": (48.0, 48.8),
    "custom_models": (48.6, 47.4),
    "aims": (45.4, 49.9),
    "workspaces": (27.3, 41.9),
    "adapter_serving": (14.7, 15.5),
    "projects": (19.7, 6.0),
    "aims_scaling": (12.3, 13.1),
    "blueprints": (4.1, 19.6),
    "aim_catalog_cleanup": (3.8, 14.8),
    "chat": (4.0, 11.9),
    "adapters": (1.5, 1.5),
    "cluster_access": (1.4, 1.4),
    "deleted_project_cleanup": (1.2, 1.2),
    "secrets": (0.6, 0.6),
}
# The root suite's setup and teardown run inside Robot's bound; the bound is the API lane's E2E_MAX_SECONDS.
ROOT_OVERHEAD_MINUTES = 5
ROBOT_BOUND_MINUTES = 125
# The bound the nightly ran under when its group was cut short.
PREVIOUS_ROBOT_BOUND_MINUTES = 110
# A group the bound cut short had its tests unrun, so the minutes it measured understate what it needed: the
# partition below reached 109.8 minutes with the overhead and still lost tests. Fitting means clearing the
# bound by at least this much.
CUT_HEADROOM_MINUTES = 1
# The groups of the nightly in which a group hit the bound.
PARTITION_THAT_HIT_THE_BOUND = [
    ["aims", "custom_model_transcription", "finetuning", "third_party_access_control"],
    [
        "adapter_serving",
        "adapters",
        "aim_catalog_cleanup",
        "blueprints",
        "charts",
        "cross_service",
        "custom_models",
        "diffusion",
        "mcp",
        "projects",
        "rbac",
        "readiness_probe",
        "workloads",
    ],
    ["ai_gateway", "aims_scaling", "cluster", "datasets", "models", "secrets", "startup"],
    [
        "aim_catalog",
        "api_keys",
        "bundled_workloads",
        "chat",
        "cluster_access",
        "deleted_project_cleanup",
        "overlays",
        "storages",
        "transcription",
        "workspaces",
    ],
]


def _longest_group_minutes(groups: list[list[str]], night: int) -> float:
    return max(
        sum(MEASURED_NIGHTLY_MINUTES.get(name, (0.0, 0.0))[night] for name in group if name not in OPT_IN_SUITES)
        for group in groups
    )


def _fits_the_robot_bound(longest_group_minutes: float, bound: int = ROBOT_BOUND_MINUTES) -> bool:
    return longest_group_minutes + ROOT_OVERHEAD_MINUTES + CUT_HEADROOM_MINUTES < bound


@pytest.mark.parametrize("night", [0, 1])
def test_the_groups_fit_the_robot_bound_on_each_measured_nightly(night: int) -> None:
    """A table that balances on paper can still leave a group over its bound when suites run slower or faster."""
    names = sorted(path.stem for path in SPECS_DIR.glob("*.robot") if path.stem != "__init__")

    longest = _longest_group_minutes(balanced_partition(names, 4), night)

    assert _fits_the_robot_bound(longest), longest


def test_the_partition_that_hit_the_robot_bound_does_not_fit_it() -> None:
    """The fit check must reject the groups that lost tests, or it would accept a repeat of them."""
    longest = _longest_group_minutes(PARTITION_THAT_HIT_THE_BOUND, 1)

    assert not _fits_the_robot_bound(longest, PREVIOUS_ROBOT_BOUND_MINUTES)


@pytest.mark.parametrize("groups", [1, 2, 3, 4, 7])
def test_every_test_runs_exactly_once_across_the_groups(specs: Path, tmp_path: Path, groups: int) -> None:
    """Including the suite the cost table has never heard of, and with more groups than suites."""
    executed: Counter[str] = Counter()
    for group in range(1, groups + 1):
        rc, tests = run_group(specs, tmp_path, group, groups)
        assert rc == 0
        executed.update(tests)

    assert executed == Counter(all_tests([*KNOWN_SUITES, UNKNOWN_SUITE]))


def test_tag_selection_narrows_a_group_instead_of_widening_it(specs: Path, tmp_path: Path) -> None:
    """A CPU run excludes gpu tests; each group must still only run its own suites."""
    executed: Counter[str] = Counter()
    for group in (1, 2, 3):
        executed.update(run_group(specs, tmp_path, group, 3, exclude="requires-gpu")[1])

    assert executed == Counter(f"{name} second" for name in [*KNOWN_SUITES, UNKNOWN_SUITE])


def test_suite_selection_does_not_repeat_a_suite_in_every_group(specs: Path, tmp_path: Path) -> None:
    """A targeted run passes --suite; that suite must run once, not once per group."""
    executed: Counter[str] = Counter()
    for group in (1, 2, 3):
        executed.update(run_group(specs, tmp_path, group, 3, suite="chat")[1])

    assert executed == Counter(all_tests(["chat"]))


@pytest.mark.parametrize(("group", "groups"), [(0, 3), (4, 3), ("one", 3), (1, 0)])
@pytest.mark.parametrize(
    "selection", [{}, {"include": "requires-gpu"}, {"exclude": "requires-gpu"}], ids=["all", "include", "exclude"]
)
def test_an_invalid_group_fails_without_running_anything(
    specs: Path, tmp_path: Path, group: object, groups: object, selection: dict[str, str]
) -> None:
    """Robot's default for a broken modifier is to run the whole suite, and a tag selection
    must not be able to turn the failure into a passing empty group."""
    rc, tests = run_group(specs, tmp_path, group, groups, **selection)

    assert rc != 0
    assert tests == []


def test_the_heaviest_suites_are_spread_across_groups() -> None:
    names = sorted(SUITE_MINUTES)
    heaviest = sorted(names, key=suite_minutes, reverse=True)[:4]

    groups = partition(names, 4)

    assert sorted(sum(name in group for name in heaviest) for group in groups) == [1, 1, 1, 1]


def test_the_gpu_heavy_api_suites_never_share_a_group(tmp_path: Path) -> None:
    """Over the real AIWB suites and through the modifier the API lane runs: one heavy suite per group."""
    root = tmp_path / "real_suites"
    root.mkdir()
    for path in sorted(SPECS_DIR.glob("*.robot")):
        if path.stem != "__init__":
            (root / path.name).write_text(f"*** Test Cases ***\n{path.stem}\n    Log    ran\n")

    owners = {name: group for group in range(1, 5) for name in run_group(root, tmp_path, group, 4)[1]}

    assert len({owners[name] for name in ("aims", "custom_models", "workspaces")}) == 3


def test_suites_kept_apart_do_not_follow_the_lightest_group_into_one() -> None:
    # Longest first, "d" would join "a" in the lighter group; being kept apart sends it to "c" instead.
    costs = {"c": 6, "a": 5, "d": 5}

    assert partition(["c", "a", "d"], 2, costs, frozenset({"a", "d"})) == [["c", "d"], ["a"]]
    assert partition(["c", "a", "d"], 2, costs) == [["c"], ["a", "d"]]


def _real_suite_groups() -> list[list[str]]:
    names = sorted(path.stem for path in SPECS_DIR.glob("*.robot") if path.stem != "__init__")
    return balanced_partition(names, 4)


def test_opt_in_suites_do_not_load_the_default_nightly() -> None:
    default = [sum(suite_minutes(n) for n in g if n not in OPT_IN_SUITES) for g in _real_suite_groups()]

    assert max(default) - min(default) <= 5


def test_opt_in_suites_land_in_different_groups() -> None:
    placed = [sum(n in OPT_IN_SUITES for n in g) for g in _real_suite_groups()]

    assert max(placed) <= -(-len(OPT_IN_SUITES) // 4)


def test_suites_placed_first_are_balanced_around() -> None:
    costs = {"big": 9, "x": 5, "y": 5, "z": 5}

    assert partition(["big", "x", "y", "z"], 2, costs) == [["big", "z"], ["x", "y"]]
    assert partition(["big", "x", "y", "z"], 2, costs, first=frozenset({"x", "y"})) == [["big", "x"], ["y", "z"]]


def test_more_suites_kept_apart_than_groups_still_places_every_suite() -> None:
    names = ["z", "a", "b", "c"]
    costs = {"z": 6, "a": 5, "b": 5, "c": 5}
    apart = frozenset({"a", "b", "c"})

    groups = partition(names, 2, costs, apart)

    # "b" avoids the group holding "a"; "c" has no such group left and takes the lightest one.
    assert groups == [["z", "b"], ["a", "c"]]
    assert partition(names, 2, costs) == [["z", "c"], ["a", "b"]]


@pytest.fixture
def uneven_specs(tmp_path: Path) -> Path:
    """Four suites of 12, 1, 1 and 1 tests: minute weights are unknown, so only counts balance them."""
    root = tmp_path / "uneven"
    root.mkdir()
    for name, count in (("big", 12), ("small_a", 1), ("small_b", 1), ("small_c", 1)):
        tests = "".join(f"{name} {n}\n    Log    ran\n" for n in range(count))
        (root / f"{name}.robot").write_text(f"*** Test Cases ***\n{tests}")
    return root


def test_weighting_by_tests_balances_the_groups_by_test_count(uneven_specs: Path, tmp_path: Path) -> None:
    sizes = [len(run_group(uneven_specs, tmp_path, group, 2, "tests")[1]) for group in (1, 2)]

    assert sorted(sizes) == [3, 12]
    assert sum(sizes) == 15


@pytest.mark.parametrize("groups", [1, 2, 3, 4])
def test_weighting_by_tests_still_runs_every_test_exactly_once(uneven_specs: Path, tmp_path: Path, groups: int) -> None:
    executed: list[str] = []
    for group in range(1, groups + 1):
        rc, tests = run_group(uneven_specs, tmp_path, group, groups, "tests")
        assert rc == 0
        executed += tests

    assert len(executed) == 15
    assert len(set(executed)) == 15


def test_an_unknown_weighting_fails_without_running_anything(uneven_specs: Path, tmp_path: Path) -> None:
    rc, tests = run_group(uneven_specs, tmp_path, 1, 2, "cheapest")

    assert rc != 0
    assert tests == []


def test_a_child_suite_reporting_no_tests_still_gets_a_weight(tmp_path: Path) -> None:
    """Robot can hand the modifier a child whose test_count is 0; it must weigh as one test, not zero.

    A zero weight would let every such suite pile onto the lightest group, so it is the case the
    `or 1` fallback exists for.
    """

    class Child:
        def __init__(self, name: str, count: int) -> None:
            self.name = name
            self.source = f"{name}.robot"
            self.test_count = count

    class Root:
        def __init__(self, children: list[Child]) -> None:
            self.suites = children

    children = [Child("a", 1), *(Child(f"z{n}", 0) for n in range(1, 5))]
    kept = {}
    for group in (1, 2):
        root = Root(list(children))
        SuiteGroup(str(group), "2", "tests").visit_suite(root)
        kept[group] = [child.name for child in root.suites]

    # Weighed as one test each, the four empty suites spread 3 and 2 across the groups with the real one.
    # Weighed as zero they all land in a single group, which is the imbalance the fallback prevents.
    assert sorted(len(names) for names in kept.values()) == [2, 3]
    assert sorted(sum(kept.values(), [])) == sorted(child.name for child in children)


def test_weighting_by_tests_ignores_the_listed_order_of_the_suites() -> None:
    """The biggest suite last must still be placed first: an ordering by minutes would pair it with a small one."""
    costs = {"small_a": 1, "small_b": 1, "small_c": 1, "big": 12}

    groups = partition(["small_a", "small_b", "small_c", "big"], 2, costs)

    assert sorted(sum(costs[name] for name in group) for group in groups) == [3, 12]


def test_omitting_the_weighting_balances_by_observed_minutes(tmp_path: Path) -> None:
    """The API lane runs `SuiteGroup:<group>:<groups>` with no weighting, so minutes must be the default."""
    root = tmp_path / "minutes_default"
    root.mkdir()
    # By test count ai_gateway (1 test) is the lightest, by observed minutes (58) it is the heaviest.
    for name, count in (("ai_gateway", 1), ("secrets", 6), ("rbac", 6), ("storages", 6)):
        tests = "".join(f"{name} {n}\n    Log    ran\n" for n in range(count))
        (root / f"{name}.robot").write_text(f"*** Test Cases ***\n{tests}")

    sizes = [len(run_group(root, tmp_path, group, 2)[1]) for group in (1, 2)]

    # Minutes put ai_gateway alone against the three 1-minute suites: 1 test vs 18. Counts would give 7 and 12.
    assert sorted(sizes) == [1, 18]


@pytest.fixture
def gpu_specs(tmp_path: Path) -> Path:
    """Two suites of GPU tests and two of plain browser tests: counted equally, the GPU ones would share a group."""
    root = tmp_path / "gpu"
    root.mkdir()
    for name, count, tags in (
        ("gpu_a", 3, "requires-gpu"),
        ("gpu_b", 3, "requires-gpu-unallocated:1"),
        ("plain_a", 7, "ui"),
        ("plain_b", 1, "ui"),
    ):
        tests = "".join(f"{name} {n}\n    [Tags]    {tags}\n    Log    ran\n" for n in range(count))
        (root / f"{name}.robot").write_text(f"*** Test Cases ***\n{tests}")
    return root


def test_weighting_by_gpu_spreads_the_gpu_suites_over_the_groups(gpu_specs: Path, tmp_path: Path) -> None:
    by_group = [run_group(gpu_specs, tmp_path, group, 2, "gpu")[1] for group in (1, 2)]

    assert [sum(name.startswith("gpu") for name in tests) for tests in by_group] == [3, 3]


def test_counting_tests_alone_would_put_the_gpu_suites_together(gpu_specs: Path, tmp_path: Path) -> None:
    by_group = [run_group(gpu_specs, tmp_path, group, 2, "tests")[1] for group in (1, 2)]

    assert sorted(sum(name.startswith("gpu") for name in tests) for tests in by_group) == [0, 6]


@pytest.mark.parametrize("groups", [1, 2, 3, 4])
def test_weighting_by_gpu_still_runs_every_test_exactly_once(gpu_specs: Path, tmp_path: Path, groups: int) -> None:
    executed: list[str] = []
    for group in range(1, groups + 1):
        rc, tests = run_group(gpu_specs, tmp_path, group, groups, "gpu")
        assert rc == 0
        executed += tests

    assert len(executed) == len(set(executed)) == 14
