#!/usr/bin/env python3
# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT
"""Go module and pnpm package discovery shared by the two OSS compliance generators.

The SBOM and the third-party notices have to describe the same set of modules. Held in one place
rather than copied into both generators, because two copies that drift produce exactly the defect
these generators exist to avoid: one legal disclosure listing a service the other one omits.

Importable with a plain `import _oss_shared` from either generator regardless of the working
directory, because Python puts the directory of the script being run at the front of sys.path.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

# A go.mod under either of these is not part of any build the Go toolchain performs, so it is not a
# module this repository ships.
GO_EXCLUDED_DIRS = frozenset({"vendor", "testdata"})

# Variables through which the environment can name a repository. Git honours them ahead of the
# working directory, so any query meant to be about a particular tree has to unset them first.
GIT_LOCATION_ENV = frozenset({"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"})


def git_env() -> dict[str, str]:
    """The ambient environment with any repository location removed from it."""
    return {k: v for k, v in os.environ.items() if k not in GIT_LOCATION_ENV}


def discover_go_subprojects(repo_root: Path) -> list[Path]:
    """Every tracked Go module directory, sorted.

    Discovered rather than listed because a service whose dependencies are missing from the
    disclosures is a licensing defect that nothing else in the pipeline notices. Enumerated through
    git rather than a filesystem walk so an untracked scratch checkout sitting in the tree can never
    contribute dependencies to a legal disclosure.

    GIT_DIR and friends are dropped because they outrank `cwd`: inherited from a git hook or a
    wrapper script, they would silently point the query at a different repository than the one
    being described.
    """
    result = subprocess.run(
        ["git", "ls-files", "--", "*/go.mod", "go.mod"],
        cwd=repo_root, env=git_env(), capture_output=True, text=True, check=True,
    )
    return sorted(
        repo_root / parent
        for line in result.stdout.splitlines()
        if GO_EXCLUDED_DIRS.isdisjoint((parent := PurePosixPath(line).parent).parts)
    )


def _own_metadata(path: str) -> dict[str, str]:
    """The description and author of the version installed at `path`, empty if its manifest is unreadable.

    pnpm reports one description and author per name and license, taken from the newest version, so
    without this every older version would carry the newest one's.
    """
    try:
        manifest = json.loads((Path(path) / "package.json").read_text())
    except (OSError, ValueError):
        manifest = None
    if not isinstance(manifest, dict):
        return {"description": "", "author": ""}
    author = manifest.get("author") or ""
    if isinstance(author, dict):
        author = author.get("name") or ""
    if not isinstance(author, str):
        author = ""
    # pnpm reports `Name <email> (url)` as the name alone, so match it.
    return {"description": manifest.get("description") or "", "author": re.split(r"\s*[<(]", author)[0].strip()}


def pnpm_packages(workspace: Path) -> list[dict]:
    """Every installed third-party package version in a pnpm workspace, one dict per name and version.

    cdxgen and license-checker walk the hoisted node_modules tree, which holds one version of each
    name. Any other version the lockfile resolves lives only under node_modules/.pnpm, so this is
    what puts those versions into the SBOM, and lets the notices name the highest version of each
    package. Workspace packages are not included.
    """
    try:
        result = subprocess.run(
            ["pnpm", "licenses", "list", "--json", "--long"],
            cwd=workspace, capture_output=True, text=True,
        )
    except FileNotFoundError as error:
        # Raised for a missing workspace as well as a missing pnpm, so the error says which.
        sys.exit(f"Could not run pnpm in {workspace}: {error}. Install pnpm and run `pnpm i` in the workspace.")
    if result.returncode != 0:
        sys.exit(f"pnpm licenses list failed in {workspace}:\n{result.stderr[-500:]}")
    try:
        listed = [(entry, entry["name"], entry["versions"], entry["paths"])
                  for entries in json.loads(result.stdout).values() for entry in entries]
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        sys.exit(f"pnpm licenses list in {workspace} printed output this script cannot read ({error!r}):\n"
                 f"{result.stdout[:500]}")
    if not listed:
        # Every real workspace has third-party packages, so an empty listing means pnpm saw no install.
        sys.exit(f"pnpm licenses list found no packages in {workspace}. Run `pnpm i` in the workspace.")
    packages: list[dict] = []
    for entry, name, versions, paths in listed:
        # Pairing them up short would silently drop a version from both disclosures.
        if len(versions) != len(paths):
            sys.exit(
                f"pnpm listed {len(versions)} versions but {len(paths)} paths for {name}, "
                f"so they cannot be paired: {versions} {paths}"
            )
        packages.extend(
            {**entry, **_own_metadata(path), "version": version, "path": path}
            for version, path in zip(versions, paths)
        )
    return packages
