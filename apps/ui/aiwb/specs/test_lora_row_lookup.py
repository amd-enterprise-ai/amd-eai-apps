# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""The LoRAs list is paged and sorted by name, and a shared project keeps adapters left by earlier
scenarios until suite teardown, so an adapter whose name sorts late lands on a later page. A lookup
that acquires one adapter's row must narrow the list with its search first, or it only sees page
one. A check of what a search or filter left visible must not search itself, or it would supply
the very action it verifies."""

from pathlib import Path

import pytest
from robot import run
from robot.api import ExecutionResult, get_resource_model
from robot.parsing.model.blocks import Keyword
from robot.parsing.model.statements import KeywordCall

RESOURCES = Path(__file__).parent / "resources"
PAGE = RESOURCES / "pages" / "loras_page.resource"
FEATURE = RESOURCES / "loras.resource"
ROW = '${LORAS_ROWS}:has-text("${adapter_name}")'
CURRENT_VIEW_ROW = "LoRA row in current view"
NARROW = "Narrow LoRAs list to"
SEARCH_CHECK = "The matching LoRA adapter should be the only visible row"
FILTER_CHECK = "The matching base model adapter should be the only visible row"
UNNARROWED_READS = {"Get LoRA row text in current view", "LoRA row is visible in current view"}
CURRENT_VIEW_READS = {CURRENT_VIEW_ROW, "Get LoRA row text in current view", "LoRA row is visible in current view"}


def _keywords(path: Path) -> dict[str, Keyword]:
    model = get_resource_model(str(path))
    return {kw.name: kw for section in model.sections for kw in section.body if isinstance(kw, Keyword)}


def _statements(keyword: Keyword) -> list:
    found = []

    def walk(nodes: list) -> None:
        for node in nodes:
            found.append(node)
            walk(getattr(node, "body", []) or [])

    walk(keyword.body)
    return found


def _calls(keyword: Keyword) -> set[str]:
    return {s.keyword for s in _statements(keyword) if isinstance(s, KeywordCall)}


def _reaches(name: str, target: str, keywords: dict[str, Keyword]) -> bool:
    seen, todo = set(), [name]
    while todo:
        current = todo.pop()
        if current == target:
            return True
        if current in seen or current not in keywords:
            continue
        seen.add(current)
        todo.extend(_calls(keywords[current]))
    return False


def _all_keywords() -> dict[str, Keyword]:
    found: dict[str, Keyword] = {}
    for path in sorted(RESOURCES.rglob("*.resource")):
        found.update(_keywords(path))
    return found


def _touches_an_adapter_row(keyword: Keyword) -> bool:
    for statement in _statements(keyword):
        text = "".join(t.value for t in getattr(statement, "tokens", ()))
        if "${LORAS_ROWS}:" in text or (isinstance(statement, KeywordCall) and statement.keyword == CURRENT_VIEW_ROW):
            return True
    return False


def test_only_one_keyword_builds_an_adapter_row_locator() -> None:
    builders = sorted(
        name
        for name, kw in _all_keywords().items()
        if any("${LORAS_ROWS}:" in "".join(t.value for t in getattr(s, "tokens", ())) for s in _statements(kw))
    )
    assert builders == [CURRENT_VIEW_ROW]


def test_narrowing_searches_for_the_adapter() -> None:
    keywords = _keywords(PAGE)
    calls = [s for s in _statements(keywords[NARROW]) if isinstance(s, KeywordCall)]
    assert [c.args for c in calls if c.keyword == "Search LoRAs"] == [("${adapter_name}",)]
    fills = [
        s for s in _statements(keywords["Search LoRAs"]) if isinstance(s, KeywordCall) and s.keyword == "Fill Text"
    ]
    assert [f.args for f in fills] == [("${LORAS_SEARCH_INPUT}", "${search_term}")]


def test_every_keyword_that_touches_an_adapter_row_narrows_the_list_first() -> None:
    keywords = _all_keywords()
    unnarrowed = sorted(
        name
        for name, kw in keywords.items()
        if _touches_an_adapter_row(kw) and name not in CURRENT_VIEW_READS and not _reaches(name, NARROW, keywords)
    )
    assert unnarrowed == []


def test_only_search_and_filter_checks_read_rows_without_narrowing() -> None:
    keywords = _all_keywords()
    readers = sorted(
        name for name, kw in keywords.items() if name not in CURRENT_VIEW_READS and _calls(kw) & UNNARROWED_READS
    )
    assert readers == sorted([SEARCH_CHECK, FILTER_CHECK, "Get LoRA row text", "LoRA row is visible"])
    for name in ("Get LoRA row text", "LoRA row is visible"):
        assert NARROW in _calls(keywords[name])


@pytest.mark.parametrize("check", [SEARCH_CHECK, FILTER_CHECK])
def test_search_and_filter_checks_never_search_themselves(check: str) -> None:
    keywords = {**_keywords(PAGE), **_keywords(FEATURE)}
    assert not _reaches(check, NARROW, keywords)
    assert not _reaches(check, "Fill Text", keywords)


FAKE_LIST = '''
class FakeLoraList:
    """A LoRAs list as the browser shows it: sorted by name, ten rows a page, narrowed by search."""

    ROWS = 'css=[data-testid="loras-page"] table tbody tr'
    SEARCH = 'css=[data-testid="loras-page"] input[placeholder="Search"]'

    def __init__(self):
        self.names, self.term, self.searchable = [], "", True

    def adapters_are_listed(self, *names):
        self.names, self.term = sorted(names), ""

    def search_is_unavailable(self):
        self.searchable = False

    def _shown(self):
        return [n for n in self.names if self.term.lower() in n.lower()][:10]

    def _matches(self, selector):
        if selector == self.ROWS:
            return self._shown()
        prefix = self.ROWS + ':has-text("'
        assert selector.startswith(prefix), selector
        needle = selector[len(prefix):-2]
        return [n for n in self._shown() if needle in n]

    def wait_for_elements_state(self, selector, state, timeout=None):
        found = self.searchable if selector == self.SEARCH else bool(self._matches(selector))
        if not found:
            raise AssertionError(f"{selector} not {state}")

    def fill_text(self, selector, text):
        assert selector == self.SEARCH, selector
        if not self.searchable:
            raise AssertionError("search box cannot be filled while it is not shown")
        self.term = text

    def get_text(self, selector):
        (row,) = self._matches(selector)
        return row

    def get_element_count(self, selector):
        return len(self._matches(selector))
'''

SEARCH_TARGET = "adapter-alpha"
OTHERS = [f"adapter-b{i:02d}" for i in range(11)]
LATE = "zz-sorts-last"


def _block(path: Path, name: str) -> str:
    keyword = _keywords(path)[name]
    lines = path.read_text().splitlines()
    return "\n".join(lines[keyword.lineno - 1 : keyword.end_lineno])


@pytest.fixture(scope="module")
def outcomes(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    tmp = tmp_path_factory.mktemp("lora_rows")
    (tmp / "FakeLoraList.py").write_text(FAKE_LIST)
    (tmp / "checks.resource").write_text("*** Keywords ***\n" + _block(FEATURE, SEARCH_CHECK) + "\n")
    others = "    ".join(OTHERS)
    (tmp / "suite.robot").write_text(
        f"""*** Settings ***
Library     {tmp / "FakeLoraList.py"}
Resource    {PAGE}
Resource    {tmp / "checks.resource"}

*** Variables ***
${{TEST_LORA_SEARCH_TARGET}}    {SEARCH_TARGET}

*** Test Cases ***
Search for the target leaves only it
    Adapters Are Listed    {SEARCH_TARGET}    {others}
    Search LoRAs    {SEARCH_TARGET}
    {SEARCH_CHECK}

No search leaves the other adapters
    Adapters Are Listed    {SEARCH_TARGET}    {others}
    {SEARCH_CHECK}

Wrong search hides the target
    Adapters Are Listed    {SEARCH_TARGET}    {others}
    Search LoRAs    {OTHERS[0]}
    {SEARCH_CHECK}

Absent adapter is reported absent from an empty list
    Adapters Are Listed
    ${{visible}}=    LoRA row is visible    {LATE}
    Should Not Be True    ${{visible}}

Missing search fails the lookup instead of reporting a later-page adapter absent
    Adapters Are Listed    {LATE}    {others}
    Search Is Unavailable
    Run Keyword And Expect Error    *placeholder="Search"?* not visible
    ...    LoRA row is visible    {LATE}

Row on a later page is found
    Adapters Are Listed    {LATE}    {others}
    ${{text}}=    Get LoRA row text    {LATE}
    Should Be Equal    ${{text}}    {LATE}
"""
    )
    run(str(tmp / "suite.robot"), outputdir=str(tmp), output="output.xml", report=None, log=None, stdout=None)
    result = ExecutionResult(str(tmp / "output.xml"))
    return {t.name: t.status for t in result.suite.all_tests}


def test_search_check_passes_after_the_user_searches(outcomes: dict[str, str]) -> None:
    assert outcomes["Search for the target leaves only it"] == "PASS"


@pytest.mark.parametrize("scenario", ["No search leaves the other adapters", "Wrong search hides the target"])
def test_search_check_fails_without_the_right_search(outcomes: dict[str, str], scenario: str) -> None:
    assert outcomes[scenario] == "FAIL"


def test_row_acquisition_finds_an_adapter_on_a_later_page(outcomes: dict[str, str]) -> None:
    assert outcomes["Row on a later page is found"] == "PASS"


def test_absence_is_reported_for_an_empty_list(outcomes: dict[str, str]) -> None:
    assert outcomes["Absent adapter is reported absent from an empty list"] == "PASS"


def test_missing_search_fails_rather_than_reporting_absence(outcomes: dict[str, str]) -> None:
    assert outcomes["Missing search fails the lookup instead of reporting a later-page adapter absent"] == "PASS"
