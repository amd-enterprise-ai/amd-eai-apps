# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "libraries"))
import pytest  # noqa: E402
from AimDisplayName import AimDisplayName  # noqa: E402

FALLBACK = "resource-name"


def aim_with_model(model):
    return {"status": {"imageMetadata": {"model": model}}}


def test_canonical_name_is_preferred_over_the_fallback():
    aim = aim_with_model({"canonicalName": "openai/gpt-oss-20b"})

    assert AimDisplayName.canonical_name_or_fallback(aim, FALLBACK) == "openai/gpt-oss-20b"


@pytest.mark.parametrize(
    "aim",
    [
        {},
        {"status": None},
        {"status": {}},
        {"status": {"imageMetadata": None}},
        {"status": {"imageMetadata": {}}},
        {"status": {"imageMetadata": {"model": None}}},
        aim_with_model({}),
        aim_with_model({"canonicalName": ""}),
        aim_with_model({"canonicalName": None}),
    ],
)
def test_missing_or_empty_metadata_falls_back_to_the_resource_name(aim):
    assert AimDisplayName.canonical_name_or_fallback(aim, FALLBACK) == FALLBACK
