# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Tests for when "AIM is deployed and running" may use an AIM service that is already deployed.

Redeploying costs minutes per test, so a service already serving what the test selected must be
reused; a service serving something else must not be, or the test runs against the wrong profile.
"""

import io
import json
import sys
from pathlib import Path

import pytest

# Aliased so pytest does not try to collect the Robot classes as tests.
from robot.running import ResourceFile as RobotResourceFile
from robot.running import TestSuite as RobotTestSuite
from robot.running.resourcemodel import UserKeyword

LIBRARIES = Path(__file__).parent / "libraries"
AIMS_RESOURCE = Path(__file__).parent / "resources" / "aiwb_aims.resource"
CUSTOM_MODELS_RESOURCE = Path(__file__).parent / "resources" / "aiwb_custom_models.resource"
sys.path.insert(0, str(LIBRARIES))

from AIMModelHelper import existing_aim_service_action, existing_unnamed_aim_service_action  # noqa: E402
from AIMRunningWaitBudget import AIMRunningWaitBudget  # noqa: E402
from WorkspaceStatusWait import wait_for_status  # noqa: E402

PINNED = "model-8b-1gpu"


def _service(status: str, profile: dict | None) -> dict:
    spec: dict = {"model": {"name": "model-8b"}}
    if profile is not None:
        spec["profile"] = profile
    return {"id": "svc-1", "spec": spec, "status": {"status": status}}


def test_running_service_pinned_to_the_selected_profile_is_reused() -> None:
    assert existing_aim_service_action(_service("Running", {"name": PINNED}), PINNED) == "reuse"


def test_starting_service_pinned_to_the_selected_profile_is_waited_for() -> None:
    assert existing_aim_service_action(_service("Starting", {"name": PINNED}), PINNED) == "wait"
    assert existing_aim_service_action(_service("Pending", {"name": PINNED}), PINNED) == "wait"


def test_service_pinned_to_another_profile_of_the_model_is_replaced() -> None:
    service = _service("Running", {"name": "model-8b-cpu-epyc"})

    assert existing_aim_service_action(service, PINNED) == "replace"


def test_service_pinned_to_the_selected_profile_with_runtime_overrides_is_replaced() -> None:
    service = _service("Running", {"name": PINNED})
    service["spec"]["profileOverrides"] = {"acceleratorCount": 2, "engineArgs": {"max-model-len": 8192}}

    assert existing_aim_service_action(service, PINNED) == "replace"


@pytest.mark.parametrize(
    "profile",
    [None, {"selector": {"precision": "fp8"}}],
    ids=["auto-resolved", "selector"],
)
def test_service_deployed_without_a_pin_does_not_satisfy_a_pinned_selection(profile: dict | None) -> None:
    assert existing_aim_service_action(_service("Running", profile), PINNED) == "replace"


def test_broken_service_is_replaced_even_when_pinned_to_the_selected_profile() -> None:
    assert existing_aim_service_action(_service("Failed", {"name": PINNED}), PINNED) == "replace"


def test_without_a_pinned_profile_any_running_service_for_the_model_is_reused() -> None:
    service = _service("Running", {"name": "model-8b-cpu-epyc"})

    assert existing_aim_service_action(service, None) == "reuse"
    assert existing_aim_service_action(service, "") == "reuse"


# -- A test that needs a deployment without a custom name ------------------------------------------


def test_running_default_deployment_is_reused_by_a_test_that_needs_no_custom_name() -> None:
    assert existing_unnamed_aim_service_action(_service("Running", None), None) == "reuse"


def test_starting_default_deployment_is_waited_for_by_a_test_that_needs_no_custom_name() -> None:
    assert existing_unnamed_aim_service_action(_service("Starting", None), None) == "wait"


def test_deployment_with_a_custom_name_is_replaced_for_a_test_that_needs_none() -> None:
    service = _service("Running", None)
    service["metadata"] = {"annotations": {"aiwb.apps.eai.amd.com/display-name": "My deployment"}}

    assert existing_unnamed_aim_service_action(service, None) == "replace"


@pytest.mark.parametrize(
    "change",
    [
        {"minReplicas": 2, "maxReplicas": 3},
        {"replicas": 2},
        {"autoScaling": {"metrics": []}},
        {"adapters": [{"name": "adapter-a"}]},
        {"adapterMode": "dynamic"},
        {"profileOverrides": {"engineArgs": {"max-model-len": 8192}}},
    ],
    ids=["scaled", "replicas", "autoscaling", "adapters", "dynamic-adapters", "overrides"],
)
def test_deployment_another_test_changed_is_replaced_for_a_test_that_needs_the_default(change: dict) -> None:
    service = _service("Running", None)
    service["spec"].update(change)

    assert existing_unnamed_aim_service_action(service, None) == "replace"


def test_default_deployment_the_engine_marked_static_is_reused() -> None:
    service = _service("Running", None)
    service["spec"]["adapterMode"] = "static"

    assert existing_unnamed_aim_service_action(service, None) == "reuse"


def test_default_deployment_with_one_replica_bounds_is_reused() -> None:
    service = _service("Running", None)
    service["spec"].update({"replicas": 1, "minReplicas": 1, "maxReplicas": 1})

    assert existing_unnamed_aim_service_action(service, None) == "reuse"


def test_default_deployment_still_honours_the_pinned_profile() -> None:
    assert existing_unnamed_aim_service_action(_service("Running", {"name": PINNED}), PINNED) == "reuse"
    assert existing_unnamed_aim_service_action(_service("Running", {"name": "model-8b-cpu-epyc"}), PINNED) == "replace"


# -- The keyword itself ------------------------------------------------------------------------
#
# The body of "AIM is deployed and running" is run exactly as the resource file defines it, in a suite
# that stands in for the cluster: every keyword it calls to look up, remove, deploy or wait for a
# service is replaced by one that only records the call. What is observed is what a test would
# pay for -- whether the AIM already in the project is torn down and deployed again.

_ENSURE_KEYWORD = "An AIM is ensured deployed and running"
_UNNAMED_KEYWORD = "AIM deployment without custom deployment name is running"

# Stand-ins for everything the keyword calls. Those that would touch the cluster record the call.
_STAND_INS: dict[str, tuple[list[str], list[tuple[str, ...]]]] = {
    "An AIM exists in system": ([], [("No Operation",)]),
    "Get Project Namespace": ([], [("RETURN", "project-ns")]),
    "The project keeps its GPUs for a deployment the suite reuses": (
        ["${deployment_id}", "${namespace}"],
        [("Append To List", "${KEPT}", "${TEST_NAME}")],
    ),
    "Find Existing AIM Service": (["${namespace}", "${model}"], [("RETURN", "${EXISTING}")]),
    "Undeploy AIM": (
        ["${service_id}", "${namespace}", "${expected_status}=any"],
        [("Append To List", "${CALLS}", "undeploy ${service_id}")],
    ),
    "Wait for AIM workload to reach state": (
        ["${state}", "${timeout}=1200"],
        [
            ("Append To List", "${CALLS}", "wait until ${state}"),
            ("Append To List", "${TIMEOUTS}", "${timeout}"),
        ],
    ),
    "AIM is deployed": ([], [("Append To List", "${CALLS}", "deploy")]),
    "Valid AIM deploy data is prepared": ([], [("RETURN", "${{ {'profileName': 'p'} }}")]),
    "Deploy AIM": (
        ["${model}", "${data}", "${namespace}", "${expected_status}=any"],
        [
            ("Append To List", "${CALLS}", "deploy ${model} in ${namespace} expecting ${expected_status}"),
            ("RETURN", "${{ types.SimpleNamespace(json=lambda: {'id': 'svc-new'}) }}"),
        ],
    ),
    "AIM deployment is recorded as created by this suite": (
        ["${service_id}", "${namespace}"],
        [("Append To List", "${CALLS}", "record ${service_id}")],
    ),
}


def _suite_for(
    name: str, existing: dict | None, pinned: str | None, wait_fails: bool, tests: int, keyword: str = _ENSURE_KEYWORD
) -> RobotTestSuite:
    """A suite of ``tests`` separate Robot tests, each running the real ``keyword`` once, against a stood-in cluster."""
    ensure = _keyword(AIMS_RESOURCE, keyword)
    suite = RobotTestSuite(name=name)
    suite.resource.imports.library("Collections")
    suite.resource.imports.library("AIMModelHelper")
    suite.resource.imports.library("AIMWaitMemo")
    suite.resource.imports.library("AIMRunningWaitBudget")
    suite.resource.keywords.append(ensure.deepcopy())
    suite.resource.keywords.append(_keyword(AIMS_RESOURCE, "Wait for the AIM once per suite").deepcopy())
    suite.resource.keywords.append(_keyword(AIMS_RESOURCE, "Wait for AIM workload to be running").deepcopy())
    for keyword_name, (args, steps) in _STAND_INS.items():
        stand_in = suite.resource.keywords.create(name=keyword_name, args=args)
        for step in steps:
            if step[0] == "RETURN":
                stand_in.body.create_return([step[1]])
            else:
                stand_in.body.create_keyword(step[0], args=list(step[1:]))
    if wait_fails:
        waiting = next(kw for kw in suite.resource.keywords if kw.name == "Wait for AIM workload to reach state")
        branch = waiting.body.create_if().body.create_branch("IF", "True")
        branch.body.create_keyword("Fail", args=["Timeout waiting for AIM workload to reach Running status."])

    prepare = suite.resource.keywords.create(name="Prepare suite")
    for variable, value in (
        ("${CALLS}", "${{ [] }}"),
        ("${ERRORS}", "${{ [] }}"),
        ("${TIMEOUTS}", "${{ [] }}"),
        ("${KEPT}", "${{ [] }}"),
        ("${EXISTING}", f"${{{{ {existing!r} }}}}"),
        ("${TEST_AIM_PROFILE_NAME}", f"${{{{ {pinned!r} }}}}"),
        ("${TEST_AIM_NAME}", "model-8b"),
        ("${AIWB_API_UNREACHABLE}", "aiwb-api unreachable"),
        ("${AIM_ID}", ""),
        ("${DISPLAY_NAME}", "unset"),
    ):
        prepare.body.create_keyword("Set Suite Variable", args=[variable, value])
    suite.setup.config(name="Prepare suite")
    for number in range(tests):
        test = suite.tests.create(name=f"ensure {number}")
        test.body.create_keyword("Set Test Variable", args=["${TEST_AIM_ID}", "${None}"])
        test.body.create_keyword("Set Test Variable", args=["${TEST_AIM_DEPLOY_DISPLAY_NAME}", "custom-name"])
        attempt = test.body.create_try()
        attempt.body.create_branch("TRY").body.create_keyword(keyword)
        attempt.body[-1].body.create_keyword("Append To List", args=["${ERRORS}", ""])
        attempt.body.create_branch("EXCEPT", assign="${message}").body.create_keyword(
            "Append To List", args=["${ERRORS}", "${message}"]
        )
        test.body.create_keyword("Set Suite Variable", args=["${AIM_ID}", "${TEST_AIM_ID}"])
        test.body.create_keyword("Set Suite Variable", args=["${DISPLAY_NAME}", "${TEST_AIM_DEPLOY_DISPLAY_NAME}"])
    # Results with output=None carry no log messages, so the observation leaves through suite metadata.
    report = suite.resource.keywords.create(name="Report suite")
    report.body.create_keyword(
        "Set Suite Metadata",
        args=[
            "observed",
            "${{ json.dumps({'calls': $CALLS, 'aim_id': $AIM_ID, 'display_name': $DISPLAY_NAME, 'errors': $ERRORS, "
            "'timeouts': $TIMEOUTS, 'kept': $KEPT}) }}",
        ],
    )
    suite.teardown.config(name="Report suite")
    return suite


def _run_ensure_keyword(
    existing: dict | None,
    pinned: str | None,
    *,
    wait_fails: bool = False,
    tests: int = 1,
    suites: int = 1,
    errors: list[str] | None = None,
    calls_per_suite: list[list[str]] | None = None,
    timeouts: list[int] | None = None,
    keyword: str = _ENSURE_KEYWORD,
    display_names: list[str] | None = None,
    kept: list[str] | None = None,
) -> tuple[list[str], str]:
    """Run the real keyword in ``tests`` separate Robot tests of each of ``suites`` sibling suites.

    Tests of one suite share the suite's memory of failed waits; sibling suites do not. ``wait_fails`` makes every wait
    for Running fail. Every attempt's failure message (empty for a success) is appended to ``errors`` in run order; when
    the wait does not fail, an attempt that failed anyway fails the harness, so a keyword that records its call and then
    breaks cannot pass as a success.
    """
    root = RobotTestSuite(name="Ensure AIM")
    for number in range(suites):
        root.suites.append(_suite_for(f"Suite {number}", existing, pinned, wait_fails, tests, keyword))
    result = root.run(output=None, log=None, report=None, stdout=io.StringIO(), pythonpath=[str(LIBRARIES)])
    calls: list[str] = []
    aim_id = ""
    for child in result.suite.suites:
        assert child.status == "PASS", child.message
        assert all(t.status == "PASS" for t in child.tests), [t.message for t in child.tests]
        observed = json.loads(child.metadata["observed"])
        if not wait_fails:
            assert not any(observed["errors"]), f"the keyword failed where it should succeed: {observed['errors']}"
        calls.extend(observed["calls"])
        aim_id = observed["aim_id"]
        if calls_per_suite is not None:
            calls_per_suite.append(observed["calls"])
        if errors is not None:
            errors.extend(observed["errors"])
        if display_names is not None:
            display_names.append(observed["display_name"])
        if timeouts is not None:
            timeouts.extend(int(t) for t in observed["timeouts"])
        if kept is not None:
            kept.extend(observed["kept"])
    return calls, aim_id


def test_ensure_keyword_keeps_a_running_aim_pinned_to_the_selected_profile() -> None:
    calls, aim_id = _run_ensure_keyword(_service("Running", {"name": PINNED}), PINNED)

    assert calls == []
    assert aim_id == "svc-1"


def test_ensure_keyword_waits_for_a_starting_aim_pinned_to_the_selected_profile() -> None:
    calls, aim_id = _run_ensure_keyword(_service("Starting", {"name": PINNED}), PINNED)

    assert calls == ["wait until Running"]
    assert aim_id == "svc-1"


def test_ensure_keyword_replaces_an_aim_serving_another_profile_of_the_model() -> None:
    calls, _ = _run_ensure_keyword(_service("Running", {"name": "model-8b-cpu-epyc"}), PINNED)

    assert calls == ["undeploy svc-1", "wait until Deleted", "deploy", "wait until Running"]


def test_ensure_keyword_deploys_when_the_model_has_no_aim_yet() -> None:
    calls, _ = _run_ensure_keyword(None, PINNED)

    assert calls == ["deploy", "wait until Running"]


def test_a_later_test_of_the_suite_does_not_wait_again_for_an_aim_whose_wait_already_failed() -> None:
    # An AIM stuck Pending is found, still Pending, by every later test of the suite. Waiting for it again costs the
    # full deploy timeout each time, so the repeats must fail at once with the reason of the first wait. Each repeat is
    # a separate Robot test, so the memory has to outlive a test.
    errors: list[str] = []

    calls, _ = _run_ensure_keyword(
        _service("Pending", {"name": PINNED}), PINNED, wait_fails=True, tests=3, errors=errors
    )

    assert calls == ["wait until Running"]
    assert all(errors), "every test needing the AIM must fail, not pass or skip"
    assert "Timeout waiting for AIM workload to reach Running status." in errors[0]
    assert errors[1] == errors[2]
    assert "Timeout waiting for AIM workload to reach Running status." in errors[1]
    assert "svc-1" in errors[1]


def test_every_test_an_aim_that_never_started_fails_names_the_model_as_a_shared_prerequisite() -> None:
    # The nightly report groups these failures into one root cause, so the first wait and every repeat must name the
    # model in the same words, or one stuck model reads as a regression per test again.
    errors: list[str] = []

    _run_ensure_keyword(_service("Pending", {"name": PINNED}), PINNED, wait_fails=True, tests=3, errors=errors)

    assert all(error.startswith("Shared prerequisite 'AIM model-8b' is unavailable: ") for error in errors), errors


def test_another_suite_waits_for_the_same_aim_itself() -> None:
    # The memory belongs to the suite that saw the failure: a sibling suite that finds the same AIM has not waited
    # for it yet, and the AIM may be Running by then.
    errors: list[str] = []
    per_suite: list[list[str]] = []

    _run_ensure_keyword(
        _service("Pending", {"name": PINNED}),
        PINNED,
        wait_fails=True,
        tests=2,
        suites=2,
        errors=errors,
        calls_per_suite=per_suite,
    )

    assert per_suite == [["wait until Running"], ["wait until Running"]]
    assert all(errors)
    assert "not waiting again" not in errors[0] and "not waiting again" in errors[1]
    assert "not waiting again" not in errors[2] and "not waiting again" in errors[3]


def test_a_suite_still_waits_in_every_test_for_an_aim_that_has_not_failed() -> None:
    errors: list[str] = []

    calls, _ = _run_ensure_keyword(_service("Pending", {"name": PINNED}), PINNED, tests=2, errors=errors)

    assert calls == ["wait until Running", "wait until Running"]
    assert errors == ["", ""]


def _plain(status: str) -> dict:
    """A deployment made with no options, as the API returns it: annotations that are not a custom name."""
    service = _service(status, None)
    service["metadata"] = {"annotations": {"example.com/owner": "e2e"}}
    service["spec"].update({"replicas": 1, "adapterMode": "static"})
    return service


def _run_unnamed(existing: dict | None, pinned: str | None = None) -> tuple[list[str], str, str]:
    display_names: list[str] = []
    calls, aim_id = _run_ensure_keyword(existing, pinned, keyword=_UNNAMED_KEYWORD, display_names=display_names)
    return calls, aim_id, display_names[0]


_FRESH_DEPLOY = ["deploy model-8b in project-ns expecting 202", "record svc-new", "wait until Running"]


def test_unnamed_keyword_reuses_a_running_deployment_made_with_no_options() -> None:
    calls, aim_id, display_name = _run_unnamed(_plain("Running"))

    assert calls == []
    assert aim_id == "svc-1"
    assert display_name == ""


def test_unnamed_keyword_waits_for_a_starting_deployment_made_with_no_options() -> None:
    calls, aim_id, _ = _run_unnamed(_plain("Starting"))

    assert calls == ["wait until Running"]
    assert aim_id == "svc-1"


def test_unnamed_keyword_replaces_a_deployment_with_a_custom_name() -> None:
    named = _plain("Running")
    named["metadata"]["annotations"]["aiwb.apps.eai.amd.com/display-name"] = "my-model"

    calls, aim_id, display_name = _run_unnamed(named)

    assert calls == ["undeploy svc-1", "wait until Deleted", *_FRESH_DEPLOY]
    assert aim_id == "svc-new"
    assert display_name == ""


def test_unnamed_keyword_deploys_when_the_model_has_no_deployment_yet() -> None:
    calls, aim_id, display_name = _run_unnamed(None)

    assert calls == _FRESH_DEPLOY
    assert aim_id == "svc-new"
    assert display_name == ""


def test_unnamed_keyword_does_not_wait_again_for_a_fresh_deployment_whose_wait_failed() -> None:
    # The fresh deployment is found, still Starting, by the next test of the suite, which must fail
    # at once with the first wait's reason instead of waiting out the deploy timeout again.
    errors: list[str] = []

    calls, _ = _run_ensure_keyword(None, None, keyword=_UNNAMED_KEYWORD, wait_fails=True, tests=2, errors=errors)

    assert calls.count("wait until Running") == 1
    assert all(errors)
    assert "not waiting again" in errors[1]


def test_any_annotation_other_than_a_custom_name_keeps_a_deployment_reusable() -> None:
    assert existing_unnamed_aim_service_action(_plain("Running"), None) == "reuse"


@pytest.mark.parametrize("field", ["replicas", "minReplicas", "maxReplicas"])
def test_a_deployment_scaled_on_any_single_replica_field_is_replaced(field: str) -> None:
    service = _plain("Running")
    service["spec"][field] = 2

    assert existing_unnamed_aim_service_action(service, None) == "replace"


# -- Finding the deployed AIM ------------------------------------------------------------------


def _keyword(resource: Path, name: str) -> UserKeyword:
    return next(kw for kw in RobotResourceFile.from_file_system(resource).keywords if kw.name == name)


def _find_existing(deployed: list[dict], model: str, keyword: str = "Find Existing AIM Service") -> dict | None:
    """Run the real lookup ``keyword`` against a project listing ``deployed``, paged as the API pages."""
    suite = RobotTestSuite(name="Find AIM")
    suite.resource.imports.library("Collections")
    suite.resource.keywords.append(_keyword(AIMS_RESOURCE, "Find Existing AIM Service").deepcopy())
    if keyword != "Find Existing AIM Service":
        suite.resource.keywords.append(_keyword(CUSTOM_MODELS_RESOURCE, keyword).deepcopy())
    # The API's defaults: page 1, ten per page, at most a hundred.
    listing = suite.resource.keywords.create(
        name="List AIM Services",
        args=["${namespace}", "${expected_status}=any", "${page}=1", "${page_size}=10"],
    )
    listing.body.create_return(
        [
            "${{ types.SimpleNamespace(json=lambda d=$DEPLOYED, p=int($page), s=min(int($page_size), 100): "
            "{'data': d[(p - 1) * s : p * s], 'pagination': {'total': len(d)}}) }}"
        ]
    )
    test = suite.tests.create(name="find")
    test.body.create_keyword("Set Suite Variable", args=["${DEPLOYED}", f"${{{{ {deployed!r} }}}}"])
    test.body.create_keyword(keyword, args=["project-ns", model], assign=["${found}"])
    test.body.create_keyword("Set Suite Metadata", args=["observed", "${{ json.dumps($found) }}"])

    result = suite.run(output=None, log=None, report=None, stdout=io.StringIO())
    executed = result.suite.tests[0]
    assert executed.status == "PASS", executed.message
    return json.loads(result.suite.metadata["observed"])


def _other_model_services(count: int) -> list[dict]:
    return [{"id": f"other-{i}", "spec": {"model": {"name": f"other-model-{i}"}}} for i in range(count)]


def test_aim_listed_beyond_the_first_pages_is_found() -> None:
    target = {"id": "svc-1", "spec": {"model": {"name": "model-8b"}}}

    assert _find_existing([*_other_model_services(140), target], "model-8b") == target


def test_model_without_a_deployed_aim_is_reported_absent() -> None:
    assert _find_existing(_other_model_services(140), "model-8b") is None


def test_custom_model_deployment_listed_beyond_the_first_pages_is_found() -> None:
    """Missing it would deploy a second copy of the custom model and exhaust the project's GPU quota."""
    target = {"id": "svc-whisper", "spec": {"model": {"name": "whisper-custom"}}}

    found = _find_existing([*_other_model_services(140), target], "whisper-custom", "Find Existing Custom AIM Service")
    assert found == target


def test_after_one_wait_timed_out_other_suites_wait_only_a_short_grace_period() -> None:
    # The cause of an AIM that never reaches Running is usually the cluster, so every further suite paying the full
    # 20 minutes is how a lane outlives its time bound.
    timeouts: list[int] = []

    _run_ensure_keyword(_service("Pending", {"name": PINNED}), PINNED, wait_fails=True, suites=3, timeouts=timeouts)

    assert timeouts == [1200, 300, 300]


# -- Workspace wait -----------------------------------------------------------------------------


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _wait(statuses: list[str], *, timeout: float = 1200, expected: str = "Running") -> float:
    """Run the wait against a workload reporting ``statuses`` one per poll (the last repeats); return elapsed seconds."""
    clock = _Clock()
    polls = iter(statuses)
    last = [statuses[-1]]

    def read() -> str:
        return next(polls, last[0])

    wait_for_status(read, expected, timeout, 10, clock=clock, sleep=clock.sleep)
    return clock.now


def test_workspace_wait_gives_up_once_the_workspace_has_stayed_failed() -> None:
    clock = _Clock()

    with pytest.raises(AssertionError, match="Failed for 180s"):
        wait_for_status(lambda: "Failed", "Running", 1200, 10, clock=clock, sleep=clock.sleep)

    assert clock.now == 180


def test_workspace_wait_survives_a_failed_status_that_recovers() -> None:
    assert _wait(["Pending"] + ["Failed"] * 5 + ["Running"]) == 60


def test_workspace_wait_times_out_on_a_workspace_that_never_gets_there() -> None:
    with pytest.raises(AssertionError, match="Timed out after 100s.*last status 'Pending'"):
        _wait(["Pending"], timeout=100)


def test_workspace_wait_retries_unreadable_polls() -> None:
    clock = _Clock()
    calls = iter(["unreadable", "Running"])

    def read() -> str:
        value = next(calls)
        if value == "unreadable":
            raise RuntimeError("404")
        return value

    wait_for_status(read, "Running", 100, 10, clock=clock, sleep=clock.sleep)

    assert clock.now == 10


@pytest.mark.parametrize("signal", ["dont_continue", "skip"])
def test_workspace_wait_does_not_swallow_robots_stop_signals(signal: str) -> None:
    # A test timeout, fatal error or skip raised from a poll must end the wait, not be retried as an unreadable poll.
    clock = _Clock()
    polls: list[int] = []

    class RobotStop(Exception):
        pass

    def read() -> str:
        polls.append(1)
        stop = RobotStop("stop")
        setattr(stop, signal, True)
        raise stop

    with pytest.raises(RobotStop):
        wait_for_status(read, "Running", 1200, 10, clock=clock, sleep=clock.sleep)

    assert len(polls) == 1


def test_a_direct_caller_of_the_running_wait_shares_the_run_wide_budget() -> None:
    # The UI lanes call the shared waiter without the once-per-suite helper, so the budget must live in the waiter.
    root = RobotTestSuite(name="Direct waits")
    for number in range(2):
        suite = _suite_for(f"Suite {number}", None, None, True, 1)
        suite.tests[0].body.clear()
        suite.tests[0].body.create_try().body.create_branch("TRY").body.create_keyword(
            "Wait for AIM workload to be running"
        )
        suite.tests[0].body[0].body.create_branch("EXCEPT", assign="${message}").body.create_keyword("No Operation")
        root.suites.append(suite)
    result = root.run(output=None, log=None, report=None, stdout=io.StringIO(), pythonpath=[str(LIBRARIES)])

    assert [json.loads(child.metadata["observed"])["timeouts"] for child in result.suite.suites] == [[1200], [300]]


def test_the_deployed_aim_reaches_running_step_shares_the_run_wide_budget() -> None:
    # custom_model_deploy.resource and others reach the wait through this step, not the shared waiter's own name.
    root = RobotTestSuite(name="Step waits")
    for number in range(2):
        suite = _suite_for(f"Suite {number}", None, None, True, 1)
        suite.resource.keywords.append(_keyword(AIMS_RESOURCE, "Deployed AIM reaches ${state} state").deepcopy())
        suite.tests[0].body.clear()
        attempt = suite.tests[0].body.create_try()
        attempt.body.create_branch("TRY").body.create_keyword("Deployed AIM reaches Running state")
        attempt.body.create_branch("EXCEPT", assign="${message}").body.create_keyword("No Operation")
        root.suites.append(suite)
    result = root.run(output=None, log=None, report=None, stdout=io.StringIO(), pythonpath=[str(LIBRARIES)])

    assert [json.loads(child.metadata["observed"])["timeouts"] for child in result.suite.suites] == [[1200], [300]]


def test_running_wait_budget_shrinks_only_after_a_timeout() -> None:
    budget = AIMRunningWaitBudget()
    assert budget.budget() == 1200

    budget.record_failure("AIM svc-1 failed to start. Status: Failed")
    assert budget.budget() == 1200

    budget.record_failure(
        "Timeout waiting for AIM workload to reach Running status. Last observation: status 'Pending'"
    )
    assert budget.budget() == 300


def test_no_aiwb_resource_waits_for_running_outside_the_run_wide_budget() -> None:
    # A direct call to the generic waiter with Running gets the full timeout every time, which is how a lane outlives
    # its time bound. Only the budgeted keyword itself, and the catalog lane that sets its own deploy timeout, may.
    allowed = {"aiwb_aims.resource", "aim_catalog.resource"}
    offenders = [
        f"{path.relative_to(Path(__file__).parent)}:{number}"
        for root in (Path(__file__).parent, Path(__file__).parents[3] / "ui" / "aiwb" / "specs")
        for path in root.rglob("*.resource")
        if path.name not in allowed
        for number, line in enumerate(path.read_text().splitlines(), 1)
        if line.split() and line.split()[:6] == ["Wait", "for", "AIM", "workload", "to", "reach"] and "Running" in line
    ]

    assert offenders == []


# -- Which projects keep their GPUs while other scenarios queue for the lane ---------------------------
#
# Only a project whose shared AIM is actually running keeps the GPUs it holds when a later test re-claims
# them; a project whose AIM never came up must wait its turn like any other, or it holds GPUs for nothing
# until the suite ends while a queued scenario starves.


@pytest.mark.parametrize(
    "existing",
    [_service("Running", {"name": PINNED}), _service("Starting", {"name": PINNED}), None],
    ids=["reused", "waited-for", "deployed"],
)
def test_a_project_whose_shared_aim_runs_keeps_its_gpus_for_later_tests(existing: dict | None) -> None:
    kept: list[str] = []

    _run_ensure_keyword(existing, PINNED, tests=2, kept=kept)

    assert kept == ["ensure 0", "ensure 1"]


def test_a_project_whose_shared_aim_never_runs_does_not_keep_its_gpus() -> None:
    kept: list[str] = []

    _run_ensure_keyword(None, PINNED, wait_fails=True, tests=2, kept=kept)

    assert kept == []


def test_a_project_whose_unnamed_aim_runs_keeps_its_gpus_for_later_tests() -> None:
    kept: list[str] = []

    _run_ensure_keyword(None, None, keyword=_UNNAMED_KEYWORD, kept=kept)

    assert kept == ["ensure 0"]


def test_a_project_whose_unnamed_aim_never_runs_does_not_keep_its_gpus() -> None:
    kept: list[str] = []

    _run_ensure_keyword(None, None, keyword=_UNNAMED_KEYWORD, wait_fails=True, kept=kept)

    assert kept == []
