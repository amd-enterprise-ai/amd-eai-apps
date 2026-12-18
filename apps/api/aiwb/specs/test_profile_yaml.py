# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Tests for the ProfileYaml edit and assertion keywords."""

import json
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).parent / "libraries"))

import ProfileYaml

PROFILE = yaml.safe_dump(
    {
        "aim_id": "example/model",
        "metadata": {"base_profile": "example-profile", "precision": "bf16", "accelerator_count": 1},
        "engine_args": {"--tensor_parallel_size": 1, "max-model-len": 4096},
        "container_env": {"A": "1"},
    },
    sort_keys=False,
)


def _doc(text: str) -> dict:
    return yaml.safe_load(text)


def test_not_a_mapping_is_rejected():
    with pytest.raises(TypeError):
        ProfileYaml.profile_yaml_with_container_env("- a\n- b\n", "X", "1")


def test_container_env_edit_keeps_other_entries():
    document = _doc(ProfileYaml.profile_yaml_with_container_env(PROFILE, "B", "2"))
    assert document["container_env"] == {"A": "1", "B": "2"}


def test_secret_container_env_is_a_secret_key_reference():
    document = _doc(ProfileYaml.profile_yaml_with_secret_container_env(PROFILE, "S", "name", "key"))
    assert document["container_env"]["S"] == {"valueFrom": {"secretKeyRef": {"name": "name", "key": "key"}}}


def test_accelerator_model_count_and_requests():
    document = _doc(ProfileYaml.profile_yaml_with_accelerator_model(PROFILE, "MI999X"))
    assert document["metadata"]["accelerator_model"] == "MI999X"
    document = _doc(ProfileYaml.profile_yaml_with_accelerator_count(PROFILE, 0))
    assert document["metadata"]["accelerator_count"] == 0
    document = _doc(ProfileYaml.profile_yaml_with_resource_requests(PROFILE, "3", "6Gi"))
    assert document["resources"]["requests"] == {"cpu": "3", "memory": "6Gi"}


@pytest.mark.parametrize(("current", "expected"), [("bf16", "fp8"), ("fp8", "bf16"), (None, "bf16")])
def test_different_precision_always_differs(current, expected):
    source = _doc(PROFILE)
    if current is None:
        del source["metadata"]["precision"]
    else:
        source["metadata"]["precision"] = current
    document = _doc(ProfileYaml.profile_yaml_with_different_precision(yaml.safe_dump(source)))
    assert document["metadata"]["precision"] == expected


def test_other_aim_id_differs_and_requires_one():
    assert _doc(ProfileYaml.profile_yaml_with_other_aim_id(PROFILE))["aim_id"] != "example/model"
    with pytest.raises(AssertionError):
        ProfileYaml.profile_yaml_with_other_aim_id("metadata: {}\n")


def test_engine_arg_replaces_other_spellings_of_the_flag():
    document = _doc(ProfileYaml.profile_yaml_with_engine_arg(PROFILE, "tensor-parallel-size", "64"))
    assert document["engine_args"] == {"max-model-len": 4096, "tensor-parallel-size": "64"}


def test_should_not_set_engine_arg_matches_any_spelling():
    with pytest.raises(AssertionError):
        ProfileYaml.profile_yaml_should_not_set_engine_arg(PROFILE, "tensor_parallel_size")
    ProfileYaml.profile_yaml_should_not_set_engine_arg(PROFILE, "max-lora-rank")
    ProfileYaml.profile_yaml_should_not_set_engine_arg("aim_id: x\n", "max-lora-rank")


def test_should_set_container_env():
    ProfileYaml.profile_yaml_should_set_container_env(PROFILE, "A", "1")
    with pytest.raises(AssertionError):
        ProfileYaml.profile_yaml_should_set_container_env(PROFILE, "A", "2")
    with pytest.raises(AssertionError):
        ProfileYaml.profile_yaml_should_set_container_env(PROFILE, "missing", "1")


def test_should_be_based_on_profile():
    ProfileYaml.profile_yaml_should_be_based_on_profile(PROFILE, "example-profile")
    with pytest.raises(AssertionError):
        ProfileYaml.profile_yaml_should_be_based_on_profile(PROFILE, "other")
    with pytest.raises(AssertionError):
        ProfileYaml.profile_yaml_should_be_based_on_profile("metadata: {base_profile: p}\nengine_args: {a: 1}\n", "p")
    with pytest.raises(AssertionError):
        ProfileYaml.profile_yaml_should_be_based_on_profile("aim_id: x\nmetadata: {base_profile: p}\n", "p")


def test_settings_should_match_ignores_formatting_not_values():
    reordered = yaml.safe_dump(_doc(PROFILE), sort_keys=True)
    ProfileYaml.profile_yaml_settings_should_match(PROFILE, reordered)
    with pytest.raises(AssertionError):
        ProfileYaml.profile_yaml_settings_should_match(
            PROFILE, ProfileYaml.profile_yaml_with_container_env(PROFILE, "B", "2")
        )


def test_derived_profile_accelerator_model():
    items = [
        {"metadata": {"annotations": {"aim.eai.amd.com/overlay-service": "other"}}, "spec": {"acceleratorModel": "X"}},
        {
            "metadata": {"annotations": {"aim.eai.amd.com/overlay-service": "svc"}},
            "spec": {"acceleratorModel": "MI999X"},
        },
        {"metadata": {}},
    ]
    assert ProfileYaml.derived_profile_accelerator_model(json.dumps({"items": items}), "svc") == "MI999X"
    with pytest.raises(AssertionError):
        ProfileYaml.derived_profile_accelerator_model(json.dumps({"items": items}), "none")
