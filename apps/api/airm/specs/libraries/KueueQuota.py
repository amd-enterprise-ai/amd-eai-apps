# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Robot Framework helpers for sizing Kueue quota-exhaustion workloads.

Preemption tests must first reach a state where Kueue *cannot* admit one more workload.
Kueue decides admission on quota, never on how many GPUs the nodes actually have, and an
AIRM project queue sits in a cohort whose idle quota it may borrow. A cluster with 8 GPUs
can therefore admit far more than 8 single-GPU Jobs — every one of them accepted, none
suspended, and the pods that find no free GPU merely stay unschedulable. Sizing the fill
from node capacity leaves the queue unsaturated and the preemption under test never fires.
"""

from __future__ import annotations

import json
from typing import Any

GPU_RESOURCE = "amd.com/gpu"

# Filling a queue means one Job per admissible GPU, so an implausibly large quota would have
# the test carpet the cluster with Jobs and then time out. Refuse instead: a cohort quota that
# far exceeds any real GPU cluster means the environment cannot demonstrate preemption at all,
# and saying so beats a three-minute wait ending in "nothing is suspended".
#
# This is coupled to that wait. The caller polls for settlement with a 3-minute budget, and every
# Job in the fill has to be admitted or queued within it — so the cap is the largest batch expected
# to settle in that time, not an arbitrary ceiling. Raising one without the other converts a
# refusal that names the problem into a timeout that does not.
MAX_EXHAUSTION_JOBS = 64

# Consecutive per-peer readings of each cohort's GPU usage, keyed by the ClusterQueue being sized.
# The observation is stateful by nature — "has this stopped moving" cannot be answered by one
# sample — and it lives here rather than in a .resource file so the polling layer stays declarative
# and the decision stays unit-testable.
_COHORT_USAGE_SEEN: dict[str, dict[str, int]] = {}


def exhaustion_job_count(
    cluster_queues_json: str,
    cluster_queue_name: str,
    gpu_resource: str = GPU_RESOURCE,
    max_jobs: int = MAX_EXHAUSTION_JOBS,
) -> int:
    """Return how many single-GPU Jobs saturate ``cluster_queue_name`` and leave one unadmitted.

    ``cluster_queues_json`` is the output of ``kubectl get clusterqueues -o json``. The count is
    what the queue can admit *right now* — its own free quota plus what its cohort can currently
    lend — plus one.

    Quota already in use is excluded because Kueue admits on quota while the scheduler places on
    hardware, and the two part company as soon as a peer is holding some. Sizing from total nominal
    quota on a cohort where a long-lived workload holds GPUs admits more Jobs than there are free
    GPUs: the surplus counts as admitted but never runs, and preempting a workload that holds no
    GPU frees quota without freeing hardware — so the workload under test is admitted and still
    waits for a GPU nobody released.
    """
    queues = _queues_by_name(cluster_queues_json)
    target = queues.get(cluster_queue_name)
    if target is None:
        raise AssertionError(
            f"ClusterQueue {cluster_queue_name} not found among {sorted(queues)}; "
            "the project's queue must exist before its quota can be exhausted"
        )

    # Two bounds, and the fill is limited by whichever binds. The cohort cannot hand out more than
    # it collectively has free, and this queue cannot take more than its own free quota plus what
    # it is still permitted to borrow. Both are computed from signed remainders so that a queue
    # already overdrawn — this one or a peer — subtracts from the pool instead of reading as zero.
    own_free = _nominal_quota(target, gpu_resource) - _reserved_quota(target, gpu_resource)
    peers_free = _cohort_peer_lendable(queues, cluster_queue_name, gpu_resource)

    # A queue reserving beyond its own quota has already spent that much of its borrowingLimit, so
    # what remains is the cap minus the part it is standing on. Applying the whole cap again would
    # let the fill claim borrowing this queue has taken twice over.
    already_borrowed = max(-own_free, 0)
    limit = _borrowing_limit(target, gpu_resource)
    borrow_headroom = None if limit is None else max(limit - already_borrowed, 0)
    borrowable = peers_free if borrow_headroom is None else min(peers_free, borrow_headroom)

    cohort_has = own_free + peers_free
    this_queue_may_take = max(own_free, 0) + max(borrowable, 0)
    admissible = max(min(cohort_has, this_queue_may_take), 0)
    if admissible <= 0:
        raise AssertionError(
            f"ClusterQueue {cluster_queue_name} can admit no {gpu_resource} at all "
            f"(own free quota {own_free}, cohort free {cohort_has}); GPU preemption cannot be "
            "exercised here"
        )

    count = admissible + 1
    if count > max_jobs:
        raise AssertionError(
            f"ClusterQueue {cluster_queue_name} can admit {admissible} {gpu_resource}, which would "
            f"need {count} filler Jobs to exhaust (limit {max_jobs}); the cohort quota is too large "
            "for this cluster to demonstrate preemption"
        )
    return count


def top_up_job_count(
    cluster_queues_json: str,
    cluster_queue_name: str,
    filler_count: int,
    gpu_resource: str = GPU_RESOURCE,
    max_jobs: int = MAX_EXHAUSTION_JOBS,
) -> int:
    """Return how many more single-GPU Jobs a queue that has already been filled still needs.

    Zero means the queue can admit nothing more, which is the saturated state a preemption
    scenario wants. Any other value is a full ``exhaustion_job_count`` (admissible slots plus one
    queued): the surplus filler from the first fill may already have been admitted into freed
    capacity, so nothing can be assumed still suspended.

    The cap is enforced against every filler submitted so far, ``filler_count`` included, because
    repeated top-ups would otherwise each stay under it while the total flooded the cluster.
    Anything other than "admits nothing" — a missing queue, an oversized quota — propagates.
    """
    try:
        count = exhaustion_job_count(
            cluster_queues_json, cluster_queue_name, gpu_resource, max_jobs=max_jobs + 1_000_000
        )
    except AssertionError as error:
        if f"can admit no {gpu_resource}" in str(error):
            return 0
        raise

    if filler_count + count > max_jobs:
        raise AssertionError(
            f"ClusterQueue {cluster_queue_name} needs {count} more filler Jobs to stay saturated, which "
            f"would bring the fill to {filler_count + count} (limit {max_jobs}); the queue keeps gaining "
            "capacity faster than this cluster can demonstrate preemption"
        )
    return count


def cohort_peer_gpu_usage(
    cluster_queues_json: str,
    cluster_queue_name: str,
    gpu_resource: str = GPU_RESOURCE,
) -> dict[str, int]:
    """Return how much ``gpu_resource`` each cohort peer of ``cluster_queue_name`` holds right now.

    A fill is sized from what the queue may borrow, which is what its peers would lend if idle. The
    hazard is not a peer that holds GPUs — it is a peer that *lets go* of them after the fill has
    settled, because Kueue then admits the workload under test into the freed slot instead of
    evicting an incumbent, and a preemption scenario stops exercising preemption while still
    looking like it ran.

    So the caller waits for these numbers to stop moving, not for them to reach zero. Shared
    projects run workloads that hold a GPU for as long as they are deployed — an AIM predictor
    Deployment, for one — and waiting for those to go away never returns.

    Reported per peer rather than as a cohort total: one peer releasing two GPUs while another
    admits two leaves the total unchanged, so a summed reading calls a cohort in motion steady.

    Peers in other cohorts are excluded: they can neither lend to this queue nor release into it.
    """
    queues = _queues_by_name(cluster_queues_json)
    target = queues.get(cluster_queue_name)
    if target is None:
        raise AssertionError(
            f"ClusterQueue {cluster_queue_name} not found among {sorted(queues)}; "
            "the project's queue must exist before its cohort can be inspected"
        )

    cohort = _cohort(target)
    if not cohort:
        return {}

    return {
        name: _reserved_quota(queue, gpu_resource)
        for name, queue in queues.items()
        if name != cluster_queue_name and _cohort(queue) == cohort
    }


def verify_cohort_gpu_usage_settled(
    cluster_queues_json: str,
    cluster_queue_name: str,
    gpu_resource: str = GPU_RESOURCE,
) -> int:
    """Fail until this cohort's peer GPU usage repeats a reading, and return the settled figure.

    Designed to be polled: each call records one observation and compares it with the previous
    one, so the caller's existing retry interval supplies the spacing and no sleep is needed. The
    recorded reading is discarded as soon as the wait settles, so it can never stand in as the
    "previous" sample for a later wait — that would turn a one-sample read into a verdict.

    Zero settles immediately. That is sound for the release hazard — peers holding nothing have
    nothing to hand back — and keeps the common empty-cohort path from paying for a second poll. It
    does NOT prove a peer will not acquire quota afterwards: no finite number of zero samples can.
    Such an acquisition can only reduce the available quota after sizing, and the fill's own
    exhaustion check then rejects the admitted-but-unplaceable baseline rather than calling it
    preemption-ready.

    More generally, this narrows the observation window; it does not close it. A peer that has held
    a steady figure can still release or acquire afterwards, and no number of samples can prove it
    will not. Usage on these shared projects also includes workloads that hold a GPU for as long as
    they are deployed, so waiting for an idle cohort never returns. What the repeated nonzero check
    rules out is a fill sized while the cohort is visibly mid-move. A move that happens afterwards
    is caught and named by the fill or preemption checks rather than accepted as a valid baseline.
    """
    usage = cohort_peer_gpu_usage(cluster_queues_json, cluster_queue_name, gpu_resource)
    total = sum(usage.values())
    if total == 0:
        _COHORT_USAGE_SEEN.pop(cluster_queue_name, None)
        return 0

    previous = _COHORT_USAGE_SEEN.get(cluster_queue_name)
    _COHORT_USAGE_SEEN[cluster_queue_name] = usage
    if previous is None:
        raise AssertionError(
            f"Cohort peers of {cluster_queue_name} hold {total} {gpu_resource}; one reading cannot "
            "tell a steady cohort from one still releasing, so the fill is not sized from it yet"
        )
    if previous != usage:
        moved = sorted(name for name in set(previous) | set(usage) if previous.get(name, 0) != usage.get(name, 0))
        detail = ", ".join(f"{name} {previous.get(name, 0)} -> {usage.get(name, 0)}" for name in moved)
        raise AssertionError(
            f"Cohort peers of {cluster_queue_name} are still moving {gpu_resource} ({detail}); "
            "sizing a fill mid-move counts capacity that is not settled, and the workload under "
            "test is later admitted into a released slot instead of preempting an incumbent"
        )

    # Settling ends this wait, so the reading has served its purpose. Keeping it would let a LATER
    # wait — a different scenario, minutes on — settle on its very first sample just because the
    # figures happen to match, which is exactly the one-sample verdict this function exists to
    # refuse. The history spans one wait, never the process.
    _COHORT_USAGE_SEEN.pop(cluster_queue_name, None)
    return total


def reset_cohort_gpu_usage_tracking() -> None:
    """Forget every recorded cohort reading, so the next wait starts with no history.

    LOAD-BEARING, not a test convenience. "Get GPU exhaustion job count for namespace" calls this
    immediately before its retry loop, and that call is the only thing guaranteeing the two
    readings compared come from the same wait: a wait that exhausts its budget leaves its last
    reading behind, and without the reset the next wait settles on its very first sample — the
    one-sample verdict the settle check exists to withhold. Removing the call reintroduces that.
    """
    _COHORT_USAGE_SEEN.clear()


def resolve_local_queue(local_queues_json: str, namespace: str) -> list[str]:
    """Return ``[local_queue_name, cluster_queue_name]`` for the queue that admits ``namespace``.

    AIRM names a project's LocalQueue after the project, so the queue named for the namespace is
    the one its workloads are bound to. It is selected by name rather than taken from the head of
    the list, because list order is not a contract and an unrelated queue in the same namespace
    would silently size the fill against the wrong quota.

    A namespace whose only queue is named something else is still unambiguous, so a sole queue is
    accepted. Several queues with none named for the project are not: picking one would decide,
    invisibly, which quota the whole scenario is measured against.
    """
    queues = _list(_dict(json.loads(local_queues_json)).get("items"))
    if not queues:
        raise AssertionError(
            f"Namespace {namespace} has no LocalQueue, so Kueue cannot admit any workload submitted "
            "there and no quota governs it"
        )

    selected = next((q for q in queues if _name(q) == namespace), None)
    if selected is None:
        if len(queues) > 1:
            names = ", ".join(sorted(_name(q) for q in queues))
            raise AssertionError(
                f"Namespace {namespace} has several LocalQueues ({names}) and none is named for the "
                "project, so which one admits its workloads is ambiguous"
            )
        selected = queues[0]

    cluster_queue = str(_dict(_dict(selected).get("spec")).get("clusterQueue") or "")
    if not cluster_queue:
        raise AssertionError(
            f"LocalQueue {_name(selected)} in namespace {namespace} names no ClusterQueue, so Kueue "
            "cannot admit workloads from it"
        )
    return [_name(selected), cluster_queue]


def assert_cluster_queue_gpu_quota(
    cluster_queues_json: str,
    cluster_queue_name: str,
    expected_gpu_quota: int | str,
    gpu_resource: str = GPU_RESOURCE,
) -> int:
    """Assert a ClusterQueue carries ``expected_gpu_quota`` of ``gpu_resource``, and return it.

    Used to establish that AIRM has reconciled a project quota change into Kueue before anything
    reads the queue: the API reports the new quota as soon as AIRM records it, which is earlier
    than the queue carries it.

    A bare number comparison cannot establish that, because three different situations all produce
    zero: the queue does not exist yet, it exists but does not cover ``gpu_resource`` yet, and it
    genuinely carries a quota of zero. Asking a zero-quota project whether its queue reports zero
    is then vacuously true before any reconciliation has happened — which is exactly the case the
    quota-preemption filler creates. So each situation is distinguished, and only a queue that
    positively declares the resource at the expected value passes.
    """
    wanted = int(expected_gpu_quota)
    queues = _queues_by_name(cluster_queues_json)

    target = queues.get(cluster_queue_name)
    if target is None:
        raise AssertionError(
            f"ClusterQueue {cluster_queue_name} does not exist yet (found {sorted(queues)}); "
            "AIRM has not created the project's queue."
        )

    entries = _resource_entries(target, gpu_resource)
    if not entries:
        raise AssertionError(
            f"ClusterQueue {cluster_queue_name} does not declare {gpu_resource} yet, so it carries no "
            f"GPU quota at all — that is not the same as carrying {wanted}. AIRM has not reconciled "
            "the project's GPU quota into Kueue."
        )

    actual = _nominal_quota(target, gpu_resource)
    if actual != wanted:
        raise AssertionError(
            f"ClusterQueue {cluster_queue_name} declares {actual} {gpu_resource}, not the {wanted} "
            "AIRM was asked for; the quota change has not reached Kueue."
        )
    return actual


def _cohort_peer_lendable(queues: dict[str, Any], cluster_queue_name: str, gpu_resource: str) -> int:
    """Return what this queue's cohort peers collectively have free. MAY BE NEGATIVE.

    Peers net off against each other before any floor is applied: a peer already borrowing has
    taken capacity out of the shared pool, and that must cancel the headroom another peer is
    lending. Flooring each peer at zero counts the lender and ignores the borrower, reporting a
    cohort as having GPUs to lend while it is collectively overdrawn.
    """
    target = queues[cluster_queue_name]
    cohort = _cohort(target)
    if not cohort:
        return 0

    return sum(
        _lendable_quota(queue, gpu_resource)
        for name, queue in queues.items()
        if name != cluster_queue_name and _cohort(queue) == cohort
    )


def _queues_by_name(cluster_queues_json: str) -> dict[str, Any]:
    parsed = json.loads(cluster_queues_json)
    if isinstance(parsed, dict):
        items = parsed.get("items")
        if not isinstance(items, list):
            # A single queue object decodes to a dict with no "items", which would otherwise read as
            # an empty cluster and report the queue it was handed as missing from it.
            raise AssertionError(
                f"Expected a ClusterQueue listing, got a {parsed.get('kind') or 'JSON object'} with no "
                "'items' list. Quota is read from the whole set, so this must be the output of "
                "'kubectl get clusterqueues -o json' rather than a single queue."
            )
    else:
        items = parsed
    return {_name(queue): queue for queue in items if _name(queue)}


def _name(queue: Any) -> str:
    return str(_dict(_dict(queue).get("metadata")).get("name") or "")


def _cohort(queue: Any) -> str:
    return str(_dict(_dict(queue).get("spec")).get("cohort") or "")


def _resource_entries(queue: Any, gpu_resource: str) -> list[dict[str, Any]]:
    """Return the ``gpu_resource`` entries a ClusterQueue declares, refusing more than one.

    Within a resourceGroup, ``flavors`` are alternative ways to satisfy a workload, not additive
    pools — so summing them assumes they add up, and taking the largest assumes they are exclusive.
    Neither is established by the object, and sizing a fill from the wrong one leaves the queue
    unsaturated.

    It does not arise here. AIRM maps every quota to the cluster's default resource flavour,
    so an AIRM-managed queue declares the GPU
    resource exactly once. Every queue it emits is one project's quota — the peers a project
    borrows from are those same project queues, not a separate pool object. If that ever changes,
    this refuses by name instead of silently picking a number, and whoever adds node-pools gets
    told to model flavor selection rather than discovering a fill that cannot saturate.
    """
    entries: list[dict[str, Any]] = []
    declaring_flavors: list[str] = []
    for group in _list(_dict(_dict(queue).get("spec")).get("resourceGroups")):
        for flavor in _list(_dict(group).get("flavors")):
            flavor_name = str(_dict(flavor).get("name") or "<unnamed>")
            for resource in _list(_dict(flavor).get("resources")):
                if _dict(resource).get("name") == gpu_resource:
                    entries.append(_dict(resource))
                    declaring_flavors.append(flavor_name)

    if len(entries) > 1:
        # Declarations and flavors are counted separately: one flavor can declare the resource
        # twice, and reporting that as "2 flavors" sends the reader looking for a second flavor.
        flavors = ", ".join(sorted(set(declaring_flavors)))
        raise AssertionError(
            f"ClusterQueue {_name(queue)} declares {gpu_resource} {len(entries)} times, across "
            f"flavor(s) {flavors}. Flavors are alternatives rather than additive pools, so how much "
            "this queue can admit depends on which one each workload is assigned — model that "
            "selection instead of combining them. AIRM maps all quota to the default flavour, so "
            "this queue was not created by AIRM."
        )
    return entries


def _nominal_quota(queue: Any, gpu_resource: str) -> int:
    entries = _resource_entries(queue, gpu_resource)
    return _quantity(entries[0].get("nominalQuota"), "nominalQuota") if entries else 0


def _lendable_quota(queue: Any, gpu_resource: str) -> int:
    """Return what ``queue`` currently contributes to its cohort's free pool. MAY BE NEGATIVE.

    A queue holding less than its own quota contributes the remainder, capped by any lendingLimit.
    A queue holding MORE than its own quota is borrowing, and that borrowed capacity has already
    been taken out of the shared pool — so its contribution is negative and must stay negative.
    Clamping each peer at zero loses exactly that, and reports a cohort as having capacity another
    queue is already standing on.

    The cap applies to what is free, not to the quota before the queue's own workloads are counted:
    a peer with 8 GPUs of quota, a lendingLimit of 2 and 4 reserved has 4 free and may lend 2 of
    them. Capping first and subtracting afterwards reports 0 and undersizes the fill.
    """
    entries = _resource_entries(queue, gpu_resource)
    if not entries:
        # A queue that does not cover the resource can neither lend it nor borrow it.
        return 0

    nominal = _quantity(entries[0].get("nominalQuota"), "nominalQuota")
    free = nominal - _reserved_quota(queue, gpu_resource)
    limit = entries[0].get("lendingLimit")
    return free if limit is None else min(free, _quantity(limit, "lendingLimit"))


def _reserved_quota(queue: Any, gpu_resource: str) -> int:
    """Return how much ``gpu_resource`` a ClusterQueue has reserved right now.

    Read from the status rather than the spec: the spec says what a queue is entitled to, only the
    status says what it is holding.

    ``flavorsReservation`` is the quota reserved by the workloads ASSIGNED to the queue;
    ``flavorsUsage`` covers those already ADMITTED. Admission is judged against the reservation, so
    a workload that has reserved quota but is not yet counted as used still blocks the next one —
    reading usage there reports capacity that cannot actually be admitted against. Usage is the
    fallback only for a status that does not report reservations at all — which is a missing field,
    NOT an empty one. A queue reporting an empty reservation list is reporting that it holds
    nothing; reading its usage instead would report a queue that has released everything as still
    occupying whatever it last ran.
    """
    status = _dict(_dict(queue).get("status"))
    reserved = status.get("flavorsReservation")
    flavors = _list(reserved) if isinstance(reserved, list) else _list(status.get("flavorsUsage"))
    total = 0
    for flavor in flavors:
        for resource in _list(_dict(flavor).get("resources")):
            entry = _dict(resource)
            if str(entry.get("name") or "") == gpu_resource:
                total += _quantity(entry.get("total"), "total")
    return total


def _borrowing_limit(queue: Any, gpu_resource: str) -> int | None:
    """Return the queue's borrowing cap, or ``None`` when borrowing is unlimited.

    A queue whose resource groups never mention ``gpu_resource`` borrows *nothing*: Kueue only
    admits a resource a ClusterQueue actually covers. Reading that absence as "no cap, therefore
    unlimited" would hand the queue its whole cohort's quota and size the fill from a queue that
    cannot admit a single GPU workload.
    """
    entries = _resource_entries(queue, gpu_resource)
    if not entries:
        return 0
    limit = entries[0].get("borrowingLimit")
    return None if limit is None else _quantity(limit, "borrowingLimit")


def _quantity(value: Any, field: str) -> int:
    if value is None:
        return 0
    try:
        return int(str(value))
    except ValueError:
        raise AssertionError(f"Unsupported {field} quantity {value!r}; GPU quotas must be whole numbers") from None


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []
