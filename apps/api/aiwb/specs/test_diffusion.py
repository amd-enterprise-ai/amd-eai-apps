# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Tests for the Diffusion Robot library: tag-based model selection."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent / "libraries"))

import Diffusion


def _aim(name: str, tags: list[str] | None = None) -> dict:
    """Build a catalog AIM entry shaped like GET /v1/inference/models."""
    return {
        "metadata": {"name": name},
        "status": {"imageMetadata": {"model": {"tags": tags or []}}},
    }


@pytest.mark.parametrize("tag", list(Diffusion.DIFFUSION_TAG_VALUES))
def test_selects_model_carrying_each_diffusion_tag(tag):
    aims = [_aim("chat-model", tags=["chat"]), _aim("wan", tags=[tag])]
    assert Diffusion.first_diffusion_capable_aim_name(aims) == "wan"


def test_returns_first_match_in_order():
    aims = [
        _aim("chat-model", tags=["chat"]),
        _aim("wan-a", tags=["text-to-video", "diffusion"]),
        _aim("wan-b", tags=["diffusion"]),
    ]
    assert Diffusion.first_diffusion_capable_aim_name(aims) == "wan-a"


@pytest.mark.parametrize("other_tag", sorted(Diffusion.OTHER_CAPABILITY_TAG_VALUES))
def test_passes_over_a_model_that_also_advertises_another_capability(other_tag):
    aims = [_aim("mixed", tags=["diffusion", other_tag]), _aim("wan", tags=["text-to-video", "diffusion"])]
    assert Diffusion.first_diffusion_capable_aim_name(aims) == "wan"


def test_returns_none_when_only_mixed_capability_diffusion_models_exist():
    aims = [_aim("mixed", tags=["text-to-video", "chat"])]
    assert Diffusion.first_diffusion_capable_aim_name(aims) is None


def test_returns_none_when_no_diffusion_model():
    aims = [_aim("chat-model", tags=["chat"]), _aim("whisper", tags=["transcription"]), _aim("untagged")]
    assert Diffusion.first_diffusion_capable_aim_name(aims) is None


def test_tolerates_entries_missing_metadata():
    aims = [{}, {"status": None}, {"status": {"imageMetadata": {"model": {"tags": None}}}}]
    assert Diffusion.first_diffusion_capable_aim_name(aims) is None


def test_skips_tagged_entry_without_a_name():
    aims = [{"status": {"imageMetadata": {"model": {"tags": ["diffusion"]}}}}, _aim("wan", tags=["diffusion"])]
    assert Diffusion.first_diffusion_capable_aim_name(aims) == "wan"
