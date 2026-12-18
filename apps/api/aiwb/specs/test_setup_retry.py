# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""A setup step is run again only when the gateway dropped its request on a closed aiwb-api connection."""

import io
import re
from pathlib import Path

from robot import run
from robot.api import ExecutionResult, get_model
from robot.api.parsing import Keyword, KeywordCall, ModelVisitor
from robot.running import ResourceFile as RobotResourceFile

LIBRARIES = Path(__file__).parent / "libraries"
AIMS_RESOURCE = Path(__file__).parent / "resources" / "aiwb_aims.resource"
REPO_ROOT = Path(__file__).resolve().parents[4]
# Every tree the AIWB API and UI suites resolve keywords from (their arguments.txt pythonpaths).
KEYWORD_TREES = [
    REPO_ROOT / tree for tree in ("apps/api/aiwb/specs", "apps/ui/aiwb/specs", "apps/api/airm/specs", "testing")
]
SUITE_TREES = KEYWORD_TREES[:2]
RETRIED = "AIM is deployed and running"
RETRY_HELPER = "Run Setup Retrying Gateway Connection Termination"
BDD_PREFIX = re.compile(r"^(given|when|then|and|but)\s+", re.IGNORECASE)

TERMINATION = (
    "upstream connect error or disconnect/reset before headers. "
    "reset reason: connection termination (expected 200, got 503)"
)
SERVER_ERROR = "Internal Server Error (expected 200, got 500)"
OTHER_503 = "no healthy upstream (expected 200, got 503)"

# The setup fails with each message of FAILURES in turn, then passes; every attempt is counted.
SUITE = """*** Settings ***
Library    SetupRetry    wait_seconds=0

*** Variables ***
${{ATTEMPTS}}    ${{0}}
@{{FAILURES}}    {failures}

*** Test Cases ***
Setup
    Run Setup Retrying Gateway Connection Termination    Flaky setup

*** Keywords ***
Flaky setup
    VAR    ${{ATTEMPTS}}    ${{ATTEMPTS + 1}}    scope=SUITE
    Set Suite Metadata    attempts    ${{ATTEMPTS}}
    IF    ${{ATTEMPTS}} <= len($FAILURES)
        Fail    ${{FAILURES}}[${{ATTEMPTS - 1}}]
    END
"""


def _run(tmp_path: Path, failures: list[str]) -> tuple[bool, str, int]:
    """Runs the flaky setup; returns whether it passed, its failure message and how many attempts it made."""
    suite = tmp_path / "setup.robot"
    suite.write_text(SUITE.format(failures="    ".join(failures)))
    output = tmp_path / "output.xml"
    run(str(suite), output=str(output), log=None, report=None, stdout=io.StringIO(), pythonpath=[str(LIBRARIES)])
    result = ExecutionResult(str(output)).suite
    return result.tests[0].passed, result.tests[0].message, int(result.metadata["attempts"])


def test_a_setup_dropped_by_the_gateway_is_run_again_and_passes(tmp_path: Path) -> None:
    assert _run(tmp_path, [TERMINATION, TERMINATION]) == (True, "", 3)


def test_a_setup_that_keeps_being_dropped_fails_after_three_attempts(tmp_path: Path) -> None:
    passed, message, attempts = _run(tmp_path, [TERMINATION] * 4)

    assert (passed, attempts) == (False, 3)
    assert "connection termination" in message


def test_a_setup_that_fails_for_another_reason_is_not_run_again(tmp_path: Path) -> None:
    for failure in (SERVER_ERROR, OTHER_503):
        assert _run(tmp_path, [failure]) == (False, failure, 1)


def test_a_setup_that_passes_runs_once(tmp_path: Path) -> None:
    assert _run(tmp_path, []) == (True, "", 1)


def test_only_the_aim_setup_is_retried() -> None:
    """The retry wraps the AIM precondition, never a keyword a test runs as its step under test."""
    keywords = {kw.name: kw for kw in RobotResourceFile.from_file_system(AIMS_RESOURCE).keywords}
    callers = [
        name
        for name, kw in keywords.items()
        if any(getattr(step, "name", "") == "Run Setup Retrying Gateway Connection Termination" for step in kw.body)
    ]

    assert callers == ["AIM is deployed and running"]
    assert [step.args for step in keywords["AIM is deployed and running"].body] == [
        ("An AIM is ensured deployed and running",)
    ]


def _norm(name: str) -> str:
    """Robot matches keyword names ignoring case, spaces, underscores and a BDD prefix."""
    return re.sub(r"[\s_]", "", BDD_PREFIX.sub("", name)).lower()


class _Calls(ModelVisitor):
    """Collects, per user keyword, every name it calls, including keyword names passed as arguments (Run Keyword...)."""

    def __init__(self, calls: dict[str, set[str]]) -> None:
        self.calls = calls
        self.current: set[str] | None = None

    def visit_Keyword(self, node: Keyword) -> None:  # noqa: N802 - Robot visitor naming
        self.current = self.calls.setdefault(_norm(node.name), set())
        self.generic_visit(node)
        self.current = None

    def visit_KeywordCall(self, node: KeywordCall) -> None:  # noqa: N802
        if self.current is not None and node.keyword:
            self.current.update(_norm(name) for name in (node.keyword, *node.args))


def _keyword_calls() -> dict[str, set[str]]:
    calls: dict[str, set[str]] = {}
    for tree in KEYWORD_TREES:
        for path in [*tree.rglob("*.resource"), *tree.rglob("*.robot")]:
            _Calls(calls).visit(get_model(str(path)))
    return calls


def _reaches_retry(name: str, calls: dict[str, set[str]], seen: frozenset[str] = frozenset()) -> bool:
    if name in (_norm(RETRIED), _norm(RETRY_HELPER)):
        return True
    return name not in seen and any(_reaches_retry(callee, calls, seen | {name}) for callee in calls.get(name, ()))


def _steps_under_test_reaching_retry(paths: list[Path], calls: dict[str, set[str]]) -> list[str]:
    """When/Then steps, and the And/But steps after them, that reach a retry; Given steps may retry."""
    offenders = []
    for path in paths:
        for section in get_model(str(path)).sections:
            for test in getattr(section, "body", []):
                if type(test).__name__ != "TestCase":
                    continue
                under_test = False
                for step in test.body:
                    keyword = getattr(step, "keyword", None)
                    if not keyword:
                        continue
                    prefix = BDD_PREFIX.match(keyword)
                    word = prefix.group(1).lower() if prefix else ""
                    if word in ("when", "then"):
                        under_test = True
                    elif word == "given":
                        under_test = False
                    # Arguments too: `Run Keyword    <name>` reaches <name>.
                    names = (keyword, *getattr(step, "args", ()))
                    if under_test and any(_reaches_retry(_norm(name), calls) for name in names):
                        offenders.append(f"{path.name}:{step.lineno} {test.name}: {keyword}")
    return offenders


def test_no_step_under_test_reaches_the_setup_retry_even_indirectly() -> None:
    """A step under test must fail on the gateway 503; only Given steps may retry."""
    paths = [path for tree in SUITE_TREES for path in tree.rglob("*.robot")]
    offenders = _steps_under_test_reaching_retry(paths, _keyword_calls())
    assert offenders == [], "steps under test that would retry a gateway 503:\n" + "\n".join(offenders)


def test_the_guard_flags_a_step_under_test_that_runs_a_retry_through_run_keyword(tmp_path: Path) -> None:
    suite = tmp_path / "s.robot"
    suite.write_text(
        "*** Test Cases ***\nOne\n    Given Log    ready\n"
        f"    When Run Keyword    {RETRIED}\n    And {RETRY_HELPER}    Some action\n"
        f"Two\n    Given Run Keyword    {RETRIED}\n    When Log    acting\n"
    )
    assert _steps_under_test_reaching_retry([suite], {}) == [
        "s.robot:4 One: When Run Keyword",
        f"s.robot:5 One: And {RETRY_HELPER}",
    ]


def test_the_guard_sees_an_indirect_caller() -> None:
    calls = {"redeploy": {"wrapper"}, "wrapper": {_norm(RETRIED)}, "unrelated": {"log"}}
    assert _reaches_retry("redeploy", calls)
    assert not _reaches_retry("unrelated", calls)


def test_the_guard_treats_the_retry_helper_as_a_retry_too() -> None:
    calls = {"action": {_norm(RETRY_HELPER), "someaction"}, "outer": {"action"}}
    assert _reaches_retry(_norm(RETRY_HELPER), {})
    assert _reaches_retry("action", calls)
    assert _reaches_retry("outer", calls)


def test_the_guard_reads_keywords_passed_as_arguments(tmp_path: Path) -> None:
    """`Run Keyword    <name>` in a user keyword is a call to <name>."""
    resource = tmp_path / "r.resource"
    resource.write_text(f"*** Keywords ***\nAction\n    Run Keyword    {RETRY_HELPER}    Some action\n")
    calls: dict[str, set[str]] = {}
    _Calls(calls).visit(get_model(str(resource)))
    assert _reaches_retry("action", calls)
