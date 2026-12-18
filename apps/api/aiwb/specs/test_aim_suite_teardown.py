# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Guards for what a run leaves running on a shared node.

A suite that deploys an AIM into a project that outlives it must remove that
deployment at suite end; otherwise the model keeps its GPU and memory for the rest
of the run and starves whatever schedules next.
"""

from __future__ import annotations

import pathlib
import re

from robot.api import get_model
from robot.parsing.model.statements import SuiteTeardown

_SPECS = pathlib.Path(__file__).resolve().parent
_RESOURCES = _SPECS / "resources"
_REMOVAL = "AIM deployments created by this suite are removed"
_RECORDER = "AIM deployment is recorded as created by this suite"

# Suites that deploy an AIM through the shared deploy keywords and share a project for the suite.
_AIM_DEPLOYING_SUITES = (
    "ai_gateway.robot",
    "aims.robot",
    "aims_scaling.robot",
    "api_keys.robot",
    "chat.robot",
    "diffusion.robot",
    "transcription.robot",
    "custom_model_transcription.robot",
    "custom_models.robot",
)


def _suite_teardown_text(path: pathlib.Path) -> str:
    texts = []
    for section in get_model(str(path)).sections:
        for item in getattr(section, "body", []):
            if isinstance(item, SuiteTeardown):
                texts.append(" ".join([item.name or "", *item.args]))
    return " ".join(texts)


def test_every_aim_deploying_suite_removes_its_deployments() -> None:
    missing = []
    for suite in _AIM_DEPLOYING_SUITES:
        text = _suite_teardown_text(_SPECS / suite)
        if _REMOVAL not in text:
            missing.append(suite)
    assert not missing, f"suites leave AIM deployments running at suite end: {missing}"


def test_every_fresh_deploy_path_is_recorded_for_removal() -> None:
    unrecorded = []
    for resource in ("aiwb_aims.resource", "aiwb_custom_models.resource"):
        body = (_RESOURCES / resource).read_text()
        for block in re.split(r"\n(?=\S)", body):
            if not re.search(r"^\s+(?:\$\{\w+\}=\s+)?Deploy AIM\s{2,}\S", block, re.M):
                continue
            if _RECORDER not in block:
                unrecorded.append(f"{resource}: {block.split('\n', 1)[0]}")
    assert not unrecorded, f"keywords deploy an AIM and keep its id without recording it: {unrecorded}"
