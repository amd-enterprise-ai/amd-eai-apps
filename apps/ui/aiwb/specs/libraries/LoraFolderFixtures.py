# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Builds local LoRA folders for the onboarding UI's folder picker to select.

The `webkitdirectory` input reports each file as `<folder name>/<file>`, so every fixture is a
uniquely named folder of its own, the same shape as a real adapter export. Each sits under its
own temporary root so concurrent runs never share files and cleanup is one removal. Weights
are placeholder bytes: the onboarding flow never inspects their content, only their
presence, size, and the small metadata files beside them.
"""

import json
import secrets
import shutil
import tempfile
from pathlib import Path

import yaml
from robot.api.deco import keyword


def _unique_suffix() -> str:
    return secrets.token_hex(4)


def _write_adapter_config(
    folder: Path, rank: int, alpha: int, dropout: float, base_model_name_or_path: str | None
) -> None:
    config: dict[str, int | float | str] = {"r": rank, "lora_alpha": alpha, "lora_dropout": dropout}
    if base_model_name_or_path is not None:
        config["base_model_name_or_path"] = base_model_name_or_path
    (folder / "adapter_config.json").write_text(json.dumps(config))


def _write_weights(folder: Path, size_bytes: int) -> None:
    path = folder / "adapter_model.safetensors"
    # A sparse file of the requested size is enough: the manager only reads byte ranges to
    # PUT them and never validates tensor content, so its bytes do not need to be real weights.
    with path.open("wb") as handle:
        if size_bytes > 0:
            handle.seek(size_bytes - 1)
            handle.write(b"\0")


class LoraFolderFixtures:
    """Keyword library for building and discarding local LoRA folder fixtures."""

    ROBOT_LIBRARY_SCOPE = "GLOBAL"

    def __init__(self) -> None:
        self._created_dirs: list[Path] = []

    def _new_folder(self, name_prefix: str) -> Path:
        root = Path(tempfile.mkdtemp(prefix="lora-fixture-"))
        self._created_dirs.append(root)
        folder = root / f"{name_prefix}-{_unique_suffix()}"
        folder.mkdir()
        return folder

    @keyword("Create LoRA folder described by a manifest")
    def create_lora_folder_with_manifest(
        self,
        model_id: str,
        compatible_with: list[str],
        rank: int = 16,
        alpha: int = 32,
        dropout: float = 0.1,
        display_name: str | None = None,
        description: str | None = None,
        batch_size: int | None = None,
        epochs: int | None = None,
        learning_rate: float | None = None,
    ) -> str:
        """Builds a folder whose `adapter-manifest.yaml` fully describes the adapter.

        Mirrors what AIWB writes beside an adapter's own weights, so the modal reads the
        manifest path rather than falling back to the bare PEFT config. Giving any training
        setting adds the `hyperparameters` block an exported adapter carries, written the way the
        exporter writes it: the settings left unset stay as nulls rather than being dropped.
        """
        folder = self._new_folder("manifest")
        _write_adapter_config(folder, rank, alpha, dropout, base_model_name_or_path=None)
        _write_weights(folder, 1024)
        manifest = {
            "modelId": model_id,
            "compatibleWith": compatible_with,
            "rank": rank,
        }
        if display_name is not None:
            manifest["displayName"] = display_name
        if description is not None:
            manifest["description"] = description
        if any(setting is not None for setting in (batch_size, epochs, learning_rate)):
            manifest["hyperparameters"] = {
                "batchSize": batch_size,
                "epochs": epochs,
                "learningRate": learning_rate,
                "lora": {"rank": rank, "alpha": alpha, "dropout": dropout},
            }
        (folder / "adapter-manifest.yaml").write_text(yaml.safe_dump(manifest))
        return str(folder)

    @keyword("Create LoRA folder described only by its PEFT configuration")
    def create_lora_folder_without_manifest(
        self,
        base_model_name_or_path: str,
        rank: int = 16,
        alpha: int = 32,
        dropout: float = 0.1,
        size_bytes: int = 1024,
    ) -> str:
        """Builds a folder with weights and a PEFT config, but no manifest.

        The modal falls back to prefilling rank and base model from `adapter_config.json`,
        the path a folder round-tripped from an external trainer takes.
        """
        folder = self._new_folder("peft")
        _write_adapter_config(folder, rank, alpha, dropout, base_model_name_or_path)
        _write_weights(folder, size_bytes)
        return str(folder)

    @keyword("Create LoRA folder missing its weights")
    def create_incomplete_lora_folder(self, base_model_name_or_path: str = "example-org/placeholder") -> str:
        """Builds a folder with a PEFT config but no `adapter_model.safetensors`.

        Local validation rejects this before any request is made.
        """
        folder = self._new_folder("incomplete")
        _write_adapter_config(folder, rank=16, alpha=32, dropout=0.1, base_model_name_or_path=base_model_name_or_path)
        return str(folder)

    @keyword("Remove LoRA folder fixtures")
    def remove_lora_folder_fixtures(self) -> None:
        """Deletes every temporary directory created by this library in the current run."""
        while self._created_dirs:
            shutil.rmtree(self._created_dirs.pop(), ignore_errors=True)
