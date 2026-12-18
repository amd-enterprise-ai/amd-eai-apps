# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""`Log` must receive its level as the level argument, not as a third positional cell.

Robot's `...` continuation joins **cells**, not prose. A message split across two rows
therefore becomes two positional arguments, and a trailing level lands in `Log`'s third
parameter (`html`), which raises:

    ValueError: Argument 'level' got value '<second row>' that cannot be converted to
    'TRACE', 'DEBUG', 'INFO', 'CONSOLE', 'HTML', 'WARN' or 'ERROR'.

That turns a diagnostic warning into a hard failure at exactly the moment the warning was
meant to fire. It shipped in `Model Supports Chat`, where both new WARN branches raised on
the cluster states they existed to surface.

Nothing else here could catch it. A `--dryrun` resolves keyword names and arity but never
executes a branch body, and a structural guard that pins which keywords are *called* says
nothing about how their arguments bind. So this asserts the binding directly, over the
whole spec tree rather than the two branches that happened to be wrong: the failure mode is
a property of how Robot parses continuations, not of any one keyword.

Kept cheap deliberately — it parses the tree once and checks argument positions, so it
costs nothing to leave running as the suites grow.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest
from robot.api import get_model, get_resource_model
from robot.parsing.model.statements import KeywordCall

SPECS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SPECS_DIR.parents[3]

# Every tree whose Robot files this repository executes.
SEARCH_ROOTS = (
    SPECS_DIR,
    REPO_ROOT / "apps" / "api" / "airm" / "specs",
    REPO_ROOT / "testing",
)

# BuiltIn.Log's signature is Log(message, level=INFO, html=False, console=False, ...).
# A level literal is only ever the SECOND positional argument; anywhere later means the
# message was split and every argument after it has shifted.
_LEVELS = frozenset({"TRACE", "DEBUG", "INFO", "CONSOLE", "HTML", "WARN", "ERROR"})
_LEVEL_ARGUMENT_INDEX = 1


def _robot_files() -> list[Path]:
    found: list[Path] = []
    for root in SEARCH_ROOTS:
        if not root.exists():
            continue
        found.extend(sorted(root.rglob("*.robot")))
        found.extend(sorted(root.rglob("*.resource")))
    return found


def _log_calls(path: Path) -> Iterator[KeywordCall]:
    """Every `Log` invocation in a file, at any nesting depth."""
    model = get_resource_model(str(path)) if path.suffix == ".resource" else get_model(str(path))
    stack = list(model.sections)
    while stack:
        current = stack.pop()
        for child in getattr(current, "body", []) or []:
            stack.append(child)
            if isinstance(child, KeywordCall) and (child.keyword or "").strip().lower() == "log":
                yield child


def test_robot_files_are_discoverable() -> None:
    """A search that finds nothing would make the guard below vacuously green."""
    assert _robot_files(), f"no Robot files under any of {[str(r) for r in SEARCH_ROOTS]}"


@pytest.mark.parametrize("path", _robot_files(), ids=lambda p: str(p.name))
def test_log_level_is_not_pushed_past_its_argument(path: Path) -> None:
    """A level after the second cell means the message was split across continuation rows."""
    misplaced = [
        (call.lineno, index, list(call.args))
        for call in _log_calls(path)
        for index, argument in enumerate(call.args)
        if argument in _LEVELS and index > _LEVEL_ARGUMENT_INDEX
    ]

    assert not misplaced, (
        f"{path}: Log receives a level in position {[m[1] for m in misplaced]} rather than "
        f"{_LEVEL_ARGUMENT_INDEX}, so the message is split across cells and Robot will raise "
        f"'Invalid log level' instead of logging: {misplaced}"
    )
