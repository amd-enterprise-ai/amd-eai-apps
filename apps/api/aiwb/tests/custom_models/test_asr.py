# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Tests for speech-to-text detection and the ASR runtime preset.

Detection is table-driven off tag lists captured from the HuggingFace Hub for
the models in the STT support matrix, so the suite records which models the
platform actually recognises rather than which ones it is assumed to. That
includes the known gap: Voxtral-Mini-3B publishes nothing that identifies it as
a speech model, and the test pins that so widening the tag set cannot silently
change it.
"""

import importlib
import os
from typing import Any
from unittest.mock import patch

import pytest

from app.custom_models import asr, constants
from app.custom_models.asr import (
    ASR_ENGINE_ARGS,
    apply_asr_preset,
    asr_engine_args,
    is_asr_source,
    is_audio_capable_base_image,
    onboard_capability,
    recorded_capability,
)
from app.custom_models.constants import (
    CAPABILITY_ANNOTATION,
    SOURCE_TAGS_ANNOTATION,
)
from app.inference.enums import InferenceCapability

_AUDIO_BASE_REPOSITORY = "aim-instinct-vllm-audio-base"
_AUDIO_IMAGE = f"amdenterpriseai/{_AUDIO_BASE_REPOSITORY}:1.0"
_CHAT_IMAGE = "amdenterpriseai/aim-base:0.13.1"

# Tags as the Hub returns them, trimmed to the entries that carry signal:
# the pipeline/architecture tags plus a couple of the language and housekeeping
# tags that surround them.
_HUB_TAGS: dict[str, list[str]] = {
    "openai/whisper-large-v3": [
        "transformers",
        "pytorch",
        "whisper",
        "automatic-speech-recognition",
        "audio",
        "hf-asr-leaderboard",
        "en",
    ],
    "openai/whisper-large-v3-turbo": [
        "transformers",
        "whisper",
        "automatic-speech-recognition",
        "audio",
        "en",
    ],
    "Qwen/Qwen3-ASR-1.7B": [
        "safetensors",
        "qwen3_asr",
        "automatic-speech-recognition",
        "region:us",
    ],
    "mistralai/Voxtral-Small-24B-2507": [
        "vllm",
        "voxtral",
        "audio-text-to-text",
        "en",
    ],
    "nvidia/parakeet-tdt-0.6b-v2": [
        "nemo",
        "FastConformer",
        "automatic-speech-recognition",
        "audio",
        "speech",
    ],
    "nvidia/canary-1b-flash": [
        "nemo",
        "automatic-speech-recognition",
        "automatic-speech-translation",
        "audio",
        "speech",
    ],
    # No pipeline tag and no audio tag; nothing here identifies it as speech.
    "mistralai/Voxtral-Mini-3B-2507": [
        "mistral-common",
        "safetensors",
        "voxtral",
        "vllm",
        "en",
    ],
}


# --- is_asr_source ---


@pytest.mark.parametrize(
    "repo_id",
    [
        "openai/whisper-large-v3",
        "openai/whisper-large-v3-turbo",
        "Qwen/Qwen3-ASR-1.7B",
        "mistralai/Voxtral-Small-24B-2507",
        "nvidia/parakeet-tdt-0.6b-v2",
        "nvidia/canary-1b-flash",
    ],
)
def test_matrix_speech_models_are_detected(repo_id: str) -> None:
    assert is_asr_source(_HUB_TAGS[repo_id]) is True


def test_voxtral_mini_is_not_detected() -> None:
    """Pins the known gap so the tag set cannot widen to cover it unnoticed.

    Voxtral-Mini-3B onboards as an ordinary model with no preset and no
    rejection; its engine args are the user's to set.
    """
    assert is_asr_source(_HUB_TAGS["mistralai/Voxtral-Mini-3B-2507"]) is False


@pytest.mark.parametrize("tag", ["speech-to-text", "transcription"])
def test_freeform_speech_tags_are_detected(tag: str) -> None:
    """No matrix model publishes these, but they are common enough Hub-wide to match for BYO sources."""
    assert is_asr_source(["safetensors", tag, "en"]) is True


def test_audio_tag_alone_does_not_qualify() -> None:
    """`audio` also covers text-to-speech, classification and music generation."""
    assert is_asr_source(["audio", "text-to-speech", "en"]) is False


def test_audio_transcription_tag_alone_does_not_qualify() -> None:
    """Only 3 models Hub-wide use it; `transcription` is the tag that carries the signal."""
    assert is_asr_source(["audio-transcription", "en"]) is False


@pytest.mark.parametrize("tags", [None, [], ["text-generation", "llama"]])
def test_non_speech_sources_are_not_detected(tags: list[str] | None) -> None:
    assert is_asr_source(tags) is False


def test_detection_normalizes_case_and_whitespace() -> None:
    assert is_asr_source(["  Automatic-Speech-Recognition "]) is True


# --- is_audio_capable_base_image ---


@pytest.mark.parametrize(
    "image_ref",
    [
        _AUDIO_IMAGE,
        "docker.io/silogenai/aim-instinct-vllm-audio-base:2026.12.0-rc1",
        "silogenai/aim-instinct-vllm-audio-base:2026.12.0-rc1",
        "amdenterpriseai/aim-instinct-vllm-audio-base:2026.12.0-rc1",
        f"registry.example.com:5000/amd/{_AUDIO_BASE_REPOSITORY}:2026.8",
        f"amdenterpriseai/{_AUDIO_BASE_REPOSITORY.upper()}:1.0",
        f"amdenterpriseai/{_AUDIO_BASE_REPOSITORY}@sha256:{'a' * 64}",
        "amdenterpriseai/aim-audio-base:1.0",
        # A future accelerator variant follows the naming pattern, so no code change is needed.
        "amdenterpriseai/aim-mi355x-vllm-audio-base:2027.1.0",
    ],
)
def test_audio_capable_base_matches_repository_name(image_ref: str) -> None:
    assert is_audio_capable_base_image(image_ref) is True


@pytest.mark.parametrize(
    "image_ref",
    [
        _CHAT_IMAGE,
        # "audio" in the registry path or the tag must not qualify the image.
        "audio.example.com/amd/aim-base:1.0",
        "amdenterpriseai/aim-base:audio-preview",
        # The pattern is a name suffix, not a substring: these are not audio bases.
        "amdenterpriseai/audio-base:1.0",
        "amdenterpriseai/aim-audio-base-chat:1.0",
        "amdenterpriseai/aim-audio:1.0",
    ],
)
def test_non_audio_base_images_do_not_match(image_ref: str) -> None:
    assert is_audio_capable_base_image(image_ref) is False


@pytest.mark.parametrize("image_ref", [None, "", "not a valid ref"])
def test_unidentifiable_image_is_not_audio_capable(image_ref: str | None) -> None:
    """An image we cannot parse must not be assumed to carry the audio runtime."""
    assert is_audio_capable_base_image(image_ref) is False


# --- asr_engine_args ---


@pytest.mark.parametrize(
    ("precision", "expected_dtype"),
    [("fp16", "float16"), ("bf16", "bfloat16"), ("BF16", "bfloat16")],
)
def test_dtype_follows_precision(precision: str, expected_dtype: str) -> None:
    """The shipped Whisper profiles disagree — Radeon runs fp16, EPYC bf16."""
    assert asr_engine_args(precision)["dtype"] == expected_dtype


@pytest.mark.parametrize("precision", [None, "", "fp8"])
def test_unmapped_precision_leaves_dtype_to_vllm(precision: str | None) -> None:
    assert "dtype" not in asr_engine_args(precision)


def test_engine_args_carry_the_audio_limit_and_decoder_context() -> None:
    args = asr_engine_args("fp16")

    assert args["limit-mm-per-prompt"] == {"audio": 1}
    assert args["max-model-len"] == 448


def test_engine_args_do_not_alias_the_module_constant() -> None:
    """Nested values are copied, so one onboard cannot mutate the next one's preset."""
    args = asr_engine_args("fp16")
    args["limit-mm-per-prompt"]["audio"] = 99

    assert ASR_ENGINE_ARGS["limit-mm-per-prompt"] == {"audio": 1}


# --- apply_asr_preset ---


def test_preset_adds_engine_args_but_no_identity_axes() -> None:
    """The derived profiles take precision, metric and type from the base profiles;
    the AIMModel overrides schema has no such fields."""
    result = apply_asr_preset(None, "bf16")

    assert not {"precision", "metric", "type"} & result.keys()
    assert result["engineArgs"]["dtype"] == "bfloat16"
    assert result["engineArgs"]["limit-mm-per-prompt"] == {"audio": 1}


def test_dtype_follows_the_base_precision_not_the_callers() -> None:
    """The dtype lands on every derived profile, which carries the base precision;
    a caller's different precision would run a bf16 profile with a float16 dtype."""
    result = apply_asr_preset({"precision": "fp16"}, "bf16")

    assert result["engineArgs"]["dtype"] == "bfloat16"


def test_caller_engine_args_win_key_by_key() -> None:
    """A tuned value survives; the rest of the preset still lands alongside it."""
    result = apply_asr_preset({"engineArgs": {"max-model-len": 1024}}, "fp16")

    assert result["engineArgs"]["max-model-len"] == 1024
    assert result["engineArgs"]["limit-mm-per-prompt"] == {"audio": 1}
    assert result["engineArgs"]["dtype"] == "float16"


def test_no_dtype_without_a_known_precision() -> None:
    """With no single base precision, vLLM auto-detects the dtype."""
    result = apply_asr_preset(None, None)

    assert "dtype" not in result["engineArgs"]


def test_non_dict_engine_args_are_left_for_admission_to_reject() -> None:
    result = apply_asr_preset({"engineArgs": "not-a-map"})

    assert result["engineArgs"] == "not-a-map"


def test_preset_does_not_mutate_the_caller_profile() -> None:
    custom_profile: dict[str, Any] = {"engineArgs": {"max-model-len": 1024}}

    apply_asr_preset(custom_profile, "fp16")

    assert custom_profile == {"engineArgs": {"max-model-len": 1024}}


@pytest.mark.parametrize("override", ["", "   ", ",", " , "])
def test_configured_names_are_empty_when_the_override_parses_to_nothing(override: str) -> None:
    """The naming pattern still applies, so an empty override never disqualifies the published bases."""
    with patch.dict(os.environ, {"AIM_AUDIO_CAPABLE_BASE_REPOSITORIES": override}):
        importlib.reload(constants)
        assert constants.AUDIO_CAPABLE_BASE_REPOSITORIES == frozenset()

    importlib.reload(constants)
    assert is_audio_capable_base_image("amdenterpriseai/aim-instinct-vllm-audio-base:1.0")


def test_configured_names_add_audio_bases_outside_the_pattern() -> None:
    """An install can register an audio base whose name does not follow the pattern."""
    assert is_audio_capable_base_image("registry.example.com/vendor-asr-base:1.0") is False
    with patch.dict(os.environ, {"AIM_AUDIO_CAPABLE_BASE_REPOSITORIES": " Vendor-ASR-Base , "}):
        importlib.reload(constants)
        assert constants.AUDIO_CAPABLE_BASE_REPOSITORIES == {"vendor-asr-base"}
        with patch.object(asr, "AUDIO_CAPABLE_BASE_REPOSITORIES", constants.AUDIO_CAPABLE_BASE_REPOSITORIES):
            assert is_audio_capable_base_image("registry.example.com/vendor-asr-base:1.0")
            assert is_audio_capable_base_image("amdenterpriseai/aim-audio-base:1.0")
            assert is_audio_capable_base_image("amdenterpriseai/aim-instinct-vllm-audio-base:1.0")

    importlib.reload(constants)


def test_onboard_capability_follows_the_runtime_rule() -> None:
    assert onboard_capability(["automatic-speech-recognition"]) == InferenceCapability.TRANSCRIPTION
    assert onboard_capability(["text-generation"]) == InferenceCapability.CHAT
    assert onboard_capability(None) == InferenceCapability.CHAT


def test_recorded_capability_wins_over_edited_tags() -> None:
    """Tags are editable after onboarding; the runtime, and so the capability, is not."""
    annotations = {
        CAPABILITY_ANNOTATION: "transcription",
        SOURCE_TAGS_ANNOTATION: '["text-generation"]',
    }

    assert recorded_capability(annotations) == InferenceCapability.TRANSCRIPTION


@pytest.mark.parametrize("recorded", [None, "", "not-a-capability"])
def test_recorded_capability_falls_back_to_source_tags(recorded: str | None) -> None:
    """Models onboarded before the capability was recorded, or with a hand-edited
    value, keep classifying from their source tags as they did before."""
    annotations = {SOURCE_TAGS_ANNOTATION: '["whisper", "automatic-speech-recognition"]'}
    if recorded is not None:
        annotations[CAPABILITY_ANNOTATION] = recorded

    assert recorded_capability(annotations) == InferenceCapability.TRANSCRIPTION
    assert recorded_capability({}) == InferenceCapability.CHAT
