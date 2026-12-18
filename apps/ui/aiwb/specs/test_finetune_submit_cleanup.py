# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Every fine-tuning submit must leave its job on the cleanup list, and teardown must cancel it.

Teardown cancels only the job whose display name the submit recorded. A submit keyword that
records nothing, records a different name, or records only after a close check (which can time
out while the submit is still in flight and accepted moments later) leaves a real training job
holding a GPU for the rest of the suite, and teardown failures are only warnings, so nothing
turns red. The first group pins the submit keywords in finetune.resource as written; the second
runs the real teardown wrapper in an isolated suite with only its two service-facing steps
stubbed.
"""

import textwrap
from pathlib import Path

import pytest
import robot
from robot.api import ExecutionResult, get_model
from robot.parsing.model.blocks import Keyword, KeywordSection
from robot.parsing.model.statements import Comment, Documentation, EmptyLine, KeywordCall, Var

RESOURCE = Path(__file__).parent / "resources" / "finetune.resource"
SUBMIT_CLICK = "Click finetune wizard submit button"
RECORD = 'The fine-tuning job named "${display_name}" was submitted'
TEARDOWN = "The fine-tuning job started by this test is torn down"
SUBMIT_KEYWORDS = 6


def _keywords(path: Path = RESOURCE) -> dict[str, Keyword]:
    sections = [s for s in get_model(str(path)).sections if isinstance(s, KeywordSection)]
    return {k.name: k for s in sections for k in s.body if isinstance(k, Keyword)}


def _steps(keyword: Keyword) -> list[object]:
    """Every executable statement, control-flow blocks (TRY, IF, FOR) included as one step each."""
    return [s for s in keyword.body if not isinstance(s, (Documentation, Comment, EmptyLine))]


def _display_name_filled(steps: list[object]) -> str | None:
    for step in steps:
        if isinstance(step, KeywordCall) and step.keyword == "Fill finetune display name":
            return step.args[0]
    return None


def _submitting(path: Path = RESOURCE) -> dict[str, Keyword]:
    return {
        name: kw
        for name, kw in _keywords(path).items()
        if any(isinstance(s, KeywordCall) and s.keyword == SUBMIT_CLICK for s in kw.body)
    }


def _record_problems(path: Path = RESOURCE) -> list[str]:
    problems = []
    for name, keyword in _submitting(path).items():
        steps = _steps(keyword)
        index = next(i for i, s in enumerate(steps) if isinstance(s, KeywordCall) and s.keyword == SUBMIT_CLICK)
        following = steps[index + 1] if index + 1 < len(steps) else None
        filled = _display_name_filled(steps)
        expected = RECORD.replace("${display_name}", filled or "${display_name}")
        if not (isinstance(following, KeywordCall) and following.keyword == expected):
            got = following.keyword if isinstance(following, KeywordCall) else following
            problems.append(f"{name!r}: the step right after the submit click is {got!r}, not {expected!r}")
    return problems


def test_the_submit_keywords_are_the_ones_this_guard_was_written_for() -> None:
    assert len(_submitting()) == SUBMIT_KEYWORDS, sorted(_submitting())


def test_every_submit_records_its_job_right_after_the_click_under_the_name_it_filled() -> None:
    assert _record_problems() == []


def _recorder_is_exact(path: Path = RESOURCE) -> bool:
    steps = _steps(_keywords(path)[RECORD])
    return (
        len(steps) == 1
        and isinstance(steps[0], Var)
        and steps[0].name == "${TEST_FINETUNING_DISPLAY_NAME}"
        and steps[0].value == ("${display_name}",)
        and steps[0].scope == "TEST"
    )


def test_the_recorder_sets_the_cleanup_name_and_does_nothing_else() -> None:
    assert _recorder_is_exact()


def _mutated(tmp_path: Path, old: str, new: str, occurrence: int = 0) -> Path:
    """The resource with only the given occurrence of ``old`` replaced, counting from zero."""
    text = RESOURCE.read_text()
    starts = [i for i in range(len(text)) if text.startswith(old, i)]
    assert len(starts) > occurrence, f"{old!r} occurs {len(starts)} times"
    at = starts[occurrence]
    path = tmp_path / "finetune.resource"
    path.write_text(text[:at] + new + text[at + len(old) :])
    return path


SUBMIT_THEN_RECORD = f'    {SUBMIT_CLICK}\n    The fine-tuning job named "${{display_name}}" was submitted\n'
FILLED = "    Fill finetune display name    ${display_name}\n"
SITES = range(SUBMIT_KEYWORDS)


def test_every_submit_site_is_one_the_mutations_below_can_reach() -> None:
    text = RESOURCE.read_text()
    assert text.count(SUBMIT_THEN_RECORD) == SUBMIT_KEYWORDS
    assert text.count(FILLED) == SUBMIT_KEYWORDS


SITE_MUTATIONS = [
    ("recorder dropped", f"    {SUBMIT_CLICK}\n"),
    (
        "close check before recorder",
        f"    {SUBMIT_CLICK}\n    Fine-tuning wizard should be closed\n"
        '    The fine-tuning job named "${display_name}" was submitted\n',
    ),
    (
        "recorder before the click",
        f'    The fine-tuning job named "${{display_name}}" was submitted\n    {SUBMIT_CLICK}\n',
    ),
    ("a literal name recorded", f'    {SUBMIT_CLICK}\n    The fine-tuning job named "other" was submitted\n'),
    (
        "a different variable recorded",
        f'    {SUBMIT_CLICK}\n    The fine-tuning job named "${{suffix}}" was submitted\n',
    ),
    (
        "a block between the click and the recorder",
        f"    {SUBMIT_CLICK}\n    IF    $True\n        No Operation\n    END\n"
        '    The fine-tuning job named "${display_name}" was submitted\n',
    ),
]


@pytest.mark.parametrize("site", SITES)
@pytest.mark.parametrize(("label", "new"), SITE_MUTATIONS, ids=[label for label, _ in SITE_MUTATIONS])
def test_breaking_any_one_submit_site_is_caught(tmp_path: Path, site: int, label: str, new: str) -> None:
    problems = _record_problems(_mutated(tmp_path, SUBMIT_THEN_RECORD, new, site))
    assert len(problems) == 1, f"{label} at site {site}: {problems}"


@pytest.mark.parametrize("site", SITES)
def test_a_site_that_fills_one_name_and_records_another_is_caught(tmp_path: Path, site: int) -> None:
    """The recorded name must be the one the keyword typed into the wizard, not any variable."""
    filled_other = FILLED.replace("${display_name}", "${other_name}")
    problems = _record_problems(_mutated(tmp_path, FILLED, filled_other, site))
    assert len(problems) == 1, problems


RECORDER_BODY = "    VAR    ${TEST_FINETUNING_DISPLAY_NAME}    ${display_name}    scope=TEST\n"


@pytest.mark.parametrize(
    ("label", "new"),
    [
        (
            "recorded only once the wizard closes",
            "    TRY\n        Fine-tuning wizard should be closed\n    EXCEPT    AS    ${error}\n"
            "        RETURN\n    END\n" + RECORDER_BODY,
        ),
        ("recorded only under a condition", "    IF    $False    RETURN\n" + RECORDER_BODY),
        ("wrapped in a TRY", "    TRY\n    " + RECORDER_BODY + "    EXCEPT\n        No Operation\n    END\n"),
        ("suite scope", RECORDER_BODY.replace("scope=TEST", "scope=SUITE")),
        ("a fixed name", RECORDER_BODY.replace("${display_name}    scope", "my-job    scope")),
        ("another variable", RECORDER_BODY.replace("${TEST_FINETUNING_DISPLAY_NAME}", "${TEST_FINETUNING_NAME}")),
    ],
)
def test_breaking_the_recorder_is_caught(tmp_path: Path, label: str, new: str) -> None:
    assert not _recorder_is_exact(_mutated(tmp_path, RECORDER_BODY, new)), label


def _run_teardown(tmp_path: Path, resolve: str, cancel_status: int | None, recorded: bool = True) -> ExecutionResult:
    source = RESOURCE.read_text().splitlines()
    wrapper = _keywords()[TEARDOWN]
    body = "\n".join(source[wrapper.lineno - 1 : wrapper.end_lineno])
    # The stubs mirror the real keywords: Resolve sets the workload id only when it finds the
    # job, and the shared cancel returns without cancelling when no id was resolved. Robot runs
    # every keyword of a teardown even after one fails, so the cancel keyword is still called
    # after a failed lookup; only a call with a resolved id is a cancel. Each is counted before
    # anything can raise, so a call the wrapper swallows into a warning still shows.
    cancel = (
        "    ${id}=    Get Variable Value    ${TEST_FINETUNING_WORKLOAD_ID}    ${None}\n"
        "    IF    $id is None    RETURN\n"
        "    VAR    ${CANCELS}    ${CANCELS + 1}    scope=SUITE\n"
    ) + (
        "    Fail    cancel was not expected"
        if cancel_status is None
        else f"    ${{r}}=    Evaluate    type('R', (), {{'status_code': {cancel_status}}})()\n    RETURN    ${{r}}"
    )
    # Robot keeps running a teardown's statements after one fails, so the id is set only for a
    # lookup that finds the job, never after a failing one.
    found = "Fail" not in resolve
    resolve = (
        "    VAR    ${RESOLVES}    ${RESOLVES + 1}    scope=SUITE\n"
        + resolve
        + ("\n    VAR    ${TEST_FINETUNING_WORKLOAD_ID}    workload-1    scope=TEST" if found else "")
    )
    record = "    VAR    ${TEST_FINETUNING_DISPLAY_NAME}    my-job    scope=TEST\n" if recorded else ""
    (tmp_path / "suite.robot").write_text(
        textwrap.dedent(
            """\
            *** Variables ***
            ${CANCELS}    ${0}
            ${RESOLVES}    ${0}

            *** Test Cases ***
            Teardown
            """
        )
        + record
        + "    No Operation\n    [Teardown]    "
        + TEARDOWN
        + "\n\nCount\n    Set Suite Metadata    cancels    ${CANCELS}\n    Set Suite Metadata    resolves    ${RESOLVES}\n\n*** Keywords ***\n"
        + body
        # The wrapper's two-minute lookup retry is Robot's own; one try is enough here.
        + "\n\nWait Until Keyword Succeeds\n    [Arguments]    ${timeout}    ${interval}    ${name}    @{args}\n"
        + "    Run Keyword    ${name}    @{args}\n"
        + "\n\nResolve submitted fine-tuning workload\n"
        + resolve
        + "\n\nThe current fine-tuning job is torn down\n"
        + cancel
        + "\n"
    )
    output = tmp_path / "output.xml"
    robot.run(str(tmp_path / "suite.robot"), output=str(output), log=None, report=None, stdout=None, console="none")
    return ExecutionResult(str(output))


def _warnings(result: ExecutionResult) -> list[str]:
    found: list[str] = []

    class Visitor(robot.result.ResultVisitor):
        def visit_message(self, msg):  # noqa: N802 - Robot's visitor API
            if msg.level == "WARN":
                found.append(msg.message)

    result.visit(Visitor())
    return found


def _ran(result: ExecutionResult) -> tuple[int, int]:
    """How many times the wrapper looked the job up, and how many times it asked to cancel."""
    stats = result.suite.statistics
    assert stats.total == 2, "the isolated suite did not run both of its tests"
    assert stats.failed == 0
    return int(result.suite.metadata["resolves"]), int(result.suite.metadata["cancels"])


@pytest.mark.parametrize("status", [200, 202, 204, 404])
def test_a_found_job_is_cancelled_quietly(tmp_path: Path, status: int) -> None:
    result = _run_teardown(tmp_path, "    No Operation", status)
    assert _ran(result) == (1, 1) and _warnings(result) == []


@pytest.mark.parametrize("status", [409, 500])
def test_a_refused_cancel_is_reported(tmp_path: Path, status: int) -> None:
    result = _run_teardown(tmp_path, "    No Operation", status)
    assert _ran(result) == (1, 1)
    assert [w for w in _warnings(result) if "my-job may still be running" in w and str(status) in w]


def test_a_job_that_never_lists_is_reported_and_not_cancelled(tmp_path: Path) -> None:
    result = _run_teardown(tmp_path, "    Fail    no such job", None)
    assert _ran(result) == (1, 0)
    assert [w for w in _warnings(result) if "Could not cancel the fine-tuning job named my-job" in w]


def test_a_test_that_submitted_nothing_cancels_nothing(tmp_path: Path) -> None:
    result = _run_teardown(tmp_path, "    Fail    resolve was not expected", None, recorded=False)
    assert _ran(result) == (0, 0) and _warnings(result) == []
