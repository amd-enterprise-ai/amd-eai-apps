# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Python helpers for the AIWB catalog diffusion (text-to-video) E2E flow:
selecting a diffusion-capable AIM from the catalog by its tags."""

from typing import Any

from robot.api.deco import keyword
from SpeechToText import TRANSCRIPTION_TAG_VALUES

# Mirrors the backend DIFFUSION_TAG_VALUES (apps/api/aiwb/app/aims/constants.py):
# a model advertising any of these tags is diffusion capable.
DIFFUSION_TAG_VALUES = (
    "diffusion",
    "text-to-video",
)

# The backend lists a model under every capability it advertises, so a model that is
# also chat or transcription capable cannot show that diffusion is listed exclusively.
# "chat" mirrors the backend CHAT_TAG_VALUE.
OTHER_CAPABILITY_TAG_VALUES = frozenset({"chat", *TRANSCRIPTION_TAG_VALUES})


def _entry_tags(aim: dict[str, Any]) -> set[str]:
    """Return a catalog entry's tags from ``status.imageMetadata.model.tags``, the field the
    backend capability classifier reads, so selection agrees with what the inference list
    surfaces under ``capability=diffusion``."""
    model = ((aim.get("status") or {}).get("imageMetadata") or {}).get("model") or {}
    return {tag.strip() for tag in (model.get("tags") or []) if isinstance(tag, str) and tag.strip()}


@keyword("First Diffusion Capable Aim Name")
def first_diffusion_capable_aim_name(aims: list[dict[str, Any]]) -> str | None:
    """Return the ``metadata.name`` of the first AIM tagged only for diffusion, or None.

    Models that also advertise chat or transcription are passed over. None (not an
    error) signals "no such model in this catalog" so the caller can skip rather than
    fail on clusters without a diffusion AIM image.
    """
    diffusion = set(DIFFUSION_TAG_VALUES)
    for aim in aims:
        tags = _entry_tags(aim)
        if tags & diffusion and not tags & OTHER_CAPABILITY_TAG_VALUES:
            name = (aim.get("metadata") or {}).get("name") or ""
            if name:
                return name
    return None
