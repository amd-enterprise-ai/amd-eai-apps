#!/usr/bin/env python3
# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT
"""Generate a merged CycloneDX SBOM for AMD AI Workbench.

Runs cdxgen against each Python subproject, the Node.js UI workspace and every
tracked Go module, adds the npm package versions cdxgen misses from `pnpm licenses list`,
then merges all components into a single sbom.json at the repo root.

Usage:
    python3 scripts/generate-sbom.py
    # or from any directory:
    python3 /path/to/core/scripts/generate-sbom.py
"""

import datetime
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from urllib.parse import quote

from _oss_shared import discover_go_subprojects, git_env, pnpm_packages

REPO_ROOT = Path(__file__).parent.parent.resolve()

# Enumerated rather than discovered, unlike the Go modules. `git ls-files '*/pyproject.toml'` finds
# twice this many projects, but the other four are Robot Framework spec environments and test
# tooling — none of them ship, so none of their dependencies belong in a legal disclosure. This
# list is therefore a curated shipped-set and has to be extended by hand when a new shipped Python
# service lands.
PYTHON_SUBPROJECTS = [
    REPO_ROOT / "apps/api/aiwb",
    REPO_ROOT / "apps/api/airm",
    REPO_ROOT / "apps/api/api_common",
    REPO_ROOT / "apps/api/workloads_manager",
]

NODE_WORKSPACE = REPO_ROOT / "apps/ui"

# Packages that are part of this repo — exclude from the SBOM.
FIRST_PARTY = {
    "aiwb-api", "airm-api", "api-common", "api_common",
    "workloads-manager", "workloads_manager", "aiwb_api", "airm_api",
    "amdenterpriseai-ui", "aiwb-ui", "airm-ui",
    "@amdenterpriseai/assets", "@amdenterpriseai/components",
    "@amdenterpriseai/hooks", "@amdenterpriseai/layouts",
    "@amdenterpriseai/types", "@amdenterpriseai/utils",
    "@amdenterpriseai/tailwind-config",
}

FIRST_PARTY_PREFIXES = ("github.com/silogen",)

MANUAL_COMPONENTS: list[dict] = []

SPEC_VERSION = "1.7"
OUTPUT_FILE = REPO_ROOT / "sbom.json"


CDXGEN_VERSION = "12.4.1"


def require_cdxgen() -> str:
    path = shutil.which("cdxgen") or shutil.which("npx")
    if path is None:
        sys.exit("cdxgen (or npx) not found. Install Node.js and run: pnpm add -g @cyclonedx/cdxgen")
    return path


def run_cdxgen(cdxgen: str, project_dir: Path, project_type: str, tmp_out: Path) -> dict:
    cmd = (
        [cdxgen, f"@cyclonedx/cdxgen@{CDXGEN_VERSION}"] if Path(cdxgen).stem in {"npx", "npx.cmd"} else [cdxgen]
    ) + [
        "--type", project_type,
        "--output", str(tmp_out),
        "--spec-version", SPEC_VERSION,
        "--no-recurse",
        "--fail-on-error",
    ]
    print(f"  Running cdxgen ({project_type}) in {project_dir.relative_to(REPO_ROOT)} ...", flush=True)
    result = subprocess.run(cmd, cwd=project_dir, capture_output=True, text=True)
    if result.returncode != 0:
        sys.exit(
            f"cdxgen failed for {project_dir.relative_to(REPO_ROOT)} "
            f"(exit {result.returncode}):\n{result.stderr[-500:]}"
        )
    if not tmp_out.exists():
        sys.exit(f"cdxgen produced no output for {project_dir.relative_to(REPO_ROOT)}")
    return json.loads(tmp_out.read_text())


def cdxgen_license_ids(sboms: list[dict]) -> set[str]:
    """Every `license.id` in the given cdxgen output, all of which cdxgen checked against the SPDX list."""
    return {
        entry["license"]["id"]
        for sbom in sboms
        for comp in sbom.get("components", [])
        for entry in comp.get("licenses", [])
        if "id" in entry.get("license", {})
    }


def is_spdx_expression(license_: str, spdx_ids: set[str]) -> bool:
    """Whether `license_` is a well-formed SPDX expression: ids in `spdx_ids`, joined by AND/OR.

    WITH is not accepted: there is no list to check an exception id against, and no package pnpm
    lists uses it.
    """
    expect_operand, depth = True, 0
    for token in re.findall(r"[()]|[^\s()]+", license_):
        if expect_operand and token == "(":
            depth += 1
        elif expect_operand and token in spdx_ids:
            expect_operand = False
        elif not expect_operand and token == ")" and depth:
            depth -= 1
        elif not expect_operand and token in ("AND", "OR"):
            expect_operand = True
        else:
            return False
    return not expect_operand and depth == 0


def pnpm_component(package: dict, spdx_ids: set[str]) -> dict:
    """A CycloneDX component for one entry of `pnpm_packages`, with the purl cdxgen would give it.

    CycloneDX only accepts an SPDX id in `license.id`, and a package.json license can be anything
    (`SEE LICENSE IN …`, `Apache 2.0`). The generator has no SPDX list of its own, so a single
    license is written as an id, and an AND/OR expression as an expression, only if cdxgen already
    used each of its license ids elsewhere in this SBOM. Anything else is a free-text `license.name`.
    """
    purl = f"pkg:npm/{quote(package['name'], safe='/')}@{quote(package['version'], safe='')}"
    group, _, name = package["name"].rpartition("/")
    component = {
        "group": group,
        "name": name,
        "version": package["version"],
        "description": package.get("description", ""),
        "purl": purl,
        "type": "library",
        # cdxgen percent-encodes the scope's `@` in the purl but not in the bom-ref.
        "bom-ref": f"pkg:npm/{package['name']}@{quote(package['version'], safe='')}",
        "properties": [{"name": "SrcFile", "value": "pnpm-lock.yaml"}],
    }
    license_ = package.get("license") or "Unknown"
    if is_spdx_expression(license_, spdx_ids):
        # Parsed, so stripping the parentheses off a single id cannot hide a malformed one.
        single_id = license_.strip("() ")
        component["licenses"] = (
            [{"license": {"id": single_id}}] if single_id in spdx_ids else [{"expression": license_}]
        )
    elif license_ != "Unknown":
        component["licenses"] = [{"license": {"name": license_}}]
    return component


def collect_components(sbom: dict, seen_purls: set[str]) -> list[dict]:
    collected = []
    for comp in sbom.get("components", []):
        name = comp.get("name", "")
        purl = comp.get("purl", "")
        # cdxgen splits an npm scope into `group`, so `@amdenterpriseai/utils` arrives as name `utils`.
        if (f"{comp['group']}/{name}" if comp.get("group") else name) in FIRST_PARTY:
            continue
        if any(name.startswith(p) for p in FIRST_PARTY_PREFIXES):
            continue
        dedup_key = purl if purl else f"{name}@{comp.get('version', '')}"
        if dedup_key in seen_purls:
            continue
        seen_purls.add(dedup_key)
        collected.append(comp)
    return collected


def merge(sboms: list[dict]) -> dict:
    seen_purls: set[str] = set()
    all_components: list[dict] = []

    for sbom in sboms:
        all_components.extend(collect_components(sbom, seen_purls))

    for comp in MANUAL_COMPONENTS:
        purl = str(comp.get("purl", comp["name"]))
        if purl not in seen_purls:
            seen_purls.add(purl)
            all_components.append(comp)

    all_components.sort(key=lambda c: c.get("name", "").lower())

    # Derive a deterministic UUID from the component list so the serialNumber
    # is stable across regenerations with identical dependencies.
    components_digest = hashlib.sha256(
        json.dumps(all_components, sort_keys=True).encode()
    ).digest()
    serial = f"urn:uuid:{uuid.UUID(bytes=components_digest[:16], version=5)}"

    # A commit date rather than the wall clock keeps the timestamp reproducible in CI, but it still
    # moves with every unrelated commit. Keeping the committed timestamp while the components are
    # unchanged means a regeneration only differs from sbom.json when a dependency did.
    timestamp = committed_timestamp(serial, OUTPUT_FILE)
    if timestamp is None:
        git_date = subprocess.run(
            ["git", "log", "-1", "--format=%cI"],
            cwd=REPO_ROOT, env=git_env(), capture_output=True, text=True,
        )
        timestamp = git_date.stdout.strip() or datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    return {
        "bomFormat": "CycloneDX",
        "specVersion": SPEC_VERSION,
        "serialNumber": serial,
        "version": 1,
        "metadata": {
            "timestamp": timestamp,
            "tools": [{"vendor": "OWASP", "name": "cdxgen"}],
            "component": {
                "type": "application",
                "name": "AMD AI Workbench",
                "version": "0.1.0",
                "copyright": "Copyright (c) 2025 Advanced Micro Devices, Inc.",
                "licenses": [{"license": {"id": "MIT"}}],
            },
        },
        "components": all_components,
    }


def committed_timestamp(serial: str, sbom_path: Path) -> str | None:
    """The timestamp of the SBOM at `sbom_path`, if it lists the components `serial` identifies."""
    try:
        sbom = json.loads(sbom_path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(sbom, dict) or sbom.get("serialNumber") != serial:
        return None
    return sbom.get("metadata", {}).get("timestamp")


def main() -> None:
    cdxgen = require_cdxgen()
    sboms: list[dict] = []

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)

        print("Generating Python SBOMs ...")
        for i, project_dir in enumerate(PYTHON_SUBPROJECTS):
            out = tmp_path / f"python-{i}.json"
            sbom = run_cdxgen(cdxgen, project_dir, "python", out)
            if sbom:
                sboms.append(sbom)

        print("Generating Node.js SBOM ...")
        out = tmp_path / "nodejs.json"
        sbom = run_cdxgen(cdxgen, NODE_WORKSPACE, "npm", out)
        if sbom:
            sboms.append(sbom)
        # cdxgen sees only the hoisted version of each package. Merged after its scan, so the
        # dedup in collect_components keeps cdxgen's richer entry wherever both report a version.
        spdx_ids = cdxgen_license_ids(sboms)
        sboms.append({"components": [pnpm_component(p, spdx_ids) for p in pnpm_packages(NODE_WORKSPACE)]})

        print("Generating Go SBOMs ...")
        # The `if not sboms` check below is already satisfied by the Python and Node results, so an
        # empty Go set would otherwise produce an SBOM that is quietly missing every Go component.
        go_projects = discover_go_subprojects(REPO_ROOT)
        if not go_projects:
            sys.exit("No tracked Go modules found — refusing to write an SBOM without them.")
        for i, project_dir in enumerate(go_projects):
            out = tmp_path / f"go-{i}.json"
            sbom = run_cdxgen(cdxgen, project_dir, "go", out)
            if sbom:
                sboms.append(sbom)

    if not sboms:
        sys.exit("No SBOMs generated — aborting.")

    print("Merging ...")
    merged = merge(sboms)
    OUTPUT_FILE.write_text(json.dumps(merged, indent=2) + "\n")

    print(f"Written {len(merged['components'])} components → {OUTPUT_FILE.relative_to(REPO_ROOT)}")


if __name__ == "__main__":
    main()
