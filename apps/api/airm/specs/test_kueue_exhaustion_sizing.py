# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Regression tests for sizing the GPU fill that saturates a Kueue queue."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

LIBRARY = Path(__file__).resolve().parent / "libraries" / "KueueQuota.py"


def _load_library() -> ModuleType:
    spec = importlib.util.spec_from_file_location("kueue_quota_test_library", LIBRARY)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _queue(name: str, gpu_quota: str | None = None, cohort: str | None = None, **limits: str) -> dict[str, Any]:
    spec: dict[str, Any] = {}
    if cohort is not None:
        spec["cohort"] = cohort
    if gpu_quota is not None:
        resource = {"name": "amd.com/gpu", "nominalQuota": gpu_quota, **limits}
        spec["resourceGroups"] = [{"flavors": [{"resources": [resource]}]}]
    return {"metadata": {"name": name}, "spec": spec}


def _listing(*queues: dict[str, Any]) -> str:
    return json.dumps({"apiVersion": "v1", "kind": "List", "items": list(queues)})


def test_fill_size_covers_quota_borrowable_from_the_cohort() -> None:
    # A project queue borrows its peers' idle cohort quota, so the fill must outgrow everything the
    # queue can admit, not the number of GPUs in the nodes.
    kueue = _load_library()

    listing = _listing(
        _queue("project-a", gpu_quota="1", cohort="kaiwo"),
        _queue("kaiwo-default", gpu_quota="8", cohort="kaiwo"),
        _queue("project-b", gpu_quota="6", cohort="kaiwo"),
    )

    assert kueue.exhaustion_job_count(listing, "project-a") == 16


def test_queue_outside_a_cohort_is_filled_to_its_own_quota() -> None:
    kueue = _load_library()

    listing = _listing(
        _queue("project-a", gpu_quota="4"),
        _queue("kaiwo-default", gpu_quota="8", cohort="kaiwo"),
    )

    assert kueue.exhaustion_job_count(listing, "project-a") == 5


def test_peers_in_other_cohorts_lend_nothing() -> None:
    kueue = _load_library()

    listing = _listing(
        _queue("project-a", gpu_quota="2", cohort="kaiwo"),
        _queue("other", gpu_quota="8", cohort="research"),
    )

    assert kueue.exhaustion_job_count(listing, "project-a") == 3


def test_borrowing_limit_caps_what_the_queue_can_take_from_the_cohort() -> None:
    kueue = _load_library()

    listing = _listing(
        _queue("project-a", gpu_quota="2", cohort="kaiwo", borrowingLimit="3"),
        _queue("kaiwo-default", gpu_quota="8", cohort="kaiwo"),
    )

    assert kueue.exhaustion_job_count(listing, "project-a") == 6


def test_borrowing_limit_caps_the_whole_cohort_not_each_peer() -> None:
    # With one peer a per-peer cap and a total cap agree, so they only separate here: the limit is
    # what the queue may borrow altogether. Applying it per peer would size the fill at 10 and leave
    # the queue admitting every Job.
    kueue = _load_library()

    listing = _listing(
        _queue("project-a", gpu_quota="1", cohort="kaiwo", borrowingLimit="5"),
        _queue("project-b", gpu_quota="4", cohort="kaiwo"),
        _queue("project-c", gpu_quota="4", cohort="kaiwo"),
    )

    assert kueue.exhaustion_job_count(listing, "project-a") == 7


def test_lending_limit_caps_what_a_peer_contributes() -> None:
    kueue = _load_library()

    listing = _listing(
        _queue("project-a", gpu_quota="1", cohort="kaiwo"),
        _queue("kaiwo-default", gpu_quota="8", cohort="kaiwo", lendingLimit="2"),
    )

    assert kueue.exhaustion_job_count(listing, "project-a") == 4


def test_queue_that_can_admit_no_gpu_is_reported_rather_than_filled() -> None:
    kueue = _load_library()

    listing = _listing(_queue("project-a", gpu_quota="0", cohort="kaiwo"))

    with pytest.raises(AssertionError, match="can admit no amd.com/gpu"):
        kueue.exhaustion_job_count(listing, "project-a")


def test_queue_that_does_not_cover_gpu_borrows_nothing() -> None:
    # A ClusterQueue whose resource groups never mention amd.com/gpu cannot admit a GPU workload
    # at all. Reading that absence as "no borrowingLimit, therefore unlimited" would hand it the
    # whole cohort and size a fill for a queue that admits nothing.
    kueue = _load_library()

    listing = _listing(
        _queue("project-a", cohort="kaiwo"),
        _queue("kaiwo-default", gpu_quota="8", cohort="kaiwo"),
    )

    with pytest.raises(AssertionError, match="can admit no amd.com/gpu"):
        kueue.exhaustion_job_count(listing, "project-a")


def test_quota_too_large_to_saturate_is_refused_instead_of_flooding_the_cluster() -> None:
    kueue = _load_library()

    listing = _listing(
        _queue("project-a", gpu_quota="0", cohort="kaiwo"),
        _queue("kaiwo-default", gpu_quota="4096", cohort="kaiwo"),
    )

    with pytest.raises(AssertionError, match="too large"):
        kueue.exhaustion_job_count(listing, "project-a")


def test_missing_cluster_queue_is_reported_with_the_queues_that_do_exist() -> None:
    kueue = _load_library()

    listing = _listing(_queue("kaiwo-default", gpu_quota="8", cohort="kaiwo"))

    with pytest.raises(AssertionError, match="ClusterQueue project-a not found"):
        kueue.exhaustion_job_count(listing, "project-a")


def test_cluster_queue_carrying_the_requested_gpu_quota_confirms_reconciliation() -> None:
    kueue = _load_library()

    listing = _listing(
        _queue("project-a", gpu_quota="3", cohort="kaiwo"),
        _queue("kaiwo-default", gpu_quota="8", cohort="kaiwo"),
    )

    assert kueue.assert_cluster_queue_gpu_quota(listing, "project-a", 3) == 3


def test_queue_that_does_not_declare_gpus_yet_is_not_a_zero_quota_queue() -> None:
    # Three situations all produce a bare zero: the queue is absent, it does not cover the resource
    # yet, and it genuinely carries zero. Collapsing them makes the check vacuously true for a
    # zero-quota project — which is exactly the quota-preemption filler — before AIRM has
    # reconciled anything.
    kueue = _load_library()

    listing = _listing(_queue("project-a", cohort="kaiwo"))

    with pytest.raises(AssertionError, match="does not declare amd.com/gpu yet"):
        kueue.assert_cluster_queue_gpu_quota(listing, "project-a", 0)


def test_queue_that_genuinely_declares_zero_gpus_satisfies_a_zero_request() -> None:
    kueue = _load_library()

    listing = _listing(_queue("project-a", gpu_quota="0", cohort="kaiwo"))

    assert kueue.assert_cluster_queue_gpu_quota(listing, "project-a", 0) == 0


def test_queue_still_carrying_the_previous_quota_is_reported() -> None:
    kueue = _load_library()

    listing = _listing(_queue("project-a", gpu_quota="1", cohort="kaiwo"))

    with pytest.raises(AssertionError, match="declares 1 amd.com/gpu, not the 4"):
        kueue.assert_cluster_queue_gpu_quota(listing, "project-a", 4)


def test_queue_that_does_not_exist_yet_is_reported_as_not_created() -> None:
    kueue = _load_library()

    with pytest.raises(AssertionError, match="does not exist yet"):
        kueue.assert_cluster_queue_gpu_quota(_listing(), "project-a", 0)


def _multi_flavor_queue(name: str, quotas: list[str], cohort: str) -> dict[str, Any]:
    """A ClusterQueue declaring amd.com/gpu once per flavor — not a shape AIRM produces."""
    return {
        "metadata": {"name": name},
        "spec": {
            "cohort": cohort,
            "resourceGroups": [
                {
                    "flavors": [
                        {"name": f"flavor-{i}", "resources": [{"name": "amd.com/gpu", "nominalQuota": q}]}
                        for i, q in enumerate(quotas)
                    ]
                }
            ],
        },
    }


def test_queue_declaring_gpus_in_several_flavors_is_refused_not_guessed() -> None:
    # Flavors are alternative ways to satisfy a workload, so summing assumes they add up and taking
    # the largest assumes they are exclusive. The object establishes neither. AIRM maps all quota to
    # the default flavour, so this shape means the queue was not created by AIRM.
    kueue = _load_library()

    listing = _listing(_multi_flavor_queue("project-a", ["2", "3"], "kaiwo"))

    with pytest.raises(AssertionError, match=r"declares amd\.com/gpu 2 times, across flavor\(s\) flavor-0, flavor-1"):
        kueue.assert_cluster_queue_gpu_quota(listing, "project-a", 5)


def test_multi_flavor_peer_is_refused_rather_than_silently_lent_from() -> None:
    kueue = _load_library()

    listing = _listing(
        _queue("project-a", gpu_quota="1", cohort="kaiwo"),
        _multi_flavor_queue("kaiwo-default", ["4", "4"], "kaiwo"),
    )

    with pytest.raises(AssertionError, match=r"declares amd\.com/gpu 2 times"):
        kueue.exhaustion_job_count(listing, "project-a")


def test_one_flavor_declaring_gpus_twice_is_not_reported_as_two_flavors() -> None:
    # The count is of declarations, not flavors. Reporting this as "2 flavors" sends the reader
    # looking for a second flavor that does not exist.
    kueue = _load_library()

    listing = _listing(
        {
            "metadata": {"name": "project-a"},
            "spec": {
                "resourceGroups": [
                    {
                        "flavors": [
                            {
                                "name": "default",
                                "resources": [
                                    {"name": "amd.com/gpu", "nominalQuota": "2"},
                                    {"name": "amd.com/gpu", "nominalQuota": "3"},
                                ],
                            }
                        ]
                    }
                ]
            },
        }
    )

    with pytest.raises(AssertionError, match=r"declares amd\.com/gpu 2 times, across flavor\(s\) default"):
        kueue.assert_cluster_queue_gpu_quota(listing, "project-a", 5)


def test_single_flavor_queue_is_the_shape_airm_produces() -> None:
    kueue = _load_library()

    listing = _listing(_multi_flavor_queue("project-a", ["6"], "kaiwo"))

    assert kueue.assert_cluster_queue_gpu_quota(listing, "project-a", 6) == 6


def test_queue_carrying_more_gpus_than_requested_is_also_unreconciled() -> None:
    # A quota that was REDUCED and not yet reconciled declares more than was asked for. The
    # zero-quota filler depends on exactly that when a namespace is reused, so an equality that
    # only catches the low side would let it submit against the previous, larger quota.
    kueue = _load_library()

    listing = _listing(_queue("project-a", gpu_quota="4", cohort="kaiwo"))

    with pytest.raises(AssertionError, match="declares 4 amd.com/gpu, not the 0"):
        kueue.assert_cluster_queue_gpu_quota(listing, "project-a", 0)


def test_fill_of_exactly_the_cap_is_allowed() -> None:
    kueue = _load_library()

    listing = _listing(_queue("project-a", gpu_quota=str(kueue.MAX_EXHAUSTION_JOBS - 1), cohort="kaiwo"))

    assert kueue.exhaustion_job_count(listing, "project-a") == kueue.MAX_EXHAUSTION_JOBS


def test_fill_one_beyond_the_cap_is_refused() -> None:
    # Pins both the boundary and the constant: the only other over-limit test is far enough away
    # that the comparison operator and the cap's value are both free to change unnoticed.
    kueue = _load_library()

    listing = _listing(_queue("project-a", gpu_quota=str(kueue.MAX_EXHAUSTION_JOBS), cohort="kaiwo"))

    with pytest.raises(AssertionError, match="too large"):
        kueue.exhaustion_job_count(listing, "project-a")


def _local_queues(*queues: tuple[str, str]) -> str:
    return json.dumps({"items": [{"metadata": {"name": n}, "spec": {"clusterQueue": cq}} for n, cq in queues]})


def test_local_queue_named_for_the_project_is_selected_over_its_neighbours() -> None:
    # List order is not a contract, so the project queue must be chosen by name: taking the first
    # entry would size the whole scenario against an unrelated queue's quota.
    kueue = _load_library()

    listing = _local_queues(("other", "other-cq"), ("project-a", "project-a-cq"))

    assert kueue.resolve_local_queue(listing, "project-a") == ["project-a", "project-a-cq"]


def test_sole_local_queue_admits_the_namespace_whatever_it_is_called() -> None:
    # A namespace with one queue is unambiguous even when it is not named for the project, and
    # fetching <namespace> by name would fail there with NotFound.
    kueue = _load_library()

    listing = _local_queues(("default", "project-a-cq"))

    assert kueue.resolve_local_queue(listing, "project-a") == ["default", "project-a-cq"]


def test_several_local_queues_none_named_for_the_project_is_refused() -> None:
    # Picking one would silently decide which quota the scenario is measured against.
    kueue = _load_library()

    listing = _local_queues(("default", "cq-one"), ("other", "cq-two"))

    with pytest.raises(AssertionError, match="ambiguous"):
        kueue.resolve_local_queue(listing, "project-a")


def test_namespace_without_a_local_queue_is_refused() -> None:
    kueue = _load_library()

    with pytest.raises(AssertionError, match="no LocalQueue"):
        kueue.resolve_local_queue(json.dumps({"items": []}), "project-a")


def test_single_queue_object_is_reported_as_the_wrong_shape_not_an_empty_cluster() -> None:
    # A single queue decodes to a dict with no "items", which would otherwise read as an empty
    # cluster and report the queue it was handed as missing from it.
    kueue = _load_library()

    single = json.dumps({"kind": "ClusterQueue", "metadata": {"name": "project-a"}, "spec": {}})

    with pytest.raises(AssertionError, match="Expected a ClusterQueue listing"):
        kueue.exhaustion_job_count(single, "project-a")


def _holding(queue: dict[str, Any], gpus: str, *, cpus: str | None = None, split: bool = False) -> dict[str, Any]:
    """Give a queue a status showing it holds ``gpus``, optionally alongside cpu and a 2nd flavor."""
    if split:
        halves = [str(int(gpus) - int(gpus) // 2), str(int(gpus) // 2)]
        flavors = [{"resources": [{"name": "amd.com/gpu", "total": half}]} for half in halves]
    else:
        flavors = [{"resources": [{"name": "amd.com/gpu", "total": gpus}]}]
    if cpus is not None:
        flavors[0]["resources"].insert(0, {"name": "cpu", "total": cpus})
    queue["status"] = {"flavorsUsage": flavors}
    return queue


def test_usage_ignores_resources_that_are_not_gpus() -> None:
    # A real ClusterQueue status lists cpu and memory in the same array as the GPU resource.
    # Counting them would report an idle cohort as occupied and never settle.
    kueue = _load_library()

    listing = _listing(
        _queue("project-a", gpu_quota="1", cohort="kaiwo"),
        _holding(_queue("project-b", gpu_quota="6", cohort="kaiwo"), "0", cpus="64"),
    )

    assert kueue.cohort_peer_gpu_usage(listing, "project-a") == {"project-b": 0}


def test_usage_accumulates_across_flavors() -> None:
    # Usage is reported per flavor, so a queue holding GPUs under two flavors holds their sum.
    # Reading only the last one understates what the peer is occupying.
    kueue = _load_library()

    listing = _listing(
        _queue("project-a", gpu_quota="1", cohort="kaiwo"),
        _holding(_queue("project-b", gpu_quota="6", cohort="kaiwo"), "5", split=True),
    )

    assert kueue.cohort_peer_gpu_usage(listing, "project-a") == {"project-b": 5}


def test_idle_cohort_reports_no_peer_usage() -> None:
    kueue = _load_library()

    listing = _listing(
        _queue("project-a", gpu_quota="1", cohort="kaiwo"),
        _holding(_queue("project-b", gpu_quota="6", cohort="kaiwo"), "0"),
    )

    assert kueue.cohort_peer_gpu_usage(listing, "project-a") == {"project-b": 0}


def test_usage_is_reported_per_peer_not_as_a_cohort_total() -> None:
    # One peer releasing while another admits leaves the total unchanged, so a summed reading
    # calls a cohort that is visibly in motion steady.
    kueue = _load_library()

    listing = _listing(
        _queue("project-a", gpu_quota="1", cohort="kaiwo"),
        _holding(_queue("project-b", gpu_quota="6", cohort="kaiwo"), "2"),
        _holding(_queue("project-c", gpu_quota="4", cohort="kaiwo"), "3"),
    )

    assert kueue.cohort_peer_gpu_usage(listing, "project-a") == {"project-b": 2, "project-c": 3}


def test_usage_is_read_from_status_not_from_the_quota_spec() -> None:
    # The spec says what a queue is entitled to; only the status says what it is holding. Reading
    # the spec would report a permanently idle peer as fully occupied and never settle.
    kueue = _load_library()

    listing = _listing(
        _queue("project-a", gpu_quota="1", cohort="kaiwo"),
        _queue("project-b", gpu_quota="6", cohort="kaiwo"),
    )

    assert kueue.cohort_peer_gpu_usage(listing, "project-a") == {"project-b": 0}


def test_busy_queue_in_another_cohort_is_not_counted() -> None:
    # It can neither lend to this queue nor release into it, so waiting on it would strand the
    # suite on unrelated cluster activity.
    kueue = _load_library()

    listing = _listing(
        _queue("project-a", gpu_quota="1", cohort="kaiwo"),
        _holding(_queue("other", gpu_quota="8", cohort="elsewhere"), "8"),
    )

    assert kueue.cohort_peer_gpu_usage(listing, "project-a") == {}


def test_queue_holding_its_own_gpus_is_not_counted_against_itself() -> None:
    # Only a PEER can hand capacity over mid-scenario; the queue's own grip on GPUs is what the
    # fill is building, not a hazard to it.
    kueue = _load_library()

    listing = _listing(
        _holding(_queue("project-a", gpu_quota="4", cohort="kaiwo"), "4"),
        _queue("project-b", gpu_quota="6", cohort="kaiwo"),
    )

    assert kueue.cohort_peer_gpu_usage(listing, "project-a") == {"project-b": 0}


def test_cohortless_queue_has_no_peers_to_settle_for() -> None:
    kueue = _load_library()

    listing = _listing(
        _queue("project-a", gpu_quota="4"),
        _holding(_queue("project-b", gpu_quota="6", cohort="kaiwo"), "6"),
    )

    assert kueue.cohort_peer_gpu_usage(listing, "project-a") == {}


def test_missing_queue_is_reported_rather_than_read_as_an_idle_cohort() -> None:
    kueue = _load_library()

    listing = _listing(_queue("project-b", gpu_quota="6", cohort="kaiwo"))

    with pytest.raises(AssertionError, match="project-a not found"):
        kueue.cohort_peer_gpu_usage(listing, "project-a")


def test_idle_cohort_settles_on_the_first_reading() -> None:
    # Peers holding nothing have nothing to release, so paying for a second poll buys nothing.
    kueue = _load_library()
    kueue.reset_cohort_gpu_usage_tracking()

    listing = _listing(
        _queue("project-a", gpu_quota="1", cohort="kaiwo"),
        _queue("project-b", gpu_quota="6", cohort="kaiwo"),
    )

    assert kueue.verify_cohort_gpu_usage_settled(listing, "project-a") == 0


def test_single_reading_of_a_busy_cohort_is_not_treated_as_settled() -> None:
    # One sample cannot distinguish a steady cohort from one mid-drain, which is the whole reason
    # this check exists rather than a plain usage read.
    kueue = _load_library()
    kueue.reset_cohort_gpu_usage_tracking()

    listing = _listing(
        _queue("project-a", gpu_quota="1", cohort="kaiwo"),
        _holding(_queue("project-b", gpu_quota="6", cohort="kaiwo"), "2"),
    )

    with pytest.raises(AssertionError, match="one reading cannot"):
        kueue.verify_cohort_gpu_usage_settled(listing, "project-a")


def test_repeated_reading_of_a_busy_cohort_settles() -> None:
    # A permanently deployed workload holds GPUs forever; the fill must still be sizeable, so a
    # figure that stops moving settles however large it is.
    kueue = _load_library()
    kueue.reset_cohort_gpu_usage_tracking()

    listing = _listing(
        _queue("project-a", gpu_quota="1", cohort="kaiwo"),
        _holding(_queue("project-b", gpu_quota="6", cohort="kaiwo"), "2"),
    )

    with pytest.raises(AssertionError):
        kueue.verify_cohort_gpu_usage_settled(listing, "project-a")

    assert kueue.verify_cohort_gpu_usage_settled(listing, "project-a") == 2


def test_falling_usage_is_reported_as_a_drain_in_progress() -> None:
    # A cohort whose usage is still falling has capacity it has not handed back yet, so a fill
    # sized from it counts GPUs that are not free — the reading must be refused, not used.
    kueue = _load_library()
    kueue.reset_cohort_gpu_usage_tracking()

    def listing(held: str) -> str:
        return _listing(
            _queue("project-a", gpu_quota="1", cohort="kaiwo"),
            _holding(_queue("project-b", gpu_quota="6", cohort="kaiwo"), held),
        )

    with pytest.raises(AssertionError, match="one reading cannot"):
        kueue.verify_cohort_gpu_usage_settled(listing("4"), "project-a")

    with pytest.raises(AssertionError, match=r"still moving amd.com/gpu \(project-b 4 -> 2\)"):
        kueue.verify_cohort_gpu_usage_settled(listing("2"), "project-a")


def test_offsetting_peer_moves_are_not_mistaken_for_stillness() -> None:
    # One peer hands back exactly what another takes up. The cohort total never moves, yet
    # capacity is changing hands and a fill sized here is sized against a cluster in motion.
    kueue = _load_library()
    kueue.reset_cohort_gpu_usage_tracking()

    def listing(b: str, c: str) -> str:
        return _listing(
            _queue("project-a", gpu_quota="1", cohort="kaiwo"),
            _holding(_queue("project-b", gpu_quota="6", cohort="kaiwo"), b),
            _holding(_queue("project-c", gpu_quota="6", cohort="kaiwo"), c),
        )

    with pytest.raises(AssertionError, match="one reading cannot"):
        kueue.verify_cohort_gpu_usage_settled(listing("4", "0"), "project-a")

    with pytest.raises(AssertionError, match="project-b 4 -> 2, project-c 0 -> 2"):
        kueue.verify_cohort_gpu_usage_settled(listing("2", "2"), "project-a")


def test_each_queue_settles_on_its_own_history() -> None:
    # Two queues sized in the same run must not settle each other: a reading recorded for one
    # cohort is not evidence about another.
    kueue = _load_library()
    kueue.reset_cohort_gpu_usage_tracking()

    listing = _listing(
        _queue("project-a", gpu_quota="1", cohort="kaiwo"),
        _holding(_queue("project-b", gpu_quota="6", cohort="kaiwo"), "2"),
        _holding(_queue("project-c", gpu_quota="4", cohort="kaiwo"), "0"),
    )

    with pytest.raises(AssertionError):
        kueue.verify_cohort_gpu_usage_settled(listing, "project-a")
    with pytest.raises(AssertionError, match="one reading cannot"):
        kueue.verify_cohort_gpu_usage_settled(listing, "project-c")


def test_a_settled_reading_does_not_settle_the_next_wait_on_one_sample() -> None:
    # A later scenario sizing the same queue must take its own two readings. Carrying the earlier
    # figure over would let an unchanged-looking first sample settle instantly — the one-sample
    # verdict this check exists to refuse.
    kueue = _load_library()
    kueue.reset_cohort_gpu_usage_tracking()

    listing = _listing(
        _queue("project-a", gpu_quota="1", cohort="kaiwo"),
        _holding(_queue("project-b", gpu_quota="6", cohort="kaiwo"), "2"),
    )

    with pytest.raises(AssertionError, match="one reading cannot"):
        kueue.verify_cohort_gpu_usage_settled(listing, "project-a")
    assert kueue.verify_cohort_gpu_usage_settled(listing, "project-a") == 2

    with pytest.raises(AssertionError, match="one reading cannot"):
        kueue.verify_cohort_gpu_usage_settled(listing, "project-a")


def test_reset_discards_a_reading_left_by_an_abandoned_wait() -> None:
    # A wait that ends without settling leaves its last reading behind. The next wait must not
    # accept that as its "previous" sample: a figure that matches by coincidence would settle on
    # one read, and a cohort that released and reacquired back to the same total reads as steady.
    kueue = _load_library()
    kueue.reset_cohort_gpu_usage_tracking()

    listing = _listing(
        _queue("project-a", gpu_quota="1", cohort="kaiwo"),
        _holding(_queue("project-b", gpu_quota="6", cohort="kaiwo"), "2"),
    )

    with pytest.raises(AssertionError, match="one reading cannot"):
        kueue.verify_cohort_gpu_usage_settled(listing, "project-a")

    kueue.reset_cohort_gpu_usage_tracking()

    with pytest.raises(AssertionError, match="one reading cannot"):
        kueue.verify_cohort_gpu_usage_settled(listing, "project-a")


def test_fill_excludes_quota_a_peer_is_already_holding() -> None:
    # Kueue admits on quota while the scheduler places on hardware. Sizing from a peer's full
    # nominal quota while it holds GPUs admits Jobs that can never be placed, and preempting one
    # of those frees quota without freeing a GPU.
    kueue = _load_library()

    listing = _listing(
        _queue("project-a", gpu_quota="1", cohort="kaiwo"),
        _holding(_queue("project-b", gpu_quota="8", cohort="kaiwo"), "8"),
    )

    assert kueue.exhaustion_job_count(listing, "project-a") == 2


def test_fill_excludes_the_targets_own_quota_already_in_use() -> None:
    # Its own admitted workloads occupy its quota just as a peer's do.
    kueue = _load_library()

    listing = _listing(_holding(_queue("project-a", gpu_quota="4", cohort="kaiwo"), "3"))

    assert kueue.exhaustion_job_count(listing, "project-a") == 2


def test_fully_occupied_cohort_is_refused_rather_than_filled() -> None:
    # Nothing can be admitted, so no fill can demonstrate preemption here — say so rather than
    # submit Jobs and wait out a timeout.
    kueue = _load_library()

    listing = _listing(
        _holding(_queue("project-a", gpu_quota="2", cohort="kaiwo"), "2"),
        _holding(_queue("project-b", gpu_quota="8", cohort="kaiwo"), "8"),
    )

    with pytest.raises(AssertionError, match="can admit no amd.com/gpu at all"):
        kueue.exhaustion_job_count(listing, "project-a")


def test_lending_limit_caps_the_free_quota_not_the_quota_before_usage() -> None:
    # A peer with 8 GPUs of quota, a lendingLimit of 2 and 4 in use still has 4 free and may lend
    # 2 of them. Capping first and subtracting usage afterwards reports 0, undersizing the fill so
    # the queue it was meant to saturate can still admit more.
    kueue = _load_library()

    listing = _listing(
        _queue("project-a", gpu_quota="1", cohort="kaiwo"),
        _holding(_queue("project-b", gpu_quota="8", cohort="kaiwo", lendingLimit="2"), "4"),
    )

    assert kueue.exhaustion_job_count(listing, "project-a") == 4


def test_lending_limit_still_binds_when_it_is_below_the_free_quota() -> None:
    # Free quota of 6 but permitted to lend only 2 — the cap, not the free amount, is the limit.
    kueue = _load_library()

    listing = _listing(
        _queue("project-a", gpu_quota="1", cohort="kaiwo"),
        _holding(_queue("project-b", gpu_quota="8", cohort="kaiwo", lendingLimit="2"), "2"),
    )

    assert kueue.exhaustion_job_count(listing, "project-a") == 4


def test_usage_binds_when_it_leaves_less_free_than_the_lending_limit() -> None:
    # Permitted to lend 6 but only 1 GPU is free, so 1 is what the cohort actually gains.
    kueue = _load_library()

    listing = _listing(
        _queue("project-a", gpu_quota="1", cohort="kaiwo"),
        _holding(_queue("project-b", gpu_quota="8", cohort="kaiwo", lendingLimit="6"), "7"),
    )

    assert kueue.exhaustion_job_count(listing, "project-a") == 3


def _reserving(queue: dict[str, Any], gpus: str) -> dict[str, Any]:
    """Give a queue a status reserving ``gpus``, the figure admission is actually judged against."""
    queue["status"] = {"flavorsReservation": [{"resources": [{"name": "amd.com/gpu", "total": gpus}]}]}
    return queue


def test_capacity_is_read_from_reservations_when_both_are_present() -> None:
    # flavorsReservation covers workloads ASSIGNED to the queue; flavorsUsage only those already
    # ADMITTED. Admission is judged against the reservation, so quota reserved but not yet counted
    # as used still blocks the next workload — sizing from usage would overshoot by that gap.
    kueue = _load_library()

    peer = _holding(_queue("project-b", gpu_quota="8", cohort="kaiwo"), "2")
    peer["status"]["flavorsReservation"] = [{"resources": [{"name": "amd.com/gpu", "total": "6"}]}]

    listing = _listing(_queue("project-a", gpu_quota="1", cohort="kaiwo"), peer)

    assert kueue.exhaustion_job_count(listing, "project-a") == 4


def test_usage_is_used_when_the_status_reports_no_reservations() -> None:
    # Older status shapes report usage only; falling back keeps them readable rather than sizing
    # as though the cohort were idle.
    kueue = _load_library()

    listing = _listing(
        _queue("project-a", gpu_quota="1", cohort="kaiwo"),
        _holding(_queue("project-b", gpu_quota="8", cohort="kaiwo"), "6"),
    )

    assert kueue.exhaustion_job_count(listing, "project-a") == 4


def test_a_peer_borrowing_reduces_what_is_left_to_borrow() -> None:
    # A peer reserving more than its own quota is standing on cohort capacity. Flooring that peer
    # at zero would count the lender's headroom and ignore the borrower's draw, sizing the fill
    # against GPUs another queue already holds.
    kueue = _load_library()

    listing = _listing(
        _queue("project-a", gpu_quota="1", cohort="kaiwo"),
        _reserving(_queue("project-b", gpu_quota="2", cohort="kaiwo"), "6"),
        _reserving(_queue("project-c", gpu_quota="6", cohort="kaiwo"), "0"),
    )

    # peers net to (2-6) + (6-0) = 2, plus this queue's own free 1.
    assert kueue.exhaustion_job_count(listing, "project-a") == 4


def test_the_targets_own_borrowing_is_not_offered_back_to_it() -> None:
    # The target reserves 3 against a quota of 1, so 2 of the cohort's GPUs are already under it.
    # Counting the peer's full free quota on top would hand the target capacity it is standing on
    # and fill with Jobs Kueue admits but never places.
    kueue = _load_library()

    listing = _listing(
        _reserving(_queue("project-a", gpu_quota="1", cohort="kaiwo"), "3"),
        _reserving(_queue("project-b", gpu_quota="8", cohort="kaiwo"), "4"),
    )

    # Cohort holds (1+8) - (3+4) = 2 free, so 2 admissible and one Job beyond that.
    assert kueue.exhaustion_job_count(listing, "project-a") == 3


def test_an_overdrawn_cohort_is_refused_rather_than_filled() -> None:
    # Collectively the cohort owes more than it has; there is no capacity to saturate.
    kueue = _load_library()

    listing = _listing(
        _reserving(_queue("project-a", gpu_quota="1", cohort="kaiwo"), "4"),
        _reserving(_queue("project-b", gpu_quota="8", cohort="kaiwo"), "8"),
    )

    with pytest.raises(AssertionError, match="can admit no amd.com/gpu at all"):
        kueue.exhaustion_job_count(listing, "project-a")


def test_borrowing_already_taken_is_deducted_from_the_borrowing_limit() -> None:
    # The target reserves 3 against a quota of 1, so 2 of its borrowingLimit of 4 is already spent
    # and only 2 remains. Applying the whole cap again would let the fill claim that borrowing
    # twice and submit Jobs Kueue cannot admit.
    kueue = _load_library()

    target = _reserving(_queue("project-a", gpu_quota="1", cohort="kaiwo", borrowingLimit="4"), "3")
    listing = _listing(target, _reserving(_queue("project-b", gpu_quota="12", cohort="kaiwo"), "0"))

    assert kueue.exhaustion_job_count(listing, "project-a") == 3


def test_a_queue_that_has_spent_its_borrowing_limit_can_take_no_more() -> None:
    # Reserved 5 against a quota of 1 with a borrowingLimit of 4: the cap is exhausted, so no
    # further Job can be admitted however much the cohort has free.
    kueue = _load_library()

    target = _reserving(_queue("project-a", gpu_quota="1", cohort="kaiwo", borrowingLimit="4"), "5")
    listing = _listing(target, _reserving(_queue("project-b", gpu_quota="12", cohort="kaiwo"), "0"))

    with pytest.raises(AssertionError, match="can admit no amd.com/gpu at all"):
        kueue.exhaustion_job_count(listing, "project-a")


def test_partly_spent_borrowing_limit_leaves_only_its_remainder() -> None:
    # Quota 1 with 3 reserved is 2 into a borrowingLimit of 5, so 3 of the peer's 8 free GPUs are
    # still reachable: 3 admissible and one Job beyond them.
    kueue = _load_library()

    target = _reserving(_queue("project-a", gpu_quota="1", cohort="kaiwo", borrowingLimit="5"), "3")
    listing = _listing(target, _reserving(_queue("project-b", gpu_quota="8", cohort="kaiwo"), "0"))

    assert kueue.exhaustion_job_count(listing, "project-a") == 4


def test_a_fractional_gpu_quota_is_refused_rather_than_truncated() -> None:
    # Kueue accepts quantities like "500m" for divisible resources. A GPU cannot be half-allocated,
    # so a fractional quota means the queue is not the shape this sizing assumes; truncating it
    # would silently fill against a number the cluster never agreed to.
    kueue = _load_library()

    listing = _listing(_queue("project-a", gpu_quota="1500m"))

    with pytest.raises(AssertionError, match="Unsupported nominalQuota quantity"):
        kueue.exhaustion_job_count(listing, "project-a")


def test_an_unparseable_reservation_is_refused_rather_than_read_as_zero() -> None:
    # Reading a malformed status figure as zero would report a busy peer as idle and let the fill
    # be sized against GPUs it is holding.
    kueue = _load_library()

    peer = _queue("project-b", gpu_quota="8", cohort="kaiwo")
    peer["status"] = {"flavorsReservation": [{"resources": [{"name": "amd.com/gpu", "total": "two"}]}]}
    listing = _listing(_queue("project-a", gpu_quota="1", cohort="kaiwo"), peer)

    with pytest.raises(AssertionError, match="Unsupported total quantity"):
        kueue.exhaustion_job_count(listing, "project-a")


def test_an_empty_reservation_list_means_nothing_reserved_not_unreported() -> None:
    # An empty list IS a report: the queue is holding nothing. Falling back to usage there would
    # read a queue that has released everything as still occupying whatever it last ran.
    kueue = _load_library()

    peer = _holding(_queue("project-b", gpu_quota="8", cohort="kaiwo"), "5")
    peer["status"]["flavorsReservation"] = []
    listing = _listing(_queue("project-a", gpu_quota="1", cohort="kaiwo"), peer)

    assert kueue.cohort_peer_gpu_usage(listing, "project-a") == {"project-b": 0}
    assert kueue.exhaustion_job_count(listing, "project-a") == 10


def test_top_up_is_zero_when_the_queue_can_admit_nothing_more() -> None:
    kueue = _load_library()

    listing = _listing(_queue("project-a", gpu_quota="0", cohort="kaiwo"))

    assert kueue.top_up_job_count(listing, "project-a", filler_count=9) == 0


def test_top_up_submits_the_full_count_when_capacity_appeared() -> None:
    # The earlier surplus filler may have been admitted into the new capacity, so no filler is
    # assumed still suspended: the full admissible-plus-one count is returned.
    kueue = _load_library()

    listing = _listing(_queue("project-a", gpu_quota="2", cohort="kaiwo"))

    assert kueue.top_up_job_count(listing, "project-a", filler_count=9) == 3


def test_top_up_cap_applies_to_the_cumulative_filler_count() -> None:
    kueue = _load_library()

    listing = _listing(_queue("project-a", gpu_quota="4"))

    assert kueue.top_up_job_count(listing, "project-a", filler_count=59, max_jobs=64) == 5
    with pytest.raises(AssertionError, match="limit 64"):
        kueue.top_up_job_count(listing, "project-a", filler_count=60, max_jobs=64)


def test_top_up_propagates_errors_other_than_a_saturated_queue() -> None:
    kueue = _load_library()

    listing = _listing(_queue("kaiwo-default", gpu_quota="8", cohort="kaiwo"))

    with pytest.raises(AssertionError, match="ClusterQueue project-a not found"):
        kueue.top_up_job_count(listing, "project-a", filler_count=9)
