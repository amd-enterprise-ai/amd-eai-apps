# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Quota-holding E2E tests must own their project so the quota is released at test end.

Raising the GPU quota of the shared per-run project with "Project quota is set to" keeps that
quota allocated until run teardown, so later tests hit "Quota exceeds available cluster
resources". Asserted over the parsed model so a keyword named in documentation cannot satisfy
or trip the check.
"""

from __future__ import annotations

import pathlib
import re
from collections.abc import Iterable

import pytest
from robot.api import get_model, get_resource_model
from robot.parsing.model import blocks as robot_blocks
from robot.parsing.model.statements import KeywordCall

_AIRM = pathlib.Path(__file__).resolve().parent
_AIWB = _AIRM.parent.parent / "aiwb" / "specs"

_SUITES = [
    _AIRM / "airm" / "priority_class_preemption.robot",
    _AIRM / "airm" / "quota_preemption.robot",
    _AIWB / "projects.robot",
]
_FORBIDDEN = "projectquotaissetto"


def _norm(name: str | None) -> str:
    return (name or "").replace(" ", "").replace("_", "").lower()


def _calls(body: Iterable) -> list[KeywordCall]:
    found: list[KeywordCall] = []
    for node in body:
        if isinstance(node, KeywordCall):
            found.append(node)
        for attr in ("body", "orelse", "next"):
            child = getattr(node, attr, None)
            if child is None:
                continue
            found.extend(_calls(child if isinstance(child, list) else [child]))
    return found


@pytest.mark.parametrize("suite", _SUITES, ids=lambda p: p.name)
def test_suite_never_raises_quota_on_the_shared_project(suite: pathlib.Path) -> None:
    offenders = []
    for section in get_model(suite).sections:
        for node in section.body:
            if isinstance(node, robot_blocks.TestCase):
                offenders += [
                    f"{node.name}: {c.keyword}"
                    for c in _calls(node.body)
                    if _norm(c.keyword) in {_FORBIDDEN, "and" + _FORBIDDEN, "given" + _FORBIDDEN}
                ]
    assert not offenders


_HELPERS = [
    (_AIRM / "resources" / "airm_workloads.resource", "A project with guaranteed GPU quota exists"),
    (_AIRM / "airm" / "quota_preemption.robot", "Fill cluster from zero-quota filler project"),
]


@pytest.mark.parametrize(("path", "keyword"), _HELPERS, ids=lambda v: v.name if hasattr(v, "name") else v)
def test_helper_creates_its_own_project(path: pathlib.Path, keyword: str) -> None:
    model = get_resource_model(path) if path.suffix == ".resource" else get_model(path)
    for section in model.sections:
        for node in section.body:
            if isinstance(node, robot_blocks.Keyword) and node.name == keyword:
                names = {_norm(c.keyword) for c in _calls(node.body)}
                assert _FORBIDDEN not in names
                assert any("freshproject" in n and "gpuquota" in n for n in names)
                return
    raise AssertionError(f"{keyword} not found in {path.name}")


_BDD_PREFIX = re.compile(r"^(given|when|then|and|but)")
_RAISERS = {"projectquotaissetto"}


def _strip_bdd(name: str) -> str:
    return _BDD_PREFIX.sub("", name, count=1)


def _keyword_graph(extra: Iterable[pathlib.Path]) -> dict[str, set[str]]:
    """Maps every user keyword in the AIWB and AIRM resources (plus ``extra``) to what it calls."""
    graph: dict[str, set[str]] = {}
    files = [*_AIWB.rglob("*.resource"), *(_AIRM / "resources").rglob("*.resource"), *extra]
    for path in files:
        model = get_resource_model(path) if path.suffix == ".resource" else get_model(path)
        for section in model.sections:
            for node in section.body:
                if isinstance(node, robot_blocks.Keyword):
                    graph.setdefault(_norm(node.name), set()).update(
                        _strip_bdd(_norm(c.keyword)) for c in _calls(node.body)
                    )
    return graph


def _reaches_raiser(start: Iterable[str], graph: dict[str, set[str]]) -> bool:
    seen: set[str] = set()
    stack = [_strip_bdd(n) for n in start]
    while stack:
        name = stack.pop()
        if name in seen:
            continue
        seen.add(name)
        if name in _RAISERS:
            return True
        stack.extend(graph.get(name, ()))
    return False


# Suites that delete the project whose quota they raise at their own teardown, so nothing is
# left holding quota; releasing a deleted project's quota is meaningless.
_OWN_PROJECT_SUITES = {"aim_catalog.robot", "aim_catalog_cleanup.robot"}


def test_every_suite_that_raises_shared_quota_releases_it() -> None:
    """A suite that raises quota on the shared project, directly or through any wrapper keyword,
    must release it at teardown.

    Parsed and traced through the resource keywords: a comment or [Documentation] neither counts
    as a call nor satisfies the release, and a wrapper such as "The project has quota for ..."
    is followed down to the quota setter it calls.
    """
    missing = []
    for suite in sorted(_AIWB.glob("*.robot")):
        if suite.name in _OWN_PROJECT_SUITES:
            continue
        model = get_model(suite)
        graph = _keyword_graph([suite])
        starts = {
            _norm(c.keyword)
            for section in model.sections
            for node in section.body
            if isinstance(node, robot_blocks.TestCase)
            for c in _calls(node.body)
        }
        starts |= {
            _norm(a)
            for section in model.sections
            for node in section.body
            if type(node).__name__ in {"SuiteSetup", "TestSetup"}
            for a in (node.name, *node.args)
        }
        teardown = {
            _norm(a)
            for section in model.sections
            for node in section.body
            if type(node).__name__ == "SuiteTeardown"
            for a in (node.name, *node.args)
        }
        if _reaches_raiser(starts, graph) and "releasequotaheldbysharedprojects" not in teardown:
            missing.append(suite.name)
    assert not missing, missing


def test_the_guard_follows_wrappers_down_to_the_setter() -> None:
    graph = {"outer": {"middle"}, "middle": {"projectquotaissetto"}, "unrelated": {"log"}}
    assert _reaches_raiser(["Given outer".replace(" ", "").lower()], graph)
    assert not _reaches_raiser(["unrelated"], graph)
