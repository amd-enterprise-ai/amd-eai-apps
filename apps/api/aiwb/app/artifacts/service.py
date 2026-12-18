# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Business logic for artifact onboarding."""

import asyncio
import datetime
import hashlib
import threading
import weakref
import zipfile
from collections import defaultdict
from collections.abc import AsyncGenerator, Generator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Any, Literal, NamedTuple
from urllib.parse import urlparse
from uuid import UUID, uuid4

import pydantic
from loguru import logger
from minio.error import S3Error
from starlette.concurrency import iterate_in_threadpool
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from api_common.collections import PaginationMetadata, paginate_list
from api_common.exceptions import (
    BaseApiException,
    ConflictException,
    DeletionConflictException,
    ExternalServiceError,
    NotFoundException,
    UnhealthyException,
    ValidationException,
)
from api_common.slugs import slugify

from ..aims.constants import ADAPTER_PROFILE_FEATURE, AIM_API_GROUP, AIM_LEGACY_API_VERSION
from ..aims.crds import AIMArtifactResource, AIMArtifactSpec
from ..aims.gateway import (
    create_aim_artifact,
    delete_aim_artifact,
    get_aim_artifact,
    get_aim_service_by_id,
    list_aim_artifact_source_uris,
    list_aim_artifacts_by_label_selector,
    list_aim_services_referencing_artifact,
    resolve_recorded_profile,
)
from ..aims.utils import ServedWeights, adapter_serves
from ..config import AIWB_METADATA_PREFIX, SUBMITTER_ANNOTATION
from ..dispatch.kube_client import KubernetesClient
from ..minio import MinioClient
from ..minio.client import handle_s3_operation, map_s3_error_to_domain_exception
from ..minio.config import MINIO_BUCKET
from ..minio.credentials import minio_credentials_env, verify_minio_credentials_secret
from ..models.schemas import FinetuningHyperparameters
from ..models.utils import (
    delete_from_s3,
    delete_object_from_s3,
    get_adapter_artifact_prefix,
    get_adapter_artifacts_root,
)
from ..workloads.constants import (
    DESCRIPTION_ANNOTATION,
    DISPLAY_NAME_ANNOTATION,
    TRAINING_DATASETS_ANNOTATION,
    TRAINING_HYPERPARAMETERS_ANNOTATION,
)
from .config import MAX_EXPORT_BYTES, MAX_EXPORT_SIZE_MB
from .manifest import (
    ADAPTER_MANIFEST_FILENAME,
    AdapterManifest,
    TrainingDatasetRef,
    read_adapter_manifest,
    serialize_adapter_manifest,
    write_adapter_manifest,
)
from .readiness import OBJECT_MISSING_CODE, READINESS_ADAPTER_CONCURRENCY, split_s3_uri, stat_readiness
from .schemas import (
    MAX_ARTIFACT_FILES,
    MAX_ARTIFACT_LISTING_ENTRIES,
    MULTIPART_PART_SIZE_BYTES,
    REQUIRED_PEFT_FILENAMES,
    ArtifactDownloadResponse,
    ArtifactResponse,
    ArtifactS3Source,
    ArtifactsList,
    ArtifactStorage,
    ArtifactType,
    CompleteMultipartUploadRequest,
    CreateArtifactRequest,
    CreateArtifactResponse,
    DownloadInstruction,
    ListArtifactsQuery,
    MultipartUploadPartInstruction,
    ReadinessState,
    SignMultipartPartsRequest,
    SignMultipartPartsResponse,
    StartMultipartUploadRequest,
    StartMultipartUploadResponse,
    UploadInstruction,
    check_hyperparameter_bounds,
    path_escapes_prefix,
)

_PRESIGNED_URL_EXPIRY = datetime.timedelta(minutes=15)

# Deflate level for an export. Adapter weights compress well (a 926 MiB rank-64 adapter measured
# 21 MiB at level 1 against 17 MiB at level 6), but level 6 took about twice as long, and the
# compression runs on the API pod. Level 1 gets nearly all of the saving for half the CPU.
EXPORT_COMPRESSION_LEVEL = 1

# Larger than the default read size so a multi-GB weights file is not pulled eight kilobytes at a time.
_EXPORT_CHUNK_BYTES = 1024 * 1024
_MIB = 1024 * 1024

# Longest slug an export filename carries. The name is echoed into a response header, and a display
# name has no length limit of its own, so an unbounded slug could overrun a gateway's header limit or
# the 255 bytes most filesystems allow a name once ".zip" is added.
EXPORT_FILENAME_SLUG_MAX_LENGTH = 100

# Exports compress on the API pod's CPU, so how many run at once is bounded per pod. A request over
# the cap is refused with a retry hint rather than queued, because a queued request holds its client's
# connection open for a wait nobody can estimate.
#
# A slot is taken before the response is returned, because a refusal can only become a 429 until the
# first byte is sent; a slot taken inside the body generator would turn into a broken download after
# the 200 went out. The slot is therefore released by the response itself, not only by the generator:
# a generator that was never iterated never runs its `finally`, which is what a client leaving before
# the first chunk produces. Between the handler returning the response and the server awaiting it
# nothing of ours runs, so a request cancelled in that gap is covered by the response's finalizer.
MAX_CONCURRENT_EXPORTS = 2
# Roughly how long an export takes to finish, so a refused client is told when a slot is likely free.
EXPORT_RETRY_AFTER_SECONDS = 30
_export_slots = threading.BoundedSemaphore(MAX_CONCURRENT_EXPORTS)


class ExportBusyException(BaseApiException):
    """Raised when this pod is already serving as many exports as it allows."""


class _ExportSlot:
    """One held place under the export cap, which gives itself back at most once.

    The body generator, the response and the response's finalizer all release it, whichever comes
    first, and a ``BoundedSemaphore`` raises on a release beyond what it was acquired for.
    """

    def __init__(self) -> None:
        if not _export_slots.acquire(blocking=False):
            raise ExportBusyException(
                f"This server is already preparing {MAX_CONCURRENT_EXPORTS} exports. Retry shortly."
            )
        # A release can only return to the semaphore that granted the slot, even if the module's is replaced.
        self._semaphore: threading.BoundedSemaphore | None = _export_slots

    def release(self) -> None:
        semaphore, self._semaphore = self._semaphore, None
        if semaphore is not None:
            semaphore.release()


class _ExportResponse(StreamingResponse):
    """A streaming response that gives its export slot back however the response ends."""

    def __init__(self, content: AsyncGenerator[bytes], slot: _ExportSlot, **kwargs: Any) -> None:
        super().__init__(content, **kwargs)
        self._content = content
        self._slot = slot
        # Backstop for a response that is dropped without ever being awaited, which leaves ``__call__``
        # and the body generator's cleanup unrun. Only the slot's method is registered: naming the
        # response would keep it alive and the finalizer would never fire.
        weakref.finalize(self, slot.release)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            try:
                # A body generator suspended at a yield (the client left mid-stream) only runs its own
                # cleanup when closed, which would otherwise wait for garbage collection.
                await self._content.aclose()
            finally:
                self._slot.release()


MANAGED_BY_LABEL = "app.kubernetes.io/managed-by"
MANAGED_BY_VALUE = "aiwb"

# Records the prefix AIWB allocated and wrote to, and is stamped only where that happened — the
# upload path. Its presence is what makes deletion reclaim storage the platform owns without
# touching files a caller onboarded from storage they already owned, and it is carried here rather
# than read back off spec.sourceUri because the controller may rewrite that field.
#
# Presence is the signal; the recorded value is not trusted on its own. Deletion sweeps only the
# prefix the resource name derives to and treats any other value as tampering — sound only because
# the upload path mints the name and names the prefix after it. A future path that allocated a
# prefix named after something else would have to relax that equality check, not this annotation.
MANAGED_STORAGE_URI_ANNOTATION = f"{AIWB_METADATA_PREFIX}/managed-storage-uri"

# Digests of the file paths an upload artifact declared at create. A multipart start is honoured only
# for a declared path, which is what bounds both which keys and how many a caller can put under the
# prefix: without it a direct API caller could push an artifact past MAX_ARTIFACT_FILES, after which
# every download of it is refused. Digests rather than the paths themselves because 256 paths of up
# to MULTIPART_PATH_MAX_BYTES would overrun the 256KB a Kubernetes annotation map is capped at.
UPLOAD_FILE_DIGESTS_ANNOTATION = f"{AIWB_METADATA_PREFIX}/upload-file-digests"

# Hex characters kept of each digest. Only membership is tested, and the caller who chose the
# declared paths gains nothing by colliding with one of its own, so 64 bits is ample.
_UPLOAD_FILE_DIGEST_LENGTH = 16


def digest_upload_path(path: str) -> str:
    """Short, stable fingerprint of a declared upload path, as recorded in the digests annotation."""
    return hashlib.sha256(path.encode()).hexdigest()[:_UPLOAD_FILE_DIGEST_LENGTH]


# The only artifact type this API exposes; other types share the CRD but are out of its scope.
ADAPTER_ARTIFACT_TYPE = ArtifactType.ADAPTER.value

# The fine-tuning engine stamps adapters it produces with its own managed-by value. Both it and AIWB
# are platform authors, so the list view surfaces adapters from either — a user-facing "project
# adapter" is any adapter the platform created, not only ones onboarded through this API.
MANAGED_BY_FINE_TUNING = "fine-tuning"
PLATFORM_MANAGED_BY_VALUES = frozenset({MANAGED_BY_VALUE, MANAGED_BY_FINE_TUNING})

# Terminal directories the fine-tuning engine writes a LoRA adapter into, directly under its run folder.
_FINE_TUNED_ADAPTER_DIRS = frozenset({"checkpoint-final-adapter", "adapter"})

# Set-based selector so one list call returns adapters from every platform author. Sorted for a
# stable, testable selector string.
_PLATFORM_LABEL_SELECTOR = f"{MANAGED_BY_LABEL} in ({','.join(sorted(PLATFORM_MANAGED_BY_VALUES))})"


def _prefix_escapes_namespace(prefix: str) -> bool:
    """Whether a stored S3 key prefix fails to name a location inside the namespace tree it opens with.

    Object keys are literal, so what confines a prefix is the textual ``startswith`` test on the
    namespace prefix plus this: a segment that is empty or '..' makes the key name something other
    than where it reads as pointing. A '..' in particular clears ``startswith`` and then matches no
    object at all, so a prefix carrying one would surface as an artifact whose files went missing.

    Deliberately narrower than ``path_escapes_prefix``, which governs a path a client joins onto a
    local destination. Nothing joins a stored prefix, so a '.' segment, a backslash or a drive
    designator name a real, distinct prefix here, still inside the tree.
    """
    return any(segment in ("", "..") for segment in prefix.rstrip("/").split("/"))


def _parse_s3_uri(uri: str, namespace: str) -> tuple[str, str]:
    """Parse an s3:// URI and confine it to the calling project's own storage.

    Every project shares one bucket, so an unconstrained URI would let a caller stat objects in
    another project's tree and learn whether they exist. The namespace prefix is the tenant
    boundary; anything outside it is rejected before a single storage call is made.
    """
    parsed = urlparse(uri)
    if parsed.scheme != "s3" or not parsed.netloc:
        raise ValidationException(f"Invalid S3 URI: expected s3://bucket/prefix/, got '{uri}'")

    bucket = parsed.netloc
    prefix = parsed.path.lstrip("/")
    if not prefix.endswith("/"):
        prefix += "/"

    if _prefix_escapes_namespace(prefix):
        raise ValidationException(
            f"Invalid S3 URI: prefix must not be empty or contain '..' or empty segments, got '{uri}'"
        )

    namespace_prefix = f"{slugify(namespace)}/"
    if bucket != MINIO_BUCKET or not prefix.startswith(namespace_prefix):
        raise ValidationException(
            f"source.uri must point inside this project's storage (s3://{MINIO_BUCKET}/{namespace_prefix}), got '{uri}'"
        )

    return bucket, prefix


async def _verify_s3_lora_source(minio_client: MinioClient, bucket: str, prefix: str, uri: str) -> None:
    """Verify required LoRA PEFT files exist at the given S3 prefix.

    Only a genuine not-found counts as missing. Timeouts, throttling and auth failures propagate as
    themselves, so an unreachable storage backend is never reported to the caller as an invalid
    request pointing at absent files.
    """
    results = await asyncio.gather(
        *(asyncio.to_thread(minio_client.stat_object, bucket, f"{prefix}{f}") for f in REQUIRED_PEFT_FILENAMES),
        return_exceptions=True,
    )

    missing = []
    for filename, result in zip(REQUIRED_PEFT_FILENAMES, results, strict=True):
        if not isinstance(result, BaseException):
            continue
        if not isinstance(result, S3Error):
            raise result
        if result.code != OBJECT_MISSING_CODE:
            raise map_s3_error_to_domain_exception(result, f"s3://{bucket}/{prefix}{filename}") from result
        missing.append(filename)
    if missing:
        raise ValidationException(f"Required LoRA files not found at {uri}: {', '.join(missing)}")


def _build_manifest(
    namespace: str,
    resource_name: str,
    source_uri: str,
    request: CreateArtifactRequest,
    submitter: str,
    model_id: str,
    rank: int | None,
    display_name: str | None,
    description: str | None,
    managed_storage_uri: str | None,
    upload_files: list[str] | None = None,
) -> dict[str, Any]:
    annotations: dict[str, str] = {SUBMITTER_ANNOTATION: submitter}
    if upload_files is not None:
        annotations[UPLOAD_FILE_DIGESTS_ANNOTATION] = ",".join(sorted({digest_upload_path(f) for f in upload_files}))
    if display_name is not None:
        annotations[DISPLAY_NAME_ANNOTATION] = display_name
    if description is not None:
        annotations[DESCRIPTION_ANNOTATION] = description
    if managed_storage_uri is not None:
        annotations[MANAGED_STORAGE_URI_ANNOTATION] = managed_storage_uri
    if request.hyperparameters is not None:
        # Fine-tuning already writes this annotation on the adapters it produces, so an uploaded
        # adapter sharing it is what lets LoraDetailsModal / TrainingProvenanceFields display one
        # with no code of their own: both read the same annotation, regardless of how it was onboarded.
        annotations[TRAINING_HYPERPARAMETERS_ANNOTATION] = request.hyperparameters.model_dump_json(by_alias=True)

    # Composed through the CR model rather than hand-written camelCase so the writer and the reader
    # cannot drift apart. model_id, rank, display_name and description are passed in because an
    # existing S3-side manifest can override what the request declared.
    spec = AIMArtifactSpec(
        type=request.type,
        source_uri=source_uri,
        model_id=model_id,
        compatible_with=request.compatible_with,
        rank=rank,
        env=minio_credentials_env(),
    )

    return {
        "apiVersion": f"{AIM_API_GROUP}/{AIM_LEGACY_API_VERSION}",
        "kind": "AIMArtifact",
        "metadata": {
            "name": resource_name,
            "namespace": namespace,
            "labels": {
                MANAGED_BY_LABEL: MANAGED_BY_VALUE,
            },
            "annotations": annotations,
        },
        "spec": spec.model_dump(by_alias=True, exclude_none=True),
    }


def _redact(artifact: AIMArtifactResource) -> AIMArtifactResource:
    """Strip the credential references AIWB writes into ``spec.env`` before the CR leaves the API.

    ``env`` names the secret holding the project's object-storage keys so aim-engine can read
    ``sourceUri``. It is infrastructure wiring, not artifact identity, and returning the resource
    verbatim would otherwise hand every reader a map of which secrets to go after.
    """
    if artifact.spec.env is None:
        return artifact
    return artifact.model_copy(update={"spec": artifact.spec.model_copy(update={"env": None})})


def _new_artifact_response(
    artifact: AIMArtifactResource,
    source_uri: str,
    readiness: ReadinessState,
    uploads: list[UploadInstruction] | None = None,
) -> CreateArtifactResponse:
    """Project a just-created artifact into the same shape the list returns, plus its upload URLs.

    Everything is already in hand from the create, so this adds no storage reads: the caller knows
    the readiness verdict by construction. ``source_uri`` is passed rather than read back from the
    spec so the response reports the prefix the presigned URLs point at even if the controller has
    since rewritten the field.
    """
    return CreateArtifactResponse(
        storage=ArtifactStorage(uri=source_uri, readiness=readiness),
        artifact=_redact(artifact),
        uploads=uploads or [],
    )


def _require_externally_addressable(minio_external_client: MinioClient, url_kind: str, advice: str = "") -> None:
    """Refuse to sign URLs for a storage endpoint callers outside the cluster cannot reach.

    SigV4 covers the Host header, so a URL signed against an unreachable host cannot be repaired by
    the caller. ``advice`` is appended for callers that have an alternative to offer.
    """
    if not minio_external_client.is_externally_addressable():
        raise UnhealthyException(
            f"Object storage endpoint '{minio_external_client.host}' is not reachable from outside the cluster, "
            f"so no usable {url_kind} URL can be issued. Contact your platform administrator to set "
            f"'minio.externalUrl' to the address clients reach object storage on.{advice}"
        )


def _batch_signing_instant() -> datetime.datetime:
    """The instant a batch of presigned URLs is stamped with, so they share one true deadline.

    A signature is alive for a fixed span measured from a timestamp carried inside it, and the
    signing client otherwise takes that timestamp off its own clock at each call — so links minted
    one after another die one after another, each a little past the single instant the response
    advertises. Stamping every link in a batch with this one reading makes the advertised deadline
    the real one for all of them.

    Whole seconds because that is the resolution a signature carries: a sub-second remainder would
    be dropped from the signature while still counting in what the response promises.
    """
    return datetime.datetime.now(tz=datetime.UTC).replace(microsecond=0)


async def _create_with_upload(
    kube_client: KubernetesClient,
    minio_client: MinioClient,
    minio_external_client: MinioClient,
    namespace: str,
    request: CreateArtifactRequest,
    submitter: str,
) -> CreateArtifactResponse:
    """Allocate a prefix, sign an upload URL per file, and create the CR that claims them.

    Refused up front when the presigning endpoint is not externally addressable. SigV4 covers the
    Host header, so the caller cannot repair a URL signed against an unreachable host: a 201 there
    accepts an upload the platform has already made impossible, with nothing in the response, the
    logs, or the resource status to say so. Refusing before the name is minted also means the
    rejection leaves no artifact behind.
    """
    _require_externally_addressable(
        minio_external_client,
        "upload",
        " Adapters whose weights are already in object storage can still be registered with an 's3' source.",
    )

    resource_name = f"adapter-{uuid4().hex[:8]}"
    prefix = get_adapter_artifact_prefix(namespace, resource_name)
    source_uri = f"s3://{MINIO_BUCKET}/{prefix}"

    signed_at = _batch_signing_instant()
    expires_at = signed_at + _PRESIGNED_URL_EXPIRY

    def _make_upload(file_path: str) -> UploadInstruction:
        object_name = f"{prefix}{file_path}"
        url = minio_external_client.generate_presigned_upload_url(
            bucket=MINIO_BUCKET,
            object_name=object_name,
            expires=_PRESIGNED_URL_EXPIRY,
            request_date=signed_at,
        )
        return UploadInstruction(path=file_path, url=url, expires_at=expires_at)

    # AIWB is the sole author of the manifest, so drop any client-listed copy to keep the presigned
    # set from racing our own write for the same key.
    upload_files = [f for f in (request.files or []) if f != ADAPTER_MANIFEST_FILENAME]

    # Sign upload URLs before creating the CR: a signing failure then surfaces as a failed request
    # rather than leaving an accepted artifact pointing at a prefix the caller was never told how to
    # populate. The manifest is a recovery mirror and stays after the CR, which remains authority.
    uploads = await asyncio.to_thread(lambda: [_make_upload(f) for f in upload_files])

    manifest = _build_manifest(
        namespace,
        resource_name,
        source_uri,
        request,
        submitter,
        model_id=request.model_id,
        rank=request.rank,
        display_name=request.display_name,
        description=request.description,
        # AIWB allocated this prefix and is about to write to it, so deleting the artifact is what
        # reclaims it.
        managed_storage_uri=source_uri,
        upload_files=upload_files,
    )
    artifact = await create_aim_artifact(kube_client, namespace, manifest)

    # The CR is the authority; the manifest is only a recovery mirror. Once the CR exists the request
    # has succeeded, so any mirror-write failure (mapped domain error, raw minio ServerError, or a
    # connection drop) is logged and swallowed rather than failing the caller — which on this path
    # would also throw away the presigned URLs they need to upload the weights. The manifest is built
    # before the try so a construction bug still surfaces; only the storage write is best-effort.
    manifest_key = f"{prefix}{ADAPTER_MANIFEST_FILENAME}"
    adapter_manifest = AdapterManifest(
        model_id=request.model_id,
        compatible_with=request.compatible_with,
        rank=request.rank,
        display_name=request.display_name,
        description=request.description,
    )
    try:
        await write_adapter_manifest(minio_client, MINIO_BUCKET, manifest_key, adapter_manifest)
    except Exception as e:
        logger.warning(
            f"AIMArtifact '{resource_name}' created but recovery manifest write to "
            f"{MINIO_BUCKET}/{manifest_key} failed: {e}. The CR is authoritative; the mirror can be backfilled."
        )

    # NotReady by construction: the presigned URLs the caller is being handed are exactly what has
    # not been used yet, so a storage check here could only confirm what the response already says.
    return _new_artifact_response(artifact, source_uri, ReadinessState.NOT_READY, uploads)


async def _create_from_s3_source(
    kube_client: KubernetesClient,
    minio_client: MinioClient,
    namespace: str,
    request: CreateArtifactRequest,
    submitter: str,
) -> CreateArtifactResponse:
    bucket, prefix = _parse_s3_uri(request.source.uri, namespace)
    # Store the canonical bucket + normalized prefix rather than the raw request URI, so spec.sourceUri
    # points at exactly where verification confirmed the files (a slash-less request prefix is verified
    # with a trailing slash) and matches the canonical form the upload path writes.
    source_uri = f"s3://{bucket}/{prefix}"
    await _verify_s3_lora_source(minio_client, bucket, prefix, source_uri)

    # A manifest already sitting beside the weights (written by the fine-tuning engine or a prior
    # onboard) is ground truth for what those files are, so whatever it states wins over the request.
    manifest_key = f"{prefix}{ADAPTER_MANIFEST_FILENAME}"
    existing = await read_adapter_manifest(minio_client, bucket, manifest_key)

    if existing is not None:
        # Where the manifest and the request both state the adapter's compatibility they must agree,
        # or the adapter would be onboarded against a base it was not trained on. A manifest written
        # before the field existed states nothing and is not a conflict.
        if existing.compatible_with is not None and set(existing.compatible_with) != set(request.compatible_with):
            raise ValidationException(
                f"Recovery manifest at {source_uri} records compatibility with "
                f"{sorted(existing.compatible_with)}, but the request declares {sorted(request.compatible_with)}"
            )
        model_id = existing.model_id
        # A manifest silent on these has nothing to restore, so fall back to the request rather than
        # dropping what the caller supplied. Rank is checked against None because a stated rank of 0
        # is a value the manifest asserts, not a silence for the request to fill.
        rank = existing.rank if existing.rank is not None else request.rank
        display_name = existing.display_name or request.display_name
        description = existing.description or request.description
        # An exported adapter carries the hyperparameters the Workbench recorded for it, so onboarding
        # it back restores them unless the caller states their own. They are provenance, which must
        # never fail an onboard on a field the caller never wrote, so a block that does not hold up
        # is left behind rather than rejected.
        recorded = existing.hyperparameters
        if request.hyperparameters is None and recorded is not None:
            recorded_lora = recorded.lora
            recorded_rank = recorded_lora.rank if recorded_lora else None
            problem = check_hyperparameter_bounds(recorded)
            if problem is not None:
                logger.warning(f"Not restoring the hyperparameters recorded at {source_uri}: {problem}.")
            elif recorded_rank is not None and rank is not None and recorded_rank != rank:
                logger.warning(
                    f"Not restoring the hyperparameters recorded at {source_uri}: their LoRA rank "
                    f"({recorded_rank}) differs from the adapter's rank ({rank})."
                )
            else:
                # Same precedence as the request schema: a rank stated only as a hyperparameter is
                # the adapter's canonical rank, since consumers never read the provenance annotation.
                if rank is None:
                    rank = recorded_rank
                request = request.model_copy(update={"hyperparameters": recorded})
    else:
        model_id, rank = request.model_id, request.rank
        display_name, description = request.display_name, request.description

    # The schema only agrees the request's two rank fields with each other; the manifest can still
    # replace the rank afterwards, and provenance must not report a rank the spec does not carry.
    submitted_lora = request.hyperparameters.lora if request.hyperparameters else None
    if submitted_lora is not None and submitted_lora.rank is not None and submitted_lora.rank != rank:
        raise ValidationException(
            f"hyperparameters.lora.rank ({submitted_lora.rank}) does not match the adapter's rank ({rank}) "
            f"recorded at {source_uri}"
        )

    resource_name = f"adapter-{uuid4().hex[:8]}"
    manifest = _build_manifest(
        namespace,
        resource_name,
        source_uri,
        request,
        submitter,
        model_id=model_id,
        rank=rank,
        display_name=display_name,
        description=description,
        # The files were already there and belong to the caller, so deletion must leave them alone.
        managed_storage_uri=None,
    )
    artifact = await create_aim_artifact(kube_client, namespace, manifest)

    if existing is None:
        # Best-effort recovery mirror: the CR already exists and is authoritative, so any mirror-write
        # failure is logged rather than failing an onboard whose files are already in place.
        adapter_manifest = AdapterManifest(
            model_id=model_id,
            compatible_with=request.compatible_with,
            rank=rank,
            display_name=display_name,
            description=description,
        )
        try:
            await write_adapter_manifest(minio_client, bucket, manifest_key, adapter_manifest)
        except Exception as e:
            logger.warning(
                f"AIMArtifact '{resource_name}' created but recovery manifest write to "
                f"{bucket}/{manifest_key} failed: {e}. The CR is authoritative; the mirror can be backfilled."
            )

    # Ready without re-checking: _verify_s3_lora_source already proved every required file is at the
    # prefix, and nothing since then could have removed them on this path.
    return _new_artifact_response(artifact, source_uri, ReadinessState.READY)


async def create_adapter_artifact(
    kube_client: KubernetesClient,
    minio_client: MinioClient,
    minio_external_client: MinioClient,
    namespace: str,
    request: CreateArtifactRequest,
    submitter: str,
) -> CreateArtifactResponse:
    """Create an adapter artifact, either from an existing S3 prefix or with upload URLs.

    Verification reads go through minio_client on the in-cluster endpoint, while upload URLs are
    signed by minio_external_client, whose endpoint has to resolve for callers outside the cluster.
    Where it does not, the upload path refuses; the S3 source path signs nothing and is unaffected.
    """
    await verify_minio_credentials_secret(kube_client, namespace)

    if isinstance(request.source, ArtifactS3Source):
        return await _create_from_s3_source(kube_client, minio_client, namespace, request, submitter)
    return await _create_with_upload(kube_client, minio_client, minio_external_client, namespace, request, submitter)


async def _require_upload_target(
    kube_client: KubernetesClient, namespace: str, name: str, declared_path: str | None = None
) -> str:
    """Confirm an artifact is one AIWB allocated for upload and return its storage prefix.

    Multipart upload only ever targets the prefix the upload path itself allocated and recorded in
    `MANAGED_STORAGE_URI_ANNOTATION` at create time — never a fine-tuning run folder or a prefix
    onboarded from storage the caller already owned, neither of which this API ever handed out
    upload URLs for. When `declared_path` is given it must also be one of the files the artifact
    declared at create.
    """
    artifact = await get_aim_artifact(kube_client, namespace, name)
    if artifact is None or not is_platform_managed(artifact):
        raise NotFoundException(f"Artifact '{name}' not found in namespace '{namespace}'")
    if artifact.metadata.labels.get(MANAGED_BY_LABEL) != MANAGED_BY_VALUE:
        raise ValidationException(f"Artifact '{name}' was not created for upload and has no multipart target.")
    uri = artifact.metadata.annotations.get(MANAGED_STORAGE_URI_ANNOTATION)
    prefix = get_adapter_artifact_prefix(namespace, name)
    if not uri or split_s3_uri(uri) != (MINIO_BUCKET, prefix):
        raise ValidationException(f"Artifact '{name}' has no object storage prefix allocated for upload.")
    if declared_path is not None:
        digests = artifact.metadata.annotations.get(UPLOAD_FILE_DIGESTS_ANNOTATION, "").split(",")
        if digest_upload_path(declared_path) not in digests:
            raise ValidationException(
                f"'{declared_path}' is not one of the files artifact '{name}' declared at create."
            )
    return prefix


# Storage codes that say AIWB's own credentials or bucket are wrong. The caller did nothing to cause
# them and cannot fix them, so a multipart route reports them as an upstream failure (502) rather
# than as the 403/404 `handle_s3_operation` would pick, which would tell the user they lack access.
_AIWB_STORAGE_FAULT_CODES = frozenset({"AccessDenied", "InvalidAccessKeyId", "SignatureDoesNotMatch", "NoSuchBucket"})


@contextmanager
def _multipart_storage_call(operation: str, object_name: str) -> Generator[None]:
    """Map every storage failure of a multipart call to a domain exception.

    `handle_s3_operation` only maps `S3Error` and `S3SyncError`, so a transport failure (a reset
    connection, a DNS error, or the bucket-location lookup the first presign makes) would reach the
    caller as an unmapped 500 although the routes document object-storage failure as 502.
    """
    uri = f"s3://{MINIO_BUCKET}/{object_name}"
    try:
        with handle_s3_operation(operation, uri):
            try:
                yield
            except S3Error as exc:
                if exc.code in _AIWB_STORAGE_FAULT_CODES:
                    raise ExternalServiceError(message=f"Failed {operation} at {uri}.", detail=str(exc)) from exc
                raise
    except BaseApiException:
        raise
    except Exception as exc:
        raise ExternalServiceError(message=f"Failed {operation} at {uri}.", detail=str(exc)) from exc


async def start_adapter_multipart_upload(
    kube_client: KubernetesClient,
    minio_client: MinioClient,
    namespace: str,
    name: str,
    request: StartMultipartUploadRequest,
) -> StartMultipartUploadResponse:
    """Start a multipart upload for one of the files an upload-allocated artifact declared at create."""
    prefix = await _require_upload_target(kube_client, namespace, name, declared_path=request.path)
    object_name = f"{prefix}{request.path}"
    with _multipart_storage_call("starting multipart upload", object_name):
        upload_id = await asyncio.to_thread(minio_client.create_multipart_upload, MINIO_BUCKET, object_name)
    return StartMultipartUploadResponse(upload_id=upload_id, part_size_bytes=MULTIPART_PART_SIZE_BYTES)


async def sign_adapter_multipart_parts(
    kube_client: KubernetesClient,
    minio_external_client: MinioClient,
    namespace: str,
    name: str,
    request: SignMultipartPartsRequest,
) -> SignMultipartPartsResponse:
    """Sign PUT URLs for one batch of parts of an already-started multipart upload.

    Refused up front when the presigning endpoint is not externally addressable, for the same reason
    the single-file upload path is: a URL signed against an unreachable host cannot be repaired by
    the caller.
    """
    _require_externally_addressable(minio_external_client, "upload")
    prefix = await _require_upload_target(kube_client, namespace, name)
    object_name = f"{prefix}{request.path}"
    signed_at = _batch_signing_instant()
    expires_at = signed_at + _PRESIGNED_URL_EXPIRY

    def _sign(part_number: int) -> MultipartUploadPartInstruction:
        url = minio_external_client.generate_presigned_multipart_part_url(
            bucket=MINIO_BUCKET,
            object_name=object_name,
            upload_id=request.upload_id,
            part_number=part_number,
            expires=_PRESIGNED_URL_EXPIRY,
            request_date=signed_at,
        )
        return MultipartUploadPartInstruction(part_number=part_number, url=url, expires_at=expires_at)

    with _multipart_storage_call("signing multipart part URLs", object_name):
        parts = await asyncio.to_thread(lambda: [_sign(number) for number in request.part_numbers])
    return SignMultipartPartsResponse(parts=parts)


async def complete_adapter_multipart_upload(
    kube_client: KubernetesClient,
    minio_client: MinioClient,
    namespace: str,
    name: str,
    request: CompleteMultipartUploadRequest,
) -> None:
    """Assemble a multipart upload's parts into the file they belong to."""
    prefix = await _require_upload_target(kube_client, namespace, name)
    object_name = f"{prefix}{request.path}"
    parts = [(part.number, part.etag) for part in sorted(request.parts, key=lambda part: part.number)]
    with _multipart_storage_call("completing multipart upload", object_name):
        await asyncio.to_thread(
            minio_client.complete_multipart_upload, MINIO_BUCKET, object_name, request.upload_id, parts
        )


def _readiness_from_filenames(filenames: frozenset[str]) -> ReadinessState:
    """Readiness verdict from a prefix listing, with no further storage calls.

    A listing already enumerates every object under the prefix, so the answer is definite either
    way — never ``UNKNOWN``.
    """
    return ReadinessState.READY if all(f in filenames for f in REQUIRED_PEFT_FILENAMES) else ReadinessState.NOT_READY


def _as_utc(value: datetime.datetime | None) -> datetime.datetime | None:
    """Attach UTC to a naive timestamp so mixed-awareness values remain comparable.

    Kubernetes stamps RFC 3339 and MinIO reports UTC, but either can arrive naive depending on the
    client, and comparing a naive against an aware datetime raises — which would fail a whole
    listing over one item.
    """
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=datetime.UTC)


async def _no_adapter_scan() -> dict[str, frozenset[str]]:
    """Stand-in for the scan when nothing asked for it, so the caller can still await both halves."""
    return {}


async def _scan_adapter_storage(minio_client: MinioClient | None, namespace: str) -> dict[str, frozenset[str]]:
    """Map each prefix under the project's platform-allocated adapter tree to the files it holds.

    One recursive listing settles readiness for every prefix at once, which is what a readiness
    filter needs: the verdict has to hold for the whole collection, and the alternative is a stat
    per CR against a thread pool the whole service shares.

    Only the tree the platform allocates is swept. An adapter whose source URI points elsewhere is
    still listed; it just falls back to a per-item stat. Storage failures degrade to an empty scan
    rather than failing the request: a listing that cannot see storage should still return the CRs
    it can see.
    """
    if minio_client is None:
        return {}
    root = get_adapter_artifacts_root(namespace)
    try:
        objects = await asyncio.to_thread(
            lambda: list(minio_client.client.list_objects(MINIO_BUCKET, prefix=root, recursive=True))
        )
    except Exception as e:
        logger.warning(f"Adapter storage scan under s3://{MINIO_BUCKET}/{root} failed: {e}. Reporting none found.")
        return {}

    scanned: dict[str, set[str]] = defaultdict(set)
    for obj in objects:
        relative = obj.object_name.removeprefix(root)
        segment, _, filename = relative.partition("/")
        # aim-engine reads the PEFT files at the top level of the adapter prefix, so a nested path
        # does not count towards readiness.
        if not segment or not filename or "/" in filename:
            continue
        scanned[f"{root}{segment}/"].add(filename)
    return {prefix: frozenset(filenames) for prefix, filenames in scanned.items()}


def is_platform_managed(artifact: AIMArtifactResource) -> bool:
    """Membership test for the collection the list view exposes.

    The list selects on managed-by and filters to the adapter type, so an artifact the platform did
    not author — or a platform-managed artifact of a different type, e.g. a model — is not part of
    this API's resource set. The by-name endpoints apply the same two-part test: without it a
    guessed name reaches — and deletes — CRs that never appear in a listing and that this API does
    not own or does not expose.
    """
    return (
        artifact.spec.type == ADAPTER_ARTIFACT_TYPE
        and artifact.metadata.labels.get(MANAGED_BY_LABEL) in PLATFORM_MANAGED_BY_VALUES
    )


@dataclass(frozen=True)
class _Candidate:
    """One row of the list before the storage read that fills in its readiness has been made.

    ``readiness`` is pre-filled when the storage scan already answered it; ``None`` means the answer
    still costs a stat.
    """

    artifact: AIMArtifactResource
    location: tuple[str, str] | None
    readiness: ReadinessState | None = None


def _candidate(artifact: AIMArtifactResource, scan: dict[str, frozenset[str]]) -> _Candidate:
    location = split_s3_uri(artifact.spec.source_uri)
    stored = scan.get(location[1]) if location is not None and location[0] == MINIO_BUCKET else None
    return _Candidate(
        artifact=artifact,
        location=location,
        readiness=_readiness_from_filenames(stored) if stored is not None else None,
    )


async def _resolve_readiness(minio_client: MinioClient | None, candidate: _Candidate) -> ReadinessState:
    """The candidate's readiness, stat-ing storage only when the scan did not already answer it."""
    if candidate.readiness is not None:
        return candidate.readiness
    return await stat_readiness(minio_client, candidate.location)


async def _to_artifact_response(
    minio_client: MinioClient | None,
    candidate: _Candidate,
    namespace: str,
    served: ServedWeights | None = None,
) -> ArtifactResponse:
    """Project a candidate into the response, reading its readiness from storage if still needed."""
    readiness = await _resolve_readiness(minio_client, candidate)
    return ArtifactResponse(
        storage=ArtifactStorage(uri=candidate.artifact.spec.source_uri, readiness=readiness),
        artifact=_redact(candidate.artifact),
        # The deploy and attach gates judge the same question with this same function, so a row
        # reported servable is one those gates accept.
        servable=(
            None
            if served is None
            else adapter_serves(
                candidate.artifact.spec.compatible_with or [],
                served,
                adapter_name=candidate.artifact.metadata.name,
                namespace=namespace,
            )
        ),
    )


async def _served_weights(
    kube_client: KubernetesClient,
    namespace: str,
    deployment_id: UUID,
) -> ServedWeights | None:
    """The weights a deployment runs, or None when nothing can be said about them.

    Only the profile the deployment actually resolved decides what it can load, and this is the
    same read the attach gate performs before accepting a change, so the flag and the gate cannot
    answer from different profiles. Until aim-engine records that profile there is no answer to
    give, and a profile whose runtime cannot host adapters at all can serve none of them --
    reported as weights nothing matches rather than as unknown, because that is a settled answer
    the caller should act on.

    A deployment that does not exist is refused rather than answered with "unknown": the caller
    asked what a specific deployment can serve, and reporting every row as unevaluated reads to it
    as a page of adapters none of which are servable.
    """
    service = await get_aim_service_by_id(kube_client, namespace, deployment_id)
    if service is None:
        raise NotFoundException(f"AIM service {deployment_id} not found in namespace '{namespace}'")
    profile = await resolve_recorded_profile(kube_client, namespace, service.status.resolved_profile)
    if profile is None:
        return None
    if ADAPTER_PROFILE_FEATURE not in profile.spec.features:
        return ServedWeights(model_id=None, aim_id=None)
    return ServedWeights(model_id=profile.spec.model_id or None, aim_id=profile.spec.aim_id or None)


async def list_project_adapter_artifacts(
    kube_client: KubernetesClient,
    minio_client: MinioClient | None,
    namespace: str,
    query: ListArtifactsQuery,
) -> ArtifactsList:
    """List a project's adapters, newest first, one page at a time.

    Rows come from the AIMArtifact CRs the platform authored. Weights sitting in the project's
    adapter tree that no CR claims are not artifacts and are not reported: there is no record to
    name, address or delete them by.

    A readiness filter reads storage for every candidate rather than only the ones on the requested
    page: the verdict has to hold for the whole collection before it can be paginated. That is why
    it pulls in the recursive sweep -- one listing answers readiness for every prefix in the tree at
    once, where the alternative is a stat per CR against a thread pool the whole service shares.
    Plain browsing skips the sweep and pays only for the per-page stats of the page it asked for.
    """
    scan, artifacts = await asyncio.gather(
        _scan_adapter_storage(minio_client, namespace) if query.readiness is not None else _no_adapter_scan(),
        list_aim_artifacts_by_label_selector(kube_client, namespace, _PLATFORM_LABEL_SELECTOR),
    )

    # The full membership test rather than just the type filter, so list, get and delete share one
    # definition of the exposed collection.
    artifacts = [a for a in artifacts if is_platform_managed(a)]
    if query.type is not None:
        wanted_types = {t.value for t in query.type}
        artifacts = [a for a in artifacts if a.spec.type in wanted_types]

    candidates = [_candidate(a, scan) for a in artifacts]

    # asyncio.to_thread shares one executor across the process, so every storage fan-out below is
    # capped: unbounded, a large project would monopolise the workers each other request queues on.
    # A page is bounded in rows but not in pool pressure -- 100 rows is already 200 stats.
    limit = asyncio.Semaphore(READINESS_ADAPTER_CONCURRENCY)

    if query.readiness is not None:
        wanted = set(query.readiness)

        async def _bounded_readiness(candidate: _Candidate) -> ReadinessState:
            async with limit:
                return await _resolve_readiness(minio_client, candidate)

        resolved = await asyncio.gather(*(_bounded_readiness(c) for c in candidates))
        # Carry the verdict onto the survivors so the projection does not stat them a second time.
        candidates = [replace(c, readiness=r) for c, r in zip(candidates, resolved, strict=True) if r in wanted]

    # Newest first so pagination is stable and the most recently onboarded adapter leads the list.
    # Undated rows sort last rather than raising against dated ones.
    candidates.sort(
        key=lambda c: (
            _as_utc(c.artifact.metadata.creation_timestamp) or datetime.datetime.min.replace(tzinfo=datetime.UTC)
        ),
        reverse=True,
    )

    # One resolution for the whole page: every row is measured against the same deployment, so the
    # profile lookup does not belong inside the per-row fan-out below.
    served = await _served_weights(kube_client, namespace, query.servable_by) if query.servable_by is not None else None

    async def _bounded_response(candidate: _Candidate) -> ArtifactResponse:
        async with limit:
            return await _to_artifact_response(minio_client, candidate, namespace, served)

    page = paginate_list(candidates, page=query.page, page_size=query.page_size)
    data = await asyncio.gather(*(_bounded_response(c) for c in page.items))
    return ArtifactsList(
        data=list(data),
        pagination=PaginationMetadata(page=page.page, page_size=page.page_size, total=page.total),
    )


async def get_project_adapter_artifact(
    kube_client: KubernetesClient,
    minio_client: MinioClient | None,
    namespace: str,
    name: str,
) -> ArtifactResponse:
    """Fetch one adapter by name, in the same shape the list returns."""
    artifact = await get_aim_artifact(kube_client, namespace, name)
    if artifact is None or not is_platform_managed(artifact):
        raise NotFoundException(f"Artifact '{name}' not found in namespace '{namespace}'")
    return await _to_artifact_response(minio_client, _candidate(artifact, {}), namespace)


def _download_location(source_uri: str | None, namespace: str, name: str) -> tuple[str, str]:
    """Where an artifact's files may be signed from, confining them to the namespace's storage prefix.

    One bucket is shared by every project, so signing whatever the CR happens to record would turn a
    tampered or mis-reconciled sourceUri into working links against unrelated data elsewhere in the
    bucket. What the check confines to is the namespace's slugified prefix, the same granularity the
    onboarding parser enforces, and deliberately no narrower: artifacts legitimately sit in more than
    one tree under it — the prefix AIWB allocates for uploads, and the separate tree the fine-tuning
    engine writes its output to — so pinning this to either one would silently make everything in the
    other undownloadable.
    """
    location = split_s3_uri(source_uri)
    namespace_prefix = f"{slugify(namespace)}/"
    # Two rules are in play across this endpoint, and the difference between them is what the value
    # is for. Here it is a key prefix the server uses as-is, so the prefix rule applies: the same one
    # onboarding parses an S3 source with. The listing below applies the stricter
    # path_escapes_prefix, because those paths are handed to a client to join onto a local
    # destination, and a segment that resolves away moves the file it names.
    if (
        location is None
        or location[0] != MINIO_BUCKET
        or not location[1].startswith(namespace_prefix)
        or _prefix_escapes_namespace(location[1])
    ):
        raise ConflictException(
            f"Artifact '{name}' records its files at '{source_uri}', which is not inside this project's "
            f"storage (s3://{MINIO_BUCKET}/{namespace_prefix}), so they cannot be handed out."
        )
    return location


class _StoredFile(NamedTuple):
    """A file under an artifact's prefix: its path relative to the prefix, its size, and when it was last written."""

    path: str
    size: int | None
    modified: datetime.datetime | None = None


@dataclass(frozen=True)
class _ArtifactFiles:
    """An artifact's resolved storage location and the files stored under it, relative to the prefix."""

    artifact: AIMArtifactResource
    bucket: str
    prefix: str
    contents: list[_StoredFile]


async def _resolve_artifact_files(
    kube_client: KubernetesClient,
    minio_client: MinioClient,
    namespace: str,
    name: str,
    action: Literal["downloaded", "exported"],
) -> _ArtifactFiles:
    """Look the artifact up and list the files it may hand out, refusing what cannot be handed out.

    Shared by download and export so both refuse exactly the same artifacts: unknown or foreign
    names, storage outside the project, oversized or path-escaping prefixes, and adapters whose
    weights are missing. Nothing is signed or read beyond the listing. ``action`` is how the caller
    puts what was asked for, so a refusal names the operation the reader actually requested.
    """
    artifact = await get_aim_artifact(kube_client, namespace, name)
    if artifact is None or not is_platform_managed(artifact):
        raise NotFoundException(f"Artifact '{name}' not found in namespace '{namespace}'")

    bucket, prefix = _download_location(artifact.spec.source_uri, namespace, name)

    def _list_contents() -> tuple[list[_StoredFile], str | None]:
        """The prefix's files, or nothing and the reason the artifact cannot be handed out.

        Recursive, so a download hands back exactly what an upload may register: onboarding permits
        nested extras, and every file under the prefix comes back keyed on its path relative to
        the prefix. A recursive listing reports stored objects only — a subdirectory is not an entry
        of its own — so the entries read but not served are directory markers, which exist only
        where something stored one.

        The listing is paged and lazy, so how much of it is read is how much this pod fetches. Both
        bounds are therefore applied as it is read: the entry the file cap refuses on, and the
        marker-heavy prefix the entry bound refuses on, each settle the verdict where they are met.
        """
        contents: list[_StoredFile] = []
        files = 0
        entries = 0
        for obj in minio_client.client.list_objects(bucket, prefix=prefix, recursive=True):
            entries += 1
            if entries > MAX_ARTIFACT_LISTING_ENTRIES:
                return [], (
                    f"Artifact '{name}' holds more than the {MAX_ARTIFACT_LISTING_ENTRIES} entries "
                    f"one download reads at s3://{bucket}/{prefix}. Files of its own stop at "
                    f"{MAX_ARTIFACT_FILES}, so a prefix that reaches this is most likely dense with "
                    f"directory markers, which this API does not create."
                )
            path = obj.object_name.removeprefix(prefix)
            # A key ending in "/" names a directory rather than a file. The prefix ends in one, so
            # its own key lands here as an empty path and is the same kind of object as a nested
            # marker — one rule covers both. Empty, it is a marker: an object a console's "create
            # folder" leaves behind, naming a directory a download rebuilds anyway from the files
            # under it, so it is passed over. Carrying bytes it is not a marker, and there is no file
            # path to write it at, so it is refused instead. The file cap is stated in files a
            # download covers, so markers are skipped before it counts rather than against it —
            # which is why they need the entry bound above, or a prefix of nothing but markers would
            # never reach any cutoff.
            if not path or path.endswith("/"):
                if obj.size:
                    return [], (
                        f"Artifact '{name}' holds an object at s3://{bucket}/{prefix}{path} whose key "
                        f"names a directory yet carries bytes, so there is no path to write it at and "
                        f"its files cannot be handed out."
                    )
                continue
            # A NUL ends a name for anything that reads it as a C string, and zipfile does exactly
            # that to an entry name: "adapter_model.safetensors\x00extra" would be written as a
            # second "adapter_model.safetensors", and the archive's reader or extractor takes the
            # later entry over the real weights. A download hands the same path to the caller to
            # write at, so both refuse it here, where they share a verdict, rather than each
            # sanitising it differently or one of them starting a response that cannot be trusted.
            # Upload refuses a NUL too, so this is for a key that reached storage some other way; it
            # sits ahead of the escape check below so the refusal names the NUL.
            if "\x00" in path:
                return [], (
                    f"Artifact '{name}' holds an object at s3://{bucket}/{prefix}{path.replace(chr(0), '<NUL>')} "
                    f"whose path contains a NUL character, so its files cannot be handed out."
                )
            # What is left claims to be a file, and the response tells the caller to write it at its
            # own path, so a traversing or resolving-away segment would write outside the directory
            # being rebuilt or somewhere other than where the listing said. Onboarding rejects the
            # same shapes on the way in; a key that reached storage some other way is refused here
            # rather than dropped, because handing back less than the prefix holds yields an adapter
            # that looks complete and is not.
            if path_escapes_prefix(path):
                return [], (
                    f"Artifact '{name}' holds an object at s3://{bucket}/{prefix}{path} whose path "
                    f"relative to its prefix escapes it, so its files cannot be handed out."
                )
            # AIWB writes the manifest into the same prefix the caller's files go to, so counting
            # it against a cap the caller's own declaration is allowed to fill would make an upload
            # of exactly that many files permanently undownloadable. It is served like any other
            # object; only the count leaves it out. A nested copy is a file of the caller's and is
            # counted, matching the single root key AIWB writes and onboarding strips.
            if path != ADAPTER_MANIFEST_FILENAME:
                files += 1
                if files > MAX_ARTIFACT_FILES:
                    return [], (
                        f"Artifact '{name}' holds more than the {MAX_ARTIFACT_FILES} files one "
                        f"download covers at s3://{bucket}/{prefix}."
                    )
            contents.append(_StoredFile(path, obj.size, obj.last_modified))
        return contents, None

    # The iterator fetches as it is consumed, so the storage calls happen inside the thread rather
    # than at the call that creates it, and the guard has to span the consumption to catch them.
    try:
        contents, refusal = await asyncio.to_thread(_list_contents)
    except Exception as exc:
        raise ExternalServiceError(
            message=f"Failed to read the files of artifact '{name}' at s3://{bucket}/{prefix}.",
            detail=str(exc),
        ) from exc

    if refusal is not None:
        raise ConflictException(refusal)

    # PEFT completeness is what an adapter means, not what an artifact means. Every other type this
    # API grows has to answer this question for itself; until one does, it has no such requirement
    # and whatever sits at its prefix is downloadable.
    if artifact.spec.type == ADAPTER_ARTIFACT_TYPE:
        # aim-engine and the readiness stats read the PEFT files at the top of the prefix, so a
        # nested copy of one does not make the adapter usable and must not satisfy the check.
        root_filenames = frozenset(file.path for file in contents if "/" not in file.path)
        if _readiness_from_filenames(root_filenames) is not ReadinessState.READY:
            raise ConflictException(
                f"Artifact '{name}' cannot be {action}: its weights are not present at "
                f"s3://{bucket}/{prefix}. A complete adapter holds {', '.join(REQUIRED_PEFT_FILENAMES)}."
            )

    return _ArtifactFiles(artifact=artifact, bucket=bucket, prefix=prefix, contents=contents)


async def download_project_artifact(
    kube_client: KubernetesClient,
    minio_client: MinioClient,
    minio_external_client: MinioClient,
    namespace: str,
    name: str,
) -> ArtifactDownloadResponse:
    """Hand back one time-limited direct link per file under the artifact's storage prefix.

    The bytes never pass through this API. Links are signed against the external endpoint so the
    transfer runs between the caller and object storage; the in-cluster client only lists the prefix.

    Dataset download streams through the API instead, and the difference is the shape of the thing:
    a dataset is one file the caller asked for by id, while an artifact is a directory that can run
    to several gigabytes. Proxying that through the API pod is what the links avoid.

    Refused up front when the presigning endpoint is not externally addressable, for the same reason
    upload is: SigV4 covers the Host header, so a link signed against an unreachable host cannot be
    repaired by the caller, and a 200 carrying such links reports a success nobody can act on. The
    check precedes the lookup and the listing because no artifact in the project can be handed out
    on such an install — the verdict is about the install, not about this name.
    """
    _require_externally_addressable(minio_external_client, "download")

    resolved = await _resolve_artifact_files(kube_client, minio_client, namespace, name, "downloaded")
    bucket, prefix, contents = resolved.bucket, resolved.prefix, resolved.contents

    signed_at = _batch_signing_instant()
    expires_at = signed_at + _PRESIGNED_URL_EXPIRY

    def _make_download(path: str, size: int | None) -> DownloadInstruction:
        url = minio_external_client.generate_presigned_download_url(
            bucket=bucket,
            object_name=f"{prefix}{path}",
            expires=_PRESIGNED_URL_EXPIRY,
            request_date=signed_at,
        )
        return DownloadInstruction(path=path, url=url, size_bytes=size)

    # Signing is not the offline computation it looks like: no region is configured, so the client
    # resolves the bucket's location over the network on its first presign against it. That call
    # reaches the same storage the listing above does and is reported the same way.
    try:
        files = await asyncio.to_thread(lambda: [_make_download(file.path, file.size) for file in contents])
    except Exception as exc:
        raise ExternalServiceError(
            message=f"Failed to sign download links for artifact '{name}' at s3://{bucket}/{prefix}.",
            detail=str(exc),
        ) from exc

    return ArtifactDownloadResponse(files=files, expires_at=expires_at)


class _ChunkSink:
    """Unseekable write target for ``zipfile``, drained after each write so the archive streams.

    Without ``seek`` and ``tell`` the zip writer records each entry's sizes in a trailing data
    descriptor instead of rewinding to patch the header, which is what lets an archive of unknown
    final size be produced in one forward pass.
    """

    def __init__(self) -> None:
        self._chunks: list[bytes] = []

    def write(self, data: bytes, /) -> int:
        self._chunks.append(bytes(data))
        return len(data)

    def flush(self) -> None:
        """Nothing is buffered beyond what ``drain`` hands out."""

    def close(self) -> None:
        """Required by ``zipfile``'s writable protocol; the sink holds no resource to release."""

    def drain(self) -> bytes:
        data = b"".join(self._chunks)
        self._chunks.clear()
        return data


def _parse_annotation[T](artifact: AIMArtifactResource, annotation: str, adapter: pydantic.TypeAdapter[T]) -> T | None:
    """An annotation's JSON value, or None when absent or unreadable.

    Unreadable provenance is left out of an export rather than failing it: the weights are what the
    caller asked for, and the annotation is a record the engine or an earlier onboard wrote.
    """
    raw = artifact.metadata.annotations.get(annotation)
    if raw is None:
        return None
    try:
        return adapter.validate_json(raw)
    except pydantic.ValidationError as exc:
        logger.warning(f"Ignoring unreadable '{annotation}' on artifact '{artifact.metadata.name}': {exc}")
        return None


def _export_manifest(artifact: AIMArtifactResource) -> AdapterManifest | None:
    """The manifest an export carries: what the Workbench holds for the adapter, from its resource.

    None when the resource records no model id. A manifest requires one, and inventing a value would
    describe an adapter the platform never named, so such an export keeps whatever manifest is stored.
    """
    if artifact.spec.model_id is None:
        return None
    annotations = artifact.metadata.annotations
    return AdapterManifest(
        model_id=artifact.spec.model_id,
        compatible_with=artifact.spec.compatible_with,
        rank=artifact.spec.rank,
        display_name=annotations.get(DISPLAY_NAME_ANNOTATION),
        description=annotations.get(DESCRIPTION_ANNOTATION),
        hyperparameters=_parse_annotation(
            artifact, TRAINING_HYPERPARAMETERS_ANNOTATION, pydantic.TypeAdapter(FinetuningHyperparameters)
        ),
        training_datasets=_parse_annotation(
            artifact, TRAINING_DATASETS_ANNOTATION, pydantic.TypeAdapter(list[TrainingDatasetRef])
        ),
    )


def _export_filename(artifact: AIMArtifactResource) -> str:
    """Download name for the archive: the display name when it makes a plain ASCII slug, else the resource name.

    The slug keeps ASCII letters, digits, underscores and hyphens, lowercased, and is cut to a bounded length.
    """
    display_name = artifact.metadata.annotations.get(DISPLAY_NAME_ANNOTATION)
    slug = slugify(display_name) if display_name else ""
    # Header values travel as latin-1, so a slug in another script would be mangled in transit.
    if not slug.isascii():
        slug = ""
    # Cutting can leave a trailing hyphen, which the slug rules do not allow.
    slug = slug[:EXPORT_FILENAME_SLUG_MAX_LENGTH].rstrip("-")
    return f"{slug or artifact.metadata.name}.zip"


def _zip_entry(name: str, modified: datetime.datetime | None) -> zipfile.ZipInfo:
    """A deflated entry header stamped with ``modified``, or with the export time when none is known.

    Opening an entry by bare name would stamp it 1980-01-01, the zip format's earliest date, so the
    header is built here. A zip stores wall-clock time with no zone, so the time is written in UTC,
    to two-second precision. A date before 1980 cannot be stored and is raised to it.
    """
    instant = _as_utc(modified) or datetime.datetime.now(tz=datetime.UTC)
    stamp = instant.astimezone(datetime.UTC).timetuple()[:6]
    info = zipfile.ZipInfo(name, date_time=max(stamp, (1980, 1, 1, 0, 0, 0)))
    # A header passed in whole carries its own compression, and the default is to store uncompressed.
    info.compress_type = zipfile.ZIP_DEFLATED
    info.compress_level = EXPORT_COMPRESSION_LEVEL
    return info


def _zip_chunks(
    minio_client: MinioClient,
    bucket: str,
    prefix: str,
    root: str,
    contents: list[_StoredFile],
    manifest: AdapterManifest | None,
    manifest_modified: datetime.datetime | None,
) -> Generator[bytes]:
    """Yield a zip of the files, each under ``root/``, as it is produced.

    Each entry carries the time its file was last written to storage, so extracting the archive does
    not stamp everything with the zip format's earliest date. The generated manifest carries
    ``manifest_modified`` instead, since no stored file stands behind it.

    The central directory is written only after every file was read to the end. After any exception,
    including the generator being closed, nothing more is yielded, so the central directory never
    reaches the client. Readers that start from it (``unzip``, Python's ``zipfile``, the desktop
    extractors) refuse a truncated archive rather than opening it with files missing. Streaming
    extractors such as ``bsdtar`` do not need it and still extract every entry that finished before
    the cut, so a download that ended early has to be discarded, not used.
    """
    sink = _ChunkSink()
    archive = zipfile.ZipFile(sink, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=EXPORT_COMPRESSION_LEVEL)
    if manifest is not None:
        with archive.open(_zip_entry(f"{root}/{ADAPTER_MANIFEST_FILENAME}", manifest_modified), "w") as entry:
            entry.write(serialize_adapter_manifest(manifest))
        yield sink.drain()
    for file in contents:
        if manifest is not None and file.path == ADAPTER_MANIFEST_FILENAME:
            continue
        # force_zip64: the size is not known up front on this path and a weights file can pass 4 GiB.
        with archive.open(_zip_entry(f"{root}/{file.path}", file.modified), "w", force_zip64=True) as entry:
            for chunk in minio_client.stream_object(bucket, f"{prefix}{file.path}", chunk_size=_EXPORT_CHUNK_BYTES):
                entry.write(chunk)
                data = sink.drain()
                if data:
                    yield data
    archive.close()
    yield sink.drain()


async def export_project_artifact(
    kube_client: KubernetesClient,
    minio_client: MinioClient,
    namespace: str,
    name: str,
) -> StreamingResponse:
    """Stream the artifact's files as one zip, with a manifest describing the artifact as the Workbench holds it.

    Unlike download this carries the bytes through the API, compressed: an adapter is far smaller
    zipped than stored, and the caller gets one file instead of one link per file. Every refusal
    download makes is made here, before the first byte, so it reaches the caller as a status and
    never as a broken archive.

    The archive holds one folder named for the artifact, so extracting it yields a directory that
    both PEFT tooling and folder onboarding accept as it is. When the resource names a model, the
    manifest in it is generated from the resource and replaces any stored one.
    """
    resolved = await _resolve_artifact_files(kube_client, minio_client, namespace, name, "exported")
    # A file whose size storage did not report counts as nothing: the cap is a guard against a prefix
    # far past what finishes in time, not an exact account, and /download is not bound by it.
    total_bytes = sum(file.size or 0 for file in resolved.contents)
    if total_bytes > MAX_EXPORT_BYTES:
        raise ConflictException(
            f"Artifact '{name}' is too large to export: its files hold {total_bytes // _MIB} MB and an export "
            f"carries at most {MAX_EXPORT_SIZE_MB} MB. Fetch its files with /download instead."
        )
    manifest = _export_manifest(resolved.artifact)
    headers = {
        "Content-Disposition": f'attachment; filename="{_export_filename(resolved.artifact)}"',
        # The archive is the adapter's weights; nothing between here and the caller should keep a copy.
        "Cache-Control": "no-store",
    }

    # Taken after every refusal that does not depend on load, so an unknown or unusable artifact is
    # reported as such even when the server is busy.
    slot = _ExportSlot()

    async def _stream() -> AsyncGenerator[bytes]:
        # Lazy: nothing runs, and nothing is opened in storage, until the first chunk is requested.
        chunks = _zip_chunks(
            minio_client,
            resolved.bucket,
            resolved.prefix,
            name,
            resolved.contents,
            manifest,
            resolved.artifact.metadata.creation_timestamp,
        )
        try:
            async for chunk in iterate_in_threadpool(chunks):
                yield chunk
        finally:
            # Closing here stops the generator, and with it the open storage stream, now rather than
            # whenever it is garbage collected. The worker thread is never inside it at this point:
            # a thread started for the next chunk finishes before cancellation reaches this frame.
            try:
                chunks.close()
            finally:
                # Frees the slot as soon as the stream ends, rather than after the response has finished sending.
                slot.release()

    try:
        return _ExportResponse(_stream(), slot, media_type="application/zip", headers=headers)
    except BaseException:
        slot.release()
        raise


def _fine_tuned_run_prefix(namespace: str, source_uri: str | None) -> str | None:
    """The run folder a fine-tuning job wrote this adapter into, or None if the source is not one.

    Fine-tuning writes each run under ``<project>/finetuned-models/<base model>/<run-id>/``, with the
    adapter weights in a terminal directory beside run-level files (manifest, metadata) that nothing
    else references. The whole run folder is the unit AIWB allocated, so it is what gets reclaimed.

    ``spec.sourceUri`` is patchable by anyone with RBAC on the CR, so only this project's tree, in
    the platform bucket, ending in a run segment AIWB mints as a UUID, qualifies — anything looser
    could widen the recursive sweep to other runs or the whole project.
    """
    parsed = urlparse(source_uri) if source_uri else None
    raw_parts = parsed.path.split("/") if parsed else []
    if any(part in {"", ".", ".."} for part in raw_parts[1:-1]):
        return None
    location = split_s3_uri(source_uri)
    if location is None or location[0] != MINIO_BUCKET:
        return None
    parts = location[1].rstrip("/").split("/")
    if (
        len(parts) < 5
        or parts[0] != slugify(namespace)
        or parts[1] != "finetuned-models"
        or parts[-1] not in _FINE_TUNED_ADAPTER_DIRS
        or any(part in {"", ".", ".."} for part in parts)
    ):
        return None
    try:
        if str(UUID(parts[-2])) != parts[-2]:
            return None
    except ValueError:
        return None
    return f"{'/'.join(parts[:-1])}/"


def _owned_storage_prefix(namespace: str, name: str, artifact: AIMArtifactResource) -> str | None:
    """The object-storage prefix AIWB allocated for this adapter, or None if it owns none.

    Two authors allocate storage: the upload path, which records it in a create-time annotation, and
    the fine-tuning engine, whose output lands in a run folder AIWB named. Anything else — onboarded
    from the caller's own storage, or created before the annotation existed — owns no files.
    """
    if artifact.metadata.labels.get(MANAGED_BY_LABEL) == MANAGED_BY_FINE_TUNING:
        return _fine_tuned_run_prefix(namespace, artifact.spec.source_uri)

    uri = artifact.metadata.annotations.get(MANAGED_STORAGE_URI_ANNOTATION)
    if not uri:
        return None

    # The annotation is patchable by anyone with RBAC on the CR, so the sweep target is the prefix
    # this artifact's own name derives to, and the recorded value only has to agree with it. Any
    # other value — another project's tree, the adapter root, a sibling adapter's prefix — is
    # tampering and is skipped with a warning rather than refused, so it cannot make the CR
    # undeletable through the API.
    #
    # Equality rather than a shape check, because shape alone admits any sibling adapters/<x>/. An
    # unclaimed one is reachable in practice: the upload path signs presigned URLs before creating
    # the CR, so a failed create leaves populated storage no artifact claims — the co-claimant scan
    # would find nothing to object, and caller-owned files would go with the sweep.
    prefix = get_adapter_artifact_prefix(namespace, name)
    if split_s3_uri(uri) != (MINIO_BUCKET, prefix):
        logger.warning(
            f"AIMArtifact '{name}' in namespace {namespace} records managed storage at '{uri}', which is not the "
            f"prefix allocated for it (s3://{MINIO_BUCKET}/{prefix}). Deleting the artifact without reclaiming it."
        )
        return None
    return prefix


def _abort_all_multipart_uploads(minio_client: MinioClient, prefix: str) -> None:
    """Abort every multipart upload still open under a prefix before its objects are swept.

    Storage raises `NoSuchUpload` for an upload that finished or was aborted between the listing and
    this call — a race with a client completing or cancelling the same upload — which is the delete
    already in progress, not a failure of it.
    """
    for object_name, upload_id in minio_client.list_multipart_uploads(MINIO_BUCKET, prefix):
        try:
            minio_client.abort_multipart_upload(MINIO_BUCKET, object_name, upload_id)
        except S3Error as exc:
            if exc.code != "NoSuchUpload":
                raise


async def _reclaim_managed_storage(
    kube_client: KubernetesClient,
    minio_client: MinioClient | None,
    namespace: str,
    name: str,
    artifact: AIMArtifactResource,
) -> None:
    """Delete the object-storage prefix AIWB allocated for an uploaded or fine-tuned adapter.

    Called before the CR is removed, so a failed sweep aborts the whole delete and leaves a visible,
    retryable artifact rather than a prefix nothing owns.
    """
    prefix = _owned_storage_prefix(namespace, name, artifact)
    if prefix is None:
        return
    uri = f"s3://{MINIO_BUCKET}/{prefix}"

    if minio_client is None:
        raise ExternalServiceError(
            f"Artifact '{name}' owns weights at {uri}, but object storage is not configured, so they cannot be "
            f"reclaimed. The artifact was left in place; retry once storage is reachable."
        )

    # Unselected and unvalidated: a foreign record claims a prefix as effectively as a platform one,
    # and an artifact the typed listing would drop for an unrelated shape problem claims it just as
    # effectively as one that parses. Sweeping storage another AIMArtifact still points at breaks it.
    #
    # Descendants count as claimants because the sweep is recursive: S3-source onboarding accepts any
    # prefix inside the project, so an artifact validly registered at .../a-1/checkpoint/ loses its
    # files when .../a-1/ goes. Ancestors deliberately do not — a claim on the adapters root keeps
    # its own files above the swept child, and honouring it would block reclamation project-wide.
    def _claims_swept_storage(source_uri: str) -> bool:
        claimed = split_s3_uri(source_uri)
        return claimed is not None and claimed[0] == MINIO_BUCKET and claimed[1].startswith(prefix)

    claimants = await list_aim_artifact_source_uris(kube_client, namespace)
    co_claimants = sorted(
        other for other, source_uri in claimants.items() if other != name and _claims_swept_storage(source_uri)
    )
    if co_claimants:
        logger.info(
            f"Deleting AIMArtifact '{name}' in namespace {namespace} without reclaiming {uri}: still claimed by "
            f"{', '.join(co_claimants)}."
        )
        return

    try:
        # remove_objects (inside delete_from_s3) only removes objects that finished uploading. A
        # multipart upload left open has no object yet, so its parts would otherwise outlive the CR
        # that was the only record of them, consuming storage nothing can ever reach again.
        await asyncio.to_thread(_abort_all_multipart_uploads, minio_client, prefix)
        await delete_from_s3(prefix, minio_client, name, operation="deleting adapter weights")
        # Some stores keep a zero-byte directory marker at the prefix key itself, which the
        # recursive delete does not remove, leaving an empty folder visible in the bucket.
        await delete_object_from_s3(prefix, minio_client, name, operation="deleting adapter folder marker")
    except NotFoundException:
        # A prefix already gone is the end state the delete asks for, the same reading the endpoint
        # gives a missing artifact.
        logger.info(f"Adapter weights at {uri} were already absent when deleting AIMArtifact '{name}'.")
    except ExternalServiceError:
        raise
    except Exception as exc:
        # handle_s3_operation maps only S3Error and S3SyncError, so a transport failure would reach
        # the caller as a 500 and an AccessDenied on AIWB's own credentials as a 403 reading as
        # though the caller were forbidden. The route documents object-storage failure as 502.
        raise ExternalServiceError(
            message=f"Failed to reclaim adapter weights at {uri} while deleting artifact '{name}'.",
            detail=str(exc),
        ) from exc


async def delete_project_adapter_artifact(
    kube_client: KubernetesClient,
    minio_client: MinioClient | None,
    namespace: str,
    name: str,
    force: bool = False,
) -> bool:
    """Delete an adapter artifact unless an AIMService still references it.

    Returns True when a delete was accepted (caller maps to 202) and False when the artifact was
    already gone (204). Raises DeletionConflictException (409) if any AIMService lists it as an
    adapter — deleting live-referenced weights breaks those deployments on their next reload rather
    than while they run.

    Storage AIWB itself allocated — an uploaded adapter's prefix, or the whole run folder of an
    adapter a fine-tuning job produced — is reclaimed before the CR is removed. Files onboarded from
    storage the caller already owned are left alone.

    ``force`` overrides only the check for adapters in use by a running service, leaving the
    referencing services untouched: a running replica keeps serving the weights it already loaded
    and fails to reload them on restart. It deliberately does not delete or detach those services —
    an AIMService serves a base model and may carry several adapters, so tearing one down to remove
    a single adapter would take the whole deployment with it. Storage cleanup must succeed either
    way: when a sweep is required and fails, the artifact is not deleted, so a failed sweep never
    leaves a prefix nothing owns. Cases where no sweep is required — caller-owned files, or a prefix
    another artifact still claims — leave the files in place by design.

    ``force`` does not widen which artifacts are reachable. An artifact outside this API's
    collection is still reported as already gone rather than deleted: that is an ownership
    boundary, not a safety check, and it is indistinguishable from absent to every other endpoint
    here.
    """
    artifact = await get_aim_artifact(kube_client, namespace, name)
    if artifact is None or not is_platform_managed(artifact):
        return False

    referencing = await list_aim_services_referencing_artifact(kube_client, namespace, name)
    if referencing:
        blocking = ", ".join(sorted(referencing))
        if not force:
            raise DeletionConflictException(
                f"Artifact '{name}' is referenced by AIMService(s): {blocking}. Use force=true to delete anyway."
            )
        logger.warning(
            f"Force-deleting AIMArtifact '{name}' in namespace {namespace} while still referenced by "
            f"AIMService(s): {blocking}. Those deployments will fail to reload the adapter on restart."
        )

    # Storage first: reclaiming after the CR is gone would leave the prefix orphaned and invisible
    # whenever the sweep fails.
    await _reclaim_managed_storage(kube_client, minio_client, namespace, name, artifact)
    return await delete_aim_artifact(kube_client, namespace, name)
