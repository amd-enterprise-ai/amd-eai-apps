# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

import pytest
import yaml

from api_common.exceptions import ValidationException
from app.aims.crds import AIMProfileResource, AIMResourceRequirements, AIMServiceSpec
from app.aims.profile_yaml import (
    MAX_PROFILE_YAML_BYTES,
    FullProfileTranslation,
    full_profile_overrides,
    parse_profile_yaml,
    pick_base_profile,
    profile_to_yaml,
)


def _profile(name: str, **spec: object) -> AIMProfileResource:
    base_spec = {
        "aimId": "google/gemma-3-1b-it",
        "engine": "vllm",
        "acceleratorModel": "MI300X",
        "acceleratorCount": 1,
        "precision": "bf16",
        "metric": "latency",
        "engineArgs": {"max-model-len": -1, "no-enable-prefix-caching": None, "distributed_executor_backend": "mp"},
        "engineEnv": {"VLLM_USE_V1": "1"},
    }
    return AIMProfileResource.model_validate({"metadata": {"name": name}, "spec": {**base_spec, **spec}})


def test_export_then_parse_round_trips_the_profile() -> None:
    document = parse_profile_yaml(profile_to_yaml(_profile("base")))

    assert document.aim_id == "google/gemma-3-1b-it"
    assert document.metadata.accelerator_count == 1
    assert document.engine_args == {
        "max-model-len": -1,
        "no-enable-prefix-caching": None,
        "distributed-executor-backend": "mp",  # read in one spelling whatever the file used
    }
    assert document.env_vars == {"VLLM_USE_V1": "1"}


def test_export_omits_flags_a_previous_upload_removed() -> None:
    profile = _profile("overlay", engineArgs={"max-model-len": 4096, "no-enable-prefix-caching": False})

    assert "no-enable-prefix-caching" not in parse_profile_yaml(profile_to_yaml(profile)).engine_args


def test_dropped_engine_arg_is_sent_as_false_and_edits_are_kept() -> None:
    base = _profile("base")
    document = parse_profile_yaml(
        """
metadata: {accelerator_count: 1}
engine_args:
  max-model-len: 8192
  distributed_executor_backend: mp
env_vars:
  VLLM_USE_V1: "1"
"""
    )

    overrides = full_profile_overrides(document, base).request_update

    assert overrides["profile_name"] == "base"
    assert overrides["engine_args"] == {
        "no-enable-prefix-caching": False,
        "max-model-len": 8192,
        "distributed_executor_backend": "mp",
    }
    assert overrides["engine_env"] == [{"name": "VLLM_USE_V1", "value": "1"}]
    assert "gpu_count" not in overrides


def test_changed_accelerator_count_becomes_gpu_count() -> None:
    document = parse_profile_yaml("metadata: {accelerator_count: 2}\nenv_vars: {VLLM_USE_V1: '1'}")

    assert full_profile_overrides(document, _profile("base")).request_update["gpu_count"] == 2


def test_tensor_parallelism_beyond_the_gpu_count_is_refused() -> None:
    document = parse_profile_yaml("engine_args: {tensor-parallel-size: 2}\nenv_vars: {VLLM_USE_V1: '1'}")

    with pytest.raises(ValidationException, match="tensor-parallel-size"):
        full_profile_overrides(document, _profile("base"))


@pytest.mark.parametrize("value", ['"8"', "8.0", "'08'"])
def test_tensor_parallelism_beyond_the_gpu_count_is_refused_however_the_value_is_spelled(value: str) -> None:
    document = parse_profile_yaml(f"engine_args: {{tensor-parallel-size: {value}}}\nenv_vars: {{VLLM_USE_V1: '1'}}")

    with pytest.raises(ValidationException, match="needs more GPUs"):
        full_profile_overrides(document, _profile("base"))


@pytest.mark.parametrize("value", ["abc", "2.5", "true", "null", "0", "-1", "'" + "9" * 5000 + "'"])
def test_tensor_parallelism_that_is_not_a_whole_number_is_refused(value: str) -> None:
    document = parse_profile_yaml(f"engine_args: {{tensor-parallel-size: {value}}}\nenv_vars: {{VLLM_USE_V1: '1'}}")

    with pytest.raises(ValidationException, match="whole number"):
        full_profile_overrides(document, _profile("base", acceleratorCount=8))


@pytest.mark.parametrize("key", ["tensor_parallel_size", "--tensor-parallel-size", "--tensor_parallel_size"])
def test_tensor_parallelism_is_checked_under_every_spelling_of_the_flag(key: str) -> None:
    document = parse_profile_yaml(f"engine_args: {{{key}: 64}}\nenv_vars: {{VLLM_USE_V1: '1'}}")

    with pytest.raises(ValidationException, match="needs more GPUs"):
        full_profile_overrides(document, _profile("base"))


@pytest.mark.parametrize("value", ["2", "'2'", "2.0", "' 2 '"])
def test_tensor_parallelism_within_the_gpu_count_reaches_the_engine_as_the_checked_whole_number(value: str) -> None:
    document = parse_profile_yaml(f"engine_args: {{tensor-parallel-size: {value}}}\nenv_vars: {{VLLM_USE_V1: '1'}}")

    overrides = full_profile_overrides(document, _profile("base", acceleratorCount=2)).request_update

    size = overrides["engine_args"]["tensor-parallel-size"]
    assert size == 2
    assert type(size) is int


def test_tensor_parallelism_is_checked_against_the_gpu_count_edited_in_the_file() -> None:
    raised = parse_profile_yaml(
        "metadata: {accelerator_count: 2}\nengine_args: {tensor-parallel-size: 2}\nenv_vars: {VLLM_USE_V1: '1'}"
    )
    lowered = parse_profile_yaml(
        "metadata: {accelerator_count: 1}\nengine_args: {tensor-parallel-size: 2}\nenv_vars: {VLLM_USE_V1: '1'}"
    )

    assert full_profile_overrides(raised, _profile("base", acceleratorCount=1)).request_update["gpu_count"] == 2
    with pytest.raises(ValidationException, match="needs more GPUs"):
        full_profile_overrides(lowered, _profile("base", acceleratorCount=4))


def test_tensor_parallelism_is_not_checked_when_no_gpu_count_is_known() -> None:
    document = parse_profile_yaml("engine_args: {tensor-parallel-size: 8}\nenv_vars: {VLLM_USE_V1: '1'}")

    full_profile_overrides(document, _profile("base", acceleratorCount=None))


def test_dropping_tensor_parallelism_from_the_base_is_not_a_size_to_check() -> None:
    base = _profile("base", engineArgs={"tensor-parallel-size": 1, "max-model-len": -1})
    document = parse_profile_yaml("engine_args: {max-model-len: -1}\nenv_vars: {VLLM_USE_V1: '1'}")

    assert full_profile_overrides(document, base).request_update["engine_args"]["tensor-parallel-size"] is False


def test_the_model_id_survives_the_download_round_trip() -> None:
    base = _profile("base", modelId="google/gemma-3-1b-it")

    assert parse_profile_yaml(profile_to_yaml(base)).model_id == "google/gemma-3-1b-it"


def test_a_profile_holding_one_flag_in_two_spellings_downloads_as_a_file_that_uploads() -> None:
    base = _profile("base", engineArgs={"max_model_len": 1, "max-model-len": 2})

    document = parse_profile_yaml(profile_to_yaml(base))

    assert document.engine_args == {"max-model-len": 2}


def test_removing_a_plain_container_env_var_of_the_base_is_refused() -> None:
    base = _profile("base", containerEnv=[{"name": "KEEP", "value": "1"}])
    document = parse_profile_yaml("container_env: {OTHER: x}\nenv_vars: {VLLM_USE_V1: '1'}")

    with pytest.raises(ValidationException, match="KEEP"):
        full_profile_overrides(document, base)


def test_a_downloaded_profile_with_container_env_uploads_unchanged() -> None:
    secret = {"name": "HF_TOKEN", "valueFrom": {"secretKeyRef": {"name": "s", "key": "k"}}}
    base = _profile("base", containerEnv=[secret, {"name": "KEEP", "value": "1"}])

    document = parse_profile_yaml(profile_to_yaml(base))

    entries = full_profile_overrides(document, base).request_update["container_env"]
    assert {entry["name"] for entry in entries} == {"HF_TOKEN", "KEEP"}


def test_changing_the_model_id_is_refused() -> None:
    document = parse_profile_yaml("model_id: other/model\nenv_vars: {VLLM_USE_V1: '1'}")

    with pytest.raises(ValidationException, match=r"^model_id \(other/model\) is not the model.*another model"):
        full_profile_overrides(document, _profile("base", modelId="google/gemma-3-1b-it"))


def test_a_model_id_steers_the_base_pick_towards_the_profile_that_states_it() -> None:
    other = _profile("other", modelId="other/model", primary=True)
    mine = _profile("mine", modelId="google/gemma-3-1b-it")
    document = parse_profile_yaml("model_id: google/gemma-3-1b-it\nenv_vars: {VLLM_USE_V1: '1'}")

    assert pick_base_profile(document, [other, mine]).metadata.name == "mine"


def test_a_model_id_prefers_the_profile_stating_it_over_an_unstamped_primary() -> None:
    mine = _profile("mine", modelId="google/gemma-3-1b-it")
    unstamped = _profile("unstamped", primary=True)
    document = parse_profile_yaml("model_id: google/gemma-3-1b-it\nenv_vars: {VLLM_USE_V1: '1'}")

    assert pick_base_profile(document, [unstamped, mine]).metadata.name == "mine"


def test_an_edited_accelerator_count_does_not_pull_the_pick_to_another_models_profile() -> None:
    mine = _profile("mine", modelId="google/gemma-3-1b-it", acceleratorCount=1)
    other = _profile("other", modelId="other/model", acceleratorCount=2)
    document = parse_profile_yaml(
        "model_id: google/gemma-3-1b-it\nmetadata: {accelerator_count: 2}\nenv_vars: {VLLM_USE_V1: '1'}"
    )

    assert pick_base_profile(document, [mine, other]).metadata.name == "mine"


def test_an_unstamped_base_accepts_a_file_that_states_an_aim_id() -> None:
    document = parse_profile_yaml("aim_id: google/gemma-3-1b-it\nenv_vars: {VLLM_USE_V1: '1'}")

    full_profile_overrides(document, _profile("base", aimId=""))


def test_a_model_id_does_not_rule_out_a_profile_that_states_none() -> None:
    other = _profile("other", modelId="other/model", primary=True)
    unstamped = _profile("unstamped", primary=True)
    document = parse_profile_yaml("model_id: google/gemma-3-1b-it\nenv_vars: {VLLM_USE_V1: '1'}")

    assert pick_base_profile(document, [other, unstamped]).metadata.name == "unstamped"


def test_a_model_id_matching_the_base_or_a_base_without_one_is_accepted() -> None:
    document = parse_profile_yaml("model_id: google/gemma-3-1b-it\nenv_vars: {VLLM_USE_V1: '1'}")

    full_profile_overrides(document, _profile("base", modelId="google/gemma-3-1b-it"))
    full_profile_overrides(document, _profile("base"))


def test_a_zero_accelerator_count_cannot_replace_a_gpu_base_count() -> None:
    document = parse_profile_yaml("metadata: {accelerator_count: 0}\nenv_vars: {VLLM_USE_V1: '1'}")

    with pytest.raises(ValidationException, match="accelerator_count"):
        full_profile_overrides(document, _profile("base"))


def test_a_negative_accelerator_count_is_refused_on_parse() -> None:
    with pytest.raises(ValidationException, match="accelerator_count"):
        parse_profile_yaml("metadata: {accelerator_count: -1}\nenv_vars: {VLLM_USE_V1: '1'}")


@pytest.mark.parametrize("count", ["'2'", "true"])
def test_an_accelerator_count_that_is_not_a_whole_number_is_refused_on_parse(count: str) -> None:
    with pytest.raises(ValidationException, match="accelerator_count"):
        parse_profile_yaml(f"metadata: {{accelerator_count: {count}}}\nenv_vars: {{VLLM_USE_V1: '1'}}")


def test_a_cpu_profile_downloaded_with_a_zero_count_uploads_unchanged() -> None:
    base = _profile("cpu", acceleratorCount=0)
    exported = profile_to_yaml(base)
    document = parse_profile_yaml(exported)

    assert document.metadata.accelerator_count == 0
    assert "gpu_count" not in full_profile_overrides(document, base).request_update


def test_a_zero_count_on_a_base_without_a_count_changes_nothing() -> None:
    document = parse_profile_yaml("metadata: {accelerator_count: 0}\nenv_vars: {VLLM_USE_V1: '1'}")

    assert "gpu_count" not in full_profile_overrides(document, _profile("cpu", acceleratorCount=None)).request_update


def test_the_lora_rank_ceiling_is_neither_exported_nor_accepted_in_a_file() -> None:
    base = _profile("base", engineArgs={"max-model-len": -1, "max-lora-rank": 64})

    assert "max-lora-rank" not in parse_profile_yaml(profile_to_yaml(base)).engine_args
    with pytest.raises(ValidationException, match="max-lora-rank"):
        parse_profile_yaml("engine_args: {max-lora-rank: 16}\nenv_vars: {VLLM_USE_V1: '1'}")


@pytest.mark.parametrize("key", ["max-lora-rank", "max_lora_rank", "--max-lora-rank", "--max_lora_rank"])
def test_the_lora_rank_ceiling_is_refused_under_every_spelling_of_the_flag(key: str) -> None:
    with pytest.raises(ValidationException, match="LoRA rank ceiling"):
        parse_profile_yaml(f"engine_args: {{{key}: 16}}\nenv_vars: {{VLLM_USE_V1: '1'}}")


def test_an_underscore_spelled_lora_rank_ceiling_downloads_and_uploads_cleanly() -> None:
    base = _profile("base", engineArgs={"max-model-len": -1, "max_lora_rank": 64})

    exported = profile_to_yaml(base)
    assert "max_lora_rank" not in exported
    engine_args = full_profile_overrides(parse_profile_yaml(exported), base).request_update["engine_args"]
    assert "max_lora_rank" not in engine_args


def test_a_flag_set_under_two_spellings_is_refused() -> None:
    with pytest.raises(ValidationException, match="max-model-len is set more than once"):
        parse_profile_yaml("engine_args: {max-model-len: 1, max_model_len: 2}\nenv_vars: {VLLM_USE_V1: '1'}")


def test_a_flag_keeps_the_spelling_the_base_profile_uses() -> None:
    base = _profile("base", engineArgs={"distributed_executor_backend": "mp", "tensor_parallel_size": 1})
    document = parse_profile_yaml(
        "engine_args: {--distributed-executor-backend: ray, tensor-parallel-size: '1'}\nenv_vars: {VLLM_USE_V1: '1'}"
    )

    engine_args = full_profile_overrides(document, base).request_update["engine_args"]

    assert engine_args == {"distributed_executor_backend": "ray", "tensor_parallel_size": 1}


def test_a_dropped_flag_is_marked_removed_under_the_bases_spelling() -> None:
    base = _profile("base", engineArgs={"distributed_executor_backend": "mp", "max-model-len": -1})
    document = parse_profile_yaml("engine_args: {max-model-len: -1}\nenv_vars: {VLLM_USE_V1: '1'}")

    engine_args = full_profile_overrides(document, base).request_update["engine_args"]

    assert engine_args["distributed_executor_backend"] is False


def test_container_env_keeps_the_secret_entries_of_the_base_that_a_file_cannot_carry() -> None:
    secret = {"name": "HF_TOKEN", "valueFrom": {"secretKeyRef": {"name": "s", "key": "k"}}}
    base = _profile("base", containerEnv=[secret, {"name": "KEEP", "value": "1"}, {"name": "SET", "value": "old"}])
    document = parse_profile_yaml("container_env: {KEEP: '1', SET: new, ADDED: x}\nenv_vars: {VLLM_USE_V1: '1'}")

    entries = full_profile_overrides(document, base).request_update["container_env"]

    assert entries == [
        secret,
        {"name": "KEEP", "value": "1"},
        {"name": "SET", "value": "new"},
        {"name": "ADDED", "value": "x"},
    ]


def test_the_lora_rank_ceiling_of_the_base_is_not_marked_as_removed() -> None:
    base = _profile("base", engineArgs={"max-model-len": -1, "max-lora-rank": 64})
    document = parse_profile_yaml(profile_to_yaml(base))

    assert "max-lora-rank" not in full_profile_overrides(document, base).request_update["engine_args"]


def test_partitioning_without_any_resolvable_gpu_count_is_refused() -> None:
    base = _profile("base", acceleratorCount=None)
    document = parse_profile_yaml("metadata: {accelerator_partitioning_mode: cpx}\nenv_vars: {VLLM_USE_V1: '1'}")

    with pytest.raises(ValidationException, match="accelerator_count"):
        full_profile_overrides(document, base)


def test_the_size_cap_is_inclusive_of_exactly_the_limit() -> None:
    at_limit = "#" * MAX_PROFILE_YAML_BYTES

    with pytest.raises(ValidationException, match="must be a mapping"):
        parse_profile_yaml(at_limit)
    with pytest.raises(ValidationException, match="larger than"):
        parse_profile_yaml(at_limit + "#")


def test_a_file_padded_with_multi_byte_text_is_measured_in_bytes() -> None:
    padding = "é" * (MAX_PROFILE_YAML_BYTES // 2 + 1)

    with pytest.raises(ValidationException, match="larger than"):
        parse_profile_yaml(f"# {padding}\nenv_vars: {{VLLM_USE_V1: '1'}}")


def test_removing_an_env_var_is_refused() -> None:
    with pytest.raises(ValidationException, match="VLLM_USE_V1"):
        full_profile_overrides(parse_profile_yaml("engine_args: {}"), _profile("base"))


@pytest.mark.parametrize(
    "text",
    [
        "- a\n- b",
        "engine_args: [1",
        "unknown_key: 1",
        "x" * 70000,
        "engine_args: {x: " + "9" * 5000 + "}",
        "engine_args: {x: 2020-13-45}",
        "engine_args: {x: !!bool foo}",
        "engine_args: {x: !!timestamp foo}",
        "engine_args: {x: .inf}",
        "engine_args: {x: .nan}",
        "engine_args: {x: !!binary aGk=}",
        "engine_args: {x: !!set {a, b}}",
        "engine_args: {true: 1, 1: 2, null: 3}",
    ],
)
def test_malformed_documents_are_refused(text: str) -> None:
    with pytest.raises(ValidationException):
        parse_profile_yaml(text)


def test_base_profile_is_picked_by_metadata_and_count_breaks_ties() -> None:
    candidates = [
        _profile("tp1"),
        _profile("tp2", acceleratorCount=2),
        _profile("throughput", metric="throughput"),
    ]
    document = parse_profile_yaml("metadata: {metric: latency, precision: bf16, accelerator_count: 2}")

    assert pick_base_profile(document, candidates).metadata.name == "tp2"


def test_ambiguous_metadata_is_refused() -> None:
    document = parse_profile_yaml("metadata: {metric: latency}")

    with pytest.raises(ValidationException, match="several profiles"):
        pick_base_profile(document, [_profile("a", acceleratorCount=2), _profile("b", acceleratorCount=4)])


def test_base_profile_ignores_the_accelerator_model_as_a_filter() -> None:
    document = parse_profile_yaml("metadata: {accelerator_model: MI325X, metric: latency}")

    assert pick_base_profile(document, [_profile("only")]).metadata.name == "only"


def test_base_profile_prefers_the_same_accelerator_model_then_count_then_primary() -> None:
    candidates = [
        _profile("mi300-1", acceleratorModel="MI300X"),
        _profile("mi325-1", acceleratorModel="MI325X"),
        _profile("mi325-2", acceleratorModel="MI325X", acceleratorCount=2),
    ]
    by_model = parse_profile_yaml("metadata: {accelerator_model: MI325X, accelerator_count: 2}")
    by_count = parse_profile_yaml("metadata: {accelerator_count: 2}")
    by_primary = parse_profile_yaml("metadata: {engine: vllm}")
    primary_candidates = [_profile("a", acceleratorCount=2), _profile("b", acceleratorCount=4, primary=True)]

    # Only the model preference tells these apart: both mi300-1 and mi325-1 have one accelerator.
    by_model_one = parse_profile_yaml("metadata: {accelerator_model: MI325X, accelerator_count: 1}")
    by_count_one = parse_profile_yaml("metadata: {accelerator_count: 1}")

    assert pick_base_profile(by_model, candidates).metadata.name == "mi325-2"
    assert pick_base_profile(by_model_one, candidates).metadata.name == "mi325-1"
    with pytest.raises(ValidationException, match="several profiles"):
        pick_base_profile(by_count_one, candidates)
    assert pick_base_profile(by_count, candidates).metadata.name == "mi325-2"
    assert pick_base_profile(by_primary, primary_candidates).metadata.name == "b"


def test_base_profile_with_other_engine_is_refused() -> None:
    with pytest.raises(ValidationException, match="No catalog profile"):
        pick_base_profile(parse_profile_yaml("metadata: {engine: sglang}"), [_profile("a")])


def test_unchanged_document_translates_to_no_extra_overrides() -> None:
    document = parse_profile_yaml(
        """
aim_id: google/gemma-3-1b-it
metadata: {engine: vllm, precision: bf16, metric: latency, accelerator_model: MI300X,
  accelerator_vendor: amd, accelerator_partitioning_mode: unpartitioned, accelerator_count: 1}
env_vars: {VLLM_USE_V1: "1"}
"""
    )

    translation = full_profile_overrides(document, _profile("base"))

    assert isinstance(translation, FullProfileTranslation)
    assert translation.extra_profile_overrides == {}
    assert translation.resources is None
    assert "container_env" not in translation.request_update


def test_changed_accelerator_model_and_vendor_are_sent() -> None:
    document = parse_profile_yaml(
        "metadata: {accelerator_model: A100, accelerator_vendor: nvidia}\nenv_vars: {VLLM_USE_V1: '1'}"
    )

    extra = full_profile_overrides(document, _profile("base")).extra_profile_overrides

    assert extra == {"acceleratorModel": "A100", "acceleratorVendor": "nvidia"}


def test_vendor_matching_the_base_is_not_sent() -> None:
    document = parse_profile_yaml("metadata: {accelerator_vendor: nvidia}\nenv_vars: {VLLM_USE_V1: '1'}")
    base = _profile("base", acceleratorVendor="nvidia")

    assert full_profile_overrides(document, base).extra_profile_overrides == {}


def test_partitioning_carries_the_base_count_when_the_file_changes_no_count() -> None:
    document = parse_profile_yaml("metadata: {accelerator_partitioning_mode: cpx}\nenv_vars: {VLLM_USE_V1: '1'}")

    translation = full_profile_overrides(document, _profile("base", acceleratorCount=2))

    assert translation.extra_profile_overrides == {"acceleratorPartitioningMode": "cpx", "acceleratorCount": 2}
    assert "gpu_count" not in translation.request_update


def test_partitioning_leaves_the_count_to_the_request_when_the_count_changes() -> None:
    document = parse_profile_yaml(
        "metadata: {accelerator_partitioning_mode: cpx, accelerator_count: 4}\nenv_vars: {VLLM_USE_V1: '1'}"
    )

    translation = full_profile_overrides(document, _profile("base"))

    assert translation.extra_profile_overrides == {"acceleratorPartitioningMode": "cpx"}
    assert translation.request_update["gpu_count"] == 4


def test_unpartitioned_matches_a_base_without_a_mode() -> None:
    document = parse_profile_yaml(
        "metadata: {accelerator_partitioning_mode: unpartitioned}\nenv_vars: {VLLM_USE_V1: '1'}"
    )

    assert full_profile_overrides(document, _profile("base")).extra_profile_overrides == {}


def test_only_features_the_base_lacks_are_sent() -> None:
    document = parse_profile_yaml("features: [adapters, adapters-scale-only, adapters]\nenv_vars: {VLLM_USE_V1: '1'}")

    extra = full_profile_overrides(document, _profile("base", features=["adapters"])).extra_profile_overrides

    assert extra == {"features": ["adapters-scale-only"]}


def test_container_env_becomes_request_entries() -> None:
    document = parse_profile_yaml("container_env: {HF_HOME: /data}\nenv_vars: {VLLM_USE_V1: '1'}")

    translation = full_profile_overrides(document, _profile("base"))

    assert translation.request_update["container_env"] == [{"name": "HF_HOME", "value": "/data"}]


def test_resources_are_normalised_to_strings() -> None:
    document = parse_profile_yaml(
        "resources:\n  requests: {memory: 40Gi, cpu: 8}\n  limits: {memory: 48Gi}\nenv_vars: {VLLM_USE_V1: '1'}"
    )

    assert full_profile_overrides(document, _profile("base")).resources == {
        "requests": {"memory": "40Gi", "cpu": "8"},
        "limits": {"memory": "48Gi"},
    }


@pytest.mark.parametrize(
    "metadata",
    ["engine: sglang", "precision: fp8", "metric: throughput", "type: general", "accelerator_type: cpu"],
)
def test_changing_a_fixed_metadata_field_is_refused(metadata: str) -> None:
    base = _profile("base", type="optimized", acceleratorType="gpu")
    document = parse_profile_yaml("metadata: {" + metadata + "}\nenv_vars: {VLLM_USE_V1: '1'}")

    with pytest.raises(ValidationException, match="pick another base profile"):
        full_profile_overrides(document, base)


def test_changing_the_aim_id_is_refused() -> None:
    document = parse_profile_yaml("aim_id: other/model\nenv_vars: {VLLM_USE_V1: '1'}")

    with pytest.raises(ValidationException, match="aim_id .other/model. is not the model.*another model"):
        full_profile_overrides(document, _profile("base"))


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("image: registry.example.com/x:1", "image cannot be set"),
        ("service_account_name: sa", "service_account_name cannot be set"),
        ("serviceAccountName: sa", "service_account_name cannot be set"),
        ("model_sources: []", "model_sources cannot be set"),
        ("modelSources: []", "model_sources cannot be set"),
        (
            "container_env: {TOKEN: {valueFrom: {secretKeyRef: {name: s, key: k}}}}",
            "secret references are not supported",
        ),
        ("container_env: {PORT: 8000}", 'must be a quoted string, e.g. "8000"'),
        ("container_env: {DEBUG: true}", "must be a quoted string"),
        ("resources: {requests: {nvidia.com/mig-3g.20gb: 1}}", "nvidia.com/mig-3g.20gb"),
        ("resources: {limits: {rdma/hca: 1}}", "rdma/hca"),
        ("resources: {requests: {memory: lots}}", "not a Kubernetes quantity"),
        ("resources: {requests: {cpu: true}}", "must be a number or a string"),
        ("features: [bogus]", "unsupported feature"),
        ("metadata: {accelerator_vendor: intel}", "accelerator_vendor"),
        ("resources: {requests: {amd.com/gpu: 1}}", "amd.com/gpu"),
        ("resources: {limits: {nvidia.com/gpu: 1}}", "nvidia.com/gpu"),
        ("resources: {claims: {memory: 1Gi}}", "claims"),
        ("engine_args: {k: &anchor [x], j: *anchor}\nenv_vars: {A: '1'}", "aliases"),
        ("", "must be a mapping"),
        ("# only a comment\n", "must be a mapping"),
        ("null", "must be a mapping"),
        ("- engine_args\n- env_vars\n", "must be a mapping"),
    ],
)
def test_unsupported_content_is_refused_with_a_clear_message(text: str, message: str) -> None:
    with pytest.raises(ValidationException, match=message):
        parse_profile_yaml(text)


def test_export_writes_the_new_fields_and_skips_secret_env() -> None:
    profile = _profile(
        "overlay",
        acceleratorVendor="amd",
        acceleratorPartitioningMode="cpx",
        features=["adapters", "engine-internal"],
        containerEnv=[{"name": "A", "value": "1"}, {"name": "S", "valueFrom": {"secretKeyRef": {}}}],
    )

    text = profile_to_yaml(
        profile,
        base_name="base",
        resources=AIMResourceRequirements(requests={"memory": "1Gi", "amd.com/gpu": 1}),
    )
    document = parse_profile_yaml(text)

    assert list(yaml.safe_load(text)) == [
        "aim_id",
        "metadata",
        "engine_args",
        "env_vars",
        "container_env",
        "features",
        "resources",
    ]
    assert document.metadata.base_profile == "base"
    assert document.metadata.accelerator_partitioning_mode == "cpx"
    assert document.container_env == {"A": "1"}
    assert document.features == ["adapters"]
    assert document.resources.requests == {"memory": "1Gi"}


def test_export_omits_empty_new_keys() -> None:
    text = profile_to_yaml(_profile("base"))

    assert "container_env" not in text
    assert "features" not in text
    assert "resources" not in text
    assert "base_profile" not in text


def test_edited_overlay_round_trips_to_exactly_its_overrides() -> None:
    base = _profile("base")
    overlay = _profile(
        "overlay",
        acceleratorModel="MI325X",
        features=["adapters"],
        containerEnv=[{"name": "HF_HOME", "value": "/data"}],
    )

    document = parse_profile_yaml(
        profile_to_yaml(
            overlay,
            base_name="base",
            resources=AIMResourceRequirements(requests={"memory": "40Gi"}, limits={"memory": "48Gi"}),
        )
    )
    translation = full_profile_overrides(document, base)

    assert translation.extra_profile_overrides == {"acceleratorModel": "MI325X", "features": ["adapters"]}
    assert translation.request_update == {
        "profile_name": "base",
        "engine_args": {"max-model-len": -1, "no-enable-prefix-caching": None, "distributed_executor_backend": "mp"},
        "engine_env": [{"name": "VLLM_USE_V1", "value": "1"}],
        "container_env": [{"name": "HF_HOME", "value": "/data"}],
    }
    assert translation.resources == {"requests": {"memory": "40Gi"}, "limits": {"memory": "48Gi"}}


@pytest.mark.parametrize("quantity", ["4", "500m", "16Gi", "1.5", "1e3"])
def test_kubernetes_quantities_are_accepted(quantity: str) -> None:
    document = parse_profile_yaml(f"resources: {{requests: {{cpu: {quantity}}}}}")

    assert document.resources.requests == {"cpu": quantity}


def test_numeric_quantities_are_stringified() -> None:
    document = parse_profile_yaml("resources: {requests: {cpu: 4, memory: 1.5}}")

    assert document.resources.requests == {"cpu": "4", "memory": "1.5"}


def test_export_keeps_host_resources_and_stringifies_int_quantities() -> None:
    resources = AIMResourceRequirements(requests={"cpu": 4, "amd.com/gpu": 1}, limits={"memory": "16Gi", "rdma/hca": 1})

    document = parse_profile_yaml(profile_to_yaml(_profile("base"), resources=resources))

    assert document.resources.requests == {"cpu": "4"}
    assert document.resources.limits == {"memory": "16Gi"}


def test_service_resources_accept_int_quantities_written_by_hand() -> None:
    spec = AIMServiceSpec.model_validate({"resources": {"requests": {"cpu": 4}, "limits": {"memory": "8Gi"}}})

    assert spec.resources is not None
    assert spec.resources.requests == {"cpu": 4}


def test_base_profile_filters_on_type() -> None:
    candidates = [
        _profile("optimized", type="optimized", primary=True),
        _profile("unoptimized", type="unoptimized"),
    ]
    document = parse_profile_yaml("metadata: {type: unoptimized}")

    assert pick_base_profile(document, candidates).metadata.name == "unoptimized"


def test_base_profile_filters_on_accelerator_type() -> None:
    candidates = [_profile("gpu", acceleratorType="gpu", primary=True), _profile("cpu", acceleratorType="cpu")]
    document = parse_profile_yaml("metadata: {accelerator_type: cpu}")

    assert pick_base_profile(document, candidates).metadata.name == "cpu"


def test_no_match_message_lists_only_the_fields_that_were_set() -> None:
    document = parse_profile_yaml("metadata: {type: unoptimized, engine: vllm}")

    with pytest.raises(ValidationException, match=r"\(engine=vllm, type=unoptimized\)"):
        pick_base_profile(document, [_profile("a", type="optimized")])


def test_fixed_field_hint_with_a_base_profile_says_to_remove_it() -> None:
    document = parse_profile_yaml("metadata: {base_profile: base, precision: fp8}")

    with pytest.raises(ValidationException, match="remove metadata.base_profile so the metadata picks a matching one"):
        full_profile_overrides(document, _profile("base"))


def test_fixed_field_hint_without_a_base_profile_says_to_pick_another() -> None:
    document = parse_profile_yaml("metadata: {precision: fp8}")

    with pytest.raises(ValidationException, match="pick another base profile") as excinfo:
        full_profile_overrides(document, _profile("base"))

    assert "remove metadata.base_profile" not in str(excinfo.value)


def test_aliases_are_refused_so_a_small_file_cannot_expand_into_gigabytes() -> None:
    levels = 12
    nested = "".join(f"  l{i}: &l{i} [{', '.join(f'*l{i - 1}' for _ in range(9))}]\n" for i in range(1, levels))
    bomb = f"engine_args:\n  l0: &l0 [x, x, x, x, x, x, x, x, x]\n{nested}"

    assert len(bomb) < 1024
    with pytest.raises(ValidationException, match="aliases"):
        parse_profile_yaml(bomb)


def test_deeply_nested_content_is_refused_instead_of_crashing() -> None:
    with pytest.raises(ValidationException, match="nested too deeply"):
        parse_profile_yaml("engine_args:\n  k: " + "[" * 20000 + "]" * 20000)


@pytest.mark.parametrize("text", ["{}", "metadata: {engine: vllm}", "aim_id: google/gemma-3-1b-it"])
def test_a_file_without_any_settings_is_refused_instead_of_stripping_every_flag(text: str) -> None:
    document = parse_profile_yaml(text)

    with pytest.raises(ValidationException, match="sets none of engine_args"):
        full_profile_overrides(document, _profile("base"))


def test_an_explicitly_empty_engine_args_still_counts_as_a_setting() -> None:
    document = parse_profile_yaml("engine_args: {}\nenv_vars: {VLLM_USE_V1: '1'}")

    translation = full_profile_overrides(document, _profile("base"))

    assert translation.request_update["engine_args"] == {
        "max-model-len": False,
        "no-enable-prefix-caching": False,
        "distributed_executor_backend": False,
    }


@pytest.mark.parametrize("quantity", ["4\n", "٤", "-4", "-1Gi", "4 Gi", ""])
def test_a_resource_quantity_outside_the_kubernetes_grammar_is_refused(quantity: str) -> None:
    document = {"resources": {"requests": {"memory": quantity}}}

    with pytest.raises(ValidationException, match="resources"):
        parse_profile_yaml(yaml.safe_dump(document))


@pytest.mark.parametrize("quantity", ["4", "500m", "16Gi", "1.5", "1e3"])
def test_a_valid_resource_quantity_is_accepted(quantity: str) -> None:
    document = parse_profile_yaml(yaml.safe_dump({"resources": {"requests": {"memory": quantity}}}))

    assert document.resources.requests == {"memory": quantity}


@pytest.mark.parametrize("name", ["tokenizer=example/other-model", "--tensor-parallel-size=64"])
def test_an_inline_assignment_in_a_flag_name_is_refused(name: str) -> None:
    with pytest.raises(ValidationException, match="not inside the flag name"):
        parse_profile_yaml(f"engine_args:\n  {name}:\n")


def test_every_base_spelling_of_a_removed_or_replaced_flag_is_marked_removed() -> None:
    base = _profile("base", engineArgs={"max_model_len": 1, "max-model-len": 2, "other_flag": 3, "other-flag": 4})
    document = parse_profile_yaml("engine_args: {other-flag: 5}\nenv_vars: {VLLM_USE_V1: '1'}")

    engine_args = full_profile_overrides(document, base).request_update["engine_args"]

    assert engine_args == {"max_model_len": False, "max-model-len": False, "other_flag": False, "other-flag": 5}


@pytest.mark.parametrize("value", ["['--tensor-parallel-size=64']", "{a: ['-x']}", "['ok', '--other']"])
def test_a_list_value_cannot_smuggle_in_another_flag(value: str) -> None:
    with pytest.raises(ValidationException, match="starts with a dash"):
        parse_profile_yaml(f"engine_args:\n  speculative-config: {value}\n")


def test_a_list_value_may_hold_negative_numbers_and_plain_words() -> None:
    document = parse_profile_yaml("engine_args:\n  limit-mm-per-prompt: ['-1', 2, image]\n")

    assert document.engine_args["limit-mm-per-prompt"] == ["-1", 2, "image"]


@pytest.mark.parametrize(
    "value",
    ["{model: evil/draft, num_speculative_tokens: 3}", "{draft: {tokenizer: evil/tok}}", "[{model: evil/draft}]"],
)
def test_a_json_flag_cannot_name_another_model(value: str) -> None:
    document = parse_profile_yaml(f"engine_args:\n  speculative-config: {value}\n")

    with pytest.raises(ValidationException, match="engine_args.speculative-config cannot be changed"):
        full_profile_overrides(document, _profile("base"))


def test_a_json_flag_naming_a_model_uploads_unchanged_when_the_base_carries_it() -> None:
    base = _profile("base", engineArgs={"speculative-config": {"model": "amd/draft", "num_speculative_tokens": 3}})

    result = full_profile_overrides(parse_profile_yaml(profile_to_yaml(base)), base)

    assert result.request_update["engine_args"]["speculative-config"]["model"] == "amd/draft"


def test_a_json_valued_engine_flag_round_trips_through_download_and_upload() -> None:
    base = _profile("base", engineArgs={"compilation-config": {"cudagraph_mode": "FULL", "sizes": [1, 2]}})

    document = parse_profile_yaml(profile_to_yaml(base))
    result = full_profile_overrides(document, base)

    assert result.request_update["engine_args"] == {"compilation-config": {"cudagraph_mode": "FULL", "sizes": [1, 2]}}


@pytest.mark.parametrize("value", ["{a: !!binary aGk=}", "[.inf]", "{a: {b: .nan}}"])
def test_a_json_valued_engine_flag_with_unsupported_contents_is_refused(value: str) -> None:
    with pytest.raises(ValidationException, match="must be a string"):
        parse_profile_yaml(f"engine_args:\n  speculative-config: {value}\n")


def test_an_explicit_false_engine_flag_is_refused_with_a_hint() -> None:
    with pytest.raises(ValidationException, match="no-enable-prefix-caching"):
        parse_profile_yaml("engine_args:\n  enable-prefix-caching: false\n")


@pytest.mark.parametrize(
    ("section", "name"),
    [
        ("engine_args", "model"),
        ("engine_args", "--trust_remote_code"),
        ("engine_args", "tokenizer"),
        ("engine_args", "download-dir"),
        ("engine_args", "hf_config_path"),
        ("env_vars", "HF_ENDPOINT"),
        ("env_vars", "hf_hub_offline"),
        ("env_vars", "https_proxy"),
        ("env_vars", "LD_PRELOAD"),
        ("env_vars", "VLLM_USE_MODELSCOPE"),
        ("container_env", "PYTHONPATH"),
        ("container_env", "HF_ENDPOINT"),
        ("container_env", "modelscope_cache"),
    ],
)
def test_a_file_cannot_redirect_model_code_or_token_sources(section: str, name: str) -> None:
    document = parse_profile_yaml(f'{section}:\n  {name}: "x"\n')

    with pytest.raises(ValidationException, match="cannot be changed in a profile file"):
        full_profile_overrides(document, _profile("base"))


def test_a_base_profile_value_for_a_sensitive_name_uploads_unchanged() -> None:
    base = _profile(
        "base",
        engineArgs={"model": "/models/gemma", "trust-remote-code": True},
        engineEnv={"HF_HUB_OFFLINE": "1"},
    )

    result = full_profile_overrides(parse_profile_yaml(profile_to_yaml(base)), base)

    assert result.request_update["engine_args"]["model"] == "/models/gemma"
