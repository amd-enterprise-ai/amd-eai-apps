# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""One deployment serving a compatible adapter, shared by the LoRAs scenarios that only look at it.

Each of those scenarios would otherwise deploy the model, wait for a cold start and remove it
again. The first one deploys it and hands it to the suite; later ones reuse it while it is still
Running. Every other scenario starts without it, so it sees the project and its GPU quota exactly
as if each scenario had removed its own deployment, and a scenario that changes a deployment never
runs against the shared one.

The API and cluster calls stay in the Robot keywords this library runs; it holds the decisions.
"""

from collections.abc import Iterable, Mapping
from typing import Any

from robot.api.deco import keyword
from robot.libraries.BuiltIn import BuiltIn

# Scenarios carrying this tag only look at a deployment serving a compatible adapter.
SHARES_TAG = "shares-served-adapter-deployment"
_RECORD = "${SHARED_SERVED_ADAPTER_DEPLOYMENT}"
_RUNNING = "Running"
_GONE = 404
REUSE = "reuse"
REPLACE = "replace"
UNKNOWN = "unknown"
# A gateway hiccup must not cost the shared deployment: the lookup is asked again for this long
# before the scenario fails, and the deployment is left alone either way.
_LOOKUP_TIMEOUT = "1 min"
_LOOKUP_INTERVAL = "5 sec"


def lookup_outcome(status_code: int, service: Mapping[str, Any] | None) -> str:
    """What one lookup of the shared deployment says about it: reuse it while it runs, replace it
    once it is gone or has stopped running, and nothing yet for any other answer (a gateway or
    server error), which says nothing about the deployment itself."""
    if status_code == _GONE:
        return REPLACE
    if status_code != 200:
        return UNKNOWN
    return REUSE if ((service or {}).get("status") or {}).get("status") == _RUNNING else REPLACE


def shares(tags: Iterable[str]) -> bool:
    return SHARES_TAG in tags


def is_shared(record: Mapping[str, str] | None, aim_id: str | None) -> bool:
    return record is not None and aim_id is not None and record["id"] == aim_id


def _builtin() -> BuiltIn:
    return BuiltIn()


def _record() -> dict[str, str] | None:
    return _builtin().get_variable_value(_RECORD)


@keyword("The shared served-adapter deployment is reused if still running")
def reuse_if_still_running() -> bool:
    """Points this scenario at the shared deployment and its adapter when it is still Running, and
    returns whether it did. A shared deployment that is gone or no longer Running is removed first,
    so the scenario deploys a fresh one in its place. One that cannot be looked up keeps its record
    and is never removed: the scenario fails instead."""
    builtin = _builtin()
    record = _record()
    if record is None:
        return False
    outcome = builtin.wait_until_keyword_succeeds(
        _LOOKUP_TIMEOUT, _LOOKUP_INTERVAL, "The shared served-adapter deployment lookup is conclusive", record["id"]
    )
    if outcome == REPLACE:
        remove_shared()
        return False
    builtin.log(f"Reusing the served-adapter deployment {record['name']}")
    builtin.set_test_variable("${TEST_AIM_ID}", record["id"])
    builtin.set_test_variable("${TEST_DEPLOYED_SERVICE_NAME}", record["name"])
    builtin.set_test_variable("${TEST_ADAPTER_NAME}", record["adapter"])
    builtin.set_test_variable("${TEST_ADAPTER_DISPLAY_NAME}", record["adapter_display_name"])
    return True


@keyword("The shared served-adapter deployment is reused or a fresh one deployed and shared")
def reuse_or_deploy_and_share() -> None:
    """Reuses the shared deployment while it is still Running; otherwise deploys the model with its
    compatible adapter, waits until it serves the adapter, points the scenario at that adapter and
    hands the deployment to the suite for the next sharing scenario."""
    if reuse_if_still_running():
        return
    builtin = _builtin()
    builtin.run_keyword("The model is deployed with a compatible adapter and a maximum LoRA rank")
    builtin.run_keyword("The deployment should become ready and serve the adapter")
    builtin.set_test_variable("${TEST_ADAPTER_NAME}", builtin.get_variable_value("${TEST_SERVABLE_ADAPTER_NAME}"))
    builtin.set_test_variable(
        "${TEST_ADAPTER_DISPLAY_NAME}", builtin.get_variable_value("${TEST_SERVABLE_ADAPTER_DISPLAY_NAME}")
    )
    share_current_deployment()


@keyword("The shared served-adapter deployment lookup is conclusive")
def conclusive_lookup(service_id: str) -> str:
    """One lookup of the shared deployment; fails, so the caller asks again, while it is inconclusive."""
    response = _builtin().run_keyword("Get AIM Service By ID", service_id)
    outcome = lookup_outcome(response.status_code, response.json() if response.status_code == 200 else None)
    if outcome == UNKNOWN:
        raise AssertionError(f"Looking up the shared served-adapter deployment returned HTTP {response.status_code}")
    return outcome


@keyword("The served-adapter deployment is shared with the next scenarios")
def share_current_deployment() -> None:
    """Hands this scenario's deployment, now serving its adapter, to the suite. Called only once it
    serves the adapter: one that never got there stays the scenario's own, and its teardown removes it."""
    builtin = _builtin()
    record = {
        "id": builtin.get_variable_value("${TEST_AIM_ID}"),
        "name": builtin.get_variable_value("${TEST_DEPLOYED_SERVICE_NAME}"),
        "namespace": builtin.run_keyword("Get Project Namespace"),
        "adapter": builtin.get_variable_value("${TEST_SERVABLE_ADAPTER_NAME}"),
        "adapter_display_name": builtin.get_variable_value("${TEST_SERVABLE_ADAPTER_DISPLAY_NAME}"),
    }
    builtin.set_suite_variable(_RECORD, record)


@keyword("The shared served-adapter deployment is removed")
def remove_shared() -> None:
    """Removes the shared deployment, if there is one, and waits until it is gone, so its GPU and
    the adapter it pins are free. The record is dropped only once the removal succeeded, so suite
    teardown tries again after a failure."""
    record = _record()
    if record is None:
        return
    builtin = _builtin()
    builtin.run_keyword("Recorded AIM deployment is removed", record["id"], record["namespace"], record["name"])
    builtin.set_suite_variable(_RECORD, None)


@keyword("Scenarios that do not share the served-adapter deployment start without it")
def start_without_unless_shared() -> None:
    """Test setup step: removes the shared deployment before every scenario not tagged
    ``shares-served-adapter-deployment``."""
    if not shares(_builtin().get_variable_value("${TEST TAGS}") or []):
        remove_shared()


@keyword("The deployment created by this test is removed unless the suite shares it")
def remove_own_unless_shared() -> None:
    """Teardown for the sharing scenarios: leaves the shared deployment for the next of them, and
    removes any other deployment the scenario made, such as one that never came up serving its adapter."""
    builtin = _builtin()
    if is_shared(_record(), builtin.get_variable_value("${TEST_AIM_ID}")):
        return
    builtin.run_keyword("Remove the deployment created by this test")
