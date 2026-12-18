# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Runs the real "Verify namespace does not exist" keyword against a stubbed kubectl."""

from __future__ import annotations

import pathlib
import shlex
import subprocess
import sys

import pytest

_SPECS = pathlib.Path(__file__).resolve().parent
RESOURCE = _SPECS / "resources" / "kubectl_verification.resource"

NOT_FOUND = 'Error from server (NotFound): namespaces "gone" not found'
GENERIC_NOT_FOUND = "Error from server (NotFound): the server could not find the requested resource"
X509 = "Unable to connect to the server: tls: failed to verify certificate: x509: certificate has expired"


def _run_keyword(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, rc: int, stderr: str
) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    kubectl = bin_dir / "kubectl"
    kubectl.write_text(f"#!/bin/sh\nprintf '%s\\n' {shlex.quote(stderr)} >&2\nexit {rc}\n")
    kubectl.chmod(0o755)
    suite = tmp_path / "check.robot"
    suite.write_text(
        f"*** Settings ***\nResource    {RESOURCE}\n\n*** Test Cases ***\nCheck\n    Verify namespace does not exist    gone\n"
    )
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    return subprocess.run(
        [sys.executable, "-m", "robot", "--outputdir", str(tmp_path / "out"), str(suite)],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        check=False,
    )


def test_not_found_counts_as_deleted(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result = _run_keyword(tmp_path, monkeypatch, 1, NOT_FOUND)
    assert result.returncode == 0, result.stdout + result.stderr


def test_tls_error_does_not_count_as_deleted(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result = _run_keyword(tmp_path, monkeypatch, 1, X509)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Cannot confirm namespace gone is deleted" in result.stdout, result.stdout + result.stderr


def test_generic_not_found_does_not_count_as_deleted(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result = _run_keyword(tmp_path, monkeypatch, 1, GENERIC_NOT_FOUND)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Cannot confirm namespace gone is deleted" in result.stdout, result.stdout + result.stderr


def test_existing_namespace_does_not_count_as_deleted(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result = _run_keyword(tmp_path, monkeypatch, 0, "")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Namespace gone still exists in cluster" in result.stdout, result.stdout + result.stderr
