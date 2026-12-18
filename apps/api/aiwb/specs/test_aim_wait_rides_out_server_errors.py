# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""The AIM Running-wait rides out a dropped Kubernetes call inside aiwb-api, but not a broken API.

aiwb-api answers HTTP 500 when its own Kubernetes API call is reset; the next poll succeeds. One
such 500 must not mark a shared AIM unavailable for the rest of the suite, while a 500 that repeats
on every poll is a real API failure and must still end the wait long before its deadline.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

from robot.running import TestSuite as RobotTestSuite
from robot.running.resourcemodel import ResourceFile as RobotResourceFile

AIMS_RESOURCE = Path(__file__).parent / "resources" / "aiwb_aims.resource"
WAIT = "Wait for AIM workload to reach state"
ONCE_PER_SUITE = "Wait for the AIM once per suite"
METADATA = {"name": "aim-1", "namespace": "ns"}
RUNNING = {"status": {"status": "Running"}, "metadata": METADATA}
PENDING = {"status": {"status": "Pending"}, "metadata": METADATA}


def _response(status: int, body: dict | None = None) -> str:
    """A Robot inline-Python expression building a response object the wait can read."""
    text = json.dumps(body) if body is not None else "kube API: Connection reset by peer"
    return f"${{{{ types.SimpleNamespace(status_code={status}, text={text!r}, json=lambda: {body!r}) }}}}"


def _run_waits(
    *tests: tuple[int | dict, ...], once_per_suite: bool = False, timeout: str = "60", cap: int = 12
) -> list[dict]:
    """Runs one Robot test per entry of ``tests``, each waiting for the AIM while aiwb-api gives
    that entry's answers in turn and then Running forever. Returns each test's polls and error.

    An int answer is an error status with a plain-text body; a dict is a 200 with that body. With
    ``once_per_suite`` the tests go through the suite's shared wait, which remembers failures.
    """
    resource = RobotResourceFile.from_file_system(AIMS_RESOURCE)
    suite = RobotTestSuite(name="AIM wait")
    suite.resource.imports.library("Collections")
    suite.resource.imports.library("AIMWaitMemo")
    suite.resource.variables.create("${AIWB_API_UNREACHABLE}", ["aiwb-api unreachable"])
    suite.resource.variables.create("${TEST_AIM_NAME}", ["model-1"])
    for name in (WAIT, ONCE_PER_SUITE, "Report tolerated gateway errors"):
        suite.resource.keywords.append(next(kw for kw in resource.keywords if kw.name == name).deepcopy())
    running = suite.resource.keywords.create(name="Wait for AIM workload to be running")
    running.body.create_keyword(
        WAIT, args=["Running", f"timeout={timeout}", "interval=0.01", f"max_transient_errors={cap}"]
    )
    suite.resource.keywords.create(name="Create api session", args=["${app}"]).body.create_keyword("No Operation")
    for name in ("AIM pods should not be in a terminal image or crash state", "AIM Model Download Should Not Be Stuck"):
        suite.resource.keywords.create(name=name, args=["${name}", "${namespace}"]).body.create_keyword("No Operation")
    get = suite.resource.keywords.create(name="Get AIM Service By ID", args=["${id}", "${expected_status}=200"])
    get.body.create_keyword("Append To List", args=["${POLLS}", "poll"])
    get.body.create_keyword(
        "Set Test Variable", args=["${response}", "${{ $RESPONSES.pop(0) if $RESPONSES else $RUNNING_RESPONSE }}"]
    )
    get.body.create_return(["${response}"])

    for number, answers in enumerate(tests):
        test = suite.tests.create(name=f"wait {number}")
        test.body.create_keyword("Set Test Variable", args=["${POLLS}", "${{ [] }}"])
        test.body.create_keyword("Set Test Variable", args=["${ERROR}", "${None}"])
        test.body.create_keyword("Set Test Variable", args=["${TEST_AIM_ID}", "svc-1"])
        test.body.create_keyword("Set Test Variable", args=["${RUNNING_RESPONSE}", _response(200, RUNNING)])
        test.body.create_keyword("Set Test Variable", args=["${RESPONSES}", "${{ [] }}"])
        for answer in answers:
            response = _response(200, answer) if isinstance(answer, dict) else _response(answer)
            test.body.create_keyword("Append To List", args=["${RESPONSES}", response])
        attempt = test.body.create_try()
        waiting = attempt.body.create_branch("TRY")
        if once_per_suite:
            waiting.body.create_keyword(ONCE_PER_SUITE, args=["svc-1"])
        else:
            waiting.body.create_keyword(
                WAIT, args=["Running", f"timeout={timeout}", "interval=0.01", f"max_transient_errors={cap}"]
            )
        attempt.body.create_branch("EXCEPT", assign="${message}").body.create_keyword(
            "Set Test Variable", args=["${ERROR}", "${message}"]
        )
        test.body.create_keyword(
            "Set Suite Metadata",
            args=[f"observed {number}", "${{ json.dumps({'polls': len($POLLS), 'error': $ERROR}) }}"],
        )
    result = suite.run(
        output=None,
        log=None,
        report=None,
        stdout=io.StringIO(),
        pythonpath=[str(AIMS_RESOURCE.parent.parent / "libraries")],
    )
    for test in result.suite.tests:
        assert test.status == "PASS", test.message
    return [json.loads(result.suite.metadata[f"observed {number}"]) for number in range(len(tests))]


def _run_wait(*answers: int | dict) -> dict:
    (observed,) = _run_waits(answers)
    return observed


CAP = 12  # the wait's default max_transient_errors


def test_one_server_error_is_ridden_out():
    observed = _run_wait(500)

    assert observed == {"polls": 2, "error": None}


def test_server_and_gateway_errors_interleaved_are_ridden_out():
    observed = _run_wait(500, 503, 500, 503, 500)

    assert observed == {"polls": 6, "error": None}


def test_errors_that_keep_coming_end_the_wait_at_the_cap_with_the_body():
    observed = _run_wait(*[500] * (CAP + 5))

    assert observed["polls"] == CAP
    assert f"failed {CAP} polls in a row" in observed["error"]
    assert "Connection reset by peer" in observed["error"]


def test_a_real_answer_between_errors_resets_the_run():
    observed = _run_wait(*[500] * (CAP - 1), PENDING, *[502] * (CAP - 1))

    assert observed == {"polls": 2 * CAP, "error": None}


def test_other_client_errors_still_fail_at_once():
    observed = _run_wait(403)

    assert observed["polls"] == 1
    assert "HTTP 403" in observed["error"]


def test_an_aiwb_api_outage_is_not_remembered_against_the_aim():
    """The cap ends the wait, but the next test of the suite waits again and finds the AIM Running."""
    outage, recovered = _run_waits(tuple([500] * CAP), (), once_per_suite=True)

    assert outage["polls"] == CAP
    assert "aiwb-api unreachable" in outage["error"]
    assert recovered == {"polls": 1, "error": None}


def test_an_aim_that_did_not_start_is_still_remembered():
    failed, later = _run_waits(({"status": {"status": "Failed"}, "metadata": METADATA},), (), once_per_suite=True)

    assert failed["polls"] == 1 and "failed to start" in failed["error"]
    assert later["polls"] == 0 and "not waiting again" in later["error"]


def test_an_outage_still_running_at_the_deadline_is_not_remembered_against_the_aim():
    """The deadline, not the cap, ends this wait, but it ends as an outage and the next test waits again."""
    outage, recovered = _run_waits(tuple([503] * 200), (), once_per_suite=True, timeout="0.5", cap=1000)

    assert 0 < outage["polls"] < 200, "200 polls take at least 2 s, so the 0.5 s deadline comes first"
    assert "aiwb-api unreachable" in outage["error"] and "timed out" in outage["error"]
    assert recovered["error"] is None


def test_a_deadline_with_no_outage_is_still_a_timeout():
    (observed,) = _run_waits(tuple([{"status": {"status": "Pending"}, "metadata": METADATA}] * 50), timeout="0.04")

    assert observed["error"].startswith("Timeout waiting for AIM workload")
