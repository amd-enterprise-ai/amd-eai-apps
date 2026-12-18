# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""A just-expanded menu group's links can be matched a moment after Tab has moved focus onto
them, so a one-shot focus check right after Tab can report focus missing when it has landed.
The focus checks poll briefly. Focus that went to the wrong element never moves back by
itself, so the poll must still fail a wrong tab order."""

from pathlib import Path

import pytest
from robot import run
from robot.api import ExecutionResult, get_resource_model
from robot.parsing.model.blocks import Keyword

FEATURE = Path(__file__).parent / "resources" / "navigation.resource"
CHECKS = (
    "Focus should be on ${group} menu group",
    "Menu group ${group} should have focus",
    "Focus should be on ${page} page link",
    "Menu page ${page} should have focus",
)

FAKE_SIDEBAR = '''
class FakeSidebar:
    ROBOT_LIBRARY_SCOPE = "TEST"

    def __init__(self):
        self.focused = None
        self.reads_until_matchable = 0

    def focus_lands_on(self, name, after_reads=0):
        self.focused = name
        self.reads_until_matchable = int(after_reads)

    def _has_focus(self, name):
        if self.reads_until_matchable > 0:
            self.reads_until_matchable -= 1
            return False
        return self.focused == name

    def get_menu_group_focus_state(self, group_name):
        return self._has_focus(group_name)

    def get_menu_page_focus_state(self, page_name):
        return self._has_focus(page_name)
'''

SUITE = """*** Settings ***
Library     {fake}
Resource    {checks}

*** Test Cases ***
Page link focus that becomes matchable after a moment is found
    Focus lands on    AIM Catalog    after_reads=3
    Focus should be on AIM Catalog page link

Menu group focus that becomes matchable after a moment is found
    Focus lands on    Fine-tuning    after_reads=3
    Focus should be on Fine-tuning menu group

Page link check fails when focus went to another link
    Focus lands on    Custom Models
    Focus should be on AIM Catalog page link

Menu group check fails when focus went to a page link
    Focus lands on    Deployed Models
    Focus should be on Fine-tuning menu group
"""


def _block(name: str) -> str:
    model = get_resource_model(str(FEATURE))
    keywords = {kw.name: kw for section in model.sections for kw in section.body if isinstance(kw, Keyword)}
    lines = FEATURE.read_text().splitlines()
    keyword = keywords[name]
    return "\n".join(lines[keyword.lineno - 1 : keyword.end_lineno]) + "\n"


@pytest.fixture(scope="module")
def outcomes(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    tmp = tmp_path_factory.mktemp("sidebar_focus")
    (tmp / "FakeSidebar.py").write_text(FAKE_SIDEBAR)
    (tmp / "checks.resource").write_text("*** Keywords ***\n" + "\n".join(_block(name) for name in CHECKS))
    (tmp / "suite.robot").write_text(SUITE.format(fake=tmp / "FakeSidebar.py", checks=tmp / "checks.resource"))
    run(str(tmp / "suite.robot"), outputdir=str(tmp), output="output.xml", log="NONE", report="NONE", console="none")
    result = ExecutionResult(str(tmp / "output.xml"))
    return {test.name: test.status for test in result.suite.all_tests}


@pytest.mark.parametrize(
    "test",
    [
        "Page link focus that becomes matchable after a moment is found",
        "Menu group focus that becomes matchable after a moment is found",
    ],
)
def test_focus_that_lands_late_passes(outcomes: dict[str, str], test: str) -> None:
    assert outcomes[test] == "PASS"


@pytest.mark.parametrize(
    "test",
    [
        "Page link check fails when focus went to another link",
        "Menu group check fails when focus went to a page link",
    ],
)
def test_focus_on_the_wrong_element_still_fails(outcomes: dict[str, str], test: str) -> None:
    assert outcomes[test] == "FAIL"
