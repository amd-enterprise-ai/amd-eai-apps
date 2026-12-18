# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Frees quota headroom for a run by lowering a named donor project, then restores it.

Clusters ship an install-time project (``demo``) that holds most of the allocatable quota, so a
run that creates quota-owning projects is refused with "Quota exceeds available cluster
resources". Opt in by setting ``QUOTA_HEADROOM_PROJECT``.

Ownership and recovery state live on the donor project itself, as a marker appended to its
description, so concurrent runs and crashed runs see the same truth: the first run to lower the
donor records itself, later runs register as users of that headroom, only the last user out restores,
and a marker older than
``LEASE_SECONDS`` (a crashed owner) is taken over. AIRM offers no compare-and-swap, so ownership
is confirmed by reading the marker back after writing it.
"""

from __future__ import annotations

import json
import pathlib
import re
import time
import uuid
from collections.abc import Callable
from typing import Any

from robot.api.deco import keyword
from robot.libraries.BuiltIn import BuiltIn

DIMENSIONS = ("cpuMilliCores", "memoryBytes", "ephemeralStorageBytes", "gpuCount")
LEASE_SECONDS = 6 * 3600
_MARKER = re.compile(r"\n?\[quota-headroom users=(?P<users>\S+) ts=(?P<ts>\d+) original=(?P<original>\{.*?\})\]")
_RUN_ID = uuid.uuid4().hex[:12]
_needed: dict | None = None
_owns = False
_baseline: dict | None = None
_lowered: dict | None = None


def plan_donor_quota(cluster: dict, donor_quota: dict, needed: dict) -> dict | None:
    """Returns the donor's lowered quota, or None when the cluster already has the headroom.

    Only the shortfall is taken, never more than the donor holds, so a dimension with enough
    free capacity is left exactly as it was.
    """
    free = {d: cluster["availableResources"][d] - cluster["allocatedResources"][d] for d in DIMENSIONS}
    lowered = dict(donor_quota)
    changed = False
    for dim in DIMENSIONS:
        shortfall = needed.get(dim, 0) - free[dim]
        if shortfall > 0:
            lowered[dim] = max(0, donor_quota[dim] - shortfall)
            changed = changed or lowered[dim] != donor_quota[dim]
    return lowered if changed else None


def parse_marker(description: str) -> tuple[str, dict | None]:
    """Splits a donor description into its own text and the headroom marker, if any."""
    match = _MARKER.search(description)
    if not match:
        return description, None
    clean = _MARKER.sub("", description)
    users = match["users"].split(",")
    return clean, {"users": users, "ts": int(match["ts"]), "original": json.loads(match["original"])}


def _marker(users: list, ts: int, original: dict) -> str:
    return f"\n[quota-headroom users={','.join(users)} ts={ts} original={json.dumps(original, separators=(',', ':'))}]"


def _payload(project: dict, description: str, quota: dict) -> dict:
    payload = {"description": description, "quota": {d: quota[d] for d in DIMENSIONS}}
    if "gpuPreemption" in project:
        payload["gpuPreemption"] = project["gpuPreemption"]
    return payload


ATTEMPTS = 6


def _mutate(
    donor_id: str,
    get_project: Callable[[str], dict],
    update_project: Callable[[str, dict], Any],
    plan: Callable[[dict], dict | None],
    confirmed: Callable[[dict], bool],
    sleep: Callable[[float], Any],
) -> bool:
    """Read-modify-write on the donor that converges despite concurrent writers.

    AIRM has no compare-and-swap, so a write can be overwritten by another run's write made from
    the same stale read. Each attempt re-reads the latest project, applies ``plan`` to it, writes,
    waits briefly, and re-reads: only a state in which this run's change is visible counts. A
    lost write is therefore retried against the newer state instead of being assumed to have landed.
    ``plan`` returns None when nothing is left to do. Returns False when the attempts run out.
    """
    for attempt in range(ATTEMPTS):
        latest = get_project(donor_id)
        if confirmed(latest):
            return True
        payload = plan(latest)
        if payload is None:
            return True
        update_project(donor_id, payload)
        sleep(0.5 + 0.5 * attempt)
        if confirmed(get_project(donor_id)):
            return True
    return False


def free_headroom(
    projects: list,
    clusters: list,
    donor_name: str,
    needed: dict,
    update_project: Callable[[str, dict], Any],
    get_project: Callable[[str], dict],
    run_id: str,
    now: float,
    sleep: Callable[[float], Any] = time.sleep,
    get_cluster: Callable[[str], dict] | None = None,
) -> bool:
    """Lowers the donor if the cluster lacks headroom, or joins a fresh lowering by another run.

    A joiner re-reads the cluster (``get_cluster``) and lowers the donor further for whatever
    shortfall remains, because headroom another run freed may already be consumed by that run's
    projects. When the donor cannot cover it, setup raises rather than letting later project
    creation fail with the quota error this step exists to prevent.

    Every run using the headroom is listed on the marker, and only the last one out restores the
    donor, so an early finisher cannot take the headroom from a run that is still using it.
    The marker update is retry-and-confirm, not atomic: AIRM offers no conditional update, so a
    delayed stale write can still erase a registration after it was confirmed. Runs sharing one
    donor on one cluster should be serialized by the lane until AIRM supports a conditional update.
    Returns True when this run is a registered user of the lowered donor, False when no headroom
    was needed, and raises when registration cannot be confirmed: continuing unregistered would
    let another run restore the donor while this one is still using it.
    """
    donor = next((p for p in projects if p["name"] == donor_name), None)
    if donor is None:
        raise AssertionError(
            f"Quota headroom donor project {donor_name!r} does not exist; check QUOTA_HEADROOM_PROJECT"
        )
    cluster = next(c for c in clusters if c["id"] == donor["clusterId"])
    needs_lowering = [True]

    def plan(latest: dict) -> dict | None:
        clean, marker = parse_marker(latest["description"])
        if marker is not None and now - marker["ts"] < LEASE_SECONDS:
            users = [*marker["users"], run_id] if run_id not in marker["users"] else marker["users"]
            current = get_cluster(donor["clusterId"]) if get_cluster else cluster
            lowered = plan_donor_quota(current, latest["quota"], needed) or latest["quota"]
            free = {d: current["availableResources"][d] - current["allocatedResources"][d] for d in DIMENSIONS}
            unmet = [d for d in DIMENSIONS if free[d] + latest["quota"][d] - lowered[d] < needed.get(d, 0)]
            if unmet and run_id not in marker["users"]:
                raise AssertionError(f"The {donor_name} project cannot free more quota for this run: {unmet}")
            return _payload(latest, clean + _marker(users, int(now), marker["original"]), lowered)
        original = marker["original"] if marker is not None else {d: latest["quota"][d] for d in DIMENSIONS}
        view = cluster
        if marker is not None:
            # A stale marker means a crashed owner already lowered the quota, so plan from its original.
            view = {
                **cluster,
                "allocatedResources": {
                    d: cluster["allocatedResources"][d] + original[d] - latest["quota"][d] for d in DIMENSIONS
                },
            }
        lowered = plan_donor_quota(view, original, needed)
        if lowered is None:
            needs_lowering[0] = False
            # No lowering is needed any more, so put the original back and clear any stale marker.
            return _payload(latest, clean, original) if marker is not None else None
        return _payload(latest, clean + _marker([run_id], int(now), original), lowered)

    def confirmed(latest: dict) -> bool:
        _, marker = parse_marker(latest["description"])
        if not needs_lowering[0]:
            return marker is None
        return marker is not None and run_id in marker["users"]

    if not _mutate(donor["id"], get_project, update_project, plan, confirmed, sleep):
        raise AssertionError(f"Could not register this run as a user of the lowered {donor_name} quota")
    return needs_lowering[0]


def restore_headroom(
    projects: list,
    donor_name: str,
    update_project: Callable[[str, dict], Any],
    run_id: str,
    get_project: Callable[[str], dict],
    sleep: Callable[[float], Any] = time.sleep,
) -> bool:
    """Leaves the donor's user list; the last user out puts the original quota back.

    Returns True only when the original quota is back. Raises when this run's departure cannot be
    confirmed, so a lost update is surfaced instead of leaving the donor lowered.
    """
    donor = next((p for p in projects if p["name"] == donor_name), None)
    if donor is None:
        return False
    _, marker = parse_marker(donor["description"])
    if marker is None or run_id not in marker["users"]:
        return False

    def plan(latest: dict) -> dict | None:
        clean, current = parse_marker(latest["description"])
        if current is None:
            return None
        remaining = [u for u in current["users"] if u != run_id]
        if remaining:
            return _payload(latest, clean + _marker(remaining, current["ts"], current["original"]), latest["quota"])
        return _payload(latest, clean, current["original"])

    def confirmed(latest: dict) -> bool:
        _, current = parse_marker(latest["description"])
        return current is None or run_id not in current["users"]

    if not _mutate(donor["id"], get_project, update_project, plan, confirmed, sleep):
        raise AssertionError(f"Could not confirm this run left the lowered {donor_name} quota")
    _, after = parse_marker(get_project(donor["id"])["description"])
    return after is None


def restoration_evidence(
    donor_name: str, baseline: dict | None, fresh: dict | None, lowered: dict | None = None
) -> dict:
    """What a fresh read of the donor proves about restoration.

    Restored means the quota equals what the donor held before this run touched it and no headroom
    marker is left on it. A donor that could not be read back proves nothing, so it is not restored.
    Every result carries the original and lowered quotas this run recorded (None when not recorded),
    so the artifact shows what was borrowed even when restoration failed.
    """
    base = {"donor": donor_name, "original": baseline, "lowered": lowered}
    if baseline is None:
        return {**base, "restored": False, "detail": "no baseline recorded for this run", "quota": None}
    if fresh is None:
        return {**base, "restored": False, "detail": "donor could not be read back", "quota": None}
    _, marker = parse_marker(fresh["description"])
    current = {d: fresh["quota"][d] for d in DIMENSIONS}
    if marker is not None:
        return {**base, "restored": False, "detail": "headroom marker still on the donor", "quota": current}
    if current != baseline:
        return {**base, "restored": False, "detail": "quota differs from the original", "quota": current}
    return {**base, "restored": True, "quota": current}


def raise_headroom(
    donor: dict,
    needed: dict,
    get_project: Callable[[str], dict],
    update_project: Callable[[str, dict], Any],
    get_cluster: Callable[[str], dict],
    sleep: Callable[[float], Any] = time.sleep,
) -> None:
    """Lowers an already-lowered donor further when a later caller needs more than was freed."""

    def plan(latest: dict) -> dict | None:
        lowered = plan_donor_quota(get_cluster(donor["clusterId"]), latest["quota"], needed)
        if lowered is None and unmet(latest):
            raise AssertionError(f"The {donor['name']} project cannot free more quota for this run: {unmet(latest)}")
        return None if lowered is None else _payload(latest, latest["description"], lowered)

    def unmet(latest: dict) -> list[str]:
        cluster = get_cluster(donor["clusterId"])
        return [
            d
            for d in DIMENSIONS
            if cluster["availableResources"][d] - cluster["allocatedResources"][d] < needed.get(d, 0)
        ]

    if not _mutate(donor["id"], get_project, update_project, plan, lambda latest: not unmet(latest), sleep):
        raise AssertionError(f"Could not lower the {donor['name']} quota further for this run")


def _builtin() -> Any:
    return BuiltIn()


def _projects_and_updater() -> tuple[Any, Callable[[str, dict], Any]]:
    b = _builtin()
    return b, lambda pid, data: b.run_keyword("Update project", pid, data, "expected_status=200")


@keyword
def free_quota_headroom_for_run(
    donor_name: str,
    cpu_milli_cores: int,
    memory_bytes: int,
    ephemeral_storage_bytes: int,
    gpu_count: int,
    force: bool = False,
) -> None:
    """Lowers ``donor_name`` when it is set; a repeat call only acts when it needs more than before.

    ``force`` skips that shortcut and checks the cluster's current free capacity, for a scenario
    whose quota must be admitted whatever other scenarios reserved before it.
    """
    global _needed, _owns, _baseline, _lowered
    if not donor_name:
        return
    # Here rather than only in the callers, so none can lower a donor that kept projects would hold
    # for good: their quota is never given back, so the donor's never is either.
    # The donor this call would lower, not the run's configured one: a caller may name it directly.
    _builtin().run_keyword("A donor is refused when the run keeps its projects", donor_name)
    needed = {
        "cpuMilliCores": int(cpu_milli_cores),
        "memoryBytes": int(memory_bytes),
        "ephemeralStorageBytes": int(ephemeral_storage_bytes),
        "gpuCount": int(gpu_count),
    }
    if not force and _needed is not None and all(needed[d] <= _needed[d] for d in DIMENSIONS):
        return
    first = _needed is None
    target = {d: max(needed[d], (_needed or {}).get(d, 0)) for d in DIMENSIONS}
    b, update = _projects_and_updater()
    get_project = lambda pid: b.run_keyword("Get project", pid, "expected_status=200").json()  # noqa: E731
    get_cluster = lambda cid: b.run_keyword("Get cluster", cid, "expected_status=200").json()  # noqa: E731
    projects = b.run_keyword("Get projects", "expected_status=200").json()["data"]
    donor = next((p for p in projects if p["name"] == donor_name), None)
    if first and donor is not None:
        _, marker = parse_marker(donor["description"])
        _baseline = marker["original"] if marker is not None else {d: donor["quota"][d] for d in DIMENSIONS}
    failure: Exception | None = None
    try:
        if _owns and donor is not None:
            raise_headroom(donor, needed, get_project, update, get_cluster)
        else:
            clusters = b.run_keyword("Get clusters", "expected_status=200").json()["data"]
            _owns = free_headroom(
                projects,
                clusters,
                donor_name,
                needed,
                update,
                get_project,
                _RUN_ID,
                time.time(),
                get_cluster=get_cluster,
            )
            if _owns:
                b.log(f"Lowered quota of {donor_name} for this run; recorded on the project description", "WARN")
    except Exception as exc:  # noqa: BLE001 - re-raised below once the donor's quota has been recorded
        failure = exc
    # A failed expansion may still have lowered the donor, so the snapshot is taken on every path;
    # an unreadable donor leaves it unknown rather than stale.
    if donor is not None:
        try:
            confirmed_donor = get_project(donor["id"])
            _lowered = {d: confirmed_donor["quota"][d] for d in DIMENSIONS}
        except Exception:  # noqa: BLE001 - the original failure, if any, is the one to report
            _lowered = None
    if failure is not None:
        raise failure
    _needed = target


def _write_evidence(b: Any, donor_name: str, failure: Exception | None = None) -> None:
    """Reads the donor back and writes quota-headroom.json; never raises."""
    fresh = None
    try:
        get_project = lambda pid: b.run_keyword("Get project", pid, "expected_status=200").json()  # noqa: E731
        projects = b.run_keyword("Get projects", "expected_status=200").json()["data"]
        donor = next((p for p in projects if p["name"] == donor_name), None)
        fresh = get_project(donor["id"]) if donor is not None else None
    except Exception:  # noqa: BLE001 - an unreadable donor is itself the evidence
        fresh = None
    evidence = restoration_evidence(donor_name, _baseline, fresh, _lowered)
    if failure is not None:
        evidence["failure"] = str(failure)
    output_dir = b.get_variable_value("${OUTPUT DIR}")
    if output_dir:
        try:
            pathlib.Path(output_dir, "quota-headroom.json").write_text(json.dumps(evidence))
        except OSError as exc:
            # A full or read-only output volume must not hide the restoration failure the caller re-raises.
            b.log(f"Could not write quota-headroom.json: {exc}", "WARN")


@keyword
def record_quota_headroom_evidence(donor_name: str) -> None:
    """Writes the donor's quota evidence without restoring it, for runs that must keep it lowered."""
    if donor_name:
        _write_evidence(_builtin(), donor_name)


@keyword
def restore_quota_headroom_after_run(donor_name: str) -> None:
    """Puts back the donor quota lowered by this run. A no-op when this run did not lower it."""
    if not donor_name:
        return
    b, update = _projects_and_updater()
    get_project = lambda pid: b.run_keyword("Get project", pid, "expected_status=200").json()  # noqa: E731
    failure: Exception | None = None
    try:
        projects = b.run_keyword("Get projects", "expected_status=200").json()["data"]
        restore_headroom(projects, donor_name, update, _RUN_ID, get_project)
    except Exception as exc:  # noqa: BLE001 - any failure must still leave the evidence artifact
        failure = exc
    # Written whether or not restoring raised: the report needs the read-back most when it failed.
    _write_evidence(b, donor_name, failure)
    if failure is not None:
        raise failure
