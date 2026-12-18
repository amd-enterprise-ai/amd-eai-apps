# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""The chat suite's project has GPU quota for one model at a time. The multimodal scenarios deploy
a different model from the rest of the suite, so whenever the next scenario that deploys a model
switches between the multimodal model and the suite's default one, the scenario before the switch
must release its deployment; left running, it holds the only GPU and the next model stays Pending
until its wait times out."""

from pathlib import Path

import pytest
from robot.api import get_model
from robot.parsing.model.blocks import TestCaseSection
from robot.parsing.model.statements import KeywordCall, Teardown

SUITE = Path(__file__).parent / "chat.robot"
MULTIMODAL_DEPLOY = "a multimodal aim is deployed and running"
# Steps that deploy (or reuse) the suite's default model in the shared project.
DEFAULT_DEPLOYS = (
    "aim is deployed and running",
    "aim is deployed with custom deployment name and running",
    "aim is deployed without custom deployment name and running",
    "a chattable aim exists in project a",
)
RELEASE = "AIM deployments created by this suite are removed"


def _tests():
    sections = [section for section in get_model(str(SUITE)).sections if isinstance(section, TestCaseSection)]
    return [(test.name, test) for section in sections for test in section.body if hasattr(test, "name")]


def _step(statement):
    """The step's keyword without its Given/When/Then/And/But prefix, lowercased."""
    words = statement.keyword.split(maxsplit=1)
    if len(words) == 2 and words[0] in ("Given", "When", "Then", "And", "But"):
        return words[1].lower()
    return statement.keyword.lower()


def _deployed_model(test):
    steps = [_step(s) for s in test.body if isinstance(s, KeywordCall)]
    if MULTIMODAL_DEPLOY in steps:
        return "multimodal"
    if any(step in DEFAULT_DEPLOYS for step in steps):
        return "default"
    return None


def _model_switches():
    deploying = [(name, test, _deployed_model(test)) for name, test in _tests() if _deployed_model(test)]
    return [(earlier[0], earlier[1]) for earlier, later in zip(deploying, deploying[1:]) if earlier[2] != later[2]]


def _teardown_tokens(test):
    return [token for s in test.body if isinstance(s, Teardown) for token in (s.name, *s.args)]


def test_the_suite_switches_between_the_multimodal_and_the_default_model():
    assert len(_model_switches()) >= 2, "the chat suite no longer switches models; revisit this guard"


@pytest.mark.parametrize(("name", "test"), _model_switches(), ids=[name for name, _ in _model_switches()])
def test_the_scenario_before_a_model_switch_releases_its_model(name, test):
    assert RELEASE in _teardown_tokens(test), f"'{name}' leaves its model holding the project's GPU"
    assert "Close test browser" in _teardown_tokens(test), f"'{name}' teardown no longer closes the browser"
