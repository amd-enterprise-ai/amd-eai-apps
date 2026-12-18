# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Removal of AIM deployments made by a test, waiting until their GPUs are actually free.

A deployment leaves the API as soon as its AIMService is deleted, but its predictor pod keeps
the GPU until Kubernetes has finished removing it. Every removal here therefore waits for the
deployment's pods to be gone, not only for the API to stop returning it.

The API and cluster calls stay in the Robot keywords this library runs, so it holds only the
decisions: what each status means, and how failures across several removals are reported.
"""

from collections.abc import Iterable, Mapping
from typing import Any

from robot.api.deco import keyword
from robot.errors import ExecutionStatus
from robot.libraries.BuiltIn import BuiltIn

_GONE = 404
_REMOVAL_ACCEPTED = frozenset({200, 202, 204, _GONE})
# Same delete-to-gone transition the replace path allows 60 s for; more headroom here because a
# teardown is the last chance to release the GPU, not a step a test is waiting on.
_REMOVAL_TIMEOUT = "3 min"
_POLL_INTERVAL = "5 sec"


def _run_keyword(name: str, *args: Any) -> Any:
    return BuiltIn().run_keyword(name, *args)


def _recorded_aim_id() -> str | None:
    return BuiltIn().get_variable_value("${TEST_AIM_ID}")


def _is_run_control(error: BaseException) -> bool:
    """A test timeout or a fatal error stops the run; it is never a removal failure to collect."""
    # A test timeout needs no case of its own: once it has expired Robot runs no further keyword
    # and reports the timeout as the test's failure, whatever this keyword then raises.
    return isinstance(error, ExecutionStatus) and bool(error.timeout or error.exit)


@keyword("Recorded AIM deployment is removed")
def recorded_aim_deployment_is_removed(service_id: str, namespace: str, service_name: str | None = None) -> None:
    """Undeploy one deployment and wait until it and its pods are gone.

    The pods are found by the service's Kubernetes name, which the API stops returning once the
    deployment is deleted. ``service_name`` is that name as recorded at deploy time: with it, a
    deployment the test already deleted is still waited on until its terminating pods are gone.
    Without it the name is read before the DELETE, and a deployment already gone at that lookup
    has no name left to wait on.
    """
    current = _run_keyword("Get AIM Service", service_id, namespace)
    if current.status_code == _GONE:
        if service_name:
            _wait_until_pods_are_gone(service_name, namespace)
        return
    if current.status_code != 200:
        raise AssertionError(f"Looking up AIM {service_id} returned {current.status_code}: {current.text}")
    service_name = current.json()["metadata"]["name"]

    response = _run_keyword("Undeploy AIM", service_id, namespace)
    if response.status_code not in _REMOVAL_ACCEPTED:
        raise AssertionError(f"Undeploying AIM {service_id} returned {response.status_code}: {response.text}")

    _run_keyword(
        "Wait Until Keyword Succeeds",
        _REMOVAL_TIMEOUT,
        _POLL_INTERVAL,
        "AIM deployment should be gone",
        service_id,
        namespace,
    )
    _wait_until_pods_are_gone(service_name, namespace)


def _wait_until_pods_are_gone(service_name: str, namespace: str) -> None:
    _run_keyword(
        "Wait Until Keyword Succeeds",
        _REMOVAL_TIMEOUT,
        _POLL_INTERVAL,
        "AIM Service Pods Should Be Gone",
        service_name,
        namespace,
    )


@keyword("Every AIM deployment is removed")
def every_aim_deployment_is_removed(deployments: Iterable[Mapping[str, str]]) -> None:
    """Remove each deployment, then fail once listing every one that could not be removed.

    One failed removal must not leave the rest holding their GPUs, so all are attempted first.
    Each deployment is a mapping with ``id`` and ``namespace``, and ``name`` when its Kubernetes
    name was recorded.
    """
    deployments = list(deployments)
    failures = []
    for deployment in deployments:
        try:
            recorded_aim_deployment_is_removed(deployment["id"], deployment["namespace"], deployment.get("name"))
        except Exception as error:
            if _is_run_control(error):
                raise
            failures.append(f"{deployment['id']}: {error}")
    if failures:
        raise AssertionError(
            f"{len(failures)} of {len(deployments)} AIM deployments were not removed: " + "; ".join(failures)
        )


@keyword("Remove AIM deployment if present and wait until it is gone")
def remove_aim_deployment_if_present_and_wait_until_it_is_gone() -> None:
    """Teardown for a test that may have deployed: removes the deployment it recorded, if any.

    A test that failed before deploying recorded none, and that is not a failure. A failed removal fails the teardown, which
    Robot reports separately from the test body, so held GPUs are never hidden by a green test.
    """
    aim_id = _recorded_aim_id()
    if aim_id is None:
        return
    recorded_aim_deployment_is_removed(aim_id, _run_keyword("Get Project Namespace"))


@keyword("AIM deployments serving model")
def aim_deployments_serving_model(
    services: Iterable[Mapping[str, Any]], model_name: str, namespace: str
) -> list[dict[str, str]]:
    """The listed deployments that serve ``model_name``, as records "Every AIM deployment is
    removed" takes. Entries without a model are skipped."""
    return [
        {"id": service["id"], "namespace": namespace}
        for service in services
        if ((service.get("spec") or {}).get("model") or {}).get("name") == model_name
    ]


@keyword("Kubernetes name is added to the AIM deployment record")
def kubernetes_name_is_added_to_the_aim_deployment_record(deployment: dict[str, Any]) -> None:
    """Add the deployment's Kubernetes name to a record already saved, when the API can give it.

    Best effort, and only after the record is saved: a deployment recorded without its name is
    still removed and only loses the pod wait if it is already gone by teardown, whereas failing
    here would leave an accepted deployment out of the suite cleanup altogether. A run stop
    (test timeout, fatal error) still stops the run.
    """
    try:
        response = _run_keyword("Get AIM Service", deployment["id"], deployment["namespace"])
        if response.status_code != 200:
            return
        name = response.json()["metadata"]["name"]
    except Exception as error:
        if _is_run_control(error):
            raise
        return
    if name:
        deployment["name"] = name
