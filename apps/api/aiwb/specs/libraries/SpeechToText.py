# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Python helpers for the AIWB catalog speech-to-text (STT) E2E flow.

Keeps the non-trivial logic out of the ``.resource`` layer, per the repo
convention that keyword bodies delegate real work to libraries:

- selecting a transcription-capable AIM from the catalog by its tags,
- selecting a base image that can serve a custom speech-to-text model, the
  repositories the deployed API accepts for it, and an accelerator it supports,
- collecting every page of deployments listed for a capability,
- editing a model's tags with a read-back check, and restoring them, and
- producing a valid audio upload in-memory so the audio-endpoint tests need no
  committed binary fixture.
"""

import io
import math
import re
import struct
import subprocess
import wave
from collections.abc import Callable
from typing import Any

from robot.api import logger
from robot.api.deco import keyword
from robot.libraries.BuiltIn import BuiltIn

_KUBECTL_TIMEOUT_SECONDS = 10
# The paged list endpoints cap a page at 100; this bounds a traversal at 5000 items.
_PAGE_SIZE = 100
_MAX_PAGES = 50

# Mirrors the backend TRANSCRIPTION_TAG_VALUES (apps/api/aiwb/app/aims/constants.py)
# and the UI's copy (apps/ui/aiwb/lib/app/aims.ts): a model advertising any of these
# tags is speech-to-text capable.
TRANSCRIPTION_TAG_VALUES = (
    "transcription",
    "speech-to-text",
    "automatic-speech-recognition",
)


# Mirrors the server's audio base naming pattern (AUDIO_CAPABLE_BASE_REPOSITORY_PATTERN in
# apps/api/aiwb/app/custom_models/constants.py): onboarding accepts a speech-to-text source
# on a repository named ``<name>-audio-base``, or on one the install adds through
# AIM_AUDIO_CAPABLE_BASE_REPOSITORIES, so selecting anything else would be rejected at
# onboard rather than skipped.
AUDIO_CAPABLE_BASE_REPOSITORY_PATTERN = re.compile(r"[a-z0-9]+(?:[._-][a-z0-9]+)*-audio-base")


@keyword("Audio Capable Base Image")
def audio_capable_base_image(
    families: list[dict[str, Any]], configured_repositories: str = ""
) -> dict[str, str] | None:
    """Return the newest image of the first audio-capable base-image family, or None.

    ``families`` is the ``data`` list of GET /v1/cluster/aim-images, whose tags are
    already newest-first. ``configured_repositories`` is the comma-separated
    AIM_AUDIO_CAPABLE_BASE_REPOSITORIES the API is deployed with, which it accepts
    on top of the naming pattern. The result carries the full ``image`` reference and its
    ``repository`` and ``tag``. None (not an error) signals "no audio runtime
    registered" so the caller can skip rather than fail on clusters without one.
    """
    configured = {
        repository.strip().lower() for repository in str(configured_repositories).split(",") if repository.strip()
    }
    for family in families:
        repository = str(family.get("repository") or "").strip()
        # The API judges the image by its repository's last path segment, not the family id.
        name = repository.rsplit("/", 1)[-1].strip().lower()
        tags = [str(tag).strip() for tag in (family.get("tags") or []) if str(tag).strip()]
        if (name in configured or AUDIO_CAPABLE_BASE_REPOSITORY_PATTERN.fullmatch(name)) and repository and tags:
            separator = "@" if tags[0].startswith("sha256:") else ":"
            return {"image": f"{repository}{separator}{tags[0]}", "repository": repository, "tag": tags[0]}
    return None


@keyword("Configured Audio Capable Base Repositories")
def configured_audio_capable_base_repositories(namespace: str, deployment: str = "aiwb-api") -> str:
    """Return AIM_AUDIO_CAPABLE_BASE_REPOSITORIES from the deployed API, or '' when unset.

    Read from the API deployment, the value the API itself uses, so the image chosen
    is one onboarding accepts on this install. An unreadable deployment logs a
    warning and yields '', leaving only the naming pattern.
    """
    jsonpath = (
        'jsonpath={.spec.template.spec.containers[*].env[?(@.name=="AIM_AUDIO_CAPABLE_BASE_REPOSITORIES")].value}'
    )
    try:
        result = subprocess.run(
            ["kubectl", "get", "deployment", deployment, "-n", namespace, "-o", jsonpath],
            capture_output=True,
            text=True,
            timeout=_KUBECTL_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warn(f"Could not read AIM_AUDIO_CAPABLE_BASE_REPOSITORIES from {deployment}: {exc}")
        return ""
    if result.returncode != 0:
        logger.warn(f"Could not read AIM_AUDIO_CAPABLE_BASE_REPOSITORIES from {deployment}: {result.stderr.strip()}")
        return ""
    return result.stdout.strip()


@keyword("Accelerator Model Supported By Base Image")
def accelerator_model_supported_by_base_image(
    accelerators: list[dict[str, Any]], base_image_options: dict[str, Any]
) -> str:
    """First cluster GPU ``acceleratorModel`` the base image has profiles for, or ''.

    ``accelerators`` is the ``data`` list of GET /v1/cluster/accelerators and
    ``base_image_options`` the per-image runtime options for the chosen image. ''
    means the image reports no models yet, so the onboard sends no override.
    """
    supported = {str(model).strip() for model in (base_image_options.get("acceleratorModels") or [])}
    for entry in accelerators:
        model = str(entry.get("acceleratorModel") or "").strip()
        if str(entry.get("acceleratorType") or "").lower() == "gpu" and model in supported:
            return model
    return ""


def collect_paged_ids(fetch_page: Callable[[int], dict[str, Any]]) -> list[str]:
    """Collect every item ``id`` of a paged listing, up to ``pagination.total``.

    ``fetch_page`` returns the JSON body of a 1-based page. Fails when the listing
    ends early (an empty page, or ``_MAX_PAGES`` pages) before the reported total:
    a partial list would let an "is not listed" assertion pass on a missing page.
    """
    ids: list[str] = []
    total = 0
    for page in range(1, _MAX_PAGES + 1):
        body = fetch_page(page)
        total = int((body.get("pagination") or {}).get("total") or 0)
        page_ids = [item["id"] for item in body.get("data") or []]
        ids.extend(page_ids)
        if len(ids) >= total:
            return ids
        if not page_ids:
            break
    raise AssertionError(f"Listing ended after {len(ids)} of {total} items reported by its pagination")


@keyword("Ids Of Deployments With Capability")
def ids_of_deployments_with_capability(namespace: str, capability: str) -> list[str]:
    """Ids of every inference deployment in ``namespace`` with ``capability``, across all pages."""

    def fetch_page(page: int) -> dict[str, Any]:
        response = BuiltIn().run_keyword(
            "List AIM Services",
            namespace,
            "expected_status=200",
            f"capability={capability}",
            f"page={page}",
            f"page_size={_PAGE_SIZE}",
        )
        return response.json()

    return collect_paged_ids(fetch_page)


@keyword("Custom Model Tags")
def custom_model_tags(namespace: str, model_name: str) -> list[str]:
    response = BuiltIn().run_keyword("Get Custom Model", namespace, model_name, "expected_status=200")
    return list(response.json()["tags"])


def _patch_custom_model_tags(namespace: str, model_name: str, tags: list[str]) -> None:
    BuiltIn().run_keyword("Patch Onboarded Model", namespace, model_name, {"tags": tags}, "expected_status=200")


@keyword("Replace Custom Model Tags")
def replace_custom_model_tags(namespace: str, model_name: str, *tags: str) -> None:
    """Replace the model's tags and read them back, so a check relying on the edit cannot
    pass on unedited tags."""
    _patch_custom_model_tags(namespace, model_name, list(tags))
    stored = custom_model_tags(namespace, model_name)
    if stored != list(tags):
        raise AssertionError(f"The tag edit on {model_name} did not take: expected {list(tags)}, got {stored}")


@keyword("Restore Custom Model Tags")
def restore_custom_model_tags(model_name: str | None, tags: list[str] | None) -> None:
    """Put back the tags an edit replaced; nothing to restore when no edit saved them.

    The namespace is resolved only once there is something to restore, so a scenario whose
    project setup failed still tears down cleanly.
    """
    if tags is None or model_name is None:
        return
    namespace = BuiltIn().run_keyword("Get Project Namespace")
    _patch_custom_model_tags(namespace, model_name, list(tags))


def _entry_tags(aim: dict[str, Any]) -> set[str]:
    """Return a catalog entry's tags from ``status.imageMetadata.model.tags``.

    This is the same field the backend capability classifier reads
    (apps/api/aiwb/app/aims/gateway.py) and the tested precedent in
    ``ChatAssertions.py`` uses, so selection here agrees with what the inference
    list surfaces under ``capability=transcription``.
    """
    model = ((aim.get("status") or {}).get("imageMetadata") or {}).get("model") or {}
    return {tag.strip() for tag in (model.get("tags") or []) if isinstance(tag, str) and tag.strip()}


@keyword("First Transcription Capable Aim Name")
def first_transcription_capable_aim_name(aims: list[dict[str, Any]]) -> str | None:
    """Return the ``metadata.name`` of the first transcription-tagged AIM, or None.

    None (not an error) signals "no such model in this catalog" so the caller can
    skip rather than fail on clusters without a Whisper AIM image.
    """
    transcription = set(TRANSCRIPTION_TAG_VALUES)
    for aim in aims:
        if _entry_tags(aim) & transcription:
            name = (aim.get("metadata") or {}).get("name") or ""
            if name:
                return name
    return None


@keyword("Synthetic Audio Upload")
def synthetic_audio_upload(
    field: str = "file",
    filename: str = "audio.wav",
    seconds: float = 1.0,
    frequency: float = 440.0,
    sample_rate: int = 16000,
) -> dict[str, tuple[str, bytes, str]]:
    """Return a requests-style multipart ``files`` mapping carrying a synthetic WAV.

    The clip is a short mono sine tone. The audio endpoints are exercised for their
    contract (a 200 with a ``text`` field), not for exact recognized words — a
    synthetic tone yields no deterministic transcript, and committing a real speech
    sample would add a binary fixture for no extra coverage of the request path.
    """
    wav_bytes = _sine_wav(float(seconds), float(frequency), int(sample_rate))
    return {field: (filename, wav_bytes, "audio/wav")}


@keyword("Silent WAV Bytes")
def silent_wav_bytes(data_bytes: int = 1600) -> bytes:
    """Return a valid 8 kHz mono 16-bit WAV of silence carrying ``data_bytes`` of samples.

    Built in memory so the suites carry no binary fixture. For tests that assert how the
    gateway treats a multipart body, not transcription quality; size it past a body limit
    to exercise that limit.
    """
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)  # 16-bit PCM
        wav.setframerate(8000)
        wav.writeframes(bytes(int(data_bytes)))
    return buffer.getvalue()


def _sine_wav(seconds: float, frequency: float, sample_rate: int) -> bytes:
    amplitude = 16000  # < int16 max, with headroom
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)  # 16-bit PCM
        wav.setframerate(sample_rate)
        frames = bytearray()
        for i in range(int(seconds * sample_rate)):
            sample = int(amplitude * math.sin(2 * math.pi * frequency * (i / sample_rate)))
            frames += struct.pack("<h", sample)
        wav.writeframes(bytes(frames))
    return buffer.getvalue()
