# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Tests for run-root adopted-project cleanup installation.

The last test here runs Robot for real over a throwaway suite, because every other
assertion in this file inspects the modifier's effect on an in-memory suite model. That
proves the model is edited correctly, not that Robot honours the edit — and "the teardown
is attached to the root suite object" and "the teardown actually executes at the end of a
run" are different claims. The run below is the one that settles the second.

This file also carries the AIWB and UI proof, which is why it is parametrized over both
argument files rather than only AIRM's. A UI suite adopts shared projects invisibly, through
imported AIRM keywords, so nothing in the AIWB catalog files demonstrates the drain reaching
it. What does is here: the modifier installs the drain on whichever suite is the execution
root, without inspecting what created the adoption. A reader checking the AIWB side will not
find that coverage there.
"""

import subprocess
import sys
from pathlib import Path

from robot.running.model import TestSuite as RobotTestSuite

REPO_ROOT = Path(__file__).resolve().parents[4]
TESTING_LIBRARIES = REPO_ROOT / "testing" / "libraries"
sys.path.insert(0, str(TESTING_LIBRARIES))

from AdoptedProjectCleanupModifier import (  # noqa: E402
    CLEANUP_KEYWORD,
    HEADROOM_KEYWORD,
    PROJECT_RESOURCE,
    AdoptedProjectCleanupModifier,
)

ARGUMENT_FILES = (
    REPO_ROOT / "apps" / "api" / "airm" / "specs" / "arguments.txt",
    REPO_ROOT / "apps" / "api" / "aiwb" / "specs" / "arguments.txt",
    REPO_ROOT / "apps" / "ui" / "airm" / "specs" / "arguments.txt",
    REPO_ROOT / "apps" / "ui" / "aiwb" / "specs" / "arguments.txt",
)

MODIFIER = "AdoptedProjectCleanupModifier.AdoptedProjectCleanupModifier"


def _suite(existing_teardown: str | None = None) -> RobotTestSuite:
    suite = RobotTestSuite(name="Root")
    if existing_teardown:
        suite.teardown.config(name=existing_teardown, args=("argument",))
    return suite


def test_modifier_installs_cleanup_on_root_without_teardown() -> None:
    suite = _suite()
    AdoptedProjectCleanupModifier().start_suite(suite)
    assert suite.teardown.name == CLEANUP_KEYWORD
    assert [(item.type, item.name) for item in suite.resource.imports] == [("RESOURCE", PROJECT_RESOURCE)]


def test_modifier_preserves_existing_root_teardown_before_cleanup() -> None:
    suite = _suite("Existing Teardown")
    AdoptedProjectCleanupModifier().start_suite(suite)
    assert suite.teardown.name == "Run Keywords"
    assert suite.teardown.args == ("Existing Teardown", "argument", "AND", CLEANUP_KEYWORD)


def test_modifier_extends_existing_run_keywords_teardown() -> None:
    suite = RobotTestSuite(name="Root")
    suite.teardown.config(name="Run Keywords", args=("First Teardown", "AND", "Second Teardown"))
    AdoptedProjectCleanupModifier().start_suite(suite)
    assert suite.teardown.name == "Run Keywords"
    assert suite.teardown.args == ("First Teardown", "AND", "Second Teardown", "AND", CLEANUP_KEYWORD)


def test_modifier_converts_a_run_keywords_teardown_that_uses_no_and() -> None:
    """Robot's two Run Keywords forms cannot be mixed.

    Without AND, every argument is itself a bare keyword name. Appending `AND  <keyword>`
    produced `Run Keywords  A  B  AND  C`, which Robot rejects — so a root suite using the
    no-AND form had its teardown corrupted rather than extended. Converting to the AND form
    is exactly semantics-preserving: a bare-name argument is a one-token segment.
    """
    suite = RobotTestSuite(name="Root")
    suite.teardown.config(name="Run Keywords", args=("First Teardown", "Second Teardown"))
    AdoptedProjectCleanupModifier().start_suite(suite)
    assert suite.teardown.name == "Run Keywords"
    assert suite.teardown.args == ("First Teardown", "AND", "Second Teardown", "AND", CLEANUP_KEYWORD)


def test_modifier_replaces_a_disabled_teardown_rather_than_wrapping_it() -> None:
    """NONE is how Robot spells "this setting is disabled", not a keyword to preserve.

    Wrapping it produced `Run Keywords  NONE  AND  <cleanup>`, where Robot looks for a
    keyword literally named NONE and the teardown fails before reaching the drain.
    """
    for spelling in ("NONE", "None", "none"):
        suite = RobotTestSuite(name="Root")
        suite.teardown.config(name=spelling)
        AdoptedProjectCleanupModifier().start_suite(suite)
        assert suite.teardown.name == CLEANUP_KEYWORD, spelling
        assert suite.teardown.args == (), spelling


def test_modifier_does_not_duplicate_cleanup_inside_run_keywords() -> None:
    suite = RobotTestSuite(name="Root")
    suite.teardown.config(name="Run Keywords", args=("First Teardown", "AND", CLEANUP_KEYWORD))
    AdoptedProjectCleanupModifier().start_suite(suite)
    assert suite.teardown.args == ("First Teardown", "AND", CLEANUP_KEYWORD)


def test_modifier_still_installs_when_the_name_only_appears_as_an_argument() -> None:
    """Membership in the flat argument list is not the same as being called.

    In the AND form a segment is a keyword and its arguments, so
    `Log  Clean Up Adopted Projects` prints the name and drains nothing. Keying the
    already-installed check on flat membership suppressed the install here and left the run
    with no cleanup at all; keying it on each segment's first token does not.

    (In the no-AND form the same two tokens are two separate keyword calls, and the second
    one really is the drain — which is why the check reads segments rather than raw tokens.)
    """
    suite = RobotTestSuite(name="Root")
    suite.teardown.config(name="Run Keywords", args=("Log", CLEANUP_KEYWORD, "AND", "Second Teardown"))
    AdoptedProjectCleanupModifier().start_suite(suite)
    assert suite.teardown.args == ("Log", CLEANUP_KEYWORD, "AND", "Second Teardown", "AND", CLEANUP_KEYWORD)


def test_modifier_matches_the_cleanup_keyword_the_way_robot_resolves_names() -> None:
    """Robot ignores case, spaces and underscores, so these are the same keyword."""
    suite = _suite("clean_up_adopted_projects")
    AdoptedProjectCleanupModifier().start_suite(suite)
    assert suite.teardown.name == "clean_up_adopted_projects"
    assert suite.teardown.args == ("argument",)


def test_modifier_extends_a_library_qualified_run_keywords_teardown() -> None:
    """`BuiltIn.Run Keywords` is the same keyword, and a suite may qualify it.

    Comparing the bare string missed it, so the teardown fell through to the wrap branch and
    its existing AND-separated segments were flattened into one keyword's arguments.
    """
    suite = RobotTestSuite(name="Root")
    suite.teardown.config(name="BuiltIn.Run Keywords", args=("First Teardown", "AND", "Second Teardown"))
    AdoptedProjectCleanupModifier().start_suite(suite)
    assert suite.teardown.args == ("First Teardown", "AND", "Second Teardown", "AND", CLEANUP_KEYWORD)


def test_modifier_recognises_a_resource_qualified_cleanup_teardown() -> None:
    """A qualified cleanup name is already the drain; installing again runs it twice."""
    suite = RobotTestSuite(name="Root")
    suite.teardown.config(name=f"airm_projects.{CLEANUP_KEYWORD}")
    AdoptedProjectCleanupModifier().start_suite(suite)
    assert suite.teardown.name == f"airm_projects.{CLEANUP_KEYWORD}"
    assert suite.teardown.args == ()


def test_modifier_recognises_a_resource_qualified_cleanup_inside_run_keywords() -> None:
    suite = RobotTestSuite(name="Root")
    suite.teardown.config(name="Run Keywords", args=("First Teardown", "AND", f"airm_projects.{CLEANUP_KEYWORD}"))
    AdoptedProjectCleanupModifier().start_suite(suite)
    assert suite.teardown.args == ("First Teardown", "AND", f"airm_projects.{CLEANUP_KEYWORD}")


def test_modifier_normalises_a_wrongly_qualified_run_keywords_that_already_drains() -> None:
    """An unresolvable `Run Keywords` qualifier fails before any segment runs, cleanup included."""
    suite = RobotTestSuite(name="Root")
    args = ("First Teardown", "AND", CLEANUP_KEYWORD)
    suite.teardown.config(name="BogusNS.Run Keywords", args=args)
    AdoptedProjectCleanupModifier().start_suite(suite)
    assert suite.teardown.name == "Run Keywords"
    assert suite.teardown.args == args


def test_modifier_does_not_trust_a_wrongly_qualified_cleanup_inside_run_keywords() -> None:
    """Only the resource that defines the cleanup may qualify it.

    A segment recognised as the cleanup suppresses the install, so an unresolvable
    qualifier — a typo, or a namespace that defines no such keyword — used to leave the run
    with no drain at all: Robot fails that segment as unknown and nothing else cleans up.
    The real drain must be appended after it instead.
    """
    suite = RobotTestSuite(name="Root")
    bogus = f"BogusNamespace.{CLEANUP_KEYWORD}"
    suite.teardown.config(name="Run Keywords", args=("First Teardown", "AND", bogus))
    AdoptedProjectCleanupModifier().start_suite(suite)
    assert suite.teardown.args == ("First Teardown", "AND", bogus, "AND", CLEANUP_KEYWORD)


def test_modifier_replaces_a_teardown_disabled_with_the_none_variable() -> None:
    """`Suite Teardown  ${NONE}` also disables the setting.

    A pre-run modifier sees the unresolved text, so the variable form has to be recognised
    literally; wrapping it produced `Run Keywords  ${NONE}  AND  <cleanup>`, which Robot runs
    as a call on an empty keyword name and fails before reaching the drain.
    """
    for spelling in ("${NONE}", "${None}", "${none}"):
        suite = RobotTestSuite(name="Root")
        suite.teardown.config(name=spelling)
        AdoptedProjectCleanupModifier().start_suite(suite)
        assert suite.teardown.name == CLEANUP_KEYWORD, spelling
        assert suite.teardown.args == (), spelling


def test_modifier_does_not_duplicate_existing_cleanup() -> None:
    suite = _suite(CLEANUP_KEYWORD)
    suite.resource.imports.create(type="RESOURCE", name=PROJECT_RESOURCE)
    modifier = AdoptedProjectCleanupModifier()
    modifier.start_suite(suite)
    modifier.start_suite(suite)
    assert suite.teardown.name == CLEANUP_KEYWORD
    assert [item.name for item in suite.resource.imports].count(PROJECT_RESOURCE) == 1


def test_modifier_never_installs_cleanup_on_child_suite() -> None:
    """Only the execution root drains the run-scoped list; a child doing it deletes
    projects its siblings are still using."""
    root = RobotTestSuite(name="Root")
    child = root.suites.create(name="Child")
    AdoptedProjectCleanupModifier().start_suite(child)
    assert child.teardown.name is None
    assert list(child.resource.imports) == []


def test_all_project_test_argument_files_enable_the_modifier() -> None:
    """Asserted over tokens, not raw text, because Robot reads the file as tokens.

    A raw substring pinned the two lines as adjacent characters, so a CRLF checkout, an
    extra blank line or a comment between them broke this while Robot still loaded the
    modifier — failing on edits that change nothing Robot sees, and for a reason the message
    would not explain.
    """
    for arguments_file in ARGUMENT_FILES:
        tokens = [
            line.strip()
            for line in arguments_file.read_text().splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        values = [tokens[index + 1] for index, token in enumerate(tokens[:-1]) if token == "--prerunmodifier"]
        assert MODIFIER in values, f"{arguments_file} --prerunmodifier values are {values}, expected {MODIFIER!r}"


def _run_lonely_suite(tmp_path: Path, teardown: str | None = None) -> tuple[subprocess.CompletedProcess, list[str]]:
    """Run one nested suite as the execution root; return the run and every drain it made.

    The stub cleanup keyword appends to a sentinel file, so the returned list is the number
    of times the drain BODY executed — not whether Robot merely attached it.
    """
    sentinel = tmp_path / "cleanup-ran.txt"

    (tmp_path / "resources").mkdir()
    (tmp_path / "resources" / "airm_projects.resource").write_text(
        "*** Settings ***\n"
        "Library    OperatingSystem\n"
        "\n"
        "*** Keywords ***\n"
        f"{CLEANUP_KEYWORD}\n"
        f"    Append To File    {sentinel}    drained\\n"
        f"\n{HEADROOM_KEYWORD}\n"
        f"    Log    headroom    INFO\n"
    )
    # No __init__.robot above it: this file IS the run root, and
    # `resources/airm_projects.resource` does not exist beside it.
    settings = f"*** Settings ***\nSuite Teardown    {teardown}\n\n" if teardown else ""
    (tmp_path / "suites").mkdir()
    (tmp_path / "suites" / "lonely.robot").write_text(
        f"{settings}*** Test Cases ***\nA scenario that adopts a shared project\n    Log    adopted    INFO\n"
    )
    (tmp_path / "arguments.txt").write_text(
        "--pythonpath\n.\n"
        f"--pythonpath\n{TESTING_LIBRARIES}\n"
        "--prerunmodifier\nAdoptedProjectCleanupModifier.AdoptedProjectCleanupModifier\n"
    )

    robot_cli = Path(sys.executable).with_name("robot")
    assert robot_cli.is_file(), f"robot console script not found next to {sys.executable}"

    result = subprocess.run(
        [
            str(robot_cli),
            "--argumentfile",
            "arguments.txt",
            "--outputdir",
            str(tmp_path / "results"),
            "--output",
            "NONE",
            "--log",
            "NONE",
            "--report",
            "NONE",
            "suites/lonely.robot",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    drained = sentinel.read_text().split() if sentinel.is_file() else []
    return result, drained


def test_a_nested_single_suite_run_executes_the_cleanup_teardown(tmp_path: Path) -> None:
    """A suite run on its own still cleans up the projects it adopted.

    This is the behaviour the modifier exists for, and it is only observable by running
    Robot: the suite file declares no teardown of its own, so a drain at the end of the run
    can only have come from the modifier.

    The root suite is NESTED (``suites/lonely.robot``) with the resource left at the fixture
    root, which is the shape the feature exists for — `apps/api/airm/specs/airm/storage.robot`.
    A flat fixture proves less than it looks: the injected `Resource resources/…` resolves
    relatively next to the suite file, so the module-search-path fallback never runs and
    dropping `--pythonpath .` from an arguments.txt would not fail anything.

    Invoked through the ``robot`` console script, not ``python -m robot``: `-m` puts the CWD
    on `sys.path`, which supplies the same fallback for free and would mask exactly that
    regression. The container entrypoint runs the console script.

    The stub cleanup keyword appends to a sentinel file, and the sentinel is the whole
    assertion — the run's own output.xml is never read (reading output.xml
    directly is an anti-pattern, and a real suite's is 100MB+). A side effect the keyword
    itself produces is also the stronger observation: it proves the keyword body executed,
    where a result-file entry only proves Robot attached it.
    """
    result, drained = _run_lonely_suite(tmp_path)
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
    # Exactly once: the modifier must install the drain on the root and nowhere else.
    assert drained == ["drained"], f"the cleanup teardown did not run exactly once:\n{result.stdout}"


def test_a_wrongly_qualified_cleanup_teardown_still_drains(tmp_path: Path) -> None:
    """A typo'd qualifier on the cleanup must not cost the run its drain.

    `BogusNamespace.Clean Up Adopted Projects` names the right keyword under a qualifier that
    resolves to nothing. Treated as "cleanup already installed", it was left untouched:
    Robot failed it as an unknown keyword and the real drain never ran, so every project the
    run adopted leaked. A loud failure is not a substitute for the drain.

    Both halves are asserted. The drain runs exactly once, and the run still fails, because
    silently discarding the suite's own teardown would hide the typo that caused all this.
    """
    result, drained = _run_lonely_suite(tmp_path, f"BogusNamespace.{CLEANUP_KEYWORD}")
    assert drained == ["drained"], f"the real drain never ran:\n{result.stdout}\n{result.stderr}"
    assert result.returncode != 0, f"the unresolvable teardown was hidden, not reported:\n{result.stdout}"


def test_modifier_installs_headroom_setup_on_a_root_without_setup() -> None:
    suite = _suite()
    AdoptedProjectCleanupModifier().start_suite(suite)
    assert suite.setup.name == HEADROOM_KEYWORD


def test_modifier_runs_headroom_after_the_roots_existing_setup() -> None:
    suite = RobotTestSuite(name="Root")
    suite.setup.config(name="Verify Health", args=("a",))
    AdoptedProjectCleanupModifier().start_suite(suite)
    assert suite.setup.name == "Run Keywords"
    assert suite.setup.args == ("Verify Health", "a", "AND", HEADROOM_KEYWORD)


def test_modifier_does_not_duplicate_headroom_setup() -> None:
    suite = _suite()
    AdoptedProjectCleanupModifier().start_suite(suite)
    AdoptedProjectCleanupModifier().start_suite(suite)
    assert suite.setup.name == HEADROOM_KEYWORD
