# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Tests for the shared-project quota release used by suite teardowns."""

from __future__ import annotations

import importlib.util
import pathlib
import sys
from types import SimpleNamespace

_LIB = pathlib.Path(__file__).resolve().parent / "libraries" / "AdoptedProjectCleanup.py"
_SPEC = importlib.util.spec_from_file_location("AdoptedProjectCleanup", _LIB)
assert _SPEC is not None and _SPEC.loader is not None
lib = importlib.util.module_from_spec(_SPEC)
sys.modules.setdefault("AdoptedProjectCleanup", lib)
_SPEC.loader.exec_module(lib)


def _resp(status, description="d", **extra):
    return SimpleNamespace(status_code=status, json=lambda: {"description": description, **extra})


def test_zeroes_quota_keeping_description():
    updates = {}
    failed = lib.release_project_quotas(["a"], lambda _: _resp(200, "keep"), lambda p, d: updates.update({p: d}))
    assert failed == []
    assert updates["a"] == {
        "description": "keep",
        "quota": {"cpuMilliCores": 0, "memoryBytes": 0, "ephemeralStorageBytes": 0, "gpuCount": 0},
    }


def test_gpu_preemption_config_is_preserved():
    updates = {}
    cfg = {"enabled": True, "threshold": 5}
    lib.release_project_quotas(["a"], lambda _: _resp(200, gpuPreemption=cfg), lambda p, d: updates.update({p: d}))
    assert updates["a"]["gpuPreemption"] == cfg


def test_non_404_get_failure_is_reported_and_later_projects_continue():
    updates, warnings = [], []
    codes = {"sick": 500, "ok": 200}
    failed = lib.release_project_quotas(
        ["sick", "ok"], lambda p: _resp(codes[p]), lambda p, d: updates.append(p), warnings.append
    )
    assert failed == ["sick"]
    assert updates == ["ok"]
    assert "500" in warnings[0]


def test_missing_project_is_skipped_without_update():
    updates = []
    assert lib.release_project_quotas(["gone"], lambda _: _resp(404), lambda p, d: updates.append(p)) == []
    assert updates == []


def test_one_failure_does_not_stop_the_others_and_is_reported():
    updates, warnings = [], []

    def update(project_id, _data):
        if project_id == "bad":
            raise RuntimeError("boom")
        updates.append(project_id)

    failed = lib.release_project_quotas(["bad", "ok"], lambda _: _resp(200), update, warnings.append)
    assert failed == ["bad"]
    assert updates == ["ok"]
    assert "bad" in warnings[0]
