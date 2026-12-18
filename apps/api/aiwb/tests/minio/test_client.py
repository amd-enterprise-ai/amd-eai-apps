# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""
Tests for the MinioClient class and related functionality.
"""

import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import Request
from minio import Minio
from minio.datatypes import Object
from minio.deleteobjects import DeleteError, DeleteObject
from minio.error import S3Error

from api_common.exceptions import ExternalServiceError, NotFoundException, ValidationException
from app.minio import MinioClient, get_minio_client, get_minio_external_client
from app.minio.client import map_s3_error_to_domain_exception


def test_init_with_custom_values():
    """Test initialization with custom provided values."""
    client = MinioClient(host="custom_host", access_key="custom_access", secret_key="custom_secret")
    assert client.host == "custom_host"
    assert client.access_key == "custom_access"
    assert client.secret_key == "custom_secret"


def test_create_client_with_http_url():
    """Test client creation with HTTP URL."""
    with patch("app.minio.client.Minio") as mock_minio:
        client = MinioClient(host="http://localhost:9000", access_key="access_key", secret_key="secret_key")
        # Check that Minio was called with secure=False
        mock_minio.assert_called_once()
        args, kwargs = mock_minio.call_args
        assert kwargs.get("secure") is False


def test_create_client_with_https_url():
    """Test client creation with HTTPS URL."""
    with patch("app.minio.client.Minio") as mock_minio:
        client = MinioClient(host="https://localhost:9000", access_key="access_key", secret_key="secret_key")
        # Check that Minio was called with secure=True
        mock_minio.assert_called_once()
        args, kwargs = mock_minio.call_args
        assert kwargs.get("secure") is True


def test_missing_host():
    """Test client creation with missing host."""
    with patch.object(
        MinioClient,
        "create_client",
        side_effect=ValueError("MinIO configuration environment variables are not set: MINIO_URL"),
    ):
        with pytest.raises(ValueError) as exc_info:
            MinioClient(host="", access_key="access_key", secret_key="secret_key")
        assert "MinIO configuration environment variables are not set" in str(exc_info.value)


def test_missing_access_key():
    """Test client creation with missing access key."""
    with patch.object(
        MinioClient,
        "create_client",
        side_effect=ValueError("MinIO configuration environment variables are not set: MINIO_ACCESS_KEY"),
    ):
        with pytest.raises(ValueError) as exc_info:
            MinioClient(host="host", access_key="", secret_key="secret_key")
        assert "MinIO configuration environment variables are not set" in str(exc_info.value)


def test_missing_secret_key():
    """Test client creation with missing secret key."""
    with patch.object(
        MinioClient,
        "create_client",
        side_effect=ValueError("MinIO configuration environment variables are not set: MINIO_SECRET_KEY"),
    ):
        with pytest.raises(ValueError) as exc_info:
            MinioClient(host="host", access_key="access_key", secret_key="")
        assert "MinIO configuration environment variables are not set" in str(exc_info.value)


def test_upload_object():
    """Test uploading an object to MinIO."""
    client = MagicMock(spec=Minio)
    minio_client = MinioClient(host="http://localhost:9000", access_key="access_key", secret_key="secret_key")
    minio_client.client = client

    data = b"test data"
    minio_client.upload_object("bucket", "object", data)

    client.put_object.assert_called_once()
    args, kwargs = client.put_object.call_args
    assert args[0] == "bucket"
    assert args[1] == "object"
    assert kwargs["length"] == len(data)


def test_download_object():
    """Test downloading an object from MinIO."""
    client = MagicMock(spec=Minio)
    minio_client = MinioClient(host="http://localhost:9000", access_key="access_key", secret_key="secret_key")
    minio_client.client = client

    mock_response = MagicMock()
    mock_response.read.return_value = b"test data"
    client.get_object.return_value = mock_response

    result = minio_client.download_object("bucket", "object")

    client.get_object.assert_called_once_with("bucket", "object")
    assert result == b"test data"


def test_stream_object():
    """Test streaming an object from MinIO in chunks."""
    client = MagicMock(spec=Minio)
    minio_client = MinioClient(host="http://localhost:9000", access_key="access_key", secret_key="secret_key")
    minio_client.client = client

    mock_response = MagicMock()
    test_chunks = [b"chunk1", b"chunk2", b"chunk3"]
    mock_response.stream.return_value = iter(test_chunks)
    client.get_object.return_value = mock_response

    result = list(minio_client.stream_object("bucket", "object", chunk_size=8192))

    client.get_object.assert_called_once_with("bucket", "object")
    mock_response.stream.assert_called_once_with(8192)
    mock_response.close.assert_called_once()
    mock_response.release_conn.assert_called_once()
    assert result == test_chunks


def test_stream_object_custom_chunk_size():
    """Test streaming with custom chunk size."""
    client = MagicMock(spec=Minio)
    minio_client = MinioClient(host="http://localhost:9000", access_key="access_key", secret_key="secret_key")
    minio_client.client = client

    mock_response = MagicMock()
    test_chunks = [b"data"]
    mock_response.stream.return_value = iter(test_chunks)
    client.get_object.return_value = mock_response

    list(minio_client.stream_object("bucket", "object", chunk_size=65536))

    mock_response.stream.assert_called_once_with(65536)


def test_stream_object_cleanup_on_error():
    """Test that stream_object cleans up resources even on error."""
    client = MagicMock(spec=Minio)
    minio_client = MinioClient(host="http://localhost:9000", access_key="access_key", secret_key="secret_key")
    minio_client.client = client

    mock_response = MagicMock()

    def failing_stream(chunk_size):
        yield b"chunk1"
        raise RuntimeError("Streaming error")

    mock_response.stream.return_value = failing_stream(8192)
    client.get_object.return_value = mock_response

    with pytest.raises(RuntimeError, match="Streaming error"):
        list(minio_client.stream_object("bucket", "object"))

    # Verify cleanup happened despite error
    mock_response.close.assert_called_once()
    mock_response.release_conn.assert_called_once()


def test_delete_object():
    """Test deleting an object from MinIO."""
    client = MagicMock(spec=Minio)
    minio_client = MinioClient(host="http://localhost:9000", access_key="access_key", secret_key="secret_key")
    minio_client.client = client
    minio_client.delete_object("bucket", "object")
    client.remove_object.assert_called_once_with("bucket", "object")


def test_delete_objects():
    """Test deleting multiple objects from MinIO."""
    client = MagicMock(spec=Minio)
    object_names = ["prefix/1/2", "prefix/3"]
    objects = [Object("bucket", name) for name in object_names]
    delete_objects = [DeleteObject(name) for name in object_names]
    client.list_objects.return_value = objects
    # remove_objects returns a lazy generator (not a list); a successful delete
    # yields nothing. Mirror that here so the test exercises the real return type.
    client.remove_objects.return_value = iter([])
    minio_client = MinioClient(host="http://localhost:9000", access_key="access_key", secret_key="secret_key")
    minio_client.client = client
    minio_client.delete_objects("bucket", "prefix")
    client.list_objects.assert_called_once_with("bucket", "prefix", recursive=True)
    client.remove_objects.assert_called_once()
    # Check that the correct objects were passed to remove_objects
    assert client.remove_objects.call_count == 1
    assert client.remove_objects.call_args[0][0] == "bucket"
    assert set(obj.name for obj in client.remove_objects.call_args[0][1]) == set(obj.name for obj in delete_objects)


def test_delete_objects_raises_on_real_errors():
    """A genuine DeleteError yielded by remove_objects must surface as ExternalServiceError."""
    client = MagicMock(spec=Minio)
    objects = [Object("bucket", "prefix/1")]
    client.list_objects.return_value = objects
    client.remove_objects.return_value = iter(
        [DeleteError(code="AccessDenied", message="denied", name="prefix/1", version_id=None)]
    )
    minio_client = MinioClient(host="http://localhost:9000", access_key="access_key", secret_key="secret_key")
    minio_client.client = client
    with pytest.raises(ExternalServiceError):
        minio_client.delete_objects("bucket", "prefix")


def test_get_minio_client_returns_client():
    """Test that get_minio_client returns the client from app.state."""
    mock_client = MagicMock(spec=MinioClient)
    mock_request = MagicMock(spec=Request)
    mock_request.app.state.minio_client = mock_client

    client = get_minio_client(mock_request)
    assert client is mock_client


def test_get_minio_client_missing_client():
    """Storage that was never configured is reported as the same upstream failure as storage that
    refuses or cannot be reached, so routes answer with their documented 502 rather than a 500."""
    mock_request = MagicMock(spec=Request)
    mock_request.app.state.minio_client = None

    with pytest.raises(ExternalServiceError) as exc_info:
        get_minio_client(mock_request)
    assert "Object storage is not available" in str(exc_info.value)


def test_get_minio_client_no_attribute():
    """Test that get_minio_client raises an exception when minio_client attribute doesn't exist."""
    mock_request = MagicMock(spec=Request)
    # Remove the minio_client attribute
    if hasattr(mock_request.app.state, "minio_client"):
        delattr(mock_request.app.state, "minio_client")

    with pytest.raises(ExternalServiceError) as exc_info:
        get_minio_client(mock_request)
    assert "Object storage is not available" in str(exc_info.value)


def test_get_minio_external_client_missing_client():
    """The presigning client reports its absence the same way, so a route resolving both fails
    identically whichever one is missing."""
    mock_request = MagicMock(spec=Request)
    mock_request.app.state.minio_external_client = None

    with pytest.raises(ExternalServiceError) as exc_info:
        get_minio_external_client(mock_request)
    assert "Object storage is not available" in str(exc_info.value)


def test_stream_object_retries_on_transient_connection_error():
    """Test that stream_object retries get_object on transient S3 errors."""
    client = MagicMock(spec=Minio)
    minio_client = MinioClient(host="http://localhost:9000", access_key="access_key", secret_key="secret_key")
    minio_client.client = client

    mock_response = MagicMock()
    mock_response.stream.return_value = iter([b"data"])

    transient_error = S3Error("ServiceUnavailable", "Service unavailable", "resource", "request_id", "host_id", "url")
    client.get_object.side_effect = [transient_error, mock_response]

    with (
        patch("app.minio.client.MINIO_MIN_WAIT", 0),
        patch("app.minio.client.MINIO_MAX_WAIT", 0),
        patch("app.minio.client.MINIO_MAX_ATTEMPTS", 3),
    ):
        result = list(minio_client.stream_object("bucket", "object"))

    assert client.get_object.call_count == 2
    assert result == [b"data"]


def test_stream_object_raises_after_max_retries():
    """Test that stream_object raises after exhausting all retry attempts."""
    client = MagicMock(spec=Minio)
    minio_client = MinioClient(host="http://localhost:9000", access_key="access_key", secret_key="secret_key")
    minio_client.client = client

    transient_error = S3Error("ServiceUnavailable", "Service unavailable", "resource", "request_id", "host_id", "url")
    client.get_object.side_effect = transient_error

    with (
        patch("app.minio.client.MINIO_MIN_WAIT", 0),
        patch("app.minio.client.MINIO_MAX_WAIT", 0),
        patch("app.minio.client.MINIO_MAX_ATTEMPTS", 2),
    ):
        with pytest.raises(S3Error):
            list(minio_client.stream_object("bucket", "object"))

    assert client.get_object.call_count == 2


def test_stat_object():
    """Test stat_object delegates to the underlying minio client."""
    client = MagicMock(spec=Minio)
    minio_client = MinioClient(host="http://localhost:9000", access_key="access_key", secret_key="secret_key")
    minio_client.client = client

    mock_stat = MagicMock()
    mock_stat.size = 1024
    client.stat_object.return_value = mock_stat

    result = minio_client.stat_object("bucket", "object")

    client.stat_object.assert_called_once_with("bucket", "object")
    assert result.size == 1024


def test_get_object_sizes():
    """Object listing exposes authoritative sizes by object name."""
    client = MagicMock(spec=Minio)
    first = Object("bucket", "prefix/first.jsonl", size=128)
    second = Object("bucket", "prefix/second.jsonl", size=256)
    client.list_objects.return_value = iter([first, second])
    minio_client = MinioClient(host="http://localhost:9000", access_key="access_key", secret_key="secret_key")
    minio_client.client = client

    result = minio_client.get_object_sizes("bucket", "prefix/")

    assert result == {
        "prefix/first.jsonl": 128,
        "prefix/second.jsonl": 256,
    }
    client.list_objects.assert_called_once_with("bucket", prefix="prefix/", recursive=True)


def test_generate_presigned_download_url():
    """Test generate_presigned_download_url delegates to the underlying minio client."""
    client = MagicMock(spec=Minio)
    minio_client = MinioClient(host="http://localhost:9000", access_key="access_key", secret_key="secret_key")
    minio_client.client = client
    client.presigned_get_object.return_value = "https://storage.example.com/presigned"

    expires = datetime.timedelta(minutes=15)
    result = minio_client.generate_presigned_download_url("bucket", "object", expires)

    client.presigned_get_object.assert_called_once_with("bucket", "object", expires=expires, request_date=None)
    assert result == "https://storage.example.com/presigned"


def test_presigned_urls_carry_the_signing_instant_they_are_given():
    """A signature's life runs from a timestamp inside it, so a caller minting a batch must be able
    to fix that timestamp — otherwise every URL takes its own reading and the batch has no single
    deadline. Uploads route around presigned_put_object, which exposes no such parameter."""
    client = MagicMock(spec=Minio)
    minio_client = MinioClient(host="http://localhost:9000", access_key="access_key", secret_key="secret_key")
    minio_client.client = client

    expires = datetime.timedelta(minutes=15)
    signed_at = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)

    minio_client.generate_presigned_upload_url("bucket", "object", expires, request_date=signed_at)
    minio_client.generate_presigned_download_url("bucket", "object", expires, request_date=signed_at)

    client.get_presigned_url.assert_called_once_with("PUT", "bucket", "object", expires, request_date=signed_at)
    client.presigned_get_object.assert_called_once_with("bucket", "object", expires=expires, request_date=signed_at)


def test_create_multipart_upload():
    """create_multipart_upload starts an upload and returns its ID."""
    client = MagicMock(spec=Minio)
    client._create_multipart_upload.return_value = "upload-id-1"
    minio_client = MinioClient(host="http://localhost:9000", access_key="access_key", secret_key="secret_key")
    minio_client.client = client

    result = minio_client.create_multipart_upload("bucket", "object")

    assert result == "upload-id-1"
    client._create_multipart_upload.assert_called_once_with("bucket", "object", headers={})


def test_generate_presigned_multipart_part_url():
    """Part URLs are signed with partNumber and uploadId as extra query parameters."""
    client = MagicMock(spec=Minio)
    client.get_presigned_url.return_value = "https://storage.example.com/presigned-part"
    minio_client = MinioClient(host="http://localhost:9000", access_key="access_key", secret_key="secret_key")
    minio_client.client = client

    expires = datetime.timedelta(minutes=15)
    signed_at = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
    result = minio_client.generate_presigned_multipart_part_url(
        "bucket", "object", "upload-id-1", 3, expires, request_date=signed_at
    )

    assert result == "https://storage.example.com/presigned-part"
    client.get_presigned_url.assert_called_once_with(
        "PUT",
        "bucket",
        "object",
        expires,
        request_date=signed_at,
        extra_query_params={"partNumber": "3", "uploadId": "upload-id-1"},
    )


def test_complete_multipart_upload():
    """complete_multipart_upload turns (number, etag) pairs into the SDK's Part objects."""
    client = MagicMock(spec=Minio)
    minio_client = MinioClient(host="http://localhost:9000", access_key="access_key", secret_key="secret_key")
    minio_client.client = client

    minio_client.complete_multipart_upload("bucket", "object", "upload-id-1", [(1, "etag-1"), (2, "etag-2")])

    client._complete_multipart_upload.assert_called_once()
    call_args = client._complete_multipart_upload.call_args
    assert call_args.args[0] == "bucket"
    assert call_args.args[1] == "object"
    assert call_args.args[2] == "upload-id-1"
    parts = call_args.args[3]
    assert [(part.part_number, part.etag) for part in parts] == [(1, "etag-1"), (2, "etag-2")]


def test_abort_multipart_upload():
    """abort_multipart_upload delegates to the underlying SDK call."""
    client = MagicMock(spec=Minio)
    minio_client = MinioClient(host="http://localhost:9000", access_key="access_key", secret_key="secret_key")
    minio_client.client = client

    minio_client.abort_multipart_upload("bucket", "object", "upload-id-1")

    client._abort_multipart_upload.assert_called_once_with("bucket", "object", "upload-id-1")


def test_list_multipart_uploads_pages_through_results():
    """Listing follows the key/upload-id marker pair across pages and keeps only uploads under the prefix."""
    client = MagicMock(spec=Minio)
    minio_client = MinioClient(host="http://localhost:9000", access_key="access_key", secret_key="secret_key")
    minio_client.client = client

    first_page = SimpleNamespace(
        uploads=[
            SimpleNamespace(object_name="prefix/a", upload_id="upload-a"),
            SimpleNamespace(object_name="other/c", upload_id="upload-c"),
        ],
        is_truncated=True,
        next_key_marker="prefix/a",
        next_upload_id_marker="upload-a",
    )
    second_page = SimpleNamespace(
        uploads=[SimpleNamespace(object_name="prefix/b", upload_id="upload-b")],
        is_truncated=False,
        next_key_marker=None,
        next_upload_id_marker=None,
    )
    client._list_multipart_uploads.side_effect = [first_page, second_page]

    result = minio_client.list_multipart_uploads("bucket", "prefix/")

    assert result == [("prefix/a", "upload-a"), ("prefix/b", "upload-b")]
    assert client._list_multipart_uploads.call_count == 2
    client._list_multipart_uploads.assert_any_call("bucket", key_marker=None, upload_id_marker=None)
    client._list_multipart_uploads.assert_any_call("bucket", key_marker="prefix/a", upload_id_marker="upload-a")


def _page(uploads: list[tuple[str, str]], *, truncated: bool, next_key_marker: str | None) -> SimpleNamespace:
    """A page as minio-py 7.2.20 builds it: the next upload ID marker is never readable."""
    return SimpleNamespace(
        uploads=[SimpleNamespace(object_name=name, upload_id=upload_id) for name, upload_id in uploads],
        is_truncated=truncated,
        next_key_marker=next_key_marker,
        next_upload_id_marker=None,
    )


def _minio_client_with_pages(*pages: SimpleNamespace) -> tuple[MinioClient, MagicMock]:
    client = MagicMock(spec=Minio)
    minio_client = MinioClient(host="http://localhost:9000", access_key="access_key", secret_key="secret_key")
    minio_client.client = client
    client._list_multipart_uploads.side_effect = list(pages)
    return minio_client, client


def test_list_multipart_uploads_resumes_after_the_last_upload_when_the_sdk_omits_the_id_marker():
    """Resuming from the key alone would skip the rest of a key's uploads that straddle the page boundary."""
    minio_client, client = _minio_client_with_pages(
        _page([("prefix/a", "upload-a1")], truncated=True, next_key_marker="prefix/a"),
        _page([("prefix/a", "upload-a2")], truncated=False, next_key_marker=None),
    )

    result = minio_client.list_multipart_uploads("bucket", "prefix/")

    assert result == [("prefix/a", "upload-a1"), ("prefix/a", "upload-a2")]
    client._list_multipart_uploads.assert_any_call("bucket", key_marker="prefix/a", upload_id_marker="upload-a1")


def test_list_multipart_uploads_fails_when_a_truncated_page_has_no_next_key_marker():
    """A partial list would let the caller abort some uploads and then discard the record needed to find the rest."""
    minio_client, client = _minio_client_with_pages(
        _page([("prefix/a", "upload-a")], truncated=True, next_key_marker=None),
    )

    with pytest.raises(ExternalServiceError):
        minio_client.list_multipart_uploads("bucket", "prefix/")

    assert client._list_multipart_uploads.call_count == 1


def test_list_multipart_uploads_fails_when_a_truncated_page_has_an_empty_next_key_marker():
    minio_client, client = _minio_client_with_pages(
        _page([], truncated=True, next_key_marker=""),
    )

    with pytest.raises(ExternalServiceError):
        minio_client.list_multipart_uploads("bucket", "prefix/")

    assert client._list_multipart_uploads.call_count == 1


def test_list_multipart_uploads_fails_rather_than_repeat_a_page_it_already_resumed_from():
    stuck_page = _page([("prefix/a", "upload-a")], truncated=True, next_key_marker="prefix/a")
    minio_client, client = _minio_client_with_pages(stuck_page, stuck_page, stuck_page)

    with pytest.raises(ExternalServiceError):
        minio_client.list_multipart_uploads("bucket", "prefix/")

    assert client._list_multipart_uploads.call_count == 2


def _s3_error(code: str) -> S3Error:
    return S3Error(
        code=code,
        message=code,
        resource="/bucket/object",
        request_id="request123",
        host_id="host123",
        response=MagicMock(status=400),
    )


@pytest.mark.parametrize(
    "code",
    ["InvalidPart", "InvalidPartOrder", "EntityTooSmall", "EntityTooLarge", "InvalidArgument"],
)
def test_map_s3_error_treats_what_the_caller_sent_as_a_validation_error(code: str) -> None:
    assert isinstance(map_s3_error_to_domain_exception(_s3_error(code), "ctx"), ValidationException)


def test_map_s3_error_treats_an_unknown_multipart_upload_as_not_found():
    assert isinstance(map_s3_error_to_domain_exception(_s3_error("NoSuchUpload"), "ctx"), NotFoundException)


@pytest.mark.parametrize("code", ["InternalError", "SlowDown", "ServiceUnavailable"])
def test_map_s3_error_keeps_upstream_failures_as_external_service_errors(code: str) -> None:
    assert isinstance(map_s3_error_to_domain_exception(_s3_error(code), "ctx"), ExternalServiceError)


if __name__ == "__main__":
    pytest.main(["-xvs", __file__])
