# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Tests for the SpeechToText Robot library: tag-based model selection and the
synthetic WAV upload fixture."""

import io
import subprocess
import sys
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).parent / "libraries"))

import SpeechToText


def _aim(name: str, tags: list[str] | None = None, labels: dict[str, str] | None = None) -> dict:
    """Build a catalog AIM entry shaped like GET /v1/inference/models."""
    return {
        "metadata": {"name": name, "labels": labels or {}},
        "status": {"imageMetadata": {"model": {"tags": tags or []}}},
    }


@pytest.mark.parametrize("tag", list(SpeechToText.TRANSCRIPTION_TAG_VALUES))
def test_selects_model_carrying_each_transcription_tag(tag):
    aims = [_aim("chat-model", tags=["chat"]), _aim("whisper", tags=[tag, "audio"])]
    assert SpeechToText.first_transcription_capable_aim_name(aims) == "whisper"


def test_returns_first_match_in_order():
    aims = [
        _aim("chat-model", tags=["chat"]),
        _aim("whisper-a", tags=["transcription"]),
        _aim("whisper-b", tags=["speech-to-text"]),
    ]
    assert SpeechToText.first_transcription_capable_aim_name(aims) == "whisper-a"


def test_returns_none_when_no_transcription_model():
    aims = [_aim("chat-model", tags=["chat"]), _aim("vision", tags=["image-text-to-text"])]
    assert SpeechToText.first_transcription_capable_aim_name(aims) is None


def test_ignores_tags_present_only_on_legacy_metadata_label():
    # Tags must come from status.imageMetadata.model.tags (the backend-matching field).
    # A model that only carries the old metadata label is deliberately not selected.
    aims = [_aim("legacy", tags=[], labels={"org.amd.silogen.model.tags": "transcription"})]
    assert SpeechToText.first_transcription_capable_aim_name(aims) is None


def test_tolerates_missing_or_malformed_status():
    aims = [{"metadata": {"name": "no-status"}}, {"metadata": {"name": "empty"}, "status": {}}]
    assert SpeechToText.first_transcription_capable_aim_name(aims) is None


def test_synthetic_audio_upload_is_a_valid_wav():
    files = SpeechToText.synthetic_audio_upload(seconds=0.5, sample_rate=16000)
    assert set(files) == {"file"}
    filename, payload, content_type = files["file"]
    assert filename == "audio.wav"
    assert content_type == "audio/wav"

    with wave.open(io.BytesIO(payload), "rb") as wav:
        assert wav.getnchannels() == 1
        assert wav.getsampwidth() == 2  # 16-bit PCM
        assert wav.getframerate() == 16000
        assert wav.getnframes() == 8000  # 0.5s * 16 kHz


def test_silent_wav_bytes_is_a_valid_wav_of_the_requested_size():
    payload = SpeechToText.silent_wav_bytes(data_bytes=5 * 1024 * 1024)
    with wave.open(io.BytesIO(payload), "rb") as wav:
        assert wav.getnchannels() == 1
        assert wav.getsampwidth() == 2
        assert wav.getframerate() == 8000
        assert wav.getnframes() == 5 * 1024 * 1024 // 2


def _family(family_id: str, repository: str | None, tags: list[str]) -> dict:
    """Build an image family shaped like GET /v1/cluster/aim-images."""
    return {"familyId": family_id, "displayName": family_id, "repository": repository, "tags": tags}


@pytest.mark.parametrize(
    "family_id",
    # The published audio bases and a future accelerator variant following the pattern.
    ["aim-audio-base", "aim-instinct-vllm-audio-base", "aim-mi355x-vllm-audio-base"],
)
def test_audio_base_image_picks_the_newest_tag_of_an_audio_family(family_id):
    families = [
        _family("automatic", None, []),
        _family("aim-base", "amdenterpriseai/aim-base", ["0.13.1"]),
        _family(family_id, f"silogenai/{family_id}", ["2026.12.0", "2026.11.0"]),
    ]
    assert SpeechToText.audio_capable_base_image(families) == {
        "image": f"silogenai/{family_id}:2026.12.0",
        "repository": f"silogenai/{family_id}",
        "tag": "2026.12.0",
    }


def test_audio_base_image_accepts_any_audio_base_family_the_server_pattern_accepts():
    # The server accepts every ``<name>-audio-base`` repository, so a new accelerator's image is selected.
    families = [_family("aim-mi355x-vllm-audio-base", "example.com/aim-mi355x-vllm-audio-base", ["1.0"])]
    assert SpeechToText.audio_capable_base_image(families) == {
        "image": "example.com/aim-mi355x-vllm-audio-base:1.0",
        "repository": "example.com/aim-mi355x-vllm-audio-base",
        "tag": "1.0",
    }


def test_audio_base_image_is_none_without_an_audio_family():
    # A repository that merely mentions audio is not one onboarding accepts: the pattern
    # is a full-name suffix, not a substring.
    families = [
        _family("aim-base", "amdenterpriseai/aim-base", ["0.13.1"]),
        _family("aim-audio-experiments", "example.com/aim-audio-experiments", ["1.0"]),
        _family("aim-audio-base-chat", "example.com/aim-audio-base-chat", ["1.0"]),
    ]
    assert SpeechToText.audio_capable_base_image(families) is None


def test_audio_base_image_skips_an_audio_family_without_a_published_tag():
    assert SpeechToText.audio_capable_base_image([_family("aim-audio-base", "x/aim-audio-base", [])]) is None


def test_audio_base_image_accepts_a_repository_the_install_configures():
    # A name outside the <name>-audio-base pattern needs the install's configuration.
    families = [_family("vendor-asr-base", "example.com/vendor-asr-base", ["1.0"])]
    assert SpeechToText.audio_capable_base_image(families) is None
    assert (
        SpeechToText.audio_capable_base_image(families, " other-repo , Vendor-ASR-Base ")["image"]
        == "example.com/vendor-asr-base:1.0"
    )


def _completed(returncode: int, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=["kubectl"], returncode=returncode, stdout=stdout, stderr=stderr)


def test_configured_audio_repositories_are_read_from_the_api_deployment():
    with patch.object(SpeechToText.subprocess, "run", return_value=_completed(0, "aim-a, aim-b\n")) as run:
        assert SpeechToText.configured_audio_capable_base_repositories("aiwb") == "aim-a, aim-b"
    args = run.call_args.args[0]
    assert args[:6] == ["kubectl", "get", "deployment", "aiwb-api", "-n", "aiwb"]
    assert "AIM_AUDIO_CAPABLE_BASE_REPOSITORIES" in args[-1]


@pytest.mark.parametrize(
    "outcome",
    [
        _completed(1, stderr="forbidden"),
        subprocess.TimeoutExpired(cmd="kubectl", timeout=10),
        FileNotFoundError("kubectl"),
    ],
)
def test_configured_audio_repositories_fall_back_to_none_when_unreadable(outcome):
    # Falling back to only the naming pattern makes the suite skip, never fail, on an unreadable install.
    side_effect = outcome if isinstance(outcome, Exception) else None
    return_value = None if side_effect else outcome
    with patch.object(SpeechToText.subprocess, "run", side_effect=side_effect, return_value=return_value):
        assert SpeechToText.configured_audio_capable_base_repositories("aiwb") == ""


def _accelerator(model: str, accelerator_type: str = "gpu") -> dict:
    return {"acceleratorType": accelerator_type, "acceleratorModel": model}


def test_accelerator_is_a_cluster_gpu_the_base_image_supports():
    # On a mixed cluster the first GPU may be one the audio image has no profile for.
    accelerators = [_accelerator("RX7900"), _accelerator("EPYC", "cpu"), _accelerator("MI300X")]
    options = {"acceleratorModels": ["MI300X", "MI355X"]}
    assert SpeechToText.accelerator_model_supported_by_base_image(accelerators, options) == "MI300X"


def test_accelerator_is_empty_when_the_base_image_reports_no_models():
    assert SpeechToText.accelerator_model_supported_by_base_image([_accelerator("MI300X")], {}) == ""


def _pages(*pages: list[str], total: int) -> tuple[Callable[[int], dict], list[int]]:
    bodies = [{"data": [{"id": i} for i in ids], "pagination": {"total": total}} for ids in pages]
    calls: list[int] = []

    def fetch(page: int) -> dict:
        calls.append(page)
        return bodies[page - 1] if page <= len(bodies) else {"data": [], "pagination": {"total": total}}

    return fetch, calls


def test_paged_ids_follow_every_page_until_the_total():
    fetch, calls = _pages(["a", "b"], ["c"], total=3)
    assert SpeechToText.collect_paged_ids(fetch) == ["a", "b", "c"]
    assert calls == [1, 2]


def test_paged_ids_of_an_empty_listing_are_empty():
    fetch, calls = _pages([], total=0)
    assert SpeechToText.collect_paged_ids(fetch) == []
    assert calls == [1]


def test_paged_ids_fail_when_the_listing_ends_before_its_total():
    # A partial list would let an "is not listed" check pass on a page never read.
    fetch, _ = _pages(["a"], total=5)
    with pytest.raises(AssertionError, match="1 of 5"):
        SpeechToText.collect_paged_ids(fetch)


def test_paged_ids_fail_when_the_page_bound_is_reached_before_the_total():
    def fetch(page: int) -> dict:
        return {"data": [{"id": f"svc-{page}"}], "pagination": {"total": 10**9}}

    with pytest.raises(AssertionError):
        SpeechToText.collect_paged_ids(fetch)


def test_audio_base_image_is_judged_by_repository_name_not_family_id():
    audio = _family("custom-family", "registry.example.com/org/aim-audio-base", ["1.0"])
    misleading = _family("aim-audio-base", "registry.example.com/org/other-runtime", ["2.0"])
    assert SpeechToText.audio_capable_base_image([misleading]) is None
    assert SpeechToText.audio_capable_base_image([misleading, audio])["tag"] == "1.0"


class _Response:
    def __init__(self, body: dict) -> None:
        self._body = body

    def json(self) -> dict:
        return self._body


class _ModelApi:
    """Stands in for the Robot API keywords the tag helpers run, over one model's stored tags."""

    def __init__(self, tags: list[str], apply_patches: bool = True) -> None:
        self.tags = tags
        self.apply_patches = apply_patches
        self.calls: list[tuple] = []

    def run_keyword(self, name: str, *args: Any) -> Any:
        self.calls.append((name, *args))
        if name == "Get Project Namespace":
            return "ns"
        if name == "Get Custom Model":
            return _Response({"tags": list(self.tags)})
        if name == "Patch Onboarded Model" and self.apply_patches:
            self.tags = list(args[2]["tags"])
        return _Response({})


def test_replacing_tags_patches_and_confirms_them():
    api = _ModelApi(["automatic-speech-recognition"])
    with patch.object(SpeechToText, "BuiltIn", return_value=api):
        assert SpeechToText.custom_model_tags("ns", "whisper") == ["automatic-speech-recognition"]
        SpeechToText.replace_custom_model_tags("ns", "whisper", "text-generation")
    assert api.tags == ["text-generation"]


def test_replacing_tags_fails_when_the_edit_does_not_take():
    # A later "still transcription" check would otherwise pass on the unedited tags.
    api = _ModelApi(["automatic-speech-recognition"], apply_patches=False)
    with patch.object(SpeechToText, "BuiltIn", return_value=api), pytest.raises(AssertionError, match="did not take"):
        SpeechToText.replace_custom_model_tags("ns", "whisper", "text-generation")


def test_restoring_tags_puts_the_saved_ones_back():
    api = _ModelApi(["text-generation"])
    with patch.object(SpeechToText, "BuiltIn", return_value=api):
        SpeechToText.restore_custom_model_tags("whisper", ["automatic-speech-recognition"])
    assert api.tags == ["automatic-speech-recognition"]


@pytest.mark.parametrize(("model", "tags"), [(None, None), ("whisper", None), (None, ["asr"])])
def test_restoring_tags_does_nothing_without_a_saved_edit(model, tags):
    # The teardown runs even when setup failed before the project or model existed.
    api = _ModelApi(["text-generation"])
    with patch.object(SpeechToText, "BuiltIn", return_value=api):
        SpeechToText.restore_custom_model_tags(model, tags)
    assert api.calls == []
