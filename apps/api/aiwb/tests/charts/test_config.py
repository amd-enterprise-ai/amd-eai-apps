# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

from app.charts import config
from workloads_manager.core.repository import read_pins


def test_default_chart_names_are_the_charts_the_workloads_manager_bundles() -> None:
    """The API finds bundled charts by these names, so a default naming any other chart breaks that feature."""
    defaults = {
        config.FINETUNING_CHART_NAME,
        config.VSCODE_CHART_NAME,
        config.JUPYTERLAB_CHART_NAME,
        config.COMFYUI_CHART_NAME,
        config.MLFLOW_CHART_NAME,
    }

    assert defaults == set(read_pins())
