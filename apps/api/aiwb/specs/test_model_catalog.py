# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Tests for profile-aware AIM catalog selection."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent / "libraries"))

from ModelCatalog import (
    get_aim_with_only_unoptimized_profiles,
    get_deployable_aim_gpu_count,
    get_deployable_aim_profile,
    get_expected_default_batch_size,
    get_finetuning_resource_quota,
    get_model_resource_quota,
    get_recipe_lora,
    get_second_smallest_deployable_aim_with_gpu_count,
    get_second_smallest_deployable_aim_with_profile,
    get_smallest_adapter_capable_aim,
    get_smallest_adapter_capable_aim_with_gpu_count,
    get_smallest_aim_for_runtime_profile_overrides,
    get_smallest_aim_with_adapter_incapable_profile,
    get_smallest_deployable_aim_with_gpu_count,
    get_smallest_deployable_aim_with_profile,
    get_smallest_deployable_aim_within_gpus,
    get_smallest_finetunable_model_with_gpu_count,
)


def _aim(aim_id: str, resource_name: str) -> dict:
    return {
        "metadata": {"name": resource_name},
        "status": {"aimId": aim_id, "status": "Ready", "imageMetadata": {"model": {"tags": ["chat"]}}},
    }


def _profile(
    aim_id: str,
    gpu_count: int,
    *,
    manual: bool = False,
    features: list[str] | None = None,
    name: str = "profile",
) -> dict:
    return {
        "metadata": {"name": name},
        "spec": {
            "acceleratorCount": gpu_count,
            "aimId": aim_id,
            "features": features or [],
            "manualSelectionOnly": manual,
        },
        "status": {"matchingNodes": 1, "status": "Ready"},
    }


def _runtime_aim(aim_id: str, resource_name: str, image: str | None = None) -> dict:
    return {
        "metadata": {"name": resource_name},
        "spec": {"image": image or f"registry.example.com/{aim_id.lower().replace('/', '-')}:latest"},
        "status": {"aimId": aim_id, "status": "Ready", "imageMetadata": {"model": {"tags": ["chat"]}}},
    }


def _runtime_profile(
    aim_id: str,
    *,
    image: str | None = None,
    precision: str = "fp4",
    status: str = "Ready",
    matching_nodes: int = 1,
    manual_selection_only: bool = False,
) -> dict:
    return {
        "spec": {
            "aimId": aim_id,
            "image": image or f"registry.example.com/{aim_id.lower().replace('/', '-')}:latest",
            "acceleratorModel": "MI300X",
            "acceleratorCount": 2,
            "precision": precision,
            "manualSelectionOnly": manual_selection_only,
        },
        "status": {"status": status, "matchingNodes": matching_nodes},
    }


def _keyword_block(text: str, name: str) -> str:
    lines = text.splitlines()
    start = next(index for index, line in enumerate(lines) if line.rstrip() == name)
    body = []
    for line in lines[start + 1 :]:
        if line and not line[0].isspace():
            break
        body.append(line)
    return "\n".join(body)


def test_runtime_override_fixture_uses_selector_compatible_model() -> None:
    specs_dir = Path(__file__).resolve().parent
    robot_text = (specs_dir / "aims.robot").read_text()
    resource_text = (specs_dir / "resources" / "aiwb_aims.resource").read_text()

    assert robot_text.count("And an AIM compatible with runtime profile overrides exists") == 2

    selector_block = _keyword_block(resource_text, "An AIM compatible with runtime profile overrides exists")
    assert "No Ready AIMs available in system" in selector_block
    payload_block = _keyword_block(resource_text, "Valid AIM deploy data with runtime profile overrides is prepared")
    assertion_block = _keyword_block(
        resource_text,
        "AIMService CR should have runtime profile overrides in kubernetes",
    )
    for block in (selector_block, payload_block, assertion_block):
        assert "MI300X" in block
        assert "fp4" in block
    assert "${2}" in selector_block
    assert "gpuCount=${2}" in payload_block
    assert "max-model-len=${8192}" in payload_block
    assert "name=VLLM_LOGGING_LEVEL" in payload_block
    assert "value=DEBUG" in payload_block


def test_runtime_override_selection_uses_model_with_matching_profile() -> None:
    aims = [
        _runtime_aim("acme/Model-7B", "smallest-incompatible"),
        _runtime_aim("acme/Model-20B", "compatible-model"),
    ]
    profiles = [
        _runtime_profile("acme/Model-7B", precision="fp16"),
        _runtime_profile("acme/Model-20B"),
    ]

    selected = get_smallest_aim_for_runtime_profile_overrides(aims, profiles, "MI300X", 2, "fp4")

    assert selected == "compatible-model"


def test_runtime_override_selection_keeps_profile_on_matching_image_version() -> None:
    aims = [
        _runtime_aim("acme/Model-20B", "older-model", "registry.example.com/model:1.0"),
        _runtime_aim("acme/Model-20B", "profile-owner", "registry.example.com/model:2.0"),
    ]
    profiles = [_runtime_profile("acme/Model-20B", image="registry.example.com/model:2.0")]

    selected = get_smallest_aim_for_runtime_profile_overrides(aims, profiles, "MI300X", 2, "fp4")

    assert selected == "profile-owner"


def test_runtime_override_selection_accepts_profile_without_optional_image() -> None:
    profile = _runtime_profile("acme/Model-20B")
    profile["spec"].pop("image")

    selected = get_smallest_aim_for_runtime_profile_overrides(
        [_runtime_aim("acme/Model-20B", "compatible-model")],
        [profile],
        "MI300X",
        2,
        "fp4",
    )

    assert selected == "compatible-model"


@pytest.mark.parametrize(
    "profile",
    [
        _runtime_profile("Qwen/Qwen3-32B", status="Pending"),
        _runtime_profile("Qwen/Qwen3-32B", matching_nodes=0),
        _runtime_profile("Qwen/Qwen3-32B", manual_selection_only=True),
    ],
    ids=["not-ready", "no-matching-node", "manual-only"],
)
def test_runtime_override_selection_rejects_unavailable_profiles(profile: dict) -> None:
    with pytest.raises(ValueError, match="No open, Ready AIM has a Ready, auto-selectable profile"):
        get_smallest_aim_for_runtime_profile_overrides(
            [_runtime_aim("Qwen/Qwen3-32B", "unavailable-model")],
            [profile],
            "MI300X",
            2,
            "fp4",
        )


def test_smallest_deployable_aim_returns_its_exact_profile_and_gpu_count():
    aims = [_aim("example/Model-8B", "model-8b"), _aim("example/Model-3B", "model-3b")]
    profiles = [
        _profile("example/Model-8B", 2, name="model-8b-2gpu"),
        _profile("example/Model-3B", 1, name="model-3b-1gpu"),
    ]

    assert get_smallest_deployable_aim_with_profile(aims, profiles) == (
        "model-3b",
        "model-3b-1gpu",
        1,
    )
    assert get_smallest_deployable_aim_with_gpu_count(aims, profiles) == ("model-3b", 1)


@pytest.mark.parametrize("gpu_count", [2, 4, 8])
def test_smallest_deployable_aim_supports_catalog_gpu_requirements(gpu_count):
    aims = [_aim("example/Model-3B", "model-3b")]
    profiles = [_profile("example/Model-3B", gpu_count)]

    assert get_smallest_deployable_aim_with_gpu_count(aims, profiles) == ("model-3b", gpu_count)


def test_smallest_deployable_aim_pins_the_profile_behind_its_gpu_requirement():
    aims = [_aim("example/Model-3B", "model-3b")]
    profiles = [
        _profile("example/Model-3B", 4, name="optimized-4gpu"),
        _profile("example/Model-3B", 2, name="general-2gpu"),
        _profile("example/Model-3B", 1, manual=True, name="manual-1gpu"),
    ]

    assert get_smallest_deployable_aim_with_profile(aims, profiles) == (
        "model-3b",
        "general-2gpu",
        2,
    )


def test_deployable_aim_profile_resolves_an_explicit_selection():
    aims = [_aim("example/Model-8B", "model-8b"), _aim("example/Model-3B", "model-3b")]
    profiles = [
        _profile("example/Model-8B", 4, name="model-8b-4gpu"),
        _profile("example/Model-3B", 1, name="model-3b-1gpu"),
    ]

    assert get_deployable_aim_profile(aims, profiles, "model-8b") == ("model-8b-4gpu", 4)
    assert get_deployable_aim_gpu_count(aims, profiles, "model-8b") == 4


def test_second_smallest_deployable_aim_returns_its_profile_gpu_count():
    aims = [_aim("example/Model-8B", "model-8b"), _aim("example/Model-3B", "model-3b")]
    profiles = [
        _profile("example/Model-8B", 4, name="model-8b-4gpu"),
        _profile("example/Model-3B", 1, name="model-3b-1gpu"),
    ]

    assert get_second_smallest_deployable_aim_with_profile(aims, profiles) == (
        "model-8b",
        "model-8b-4gpu",
        4,
    )
    assert get_second_smallest_deployable_aim_with_gpu_count(aims, profiles) == ("model-8b", 4)


def test_smallest_adapter_capable_aim_returns_pinned_profile_gpu_count():
    aims = [_aim("example/Model-8B", "model-8b"), _aim("example/Model-3B", "model-3b")]
    profiles = [
        _profile("example/Model-8B", 4, features=["adapters"], name="adapter-4gpu"),
        _profile("example/Model-3B", 2, manual=True, features=["adapters"], name="adapter-2gpu"),
    ]

    assert get_smallest_adapter_capable_aim_with_gpu_count(aims, profiles) == ("model-3b", "adapter-2gpu", 2)
    assert get_smallest_adapter_capable_aim(aims, profiles) == ("model-3b", "adapter-2gpu")


def test_smallest_finetunable_model_returns_its_recipe_gpu_count():
    models = [
        {"canonicalName": "example/Model-8B", "gpuCount": 4},
        {"canonicalName": "example/Model-3B", "gpuCount": 1},
    ]

    assert get_smallest_finetunable_model_with_gpu_count(models) == ("example/Model-3B", 1)


def test_smallest_finetunable_model_keeps_open_model_preference():
    models = [
        {"canonicalName": "meta-llama/Llama-3.2-1B", "gpuCount": 1},
        {"canonicalName": "example/Model-8B", "gpuCount": 4},
    ]

    assert get_smallest_finetunable_model_with_gpu_count(models) == ("example/Model-8B", 4)


@pytest.mark.parametrize(
    ("hyperparameters", "expected"),
    [
        ({"batchSize": 8}, 8),
        ({"batchSize": None}, 3),
        (None, 3),
    ],
    ids=["recipe-declares", "recipe-silent", "no-hyperparameters"],
)
def test_expected_default_batch_size_prefers_recipe_then_gpu_count(hyperparameters, expected):
    models = [{"canonicalName": "example/Model-3B", "gpuCount": 3, "hyperparameters": hyperparameters}]

    assert get_expected_default_batch_size(models, "example/Model-3B") == expected


@pytest.mark.parametrize("gpu_count", [None, 0, "1"], ids=["missing", "zero", "string"])
def test_expected_default_batch_size_rejects_invalid_gpu_count(gpu_count):
    models = [{"canonicalName": "example/Model-3B", "gpuCount": gpu_count}]

    with pytest.raises(ValueError, match="invalid gpuCount"):
        get_expected_default_batch_size(models, "example/Model-3B")


def test_expected_default_batch_size_rejects_unknown_model():
    with pytest.raises(ValueError, match="not found"):
        get_expected_default_batch_size([], "example/Model-3B")


@pytest.mark.parametrize(
    ("hyperparameters", "expected"),
    [
        ({"lora": {"rank": 16, "alpha": 32, "dropout": 0.1}}, {"rank": 16, "alpha": 32, "dropout": 0.1}),
        ({"lora": None}, None),
        (None, None),
    ],
)
def test_get_recipe_lora_returns_the_advertised_value(hyperparameters, expected):
    models = [{"canonicalName": "example/Model-3B", "hyperparameters": hyperparameters}]

    assert get_recipe_lora(models, "example/Model-3B") == expected


def test_get_recipe_lora_rejects_unknown_model():
    with pytest.raises(ValueError, match="not found"):
        get_recipe_lora([], "example/Model-3B")


@pytest.mark.parametrize(
    ("gpu_count", "expected"),
    [
        ("1", (1, 4_500, 33 * 1024**3)),
        (4, (4, 18_000, 132 * 1024**3)),
        (8, (8, 36_000, 264 * 1024**3)),
    ],
)
def test_model_resource_quota_scales_with_gpu_count(gpu_count, expected):
    assert get_model_resource_quota(gpu_count) == expected


# What one single-GPU AIM puts in its project's queue: the GPU predictor and its request router.
_PREDICTOR_CPU_MILLICORES, _PREDICTOR_MEMORY_BYTES = 4_000, 32 * 1024**3
_ROUTER_CPU_MILLICORES, _ROUTER_MEMORY_BYTES = 50, 64 * 1024**2


@pytest.mark.parametrize("models", [1, 2, 3])
def test_model_resource_quota_holds_each_model_with_its_router_without_borrowing(models):
    """A queue that has to borrow CPU or memory from its cohort cannot reclaim the GPUs it lent,
    so a model sized to its GPU pod alone stays Pending whenever other projects borrow GPUs."""
    _, cpu_milli_cores, memory_bytes = get_model_resource_quota(models)
    assert cpu_milli_cores >= models * (_PREDICTOR_CPU_MILLICORES + _ROUTER_CPU_MILLICORES)
    assert memory_bytes >= models * (_PREDICTOR_MEMORY_BYTES + _ROUTER_MEMORY_BYTES)


@pytest.mark.parametrize("gpu_count", [0, -1, 1.5, True, "invalid"])
def test_model_resource_quota_rejects_invalid_gpu_count(gpu_count):
    with pytest.raises(ValueError, match="positive integer"):
        get_model_resource_quota(gpu_count)


def test_capped_pick_pins_the_one_gpu_profile_of_an_image_that_also_supports_four_gpus():
    aims = [_with_image(_aim("example/Model-8B", "model-8b"), "registry.example.com/model-8b:1.0.0")]
    profiles = [
        _profile("example/Model-8B", 4, name="model-8b-4gpu"),
        _profile("example/Model-8B", 1, name="model-8b-1gpu"),
    ]

    assert get_smallest_deployable_aim_within_gpus(aims, profiles, 1) == (
        "model-8b",
        "registry.example.com/model-8b:1.0.0",
        "model-8b-1gpu",
        1,
    )


def test_capped_pick_uses_an_alternative_image_when_the_first_only_fits_via_a_manual_only_profile():
    """A supported manual-only 1 GPU profile does not make an image eligible: the resolver ignores it."""
    aims = [
        _with_image(_aim("example/Model-3B", "model-3b"), "registry.example.com/model-3b:1.0.0"),
        _with_image(_aim("example/Model-8B", "model-8b"), "registry.example.com/model-8b:1.0.0"),
    ]
    profiles = [
        _profile("example/Model-3B", 1, manual=True, name="model-3b-1gpu-manual"),
        _profile("example/Model-3B", 4, name="model-3b-4gpu"),
        _profile("example/Model-8B", 1, name="model-8b-1gpu"),
    ]

    assert get_smallest_deployable_aim_within_gpus(aims, profiles, 1) == (
        "model-8b",
        "registry.example.com/model-8b:1.0.0",
        "model-8b-1gpu",
        1,
    )


def test_capped_pick_failure_lists_the_ready_aims_seen_with_their_footprint():
    aims = [
        _with_image(_aim("example/Model-3B", "model-3b"), "registry.example.com/model-3b:1.0.0"),
        _with_image(_aim("example/Model-8B", "model-8b"), "registry.example.com/model-8b:1.0.0"),
    ]
    profiles = [_profile("example/Model-3B", 4, name="model-3b-4gpu")]

    with pytest.raises(ValueError, match=r"within 1 GPU.*model-3b \(4 GPU\), model-8b \(no deployable profile\)"):
        get_smallest_deployable_aim_within_gpus(aims, profiles, 1)
    assert get_smallest_deployable_aim_within_gpus(aims, profiles, "4") == (
        "model-3b",
        "registry.example.com/model-3b:1.0.0",
        "model-3b-4gpu",
        4,
    )


def _with_image(aim: dict, image: str, *, hf_token: bool = False) -> dict:
    aim["image_reference"] = image
    aim["status"]["imageMetadata"]["model"]["hfTokenRequired"] = hf_token
    return aim


def test_capped_pick_skips_a_token_required_model_outside_the_gated_family_list():
    aims = [
        _with_image(_aim("example/Model-3B", "model-3b"), "registry.example.com/model-3b:1.0.0", hf_token=True),
        _with_image(_aim("example/Model-8B", "model-8b"), "registry.example.com/model-8b:1.0.0"),
    ]
    profiles = [
        _profile("example/Model-3B", 1, name="model-3b-1gpu"),
        _profile("example/Model-8B", 1, name="model-8b-1gpu"),
    ]

    assert get_smallest_deployable_aim_within_gpus(aims, profiles, 1) == (
        "model-8b",
        "registry.example.com/model-8b:1.0.0",
        "model-8b-1gpu",
        1,
    )


def test_capped_pick_failure_still_lists_approval_gated_and_token_required_ready_aims():
    aims = [
        _with_image(_aim("meta-llama/Llama-8B", "llama-8b"), "registry.example.com/llama-8b:1.0.0"),
        _with_image(_aim("example/Model-3B", "model-3b"), "registry.example.com/model-3b:1.0.0", hf_token=True),
    ]
    profiles = [_profile("meta-llama/Llama-8B", 1, name="llama-1gpu"), _profile("example/Model-3B", 1, name="m3-1gpu")]

    with pytest.raises(ValueError, match=r"llama-8b \(approval-gated\), model-3b \(needs an HF token\)"):
        get_smallest_deployable_aim_within_gpus(aims, profiles, 1)


def _video_aim(resource_name: str = "wan-video") -> dict:
    """A text-to-video diffusers image, tagged as the catalog publishes Wan2.2."""
    aim = _aim("Wan-AI/Wan2.2-T2V-A14B-Diffusers", resource_name)
    aim["status"]["imageMetadata"] = {"model": {"tags": ["text-to-video", "diffusion"]}}
    return aim


def test_generic_pick_skips_a_smaller_model_that_cannot_chat():
    aims = [_video_aim(), _aim("example/Model-32B", "chat-32b")]
    profiles = [
        _profile("Wan-AI/Wan2.2-T2V-A14B-Diffusers", 1, name="video-1gpu"),
        _profile("example/Model-32B", 1, name="chat-1gpu"),
    ]

    assert get_smallest_deployable_aim_with_profile(aims, profiles) == ("chat-32b", "chat-1gpu", 1)


def test_dual_aim_second_pick_never_falls_back_to_a_model_that_cannot_chat():
    aims = [_video_aim(), _aim("example/Model-8B", "chat-8b"), _aim("example/Model-32B", "chat-32b")]
    profiles = [
        _profile("Wan-AI/Wan2.2-T2V-A14B-Diffusers", 1, name="video-1gpu"),
        _profile("example/Model-8B", 1, name="chat-8b-1gpu"),
        _profile("example/Model-32B", 1, name="chat-32b-1gpu"),
    ]

    assert get_second_smallest_deployable_aim_with_profile(aims, profiles) == ("chat-32b", "chat-32b-1gpu", 1)


def test_a_catalog_with_only_non_chat_models_has_no_generic_pick():
    with pytest.raises(ValueError):
        get_smallest_deployable_aim_with_profile(
            [_video_aim()], [_profile("Wan-AI/Wan2.2-T2V-A14B-Diffusers", 1, name="video-1gpu")]
        )


def test_capped_pick_skips_a_model_that_cannot_chat_and_says_why():
    video = _video_aim()
    video["image_reference"] = "registry.example.com/wan:1.0.0"
    profiles = [_profile("Wan-AI/Wan2.2-T2V-A14B-Diffusers", 1, name="video-1gpu")]

    with pytest.raises(ValueError, match=r"wan-video \(not chat-capable\)"):
        get_smallest_deployable_aim_within_gpus([video], profiles, 1)


def test_runtime_override_pick_skips_a_matching_model_that_cannot_chat():
    video = _runtime_aim("Wan-AI/Wan2.2-T2V-A14B-Diffusers", "wan-video")
    video["status"]["imageMetadata"] = {"model": {"tags": ["text-to-video", "diffusion"]}}
    aims = [video, _runtime_aim("acme/Model-20B", "chat-20b")]
    profiles = [
        _runtime_profile("Wan-AI/Wan2.2-T2V-A14B-Diffusers"),
        _runtime_profile("acme/Model-20B"),
    ]

    assert get_smallest_aim_for_runtime_profile_overrides(aims, profiles, "MI300X", 2, "fp4") == "chat-20b"


def test_adapter_refusal_pick_accepts_a_model_that_cannot_chat():
    """The refusal scenario never serves the model, so a non-chat catalog still supplies one."""
    aims = [_video_aim(), _aim("example/Model-8B", "chat-8b")]
    profiles = [
        _profile("Wan-AI/Wan2.2-T2V-A14B-Diffusers", 1, name="video-1gpu"),
        _profile("example/Model-8B", 1, features=["adapters"], name="chat-adapters-1gpu"),
    ]

    assert get_smallest_aim_with_adapter_incapable_profile(aims, profiles) == ("wan-video", "video-1gpu")


def test_adapter_serving_pick_still_skips_a_model_that_cannot_chat():
    aims = [_video_aim(), _aim("example/Model-8B", "chat-8b")]
    profiles = [
        _profile("Wan-AI/Wan2.2-T2V-A14B-Diffusers", 1, features=["adapters"], name="video-adapters"),
        _profile("example/Model-8B", 2, features=["adapters"], name="chat-adapters-2gpu"),
    ]

    assert get_smallest_adapter_capable_aim(aims, profiles) == ("chat-8b", "chat-adapters-2gpu")


def test_unoptimized_profile_pick_accepts_a_model_that_cannot_chat():
    """The wizard warning is about profile type, so a catalog of only non-chat models still supplies one."""
    profile = _profile("Wan-AI/Wan2.2-T2V-A14B-Diffusers", 1, name="video-1gpu")
    profile["spec"]["type"] = "unoptimized"

    assert get_aim_with_only_unoptimized_profiles([_video_aim()], [profile]) == "wan-video"


def test_capped_pick_prefers_a_larger_chat_model_over_a_smaller_one_that_cannot_chat():
    video = _video_aim()
    video["image_reference"] = "registry.example.com/wan:1.0.0"
    chat = _with_image(_aim("example/Model-8B", "chat-8b"), "registry.example.com/chat-8b:1.0.0")
    profiles = [
        _profile("Wan-AI/Wan2.2-T2V-A14B-Diffusers", 1, name="video-1gpu"),
        _profile("example/Model-8B", 2, name="chat-2gpu"),
    ]

    assert get_smallest_deployable_aim_within_gpus([video, chat], profiles, 2) == (
        "chat-8b",
        "registry.example.com/chat-8b:1.0.0",
        "chat-2gpu",
        2,
    )


# What one single-GPU fine-tuning job puts in its project's queue (the fine-tuning chart's request).
_FINETUNING_JOB_CPU_MILLICORES, _FINETUNING_JOB_MEMORY_BYTES = 8_000, 192 * 1024**3


@pytest.mark.parametrize("jobs", [1, 2])
def test_finetuning_resource_quota_holds_each_job_without_borrowing(jobs):
    """A queue that has to borrow CPU or memory from its cohort cannot reclaim the GPUs it lent,
    so a job sized to a model's footprint stays Pending whenever other projects borrow GPUs."""
    gpu_count, cpu_milli_cores, memory_bytes = get_finetuning_resource_quota(jobs)
    assert gpu_count == jobs
    assert cpu_milli_cores >= jobs * _FINETUNING_JOB_CPU_MILLICORES
    assert memory_bytes >= jobs * _FINETUNING_JOB_MEMORY_BYTES


@pytest.mark.parametrize(
    ("gpu_count", "expected"),
    [
        (1, (1, 8_500, 193 * 1024**3)),
        ("2", (2, 17_000, 386 * 1024**3)),
    ],
)
def test_finetuning_resource_quota_adds_companion_headroom_per_gpu(gpu_count, expected):
    """The job's request plus 500m CPU and 1Gi memory per GPU for the pods beside it."""
    assert get_finetuning_resource_quota(gpu_count) == expected


@pytest.mark.parametrize("gpu_count", [0, -1, "invalid"])
def test_finetuning_resource_quota_rejects_invalid_gpu_count(gpu_count):
    with pytest.raises(ValueError, match="positive integer"):
        get_finetuning_resource_quota(gpu_count)
