# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Tests for the inference request schemas."""

import pytest
from pydantic import ValidationError

from app.aims.constants import MAX_ADAPTERS
from app.inference.schemas import InferencePatchRequest


def test_patch_request_reads_the_version_and_the_adapters_to_add_from_camelcase() -> None:
    request = InferencePatchRequest.model_validate({"expectedGeneration": 3, "addAdapters": ["my-adapter"]})

    assert request.expected_generation == 3
    assert request.add_adapters == ["my-adapter"]


def test_patch_request_leaves_both_new_fields_unset_by_default() -> None:
    request = InferencePatchRequest()

    assert request.expected_generation is None
    assert request.add_adapters is None


def test_patch_request_treats_a_null_version_as_not_named() -> None:
    request = InferencePatchRequest.model_validate({"adapters": [], "expectedGeneration": None})

    assert request.expected_generation is None
    assert request == InferencePatchRequest.model_validate({"adapters": []})


@pytest.mark.parametrize("generation", [0, -1])
def test_patch_request_rejects_a_version_no_deployment_has_had(generation: int) -> None:
    with pytest.raises(ValidationError):
        InferencePatchRequest(expected_generation=generation, adapters=[])


def test_patch_request_rejects_replacing_and_adding_adapters_together() -> None:
    with pytest.raises(ValidationError, match="cannot be combined"):
        InferencePatchRequest(adapters=["a"], add_adapters=["b"])


def test_patch_request_rejects_detaching_all_while_adding() -> None:
    """An empty replacement is a real instruction, so it conflicts with adding just as a non-empty one does."""
    with pytest.raises(ValidationError, match="cannot be combined"):
        InferencePatchRequest(adapters=[], add_adapters=["b"])


def test_patch_request_rejects_repeated_adapters_to_add() -> None:
    with pytest.raises(ValidationError, match="repeated: my-adapter"):
        InferencePatchRequest(add_adapters=["my-adapter", "other", "my-adapter"])


def test_patch_request_rejects_an_empty_list_of_adapters_to_add() -> None:
    with pytest.raises(ValidationError):
        InferencePatchRequest(add_adapters=[])


def test_patch_request_rejects_more_adapters_to_add_than_a_deployment_may_serve() -> None:
    with pytest.raises(ValidationError):
        InferencePatchRequest(add_adapters=[f"adapter-{index}" for index in range(MAX_ADAPTERS + 1)])


def test_patch_request_accepts_the_most_adapters_a_deployment_may_serve() -> None:
    request = InferencePatchRequest(add_adapters=[f"adapter-{index}" for index in range(MAX_ADAPTERS)])

    assert request.add_adapters is not None
    assert len(request.add_adapters) == MAX_ADAPTERS


@pytest.mark.parametrize("name", ["My Adapter", "", "a" * 254])
def test_patch_request_rejects_names_no_adapter_artifact_could_have(name: str) -> None:
    with pytest.raises(ValidationError):
        InferencePatchRequest(add_adapters=[name])


def test_patch_request_still_requires_scaling_fields_together() -> None:
    with pytest.raises(ValidationError, match="Autoscaling requires all three fields"):
        InferencePatchRequest(expected_generation=2, min_replicas=2, max_replicas=10)
