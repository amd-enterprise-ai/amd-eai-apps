# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Unit tests for exporting an artifact as a zip.

Every refusal export makes comes from the lookup shared with download, so the cases here cover the
ones that matter for a stream (refused before the first byte) and leave the full matrix to the
download tests, which run the same code.
"""

import asyncio
import datetime
import gc
import importlib
import io
import json
import random
import struct
import threading
import time
import zipfile
import zlib
from collections.abc import Iterator
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml
from minio import Minio
from starlette.requests import ClientDisconnect
from starlette.responses import StreamingResponse
from starlette.types import Message

from api_common.exceptions import ConflictException, NotFoundException
from app.aims.crds import AIMArtifactResource, AIMArtifactSpec, AIMArtifactStatusFields
from app.artifacts import config, service
from app.artifacts.manifest import ADAPTER_MANIFEST_FILENAME, AdapterManifest
from app.artifacts.service import ExportBusyException, export_project_artifact
from app.dispatch.crds import K8sMetadata
from app.dispatch.kube_client import KubernetesClient
from app.minio import MinioClient
from app.minio.config import MINIO_BUCKET
from app.workloads.constants import (
    DESCRIPTION_ANNOTATION,
    DISPLAY_NAME_ANNOTATION,
    TRAINING_DATASETS_ANNOTATION,
    TRAINING_HYPERPARAMETERS_ANNOTATION,
)

_NAMESPACE = "test-namespace"
_PREFIX = f"{_NAMESPACE}/adapters/a-1/"
_URI = f"s3://{MINIO_BUCKET}/{_PREFIX}"

_HYPERPARAMETERS = {
    "batchSize": 8,
    "epochs": 3,
    "learningRate": 1.0,
    "lora": {"rank": 16, "alpha": 32, "dropout": 0.05},
}
_DATASETS = [{"id": "4d6f0f0a-1111-2222-3333-444455556666", "name": "support-chats"}]

_FILES = {
    "adapter_config.json": b'{"r": 16}',
    "adapter_model.safetensors": b"\x00" * 100_000 + bytes(range(256)) * 40,
}


def _artifact(
    name: str = "a-1",
    source_uri: str = _URI,
    model_id: str | None = "org/my-adapter",
    annotations: dict[str, str] | None = None,
    created: datetime.datetime | None = None,
) -> AIMArtifactResource:
    return AIMArtifactResource(
        metadata=K8sMetadata(
            name=name,
            namespace=_NAMESPACE,
            labels={"app.kubernetes.io/managed-by": "aiwb"},
            annotations=annotations or {},
            creation_timestamp=created,
        ),
        spec=AIMArtifactSpec(
            type="adapter",
            source_uri=source_uri,
            model_id=model_id,
            compatible_with=["org/base-model"],
            rank=16,
        ),
        status=AIMArtifactStatusFields(),
    )


_STORED_AT = datetime.datetime(2025, 3, 14, 9, 26, 52, tzinfo=datetime.UTC)


def _storage(
    files: dict[str, bytes],
    fail_on: str | None = None,
    modified: dict[str, datetime.datetime] | None = None,
    report_sizes: bool = True,
) -> MagicMock:
    """A storage client listing ``files`` under the prefix and streaming their bytes in two chunks.

    ``fail_on`` names a file whose read fails after its first chunk, as storage dropping mid-transfer.
    ``modified`` gives the time storage reports for a file; the rest were written at ``_STORED_AT``.
    ``report_sizes=False`` has storage list every object without a size.
    """
    client = MagicMock(spec=MinioClient)
    client.client = MagicMock(spec=Minio)
    client.client.list_objects.return_value = [
        SimpleNamespace(
            object_name=f"{_PREFIX}{path}",
            size=len(data) if report_sizes else None,
            last_modified=(modified or {}).get(path, _STORED_AT),
        )
        for path, data in files.items()
    ]

    def stream(bucket: str, key: str, chunk_size: int = 8192) -> Iterator[bytes]:
        path = key.removeprefix(_PREFIX)
        data = files[path]
        half = len(data) // 2
        try:
            client.chunks_read += 1
            yield data[:half]
            if path == fail_on:
                raise OSError("connection reset by storage")
            client.chunks_read += 1
            yield data[half:]
        finally:
            client.streams_closed.append(path)

    client.streams_closed = []
    client.chunks_read = 0
    client.stream_object.side_effect = stream
    return client


async def _export(
    artifact: AIMArtifactResource | None,
    minio_client: MagicMock,
    name: str = "a-1",
    namespace: str = _NAMESPACE,
) -> StreamingResponse:
    with patch("app.artifacts.service.get_aim_artifact", AsyncMock(return_value=artifact)):
        return await export_project_artifact(
            kube_client=AsyncMock(spec=KubernetesClient),
            minio_client=minio_client,
            namespace=namespace,
            name=name,
        )


async def _body(response: StreamingResponse) -> bytes:
    return b"".join([chunk async for chunk in response.body_iterator])  # type: ignore[misc]


async def _archive(response: StreamingResponse) -> zipfile.ZipFile:
    return zipfile.ZipFile(io.BytesIO(await _body(response)))


def _free_slots() -> int:
    """How many slots could be taken right now, found by taking and returning them."""
    taken = 0
    while taken <= service.MAX_CONCURRENT_EXPORTS and service._export_slots.acquire(blocking=False):
        taken += 1
    for _ in range(taken):
        service._export_slots.release()
    return taken


def _scope(spec_version: str) -> dict[str, object]:
    return {"type": "http", "asgi": {"spec_version": spec_version}}


@pytest.fixture(autouse=True)
def _fresh_export_slots() -> Iterator[None]:
    """Each test starts with every slot free, whatever a failing test left behind."""
    with patch.object(service, "_export_slots", threading.BoundedSemaphore(service.MAX_CONCURRENT_EXPORTS)):
        yield


@pytest.mark.asyncio
async def test_export_puts_every_file_under_one_folder_named_for_the_artifact() -> None:
    """Extracting the archive gives a single directory, so the caller never has to know to make one."""
    archive = await _archive(await _export(_artifact(), _storage(_FILES)))

    assert archive.testzip() is None
    assert {info.filename for info in archive.infolist()} == {
        f"a-1/{path}" for path in (*_FILES, ADAPTER_MANIFEST_FILENAME)
    }


@pytest.mark.asyncio
async def test_export_returns_the_stored_bytes() -> None:
    archive = await _archive(await _export(_artifact(), _storage(_FILES)))

    for path, data in _FILES.items():
        assert archive.read(f"a-1/{path}") == data


@pytest.mark.asyncio
async def test_export_compresses_what_it_carries() -> None:
    archive = await _archive(await _export(_artifact(), _storage(_FILES)))

    weights = archive.getinfo("a-1/adapter_model.safetensors")
    assert weights.compress_type == zipfile.ZIP_DEFLATED
    assert weights.compress_size < weights.file_size


def _wordy_bytes(length: int) -> bytes:
    """Text-like bytes that deflate differently at different levels, unlike a run of one byte."""
    rng = random.Random(7)
    words = [bytes(rng.choices(b"abcdefghijklmnopqrstuvwxyz", k=rng.randint(3, 9))) for _ in range(2000)]
    return b" ".join(rng.choices(words, k=length // 5))[:length]


def _deflated_size(data: bytes, level: int) -> int:
    compressor = zlib.compressobj(level, zlib.DEFLATED, -zlib.MAX_WBITS)
    return len(compressor.compress(data) + compressor.flush())


@pytest.mark.asyncio
async def test_export_compresses_at_the_level_chosen_for_it() -> None:
    """Level 1 is a deliberate trade of a little size for half the CPU on the API pod, so a different
    level would still produce a valid archive and has to be caught by the size it produces."""
    data = _wordy_bytes(300_000)
    assert _deflated_size(data, 1) != _deflated_size(data, 6), "the fixture cannot tell the levels apart"

    archive = await _archive(await _export(_artifact(), _storage({**_FILES, "adapter_model.safetensors": data})))

    assert service.EXPORT_COMPRESSION_LEVEL == 1
    assert archive.getinfo("a-1/adapter_model.safetensors").compress_size == _deflated_size(data, 1)


@pytest.mark.asyncio
async def test_export_reads_storage_in_large_chunks() -> None:
    """The default read size would pull a multi-GB weights file eight kilobytes at a time."""
    storage = _storage(_FILES)

    await _body(await _export(_artifact(), storage))

    assert storage.stream_object.call_count == len(_FILES)
    for call in storage.stream_object.call_args_list:
        assert call.kwargs["chunk_size"] == service._EXPORT_CHUNK_BYTES
    assert service._EXPORT_CHUNK_BYTES >= 1024 * 1024


def test_export_hands_out_the_archive_while_a_file_is_still_being_read() -> None:
    """Holding the output until a file ends would buffer a multi-GB weights file in the API pod's memory."""
    weights = random.Random(11).randbytes(400_000)
    storage = _storage({"adapter_model.safetensors": weights})
    chunks = service._zip_chunks(
        storage,
        MINIO_BUCKET,
        _PREFIX,
        "a-1",
        [service._StoredFile("adapter_model.safetensors", len(weights))],
        None,
        None,
    )

    first = next(chunks)

    assert first
    # Only the first half of the file has been read, so the second is still in storage.
    assert storage.chunks_read == 1
    chunks.close()


@pytest.mark.asyncio
async def test_export_dates_each_file_by_when_it_was_stored() -> None:
    """Extracting the archive should not stamp every file with the zip format's earliest date, 1980."""
    earlier = datetime.datetime(2024, 12, 31, 23, 59, 58, tzinfo=datetime.UTC)
    storage = _storage(_FILES, modified={"adapter_config.json": earlier})

    archive = await _archive(await _export(_artifact(), storage))

    assert archive.getinfo("a-1/adapter_config.json").date_time == (2024, 12, 31, 23, 59, 58)
    assert archive.getinfo("a-1/adapter_model.safetensors").date_time == (2025, 3, 14, 9, 26, 52)


@pytest.mark.asyncio
async def test_export_writes_stored_times_in_utc() -> None:
    """A zip records wall-clock time without a zone, so an offset time is converted rather than copied."""
    offset = datetime.timezone(datetime.timedelta(hours=5))
    stored = datetime.datetime(2025, 3, 14, 9, 0, 0, tzinfo=offset)
    storage = _storage(_FILES, modified={"adapter_config.json": stored})

    archive = await _archive(await _export(_artifact(), storage))

    assert archive.getinfo("a-1/adapter_config.json").date_time == (2025, 3, 14, 4, 0, 0)


@pytest.fixture
def _clock_behind_utc(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A local zone that is not UTC, so a naive time read as local would come out hours off."""
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.asyncio
@pytest.mark.usefixtures("_clock_behind_utc")
async def test_export_reads_a_time_without_a_zone_as_utc() -> None:
    """Storage or Kubernetes can report a naive time, which is UTC by their convention and not the server's zone."""
    naive = datetime.datetime(2025, 3, 14, 9, 26, 52)
    created = datetime.datetime(2025, 1, 2, 3, 4, 6)
    storage = _storage(_FILES, modified={"adapter_config.json": naive})

    archive = await _archive(await _export(_artifact(created=created), storage))

    assert archive.getinfo("a-1/adapter_config.json").date_time == (2025, 3, 14, 9, 26, 52)
    assert archive.getinfo(f"a-1/{ADAPTER_MANIFEST_FILENAME}").date_time == (2025, 1, 2, 3, 4, 6)


@pytest.mark.asyncio
async def test_export_dates_the_generated_manifest_by_when_the_adapter_was_registered() -> None:
    created = datetime.datetime(2025, 1, 2, 3, 4, 6, tzinfo=datetime.UTC)

    archive = await _archive(await _export(_artifact(created=created), _storage(_FILES)))

    assert archive.getinfo(f"a-1/{ADAPTER_MANIFEST_FILENAME}").date_time == (2025, 1, 2, 3, 4, 6)


@pytest.mark.asyncio
async def test_export_dates_a_file_older_than_the_zip_format_allows_at_its_earliest_date() -> None:
    ancient = datetime.datetime(1970, 6, 1, tzinfo=datetime.UTC)
    storage = _storage(_FILES, modified={"adapter_config.json": ancient})

    archive = await _archive(await _export(_artifact(), storage))

    assert archive.getinfo("a-1/adapter_config.json").date_time == (1980, 1, 1, 0, 0, 0)


@pytest.mark.asyncio
async def test_export_dates_the_manifest_by_the_export_when_the_adapter_records_no_creation_time() -> None:
    # A zip stores time in two-second steps, rounding down.
    before = datetime.datetime.now(tz=datetime.UTC).replace(microsecond=0) - datetime.timedelta(seconds=2)

    archive = await _archive(await _export(_artifact(), _storage(_FILES)))

    stamp = datetime.datetime(*archive.getinfo(f"a-1/{ADAPTER_MANIFEST_FILENAME}").date_time, tzinfo=datetime.UTC)
    assert before <= stamp <= before + datetime.timedelta(minutes=1)


@pytest.mark.asyncio
async def test_export_keeps_the_paths_of_nested_files() -> None:
    files = {**_FILES, "extras/notes/README.md": b"hello"}
    archive = await _archive(await _export(_artifact(), _storage(files)))

    assert archive.read("a-1/extras/notes/README.md") == b"hello"


@pytest.mark.asyncio
async def test_export_manifest_carries_what_the_workbench_holds() -> None:
    annotations = {
        DISPLAY_NAME_ANNOTATION: "Support tone",
        DESCRIPTION_ANNOTATION: "Tuned on support chats",
        TRAINING_HYPERPARAMETERS_ANNOTATION: json.dumps(_HYPERPARAMETERS),
        TRAINING_DATASETS_ANNOTATION: json.dumps(_DATASETS),
    }
    archive = await _archive(await _export(_artifact(annotations=annotations), _storage(_FILES)))

    manifest = yaml.safe_load(archive.read(f"a-1/{ADAPTER_MANIFEST_FILENAME}"))
    assert manifest == {
        "modelId": "org/my-adapter",
        "compatibleWith": ["org/base-model"],
        "rank": 16,
        "displayName": "Support tone",
        "description": "Tuned on support chats",
        "hyperparameters": _HYPERPARAMETERS,
        "trainingDatasets": _DATASETS,
    }
    # What an export writes is what an import reads back.
    assert AdapterManifest.model_validate(manifest).hyperparameters is not None


@pytest.mark.asyncio
async def test_export_manifest_of_an_adapter_without_training_records_names_none() -> None:
    archive = await _archive(await _export(_artifact(), _storage(_FILES)))

    manifest = yaml.safe_load(archive.read(f"a-1/{ADAPTER_MANIFEST_FILENAME}"))
    assert manifest == {"modelId": "org/my-adapter", "compatibleWith": ["org/base-model"], "rank": 16}


@pytest.mark.asyncio
async def test_export_manifest_keeps_the_nulls_of_a_full_parameter_run() -> None:
    """A manifest that drops a null field would no longer validate, so the export could not be re-read."""
    hyperparameters = {"batchSize": 8, "epochs": None, "learningRate": None, "lora": None}
    annotations = {TRAINING_HYPERPARAMETERS_ANNOTATION: json.dumps(hyperparameters)}
    archive = await _archive(await _export(_artifact(annotations=annotations), _storage(_FILES)))

    manifest = yaml.safe_load(archive.read(f"a-1/{ADAPTER_MANIFEST_FILENAME}"))
    assert manifest["hyperparameters"] == hyperparameters
    assert AdapterManifest.model_validate(manifest).hyperparameters.lora is None  # type: ignore[union-attr]


@pytest.mark.asyncio
async def test_export_leaves_out_training_records_it_cannot_read() -> None:
    """The weights are what was asked for; a garbled provenance annotation must not fail the export."""
    annotations = {TRAINING_HYPERPARAMETERS_ANNOTATION: "{not json", TRAINING_DATASETS_ANNOTATION: '{"id": 1}'}
    archive = await _archive(await _export(_artifact(annotations=annotations), _storage(_FILES)))

    manifest = yaml.safe_load(archive.read(f"a-1/{ADAPTER_MANIFEST_FILENAME}"))
    assert "hyperparameters" not in manifest
    assert "trainingDatasets" not in manifest


@pytest.mark.asyncio
async def test_export_replaces_the_stored_manifest() -> None:
    stored = yaml.safe_dump({"modelId": "stale/identity-only"}).encode()
    files = {**_FILES, ADAPTER_MANIFEST_FILENAME: stored}
    archive = await _archive(await _export(_artifact(), _storage(files)))

    names = [info.filename for info in archive.infolist()]
    assert names.count(f"a-1/{ADAPTER_MANIFEST_FILENAME}") == 1
    assert yaml.safe_load(archive.read(f"a-1/{ADAPTER_MANIFEST_FILENAME}"))["modelId"] == "org/my-adapter"


@pytest.mark.asyncio
async def test_export_keeps_a_manifest_nested_below_the_prefix() -> None:
    """Only the root manifest is AIWB's; a nested one is the caller's file like any other."""
    files = {**_FILES, f"extras/{ADAPTER_MANIFEST_FILENAME}": b"mine: true\n"}
    archive = await _archive(await _export(_artifact(), _storage(files)))

    assert archive.read(f"a-1/extras/{ADAPTER_MANIFEST_FILENAME}") == b"mine: true\n"


@pytest.mark.asyncio
async def test_export_of_an_adapter_naming_no_model_serves_the_stored_manifest() -> None:
    """A manifest requires a model id and none is invented, so the stored manifest stays as it is."""
    stored = yaml.safe_dump({"modelId": "engine/produced", "compatibleWith": ["org/base-model"]}).encode()
    files = {**_FILES, ADAPTER_MANIFEST_FILENAME: stored}
    archive = await _archive(await _export(_artifact(model_id=None), _storage(files)))

    assert archive.read(f"a-1/{ADAPTER_MANIFEST_FILENAME}") == stored


@pytest.mark.asyncio
async def test_export_of_an_adapter_naming_no_model_and_storing_no_manifest_has_none() -> None:
    archive = await _archive(await _export(_artifact(model_id=None), _storage(_FILES)))

    assert f"a-1/{ADAPTER_MANIFEST_FILENAME}" not in archive.namelist()


@pytest.mark.asyncio
async def test_export_response_is_a_no_store_attachment_named_for_the_display_name() -> None:
    annotations = {DISPLAY_NAME_ANNOTATION: "Support Tone v2"}
    response = await _export(_artifact(annotations=annotations), _storage(_FILES))

    assert response.media_type == "application/zip"
    assert response.headers["content-disposition"] == 'attachment; filename="support-tone-v2.zip"'
    assert response.headers["cache-control"] == "no-store"
    # The size is not known when the response starts, so none is promised.
    assert "content-length" not in response.headers


@pytest.mark.asyncio
@pytest.mark.parametrize("display_name", [None, "", "支持语气"])
async def test_export_falls_back_to_the_resource_name_when_the_display_name_has_no_plain_slug(
    display_name: str | None,
) -> None:
    annotations = {DISPLAY_NAME_ANNOTATION: display_name} if display_name is not None else {}
    response = await _export(_artifact(annotations=annotations), _storage(_FILES))

    assert response.headers["content-disposition"] == 'attachment; filename="a-1.zip"'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("display_name", "expected_filename"),
    [
        ("My_Adapter v2", "my_adapter-v2.zip"),
        ('a"b', "a-b.zip"),
        ("x\r\nSet-Cookie: y", "x-set-cookie-y.zip"),
        ("../etc;passwd", "etc-passwd.zip"),
        # Nothing of this survives as a slug, so the resource name stands in.
        ('"', "a-1.zip"),
    ],
)
async def test_export_filename_cannot_break_out_of_the_content_disposition_header(
    display_name: str, expected_filename: str
) -> None:
    """The display name is typed by a user and is echoed into a response header.

    A quote would end the filename early and a line break would start another header, so only a plain
    slug may reach it.
    """
    annotations = {DISPLAY_NAME_ANNOTATION: display_name}
    response = await _export(_artifact(annotations=annotations), _storage(_FILES))

    value = response.headers["content-disposition"]
    assert value == f'attachment; filename="{expected_filename}"'
    assert not {"\r", "\n"} & set(value)
    assert value.count('"') == 2
    assert [name for name, _ in response.raw_headers if name == b"set-cookie"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("display_name", "expected_slug"),
    [
        pytest.param("x" * 500, "x" * service.EXPORT_FILENAME_SLUG_MAX_LENGTH, id="one-long-word"),
        # Cutting lands on the separator, which a slug does not end with.
        pytest.param(
            "x" * (service.EXPORT_FILENAME_SLUG_MAX_LENGTH - 1) + " tail",
            "x" * (service.EXPORT_FILENAME_SLUG_MAX_LENGTH - 1),
            id="cut-at-a-separator",
        ),
        # Not ASCII beyond the cut still reads as not a plain slug, so it is not truncated into one.
        pytest.param("x" * service.EXPORT_FILENAME_SLUG_MAX_LENGTH + "支持", "", id="not-ascii-past-the-cut"),
    ],
)
async def test_export_filename_stays_within_a_bounded_length(display_name: str, expected_slug: str) -> None:
    """The display name has no length limit, and the filename is echoed into a response header."""
    annotations = {DISPLAY_NAME_ANNOTATION: display_name}
    response = await _export(_artifact(annotations=annotations), _storage(_FILES))

    assert response.headers["content-disposition"] == f'attachment; filename="{expected_slug or "a-1"}.zip"'


@pytest.mark.asyncio
async def test_export_declares_a_weights_entry_zip64_before_its_size_is_known() -> None:
    """A weights file can pass 4 GiB and its size is unknown when its header is written.

    Without a zip64 extra field in the local header, a file that outgrows the classic limit makes
    ``zipfile`` fail mid-stream, after the 200 was sent. A small entry shows the choice was made,
    because the header is what carries it and the header is written before any byte of the file.
    """
    archive_bytes = await _body(await _export(_artifact(), _storage(_FILES)))
    archive = zipfile.ZipFile(io.BytesIO(archive_bytes))

    weights = archive.getinfo("a-1/adapter_model.safetensors")
    # Local file header: 30 fixed bytes, then the name and the extra field, whose lengths sit at offset 26.
    name_length, extra_length = struct.unpack_from("<HH", archive_bytes, weights.header_offset + 26)
    extra = archive_bytes[
        weights.header_offset + 30 + name_length : weights.header_offset + 30 + name_length + extra_length
    ]
    zip64_extra_id = 0x0001
    field_ids = []
    position = 0
    while position < len(extra):
        field_id, field_length = struct.unpack_from("<HH", extra, position)
        field_ids.append(field_id)
        position += 4 + field_length
    assert zip64_extra_id in field_ids


@pytest.mark.asyncio
async def test_export_of_an_unknown_artifact_is_not_found() -> None:
    with pytest.raises(NotFoundException):
        await _export(None, _storage(_FILES))


@pytest.mark.asyncio
async def test_export_of_an_adapter_whose_weights_are_absent_is_refused_before_any_byte() -> None:
    storage = _storage({"adapter_config.json": b"{}"})

    with pytest.raises(ConflictException, match="cannot be exported: its weights are not present"):
        await _export(_artifact(), storage)

    storage.stream_object.assert_not_called()


@pytest.mark.asyncio
async def test_export_refuses_storage_outside_the_project() -> None:
    other = f"s3://{MINIO_BUCKET}/another-project/adapters/a-1/"

    with pytest.raises(ConflictException, match="not inside this project's storage"):
        await _export(_artifact(source_uri=other), _storage(_FILES))


@pytest.mark.asyncio
async def test_export_refuses_a_stored_path_that_a_zip_entry_name_would_cut_short() -> None:
    """zipfile ends an entry name at the first NUL, so a stored key of "adapter_model.safetensors"
    plus NUL and a suffix would be written as a second weights entry, and the archive's reader
    takes it over the real ones. The refusal comes before any byte, as a status."""
    storage = _storage(_FILES | {"adapter_model.safetensors\x00extra": b"not the weights"})

    with pytest.raises(ConflictException, match="NUL"):
        await _export(_artifact(), storage)

    storage.stream_object.assert_not_called()


@pytest.mark.asyncio
async def test_export_refuses_more_files_than_one_export_covers() -> None:
    files = {f"f{i}.bin": b"x" for i in range(service.MAX_ARTIFACT_FILES + 1)} | _FILES

    with pytest.raises(ConflictException, match="more than"):
        await _export(_artifact(), _storage(files))


@pytest.mark.asyncio
async def test_a_storage_failure_part_way_leaves_an_archive_that_cannot_be_opened() -> None:
    """The stream raises rather than ending cleanly, and no central directory was ever sent, so what
    the client holds cannot pass for a complete adapter."""
    response = await _export(_artifact(), _storage(_FILES, fail_on="adapter_model.safetensors"))
    received = b""

    with pytest.raises(OSError, match="connection reset"):
        async for chunk in response.body_iterator:  # type: ignore[union-attr]
            received += chunk  # type: ignore[operator]

    assert received
    assert not zipfile.is_zipfile(io.BytesIO(received))


@pytest.mark.asyncio
async def test_a_slot_is_taken_before_the_response_is_returned_and_given_back_after_the_stream() -> None:
    """Taking it up front is what lets a full server answer with a status instead of a broken download."""
    response = await _export(_artifact(), _storage(_FILES))
    assert _free_slots() == service.MAX_CONCURRENT_EXPORTS - 1

    stream = response.body_iterator.__aiter__()
    await stream.__anext__()  # type: ignore[attr-defined]
    assert _free_slots() == service.MAX_CONCURRENT_EXPORTS - 1

    async for _ in stream:
        pass
    assert _free_slots() == service.MAX_CONCURRENT_EXPORTS


@pytest.mark.asyncio
async def test_a_slot_is_given_back_when_the_stream_fails() -> None:
    response = await _export(_artifact(), _storage(_FILES, fail_on="adapter_config.json"))

    with pytest.raises(OSError):
        await _body(response)

    assert _free_slots() == service.MAX_CONCURRENT_EXPORTS


@pytest.mark.asyncio
async def test_a_slot_is_given_back_and_storage_released_when_sending_fails_mid_stream() -> None:
    """The client dropping the connection after some bytes went out must not leave the export running."""
    storage = _storage(_FILES)
    response = await _export(_artifact(), storage)
    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)
        # The start message, the manifest and the first bytes of a file went out; then the client left.
        if len(sent) > 3:
            raise OSError("client went away")

    async def receive() -> Message:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    with pytest.raises(ClientDisconnect):
        await response(_scope("2.4"), receive, send)

    assert "adapter_model.safetensors" in storage.streams_closed
    assert _free_slots() == service.MAX_CONCURRENT_EXPORTS


@pytest.mark.asyncio
async def test_a_slot_is_given_back_and_storage_released_when_the_request_is_cancelled_mid_stream() -> None:
    storage = _storage(_FILES)
    response = await _export(_artifact(), storage)
    sent = 0
    stalled = asyncio.Event()

    async def send(message: Message) -> None:
        nonlocal sent
        sent += 1
        if sent > 3:
            stalled.set()
            await asyncio.Event().wait()

    async def receive() -> Message:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    task = asyncio.create_task(response(_scope("2.4"), receive, send))
    await stalled.wait()
    assert "adapter_model.safetensors" not in storage.streams_closed

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert "adapter_model.safetensors" in storage.streams_closed
    assert _free_slots() == service.MAX_CONCURRENT_EXPORTS


@pytest.mark.asyncio
async def test_a_slot_is_given_back_when_the_response_is_dropped_without_being_sent() -> None:
    """A request cancelled between the handler returning and the server sending leaves nothing else to release it."""
    response = await _export(_artifact(), _storage(_FILES))
    assert _free_slots() == service.MAX_CONCURRENT_EXPORTS - 1

    del response
    gc.collect()

    assert _free_slots() == service.MAX_CONCURRENT_EXPORTS


@pytest.mark.asyncio
async def test_an_export_over_the_cap_is_refused_before_it_starts() -> None:
    # The responses stay referenced, as the server does while it sends them.
    responses = []
    streams = []
    for _ in range(service.MAX_CONCURRENT_EXPORTS):
        response = await _export(_artifact(), _storage(_FILES))
        responses.append(response)
        stream = response.body_iterator.__aiter__()
        await stream.__anext__()  # type: ignore[attr-defined]
        streams.append(stream)

    with pytest.raises(ExportBusyException):
        await _export(_artifact(), _storage(_FILES))

    for stream in streams:
        await stream.aclose()  # type: ignore[attr-defined]
    # With the slots free again the same request is served.
    assert await _archive(await _export(_artifact(), _storage(_FILES)))


_FILES_BYTES = sum(len(data) for data in _FILES.values())


@pytest.mark.asyncio
async def test_export_over_the_size_limit_is_refused_before_a_slot_is_taken_or_a_byte_is_sent() -> None:
    """A prefix too big to finish inside the route's timeout would hold a slot for half an hour and end
    as a truncated download, so it is refused as a status like any other refusal."""
    storage = _storage(_FILES)

    with patch.object(service, "MAX_EXPORT_BYTES", _FILES_BYTES - 1), pytest.raises(ConflictException) as refused:
        await _export(_artifact(), storage)

    assert "/download" in refused.value.message
    assert f"{service.MAX_EXPORT_SIZE_MB} MB" in refused.value.message
    storage.stream_object.assert_not_called()
    assert _free_slots() == service.MAX_CONCURRENT_EXPORTS


@pytest.mark.asyncio
async def test_export_over_the_size_limit_is_refused_even_when_the_server_is_busy() -> None:
    """The size is a fact about the artifact, so a busy server does not turn it into a retry."""
    for _ in range(service.MAX_CONCURRENT_EXPORTS):
        service._export_slots.acquire()

    with patch.object(service, "MAX_EXPORT_BYTES", _FILES_BYTES - 1), pytest.raises(ConflictException):
        await _export(_artifact(), _storage(_FILES))


@pytest.mark.asyncio
async def test_export_at_the_size_limit_is_allowed() -> None:
    with patch.object(service, "MAX_EXPORT_BYTES", _FILES_BYTES):
        archive = await _archive(await _export(_artifact(), _storage(_FILES)))

    assert archive.read("a-1/adapter_config.json") == _FILES["adapter_config.json"]


@pytest.mark.asyncio
async def test_export_counts_a_file_with_no_reported_size_as_nothing() -> None:
    """Storage need not report a size, and the cap is a guard against a runaway prefix, not an exact account."""
    with patch.object(service, "MAX_EXPORT_BYTES", 1):
        archive = await _archive(await _export(_artifact(), _storage(_FILES, report_sizes=False)))

    assert archive.read("a-1/adapter_config.json") == _FILES["adapter_config.json"]


def test_the_export_size_limit_defaults_to_ten_gib_and_is_set_in_megabytes(monkeypatch: pytest.MonkeyPatch) -> None:
    try:
        monkeypatch.delenv("MAX_EXPORT_SIZE_MB", raising=False)
        assert importlib.reload(config).MAX_EXPORT_BYTES == 10 * 1024**3

        monkeypatch.setenv("MAX_EXPORT_SIZE_MB", "512")
        assert importlib.reload(config).MAX_EXPORT_BYTES == 512 * 1024**2
    finally:
        monkeypatch.undo()
        importlib.reload(config)


@pytest.mark.asyncio
async def test_a_refusal_of_the_artifact_outranks_a_full_server() -> None:
    """An unknown name is a 404 whether or not the server is busy, so a busy server leaks nothing."""
    for _ in range(service.MAX_CONCURRENT_EXPORTS):
        service._export_slots.acquire()

    with pytest.raises(NotFoundException):
        await _export(None, _storage(_FILES))


@pytest.mark.asyncio
@pytest.mark.parametrize("spec_version", ["2.0", "2.4"])
async def test_a_slot_is_given_back_after_the_response_is_sent_in_full(spec_version: str) -> None:
    response = await _export(_artifact(), _storage(_FILES))
    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)

    async def receive() -> Message:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    await response(_scope(spec_version), receive, send)

    assert sent[0]["status"] == 200
    assert zipfile.is_zipfile(io.BytesIO(b"".join(m.get("body", b"") for m in sent[1:])))
    assert _free_slots() == service.MAX_CONCURRENT_EXPORTS


@pytest.mark.asyncio
async def test_a_slot_is_given_back_when_storage_fails_while_the_response_is_being_sent() -> None:
    response = await _export(_artifact(), _storage(_FILES, fail_on="adapter_model.safetensors"))

    async def send(message: Message) -> None:
        return None

    async def receive() -> Message:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    with pytest.raises(OSError, match="connection reset"):
        await response(_scope("2.0"), receive, send)

    assert _free_slots() == service.MAX_CONCURRENT_EXPORTS


@pytest.mark.asyncio
async def test_a_slot_is_given_back_when_the_client_leaves_before_the_first_chunk() -> None:
    """The body generator is never iterated, so it never runs its own cleanup; the response must."""
    storage = _storage(_FILES)
    response = await _export(_artifact(), storage)

    async def send(message: Message) -> None:
        raise OSError("client went away")

    async def receive() -> Message:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    with pytest.raises(ClientDisconnect):
        await response(_scope("2.4"), receive, send)

    storage.stream_object.assert_not_called()
    assert _free_slots() == service.MAX_CONCURRENT_EXPORTS


@pytest.mark.asyncio
async def test_a_slot_is_given_back_after_an_http_disconnect_message() -> None:
    response = await _export(_artifact(), _storage(_FILES))

    async def send(message: Message) -> None:
        return None

    async def receive() -> Message:
        return {"type": "http.disconnect"}

    await response(_scope("2.0"), receive, send)

    assert _free_slots() == service.MAX_CONCURRENT_EXPORTS


@pytest.mark.asyncio
async def test_a_slot_is_given_back_when_the_request_is_cancelled_before_the_first_chunk() -> None:
    response = await _export(_artifact(), _storage(_FILES))
    stalled = asyncio.Event()

    async def send(message: Message) -> None:
        stalled.set()
        await asyncio.Event().wait()

    async def receive() -> Message:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    task = asyncio.create_task(response(_scope("2.4"), receive, send))
    await stalled.wait()
    assert _free_slots() == service.MAX_CONCURRENT_EXPORTS - 1

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert _free_slots() == service.MAX_CONCURRENT_EXPORTS


@pytest.mark.asyncio
async def test_a_slot_is_not_given_back_twice() -> None:
    """The stream and the response both release; a second release must not hand out a slot that is not free."""
    response = await _export(_artifact(), _storage(_FILES))
    await _body(response)
    for _ in range(service.MAX_CONCURRENT_EXPORTS):
        assert service._export_slots.acquire(blocking=False)

    response._slot.release()  # type: ignore[attr-defined]

    assert not service._export_slots.acquire(blocking=False)


@pytest.mark.asyncio
async def test_a_slot_returns_to_the_semaphore_that_granted_it() -> None:
    """A late release must not land in whichever semaphore is current, where it would overfill it."""
    response = await _export(_artifact(), _storage(_FILES))
    replacement = threading.BoundedSemaphore(service.MAX_CONCURRENT_EXPORTS)

    with patch.object(service, "_export_slots", replacement):
        response._slot.release()  # type: ignore[attr-defined]

    assert _free_slots() == service.MAX_CONCURRENT_EXPORTS


@pytest.mark.asyncio
async def test_no_slot_is_held_when_the_manifest_cannot_be_built() -> None:
    with (
        patch.object(service, "_export_manifest", side_effect=RuntimeError("boom")),
        pytest.raises(RuntimeError, match="boom"),
    ):
        await _export(_artifact(), _storage(_FILES))

    assert _free_slots() == service.MAX_CONCURRENT_EXPORTS


@pytest.mark.asyncio
async def test_a_slot_is_given_back_when_the_response_cannot_be_built() -> None:
    """Everything between taking the slot and returning the response has to hand it back on failure."""
    with (
        patch.object(service, "_ExportResponse", side_effect=RuntimeError("boom")),
        pytest.raises(RuntimeError, match="boom"),
    ):
        await _export(_artifact(), _storage(_FILES))

    assert _free_slots() == service.MAX_CONCURRENT_EXPORTS
