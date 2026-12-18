# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Generic adapter manifest stored beside the raw PEFT files in S3.

The AIMArtifact CR is the authority for an onboarded adapter; this manifest is a
small, controller-independent mirror written next to the weights so the adapter
can be recovered (or migrated to a future schema) from object storage alone. The
fine-tuning engine writes the same file for adapters it produces, so the reader
must tolerate manifests it did not author.

Deliberately flat and minimal: the manifest's own S3 location defines the adapter
prefix, so the path is never stored in the body.
"""

import asyncio
from typing import Any

import yaml
from loguru import logger
from minio.error import S3Error
from pydantic import TypeAdapter, ValidationError
from pydantic.alias_generators import to_camel
from tenacity import retry, retry_if_not_exception_type, stop_after_attempt, wait_exponential

from api_common.exceptions import ExternalServiceError, ForbiddenException, NotFoundException, ValidationException
from api_common.schemas import BaseModel

from ..minio import MinioClient
from ..minio.client import map_s3_error_to_domain_exception
from ..minio.config import MINIO_MAX_ATTEMPTS, MINIO_MAX_WAIT, MINIO_MIN_WAIT
from ..models.schemas import FinetuningHyperparameters

ADAPTER_MANIFEST_FILENAME = "adapter-manifest.yaml"

_OBJECT_MISSING_CODE = "NoSuchKey"


class TrainingDatasetRef(BaseModel):
    """A dataset a fine-tuning job trained on, as referenced from the project it ran in."""

    id: str
    name: str


class AdapterManifest(BaseModel):
    """Recovery mirror of an adapter's identity, serialized as flat YAML.

    ``modelId`` is the adapter's own HF-style id, ``compatibleWith`` the canonical base-model ids
    it declares itself compatible with, optional so a manifest predating the field still parses.
    ``displayName`` and ``description`` mirror the CR's annotations of the same name so the
    human-facing label and blurb survive a rebuild from object storage.

    ``hyperparameters`` and ``training_datasets`` are provenance the Workbench records on the
    adapter. They are written into an exported adapter so it carries what the Workbench shows for
    it; the dataset ids are only meaningful inside the project that holds them. The model itself is
    strict, but ``read_adapter_manifest`` reads these two leniently: provenance that does not
    validate is dropped, because a hand-edited block must not stop the adapter's identity being
    restored.
    """

    model_id: str
    compatible_with: list[str] | None = None
    rank: int | None = None
    display_name: str | None = None
    description: str | None = None
    hyperparameters: FinetuningHyperparameters | None = None
    training_datasets: list[TrainingDatasetRef] | None = None


# Validated one by one, outside the manifest model, so a malformed block costs only that block.
_PROVENANCE_ADAPTERS: dict[str, TypeAdapter[object]] = {
    "hyperparameters": TypeAdapter(FinetuningHyperparameters | None),
    "training_datasets": TypeAdapter(list[TrainingDatasetRef] | None),
}


def serialize_adapter_manifest(manifest: AdapterManifest) -> bytes:
    """Serialize ``manifest`` to flat YAML, leaving unset top-level fields out.

    ``sort_keys=False`` keeps the field order stable for humans reading the file in a bucket
    browser. The hyperparameters block is dumped with its nulls kept: every one of its fields is
    required on read, so dropping a null (a full-parameter run has ``lora: null``) would leave a
    manifest that no longer validates.
    """
    data = manifest.model_dump(by_alias=True, exclude_none=True, exclude={"hyperparameters"})
    if manifest.hyperparameters is not None:
        data["hyperparameters"] = manifest.hyperparameters.model_dump(by_alias=True)
    return yaml.safe_dump(data, sort_keys=False, default_flow_style=False).encode("utf-8")


async def read_adapter_manifest(
    minio_client: MinioClient,
    bucket: str,
    key: str,
) -> AdapterManifest | None:
    """Read and parse an adapter manifest from S3, returning ``None`` if absent.

    A genuine not-found is the common case (adapters onboarded before this file
    existed, or raw prefixes) and returns ``None`` so the caller can fall back to
    writing one. Other S3 errors flow through ``map_s3_error_to_domain_exception``;
    malformed YAML or a body whose identity fields fail validation surfaces as
    ``ExternalServiceError`` to flag storage corruption distinctly from a missing file. The
    provenance blocks are the exception: one that does not validate is dropped with a warning.
    """
    try:
        content = await asyncio.to_thread(minio_client.download_object, bucket, key)
    except S3Error as e:
        if e.code == _OBJECT_MISSING_CODE:
            return None
        logger.error(f"Failed to read adapter manifest at {bucket}/{key}: {e}")
        raise map_s3_error_to_domain_exception(e, f"adapter manifest at {bucket}/{key}") from e

    try:
        loaded = yaml.safe_load(content)
    except yaml.YAMLError as e:
        raise ExternalServiceError(f"Adapter manifest at {bucket}/{key} is not valid YAML: {e}") from e
    if not isinstance(loaded, dict):
        raise ExternalServiceError(
            f"Adapter manifest at {bucket}/{key} must be a YAML mapping, got {type(loaded).__name__}"
        )
    identity, provenance = _split_provenance(loaded, bucket, key)
    try:
        return AdapterManifest.model_validate({**identity, **provenance})
    except ValueError as e:
        raise ExternalServiceError(f"Adapter manifest at {bucket}/{key} is malformed: {e}") from e


def _split_provenance(loaded: dict[str, Any], bucket: str, key: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Separate the provenance blocks from the rest of ``loaded``, keeping only those that validate.

    Both spellings of a block's key are taken out, since the model accepts the camelCase alias and
    the field name alike.
    """
    spellings = {name: (name, to_camel(name)) for name in _PROVENANCE_ADAPTERS}
    claimed = {spelling for names in spellings.values() for spelling in names}
    provenance: dict[str, Any] = {}
    for name, adapter in _PROVENANCE_ADAPTERS.items():
        for spelling in spellings[name]:
            if spelling not in loaded:
                continue
            try:
                provenance[name] = adapter.validate_python(loaded[spelling])
            except ValidationError:
                logger.warning(f"Ignoring unreadable '{spelling}' in adapter manifest at {bucket}/{key}.")
    return {k: v for k, v in loaded.items() if k not in claimed}, provenance


@retry(
    # Only transient storage failures are worth retrying. A mapped domain exception (auth, not-found,
    # bad request) is deterministic — retrying it just burns the full backoff budget before failing.
    retry=retry_if_not_exception_type((ForbiddenException, NotFoundException, ValidationException)),
    wait=wait_exponential(multiplier=1, min=MINIO_MIN_WAIT, max=MINIO_MAX_WAIT),
    stop=stop_after_attempt(MINIO_MAX_ATTEMPTS),
    reraise=True,
)
async def write_adapter_manifest(
    minio_client: MinioClient,
    bucket: str,
    key: str,
    manifest: AdapterManifest,
) -> None:
    """Serialize ``manifest`` to flat YAML and upload it to S3.

    The blocking minio-py call is dispatched through a thread.
    """
    payload = serialize_adapter_manifest(manifest)
    try:
        await asyncio.to_thread(minio_client.upload_object, bucket_name=bucket, object_name=key, data=payload)
    except S3Error as e:
        logger.error(f"Failed to write adapter manifest at {bucket}/{key}: {e}")
        raise map_s3_error_to_domain_exception(e, f"adapter manifest at {bucket}/{key}") from e
