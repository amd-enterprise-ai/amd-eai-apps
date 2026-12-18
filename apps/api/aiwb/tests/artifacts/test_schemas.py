# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Tests for artifact onboarding Pydantic schemas."""

import pytest
from pydantic import ValidationError

from app.artifacts.schemas import (
    ARTIFACT_NAME_MAX_LENGTH,
    MAX_ARTIFACT_FILES,
    MULTIPART_MAX_FILE_BYTES,
    MULTIPART_MAX_PART_COUNT,
    MULTIPART_MAX_SIGN_BATCH,
    MULTIPART_PART_SIZE_BYTES,
    MULTIPART_PATH_MAX_BYTES,
    MULTIPART_UPLOAD_ID_MAX_LENGTH,
    CompleteMultipartUploadRequest,
    CreateArtifactRequest,
    SignMultipartPartsRequest,
    StartMultipartUploadRequest,
)
from app.models.utils import get_adapter_artifact_prefix

_BASE_KWARGS = {
    "type": "adapter",
    "source": {"type": "upload"},
    "model_id": "org/base-model",
    "compatible_with": ["org/base-model"],
    "files": ["adapter_config.json", "adapter_model.safetensors"],
}

# `FinetuningHyperparameters` and `LoraHyperparameters` have no defaults (see their docstrings:
# the server always sends every field so a default never drops one from the OpenAPI `required`
# list), so a caller declaring hyperparameters at all must send every field, null or not.
_VALID_LORA = {"rank": 16, "alpha": 32, "dropout": 0.1}


def _hyperparameters(**lora_overrides: object) -> dict:
    return {
        "batchSize": None,
        "epochs": None,
        "learningRate": None,
        "lora": {**_VALID_LORA, **lora_overrides},
    }


def test_create_artifact_request_accepts_in_range_lora_hyperparameters() -> None:
    request = CreateArtifactRequest(**_BASE_KWARGS, hyperparameters=_hyperparameters())

    assert request.hyperparameters is not None
    assert request.hyperparameters.lora.rank == 16


def test_create_artifact_request_accepts_hyperparameters_with_no_lora_settings() -> None:
    # A caller may declare that nothing else is known about LoRA, rather than omit the field.
    hyperparameters = _hyperparameters()
    hyperparameters["lora"] = None

    request = CreateArtifactRequest(**_BASE_KWARGS, hyperparameters=hyperparameters)

    assert request.hyperparameters is not None
    assert request.hyperparameters.lora is None


@pytest.mark.parametrize(
    ("lora_overrides", "expected_message"),
    [
        ({"rank": 0}, "rank must be at least 1"),
        ({"rank": -1}, "rank must be at least 1"),
        ({"alpha": 0}, "alpha must be at least 1"),
        ({"dropout": -0.1}, "dropout must be at least 0 and less than 1"),
        ({"dropout": 1.0}, "dropout must be at least 0 and less than 1"),
    ],
)
def test_create_artifact_request_rejects_out_of_range_lora_hyperparameters(
    lora_overrides: dict, expected_message: str
) -> None:
    with pytest.raises(ValidationError, match=expected_message):
        CreateArtifactRequest(**_BASE_KWARGS, hyperparameters=_hyperparameters(**lora_overrides))


def test_create_artifact_request_accepts_in_range_training_settings() -> None:
    hyperparameters = {**_hyperparameters(), "batchSize": 1, "epochs": 1, "learningRate": 0.0001}

    request = CreateArtifactRequest(**_BASE_KWARGS, hyperparameters=hyperparameters)

    assert request.hyperparameters is not None
    assert (request.hyperparameters.batch_size, request.hyperparameters.epochs) == (1, 1)


@pytest.mark.parametrize("lora", [pytest.param(_VALID_LORA, id="with-lora"), pytest.param(None, id="without-lora")])
@pytest.mark.parametrize(
    ("settings", "expected_message"),
    [
        ({"batchSize": 0}, "batchSize must be at least 1"),
        ({"batchSize": -4}, "batchSize must be at least 1"),
        ({"epochs": 0}, "epochs must be at least 1"),
        ({"epochs": -1}, "epochs must be at least 1"),
        ({"learningRate": 0}, "learningRate must be a finite number above 0"),
        ({"learningRate": -0.5}, "learningRate must be a finite number above 0"),
        ({"learningRate": float("nan")}, "learningRate must be a finite number above 0"),
        ({"learningRate": float("inf")}, "learningRate must be a finite number above 0"),
    ],
)
def test_create_artifact_request_rejects_out_of_range_training_settings(
    settings: dict, expected_message: str, lora: dict | None
) -> None:
    hyperparameters = {**_hyperparameters(), **settings, "lora": lora}

    with pytest.raises(ValidationError, match=expected_message):
        CreateArtifactRequest(**_BASE_KWARGS, hyperparameters=hyperparameters)


def test_create_artifact_request_rejects_rank_disagreeing_with_hyperparameters_lora_rank() -> None:
    with pytest.raises(ValidationError, match="must agree when both are set"):
        CreateArtifactRequest(**_BASE_KWARGS, rank=16, hyperparameters=_hyperparameters(rank=32))


def test_create_artifact_request_accepts_rank_agreeing_with_hyperparameters_lora_rank() -> None:
    request = CreateArtifactRequest(**_BASE_KWARGS, rank=16, hyperparameters=_hyperparameters(rank=16))

    assert request.rank == 16
    assert request.hyperparameters.lora.rank == 16


def test_create_artifact_request_allows_rank_when_hyperparameters_lora_rank_is_unset() -> None:
    # Only a stated value can disagree; a field the caller left null imposes nothing to agree with.
    request = CreateArtifactRequest(**_BASE_KWARGS, rank=16, hyperparameters=_hyperparameters(rank=None))

    assert request.rank == 16
    assert request.hyperparameters.lora.rank is None


def test_create_artifact_request_backfills_rank_from_hyperparameters_lora_rank() -> None:
    request = CreateArtifactRequest(**_BASE_KWARGS, hyperparameters=_hyperparameters(rank=16))

    assert request.rank == 16


def test_create_artifact_request_leaves_rank_unset_when_no_source_states_one() -> None:
    assert CreateArtifactRequest(**_BASE_KWARGS).rank is None
    assert CreateArtifactRequest(**_BASE_KWARGS, hyperparameters=_hyperparameters(rank=None)).rank is None


@pytest.mark.parametrize("path", ["adapter_model.safetensors\x00extra", "\x00", "weights/a\x00b/file.bin"])
def test_create_artifact_request_rejects_a_file_path_holding_a_nul(path: str) -> None:
    """Download and export refuse a stored path with a NUL, so registering one would create an
    artifact no later download can hand back."""
    with pytest.raises(ValidationError, match="NUL"):
        CreateArtifactRequest(**{**_BASE_KWARGS, "files": [*_BASE_KWARGS["files"], path]})


def test_create_artifact_request_accepts_files_at_the_path_byte_limit() -> None:
    path = "a" * MULTIPART_PATH_MAX_BYTES

    request = CreateArtifactRequest(**{**_BASE_KWARGS, "files": [*_BASE_KWARGS["files"], path]})

    assert path in request.files


def test_create_artifact_request_rejects_a_file_path_over_the_byte_limit() -> None:
    path = "a" * (MULTIPART_PATH_MAX_BYTES + 1)

    with pytest.raises(ValidationError, match="bytes when UTF-8 encoded"):
        CreateArtifactRequest(**{**_BASE_KWARGS, "files": [*_BASE_KWARGS["files"], path]})


def test_create_artifact_request_counts_file_paths_in_bytes_not_characters() -> None:
    """A two-byte character halves how many fit: this path is under the limit in characters."""
    two_byte_character = "é"
    at_limit = two_byte_character * (MULTIPART_PATH_MAX_BYTES // 2)
    over_limit = two_byte_character * (MULTIPART_PATH_MAX_BYTES // 2 + 1)
    assert len(over_limit) < MULTIPART_PATH_MAX_BYTES

    assert at_limit in CreateArtifactRequest(**{**_BASE_KWARGS, "files": [*_BASE_KWARGS["files"], at_limit]}).files
    with pytest.raises(ValidationError, match="bytes when UTF-8 encoded"):
        CreateArtifactRequest(**{**_BASE_KWARGS, "files": [*_BASE_KWARGS["files"], over_limit]})


def test_start_multipart_request_accepts_nested_relative_paths() -> None:
    request = StartMultipartUploadRequest(path="tokenizer/vocab.json")

    assert request.path == "tokenizer/vocab.json"


_TRAVERSAL_PATHS = [
    "../escape.json",
    "weights/../../escape.json",
    "/absolute.json",
    "./current.json",
    "weights//double-slash.json",
    "weights\\..\\escape.json",
    "C:escape.json",
    "adapter_model.safetensors\x00extra",
    "",
]

_VALID_UPLOAD_ID = "upload-1"


def _sign_request(**overrides: object) -> SignMultipartPartsRequest:
    fields = {"path": "a.bin", "upload_id": _VALID_UPLOAD_ID, "part_numbers": [1], **overrides}
    return SignMultipartPartsRequest(**fields)


def _complete_request(**overrides: object) -> CompleteMultipartUploadRequest:
    fields = {"path": "a.bin", "upload_id": _VALID_UPLOAD_ID, "parts": [{"number": 1, "etag": "e1"}], **overrides}
    return CompleteMultipartUploadRequest(**fields)


@pytest.mark.parametrize(
    "path", ["../escape.json", "/absolute.json", "adapter-manifest.yaml", "x\x00y", "weights/\x00/file.bin"]
)
def test_start_multipart_request_rejects_invalid_paths(path: str) -> None:
    with pytest.raises(ValidationError):
        StartMultipartUploadRequest(path=path)


def test_start_multipart_request_rejects_an_empty_path() -> None:
    with pytest.raises(ValidationError):
        StartMultipartUploadRequest(path="")


def test_the_longest_accepted_path_still_fits_in_a_storage_key_under_the_longest_prefix() -> None:
    """The bound is what makes `prefix + path` safe from the storage key limit, not just a number."""
    longest_prefix = get_adapter_artifact_prefix("a" * 63, "a" * ARTIFACT_NAME_MAX_LENGTH)
    longest_path = "a" * MULTIPART_PATH_MAX_BYTES

    assert len(f"{longest_prefix}{longest_path}".encode()) <= 1024


def test_start_multipart_request_accepts_a_path_at_the_byte_limit() -> None:
    path = "a" * MULTIPART_PATH_MAX_BYTES

    assert StartMultipartUploadRequest(path=path).path == path


def test_start_multipart_request_rejects_a_path_over_the_byte_limit() -> None:
    with pytest.raises(ValidationError):
        StartMultipartUploadRequest(path="a" * (MULTIPART_PATH_MAX_BYTES + 1))


def test_start_multipart_request_counts_a_path_in_bytes_not_characters() -> None:
    """A two-byte character halves how many fit: this path is well under the limit in characters."""
    two_byte_character = "é"
    at_limit = two_byte_character * (MULTIPART_PATH_MAX_BYTES // 2)
    over_limit = two_byte_character * (MULTIPART_PATH_MAX_BYTES // 2 + 1)
    assert len(over_limit) < MULTIPART_PATH_MAX_BYTES

    assert StartMultipartUploadRequest(path=at_limit).path == at_limit
    with pytest.raises(ValidationError):
        StartMultipartUploadRequest(path=over_limit)


@pytest.mark.parametrize("path", _TRAVERSAL_PATHS)
def test_sign_multipart_request_rejects_paths_that_escape_the_prefix(path: str) -> None:
    with pytest.raises(ValidationError):
        _sign_request(path=path)


@pytest.mark.parametrize("path", _TRAVERSAL_PATHS)
def test_complete_multipart_request_rejects_paths_that_escape_the_prefix(path: str) -> None:
    with pytest.raises(ValidationError):
        _complete_request(path=path)


def test_sign_and_complete_requests_reject_a_path_over_the_byte_limit() -> None:
    path = "a" * (MULTIPART_PATH_MAX_BYTES + 1)

    with pytest.raises(ValidationError):
        _sign_request(path=path)
    with pytest.raises(ValidationError):
        _complete_request(path=path)


@pytest.mark.parametrize("upload_id", ["", "u" * (MULTIPART_UPLOAD_ID_MAX_LENGTH + 1)])
def test_sign_and_complete_requests_reject_an_out_of_bounds_upload_id(upload_id: str) -> None:
    with pytest.raises(ValidationError):
        _sign_request(upload_id=upload_id)
    with pytest.raises(ValidationError):
        _complete_request(upload_id=upload_id)


def test_sign_and_complete_requests_accept_an_upload_id_at_the_length_limit() -> None:
    upload_id = "u" * MULTIPART_UPLOAD_ID_MAX_LENGTH

    assert _sign_request(upload_id=upload_id).upload_id == upload_id
    assert _complete_request(upload_id=upload_id).upload_id == upload_id


@pytest.mark.parametrize("part_number", [1, MULTIPART_MAX_PART_COUNT])
def test_sign_multipart_request_accepts_the_edge_part_numbers(part_number: int) -> None:
    assert _sign_request(part_numbers=[part_number]).part_numbers == [part_number]


@pytest.mark.parametrize("part_number", [0, -1, MULTIPART_MAX_PART_COUNT + 1])
def test_sign_multipart_request_rejects_part_numbers_outside_the_storage_range(part_number: int) -> None:
    with pytest.raises(ValidationError):
        _sign_request(part_numbers=[part_number])


def test_sign_multipart_request_rejects_an_empty_batch() -> None:
    with pytest.raises(ValidationError):
        _sign_request(part_numbers=[])


def test_sign_multipart_request_bounds_the_batch_size() -> None:
    assert len(_sign_request(part_numbers=list(range(1, MULTIPART_MAX_SIGN_BATCH + 1))).part_numbers) == (
        MULTIPART_MAX_SIGN_BATCH
    )

    with pytest.raises(ValidationError) as exc_info:
        _sign_request(part_numbers=list(range(1, MULTIPART_MAX_SIGN_BATCH + 2)))
    assert exc_info.value.errors()[0]["type"] == "too_long"


@pytest.mark.parametrize("number", [1, MULTIPART_MAX_PART_COUNT])
def test_complete_multipart_request_accepts_the_edge_part_numbers(number: int) -> None:
    assert _complete_request(parts=[{"number": number, "etag": "e"}]).parts[0].number == number


@pytest.mark.parametrize("number", [0, -1, MULTIPART_MAX_PART_COUNT + 1])
def test_complete_multipart_request_rejects_part_numbers_outside_the_storage_range(number: int) -> None:
    with pytest.raises(ValidationError):
        _complete_request(parts=[{"number": number, "etag": "e"}])


def test_complete_multipart_request_rejects_an_empty_parts_list() -> None:
    with pytest.raises(ValidationError):
        _complete_request(parts=[])


def test_complete_multipart_request_accepts_every_part_storage_allows() -> None:
    parts = [{"number": number, "etag": f"e{number}"} for number in range(1, MULTIPART_MAX_PART_COUNT + 1)]

    assert len(_complete_request(parts=parts).parts) == MULTIPART_MAX_PART_COUNT


def test_complete_multipart_request_rejects_more_parts_than_storage_allows() -> None:
    parts = [{"number": 1, "etag": "e"}] * (MULTIPART_MAX_PART_COUNT + 1)

    with pytest.raises(ValidationError) as exc_info:
        _complete_request(parts=parts)

    assert exc_info.value.errors()[0]["type"] == "too_long"


def test_limits_the_browser_upload_form_mirrors_have_not_drifted() -> None:
    """The AIWB UI checks these limits before sending anything, so it hard-codes them.

    If one changes here, update the matching constants in `apps/ui/aiwb/lib/app/loraFolder.ts` and
    the pin in `apps/ui/aiwb/__tests__/lib/app/loraFolder.test.ts`; that file pins the same values.
    """
    properties = CreateArtifactRequest.model_json_schema()["properties"]

    assert MULTIPART_PATH_MAX_BYTES == 697
    assert MAX_ARTIFACT_FILES == 256
    assert MULTIPART_MAX_FILE_BYTES == 64 * 1024 * 1024 * 10_000
    assert MULTIPART_PART_SIZE_BYTES * MULTIPART_MAX_PART_COUNT == MULTIPART_MAX_FILE_BYTES
    assert properties["compatibleWith"]["maxItems"] == 32
    assert properties["description"]["anyOf"][0]["maxLength"] == 2048
