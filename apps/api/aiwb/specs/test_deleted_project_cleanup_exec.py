# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Reclamation reaches the API through the chart's deployment, or through the run's own API container.

Runs the real keywords against stub docker and kubectl that record their arguments one per line, so
a container name is checked as the single argument it is.
"""

from __future__ import annotations

import io
import os
import stat
from pathlib import Path

import pytest
import robot

SPECS = Path(__file__).parent
REPO = SPECS.parents[3]
RESOURCE = SPECS / "resources" / "aiwb_deleted_project_cleanup.resource"

STUB = """#!/bin/sh
printf '%s\\n' "$(basename "$0")" "$@" > "{calls}"
"""

SUITE = """*** Settings ***
Resource    {resource}

*** Test Cases ***
Reclaim
    {keyword}
"""
# The two keywords that run a command in the API, and the arguments each passes.
KEYWORDS = {
    "The platform reclaims data from deleted projects": ["uv", "run", "reclaim-orphans"],
    "A preview of what reclamation would remove is produced": ["uv", "run", "reclaim-orphans", "--dry-run"],
}


def reclaim(
    tmp_path: Path, variables: list[str], keyword: str = "The platform reclaims data from deleted projects"
) -> list[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls.txt"
    for name in ("docker", "kubectl"):
        stub = bin_dir / name
        stub.write_text(STUB.format(calls=calls))
        stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    suite = tmp_path / "reclaim.robot"
    suite.write_text(SUITE.format(resource=RESOURCE, keyword=keyword))
    pythonpath = [
        SPECS,
        REPO / "testing",
        REPO / "testing" / "libraries",
        REPO / "apps" / "api" / "airm" / "specs",
        SPECS / "libraries",
        REPO / "apps" / "api" / "airm" / "specs" / "libraries",
    ]
    old_path = os.environ["PATH"]
    os.environ["PATH"] = f"{bin_dir}:{old_path}"
    try:
        exit_code = robot.run(
            str(suite),
            output=str(tmp_path / "output.xml"),
            log="NONE",
            report="NONE",
            stdout=io.StringIO(),
            stderr=io.StringIO(),
            variable=variables,
            pythonpath=[str(path) for path in pythonpath],
        )
    finally:
        os.environ["PATH"] = old_path
    assert exit_code == 0, (tmp_path / "output.xml").read_text()[-2000:]
    return calls.read_text().splitlines()


def test_a_container_name_with_spaces_reaches_docker_as_one_argument(tmp_path: Path) -> None:
    name = "a container name with spaces"
    assert reclaim(tmp_path, [f"AIWB_CONTAINER:{name}"]) == ["docker", "exec", name, "uv", "run", "reclaim-orphans"]


@pytest.mark.parametrize(
    ("variables", "target"),
    [
        ([], ["kubectl", "exec", "-n", "aiwb", "deploy/aiwb-api", "--"]),
        (["AIWB_CONTAINER:aiwb-run_1"], ["docker", "exec", "aiwb-run_1"]),
        (["AIWB_POD:aiwb-run-1", "CLEANUP_NAMESPACE:warm"], ["kubectl", "exec", "-n", "warm", "aiwb-run-1", "--"]),
        (["AIWB_POD:aiwb-run-1", "AIWB_CONTAINER:aiwb-run_1"], ["docker", "exec", "aiwb-run_1"]),
    ],
    ids=["chart", "container", "pod", "container-over-pod"],
)
@pytest.mark.parametrize("keyword", list(KEYWORDS), ids=["reclaim", "preview"])
def test_both_reclamation_keywords_reach_the_same_api(
    tmp_path: Path, variables: list[str], target: list[str], keyword: str
) -> None:
    """The preview reads what the run's own API would reclaim, not the chart's deployment."""
    assert reclaim(tmp_path, variables, keyword) == [*target, *KEYWORDS[keyword]]
