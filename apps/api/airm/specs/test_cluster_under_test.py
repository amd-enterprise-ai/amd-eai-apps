# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Cluster selection must not depend on list order, and no spec may index the cluster list."""

from __future__ import annotations

import importlib.util
import pathlib
import re
import sys

import pytest

_SPECS = pathlib.Path(__file__).resolve().parent
_SPEC = importlib.util.spec_from_file_location("ClusterUnderTest", _SPECS / "libraries" / "ClusterUnderTest.py")
assert _SPEC is not None and _SPEC.loader is not None
lib = importlib.util.module_from_spec(_SPEC)
sys.modules.setdefault("ClusterUnderTest", lib)
_SPEC.loader.exec_module(lib)

REAL = {"id": "r", "name": "demo-cluster"}
SIM = {"id": "s", "name": "e2e-ta-quota-race-abcdwxyz"}


def test_ignores_simulated_clusters_even_when_listed_first():
    assert lib.select_cluster_under_test([SIM, REAL]) == REAL


def test_name_and_id_override_the_default():
    other = {"id": "o", "name": "other"}
    assert lib.select_cluster_under_test([REAL, other], cluster_name="other") == other
    assert lib.select_cluster_under_test([REAL, other], cluster_id="r") == REAL


@pytest.mark.parametrize(
    "clusters, kwargs",
    [
        ([REAL, {"id": "o", "name": "other"}], {}),
        ([SIM], {}),
        ([REAL], {"cluster_name": "missing"}),
    ],
)
def test_ambiguous_or_missing_choice_fails_loudly(clusters, kwargs):
    with pytest.raises(AssertionError, match="Cannot pick the cluster under test"):
        lib.select_cluster_under_test(clusters, **kwargs)


def test_unnamed_clusters_are_never_the_cluster_under_test():
    unnamed = {"id": "u", "name": None}
    assert lib.select_cluster_under_test([unnamed, REAL]) == REAL
    with pytest.raises(AssertionError, match="Cannot pick the cluster under test"):
        lib.select_cluster_under_test([unnamed, SIM])


def test_simulated_cluster_names_carry_the_marker():
    name = lib.simulated_cluster_name("e2e-ta-", "abcdwxyz")
    assert name == SIM["name"]
    assert lib.SIMULATED_MARKER in name


def test_only_the_selector_consumes_the_cluster_list():
    """Every `Get clusters` call must live in the keyword that routes through the selector."""
    selector = _SPECS / "resources" / "airm_clusters.resource"
    offenders = []
    for path in [*_SPECS.rglob("*.robot"), *_SPECS.rglob("*.resource")]:
        if path.name == "clusters.resource" and path.parent.name == "api":
            continue
        for number, line in enumerate(path.read_text().splitlines(), 1):
            if re.search(r"^\s+(\$\{\w+\}=\s+)?Get clusters\b", line) and path != selector:
                offenders.append(f"{path.relative_to(_SPECS)}:{number}")
    assert not offenders, offenders
    body = selector.read_text()
    assert body.count("Get clusters") == 1 and "Select Cluster Under Test" in body
    assert not re.search(r"\$\{clusters\[\d+\]\}", body)
