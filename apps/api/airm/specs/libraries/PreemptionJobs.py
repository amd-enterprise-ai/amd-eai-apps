# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Robot Framework helpers for reading preemption state out of a batch of Jobs.

Kueue preemption is only observable as a *transition*: a workload that held resources stops
holding them. A count of suspended Jobs cannot see that, because exhausting the queue in the
first place already leaves one suspended — an assertion on the count is satisfied before the
preempting workload is ever submitted.

So the caller snapshots which filler Jobs were holding a GPU once the batch settled, and these
helpers compare a later snapshot against that baseline.

Holding a GPU is read from the **pod**, not from the Job's counters. ``Job.status.active`` counts
pods that are merely Pending, so it cannot tell a workload that got a GPU from one queued for
one — and that distinction is the whole point here: evicting a workload that never had a GPU
frees quota without freeing a GPU, and the preempting workload still cannot run.
"""

from __future__ import annotations

import json
from typing import Any

from robot.libraries.BuiltIn import BuiltIn

RUNNING = "running"
# The scheduler has bound the pod to a node, so its GPU is already reserved even though the
# container has not started. Preempting this workload frees a real GPU, and waiting for it to
# reach Running is waiting for something that changes nothing about GPU tenancy.
SCHEDULED = "scheduled"
SUSPENDED = "suspended"
# Admitted by Kueue, but the scheduler cannot place the pod — on a cluster whose queue quota
# exceeds its GPUs this is where the surplus workloads sit, indefinitely.
UNSCHEDULABLE = "unschedulable"
# The Job finished (succeeded or failed). It will never hold a GPU again.
FINISHED = "finished"
# A pod exists but the scheduler has not decided yet: it may still get a GPU or be refused one.
STARTING = "starting"
# Admitted with no pod yet, or the Job is not in the snapshot at all.
PENDING = "pending"
MISSING = "missing"

# A workload occupies a GPU from the moment its pod is bound to a node, not from the moment the
# container starts. Both states are therefore preemption victims worth counting.
HOLDS_GPU = (RUNNING, SCHEDULED)

# The GPU resource these tests schedule against. Declared here rather than imported from the quota
# library so this module stays loadable on its own, which is how its unit tests load it.
GPU_RESOURCE = "amd.com/gpu"

# States a filler can still leave under its own steam. Settlement waits these out; the others are
# end states, so a batch made only of them has stopped moving.
TRANSIENT = (PENDING, MISSING, STARTING)

# Verdicts an observation can reach. A holder that must not hold, or an incumbent that was
# preempted, is DECIDED: it happened, and no later sample un-happens it, so a caller holding an
# invariant across a window must latch it. UNDECIDED means the cluster has not answered yet — the
# scheduler has not ruled, or the workload is not visible — and a caller must keep polling rather
# than treat it as either outcome.
SATISFIED = "satisfied"
VIOLATED = "violated"
UNDECIDED = "undecided"


# The single state that positively establishes this workload was REFUSED a GPU.
#
# Deliberately narrow, because the check this feeds asserts a refusal and every other state is
# compatible with the opposite:
#   STARTING / PENDING — the scheduler has not ruled, so the workload may bind a GPU right after
#                        the sample that observed it;
#   MISSING            — a Job we cannot see is one we cannot vouch for;
#   FINISHED           — proves only that it holds no GPU *now*. A workload that was admitted, ran
#                        on a GPU and then exited is FINISHED too, so accepting it lets the
#                        negative scenario conclude "never admitted" about a workload that ran;
#   UNSCHEDULABLE      — the workload was ADMITTED. Kueue suspends what it refuses, and a suspended
#                        Job has no pods at all, so reaching any pod state at all means quota was
#                        already granted and the Job unsuspended. An unschedulable pod therefore
#                        reports the node scheduler declining to place an admitted workload — for
#                        GPU, CPU, memory, or a taint, indistinguishably — not Kueue refusing it a
#                        GPU. `assert_quota_is_exhausted` already reads this state the same way,
#                        refusing an unplaceable filler because "its quota is spent, so the queue
#                        still has room"; accepting it here as a refusal would contradict that.
REFUSED_A_GPU = (SUSPENDED,)


def job_states(jobs_json: str, pods_json: str, job_names: list[str]) -> dict[str, str]:
    """Classify each named Job from one Job snapshot and one pod snapshot of its namespace.

    One snapshot per kind for the whole batch, rather than a read per Job: separate reads observe
    different moments and produce self-contradictory censuses while Kueue is mid-preemption.
    """
    jobs = {_name(job): job for job in _list(_parsed(jobs_json).get("items"))}
    pods = _pods_by_job(pods_json)
    return {name: _state(jobs.get(name), pods.get(name, [])) for name in job_names}


def assert_quota_is_exhausted(
    jobs_json: str, pods_json: str, job_names: list[str], require_suspended: bool = True
) -> dict[str, str]:
    """Assert the batch has settled into a state worth preempting, and return it as the baseline.

    Four conditions, and the caller polls until all hold:

    * **Quota is exhausted** — at least one Job could not be admitted at all. A Job admitted but
      unplaceable does *not* count: its quota is spent, so the queue still has room and a
      higher-priority workload would be admitted without preempting anything.
    * **Something holds a GPU** — at least one pod is bound to a node. Bound, not started: the
      scheduler reserves the GPU when it binds.
    * **No filler can still change state** — none is pending, missing, or starting. Freezing the
      baseline while the batch is still forming understates which workloads hold a GPU, and every
      later assertion measures against that short set.
    * **Every admitted filler could actually be placed** — none is admitted-but-unschedulable, which
      would mean the queue may admit more GPUs than the cluster can place. Kueue decides preemption
      on quota, so it is free to evict one of those, freeing quota but no GPU and leaving the
      workload under test admitted and still unschedulable.

    ``require_suspended=False`` drops the first condition for a caller that has already proven from
    the ClusterQueue that no quota remains: every filler may then be admitted with none suspended.

    Returns the whole census rather than just the running names: distinguishing a workload Kueue
    evicted from one the fill itself left suspended needs the states the fill settled into.
    """
    states = job_states(jobs_json, pods_json, job_names)

    # Settlement is reported first. A batch still admitting workloads has usually not suspended one
    # yet either, so reporting "nothing is queued behind it" first points at the fill size when the
    # honest answer is "ask again in five seconds".
    unsettled = sorted(name for name, state in states.items() if state in TRANSIENT)
    if unsettled:
        raise AssertionError(
            f"The batch has not settled: {len(unsettled)} workload(s) may still change state "
            f"({', '.join(unsettled)}). {_census(states)}. Freezing the baseline now would understate "
            "which workloads hold a GPU."
        )

    if require_suspended and SUSPENDED not in states.values():
        raise AssertionError(
            f"Kueue still has quota for every workload, so nothing is queued behind it: {_census(states)}. "
            "The fill is smaller than what the project's ClusterQueue may admit (its own quota plus "
            "what it borrows from its cohort)."
        )

    if not any(state in HOLDS_GPU for state in states.values()):
        raise AssertionError(
            f"The batch settled with no workload holding a GPU: {_census(states)}. "
            "Nothing can be preempted, so the scenario has no incumbent to evict — the cluster's "
            "GPUs are held elsewhere, or none can be scheduled here."
        )

    unplaceable = sorted(name for name, state in states.items() if state == UNSCHEDULABLE)
    if unplaceable:
        raise AssertionError(
            f"The queue may admit more GPUs than the cluster can place: {len(unplaceable)} filler(s) "
            f"were admitted but cannot be scheduled ({', '.join(unplaceable)}). {_census(states)}. "
            "Kueue decides preemption on quota, so it is free to evict one of those — which frees "
            "quota but no GPU, leaving the workload under test admitted and still unschedulable. "
            "Preemption cannot be demonstrated here until the queue's entitlement fits the GPUs "
            "this cluster can actually give it."
        )

    return states


def gpu_holding_jobs(baseline: dict[str, str]) -> list[str]:
    """Return the Jobs that were occupying a GPU in a settled baseline."""
    return sorted(name for name, state in baseline.items() if state in HOLDS_GPU)


def assert_namespace_released_its_gpus(pods_json: str, name_prefix: str) -> str:
    """Assert no pod named ``name_prefix``* still occupies a GPU, and return the census that shows it.

    Deleting a Job returns as soon as the API server accepts it; the pod keeps its GPU until the
    kubelet finishes terminating it. A suite whose teardown only deletes therefore hands the next
    test a cluster where its own previous workloads still hold the GPUs the next fill needs, and
    that fill saturates the queue's quota while occupying almost none of the hardware — so the
    workload under test is admitted into a queue full of workloads that hold nothing, and
    preempting them frees quota without freeing a GPU.

    Scoped by name, and that scope is the whole point. These project namespaces are shared: other
    products deploy long-lived GPU workloads into them — an inference predictor Deployment holds a
    GPU for as long as it is deployed. Waiting for *every* GPU pod means waiting for workloads this
    suite never created and cannot delete, which is a guaranteed timeout rather than a clean start.

    Pods that want no GPU are ignored: they share the project namespace and never delay a GPU fill.
    """
    holders = sorted(
        _name(pod)
        for pod in _list(_parsed(pods_json).get("items"))
        if _name(pod).startswith(name_prefix) and _requests_gpu(_dict(pod)) and _pod_state(_dict(pod)) in HOLDS_GPU
    )
    if holders:
        raise AssertionError(
            f"{len(holders)} GPU-holding pod(s) matching {name_prefix}* have not released their "
            f"GPUs yet: {', '.join(holders)}"
        )
    return f"no {name_prefix}* pod in the namespace holds a GPU"


def _requests_gpu(pod: dict[str, Any]) -> bool:
    """Whether the pod asks for a GPU in any of its containers.

    Only ``spec.containers``: the workloads these suites submit declare their GPU there. A pod that
    asks for one solely in an ``initContainer`` reads as wanting none.
    """
    for container in _list(_dict(pod.get("spec")).get("containers")):
        resources = _dict(_dict(container).get("resources"))
        for section in ("limits", "requests"):
            if _dict(resources.get(section)).get(GPU_RESOURCE) is not None:
                return True
    return False


def assert_gpu_holding_workloads_were_preempted(
    jobs_json: str,
    pods_json: str,
    baseline: dict[str, str],
    description: str,
    expected_count: int | str = 1,
) -> list[str]:
    """Assert at least ``expected_count`` workloads that were occupying a GPU got preempted.

    Only a transition out of the baseline's GPU-holding set is evidence — which includes a pod
    bound but not yet started, since preempting it frees a real GPU. A workload that was already
    suspended proves nothing, since saturating the queue is what suspended it. ``description``
    names the workloads for diagnostics (a priority class, or the role they play in the scenario).

    Returns the workloads preempted out of a GPU. There is no second "evicted but held no GPU"
    list: the baseline this measures against cannot contain an admitted-but-unschedulable
    workload, because settling refuses one, so an eviction that frees quota and no GPU has no way
    to reach here.
    """
    wanted = int(expected_count)
    previously_holding = gpu_holding_jobs(baseline)
    if len(previously_holding) < wanted:
        raise AssertionError(
            f"Only {len(previously_holding)} {description} workload(s) were holding a GPU when the batch "
            f"settled, so {wanted} could never be preempted. The fill did not put enough workloads on GPUs."
        )

    states = job_states(jobs_json, pods_json, list(baseline))
    preempted = [name for name in previously_holding if states[name] == SUSPENDED]

    if len(preempted) >= wanted:
        return preempted

    # Nothing was evicted and every incumbent still holds its GPU, so the workload under test was
    # not competing for an occupied GPU at all: capacity appeared between the fill settling and
    # Kueue's admission decision — a cohort peer released, and Kueue borrowed the slot back rather
    # than preempting. That is the environment moving under the scenario, not a preemption defect,
    # and it reads identically in the counts, so it has to be named here or it gets debugged as one.
    detail = ""
    if _capacity_appeared(states, previously_holding):
        detail = (
            " Every incumbent still holds its GPU, so nothing was evicted and nothing needed to be: "
            "the queue gained capacity after the fill settled — a cohort peer released a GPU and "
            "Kueue borrowed that slot instead of preempting. The scenario's premise stopped holding "
            "between the Given and the When; this is the cluster moving, not preemption failing."
        )

    raise AssertionError(
        f"Expected {wanted} {description} workload(s) holding a GPU to be preempted, but {len(preempted)} "
        f"was/were ({', '.join(preempted) or 'none'}); {len(previously_holding)} held one when the batch "
        f"settled. {_census(states)}.{detail}"
    )


def _capacity_appeared(states: dict[str, str], previously_holding: list[str]) -> bool:
    return bool(previously_holding) and all(states[name] in HOLDS_GPU for name in previously_holding)


def capacity_appeared_instead_of_preemption(jobs_json: str, pods_json: str, baseline: dict[str, str]) -> bool:
    """Return True when every incumbent of the baseline still holds its GPU.

    Nothing was evicted and nothing needed to be: the scenario's premise (a saturated queue) stopped
    holding before Kueue decided, so the run says nothing about preemption and may be repeated.
    """
    states = job_states(jobs_json, pods_json, list(baseline))
    return _capacity_appeared(states, gpu_holding_jobs(baseline))


def should_recreate_contention(
    jobs_json: str, pods_json: str, baseline: dict[str, str], attempt: int, attempts: int
) -> bool:
    """Return True when a failed reclaim should be retried because its premise was lost.

    Only a lost premise with attempts left qualifies; a genuine preemption failure, or the last
    attempt, must surface as the failure it is.
    """
    return attempt < attempts - 1 and capacity_appeared_instead_of_preemption(jobs_json, pods_json, baseline)


def assert_challenger_workload_released(workloads_json: str, job_name: str) -> None:
    """Assert Kueue no longer holds a Workload owned by ``job_name``.

    The ClusterQueue keeps counting a deleted Job's quota reservation until its Workload is gone, so
    a saturation read taken earlier sees a phantom reservation and declares the queue full.
    """
    document = _parsed(workloads_json)
    owned = sorted(
        _name(workload)
        for workload in _list(document.get("items"))
        if any(
            _dict(owner).get("kind") == "Job" and _dict(owner).get("name") == job_name
            for owner in _list(_dict(_dict(workload).get("metadata")).get("ownerReferences"))
        )
    )
    if owned:
        raise AssertionError(f"Kueue still holds Workload(s) {', '.join(owned)} for deleted Job {job_name}")


def retry_when_contention_premise_is_lost(
    namespace: str, baseline_keyword: str, check_keyword: str, recreate_keyword: str, attempts: int = 3
) -> None:
    """Run ``check_keyword`` against a fresh baseline, re-creating the contention while its premise was lost.

    A cohort peer can release a GPU after the fill settled, so the challenger is admitted by borrowing
    it and nobody is evicted. Only that case, with attempts left, triggers ``recreate_keyword``; any
    other failure, and the last attempt, surface unchanged. ``recreate_keyword`` runs outside the
    recoverable check so a replacement that cannot be admitted fails the test instead of being retried.
    """
    builtin = BuiltIn()
    for attempt in range(int(attempts)):
        baseline = builtin.run_keyword(baseline_keyword)
        status, message = builtin.run_keyword_and_ignore_error(check_keyword, baseline)
        if status == "PASS":
            return
        builtin.log(f"Preemption not observed on attempt {attempt + 1}/{attempts}: {message}", "WARN")
        jobs = builtin.run_keyword("Get job snapshot in namespace", namespace)
        pods = builtin.run_keyword("Get pod snapshot in namespace", namespace)
        if not should_recreate_contention(jobs, pods, baseline, attempt, int(attempts)):
            raise AssertionError(message)
        builtin.log("Capacity appeared before the challenger was decided; re-creating the contention", "WARN")
        builtin.run_keyword(recreate_keyword)


def observe_incumbents_kept_their_gpus(
    jobs_json: str,
    pods_json: str,
    baseline: dict[str, str],
    description: str,
) -> tuple[str, str]:
    """Classify one sample of the same-priority negative invariant and explain it.

    Only a transition to SUSPENDED is preemption, and only preemption is DECIDED — it happened, and
    a later sample showing the workload resumed does not un-happen it. Everything else that stops an
    incumbent holding a GPU is UNDECIDED: it may be a pod restarting, an API read that missed the
    object, or a filler that ran out its sleep, and a caller polling across a window must be free to
    see it recover rather than have the window doomed by one bad sample.
    """
    previously_holding = gpu_holding_jobs(baseline)
    if not previously_holding:
        return UNDECIDED, (
            f"No {description} workloads were holding a GPU when the batch settled, so this scenario "
            "cannot tell preemption apart from an empty cluster."
        )

    states = job_states(jobs_json, pods_json, list(baseline))

    preempted = sorted(name for name in previously_holding if states[name] == SUSPENDED)
    if preempted:
        return VIOLATED, (
            f"{len(preempted)} {description} workload(s) that held a GPU were suspended "
            f"({', '.join(preempted)}) — a same-priority workload must not preempt them. {_census(states)}"
        )

    vanished = sorted(name for name in previously_holding if states[name] == MISSING)
    if vanished:
        return UNDECIDED, (
            f"{len(vanished)} {description} workload(s) that held a GPU are gone from the cluster "
            f"({', '.join(vanished)}) — deleted or TTL-reaped, so whether they were preempted first "
            f"cannot be established. This scenario needs incumbents it can keep observing. {_census(states)}"
        )

    # Everything that is neither still holding, nor suspended, nor vanished, nor a clean finish.
    # Enumerated as "not FINISHED" rather than as a list of bad states: an incumbent whose pod went
    # back to pending or starting has also stopped holding its GPU, and naming only the states
    # thought of at the time lets the next one through while a sibling still holds.
    lost = sorted(name for name in previously_holding if states[name] not in HOLDS_GPU and states[name] != FINISHED)
    if lost:
        detail = ", ".join(f"{name} is {states[name]}" for name in lost)
        return UNDECIDED, (
            f"{len(lost)} {description} workload(s) that held a GPU no longer do, and did not finish "
            f"({detail}) — they lost their GPU without Kueue suspending them, which is neither "
            f"preemption nor ending on their own, so this scenario no longer establishes that every "
            f"incumbent kept what it had. {_census(states)}"
        )

    still_holding = [name for name in previously_holding if states[name] in HOLDS_GPU]
    if not still_holding:
        departed = ", ".join(f"{name} is {states[name]}" for name in sorted(previously_holding))
        return UNDECIDED, (
            f"Every {description} workload that held a GPU has stopped holding one without being "
            f"suspended ({departed}) — they ended on their own rather than being preempted, so this "
            f"scenario can no longer tell preemption from an idle cluster. {_census(states)}"
        )

    return SATISFIED, f"{len(still_holding)} {description} workload(s) still hold a GPU"


def observe_workload_refusal(jobs_json: str, pods_json: str, job_name: str) -> tuple[str, str]:
    """Classify one sample of "this workload was refused a GPU" and explain it.

    Three outcomes, not two. Right after submission a workload has no pod, or one the scheduler has
    not ruled on — neither shows a refusal, but neither is a breach either, and a caller that treats
    them as one dooms its own observation window on the very first sample.
    """
    state = job_states(jobs_json, pods_json, [job_name])[job_name]
    if state in HOLDS_GPU:
        return VIOLATED, (
            f"Workload {job_name} is {state} — it was admitted to a GPU, which this scenario says must not happen."
        )
    if state in REFUSED_A_GPU:
        return SATISFIED, f"Workload {job_name} is {state}"
    if state == UNSCHEDULABLE:
        # Not a refusal and not an admission to a GPU: Kueue granted the quota and unsuspended the
        # Job — a suspended Job has no pods — and the node scheduler then declined to place it. The
        # scenario's premise is what broke, because a queue with room to admit this workload was
        # not saturated. Reporting it undecided fails the hold on a clear message rather than
        # concluding "refused" from a workload whose quota is already spent.
        return UNDECIDED, (
            f"Workload {job_name} was admitted and then could not be placed on a node. That is not a "
            "refusal: Kueue suspends what it declines, so an unsuspended Job with a pod already holds "
            "the quota it asked for, and the pod may be unplaceable for GPU, CPU, memory or a taint "
            "alike. It means the queue had room, so this scenario's saturation premise did not hold."
        )
    return UNDECIDED, (
        f"Workload {job_name} is {state}, which does not establish it was refused a GPU. Only a "
        "suspended workload shows that: anything else is either undecided, unobservable, or — for a "
        "finished workload — equally consistent with it having been admitted, run on a GPU and "
        "exited. This scenario needs a workload it can positively see was turned away."
    )


def _pods_by_job(pods_json: str) -> dict[str, list[dict[str, Any]]]:
    pods: dict[str, list[dict[str, Any]]] = {}
    for pod in _list(_parsed(pods_json).get("items")):
        labels = _dict(_dict(_dict(pod).get("metadata")).get("labels"))
        owner = str(labels.get("job-name") or labels.get("batch.kubernetes.io/job-name") or "")
        if owner:
            pods.setdefault(owner, []).append(_dict(pod))
    return pods


def _state(job: Any, pods: list[dict[str, Any]]) -> str:
    if job is None:
        return MISSING

    status = _dict(_dict(job).get("status"))
    conditions = [_dict(c) for c in _list(status.get("conditions"))]

    # Ordering here is deliberate, and each step is answering a different question.
    #
    # A finished Job wins outright: suspending something that has already completed or failed is
    # meaningless, and the workload will never hold a GPU again either way. The repo's own
    # production job-status classifier resolves terminal conditions ahead of suspension for the
    # same reason.
    #
    # Select on the condition's status, not on the first entry of a matching type. Kubernetes keeps
    # conditions it has flipped to "False", so a Job can carry Complete=False alongside Failed=True
    # — and picking whichever appears first then reads a failed Job as unfinished.
    if _has_true_condition(conditions, ("Complete", "Failed")):
        return FINISHED

    # spec.suspend is what Kueue itself writes when it declines to admit or evicts a workload; the
    # Suspended condition is what the Job controller writes a moment later in response. Reading
    # both means a workload counts as suspended from the instant Kueue decides, rather than after
    # a controller round-trip — a filler suspended with no pod yet would otherwise classify as
    # pending, which is transient, so settlement would wait for something already settled.
    #
    # It is also read ahead of the pods, which matters during an eviction: Kueue sets suspend and
    # the controller deletes the pods in a later reconcile, so a snapshot taken in that gap shows
    # suspend set while a pod is still Running. Kueue's own decision is the better answer there.
    # The negative invariant wants exactly that — eviction is what must not have happened — and the
    # positive one is not loosened in practice, because its scenario also requires the preempting
    # workload to reach a started pod, which cannot happen until the GPU is actually released.
    if _dict(_dict(job).get("spec")).get("suspend") is True:
        return SUSPENDED

    if _has_true_condition(conditions, ("Suspended",)):
        return SUSPENDED

    if not pods:
        return PENDING

    # Strongest state across the Job's pods, not a test over the set of phases. A Job that retried
    # under its backoffLimit keeps its old terminal pod alongside the replacement, so asking
    # "is any pod Failed?" before "is any pod placed?" reports a workload as finished while its new
    # pod holds a GPU.
    observed = {_pod_state(pod) for pod in pods}
    return min(observed, key=_POD_STATE_PRECEDENCE.index)


# Ordered strongest first. RUNNING and SCHEDULED both mean a GPU is occupied. STARTING outranks
# UNSCHEDULABLE because a Job with one unplaceable pod and one the scheduler has not judged yet can
# still end up on a GPU — settlement must wait for that, not record it as refused. FINISHED is last:
# a terminal pod only describes the workload when no pod of it is still live.
_POD_STATE_PRECEDENCE = (RUNNING, SCHEDULED, STARTING, UNSCHEDULABLE, FINISHED)


def _pod_state(pod: dict[str, Any]) -> str:
    phase = str(_dict(pod.get("status")).get("phase") or "")
    if phase == "Running":
        return RUNNING
    if phase in ("Succeeded", "Failed"):
        return FINISHED

    scheduling = _scheduling(pod)
    if scheduling == "bound":
        return SCHEDULED
    if scheduling == "unschedulable":
        return UNSCHEDULABLE
    return STARTING


def _scheduling(pod: dict[str, Any]) -> str:
    """Return "bound", "unschedulable", or "undecided" for one pod's PodScheduled condition.

    ``reason`` is load-bearing on a False condition and not decoration. Only ``Unschedulable`` means
    the scheduler has ruled the pod out; a False condition for any other reason (``SchedulerError``,
    or a transient binding failure) means it is still trying, so the pod is undecided and settlement
    keeps waiting instead of recording a refusal that was never made.
    """
    for condition in _list(_dict(pod.get("status")).get("conditions")):
        entry = _dict(condition)
        if entry.get("type") != "PodScheduled":
            continue
        if entry.get("status") == "True":
            return "bound"
        if str(entry.get("reason") or "") == "Unschedulable":
            return "unschedulable"
    return "undecided"


def _has_true_condition(conditions: list[dict[str, Any]], types: tuple[str, ...]) -> bool:
    return any(c.get("type") in types and c.get("status") == "True" for c in conditions)


def _census(states: dict[str, str]) -> str:
    counts: dict[str, int] = {}
    for state in states.values():
        counts[state] = counts.get(state, 0) + 1
    return "Workloads: " + ", ".join(f"{count} {state}" for state, count in sorted(counts.items()))


def _parsed(document: str) -> dict[str, Any]:
    return _dict(json.loads(document))


def _name(job: Any) -> str:
    return str(_dict(_dict(job).get("metadata")).get("name") or "")


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def assert_job_is_running(jobs_json: str, pods_json: str, job_name: str) -> str:
    """Assert one workload's pod has actually started, and return the state that shows it.

    RUNNING specifically, not merely holding a GPU. SCHEDULED means the scheduler bound the pod
    and reserved its GPU, which is the right bar for "did this workload take a GPU from someone" —
    but it is only consistent with "this workload is running", not evidence of it: a pod bound and
    still pulling its image has started nothing. The preemption scenarios assert that the
    preempting workload RAN, so this verifier holds out for that, and the caller polls.
    """
    state = job_states(jobs_json, pods_json, [job_name])[job_name]
    if state != RUNNING:
        raise AssertionError(f"Job {job_name} has no running pod: {state}")
    return state


def is_violation(verdict: str) -> bool:
    """True when an observation decided the invariant was broken."""
    return verdict == VIOLATED


def is_satisfied(verdict: str) -> bool:
    """True when an observation decided the invariant holds."""
    return verdict == SATISFIED
