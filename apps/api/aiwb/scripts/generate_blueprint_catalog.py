# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Generate the blueprint catalog from the public solution-blueprints repository.

Usage: uv run python scripts/generate_blueprint_catalog.py  (from apps/api/aiwb)

Reads each blueprint's Chart.yaml and values.yaml on the repository's main branch and
writes app/blueprints/catalog.json. Set GITHUB_TOKEN to avoid anonymous API rate limits.
"""

import json
import os
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import yaml

OWNER = "amd-enterprise-ai"
REPOSITORY = "solution-blueprints"
ROOT = "solution-blueprints"
CHART_REPOSITORY = "oci://registry-1.docker.io/amdenterpriseai"
SUPPORTED_PLATFORMS = ("instinct", "radeon")
OUTPUT = Path(__file__).resolve().parents[1] / "app" / "blueprints" / "catalog.json"

# The deployer renders a chart with fixed values, applies only namespaced resources and
# routes a single hostname. These blueprints cannot be installed under those constraints.
EXCLUDED = {
    # Needs LiveKit/STUNner values and CRDs, and renders a second HTTPRoute.
    "med-assist",
    # Renders cluster-scoped RBAC and a STUNner operator.
    "telecom-assistant",
    # Mounts GPU devices through hostPath instead of requesting them through the device plugin.
    "fintech-onboarding",
}


def _fetch(url: str, headers: dict[str, str] | None = None) -> bytes:
    request = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read()


def _list_blueprint_ids() -> list[str]:
    headers = {"Accept": "application/vnd.github+json"}
    if token := os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {token}"
    url = f"https://api.github.com/repos/{OWNER}/{REPOSITORY}/contents/{ROOT}?ref=main"
    entries = json.loads(_fetch(url, headers))
    return sorted(entry["name"] for entry in entries if entry["type"] == "dir")


def _read_yaml(path: str) -> Any:
    return yaml.safe_load(_fetch(f"https://raw.githubusercontent.com/{OWNER}/{REPOSITORY}/main/{path}"))


def _find_platforms(value: Any, found: set[str]) -> set[str]:
    if isinstance(value, list):
        for item in value:
            _find_platforms(item, found)
    elif isinstance(value, dict):
        for key, child in value.items():
            if key == "platformDefaults" and isinstance(child, dict):
                found.update(child)
            _find_platforms(child, found)
    return found


def _build(blueprint_id: str) -> dict[str, Any] | None:
    chart = _read_yaml(f"{ROOT}/{blueprint_id}/Chart.yaml")
    values = _read_yaml(f"{ROOT}/{blueprint_id}/values.yaml")
    annotations = chart.get("annotations") or {}
    name = annotations.get("com.amd.aim.title")
    description = annotations.get("com.amd.aim.description.short")
    if not name:
        print(f"Skipping {blueprint_id}: missing com.amd.aim.title", file=sys.stderr)
        return None
    if not description or not chart.get("name") or not chart.get("version"):
        raise ValueError(f"Incomplete chart metadata for {blueprint_id}")

    found = _find_platforms(values, set())
    platforms = [platform for platform in SUPPORTED_PLATFORMS if platform in found]
    return {
        "id": blueprint_id,
        "name": name,
        "description": description,
        "chart": {
            "repository": f"{CHART_REPOSITORY}/{chart['name']}",
            "version": str(chart["version"]),
        },
        "docs_url": f"https://enterprise-ai.docs.amd.com/en/latest/solution-blueprints/{blueprint_id}/README.html",
        "platforms": platforms or ["instinct"],
    }


def main() -> None:
    ids = [blueprint_id for blueprint_id in _list_blueprint_ids() if blueprint_id not in EXCLUDED]
    with ThreadPoolExecutor(max_workers=8) as pool:
        catalog = [entry for entry in pool.map(_build, ids) if entry is not None]
    OUTPUT.write_text(json.dumps(catalog, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote {len(catalog)} blueprints to {OUTPUT}")


if __name__ == "__main__":
    main()
