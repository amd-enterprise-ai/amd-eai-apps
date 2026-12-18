# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Tests for AimCatalogGenerator covering API mode, name filtering, and utility methods."""

import base64
import json
import os
import sys
import time
from pathlib import Path

import pytest
import requests

# Aliased, not `from ... import TestSuite`: pytest would try to collect a
# top-level name starting with "Test" as a test class.
from robot.running import TestSuite as RobotTestSuite

# Add libraries to path so AimCatalogGenerator is importable
sys.path.insert(0, str(Path(__file__).parent / "libraries"))
sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "testing" / "libraries"))
sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "tooling"))

import HardwareRequirements
import nightly_health_models as gate
import nightly_report
import nightly_support_matrix
from AimCatalogGenerator import AimCatalogGenerator, redact_sensitive

# -- Fixtures --


@pytest.fixture(autouse=True)
def roomy_cluster(monkeypatch):
    """Judge hardware against a fixed cluster rather than probing a real one."""
    monkeypatch.setattr(
        HardwareRequirements,
        "_resolved",
        HardwareRequirements.Capabilities(8, {"MI300X"}, [("MI300X", 8)], gpu_unallocated=8),
    )


@pytest.fixture()
def api_generator():
    """Generator in API mode (no name filter, no models loaded)."""
    return AimCatalogGenerator("api", "full")


# -- Name filter loading --


def test_load_model_names(tmp_path):
    """Model names are loaded correctly from a text file."""
    name_file = tmp_path / "models.txt"
    name_file.write_text("# comment\n\nalpha/Model-A\nbeta/Model-B\n   \n")

    names = AimCatalogGenerator._load_model_names(str(name_file))

    assert names == ["alpha/Model-A", "beta/Model-B"]


def test_load_model_names_file_not_found():
    """FileNotFoundError is raised for missing file."""
    with pytest.raises(FileNotFoundError, match="not found"):
        AimCatalogGenerator._load_model_names("/nonexistent/path.txt")


def test_init_with_name_filter(tmp_path):
    """Init with a file path sets name_filter."""
    name_file = tmp_path / "models.txt"
    name_file.write_text("model-x\nmodel-y\n")

    generator = AimCatalogGenerator(str(name_file), "full")

    assert generator.name_filter == ["model-x", "model-y"]
    assert generator.models == []


# -- API mode initialization --


@pytest.mark.parametrize("arg", ["api", "API", "Api"])
def test_api_mode_no_filter(arg):
    """'api' (case-insensitive) sets no name filter."""
    generator = AimCatalogGenerator(arg, "full")

    assert generator.name_filter is None
    assert generator.models == []


@pytest.mark.parametrize("mode", ["full", "smoke", "quick"])
def test_test_modes(mode):
    """All test modes are accepted and stored."""
    generator = AimCatalogGenerator("api", mode)
    assert generator.test_mode == mode


# -- Variable extraction --


class _MockVariable:
    def __init__(self, name, value):
        self.name = name
        self.value = [value]


class _MockSuite:
    class resource:
        variables = [
            _MockVariable("${INCLUDE_TAGS}", "gpus:1"),
            _MockVariable("${EXCLUDE_TAGS}", "requires-hf-token"),
            _MockVariable("${TEST_MODE}", "smoke"),
        ]


def test_get_variable_extracts_existing(api_generator):
    """_get_variable returns values from suite resource variables."""
    assert api_generator._get_variable(_MockSuite, "INCLUDE_TAGS") == "gpus:1"
    assert api_generator._get_variable(_MockSuite, "EXCLUDE_TAGS") == "requires-hf-token"
    assert api_generator._get_variable(_MockSuite, "TEST_MODE") == "smoke"


def test_get_variable_returns_none_for_missing(api_generator):
    """_get_variable returns None for non-existent variables."""
    assert api_generator._get_variable(_MockSuite, "NONEXISTENT") is None


# -- AIM-to-model mapping --


FULL_AIM_RESPONSE = {
    "metadata": {"name": "aim-meta-llama-llama-3-1-8b-instruct", "namespace": "default"},
    "spec": {"image": "amdenterpriseai/aim-meta-llama-llama-3-1-8b-instruct:0.8.4"},
    "status": {
        "status": "Ready",
        "imageMetadata": {
            "model": {
                "canonicalName": "meta-llama/Llama-3.1-8B-Instruct",
                "hfTokenRequired": True,
                "recommendedDeployments": [{"gpuCount": 1, "gpuModel": "MI300X", "metric": "latency"}],
                "tags": ["chat", "text-generation"],
            },
        },
    },
}


def test_map_aim_to_model_full_response(api_generator):
    """Full API response maps all fields correctly."""
    model = api_generator._map_aim_to_model(FULL_AIM_RESPONSE)

    assert model["model_name"] == "meta-llama/Llama-3.1-8B-Instruct"
    assert model["image_name"] == "aim-meta-llama-llama-3-1-8b-instruct"
    assert model["docker_image"] == "amdenterpriseai/aim-meta-llama-llama-3-1-8b-instruct:0.8.4"
    assert model["gpu_count"] == 1
    assert model["requires_hf_token"] is True
    assert model["version"] == "0.8.4"


def test_map_aim_to_model_fallback_fields(api_generator):
    """Minimal API response extracts fields from nested structure."""
    aim_response = {
        "metadata": {"name": "aim-custom-model"},
        "spec": {"image": "registry.example.com/org/aim-custom-model:1.0.0"},
        "status": {
            "status": "Ready",
            "imageMetadata": {
                "model": {
                    "recommendedDeployments": [{"gpuCount": 4}],
                },
            },
        },
    }

    model = api_generator._map_aim_to_model(aim_response)

    assert model["model_name"] == "aim-custom-model"
    assert model["image_name"] == "aim-custom-model"
    assert model["docker_image"] == "registry.example.com/org/aim-custom-model:1.0.0"
    assert model["gpu_count"] == 4
    assert model["requires_hf_token"] is False
    assert model["version"] == "1.0.0"


# -- GPU count extraction --


@pytest.mark.parametrize(
    ("deployments", "expected"),
    [
        ([{"gpuCount": 8, "gpuModel": "MI300X"}], 8),
        ([{"numGpus": 8}], 8),
        ([{"gpu_count": 2}], 2),
        ([{"gpus": 16}], 16),
        # Multiple deployments returns minimum
        ([{"gpuCount": 2}, {"gpuCount": 4}], 2),
    ],
    ids=["gpuCount", "numGpus", "gpu_count", "gpus", "min-of-multiple"],
)
def test_extract_gpu_count(deployments, expected):
    """GPU count is extracted from various field names, min across deployments."""
    assert AimCatalogGenerator._extract_gpu_count(deployments) == expected


@pytest.mark.parametrize(
    "deployments",
    [
        [],
        None,
        [{"name": "default", "memory": "16Gi"}],
        ["not-a-dict", 42],
        [{"numGpus": "invalid"}],
        [{"numGpus": 0}],
    ],
    ids=["empty-list", "none", "no-gpu-fields", "non-dict", "invalid-value", "zero"],
)
def test_extract_gpu_count_defaults_to_1(deployments):
    """GPU count defaults to 1 when data is missing, invalid, or zero."""
    assert AimCatalogGenerator._extract_gpu_count(deployments) == 1


# -- GPU count mapping in _map_aim_to_model --


def test_map_aim_to_model_uses_recommended_deployments(api_generator):
    """_map_aim_to_model derives gpu_count from recommendedDeployments."""
    aim_response = {
        "metadata": {"name": "aim-test-model"},
        "spec": {"image": "amdenterpriseai/aim-test-model:0.9.0"},
        "status": {
            "status": "Ready",
            "imageMetadata": {
                "model": {
                    "recommendedDeployments": [{"gpuCount": 8}],
                },
            },
        },
    }

    model = api_generator._map_aim_to_model(aim_response)

    assert model["gpu_count"] == 8


def test_map_aim_to_model_defaults_gpu_count_to_1(api_generator):
    """_map_aim_to_model defaults gpu_count to 1 when recommendedDeployments is absent."""
    aim_response = {
        "metadata": {"name": "aim-no-recommendations"},
        "spec": {"image": "amdenterpriseai/aim-no-recommendations:0.9.0"},
        "status": {
            "status": "Ready",
            "imageMetadata": {"model": {}},
        },
    }

    model = api_generator._map_aim_to_model(aim_response)

    assert model["gpu_count"] == 1


# -- Image name extraction --


@pytest.mark.parametrize(
    ("docker_image", "metadata_name", "expected"),
    [
        ("amdenterpriseai/aim-foo:0.8.4", "fallback", "aim-foo"),
        ("registry.io/org/aim-bar:latest", "fallback", "aim-bar"),
        ("amdenterpriseai/aim-baz", "fallback", "aim-baz"),
        ("org/aim-digest@sha256:abc123", "fallback", "aim-digest"),
        ("", "my-fallback", "my-fallback"),
        ("", "", "unknown"),
    ],
    ids=["standard", "full-registry", "no-tag", "digest", "empty-uses-fallback", "both-empty"],
)
def test_extract_image_name(docker_image, metadata_name, expected):
    """Image name is extracted from docker refs with proper fallbacks."""
    assert AimCatalogGenerator._extract_image_name(docker_image, metadata_name) == expected


# -- Version extraction --


@pytest.mark.parametrize(
    ("docker_image", "expected"),
    [
        ("amdenterpriseai/aim-foo:0.8.5", "0.8.5"),
        ("registry.io/org/aim-bar:latest", "latest"),
        ("org/aim-foo:1.0.0-preview", "1.0.0-preview"),
        ("amdenterpriseai/aim-baz", None),
        ("", None),
        ("org/aim-foo@sha256:abcdef1234567890", None),
        ("registry.example.com:5000/org/aim-foo", None),
        ("registry:5000/aim-foo:0.8.5", "0.8.5"),
    ],
    ids=[
        "semver",
        "latest-tag",
        "prerelease",
        "no-tag",
        "empty",
        "sha256-digest",
        "registry-port-no-tag",
        "registry-port-with-tag",
    ],
)
def test_extract_version(docker_image, expected):
    """Version tag is extracted from docker image references."""
    assert AimCatalogGenerator._extract_version(docker_image) == expected


# -- Version key parsing --


@pytest.mark.parametrize(
    ("version_a", "version_b", "a_is_greater"),
    [
        ("0.9.0", "0.8.5", True),
        ("0.8.5", "0.8.5-preview", True),
        ("1.0.0", "0.99.99", True),
        ("0.8.5", "0.8.5", False),
    ],
    ids=["minor-higher", "release-beats-preview", "major-higher", "equal"],
)
def test_parse_version_key_ordering(version_a, version_b, a_is_greater):
    """Version keys compare correctly using packaging.version semantics."""
    key_a = AimCatalogGenerator._parse_version_key(version_a)
    key_b = AimCatalogGenerator._parse_version_key(version_b)

    if a_is_greater:
        assert key_a > key_b
    else:
        assert key_a == key_b


def test_parse_version_key_none_and_invalid():
    """None and invalid versions parse to Version('0') for safe comparison."""
    none_key = AimCatalogGenerator._parse_version_key(None)
    invalid_key = AimCatalogGenerator._parse_version_key("not-a-version")
    valid_key = AimCatalogGenerator._parse_version_key("0.8.5")

    assert none_key < valid_key
    assert invalid_key < valid_key


# -- Version filtering --


def _make_models(*versions):
    """Create model dicts with the given versions for filtering tests."""
    return [{"image_name": f"aim-model-{i}", "version": v, "model_name": f"model-{i}"} for i, v in enumerate(versions)]


@pytest.mark.parametrize(
    ("version_filter", "versions", "expected_versions"),
    [
        ("0.8.5", ["0.8.4", "0.8.5", "0.9.0"], ["0.8.5"]),
        (">=0.9.0", ["0.8.4", "0.8.5", "0.9.0", "1.0.0"], ["0.9.0", "1.0.0"]),
        (">0.8.5", ["0.8.4", "0.8.5", "0.9.0"], ["0.9.0"]),
        ("<=0.8.5", ["0.8.4", "0.8.5", "0.9.0"], ["0.8.4", "0.8.5"]),
        ("<0.9.0", ["0.8.4", "0.8.5", "0.9.0"], ["0.8.4", "0.8.5"]),
    ],
    ids=["exact", "gte", "gt", "lte", "lt"],
)
def test_apply_version_filter(api_generator, version_filter, versions, expected_versions):
    """Version filter operators select the correct subset of models."""
    models = _make_models(*versions)
    filtered = api_generator._apply_version_filter(models, version_filter)
    assert [m["version"] for m in filtered] == expected_versions


def test_apply_version_filter_skips_unversioned(api_generator):
    """Models without a version tag are excluded by version filters."""
    models = _make_models("0.8.5", None, "0.9.0")
    filtered = api_generator._apply_version_filter(models, ">=0.8.5")
    assert len(filtered) == 2
    assert all(m["version"] is not None for m in filtered)


def test_apply_version_filter_skips_unparseable(api_generator):
    """Models with unparseable version strings are excluded by version filters."""
    models = _make_models("0.8.5", "not-a-version", "0.9.0")
    filtered = api_generator._apply_version_filter(models, ">=0.8.5")
    assert len(filtered) == 2


def test_apply_version_filter_latest_returns_all(api_generator):
    """'latest' filter is a no-op (dedup is handled separately)."""
    models = _make_models("0.8.4", "0.8.5", "0.9.0")
    filtered = api_generator._apply_version_filter(models, "latest")
    assert len(filtered) == 3


def test_apply_version_filter_invalid_target(api_generator):
    """Invalid filter target returns all models with a warning."""
    models = _make_models("0.8.5", "0.9.0")
    filtered = api_generator._apply_version_filter(models, "not-a-version")
    assert len(filtered) == 2


def test_apply_version_filter_none_returns_all(api_generator):
    """None filter is a no-op."""
    models = _make_models("0.8.4", "0.8.5")
    filtered = api_generator._apply_version_filter(models, None)
    assert filtered == models


def test_apply_version_filter_empty_returns_all(api_generator):
    """Empty string filter is a no-op."""
    models = _make_models("0.8.4", "0.8.5")
    filtered = api_generator._apply_version_filter(models, "")
    assert filtered == models


# -- Deduplication --


def test_dedup_keeps_highest_version(api_generator):
    """Dedup by image_name keeps the model with the highest version."""
    models = [
        {"image_name": "aim-foo", "version": "0.8.4", "model_name": "foo-old"},
        {"image_name": "aim-foo", "version": "0.9.0", "model_name": "foo-new"},
        {"image_name": "aim-bar", "version": "1.0.0", "model_name": "bar"},
    ]
    result = api_generator._deduplicate_models(models)

    assert len(result) == 2
    assert result[0]["version"] == "0.9.0"
    assert result[0]["model_name"] == "foo-new"
    assert result[1]["image_name"] == "aim-bar"


def test_dedup_keeps_first_when_no_version(api_generator):
    """Dedup keeps the first model when neither has a version."""
    models = [
        {"image_name": "aim-foo", "version": None, "model_name": "first"},
        {"image_name": "aim-foo", "version": None, "model_name": "second"},
    ]
    result = api_generator._deduplicate_models(models)

    assert len(result) == 1
    assert result[0]["model_name"] == "first"


def test_dedup_no_duplicates_is_noop(api_generator):
    """Dedup with all unique image_names returns all models."""
    models = [
        {"image_name": "aim-a", "version": "1.0.0", "model_name": "a"},
        {"image_name": "aim-b", "version": "2.0.0", "model_name": "b"},
        {"image_name": "aim-c", "version": "3.0.0", "model_name": "c"},
    ]
    result = api_generator._deduplicate_models(models)

    assert len(result) == 3


# -- Snake_case API field fallbacks --


def test_map_aim_to_model_snake_case_fields(api_generator):
    """API response with snake_case fields maps correctly."""
    aim_response = {
        "metadata": {"name": "aim-snake-model"},
        "spec": {"image": "registry.io/aim-snake-model:0.9.0"},
        "status": {
            "status": "Ready",
            "image_metadata": {
                "model": {
                    "canonical_name": "org/SnakeModel",
                    "hf_token_required": True,
                    "recommended_deployments": [{"gpu_count": 2}],
                },
            },
        },
    }

    model = api_generator._map_aim_to_model(aim_response)

    assert model["model_name"] == "org/SnakeModel"
    assert model["gpu_count"] == 2
    assert model["requires_hf_token"] is True


def test_map_aim_to_model_minimal_input(api_generator):
    """Minimal/empty input produces safe defaults without raising."""
    model = api_generator._map_aim_to_model({"metadata": {}, "spec": {}, "status": {}})

    assert model["model_name"] == ""
    assert model["image_name"] == "unknown"
    assert model["docker_image"] == ""
    assert model["gpu_count"] == 1
    assert model["requires_hf_token"] is False
    assert model["version"] is None


# -- Name filter error paths --


def test_name_filter_file_not_found():
    """FileNotFoundError is raised for non-existent name filter path."""
    with pytest.raises(FileNotFoundError, match="not found"):
        AimCatalogGenerator("/nonexistent/path/models.txt", "full")


# -- Dynamic test generation --


def test_generated_catalog_tests_keep_the_suite_timeout(api_generator):
    """Every runtime-generated test gets the catalog suite's 100-minute bound."""
    api_generator.models = [
        {
            "model_name": "org/TestModel",
            "image_name": "aim-test-model",
            "docker_image": "registry.example.com/org/aim-test-model:1.0.0",
            "gpu_count": 1,
            "requires_hf_token": False,
            "version": "1.0.0",
        }
    ]
    suite = RobotTestSuite(name="Aim Catalog")

    api_generator._generate_test_cases(suite)

    assert len(suite.tests) == 5
    assert {test.timeout for test in suite.tests} == {"100 minutes"}


def test_two_images_with_one_display_name_get_distinct_test_names_in_the_shared_suite(api_generator):
    """Robot results reject two same-named tests in one suite, so the report could not parse the catalog run."""
    model = {"model_name": "org/model", "gpu_count": 1, "requires_hf_token": False}
    api_generator.models = [
        {
            **model,
            "image_name": "aim-org-model",
            "docker_image": "registry.example.com/org/aim-org-model:1.0.0",
            "version": "1.0.0",
        },
        {
            **model,
            "image_name": "aim-org-model-v2",
            "docker_image": "registry.example.com/org/aim-org-model-v2:2.0.0",
            "version": "2.0.0",
        },
        {
            **model,
            "model_name": "org/other",
            "image_name": "aim-org-other",
            "docker_image": "registry.example.com/org/aim-org-other:1.0.0",
            "version": "1.0.0",
        },
    ]
    suite = RobotTestSuite(name="Aim Catalog")

    api_generator._generate_test_cases(suite)

    names = [test.name for test in suite.tests]
    assert len(names) == len(set(names)) == 15
    assert "Deploy org/model (aim-org-model)" in names and "Deploy org/model (aim-org-model-v2)" in names
    # A display name that is unique stays unqualified, so existing test names and expectations are unchanged.
    assert "Deploy org/other" in names


def test_two_versions_of_one_image_get_distinct_test_names_in_the_shared_suite(api_generator):
    """A version range keeps several versions of one image, so the image alone does not tell their tests apart."""
    model = {"model_name": "org/model", "image_name": "aim-org-model", "gpu_count": 1, "requires_hf_token": False}
    api_generator.models = [
        {**model, "docker_image": f"registry.example.com/org/aim-org-model:{v}", "version": v}
        for v in ("1.0.0", "2.0.0")
    ]
    suite = RobotTestSuite(name="Aim Catalog")

    api_generator._generate_test_cases(suite)

    names = [test.name for test in suite.tests]
    assert len(names) == len(set(names)) == 10
    assert "Deploy org/model (aim-org-model:1.0.0)" in names and "Deploy org/model (aim-org-model:2.0.0)" in names
    # The version alone tells these apart, so no image tag is added.
    assert not any(tag.startswith("image:") for test in suite.tests for tag in test.tags)


def test_one_image_version_under_two_orgs_gets_distinct_test_names_in_the_shared_suite(api_generator):
    """With a version range, the same image and version published under two orgs are two models with one name."""
    model = {
        "model_name": "org/model",
        "image_name": "aim-model",
        "gpu_count": 1,
        "requires_hf_token": False,
        "version": "1.0.0",
    }
    api_generator.models = [
        {**model, "docker_image": f"registry.example.com/{org}/aim-model:1.0.0"} for org in ("org-a", "org-b")
    ]
    suite = RobotTestSuite(name="Aim Catalog")

    api_generator._generate_test_cases(suite)

    names = [test.name for test in suite.tests]
    assert len(names) == len(set(names)) == 10
    assert "Deploy org/model (registry.example.com/org-a/aim-model:1.0.0)" in names
    assert "Deploy org/model (registry.example.com/org-b/aim-model:1.0.0)" in names
    tags = {tag for test in suite.tests for tag in test.tags if tag.startswith("image:")}
    assert tags == {
        "image:registry.example.com/org-a/aim-model:1.0.0",
        "image:registry.example.com/org-b/aim-model:1.0.0",
    }


def test_a_docker_hub_image_under_two_orgs_is_named_without_the_default_registry(api_generator):
    model = {
        "model_name": "org/model",
        "image_name": "aim-model",
        "gpu_count": 1,
        "requires_hf_token": False,
        "version": "1.0.0",
    }
    api_generator.models = [{**model, "docker_image": f"docker.io/{org}/aim-model:1.0.0"} for org in ("org-a", "org-b")]
    suite = RobotTestSuite(name="Aim Catalog")

    api_generator._generate_test_cases(suite)

    names = [test.name for test in suite.tests]
    assert "Deploy org/model (org-a/aim-model:1.0.0)" in names and "Deploy org/model (org-b/aim-model:1.0.0)" in names
    assert not any("docker.io" in name for name in names)
    tags = {tag for test in suite.tests for tag in test.tags if tag.startswith("image:")}
    assert tags == {"image:org-a/aim-model:1.0.0", "image:org-b/aim-model:1.0.0"}


def _catalog_model(model_name, image, version):
    return {
        "model_name": model_name,
        "image_name": image.rsplit("/", 1)[-1].split("@")[0].split(":")[0],
        "docker_image": image,
        "gpu_count": 1,
        "requires_hf_token": False,
        "version": version,
    }


def _deploy_names(api_generator, *models):
    api_generator.models = list(models)
    suite = RobotTestSuite(name="Aim Catalog")
    api_generator._generate_test_cases(suite)
    names = [test.name for test in suite.tests]
    assert len(names) == len(set(names))
    return {name for name in names if name.startswith("Deploy ")}, suite


def test_models_sharing_an_image_but_not_a_display_name_keep_their_usual_test_names(api_generator):
    deploys, suite = _deploy_names(
        api_generator,
        _catalog_model("org/a", "registry.example.com/org-a/aim-model:1.0.0", "1.0.0"),
        _catalog_model("org/b", "registry.example.com/org-b/aim-model:1.0.0", "1.0.0"),
        _catalog_model("org/c", "registry.example.com/org-c/aim-model:2.0.0", "2.0.0"),
    )
    assert deploys == {"Deploy org/a", "Deploy org/b", "Deploy org/c"}
    # org/a and org/b share an image and version, so results tell them apart only by the image tag.
    tags = {tag for test in suite.tests for tag in test.tags if tag.startswith("image:")}
    assert tags == {
        "image:registry.example.com/org-a/aim-model:1.0.0",
        "image:registry.example.com/org-b/aim-model:1.0.0",
    }
    tagged = {test.name for test in suite.tests if any(tag.startswith("image:") for tag in test.tags)}
    assert not any("org/c" in name for name in tagged)


def test_every_qualifier_in_one_suite_names_each_model_once(api_generator):
    deploys, suite = _deploy_names(
        api_generator,
        _catalog_model("org/unique", "registry.example.com/org/aim-unique:1.0.0", "1.0.0"),
        _catalog_model("org/two", "registry.example.com/org/aim-two-a:1.0.0", "1.0.0"),
        _catalog_model("org/two", "registry.example.com/org/aim-two-b:1.0.0", "1.0.0"),
        _catalog_model("org/ver", "registry.example.com/org/aim-ver:1.0.0", "1.0.0"),
        _catalog_model("org/ver", "registry.example.com/org/aim-ver:2.0.0", "2.0.0"),
        _catalog_model("org/org", "registry.example.com/org-a/aim-org:1.0.0", "1.0.0"),
        _catalog_model("org/org", "registry.example.com/org-b/aim-org:1.0.0", "1.0.0"),
    )
    assert deploys == {
        "Deploy org/unique",
        "Deploy org/two (aim-two-a)",
        "Deploy org/two (aim-two-b)",
        "Deploy org/ver (aim-ver:1.0.0)",
        "Deploy org/ver (aim-ver:2.0.0)",
        "Deploy org/org (registry.example.com/org-a/aim-org:1.0.0)",
        "Deploy org/org (registry.example.com/org-b/aim-org:1.0.0)",
    }
    tags = {tag for test in suite.tests for tag in test.tags if tag.startswith("image:")}
    assert tags == {"image:registry.example.com/org-a/aim-org:1.0.0", "image:registry.example.com/org-b/aim-org:1.0.0"}


def test_models_sharing_an_image_and_version_under_two_orgs_keep_a_matrix_row_each(api_generator, tmp_path):
    """From generated tests through Robot's result file to the nightly report table, for two different display names."""

    _, suite = _deploy_names(
        api_generator,
        _catalog_model("org/a", "registry.example.com/org-a/aim-model:1.0.0", "1.0.0"),
        _catalog_model("org/b", "registry.example.com/org-b/aim-model:1.0.0", "1.0.0"),
    )
    tests = "".join(
        f'<test name="{test.name}"><status status="PASS" elapsed="1.0"/>'
        + "".join(f"<tag>{tag}</tag>" for tag in test.tags)
        + "</test>"
        for test in suite.tests
    )
    output = tmp_path / "aim-catalog-e2e-test-results-gpu" / "output.xml"
    output.parent.mkdir()
    output.write_text(f'<robot><suite name="Aim Catalog">{tests}</suite></robot>')
    settled = {f"aim-catalog: {key}": status for key, status in nightly_report.parse_output(output).items()}
    cluster = nightly_report.ClusterReport("gpu", nightly_report.RAN, tests=settled)

    rows = nightly_support_matrix._catalog_models(tmp_path, cluster)

    assert len(settled) == 10
    assert sorted(rows) == ["org/a", "org/b"]
    assert all(rows[name]["Deploy"].startswith("PASS") for name in rows)


def test_versionless_digest_images_with_different_display_names_keep_a_matrix_row_each(api_generator, tmp_path):
    """Two display names on distinct digests of one image, no version: only the image tag keeps their rows apart."""
    digests = [f"registry.example.com/org-{o}/aim-model@sha256:" + o * 64 for o in ("a", "b")]
    _, suite = _deploy_names(
        api_generator, _catalog_model("org/a", digests[0], None), _catalog_model("org/b", digests[1], None)
    )
    assert {tag for test in suite.tests for tag in test.tags if tag.startswith("image:")} == {
        f"image:{d}" for d in digests
    }
    tests = "".join(
        f'<test name="{test.name}"><status status="{"FAIL" if "org/b" in test.name else "PASS"}" elapsed="1.0"/>'
        + "".join(f"<tag>{tag}</tag>" for tag in test.tags)
        + "</test>"
        for test in suite.tests
    )
    output = tmp_path / "aim-catalog-e2e-test-results-gpu" / "output.xml"
    output.parent.mkdir()
    output.write_text(f'<robot><suite name="Aim Catalog">{tests}</suite></robot>')
    settled = {f"aim-catalog: {key}": status for key, status in nightly_report.parse_output(output).items()}
    cluster = nightly_report.ClusterReport("gpu", nightly_report.RAN, tests=settled)

    rows = nightly_support_matrix._catalog_models(tmp_path, cluster)

    assert sorted(rows) == ["org/a", "org/b"]
    assert rows["org/a"]["Deploy"].startswith("PASS") and rows["org/b"]["Deploy"].startswith("FAIL")


def test_records_with_one_image_reference_are_tested_once_and_keep_one_matrix_row(api_generator, tmp_path):
    """The deploy test deploys by image reference, so two records with one reference are one model, tested once."""
    deploys, suite = _deploy_names(
        api_generator,
        _catalog_model("org/a", "registry.example.com/org/aim-model:1.0.0", "1.0.0"),
        _catalog_model("org/a-copy", "docker.io/registry.example.com/org/aim-model:1.0.0", "1.0.0"),
    )
    assert deploys == {"Deploy org/a"}
    assert not any(tag.startswith("image:") for test in suite.tests for tag in test.tags)
    tests = "".join(
        f'<test name="{test.name}"><status status="PASS" elapsed="1.0"/>'
        + "".join(f"<tag>{tag}</tag>" for tag in test.tags)
        + "</test>"
        for test in suite.tests
    )
    output = tmp_path / "aim-catalog-e2e-test-results-gpu" / "output.xml"
    output.parent.mkdir()
    output.write_text(f'<robot><suite name="Aim Catalog">{tests}</suite></robot>')
    settled = {f"aim-catalog: {key}": status for key, status in nightly_report.parse_output(output).items()}
    rows = nightly_support_matrix._catalog_models(
        tmp_path, nightly_report.ClusterReport("gpu", nightly_report.RAN, tests=settled)
    )
    # Every settled test lands in the one row: nothing is merged away silently.
    assert len(settled) == 5 and list(rows) == ["org/a"]


def test_a_duplicate_image_reference_is_reported_once_by_reference(api_generator, monkeypatch):
    """Dropping a duplicate record must stay visible: the run log names the shared reference and both records."""
    warnings = []
    monkeypatch.setattr(sys.modules["AimCatalogGenerator"].logger, "warn", warnings.append)
    ref = "registry.example.com/org/aim-model:1.0.0"
    deploys, _ = _deploy_names(
        api_generator,
        _catalog_model("org/a", ref, "1.0.0"),
        _catalog_model("org/a-copy", f"docker.io/{ref}", "1.0.0"),
        _catalog_model("org/other", "registry.example.com/org/other-model:1.0.0", "1.0.0"),
    )
    assert deploys == {"Deploy org/a", "Deploy org/other"}
    assert len(warnings) == 1
    assert ref in warnings[0] and "'org/a'" in warnings[0] and "'org/a-copy'" in warnings[0]


def test_an_image_without_a_version_tag_beside_a_tagged_copy_is_named_by_its_reference(api_generator):
    """An unparsable version filter keeps every model, so a digest reference can share an image with a tagged one."""
    digest = "registry.example.com/org/aim-model@sha256:" + "a" * 64
    deploys, suite = _deploy_names(
        api_generator,
        _catalog_model("org/model", "registry.example.com/org/aim-model:1.0.0", "1.0.0"),
        _catalog_model("org/model", digest, None),
    )
    assert deploys == {"Deploy org/model (aim-model:1.0.0)", f"Deploy org/model ({digest})"}
    assert {tag for test in suite.tests for tag in test.tags if tag.startswith("image:")} == {f"image:{digest}"}


def test_a_model_with_a_unique_name_keeps_its_usual_test_names_and_tags(api_generator):
    model = {
        "model_name": "org/model",
        "image_name": "aim-model",
        "gpu_count": 1,
        "requires_hf_token": False,
        "version": "1.0.0",
    }
    api_generator.models = [{**model, "docker_image": "registry.example.com/org-a/aim-model:1.0.0"}]
    suite = RobotTestSuite(name="Aim Catalog")

    api_generator._generate_test_cases(suite)

    assert "Deploy org/model" in [test.name for test in suite.tests]
    assert not any(tag.startswith("image:") for test in suite.tests for tag in test.tags)


# -- start_suite EXCLUDE_TAGS short-circuit --


class _MockSuiteData:
    """Minimal running.TestSuite stand-in for start_suite."""

    def __init__(self, name, variables):
        self.name = name
        self.parent = None
        self.tests = []

        class _Resource:
            pass

        self._resource = _Resource()
        self._resource.variables = [_MockVariable(f"${{{k}}}", v) for k, v in variables.items()]

    @property
    def resource(self):
        return self._resource


def test_start_suite_short_circuits_when_aim_catalog_excluded(api_generator, monkeypatch):
    """EXCLUDE_TAGS:aim-catalog removes every static test without API discovery.

    Opting out must not call the API (which would raise 'no Ready AIMs' on clusters
    without them), and must leave the suite genuinely empty — the placeholder has to
    go too, or an excluded catalog reports a passing test it never ran.
    """

    def _boom(*args, **kwargs):
        raise AssertionError("_load_models_from_api must not be called when aim-catalog is excluded")

    monkeypatch.setattr(api_generator, "_load_models_from_api", _boom)
    monkeypatch.setattr(
        api_generator,
        "_get_variable",
        lambda _suite, name: "aim-catalog" if name == "EXCLUDE_TAGS" else None,
    )
    suite = RobotTestSuite.from_file_system(Path(__file__).parent / "aim_catalog.robot")

    api_generator.start_suite(suite, None)

    assert len(suite.tests) == 0
    assert api_generator.models == []


def test_every_static_test_carries_the_aim_catalog_tag():
    """`--exclude aim-catalog` can only prune the suite if no static test escapes the tag.

    This is a contract, not an implementation detail, and nothing else guards it. RF
    prunes a suite at build time only when *every* test in it is excluded, so a single
    static test missing `aim-catalog` silently turns the exclusion into a no-op — the
    listener fires and runs a full GPU catalog against the cluster instead of skipping
    it. Asserting over all static tests (rather than just the placeholder) is what makes
    this catch a newly added test that forgets the tag.

    The `EXCLUDE_TAGS` path has an equivalent guard in tooling/test_e2e_workflow_modes.py.
    """
    suite = RobotTestSuite.from_file_system(Path(__file__).parent / "aim_catalog.robot")

    assert suite.tests, "aim_catalog.robot must ship at least one static test"
    untagged = [test.name for test in suite.tests if "aim-catalog" not in [str(tag) for tag in test.tags]]
    assert not untagged, f"static tests missing the aim-catalog tag: {untagged}"


def test_placeholder_keeps_its_control_tag():
    """`DYNAMIC_TEST_PLACEHOLDER` keeps RF from pruning the suite as empty before the
    listener runs, and is how `_remove_tests_with_tag` finds the test to drop."""
    suite = RobotTestSuite.from_file_system(Path(__file__).parent / "aim_catalog.robot")

    placeholders = [t for t in suite.tests if "DYNAMIC_TEST_PLACEHOLDER" in [str(tag) for tag in t.tags]]
    assert len(placeholders) == 1, f"expected exactly one placeholder test, found {len(placeholders)}"


def test_start_suite_non_catalog_suite_is_noop(api_generator, monkeypatch):
    """For a non-catalog suite the listener does nothing (and never calls the API)."""

    def _boom(*args, **kwargs):
        raise AssertionError("_load_models_from_api must not be called for a non-catalog suite")

    monkeypatch.setattr(api_generator, "_load_models_from_api", _boom)

    data = _MockSuiteData("Some Other Suite", {})
    api_generator.start_suite(data, None)

    assert data.tests == []


class _FakeResponse:
    def __init__(self, body):
        self._body = body
        self.text = ""

    def raise_for_status(self):
        return None

    def json(self):
        return self._body


def _aim(image_name, gpu_count):
    return {
        "resource_name": image_name,
        "image_reference": f"registry.example.com/{image_name}:1.0.0",
        "status_value": "Ready",
        "status": {
            "imageMetadata": {
                "model": {
                    "canonicalName": f"example/{image_name}",
                    "recommendedDeployments": [{"gpuCount": gpu_count}],
                }
            }
        },
    }


def test_default_selection_matches_the_nightly_health_gate(api_generator, monkeypatch):
    """A model with no supported profile is left out of the catalog exactly as the health gate leaves it out."""
    no_profile = [{"type": "ManagedProfilesReady", "status": "False", "reason": "NoSupportedProfiles"}]
    names = ["aim-runnable-placeholder", "aim-impossible-placeholder", "aim-other-placeholder"]
    api_records = [_aim(name, 1) for name in names]
    api_records[1]["status"]["conditions"] = no_profile
    cluster = {
        "items": [
            {
                "metadata": {"name": r["resource_name"]},
                "spec": {"image": r["image_reference"]},
                "status": {**r["status"], "status": "Ready"},
            }
            for r in api_records
        ]
    }
    monkeypatch.setattr(api_generator, "_fetch_ready_aim_records", lambda: api_records)

    catalog = sorted(m["model_name"] for m in api_generator._load_models_from_api())
    gated = sorted(f"example/{name}" for name in gate.resolve(cluster, "", ""))

    assert catalog == gated == ["example/aim-other-placeholder", "example/aim-runnable-placeholder"]


def test_org_qualified_image_ref_pins_one_of_two_orgs_publishing_the_same_image(api_generator, monkeypatch):
    """The same image name and tag under two orgs resolves to exactly the org the ref names."""
    records = []
    for org in ("org-a-placeholder", "org-b-placeholder"):
        record = _aim("aim-shared-placeholder", 1)
        record["resource_name"] = f"{org}-aim-shared"
        record["image_reference"] = f"{org}/aim-shared-placeholder:2.0.0"
        records.append(record)
    monkeypatch.setattr(api_generator, "_fetch_ready_aim_records", lambda: records)

    picked = api_generator._load_models_from_api(
        name_filter=["docker.io/org-a-placeholder/aim-shared-placeholder:2.0.0"]
    )

    assert [m["docker_image"] for m in picked] == ["org-a-placeholder/aim-shared-placeholder:2.0.0"]


def test_api_discovery_fetches_all_ready_pages(api_generator, monkeypatch):
    """A selected AIM remains discoverable when it appears after the first API page."""
    page_one = [_aim(f"aim-placeholder-{index}", 8) for index in range(100)]
    selected = _aim("aim-selected-placeholder", 1)
    calls = []

    def _get(_url, **kwargs):
        calls.append(kwargs["params"])
        if kwargs["params"]["page"] == 1:
            return _FakeResponse({"data": page_one, "pagination": {"page": 1, "pageSize": 100, "total": 101}})
        return _FakeResponse({"data": [selected], "pagination": {"page": 2, "pageSize": 100, "total": 101}})

    monkeypatch.setattr("requests.get", _get)
    monkeypatch.setattr(api_generator, "_resolve_api_url", lambda: "https://api.example.test")
    monkeypatch.setattr(api_generator, "_get_auth_token", lambda: None)

    models = api_generator._load_models_from_api()

    assert [call["page"] for call in calls] == [1, 2]
    assert all(call["pageSize"] == 100 and call["statusFilter"] == "Ready" for call in calls)
    assert any(model["image_name"] == "aim-selected-placeholder" for model in models)


def test_selected_model_runs_authored_robot_lifecycle(api_generator, monkeypatch):
    """The selector keeps the executable BDD lifecycle and skips generated tests."""
    suite_path = Path(__file__).parent / "aim_catalog.robot"
    suite = RobotTestSuite.from_file_system(suite_path)

    def _boom(*_args, **_kwargs):
        raise AssertionError("selected-AIM scenario must resolve its model through Robot keywords")

    monkeypatch.setattr(api_generator, "_load_models_from_api", _boom)
    monkeypatch.setattr(
        api_generator,
        "resolve_ready_aim",
        lambda _name: {
            "image_name": "aim-selected-placeholder",
            "docker_image": "registry.example.com/aim-selected-placeholder:1.0.0",
            "gpu_count": 1,
            "requires_hf_token": False,
        },
    )
    monkeypatch.setattr(
        api_generator,
        "_get_variable",
        lambda _suite, name: {
            "EXCLUDE_TAGS": None,
            "AIM_CATALOG_MODEL": "aim-selected-placeholder",
        }.get(name),
    )

    api_generator.start_suite(suite, None)

    assert [test.name for test in suite.tests] == ["One selected Ready AIM completes its lifecycle"]
    assert [keyword.name for keyword in suite.tests[0].body] == [
        "Given a selected Ready AIM from the catalog",
        "When the selected AIM is deployed",
        "Then the selected AIM should reach Running state",
        "And the selected AIM should serve inference",
        "And the selected AIM should be removed when undeployed",
    ]


def test_selected_listener_publishes_exact_resolved_state(api_generator, monkeypatch):
    """The selected lifecycle reuses the listener's exact resolved AIM state."""
    suite = RobotTestSuite.from_file_system(Path(__file__).parent / "aim_catalog.robot")
    selected = {
        "aim": _aim("aim-selected-placeholder", 4),
        "image_name": "aim-selected-placeholder",
        "docker_image": "registry.example.com/aim-selected-placeholder:2.0.0",
        "gpu_count": 4,
        "requires_hf_token": True,
    }
    published = {}

    class _BuiltIn:
        def set_suite_variable(self, name, value):
            published[name] = value

    monkeypatch.setattr(api_generator, "resolve_ready_aim", lambda _name: selected)
    monkeypatch.setattr(
        api_generator,
        "_get_variable",
        lambda _suite, name: {
            "EXCLUDE_TAGS": None,
            "AIM_CATALOG_MODEL": "aim-selected-placeholder",
            "INCLUDE_TAGS": None,
        }.get(name),
    )
    monkeypatch.setattr("robot.libraries.BuiltIn.BuiltIn", _BuiltIn)

    api_generator.start_suite(suite, None)

    assert published == {
        "${SELECTED_AIM_RECORD}": selected["aim"],
        "${SELECTED_AIM_IMAGE}": selected["docker_image"],
        "${SELECTED_AIM_HF}": True,
        "${MAX_GPU_COUNT}": 4,
    }


@pytest.mark.parametrize(
    ("include_tags", "exclude_tags", "expected_count"),
    [
        ("smoke", None, 1),
        ("model:aim-selected-placeholder", None, 1),
        ("gpus:4", None, 1),
        ("version:2.0.0", None, 1),
        ("requires-hf-token", None, 1),
        ("metrics", None, 0),
        ("model:another-aim", None, 0),
        (None, "lifecycle", 0),
        (None, "requires-hf-token", 0),
    ],
)
def test_selected_model_applies_variable_tag_filters(
    api_generator, monkeypatch, include_tags, exclude_tags, expected_count
):
    """Selected-model runs honor static and model-derived tag filters."""
    suite_path = Path(__file__).parent / "aim_catalog.robot"
    suite = RobotTestSuite.from_file_system(suite_path)
    monkeypatch.setattr(
        api_generator,
        "resolve_ready_aim",
        lambda _name: {
            "image_name": "aim-selected-placeholder",
            "docker_image": "registry.example.com/aim-selected-placeholder:2.0.0",
            "gpu_count": 4,
            "requires_hf_token": True,
        },
    )
    monkeypatch.setattr(
        api_generator,
        "_get_variable",
        lambda _suite, name: {
            "EXCLUDE_TAGS": exclude_tags,
            "AIM_CATALOG_MODEL": "aim-selected-placeholder",
            "INCLUDE_TAGS": include_tags,
        }.get(name),
    )

    api_generator.start_suite(suite, None)

    assert len(suite.tests) == expected_count
    if expected_count:
        assert {
            "model:aim-selected-placeholder",
            "gpus:4",
            "requires-gpu-count:4",
            "requires-gpu-unallocated:4",
            "version:2.0.0",
            "requires-hf-token",
        }.issubset(set(suite.tests[0].tags))


def test_empty_selector_preserves_generated_full_catalog(api_generator, monkeypatch):
    """Without a selector, the authored opt-in scenario is replaced by catalog tests."""
    suite_path = Path(__file__).parent / "aim_catalog.robot"
    suite = RobotTestSuite.from_file_system(suite_path)
    model = api_generator._map_aim_to_model(_aim("aim-catalog-placeholder", 2))

    monkeypatch.setattr(api_generator, "_load_models_from_api", lambda **_kwargs: [model])
    monkeypatch.setattr(
        api_generator,
        "_get_variable",
        lambda _suite, name: {
            "EXCLUDE_TAGS": None,
            "AIM_CATALOG_MODEL": None,
            "AIM_CATALOG_FILTER": None,
            "TEST_MODE": "quick",
            "INCLUDE_TAGS": None,
        }.get(name),
    )

    api_generator.start_suite(suite, None)

    assert [test.name for test in suite.tests] == [
        "Deploy example/aim-catalog-placeholder",
        "Verify example/aim-catalog-placeholder reaches Running state",
        "Undeploy example/aim-catalog-placeholder",
    ]
    assert all("SELECTED_AIM_LIFECYCLE" not in test.tags for test in suite.tests)


def test_resolve_ready_aim_returns_the_record_of_the_org_the_ref_names(api_generator, monkeypatch):
    """Two orgs publishing the same name and version resolve to the org named, whichever lists first."""
    records = []
    for org in ("org-a-placeholder", "org-b-placeholder"):
        record = _aim("aim-shared-placeholder", 1)
        record["resource_name"] = f"{org}-aim-shared"
        record["image_reference"] = f"{org}/aim-shared-placeholder:2.0.0"
        records.append(record)
    monkeypatch.setattr(api_generator, "_fetch_ready_aim_records", lambda: records)

    for org in ("org-a-placeholder", "org-b-placeholder"):
        result = api_generator.resolve_ready_aim(f"{org}/aim-shared-placeholder:2.0.0")
        assert result["docker_image"] == f"{org}/aim-shared-placeholder:2.0.0"
        assert result["aim"]["resource_name"] == f"{org}-aim-shared"


def test_resolve_ready_aim_falls_back_to_basename_and_version_for_another_registry_spelling(api_generator, monkeypatch):
    """A selector without the stored registry prefix still resolves, as it did before org pinning."""
    record = _aim("aim-foo-placeholder", 1)
    record["image_reference"] = "registry.example.com/org-a-placeholder/aim-foo-placeholder:0.11.0"
    monkeypatch.setattr(api_generator, "_fetch_ready_aim_records", lambda: [record])

    result = api_generator.resolve_ready_aim("org-a-placeholder/aim-foo-placeholder:0.11.0")

    assert result["aim"] is record


def test_filter_naming_two_orgs_of_one_image_warns_about_the_skipped_one(api_generator, monkeypatch):
    """The catalog keeps one model per image name, so the second org is reported rather than dropped silently."""
    records = []
    for org in ("org-a-placeholder", "org-b-placeholder"):
        record = _aim("aim-shared-placeholder", 1)
        record["resource_name"] = f"{org}-aim-shared"
        record["image_reference"] = f"{org}/aim-shared-placeholder:2.0.0"
        records.append(record)
    monkeypatch.setattr(api_generator, "_fetch_ready_aim_records", lambda: records)
    warnings = []
    monkeypatch.setattr(sys.modules[AimCatalogGenerator.__module__].logger, "warn", warnings.append)

    picked = api_generator._load_models_from_api(
        name_filter=[
            "org-a-placeholder/aim-shared-placeholder:2.0.0",
            "org-b-placeholder/aim-shared-placeholder:2.0.0",
        ]
    )

    assert len(picked) == 1
    assert any("org-b-placeholder/aim-shared-placeholder:2.0.0" in w for w in warnings)


def test_resolve_ready_aim_bare_name_still_picks_the_highest_version_over_an_untagged_record(
    api_generator, monkeypatch
):
    """A bare basename keeps the highest-Ready-version rule instead of narrowing to an exact-ref match."""
    untagged = _aim("aim-example-placeholder", 1)
    untagged["image_reference"] = "aim-example-placeholder"
    versioned = _aim("aim-example-placeholder", 1)
    versioned["resource_name"] = "versioned-aim-example"
    versioned["image_reference"] = "org-placeholder/aim-example-placeholder:2.0.0"
    monkeypatch.setattr(api_generator, "_fetch_ready_aim_records", lambda: [untagged, versioned])

    result = api_generator.resolve_ready_aim("aim-example-placeholder")

    assert result["aim"] is versioned


def test_resolve_ready_aim_pages_to_exact_selected_basename(api_generator, monkeypatch):
    """Resolution reaches page two, ignores prefix collisions, and stops at total."""
    page_one = [_aim(f"aim-placeholder-{index}", 1) for index in range(99)]
    page_one.append(_aim("aim-selected-placeholder-large", 8))
    selected = _aim("aim-selected-placeholder", 2)
    calls = []

    def _get(_url, **kwargs):
        calls.append(kwargs["params"])
        if kwargs["params"]["page"] == 1:
            return _FakeResponse({"data": page_one, "pagination": {"page": 1, "pageSize": 100, "total": 101}})
        return _FakeResponse({"data": [selected], "pagination": {"page": 2, "pageSize": 100, "total": 101}})

    monkeypatch.setattr("requests.get", _get)
    monkeypatch.setattr(api_generator, "_resolve_api_url", lambda: "https://api.example.test")
    monkeypatch.setattr(api_generator, "_get_auth_token", lambda: None)

    result = api_generator.resolve_ready_aim("registry.example.com/aim-selected-placeholder:1.0.0")

    assert result["aim"] is selected
    assert result["image_name"] == "aim-selected-placeholder"
    assert result["docker_image"] == "registry.example.com/aim-selected-placeholder:1.0.0"
    assert result["gpu_count"] == 2
    assert [call["page"] for call in calls] == [1, 2]


@pytest.mark.parametrize(
    ("deployments", "expected"),
    [
        ([{"num_gpus": 4}], 4),
        ([{"gpus": 8}], 8),
        (["invalid", {"gpuCount": "bad"}, {"gpu_count": 0}], 1),
    ],
)
def test_resolve_ready_aim_reuses_robust_gpu_mapping(api_generator, monkeypatch, deployments, expected):
    """Selected lifecycle metadata uses the generator's established GPU parser."""
    aim = _aim("aim-selected-placeholder", 1)
    aim["status"]["imageMetadata"]["model"]["recommendedDeployments"] = deployments
    monkeypatch.setattr(api_generator, "_fetch_ready_aim_records", lambda: [aim])

    assert api_generator.resolve_ready_aim("aim-selected-placeholder")["gpu_count"] == expected


def test_resolve_ready_aim_bare_name_takes_highest_version(api_generator, monkeypatch):
    """A bare selector follows the catalog's highest-version rule, as discovery does."""
    first = _aim("aim-selected-placeholder", 1)
    second = _aim("aim-selected-placeholder", 1)
    second["image_reference"] = "registry.example.com/aim-selected-placeholder:2.0.0"
    monkeypatch.setattr(api_generator, "_fetch_ready_aim_records", lambda: [first, second])

    result = api_generator.resolve_ready_aim("aim-selected-placeholder")

    assert result["aim"] is second
    assert result["docker_image"] == "registry.example.com/aim-selected-placeholder:2.0.0"


def test_resolve_ready_aim_pinned_version_selects_that_version(api_generator, monkeypatch):
    """A tag-pinned selector resolves to exactly that version, never a newer one."""
    first = _aim("aim-selected-placeholder", 1)
    second = _aim("aim-selected-placeholder", 1)
    second["image_reference"] = "registry.example.com/aim-selected-placeholder:2.0.0"
    monkeypatch.setattr(api_generator, "_fetch_ready_aim_records", lambda: [first, second])

    result = api_generator.resolve_ready_aim("registry.example.com/aim-selected-placeholder:1.0.0")

    assert result["aim"] is first
    assert result["docker_image"] == "registry.example.com/aim-selected-placeholder:1.0.0"


def test_resolve_ready_aim_pinned_missing_version_is_rejected(api_generator, monkeypatch):
    """A pinned version that is not Ready fails instead of falling back to another."""
    monkeypatch.setattr(api_generator, "_fetch_ready_aim_records", lambda: [_aim("aim-selected-placeholder", 1)])

    with pytest.raises(RuntimeError, match="not Ready or does not exist"):
        api_generator.resolve_ready_aim("registry.example.com/aim-selected-placeholder:9.9.9")


# -- Fail-on-empty / fail-on-error discovery (false-green guard) --
#
# Robot Framework's Listener v3 swallows exceptions raised in start_suite (they
# become non-fatal listener errors), so the passing placeholder test alone made an
# empty or failed discovery exit 0. The listener must instead emit a real failing
# test so the suite -- and the job -- fails.


def _catalog_suite():
    """The real catalog suite, carrying its placeholder exactly as shipped."""
    return RobotTestSuite.from_file_system(Path(__file__).parent / "aim_catalog.robot")


def _guard_failure_message(suite):
    """The message of the single emitted guard test, or None when none was emitted."""
    guards = [test for test in suite.tests if test.name == "AIM catalog discovery"]
    if not guards:
        return None
    assert len(suite.tests) == 1, f"guard must be the suite's only test, got {[t.name for t in suite.tests]}"
    body = list(guards[0].body)
    assert [kw.name for kw in body] == ["Fail"]
    return body[0].args[0]


def test_start_suite_fails_when_discovery_is_empty(api_generator, monkeypatch):
    """Empty discovery replaces the placeholder with a single failing test."""
    monkeypatch.setattr(api_generator, "_load_models_from_api", lambda name_filter=None: [])
    suite = _catalog_suite()

    api_generator.start_suite(suite, None)

    assert "0 Ready AIMs" in _guard_failure_message(suite)


def _filter_generator(tmp_path, monkeypatch, entries, ready, all_records=None):
    name_file = tmp_path / "models.txt"
    name_file.write_text("\n".join(entries) + "\n")
    generator = AimCatalogGenerator(str(name_file), "full")

    def _get(_url, **kwargs):
        records = ready if kwargs["params"].get("statusFilter") == "Ready" else (all_records or ready)
        return _FakeResponse({"data": records})

    monkeypatch.setattr("requests.get", _get)
    monkeypatch.setattr(generator, "_resolve_api_url", lambda: "https://api.example.test")
    monkeypatch.setattr(generator, "_get_auth_token", lambda: None)
    return generator


def test_start_suite_names_the_filter_and_reasons_when_it_removes_every_ready_aim(tmp_path, monkeypatch):
    """Ready AIMs exist but the smoke models are NotAvailable: name them with their condition reason."""
    ready = [_aim(f"aim-placeholder-{index}", 1) for index in range(8)]
    unavailable = _aim("aim-smoke-placeholder", 1)
    unavailable["status_value"] = "NotAvailable"
    unavailable["status"]["conditions"] = [
        {"type": "ManagedProfilesReady", "status": "False", "reason": "NoSupportedProfiles"},
        {"type": "Ready", "status": "True", "reason": "Fine"},
    ]
    generator = _filter_generator(
        tmp_path,
        monkeypatch,
        ["example/aim-smoke-placeholder", "example/absent-placeholder"],
        ready,
        ready + [unavailable],
    )
    suite = _catalog_suite()

    generator.start_suite(suite, None)

    message = _guard_failure_message(suite)
    assert "matched none of the 8 Ready AIMs" in message
    assert "example/aim-smoke-placeholder (NoSupportedProfiles)" in message
    assert "example/absent-placeholder (no status reason available)" in message
    assert "0 Ready AIMs" not in message


def test_start_suite_blames_aim_version_when_a_ready_match_is_version_filtered(tmp_path, monkeypatch):
    """A Ready model removed by AIM_VERSION is not reported as not Ready on the cluster."""
    ready = [_aim("aim-smoke-placeholder", 1)]
    generator = _filter_generator(tmp_path, monkeypatch, ["example/aim-smoke-placeholder"], ready)
    monkeypatch.setattr(generator, "_get_version_filter", lambda: ">=9.0.0")
    suite = _catalog_suite()

    generator.start_suite(suite, None)

    message = _guard_failure_message(suite)
    assert "Ready but removed by AIM_VERSION >=9.0.0: example/aim-smoke-placeholder" in message
    assert "not Ready on this cluster" not in message


def test_start_suite_blames_dedup_when_a_ready_match_is_superseded_without_version_filter(tmp_path, monkeypatch):
    """A Ready model superseded by a newer version under default dedup does not blame AIM_VERSION None."""
    older = _aim("aim-shared-placeholder", 1)
    older["image_reference"] = "registry.example.com/aim-shared-placeholder:1.0.0"
    older["status"]["imageMetadata"]["model"]["canonicalName"] = "example/aim-older-placeholder"
    newer = _aim("aim-shared-placeholder", 1)
    newer["image_reference"] = "registry.example.com/aim-shared-placeholder:2.0.0"
    newer["status"]["imageMetadata"]["model"]["canonicalName"] = "example/aim-newer-placeholder"
    generator = _filter_generator(tmp_path, monkeypatch, ["example/aim-older-placeholder"], [older, newer])
    suite = _catalog_suite()

    generator.start_suite(suite, None)

    message = _guard_failure_message(suite)
    assert "Ready but superseded by default catalog deduplication: example/aim-older-placeholder" in message
    assert "AIM_VERSION" not in message


def test_unavailable_reason_prefers_exact_image_ref_and_reads_nested_status(tmp_path, monkeypatch):
    """Exact org-qualified image ref beats basename/version fallback, and nested status.status is preserved."""
    ready = [_aim("aim-other-placeholder", 1)]
    other_org = _aim("aim-shared-placeholder", 1)
    other_org["image_reference"] = "org-b-placeholder/aim-shared-placeholder:1.0.0"
    other_org["status_value"] = "NotAvailable"
    other_org["status"]["conditions"] = [
        {"type": "ManagedProfilesReady", "status": "False", "reason": "WrongOrgReason"},
    ]
    exact_org = _aim("aim-shared-placeholder", 1)
    exact_org["image_reference"] = "org-a-placeholder/aim-shared-placeholder:1.0.0"
    exact_org.pop("status_value")
    exact_org["status"]["status"] = "NotAvailable"
    exact_org["status"]["conditions"] = []

    generator = _filter_generator(
        tmp_path,
        monkeypatch,
        ["org-a-placeholder/aim-shared-placeholder:1.0.0"],
        ready,
        ready + [other_org, exact_org],
    )
    suite = _catalog_suite()

    generator.start_suite(suite, None)

    message = _guard_failure_message(suite)
    assert "org-a-placeholder/aim-shared-placeholder:1.0.0 (NotAvailable)" in message
    assert "WrongOrgReason" not in message


def test_fail_discovery_escapes_robot_variable_markers_in_filter_and_reason(tmp_path, monkeypatch):
    """Robot variable markers (${...}, %{...}) in filter entries or reasons are escaped before Fail."""
    ready = [_aim("aim-other-placeholder", 1)]
    unavailable = _aim("aim-var-placeholder", 1)
    unavailable["status_value"] = "NotAvailable"
    unavailable["status"]["imageMetadata"]["model"]["canonicalName"] = "example/${x}"
    unavailable["status"]["conditions"] = [
        {"type": "ManagedProfilesReady", "status": "False", "reason": "Bad%{HOME}"},
    ]
    generator = _filter_generator(tmp_path, monkeypatch, ["example/${x}"], ready, ready + [unavailable])
    suite = _catalog_suite()

    generator.start_suite(suite, None)

    raw_arg = _guard_failure_message(suite)
    assert r"example/\${x}" in raw_arg
    assert r"Bad\%{HOME}" in raw_arg

    suite.setup = None
    suite.teardown = None
    with open(os.devnull, "w", encoding="utf-8") as devnull:
        result = suite.run(output=None, log=None, report=None, stdout=devnull, stderr=devnull)
    test_result = result.suite.tests[0]
    assert test_result.status == "FAIL"
    assert "example/${x} (Bad%{HOME})" in test_result.message


def test_start_suite_still_fails_when_unfiltered_reason_lookup_raises(tmp_path, monkeypatch):
    """A network error during the best-effort unfiltered lookup still fails discovery cleanly."""
    name_file = tmp_path / "models.txt"
    name_file.write_text("example/aim-smoke-placeholder\n")
    generator = AimCatalogGenerator(str(name_file), "full")
    ready = [_aim("aim-other-placeholder", 1)]

    def _get(_url, **kwargs):
        if kwargs["params"].get("statusFilter") == "Ready":
            return _FakeResponse({"data": ready})
        raise requests.ConnectionError("cluster API unreachable")

    monkeypatch.setattr("requests.get", _get)
    monkeypatch.setattr(generator, "_resolve_api_url", lambda: "https://api.example.test")
    monkeypatch.setattr(generator, "_get_auth_token", lambda: None)
    suite = _catalog_suite()

    generator.start_suite(suite, None)

    message = _guard_failure_message(suite)
    assert "matched none of the 1 Ready AIMs" in message
    assert "example/aim-smoke-placeholder (no status reason available)" in message


def test_start_suite_blames_dedup_when_aim_version_is_latest(tmp_path, monkeypatch):
    """Explicit AIM_VERSION=latest uses default dedup and reports deduplication, not AIM_VERSION."""
    older = _aim("aim-shared-placeholder", 1)
    older["image_reference"] = "registry.example.com/aim-shared-placeholder:1.0.0"
    older["status"]["imageMetadata"]["model"]["canonicalName"] = "example/aim-older-placeholder"
    newer = _aim("aim-shared-placeholder", 1)
    newer["image_reference"] = "registry.example.com/aim-shared-placeholder:2.0.0"
    newer["status"]["imageMetadata"]["model"]["canonicalName"] = "example/aim-newer-placeholder"
    generator = _filter_generator(tmp_path, monkeypatch, ["example/aim-older-placeholder"], [older, newer])
    monkeypatch.setattr(generator, "_get_version_filter", lambda: "latest")
    suite = _catalog_suite()

    generator.start_suite(suite, None)

    message = _guard_failure_message(suite)
    assert "Ready but superseded by default catalog deduplication: example/aim-older-placeholder" in message
    assert "AIM_VERSION" not in message


def test_unavailable_reason_resolves_non_org_qualified_image_ref_by_basename_and_version(tmp_path, monkeypatch):
    """A bare image:version filter entry resolves its failure reason via basename+version fallback."""
    ready = [_aim("aim-other-placeholder", 1)]
    unavailable = _aim("aim-shared-placeholder", 1)
    unavailable["image_reference"] = "org-a-placeholder/aim-shared-placeholder:1.0.0"
    unavailable["status_value"] = "NotAvailable"
    unavailable["status"]["conditions"] = [
        {"type": "ManagedProfilesReady", "status": "False", "reason": "NoTemplatesAvailable"},
    ]
    generator = _filter_generator(
        tmp_path,
        monkeypatch,
        ["aim-shared-placeholder:1.0.0"],
        ready,
        ready + [unavailable],
    )
    suite = _catalog_suite()

    generator.start_suite(suite, None)

    message = _guard_failure_message(suite)
    assert "aim-shared-placeholder:1.0.0 (NoTemplatesAvailable)" in message


def test_unavailable_reason_combines_distinct_reasons_for_ambiguous_unqualified_image_ref(tmp_path, monkeypatch):
    """When two orgs share an unqualified basename:version, both reasons are reported deterministically."""
    ready = [_aim("aim-other-placeholder", 1)]
    org_a = _aim("aim-shared-placeholder", 1)
    org_a["image_reference"] = "org-a-placeholder/aim-shared-placeholder:1.0.0"
    org_a["status_value"] = "NotAvailable"
    org_a["status"]["conditions"] = [
        {"type": "ManagedProfilesReady", "status": "False", "reason": "NoSupportedProfiles"},
    ]
    org_b = _aim("aim-shared-placeholder", 1)
    org_b["image_reference"] = "org-b-placeholder/aim-shared-placeholder:1.0.0"
    org_b["status_value"] = "NotAvailable"
    org_b["status"]["conditions"] = [
        {"type": "ManagedProfilesReady", "status": "False", "reason": "NoTemplatesAvailable"},
    ]
    expected = (
        "aim-shared-placeholder:1.0.0 ("
        "org-a-placeholder/aim-shared-placeholder:1.0.0: NoSupportedProfiles; "
        "org-b-placeholder/aim-shared-placeholder:1.0.0: NoTemplatesAvailable)"
    )

    for order in ([org_b, org_a], [org_a, org_b]):
        generator = _filter_generator(
            tmp_path,
            monkeypatch,
            ["aim-shared-placeholder:1.0.0"],
            ready,
            ready + order,
        )
        suite = _catalog_suite()
        generator.start_suite(suite, None)
        assert expected in _guard_failure_message(suite)


def test_emitting_the_guard_stops_start_suite(api_generator, monkeypatch):
    """The guard must be the end of the run, not a note left before generation continues.

    Dropping the ``return`` after ``_fail_discovery`` leaves the guard in place but lets
    start_suite carry on into generation and tag filtering, which can prune the guard back
    out and restore the false green. Asserting only on the guard's presence does not catch
    that, so the steps that must not run afterwards are pinned directly.
    """
    monkeypatch.setattr(api_generator, "_load_models_from_api", lambda name_filter=None: [])

    ran = []
    monkeypatch.setattr(api_generator, "_generate_test_cases", lambda data: ran.append("generate"))
    monkeypatch.setattr(api_generator, "_apply_tag_filters", lambda data: ran.append("filter"))
    suite = _catalog_suite()

    api_generator.start_suite(suite, None)

    assert _guard_failure_message(suite) is not None
    assert ran == [], f"start_suite continued past the discovery guard: {ran}"


def test_start_suite_fails_on_empty_discovery_even_with_filter(tmp_path, monkeypatch):
    """A requested filter that matches nothing still fails, never a placeholder pass."""
    name_file = tmp_path / "models.txt"
    name_file.write_text("some/Requested-Model\n")
    generator = AimCatalogGenerator(str(name_file), "full")
    monkeypatch.setattr(generator, "_load_models_from_api", lambda name_filter=None: [])
    suite = _catalog_suite()

    generator.start_suite(suite, None)

    assert _guard_failure_message(suite) is not None


def test_start_suite_fails_on_missing_filter_file(api_generator, tmp_path, monkeypatch):
    """A missing AIM_CATALOG_FILTER .txt fails the suite instead of being swallowed.

    Filter resolution runs inside start_suite's discovery guard; _load_model_names
    raises FileNotFoundError for a missing .txt, which must surface as a failing test
    rather than a listener error that leaves the placeholder passing.
    """
    missing = str(tmp_path / "does-not-exist.txt")
    monkeypatch.setattr(
        api_generator,
        "_get_variable",
        lambda _suite, name: missing if name == "AIM_CATALOG_FILTER" else None,
    )
    # If the filter load were not guarded, discovery would run and generate tests;
    # returning a model here makes that failure mode observable.
    monkeypatch.setattr(
        api_generator,
        "_load_models_from_api",
        lambda name_filter=None: [
            {
                "model_name": "org/Model-A",
                "image_name": "aim-model-a",
                "docker_image": "registry.example.com/aim-model-a:1.0.0",
                "gpu_count": 1,
                "requires_hf_token": False,
                "version": "1.0.0",
            }
        ],
    )
    suite = _catalog_suite()

    api_generator.start_suite(suite, None)

    assert "not found" in _guard_failure_message(suite)


@pytest.mark.parametrize(
    ("label", "contents"),
    [("comment-only", "# nothing selected\n\n"), ("entirely empty", "")],
)
def test_start_suite_fails_when_the_filter_file_names_no_models(api_generator, tmp_path, monkeypatch, label, contents):
    """A filter file that exists but names nothing fails, rather than running the whole catalog.

    "No filter" is signalled by None. A filter that resolved to an empty list would collapse
    into that same meaning at the `if name_filter:` test in _load_models_from_api, so naming
    a selector that happens to select nothing would deploy EVERY Ready AIM in the catalog --
    a full GPU-consuming run from what is almost always a malformed selector. The two file
    shapes are parametrized because they take different paths to the same empty result: one
    is filtered down to nothing by the comment/blank rule, the other never had a line.
    """
    filter_file = tmp_path / f"{label.replace(' ', '-')}.txt"
    filter_file.write_text(contents)
    monkeypatch.setattr(
        api_generator,
        "_get_variable",
        lambda _suite, name: str(filter_file) if name == "AIM_CATALOG_FILTER" else None,
    )
    # Returning a model makes the failure mode observable: if the empty filter were
    # accepted, discovery would run and generate this model's tests instead of failing.
    monkeypatch.setattr(
        api_generator,
        "_load_models_from_api",
        lambda name_filter=None: [
            {
                "model_name": "org/Model-A",
                "image_name": "aim-model-a",
                "docker_image": "registry.example.com/aim-model-a:1.0.0",
                "gpu_count": 1,
                "requires_hf_token": False,
                "version": "1.0.0",
            }
        ],
    )
    suite = _catalog_suite()

    api_generator.start_suite(suite, None)

    assert "no model names" in _guard_failure_message(suite)


@pytest.mark.parametrize("spec", [" , , ", "   ", ","])
def test_an_inline_filter_naming_no_models_is_rejected(spec):
    """The inline selector path rejects an all-separator spec for the same reason.

    `--variable AIM_CATALOG_FILTER:,` is a plausible typo, and silently widening it to the
    entire catalog is the expensive direction to be wrong in.
    """
    with pytest.raises(ValueError, match="names no models"):
        AimCatalogGenerator._load_model_names(spec)


def test_start_suite_fails_when_discovery_errors(api_generator, monkeypatch):
    """A discovery error surfaces as a failing test carrying the error text."""

    def _boom(name_filter=None):
        raise RuntimeError("cluster API unreachable")

    monkeypatch.setattr(api_generator, "_load_models_from_api", _boom)
    suite = _catalog_suite()

    api_generator.start_suite(suite, None)

    assert "cluster API unreachable" in _guard_failure_message(suite)


def test_start_suite_fails_when_the_selected_image_cannot_be_resolved(api_generator, monkeypatch):
    """A selector naming an absent or non-Ready image fails instead of passing the placeholder.

    The selected-model path resolves before the full-catalog discovery guard, and the
    placeholder is still in the suite at that point. Without its own guard the raise only
    becomes a Listener v3 error, the placeholder stays as the suite's passing test, and the
    one-model job exits 0 having deployed nothing.
    """
    monkeypatch.setattr(
        api_generator,
        "_get_variable",
        lambda _suite, name: "aim-does-not-exist" if name == "AIM_CATALOG_MODEL" else None,
    )
    monkeypatch.setattr(api_generator, "_fetch_ready_aim_records", lambda: [])
    suite = _catalog_suite()

    api_generator.start_suite(suite, None)

    assert "not Ready or does not exist" in _guard_failure_message(suite)


def test_a_resolvable_selected_image_still_runs_the_authored_scenario(api_generator, monkeypatch):
    """The guard must not swallow the success path it wraps."""
    monkeypatch.setattr(
        api_generator,
        "_get_variable",
        lambda _suite, name: "aim-selected-placeholder" if name == "AIM_CATALOG_MODEL" else None,
    )
    monkeypatch.setattr(api_generator, "_fetch_ready_aim_records", lambda: [_aim("aim-selected-placeholder", 1)])
    suite = _catalog_suite()

    api_generator.start_suite(suite, None)

    names = [test.name for test in suite.tests]
    assert "AIM catalog discovery" not in names
    assert "Placeholder - Will be replaced by generated tests" not in names
    assert "One selected Ready AIM completes its lifecycle" in names


def test_successful_discovery_emits_no_guard(api_generator, monkeypatch):
    """A populated catalog generates real tests and never the failure guard."""
    monkeypatch.setattr(
        api_generator,
        "_load_models_from_api",
        lambda name_filter=None: [
            {
                "model_name": "org/Model-A",
                "image_name": "aim-model-a",
                "docker_image": "registry.example.com/aim-model-a:1.0.0",
                "gpu_count": 1,
                "requires_hf_token": False,
                "version": "1.0.0",
            }
        ],
    )
    suite = _catalog_suite()

    api_generator.start_suite(suite, None)

    names = [test.name for test in suite.tests]
    assert "AIM catalog discovery" not in names
    assert "Placeholder - Will be replaced by generated tests" not in names
    assert names


# -- Credential redaction in persisted logs --
#
# RequestsLibrary logs full request and session headers at INFO, which writes the
# Authorization bearer token into output.xml / log.html. The listener's log_message
# hook scrubs it before it reaches those artifacts.

_SAMPLE_JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJlMmUifQ.c2lnbmF0dXJl"


class _FakeMessage:
    def __init__(self, message):
        self.message = message


def test_redact_sensitive_scrubs_bearer_header_line():
    """An Authorization header line keeps its scheme word and loses the token."""
    redacted = redact_sensitive(f"Authorization: Bearer {_SAMPLE_JWT}")

    assert _SAMPLE_JWT not in redacted
    assert redacted == "Authorization: Bearer <REDACTED>"


@pytest.mark.parametrize(
    "token",
    [
        "abc~def",  # "~" is token68 and was missing from the class
        "AbC-123._~+/xyz==",  # every token68 character plus "=" padding
        "a-b.c_d~e+f/g",
        "dGhpcytpcy9iYXNlNjQ=",
        "dGhpcytpcy9iYXNlNjQ==",
    ],
)
def test_redact_sensitive_scrubs_a_whole_rfc6750_token(token):
    """No token68 character may terminate the match and leave a tail behind.

    A class missing one of them truncates there and leaves the rest of the secret in
    output.xml while the line still reads as redacted — worse than not matching at all,
    because it looks handled. This asserts on the exact whole-line result rather than
    merely that the token is absent, so a partial redaction cannot pass.
    """
    assert redact_sensitive(f"Authorization: Bearer {token}") == "Authorization: Bearer <REDACTED>"


def test_redact_sensitive_scrubs_header_dict_repr():
    """The header-dict repr RequestsLibrary emits is scrubbed too."""
    redacted = redact_sensitive(f"{{'Authorization': 'Bearer {_SAMPLE_JWT}', 'Accept': '*/*'}}")

    assert _SAMPLE_JWT not in redacted
    assert "'Accept': '*/*'" in redacted


def test_redact_sensitive_scrubs_bare_jwt():
    """A JWT outside any bearer header is still scrubbed."""
    redacted = redact_sensitive(f"token={_SAMPLE_JWT} was refreshed")

    assert _SAMPLE_JWT not in redacted
    assert redacted == "token=<REDACTED> was refreshed"


@pytest.mark.parametrize(
    ("header_json", "payload_json"),
    [
        ('{"alg":"HS256"}', '{"sub":"e2e"}'),  # compact: both segments start "eyJ"
        ('{\n"alg":"HS256"}', '{"sub":"e2e"}'),  # header whitespace: starts "ew"
        (' {"alg":"HS256"}', '{"sub":"e2e"}'),  # header leading space: starts "IHsi"
        ('{"alg":"HS256"}', '{\n"sub":"e2e"}'),  # payload whitespace
        ('{\n"alg":"HS256"}', '{\n"sub":"e2e"}'),  # BOTH whitespace: no segment starts "eyJ"
        (' {"alg":"HS256"} ', ' {"sub":"e2e"} '),  # whitespace both sides of both
    ],
)
def test_bare_jwt_is_scrubbed_whatever_its_json_serialization(header_json, payload_json):
    """A JWT is decided by decoding, not by guessing at how its JSON was serialized.

    JSON tolerates whitespace, so neither segment reliably begins "eyJ" (``{"`` encoded).
    Any prefix anchor therefore leaves some valid token in the artifact — the both-
    whitespace row is the case that defeats anchoring on either segment individually.
    Decoding the first two segments and requiring a JSON object settles it exactly,
    without resorting to bare dotted base64url (see the over-redaction test below).
    """

    def segment(raw):
        return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")

    token = f"{segment(header_json)}.{segment(payload_json)}.c2ln"

    assert redact_sensitive(f"token={token} refreshed") == "token=<REDACTED> refreshed"


@pytest.mark.parametrize(
    "message",
    [
        "registry.example.com/aim-model-a:1.0.0",
        "Deploying aim-deepseek-ai-deepseek-v3-1 version 0.8.5",
        "GET https://aiwb.example.com/v1/inference/models",
        "robot.libraries.BuiltIn imported",
        "python 3.14.7",
        "apps/api/aiwb/specs/libraries/AimCatalogGenerator.py",
    ],
)
def test_redaction_leaves_ordinary_log_text_intact(message):
    """Over-redaction is a real cost, not a safe default.

    Hostnames, version numbers and dotted module paths all have the shape of dotted
    base64url segments, so a JWT rule written without an anchor would blank them out of
    every log line — destroying the debuggability of the artifact this exists to protect.
    """
    assert redact_sensitive(message) == message


@pytest.mark.parametrize("text", ["Discovering AIMs from cluster API...", "", None])
def test_redact_sensitive_leaves_credential_free_text_alone(text):
    """Messages holding no credentials are returned unchanged."""
    assert redact_sensitive(text) == text


def test_log_message_redacts_in_place(api_generator):
    """The listener hook mutates the message Robot is about to persist."""
    message = _FakeMessage(f"Authorization: Bearer {_SAMPLE_JWT}")

    api_generator.log_message(message)

    assert _SAMPLE_JWT not in message.message


def test_message_hook_aliases_log_message(api_generator):
    """Framework-level messages route through `message`, so it must redact as well."""
    message = _FakeMessage(f"Authorization: Bearer {_SAMPLE_JWT}")

    api_generator.message(message)

    assert _SAMPLE_JWT not in message.message


def _real_jwt(subject: str = "e2e") -> str:
    header = base64.urlsafe_b64encode(b'{"alg":"HS256"}').decode().rstrip("=")
    payload = base64.urlsafe_b64encode(f'{{"sub":"{subject}"}}'.encode()).decode().rstrip("=")
    return f"{header}.{payload}.c2ln"


@pytest.mark.parametrize(
    ("label", "suffix"),
    [
        # No dots: no candidate matches, so this measures the regex scan alone. It is the
        # shape the run-boundary lookbehind exists for.
        ("no candidate", ""),
        # A dotted tail makes the whole run one candidate, so the redactor's dot walk runs.
        # Without this case the guard is vacuous for everything inside _redact_if_jwt --
        # which is how a quadratic re-split shipped past it once already.
        ("one long candidate", ".BB.CC"),
        # A REAL token at the end. The two cases above never reach the backwards header
        # search, because it runs only once a payload actually decodes to a JSON object --
        # so a quadratic search there passed both of them. This is the shape that bites.
        ("real token glued behind the run", _real_jwt()),
    ],
)
def test_redaction_stays_linear_on_a_long_unbroken_token_run(label, suffix):
    """Both halves of the redactor must stay linear in the length of a base64url run.

    This is paid from the Listener v3 log_message hook on every log message, so one long
    blob in a payload stalls a whole run. There are two independent ways to lose it: a
    candidate pattern with no left boundary rescans from every offset, and a redactor that
    re-splits the remainder at every offset copies it each time.

    Asserted as a growth RATIO rather than a wall-clock bound: absolute thresholds are flaky
    on shared CI, while the shape is unmistakable — quadrupling the input costs ~4x linear
    and ~16x quadratic.

    The two sizes are timed ADJACENTLY and the smallest ratio across rounds is taken, rather
    than the ratio of each size's own best. A stall long enough to cover every attempt at one
    size inflates that size alone and forges a superlinear ratio out of linear code; timing
    the pair back to back puts both under the same conditions, so one quiet round reports the
    real shape however busy the machine is.
    """

    def once(size):
        message = "A" * size + suffix
        start = time.perf_counter()
        redact_sensitive(message)
        return time.perf_counter() - start

    once(4000)  # warm up, so first-call costs land outside the measurement
    growth = min(once(16000) / once(4000) for _ in range(7))

    assert growth < 9, (
        f"redaction grows {growth:.1f}x for 4x the input ({label}), which is the quadratic shape; linear is ~4x"
    )


@pytest.mark.parametrize(
    "payload_json",
    ['"a string"', "[1, 2, 3]", "42", "true", "null"],
)
def test_a_non_object_payload_is_not_a_jwt(payload_json):
    """Both segments must decode to a JSON *object* — the rule is `and`, not `or`.

    A JWT's header and payload are both JSON objects. Relaxing this to `or` would redact
    anything whose first segment happens to be an encoded object, and would equally accept
    a valid-looking header with a scalar payload. Only a parametrized non-object payload
    distinguishes the two, which is why the scalar and array cases are here rather than a
    single extra object case.
    """
    header = base64.urlsafe_b64encode(b'{"alg":"HS256"}').decode().rstrip("=")
    payload = base64.urlsafe_b64encode(payload_json.encode()).decode().rstrip("=")
    message = f"token={header}.{payload}.c2ln"

    assert redact_sensitive(message) == message, "only a header+payload pair of JSON objects is a JWT"


@pytest.mark.parametrize(
    "prefix",
    [
        "",  # at a run boundary
        "token=",  # delimiter-bounded
        "trace7",  # glued to base64url characters
        "reqIDx",
        "7",
        "zz_-",
    ],
)
def test_a_jwt_glued_to_other_characters_is_still_redacted(prefix):
    """A token with no delimiter in front of it must not be returned verbatim.

    The candidate pattern starts at a run boundary for performance, so a glued token is not
    itself the start of a match; the whole run is, and that run is not a JWT. Returning it
    unchanged leaked the token in full — worse than the quadratic scan the boundary fixed,
    because it is silent. The redactor walks offsets inside the candidate to find where the
    token really starts.
    """
    header = base64.urlsafe_b64encode(b'{"alg":"HS256"}').decode().rstrip("=")
    payload = base64.urlsafe_b64encode(b'{"sub":"e2e"}').decode().rstrip("=")
    token = f"{header}.{payload}.c2ln"

    redacted = redact_sensitive(f"{prefix}{token} trailing")

    assert token not in redacted, f"the token survived with prefix {prefix!r}: {redacted}"
    assert redacted == f"{prefix}<REDACTED> trailing"


def test_a_jwt_whose_signature_falls_outside_the_first_three_segments_is_redacted():
    """The candidate must span the whole dotted run, not stop after three segments.

    A pattern ending at the second dot consumes the token's header and payload as its own
    second and third segments and leaves the signature outside the match — the offset walk
    then never sees three segments and the token leaks. This is the shape a fuzz run found
    once the glued case was fixed.
    """
    header = base64.urlsafe_b64encode(b'{"alg":"HS256"}').decode().rstrip("=")
    payload = base64.urlsafe_b64encode(b'{"sub":"e2e"}').decode().rstrip("=")
    token = f"{header}.{payload}.c2ln"

    redacted = redact_sensitive(f"ab.cd{token} end")

    assert token not in redacted, f"token leaked: {redacted}"


def test_a_field_following_a_token_survives_redaction():
    """Redacting a token must not take the unrelated field behind it with it.

    The candidate pattern deliberately spans every dotted segment in a run, so a token
    logged next to an ordinary dotted value is matched as one unit. Replacing that whole
    unit destroys diagnostics the log was written for -- a correlation id or a status is
    exactly the field an engineer reads once a request has failed -- while redacting nothing
    extra that is secret, because the token ends at its signature.
    """
    token = _real_jwt()

    redacted = redact_sensitive(f"auth={token}.request-id.abc123")

    assert token not in redacted
    assert redacted == "auth=<REDACTED>.request-id.abc123"


def test_a_second_token_in_the_same_run_is_also_redacted():
    """Keeping the text after a token must not become a hiding place for the next one.

    ``re.sub`` resumes scanning AFTER the span it just replaced, so text returned from
    inside the replacement is never offered to the redactor again. Two tokens joined by a
    dot are a single candidate: preserving the first one's tail verbatim would emit the
    second in clear, turning a diagnostics improvement into a credential leak. The tail is
    re-scanned for exactly this case, which no ordinary single-token message exercises.
    """
    first, second = _real_jwt(), _real_jwt(subject="second")

    redacted = redact_sensitive(f"{first}.{second}")

    assert first not in redacted, f"first token leaked: {redacted}"
    assert second not in redacted, f"second token leaked: {redacted}"
    assert redacted == "<REDACTED>.<REDACTED>"


def test_the_look_back_cap_bounds_the_header_not_the_glue():
    """However long the run in front of a token is, its own header still ends at the dot.

    The backwards search runs from the dot, so capping it does not limit how much glue a
    token may be buried behind — a distinction worth pinning, because the obvious reading of
    a "max glued prefix" constant is the opposite and would make the cap look far more
    lossy than it is.
    """
    token = _real_jwt()

    for glue in (0, 1, 512, 2000):
        redacted = redact_sensitive("A" * glue + token + " end")
        assert token not in redacted, f"a token behind {glue} characters of glue leaked"


def test_a_header_longer_than_the_cap_is_left_to_the_bearer_rule():
    """The one shape the cap gives up, stated so it is a decision rather than a surprise.

    A JOSE header carrying an `x5c` certificate chain can exceed the look-back, and such a
    token is not found by the bare-JWT pass. It is still redacted on the path that actually
    persists credentials — after ``Bearer`` — which is why the cap is an acceptable trade.
    """
    header = base64.urlsafe_b64encode(json.dumps({"alg": "RS256", "x5c": ["Q" * 600]}).encode()).decode().rstrip("=")
    payload = base64.urlsafe_b64encode(b'{"sub":"e2e"}').decode().rstrip("=")
    oversized = f"{header}.{payload}.c2ln"

    assert len(header) > 512, "this test needs a header past the look-back to mean anything"
    assert oversized in redact_sensitive(f"token={oversized}"), "bare-JWT coverage changed; re-derive the cap"
    assert oversized not in redact_sensitive(f"Authorization: Bearer {oversized}")


def test_generated_catalog_tests_declare_their_gpu_requirement_and_the_hardware_listener_runs_after_generation(
    api_generator, monkeypatch
):
    """Generated tests must carry a hardware tag, and the filter must see them.

    The generator creates its tests inside start_suite, so a hardware listener registered
    before it would judge only the placeholder and let every generated test through.
    """
    suite = RobotTestSuite.from_file_system(Path(__file__).parent / "aim_catalog.robot")
    model = api_generator._map_aim_to_model(_aim("aim-catalog-placeholder", 2))
    monkeypatch.setattr(api_generator, "_load_models_from_api", lambda **_kwargs: [model])
    monkeypatch.setattr(api_generator, "_get_variable", lambda _suite, _name: None)

    api_generator.start_suite(suite, None)

    assert suite.tests
    assert all(
        {"requires-gpu-count:2", "requires-gpu-unallocated:2"} <= {str(tag) for tag in test.tags}
        for test in suite.tests
    )
    listeners = [
        line.strip()
        for line in (Path(__file__).parent / "arguments.txt").read_text().splitlines()
        if line.strip() and not line.startswith("#")
    ]
    assert listeners.index("AimCatalogGenerator") < listeners.index("HardwareRequirements.HardwareRequirementsFilter")


def test_an_existing_non_list_path_is_never_read_as_a_filter(tmp_path):
    """A selector naming an existing file that is not a .txt list stays an inline name.

    The selector can come from a workflow input, so reading any existing path line by line
    would turn a trigger input into a file read on the runner.
    """
    secret = tmp_path / "environ"
    secret.write_text("HF_TOKEN=do-not-read\n")

    assert AimCatalogGenerator._load_model_names(str(secret)) == [str(secret)]


def test_a_filter_list_is_not_read_through_a_parent_segment(tmp_path):
    inner = tmp_path / "inner"
    inner.mkdir()
    (tmp_path / "list.txt").write_text("org/model\n")

    with pytest.raises(FileNotFoundError):
        AimCatalogGenerator._load_model_names(str(inner / ".." / "list.txt"))


def test_load_model_names_refuses_a_symlinked_list_file(tmp_path):
    target = tmp_path / "outside.txt"
    target.write_text("secret-line\n")
    link = tmp_path / "filter.txt"
    link.symlink_to(target)
    with pytest.raises(FileNotFoundError):
        AimCatalogGenerator._load_model_names(str(link))


def test_load_model_names_refuses_a_list_behind_a_symlinked_directory(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    (real / "filter.txt").write_text("secret-line\n")
    (tmp_path / "linked").symlink_to(real, target_is_directory=True)
    with pytest.raises(FileNotFoundError):
        AimCatalogGenerator._load_model_names(str(tmp_path / "linked" / "filter.txt"))


def test_catalog_quota_ignores_models_the_cluster_cannot_host(api_generator, monkeypatch):
    """A one-GPU cluster must not be asked for the eight-GPU quota of a model that will not run."""
    monkeypatch.setattr(
        HardwareRequirements,
        "_resolved",
        HardwareRequirements.Capabilities(1, {"MI300X"}, [("MI300X", 1)], gpu_unallocated=1),
    )
    models = [
        {
            "model_name": f"org/Model-{n}",
            "image_name": f"aim-model-{n}",
            "docker_image": f"registry.example.com/aim-model-{n}:1.0.0",
            "gpu_count": n,
            "requires_hf_token": False,
            "version": "1.0.0",
        }
        for n in (1, 8)
    ]
    monkeypatch.setattr(api_generator, "_load_models_from_api", lambda name_filter=None: models)
    published = {}

    class _BuiltIn:
        def set_suite_variable(self, name, value):
            published[name] = value

        def get_variable_value(self, name, default=None):
            return default

    monkeypatch.setattr("robot.libraries.BuiltIn.BuiltIn", _BuiltIn)

    api_generator.start_suite(_catalog_suite(), None)

    assert published["${MAX_GPU_COUNT}"] == 1


def test_catalog_quota_ignores_models_the_unallocated_capacity_cannot_back(api_generator, monkeypatch):
    """Four GPUs with one unallocated: the four-GPU model's tests are dropped, so quota must not be sized for it."""
    monkeypatch.setattr(
        HardwareRequirements,
        "_resolved",
        HardwareRequirements.Capabilities(4, {"MI300X"}, [("MI300X", 4)], gpu_unallocated=1),
    )
    models = [
        {
            "model_name": f"org/Model-{n}",
            "image_name": f"aim-model-{n}",
            "docker_image": f"registry.example.com/aim-model-{n}:1.0.0",
            "gpu_count": n,
            "requires_hf_token": False,
            "version": "1.0.0",
        }
        for n in (1, 4)
    ]
    monkeypatch.setattr(api_generator, "_load_models_from_api", lambda name_filter=None: models)
    published = {}

    class _BuiltIn:
        def set_suite_variable(self, name, value):
            published[name] = value

        def get_variable_value(self, name, default=None):
            return default

    monkeypatch.setattr("robot.libraries.BuiltIn.BuiltIn", _BuiltIn)

    api_generator.start_suite(_catalog_suite(), None)

    assert published["${MAX_GPU_COUNT}"] == 1


def test_a_failing_hardware_check_fails_the_suite_instead_of_leaving_the_placeholder(api_generator, monkeypatch):
    """An exception out of start_suite is only logged by Robot; the guard test must replace the placeholder."""
    monkeypatch.setattr(
        api_generator,
        "_load_models_from_api",
        lambda name_filter=None: [
            {
                "model_name": "org/Model-A",
                "image_name": "aim-model-a",
                "docker_image": "registry.example.com/aim-model-a:1.0.0",
                "gpu_count": 1,
                "requires_hf_token": False,
                "version": "1.0.0",
            }
        ],
    )

    def broken(tags):
        raise RuntimeError("cluster hardware could not be read")

    monkeypatch.setattr(HardwareRequirements, "can_run", broken)
    suite = _catalog_suite()

    api_generator.start_suite(suite, None)

    names = [test.name for test in suite.tests]
    assert names == ["AIM catalog discovery"]


def test_a_hardware_check_that_stops_the_run_fails_the_suite_instead_of_leaving_the_placeholder(
    api_generator, monkeypatch
):
    """The real check aborts with SystemExit, which would otherwise end the run with no results at all."""
    monkeypatch.setattr(
        api_generator,
        "_load_models_from_api",
        lambda name_filter=None: [
            {
                "model_name": "org/Model-A",
                "image_name": "aim-model-a",
                "docker_image": "registry.example.com/aim-model-a:1.0.0",
                "gpu_count": 1,
                "requires_hf_token": False,
                "version": "1.0.0",
            }
        ],
    )

    def broken(tags):
        raise SystemExit("cannot determine cluster hardware")

    monkeypatch.setattr(HardwareRequirements, "can_run", broken)
    suite = _catalog_suite()

    api_generator.start_suite(suite, None)

    names = [test.name for test in suite.tests]
    assert names == ["AIM catalog discovery"]
