# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Unit tests for the adapter recovery manifest read/write."""

from unittest.mock import MagicMock

import pytest
import yaml
from minio.error import S3Error

from api_common.exceptions import ExternalServiceError, ForbiddenException
from app.artifacts.manifest import (
    AdapterManifest,
    TrainingDatasetRef,
    read_adapter_manifest,
    write_adapter_manifest,
)
from app.minio import MinioClient
from app.models.schemas import FinetuningHyperparameters

_BUCKET = "default-bucket"
_KEY = "test-namespace/adapters/my-adapter/adapter-manifest.yaml"


def _s3_error(code: str) -> S3Error:
    """Build the S3Error minio-py would raise for the given error code."""
    return S3Error(
        code=code,
        message=code,
        resource=f"/{_BUCKET}/{_KEY}",
        request_id="request123",
        host_id="host123",
        response=MagicMock(status=404 if code == "NoSuchKey" else 503),
    )


def _make_minio_client() -> MagicMock:
    return MagicMock(spec=MinioClient)


@pytest.mark.asyncio
async def test_read_returns_none_when_object_missing() -> None:
    """A genuine not-found is the common case and yields None so the caller can write one."""
    minio_client = _make_minio_client()
    minio_client.download_object.side_effect = _s3_error("NoSuchKey")

    assert await read_adapter_manifest(minio_client, _BUCKET, _KEY) is None


@pytest.mark.asyncio
async def test_read_raises_on_malformed_yaml() -> None:
    """Corrupt YAML is distinct from a missing file and surfaces as a storage error."""
    minio_client = _make_minio_client()
    minio_client.download_object.return_value = b"modelId: [unterminated"

    with pytest.raises(ExternalServiceError):
        await read_adapter_manifest(minio_client, _BUCKET, _KEY)


@pytest.mark.asyncio
async def test_read_raises_when_body_is_not_a_mapping() -> None:
    """A YAML document that parses to a non-mapping cannot be a manifest."""
    minio_client = _make_minio_client()
    minio_client.download_object.return_value = b"- just\n- a\n- list\n"

    with pytest.raises(ExternalServiceError):
        await read_adapter_manifest(minio_client, _BUCKET, _KEY)


@pytest.mark.asyncio
async def test_read_raises_when_body_fails_validation() -> None:
    """A well-formed mapping that omits the required adapter id is corruption, not a valid manifest."""
    minio_client = _make_minio_client()
    minio_client.download_object.return_value = b"compatibleWith:\n  - org/base-model\nrank: 8\n"

    with pytest.raises(ExternalServiceError):
        await read_adapter_manifest(minio_client, _BUCKET, _KEY)


@pytest.mark.asyncio
async def test_read_maps_other_s3_errors_to_domain_exceptions() -> None:
    """Errors other than not-found flow through the shared S3 error mapper (AccessDenied -> 403)."""
    minio_client = _make_minio_client()
    minio_client.download_object.side_effect = _s3_error("AccessDenied")

    with pytest.raises(ForbiddenException):
        await read_adapter_manifest(minio_client, _BUCKET, _KEY)


@pytest.mark.asyncio
async def test_write_serializes_flat_yaml_and_uploads() -> None:
    """The manifest is written as a flat camelCase YAML mapping with None fields omitted."""
    minio_client = _make_minio_client()
    manifest = AdapterManifest(
        model_id="org/my-adapter", compatible_with=["org/base-model"], rank=8, display_name="My Adapter"
    )

    await write_adapter_manifest(minio_client, _BUCKET, _KEY, manifest)

    minio_client.upload_object.assert_called_once()
    kwargs = minio_client.upload_object.call_args.kwargs
    assert kwargs["bucket_name"] == _BUCKET
    assert kwargs["object_name"] == _KEY
    loaded = yaml.safe_load(kwargs["data"])
    assert loaded == {
        "modelId": "org/my-adapter",
        "compatibleWith": ["org/base-model"],
        "rank": 8,
        "displayName": "My Adapter",
    }


@pytest.mark.asyncio
async def test_write_does_not_retry_non_transient_errors() -> None:
    """A mapped domain error (auth here) is deterministic, so the write fails on the first attempt
    rather than burning the retry budget on an outcome that cannot change."""
    minio_client = _make_minio_client()
    minio_client.upload_object.side_effect = _s3_error("AccessDenied")

    with pytest.raises(ForbiddenException):
        await write_adapter_manifest(minio_client, _BUCKET, _KEY, AdapterManifest(model_id="org/my-adapter"))

    minio_client.upload_object.assert_called_once()


@pytest.mark.asyncio
async def test_write_omits_none_fields() -> None:
    """Unresolved optional fields are dropped rather than serialized as null."""
    minio_client = _make_minio_client()
    manifest = AdapterManifest(model_id="org/my-adapter")

    await write_adapter_manifest(minio_client, _BUCKET, _KEY, manifest)

    loaded = yaml.safe_load(minio_client.upload_object.call_args.kwargs["data"])
    assert loaded == {"modelId": "org/my-adapter"}
    assert "compatibleWith" not in loaded
    assert "rank" not in loaded


@pytest.mark.asyncio
async def test_write_then_read_round_trips() -> None:
    """What the writer serializes is exactly what the reader reconstructs."""
    minio_client = _make_minio_client()
    original = AdapterManifest(
        model_id="org/my-adapter", compatible_with=["org/base-model"], rank=16, display_name="My Adapter"
    )

    await write_adapter_manifest(minio_client, _BUCKET, _KEY, original)
    payload = minio_client.upload_object.call_args.kwargs["data"]

    minio_client.download_object.return_value = payload
    recovered = await read_adapter_manifest(minio_client, _BUCKET, _KEY)

    assert recovered == original


@pytest.mark.asyncio
async def test_write_then_read_round_trips_training_provenance() -> None:
    """Provenance survives the writer and reader, including the nulls a full-parameter run records."""
    minio_client = _make_minio_client()
    original = AdapterManifest(
        model_id="org/my-adapter",
        hyperparameters=FinetuningHyperparameters(batch_size=8, epochs=None, learning_rate=None, lora=None),
        training_datasets=[TrainingDatasetRef(id="d-1", name="support-chats")],
    )

    await write_adapter_manifest(minio_client, _BUCKET, _KEY, original)
    minio_client.download_object.return_value = minio_client.upload_object.call_args.kwargs["data"]

    assert await read_adapter_manifest(minio_client, _BUCKET, _KEY) == original


@pytest.mark.asyncio
async def test_read_ignores_fields_it_does_not_know() -> None:
    """A manifest written by a later version stays readable by this one."""
    minio_client = _make_minio_client()
    minio_client.download_object.return_value = b"modelId: org/my-adapter\nsomethingNew: 1\n"

    manifest = await read_adapter_manifest(minio_client, _BUCKET, _KEY)

    assert manifest == AdapterManifest(model_id="org/my-adapter")


_IDENTITY = {"modelId": "org/my-adapter", "compatibleWith": ["org/base-model"], "rank": 8}


async def _read_manifest_with(extra: dict) -> AdapterManifest | None:
    minio_client = _make_minio_client()
    minio_client.download_object.return_value = yaml.safe_dump({**_IDENTITY, **extra}).encode("utf-8")
    return await read_adapter_manifest(minio_client, _BUCKET, _KEY)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "hyperparameters",
    [
        pytest.param(
            {"batchSize": "many", "epochs": [], "learningRate": "fast", "lora": {"rank": "x"}}, id="wrong-types"
        ),
        pytest.param({"lora": {"rank": 8, "alpha": 16, "dropout": 0.1}}, id="partial-block"),
        pytest.param("batchSize=8", id="not-a-mapping"),
    ],
)
async def test_read_keeps_identity_when_hyperparameters_are_unreadable(hyperparameters: object) -> None:
    """Provenance must never block restoring the adapter's identity, so a hand-edited block is dropped."""
    manifest = await _read_manifest_with({"hyperparameters": hyperparameters})

    assert manifest == AdapterManifest(model_id="org/my-adapter", compatible_with=["org/base-model"], rank=8)


@pytest.mark.asyncio
async def test_read_keeps_identity_when_training_datasets_are_unreadable() -> None:
    manifest = await _read_manifest_with({"trainingDatasets": [{"id": "d-1"}]})

    assert manifest == AdapterManifest(model_id="org/my-adapter", compatible_with=["org/base-model"], rank=8)


@pytest.mark.asyncio
async def test_read_keeps_the_provenance_block_that_is_readable_beside_one_that_is_not() -> None:
    manifest = await _read_manifest_with(
        {"hyperparameters": "garbage", "trainingDatasets": [{"id": "d-1", "name": "support-chats"}]}
    )

    assert manifest is not None
    assert manifest.hyperparameters is None
    assert manifest.training_datasets == [TrainingDatasetRef(id="d-1", name="support-chats")]


@pytest.mark.asyncio
async def test_read_accepts_provenance_spelled_with_field_names() -> None:
    """The model accepts field names as well as aliases, and lenient reading must not narrow that."""
    hyperparameters = {"batch_size": 8, "epochs": None, "learning_rate": None, "lora": None}

    manifest = await _read_manifest_with(
        {"hyperparameters": hyperparameters, "training_datasets": [{"id": "d-1", "name": "support-chats"}]}
    )

    assert manifest is not None
    assert manifest.hyperparameters == FinetuningHyperparameters(
        batch_size=8, epochs=None, learning_rate=None, lora=None
    )
    assert manifest.training_datasets == [TrainingDatasetRef(id="d-1", name="support-chats")]


@pytest.mark.asyncio
async def test_read_drops_unreadable_provenance_spelled_with_field_names() -> None:
    """The model accepts field names as well as aliases, so an unreadable block spelled that way would
    fail the whole read if the lenient reader did not claim it.

    A valid block validates either way, so only an unreadable one shows that the reader drops it.
    """
    manifest = await _read_manifest_with({"training_datasets": [{"id": "d-1"}]})

    assert manifest == AdapterManifest(model_id="org/my-adapter", compatible_with=["org/base-model"], rank=8)


@pytest.mark.asyncio
async def test_read_still_raises_when_an_identity_field_is_malformed() -> None:
    """Leniency covers provenance only; a corrupt adapter id is storage corruption."""
    with pytest.raises(ExternalServiceError):
        await _read_manifest_with({"modelId": ["not", "a", "string"]})
