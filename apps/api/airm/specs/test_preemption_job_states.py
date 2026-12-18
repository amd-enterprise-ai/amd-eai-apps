# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Regression tests for reading Kueue preemption state out of a batch of Jobs."""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

LIBRARY = Path(__file__).resolve().parent / "libraries" / "PreemptionJobs.py"


def _assert_satisfied(observation: tuple[str, str]) -> None:
    verdict, message = observation
    assert verdict == "satisfied", message


def _load_library() -> ModuleType:
    spec = importlib.util.spec_from_file_location("preemption_jobs_test_library", LIBRARY)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _job(name: str, *, suspended: bool = False, condition: str | None = None) -> dict[str, Any]:
    status: dict[str, Any] = {}
    if suspended:
        status["conditions"] = [{"type": "Suspended", "status": "True", "reason": "JobSuspended"}]
    elif condition:
        status["conditions"] = [{"type": condition, "status": "True"}]
    return {"metadata": {"name": name}, "status": status}


def _pod(job: str, phase: str, *, scheduled: bool | None = None) -> dict[str, Any]:
    """A pod for ``job``. ``scheduled`` True = bound to a node, False = Unschedulable, None = undecided."""
    status: dict[str, Any] = {"phase": phase}
    if scheduled is True:
        status["conditions"] = [{"type": "PodScheduled", "status": "True"}]
    elif scheduled is False:
        status["conditions"] = [{"type": "PodScheduled", "status": "False", "reason": "Unschedulable"}]
    return {"metadata": {"name": f"{job}-abc", "labels": {"job-name": job}}, "status": status}


def _snapshot(*items: dict[str, Any]) -> str:
    return json.dumps({"items": list(items)})


def _holding(name: str) -> tuple[dict[str, Any], dict[str, Any]]:
    return _job(name), _pod(name, "Running")


def _queued(name: str) -> tuple[dict[str, Any], dict[str, Any]]:
    return _job(name), _pod(name, "Pending", scheduled=False)


def _batch(*pairs: tuple[dict[str, Any], dict[str, Any]]) -> tuple[str, str]:
    return _snapshot(*(job for job, _ in pairs)), _snapshot(*(pod for _, pod in pairs))


def test_workload_with_a_running_pod_holds_a_gpu() -> None:
    jobs = _load_library()

    job_snapshot, pod_snapshot = _batch(_holding("a"))

    assert jobs.job_states(job_snapshot, pod_snapshot, ["a"])["a"] == jobs.RUNNING


def test_admitted_workload_the_scheduler_cannot_place_does_not_hold_a_gpu() -> None:
    # The over-commit case: quota was spent on it, but no GPU was. Evicting it frees neither.
    jobs = _load_library()

    job_snapshot, pod_snapshot = _batch(_queued("a"))

    assert jobs.job_states(job_snapshot, pod_snapshot, ["a"])["a"] == jobs.UNSCHEDULABLE


def test_pod_the_scheduler_has_not_decided_on_is_still_starting() -> None:
    jobs = _load_library()

    job_snapshot, pod_snapshot = _batch((_job("a"), _pod("a", "Pending")))

    assert jobs.job_states(job_snapshot, pod_snapshot, ["a"])["a"] == jobs.STARTING


def test_pod_bound_to_a_node_already_holds_its_gpu() -> None:
    # The scheduler reserves the GPU when it binds the pod. Waiting for the container to start
    # would wait out an image pull for a workload that is already a preemption victim.
    jobs = _load_library()

    job_snapshot, pod_snapshot = _batch((_job("a"), _pod("a", "Pending", scheduled=True)))

    state = jobs.job_states(job_snapshot, pod_snapshot, ["a"])["a"]

    assert state == jobs.SCHEDULED
    assert state in jobs.HOLDS_GPU
    assert state not in jobs.TRANSIENT


def test_batch_whose_pods_are_bound_but_not_started_has_settled() -> None:
    jobs = _load_library()

    job_snapshot, pod_snapshot = _batch(
        (_job("a"), _pod("a", "Pending", scheduled=True)),
        (_job("b", suspended=True), _pod("b", "Pending")),
    )

    baseline = jobs.assert_quota_is_exhausted(job_snapshot, pod_snapshot, ["a", "b"])

    assert jobs.gpu_holding_jobs(baseline) == ["a"]


def test_preempting_a_bound_but_unstarted_workload_counts() -> None:
    jobs = _load_library()

    baseline = {"a": jobs.SCHEDULED, "b": jobs.RUNNING}
    job_snapshot, pod_snapshot = _batch((_job("a", suspended=True), _pod("a", "Pending")), _holding("b"))

    preempted = jobs.assert_gpu_holding_workloads_were_preempted(job_snapshot, pod_snapshot, baseline, "low priority")

    assert preempted == ["a"]


def test_unplaceable_workload_is_not_counted_among_the_gpu_holders() -> None:
    # Quota was spent on it, hardware was not. Counting it would make the fill look like it filled
    # the cluster when it only filled the queue, and every later assertion measures against this set.
    jobs = _load_library()

    baseline = {"a": jobs.UNSCHEDULABLE, "b": jobs.RUNNING}

    assert jobs.gpu_holding_jobs(baseline) == ["b"]


def test_evicting_an_unplaceable_workload_cannot_satisfy_the_preemption_count() -> None:
    # Suspending it returns quota, not a GPU, so the preempting workload can still be left waiting
    # for hardware nobody freed. Accepting it would pass the scenario on a reclaim that never
    # happened.
    jobs = _load_library()

    baseline = {"a": jobs.UNSCHEDULABLE}
    job_snapshot, pod_snapshot = _batch((_job("a", suspended=True), _pod("a", "Pending", scheduled=False)))

    with pytest.raises(AssertionError, match="could never be preempted"):
        jobs.assert_gpu_holding_workloads_were_preempted(job_snapshot, pod_snapshot, baseline, "filler")


def test_finished_job_is_terminal_not_transient() -> None:
    # A filler that completed or failed can never hold a GPU again, so settlement must not wait on
    # it — treating it as transient hangs the batch until the poll times out.
    jobs = _load_library()

    job_snapshot, pod_snapshot = _batch((_job("a", condition="Failed"), _pod("a", "Failed")))

    state = jobs.job_states(job_snapshot, pod_snapshot, ["a"])["a"]

    assert state == jobs.FINISHED
    assert state not in jobs.TRANSIENT


def test_quota_is_not_exhausted_while_every_workload_was_admitted() -> None:
    # All admitted and none suspended means quota is not exhausted.
    jobs = _load_library()

    job_snapshot, pod_snapshot = _batch(*(_holding(f"j{i}") for i in range(8)), _queued("j8"))

    with pytest.raises(AssertionError, match="still has quota for every workload"):
        jobs.assert_quota_is_exhausted(job_snapshot, pod_snapshot, [f"j{i}" for i in range(9)])


def test_batch_with_a_starting_pod_has_not_settled() -> None:
    # Admission outruns pod startup. Freezing here names one GPU holder when the fill settles on
    # more, and every later assertion then measures against that short set.
    jobs = _load_library()

    job_snapshot, pod_snapshot = _batch(
        _holding("a"), (_job("b"), _pod("b", "Pending")), (_job("c", suspended=True), _pod("c", "Pending"))
    )

    with pytest.raises(AssertionError, match="has not settled"):
        jobs.assert_quota_is_exhausted(job_snapshot, pod_snapshot, ["a", "b", "c"])


def test_batch_with_a_workload_kueue_has_not_processed_has_not_settled() -> None:
    jobs = _load_library()

    job_snapshot = _snapshot(_job("a"), _job("b"), _job("c", suspended=True))
    pod_snapshot = _snapshot(_pod("a", "Running"))

    with pytest.raises(AssertionError, match="has not settled"):
        jobs.assert_quota_is_exhausted(job_snapshot, pod_snapshot, ["a", "b", "c"])


def test_batch_with_a_workload_missing_from_the_api_has_not_settled() -> None:
    jobs = _load_library()

    job_snapshot = _snapshot(_job("a"), _job("c", suspended=True))
    pod_snapshot = _snapshot(_pod("a", "Running"))

    with pytest.raises(AssertionError, match="has not settled"):
        jobs.assert_quota_is_exhausted(job_snapshot, pod_snapshot, ["a", "b", "c"])


def test_over_committed_batch_is_reported_rather_than_waited_on() -> None:
    # The surplus workloads are admitted with pods the scheduler will never place. Waiting for them
    # would hang, so their state is an end state — and reaching it is a diagnosis, not a baseline:
    # Kueue can evict one of them, freeing quota but no GPU.
    jobs = _load_library()

    job_snapshot, pod_snapshot = _batch(
        _holding("a"), _holding("b"), _queued("c"), (_job("d", suspended=True), _pod("d", "Pending"))
    )

    with pytest.raises(AssertionError, match="more GPUs than the cluster can place"):
        jobs.assert_quota_is_exhausted(job_snapshot, pod_snapshot, ["a", "b", "c", "d"])


def test_settled_batch_with_nothing_on_a_gpu_is_reported() -> None:
    jobs = _load_library()

    job_snapshot, pod_snapshot = _batch(_queued("a"), (_job("b", suspended=True), _pod("b", "Pending")))

    with pytest.raises(AssertionError, match="no workload holding a GPU"):
        jobs.assert_quota_is_exhausted(job_snapshot, pod_snapshot, ["a", "b"])


def test_workload_suspended_by_the_fill_itself_is_not_evidence_of_preemption() -> None:
    # The pre-satisfied assertion: "c" was already suspended when the batch settled, so a suspended
    # count passes before the preempting workload is ever submitted.
    jobs = _load_library()

    baseline = {"a": jobs.RUNNING, "b": jobs.RUNNING, "c": jobs.SUSPENDED}
    job_snapshot, pod_snapshot = _batch(_holding("a"), _holding("b"), (_job("c", suspended=True), _pod("c", "Pending")))

    with pytest.raises(AssertionError, match=r"Expected 1 low priority workload\(s\) holding a GPU"):
        jobs.assert_gpu_holding_workloads_were_preempted(job_snapshot, pod_snapshot, baseline, "low priority")


def test_preemption_is_recognised_when_a_workload_that_held_a_gpu_is_suspended() -> None:
    jobs = _load_library()

    baseline = {"a": jobs.RUNNING, "b": jobs.RUNNING, "c": jobs.SUSPENDED}
    job_snapshot, pod_snapshot = _batch(
        (_job("a", suspended=True), _pod("a", "Pending")),
        _holding("b"),
        (_job("c", suspended=True), _pod("c", "Pending")),
    )

    preempted = jobs.assert_gpu_holding_workloads_were_preempted(job_snapshot, pod_snapshot, baseline, "low priority")

    assert preempted == ["a"]


def test_reclaiming_the_requested_number_of_gpus_satisfies_the_assertion() -> None:
    jobs = _load_library()

    baseline = {"a": jobs.RUNNING, "b": jobs.RUNNING, "c": jobs.SUSPENDED}
    job_snapshot, pod_snapshot = _batch(
        (_job("a", suspended=True), _pod("a", "Pending")),
        (_job("b", suspended=True), _pod("b", "Pending")),
        (_job("c", suspended=True), _pod("c", "Pending")),
    )

    preempted = jobs.assert_gpu_holding_workloads_were_preempted(job_snapshot, pod_snapshot, baseline, "filler", 2)

    assert preempted == ["a", "b"]


def test_asking_for_more_reclaim_than_the_fill_ever_ran_is_reported_as_a_fill_problem() -> None:
    jobs = _load_library()

    baseline = {"a": jobs.RUNNING, "b": jobs.SUSPENDED}

    with pytest.raises(AssertionError, match="did not put enough workloads on GPUs"):
        jobs.assert_gpu_holding_workloads_were_preempted(_snapshot(), _snapshot(), baseline, "filler", 2)


def test_same_priority_workload_must_not_cost_an_incumbent_its_gpu() -> None:
    jobs = _load_library()

    baseline = {"a": jobs.RUNNING, "b": jobs.RUNNING}
    job_snapshot, pod_snapshot = _batch((_job("a", suspended=True), _pod("a", "Pending")), _holding("b"))

    verdict, message = jobs.observe_incumbents_kept_their_gpus(job_snapshot, pod_snapshot, baseline, "low priority")

    assert verdict == jobs.VIOLATED
    assert re.search("must not preempt them", message)


def test_incumbents_still_holding_their_gpus_satisfy_the_negative_case() -> None:
    jobs = _load_library()

    baseline = {"a": jobs.RUNNING, "b": jobs.RUNNING, "c": jobs.SUSPENDED}
    job_snapshot, pod_snapshot = _batch(_holding("a"), _holding("b"), (_job("c", suspended=True), _pod("c", "Pending")))

    _assert_satisfied(jobs.observe_incumbents_kept_their_gpus(job_snapshot, pod_snapshot, baseline, "low priority"))


def test_workload_admitted_to_a_gpu_fails_the_not_admitted_check() -> None:
    jobs = _load_library()

    job_snapshot, pod_snapshot = _batch(_holding("new"))

    verdict, message = jobs.observe_workload_refusal(job_snapshot, pod_snapshot, "new")

    assert verdict == jobs.VIOLATED
    assert re.search("was admitted to a GPU", message)


def test_workload_that_cannot_be_observed_does_not_pass_the_not_admitted_check() -> None:
    # "not running" is satisfied by a Job that vanished, which establishes nothing about whether it
    # was refused a GPU. A state we cannot interpret is a failure, not a pass.
    jobs = _load_library()

    verdict, message = jobs.observe_workload_refusal(_snapshot(), _snapshot(), "new")

    assert verdict == jobs.UNDECIDED
    assert re.search("does not establish it was refused", message)


def test_suspended_workload_satisfies_the_not_admitted_check() -> None:
    jobs = _load_library()

    job_snapshot, pod_snapshot = _batch((_job("new", suspended=True), _pod("new", "Pending")))

    verdict, _ = jobs.observe_workload_refusal(job_snapshot, pod_snapshot, "new")

    assert verdict == jobs.SATISFIED


def test_retry_with_an_old_failed_pod_is_judged_by_the_live_replacement() -> None:
    # A Job that retried under its backoffLimit keeps the terminal pod alongside the new one.
    # Asking "is any pod Failed?" before "is any pod placed?" reported the workload as finished
    # while its replacement was holding a GPU — and a finished workload is neither a preemption
    # victim nor something settlement waits for.
    jobs = _load_library()

    job_snapshot = _snapshot(_job("a"))
    pod_snapshot = _snapshot(_pod("a", "Failed"), _pod("a", "Pending", scheduled=True))

    assert jobs.job_states(job_snapshot, pod_snapshot, ["a"])["a"] == jobs.SCHEDULED


def test_retry_whose_replacement_is_already_running_holds_a_gpu() -> None:
    jobs = _load_library()

    job_snapshot = _snapshot(_job("a"))
    pod_snapshot = _snapshot(_pod("a", "Failed"), _pod("a", "Running", scheduled=True))

    assert jobs.job_states(job_snapshot, pod_snapshot, ["a"])["a"] == jobs.RUNNING


def test_job_whose_pods_are_all_terminal_is_finished() -> None:
    jobs = _load_library()

    job_snapshot = _snapshot(_job("a"))
    pod_snapshot = _snapshot(_pod("a", "Failed"), _pod("a", "Succeeded"))

    assert jobs.job_states(job_snapshot, pod_snapshot, ["a"])["a"] == jobs.FINISHED


def test_undecided_pod_outranks_an_unplaceable_sibling() -> None:
    # One pod the scheduler refused and one it has not judged: the workload may still land on a
    # GPU, so settlement must wait rather than record it as refused.
    jobs = _load_library()

    job_snapshot = _snapshot(_job("a"))
    pod_snapshot = _snapshot(_pod("a", "Pending", scheduled=False), _pod("a", "Pending"))

    state = jobs.job_states(job_snapshot, pod_snapshot, ["a"])["a"]

    assert state == jobs.STARTING
    assert state in jobs.TRANSIENT


def test_job_level_completion_beats_a_lingering_pod() -> None:
    jobs = _load_library()

    job_snapshot = _snapshot(_job("a", condition="Complete"))
    pod_snapshot = _snapshot(_pod("a", "Running", scheduled=True))

    assert jobs.job_states(job_snapshot, pod_snapshot, ["a"])["a"] == jobs.FINISHED


def test_filler_that_ran_out_its_sleep_is_not_reported_as_a_preemption_victim() -> None:
    # A workload that finished on its own also stops holding a GPU. Calling that preemption
    # accuses the product of an eviction that never happened.
    jobs = _load_library()

    baseline = {"a": jobs.RUNNING, "b": jobs.RUNNING}
    job_snapshot = _snapshot(_job("a", condition="Complete"), _job("b"))
    pod_snapshot = _snapshot(_pod("a", "Succeeded"), _pod("b", "Running", scheduled=True))

    _assert_satisfied(jobs.observe_incumbents_kept_their_gpus(job_snapshot, pod_snapshot, baseline, "low priority"))


def test_losing_every_incumbent_without_suspension_is_reported_as_inconclusive() -> None:
    # Not preemption, but the scenario has nothing left to prove no-preemption with, so it must
    # not pass either.
    jobs = _load_library()

    baseline = {"a": jobs.RUNNING, "b": jobs.RUNNING}
    job_snapshot = _snapshot(_job("a", condition="Complete"), _job("b", condition="Complete"))
    pod_snapshot = _snapshot(_pod("a", "Succeeded"), _pod("b", "Succeeded"))

    verdict, message = jobs.observe_incumbents_kept_their_gpus(job_snapshot, pod_snapshot, baseline, "low priority")

    assert verdict == jobs.UNDECIDED
    assert re.search("ended on their own", message)


def test_suspension_is_still_reported_even_when_another_incumbent_finished() -> None:
    jobs = _load_library()

    baseline = {"a": jobs.RUNNING, "b": jobs.RUNNING, "c": jobs.RUNNING}
    job_snapshot = _snapshot(_job("a", suspended=True), _job("b", condition="Complete"), _job("c"))
    pod_snapshot = _snapshot(_pod("a", "Pending"), _pod("b", "Succeeded"), _pod("c", "Running", scheduled=True))

    verdict, message = jobs.observe_incumbents_kept_their_gpus(job_snapshot, pod_snapshot, baseline, "low priority")

    assert verdict == jobs.VIOLATED
    assert re.search("must not preempt them", message)


def test_undecided_workload_does_not_count_as_refused_a_gpu() -> None:
    # The scheduler has not ruled on this pod, so it may bind a GPU moments after this sample.
    # Accepting it lets the negative scenario conclude "not admitted" from "we do not know yet".
    jobs = _load_library()

    job_snapshot, pod_snapshot = _batch((_job("new"), _pod("new", "Pending")))

    verdict, message = jobs.observe_workload_refusal(job_snapshot, pod_snapshot, "new")

    assert verdict == jobs.UNDECIDED
    assert re.search("does not establish it was refused", message)


def test_workload_with_no_pod_yet_does_not_count_as_refused_a_gpu() -> None:
    jobs = _load_library()

    job_snapshot = _snapshot(_job("new"))

    verdict, message = jobs.observe_workload_refusal(job_snapshot, _snapshot(), "new")

    assert verdict == jobs.UNDECIDED
    assert re.search("does not establish it was refused", message)


def test_admitted_but_unplaceable_workload_is_not_counted_as_refused() -> None:
    """An unsuspended Job with an Unschedulable pod was ADMITTED, not refused.

    Kueue suspends what it declines and a suspended Job has no pods, so a pod existing at all means
    the quota was granted. Counting that as a refusal lets the negative scenario pass on a queue
    that still had room — the same vacuity the sizing fix removes — and contradicts
    `assert_quota_is_exhausted`, which rejects an unplaceable filler for exactly this reason.
    """
    jobs = _load_library()

    job_snapshot, pod_snapshot = _batch(_queued("new"))

    verdict, message = jobs.observe_workload_refusal(job_snapshot, pod_snapshot, "new")

    assert verdict == jobs.UNDECIDED
    assert re.search("saturation premise did not hold", message)


def test_suspended_workload_is_the_only_state_that_counts_as_refused() -> None:
    """The positive half of the same contract, so narrowing it cannot silently become "never"."""
    jobs = _load_library()

    job_snapshot, pod_snapshot = _batch((_job("new", suspended=True), _pod("new", "Pending")))

    verdict, _ = jobs.observe_workload_refusal(job_snapshot, pod_snapshot, "new")

    assert verdict == jobs.SATISFIED


def test_vanished_incumbent_is_reported_as_unknowable_not_as_preemption() -> None:
    # A filler deleted or TTL-reaped stops holding a GPU without being suspended. Blaming
    # preemption is wrong, and ignoring it hides that the scenario lost an incumbent it was
    # supposed to keep watching.
    jobs = _load_library()

    baseline = {"a": jobs.RUNNING, "b": jobs.RUNNING}
    job_snapshot, pod_snapshot = _batch(_holding("b"))

    verdict, message = jobs.observe_incumbents_kept_their_gpus(job_snapshot, pod_snapshot, baseline, "low priority")

    assert verdict == jobs.UNDECIDED
    assert re.search("gone from the cluster", message)


def test_suspension_is_reported_ahead_of_a_vanished_incumbent() -> None:
    # Preemption is the finding that matters; a vanished sibling must not mask it.
    jobs = _load_library()

    baseline = {"a": jobs.RUNNING, "b": jobs.RUNNING, "c": jobs.RUNNING}
    job_snapshot = _snapshot(_job("a", suspended=True), _job("c"))
    pod_snapshot = _snapshot(_pod("a", "Pending"), _pod("c", "Running", scheduled=True))

    verdict, message = jobs.observe_incumbents_kept_their_gpus(job_snapshot, pod_snapshot, baseline, "low priority")

    assert verdict == jobs.VIOLATED
    assert re.search("must not preempt them", message)


def test_finished_incumbent_is_distinguished_from_a_vanished_one() -> None:
    jobs = _load_library()

    baseline = {"a": jobs.RUNNING, "b": jobs.RUNNING}
    job_snapshot = _snapshot(_job("a", condition="Complete"), _job("b"))
    pod_snapshot = _snapshot(_pod("a", "Succeeded"), _pod("b", "Running", scheduled=True))

    # Finished is tolerated while another incumbent still holds a GPU; vanished never is.
    _assert_satisfied(jobs.observe_incumbents_kept_their_gpus(job_snapshot, pod_snapshot, baseline, "low priority"))


def test_finished_workload_does_not_establish_it_was_refused_a_gpu() -> None:
    # A workload that was admitted, ran on a GPU and then exited is FINISHED too. Accepting it lets
    # the negative scenario conclude "never admitted" about a workload that actually ran.
    jobs = _load_library()

    job_snapshot = _snapshot(_job("new", condition="Complete"))
    pod_snapshot = _snapshot(_pod("new", "Succeeded", scheduled=True))

    verdict, message = jobs.observe_workload_refusal(job_snapshot, pod_snapshot, "new")

    assert verdict == jobs.UNDECIDED
    assert re.search("does not establish it was refused", message)


def test_bound_but_unstarted_workload_is_not_yet_running() -> None:
    # SCHEDULED is the right bar for "did this workload take a GPU from someone", but the scenarios
    # read this check as "the preempting workload ran" — and a pod still pulling its image has
    # started nothing.
    jobs = _load_library()

    job_snapshot, pod_snapshot = _batch((_job("a"), _pod("a", "Pending", scheduled=True)))

    with pytest.raises(AssertionError, match="has no running pod: scheduled"):
        jobs.assert_job_is_running(job_snapshot, pod_snapshot, "a")


def test_started_workload_satisfies_the_running_check() -> None:
    jobs = _load_library()

    job_snapshot, pod_snapshot = _batch(_holding("a"))

    assert jobs.assert_job_is_running(job_snapshot, pod_snapshot, "a") == jobs.RUNNING


def test_failed_job_carrying_a_false_complete_condition_is_finished() -> None:
    # Kubernetes keeps conditions it has flipped to False. Selecting the first entry of a matching
    # type rather than the first TRUE one reads this Job as unfinished.
    jobs = _load_library()

    job_snapshot = _snapshot(
        {
            "metadata": {"name": "a"},
            "status": {
                "conditions": [
                    {"type": "Complete", "status": "False"},
                    {"type": "Failed", "status": "True"},
                ]
            },
        }
    )

    assert jobs.job_states(job_snapshot, _snapshot(), ["a"])["a"] == jobs.FINISHED


def test_job_whose_suspended_condition_was_flipped_off_is_not_suspended() -> None:
    jobs = _load_library()

    job_snapshot = _snapshot(
        {"metadata": {"name": "a"}, "status": {"conditions": [{"type": "Suspended", "status": "False"}]}}
    )
    pod_snapshot = _snapshot(_pod("a", "Running", scheduled=True))

    assert jobs.job_states(job_snapshot, pod_snapshot, ["a"])["a"] == jobs.RUNNING


def test_pod_the_scheduler_failed_on_for_another_reason_is_still_undecided() -> None:
    # Only Unschedulable means the scheduler ruled the pod out. Any other False reason means it is
    # still trying, so settlement waits rather than recording a refusal that was never made.
    jobs = _load_library()

    pod = {
        "metadata": {"name": "a-p", "labels": {"job-name": "a"}},
        "status": {
            "phase": "Pending",
            "conditions": [{"type": "PodScheduled", "status": "False", "reason": "SchedulerError"}],
        },
    }

    assert jobs.job_states(_snapshot(_job("a")), _snapshot(pod), ["a"])["a"] == jobs.STARTING


def test_pods_labelled_with_the_modern_job_name_key_are_found() -> None:
    # Kubernetes 1.27+ labels pods batch.kubernetes.io/job-name; without the fallback every
    # workload on such a cluster reads as pending and nothing ever settles.
    jobs = _load_library()

    pod = {
        "metadata": {"name": "a-p", "labels": {"batch.kubernetes.io/job-name": "a"}},
        "status": {"phase": "Running"},
    }

    assert jobs.job_states(_snapshot(_job("a")), _snapshot(pod), ["a"])["a"] == jobs.RUNNING


def test_failure_messages_carry_the_state_census() -> None:
    # The census is what a human reads first on a cluster failure; a constant would satisfy every
    # other test in this file.
    jobs = _load_library()

    baseline = {"a": jobs.RUNNING, "b": jobs.RUNNING, "c": jobs.SUSPENDED}
    job_snapshot, pod_snapshot = _batch(_holding("a"), _holding("b"), (_job("c", suspended=True), _pod("c", "Pending")))

    with pytest.raises(AssertionError, match=r"Workloads: 2 running, 1 suspended"):
        jobs.assert_gpu_holding_workloads_were_preempted(job_snapshot, pod_snapshot, baseline, "low priority")


def test_both_a_running_and_a_bound_incumbent_count_as_preempted() -> None:
    # A pod bound but not yet started already reserves its GPU, so losing it is a real preemption.
    jobs = _load_library()

    baseline = {"a": jobs.RUNNING, "b": jobs.SCHEDULED}
    job_snapshot = _snapshot(_job("a", suspended=True), _job("b", suspended=True))
    pod_snapshot = _snapshot(_pod("a", "Pending"), _pod("b", "Pending"))

    preempted = jobs.assert_gpu_holding_workloads_were_preempted(job_snapshot, pod_snapshot, baseline, "low priority")

    assert preempted == ["a", "b"]


def test_incumbent_that_lost_its_pod_placement_is_not_called_a_natural_exit() -> None:
    # Node-level eviction is neither preemption nor ending on its own, and saying "they ended on
    # their own" about it sends the reader looking at the workload instead of the node. It is
    # reported by the same branch as any other unexplained loss, naming the state it ended in.
    jobs = _load_library()

    baseline = {"a": jobs.RUNNING, "b": jobs.RUNNING}
    job_snapshot, pod_snapshot = _batch(_queued("a"), _holding("b"))

    verdict, message = jobs.observe_incumbents_kept_their_gpus(job_snapshot, pod_snapshot, baseline, "low priority")

    assert verdict == jobs.UNDECIDED
    assert re.search("a is unschedulable", message)


def test_negative_case_refuses_a_baseline_that_never_held_a_gpu() -> None:
    # Reachable by any direct caller, and the all-departed branch below it would otherwise emit an
    # empty list as its evidence.
    jobs = _load_library()

    verdict, message = jobs.observe_incumbents_kept_their_gpus(_snapshot(), _snapshot(), {"a": jobs.SUSPENDED}, "low")

    assert verdict == jobs.UNDECIDED
    assert re.search("cannot tell preemption apart from an empty cluster", message)


def test_incumbent_that_fell_back_to_pending_is_reported_even_if_a_sibling_holds() -> None:
    # Naming only the bad states thought of at the time lets the next one through while a sibling
    # still holds a GPU — and the scenario then no longer establishes that every incumbent kept it.
    jobs = _load_library()

    baseline = {"a": jobs.RUNNING, "b": jobs.RUNNING}
    job_snapshot = _snapshot(_job("a"), _job("b"))
    pod_snapshot = _snapshot(_pod("b", "Running", scheduled=True))

    verdict, message = jobs.observe_incumbents_kept_their_gpus(job_snapshot, pod_snapshot, baseline, "low priority")

    assert verdict == jobs.UNDECIDED
    assert re.search("no longer do, and did not finish", message)


def test_incumbent_whose_pod_is_starting_again_is_reported_even_if_a_sibling_holds() -> None:
    jobs = _load_library()

    baseline = {"a": jobs.RUNNING, "b": jobs.RUNNING}
    job_snapshot, pod_snapshot = _batch((_job("a"), _pod("a", "Pending")), _holding("b"))

    verdict, message = jobs.observe_incumbents_kept_their_gpus(job_snapshot, pod_snapshot, baseline, "low priority")

    assert verdict == jobs.UNDECIDED
    assert re.search("no longer do, and did not finish", message)


def test_workload_with_no_pod_yet_is_undecided_not_a_violation() -> None:
    # The sample taken immediately after submission. Classing it as a breach latches the observation
    # window shut before the cluster has answered, and the scenario then fails every run whatever
    # the product does — there is no settle step between submitting and checking.
    jobs = _load_library()

    verdict, message = jobs.observe_workload_refusal(_snapshot(_job("new")), _snapshot(), "new")

    assert verdict == jobs.UNDECIDED
    assert "does not establish it was refused" in message


def test_workload_holding_a_gpu_is_a_decided_violation() -> None:
    jobs = _load_library()

    job_snapshot, pod_snapshot = _batch(_holding("new"))

    verdict, message = jobs.observe_workload_refusal(job_snapshot, pod_snapshot, "new")

    assert verdict == jobs.VIOLATED
    assert "admitted to a GPU" in message


def test_suspended_workload_satisfies_the_refusal_observation() -> None:
    jobs = _load_library()

    job_snapshot, pod_snapshot = _batch((_job("new", suspended=True), _pod("new", "Pending")))

    verdict, _ = jobs.observe_workload_refusal(job_snapshot, pod_snapshot, "new")

    assert verdict == jobs.SATISFIED


def test_preempted_incumbent_is_a_decided_violation() -> None:
    jobs = _load_library()

    baseline = {"a": jobs.RUNNING, "b": jobs.RUNNING}
    job_snapshot, pod_snapshot = _batch((_job("a", suspended=True), _pod("a", "Pending")), _holding("b"))

    verdict, message = jobs.observe_incumbents_kept_their_gpus(job_snapshot, pod_snapshot, baseline, "low priority")

    assert verdict == jobs.VIOLATED
    assert "must not preempt them" in message


def test_incumbent_that_briefly_lost_its_pod_is_undecided_not_a_violation() -> None:
    # A pod restarting is not preemption, and latching it would doom a window that would otherwise
    # have recovered on the next sample.
    jobs = _load_library()

    baseline = {"a": jobs.RUNNING, "b": jobs.RUNNING}
    job_snapshot, pod_snapshot = _batch((_job("a"), _pod("a", "Pending")), _holding("b"))

    verdict, _ = jobs.observe_incumbents_kept_their_gpus(job_snapshot, pod_snapshot, baseline, "low priority")

    assert verdict == jobs.UNDECIDED


def test_incumbents_all_holding_satisfies_the_observation() -> None:
    jobs = _load_library()

    baseline = {"a": jobs.RUNNING, "b": jobs.RUNNING}
    job_snapshot, pod_snapshot = _batch(_holding("a"), _holding("b"))

    verdict, _ = jobs.observe_incumbents_kept_their_gpus(job_snapshot, pod_snapshot, baseline, "low priority")

    assert verdict == jobs.SATISFIED


def test_still_settling_batch_says_so_rather_than_blaming_the_fill_size() -> None:
    # A batch still admitting workloads has usually not suspended one yet either. Reporting
    # "nothing is queued behind it" first sends the reader to the fill size when the honest answer
    # is "ask again in five seconds".
    jobs = _load_library()

    job_snapshot, pod_snapshot = _batch(_holding("a"), (_job("b"), _pod("b", "Pending")))

    with pytest.raises(AssertionError, match="has not settled"):
        jobs.assert_quota_is_exhausted(job_snapshot, pod_snapshot, ["a", "b"])


def test_job_suspended_by_kueue_is_suspended_before_the_controller_writes_a_condition() -> None:
    # Kueue declines admission by setting spec.suspend; the Job controller writes the Suspended
    # condition a moment later. Reading only the condition classes the gap as pending — which is
    # transient — so settlement waits for a batch that has already settled.
    jobs = _load_library()

    job_snapshot = _snapshot({"metadata": {"name": "a"}, "spec": {"suspend": True}, "status": {}})

    assert jobs.job_states(job_snapshot, _snapshot(), ["a"])["a"] == jobs.SUSPENDED


def test_batch_suspended_only_by_spec_suspend_counts_as_exhausted() -> None:
    jobs = _load_library()

    job_snapshot = _snapshot(_job("a"), {"metadata": {"name": "b"}, "spec": {"suspend": True}, "status": {}})
    pod_snapshot = _snapshot(_pod("a", "Running", scheduled=True))

    baseline = jobs.assert_quota_is_exhausted(job_snapshot, pod_snapshot, ["a", "b"])

    assert baseline["b"] == jobs.SUSPENDED


def test_resumed_job_is_not_suspended_by_a_false_spec_suspend() -> None:
    jobs = _load_library()

    job_snapshot = _snapshot({"metadata": {"name": "a"}, "spec": {"suspend": False}, "status": {}})
    pod_snapshot = _snapshot(_pod("a", "Running", scheduled=True))

    assert jobs.job_states(job_snapshot, pod_snapshot, ["a"])["a"] == jobs.RUNNING


def test_workload_bound_but_not_started_is_also_a_refusal_breach() -> None:
    # The breach is "it was admitted to a GPU", and a bound pod has one. Pinning only the RUNNING
    # case would let a scheduled workload through the check that exists to catch exactly that.
    jobs = _load_library()

    job_snapshot, pod_snapshot = _batch((_job("new"), _pod("new", "Pending", scheduled=True)))

    verdict, message = jobs.observe_workload_refusal(job_snapshot, pod_snapshot, "new")

    assert verdict == jobs.VIOLATED
    assert "scheduled" in message


def test_incumbent_bound_but_not_started_still_counts_as_holding() -> None:
    jobs = _load_library()

    baseline = {"a": jobs.RUNNING, "b": jobs.SCHEDULED}
    job_snapshot, pod_snapshot = _batch(_holding("a"), (_job("b"), _pod("b", "Pending", scheduled=True)))

    verdict, _ = jobs.observe_incumbents_kept_their_gpus(job_snapshot, pod_snapshot, baseline, "low priority")

    assert verdict == jobs.SATISFIED


def test_is_violation_is_true_only_for_violated() -> None:
    jobs = _load_library()

    assert jobs.is_violation(jobs.VIOLATED) is True
    assert jobs.is_violation(jobs.SATISFIED) is False
    assert jobs.is_violation(jobs.UNDECIDED) is False


def test_is_satisfied_is_true_only_for_satisfied() -> None:
    jobs = _load_library()

    assert jobs.is_satisfied(jobs.SATISFIED) is True
    assert jobs.is_satisfied(jobs.VIOLATED) is False
    assert jobs.is_satisfied(jobs.UNDECIDED) is False


def test_finished_job_is_finished_even_when_kueue_has_set_suspend() -> None:
    # Suspending something that has already completed is meaningless, and the workload will never
    # hold a GPU again either way. The repo's own production classifier resolves terminal
    # conditions ahead of suspension for the same reason.
    jobs = _load_library()

    job_snapshot = _snapshot(
        {
            "metadata": {"name": "a"},
            "spec": {"suspend": True},
            "status": {"conditions": [{"type": "Complete", "status": "True"}]},
        }
    )

    assert jobs.job_states(job_snapshot, _snapshot(), ["a"])["a"] == jobs.FINISHED


def test_evicted_job_is_suspended_while_its_pod_is_still_being_torn_down() -> None:
    # Kueue sets spec.suspend, and the Job controller deletes the pods in a later reconcile, so a
    # snapshot taken in that gap shows suspend set while a pod still reports Running. Kueue's own
    # decision is the answer the negative invariant needs — eviction is what must not have happened.
    jobs = _load_library()

    job_snapshot = _snapshot({"metadata": {"name": "a"}, "spec": {"suspend": True}, "status": {}})
    pod_snapshot = _snapshot(_pod("a", "Running", scheduled=True))

    assert jobs.job_states(job_snapshot, pod_snapshot, ["a"])["a"] == jobs.SUSPENDED


def test_suspend_is_read_strictly_not_truthily() -> None:
    # A string "true" is not the boolean the API serves; treating it as one would classify a
    # malformed or hand-edited snapshot as suspended and hide the malformation.
    jobs = _load_library()

    job_snapshot = _snapshot({"metadata": {"name": "a"}, "spec": {"suspend": "true"}, "status": {}})

    assert jobs.job_states(job_snapshot, _snapshot(), ["a"])["a"] == jobs.PENDING


def _gpu_pod(name: str, phase: str, *, scheduled: bool | None = None, gpu: bool = True) -> dict[str, Any]:
    pod = _pod(name, phase, scheduled=scheduled)
    limits = {"amd.com/gpu": "1"} if gpu else {"cpu": "1"}
    pod["spec"] = {"containers": [{"name": "main", "resources": {"limits": limits}}]}
    return pod


def test_namespace_release_waits_for_a_running_gpu_pod() -> None:
    jobs = _load_library()

    snapshot = _snapshot(_gpu_pod("gpu-job-low-a1b2c3", "Running"))

    with pytest.raises(AssertionError, match="gpu-job-low-a1b2c3-abc"):
        jobs.assert_namespace_released_its_gpus(snapshot, "gpu-")


def test_namespace_release_waits_for_a_bound_pod_that_has_not_started() -> None:
    """A pod bound to a node already reserves its GPU, so releasing is not done."""
    jobs = _load_library()

    snapshot = _snapshot(_gpu_pod("gpu-job-low-binding", "Pending", scheduled=True))

    with pytest.raises(AssertionError, match="gpu-job-low-binding-abc"):
        jobs.assert_namespace_released_its_gpus(snapshot, "gpu-")


def test_namespace_release_ignores_a_foreign_gpu_workload_sharing_the_namespace() -> None:
    """A long-lived GPU workload another product deployed here is not ours to wait for.

    These project namespaces are shared, and an inference predictor Deployment holds its GPU for as
    long as it is deployed. This suite neither created it nor may delete it, so waiting for it is a
    guaranteed timeout rather than a clean start.
    """
    jobs = _load_library()

    snapshot = _snapshot(_gpu_pod("other-product-predictor-abc123", "Running"))

    assert jobs.assert_namespace_released_its_gpus(snapshot, "gpu-")


def test_namespace_release_still_waits_for_this_suites_gpu_deployments() -> None:
    """The GPU pre-emption suite submits Deployments, not Jobs, and they share the prefix."""
    jobs = _load_library()

    snapshot = _snapshot(_gpu_pod("gpu-deploy-x9y8z7", "Running"))

    with pytest.raises(AssertionError, match="gpu-deploy-x9y8z7-abc"):
        jobs.assert_namespace_released_its_gpus(snapshot, "gpu-")


def test_namespace_release_ignores_a_terminated_gpu_pod() -> None:
    jobs = _load_library()

    snapshot = _snapshot(_gpu_pod("gpu-job-low-done", "Succeeded"))

    assert jobs.assert_namespace_released_its_gpus(snapshot, "gpu-")


def test_namespace_release_ignores_a_gpu_pod_the_scheduler_refused() -> None:
    """An unschedulable pod holds no GPU, so it cannot be what the next fill is waiting for."""
    jobs = _load_library()

    snapshot = _snapshot(_gpu_pod("gpu-job-low-queued", "Pending", scheduled=False))

    assert jobs.assert_namespace_released_its_gpus(snapshot, "gpu-")


def test_namespace_release_ignores_a_running_pod_that_wants_no_gpu() -> None:
    """Unrelated CPU workloads share the project namespace and never block a GPU fill."""
    jobs = _load_library()

    snapshot = _snapshot(_gpu_pod("gpu-job-low-sidecar", "Running", gpu=False))

    assert jobs.assert_namespace_released_its_gpus(snapshot, "gpu-")


def test_namespace_release_sees_a_gpu_declared_only_as_a_request() -> None:
    jobs = _load_library()

    pod = _pod("gpu-job-low-req", "Running")
    pod["spec"] = {"containers": [{"name": "main", "resources": {"requests": {"amd.com/gpu": "1"}}}]}

    with pytest.raises(AssertionError, match="gpu-job-low-req-abc"):
        jobs.assert_namespace_released_its_gpus(_snapshot(pod), "gpu-")


def test_namespace_release_passes_on_an_empty_namespace() -> None:
    jobs = _load_library()

    assert jobs.assert_namespace_released_its_gpus(_snapshot(), "gpu-")


def test_incumbents_all_still_holding_names_the_capacity_that_appeared() -> None:
    """The workload under test ran, and every incumbent kept its GPU.

    A cohort peer released a slot between the fill settling and Kueue's admission decision, so the
    workload was admitted by borrowing rather than by preempting. The counts alone look exactly
    like a preemption defect, so the message has to separate the two.
    """
    jobs = _load_library()

    baseline = {f"j{i}": jobs.RUNNING for i in range(7)}
    baseline["j7"] = jobs.SUSPENDED
    job_snapshot, pod_snapshot = _batch(
        *(_holding(f"j{i}") for i in range(7)),
        (_job("j7", suspended=True), _pod("j7", "Pending")),
    )

    with pytest.raises(AssertionError, match="the queue gained capacity after the fill settled"):
        jobs.assert_gpu_holding_workloads_were_preempted(job_snapshot, pod_snapshot, baseline, "low priority")


def test_a_genuine_preemption_failure_is_not_blamed_on_the_cohort() -> None:
    """One incumbent lost its GPU but not to suspension, so capacity did not appear — do not excuse it."""
    jobs = _load_library()

    baseline = {"a": jobs.RUNNING, "b": jobs.RUNNING, "c": jobs.SUSPENDED}
    job_snapshot, pod_snapshot = _batch(
        _holding("a"),
        (_job("b", condition="Failed"), _pod("b", "Failed")),
        (_job("c", suspended=True), _pod("c", "Pending")),
    )

    with pytest.raises(AssertionError) as raised:
        jobs.assert_gpu_holding_workloads_were_preempted(job_snapshot, pod_snapshot, baseline, "low priority")

    assert "gained capacity" not in str(raised.value)


def test_fill_holding_every_entitled_slot_is_exhausted() -> None:
    jobs = _load_library()

    job_snapshot, pod_snapshot = _batch(
        *(_holding(f"j{i}") for i in range(8)),
        (_job("j8", suspended=True), _pod("j8", "Pending")),
    )

    baseline = jobs.assert_quota_is_exhausted(job_snapshot, pod_snapshot, [f"j{i}" for i in range(9)])

    assert len(jobs.gpu_holding_jobs(baseline)) == 8


def test_unplaceable_filler_stops_the_scenario_instead_of_becoming_a_victim() -> None:
    """Over-commit: the slot is spent, so the capacity gate passes — and that is the trap.

    Kueue preempts on quota, so the unplaceable filler is an eligible victim whose eviction frees
    no GPU. The scenario would then wait for a workload that can never be placed.
    """
    jobs = _load_library()

    job_snapshot, pod_snapshot = _batch(
        *(_holding(f"j{i}") for i in range(7)),
        _queued("j7"),
        (_job("j8", suspended=True), _pod("j8", "Pending")),
    )

    with pytest.raises(AssertionError, match=r"1 filler\(s\) were admitted but cannot be scheduled"):
        jobs.assert_quota_is_exhausted(job_snapshot, pod_snapshot, [f"j{i}" for i in range(9)])


def test_incumbent_that_lost_its_placement_is_not_capacity_appearing() -> None:
    """An incumbent still holding its SLOT but no longer a GPU is the opposite of spare capacity.

    It keeps its quota, so it still reads as admitted, but its GPU is gone — the cluster lost
    hardware rather than freeing it. Judging this by admission instead of GPU tenancy would excuse
    a real failure as a cohort peer releasing.
    """
    jobs = _load_library()

    baseline = {"a": jobs.RUNNING, "b": jobs.RUNNING, "c": jobs.SUSPENDED}
    job_snapshot, pod_snapshot = _batch(
        _holding("a"),
        (_job("b"), _pod("b", "Pending", scheduled=False)),
        (_job("c", suspended=True), _pod("c", "Pending")),
    )

    with pytest.raises(AssertionError) as raised:
        jobs.assert_gpu_holding_workloads_were_preempted(job_snapshot, pod_snapshot, baseline, "low priority")

    assert "gained capacity" not in str(raised.value)


def test_capacity_appearing_instead_of_preemption_is_recognised_as_a_lost_premise() -> None:
    jobs = _load_library()

    baseline = {"a": jobs.RUNNING, "b": jobs.RUNNING, "c": jobs.SUSPENDED}
    job_snapshot, pod_snapshot = _batch(_holding("a"), _holding("b"), (_job("c", suspended=True), _pod("c", "Pending")))

    assert jobs.capacity_appeared_instead_of_preemption(job_snapshot, pod_snapshot, baseline)


def test_an_evicted_incumbent_is_not_a_lost_premise() -> None:
    jobs = _load_library()

    baseline = {"a": jobs.RUNNING, "b": jobs.RUNNING}
    job_snapshot, pod_snapshot = _batch(_holding("a"), (_job("b", suspended=True), _pod("b", "Pending")))

    assert not jobs.capacity_appeared_instead_of_preemption(job_snapshot, pod_snapshot, baseline)


def test_a_baseline_with_no_incumbents_is_not_a_lost_premise() -> None:
    jobs = _load_library()

    job_snapshot, pod_snapshot = _batch((_job("c", suspended=True), _pod("c", "Pending")))

    assert not jobs.capacity_appeared_instead_of_preemption(job_snapshot, pod_snapshot, {"c": jobs.SUSPENDED})


def test_a_fully_admitted_fill_is_a_valid_baseline_when_quota_is_known_to_be_spent() -> None:
    jobs = _load_library()

    job_snapshot, pod_snapshot = _batch(_holding("a"), _holding("b"))

    baseline = jobs.assert_quota_is_exhausted(job_snapshot, pod_snapshot, ["a", "b"], require_suspended=False)

    assert jobs.gpu_holding_jobs(baseline) == ["a", "b"]


def test_a_fully_admitted_fill_is_still_rejected_by_default() -> None:
    jobs = _load_library()

    job_snapshot, pod_snapshot = _batch(_holding("a"), _holding("b"))

    with pytest.raises(AssertionError, match="still has quota for every workload"):
        jobs.assert_quota_is_exhausted(job_snapshot, pod_snapshot, ["a", "b"])


def _lost_premise_batch(jobs: ModuleType) -> tuple[dict[str, str], str, str]:
    baseline = {"a": jobs.RUNNING, "b": jobs.RUNNING, "c": jobs.SUSPENDED}
    job_snapshot, pod_snapshot = _batch(_holding("a"), _holding("b"), (_job("c", suspended=True), _pod("c", "Pending")))
    return baseline, job_snapshot, pod_snapshot


def test_a_lost_premise_with_attempts_left_is_retried() -> None:
    jobs = _load_library()
    baseline, job_snapshot, pod_snapshot = _lost_premise_batch(jobs)

    assert jobs.should_recreate_contention(job_snapshot, pod_snapshot, baseline, 0, 3)
    assert jobs.should_recreate_contention(job_snapshot, pod_snapshot, baseline, 1, 3)


def test_a_lost_premise_on_the_last_attempt_is_not_retried() -> None:
    jobs = _load_library()
    baseline, job_snapshot, pod_snapshot = _lost_premise_batch(jobs)

    assert not jobs.should_recreate_contention(job_snapshot, pod_snapshot, baseline, 2, 3)


def test_a_genuine_preemption_failure_is_never_retried() -> None:
    jobs = _load_library()

    baseline = {"a": jobs.RUNNING, "b": jobs.RUNNING}
    job_snapshot, pod_snapshot = _batch(_holding("a"), (_job("b", condition="Failed"), _pod("b", "Failed")))

    assert not jobs.should_recreate_contention(job_snapshot, pod_snapshot, baseline, 0, 3)


def _workload(name: str, owner_job: str) -> dict[str, Any]:
    return {"metadata": {"name": name, "ownerReferences": [{"kind": "Job", "name": owner_job}]}}


def test_a_deleted_challenger_whose_workload_remains_is_not_released() -> None:
    jobs = _load_library()

    listing = json.dumps({"items": [_workload("job-c-123", "c"), _workload("job-a-456", "a")]})

    with pytest.raises(AssertionError, match="still holds Workload.*job-c-123"):
        jobs.assert_challenger_workload_released(listing, "c")


def test_a_deleted_challenger_with_no_workload_is_released() -> None:
    jobs = _load_library()

    listing = json.dumps({"items": [_workload("job-a-456", "a")]})

    jobs.assert_challenger_workload_released(listing, "c")


class _FakeBuiltIn:
    """Scripted stand-in for Robot's BuiltIn: keyword name -> callable, recording every call."""

    def __init__(self, handlers: dict[str, Any]) -> None:
        self.handlers = handlers
        self.calls: list[str] = []

    def run_keyword(self, name: str, *args: Any) -> Any:
        self.calls.append(name)
        return self.handlers[name](*args)

    def run_keyword_and_ignore_error(self, name: str, *args: Any) -> tuple[str, Any]:
        self.calls.append(name)
        try:
            return "PASS", self.handlers[name](*args)
        except AssertionError as error:
            return "FAIL", str(error)

    def log(self, message: str, level: str = "INFO") -> None:
        self.calls.append("log")


def _retry_fixture(
    monkeypatch: pytest.MonkeyPatch, check_results: list[bool], *, evicted: bool = False
) -> tuple[ModuleType, _FakeBuiltIn]:
    jobs = _load_library()
    baseline = {"a": jobs.RUNNING, "b": jobs.RUNNING, "c": jobs.SUSPENDED}
    after = (
        _batch(_holding("a"), (_job("b", suspended=True), _pod("b", "Pending")))
        if evicted
        else _batch(_holding("a"), _holding("b"), (_job("c", suspended=True), _pod("c", "Pending")))
    )
    results = iter(check_results)

    def check(_baseline: Any) -> None:
        if not next(results):
            raise AssertionError("no preemption")

    fake = _FakeBuiltIn(
        {
            "Baseline": lambda: baseline,
            "Check": check,
            "Recreate": lambda: None,
            "Get job snapshot in namespace": lambda _ns: after[0],
            "Get pod snapshot in namespace": lambda _ns: after[1],
        }
    )
    monkeypatch.setattr(jobs, "BuiltIn", lambda: fake)
    return jobs, fake


def test_retry_does_nothing_more_when_the_first_check_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    jobs, fake = _retry_fixture(monkeypatch, [True])

    jobs.retry_when_contention_premise_is_lost("ns", "Baseline", "Check", "Recreate")

    assert "Recreate" not in fake.calls


def test_retry_recreates_the_contention_once_when_capacity_appeared_then_passes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    jobs, fake = _retry_fixture(monkeypatch, [False, True])

    jobs.retry_when_contention_premise_is_lost("ns", "Baseline", "Check", "Recreate")

    assert fake.calls.count("Recreate") == 1
    assert fake.calls.count("Baseline") == 2


def test_retry_surfaces_a_genuine_preemption_failure_without_recreating(monkeypatch: pytest.MonkeyPatch) -> None:
    jobs, fake = _retry_fixture(monkeypatch, [False], evicted=True)

    with pytest.raises(AssertionError, match="no preemption"):
        jobs.retry_when_contention_premise_is_lost("ns", "Baseline", "Check", "Recreate")

    assert "Recreate" not in fake.calls


def test_retry_fails_on_the_last_attempt_after_bounded_recreations(monkeypatch: pytest.MonkeyPatch) -> None:
    jobs, fake = _retry_fixture(monkeypatch, [False, False, False])

    with pytest.raises(AssertionError, match="no preemption"):
        jobs.retry_when_contention_premise_is_lost("ns", "Baseline", "Check", "Recreate", attempts=3)

    assert fake.calls.count("Recreate") == 2


def test_retry_does_not_swallow_a_failure_of_the_replacement(monkeypatch: pytest.MonkeyPatch) -> None:
    jobs, fake = _retry_fixture(monkeypatch, [False, True])

    def refuse() -> None:
        raise AssertionError("replacement never ran")

    fake.handlers["Recreate"] = refuse

    with pytest.raises(AssertionError, match="replacement never ran"):
        jobs.retry_when_contention_premise_is_lost("ns", "Baseline", "Check", "Recreate")

    assert fake.calls.count("Check") == 1


def test_recreating_the_priority_challenger_reuses_its_requested_gpu_count() -> None:
    """The resource keywords are not executable offline, so pin the wiring: the count saved at
    submission is the one the replacement is submitted with."""
    resource = (Path(__file__).resolve().parent / "resources" / "airm_workloads.resource").read_text()

    saved = "VAR    ${TEST_CHALLENGER_GPU_COUNT}    ${gpu_count}    scope=TEST"
    recreate = resource[resource.index("Recreate the priority challenger") :]
    resource_after = recreate[: recreate.index("The guaranteed project reclaims")]

    assert saved in resource
    assert "Get Variable Value    ${TEST_CHALLENGER_GPU_COUNT}" in resource_after
    assert "${TEST_PROJECT}[name]    ${gpu_count}    ${challenger}" in resource_after
    assert "${TEST_PROJECT}[name]    ${1}    ${challenger}" not in resource_after
