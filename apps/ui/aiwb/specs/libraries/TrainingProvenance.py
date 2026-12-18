# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

import json
from decimal import Decimal

# The labels the details views show beside each recorded training setting.
_SETTING_LABELS = {
    "epochs": "Number of epochs",
    "learningRate": "Learning rate multiplier",
    "batchSize": "Batch size",
}
_LORA_SETTING_LABELS = {
    "rank": "LoRA rank",
    "alpha": "LoRA alpha",
    "dropout": "LoRA dropout",
}


def _shown(value: float | str) -> str:
    # The UI prints numbers the way JavaScript does: 1.0 as "1", 1e-05 as "0.00001".
    if isinstance(value, float):
        return format(Decimal(repr(value)).normalize(), "f")
    return str(value)


def _recorded(source: dict, key: str) -> float | str:
    if key not in source:
        raise AssertionError(f"The planted training data has no '{key}' to look for in the details: {source}")
    return source[key]


def _missing(details: str, expected: list[str]) -> list[str]:
    return [text for text in expected if text not in details]


class TrainingProvenance:
    """Keyword library for reading training provenance out of a details view's text."""

    @staticmethod
    def details_should_show_training_settings(details: str, hyperparameters_json: str) -> None:
        """Assert the details show every recorded training setting beside its label.

        The settings are given as the JSON the platform records them as.
        """
        settings = json.loads(hyperparameters_json)
        expected = ["Training hyperparameters"]
        expected += [f"{label}: {_shown(_recorded(settings, key))}" for key, label in _SETTING_LABELS.items()]
        lora = settings.get("lora") or {}
        expected += [f"{label}: {_shown(_recorded(lora, key))}" for key, label in _LORA_SETTING_LABELS.items()]
        missing = _missing(details, expected)
        if missing:
            raise AssertionError(f"The details do not show the training settings {missing}:\n{details}")

    @staticmethod
    def details_should_show_training_datasets(details: str, datasets_json: str) -> None:
        """Assert the details name every dataset the training used, with its id.

        The datasets are given as the JSON the platform records them as.
        """
        datasets = json.loads(datasets_json)
        expected = ["Training datasets"]
        expected += [f"{_recorded(d, 'name')} ({_recorded(d, 'id')})" for d in datasets]
        missing = _missing(details, expected)
        if missing:
            raise AssertionError(f"The details do not show the training datasets {missing}:\n{details}")
