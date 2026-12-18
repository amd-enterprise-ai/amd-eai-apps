# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Which projects the orphaned-namespace scenario teardown deletes before the current one."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "libraries"))

from QuotaSnapshot import QuotaSnapshot  # noqa: E402


def test_no_orphan_means_nothing_to_delete_first() -> None:
    assert QuotaSnapshot.orphaned_project_ids_to_delete_first(None, "current") == []


def test_the_orphan_that_is_also_the_current_project_is_left_to_the_normal_cleanup() -> None:
    assert QuotaSnapshot.orphaned_project_ids_to_delete_first("same", "same") == []


def test_a_separate_orphan_is_deleted_first() -> None:
    assert QuotaSnapshot.orphaned_project_ids_to_delete_first("orphan", "current") == ["orphan"]


def test_an_orphan_is_deleted_when_no_current_project_exists() -> None:
    assert QuotaSnapshot.orphaned_project_ids_to_delete_first("orphan", None) == ["orphan"]


def test_a_failed_orphan_deletion_is_warned_and_does_not_stop_the_caller() -> None:
    attempted: list[str] = []

    def failing(project_id: str) -> None:
        attempted.append(project_id)
        raise RuntimeError("delete refused")

    QuotaSnapshot().delete_orphaned_project_before_cleanup("orphan", "current", failing)

    assert attempted == ["orphan"]


def test_no_deletion_is_attempted_when_the_orphan_is_the_current_project() -> None:
    attempted: list[str] = []

    QuotaSnapshot().delete_orphaned_project_before_cleanup("same", "same", attempted.append)

    assert attempted == []
