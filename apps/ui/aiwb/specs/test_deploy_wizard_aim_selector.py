# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "libraries"))
from DeployWizardAimSelector import DeployWizardAimSelector  # noqa: E402

find_versions = DeployWizardAimSelector.find_aim_versions_with_their_own_profiles


def _aim(
    name,
    version="1.0.0",
    repository="registry.example.com/llama",
    aim_id="llama",
    title="Llama",
    status="Ready",
    gated=False,
):
    return {
        "metadata": {"name": name, "annotations": {"aim.eai.amd.com/source-repository": repository}},
        "status": {
            "status": status,
            "aimId": aim_id,
            "imageMetadata": {
                "model": {"title": title, "hfTokenRequired": gated},
                "oci": {"version": version},
            },
        },
    }


def _profile(source_model=None, aim_id="llama", status="Ready"):
    labels = {"aim.eai.amd.com/source-model": source_model} if source_model else {}
    return {"metadata": {"labels": labels}, "spec": {"aimId": aim_id}, "status": {"status": status}}


def test_picks_two_versions_of_one_model_that_each_publish_a_ready_profile():
    aims = [_aim("llama-v2", "1.1.0"), _aim("llama-v1", "1.0.0"), _aim("llama-v3", "1.2.0")]
    profiles = [_profile("llama-v1"), _profile("llama-v2"), _profile("llama-v3")]
    assert find_versions(aims, profiles) == {"versions": ["llama-v1", "llama-v2"], "card_title": "Llama"}


def test_skips_versions_without_a_ready_profile_of_their_own():
    aims = [_aim("llama-v1"), _aim("llama-v2"), _aim("llama-v3")]
    profiles = [_profile("llama-v1", status="Pending"), _profile("llama-v2"), _profile("llama-v3")]
    assert find_versions(aims, profiles)["versions"] == ["llama-v2", "llama-v3"]


def test_skips_models_whose_ready_profiles_name_no_version():
    aims = [_aim("llama-v1"), _aim("llama-v2")]
    profiles = [_profile("llama-v1"), _profile("llama-v2"), _profile()]
    assert find_versions(aims, profiles) is None


def test_skips_versions_that_are_not_ready_or_need_a_huggingface_token():
    aims = [_aim("llama-v1", status="Pending"), _aim("llama-v2", gated=True), _aim("llama-v3"), _aim("llama-v4")]
    profiles = [_profile(name) for name in ("llama-v1", "llama-v2", "llama-v3", "llama-v4")]
    assert find_versions(aims, profiles)["versions"] == ["llama-v3", "llama-v4"]


def test_does_not_pair_versions_from_different_catalog_cards():
    aims = [
        _aim("llama-v1"),
        _aim("mistral-v1", repository="registry.example.com/mistral", aim_id="mistral", title="Mistral"),
    ]
    profiles = [_profile("llama-v1"), _profile("mistral-v1", aim_id="mistral")]
    assert find_versions(aims, profiles) is None


def test_returns_none_for_a_catalog_without_multiple_versions():
    assert find_versions([_aim("llama-v1")], [_profile("llama-v1")]) is None


def test_names_the_card_after_the_latest_ready_release_rather_than_the_picked_versions():
    # The latest release is gated, so it is never picked, yet it still decides the card's title.
    aims = [
        _aim("llama-v1", "1.0.0", title="Legacy"),
        _aim("llama-v2", "1.1.0", title="Legacy"),
        _aim("llama-v3", "2.0.0", title="Current", gated=True),
        _aim("llama-v4", "3.0.0-preview", title="Preview"),
    ]
    profiles = [_profile(name) for name in ("llama-v1", "llama-v2", "llama-v3", "llama-v4")]
    assert find_versions(aims, profiles) == {"versions": ["llama-v1", "llama-v2"], "card_title": "Current"}


def test_skips_models_without_a_ready_release():
    # The card then shows the model's highest version, which may be one that is not Ready.
    aims = [_aim("llama-v1", "1.0.0-preview"), _aim("llama-v2", "1.1.0-preview")]
    profiles = [_profile("llama-v1"), _profile("llama-v2")]
    assert find_versions(aims, profiles) is None
