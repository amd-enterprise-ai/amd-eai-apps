# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Whether the cluster can still grant a project the GPU quota a scenario is about to request.

The AIWB UI suites run as up to four concurrent groups, each with its own project, on clusters
whose GPUs are partly held by other projects. A group that asks for GPU quota while its peers hold
the rest is refused outright ("Quota exceeds available cluster resources: GPU"), although the
peers give it back within minutes when their suites finish. Checking first and retrying lets the
caller wait for that headroom instead of failing a scenario the cluster can run.

When lanes run side by side, each holds a fixed share of the usable GPUs (``E2E_LANE_GPUS``). AIRM
knows nothing of lanes, so the share is enforced here as well: a scenario waits until the GPU quota
its lane's other projects hold leaves room for it, so concurrent suite groups of one lane take turns
inside the share instead of taking a sibling lane's GPUs. A lane's projects are told apart by name:
each is named for the test prefix of the lane that created it (``E2E_LANE_PREFIXES``), and since one
lane's prefix can begin another's, a project belongs to the lane whose prefix is the longest match.
Waiting for a turn is expected under a share, so a wait is bounded by the time the run has left
(``E2E_MAX_SECONDS``, the nightly's absolute ``E2E_DEADLINE_EPOCH`` or the test's own timeout, whichever
comes first) rather than by the fixed budget below, which would be spent by the first scenario
to wait. It gives up early only when the lane stalls: its GPUs and queue do not change hands for the
stall limit, as when a project nobody releases holds them.

Turns are taken first come, first served. Free GPUs alone would starve a larger request: under a
3-GPU share a scenario needing 2 sees one GPU free at a time, as 1-GPU scenarios of sibling groups
take each one the moment it comes back. So a scenario that has to wait joins the lane's queue, and
every later claim leaves room for the GPUs of the scenarios queued before it. AIRM is the only state
the groups share (each runs in its own pod), so the queue entry is a marker in the waiting project's
description, refreshed after every failed attempt; an entry not refreshed for QUEUE_ENTRY_STALE_SECONDS
belongs to a group that stopped and holds no place.
"""

from __future__ import annotations

import random
import re
import time
from typing import Any

from robot.api.deco import keyword
from robot.errors import ExecutionFailed
from robot.utils import timestr_to_secs

# Shared by every wait in one Robot process (one suite group), so quota that never comes back costs
# the group this much at most, not one full wait per scenario: past it the group would outrun its
# own time bound and lose every result instead of reporting the scenarios that could not run.
RUN_BUDGET_SECONDS = 25 * 60
_spent_seconds = 0.0
_wait_started: float | None = None
# Under a lane share a scenario stops waiting this long before the run's own bound, so a turn that
# comes late still leaves time to deploy and check the model rather than being cut off mid-scenario.
# It covers one GPU scenario, not the longest one: a group bounded at 90 minutes still waits for a
# turn until minute 80.
SCENARIO_MARGIN_SECONDS = 10 * 60
# Several poll intervals plus the claim back-off, so a waiting group refreshing its entry never looks gone.
QUEUE_ENTRY_STALE_SECONDS = 5 * 60
_QUEUE_MARKER = re.compile(r"\s*\[lane-gpu-queue gpus=(\d+) since=([\d.]+) seen=([\d.]+)\]")
# When this group's waiting scenario joined the queue, or None while it is not queued. Kept at the
# precision the marker carries, so this group and its siblings order the same two entries alike.
_queued_since: float | None = None
# Per project, the least GPU quota it held since its last claim passed its checks. A write whose check
# never completed, even in an earlier wait that gave up, must not count as held, or it would skip the
# queue.
_claim_baselines: dict[str, int] = {}
# Per project, the deployments its suite's later tests reuse, as {deployment id: namespace}. Only a
# project with one keeps what it holds while others are queued: handing its GPUs back would evict that
# deployment. Any other project's next claim waits its turn, or a long suite holding a GPU between
# self-contained tests starves a queued scenario.
_suite_deployments: dict[str, dict[str, str]] = {}
# What the lane's other projects held and queued at the last attempt, and when that last changed.
_lane_state: object = None
_lane_changed_at = 0.0
# Loaded once per Robot process, so this is when the run's own time bound started counting.
_run_started = time.monotonic()


def _robot_variable(name: str) -> object:
    try:
        from robot.libraries.BuiltIn import BuiltIn  # noqa: PLC0415

        return BuiltIn().get_variable_value("${" + name + "}")
    except Exception:  # noqa: BLE001 - no running suite (unit tests); the share is then absent
        return None


def _whole_number(name: str) -> int | None:
    value = _robot_variable(name)
    if value is None or str(value).strip() == "":
        return None
    text = str(value).strip()
    if not text.isdigit():
        raise ValueError(f"{name} must be a non-negative whole number, got {value!r}")
    return int(text)


def _robot_timeout_left() -> float | None:
    """Seconds left on the tightest test or keyword timeout now running, or None when none is."""
    try:
        from robot.running.context import EXECUTION_CONTEXTS  # noqa: PLC0415

        context = EXECUTION_CONTEXTS.current
        lefts = [t.time_left() for t in (context.timeouts if context else []) if t.timeout and t.start_time >= 0]
    except Exception:  # noqa: BLE001 - Robot internals moved; the run's own bounds still apply
        return None
    return min(lefts) if lefts else None


@keyword("Lane GPU Share")
def lane_gpu_share() -> int | None:
    """This lane's share of the usable GPUs, or None when the lane has the cluster to itself."""
    return _whole_number("E2E_LANE_GPUS")


def lane_prefixes(text: str) -> dict[str, str]:
    """``lane=prefix,lane=prefix`` as a mapping; a malformed entry stops the run rather than miscounting."""
    prefixes: dict[str, str] = {}
    for entry in filter(None, (part.strip() for part in text.split(","))):
        lane, sep, prefix = entry.partition("=")
        if not sep or not lane or not prefix:
            raise ValueError(f"E2E_LANE_PREFIXES entry {entry!r} is not lane=prefix")
        prefixes[lane] = prefix
    return prefixes


def owning_lane(project_name: str, prefixes: dict[str, str]) -> str | None:
    """The lane whose prefix is the longest one the project name starts with."""
    matches = [(len(prefix), lane) for lane, prefix in prefixes.items() if project_name.startswith(prefix)]
    return max(matches)[1] if matches else None


def lane_held_gpus(projects: dict, lane: str, prefixes: dict[str, str], own_project_id: str) -> int:
    """GPU quota held by the lane's projects other than this one (its own is replaced by the request)."""
    held = 0
    for project in projects.get("data", []):
        if project.get("id") == own_project_id or owning_lane(str(project.get("name", "")), prefixes) != lane:
            continue
        held += _gpu_count(project.get("quota") or {}, f"project {project.get('name')!r} quota")
    return held


def queue_entry(description: str) -> tuple[int, float, float] | None:
    """(GPUs wanted, joined, last refreshed) from a project's queue marker, or None when not queued."""
    match = _QUEUE_MARKER.search(description or "")
    return (int(match[1]), float(match[2]), float(match[3])) if match else None


def lane_gpus_queued_ahead(
    projects: dict, lane: str, prefixes: dict[str, str], own_project_id: str, own_since: float | None, now: float
) -> int:
    """GPUs still missing for the lane's scenarios queued before this one, which a claim must leave free.

    A scenario not queued itself is behind every queued one. A queued project already holding some
    GPUs reserves only the rest, since lane_held_gpus counts what it holds.
    """
    own_place = (own_since, own_project_id) if own_since is not None else (float("inf"), own_project_id)
    ahead = 0
    for project in projects.get("data", []):
        if project.get("id") == own_project_id or owning_lane(str(project.get("name", "")), prefixes) != lane:
            continue
        entry = queue_entry(str(project.get("description") or ""))
        if entry is None or now - entry[2] > QUEUE_ENTRY_STALE_SECONDS:
            continue
        wanted, since, _ = entry
        if (since, str(project.get("id"))) < own_place:
            held = _gpu_count(project.get("quota") or {}, f"project {project.get('name')!r} quota")
            ahead += max(0, wanted - held)
    return ahead


@keyword("Lane GPU Queue Entry")
def lane_gpu_queue_entry(description: str, requested_gpu_count: int) -> str:
    """The description carrying this scenario's place in the lane queue, joining it on the first call."""
    global _queued_since
    now = time.time()
    if _queued_since is None:
        _queued_since = float(f"{now:.3f}")
    marker = f" [lane-gpu-queue gpus={int(requested_gpu_count)} since={_queued_since:.3f} seen={now:.3f}]"
    return _QUEUE_MARKER.sub("", description or "") + marker


@keyword("Lane GPU Queue Exit")
def lane_gpu_queue_exit(description: str) -> str:
    """The description without a queue marker."""
    return _QUEUE_MARKER.sub("", description or "")


@keyword("Forget Lane GPU Queue Place")
def forget_lane_gpu_queue_place() -> None:
    """This scenario is no longer queued; the group's next scenario joins afresh."""
    global _queued_since
    _queued_since = None


@keyword("Is In Lane GPU Queue")
def is_in_lane_gpu_queue() -> bool:
    return _queued_since is not None


@keyword("Lane GPU Claim Baseline")
def lane_gpu_claim_baseline(project_id: str, current_gpu_count: int) -> int:
    """GPUs the project counts as already held for this attempt: the least it held since its last
    checked claim. A claim whose check failed partway, in this wait or an earlier one, is never
    counted, while a hand-back lowers the baseline. Zero for a project without a suite-shared
    deployment, since nothing it holds needs protecting from the queue."""
    current = int(current_gpu_count)
    baseline = min(_claim_baselines.get(str(project_id), current), current)
    _claim_baselines[str(project_id)] = baseline
    return baseline if _suite_deployments.get(str(project_id)) else 0


@keyword("Lane GPU Claim Is Checked")
def lane_gpu_claim_is_checked(project_id: str) -> None:
    """The project's claim passed its checks, so what it holds now counts as held."""
    _claim_baselines.pop(str(project_id), None)


@keyword("Lane GPU Project Serves A Suite Deployment")
def lane_gpu_project_serves_a_suite_deployment(project_id: str, deployment_id: str, namespace: str) -> None:
    """The project runs a deployment the suite's later tests reuse, so its re-claims keep their GPUs."""
    _suite_deployments.setdefault(str(project_id), {})[str(deployment_id)] = str(namespace)


def deployment_is_gone(response: Any) -> bool:
    """Whether a deployment lookup shows the deployment no longer runs: not found, or reported Deleted.
    Any other answer, an error included, leaves it protected, since a model may still be running on it."""
    if response.status_code == 404:
        return True
    return response.status_code == 200 and (response.json().get("status") or {}).get("status") == "Deleted"


@keyword("Lane GPU Removed Suite Deployments Stop Protecting")
def lane_gpu_removed_suite_deployments_stop_protecting(project_id: str) -> None:
    """Looks each of the project's protected deployments up, and ends the protection of those that are gone.
    A test can delete the suite's shared AIM; without this the project would keep skipping the queue."""
    from robot.libraries.BuiltIn import BuiltIn  # noqa: PLC0415

    deployments = _suite_deployments.get(str(project_id), {})
    for deployment_id, namespace in list(deployments.items()):
        response = BuiltIn().run_keyword("Get AIM Service", deployment_id, namespace, "expected_status=any")
        if deployment_is_gone(response):
            deployments.pop(deployment_id, None)
    if not deployments:
        _suite_deployments.pop(str(project_id), None)


@keyword("Lane GPU Suite Deployments Are Removed")
def lane_gpu_suite_deployments_are_removed() -> None:
    """The suite removed its shared deployments, so no project's held GPUs skip the queue any more."""
    _suite_deployments.clear()


@keyword("Lane GPU Share Should Cover")
def lane_gpu_share_should_cover(requested_gpu_count: int) -> None:
    """Fails at once when the request is larger than the whole share: no turn would ever come."""
    share = lane_gpu_share()
    if share is not None and int(requested_gpu_count) > share:
        raise AssertionError(
            f"The scenario needs {int(requested_gpu_count)} GPU(s), more than this lane's {share}-GPU share"
        )


@keyword("Lane GPU Quota Shortfall")
def lane_gpu_quota_shortfall(
    projects: dict, own_project_id: str, requested_gpu_count: int, held_before_claim: int = 0
) -> str:
    """Why the lane's other projects leave too little of its share for the request, or "" when it fits.

    ``held_before_claim`` is what the project held before this attempt wrote anything: after the write
    its quota already equals the request, which would make new GPUs look as if they had been held.
    """
    share = lane_gpu_share()
    if share is None:
        return ""
    lane = str(_robot_variable("E2E_LANE") or "")
    prefixes = lane_prefixes(str(_robot_variable("E2E_LANE_PREFIXES") or ""))
    if lane not in prefixes:
        raise ValueError(f"E2E_LANE {lane!r} has no prefix in E2E_LANE_PREFIXES {sorted(prefixes)}")
    _note_lane_state(projects, lane, prefixes, own_project_id)
    held = lane_held_gpus(projects, lane, prefixes, own_project_id)
    ahead = lane_gpus_queued_ahead(projects, lane, prefixes, own_project_id, _queued_since, time.time())
    requested = int(requested_gpu_count)
    # For a project with a suite-shared deployment, the scenarios queued ahead only limit growth: when it
    # already holds what it asks for, refusing it would hand its GPUs back and evict that deployment.
    if requested <= int(held_before_claim):
        ahead = 0
    if held + ahead + requested <= share:
        return ""
    queued = f", scenarios queued before it still need {ahead}" if ahead else ""
    return (
        f"Lane {lane} holds {held} of its {share}-GPU share in other projects{queued}, the scenario needs "
        f"{requested}; waiting for a sibling suite group to finish"
    )


def _note_lane_state(projects: dict, lane: str, prefixes: dict[str, str], own_project_id: str) -> None:
    """Restarts the stall clock when the lane moves in a way that can bring this scenario's turn.

    That is a GPU quota of another project changing, or a scenario queued ahead of this one arriving or
    leaving. A scenario queued behind this one cannot bring its turn, and neither can a refreshed
    heartbeat, so both leave the clock running.
    """
    global _lane_state, _lane_changed_at
    now = time.time()
    own_place = (_queued_since if _queued_since is not None else float("inf"), own_project_id)
    state = []
    for project in projects.get("data", []):
        if project.get("id") == own_project_id or owning_lane(str(project.get("name", "")), prefixes) != lane:
            continue
        held = _gpu_count(project.get("quota") or {}, f"project {project.get('name')!r} quota")
        entry = queue_entry(str(project.get("description") or ""))
        place = None
        if entry is not None and now - entry[2] <= QUEUE_ENTRY_STALE_SECONDS:
            place = entry[:2] if (entry[1], str(project.get("id"))) < own_place else None
        # Projects that neither hold GPUs nor wait ahead for them come and go with every CPU-only
        # scenario; counting them would make a lane nobody releases look as if it were moving.
        if held or place:
            state.append((str(project.get("id")), held, place))
    state.sort(key=str)
    if state != _lane_state:
        _lane_state = state
        _lane_changed_at = time.monotonic()


@keyword("Back Off Before The Next GPU Claim")
def back_off_before_the_next_gpu_claim() -> None:
    """Sleeps a random moment up to ${GPU_QUOTA_CLAIM_BACKOFF} seconds (default 20).

    Two groups whose claims collided both hand theirs back; waiting the same fixed poll interval they
    would collide again on every attempt.
    """
    value = _robot_variable("GPU_QUOTA_CLAIM_BACKOFF")
    limit = float(str(value)) if value not in (None, "") else 20.0
    time.sleep(random.uniform(0, limit))


def _gpu_count(resources: dict, key: str) -> int:
    value = resources.get("gpuCount")
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"Cluster {key} carry no integer 'gpuCount': {resources!r}")
    return value


@keyword("Free Cluster GPU Count")
def free_cluster_gpu_count(cluster: dict, current_quota_gpu_count: int = 0) -> int:
    """GPUs the quota API will still grant this project.

    Mirrors the AIRM quota validation: the cluster's available GPUs minus what every project's
    quota holds, with the project's own current quota given back because an update replaces it.
    """
    available = _gpu_count(cluster["availableResources"], "availableResources")
    allocated = _gpu_count(cluster["allocatedResources"], "allocatedResources")
    return available - allocated + int(current_quota_gpu_count)


@keyword("GPU Quota Should Fit")
def gpu_quota_should_fit(requested_gpu_count: int, free_gpu_count: int) -> None:
    """Fails, naming both numbers, while the cluster cannot grant the requested GPU quota."""
    requested = int(requested_gpu_count)
    free = int(free_gpu_count)
    if requested > free:
        raise AssertionError(
            f"Cluster has {max(free, 0)} GPU(s) of quota left for this project, the scenario needs "
            f"{requested}; other projects hold the rest"
        )


@keyword("Start GPU Quota Wait")
def start_gpu_quota_wait(limit: str) -> str:
    """Opens one wait and returns how long it may take.

    Under a lane share: until SCENARIO_MARGIN_SECONDS before the run's own bound, since turns come in
    order and a scenario queued behind several others still gets one. Otherwise: ``limit``, cut to what
    is left of the run budget. Never below zero, so a spent budget still makes one attempt.
    """
    global _wait_started, _lane_state, _lane_changed_at
    _wait_started = time.monotonic()
    _lane_state, _lane_changed_at = None, _wait_started
    bounds = []
    max_seconds = _whole_number("E2E_MAX_SECONDS")
    if max_seconds:
        bounds.append(max_seconds - (_wait_started - _run_started))
    deadline = _whole_number("E2E_DEADLINE_EPOCH")
    if deadline:
        bounds.append(deadline - time.time())
    timeout_left = _robot_timeout_left()
    if timeout_left is not None:
        bounds.append(timeout_left)
    if lane_gpu_share() is not None and bounds:
        # Taking turns inside a share is the expected path, so the fixed run budget does not apply. The
        # wait ends SCENARIO_MARGIN_SECONDS before the earliest bound, the test's own timeout included,
        # so a scenario whose turn comes late still has time to run and one that never gets its turn
        # fails alone while the suites after it still run.
        return f"{max(0.0, min(bounds) - SCENARIO_MARGIN_SECONDS):g} seconds"
    remaining = max(0.0, min(timestr_to_secs(limit), RUN_BUDGET_SECONDS - _spent_seconds))
    return f"{remaining:g} seconds"


@keyword("Keep Claiming GPU Quota")
def keep_claiming_gpu_quota(limit: str, poll: str, stall: str, name: str, *args: object) -> None:
    """Runs the claim keyword every ``poll`` until it succeeds, for at most ``limit``.

    Under a lane share it also gives up once the lane's other projects have not taken, released or
    queued for GPUs for ``stall``: no turn is coming then, and waiting on would spend the group's time.
    """
    from robot.libraries.BuiltIn import BuiltIn  # noqa: PLC0415

    end = time.monotonic() + timestr_to_secs(limit)
    stall_seconds = timestr_to_secs(stall) if lane_gpu_share() is not None else None
    while True:
        try:
            BuiltIn().run_keyword(name, *args)
            return
        except ExecutionFailed as error:
            # A skip or a fatal stop ends the scenario as it is; retrying would report it as a failure.
            if error.dont_continue or error.skip:
                raise
            last = error
        now = time.monotonic()
        if stall_seconds is not None and now - _lane_changed_at >= stall_seconds:
            raise AssertionError(
                f"No GPUs of the lane changed hands for {stall}, so no turn is coming. The last error was: {last}"
            )
        if now < end:
            time.sleep(min(timestr_to_secs(poll), end - now))
        # Checked again after the pause: an attempt begun at the deadline could still claim quota in the
        # time the deadline keeps for the scenario itself.
        if time.monotonic() >= end:
            raise AssertionError(f"GPU quota was not granted within {limit}. The last error was: {last}")


@keyword("End GPU Quota Wait")
def end_gpu_quota_wait() -> None:
    """Charges the time since ``Start GPU Quota Wait`` to the run budget."""
    global _spent_seconds, _wait_started
    if _wait_started is not None:
        _spent_seconds += time.monotonic() - _wait_started
        _wait_started = None
