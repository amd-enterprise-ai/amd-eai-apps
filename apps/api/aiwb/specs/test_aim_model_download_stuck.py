# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Tests for the fail-fast check on a model download that cannot complete.

A failed model download leaves its AIM Starting, and the deploy wait then runs out its whole
timeout (up to 90 minutes in the catalog). The check ends the wait when the AIM's own model
cache or artifact stays Failed, and never on a download that is only slow, because a large
model legitimately takes long.
"""

import re
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

SPECS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SPECS_DIR / "libraries"))

import AIMPodInspector  # noqa: E402
from AIMPodInspector import (  # noqa: E402
    DownloadWatch,
    adapter_disk_blocker,
    aim_model_download_should_not_be_stuck,
    model_download_blockers,
    select_profile_cache,
)

AIM = "wb-aim-example"
PROFILE = "org-model-vllm-mi300x-fp16-tp1-latency"
NOW = datetime(2026, 11, 14, 12, 0, tzinfo=UTC)


def _at(minute: float) -> datetime:
    return NOW + timedelta(minutes=minute)


def _artifact(name: str, status: str) -> dict:
    return {
        "uid": f"{name}-uid",
        "name": name,
        "model": f"org/{name}",
        "persistentVolumeClaim": f"{name}-cache",
        "status": status,
    }


def _live(cache: dict, **status_by_name: str) -> list[dict]:
    """The AIMArtifacts behind a cache's resolved entries, as the cluster reports them.

    By default each reports the state the cache recorded; ``status_by_name`` overrides one.
    """
    return [
        {
            "metadata": {"name": a["name"], "uid": a.get("uid")},
            "status": {"status": status_by_name.get(a["name"], a["status"])},
        }
        for a in (cache.get("status") or {}).get("artifacts", {}).values()
    ]


def _cache(
    *artifacts: tuple[str, str],
    status: str = "Progressing",
    name: str = "the-cache",
    profile: str = PROFILE,
    scope: str = "Cluster",
    mode: str = "Shared",
    generation: int = 1,
    owner_uid: str | None = None,
) -> dict:
    metadata: dict = {"name": name, "uid": f"{name}-uid", "generation": 1}
    if owner_uid:
        metadata["ownerReferences"] = [{"kind": "AIMService", "uid": owner_uid}]
    return {
        "metadata": metadata,
        "spec": {"profileName": profile, "profileScope": scope, "mode": mode},
        "status": {
            "status": status,
            "observedGeneration": generation,
            "artifacts": {n: _artifact(n, s) for n, s in artifacts},
        },
    }


def _service(mode: str | None = None, profile: str = PROFILE, scope: str = "Cluster") -> dict:
    """An AIMService as aim-engine leaves it before its cache is Ready: a resolved profile, no cache ref."""
    spec = {"caching": {"mode": mode}} if mode else {}
    return {
        "metadata": {"name": AIM, "uid": "service-uid"},
        "spec": spec,
        "status": {"status": "Starting", "resolvedProfile": {"name": profile, "scope": scope}},
    }


def _poll(watch: DownloadWatch, cache: dict, minute: float, artifacts: list[dict] | None = None) -> list[str]:
    return model_download_blockers(watch, cache, _live(cache) if artifacts is None else artifacts, _at(minute))


def test_slow_download_is_never_stuck():
    """A large model still downloading after an hour is not Failed, so the wait goes on."""
    watch = DownloadWatch()
    for minute in range(0, 61, 10):
        assert _poll(watch, _cache(("model", "Progressing")), minute) == []


def test_failed_artifact_that_stays_failed_ends_the_wait():
    watch = DownloadWatch()
    assert _poll(watch, _cache(("model", "Failed")), 0) == []
    assert _poll(watch, _cache(("model", "Failed")), 4) == []
    assert _poll(watch, _cache(("model", "Failed")), 5) == [
        "model artifact model (org/model) has been Failed for 5 min"
    ]


def test_failed_state_that_clears_restarts_the_grace_period():
    """A storage quota that frees up turns a Failed artifact back to progressing."""
    watch = DownloadWatch()
    _poll(watch, _cache(("model", "Failed")), 0)
    _poll(watch, _cache(("model", "Progressing")), 3)
    assert _poll(watch, _cache(("model", "Failed")), 6) == []
    assert _poll(watch, _cache(("model", "Failed")), 11) != []


def test_one_artifact_recovering_does_not_lend_its_time_to_another():
    """A was Failed for minutes and recovers just as B fails: B gets its own full grace period."""
    watch = DownloadWatch()
    _poll(watch, _cache(("a", "Failed"), ("b", "Progressing")), 0)
    assert _poll(watch, _cache(("a", "Ready"), ("b", "Failed")), 4) == []
    assert _poll(watch, _cache(("a", "Ready"), ("b", "Failed")), 8) == []
    assert _poll(watch, _cache(("a", "Ready"), ("b", "Failed")), 9) == [
        "model artifact b (org/b) has been Failed for 5 min"
    ]


def test_each_failed_artifact_is_timed_on_its_own():
    watch = DownloadWatch()
    _poll(watch, _cache(("a", "Failed"), ("b", "Progressing")), 0)
    assert _poll(watch, _cache(("a", "Failed"), ("b", "Failed")), 5) == [
        "model artifact a (org/a) has been Failed for 5 min"
    ]


def test_failed_cache_without_a_failed_artifact_names_its_cause():
    cache = {
        "metadata": {"name": "the-cache"},
        "status": {
            "status": "Failed",
            "conditions": [
                {"type": "ArtifactsReady", "status": "False", "reason": "NoCaches", "message": "No artifacts"},
                {"type": "RuntimeConfigReady", "status": "True", "reason": "ConfigFound"},
            ],
        },
    }
    watch = DownloadWatch()
    _poll(watch, cache, 0)
    assert _poll(watch, cache, 5) == [
        "model cache the-cache has been Failed for 5 min (cache reports ArtifactsReady=NoCaches (No artifacts))"
    ]


def _failed_cache(*artifacts: tuple[str, str]) -> dict:
    cache = _cache(*artifacts, status="Failed")
    cache["status"]["conditions"] = [{"type": "ArtifactsReady", "status": "False", "reason": "DownloadFailed"}]
    return cache


def test_failed_artifact_is_named_once_and_carries_the_cache_cause():
    watch = DownloadWatch()
    _poll(watch, _failed_cache(("model", "Failed")), 0)
    assert _poll(watch, _failed_cache(("model", "Failed")), 5) == [
        "model artifact model (org/model) has been Failed for 5 min (cache reports ArtifactsReady=DownloadFailed)"
    ]


def test_failed_cache_keeps_its_own_timer_when_an_artifact_fails_later():
    """The cache Failed since minute 0 is due at 5 even though its artifact only failed at 4."""
    watch = DownloadWatch()
    _poll(watch, _failed_cache(("model", "Progressing")), 0)
    _poll(watch, _failed_cache(("model", "Failed")), 4)
    assert _poll(watch, _failed_cache(("model", "Failed")), 5) == [
        "model cache the-cache has been Failed for 5 min (cache reports ArtifactsReady=DownloadFailed)"
    ]


def test_stale_failed_entry_in_the_cache_is_judged_by_the_artifact_itself():
    """The engine keeps the cache's artifact entries while it cannot list artifacts, so an entry
    can still say Failed after the artifact recovered."""
    watch = DownloadWatch()
    cache = _cache(("model", "Failed"))
    for minute in (0, 5, 10):
        assert _poll(watch, cache, minute, _live(cache, model="Progressing")) == []


def test_failed_artifact_the_cache_does_not_resolve_is_ignored():
    watch = DownloadWatch()
    cache = _cache(("model", "Progressing"))
    other = [{"metadata": {"name": "other", "uid": "other-uid"}, "status": {"status": "Failed"}}]
    for minute in (0, 5, 10):
        assert _poll(watch, cache, minute, _live(cache) + other) == []


def test_artifact_replaced_under_the_same_name_gets_its_own_grace_period():
    """Replaced between two polls, with no poll seeing it gone: the new one is a new attempt."""
    watch = DownloadWatch()
    _poll(watch, _cache(("model", "Failed")), 0)
    replaced = _cache(("model", "Failed"))
    replaced["status"]["artifacts"]["model"]["uid"] = "replacement-uid"
    assert _poll(watch, replaced, 4) == []
    assert _poll(watch, replaced, 8) == []
    assert _poll(watch, replaced, 9) == ["model artifact model (org/model) has been Failed for 5 min"]


def test_cache_replaced_under_the_same_name_gets_its_own_grace_period():
    watch = DownloadWatch()
    _poll(watch, _cache(status="Failed"), 0)
    replaced = _cache(status="Failed")
    replaced["metadata"]["uid"] = "replacement-uid"
    assert _poll(watch, replaced, 4) == []
    assert _poll(watch, replaced, 8) == []
    assert _poll(watch, replaced, 9) == [
        "model cache the-cache has been Failed for 5 min (cache reports no cause reported)"
    ]


def _departing(artifacts: list[dict]) -> list[dict]:
    for artifact in artifacts:
        artifact["metadata"]["deletionTimestamp"] = "2026-11-14T12:04:00Z"
    return artifacts


def test_artifact_deleted_just_before_the_cutoff_does_not_end_the_wait():
    """A Failed artifact the engine starts deleting at minute 4 is being replaced: it is neither
    judged at 5 nor lends its time to the replacement."""
    watch = DownloadWatch()
    cache = _cache(("model", "Failed"))
    _poll(watch, cache, 0)
    assert _poll(watch, cache, 4.5, _departing(_live(cache))) == []
    assert _poll(watch, cache, 5, _departing(_live(cache))) == []
    assert _poll(watch, cache, 6) == []


def test_failed_cache_is_not_judged_while_its_artifact_is_departing():
    watch = DownloadWatch()
    cache = _failed_cache(("model", "Failed"))
    _poll(watch, cache, 0)
    assert _poll(watch, cache, 4.5, _departing(_live(cache))) == []
    assert _poll(watch, cache, 5, _departing(_live(cache))) == []
    assert _poll(watch, cache, 6) == []
    assert _poll(watch, cache, 11) != []


def test_failed_cache_is_not_judged_while_it_still_names_a_replaced_artifact():
    """The failed artifact was replaced between checks: the live list holds only the progressing
    replacement while the cache still names the old UID. Its failure reflects the departed one."""
    watch = DownloadWatch()
    cache = _failed_cache(("model", "Failed"))
    _poll(watch, cache, 0)
    replacement = [{"metadata": {"name": "model", "uid": "replacement-uid"}, "status": {"status": "Progressing"}}]
    assert _poll(watch, cache, 4.5, replacement) == []
    assert _poll(watch, cache, 5, replacement) == []
    assert _poll(watch, cache, 6) == []
    assert _poll(watch, cache, 11) != []


def test_cache_deleted_just_before_the_cutoff_does_not_end_the_wait():
    watch = DownloadWatch()
    cache = _failed_cache(("model", "Failed"))
    _poll(watch, cache, 0)
    cache["metadata"]["deletionTimestamp"] = "2026-11-14T12:04:30Z"
    assert _poll(watch, cache, 4.5) == []
    assert _poll(watch, cache, 5) == []
    del cache["metadata"]["deletionTimestamp"]
    assert _poll(watch, cache, 6) == []
    assert _poll(watch, cache, 11) != []


def test_cache_whose_status_trails_its_spec_is_not_judged():
    """A spec change the engine has not yet reconciled: the Failed state is about the old spec."""
    watch = DownloadWatch()
    cache = _failed_cache(("model", "Failed"))
    _poll(watch, cache, 0)
    cache["metadata"]["generation"] = 2
    assert _poll(watch, cache, 4.5) == []
    assert _poll(watch, cache, 5) == []


def test_artifact_whose_status_trails_its_spec_is_not_judged():
    watch = DownloadWatch()
    cache = _failed_cache(("model", "Failed"))
    live = _live(cache)
    _poll(watch, cache, 0, live)
    live[0]["metadata"]["generation"] = 2
    live[0]["status"]["observedGeneration"] = 1
    assert _poll(watch, cache, 4.5, live) == []
    assert _poll(watch, cache, 5, live) == []


@pytest.mark.parametrize("status", ["Pending", "Unknown", "", None])
def test_states_other_than_failed_never_end_the_wait(status):
    watch = DownloadWatch()
    cache = _cache(("model", "Progressing"), status=status)
    for minute in (0, 5, 10):
        assert _poll(watch, cache, minute, _live(cache, model=status)) == []


def test_artifact_entry_without_a_uid_is_matched_by_name():
    watch = DownloadWatch()
    cache = _cache(("model", "Failed"))
    del cache["status"]["artifacts"]["model"]["uid"]
    _poll(watch, cache, 0)
    assert _poll(watch, cache, 5) == ["model artifact model (org/model) has been Failed for 5 min"]


def test_shared_selection_prefers_the_healthiest_current_cache():
    caches = [
        _cache(name="b-failed", status="Failed"),
        _cache(name="c-ready", status="Ready"),
        _cache(name="a-stale", status="Ready", generation=0),
    ]
    assert select_profile_cache(_service(), caches)["metadata"]["name"] == "c-ready"


def test_shared_selection_finds_a_failed_cache_when_it_is_the_only_one():
    assert select_profile_cache(_service(), [_cache(status="Failed")])["metadata"]["name"] == "the-cache"


def test_shared_selection_takes_the_first_by_name_on_a_tie():
    caches = [_cache(name="b", status="Failed"), _cache(name="a", status="Failed")]
    assert select_profile_cache(_service(), caches)["metadata"]["name"] == "a"


@pytest.mark.parametrize(
    "other",
    [
        _cache(name="x", profile="another-profile"),
        _cache(name="x", scope="Namespace"),
        _cache(name="x", mode="Dedicated", owner_uid="service-uid"),
    ],
)
def test_shared_selection_ignores_caches_for_another_profile_scope_or_mode(other):
    assert select_profile_cache(_service(), [other]) is None


def test_empty_scope_counts_as_namespace():
    cache = _cache(scope="")
    assert select_profile_cache(_service(scope="Namespace"), [cache]) is cache


@pytest.mark.parametrize("mode", ["Dedicated", "Never"])
def test_dedicated_selection_takes_only_the_cache_the_service_owns(mode):
    mine = _cache(name="mine", mode="Dedicated", owner_uid="service-uid", status="Failed")
    others = [_cache(name="a-shared", status="Ready"), _cache(name="b", mode="Dedicated", owner_uid="other")]
    assert select_profile_cache(_service(mode), [*others, mine]) is mine


def test_no_selection_before_the_profile_is_resolved():
    service = _service()
    service["status"].pop("resolvedProfile")
    assert select_profile_cache(service, [_cache()]) is None


def _adapter_service(adapters_reason: str = "ParentLacksAdapterDisk", cache_ready: str = "True") -> dict:
    """A LoRA AIMService as aim-engine reports it: profile cache state, and whether its adapters can be staged."""
    service = _service()
    service["status"]["conditions"] = [
        {"type": "ProfileCacheReady", "status": cache_ready, "reason": "ProfileCacheReady"},
        {"type": "AdaptersReady", "status": "False", "reason": adapters_reason},
    ]
    return service


def test_adapters_without_an_adapter_disk_end_the_wait_after_two_minutes():
    service = _adapter_service()
    blocker, since = adapter_disk_blocker(service, None, _at(0))
    assert (blocker, since) == ("", _at(0))
    assert adapter_disk_blocker(service, since, _at(1.9))[0] == ""
    blocker, _ = adapter_disk_blocker(service, since, _at(2))
    assert "no adapter disk for 2 min (ParentLacksAdapterDisk)" in blocker


@pytest.mark.parametrize("reason", ["AdapterSubtreeProvisioning", "AdaptersStaging"])
def test_adapters_being_staged_never_end_the_wait(reason):
    """A healthy LoRA AIM passes through these on its way to Running; they are progress, not a block."""
    assert adapter_disk_blocker(_adapter_service(reason), _at(0), _at(30)) == ("", None)


@pytest.mark.parametrize("cache_ready", ["False", "Unknown"])
def test_missing_adapter_disk_is_not_judged_while_the_model_is_still_downloading(cache_ready):
    assert adapter_disk_blocker(_adapter_service(cache_ready=cache_ready), _at(0), _at(30)) == ("", None)


def test_missing_adapter_disk_that_clears_restarts_the_grace_period():
    since = adapter_disk_blocker(_adapter_service(), None, _at(0))[1]
    assert adapter_disk_blocker(_adapter_service("AdaptersStaging"), since, _at(1)) == ("", None)
    assert adapter_disk_blocker(_adapter_service(), None, _at(3)) == ("", _at(3))


def test_service_whose_status_trails_its_spec_is_not_judged_for_its_adapters():
    service = _adapter_service()
    service["metadata"]["generation"] = 2
    service["status"]["observedGeneration"] = 1
    assert adapter_disk_blocker(service, _at(0), _at(30)) == ("", None)


def test_keyword_fails_fast_on_adapters_without_an_adapter_disk(cluster):
    """The model is cached, so the download check has nothing to say; the adapter check ends the wait."""
    cluster["aimservices.aim.eai.amd.com"] = _adapter_service()
    ready = _cache(("model", "Ready"), status="Ready")
    cluster["aimprofilecaches.aim.eai.amd.com"] = {"items": [ready]}
    cluster["aimartifacts.aim.eai.amd.com"] = {"items": _live(ready)}
    aim_model_download_should_not_be_stuck(AIM, "ns")
    _check_until(cluster, 1)
    with pytest.raises(AssertionError, match="no adapter disk for 2 min"):
        _check_until(cluster, 2)


def test_keyword_restarts_the_adapter_grace_period_after_an_unreadable_service(cluster):
    cluster["aimservices.aim.eai.amd.com"] = _adapter_service()
    service = cluster["aimservices.aim.eai.amd.com"]
    aim_model_download_should_not_be_stuck(AIM, "ns")
    cluster["aimservices.aim.eai.amd.com"] = None
    cluster["minute"] = 1
    aim_model_download_should_not_be_stuck(AIM, "ns")
    cluster["aimservices.aim.eai.amd.com"] = service
    _check_until(cluster, 3)
    with pytest.raises(AssertionError, match="no adapter disk for 2 min"):
        _check_until(cluster, 4)


def _check_until(cluster: dict, minute: float) -> None:
    """Run the check once a minute up to ``minute``, as a wait polling the AIM does."""
    while cluster["minute"] < minute:
        cluster["minute"] = min(cluster["minute"] + 1, minute)
        aim_model_download_should_not_be_stuck(AIM, "ns")


@pytest.fixture()
def cluster(monkeypatch):
    """Stub kubectl and the clocks so the keyword reads the resources a test declares."""
    failed = _cache(("model", "Failed"), status="Failed")
    state: dict = {
        "aimservices.aim.eai.amd.com": _service(),
        "aimprofilecaches.aim.eai.amd.com": {"items": [failed]},
        "aimartifacts.aim.eai.amd.com": {"items": _live(failed)},
        "reads": [],
        "minute": 0.0,
    }

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return _at(state["minute"])

    def fake_json(args, action):
        state["reads"].append(args[1])
        return state[args[1]]

    monkeypatch.setattr("AIMPodInspector._try_kubectl_json", fake_json)
    monkeypatch.setattr("AIMPodInspector.datetime", Clock)
    monkeypatch.setattr("AIMPodInspector.time.monotonic", lambda: state["minute"] * 60)
    monkeypatch.setattr(AIMPodInspector, "_last_download_check", {})
    monkeypatch.setattr(AIMPodInspector, "_download_watches", {})
    monkeypatch.setattr(AIMPodInspector, "_adapter_disk_missing_since", {})
    return state


def test_keyword_fails_on_a_first_download_that_fails_before_any_cache_ref(cluster):
    """The operator records the cache on the AIMService only once it is Ready; a failing first
    download has none, and the check must still find the cache and end the wait."""
    assert "cache" not in cluster["aimservices.aim.eai.amd.com"]["status"]
    aim_model_download_should_not_be_stuck(AIM, "ns")
    _check_until(cluster, 4)
    with pytest.raises(AssertionError, match="model artifact model .* has been Failed for 5 min"):
        _check_until(cluster, 5)


def test_keyword_reads_only_the_aims_service_and_the_namespace_caches(cluster):
    aim_model_download_should_not_be_stuck(AIM, "ns")
    assert cluster["reads"] == [
        "aimservices.aim.eai.amd.com",
        "aimprofilecaches.aim.eai.amd.com",
        "aimartifacts.aim.eai.amd.com",
    ]


def test_keyword_reads_the_cluster_again_only_once_the_interval_has_passed(cluster):
    aim_model_download_should_not_be_stuck(AIM, "ns")
    reads = len(cluster["reads"])
    cluster["minute"] = 0.5
    aim_model_download_should_not_be_stuck(AIM, "ns")
    assert len(cluster["reads"]) == reads
    cluster["minute"] = 1
    aim_model_download_should_not_be_stuck(AIM, "ns")
    assert len(cluster["reads"]) > reads


@pytest.mark.parametrize(
    "missing", ["aimservices.aim.eai.amd.com", "aimprofilecaches.aim.eai.amd.com", "aimartifacts.aim.eai.amd.com"]
)
def test_unreadable_poll_restarts_the_grace_period(cluster, missing):
    """Failed at 0, unreadable from 1 to 5, Failed at 6: it may have recovered and failed again
    in between, so the new failure gets its full grace period."""
    aim_model_download_should_not_be_stuck(AIM, "ns")
    readable = cluster[missing]
    cluster[missing] = None
    for minute in range(1, 6):
        cluster["minute"] = minute
        aim_model_download_should_not_be_stuck(AIM, "ns")
    cluster[missing] = readable
    _check_until(cluster, 10)
    with pytest.raises(AssertionError, match="has been Failed for 5 min"):
        _check_until(cluster, 11)


def test_a_cache_that_disappears_does_not_lend_its_time_to_a_new_one(cluster):
    """Failed at 0, gone at 1, recreated and Failed at 6: the new attempt gets its full grace period."""
    caches = cluster["aimprofilecaches.aim.eai.amd.com"]
    aim_model_download_should_not_be_stuck(AIM, "ns")
    cluster["aimprofilecaches.aim.eai.amd.com"] = {"items": []}
    cluster["minute"] = 1
    aim_model_download_should_not_be_stuck(AIM, "ns")
    cluster["aimprofilecaches.aim.eai.amd.com"] = caches
    cluster["minute"] = 5
    _check_until(cluster, 10)
    with pytest.raises(AssertionError, match="has been Failed for 5 min"):
        _check_until(cluster, 11)


def test_a_later_wait_does_not_inherit_a_failure_from_an_earlier_one(cluster):
    """Failed at 0; the cache recovers and the AIM reaches Running before the next check, so that
    wait ends unseen. A later wait for the same AIM reads Failed at 180: a new attempt, with its
    own grace period."""
    aim_model_download_should_not_be_stuck(AIM, "ns")
    cluster["minute"] = 179
    _check_until(cluster, 184)
    with pytest.raises(AssertionError, match="has been Failed for 5 min"):
        _check_until(cluster, 185)


def test_checks_a_few_minutes_apart_still_watch_the_same_failure(cluster):
    for minute in (0, 2.5):
        cluster["minute"] = minute
        aim_model_download_should_not_be_stuck(AIM, "ns")
    cluster["minute"] = 5
    with pytest.raises(AssertionError, match="has been Failed for 5 min"):
        aim_model_download_should_not_be_stuck(AIM, "ns")


@pytest.mark.parametrize(
    "missing", ["aimservices.aim.eai.amd.com", "aimprofilecaches.aim.eai.amd.com", "aimartifacts.aim.eai.amd.com"]
)
def test_keyword_skips_when_the_cluster_cannot_be_read(cluster, missing):
    cluster[missing] = None
    for minute in (0, 5):
        cluster["minute"] = minute
        aim_model_download_should_not_be_stuck(AIM, "ns")


def test_aim_wait_runs_the_download_check():
    """Every AIM Running-wait, the catalog's included, goes through the shared keyword."""
    text = (SPECS_DIR / "resources" / "aiwb_aims.resource").read_text()
    block = re.search(r"^Wait for AIM workload to reach state\n(.*?)(?=^\S)", text, re.M | re.S)
    assert block and "AIM Model Download Should Not Be Stuck    ${aim_name}    ${aim_ns}" in block.group(1)
