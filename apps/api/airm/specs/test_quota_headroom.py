# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Tests for lowering and restoring the donor project's quota."""

from __future__ import annotations

import importlib.util
import json
import pathlib
import sys

import pytest

_LIB = pathlib.Path(__file__).resolve().parent / "libraries" / "QuotaHeadroom.py"
_SPEC = importlib.util.spec_from_file_location("QuotaHeadroom", _LIB)
assert _SPEC is not None and _SPEC.loader is not None
lib = importlib.util.module_from_spec(_SPEC)
sys.modules.setdefault("QuotaHeadroom", lib)
_SPEC.loader.exec_module(lib)

GIB = 1024**3


def _quota(cpu, mem, gpu):
    return {"cpuMilliCores": cpu, "memoryBytes": mem, "ephemeralStorageBytes": 0, "gpuCount": gpu}


def _cluster(avail, alloc):
    return {"id": "c", "availableResources": avail, "allocatedResources": alloc}


FULL = _cluster(_quota(50000, 200 * GIB, 4), _quota(50000, 200 * GIB, 4))
NEED = {"cpuMilliCores": 25000, "memoryBytes": 100 * GIB, "gpuCount": 2}
DONOR = {"id": "p", "name": "demo", "clusterId": "c", "description": "d", "quota": _quota(50000, 200 * GIB, 4)}


def test_lowers_every_short_dimension_by_the_shortfall():
    assert lib.plan_donor_quota(FULL, DONOR["quota"], NEED) == _quota(25000, 100 * GIB, 2)


def test_no_change_when_cluster_already_has_headroom():
    roomy = _cluster(_quota(50000, 200 * GIB, 4), _quota(0, 0, 0))
    assert lib.plan_donor_quota(roomy, DONOR["quota"], NEED) is None


def test_never_lowers_below_zero():
    small = _quota(1000, GIB, 1)
    assert lib.plan_donor_quota(FULL, small, NEED) == _quota(0, 0, 0)


class _Store:
    """In-memory donor project; ``interfere`` runs right after a chosen write, modelling a concurrent
    run whose stale write lands on top of it."""

    def __init__(self, project, interfere=None):
        self.project = dict(project)
        self.writes = []
        self.interfere = interfere or {}

    def get(self, _pid):
        return dict(self.project)

    def update(self, _pid, data):
        self.project = {**self.project, "description": data["description"], "quota": data["quota"]}
        self.writes.append(data)
        hook = self.interfere.pop(len(self.writes), None)
        if hook:
            hook(self)


def _free(store, run_id, now=1_000_000.0, cluster=FULL, needed=NEED):
    return lib.free_headroom(
        [store.get("p")],
        [cluster],
        "demo",
        needed,
        store.update,
        store.get,
        run_id,
        now,
        sleep=lambda _s: None,
        get_cluster=lambda _cid: cluster,
    )


def _restore(store, run_id):
    return lib.restore_headroom([store.get("p")], "demo", store.update, run_id, store.get, sleep=lambda _s: None)


def _consumed(donor_quota, used):
    """Cluster where the donor's remaining quota plus other runs' projects fill all capacity."""
    alloc = {d: donor_quota[d] + used[d] for d in lib.DIMENSIONS}
    return _cluster(_quota(50000, 200 * GIB, 4), alloc)


def _users(store):
    return lib.parse_marker(store.project["description"])[1]["users"]


def test_first_run_registers_and_records_original_on_the_project():
    store = _Store(DONOR)
    assert _free(store, "run-a")
    assert store.writes[0]["quota"]["gpuCount"] == 2
    assert lib.parse_marker(store.project["description"])[1]["original"] == DONOR["quota"]


def test_restore_puts_back_original_and_strips_marker():
    store = _Store(DONOR)
    _free(store, "run-a")
    assert _restore(store, "run-a") is True
    assert store.project["quota"] == DONOR["quota"] and store.project["description"] == "d"


def test_second_run_joins_and_the_first_finisher_does_not_restore():
    store = _Store(DONOR)
    _free(store, "run-a")
    assert _free(store, "run-b")
    assert _users(store) == ["run-a", "run-b"]
    lowered = store.project["quota"]
    assert _restore(store, "run-a") is False
    assert store.project["quota"] == lowered and _users(store) == ["run-b"]
    assert _restore(store, "run-b") is True
    assert store.project["quota"] == DONOR["quota"]


def test_registration_clobbered_by_a_concurrent_run_is_retried_and_merged():
    store = _Store(DONOR)
    _free(store, "run-a")

    def run_c_stale_write_lands(st):
        st.project = {
            **st.project,
            "description": st.project["description"].replace("users=run-a,run-b", "users=run-a,run-c"),
        }

    store.interfere = {len(store.writes) + 1: run_c_stale_write_lands}
    assert _free(store, "run-b", cluster=_consumed(store.project["quota"], _quota(0, 0, 0)))
    assert set(_users(store)) == {"run-a", "run-b", "run-c"}


def test_registration_that_never_lands_fails_setup_instead_of_continuing_unregistered():
    store = _Store(DONOR)
    _free(store, "run-a")

    def drop_run_b(data):
        pass

    real_update = store.update

    def lossy_update(pid, data):
        real_update(pid, {**data, "description": store.project["description"], "quota": store.project["quota"]})

    with pytest.raises(AssertionError, match="register"):
        lib.free_headroom(
            [store.get("p")], [FULL], "demo", NEED, lossy_update, store.get, "run-b", 1_000_000.0, sleep=lambda _s: None
        )


def test_teardown_clobbered_by_a_concurrent_departure_is_retried_and_ends_restored():
    store = _Store(DONOR)
    _free(store, "run-a")
    _free(store, "run-b")

    def run_b_stale_departure_lands(st):
        clean, marker = lib.parse_marker(st.project["description"])
        st.project = {**st.project, "description": clean + lib._marker(["run-a"], marker["ts"], marker["original"])}

    store.interfere = {len(store.writes) + 1: run_b_stale_departure_lands}
    assert _restore(store, "run-a") is True
    assert store.project["quota"] == DONOR["quota"]
    assert lib.parse_marker(store.project["description"])[1] is None


def test_stale_marker_from_a_crashed_run_is_taken_over_with_its_original_quota():
    store = _Store(DONOR)
    _free(store, "run-a", now=1_000_000.0)
    assert _free(store, "run-b", now=1_000_000.0 + lib.LEASE_SECONDS + 1)
    marker = lib.parse_marker(store.project["description"])[1]
    assert marker["users"] == ["run-b"] and marker["original"] == DONOR["quota"]


def test_restore_without_marker_or_donor_is_a_noop():
    store = _Store(DONOR)
    assert _restore(store, "run-a") is False
    assert lib.restore_headroom([], "demo", lambda p, d: 1 / 0, "run-a", store.get) is False


def test_three_replica_scaling_needs_the_donor_down_to_one_gpu():
    need = {"cpuMilliCores": 25000, "memoryBytes": 100 * GIB, "gpuCount": 3}
    assert lib.plan_donor_quota(FULL, DONOR["quota"], need)["gpuCount"] == 1


def test_joiner_lowers_the_donor_further_when_the_first_runs_projects_consumed_the_headroom():
    store = _Store(DONOR)
    _free(store, "run-a")
    after_a = store.project["quota"]
    used = _quota(25000, 100 * GIB, 2)
    assert _free(store, "run-b", cluster=_consumed(after_a, used))
    assert store.project["quota"]["gpuCount"] == 0
    assert set(_users(store)) == {"run-a", "run-b"}


def test_joiner_fails_setup_when_the_donor_cannot_cover_its_headroom():
    store = _Store(DONOR)
    _free(store, "run-a")
    after_a = store.project["quota"]
    used = _quota(25000, 100 * GIB, 2)
    greedy = {**NEED, "gpuCount": 3}
    with pytest.raises(AssertionError, match="cannot free more quota"):
        _free(store, "run-b", cluster=_consumed(after_a, used), needed=greedy)
    assert "run-b" not in _users(store)


def test_missing_configured_donor_fails_setup():
    store = _Store(DONOR)
    with pytest.raises(AssertionError, match="does not exist"):
        lib.free_headroom([store.get("p")], [FULL], "typo", NEED, store.update, store.get, "run-a", 1e6)


def test_stale_marker_is_cleared_and_original_restored_when_no_lowering_is_needed():
    store = _Store(DONOR)
    _free(store, "run-a", now=1_000_000.0)
    roomy = _cluster(_quota(50000, 200 * GIB, 4), _quota(0, 0, 0))
    assert _free(store, "run-b", now=1_000_000.0 + lib.LEASE_SECONDS + 1, cluster=roomy) is False
    assert store.project["quota"] == DONOR["quota"]
    assert lib.parse_marker(store.project["description"])[1] is None


def test_evidence_reports_restored_only_when_original_quota_is_back_without_a_marker():
    store = _Store(DONOR)
    _free(store, "run-a")
    _restore(store, "run-a")
    evidence = lib.restoration_evidence("demo", DONOR["quota"], store.get("p"))
    assert evidence["restored"] is True and evidence["quota"] == DONOR["quota"]


def test_evidence_flags_a_donor_left_lowered_by_a_marker():
    store = _Store(DONOR)
    _free(store, "run-a")
    evidence = lib.restoration_evidence("demo", DONOR["quota"], store.get("p"))
    assert evidence["restored"] is False and "marker" in evidence["detail"]


def test_evidence_flags_a_quota_that_differs_from_the_original_even_without_a_marker():
    drifted = {**DONOR, "quota": _quota(1, 1, 0)}
    evidence = lib.restoration_evidence("demo", DONOR["quota"], drifted)
    assert evidence["restored"] is False and "differs" in evidence["detail"]


def test_evidence_distinguishes_an_unreadable_donor_from_a_missing_baseline():
    unreadable = lib.restoration_evidence("demo", DONOR["quota"], None)
    no_baseline = lib.restoration_evidence("demo", None, DONOR)
    assert unreadable["restored"] is False and "read back" in unreadable["detail"]
    assert no_baseline["restored"] is False and "baseline" in no_baseline["detail"]


def test_evidence_always_reports_original_and_lowered_quotas():
    lowered = _quota(1, 1, 0)
    for fresh in (None, DONOR, {**DONOR, "description": "d" + lib._marker(["r"], 1, DONOR["quota"])}):
        evidence = lib.restoration_evidence("demo", DONOR["quota"], fresh, lowered)
        assert evidence["original"] == DONOR["quota"] and evidence["lowered"] == lowered


def test_raise_headroom_lowers_an_already_lowered_donor_further():
    store = _Store(DONOR)
    _free(store, "run-a", needed={"gpuCount": 1})
    first = store.project["quota"]["gpuCount"]
    donor = store.get("p")
    live = lambda _cid: _consumed(store.project["quota"], _quota(0, 0, 0))  # noqa: E731
    lib.raise_headroom(donor, {"gpuCount": 3}, store.get, store.update, live, sleep=lambda _s: None)
    assert store.project["quota"]["gpuCount"] < first
    assert lib.parse_marker(store.project["description"])[1]["users"] == ["run-a"]


def test_raise_headroom_rejects_an_exhausted_donor():
    donor = {**DONOR, "quota": _quota(0, 0, 2)}
    store = _Store(donor)
    stuck = _cluster(_quota(50000, 200 * GIB, 4), _quota(50000, 200 * GIB, 4 - 2 + 2))
    with pytest.raises(AssertionError, match="cannot free more quota"):
        lib.raise_headroom(
            store.get("p"), {"gpuCount": 3}, store.get, store.update, lambda _cid: stuck, sleep=lambda _s: None
        )


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class _FakeBuiltIn:
    """Robot interface stand-in: serves the donor and can fail chosen keywords."""

    def __init__(self, tmp_path, donor, fail=()):
        self.tmp_path, self.donor, self.fail = tmp_path, donor, set(fail)

    def run_keyword(self, name, *args):
        if name in self.fail:
            raise RuntimeError(f"{name} failed")
        if name == "Get projects":
            return _FakeResponse({"data": [self.donor]})
        if name == "Get project":
            return _FakeResponse(self.donor)
        if name == "Update project":
            return None
        raise AssertionError(name)

    def get_variable_value(self, name):
        return str(self.tmp_path) if name == "${OUTPUT DIR}" else None


def _wire(monkeypatch, tmp_path, donor, fail=()):
    fake = _FakeBuiltIn(tmp_path, donor, fail)
    monkeypatch.setattr(lib, "_builtin", lambda: fake)
    monkeypatch.setattr(lib, "_baseline", DONOR["quota"])
    monkeypatch.setattr(lib, "_lowered", _quota(1, 1, 0))
    monkeypatch.setattr(lib, "_RUN_ID", "run-a")
    return fake


def _artifact(tmp_path):
    return json.loads((tmp_path / "quota-headroom.json").read_text())


def test_restore_writes_the_artifact_with_both_quotas_when_restored(monkeypatch, tmp_path):
    _wire(monkeypatch, tmp_path, DONOR)
    lib.restore_quota_headroom_after_run("demo")
    evidence = _artifact(tmp_path)
    assert evidence["restored"] is True
    assert evidence["original"] == DONOR["quota"] and evidence["lowered"] == _quota(1, 1, 0)


def test_failed_restore_still_writes_the_artifact_then_reraises_the_original(monkeypatch, tmp_path):
    lowered = {**DONOR, "description": "d" + lib._marker(["run-a"], 1, DONOR["quota"]), "quota": _quota(1, 1, 0)}
    _wire(monkeypatch, tmp_path, lowered, fail={"Update project"})
    with pytest.raises(RuntimeError, match="Update project failed"):
        lib.restore_quota_headroom_after_run("demo")
    evidence = _artifact(tmp_path)
    assert evidence["restored"] is False and "Update project failed" in evidence["failure"]
    assert evidence["original"] == DONOR["quota"] and evidence["lowered"] == _quota(1, 1, 0)


def test_failed_discovery_and_readback_still_write_the_artifact(monkeypatch, tmp_path):
    _wire(monkeypatch, tmp_path, DONOR, fail={"Get projects", "Get project"})
    with pytest.raises(RuntimeError, match="Get projects failed"):
        lib.restore_quota_headroom_after_run("demo")
    evidence = _artifact(tmp_path)
    assert evidence["restored"] is False and "read back" in evidence["detail"]
    assert evidence["original"] == DONOR["quota"] and evidence["lowered"] == _quota(1, 1, 0)


def test_record_evidence_does_not_restore_the_donor(monkeypatch, tmp_path):
    lowered = {**DONOR, "description": "d" + lib._marker(["run-a"], 1, DONOR["quota"]), "quota": _quota(1, 1, 0)}
    fake = _wire(monkeypatch, tmp_path, lowered)
    lib.record_quota_headroom_evidence("demo")
    evidence = _artifact(tmp_path)
    assert evidence["restored"] is False and "marker" in evidence["detail"]
    assert fake.donor is lowered


class _ClusterBuiltIn:
    """Serves one donor and a cluster whose free capacity follows the donor's quota."""

    def __init__(self, donor, reserved_gpus):
        self.store = _Store(donor)
        self.reserved = reserved_gpus
        self.calls: list[str] = []
        self.refuse = False
        self.refused_donors: list[str | None] = []

    def _cluster(self):
        quota = self.store.project["quota"]
        return _cluster(_quota(50000, 200 * GIB, 4), _quota(50000, 200 * GIB, quota["gpuCount"] + self.reserved))

    def run_keyword(self, name, *args):
        self.calls.append(name)
        if name == "Get projects":
            return _FakeResponse({"data": [self.store.get("p")]})
        if name == "Get project":
            return _FakeResponse(self.store.get("p"))
        if name == "Get clusters":
            return _FakeResponse({"data": [self._cluster()]})
        if name == "Get cluster":
            return _FakeResponse(self._cluster())
        if name == "Update project":
            self.store.update(args[0], args[1])
            return None
        if name == "A donor is refused when the run keeps its projects":
            self.refused_donors.append(args[0] if args else None)
            if self.refuse:
                raise AssertionError("Keeping projects and borrowing a donor's quota cannot be combined")
            return None
        raise AssertionError(name)

    def log(self, *_args):
        return None


def test_forced_call_asks_for_more_even_when_a_smaller_need_was_already_met(monkeypatch):
    fake = _ClusterBuiltIn(DONOR, reserved_gpus=0)
    monkeypatch.setattr(lib, "_builtin", lambda: fake)
    monkeypatch.setattr(lib, "_needed", None)
    monkeypatch.setattr(lib, "_owns", False)
    monkeypatch.setattr(lib, "_baseline", None)
    monkeypatch.setattr(lib, "_lowered", None)
    monkeypatch.setattr(lib.time, "sleep", lambda _s: None)
    lib.free_quota_headroom_for_run("demo", 0, 0, 0, 2)
    assert fake.store.project["quota"]["gpuCount"] == 2
    fake.reserved = 2
    lib.free_quota_headroom_for_run("demo", 0, 0, 0, 1)
    assert fake.store.project["quota"]["gpuCount"] == 2
    lib.free_quota_headroom_for_run("demo", 0, 0, 0, 1, force=True)
    assert fake.store.project["quota"]["gpuCount"] == 1


def test_the_donor_is_lowered_only_after_the_kept_projects_refusal_is_checked(monkeypatch):
    fake = _ClusterBuiltIn(DONOR, reserved_gpus=0)
    monkeypatch.setattr(lib, "_builtin", lambda: fake)
    monkeypatch.setattr(lib, "_needed", None)
    monkeypatch.setattr(lib, "_owns", False)
    monkeypatch.setattr(lib, "_baseline", None)
    monkeypatch.setattr(lib, "_lowered", None)
    monkeypatch.setattr(lib.time, "sleep", lambda _s: None)
    lib.free_quota_headroom_for_run("demo", 0, 0, 0, 2, force=True)
    guard = "A donor is refused when the run keeps its projects"
    assert "Update project" in fake.calls, "the donor was never lowered, so this checks nothing"
    assert fake.calls[0] == guard, f"the donor was read or changed before the refusal: {fake.calls}"
    # The donor this call lowers, not the run's configured one, which may be empty.
    assert fake.refused_donors == ["demo"], fake.refused_donors


@pytest.mark.parametrize("force", [False, True])
def test_a_refused_donor_is_never_read_or_changed(monkeypatch, force):
    fake = _ClusterBuiltIn(DONOR, reserved_gpus=0)
    fake.refuse = True
    monkeypatch.setattr(lib, "_builtin", lambda: fake)
    monkeypatch.setattr(lib, "_needed", None)
    monkeypatch.setattr(lib, "_owns", False)
    monkeypatch.setattr(lib, "_baseline", None)
    monkeypatch.setattr(lib, "_lowered", None)
    if not force:
        # A smaller need already met: an unforced call returns early unless the refusal comes first.
        monkeypatch.setattr(lib, "_needed", {d: 10**12 for d in lib.DIMENSIONS})
    quota_before = dict(fake.store.project["quota"])
    with pytest.raises(AssertionError, match="cannot be combined"):
        lib.free_quota_headroom_for_run("demo", 0, 0, 0, 2, force=force)
    assert fake.calls == ["A donor is refused when the run keeps its projects"], fake.calls
    assert fake.store.project["quota"] == quota_before


def test_unwritable_artifact_does_not_hide_the_restoration_failure(monkeypatch, tmp_path):
    lowered = {**DONOR, "description": "d" + lib._marker(["run-a"], 1, DONOR["quota"]), "quota": _quota(1, 1, 0)}
    fake = _wire(monkeypatch, tmp_path, lowered, fail={"Update project"})
    fake.log = lambda *_a: None
    monkeypatch.setattr(lib.pathlib.Path, "write_text", lambda *_a, **_k: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(RuntimeError, match="Update project failed"):
        lib.restore_quota_headroom_after_run("demo")


def test_failed_expansion_still_records_the_quota_it_changed(monkeypatch):
    fake = _ClusterBuiltIn(DONOR, reserved_gpus=0)
    monkeypatch.setattr(lib, "_builtin", lambda: fake)
    for name, value in (("_needed", None), ("_owns", False), ("_baseline", None), ("_lowered", None)):
        monkeypatch.setattr(lib, name, value)
    monkeypatch.setattr(lib.time, "sleep", lambda _s: None)
    lib.free_quota_headroom_for_run("demo", 0, 0, 0, 2)
    assert lib._lowered["gpuCount"] == 2
    fake.reserved = 2
    with pytest.raises(AssertionError, match="cannot free more quota"):
        lib.free_quota_headroom_for_run("demo", 0, 0, 0, 5)
    assert lib._lowered["gpuCount"] == fake.store.project["quota"]["gpuCount"] == 0
    assert lib._needed["gpuCount"] == 2


def test_failed_expansion_marks_the_snapshot_unknown_when_readback_fails(monkeypatch):
    fake = _ClusterBuiltIn(DONOR, reserved_gpus=0)
    monkeypatch.setattr(lib, "_builtin", lambda: fake)
    for name, value in (("_needed", None), ("_owns", False), ("_baseline", None), ("_lowered", None)):
        monkeypatch.setattr(lib, name, value)
    monkeypatch.setattr(lib.time, "sleep", lambda _s: None)
    lib.free_quota_headroom_for_run("demo", 0, 0, 0, 2)
    fake.reserved = 2
    real = fake.run_keyword
    state = {"after_update": False}

    def flaky(name, *args):
        if name == "Update project":
            state["after_update"] = True
        if name == "Get project" and state["after_update"] and fake.store.project["quota"]["gpuCount"] == 0:
            raise RuntimeError("read-back failed")
        return real(name, *args)

    fake.run_keyword = flaky
    with pytest.raises((AssertionError, RuntimeError)):
        lib.free_quota_headroom_for_run("demo", 0, 0, 0, 5)
    assert lib._lowered is None
