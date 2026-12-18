# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""The LoRAs scenarios that only look at a deployment serving an adapter share one. Reusing it is
only right while it still runs, only those scenarios may see it, and their teardown must leave it
while still removing anything else they deployed."""

import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from robot.api import get_model
from robot.parsing.model import blocks
from robot.parsing.model.statements import Tags, Teardown

sys.path.insert(0, str(Path(__file__).parent / "libraries"))
import SharedServedAdapterDeployment as shared  # noqa: E402
from SharedServedAdapterDeployment import (  # noqa: E402
    REPLACE,
    REUSE,
    SHARES_TAG,
    UNKNOWN,
    is_shared,
    lookup_outcome,
    shares,
)

SUITE = Path(__file__).parent / "loras.robot"
RECORD = {"id": "svc-1", "name": "aim-svc-1", "namespace": "ns", "adapter": "a", "adapter_display_name": "A"}
SHARED_FIXTURE = "a running deployment already serving a compatible adapter exists"
OWN_REMOVAL = "Remove the deployment created by this test"
SHARING_REMOVAL = "The deployment created by this test is removed unless the suite shares it"
SHARING_SCENARIOS = {
    "LoRA adapter usage is shown in the list",
    "Already attached LoRA remains visible but unavailable",
    "Deletion is unavailable for a LoRA adapter that is in use",
}


@pytest.mark.parametrize(
    ("status_code", "service", "outcome"),
    [
        (200, {"status": {"status": "Running"}}, REUSE),
        (200, {"status": {"status": "Degraded"}}, REPLACE),
        (200, {}, REPLACE),
        (404, None, REPLACE),
        (502, None, UNKNOWN),
        (503, None, UNKNOWN),
        (504, None, UNKNOWN),
    ],
    ids=["running", "stopped-running", "no-status", "gone", "502", "503", "504"],
)
def test_a_lookup_decides_reuse_or_replace_only_when_it_says_something_about_the_deployment(
    status_code: int, service: dict | None, outcome: str
) -> None:
    assert lookup_outcome(status_code, service) == outcome


def test_only_tagged_scenarios_share_the_deployment() -> None:
    assert shares(["ui", "loras", SHARES_TAG])
    assert not shares(["ui", "loras", "attach"])


def test_teardown_leaves_only_the_shared_deployment() -> None:
    assert is_shared(RECORD, "svc-1")
    assert not is_shared(RECORD, "svc-2")
    assert not is_shared(RECORD, None)
    assert not is_shared(None, "svc-1")


def _scenarios() -> dict[str, list]:
    model = get_model(SUITE)
    section = next(s for s in model.sections if isinstance(s, blocks.TestCaseSection))
    return {test.name: test.body for test in section.body}


def _tags(body: list) -> list[str]:
    return [tag for statement in body if isinstance(statement, Tags) for tag in statement.values]


def _steps(body: list) -> str:
    return " ".join(
        " ".join(token.value for token in statement.tokens if token.type == "KEYWORD").lower()
        for statement in body
        if hasattr(statement, "tokens")
    )


def test_only_scenarios_that_use_the_shared_fixture_are_tagged_to_share_it() -> None:
    # A tagged scenario that deploys something else would run with the shared deployment still
    # holding the GPU; an untagged one using the fixture would remove it before every use.
    for name, body in _scenarios().items():
        uses_fixture = SHARED_FIXTURE in _steps(body)
        assert (SHARES_TAG in _tags(body)) == uses_fixture, name


def test_the_read_only_adapter_scenarios_share_the_deployment() -> None:
    sharing = {name for name, body in _scenarios().items() if SHARES_TAG in _tags(body)}

    assert sharing == SHARING_SCENARIOS


def test_sharing_scenarios_leave_the_shared_deployment_but_remove_their_own_in_teardown() -> None:
    for name in SHARING_SCENARIOS:
        teardown = next(s for s in _scenarios()[name] if isinstance(s, Teardown))
        steps = (teardown.name, *teardown.args)
        assert SHARING_REMOVAL in steps, name
        assert OWN_REMOVAL not in steps, name


# -- The keywords, against a stand-in for Robot ------------------------------------------------


class _Response:
    def __init__(self, status_code: int, status: str | None = None) -> None:
        self.status_code = status_code
        self._status = status

    def json(self) -> dict:
        return {"status": {"status": self._status}}


class _Robot:
    """Records the keywords a library keyword runs; lookups answer from a script, one per call."""

    def __init__(self, record: dict | None, lookups: list[_Response], aim_id: str | None = None) -> None:
        self.variables: dict[str, Any] = {"${SHARED_SERVED_ADAPTER_DEPLOYMENT}": record, "${TEST_AIM_ID}": aim_id}
        self.lookups = lookups
        self.calls: list[str] = []

    def get_variable_value(self, name: str, default: Any = None) -> Any:
        return self.variables.get(name, default)

    def set_suite_variable(self, name: str, value: Any) -> None:
        self.variables[name] = value

    def set_test_variable(self, name: str, value: Any) -> None:
        self.variables[name] = value

    def log(self, message: str) -> None:
        pass

    def run_keyword(self, name: str, *args: Any) -> Any:
        self.calls.append(name)
        if name == "Get Project Namespace":
            return "ns"
        if name == "Get AIM Service By ID":
            return self.lookups.pop(0)
        if name == "The shared served-adapter deployment lookup is conclusive":
            return shared.conclusive_lookup(*args)
        return None

    def wait_until_keyword_succeeds(self, timeout: str, interval: str, name: str, *args: Any) -> Any:
        while True:
            try:
                return self.run_keyword(name, *args)
            except AssertionError:
                if not self.lookups:
                    raise


@pytest.fixture
def robot(monkeypatch: pytest.MonkeyPatch) -> Callable[..., _Robot]:
    def install(record: dict | None, lookups: list[_Response], aim_id: str | None = None) -> _Robot:
        stand_in = _Robot(record, lookups, aim_id)
        monkeypatch.setattr(shared, "_builtin", lambda: stand_in)
        return stand_in

    return install


def test_a_transient_lookup_failure_is_asked_again_and_the_running_deployment_reused(
    robot: Callable[..., _Robot],
) -> None:
    stand_in = robot(RECORD, [_Response(503), _Response(502), _Response(200, "Running")])

    assert shared.reuse_if_still_running() is True
    assert "Recorded AIM deployment is removed" not in stand_in.calls
    assert stand_in.variables["${TEST_AIM_ID}"] == RECORD["id"]


def test_a_lookup_that_keeps_failing_fails_the_scenario_and_keeps_the_deployment(robot: Callable[..., _Robot]) -> None:
    stand_in = robot(RECORD, [_Response(503), _Response(504)])

    with pytest.raises(AssertionError):
        shared.reuse_if_still_running()
    assert "Recorded AIM deployment is removed" not in stand_in.calls
    assert stand_in.variables["${SHARED_SERVED_ADAPTER_DEPLOYMENT}"] == RECORD


@pytest.mark.parametrize("lookup", [_Response(404), _Response(200, "Degraded")], ids=["gone", "stopped-running"])
def test_a_shared_deployment_that_is_gone_or_stopped_is_removed_and_replaced(
    robot: Callable[..., _Robot], lookup: _Response
) -> None:
    stand_in = robot(RECORD, [lookup])

    assert shared.reuse_if_still_running() is False
    assert "Recorded AIM deployment is removed" in stand_in.calls
    assert stand_in.variables["${SHARED_SERVED_ADAPTER_DEPLOYMENT}"] is None


def test_teardown_leaves_the_deployment_the_suite_shares(robot: Callable[..., _Robot]) -> None:
    stand_in = robot(RECORD, [], aim_id=RECORD["id"])

    shared.remove_own_unless_shared()

    assert stand_in.calls == []


@pytest.mark.parametrize(
    ("record", "aim_id"),
    [(None, "svc-2"), (RECORD, "svc-2")],
    ids=["failed-before-anything-was-shared", "failed-with-its-own-deployment"],
)
def test_teardown_removes_a_deployment_that_never_became_shared(
    robot: Callable[..., _Robot], record: dict | None, aim_id: str
) -> None:
    stand_in = robot(record, [], aim_id=aim_id)

    shared.remove_own_unless_shared()

    assert stand_in.calls == [OWN_REMOVAL]


_FRESH = {
    "${TEST_AIM_ID}": "svc-new",
    "${TEST_DEPLOYED_SERVICE_NAME}": "aim-svc-new",
    "${TEST_SERVABLE_ADAPTER_NAME}": "servable",
    "${TEST_SERVABLE_ADAPTER_DISPLAY_NAME}": "Servable",
}
_DEPLOY_STEPS = [
    "The model is deployed with a compatible adapter and a maximum LoRA rank",
    "The deployment should become ready and serve the adapter",
]


@pytest.mark.parametrize("record", [None, RECORD], ids=["nothing-shared-yet", "shared-one-gone"])
def test_without_a_running_shared_deployment_a_fresh_one_is_deployed_and_shared(
    robot: Callable[..., _Robot], record: dict | None
) -> None:
    stand_in = robot(record, [_Response(404)])
    stand_in.variables.update(_FRESH)

    shared.reuse_or_deploy_and_share()

    assert [call for call in stand_in.calls if call in _DEPLOY_STEPS] == _DEPLOY_STEPS
    assert stand_in.variables["${TEST_ADAPTER_NAME}"] == "servable"
    assert stand_in.variables["${TEST_ADAPTER_DISPLAY_NAME}"] == "Servable"
    assert stand_in.variables["${SHARED_SERVED_ADAPTER_DEPLOYMENT}"] == {
        "id": "svc-new",
        "name": "aim-svc-new",
        "namespace": "ns",
        "adapter": "servable",
        "adapter_display_name": "Servable",
    }


def test_a_running_shared_deployment_is_reused_without_deploying(robot: Callable[..., _Robot]) -> None:
    stand_in = robot(RECORD, [_Response(200, "Running")])

    shared.reuse_or_deploy_and_share()

    assert not set(_DEPLOY_STEPS) & set(stand_in.calls)
    assert stand_in.variables["${TEST_AIM_ID}"] == RECORD["id"]
    assert stand_in.variables["${TEST_DEPLOYED_SERVICE_NAME}"] == RECORD["name"]
    assert stand_in.variables["${TEST_ADAPTER_NAME}"] == RECORD["adapter"]
    assert stand_in.variables["${TEST_ADAPTER_DISPLAY_NAME}"] == RECORD["adapter_display_name"]
    assert stand_in.variables["${SHARED_SERVED_ADAPTER_DEPLOYMENT}"] == RECORD
