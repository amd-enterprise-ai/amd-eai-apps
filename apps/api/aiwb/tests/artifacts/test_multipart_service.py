# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Unit tests for multipart upload service logic."""

from collections.abc import Awaitable, Callable
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from minio.error import S3Error

from api_common.exceptions import ExternalServiceError, NotFoundException, UnhealthyException, ValidationException
from app.aims.crds import AIMArtifactResource, AIMArtifactSpec
from app.artifacts.schemas import (
    MULTIPART_PART_SIZE_BYTES,
    CompletedMultipartPart,
    CompleteMultipartUploadRequest,
    SignMultipartPartsRequest,
    StartMultipartUploadRequest,
)
from app.artifacts.service import (
    MANAGED_STORAGE_URI_ANNOTATION,
    UPLOAD_FILE_DIGESTS_ANNOTATION,
    _abort_all_multipart_uploads,
    complete_adapter_multipart_upload,
    digest_upload_path,
    sign_adapter_multipart_parts,
    start_adapter_multipart_upload,
)
from app.dispatch.crds import K8sMetadata
from app.dispatch.kube_client import KubernetesClient
from app.minio import MinioClient
from app.minio.config import MINIO_BUCKET

_NAMESPACE = "test-namespace"
_NAME = "a-1"
_PREFIX = f"{_NAMESPACE}/adapters/{_NAME}/"
_MANAGED_URI = f"s3://{MINIO_BUCKET}/{_PREFIX}"


def _kube_client() -> AsyncMock:
    return AsyncMock(spec=KubernetesClient)


def _minio() -> MagicMock:
    return MagicMock(spec=MinioClient)


def _externally_addressable_minio() -> MagicMock:
    minio_external = _minio()
    minio_external.is_externally_addressable.return_value = True
    return minio_external


_DECLARED_PATHS = ("a", "a.bin", "weights/adapter_model.safetensors")


def _upload_artifact(
    managed_storage_uri: str | None = _MANAGED_URI,
    managed_by: str = "aiwb",
    declared_paths: tuple[str, ...] | None = _DECLARED_PATHS,
) -> AIMArtifactResource:
    annotations = {}
    if managed_storage_uri:
        annotations[MANAGED_STORAGE_URI_ANNOTATION] = managed_storage_uri
    if declared_paths is not None:
        annotations[UPLOAD_FILE_DIGESTS_ANNOTATION] = ",".join(digest_upload_path(path) for path in declared_paths)
    return AIMArtifactResource(
        metadata=K8sMetadata(
            name=_NAME,
            namespace=_NAMESPACE,
            labels={"app.kubernetes.io/managed-by": managed_by},
            annotations=annotations,
        ),
        spec=AIMArtifactSpec(type="adapter"),
    )


def _s3_error(code: str) -> S3Error:
    return S3Error(
        code=code,
        message=code,
        resource="/bucket/object",
        request_id="request123",
        host_id="host123",
        response=MagicMock(status=404),
    )


# ---------------------------------------------------------------------------
# Targeting: only an upload-allocated artifact can be a multipart target
# ---------------------------------------------------------------------------

# Each way an artifact can fail to be an upload target. The guard is shared by start, sign and
# complete, and sign is the one that mints presigned PUTs into the prefix, so every route has to
# refuse every case rather than trust that a sibling route does.
_REFUSED_TARGETS = [
    pytest.param(None, NotFoundException, id="missing-artifact"),
    # Onboarded from storage the caller already owned: no upload prefix to target.
    pytest.param(_upload_artifact(managed_storage_uri=None), ValidationException, id="s3-sourced"),
    # Fine-tuning's run folder is not a prefix this API ever handed out upload URLs for.
    pytest.param(
        _upload_artifact(managed_storage_uri=_MANAGED_URI, managed_by="fine-tuning"),
        ValidationException,
        id="fine-tuning-authored",
    ),
    # A recorded prefix that does not match the name's own derivation is not trusted.
    pytest.param(
        _upload_artifact(managed_storage_uri=f"s3://{MINIO_BUCKET}/{_NAMESPACE}/adapters/other/"),
        ValidationException,
        id="tampered-annotation",
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("artifact", "expected"), _REFUSED_TARGETS)
async def test_start_multipart_upload_refuses_a_non_upload_target(artifact, expected):
    minio_client = _minio()
    with (
        patch("app.artifacts.service.get_aim_artifact", AsyncMock(return_value=artifact)),
        pytest.raises(expected),
    ):
        await start_adapter_multipart_upload(
            _kube_client(), minio_client, _NAMESPACE, _NAME, StartMultipartUploadRequest(path="a")
        )
    minio_client.create_multipart_upload.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(("artifact", "expected"), _REFUSED_TARGETS)
async def test_sign_multipart_parts_refuses_a_non_upload_target(artifact, expected):
    minio_external = _externally_addressable_minio()
    with (
        patch("app.artifacts.service.get_aim_artifact", AsyncMock(return_value=artifact)),
        pytest.raises(expected),
    ):
        await sign_adapter_multipart_parts(
            _kube_client(),
            minio_external,
            _NAMESPACE,
            _NAME,
            SignMultipartPartsRequest(path="a", upload_id="u1", part_numbers=[1]),
        )
    minio_external.generate_presigned_multipart_part_url.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(("artifact", "expected"), _REFUSED_TARGETS)
async def test_complete_multipart_upload_refuses_a_non_upload_target(artifact, expected):
    minio_client = _minio()
    with (
        patch("app.artifacts.service.get_aim_artifact", AsyncMock(return_value=artifact)),
        pytest.raises(expected),
    ):
        await complete_adapter_multipart_upload(
            _kube_client(),
            minio_client,
            _NAMESPACE,
            _NAME,
            CompleteMultipartUploadRequest(path="a", upload_id="u1", parts=[{"number": 1, "etag": "e1"}]),
        )
    minio_client.complete_multipart_upload.assert_not_called()


# ---------------------------------------------------------------------------
# start
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_start_multipart_upload_targets_the_artifacts_prefix():
    minio_client = _minio()
    minio_client.create_multipart_upload.return_value = "upload-id-1"
    artifact = _upload_artifact()

    with patch("app.artifacts.service.get_aim_artifact", AsyncMock(return_value=artifact)):
        result = await start_adapter_multipart_upload(
            _kube_client(),
            minio_client,
            _NAMESPACE,
            _NAME,
            StartMultipartUploadRequest(path="weights/adapter_model.safetensors"),
        )

    assert result.upload_id == "upload-id-1"
    assert result.part_size_bytes == MULTIPART_PART_SIZE_BYTES
    minio_client.create_multipart_upload.assert_called_once_with(
        MINIO_BUCKET, f"{_PREFIX}weights/adapter_model.safetensors"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "artifact",
    [
        pytest.param(_upload_artifact(), id="undeclared-path"),
        pytest.param(_upload_artifact(declared_paths=None), id="no-declaration-recorded"),
    ],
)
async def test_start_multipart_upload_refuses_a_file_the_artifact_did_not_declare(artifact):
    """Without this a direct API caller could put any number of files under the prefix."""
    minio_client = _minio()
    with (
        patch("app.artifacts.service.get_aim_artifact", AsyncMock(return_value=artifact)),
        pytest.raises(ValidationException),
    ):
        await start_adapter_multipart_upload(
            _kube_client(), minio_client, _NAMESPACE, _NAME, StartMultipartUploadRequest(path="never-declared.bin")
        )
    minio_client.create_multipart_upload.assert_not_called()


@pytest.mark.asyncio
async def test_start_multipart_upload_keeps_an_upstream_storage_failure_as_an_external_error():
    minio_client = _minio()
    minio_client.create_multipart_upload.side_effect = _s3_error("SlowDown")
    artifact = _upload_artifact()

    with (
        patch("app.artifacts.service.get_aim_artifact", AsyncMock(return_value=artifact)),
        pytest.raises(ExternalServiceError),
    ):
        await start_adapter_multipart_upload(
            _kube_client(), minio_client, _NAMESPACE, _NAME, StartMultipartUploadRequest(path="a")
        )


@pytest.mark.asyncio
async def test_start_multipart_upload_reports_a_transport_failure_as_an_external_error():
    """A reset connection is not an S3Error, so only an explicit mapping keeps it from being a 500."""
    minio_client = _minio()
    minio_client.create_multipart_upload.side_effect = ConnectionError("connection reset by peer")
    artifact = _upload_artifact()

    with (
        patch("app.artifacts.service.get_aim_artifact", AsyncMock(return_value=artifact)),
        pytest.raises(ExternalServiceError),
    ):
        await start_adapter_multipart_upload(
            _kube_client(), minio_client, _NAMESPACE, _NAME, StartMultipartUploadRequest(path="a")
        )


# ---------------------------------------------------------------------------
# sign
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sign_multipart_parts_refuses_an_unreachable_endpoint():
    minio_external = _minio()
    minio_external.host = "minio.internal.svc.cluster.local"
    minio_external.is_externally_addressable.return_value = False

    with pytest.raises(UnhealthyException):
        await sign_adapter_multipart_parts(
            _kube_client(),
            minio_external,
            _NAMESPACE,
            _NAME,
            SignMultipartPartsRequest(path="a", upload_id="u1", part_numbers=[1]),
        )


@pytest.mark.asyncio
async def test_sign_multipart_parts_signs_each_requested_number():
    minio_external = _minio()
    minio_external.is_externally_addressable.return_value = True
    minio_external.generate_presigned_multipart_part_url.side_effect = (
        lambda bucket, object_name, upload_id, part_number, expires, request_date=None: (
            f"https://storage.example.com/{object_name}?part={part_number}"
        )
    )
    artifact = _upload_artifact()

    with patch("app.artifacts.service.get_aim_artifact", AsyncMock(return_value=artifact)):
        result = await sign_adapter_multipart_parts(
            _kube_client(),
            minio_external,
            _NAMESPACE,
            _NAME,
            SignMultipartPartsRequest(path="a.bin", upload_id="u1", part_numbers=[1, 2]),
        )

    assert [part.part_number for part in result.parts] == [1, 2]
    assert result.parts[0].url.endswith("part=1")
    assert result.parts[1].url.endswith("part=2")
    assert minio_external.generate_presigned_multipart_part_url.call_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [_s3_error("InternalError"), ConnectionError("connection reset by peer")],
    ids=["s3-error", "transport-error"],
)
async def test_sign_multipart_parts_reports_a_storage_failure_as_an_external_error(failure):
    """The first presign resolves the bucket's location over the network, so signing can fail on transport."""
    minio_external = _externally_addressable_minio()
    minio_external.generate_presigned_multipart_part_url.side_effect = failure
    artifact = _upload_artifact()

    with (
        patch("app.artifacts.service.get_aim_artifact", AsyncMock(return_value=artifact)),
        pytest.raises(ExternalServiceError),
    ):
        await sign_adapter_multipart_parts(
            _kube_client(),
            minio_external,
            _NAMESPACE,
            _NAME,
            SignMultipartPartsRequest(path="a.bin", upload_id="u1", part_numbers=[1]),
        )


# ---------------------------------------------------------------------------
# complete
# ---------------------------------------------------------------------------


def test_completed_multipart_part_strips_quotes_from_the_etag_header_value():
    """A browser returns `xhr.getResponseHeader('ETag')` quoted per RFC 7232; the SDK's own
    completion call quotes the value again, so a still-quoted value here would not match what
    storage has on file for the part."""
    part = CompletedMultipartPart(number=1, etag='"abc123"')

    assert part.etag == "abc123"


@pytest.mark.asyncio
async def test_complete_multipart_upload_sends_parts_sorted_by_number():
    minio_client = _minio()
    artifact = _upload_artifact()

    with patch("app.artifacts.service.get_aim_artifact", AsyncMock(return_value=artifact)):
        await complete_adapter_multipart_upload(
            _kube_client(),
            minio_client,
            _NAMESPACE,
            _NAME,
            CompleteMultipartUploadRequest(
                path="a.bin",
                upload_id="u1",
                parts=[{"number": 2, "etag": "e2"}, {"number": 1, "etag": "e1"}],
            ),
        )

    minio_client.complete_multipart_upload.assert_called_once_with(
        MINIO_BUCKET, f"{_PREFIX}a.bin", "u1", [(1, "e1"), (2, "e2")]
    )


@pytest.mark.asyncio
async def test_complete_multipart_upload_maps_an_unknown_upload_id_to_not_found():
    minio_client = _minio()
    minio_client.complete_multipart_upload.side_effect = _s3_error("NoSuchUpload")
    artifact = _upload_artifact()

    with (
        patch("app.artifacts.service.get_aim_artifact", AsyncMock(return_value=artifact)),
        pytest.raises(NotFoundException),
    ):
        await complete_adapter_multipart_upload(
            _kube_client(),
            minio_client,
            _NAMESPACE,
            _NAME,
            CompleteMultipartUploadRequest(path="a.bin", upload_id="u1", parts=[{"number": 1, "etag": "e1"}]),
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["InvalidPart", "InvalidPartOrder", "EntityTooSmall", "EntityTooLarge"])
async def test_complete_multipart_upload_maps_a_rejected_part_list_to_a_validation_error(code: str) -> None:
    """The part list is the caller's; storage refusing it is not an upstream outage."""
    minio_client = _minio()
    minio_client.complete_multipart_upload.side_effect = _s3_error(code)
    artifact = _upload_artifact()

    with (
        patch("app.artifacts.service.get_aim_artifact", AsyncMock(return_value=artifact)),
        pytest.raises(ValidationException),
    ):
        await complete_adapter_multipart_upload(
            _kube_client(),
            minio_client,
            _NAMESPACE,
            _NAME,
            CompleteMultipartUploadRequest(path="a.bin", upload_id="u1", parts=[{"number": 1, "etag": "e1"}]),
        )


@pytest.mark.asyncio
async def test_complete_multipart_upload_keeps_an_upstream_storage_failure_as_an_external_error():
    minio_client = _minio()
    minio_client.complete_multipart_upload.side_effect = _s3_error("InternalError")
    artifact = _upload_artifact()

    with (
        patch("app.artifacts.service.get_aim_artifact", AsyncMock(return_value=artifact)),
        pytest.raises(ExternalServiceError),
    ):
        await complete_adapter_multipart_upload(
            _kube_client(),
            minio_client,
            _NAMESPACE,
            _NAME,
            CompleteMultipartUploadRequest(path="a.bin", upload_id="u1", parts=[{"number": 1, "etag": "e1"}]),
        )


@pytest.mark.asyncio
async def test_complete_multipart_upload_reports_a_transport_failure_as_an_external_error():
    minio_client = _minio()
    minio_client.complete_multipart_upload.side_effect = ConnectionError("connection reset by peer")
    artifact = _upload_artifact()

    with (
        patch("app.artifacts.service.get_aim_artifact", AsyncMock(return_value=artifact)),
        pytest.raises(ExternalServiceError),
    ):
        await complete_adapter_multipart_upload(
            _kube_client(),
            minio_client,
            _NAMESPACE,
            _NAME,
            CompleteMultipartUploadRequest(path="a.bin", upload_id="u1", parts=[{"number": 1, "etag": "e1"}]),
        )


# ---------------------------------------------------------------------------
# Storage faults on AIWB's own credentials or bucket are upstream failures, not the caller's
# ---------------------------------------------------------------------------


async def _start_with(failure: Exception) -> None:
    minio_client = _minio()
    minio_client.create_multipart_upload.side_effect = failure
    await start_adapter_multipart_upload(
        _kube_client(), minio_client, _NAMESPACE, _NAME, StartMultipartUploadRequest(path="a")
    )


async def _sign_with(failure: Exception) -> None:
    minio_external = _externally_addressable_minio()
    minio_external.generate_presigned_multipart_part_url.side_effect = failure
    await sign_adapter_multipart_parts(
        _kube_client(),
        minio_external,
        _NAMESPACE,
        _NAME,
        SignMultipartPartsRequest(path="a", upload_id="u1", part_numbers=[1]),
    )


async def _complete_with(failure: Exception) -> None:
    minio_client = _minio()
    minio_client.complete_multipart_upload.side_effect = failure
    await complete_adapter_multipart_upload(
        _kube_client(),
        minio_client,
        _NAMESPACE,
        _NAME,
        CompleteMultipartUploadRequest(path="a", upload_id="u1", parts=[{"number": 1, "etag": "e1"}]),
    )


_MULTIPART_CALLS = [
    pytest.param(_start_with, id="start"),
    pytest.param(_sign_with, id="sign"),
    pytest.param(_complete_with, id="complete"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("call", _MULTIPART_CALLS)
@pytest.mark.parametrize("code", ["AccessDenied", "InvalidAccessKeyId", "SignatureDoesNotMatch", "NoSuchBucket"])
async def test_multipart_call_reports_a_fault_in_aiwbs_own_storage_access_as_an_external_error(
    call: Callable[[S3Error], Awaitable[None]], code: str
) -> None:
    """A wrong or expired AIWB credential must not read to the user as 'access denied to storage'."""
    with (
        patch("app.artifacts.service.get_aim_artifact", AsyncMock(return_value=_upload_artifact())),
        pytest.raises(ExternalServiceError),
    ):
        await call(_s3_error(code))


@pytest.mark.asyncio
@pytest.mark.parametrize("call", _MULTIPART_CALLS)
async def test_multipart_call_keeps_an_unknown_upload_as_not_found(
    call: Callable[[S3Error], Awaitable[None]],
) -> None:
    with (
        patch("app.artifacts.service.get_aim_artifact", AsyncMock(return_value=_upload_artifact())),
        pytest.raises(NotFoundException),
    ):
        await call(_s3_error("NoSuchUpload"))


# ---------------------------------------------------------------------------
# _abort_all_multipart_uploads: hooked into delete before the sweep
# ---------------------------------------------------------------------------


def test_abort_all_multipart_uploads_aborts_every_open_upload_under_the_prefix():
    minio_client = _minio()
    minio_client.list_multipart_uploads.return_value = [(f"{_PREFIX}a.bin", "u1"), (f"{_PREFIX}b.bin", "u2")]

    _abort_all_multipart_uploads(minio_client, _PREFIX)

    assert minio_client.abort_multipart_upload.call_args_list == [
        ((MINIO_BUCKET, f"{_PREFIX}a.bin", "u1"),),
        ((MINIO_BUCKET, f"{_PREFIX}b.bin", "u2"),),
    ]


def test_abort_all_multipart_uploads_tolerates_an_upload_that_already_finished():
    """A race with a client completing or aborting the same upload is not this sweep's failure."""
    minio_client = _minio()
    minio_client.list_multipart_uploads.return_value = [(f"{_PREFIX}a.bin", "u1")]
    minio_client.abort_multipart_upload.side_effect = _s3_error("NoSuchUpload")

    _abort_all_multipart_uploads(minio_client, _PREFIX)  # does not raise


def test_abort_all_multipart_uploads_propagates_other_storage_errors():
    minio_client = _minio()
    minio_client.list_multipart_uploads.return_value = [(f"{_PREFIX}a.bin", "u1")]
    minio_client.abort_multipart_upload.side_effect = _s3_error("SlowDown")

    with pytest.raises(S3Error):
        _abort_all_multipart_uploads(minio_client, _PREFIX)


if __name__ == "__main__":
    pytest.main(["-xvs", __file__])
