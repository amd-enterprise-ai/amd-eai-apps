# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""A scenario that keeps two AIMs running at once must declare the two GPUs it needs.

`A second AIM model is running` reserves the combined quota of both deployments, so on a
one-GPU cluster the precondition fails instead of the test being reported not applicable.
"""

from pathlib import Path

from robot.running import TestCase as RobotTestCase
from robot.running import TestSuite as RobotTestSuite

APPS = Path(__file__).resolve().parents[3]
CONCURRENT_WORKLOADS_MARKER = "sized for concurrent workloads"
SECOND_DEPLOYMENT_STEPS = (
    CONCURRENT_WORKLOADS_MARKER,
    "a second aim model is running",
    "a second model with its own key is available",
    "another model is available on the gateway",
)
TAG = "requires-gpu-total:2"


def _aiwb_robot_files() -> list[Path]:
    return sorted(
        path
        for area in ("api", "ui")
        for path in (APPS / area / "aiwb" / "specs").glob("*.robot")
        if path.name != "__init__.robot"
    )


def _steps(test: RobotTestCase) -> list[str]:
    """Each step's keyword name, plus its ``concurrent_workloads=N`` argument read as a step of its own."""
    steps = []
    for item in test.body:
        name = getattr(item, "name", None)
        if not name:
            continue
        steps.append(name.lower())
        if any(
            str(arg).replace(" ", "") in ("concurrent_workloads=2", "concurrent_workloads=3")
            for arg in getattr(item, "args", ())
        ):
            steps.append(CONCURRENT_WORKLOADS_MARKER)
    return steps


def test_every_scenario_with_two_concurrent_deployments_declares_two_gpus() -> None:
    examined = 0
    missing = []
    for path in _aiwb_robot_files():
        for test in RobotTestSuite.from_file_system(path).tests:
            steps = [
                step.removeprefix(prefix)
                for step in _steps(test)
                for prefix in ("given ", "when ", "then ", "and ", "but ", "")
                if step.startswith(prefix)
            ]
            if not any(step in SECOND_DEPLOYMENT_STEPS for step in steps):
                continue
            examined += 1
            if TAG not in [tag.lower() for tag in test.tags]:
                missing.append(f"{path.name}: {test.name}")
    assert examined >= 5, "the scan found no second-deployment scenarios; its step names are stale"
    assert not missing, f"tag these {TAG}: {missing}"
