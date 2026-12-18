# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Unit tests for the custom-model selection and onboard-image policy helpers."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent / "libraries"))

from CustomModelSelection import (  # noqa: E402
    id_of_service_named,
    onboard_image_resolution_step,
    secret_names_with_display_name,
    select_custom_model_for_source,
)

SOURCE = "org/model"


def _model(name, source=SOURCE, display="Model", created="2026-01-01T00:00:00Z"):
    return {
        "metadata": {
            "name": name,
            "creationTimestamp": created,
            "annotations": {
                "aiwb.apps.eai.amd.com/canonical-repo-id": source,
                "aiwb.apps.eai.amd.com/model-display-name": display,
            },
        }
    }


def test_without_a_recorded_name_the_newest_match_wins():
    models = [_model("old", created="2026-01-01T00:00:00Z"), _model("new", created="2026-02-01T00:00:00Z")]
    assert select_custom_model_for_source(models, SOURCE)["metadata"]["name"] == "new"


def test_a_recorded_name_beats_a_newer_model_of_the_same_source():
    models = [
        _model("mine", display="Mine", created="2026-01-01T00:00:00Z"),
        _model("other", display="Other", created="2026-03-01T00:00:00Z"),
    ]
    assert select_custom_model_for_source(models, SOURCE, "Mine")["metadata"]["name"] == "mine"


def test_models_of_another_source_are_ignored():
    assert select_custom_model_for_source([_model("x", source="other/model")], SOURCE) is None


def test_a_recorded_name_matching_no_model_selects_nothing():
    assert select_custom_model_for_source([_model("x", display="Other")], SOURCE, "Mine") is None


def test_models_without_annotations_do_not_break_selection():
    assert select_custom_model_for_source([{"metadata": {"name": "bare", "annotations": None}}], SOURCE) is None


def test_only_exact_display_name_matches_are_selected_for_deletion():
    secrets = [
        {"displayName": "e2e-ci1-hf-token", "metadata": {"name": "a"}},
        {"displayName": "e2e-ci1-hf-token-2", "metadata": {"name": "b"}},
        {"displayName": "e2e-ci1-hf-token", "metadata": {"name": "c"}},
        {"metadata": {"name": "d"}},
    ]
    assert secret_names_with_display_name(secrets, "e2e-ci1-hf-token") == ["a", "c"]


def test_a_resolved_image_is_final():
    assert onboard_image_resolution_step(True, "", []) == "done"
    assert onboard_image_resolution_step(True, "no catalog", ["needs-aim-images"]) == "done"


def test_an_unresolved_image_with_no_known_outcome_is_discovered():
    assert onboard_image_resolution_step(False, "", []) == "discover"


def test_a_missing_catalog_fails_catalog_dependent_scenarios_every_time():
    assert onboard_image_resolution_step(False, "no catalog", ["ui", "needs-aim-images"]) == "fail"


def test_a_missing_catalog_keeps_the_default_for_other_scenarios():
    assert onboard_image_resolution_step(False, "no catalog", ["ui"]) == "keep_default"


def test_id_of_service_named_matches_the_resource_name():
    services = [{"id": "a", "metadata": {"name": "other"}}, {"id": "b", "metadata": {"name": "wanted"}}]
    assert id_of_service_named(services, "wanted") == "b"


def test_id_of_service_named_ignores_names_that_only_share_a_prefix():
    services = [{"id": "a", "metadata": {"name": "wanted-2"}}, {"id": "b", "metadata": {"name": "wanted"}}]
    assert id_of_service_named(services, "wanted") == "b"


def test_id_of_service_named_ignores_names_that_only_contain_it():
    with pytest.raises(AssertionError, match="wanted"):
        id_of_service_named([{"id": "a", "metadata": {"name": "un-wanted"}}], "wanted")


def test_id_of_service_named_fails_until_the_service_is_listed():
    with pytest.raises(AssertionError, match="wanted"):
        id_of_service_named([{"id": "a", "metadata": {"name": "other"}}], "wanted")
