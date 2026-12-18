# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Guards ownership of the shared fine-tuning teardown, and of the fixture it releases.

The suite shares one expensive GPU fine-tuning run. A scenario that cancels its job must
own a disposable one: cancelling the shared fixture leaves it Deleted, and every later
scenario then pays for a second full run. Two independent properties keep that separated,
and this module pins both because either one alone silently degrades to the old behaviour.

  - the destructive scenario must request the disposable job, not the shared fixture;
  - cancellation must not clear the shared cache, or an intact fixture is discarded even
    though the job just cancelled was never the fixture.

Ownership itself is enforced by an allowlist rather than by naming: discovery adopts a
workload only when its display name matches the fixture marker exactly (see
test_finetuning_fixture_isolation.py). The cancellation prefix is therefore a naming
convention, and is deliberately not a selection key -- a denylist would have to enumerate
every disposable prefix, and a scenario that forgot one would become adoptable again.

Owning a second job brings two obligations that outlive the cancellation itself, pinned
here for the same reason: releasing that job must not fail the scenarios that merely
created one, and creating it must not leave a response behind for the cancellation's own
to be confused with. Both are read through Robot's parser via :mod:`robot_guards`, and
both are pinned as allowlists -- an exact body, an exact set of permitted teardown
spellings, and the one statement permitted to touch the shared response slot -- because a
list of forbidden constructs is only ever complete until someone writes a new way to block
or a new way to record.

The teardown guard reads the UI suites as well as this one. There is a single copy of
aiwb_models.resource in the repository and the UI specs resolve it through their own
module search path, so its sharers span two trees: the API fine-tuning suite and several UI suites. A
guard that argued sharing matters while seeing only one tree would be blind to the call
sites in the other.
"""

from __future__ import annotations

import functools
import os
import pathlib
import pkgutil
import re
from typing import Any

import pytest
import robot
import robot.libraries
import robot_guards
from robot.libraries.BuiltIn import BuiltIn

# Aliased: pytest tries to collect any module-level name starting with "Test", and warns
# that it cannot because Robot's class takes constructor arguments.
from robot.parsing.model.blocks import TestCase as RobotTestCase
from robot.running.arguments.embedded import EmbeddedArguments

SPECS_DIR = pathlib.Path(__file__).resolve().parent
RESOURCE = SPECS_DIR / "resources" / "aiwb_models.resource"
SUITE = SPECS_DIR / "finetuning.robot"
TEARDOWN = "The current fine-tuning job is torn down"

APPS_DIR = SPECS_DIR.parents[2]


_PYTHONPATH_FLAGS = ("--pythonpath", "-P")


def _pythonpath_entries(lines: list[str]) -> list[str]:
    """Every search-path entry a Robot argument file adds, however it is spelled.

    Robot accepts the long and short flags, a value on the next line, after a space, or
    joined with ``=``, and several paths in one value separated by the platform path
    separator. Only the next-line form is in use here; the rest are handled anyway because
    a parser that quietly recognises nothing is exactly the silent narrowing the caller's
    assertion exists to catch -- and a tree that switched to an unrecognised spelling would
    leave the census while the target's own entry kept that assertion green. The same three
    forms are read by ``tooling/test_ci_path_coupling.py``, whose stateful shape this
    follows: Robot removes blank and comment lines before parsing options, so one between a
    flag and its value must not break the pair.
    """
    entries: list[str] = []
    expecting_value = False
    for line in lines:
        if not line or line.startswith("#"):
            # Robot drops blank and comment lines before it parses options, so one sitting
            # between a flag and its value does not break the pair. Reading only the
            # physically next line does, and drops that root silently.
            continue
        value = ""
        if expecting_value:
            expecting_value = False
            value = line
        elif line in _PYTHONPATH_FLAGS:
            expecting_value = True
            continue
        else:
            for spelling in _PYTHONPATH_FLAGS:
                # Same line, joined by "=" or by a space. Everything after the flag is one
                # value: splitting on every space would take only the first fragment of
                # "--pythonpath /some path/with spaces" and shift the rest.
                if line.startswith((f"{spelling}=", f"{spelling} ")):
                    value = line[len(spelling) :].lstrip("= ").strip()
                    break
        if not value or value.startswith("-"):
            continue
        entries.extend(part for part in re.split(r"[:;]", value) if part)
    return entries


def _roots_reaching(apps_dir: pathlib.Path, target: pathlib.Path) -> tuple[pathlib.Path, ...]:
    """The spec trees whose Robot runs can resolve files in ``target``, read from their config.

    There is one copy of aiwb_models.resource in the repository, and Robot finds it through
    the ``--pythonpath`` entries in each suite's argument file: today
    apps/ui/aiwb/specs/arguments.txt adds ../../../api/aiwb/specs, which is how the UI
    suites come to share this teardown with the API ones. Those entries are therefore what
    actually decides the scope of this guard.

    So they are read rather than restated. A hand-maintained root list is correct only
    until a third tree gains access, and nothing would report that -- the guard would
    quietly stop seeing a set of call sites, which is the same silent narrowing the
    existence checks in :func:`_suites` exist to prevent, one level up.
    """
    roots = []
    for arguments in sorted(apps_dir.rglob("arguments.txt")):
        lines = [line.strip() for line in arguments.read_text(encoding="utf-8").splitlines()]
        if any((arguments.parent / entry).resolve() == target for entry in _pythonpath_entries(lines)):
            roots.append(arguments.parent)
    # The target's own argument file adds ".", so a derivation that cannot see the target
    # means the entries were not parsed at all -- an empty result would otherwise read as
    # "no tree shares this", which is the failure mode being designed out.
    assert target in roots, f"no argument file resolves to {target}; the --pythonpath parse is broken"
    return tuple(roots)


DISCOVERY_ROOTS = _roots_reaching(APPS_DIR, SPECS_DIR)


# The teardown forms that may carry this keyword, as normalised cells. Composition is the
# established idiom for it, so the guard cannot simply forbid Run Keywords -- but it must
# not degrade into a denylist of blocking spellings either. Pinning the permitted forms
# keeps the same property the keyword body pin has: any step added at a call site fails,
# and the diff names it. A new scenario reusing an existing form costs nothing.
def _form(*cells: str) -> tuple[str, ...]:
    """One teardown spelling reduced the way Robot compares the names in it."""
    return tuple(robot_guards.normalize(cell) for cell in cells)


PERMITTED_TEARDOWN_FORMS = {
    _form(TEARDOWN),
    _form(
        "Run Keywords",
        TEARDOWN,
        "AND",
        "Close test browser",
        "AND",
        "Remove blocking AIM deployment for adapter if present",
    ),
    # The fine-tuning wizard suite's default. The wrapper it names is not trusted by name:
    # its body is pinned in PINNED_WRAPPERS, so a wait added inside it fails like one added here.
    _form("Run Keywords", "The fine-tuning job started by this test is torn down", "AND", "Close test browser"),
}


# Keywords that run the shared teardown on a scenario's behalf, by normalised name, with the
# exact body each may have. Allowing a wrapper's spelling at the call site says nothing about
# what the wrapper does, and a wait for Deleted added inside it never touches the call site or
# the teardown's own body -- the same route around the pin, one level further in. So every
# keyword through which a teardown reaches the shared one is pinned like the shared body is.
PINNED_WRAPPERS: dict[str, tuple[tuple[object, ...], ...]] = {
    robot_guards.normalize("The fine-tuning job started by this test is torn down"): (
        ("KEYWORD", "Get Variable Value", ("${TEST_FINETUNING_DISPLAY_NAME}", "${None}"), ("${display_name}=",)),
        ("IF", "$display_name is None"),
        ("RETURN", ()),
        ("END",),
        ("TRY",),
        # The only wait: for the submitted job to be listed so its id is known. It happens
        # before the cancellation, so it cannot be a wait for the job to be gone.
        ("KEYWORD", "Wait Until Keyword Succeeds", ("2 min", "5 sec", "Resolve submitted fine-tuning workload"), ()),
        ("KEYWORD", TEARDOWN, (), ("${response}=",)),
        ("EXCEPT", (), "${error}"),
        ("KEYWORD", "Log", ("Could not cancel the fine-tuning job named ${display_name}: ${error}", "WARN"), ()),
        ("RETURN", ()),
        ("END",),
        # A refused cancel is reported, not retried or waited on: the job may still be running,
        # and saying so is all a best-effort teardown can do.
        ("IF", "$response.status_code not in (200, 202, 204, 404)"),
        (
            "KEYWORD",
            "Log",
            (
                "The fine-tuning job named ${display_name} may still be running: "
                "cancelling it returned ${response.status_code}",
                "WARN",
            ),
            (),
        ),
        ("END",),
    ),
}


RESPONSE_SLOT = "${TEST_RESPONSE}"


def _slot_cells(row: tuple[object, ...]) -> set[str]:
    """The variable names a shape row names, as whole cells.

    Whole cells rather than a substring search over the row: a row mentioning
    ${TEST_RESPONSE_HEADERS} contains "TEST_RESPONSE" and would otherwise be counted as a
    write to the shared response slot, failing a change that never touched it.
    """
    cells: set[str] = set()
    for item in row:
        if isinstance(item, str):
            cells.add(item)
        elif isinstance(item, tuple):
            cells.update(part for part in item if isinstance(part, str))
    return cells


def _cells_of(shape: tuple[tuple[object, ...], ...]) -> set[str]:
    """Every cell of an executable body, for asking whether a name appears as one."""
    return {cell for row in shape for cell in _slot_cells(row)}


def _call(block: object, keyword: str) -> robot_guards.Call | None:
    """The block's call to ``keyword``, or ``None``. Normalised, so spelling is irrelevant."""
    wanted = robot_guards.normalize(keyword)
    return next((call for call in robot_guards.calls(block) if robot_guards.normalize(call.keyword) == wanted), None)


def test_cancellation_scenario_uses_a_disposable_job_not_the_shared_fixture() -> None:
    """The destructive scenario must not be handed the shared fixture.

    Read through Robot's parser: a step commented out is not a call, so it cannot satisfy
    any of these, where a text search matches the commented line just as well.
    """
    scenario = robot_guards.test_case(SUITE, "Cancel a running finetuning job")
    called = robot_guards.called_names(scenario)

    assert robot_guards.normalize("an in-progress fine-tuning job exists") in called
    assert robot_guards.normalize("a finetuning workload exists") not in called
    assert robot_guards.normalize("the finetuning job is cancelled") in called

    # The job is the scenario's own, and it is a GPU workload. If the cancel request or the
    # status poll fails, nothing else stops it: suite teardown only deletes the project at the
    # very end, so without a test teardown it keeps running through every later GPU test.
    #
    # Membership in the census, not the name appearing among the teardown's cells: a cell
    # can carry the name as data rather than run it, and `[Teardown]    Log    <the name>`
    # tears nothing down. The census routes through the same resolution as everything else,
    # so it answers whether the keyword is invoked rather than whether it is mentioned.
    users = {_case_id(suite, case) for suite, case, _ in _teardown_users()}
    assert _case_id(SUITE, scenario) in users, f"{scenario.name!r} must actually run {TEARDOWN!r}, not merely name it"


def test_cancellation_scenario_sizes_quota_for_its_own_job() -> None:
    """Owning a second job means paying for it: the project must be sized for two.

    The shared fixture may still be alive when this scenario starts its own job, so the
    default sizing -- one recipe's worth of GPU -- leaves the new job Pending against the
    project quota and the Running wait times out. That only shows up on a cluster that
    actually enforces quota, so nothing here fails without this guard.
    """
    scenario = robot_guards.test_case(SUITE, "Cancel a running finetuning job")

    quota_call = _call(scenario, "the project has fine-tuning quota available")
    assert quota_call is not None, "the scenario must request fine-tuning quota"
    assert "concurrent_workloads=2" in quota_call.args, f"quota must cover two jobs, got {quota_call.args!r}"

    quota = robot_guards.shape(robot_guards.keyword(RESOURCE, "The project has fine-tuning quota available"))
    # Declared: the [Arguments] row carries it, with or without a default (${name}=1).
    declared = next((row for row in quota if row[0] == "ARGUMENTS"), None)
    assert declared is not None, "the keyword must take arguments"
    assert any(cell.startswith("${concurrent_workloads}") for cell in _slot_cells(declared)), (
        f"the argument must be declared, got {declared!r}"
    )
    # Used: a keyword that accepted it and then sized off the bare recipe count would
    # satisfy the scenario-level assertion above and change nothing at all.
    assert any("${TEST_FINETUNING_GPU_COUNT} * ${concurrent_workloads}" in cell for cell in _cells_of(quota)), (
        "quota must scale the recipe GPU count by the requested concurrency"
    )


def test_in_progress_job_is_self_owned_and_never_cached() -> None:
    """The job must be independently created, proven Running, tracked, and kept out of the cache."""
    job = robot_guards.keyword(RESOURCE, "An in-progress fine-tuning job exists")
    called = robot_guards.called_names(job)
    cells = _cells_of(robot_guards.shape(job))

    assert robot_guards.normalize("Finetune dataset exists") in called
    assert robot_guards.normalize("Finetune model") in called
    assert robot_guards.normalize("Track workload for cleanup") in called
    assert any("${FINETUNING_CANCELLATION_PREFIX}-${random_suffix}" in cell for cell in cells)
    assert "${TEST_FINETUNING_WORKLOAD_ID}" in cells

    # Submission is asynchronous: without this wait the scenario cancels a Pending job and
    # stops covering the in-progress case its name promises. Running is asserted as an
    # argument of the wait, so a wait retargeted at Complete cannot pass on the word
    # appearing elsewhere in the body.
    wait = _call(job, "Wait For Resource Status")
    assert wait is not None, "the job must wait for a status before returning"
    assert "Running" in wait.args, f"wait must target Running, got {wait.args!r}"

    # Caching it would make the next scenario adopt a job that is about to be destroyed.
    assert not [cell for cell in cells if "_CACHED_FINETUNING" in cell]


def test_cancellation_does_not_clear_the_shared_cache() -> None:
    """Clearing the cache here would discard an intact fixture the cancellation never touched.

    This is the half that is easy to lose: the scenario can be repointed at its own job
    while cancellation still nukes the cache, which reintroduces the redundant GPU run
    with no visible change to the scenario.

    Both routes to the cache are pinned. Naming the variables alone is not enough: the
    resource already exposes "Clear cached finetuning workload", so a regression could
    discard the fixture through that helper without any cache variable appearing here.
    The two stems also differ -- _CACHED_FINETUNING is not a substring of
    _CACHED_FINETUNED_MODEL_ID -- so the broad check does not cover the latter, and both
    have to be named.
    """
    cancellation = robot_guards.keyword(RESOURCE, "The finetuning job is cancelled")
    called = robot_guards.called_names(cancellation)
    cells = _cells_of(robot_guards.shape(cancellation))

    assert robot_guards.normalize("Cancel finetuning job") in called
    assert robot_guards.normalize("Clear cached finetuning workload") not in called
    # A comment explaining why the cache is left alone is not a cell, so it neither
    # satisfies nor trips these -- which is the point of reading the parse rather than text.
    assert not [cell for cell in cells if "_CACHED_FINETUNING" in cell]
    assert not [cell for cell in cells if "_CACHED_FINETUNED_MODEL_ID" in cell]


def test_cancellation_prefix_is_a_name_not_a_selection_key() -> None:
    """The prefix must never become a denylist: ownership is an exact-match allowlist.

    Discovery and reusability must both key off the fixture marker. If either started
    consulting the cancellation prefix, a scenario that forgot the prefix would become
    adoptable, which is precisely the failure mode the allowlist rules out.
    """
    discovery = _cells_of(
        robot_guards.shape(robot_guards.keyword(RESOURCE, "Find owned finetuning workload in namespace"))
    )
    reusability = _cells_of(robot_guards.shape(robot_guards.keyword(RESOURCE, "Owned finetuning workload is reusable")))

    # The job keyword interpolates this variable, so a declaration carrying no real value
    # does not fail outright -- it silently produces a display name that is just the random
    # suffix. The parser already separates a value from a trailing comment and from no
    # value at all, so all three spellings arrive here as an empty tuple.
    declared = robot_guards.variables(RESOURCE)
    assert "${FINETUNING_CANCELLATION_PREFIX}" in declared, "FINETUNING_CANCELLATION_PREFIX is not declared"
    value = declared["${FINETUNING_CANCELLATION_PREFIX}"]
    assert value, "FINETUNING_CANCELLATION_PREFIX has no value"
    assert value[0] not in ("${EMPTY}", "${None}"), f"FINETUNING_CANCELLATION_PREFIX is empty: {value!r}"

    assert any("${FINETUNING_FIXTURE_SUFFIX}" in cell for cell in discovery)
    assert any("${FINETUNING_FIXTURE_SUFFIX}" in cell for cell in reusability)
    assert not [cell for cell in discovery if "FINETUNING_CANCELLATION_PREFIX" in cell]
    assert not [cell for cell in reusability if "FINETUNING_CANCELLATION_PREFIX" in cell]


def _case_id(
    suite: pathlib.Path,
    case: RobotTestCase,
    roots: tuple[pathlib.Path, ...] = DISCOVERY_ROOTS,
) -> tuple[str, str]:
    """A case's identity across the searched trees: its suite's path, and its title.

    Titles alone are not global identifiers -- the census spans many suites in two trees --
    and neither are suite basenames: seven names occur in both trees today (api_keys.robot,
    datasets.robot, workspaces.robot and others). Keyed on either alone, a same-titled case
    elsewhere can satisfy a clause after the intended one stops using this teardown, and
    the guard goes on protecting a call site nobody meant.

    Relative to what the roots have in common, so the key is the same shape whichever trees
    are being searched: ``api/aiwb/specs/finetuning.robot`` for the real pair.
    """
    base = pathlib.Path(os.path.commonpath([root.resolve() for root in roots]))
    return (suite.resolve().relative_to(base).as_posix(), case.name)


def _suites(roots: tuple[pathlib.Path, ...] = DISCOVERY_ROOTS) -> list[pathlib.Path]:
    """Every Robot suite under the trees that can reach RESOURCE.

    Each root is checked to exist and to hold suites, because globbing a path that is not
    there yields nothing and raises nothing. A renamed or moved spec directory would then
    take a whole tree of sharers out of view while every assertion still passed -- the
    sharing count stays above one on the remaining tree, so nothing downstream notices. A
    discovery that can go quiet is not a guard, and this one is load-bearing for the call
    sites the keyword body pin cannot see.

    Recursive, for the same reason: a suite added in a subdirectory would otherwise be
    silently out of scope. There are none today, which is exactly when the cost is zero.
    """
    suites: list[pathlib.Path] = []
    for root in roots:
        assert root.is_dir(), f"discovery root {root} does not exist; DISCOVERY_ROOTS is stale"
        found = sorted(root.rglob("*.robot"))
        assert found, f"discovery root {root} holds no Robot suites; DISCOVERY_ROOTS is stale"
        suites.extend(found)
    return suites


@functools.cache
def _keyword_index(roots: tuple[pathlib.Path, ...] = DISCOVERY_ROOTS) -> dict[str, tuple[robot_guards.Keyword, ...]]:
    """Every keyword defined in the reachable trees, by normalised name.

    Suites as well as resources: Robot lets a ``.robot`` file define its own keywords in a
    ``*** Keywords ***`` section, and three in these trees already do. A wrapper declared
    there resolves to nothing in a resource-only index, so the scenario using it is not a
    sharer -- invisible in the direction that reads as a pass, and the exact coverage this
    index exists to provide.

    **Every** definition of a name, not the first one parsed. Robot resolves a name in the
    importing suite's context -- a suite-local keyword beats an imported one -- and this
    index has no such context. Keeping one body by sort order therefore picks the wrong one
    whenever a name is defined twice, and if that body does not reach the teardown the real
    sharer is dropped: a silent miss, which is the direction that reads as a pass. Twelve
    names in these trees are already defined more than once, so this is not hypothetical.

    Resolving properly would mean following each suite's Resource imports transitively and
    reimplementing Robot's precedence inside a guard. Reading every definition and treating
    the name as reaching the teardown when any of them does gets this guard's answer right
    without that: it can over-report, and an over-report is a loud failure naming a
    genuinely ambiguous keyword, where the alternative is a wrapper that bypasses the
    allowlist unseen.

    Scoped to the discovery roots: a wrapper around this teardown is a spec-layer keyword,
    and indexing every resource on Robot's whole search path would cost far more to reach
    the same answer.
    """
    index: dict[str, tuple[robot_guards.Keyword, ...]] = {}
    for root in roots:
        for source in sorted(root.rglob("*.resource")) + sorted(root.rglob("*.robot")):
            for block in robot_guards.keywords(source):
                normalised = robot_guards.normalize(block.name)
                index[normalised] = (*index.get(normalised, ()), block)
    return index


# Robot's own keywords that run keywords given to them as arguments. A cell in one of these
# calls is an invocation; anywhere else it is a value, and following it reports a keyword
# that merely names another -- Log ${TEARDOWN} -- as running it.
_KEYWORD_RUNNING_PREFIX = "run keyword"
# The two that run a keyword without saying "Run Keyword". Named because nothing in their
# spelling marks them, and asserted to exist below so a rename is loud rather than silent.
_OTHER_KEYWORD_RUNNERS = ("Repeat Keyword", "Wait Until Keyword Succeeds")


def _composing_keywords() -> frozenset[str]:
    """The BuiltIn keywords whose arguments name keywords, read from the installed library.

    Derived rather than listed. A hand list is correct only until BuiltIn gains or renames
    one, and the omission is silent in the direction that reads as a pass: a wrapper using
    the missing spelling is not a sharer, so its form never meets the allowlist. Siblings
    make that easy to miss by eye -- ``Run Keyword And Return`` and
    ``Run Keyword And Return If`` are one entry apart and are not interchangeable.
    """
    exported = {
        attribute.replace("_", " ")
        for attribute in dir(BuiltIn)
        if not attribute.startswith("_") and callable(getattr(BuiltIn, attribute, None))
    }
    runners = {name for name in exported if name.lower().startswith(_KEYWORD_RUNNING_PREFIX)}
    for name in _OTHER_KEYWORD_RUNNERS:
        assert name.lower() in {exported_name.lower() for exported_name in exported}, (
            f"BuiltIn no longer exports {name!r}; _OTHER_KEYWORD_RUNNERS is stale"
        )
        runners.add(name)
    # A derivation that finds nothing would silently stop following every composed wrapper.
    # Run Keywords is the spelling this guard's own coverage exercises, so its absence means
    # the introspection broke rather than that BuiltIn changed.
    assert robot_guards.normalize("Run Keywords") in {robot_guards.normalize(name) for name in runners}, (
        f"BuiltIn introspection found no Run Keywords among {sorted(runners)}"
    )
    return frozenset(robot_guards.normalize(name) for name in runners)


_COMPOSING_KEYWORDS = _composing_keywords()


_VARIABLE = re.compile(r"[$@&%]\{")


def _is_variable(cell: str) -> bool:
    """Whether a cell names a keyword through a variable rather than spelling it out."""
    return bool(_VARIABLE.search(cell))


def _invoked_cells(call: robot_guards.Call, roots: tuple[pathlib.Path, ...] = DISCOVERY_ROOTS) -> tuple[str, ...]:
    """The cells of a call that name a keyword actually run.

    The runner is recognised through its namespace, since ``BuiltIn.Run Keywords`` runs the
    keywords in its arguments exactly as the bare spelling does.
    """
    normalised = robot_guards.normalize(_unqualified(robot_guards.without_bdd_prefix(call.keyword), roots))
    if normalised == robot_guards.normalize("Run Keywords"):
        # Two legal spellings. With AND markers the arguments are keyword-and-arguments
        # groups; with none, every argument is a keyword taking no arguments of its own.
        # Segmenting on AND regardless records only the first argument of the no-AND form,
        # so "Run Keywords    No Operation    <the fixture>" runs it and is not a sharer.
        marker = robot_guards.normalize("AND")
        if not any(robot_guards.normalize(arg) == marker for arg in call.args):
            return (call.keyword, *call.args)
        called = [call.keyword]
        next_is_keyword = True
        for arg in call.args:
            if next_is_keyword:
                called.append(arg)
                next_is_keyword = False
                continue
            if robot_guards.normalize(arg) == marker:
                next_is_keyword = True
        return tuple(called)
    if normalised in {
        robot_guards.normalize("Run Keyword If"),
        robot_guards.normalize("Run Keyword And Return If"),
    }:
        if len(call.args) < 2:
            return (call.keyword,)
        called = [call.keyword, call.args[1]]
        index = 2
        while index < len(call.args):
            marker = robot_guards.normalize(call.args[index])
            if marker == robot_guards.normalize("ELSE IF") and index + 2 < len(call.args):
                called.append(call.args[index + 2])
                index += 3
                continue
            if marker == robot_guards.normalize("ELSE") and index + 1 < len(call.args):
                called.append(call.args[index + 1])
                index += 2
                continue
            index += 1
        return tuple(called)
    if normalised in {
        robot_guards.normalize("Run Keyword Unless"),
        robot_guards.normalize("Run Keyword And Expect Error"),
        robot_guards.normalize("Repeat Keyword"),
    }:
        index = 1
    elif normalised == robot_guards.normalize("Wait Until Keyword Succeeds"):
        index = 2
    elif normalised in _COMPOSING_KEYWORDS:
        index = 0
    else:
        return (call.keyword,)
    if len(call.args) <= index:
        return (call.keyword,)
    return (call.keyword, call.args[index])


@functools.cache
def _module_names(roots: tuple[pathlib.Path, ...] = DISCOVERY_ROOTS) -> frozenset[str]:
    """The namespaces a keyword call may be qualified with: resources, suites, libraries.

    A library counts as much as a file does. ``BuiltIn.Run Keyword`` is a legal spelling of
    the runner, and unless the prefix is recognised the call reads as an unresolvable name
    rather than a runner, which drops the scenario out of the census. The standard library
    names come from Robot's own package for the same reason the runner set does -- a list
    written here would be right only until Robot ships another one.
    """
    libraries = {
        robot_guards.normalize(module.name)
        for module in pkgutil.iter_modules(robot.libraries.__path__)
        if module.name[:1].isupper()
    }
    return frozenset(
        {
            robot_guards.normalize(source.stem)
            for root in roots
            for source in (*root.rglob("*.resource"), *root.rglob("*.robot"))
        }
        | libraries
    )


def _unqualified(cell: str, roots: tuple[pathlib.Path, ...] = DISCOVERY_ROOTS) -> str:
    """A resource-qualified call reduced to the keyword it names.

    Robot lets a call name the file it comes from -- ``api_keys.Create api key`` is already
    used in this tree. Compared raw, such a cell matches neither the target's name nor any
    index key, so a qualified call reaches the shared teardown while disappearing from the
    census. Only a prefix that names a file actually in these trees is stripped, so a
    keyword whose own name contains a dot is left alone.
    """
    head, separator, tail = cell.partition(".")
    if separator and tail and robot_guards.normalize(head) in _module_names(roots):
        return tail
    return cell


@functools.cache
def _embedded_index(roots: tuple[pathlib.Path, ...] = DISCOVERY_ROOTS) -> tuple[tuple[Any, robot_guards.Keyword], ...]:
    """Keywords whose names take embedded arguments, with Robot's own matcher for each.

    ``Release ${kind} job`` is stored under a name no call ever spells, so a name-keyed
    lookup misses every use of it. That shape is common here -- 274 of the indexed names
    carry embedded arguments, including
    ``${group} menu group should be ${state:expanded|collapsed}`` in the UI resources -- so
    a wrapper defined that way would reach the shared teardown while leaving the census.

    Robot's own matcher decides the match rather than a pattern rebuilt here: the syntax
    includes custom regexes in the placeholders, and reimplementing it is precisely the
    interpreting-past-the-parse this reader avoids.
    """
    matchers = []
    for blocks in _keyword_index(roots).values():
        for block in blocks:
            embedded = EmbeddedArguments.from_name(block.name)
            if embedded is not None:
                matchers.append((embedded.name, block))
    return tuple(matchers)


def _definitions_of(
    name: str, roots: tuple[pathlib.Path, ...] = DISCOVERY_ROOTS
) -> tuple[str, tuple[robot_guards.Keyword, ...]]:
    """The keyword a cell as written runs: its normalised name and every definition of it.

    The one resolver both the census and the wrapper pin use, so a keyword one counts as
    reaching the teardown is never resolved differently by the other.

    Robot removes the BDD prefix before it resolves anything, and both resolutions here read
    the name as written: a namespace prefix ("And aiwb_models.X" heads on "And aiwb_models")
    and an embedded-argument pattern ("And Release ${kind} job" never matching "Release
    ${kind} job"). A resource-qualified call resolves to the keyword it names. A name that
    resolves to nothing as written is matched against the embedded-argument definitions, and
    only then, since an embedded pattern can also match a name with a literal definition and
    Robot prefers the literal.
    """
    plain = _unqualified(robot_guards.without_bdd_prefix(name), roots)
    normalised = robot_guards.normalize(plain)
    definitions = _keyword_index(roots).get(normalised, ())
    if not definitions:
        definitions = tuple(block for pattern, block in _embedded_index(roots) if pattern.fullmatch(plain))
    return normalised, definitions


def _reaches_teardown(
    name: str,
    roots: tuple[pathlib.Path, ...] = DISCOVERY_ROOTS,
    seen: frozenset[str] = frozenset(),
) -> bool:
    """Whether invoking ``name`` runs the shared teardown, directly or through a wrapper.

    A ``[Teardown]`` that names some other keyword which calls this one -- plus a blocking
    wait -- would otherwise not register as a sharer at all: not counted, and not subject
    to the permitted-form allowlist. Following the name closes that, and because a wrapper
    is never one of the permitted forms, introducing one fails and has to be looked at.

    A wrapper body is read the same way a ``[Teardown]`` cell is, but only where arguments
    really are keywords. ``Run Keywords`` and its BuiltIn siblings take the keywords they
    run as arguments, so a body that composes rather than calls reports only ``Run
    Keywords`` as a call and hides the teardown among that call's values -- the same shape
    that made composed teardowns invisible at the call site, one level further in.

    Everywhere else an argument is a value, so it is not followed: ``Log    <the teardown's
    name>`` runs nothing and must not read as a sharer.

    A name defined more than once reaches the teardown when **any** of its definitions
    does, because which one Robot picks depends on the importing suite's context that this
    has no access to. Assuming one is how a real sharer gets dropped.

    A resource-qualified call resolves to the keyword it names, so
    ``aiwb_models.<the fixture>`` is the fixture, and a name that resolves to nothing as
    written is matched against the embedded-argument definitions before it is given up on.

    A keyword-position cell that is a variable is refused rather than answered. Forwarding
    a keyword name through an argument -- ``[Arguments]    ${keyword}`` then
    ``Run Keyword    ${keyword}`` -- is an established pattern here (see
    ``testing/resources/common/resource_lifecycle.resource``), and following it would need
    dataflow across keyword arguments that this reader does not do. Answering "no" would
    read as a pass and hand back exactly the bypass the guard exists to close, so an
    unresolvable runner is an error naming the keyword and the cell.
    """
    normalised, definitions = _definitions_of(name, roots)
    if normalised == robot_guards.normalize(TEARDOWN):
        return True
    if normalised in seen:
        return False
    reached = False
    for block in definitions:
        for call in robot_guards.calls(block):
            for cell in _invoked_cells(call, roots):
                assert not _is_variable(cell), (
                    f"{block.name!r} runs {cell!r}, a keyword named by a variable, so what it "
                    "runs cannot be read from the source; resolve the forwarding or stop "
                    "reaching the shared teardown through it"
                )
                reached = reached or _reaches_teardown(cell, roots, seen | {normalised})
    return reached


def _wrappers(
    name: str,
    roots: tuple[pathlib.Path, ...] = DISCOVERY_ROOTS,
    seen: frozenset[str] = frozenset(),
) -> dict[str, tuple[robot_guards.Keyword, ...]]:
    """Every keyword between ``name`` and the shared teardown, by the name each is defined under.

    ``name`` must be a cell as written, never a normalised form: an embedded-argument
    definition is matched against the written name, and a name with its spaces removed
    matches no pattern, so the wrapper behind it would drop out of the pin unseen.

    Resolved through :func:`_definitions_of`, as :func:`_reaches_teardown` is, so a keyword
    that function counts as reaching the teardown is never missing here. Keyed by the definition's own
    name, normalised, because that is the one name an embedded-argument wrapper has. The
    teardown itself is excluded; its body has its own pin.
    """
    normalised, definitions = _definitions_of(name, roots)
    if normalised == robot_guards.normalize(TEARDOWN) or normalised in seen:
        return {}
    if not _reaches_teardown(name, roots):
        return {}
    found: dict[str, tuple[robot_guards.Keyword, ...]] = {}
    for block in definitions:
        key = robot_guards.normalize(block.name)
        found[key] = (*found.get(key, ()), block)
    for block in definitions:
        for call in robot_guards.calls(block):
            for cell in _invoked_cells(call, roots):
                found.update(_wrappers(cell, roots, seen | {normalised}))
    return found


def _case_fixture(case: RobotTestCase, default: robot_guards.Call | None) -> robot_guards.Call | None:
    """The teardown a case runs, as written: its own ``[Teardown]``, else the suite's default.

    A case-level ``[Teardown]`` overrides the setting, so the default applies only when the
    case declares none -- reading both would invent sharers that never run it.
    """
    own = [row for row in robot_guards.shape(case) if row[0] == "TEARDOWN"]
    if own:
        return robot_guards.Call(own[0][1], tuple(own[0][2]))
    return default


def _teardown_users(
    roots: tuple[pathlib.Path, ...] = DISCOVERY_ROOTS,
) -> list[tuple[pathlib.Path, RobotTestCase, tuple[str, ...]]]:
    """Every scenario in every reachable suite whose teardown runs the shared keyword.

    Returns the suite, the case, and the teardown's cells, so a caller can both count the
    sharers and inspect how each one spells its teardown.

    Three routes reach the keyword and all three are followed, because a route left out is
    a sharer the allowlist below never sees:

      - the case's own ``[Teardown]``, named or composed -- name and arguments are read
        together, since matching only the name cell drops every composed user;
      - the suite's ``Test Teardown`` setting, which runs for any case that declares none
        of its own;
      - a wrapper keyword named in either of the above that calls the teardown itself.
    """
    found = []
    for suite in _suites(roots):
        default = robot_guards.default_test_teardown(suite)
        for case in robot_guards.test_cases(suite):
            fixture = _case_fixture(case, default)
            if fixture is None:
                continue
            # The form keeps the whole spelling, because that is what the allowlist judges.
            # Reaching is decided from the cells the teardown actually invokes: a fixture
            # that merely passes the name as data -- Log <the teardown's name> -- runs
            # nothing, and counting it would fail a scenario that never touches the job.
            cells = _form(fixture.keyword, *fixture.args)
            invoked = _invoked_cells(fixture, roots)
            # Same refusal as inside a wrapper: a teardown that names its keyword through a
            # variable cannot be read, and answering "not a sharer" would be the bypass.
            dynamic = [cell for cell in invoked if _is_variable(cell)]
            assert not dynamic, (
                f"{suite.name}::{case.name} names its teardown keyword through {dynamic!r}, "
                "so what it runs cannot be read from the source"
            )
            if any(_reaches_teardown(cell, roots) for cell in invoked):
                found.append((suite, case, cells))
    return found


_NAMED_ROWS = ("KEYWORD", "SETUP", "TEARDOWN")


def _named_shape(shape: tuple[tuple[object, ...], ...]) -> tuple[tuple[object, ...], ...]:
    """A body shape with keyword names reduced the way Robot compares them.

    Case, spaces and underscores are insignificant to Robot, so a pin that compares the
    written spelling rejects a respelling that changes nothing -- a false red about correct
    code. Both spellings of this very body occur in the suite: `Get Project Namespace` and
    `Get project namespace` are the same call.

    Only the name cell is reduced. Arguments stay exact, because `expected_status=any` and
    `expected_status=ANY` are not the same request.
    """
    return tuple(
        (row[0], robot_guards.normalize(str(row[1])), *row[2:]) if row[0] in _NAMED_ROWS else row for row in shape
    )


# Scenarios known to release their job without cancelling it. An allowlist of identifiers,
# because "does not cancel" is a semantic property no spelling reveals: a UI scenario
# cancels through page interactions rather than a backend keyword, and any case that
# cancels can be renamed out of a forbidden-substring test -- "Stop a running job" reads as
# protected while cancelling exactly as before.
_API_SUITE = "api/aiwb/specs/finetuning.robot"
_UI_WIZARD = "ui/aiwb/specs/finetune_wizard.robot"
_UI_LORAS = "ui/aiwb/specs/loras.robot"
NON_CANCELLING_USERS = frozenset(
    {
        (_API_SUITE, "Adapter fine-tuning job reports its planned output"),
        (_API_SUITE, "Fine-tuning accepts the settings its base model reports"),
        (_API_SUITE, "Fine-tuning without settings trains with the base model's own"),
        (_API_SUITE, "Fine-tuning job uses every selected dataset"),
        (_API_SUITE, "Deleted dataset remains in fine-tuning job history"),
        (_UI_WIZARD, "Fine-tuning workload keeps the description entered by the user"),
        (_UI_LORAS, "Running LoRA fine-tuning jobs appear only with LoRA adapters"),
    }
)


def assert_call_site_contract(
    roots: tuple[pathlib.Path, ...],
    permitted: set[tuple[str, ...]],
    non_cancelling: frozenset[tuple[str, str]] = NON_CANCELLING_USERS,
    pinned_wrappers: dict[str, tuple[tuple[object, ...], ...]] | None = None,
) -> None:
    """The half of the rule that lives at the call sites, checked against a given tree.

    Taking the tree as an argument is what lets the clauses below be exercised against
    trees built to violate each one. Asserted only against the real tree, every clause
    could be weakened -- the count relaxed, the allowlist widened with an entry nothing
    uses, the cancellation filter dropped -- and the real tree would still satisfy it.
    """
    # Robot lets a suite-local definition shadow an imported one, so a second definition of
    # this very keyword would run instead of the pinned body while every call site kept its
    # allowlisted form -- a suite could redefine it to wait for Deleted and nothing here
    # would object. The real tree resolves it to the one definition in RESOURCE.
    definitions = _keyword_index(roots).get(robot_guards.normalize(TEARDOWN), ())
    assert len(definitions) <= 1, (
        f"the shared teardown has {len(definitions)} definitions; a second one shadows the "
        "body this guard pins, so the pin stops describing what runs"
    )

    users = _teardown_users(roots)
    assert len(users) > 1, f"teardown is not shared, only {[case.name for _, case, _ in users]} uses it"

    # Named, not inferred. Requiring every allowlisted scenario to still be a user makes a
    # rename or a deletion a deliberate edit here rather than a silent shrink -- the same
    # argument as the permitted-forms equality below.
    identified = {_case_id(suite, case, roots) for suite, case, _ in users}
    missing = sorted(non_cancelling - identified)
    assert not missing, (
        f"scenarios listed as non-cancelling users of this teardown no longer use it: {missing}; "
        "if one was renamed or deleted, update NON_CANCELLING_USERS"
    )
    assert non_cancelling, "no non-cancelling user is named; the best-effort rule has nothing to protect"

    # And an allowlisted scenario that starts cancelling through the backend keyword is
    # caught, so the list cannot quietly become untrue for the half that is mechanical.
    cancel = robot_guards.normalize("the finetuning job is cancelled")
    cancelling = sorted(
        _case_id(suite, case, roots)
        for suite, case, _ in users
        if _case_id(suite, case, roots) in non_cancelling and cancel in robot_guards.called_names(case)
    )
    assert not cancelling, f"listed as non-cancelling but cancels: {cancelling}"

    # Equality, not containment: an entry nothing uses is an allowlist widened without a
    # call site to justify it, which is how a blocking form gets pre-approved and then
    # quietly adopted. Both directions have to be a deliberate edit.
    forms = {cells for _, _, cells in users}
    assert forms == set(permitted), (
        "the teardown forms in use no longer match the permitted set; if a new step cannot "
        f"block on deletion, add its form: in use but not permitted {sorted(forms - set(permitted))}, "
        f"permitted but unused {sorted(set(permitted) - forms)}"
    )

    # A permitted form that names a wrapper approves only its spelling; what the wrapper runs
    # is approved here, by an exact body per wrapper. Equality again in both directions: an
    # unpinned wrapper is an unreviewed body, and a pin nothing reaches pre-approves one.
    pins = pinned_wrappers or {}
    reached: dict[str, tuple[robot_guards.Keyword, ...]] = {}
    for suite, case, _ in users:
        # The cells as written, not the normalised form the allowlist compares: only the
        # written name can be matched against an embedded-argument definition.
        fixture = _case_fixture(case, robot_guards.default_test_teardown(suite))
        assert fixture is not None
        for cell in _invoked_cells(fixture, roots):
            for name, blocks in _wrappers(cell, roots).items():
                reached[name] = tuple(dict.fromkeys((*reached.get(name, ()), *blocks)))
    assert set(reached) == set(pins), (
        "the keywords that reach the shared teardown no longer match the pinned wrappers: "
        f"unpinned {sorted(set(reached) - set(pins))}, pinned but unused {sorted(set(pins) - set(reached))}"
    )
    for name, definitions in reached.items():
        for block in definitions:
            assert _named_shape(robot_guards.shape(block)) == _named_shape(pins[name]), (
                f"wrapper {block.name!r} no longer has its pinned body; if the change cannot "
                "block on deletion, update PINNED_WRAPPERS"
            )


def test_shared_teardown_releases_the_job_without_blocking_on_deletion() -> None:
    """The teardown serves scenarios that never cancel, so it must not wait for Deleted.

    Cancellation is asynchronous. Waiting for the workload to reach Deleted here would fail
    scenarios whose own assertions already passed -- they merely created a job and need it
    released. The cancellation scenario asserts the Deleted state in its own body, which is
    where that assertion belongs and where a failure means something.

    Sharing is what makes this load-bearing, so it is pinned too: if the teardown ever served
    only the cancellation scenario, waiting here would be harmless and the rule would be noise.
    What is asserted is that relationship, not a headcount -- more than one user, at least one
    of them non-cancelling. Dropping to two users keeps the rule meaningful and is
    deliberately allowed; dropping to one is not.

    Three routes can reintroduce the wait, and pinning only one leaves the rule decorative:

      - the keyword body, pinned exactly rather than by listing constructs that must not
        appear. A denylist of blocking spellings is complete only until the next one is
        written -- a bare Sleep, a Wait Until Keyword Succeeds, a polling keyword with an
        innocuous name -- and each omission reads as a pass;
      - the call site, because a ``[Teardown]`` may compose keywords and three scenarios
        already do. ``Run Keywords    <this>    AND    Wait For Resource Status ... Deleted``
        never touches the body. So the permitted teardown spellings are pinned too, by the
        same allowlist argument;
      - indirection, either a suite-level ``Test Teardown`` standing in for the cases that
        declare none, or a wrapper keyword that calls this one. Both are followed by
        :func:`_teardown_users`. A suite-level teardown is judged by its form like any
        other; a wrapper must also have its exact body pinned in ``PINNED_WRAPPERS``, so a
        wait added inside it fails just as one added at the call site does.
    """
    assert_call_site_contract(DISCOVERY_ROOTS, PERMITTED_TEARDOWN_FORMS, pinned_wrappers=PINNED_WRAPPERS)

    assert _named_shape(robot_guards.shape(robot_guards.keyword(RESOURCE, TEARDOWN))) == _named_shape(
        (
            ("KEYWORD", "Get variable value", ("${TEST_FINETUNING_WORKLOAD_ID}", "${None}"), ("${workload_id}=",)),
            ("IF", "$workload_id is None"),
            ("RETURN", ()),
            ("END",),
            ("KEYWORD", "Get Project Namespace", (), ("${namespace}=",)),
            # expected_status=any, not a success code: a job that is already gone must not turn
            # cleanup into a failure, which is the same false red as blocking on deletion.
            (
                "KEYWORD",
                "Cancel finetuning job",
                ("${workload_id}", "namespace=${namespace}", "expected_status=any"),
                ("${response}=",),
            ),
            # Returned rather than judged: the wizard's wrapper warns on a refused cancel, and
            # judging it here would fail every scenario whose job was already gone.
            ("RETURN", ("${response}",)),
        )
    )


def assert_response_slot_contract(
    setup: tuple[tuple[object, ...], ...],
    action: tuple[tuple[object, ...], ...],
) -> None:
    """Who may leave a value in the shared response slot, checked against given bodies.

    Taking the bodies as arguments is what lets the whole-cell comparison below be
    exercised against a body that mentions a different variable with the same prefix. Read
    only off the real keyword, a substring check passes today and starts failing the day
    someone introduces ${TEST_RESPONSE_HEADERS} for reasons unrelated to this rule.
    """
    assert setup[-1] == ("VAR", RESPONSE_SLOT, ("${None}",), "TEST"), (
        f"setup must clear the shared response slot last, ends with {setup[-1]!r}"
    )

    # Clearing it anywhere but last would be undone by a later call that records one.
    touches = [row for row in setup if RESPONSE_SLOT in _slot_cells(row)]
    assert len(touches) == 1, f"setup must touch the response slot exactly once, found {touches!r}"

    # The action owns the slot outright, and owning it means writing it last. Counting
    # direct rows is not enough: a helper called afterwards can overwrite the slot without
    # naming it here, leaving the count right while the scenario's Then step reads whatever
    # that helper left. Nothing may follow the write, so nothing can.
    action_touches = [row for row in action if RESPONSE_SLOT in _slot_cells(row)]
    assert action_touches == [("VAR", RESPONSE_SLOT, ("${response}",), "TEST")], (
        f"the action must record its response and touch the slot only once, found {action_touches!r}"
    )
    assert action[-1] == ("VAR", RESPONSE_SLOT, ("${response}",), "TEST"), (
        f"the action must record its response last, ends with {action[-1]!r}"
    )


def test_destructive_setup_leaves_no_response_for_the_cancellation_to_be_confused_with() -> None:
    """Setup must end with the shared response slot cleared, not merely never assign it.

    ${TEST_RESPONSE} is test-scoped scratch space shared across the suite's keywords, and
    generic Then steps read it. (Every write to it in this tree is scope=TEST; it does not
    survive into the next test.) Asserting
    that this keyword contains no TEST_RESPONSE write is not enough, because it does not
    write the slot directly -- it calls keywords that do. "Finetune dataset exists" reaches
    "Upload dataset request is sent", which records its own response. So the slot is left
    holding a successful upload: a stale, plausible-looking response that any assertion
    reached before the When step would read as the cancellation's.

    The guarantee is therefore positive and order-dependent: the last statement clears the
    slot, so whatever the transitive calls left there is gone by the time the scenario acts.
    """
    assert_response_slot_contract(
        robot_guards.shape(robot_guards.keyword(RESOURCE, "An in-progress fine-tuning job exists")),
        robot_guards.shape(robot_guards.keyword(RESOURCE, "The finetuning job is cancelled")),
    )


# --------------------------------------------------------------------------------------
# Coverage for the guard's own mechanisms.
#
# Everything above reads the real trees, and a guard asserted only against the tree it was
# written for can be weakened without any test objecting -- the tree goes on satisfying a
# clause that no longer says anything. These exercise the mechanisms against trees built to
# violate one clause each, so a mechanism that stops working fails here rather than in a
# later review.
# --------------------------------------------------------------------------------------


def _spec_tree(root: pathlib.Path, **files: str) -> tuple[pathlib.Path, ...]:
    """A synthetic spec tree. Keys are paths under the root, ``__`` meaning a separator."""
    for name, body in files.items():
        path = root / name.replace("__", "/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    _keyword_index.cache_clear()
    return (root,)


def _ids(*names: str, suite: str = "suite.robot") -> frozenset[tuple[str, str]]:
    """Case identities inside a synthetic tree, whose suites sit at the tree root."""
    return frozenset((suite, name) for name in names)


def _case(name: str, teardown: str = "", body: str = "    No Operation\n") -> str:
    fixture = f"    [Teardown]    {teardown}\n" if teardown else ""
    return f"{name}\n{fixture}{body}\n"


def _suite(*cases: str, test_teardown: str = "") -> str:
    settings = f"*** Settings ***\nTest Teardown    {test_teardown}\n\n" if test_teardown else ""
    return f"{settings}*** Test Cases ***\n" + "".join(cases)


def test_a_composed_teardown_counts_as_a_sharer(tmp_path: pathlib.Path) -> None:
    """Reading only the teardown's name cell drops every composed user from the census.

    That is the shape that let a blocking wait in: the scenario left the sharer count at
    the same moment it gained the wait, so neither the count nor the allowlist objected.
    """
    roots = _spec_tree(
        tmp_path,
        **{
            "suite.robot": _suite(
                _case("Plain", TEARDOWN),
                _case("Composed", f"Run Keywords    {TEARDOWN}    AND    Close test browser"),
            )
        },
    )

    users = _teardown_users(roots)

    assert sorted(case.name for _, case, _ in users) == ["Composed", "Plain"]


def test_a_suite_level_teardown_counts_and_a_case_teardown_overrides_it(tmp_path: pathlib.Path) -> None:
    """A teardown declared once for the suite runs for every case that declares none.

    Robot lets the setting stand in for the whole suite, so a guard reading only case
    bodies sees those cases as having no teardown at all -- invisible in the direction that
    reads as a pass. The override matters too: counting both would invent a sharer.
    """
    roots = _spec_tree(
        tmp_path,
        **{
            "suite.robot": _suite(
                _case("Inherits the setting"),
                _case("Brings its own", "Close test browser"),
                test_teardown=TEARDOWN,
            )
        },
    )

    users = _teardown_users(roots)

    assert [case.name for _, case, _ in users] == ["Inherits the setting"]


def test_a_wrapper_keyword_counts_as_a_sharer(tmp_path: pathlib.Path) -> None:
    """A teardown that reaches the keyword through another keyword is still a sharer.

    Otherwise the indirection is a way out of the guard entirely: not counted, and so never
    measured against the permitted forms.
    """
    roots = _spec_tree(
        tmp_path,
        **{
            "resources__wrap.resource": (
                f"*** Keywords ***\nRelease the job and wait\n    {TEARDOWN}\n    Wait For Resource Status    Deleted\n"
            ),
            "suite.robot": _suite(_case("Hides behind a wrapper", "Release the job and wait")),
        },
    )

    users = _teardown_users(roots)

    assert [case.name for _, case, _ in users] == ["Hides behind a wrapper"]


def test_a_duplicated_wrapper_name_is_followed_through_every_definition(tmp_path: pathlib.Path) -> None:
    """Keeping one body by sort order drops the real sharer when the other one reaches.

    Robot resolves a name in the importing suite's context, which this index has none of.
    Here the definition that sorts first does *not* reach the teardown and the suite-local
    one does -- so keeping the first silently omits the sharer and lets its blocking form
    bypass the allowlist. Twelve names in the real trees are already defined more than
    once, so the ordering is not a contrived input.
    """
    roots = _spec_tree(
        tmp_path,
        **{
            # Sorts before "suite.robot", and its body never touches the fixture.
            "resources__aaa.resource": "*** Keywords ***\nRelease the job and wait\n    Close test browser\n",
            "suite.robot": _suite(
                _case("Direct", TEARDOWN),
                _case("Uses the duplicated name", "Release the job and wait"),
            )
            + f"\n*** Keywords ***\nRelease the job and wait\n    {TEARDOWN}\n"
            + "    Wait For Resource Status    Deleted\n",
        },
    )

    assert len(_keyword_index(roots)[robot_guards.normalize("Release the job and wait")]) == 2

    users = _teardown_users(roots)

    assert sorted(case.name for _, case, _ in users) == ["Direct", "Uses the duplicated name"]


def test_a_wrapper_defined_in_the_suite_itself_counts_as_a_sharer(tmp_path: pathlib.Path) -> None:
    """A suite may declare its own keywords, and three in these trees already do.

    A wrapper declared in a suite's ``*** Keywords ***`` section resolves to nothing in an
    index built from resources alone, so the scenario using it is not a sharer at all --
    neither counted nor measured against the permitted forms. Same hole as the wrapper and
    composition cases, reached through where the keyword is *defined* rather than how it is
    invoked.
    """
    roots = _spec_tree(
        tmp_path,
        **{
            "suite.robot": _suite(
                _case("Direct", TEARDOWN),
                _case("Suite-local wrapper", "Release the job and wait"),
            )
            + f"\n*** Keywords ***\nRelease the job and wait\n    {TEARDOWN}\n"
            + "    Wait For Resource Status    Deleted\n",
        },
    )

    users = _teardown_users(roots)

    assert sorted(case.name for _, case, _ in users) == ["Direct", "Suite-local wrapper"]

    # Being seen is what subjects it to the allowlist: a wrapper is not a permitted form.
    with pytest.raises(AssertionError, match="in use but not permitted"):
        assert_call_site_contract(roots, {_form(TEARDOWN)}, _ids("Direct", "Suite-local wrapper"))


def test_a_wrapper_that_composes_the_teardown_counts_as_a_sharer(tmp_path: pathlib.Path) -> None:
    """A wrapper may compose the fixture instead of calling it, and that is the same hole.

    ``Run Keywords`` takes the keywords it runs as arguments, so such a body reports only
    ``Run Keywords`` as a call and the teardown sits among its values. Following names
    alone, the wrapper is not a sharer at all -- so it is neither counted nor measured
    against the permitted forms, and its blocking step passes unseen. This is the call-site
    composition bug one level in, which is why it is worth its own case rather than being
    folded into the wrapper test above.
    """
    roots = _spec_tree(
        tmp_path,
        **{
            "resources__wrap.resource": (
                "*** Keywords ***\nRelease the job and wait\n"
                f"    Run Keywords    {TEARDOWN}    AND    Wait For Resource Status    Deleted\n"
            ),
            "suite.robot": _suite(
                _case("Direct", TEARDOWN),
                _case("Hides behind a composing wrapper", "Release the job and wait"),
            ),
        },
    )

    users = _teardown_users(roots)

    assert sorted(case.name for _, case, _ in users) == ["Direct", "Hides behind a composing wrapper"]

    # And being seen is what subjects it to the allowlist: a wrapper is not a permitted form.
    with pytest.raises(AssertionError, match="in use but not permitted"):
        assert_call_site_contract(roots, {_form(TEARDOWN)}, _ids("Direct", "Hides behind a composing wrapper"))


_WRAPPER = "Release this test's job"
_WRAPPER_BODY = f"*** Keywords ***\n{_WRAPPER}\n    Log    releasing\n    {TEARDOWN}\n"


def _wrapped_tree(root: pathlib.Path, wrapper_body: str) -> tuple[pathlib.Path, ...]:
    return _spec_tree(
        root,
        **{
            "resources__wrap.resource": wrapper_body,
            "suite.robot": _suite(_case("Direct", TEARDOWN), _case("Through a wrapper", _WRAPPER)),
        },
    )


_WRAPPER_PIN: dict[str, tuple[tuple[object, ...], ...]] = {
    robot_guards.normalize(_WRAPPER): (("KEYWORD", "Log", ("releasing",), ()), ("KEYWORD", TEARDOWN, (), ())),
}
_WRAPPED_FORMS = {_form(TEARDOWN), _form(_WRAPPER)}


def test_a_permitted_wrapper_passes_only_with_its_body_pinned(tmp_path: pathlib.Path) -> None:
    """Permitting a wrapper's spelling must not approve whatever the wrapper runs."""
    roots = _wrapped_tree(tmp_path, _WRAPPER_BODY)

    assert_call_site_contract(roots, _WRAPPED_FORMS, _ids("Direct", "Through a wrapper"), _WRAPPER_PIN)

    with pytest.raises(AssertionError, match="unpinned"):
        assert_call_site_contract(roots, _WRAPPED_FORMS, _ids("Direct", "Through a wrapper"))


def test_a_wait_added_inside_a_pinned_wrapper_fails(tmp_path: pathlib.Path) -> None:
    """The regression the pin exists for: the call site is unchanged and still permitted."""
    roots = _wrapped_tree(tmp_path, _WRAPPER_BODY + "    Wait For Resource Status    Deleted\n")

    with pytest.raises(AssertionError, match="no longer has its pinned body"):
        assert_call_site_contract(roots, _WRAPPED_FORMS, _ids("Direct", "Through a wrapper"), _WRAPPER_PIN)


@pytest.mark.parametrize(
    "body",
    [
        # Same length as the pin: a statement swapped for a wait, not appended.
        pytest.param(
            f"*** Keywords ***\n{_WRAPPER}\n    Wait For Resource Status    Deleted\n    {TEARDOWN}\n",
            id="statement-swapped",
        ),
        # Same keyword, only an argument changed.
        pytest.param(
            f"*** Keywords ***\n{_WRAPPER}\n    Log    waiting for deletion\n    {TEARDOWN}\n",
            id="argument-changed",
        ),
        # Same keyword and arguments, only the assigned variable changed.
        pytest.param(
            f"*** Keywords ***\n{_WRAPPER}\n    ${{state}}=    Log    releasing\n    {TEARDOWN}\n",
            id="assignment-changed",
        ),
    ],
)
def test_a_same_length_edit_of_a_pinned_wrapper_fails(tmp_path: pathlib.Path, body: str) -> None:
    """The pin compares every statement in full, not just how many there are or of which kind."""
    roots = _wrapped_tree(tmp_path, body)

    with pytest.raises(AssertionError, match="no longer has its pinned body"):
        assert_call_site_contract(roots, _WRAPPED_FORMS, _ids("Direct", "Through a wrapper"), _WRAPPER_PIN)


def test_a_wrapper_pin_nothing_reaches_fails(tmp_path: pathlib.Path) -> None:
    """A pin with no wrapper behind it pre-approves a body nobody reviewed in use."""
    roots = _spec_tree(tmp_path, **{"suite.robot": _suite(_case("First", TEARDOWN), _case("Second", TEARDOWN))})

    with pytest.raises(AssertionError, match="pinned but unused"):
        assert_call_site_contract(roots, {_form(TEARDOWN)}, _ids("First", "Second"), _WRAPPER_PIN)


def test_a_wrapper_reached_through_another_wrapper_is_pinned_too(tmp_path: pathlib.Path) -> None:
    """Pinning only the outer wrapper would leave the inner one free to wait."""
    roots = _wrapped_tree(
        tmp_path,
        f"*** Keywords ***\n{_WRAPPER}\n    Inner release\n\nInner release\n    {TEARDOWN}\n"
        "    Wait For Resource Status    Deleted\n",
    )
    outer_only: dict[str, tuple[tuple[object, ...], ...]] = {
        robot_guards.normalize(_WRAPPER): (("KEYWORD", "Inner release", (), ()),)
    }

    with pytest.raises(AssertionError, match="unpinned.*innerrelease"):
        assert_call_site_contract(roots, _WRAPPED_FORMS, _ids("Direct", "Through a wrapper"), outer_only)


def test_an_embedded_argument_wrapper_is_pinned_like_a_literal_one(tmp_path: pathlib.Path) -> None:
    """The naming style of a wrapper must not decide whether its body is pinned.

    An embedded-argument wrapper is called by a name no definition spells. Resolving it
    from a normalised cell matches no pattern, so a wait inside it passed the guard while
    the same wrapper with a literal name was refused.
    """
    roots = _spec_tree(
        tmp_path,
        **{
            "resources__wrap.resource": (
                f"*** Keywords ***\nRelease ${{kind}} job\n    {TEARDOWN}\n    Wait For Resource Status    Deleted\n"
            ),
            "suite.robot": _suite(_case("Direct", TEARDOWN), _case("Embedded wrapper", "Release gpu job")),
        },
    )
    forms = {_form(TEARDOWN), _form("Release gpu job")}

    with pytest.raises(AssertionError, match=r"unpinned \['release\$\{kind\}job'\]"):
        assert_call_site_contract(roots, forms, _ids("Direct", "Embedded wrapper"))

    pinned: dict[str, tuple[tuple[object, ...], ...]] = {
        robot_guards.normalize("Release ${kind} job"): (("KEYWORD", TEARDOWN, (), ()),),
    }
    with pytest.raises(AssertionError, match="no longer has its pinned body"):
        assert_call_site_contract(roots, forms, _ids("Direct", "Embedded wrapper"), pinned)


_INNER_WAITS = f"Inner release\n    {TEARDOWN}\n    Wait For Resource Status    Deleted\n"


@pytest.mark.parametrize(
    "spelling",
    [
        pytest.param("wrap.Inner release", id="resource-qualified"),
        pytest.param("And Inner release", id="bdd-prefixed"),
        pytest.param("And wrap.Inner release", id="both"),
    ],
)
def test_an_inner_wrapper_is_pinned_however_the_outer_one_spells_it(tmp_path: pathlib.Path, spelling: str) -> None:
    """A wait in an inner wrapper must not escape the pin through how the outer one names it."""
    roots = _wrapped_tree(tmp_path, f"*** Keywords ***\n{_WRAPPER}\n    {spelling}\n\n{_INNER_WAITS}")
    outer_only: dict[str, tuple[tuple[object, ...], ...]] = {
        robot_guards.normalize(_WRAPPER): (("KEYWORD", spelling, (), ()),)
    }

    with pytest.raises(AssertionError, match="unpinned.*innerrelease"):
        assert_call_site_contract(roots, _WRAPPED_FORMS, _ids("Direct", "Through a wrapper"), outer_only)


def test_every_definition_of_a_pinned_wrapper_is_compared(tmp_path: pathlib.Path) -> None:
    """Comparing only the first definition lets a second one, the one Robot may run, wait."""
    roots = _spec_tree(
        tmp_path,
        **{
            "resources__aaa.resource": f"*** Keywords ***\n{_WRAPPER}\n    Log    releasing\n    {TEARDOWN}\n",
            "resources__zzz.resource": (
                f"*** Keywords ***\n{_WRAPPER}\n    Log    releasing\n    {TEARDOWN}\n"
                "    Wait For Resource Status    Deleted\n"
            ),
            "suite.robot": _suite(_case("Direct", TEARDOWN), _case("Through a wrapper", _WRAPPER)),
        },
    )

    with pytest.raises(AssertionError, match="no longer has its pinned body"):
        assert_call_site_contract(roots, _WRAPPED_FORMS, _ids("Direct", "Through a wrapper"), _WRAPPER_PIN)


def test_a_case_teardown_overrides_the_suite_default_for_the_pin(tmp_path: pathlib.Path) -> None:
    """The pin follows the teardown a case actually runs, not the suite's default."""
    roots = _spec_tree(
        tmp_path,
        **{
            "resources__wrap.resource": (
                f"*** Keywords ***\n{_WRAPPER}\n    Log    releasing\n    {TEARDOWN}\n\n"
                f"Waiting release\n    {TEARDOWN}\n    Wait For Resource Status    Deleted\n"
            ),
            "suite.robot": _suite(
                _case("Through a wrapper"),
                _case("Own teardown", "Waiting release"),
                test_teardown=_WRAPPER,
            ),
        },
    )

    with pytest.raises(AssertionError, match=r"unpinned \['waitingrelease'\]"):
        assert_call_site_contract(
            roots,
            {_form(_WRAPPER), _form("Waiting release")},
            _ids("Through a wrapper", "Own teardown"),
            _WRAPPER_PIN,
        )


def test_a_suite_in_a_subdirectory_is_in_scope(tmp_path: pathlib.Path) -> None:
    """Discovery recurses, so a suite cannot be put out of view by moving it one level down."""
    roots = _spec_tree(tmp_path, **{"nested__deep.robot": _suite(_case("Nested", TEARDOWN))})

    assert [case.name for _, case, _ in _teardown_users(roots)] == ["Nested"]


def test_a_root_that_yields_nothing_is_an_error_not_an_empty_scope(tmp_path: pathlib.Path) -> None:
    """Globbing a missing or empty tree returns nothing and raises nothing.

    Left alone that silently drops every sharer in the tree while the remaining trees keep
    the count above one, so nothing downstream notices the guard went half-blind.
    """
    with pytest.raises(AssertionError, match="does not exist"):
        _suites((tmp_path / "gone",))

    (tmp_path / "empty").mkdir()
    with pytest.raises(AssertionError, match="holds no Robot suites"):
        _suites((tmp_path / "empty",))


@pytest.mark.parametrize(
    "spelling",
    [
        "--pythonpath\n../target",
        "-P\n../target",
        "--pythonpath=../target",
        "-P=../target",
        "--pythonpath ../target",
        "-P ../target",
        "--pythonpath\n../other:../target",
        "--pythonpath\n../other;../target",
        "--pythonpath ../other:../target",
        "--pythonpath\n# a note about why\n../target",
        "--pythonpath\n\n../target",
        "-P\n# a note\n\n../target",
    ],
)
def test_every_pythonpath_spelling_robot_accepts_is_read(spelling: str) -> None:
    """A spelling the parser does not recognise is a tree that silently leaves the census.

    Only the first form is in use today; the others are read so that adopting one later is
    not a scope change nobody sees.
    """
    assert "../target" in _pythonpath_entries(spelling.splitlines())


def test_a_path_containing_spaces_is_one_value() -> None:
    """Splitting an option line on every space takes only the first fragment as the path.

    Robot treats everything after the flag as the value, so a directory with a space in it
    must survive intact; the repository pins the same case in
    ``test_library_import_collision.py``.
    """
    assert _pythonpath_entries(["--pythonpath /some path/with spaces"]) == ["/some path/with spaces"]
    assert _pythonpath_entries(["--pythonpath=/some path"]) == ["/some path"]


def test_a_commented_out_pythonpath_is_not_read() -> None:
    """A commented entry adds nothing to Robot's search path, so it must add nothing here."""
    assert _pythonpath_entries(["# --pythonpath", "../target"]) == []
    assert _pythonpath_entries(["--pythonpath", "# ../target", "../target"]) == ["../target"]


def test_a_flag_is_never_taken_as_the_previous_flag_s_value() -> None:
    """A dangling --pythonpath must not swallow the next option as a directory.

    Waiting for a value across comments and blanks means the wait has to end somewhere:
    without this, a flag with no value turns whatever option follows it into a search-path
    entry, and the census then depends on an argument file's option order.
    """
    assert _pythonpath_entries(["--pythonpath", "--outputdir", "results"]) == []
    assert _pythonpath_entries(["--pythonpath", "-d", "results"]) == []


def test_the_root_set_follows_the_configured_search_path(tmp_path: pathlib.Path) -> None:
    """The roots are derived from config, not restated, so a tree gaining access is adopted.

    A hand-written list is correct only until a third tree reaches the resource, and nothing
    would report that -- the guard would simply stop seeing those call sites.
    """
    target = tmp_path / "apps" / "api" / "aiwb" / "specs"
    target.mkdir(parents=True)
    (target / "arguments.txt").write_text("--pythonpath\n.\n", encoding="utf-8")
    other = tmp_path / "apps" / "ui" / "aiwb" / "specs"
    other.mkdir(parents=True)
    (other / "arguments.txt").write_text("--pythonpath\n../../../api/aiwb/specs\n", encoding="utf-8")
    stranger = tmp_path / "apps" / "api" / "airm" / "specs"
    stranger.mkdir(parents=True)
    (stranger / "arguments.txt").write_text("--pythonpath\n.\n", encoding="utf-8")

    roots = _roots_reaching(tmp_path / "apps", target)

    assert roots == (target, other)


def test_the_modules_root_set_is_the_one_its_config_derives() -> None:
    """The roots in use must be what the search-path config resolves to, right now.

    A hand list identical to the derivation today cannot be told apart from it by
    behaviour -- that is what "equivalent" means, so reversion to one is not what this
    closes. What it does close is divergence: the moment a tree gains or loses access, a
    stale list stops matching and fails here, immediately and by name, rather than
    indirectly through some other clause.
    """
    assert DISCOVERY_ROOTS == _roots_reaching(APPS_DIR, SPECS_DIR)


def test_every_builtin_that_runs_a_keyword_from_its_arguments_is_followed() -> None:
    """The set follows the installed BuiltIn, so a spelling cannot be missing by omission.

    A missing entry is silent in the direction that reads as a pass: a wrapper using it is
    not a sharer, so its form never meets the allowlist. Near-identical siblings are what
    a hand list drops -- ``Run Keyword And Return`` and ``Run Keyword And Return If`` read
    as one entry and are not interchangeable.
    """
    exported = {
        attribute.replace("_", " ")
        for attribute in dir(BuiltIn)
        if not attribute.startswith("_") and callable(getattr(BuiltIn, attribute, None))
    }
    expected = {name for name in exported if name.lower().startswith("run keyword")}
    expected.update(_OTHER_KEYWORD_RUNNERS)

    assert _COMPOSING_KEYWORDS == {robot_guards.normalize(name) for name in expected}
    # Named as well as derived: the conditional sibling is the one an eye skips, so a
    # derivation that stopped returning it would otherwise only show up as a missed sharer.
    assert robot_guards.normalize("Run Keyword And Return If") in _COMPOSING_KEYWORDS


@pytest.mark.parametrize(
    "teardown_body",
    [
        "Run Keywords    No Operation    <FIXTURE>",
        "Run Keyword And Return If    ${cond}    <FIXTURE>",
        "Run Keyword If    ${cond}    <FIXTURE>",
        "Wait Until Keyword Succeeds    3x    1s    <FIXTURE>",
        "Repeat Keyword    2    <FIXTURE>",
    ],
)
def test_a_wrapper_using_any_builtin_runner_counts_as_a_sharer(tmp_path: pathlib.Path, teardown_body: str) -> None:
    """Every BuiltIn that runs a keyword from its arguments hides the fixture the same way.

    The wrapper reports only the runner as its call, with the fixture among that call's
    values, so a runner the set does not know is a sharer that never meets the allowlist.
    """
    roots = _spec_tree(
        tmp_path,
        **{
            "resources__wrap.resource": (
                "*** Keywords ***\nRelease the job and wait\n"
                f"    {teardown_body.replace('<FIXTURE>', TEARDOWN)}\n"
                "    Wait For Resource Status    Deleted\n"
            ),
            "suite.robot": _suite(
                _case("Direct", TEARDOWN),
                _case("Hides behind a runner", "Release the job and wait"),
            ),
        },
    )

    assert sorted(case.name for _, case, _ in _teardown_users(roots)) == ["Direct", "Hides behind a runner"]


def test_a_teardown_that_only_logs_the_name_is_not_a_sharer(tmp_path: pathlib.Path) -> None:
    """A fixture may pass the keyword's name as data rather than run it.

    ``[Teardown]    Log    <the teardown's name>`` logs a string and tears nothing down.
    Following every teardown argument as though it were executable counts that scenario as
    a sharer, and then fails it against the permitted forms -- a red build about a scenario
    that never touches the job. The wrapper bodies already restrict this to the BuiltIn
    runners; the call site has to do the same.
    """
    roots = _spec_tree(
        tmp_path,
        **{
            "suite.robot": _suite(
                _case("Direct", TEARDOWN),
                _case("Only logs the name", f"Log    {TEARDOWN}"),
                _case("Composes it properly", f"Run Keywords    {TEARDOWN}    AND    Close test browser"),
            )
        },
    )

    assert sorted(case.name for _, case, _ in _teardown_users(roots)) == ["Composes it properly", "Direct"]


def test_a_keyword_that_merely_names_the_teardown_is_not_a_sharer(tmp_path: pathlib.Path) -> None:
    """Following every argument makes a keyword that only mentions the name look like a user.

    ``Log    <the teardown's name>`` runs nothing. Counting it puts a scenario in the census
    that never tears anything down, and then fails it against the permitted forms -- a red
    build about a keyword that does not touch the fixture.
    """
    roots = _spec_tree(
        tmp_path,
        **{
            "resources__log.resource": f"*** Keywords ***\nJust logs\n    Log    {TEARDOWN}\n",
            "suite.robot": _suite(_case("Direct", TEARDOWN), _case("Only logs the name", "Just logs")),
        },
    )

    assert [case.name for _, case, _ in _teardown_users(roots)] == ["Direct"]


@pytest.mark.parametrize(
    "teardown_body",
    [
        f"Run Keywords    Log    {TEARDOWN}    AND    No Operation",
        f"Run Keyword And Return If    ${{cond}}    Log    {TEARDOWN}",
        f"Run Keyword If    ${{cond}}    Log    {TEARDOWN}",
        f"Wait Until Keyword Succeeds    3x    1s    Log    {TEARDOWN}",
        f"Repeat Keyword    2    Log    {TEARDOWN}",
    ],
)
def test_a_runner_argument_that_only_mentions_the_teardown_is_not_a_sharer(
    tmp_path: pathlib.Path, teardown_body: str
) -> None:
    """Runner arguments that are merely values must not count as invoking the teardown.

    BuiltIn runners execute only their keyword-position cells. Following every argument makes
    a wrapper that just passes the teardown's name to ``Log`` look like a sharer, which then
    fails against the permitted forms even though it never tears anything down.
    """
    roots = _spec_tree(
        tmp_path,
        **{
            "resources__wrap.resource": f"*** Keywords ***\nOnly mentions the name\n    {teardown_body}\n",
            "suite.robot": _suite(_case("Direct", TEARDOWN), _case("Only mentions the name", "Only mentions the name")),
        },
    )

    assert [case.name for _, case, _ in _teardown_users(roots)] == ["Direct"]


def test_a_run_keywords_without_and_markers_runs_every_argument(tmp_path: pathlib.Path) -> None:
    """``Run Keywords`` has two spellings and only one of them uses AND.

    Without any marker every argument is a keyword that takes no arguments, so segmenting
    on AND regardless records the first argument only: a wrapper spelled
    ``Run Keywords    No Operation    <the fixture>`` runs the fixture and is missing from
    both the census and the allowlist.
    """
    roots = _spec_tree(
        tmp_path,
        **{
            "resources__wrap.resource": (
                f"*** Keywords ***\nWraps without markers\n    Run Keywords    No Operation    {TEARDOWN}\n"
            ),
            "suite.robot": _suite(
                _case("Direct", TEARDOWN),
                _case("Hides in a no-AND runner", "Wraps without markers"),
            ),
        },
    )

    assert sorted(case.name for _, case, _ in _teardown_users(roots)) == ["Direct", "Hides in a no-AND runner"]


def test_a_suite_local_redefinition_of_the_teardown_is_rejected(tmp_path: pathlib.Path) -> None:
    """A second definition shadows the body this guard pins, so the pin stops describing it.

    Robot resolves a suite-local keyword ahead of an imported one. A suite that redefined
    this name to wait for Deleted would keep every call site's allowlisted form, and the
    exact-body assertion would go on checking the shared resource -- which is no longer
    what runs there.
    """
    roots = _spec_tree(
        tmp_path,
        **{
            "resources__shared.resource": (
                f"*** Keywords ***\n{TEARDOWN}\n    Cancel finetuning job    ${{id}}    expected_status=any\n"
            ),
            "suite.robot": _suite(_case("A", TEARDOWN), _case("B", TEARDOWN))
            + f"\n*** Keywords ***\n{TEARDOWN}\n    Wait For Resource Status    Deleted\n",
        },
    )

    assert len(_keyword_index(roots)[robot_guards.normalize(TEARDOWN)]) == 2

    with pytest.raises(AssertionError, match="definitions"):
        assert_call_site_contract(roots, {_form(TEARDOWN)}, _ids("A", "B"))


def test_a_keyword_forwarded_through_an_argument_is_refused_not_answered(tmp_path: pathlib.Path) -> None:
    """A higher-order wrapper hides what it runs behind a variable, so the guard says so.

    ``[Arguments]    ${keyword}`` then ``Run Keyword    ${keyword}`` is an established
    pattern in this repository (``testing/resources/common/resource_lifecycle.resource``).
    Following the literal ``${keyword}`` resolves nothing, so the scenario would drop out of
    the census and its blocking teardown would never meet the allowlist -- a silent bypass.
    Refusing is the only honest answer: what runs is not in the source.
    """
    roots = _spec_tree(
        tmp_path,
        **{
            "resources__wrap.resource": (
                "*** Keywords ***\nRelease with wait\n    [Arguments]    ${keyword}\n"
                "    Run Keyword    ${keyword}\n    Wait For Resource Status    Deleted\n"
            ),
            "suite.robot": _suite(
                _case("Direct", TEARDOWN),
                _case("Forwards the name", f"Release with wait    {TEARDOWN}"),
            ),
        },
    )

    with pytest.raises(AssertionError, match="named by a variable"):
        _teardown_users(roots)


def test_a_teardown_that_names_its_keyword_through_a_variable_is_refused(tmp_path: pathlib.Path) -> None:
    """The same refusal at the call site, where the fixture itself is a variable."""
    roots = _spec_tree(
        tmp_path,
        **{
            "suite.robot": _suite(
                _case("Direct", TEARDOWN),
                _case("Dynamic fixture", "${teardown_keyword}"),
            )
        },
    )

    with pytest.raises(AssertionError, match="through"):
        _teardown_users(roots)


def test_a_resource_qualified_call_resolves_to_the_keyword_it_names(tmp_path: pathlib.Path) -> None:
    """Robot lets a call name the file it comes from, and this tree already does that.

    ``api_keys.Create api key`` in ``resources/aiwb_aims.resource`` is the established
    spelling. Compared raw, a qualified call matches neither the target's name nor any
    index key, so ``aiwb_models.<the fixture>    AND    Wait For Resource Status Deleted``
    runs the fixture while dropping out of the census -- and the remaining users keep the
    permitted forms in use, so nothing else objects either.
    """
    roots = _spec_tree(
        tmp_path,
        **{
            "resources__aiwb_models.resource": (
                f"*** Keywords ***\n{TEARDOWN}\n    Cancel finetuning job    ${{id}}    expected_status=any\n"
            ),
            "suite.robot": _suite(
                _case("Direct", TEARDOWN),
                _case(
                    "Qualified",
                    f"Run Keywords    aiwb_models.{TEARDOWN}    AND    Wait For Resource Status    Deleted",
                ),
            ),
        },
    )

    assert sorted(case.name for _, case, _ in _teardown_users(roots)) == ["Direct", "Qualified"]

    # Seen, therefore judged: a qualified spelling is its own form and is not permitted.
    with pytest.raises(AssertionError, match="in use but not permitted"):
        assert_call_site_contract(roots, {_form(TEARDOWN)}, _ids("Direct", "Qualified"))


def test_a_dot_in_a_keyword_name_is_not_read_as_a_qualifier(tmp_path: pathlib.Path) -> None:
    """Only a prefix naming a file in these trees is stripped.

    Robot keyword names may contain dots, so stripping every prefix would resolve an
    unrelated keyword to the fixture and invent a sharer.
    """
    roots = _spec_tree(tmp_path, **{"suite.robot": _suite(_case("A", TEARDOWN), _case("B", TEARDOWN))})

    assert _unqualified("nosuchfile.Some keyword", roots) == "nosuchfile.Some keyword"
    assert _unqualified(f"suite.{TEARDOWN}", roots) == TEARDOWN


def test_an_embedded_argument_wrapper_is_resolved_to_its_definition(tmp_path: pathlib.Path) -> None:
    """A keyword taking embedded arguments is stored under a name no call ever spells.

    ``Release ${kind} job`` used as ``[Teardown]    Release fine-tuning job`` misses a
    name-keyed lookup entirely, so the scenario leaves both the census and the permitted-form
    check while the wrapper waits for deletion. The shape is common here -- 274 of the
    indexed names carry embedded arguments.
    """
    roots = _spec_tree(
        tmp_path,
        **{
            "resources__wrap.resource": (
                f"*** Keywords ***\nRelease ${{kind}} job\n    {TEARDOWN}\n    Wait For Resource Status    Deleted\n"
            ),
            "suite.robot": _suite(
                _case("Direct", TEARDOWN),
                _case("Embedded wrapper", "Release fine-tuning job"),
            ),
        },
    )

    assert sorted(case.name for _, case, _ in _teardown_users(roots)) == ["Direct", "Embedded wrapper"]

    # Seen, therefore judged: a wrapper is not a permitted form.
    with pytest.raises(AssertionError, match="in use but not permitted"):
        assert_call_site_contract(roots, {_form(TEARDOWN)}, _ids("Direct", "Embedded wrapper"))


def test_an_embedded_pattern_does_not_displace_a_literal_definition(tmp_path: pathlib.Path) -> None:
    """Robot prefers an exact name over an embedded match, so the literal wins here too.

    Otherwise a loose pattern such as ``Release ${anything}`` would answer for a keyword
    that has its own definition, and the guard would follow a body that never runs.
    """
    roots = _spec_tree(
        tmp_path,
        **{
            "resources__wrap.resource": (
                f"*** Keywords ***\nRelease ${{kind}} job\n    {TEARDOWN}\n\n"
                "Release fine-tuning job\n    Close test browser\n"
            ),
            "suite.robot": _suite(
                _case("Direct", TEARDOWN),
                _case("Uses the literal", "Release fine-tuning job"),
            ),
        },
    )

    assert [case.name for _, case, _ in _teardown_users(roots)] == ["Direct"]


def test_a_library_qualified_runner_is_still_a_runner(tmp_path: pathlib.Path) -> None:
    """``BuiltIn.Run Keyword`` runs its argument exactly as the bare spelling does.

    A namespace is as legal on a library keyword as on a resource one. Unless the prefix is
    recognised the call reads as an ordinary unresolvable name, its arguments are not
    followed, and the scenario leaves the census while the remaining users keep both the
    count and the form equality green.
    """
    roots = _spec_tree(
        tmp_path,
        **{
            "suite.robot": _suite(
                _case("Direct", TEARDOWN),
                _case("Qualified runner", f"BuiltIn.Run Keyword    {TEARDOWN}"),
            )
        },
    )

    assert sorted(case.name for _, case, _ in _teardown_users(roots)) == ["Direct", "Qualified runner"]


def test_a_bdd_prefixed_call_is_resolved_like_any_other(tmp_path: pathlib.Path) -> None:
    """Robot strips Given/When/Then/And/But before resolving, and both resolvers read the name.

    A namespace heads on ``And aiwb_models`` and an embedded pattern never matches
    ``And Release ${kind} job``, so a prefixed call falls out of the census while running
    the fixture. The repository already uses the prefixed-and-qualified form
    (``apps/api/aiwb/specs/custom_models.robot:299``).
    """
    roots = _spec_tree(
        tmp_path,
        **{
            "resources__aiwb_models.resource": (
                f"*** Keywords ***\n{TEARDOWN}\n    Cancel finetuning job    ${{id}}    expected_status=any\n"
            ),
            "resources__wrap.resource": (
                f"*** Keywords ***\nRelease ${{kind}} job\n    {TEARDOWN}\n    Wait For Resource Status    Deleted\n"
            ),
            "suite.robot": _suite(
                _case("Direct", TEARDOWN),
                _case("Prefixed and qualified", f"Run Keywords    And aiwb_models.{TEARDOWN}    AND    No Operation"),
                _case("Prefixed and embedded", "Run Keywords    And Release fine-tuning job    AND    No Operation"),
            ),
        },
    )

    assert sorted(case.name for _, case, _ in _teardown_users(roots)) == [
        "Direct",
        "Prefixed and embedded",
        "Prefixed and qualified",
    ]


def test_cases_are_identified_by_suite_path_not_title_or_basename(tmp_path: pathlib.Path) -> None:
    """Two trees can hold same-named suites, and a title is not a global identifier.

    Seven suite basenames already occur in both spec trees. Keyed on a title or a basename,
    a same-named case elsewhere satisfies a clause after the intended one stops using this
    teardown, and the guard protects a call site nobody meant.
    """
    roots = _spec_tree(
        tmp_path,
        **{
            "one__api_keys.robot": _suite(_case("Shared title", TEARDOWN)),
            "two__api_keys.robot": _suite(_case("Shared title", TEARDOWN)),
        },
    )

    identities = sorted(_case_id(suite, case, roots) for suite, case, _ in _teardown_users(roots))

    assert identities == [("one/api_keys.robot", "Shared title"), ("two/api_keys.robot", "Shared title")]

    # Naming only one of them leaves the other unprotected, and that is now expressible.
    assert_call_site_contract(roots, {_form(TEARDOWN)}, frozenset({("one/api_keys.robot", "Shared title")}))
    with pytest.raises(AssertionError, match="no longer use it"):
        assert_call_site_contract(roots, {_form(TEARDOWN)}, frozenset({("three/api_keys.robot", "Shared title")}))


def test_a_teardown_disabled_with_none_is_not_a_fixture(tmp_path: pathlib.Path) -> None:
    """Robot reads NONE as "run no fixture", so it must not read as a keyword called NONE.

    A case that disables the suite default runs no teardown at all; reporting it as calling
    a keyword named NONE invents an invocation, and is invisible only while nothing manages
    to resolve that name.
    """
    suite = tmp_path / "suite.robot"
    suite.write_text(
        f"*** Settings ***\nTest Teardown    {TEARDOWN}\n\n*** Test Cases ***\n"
        + _case("Opts out", "NONE")
        + _case("Inherits"),
        encoding="utf-8",
    )
    disabled = tmp_path / "disabled.robot"
    disabled.write_text("*** Settings ***\nTest Teardown    NONE\n\n*** Test Cases ***\nCase\n    Step\n")
    _keyword_index.cache_clear()

    assert robot_guards.default_test_teardown(disabled) is None
    assert "none" not in robot_guards.called_names(robot_guards.test_case(suite, "Opts out"))
    assert [case.name for _, case, _ in _teardown_users((tmp_path,))] == ["Inherits"]


def test_a_search_path_that_cannot_see_itself_is_a_broken_parse(tmp_path: pathlib.Path) -> None:
    """An empty derivation reads as "no tree shares this" and would pass every clause."""
    target = tmp_path / "apps" / "api" / "aiwb" / "specs"
    target.mkdir(parents=True)
    (target / "arguments.txt").write_text("--modulepath\n.\n", encoding="utf-8")

    with pytest.raises(AssertionError, match="parse is broken"):
        _roots_reaching(tmp_path / "apps", target)


def test_the_response_slot_is_matched_as_a_whole_cell() -> None:
    """A substring search over a shape row confuses a different variable for this one.

    ${TEST_RESPONSE_HEADERS} contains "TEST_RESPONSE", so a change that never went near the
    response slot would fail the "exactly once" clause.
    """
    assert RESPONSE_SLOT in _slot_cells(("VAR", "${TEST_RESPONSE}", ("${None}",), "TEST"))
    assert RESPONSE_SLOT not in _slot_cells(("VAR", "${TEST_RESPONSE_HEADERS}", ("${None}",), "TEST"))
    assert RESPONSE_SLOT in _slot_cells(("KEYWORD", "Set Test Variable", ("${TEST_RESPONSE}", "${r}"), ()))


def test_the_contract_rejects_a_teardown_nothing_else_shares(tmp_path: pathlib.Path) -> None:
    """One user means the rule protects nobody, so it must not read as satisfied."""
    roots = _spec_tree(tmp_path, **{"suite.robot": _suite(_case("Only user", TEARDOWN))})

    with pytest.raises(AssertionError, match="not shared"):
        assert_call_site_contract(roots, {_form(TEARDOWN)}, _ids("Only user"))


def test_the_contract_rejects_a_named_scenario_that_actually_cancels(tmp_path: pathlib.Path) -> None:
    """The best-effort rule exists for the scenarios that merely created a job.

    Naming one as non-cancelling is a claim, and the mechanical half of it is checked: a
    listed scenario that calls the cancellation keyword fails rather than silently making
    the rule guard nothing.
    """
    roots = _spec_tree(
        tmp_path,
        **{
            "suite.robot": _suite(
                _case("Releases without cancelling", TEARDOWN),
                _case("Stop a running job", TEARDOWN, body="    the finetuning job is cancelled\n"),
            )
        },
    )

    # Only the renamed case is listed, so a title-based condition would exonerate it and
    # this would pass. It has to be caught on what it calls, not what it is called.
    with pytest.raises(AssertionError, match="listed as non-cancelling but cancels"):
        assert_call_site_contract(
            roots,
            {_form(TEARDOWN)},
            _ids("Releases without cancelling", "Stop a running job"),
        )


def test_the_contract_rejects_a_permitted_form_no_call_site_uses(tmp_path: pathlib.Path) -> None:
    """An entry nothing uses pre-approves a spelling, which is how a blocking one arrives."""
    roots = _spec_tree(
        tmp_path,
        **{"suite.robot": _suite(_case("First", TEARDOWN), _case("Second", TEARDOWN))},
    )

    assert_call_site_contract(roots, {_form(TEARDOWN)}, _ids("First", "Second"))

    with pytest.raises(AssertionError, match="permitted but unused"):
        assert_call_site_contract(
            roots, {_form(TEARDOWN), _form("Run Keywords", TEARDOWN, "AND", "Sleep")}, _ids("First", "Second")
        )


def test_the_contract_rejects_a_form_no_one_approved(tmp_path: pathlib.Path) -> None:
    """The step added at a call site is the half the keyword body pin cannot see."""
    roots = _spec_tree(
        tmp_path,
        **{
            "suite.robot": _suite(
                _case("First", TEARDOWN),
                _case("Second", f"Run Keywords    {TEARDOWN}    AND    Wait For Resource Status    Deleted"),
            )
        },
    )

    with pytest.raises(AssertionError, match="in use but not permitted"):
        assert_call_site_contract(roots, {_form(TEARDOWN)}, _ids("First", "Second"))


def test_a_different_variable_sharing_the_prefix_is_not_the_response_slot() -> None:
    """${TEST_RESPONSE_HEADERS} contains "TEST_RESPONSE" and must not count as a write.

    A substring check over the row passes against today's keyword and would start failing
    the day such a variable is introduced -- reporting "must touch the response slot
    exactly once" about a change that never went near it.
    """
    action = (("VAR", RESPONSE_SLOT, ("${response}",), "TEST"),)
    setup = (
        ("VAR", "${TEST_RESPONSE_HEADERS}", ("${headers}",), "TEST"),
        ("KEYWORD", "Log", ("${TEST_RESPONSE_HEADERS}",), ()),
        ("VAR", RESPONSE_SLOT, ("${None}",), "TEST"),
    )

    assert_response_slot_contract(setup, action)


def test_the_response_slot_contract_rejects_a_setup_that_records_a_response() -> None:
    """A setup storing its own response leaves a stale, plausible-looking value behind."""
    action = (("VAR", RESPONSE_SLOT, ("${response}",), "TEST"),)
    setup = (
        ("KEYWORD", "Set Test Variable", (RESPONSE_SLOT, "${response}"), ()),
        ("VAR", RESPONSE_SLOT, ("${None}",), "TEST"),
    )

    with pytest.raises(AssertionError, match="exactly once"):
        assert_response_slot_contract(setup, action)


def test_the_response_slot_contract_rejects_a_clear_that_is_not_last() -> None:
    """Anything after the clear can record a response the scenario would then assert on."""
    action = (("VAR", RESPONSE_SLOT, ("${response}",), "TEST"),)
    setup = (
        ("VAR", RESPONSE_SLOT, ("${None}",), "TEST"),
        ("KEYWORD", "Finetune dataset exists", (), ()),
    )

    with pytest.raises(AssertionError, match="clear the shared response slot last"):
        assert_response_slot_contract(setup, action)


def test_the_response_slot_contract_requires_the_action_to_record_its_own_response() -> None:
    """Without the action's write, the slot the scenario asserts on is whatever came before."""
    setup = (("VAR", RESPONSE_SLOT, ("${None}",), "TEST"),)

    with pytest.raises(AssertionError):
        assert_response_slot_contract(setup, (("KEYWORD", "Cancel finetuning job", (), ()),))


def test_the_non_cancelling_allowlist_must_name_scenarios_that_still_exist(tmp_path: pathlib.Path) -> None:
    """A renamed or deleted scenario shrinks the protected set silently unless it is loud.

    Requiring every listed name to still be a user makes a rename a deliberate edit here,
    the same argument as the permitted-forms equality.
    """
    roots = _spec_tree(
        tmp_path,
        **{"suite.robot": _suite(_case("First", TEARDOWN), _case("Second", TEARDOWN))},
    )

    assert_call_site_contract(roots, {_form(TEARDOWN)}, _ids("First", "Second"))

    with pytest.raises(AssertionError, match="no longer use it"):
        assert_call_site_contract(roots, {_form(TEARDOWN)}, _ids("First", "Renamed away"))


def test_the_response_slot_contract_rejects_a_write_that_is_not_last() -> None:
    """A helper called after the write can overwrite the slot without naming it here.

    Counting the action's own rows cannot see that: the count stays right while the Then
    step reads whatever the helper left. Requiring the write to be the final statement
    removes the window rather than trying to follow every callee.
    """
    setup = (("VAR", RESPONSE_SLOT, ("${None}",), "TEST"),)
    action = (
        ("KEYWORD", "Cancel finetuning job", (), ("${response}=",)),
        ("VAR", RESPONSE_SLOT, ("${response}",), "TEST"),
        ("KEYWORD", "Clear cancellation response", (), ()),
    )

    with pytest.raises(AssertionError, match="record its response last"):
        assert_response_slot_contract(setup, action)


def test_the_response_slot_contract_rejects_an_action_that_writes_twice() -> None:
    """Recording the response and then clearing it leaves the Then step reading None.

    Membership alone is satisfied by the first write, so a later one is invisible -- the
    same gap the setup side closed with an exactly-once rule.
    """
    setup = (("VAR", RESPONSE_SLOT, ("${None}",), "TEST"),)
    action = (
        ("KEYWORD", "Cancel finetuning job", (), ("${response}=",)),
        ("VAR", RESPONSE_SLOT, ("${response}",), "TEST"),
        ("VAR", RESPONSE_SLOT, ("${None}",), "TEST"),
    )

    with pytest.raises(AssertionError, match="touch the slot only once"):
        assert_response_slot_contract(setup, action)
