# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Every UI scenario that deploys an AIM through one of the steps in DEPLOYS must give its project
GPU quota first; steps that reserve their own quota (such as the multimodal AIM) are checked where
they are defined. A project without its own quota runs the AIM on GPUs borrowed from the shared
cohort, and any other project that needs its quota back preempts the AIM's pods; with the UI groups
running at once that is routine, and the deployment never reaches Running."""

from pathlib import Path

import re

import pytest
from robot.api import get_model
from robot.parsing.model.blocks import Keyword, KeywordSection, TestCaseSection
from robot.parsing.model.statements import KeywordCall

SPECS = Path(__file__).parent
DEPLOYS = {
    "aim is deployed",
    "aim is deployed and running",
    "aim is deployed with custom deployment name and running",
    "aim is deployed without custom deployment name and running",
    "aim is deployed with autoscaling",
    "an aim with autoscaling is running",
    "a workload is running in the project",
    "a chattable aim exists in project a",
    "an aim model is running with api key",
    "user submits the deployment form",
    "user deploys the model with default settings",
    "user attaches that adapter and deploys the model",
    "the model is deployed with a compatible adapter and a maximum lora rank",
    'user deploys the model with dynamic lora adapters and maximum rank "64"',
    "a running deployment already serving a compatible adapter exists",
    "a running deployment that cannot accept the adapter exists",
    "an eligible running deployment with no adapters exists",
    "a dynamic lora deployment exists in the project",
    'user deploys "${test_aim_display_name}" with image pull secret "aim-registry"',
}
# Only a quota that grants GPUs keeps the AIM off borrowed GPUs; a CPU-only quota does not.
GPU_QUOTA = re.compile(
    r"the project has ("
    r"gpu quota (available|for that aim|for \d+ replicas of that aim)"
    r"|quota for the custom model's default profile"
    r"|adapter-serving quota available"
    r"|fine-tuning quota available"
    r"|runtime-override quota available"
    r")"
)
MULTIMODAL = "a multimodal aim is deployed and running"


def _is_quota(step):
    return GPU_QUOTA.fullmatch(step) is not None


def _steps(test):
    """Each step's keyword without its Given/When/Then/And/But prefix, lowercased."""
    return _steps_of(test.body)


def _steps_of(statements):
    steps = []
    for statement in statements:
        if not isinstance(statement, KeywordCall):
            continue
        words = statement.keyword.split(maxsplit=1)
        prefixed = len(words) == 2 and words[0] in ("Given", "When", "Then", "And", "But")
        steps.append((words[1] if prefixed else statement.keyword).lower())
    return steps


def _tests_in(suite):
    for section in get_model(str(suite)).sections:
        if isinstance(section, TestCaseSection):
            yield from ((f"{suite.stem}: {test.name}", test) for test in section.body if hasattr(test, "name"))


def _tests():
    for suite in sorted(SPECS.glob("*.robot")):
        yield from _tests_in(suite)


DEPLOYING = [(name, test) for name, test in _tests() if DEPLOYS & set(_steps(test))]


def _keyword(resource, name):
    for section in get_model(str(resource)).sections:
        if isinstance(section, KeywordSection):
            for keyword in section.body:
                if isinstance(keyword, Keyword) and keyword.name.lower() == name:
                    return keyword
    raise AssertionError(f"{resource.name} no longer defines '{name}'; update this guard")


def test_the_multimodal_aim_sizes_gpu_quota_before_it_deploys():
    """It picks its own model and profile, so it reserves the quota itself rather than the scenario."""
    steps = _steps(_keyword(SPECS / "resources" / "chat.resource", MULTIMODAL))
    assert "aim is deployed and running" in steps
    assert any(_is_quota(step) for step in steps[: steps.index("aim is deployed and running")]), (
        f"'{MULTIMODAL}' deploys its AIM without first giving the project GPU quota"
    )


def test_a_cpu_only_quota_does_not_count_as_gpu_quota():
    assert not _is_quota("the project has cpu-only quota available")
    assert _is_quota("the project has gpu quota for 2 replicas of that aim")


def test_the_suites_have_scenarios_that_deploy_an_aim():
    assert DEPLOYING, f"no UI scenario deploys an AIM through {sorted(DEPLOYS)}; update this guard"


@pytest.mark.parametrize("test", [test for _, test in DEPLOYING], ids=[name for name, _ in DEPLOYING])
def test_a_deploying_scenario_sizes_gpu_quota_before_it_deploys(test):
    steps = _steps(test)
    first_deploy = min(i for i, step in enumerate(steps) if step in DEPLOYS)
    assert any(_is_quota(step) for step in steps[:first_deploy]), (
        f"'{test.name}' deploys an AIM without first giving its project GPU quota"
    )


def _replica_quota_gaps(test):
    """Deploy steps that start several replicas when the quota in force is not sized for that many.

    Each quota step replaces the previous one, so only the last one before the deploy counts.
    """
    gaps, in_force = [], None
    for statement in test.body:
        if not isinstance(statement, KeywordCall):
            continue
        step = _steps_of([statement])[0]
        if step.startswith("the project has") and "quota" in step:
            in_force = step
        replicas = max(
            (int(arg.split("=", 1)[1]) for arg in statement.args if arg.startswith("min_replicas=")), default=1
        )
        if replicas > 1 and in_force != f"the project has gpu quota for {replicas} replicas of that aim":
            gaps.append(statement.keyword)
    return gaps


@pytest.mark.parametrize("test", [test for _, test in DEPLOYING], ids=[name for name, _ in DEPLOYING])
def test_a_scenario_that_starts_several_replicas_sizes_quota_for_all_of_them_first(test):
    assert not _replica_quota_gaps(test), (
        f"'{test.name}' starts several replicas before sizing GPU quota for all of them"
    )


def _scenario(tmp_path, *steps):
    suite = tmp_path / "scenario.robot"
    body = "".join(f"    {step}\n" for step in steps)
    suite.write_text(f"*** Test Cases ***\nScenario\n{body}")
    return next(t for _, t in _tests_in(suite))


def test_replica_quota_set_after_the_deploy_does_not_count(tmp_path):
    scenario = _scenario(
        tmp_path,
        "Given the project has GPU quota available",
        "And AIM is deployed with autoscaling    min_replicas=2",
        "And the project has GPU quota for 2 replicas of that AIM",
    )
    assert _replica_quota_gaps(scenario) == ["And AIM is deployed with autoscaling"]


def test_replica_quota_set_before_the_deploy_counts(tmp_path):
    scenario = _scenario(
        tmp_path,
        "Given the project has GPU quota for 2 replicas of that AIM",
        "And AIM is deployed with autoscaling    min_replicas=2",
    )
    assert _replica_quota_gaps(scenario) == []


def test_a_smaller_quota_after_the_replica_quota_does_not_count(tmp_path):
    scenario = _scenario(
        tmp_path,
        "Given the project has GPU quota for 2 replicas of that AIM",
        "And the project has GPU quota available",
        "And AIM is deployed with autoscaling    min_replicas=2",
    )
    assert _replica_quota_gaps(scenario) == ["And AIM is deployed with autoscaling"]
