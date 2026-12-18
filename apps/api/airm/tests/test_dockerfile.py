# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

import json
import re
from pathlib import Path

DOCKERFILE = Path(__file__).resolve().parent.parent / "Dockerfile"


def _cmd_args() -> list[str]:
    match = re.search(r"^CMD\s+(\[.*\])\s*$", DOCKERFILE.read_text(), re.MULTILINE)
    assert match, "Dockerfile must define an exec-form CMD"
    return json.loads(match.group(1))


def test_container_start_does_not_resync_dependencies():
    """`uv run` re-syncs default groups (incl. dev) at boot unless told not to, which makes fresh pods fail liveness."""
    args = _cmd_args()
    assert args[:3] == ["uv", "run", "--no-sync"]
