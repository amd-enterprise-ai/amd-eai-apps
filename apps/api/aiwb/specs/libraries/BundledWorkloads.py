# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Checks that the workloads a workbench install ships with arrived complete."""

from collections.abc import Iterable, Mapping

from robot.libraries.BuiltIn import BuiltIn

# Without these a catalog entry renders no manifests, so the workload appears in the catalog
# and then fails the moment a user deploys it.
REQUIRED_CHART_FILES = ("Chart.yaml", "values.yaml")
TEMPLATE_PREFIX = "templates/"


class BundledWorkloads:
    ROBOT_LIBRARY_SCOPE = "GLOBAL"

    def chart_ids_for_bundled_workloads(self, catalog: Iterable[Mapping], names: Iterable[str]) -> dict[str, str]:
        """Catalog ids of the named workloads, failing on every one the catalog does not offer."""
        offered: dict[str, str] = {chart["name"]: chart["id"] for chart in catalog}
        wanted = list(names)
        missing = [name for name in wanted if name not in offered]
        if missing:
            raise AssertionError(
                f"The catalog does not offer bundled workloads {', '.join(missing)}; "
                f"it offers {', '.join(sorted(offered)) or 'nothing'}"
            )
        return {name: offered[name] for name in wanted}

    def open_bundled_workloads(self, chart_ids: Mapping[str, str]) -> list[Mapping]:
        """The full catalog entry of each workload, the same entry a deployment is rendered from."""
        return [self._get_chart(chart_id) for chart_id in chart_ids.values()]

    def _get_chart(self, chart_id: str) -> Mapping:
        return BuiltIn().run_keyword("Get chart", chart_id, "expected_status=200").json()

    def assert_bundled_workloads_are_deployable(self, charts: Iterable[Mapping]) -> None:
        """Every chart carries its manifests, its default values and its deployment signature."""
        problems = [f"{chart.get('name')}: {problem}" for chart in charts for problem in _deployability_problems(chart)]
        if problems:
            raise AssertionError("Bundled workloads cannot be deployed as shipped:\n" + "\n".join(problems))

    def assert_offers_model_recipes(self, overlays: Iterable[Mapping], workload: str) -> None:
        """At least one overlay is a recipe for a named model, which is what users start a run from."""
        recipes = [overlay for overlay in overlays if overlay.get("canonicalName")]
        if not recipes:
            raise AssertionError(f"{workload} ships with no model recipes to start from")


def _deployability_problems(chart: Mapping) -> list[str]:
    paths = {file.get("path") for file in chart.get("files") or []}
    problems = [f"missing {required}" for required in REQUIRED_CHART_FILES if required not in paths]
    if not any(isinstance(path, str) and path.startswith(TEMPLATE_PREFIX) for path in paths):
        problems.append("no templates")
    # The API always returns the signature's typed fields, so an empty one arrives as nulls.
    if not any((chart.get("signature") or {}).values()):
        problems.append("no deployment signature")
    return problems
