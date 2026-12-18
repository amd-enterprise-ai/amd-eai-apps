# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""A bundled workload that is absent, incomplete or recipe-less must fail its check by name."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent / "libraries"))

from BundledWorkloads import BundledWorkloads  # noqa: E402

COMPLETE_FILES = [
    {"path": "Chart.yaml", "content": "name: example"},
    {"path": "values.yaml", "content": ""},
    {"path": "templates/deployment.yaml", "content": ""},
]


def chart(name: str = "example", files: list[dict] | None = None, signature: dict | None = None) -> dict:
    return {
        "name": name,
        "files": COMPLETE_FILES if files is None else files,
        "signature": {"image": "example"} if signature is None else signature,
    }


def test_catalog_ids_are_returned_for_every_bundled_workload() -> None:
    catalog = [{"name": "first", "id": "1"}, {"name": "second", "id": "2"}, {"name": "other", "id": "3"}]

    assert BundledWorkloads().chart_ids_for_bundled_workloads(catalog, ["first", "second"]) == {
        "first": "1",
        "second": "2",
    }


def test_every_workload_missing_from_the_catalog_is_named() -> None:
    catalog = [{"name": "first", "id": "1"}]

    with pytest.raises(AssertionError, match="second, third") as error:
        BundledWorkloads().chart_ids_for_bundled_workloads(catalog, ["first", "second", "third"])
    assert "it offers first" in str(error.value)


def test_opening_bundled_workloads_returns_each_full_entry_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    entries = {"1": chart("first"), "2": chart("second")}
    monkeypatch.setattr(BundledWorkloads, "_get_chart", lambda _self, chart_id: entries[chart_id])

    assert BundledWorkloads().open_bundled_workloads({"first": "1", "second": "2"}) == [
        entries["1"],
        entries["2"],
    ]


def test_complete_workload_is_deployable() -> None:
    BundledWorkloads().assert_bundled_workloads_are_deployable([chart()])


@pytest.mark.parametrize(
    ("files", "signature", "problem"),
    [
        ([f for f in COMPLETE_FILES if f["path"] != "Chart.yaml"], None, "missing Chart.yaml"),
        ([f for f in COMPLETE_FILES if f["path"] != "values.yaml"], None, "missing values.yaml"),
        ([f for f in COMPLETE_FILES if not f["path"].startswith("templates/")], None, "no templates"),
        (None, {}, "no deployment signature"),
        (None, {"image": None}, "no deployment signature"),
    ],
)
def test_incomplete_workload_is_reported_by_name(
    files: list[dict] | None, signature: dict | None, problem: str
) -> None:
    with pytest.raises(AssertionError, match=f"broken: {problem}"):
        BundledWorkloads().assert_bundled_workloads_are_deployable(
            [chart(), chart("broken", files=files, signature=signature)]
        )


def test_a_template_named_like_the_folder_is_not_a_template() -> None:
    files = [*COMPLETE_FILES[:2], {"path": "mount/templates-readme.yaml", "content": ""}]

    with pytest.raises(AssertionError, match="no templates"):
        BundledWorkloads().assert_bundled_workloads_are_deployable([chart(files=files)])


def test_model_recipe_satisfies_the_recipe_check() -> None:
    overlays = [{"canonicalName": None}, {"canonicalName": "example-org/example-model"}]

    BundledWorkloads().assert_offers_model_recipes(overlays, "fine-tuning")


@pytest.mark.parametrize("overlays", [[], [{"canonicalName": None}, {}]])
def test_workload_without_model_recipes_fails(overlays: list[dict]) -> None:
    with pytest.raises(AssertionError, match="fine-tuning ships with no model recipes"):
        BundledWorkloads().assert_offers_model_recipes(overlays, "fine-tuning")
