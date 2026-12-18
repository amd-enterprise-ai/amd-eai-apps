# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""The probes that decide whether a scenario applies to the installation under test."""

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).parent / "libraries"))

from InstallChoices import InstallChoices, api_flag_enabled, routing_enabled


def kubectl_answering(stdout: str = "", returncode: int = 0, stderr: str = "") -> MagicMock:
    return MagicMock(return_value=subprocess.CompletedProcess([], returncode, stdout, stderr))


def deployment(env: list[dict] | None, container: str = "aiwb") -> str:
    spec: dict = {"name": container}
    if env is not None:
        spec["env"] = env
    return json.dumps({"spec": {"template": {"spec": {"containers": [{"name": "sidecar"}, spec]}}}})


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        ({}, True),
        ({"spec": {}}, True),
        ({"spec": {"routing": {}}}, True),
        ({"spec": {"routing": {"enabled": True}}}, True),
        ({"spec": {"routing": {"enabled": False}}}, False),
    ],
)
def test_routing_is_on_unless_the_config_turns_it_off(config: dict, expected: bool) -> None:
    assert routing_enabled(config) is expected


def kubectl_answering_in_turn(*stdouts: str) -> MagicMock:
    return MagicMock(side_effect=[subprocess.CompletedProcess([], 0, stdout, "") for stdout in stdouts])


@pytest.mark.parametrize(
    ("value", "expected"), [(None, True), ("true", True), (" TRUE\n", True), ("false", False), (" FALSE\n", False)]
)
def test_an_api_switch_is_on_unless_it_says_false(value: str | None, expected: bool) -> None:
    assert api_flag_enabled("AIM_ROUTING_ENABLED", value) is expected


@pytest.mark.parametrize("value", ["", "flase", "0", "yes"])
def test_an_api_switch_the_api_would_refuse_is_reported_not_read_as_on(value: str) -> None:
    with pytest.raises(ValueError, match="AIM_ROUTING_ENABLED must be 'true' or 'false'"):
        api_flag_enabled("AIM_ROUTING_ENABLED", value)


@pytest.mark.parametrize("flag", ["AIM_ROUTING_ENABLED", "API_KEYS_MANAGEMENT_ENABLED"])
def test_an_install_with_a_refused_switch_is_reported_not_judged(flag: str) -> None:
    run = kubectl_answering_in_turn(deployment([{"name": flag, "value": "flase"}]), RUNTIME_ROUTING_OFF)
    reader = InstallChoices()
    read = reader.external_publishing_enabled if flag == "AIM_ROUTING_ENABLED" else reader.api_key_management_enabled

    with patch("InstallChoices.subprocess.run", run), pytest.raises(ValueError, match=flag):
        read("aiwb", "aiwb-api")


def test_an_omitted_context_is_the_one_the_run_judged_the_install_by() -> None:
    run = kubectl_answering_in_turn(deployment([ROUTING_OFF]), RUNTIME_ROUTING_OFF)

    with (
        patch("InstallChoices.subprocess.run", run),
        patch.dict("os.environ", {"E2E_CLUSTER_CONTEXT": "run-cluster"}),
    ):
        assert InstallChoices().external_publishing_enabled("aiwb", "aiwb-api") is False

    assert all(call.args[0][-2:] == ["--context", "run-cluster"] for call in run.call_args_list)
    assert run.call_count == 2


def test_without_a_run_context_kubectls_current_one_is_read() -> None:
    run = kubectl_answering(deployment([{"name": "API_KEYS_MANAGEMENT_ENABLED", "value": "false"}]))

    with patch("InstallChoices.subprocess.run", run), patch.dict("os.environ", {}, clear=True):
        assert InstallChoices().api_key_management_enabled("aiwb", "aiwb-api") is False

    assert "--context" not in run.call_args.args[0]


ROUTING_OFF = {"name": "AIM_ROUTING_ENABLED", "value": "false"}
RUNTIME_ROUTING_OFF = json.dumps({"spec": {"routing": {"enabled": False}}})


@pytest.mark.parametrize("env", [None, [], [{"name": "AIM_ROUTING_ENABLED", "value": "true"}]])
def test_an_api_that_publishes_counts_as_publishing_whatever_the_runtime_config_says(env: list[dict] | None) -> None:
    run = kubectl_answering_in_turn(deployment(env), RUNTIME_ROUTING_OFF)

    with patch("InstallChoices.subprocess.run", run):
        assert InstallChoices().external_publishing_enabled("aiwb", "aiwb-api") is True


def test_a_runtime_config_that_publishes_counts_as_publishing_when_the_api_does_not() -> None:
    run = kubectl_answering_in_turn(deployment([ROUTING_OFF]), json.dumps({"spec": {}}))

    with patch("InstallChoices.subprocess.run", run):
        assert InstallChoices().external_publishing_enabled("aiwb", "aiwb-api") is True


def test_publishing_is_read_from_the_named_cluster() -> None:
    run = kubectl_answering_in_turn(deployment([ROUTING_OFF]), RUNTIME_ROUTING_OFF)

    with patch("InstallChoices.subprocess.run", run):
        assert InstallChoices().external_publishing_enabled("aiwb", "aiwb-api", "other") is False

    assert all(call.args[0][-2:] == ["--context", "other"] for call in run.call_args_list)


@pytest.mark.parametrize(
    ("env", "expected_config"),
    [
        ([ROUTING_OFF, {"name": "AIM_CLUSTER_RUNTIME_CONFIG_NAME", "value": "custom"}], "custom"),
        ([ROUTING_OFF], "default"),
    ],
)
def test_publishing_is_read_from_the_runtime_config_the_api_deploys_against(
    env: list[dict], expected_config: str
) -> None:
    run = kubectl_answering_in_turn(deployment(env), RUNTIME_ROUTING_OFF)

    with patch("InstallChoices.subprocess.run", run):
        assert InstallChoices().external_publishing_enabled("aiwb", "aiwb-api") is False

    assert [call.args[0] for call in run.call_args_list] == [
        ["kubectl", "get", "deployment", "aiwb-api", "-n", "aiwb", "-o", "json"],
        ["kubectl", "get", "aimclusterruntimeconfig", expected_config, "-o", "json"],
    ]


def test_key_management_is_read_from_the_api_container() -> None:
    env = [{"name": "API_KEYS_MANAGEMENT_ENABLED", "value": "false"}]

    with patch("InstallChoices.subprocess.run", kubectl_answering(deployment(env))):
        assert InstallChoices().api_key_management_enabled("aiwb", "aiwb-api") is False


@pytest.mark.parametrize("env", [None, [], [{"name": "OTHER", "value": "false"}]])
def test_key_management_is_on_when_the_install_never_set_it(env: list[dict] | None) -> None:
    with patch("InstallChoices.subprocess.run", kubectl_answering(deployment(env))):
        assert InstallChoices().api_key_management_enabled("aiwb", "aiwb-api") is True


def test_key_management_is_read_from_the_named_cluster() -> None:
    run = kubectl_answering(deployment([{"name": "API_KEYS_MANAGEMENT_ENABLED", "value": "false"}]))

    with patch("InstallChoices.subprocess.run", run):
        assert InstallChoices().api_key_management_enabled("aiwb", "aiwb-api", "other") is False

    assert run.call_args.args[0][-2:] == ["--context", "other"]


def test_a_flag_on_another_container_does_not_count() -> None:
    env = [{"name": "API_KEYS_MANAGEMENT_ENABLED", "value": "false"}]

    with patch("InstallChoices.subprocess.run", kubectl_answering(deployment(env, container="other"))):
        assert InstallChoices().api_key_management_enabled("aiwb", "aiwb-api") is True


def test_a_failing_kubectl_is_reported_not_taken_for_an_answer() -> None:
    with (
        patch("InstallChoices.subprocess.run", kubectl_answering(returncode=1, stderr="forbidden")),
        pytest.raises(RuntimeError, match="forbidden"),
    ):
        InstallChoices().external_publishing_enabled("aiwb", "aiwb-api")


def test_a_missing_kubectl_is_reported() -> None:
    with (
        patch("InstallChoices.subprocess.run", MagicMock(side_effect=FileNotFoundError)),
        pytest.raises(RuntimeError, match="kubectl not found"),
    ):
        InstallChoices().api_key_management_enabled("aiwb", "aiwb-api")


def test_a_hanging_kubectl_is_reported() -> None:
    timeout = subprocess.TimeoutExpired("kubectl", 60)

    with (
        patch("InstallChoices.subprocess.run", MagicMock(side_effect=timeout)),
        pytest.raises(RuntimeError, match="timed out"),
    ):
        InstallChoices().external_publishing_enabled("aiwb", "aiwb-api")


@pytest.mark.parametrize(("value", "expected"), [(None, False), ("true", True), (" TRUE\n", True), ("false", False)])
def test_an_experimental_api_switch_is_off_unless_it_says_true(value: str | None, expected: bool) -> None:
    assert api_flag_enabled("BLUEPRINTS_EXPERIMENTAL_ENABLED", value, default=False) is expected


@pytest.mark.parametrize("value", ["", "flase", "yes"])
def test_an_experimental_api_switch_the_api_would_refuse_is_reported(value: str) -> None:
    with pytest.raises(ValueError, match="BLUEPRINTS_EXPERIMENTAL_ENABLED must be 'true' or 'false'"):
        api_flag_enabled("BLUEPRINTS_EXPERIMENTAL_ENABLED", value, default=False)


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        (None, False),
        ([], False),
        ([{"name": "BLUEPRINTS_EXPERIMENTAL_ENABLED", "value": "true"}], True),
        ([{"name": "BLUEPRINTS_EXPERIMENTAL_ENABLED", "value": "false"}], False),
    ],
)
def test_blueprints_are_on_only_when_the_install_turned_them_on(env: list[dict] | None, expected: bool) -> None:
    run = kubectl_answering(deployment(env))

    with patch("InstallChoices.subprocess.run", run):
        assert InstallChoices().blueprints_enabled("aiwb", "aiwb-api") is expected


def test_an_install_with_a_refused_blueprints_switch_is_reported_not_judged() -> None:
    run = kubectl_answering(deployment([{"name": "BLUEPRINTS_EXPERIMENTAL_ENABLED", "value": "flase"}]))

    with (
        patch("InstallChoices.subprocess.run", run),
        pytest.raises(ValueError, match="BLUEPRINTS_EXPERIMENTAL_ENABLED"),
    ):
        InstallChoices().blueprints_enabled("aiwb", "aiwb-api")
