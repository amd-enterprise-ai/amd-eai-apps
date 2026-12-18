# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

import importlib.util
import json
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

_script = Path(__file__).resolve().parents[2] / "scripts" / "generate_blueprint_catalog.py"
_spec = importlib.util.spec_from_file_location("generate_blueprint_catalog", _script)
assert _spec is not None and _spec.loader is not None
generate_blueprint_catalog = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(generate_blueprint_catalog)


@pytest.fixture
def chart_source(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    source = {
        "Chart.yaml": {
            "name": "example-chart",
            "version": "1.2.3",
            "annotations": {"com.amd.aim.title": "Example", "com.amd.aim.description.short": "An example blueprint"},
        },
        "values.yaml": {"components": [{"model": {"platformDefaults": {"radeon": {}, "instinct": {}, "other": {}}}}]},
    }
    monkeypatch.setattr(generate_blueprint_catalog, "_read_yaml", lambda path: deepcopy(source[path.rsplit("/", 1)[1]]))
    return source


def test_generator_discovers_nested_supported_platforms(chart_source: dict[str, Any]) -> None:
    entry = generate_blueprint_catalog._build("example")
    assert entry is not None
    assert entry["platforms"] == ["instinct", "radeon"]
    assert entry["name"] == "Example"
    assert entry["description"] == "An example blueprint"
    assert entry["chart"] == {
        "repository": f"{generate_blueprint_catalog.CHART_REPOSITORY}/example-chart",
        "version": "1.2.3",
    }
    assert entry["docs_url"].endswith("/example/README.html")


def test_generator_uses_default_platform_when_none_are_declared(chart_source: dict[str, Any]) -> None:
    chart_source["values.yaml"] = {}
    entry = generate_blueprint_catalog._build("example")
    assert entry is not None
    assert entry["platforms"] == ["instinct"]


def test_generator_skips_a_chart_without_a_title(chart_source: dict[str, Any], capsys: pytest.CaptureFixture) -> None:
    chart_source["Chart.yaml"]["annotations"].pop("com.amd.aim.title")
    assert generate_blueprint_catalog._build("example") is None
    assert "Skipping example" in capsys.readouterr().err


@pytest.mark.parametrize("field", ["name", "version", "description"])
def test_generator_rejects_incomplete_metadata(chart_source: dict[str, Any], field: str) -> None:
    if field == "description":
        chart_source["Chart.yaml"]["annotations"].pop("com.amd.aim.description.short")
    else:
        chart_source["Chart.yaml"].pop(field)
    with pytest.raises(ValueError, match="Incomplete chart metadata"):
        generate_blueprint_catalog._build("example")


def test_generator_writes_only_supported_catalog_entries(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    output = tmp_path / "catalog.json"
    seen: list[str] = []

    def build(blueprint_id: str) -> dict | None:
        seen.append(blueprint_id)
        return {"id": blueprint_id, "name": "Café"} if blueprint_id == "example" else None

    monkeypatch.setattr(
        generate_blueprint_catalog,
        "_list_blueprint_ids",
        lambda: ["med-assist", "example", "untitled", "telecom-assistant", "fintech-onboarding"],
    )
    monkeypatch.setattr(generate_blueprint_catalog, "_build", build)
    monkeypatch.setattr(generate_blueprint_catalog, "OUTPUT", output)
    generate_blueprint_catalog.main()
    assert set(seen) == {"example", "untitled"}
    assert json.loads(output.read_text()) == [{"id": "example", "name": "Café"}]
    assert "Café" in output.read_text()
