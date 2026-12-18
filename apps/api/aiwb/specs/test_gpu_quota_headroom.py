# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Tests for getting a project GPU quota once the cluster can grant it.

The waiting is exercised through Robot itself, against a fake AIRM, because the retry lives in
Robot's own Wait Until Keyword Succeeds and only a real run shows what it retries.
"""

import re
import sys
from pathlib import Path
from typing import Any

import pytest
import robot
from robot.errors import ExecutionFailed
from robot.libraries.BuiltIn import BuiltIn

SPECS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SPECS_DIR / "libraries"))

import GpuQuotaHeadroom  # noqa: E402
import robot_guards  # noqa: E402

AIMS_RESOURCE = SPECS_DIR / "resources" / "aiwb_aims.resource"
MODELS_RESOURCE = SPECS_DIR / "resources" / "aiwb_models.resource"
HEADROOM_RESOURCE = SPECS_DIR / "resources" / "gpu_quota_headroom.resource"

FAKE_AIRM = '''
class _Response:
    def __init__(self, body):
        self._body = body

    def json(self):
        return self._body


class FakeAirm:
    """A 7-GPU cluster whose other projects hold all GPUs for the first held_checks reads, then 5."""

    ROBOT_LIBRARY_SCOPE = "GLOBAL"

    def __init__(self, held_checks=0, refused_sets=0, quota_status="Ready", pending_after_set=False, failing_clears=False):
        self.failing_clears = str(failing_clears) == "True"
        self.held_checks = int(held_checks)
        self.quota_status = quota_status
        self.pending_after_set = str(pending_after_set) == "True"
        self.refused_sets = int(refused_sets)
        self.checks = 0
        self.sets = 0
        self.description = "scenario project"
        self.descriptions = []

    def get_project(self, project_id, expected_status=None):
        quota = {"cpuMilliCores": 1, "memoryBytes": 1, "ephemeralStorageBytes": 1, "gpuCount": 0}
        return _Response({"clusterId": "c1", "description": self.description, "quota": {**quota, "status": self.quota_status}})

    def update_project(self, project_id, project_data, expected_status=None):
        if self.failing_clears and "lane-gpu-queue" not in project_data["description"]:
            raise AssertionError("PUT returned 503")
        self.description = project_data["description"]
        self.descriptions.append(self.description)

    def get_cluster(self, cluster_id, expected_status=None):
        self.checks += 1
        allocated = 7 if self.checks <= self.held_checks else 5
        return _Response({"availableResources": {"gpuCount": 7}, "allocatedResources": {"gpuCount": allocated}})

    def project_quota_is_set_to(self, gpu_count, cpu_milli_cores, memory_bytes):
        self.sets += 1
        if self.sets <= self.refused_sets:
            raise AssertionError("Quota exceeds available cluster resources: GPU")
        if self.pending_after_set:
            self.quota_status = "Pending"

    def queue_marks_written_should_be_at_least(self, count):
        marks = [d for d in self.descriptions if "lane-gpu-queue" in d]
        assert len(marks) >= int(count), self.descriptions

    def no_description_should_have_been_written(self):
        assert self.descriptions == [], self.descriptions

    def the_project_should_have_left_the_queue(self):
        assert "lane-gpu-queue" not in self.description and self.description == "scenario project", self.description

    def attempts_should_be(self, checks, sets):
        assert (self.checks, self.sets) == (int(checks), int(sets)), (self.checks, self.sets)

    def checks_should_be_at_least(self, checks):
        assert self.checks >= int(checks), self.checks
'''

SUITE = """*** Settings ***
Resource    {resource}
Library     FakeAirm    held_checks={held}    refused_sets={refused}

*** Variables ***
${{TEST_PROJECT_ID}}    p1
${{GPU_QUOTA_HEADROOM_WAIT}}    {wait}
${{GPU_QUOTA_HEADROOM_POLL}}    0.05 sec

*** Test Cases ***
Acquire
{body}
"""

ACQUIRE = "The project is given GPU quota once the cluster can grant it    2    1000    1000"


def _run(tmp_path: Path, body: str, held: int = 0, refused: int = 0, wait: str = "5 sec") -> None:
    (tmp_path / "FakeAirm.py").write_text(FAKE_AIRM)
    suite = tmp_path / "acquire.robot"
    suite.write_text(SUITE.format(resource=HEADROOM_RESOURCE, held=held, refused=refused, wait=wait, body=body))
    console = tmp_path / "console.txt"
    with console.open("w") as stdout:
        rc = robot.run(
            str(suite),
            pythonpath=[str(tmp_path), str(SPECS_DIR / "libraries")],
            output=None,
            report=None,
            log=None,
            stdout=stdout,
        )
    assert rc == 0, console.read_text()


@pytest.fixture(autouse=True)
def _fresh_budget(monkeypatch):
    monkeypatch.setattr(GpuQuotaHeadroom, "_spent_seconds", 0.0)
    monkeypatch.setattr(GpuQuotaHeadroom, "_wait_started", None)
    monkeypatch.setattr(GpuQuotaHeadroom, "_queued_since", None)
    monkeypatch.setattr(GpuQuotaHeadroom, "_lane_state", None)
    monkeypatch.setattr(GpuQuotaHeadroom, "_lane_changed_at", 0.0)
    monkeypatch.setattr(GpuQuotaHeadroom, "_claim_baselines", {})
    monkeypatch.setattr(GpuQuotaHeadroom, "_suite_deployments", {})


def test_waits_until_peers_hand_their_gpus_back(tmp_path):
    _run(tmp_path, f"    {ACQUIRE}\n    Attempts should be    3    1", held=2)


def test_retries_a_request_refused_after_a_peer_took_the_same_gpus(tmp_path):
    _run(tmp_path, f"    {ACQUIRE}\n    Attempts should be    2    2", refused=1)


def test_gives_up_at_the_wait_limit_naming_the_shortfall(tmp_path):
    body = (
        f"    ${{error}}=    Run Keyword And Expect Error    *    {ACQUIRE}\n"
        "    Should Contain    ${error}    needs 2\n"
        "    Checks should be at least    2"
    )
    _run(tmp_path, body, held=10**6, wait="0.5 sec")


def test_spent_run_budget_still_makes_one_attempt(tmp_path, monkeypatch):
    monkeypatch.setattr(GpuQuotaHeadroom, "_spent_seconds", float(GpuQuotaHeadroom.RUN_BUDGET_SECONDS))
    body = f"    Run Keyword And Expect Error    *needs 2*    {ACQUIRE}\n    Attempts should be    1    0"
    _run(tmp_path, body, held=10**6, wait="5 sec")


def test_wait_limit_is_cut_to_what_is_left_of_the_run_budget(monkeypatch):
    monkeypatch.setattr(GpuQuotaHeadroom, "_spent_seconds", GpuQuotaHeadroom.RUN_BUDGET_SECONDS - 60.0)
    assert GpuQuotaHeadroom.start_gpu_quota_wait("15 min") == "60 seconds"


def test_each_wait_is_charged_to_the_run_budget(monkeypatch):
    clock = iter([100.0, 400.0])
    monkeypatch.setattr(GpuQuotaHeadroom.time, "monotonic", lambda: next(clock))
    GpuQuotaHeadroom.start_gpu_quota_wait("15 min")
    GpuQuotaHeadroom.end_gpu_quota_wait()
    assert GpuQuotaHeadroom._spent_seconds == 300.0


def _cluster(available: int, allocated: int) -> dict:
    return {"availableResources": {"gpuCount": available}, "allocatedResources": {"gpuCount": allocated}}


def test_free_gpus_are_available_minus_allocated():
    assert GpuQuotaHeadroom.free_cluster_gpu_count(_cluster(7, 7)) == 0


def test_project_own_quota_is_given_back_because_an_update_replaces_it():
    assert GpuQuotaHeadroom.free_cluster_gpu_count(_cluster(7, 7), 1) == 1


def test_non_integer_gpu_count_is_rejected():
    with pytest.raises(TypeError):
        GpuQuotaHeadroom.free_cluster_gpu_count({"availableResources": {}, "allocatedResources": {"gpuCount": 0}})


def _block(text: str, name: str) -> str:
    match = re.search(rf"^{re.escape(name)}\n(.*?)(?=^\S)", text, re.MULTILINE | re.DOTALL)
    assert match, name
    return match.group(1)


def test_model_quota_is_requested_through_the_waiting_acquisition():
    block = _block(AIMS_RESOURCE.read_text(), "Set project quota for model GPU count")
    assert "The project is given GPU quota once the cluster can grant it" in block
    assert "project quota is set to" not in block


@pytest.mark.parametrize(
    "keyword",
    ["The project has fine-tuning quota available", "The project has adapter fine-tuning quota available"],
)
def test_fine_tuning_quota_is_requested_through_the_waiting_acquisition(keyword):
    """Fine-tuning scenarios ask for GPU quota too, so concurrent groups refuse them just the same."""
    block = _block(MODELS_RESOURCE.read_text(), keyword)
    assert "The project is given GPU quota once the cluster can grant it" in block
    assert "project quota is set to" not in block


LANE_FAKE_AIRM = (
    FAKE_AIRM
    + '''

class LaneAirm(FakeAirm):
    """A sibling group of this lane holds sibling_gpus for the first held_reads project listings, then none.

    A project of another lane holds 3 GPUs throughout and must never count against this lane.
    """

    def __init__(self, held_reads=0, sibling_gpus=2, held_checks=0, quota_status="Ready", pending_after_set=False, failing_clears=False):
        super().__init__(held_checks=held_checks, quota_status=quota_status, pending_after_set=pending_after_set, failing_clears=failing_clears)
        self.held_reads = int(held_reads)
        self.sibling_gpus = int(sibling_gpus)
        self.reads = 0

    def get_projects(self, expected_status=None):
        self.reads += 1
        sibling = self.sibling_gpus if self.reads <= self.held_reads else 0
        return _Response({"data": [
            {"id": "p1", "name": "e2e-ci9-1-ui1-mine", "description": self.description, "quota": {"gpuCount": 1}},
            {"id": "p2", "name": "e2e-ci9-1-ui2-sibling", "quota": {"gpuCount": sibling}},
            {"id": "p3", "name": "e2e-ci9-api-lane", "quota": {"gpuCount": 3}},
        ]})

    def project_listings_should_be_at_least(self, reads):
        assert self.reads >= int(reads), self.reads
'''
)

LANE_SUITE = """*** Settings ***
Resource    {resource}
Library     LaneAirm    held_reads={held}    held_checks={cluster_full}    quota_status={quota_status}    pending_after_set={pending_after_set}    failing_clears={failing_clears}

*** Variables ***
${{TEST_PROJECT_ID}}    p1
${{GPU_QUOTA_HEADROOM_WAIT}}    {wait}
${{GPU_QUOTA_HEADROOM_POLL}}    0.05 sec
${{E2E_LANE}}    aiwb-ui
${{E2E_LANE_PREFIXES}}    aiwb=e2e-ci9-,aiwb-ui=e2e-ci9-1-ui,airm-ui=e2e-ci9-1-airmui
${{E2E_LANE_GPUS}}    2
${{E2E_MAX_SECONDS}}    {max_seconds}
${{GPU_QUOTA_CLAIM_BACKOFF}}    0.01
${{GPU_QUOTA_LANE_STALL}}    {stall}
${{GPU_QUOTA_SETTLE_WAIT}}    0.3 sec

*** Test Cases ***
Acquire
{body}
"""


def _run_lane(
    tmp_path: Path,
    body: str,
    held: int = 0,
    wait: str = "0.1 sec",
    max_seconds: int = 0,
    stall: str = "30 min",
    cluster_full: int = 0,
    quota_status: str = "Ready",
    pending_after_set: bool = False,
    failing_clears: bool = False,
) -> None:
    (tmp_path / "LaneAirm.py").write_text(LANE_FAKE_AIRM)
    suite = tmp_path / "lane.robot"
    suite.write_text(
        LANE_SUITE.format(
            resource=HEADROOM_RESOURCE,
            held=held,
            wait=wait,
            body=body,
            max_seconds=max_seconds or "",
            stall=stall,
            cluster_full=cluster_full,
            quota_status=quota_status,
            pending_after_set=pending_after_set,
            failing_clears=failing_clears,
        )
    )
    console = tmp_path / "console.txt"
    with console.open("w") as stdout:
        rc = robot.run(
            str(suite),
            pythonpath=[str(tmp_path), str(SPECS_DIR / "libraries")],
            output=None,
            report=None,
            log=None,
            stdout=stdout,
        )
    assert rc == 0, console.read_text()


def test_a_group_waits_while_a_sibling_group_holds_the_lane_share(tmp_path):
    # Two UI groups want the 2-GPU share: the sibling holds it for three listings, then hands it back.
    # The cluster has room throughout, so only the lane's own admission makes this group wait.
    body = (
        f"    {ACQUIRE}\n    Project listings should be at least    4\n    Attempts should be    1    1\n"
        "    Queue marks written should be at least    1\n    The project should have left the queue"
    )
    _run_lane(tmp_path, body, held=3, wait="5 sec")


def test_a_group_never_given_its_turn_fails_naming_the_lane_share(tmp_path):
    body = (
        f"    ${{error}}=    Run Keyword And Expect Error    *    {ACQUIRE}\n"
        "    Should Contain    ${error}    holds 2 of its 2-GPU share\n"
        "    Attempts should be    0    0"
    )
    _run_lane(tmp_path, body, held=10**6, wait="0.5 sec")


def test_another_lane_s_quota_never_counts_against_this_lane(tmp_path):
    # The API lane's 3-GPU project shares the run prefix this lane's names start with.
    _run_lane(tmp_path, f"    {ACQUIRE}\n    Attempts should be    1    1", held=0)


def test_a_request_larger_than_the_share_fails_at_once(tmp_path):
    body = (
        "    ${error}=    Run Keyword And Expect Error    *\n"
        "    ...    The project is given GPU quota once the cluster can grant it    3    1000    1000\n"
        "    Should Contain    ${error}    more than this lane's 2-GPU share\n"
        "    Attempts should be    0    0"
    )
    _run_lane(tmp_path, body, held=0)


def test_under_a_share_a_wait_lasts_until_the_run_deadline_less_the_margin(monkeypatch):
    # Turns come in order, so a scenario queued behind several others still gets one: no fixed cap.
    values = {"E2E_LANE_GPUS": "2", "E2E_MAX_SECONDS": "7200"}
    monkeypatch.setattr(GpuQuotaHeadroom, "_robot_variable", values.get)
    monkeypatch.setattr(GpuQuotaHeadroom, "_run_started", 1000.0)
    monkeypatch.setattr(GpuQuotaHeadroom.time, "monotonic", lambda: 1000.0 + 600)
    margin = GpuQuotaHeadroom.SCENARIO_MARGIN_SECONDS
    assert GpuQuotaHeadroom.start_gpu_quota_wait("15 min") == f"{7200 - 600 - margin:g} seconds"


def test_under_a_share_the_wait_is_not_charged_to_the_fixed_budget(monkeypatch):
    values = {"E2E_LANE_GPUS": "2", "E2E_MAX_SECONDS": "7200"}
    monkeypatch.setattr(GpuQuotaHeadroom, "_robot_variable", values.get)
    monkeypatch.setattr(GpuQuotaHeadroom, "_run_started", 1000.0)
    monkeypatch.setattr(GpuQuotaHeadroom, "_spent_seconds", float(GpuQuotaHeadroom.RUN_BUDGET_SECONDS))
    monkeypatch.setattr(GpuQuotaHeadroom.time, "monotonic", lambda: 1000.0 + 600)
    margin = GpuQuotaHeadroom.SCENARIO_MARGIN_SECONDS
    assert GpuQuotaHeadroom.start_gpu_quota_wait("15 min") == f"{7200 - 600 - margin:g} seconds"


def test_under_a_share_a_wait_late_in_the_run_stops_at_the_deadline_less_the_margin(monkeypatch):
    values = {"E2E_LANE_GPUS": "2", "E2E_MAX_SECONDS": "7200"}
    monkeypatch.setattr(GpuQuotaHeadroom, "_robot_variable", values.get)
    monkeypatch.setattr(GpuQuotaHeadroom, "_run_started", 1000.0)
    monkeypatch.setattr(GpuQuotaHeadroom.time, "monotonic", lambda: 1000.0 + 6400)
    margin = GpuQuotaHeadroom.SCENARIO_MARGIN_SECONDS
    assert GpuQuotaHeadroom.start_gpu_quota_wait("15 min") == f"{7200 - 6400 - margin:g} seconds"


def test_a_group_seventy_minutes_into_its_run_still_waits_for_a_siblings_turn(monkeypatch):
    # A 90-minute API group 70 minutes in, while siblings' GPU scenarios hold the share for a few more
    # minutes: it waits for them rather than failing at once, for the 10 minutes left after the margin.
    values = {"E2E_LANE_GPUS": "3", "E2E_MAX_SECONDS": "5400"}
    monkeypatch.setattr(GpuQuotaHeadroom, "_robot_variable", values.get)
    monkeypatch.setattr(GpuQuotaHeadroom, "_run_started", 1000.0)
    monkeypatch.setattr(GpuQuotaHeadroom.time, "monotonic", lambda: 1000.0 + 70 * 60)
    limit = GpuQuotaHeadroom.start_gpu_quota_wait("15 min")
    assert limit == "600 seconds"


def test_without_a_share_the_fixed_budget_still_applies(monkeypatch):
    monkeypatch.setattr(GpuQuotaHeadroom, "_robot_variable", {"E2E_MAX_SECONDS": "7200"}.get)
    assert GpuQuotaHeadroom.start_gpu_quota_wait("15 min") == "900 seconds"


@pytest.mark.parametrize(
    ("name", "lane"),
    [
        ("e2e-ci9-p2-quota", "aiwb"),
        ("e2e-ci9-1-ui3-chat", "aiwb-ui"),
        ("e2e-ci9-1-airmui-x", "airm-ui"),
        ("e2e-ci90-other-run", None),
        ("someone-elses", None),
    ],
)
def test_a_project_belongs_to_the_lane_with_the_longest_matching_prefix(name, lane):
    prefixes = GpuQuotaHeadroom.lane_prefixes("aiwb=e2e-ci9-,aiwb-ui=e2e-ci9-1-ui,airm-ui=e2e-ci9-1-airmui")
    assert GpuQuotaHeadroom.owning_lane(name, prefixes) == lane


def test_a_malformed_lane_prefix_list_is_refused():
    with pytest.raises(ValueError):
        GpuQuotaHeadroom.lane_prefixes("aiwb=e2e-ci9-,broken")


SHARED_FAKE_AIRM = '''
import fcntl
import json
import time
from contextlib import contextmanager


class _Response:
    def __init__(self, body):
        self._body = body

    def json(self):
        return self._body


class SharedAirm:
    """One fake 7-GPU AIRM that suite groups in separate processes share through a state file.

    The API lane holds 3 GPUs throughout. AIRM refuses a quota the cluster cannot grant. Contention is
    forced: the UI groups' first listings meet at a barrier before either writes, and their first
    writes meet at a barrier before either reads again; a catalog group asks only once both UI
    groups have written, so it lands while they over-claim.
    """

    ROBOT_LIBRARY_SCOPE = "GLOBAL"
    NAMES = {"a": "e2e-ci9-1-ui1-a", "b": "e2e-ci9-1-ui2-b", "c": "e2e-ci09-catalog-c"}
    UI = ("a", "b")

    def __init__(self, state, own):
        self.state, self.own, self.listed, self.wrote, self.asked = state, own, False, False, False

    @contextmanager
    def _locked(self):
        with open(self.state + ".lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with open(self.state) as f:
                data = json.load(f)
            yield data
            with open(self.state, "w") as f:
                json.dump(data, f)

    def _barrier(self, key):
        """Waits for the other UI group to get here too, or to queue behind this one: then it writes
        only once this group's scenario has run."""
        with self._locked() as data:
            data[key] += 1
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with self._locked() as data:
                if data[key] >= len(self.UI):
                    return
                others = [k for k in self.UI if k != self.own]
                if key == "written" and all("lane-gpu-queue" in data["descriptions"].get(k, "") for k in others):
                    return
            time.sleep(0.01)

    def get_project(self, project_id, expected_status=None):
        if self.own not in self.UI and not self.asked:
            self.asked = True
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                with self._locked() as data:
                    if data["written"] >= len(self.UI):
                        break
                time.sleep(0.01)
        with self._locked() as data:
            return _Response({
                "clusterId": "c1",
                "description": data["descriptions"].get(self.own, "scenario project"),
                "quota": {"cpuMilliCores": 1, "memoryBytes": 1, "ephemeralStorageBytes": 1,
                          "gpuCount": data["quota"][self.own]},
            })

    def update_project(self, project_id, project_data, expected_status=None):
        with self._locked() as data:
            data["descriptions"][self.own] = project_data["description"]

    def get_cluster(self, cluster_id, expected_status=None):
        with self._locked() as data:
            allocated = 3 + sum(data["quota"].values())
        return _Response({"availableResources": {"gpuCount": 7}, "allocatedResources": {"gpuCount": allocated}})

    def get_projects(self, expected_status=None):
        with self._locked() as data:
            quota = dict(data["quota"])
            descriptions = dict(data["descriptions"])
        if self.own in self.UI and not self.listed:
            # Read on arrival, answered once the other UI group has read too.
            self.listed = True
            self._barrier("arrived")
        projects = [
            {"id": key, "name": name, "description": descriptions.get(key, ""), "quota": {"gpuCount": quota[key]}}
            for key, name in self.NAMES.items()
        ]
        projects.append({"id": "api", "name": "e2e-ci9-api-lane", "quota": {"gpuCount": 3}})
        return _Response({"data": projects})

    def project_quota_is_set_to(self, gpu_count, cpu_milli_cores, memory_bytes):
        with self._locked() as data:
            others = sum(v for k, v in data["quota"].items() if k != self.own)
            if 3 + others + int(gpu_count) > 7:
                data["refused"] += 1
                raise AssertionError("Quota exceeds available cluster resources: GPU")
            data["quota"][self.own] = int(gpu_count)
            data["claimed_peak"] = max(data["claimed_peak"], 3 + sum(data["quota"].values()))
        if self.own in self.UI and not self.wrote and int(gpu_count) > 0:
            self.wrote = True
            self._barrier("written")

    def the_scenario_runs_on_its_gpus(self):
        with self._locked() as data:
            data["running"][self.own] = data["quota"][self.own]
            ui = sum(v for k, v in data["running"].items() if k in self.UI)
            data["ui_peak"] = max(data["ui_peak"], ui)
        time.sleep(0.3)
        with self._locked() as data:
            data["running"].pop(self.own)
            data["quota"][self.own] = 0
'''

SHARED_SUITE = """*** Settings ***
Resource    {resource}
Library     SharedAirm    {state}    {own}

*** Variables ***
${{TEST_PROJECT_ID}}    {own}
${{GPU_QUOTA_HEADROOM_WAIT}}    20 sec
${{GPU_QUOTA_HEADROOM_POLL}}    0.05 sec
${{GPU_QUOTA_CLAIM_BACKOFF}}    0.3
${{E2E_LANE}}    {lane}
${{E2E_LANE_PREFIXES}}    aiwb=e2e-ci9-,aiwb-ui=e2e-ci9-1-ui,airm-ui=e2e-ci9-1-airmui,aim-catalog=e2e-ci09-
${{E2E_LANE_GPUS}}    2

*** Test Cases ***
Acquire
    The project is given GPU quota once the cluster can grant it    2    1000    1000
    The scenario runs on its GPUs
"""


def _groups_claim_at_once(tmp_path: Path, held: int, groups: tuple[str, ...] = ("a", "b")) -> dict:
    """UI groups each holding ``held`` GPUs ask for their lane's whole 2-GPU share at the same moment."""
    import json  # noqa: PLC0415
    import subprocess  # noqa: PLC0415

    (tmp_path / "SharedAirm.py").write_text(SHARED_FAKE_AIRM)
    state = tmp_path / "state.json"
    state.write_text(
        json.dumps(
            {
                "quota": {"a": held, "b": held, "c": 0},
                "arrived": 0,
                "written": 0,
                "running": {},
                "ui_peak": 0,
                "claimed_peak": 0,
                "refused": 0,
                "descriptions": {},
            }
        )
    )
    runs = []
    for own in groups:
        lane = "aim-catalog" if own == "c" else "aiwb-ui"
        suite = tmp_path / f"{own}.robot"
        suite.write_text(SHARED_SUITE.format(resource=HEADROOM_RESOURCE, state=state, own=own, lane=lane))
        runs.append(
            subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "robot",
                    "--output",
                    "NONE",
                    "--report",
                    "NONE",
                    "--log",
                    "NONE",
                    "--pythonpath",
                    str(tmp_path),
                    "--pythonpath",
                    str(SPECS_DIR / "libraries"),
                    str(suite),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
        )
    outputs = [run.communicate(timeout=120)[0] for run in runs]
    result = json.loads(state.read_text())
    result["rcs"] = [run.returncode for run in runs]
    result["outputs"] = outputs
    return result


def test_two_groups_claiming_at_once_never_run_on_more_than_the_lane_share(tmp_path):
    result = _groups_claim_at_once(tmp_path, held=0)
    assert result["rcs"] == [0, 0], result["outputs"]
    assert result["claimed_peak"] == 7, "contention was not forced: both claims never stood at once"
    assert result["ui_peak"] <= 2, result


def test_groups_holding_part_of_the_share_hand_it_back_instead_of_waiting_on_each_other(tmp_path):
    result = _groups_claim_at_once(tmp_path, held=1)
    assert result["rcs"] == [0, 0], result["outputs"]
    assert result["ui_peak"] <= 2, result


def test_the_catalog_gets_its_share_when_it_asks_while_the_ui_groups_over_claim(tmp_path):
    # The catalog asks while both UI claims stand (3 + 2 + 2 = 7 GPUs claimed): the cluster cannot grant
    # its 2 then, so it must wait for the UI groups to hand theirs back instead of failing.
    result = _groups_claim_at_once(tmp_path, held=0, groups=("a", "b", "c"))
    assert result["rcs"] == [0, 0, 0], result["outputs"]
    assert result["ui_peak"] <= 2, result


WORKSPACE_FAKE_AIRM = '''
class _Response:
    def __init__(self, body):
        self._body = body

    def json(self):
        return self._body


class WorkspaceAirm:
    """A 7-GPU cluster where a sibling API group holds the lane's whole 3-GPU share for peer_reads listings."""

    ROBOT_LIBRARY_SCOPE = "GLOBAL"

    def __init__(self, peer_reads=0, busy_checks=0):
        self.peer_reads = int(peer_reads)
        self.busy_checks = int(busy_checks)
        self.checks = 0
        self.reads = 0
        self.created = None
        self.quota = 0
        self.peak = 0
        self.in_force = None
        self.description = "workspace project"

    def _peer(self):
        return 3 if self.reads <= self.peer_reads else 0

    def create_project_with_user_access(self, quota_data, project_name=None):
        if int(quota_data["gpuCount"]) and self.checks < self.busy_checks:
            raise AssertionError("Quota exceeds available cluster resources: GPU")
        self.created = dict(quota_data)
        self.quota = int(quota_data["gpuCount"])
        self.peak = max(self.peak, self.quota + self._peer())

    def get_project(self, project_id, expected_status=None):
        return _Response({"clusterId": "c1", "description": self.description, "quota": {"cpuMilliCores": 1, "memoryBytes": 1, "ephemeralStorageBytes": 1, "gpuCount": self.quota}})

    def update_project(self, project_id, project_data, expected_status=None):
        self.description = project_data["description"]

    def get_cluster(self, cluster_id, expected_status=None):
        # Other projects hold every GPU for the first busy_checks reads, then 3.
        self.checks += 1
        others = 7 if self.checks <= self.busy_checks else 3
        return _Response({"availableResources": {"gpuCount": 7}, "allocatedResources": {"gpuCount": others + self.quota}})

    def get_projects(self, expected_status=None):
        self.reads += 1
        return _Response({"data": [
            {"id": "ws", "name": "e2e-ci9-2-p1-workspace", "description": self.description, "quota": {"gpuCount": self.quota}},
            {"id": "peer", "name": "e2e-ci9-1-p4-aim", "quota": {"gpuCount": self._peer()}},
            {"id": "ui", "name": "e2e-ci9-1-ui1-other", "quota": {"gpuCount": 2}},
        ]})

    def project_quota_is_set_to(self, gpu_count, cpu_milli_cores, memory_bytes):
        self.quota = int(gpu_count)
        self.peak = max(self.peak, self.quota + self._peer())

    def get_project_namespace(self):
        return "e2e-ci9-2-p1-workspace"

    def project_gpu_quota_is_in_force(self, namespace, gpu_count):
        self.in_force = int(gpu_count)

    def cluster_checks_should_be_at_least(self, checks):
        assert self.checks >= int(checks), self.checks

    def the_workspace_project_should_hold(self, created_gpus, gpus, min_reads, peak):
        assert int(self.created["gpuCount"]) == int(created_gpus), self.created
        assert self.created["cpuMilliCores"] == 4000 and self.created["memoryBytes"] == 1024, self.created
        assert self.quota == int(gpus), self.quota
        assert self.reads >= int(min_reads), self.reads
        assert self.peak <= int(peak), self.peak
'''

WORKSPACE_SUITE = """*** Settings ***
Resource    {resource}
Library     WorkspaceAirm    peer_reads={peer}    busy_checks={busy}

*** Variables ***
${{TEST_PROJECT_ID}}    ws
${{GPU_QUOTA_HEADROOM_WAIT}}    5 sec
${{GPU_QUOTA_HEADROOM_POLL}}    0.05 sec
${{GPU_QUOTA_CLAIM_BACKOFF}}    0.01
${{E2E_LANE}}    aiwb
${{E2E_LANE_PREFIXES}}    aiwb=e2e-ci9-,aiwb-ui=e2e-ci9-1-ui,airm-ui=e2e-ci9-1-airmui
{share}

*** Test Cases ***
Workspace project
    ${{quota}}=    Create Dictionary    cpuMilliCores=${{4000}}    memoryBytes=${{1024}}    ephemeralStorageBytes=${{1}}    gpuCount=${{1}}
    A fresh project is created with its quota once the lane can grant its GPUs    ${{quota}}
    {check}
"""


def _run_workspace(tmp_path: Path, share: str, peer: int, check: str, busy: int = 0) -> None:
    (tmp_path / "WorkspaceAirm.py").write_text(WORKSPACE_FAKE_AIRM)
    suite = tmp_path / "workspace.robot"
    suite.write_text(WORKSPACE_SUITE.format(resource=HEADROOM_RESOURCE, share=share, peer=peer, check=check, busy=busy))
    console = tmp_path / "console.txt"
    with console.open("w") as stdout:
        rc = robot.run(
            str(suite),
            pythonpath=[str(tmp_path), str(SPECS_DIR / "libraries")],
            output=None,
            report=None,
            log=None,
            stdout=stdout,
        )
    assert rc == 0, console.read_text()


def test_a_workspace_project_waits_while_a_sibling_group_holds_the_lane_share(tmp_path):
    # A sibling API group's AIM holds all 3 GPUs of the share for three listings. The workspace project
    # is created without GPUs, claims its one GPU only once the sibling has handed the share back, and
    # the lane never holds more than its share.
    check = "The workspace project should hold    0    1    4    3"
    _run_workspace(tmp_path, "${E2E_LANE_GPUS}    3", peer=3, check=check)


def test_without_a_share_a_workspace_project_waits_while_other_groups_hold_the_gpus(tmp_path):
    # A lane running alone has no fixed share, but its suite groups still run side by side: while the
    # cluster has no free GPU the project is created without one and waits instead of failing setup.
    check = "Cluster checks should be at least    4\n    The workspace project should hold    0    1    0    7"
    _run_workspace(tmp_path, "", peer=0, check=check, busy=3)


def test_the_gpu_workspace_project_is_created_through_the_lane_claim():
    workspaces = SPECS_DIR / "resources" / "aiwb_workspaces.resource"
    block = _block(workspaces.read_text(), "A fresh project sized for one GPU workspace exists")
    assert "A fresh project is created with its quota once the lane can grant its GPUs" in block
    assert "Create Project With User Access" not in block


def _gpu_quota_sites() -> list[tuple[str, str, str, list]]:
    """Every test and keyword in the AIWB specs, as (file, block, kind, calls)."""

    sites = []
    for path in sorted([*SPECS_DIR.glob("*.robot"), *(SPECS_DIR / "resources").rglob("*.resource")]):
        for block in robot_guards.test_cases(path) if path.suffix == ".robot" else []:
            sites.append((path.name, block.name, "test", robot_guards.calls(block)))
        for block in robot_guards.keywords(path):
            sites.append((path.name, block.name, "keyword", robot_guards.calls(block)))
    return sites


def _nonzero_gpu_argument(call: Any) -> bool:
    for argument in call.args:
        name, sep, value = argument.replace(" ", "").partition("=")
        if sep and name == "gpu_count" and value not in ("0", "${0}", "${CPU_ONLY_GPU_COUNT}"):
            return True
    return False


def test_every_aiwb_gpu_quota_is_claimed_inside_the_lane_share():
    """Concurrent suite groups share their lane's GPUs only if every GPU quota goes through the claim.

    A GPU quota set directly, or written at project creation outside the lane-aware creation, lets one
    group take GPUs while a sibling already holds the lane's whole share.
    """

    creation = robot_guards.normalize("A fresh project is created with its quota once the lane can grant its GPUs")
    direct = []
    for file, name, kind, calls in _gpu_quota_sites():
        if file == HEADROOM_RESOURCE.name:
            continue
        names = [robot_guards.normalize(robot_guards.without_bdd_prefix(call.keyword)) for call in calls]
        for call, called in zip(calls, names):
            if called == robot_guards.normalize("project quota is set to") and _nonzero_gpu_argument(call):
                direct.append(f"{file}: {name} sets GPU quota directly")
            if re.fullmatch(r"afreshproject(\"[^\"]*\")?with.+gpuquotaanduseraccessexists", called):
                direct.append(f"{file}: {name} creates a GPU project outside the lane claim")
            if (
                called == robot_guards.normalize("Prepare Quota")
                and _nonzero_gpu_argument(call)
                and creation not in names
            ):
                direct.append(f"{file}: {name} prepares GPU quota without the lane-aware creation")
    assert not direct, "\n".join(direct)


def test_the_sweep_catches_a_direct_gpu_quota(monkeypatch):
    monkeypatch.setattr(
        sys.modules[__name__],
        "_gpu_quota_sites",
        lambda: [
            (
                "probe.robot",
                "Probe",
                "test",
                [
                    type("Call", (), {"keyword": "And project quota is set to", "args": ("gpu_count=2",)})(),
                    type(
                        "Call",
                        (),
                        {"keyword": "Given a fresh project with 1 GPU quota and user access exists", "args": ()},
                    )(),
                ],
            )
        ],
    )
    with pytest.raises(AssertionError) as caught:
        test_every_aiwb_gpu_quota_is_claimed_inside_the_lane_share()
    assert "sets GPU quota directly" in str(caught.value) and "outside the lane claim" in str(caught.value)


def _queued(project_id: str, name: str, wanted: int, since: float, seen: float, held: int = 0) -> dict:
    return {
        "id": project_id,
        "name": name,
        "description": f"scenario [lane-gpu-queue gpus={wanted} since={since} seen={seen}]",
        "quota": {"gpuCount": held},
    }


QUEUE_PREFIXES = {"aiwb": "e2e-ci9-", "aiwb-ui": "e2e-ci9-1-ui"}


def test_a_claim_leaves_room_for_the_gpus_of_scenarios_queued_before_it():
    projects = {"data": [_queued("big", "e2e-ci9-2-p1-big", 2, since=100.0, seen=190.0)]}
    ahead = GpuQuotaHeadroom.lane_gpus_queued_ahead(projects, "aiwb", QUEUE_PREFIXES, "small", None, now=200.0)
    assert ahead == 2


def test_scenarios_queued_after_this_one_reserve_nothing_ahead_of_it():
    projects = {"data": [_queued("later", "e2e-ci9-2-p1-later", 2, since=150.0, seen=190.0)]}
    ahead = GpuQuotaHeadroom.lane_gpus_queued_ahead(projects, "aiwb", QUEUE_PREFIXES, "mine", 100.0, now=200.0)
    assert ahead == 0


def test_a_queue_entry_its_group_stopped_refreshing_holds_no_place():
    stale = 200.0 - GpuQuotaHeadroom.QUEUE_ENTRY_STALE_SECONDS - 1
    projects = {"data": [_queued("gone", "e2e-ci9-2-p1-gone", 2, since=50.0, seen=stale)]}
    assert GpuQuotaHeadroom.lane_gpus_queued_ahead(projects, "aiwb", QUEUE_PREFIXES, "mine", None, now=200.0) == 0


def test_another_lane_s_queue_never_holds_this_lane_back():
    projects = {"data": [_queued("ui", "e2e-ci9-1-ui1-big", 2, since=50.0, seen=190.0)]}
    assert GpuQuotaHeadroom.lane_gpus_queued_ahead(projects, "aiwb", QUEUE_PREFIXES, "mine", None, now=200.0) == 0


def test_a_queued_project_reserves_only_the_gpus_it_does_not_hold_yet():
    projects = {"data": [_queued("big", "e2e-ci9-2-p1-big", 2, since=50.0, seen=190.0, held=2)]}
    assert GpuQuotaHeadroom.lane_gpus_queued_ahead(projects, "aiwb", QUEUE_PREFIXES, "mine", None, now=200.0) == 0


def test_the_queue_mark_keeps_the_description_and_its_first_place(monkeypatch):
    monkeypatch.setattr(GpuQuotaHeadroom, "_queued_since", None)
    clock = [1000.0]
    monkeypatch.setattr(GpuQuotaHeadroom.time, "time", lambda: clock[0])
    first = GpuQuotaHeadroom.lane_gpu_queue_entry("My project", 2)
    clock[0] = 1030.0
    again = GpuQuotaHeadroom.lane_gpu_queue_entry(first, 2)
    assert GpuQuotaHeadroom.queue_entry(again) == (2, 1000.0, 1030.0)
    assert GpuQuotaHeadroom.lane_gpu_queue_exit(again) == "My project"
    GpuQuotaHeadroom.forget_lane_gpu_queue_place()
    assert not GpuQuotaHeadroom.is_in_lane_gpu_queue()


QUEUE_FAKE_AIRM = '''
import fcntl
import json
import time
from contextlib import contextmanager


class _Response:
    def __init__(self, body):
        self._body = body

    def json(self):
        return self._body


class QueueAirm:
    """One fake AIRM with room to spare, shared by suite groups of one lane through a state file.

    Only the lane's 3-GPU share limits them: three groups run 1-GPU scenarios back to back, one
    group needs 2 GPUs for a single scenario.
    """

    ROBOT_LIBRARY_SCOPE = "GLOBAL"
    NAMES = {
        "big": "e2e-ci9-1-p1-big",
        "s1": "e2e-ci9-2-p1-small",
        "s2": "e2e-ci9-3-p1-small",
        "s3": "e2e-ci9-4-p1-small",
    }

    def __init__(self, state, own):
        self.state, self.own = state, own

    @contextmanager
    def _locked(self):
        with open(self.state + ".lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with open(self.state) as f:
                data = json.load(f)
            yield data
            with open(self.state, "w") as f:
                json.dump(data, f)

    def get_project(self, project_id, expected_status=None):
        with self._locked() as data:
            return _Response({
                "clusterId": "c1",
                "description": data["descriptions"].get(self.own, "scenario project"),
                "quota": {"cpuMilliCores": 1, "memoryBytes": 1, "ephemeralStorageBytes": 1,
                          "gpuCount": data["quota"][self.own]},
            })

    def update_project(self, project_id, project_data, expected_status=None):
        with self._locked() as data:
            data["descriptions"][self.own] = project_data["description"]
            if self.own == "big" and "lane-gpu-queue" in project_data["description"]:
                data["big_queued"] = True

    def get_cluster(self, cluster_id, expected_status=None):
        return _Response({"availableResources": {"gpuCount": 100}, "allocatedResources": {"gpuCount": 0}})

    def get_projects(self, expected_status=None):
        with self._locked() as data:
            return _Response({"data": [
                {"id": key, "name": name, "description": data["descriptions"].get(key, ""),
                 "quota": {"gpuCount": data["quota"][key]}}
                for key, name in self.NAMES.items()
            ]})

    def project_quota_is_set_to(self, gpu_count, cpu_milli_cores, memory_bytes):
        with self._locked() as data:
            data["quota"][self.own] = int(gpu_count)

    def the_scenario_runs_on_its_gpus(self):
        with self._locked() as data:
            data["running"][self.own] = data["quota"][self.own]
            data["peak"] = max(data["peak"], sum(data["running"].values()))
            first = self.own != "big" and self.own not in data["started_groups"]
            if self.own != "big":
                data["started_groups"] = sorted(set(data["started_groups"]) | {self.own})
                if "lane-gpu-queue" in data["descriptions"].get("big", "") and not data["big_done"]:
                    data["started_while_big_queued"] += 1
        if first:
            # Each small group's first scenario holds its GPU until all three have held one at once and
            # the big scenario has queued behind them, so its first claim always meets a full share. The
            # flag is sticky: a group scheduled late still sees that the rendezvous happened.
            self._until(lambda data: data["all_held"] or len([k for k in data["running"] if k != "big"]) == 3)
            with self._locked() as data:
                data["all_held"] = True
            self._until(lambda data: data["big_queued"])
        time.sleep(0.2)
        with self._locked() as data:
            data["running"].pop(self.own)
            data["quota"][self.own] = 0
            if self.own == "big":
                data["big_done"] = True

    def _until(self, condition):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with self._locked() as data:
                if condition(data):
                    return
            time.sleep(0.01)
        raise AssertionError("the groups never reached the rendezvous")

    def the_small_groups_have_all_started(self):
        self._until(lambda data: data["all_held"])

    def the_big_scenario_is_done(self):
        with self._locked() as data:
            return data["big_done"]
'''

QUEUE_SUITE = """*** Settings ***
Resource    {resource}
Library     QueueAirm    {state}    {own}

*** Variables ***
${{TEST_PROJECT_ID}}    {own}
${{GPU_QUOTA_HEADROOM_WAIT}}    6 sec
${{GPU_QUOTA_HEADROOM_POLL}}    0.05 sec
${{GPU_QUOTA_CLAIM_BACKOFF}}    0.05
${{E2E_LANE}}    aiwb
${{E2E_LANE_PREFIXES}}    aiwb=e2e-ci9-
${{E2E_LANE_GPUS}}    3

*** Test Cases ***
Run
{body}
"""

BIG_BODY = """    The small groups have all started
    The project is given GPU quota once the cluster can grant it    2    1000    1000
    The scenario runs on its GPUs"""

# Back-to-back 1-GPU scenarios until the 2-GPU one has run, bounded so a starved run still ends.
SMALL_BODY = """    FOR    ${{i}}    IN RANGE    200
        The project is given GPU quota once the cluster can grant it    1    1000    1000
        The scenario runs on its GPUs
        ${{done}}=    The big scenario is done
        IF    $done    BREAK
    END"""


def test_a_two_gpu_scenario_gets_its_turn_while_sibling_groups_run_one_gpu_scenarios_back_to_back(tmp_path):
    # Under a 3-GPU share the three small groups hold one GPU each almost all the time, so two free GPUs
    # rarely come up by chance: the 2-GPU scenario runs because the small groups queue behind it.
    import json  # noqa: PLC0415
    import subprocess  # noqa: PLC0415

    (tmp_path / "QueueAirm.py").write_text(QUEUE_FAKE_AIRM)
    state = tmp_path / "state.json"
    state.write_text(
        json.dumps(
            {
                "quota": {"big": 0, "s1": 0, "s2": 0, "s3": 0},
                "descriptions": {},
                "running": {},
                "peak": 0,
                "started_groups": [],
                "all_held": False,
                "big_queued": False,
                "big_done": False,
                "started_while_big_queued": 0,
            }
        )
    )
    runs = []
    for own, body in (("s1", SMALL_BODY), ("s2", SMALL_BODY), ("s3", SMALL_BODY), ("big", BIG_BODY)):
        suite = tmp_path / f"{own}.robot"
        suite.write_text(QUEUE_SUITE.format(resource=HEADROOM_RESOURCE, state=state, own=own, body=body.format()))
        runs.append(
            subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "robot",
                    "--output",
                    "NONE",
                    "--report",
                    "NONE",
                    "--log",
                    "NONE",
                    "--pythonpath",
                    str(tmp_path),
                    "--pythonpath",
                    str(SPECS_DIR / "libraries"),
                    str(suite),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
        )
    outputs = [run.communicate(timeout=120)[0] for run in runs]
    result = json.loads(state.read_text())
    assert [run.returncode for run in runs] == [0, 0, 0, 0], outputs
    assert result["big_done"], result
    assert result["big_queued"], "the big scenario never had to queue: no contention was exercised"
    # Only claims already past their check when the 2-GPU scenario queued, one per small group, may
    # still start ahead of it.
    assert result["started_while_big_queued"] <= 3, result
    assert result["peak"] <= 3, result
    assert not any("lane-gpu-queue" in text for text in result["descriptions"].values()), result


def test_two_groups_queued_in_the_same_millisecond_agree_which_goes_first(monkeypatch):
    # Both marks read since=1000.000 although each group's clock said a little more: the marker's
    # precision is what both compare, so exactly one of them is ahead and neither blocks the other.
    monkeypatch.setattr(GpuQuotaHeadroom, "_queued_since", None)
    monkeypatch.setattr(GpuQuotaHeadroom.time, "time", lambda: 1000.0004)
    mark = GpuQuotaHeadroom.lane_gpu_queue_entry("scenario", 2)
    own_since = GpuQuotaHeadroom._queued_since
    a = {"id": "a", "name": "e2e-ci9-1-p1-a", "description": mark, "quota": {"gpuCount": 0}}
    b = {"id": "b", "name": "e2e-ci9-2-p1-b", "description": mark, "quota": {"gpuCount": 0}}
    ahead_of_a = GpuQuotaHeadroom.lane_gpus_queued_ahead({"data": [b]}, "aiwb", QUEUE_PREFIXES, "a", own_since, 1001.0)
    ahead_of_b = GpuQuotaHeadroom.lane_gpus_queued_ahead({"data": [a]}, "aiwb", QUEUE_PREFIXES, "b", own_since, 1001.0)
    assert (ahead_of_a, ahead_of_b) == (0, 2)


def test_under_a_share_a_wait_gives_up_once_the_lane_s_gpus_stop_changing_hands(tmp_path):
    # The run has two hours left, but the sibling never releases its GPUs: no turn is coming.
    body = (
        f"    ${{error}}=    Run Keyword And Expect Error    *    {ACQUIRE}\n"
        "    Should Contain    ${error}    changed hands\n"
        "    Should Contain    ${error}    holds 2 of its 2-GPU share"
    )
    _run_lane(tmp_path, body, held=10**6, max_seconds=7200, stall="0.5 sec")


def test_a_wait_on_the_cluster_s_other_projects_keeps_the_scenario_s_place_in_the_lane_queue(tmp_path):
    # The lane has room but the cluster does not: every refused attempt still refreshes the queue mark,
    # so the entry never looks abandoned to the sibling groups.
    body = f"    {ACQUIRE}\n    Queue marks written should be at least    3\n    The project should have left the queue"
    _run_lane(tmp_path, body, wait="5 sec", cluster_full=3)


def test_a_pending_quota_is_never_rewritten_to_record_the_queue(tmp_path):
    # AIRM marks an unchanged quota Ready on any project edit, which would hide a pending hand-back.
    body = (
        f"    ${{error}}=    Run Keyword And Expect Error    *    {ACQUIRE}\n"
        "    No description should have been written"
    )
    _run_lane(tmp_path, body, held=10**6, wait="0.3 sec", quota_status="Pending")


def test_a_quota_that_never_settles_still_ends_the_scenario_s_place_in_the_queue(tmp_path):
    # The claim succeeds but AIRM keeps the new quota pending: the mark is left to expire, and the
    # group's next scenario must not inherit this one's place in the queue.
    body = f"    {ACQUIRE}\n    ${{queued}}=    Is In Lane GPU Queue\n    Should Not Be True    ${{queued}}"
    _run_lane(tmp_path, body, held=3, wait="5 sec", pending_after_set=True)


def test_under_a_share_the_nightly_s_earlier_deadline_bounds_the_wait(monkeypatch):
    # Two hours of run budget, but the nightly stops the runner in 30 minutes: the margin is kept
    # before the earlier bound.
    monkeypatch.setattr(GpuQuotaHeadroom, "_run_started", 1000.0)
    monkeypatch.setattr(GpuQuotaHeadroom.time, "monotonic", lambda: 1000.0 + 600)
    monkeypatch.setattr(GpuQuotaHeadroom.time, "time", lambda: 50_000.0)
    values = {"E2E_LANE_GPUS": "2", "E2E_MAX_SECONDS": "7200", "E2E_DEADLINE_EPOCH": str(50_000 + 1800)}
    monkeypatch.setattr(GpuQuotaHeadroom, "_robot_variable", values.get)
    margin = GpuQuotaHeadroom.SCENARIO_MARGIN_SECONDS
    assert GpuQuotaHeadroom.start_gpu_quota_wait("15 min") == f"{1800 - margin:g} seconds"


def test_projects_that_neither_hold_nor_wait_for_gpus_never_count_as_lane_progress(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(GpuQuotaHeadroom.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(GpuQuotaHeadroom.time, "time", lambda: 1000.0)
    monkeypatch.setattr(GpuQuotaHeadroom, "_lane_state", None)
    holder = {"id": "h", "name": "e2e-ci9-1-p1-holder", "description": "x", "quota": {"gpuCount": 2}}
    cpu_only = {"id": "c", "name": "e2e-ci9-2-p1-cpu", "description": "x", "quota": {"gpuCount": 0}}
    GpuQuotaHeadroom._note_lane_state({"data": [holder]}, "aiwb", QUEUE_PREFIXES, "mine")
    clock[0] = 200.0
    GpuQuotaHeadroom._note_lane_state({"data": [holder, cpu_only]}, "aiwb", QUEUE_PREFIXES, "mine")
    clock[0] = 300.0
    GpuQuotaHeadroom._note_lane_state({"data": [holder]}, "aiwb", QUEUE_PREFIXES, "mine")
    assert GpuQuotaHeadroom._lane_changed_at == 100.0
    clock[0] = 400.0
    GpuQuotaHeadroom._note_lane_state({"data": []}, "aiwb", QUEUE_PREFIXES, "mine")
    assert GpuQuotaHeadroom._lane_changed_at == 400.0


def test_a_failed_write_clearing_the_queue_mark_never_fails_a_scenario_that_has_its_gpus(tmp_path):
    body = f"    {ACQUIRE}\n    Queue marks written should be at least    1"
    _run_lane(tmp_path, body, held=3, wait="5 sec", failing_clears=True)


RETRY_LIBRARY = """
class Claims:
    ROBOT_LIBRARY_SCOPE = "GLOBAL"

    def __init__(self):
        self.attempts = 0

    def count_an_attempt(self):
        self.attempts += 1

    def attempts_should_be(self, count):
        assert self.attempts == int(count), self.attempts
"""

RETRY_SUITE = """*** Settings ***
Library     GpuQuotaHeadroom
Library     Claims

*** Test Cases ***
Claim
{body}

*** Keywords ***
A claim that fails
    Count an attempt
    Fail    no GPUs yet

A claim that skips
    Count an attempt
    Skip    the cluster has no GPUs of this model
"""


def _run_retry(tmp_path: Path, body: str) -> tuple[int, str]:
    (tmp_path / "Claims.py").write_text(RETRY_LIBRARY)
    suite = tmp_path / "retry.robot"
    suite.write_text(RETRY_SUITE.format(body=body))
    console = tmp_path / "console.txt"
    with console.open("w") as stdout:
        rc = robot.run(
            str(suite),
            pythonpath=[str(tmp_path), str(SPECS_DIR / "libraries")],
            output=None,
            report=None,
            log=None,
            stdout=stdout,
        )
    return rc, console.read_text()


def test_a_claim_that_skips_the_scenario_is_not_retried_or_reported_as_failed(tmp_path):
    rc, console = _run_retry(
        tmp_path,
        "    Keep Claiming GPU Quota    5 sec    0.05 sec    30 min    A claim that skips\n",
    )
    assert rc == 0 and "1 skipped" in console, console


def test_no_claim_is_started_once_the_wait_s_deadline_has_passed(monkeypatch):
    # Each pause overruns by 0.1 s, as a loaded machine's would: every claim must still start before
    # the deadline, and the wait must end with the last error rather than one more claim.
    clock = [0.0]
    starts = []

    def claim(name, *args):
        starts.append(clock[0])
        raise ExecutionFailed("no GPUs yet")

    def pause(seconds):
        clock[0] += seconds + 0.1

    monkeypatch.setattr(GpuQuotaHeadroom, "_robot_variable", {}.get)
    monkeypatch.setattr(GpuQuotaHeadroom.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(GpuQuotaHeadroom.time, "sleep", pause)
    monkeypatch.setattr(BuiltIn, "run_keyword", lambda self, name, *args: claim(name, *args))
    with pytest.raises(AssertionError, match="not granted within 1 sec"):
        GpuQuotaHeadroom.keep_claiming_gpu_quota("1 sec", "0.2 sec", "30 min", "A claim")
    assert starts and all(start < 1.0 for start in starts), starts
    assert starts == pytest.approx([0.0, 0.3, 0.6, 0.9]), starts


def test_under_a_share_the_test_s_own_timeout_bounds_the_wait(tmp_path):
    # A fresh 2-hour run, but this test times out after 15 minutes: the wait must end the scenario
    # margin before that, or Robot would abort the scenario mid-wait.
    body = (
        "    [Timeout]    15 minutes\n"
        "    ${limit}=    Start GPU Quota Wait    15 min\n"
        "    ${seconds}=    Convert Time    ${limit}\n"
        "    Should Be True    0 < ${seconds} <= 300\n"
    )
    suite = tmp_path / "timeout.robot"
    suite.write_text(
        "*** Settings ***\nLibrary     GpuQuotaHeadroom\nLibrary     DateTime\n\n*** Variables ***\n"
        "${E2E_LANE_GPUS}    3\n${E2E_MAX_SECONDS}    7200\n\n*** Test Cases ***\nWait\n" + body
    )
    console = tmp_path / "console.txt"
    with console.open("w") as stdout:
        rc = robot.run(
            str(suite), pythonpath=[str(SPECS_DIR / "libraries")], output=None, report=None, log=None, stdout=stdout
        )
    assert rc == 0, console.read_text()


def _stall_clock(monkeypatch: pytest.MonkeyPatch, wall: float = 1000.0) -> list[float]:
    clock = [100.0]
    monkeypatch.setattr(GpuQuotaHeadroom.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(GpuQuotaHeadroom.time, "time", lambda: wall)
    return clock


HOLDER = {"id": "h", "name": "e2e-ci9-1-p1-holder", "description": "x", "quota": {"gpuCount": 3}}


def test_waiters_queued_behind_this_scenario_never_count_as_lane_progress(monkeypatch):
    # The holder never releases. Siblings keep queueing behind this scenario, minutes apart: none of
    # them can bring its turn, so the stall clock keeps running and the 30-minute stall can trip.
    clock = _stall_clock(monkeypatch)
    monkeypatch.setattr(GpuQuotaHeadroom, "_queued_since", 900.0)
    GpuQuotaHeadroom._note_lane_state({"data": [HOLDER]}, "aiwb", QUEUE_PREFIXES, "mine")
    later = []
    for minute, waiter in enumerate(("w1", "w2", "w3"), start=1):
        clock[0] = 100.0 + minute * 60
        later.append(_queued(waiter, f"e2e-ci9-{minute + 1}-p1-{waiter}", 1, since=900.0 + minute, seen=999.0))
        GpuQuotaHeadroom._note_lane_state({"data": [HOLDER, *later]}, "aiwb", QUEUE_PREFIXES, "mine")
    assert GpuQuotaHeadroom._lane_changed_at == 100.0


def test_a_scenario_queued_ahead_leaving_counts_as_lane_progress(monkeypatch):
    clock = _stall_clock(monkeypatch)
    monkeypatch.setattr(GpuQuotaHeadroom, "_queued_since", 900.0)
    ahead = _queued("a", "e2e-ci9-2-p1-ahead", 2, since=800.0, seen=999.0)
    GpuQuotaHeadroom._note_lane_state({"data": [HOLDER, ahead]}, "aiwb", QUEUE_PREFIXES, "mine")
    clock[0] = 200.0
    GpuQuotaHeadroom._note_lane_state({"data": [HOLDER]}, "aiwb", QUEUE_PREFIXES, "mine")
    assert GpuQuotaHeadroom._lane_changed_at == 200.0


def test_a_sibling_refreshing_its_queue_heartbeat_never_counts_as_lane_progress(monkeypatch):
    clock = _stall_clock(monkeypatch)
    ahead = _queued("a", "e2e-ci9-2-p1-ahead", 2, since=800.0, seen=990.0)
    GpuQuotaHeadroom._note_lane_state({"data": [HOLDER, ahead]}, "aiwb", QUEUE_PREFIXES, "mine")
    clock[0] = 200.0
    refreshed = _queued("a", "e2e-ci9-2-p1-ahead", 2, since=800.0, seen=999.0)
    GpuQuotaHeadroom._note_lane_state({"data": [HOLDER, refreshed]}, "aiwb", QUEUE_PREFIXES, "mine")
    assert GpuQuotaHeadroom._lane_changed_at == 100.0


def test_each_wait_starts_its_own_stall_clock(monkeypatch):
    # Two waits in one Robot process: the second must not inherit the first one's lane state or clock.
    clock = _stall_clock(monkeypatch)
    monkeypatch.setattr(GpuQuotaHeadroom, "_robot_variable", {}.get)
    GpuQuotaHeadroom.start_gpu_quota_wait("15 min")
    GpuQuotaHeadroom._note_lane_state({"data": [HOLDER]}, "aiwb", QUEUE_PREFIXES, "mine")
    clock[0] = 500.0
    GpuQuotaHeadroom.start_gpu_quota_wait("15 min")
    assert (GpuQuotaHeadroom._lane_state, GpuQuotaHeadroom._lane_changed_at) == (None, 500.0)
    GpuQuotaHeadroom._note_lane_state({"data": [HOLDER]}, "aiwb", QUEUE_PREFIXES, "mine")
    assert GpuQuotaHeadroom._lane_changed_at == 500.0


def test_a_fatal_or_timed_out_claim_is_not_retried(monkeypatch):
    attempts = []

    def claim(self, name, *args):
        attempts.append(name)
        raise ExecutionFailed("Test timeout 60 minutes exceeded.", test_timeout=True)

    monkeypatch.setattr(GpuQuotaHeadroom, "_robot_variable", {}.get)
    monkeypatch.setattr(BuiltIn, "run_keyword", claim)
    with pytest.raises(ExecutionFailed, match="timeout"):
        GpuQuotaHeadroom.keep_claiming_gpu_quota("1 sec", "0.01 sec", "30 min", "A claim")
    assert attempts == ["A claim"]


def test_without_a_lane_share_no_queue_mark_is_ever_written(tmp_path):
    _run(
        tmp_path,
        f"    {ACQUIRE}\n    Attempts should be    3    1\n    No description should have been written",
        held=2,
    )


def _lane_variables(monkeypatch: pytest.MonkeyPatch, share: str = "3") -> None:
    values = {"E2E_LANE_GPUS": share, "E2E_LANE": "aiwb", "E2E_LANE_PREFIXES": "aiwb=e2e-ci9-"}
    monkeypatch.setattr(GpuQuotaHeadroom, "_robot_variable", values.get)
    monkeypatch.setattr(GpuQuotaHeadroom.time, "time", lambda: 1000.0)


def test_a_project_that_already_holds_its_gpus_keeps_them_while_others_are_queued(monkeypatch):
    # A suite's shared project re-claims its 1-GPU quota for its next test while a 2-GPU scenario is
    # queued. It takes nothing from the queue, so it must not hand its GPUs back and evict its model.
    _lane_variables(monkeypatch)
    projects = {
        "data": [
            {"id": "mine", "name": "e2e-ci9-1-p1-aims", "description": "x", "quota": {"gpuCount": 1}},
            {"id": "other", "name": "e2e-ci9-2-p1-keys", "description": "x", "quota": {"gpuCount": 1}},
            _queued("big", "e2e-ci9-3-p1-big", 2, since=900.0, seen=999.0),
        ]
    }
    assert GpuQuotaHeadroom.lane_gpu_quota_shortfall(projects, "mine", 1, held_before_claim=1) == ""


def test_two_concurrent_growth_claims_never_take_a_queued_scenario_s_gpus(monkeypatch):
    # Two groups each just wrote a 1-GPU claim from nothing while a 2-GPU scenario is queued in a
    # 3-GPU lane. Their quotas now read 1, but those GPUs are new: the check after the write must
    # still leave room for the queued scenario, so both hand their claims back.
    _lane_variables(monkeypatch)
    projects = {
        "data": [
            {"id": "a", "name": "e2e-ci9-1-p1-a", "description": "x", "quota": {"gpuCount": 1}},
            {"id": "b", "name": "e2e-ci9-2-p1-b", "description": "x", "quota": {"gpuCount": 1}},
            _queued("big", "e2e-ci9-3-p1-big", 2, since=900.0, seen=999.0),
        ]
    }
    for own in ("a", "b"):
        assert "queued before it still need 2" in GpuQuotaHeadroom.lane_gpu_quota_shortfall(
            projects, own, 1, held_before_claim=0
        )


def test_a_project_growing_its_gpus_still_leaves_room_for_scenarios_queued_ahead(monkeypatch):
    _lane_variables(monkeypatch)
    projects = {
        "data": [
            {"id": "mine", "name": "e2e-ci9-1-p1-aims", "description": "x", "quota": {"gpuCount": 1}},
            {"id": "other", "name": "e2e-ci9-2-p1-keys", "description": "x", "quota": {"gpuCount": 1}},
            _queued("big", "e2e-ci9-3-p1-big", 2, since=900.0, seen=999.0),
        ]
    }
    assert "queued before it still need 2" in GpuQuotaHeadroom.lane_gpu_quota_shortfall(projects, "mine", 2)


RACE_FAKE_AIRM = """
import time


class _Response:
    def __init__(self, body):
        self._body = body

    def json(self):
        return self._body


class RaceAirm:
    \"\"\"A 3-GPU lane share where a sibling holds 1 GPU and a 2-GPU scenario queues between this
    claim's check and the check after its write.\"\"\"

    ROBOT_LIBRARY_SCOPE = "GLOBAL"

    def __init__(self):
        self.quota, self.reads, self.sets, self.description = 0, 0, [], "scenario project"

    def get_project(self, project_id, expected_status=None):
        quota = {"cpuMilliCores": 1, "memoryBytes": 1, "ephemeralStorageBytes": 1, "gpuCount": self.quota}
        return _Response({"clusterId": "c1", "description": self.description, "quota": quota})

    def update_project(self, project_id, project_data, expected_status=None):
        self.description = project_data["description"]

    def get_cluster(self, cluster_id, expected_status=None):
        return _Response({"availableResources": {"gpuCount": 100}, "allocatedResources": {"gpuCount": 0}})

    def get_projects(self, expected_status=None):
        self.reads += 1
        now = time.time()
        projects = [
            {"id": "p1", "name": "e2e-ci9-1-p1-mine", "description": self.description, "quota": {"gpuCount": self.quota}},
            {"id": "sib", "name": "e2e-ci9-2-p1-sib", "description": "x", "quota": {"gpuCount": 1}},
        ]
        if self.reads >= 2:
            mark = f"[lane-gpu-queue gpus=2 since={now - 60:.3f} seen={now:.3f}]"
            projects.append({"id": "big", "name": "e2e-ci9-3-p1-big", "description": mark, "quota": {"gpuCount": 0}})
        return _Response({"data": projects})

    def project_quota_is_set_to(self, gpu_count, cpu_milli_cores, memory_bytes):
        self.sets.append(int(gpu_count))
        self.quota = int(gpu_count)

    def quota_writes_should_be(self, *writes):
        assert self.sets == [int(w) for w in writes], self.sets
"""


def test_a_new_claim_is_handed_back_when_a_bigger_scenario_queued_before_its_write_was_checked(tmp_path):
    # The check before the write passes (1 held + 1 asked of 3). Then a 2-GPU scenario queues: the
    # check after the write must count the new GPU as growth, not as already held, and hand it back.
    (tmp_path / "RaceAirm.py").write_text(RACE_FAKE_AIRM)
    suite = tmp_path / "race.robot"
    suite.write_text(
        f"*** Settings ***\nResource    {HEADROOM_RESOURCE}\nLibrary     RaceAirm\n\n"
        "*** Variables ***\n${TEST_PROJECT_ID}    p1\n${E2E_LANE}    aiwb\n"
        "${E2E_LANE_PREFIXES}    aiwb=e2e-ci9-\n${E2E_LANE_GPUS}    3\n${GPU_QUOTA_CLAIM_BACKOFF}    0.01\n\n"
        "*** Test Cases ***\nClaim\n"
        "    The project keeps its GPUs for a deployment the suite reuses    svc-1    ns\n"
        "    Run Keyword And Expect Error    *queued before it still need 2*\n"
        "    ...    The project is given GPU quota    1    1000    1000\n"
        "    Quota writes should be    1    0\n"
    )
    console = tmp_path / "console.txt"
    with console.open("w") as stdout:
        rc = robot.run(
            str(suite),
            pythonpath=[str(tmp_path), str(SPECS_DIR / "libraries")],
            output=None,
            report=None,
            log=None,
            stdout=stdout,
        )
    assert rc == 0, console.read_text()


RETRY_RACE_FAKE_AIRM = (
    RACE_FAKE_AIRM.replace("class RaceAirm:", "class _Base:")
    + """


class RetryRaceAirm(_Base):
    \"\"\"The first claim is written, but the listing that should check it fails. By the retry a 2-GPU
    scenario has queued: the unchecked GPU must not count as one the project already held.\"\"\"

    def get_projects(self, expected_status=None):
        if self.reads == 1:
            self.reads += 1
            raise AssertionError("GET /projects returned 503")
        return _Base.get_projects(self, expected_status)
"""
)


def test_a_retry_after_an_unchecked_write_still_leaves_room_for_scenarios_queued_ahead(tmp_path):
    (tmp_path / "RetryRaceAirm.py").write_text(RETRY_RACE_FAKE_AIRM)
    suite = tmp_path / "retry_race.robot"
    suite.write_text(
        f"*** Settings ***\nResource    {HEADROOM_RESOURCE}\nLibrary     RetryRaceAirm\n\n"
        "*** Variables ***\n${TEST_PROJECT_ID}    p1\n${E2E_LANE}    aiwb\n"
        "${E2E_LANE_PREFIXES}    aiwb=e2e-ci9-\n${E2E_LANE_GPUS}    3\n${GPU_QUOTA_CLAIM_BACKOFF}    0.01\n"
        "${GPU_QUOTA_HEADROOM_WAIT}    0.5 sec\n${GPU_QUOTA_HEADROOM_POLL}    0.05 sec\n${GPU_QUOTA_SETTLE_WAIT}    0.1 sec\n\n"
        "*** Test Cases ***\nClaim\n"
        "    The project keeps its GPUs for a deployment the suite reuses    svc-1    ns\n"
        "    Run Keyword And Expect Error    *queued before it still need 2*\n"
        "    ...    The project is given GPU quota once the cluster can grant it    1    1000    1000\n"
        "    Quota writes should be    1    0\n"
    )
    console = tmp_path / "console.txt"
    with console.open("w") as stdout:
        rc = robot.run(
            str(suite),
            pythonpath=[str(tmp_path), str(SPECS_DIR / "libraries")],
            output=None,
            report=None,
            log=None,
            stdout=stdout,
        )
    assert rc == 0, console.read_text()


TWO_WAIT_FAKE_AIRM = (
    RACE_FAKE_AIRM.replace("class RaceAirm:", "class _Base:")
    + """


class TwoWaitAirm(_Base):
    \"\"\"In the first wait the claim is written, but every listing that would check it fails until the
    wait gives up. In the second wait a 2-GPU scenario is queued.\"\"\"

    def __init__(self):
        super().__init__()
        self.second_wait = False

    def the_second_wait_begins(self):
        self.second_wait = True
        self.reads = max(self.reads, 1)

    def get_projects(self, expected_status=None):
        if not self.second_wait and self.reads >= 1:
            raise AssertionError("GET /projects returned 503")
        return _Base.get_projects(self, expected_status)
"""
)


def test_a_claim_left_unchecked_by_a_failed_wait_is_not_counted_as_held_by_the_next(tmp_path):
    # The first wait ends with a written but unchecked 1-GPU claim. The next wait on the same project,
    # with a 2-GPU scenario queued, must hand it back rather than keep it as if it had been held.
    (tmp_path / "TwoWaitAirm.py").write_text(TWO_WAIT_FAKE_AIRM)
    suite = tmp_path / "two_waits.robot"
    wait = "The project is given GPU quota once the cluster can grant it    1    1000    1000"
    suite.write_text(
        f"*** Settings ***\nResource    {HEADROOM_RESOURCE}\nLibrary     TwoWaitAirm\n\n"
        "*** Variables ***\n${TEST_PROJECT_ID}    p1\n${E2E_LANE}    aiwb\n"
        "${E2E_LANE_PREFIXES}    aiwb=e2e-ci9-\n${E2E_LANE_GPUS}    3\n${GPU_QUOTA_CLAIM_BACKOFF}    0.01\n"
        "${GPU_QUOTA_HEADROOM_WAIT}    0.3 sec\n${GPU_QUOTA_HEADROOM_POLL}    0.05 sec\n${GPU_QUOTA_SETTLE_WAIT}    0.1 sec\n\n"
        "*** Test Cases ***\nClaim\n"
        "    The project keeps its GPUs for a deployment the suite reuses    svc-1    ns\n"
        f"    Run Keyword And Expect Error    *503*    {wait}\n"
        "    Quota writes should be    1\n"
        "    The second wait begins\n"
        f"    Run Keyword And Expect Error    *queued before it still need 2*    {wait}\n"
        "    Quota writes should be    1    0\n"
    )
    console = tmp_path / "console.txt"
    with console.open("w") as stdout:
        rc = robot.run(
            str(suite),
            pythonpath=[str(tmp_path), str(SPECS_DIR / "libraries")],
            output=None,
            report=None,
            log=None,
            stdout=stdout,
        )
    assert rc == 0, console.read_text()


HELD_FAKE_AIRM = (
    RACE_FAKE_AIRM.replace("class RaceAirm:", "class _Base:")
    + """


class HeldAirm(_Base):
    \"\"\"A sibling holds 1 GPU of a 3-GPU share; a 2-GPU scenario queues only once asked to.\"\"\"

    def __init__(self):
        super().__init__()
        self.queued = False

    def a_bigger_scenario_queues(self):
        self.queued = True

    def get_projects(self, expected_status=None):
        self.reads += 1
        projects = [
            {"id": "p1", "name": "e2e-ci9-1-p1-mine", "description": self.description, "quota": {"gpuCount": self.quota}},
            {"id": "sib", "name": "e2e-ci9-2-p1-sib", "description": "x", "quota": {"gpuCount": 1}},
        ]
        if self.queued:
            now = time.time()
            mark = f"[lane-gpu-queue gpus=2 since={now - 60:.3f} seen={now:.3f}]"
            projects.append({"id": "big", "name": "e2e-ci9-3-p1-big", "description": mark, "quota": {"gpuCount": 0}})
        return _Response({"data": projects})
"""
)


def test_a_checked_claim_is_kept_when_the_next_scenario_re_claims_it_while_others_queue(tmp_path):
    # A suite's project gets its GPU, then a 2-GPU scenario queues, then the suite's next test claims
    # the same GPU again: it already holds it, so it keeps it instead of handing it back.
    (tmp_path / "HeldAirm.py").write_text(HELD_FAKE_AIRM)
    suite = tmp_path / "held.robot"
    wait = "The project is given GPU quota once the cluster can grant it    1    1000    1000"
    suite.write_text(
        f"*** Settings ***\nResource    {HEADROOM_RESOURCE}\nLibrary     HeldAirm\n\n"
        "*** Variables ***\n${TEST_PROJECT_ID}    p1\n${E2E_LANE}    aiwb\n"
        "${E2E_LANE_PREFIXES}    aiwb=e2e-ci9-\n${E2E_LANE_GPUS}    3\n${GPU_QUOTA_CLAIM_BACKOFF}    0.01\n"
        "${GPU_QUOTA_HEADROOM_WAIT}    0.3 sec\n${GPU_QUOTA_HEADROOM_POLL}    0.05 sec\n\n"
        "*** Test Cases ***\nClaim\n"
        "    The project keeps its GPUs for a deployment the suite reuses    svc-1    ns\n"
        f"    {wait}\n"
        "    A bigger scenario queues\n"
        f"    {wait}\n"
        "    Quota writes should be    1    1\n"
    )
    console = tmp_path / "console.txt"
    with console.open("w") as stdout:
        rc = robot.run(
            str(suite),
            pythonpath=[str(tmp_path), str(SPECS_DIR / "libraries")],
            output=None,
            report=None,
            log=None,
            stdout=stdout,
        )
    assert rc == 0, console.read_text()


FULL_SHARE_FAKE_AIRM = (
    HELD_FAKE_AIRM.replace("class HeldAirm(_Base):", "class FullShareAirm(_Base):")
    .replace('"quota": {"gpuCount": 1}},\n        ]', '"quota": {"gpuCount": 0}},\n        ]')
    .replace("gpus=2 since", "gpus=3 since")
)
FULL_SHARE_FAKE_AIRM += """

    aim_deleted = False

    def the_shared_aim_is_deleted(self):
        self.aim_deleted = True

    def get_aim_service(self, service_id, namespace, expected_status=None):
        status = 404 if self.aim_deleted else 200
        body = {"detail": "not found"} if self.aim_deleted else {"id": service_id, "status": {"status": "Running"}}
        return type("AimResponse", (), {"status_code": status, "json": lambda self: body})()
"""


def _run_full_share_suite(tmp_path: Path, steps: str) -> None:
    (tmp_path / "FullShareAirm.py").write_text(FULL_SHARE_FAKE_AIRM)
    suite = tmp_path / "full_share.robot"
    prune = _resource_keyword_source(AIMS_RESOURCE, "The project's removed suite deployments stop keeping its GPUs")
    suite.write_text(
        f"*** Settings ***\nResource    {HEADROOM_RESOURCE}\nLibrary     FullShareAirm\n\n"
        "*** Variables ***\n${TEST_PROJECT_ID}    p1\n${E2E_LANE}    aiwb\n"
        "${E2E_LANE_PREFIXES}    aiwb=e2e-ci9-\n${E2E_LANE_GPUS}    3\n${GPU_QUOTA_CLAIM_BACKOFF}    0.01\n"
        "${GPU_QUOTA_HEADROOM_WAIT}    0.3 sec\n${GPU_QUOTA_HEADROOM_POLL}    0.05 sec\n${GPU_QUOTA_SETTLE_WAIT}    0.1 sec\n\n"
        "*** Test Cases ***\nClaim\n" + steps + f"\n*** Keywords ***\n{prune}"
    )
    console = tmp_path / "console.txt"
    with console.open("w") as stdout:
        rc = robot.run(
            str(suite),
            pythonpath=[str(tmp_path), str(SPECS_DIR / "libraries")],
            output=None,
            report=None,
            log=None,
            stdout=stdout,
        )
    assert rc == 0, console.read_text()


def _resource_keyword_source(resource: Path, name: str) -> str:
    """The keyword's definition exactly as the resource file has it, to run its real body against a fake."""
    lines = resource.read_text().splitlines()
    start = lines.index(name)
    end = next((i for i in range(start + 1, len(lines)) if lines[i] and not lines[i][0].isspace()), len(lines))
    return "\n".join(lines[start:end]).rstrip() + "\n"


FULL_SHARE_WAIT = "The project is given GPU quota once the cluster can grant it    1    1000    1000"


def test_a_project_without_a_suite_deployment_hands_its_gpu_back_to_a_queued_full_share_scenario(tmp_path):
    # A suite whose tests each deploy and clean up their own model holds 1 GPU between tests. A scenario
    # needing the lane's whole share queues: the suite's next claim must wait its turn and hand the GPU
    # back, or the full-share scenario starves until the suite ends.
    _run_full_share_suite(
        tmp_path,
        f"    {FULL_SHARE_WAIT}\n"
        "    A bigger scenario queues\n"
        f"    Run Keyword And Expect Error    *queued before it still need 3*    {FULL_SHARE_WAIT}\n"
        "    Quota writes should be    1    0\n",
    )


def test_a_project_with_a_suite_deployment_keeps_its_gpu_while_a_full_share_scenario_queues(tmp_path):
    _run_full_share_suite(
        tmp_path,
        "    The project keeps its GPUs for a deployment the suite reuses    svc-1    ns\n"
        f"    {FULL_SHARE_WAIT}\n"
        "    A bigger scenario queues\n"
        f"    {FULL_SHARE_WAIT}\n"
        "    Quota writes should be    1    1\n",
    )


def test_once_the_suite_removes_its_deployments_the_project_waits_its_turn_again(tmp_path):
    _run_full_share_suite(
        tmp_path,
        "    The project keeps its GPUs for a deployment the suite reuses    svc-1    ns\n"
        f"    {FULL_SHARE_WAIT}\n"
        "    No project keeps its GPUs for a deployment the suite reuses\n"
        "    A bigger scenario queues\n"
        f"    Run Keyword And Expect Error    *queued before it still need 3*    {FULL_SHARE_WAIT}\n"
        "    Quota writes should be    1    0\n",
    )


def test_a_project_whose_shared_aim_was_deleted_waits_its_turn_again(tmp_path):
    # A test deletes the suite's shared AIM; the next test re-claims the GPU the project still holds before
    # deploying again. Nothing runs on it any more, so the claim waits behind the queued full-share scenario.
    _run_full_share_suite(
        tmp_path,
        "    The project keeps its GPUs for a deployment the suite reuses    svc-1    ns\n"
        f"    {FULL_SHARE_WAIT}\n"
        "    The shared AIM is deleted\n"
        "    A bigger scenario queues\n"
        "    The project's removed suite deployments stop keeping its GPUs\n"
        f"    Run Keyword And Expect Error    *queued before it still need 3*    {FULL_SHARE_WAIT}\n"
        "    Quota writes should be    1    0\n",
    )


def test_a_project_whose_shared_aim_still_runs_keeps_its_gpu_across_the_check(tmp_path):
    _run_full_share_suite(
        tmp_path,
        "    The project keeps its GPUs for a deployment the suite reuses    svc-1    ns\n"
        f"    {FULL_SHARE_WAIT}\n"
        "    A bigger scenario queues\n"
        "    The project's removed suite deployments stop keeping its GPUs\n"
        f"    {FULL_SHARE_WAIT}\n"
        "    Quota writes should be    1    1\n",
    )


@pytest.mark.parametrize(
    ("status_code", "body", "gone"),
    [
        (404, {"detail": "not found"}, True),
        (200, {"status": {"status": "Deleted"}}, True),
        (200, {"status": {"status": "Running"}}, False),
        (200, {"status": {"status": "Starting"}}, False),
        (200, {"status": None}, False),
        (503, {"detail": "unavailable"}, False),
    ],
    ids=["not-found", "deleted", "running", "starting", "no-status", "server-error"],
)
def test_only_a_deployment_that_is_gone_or_deleted_stops_protecting_the_project(status_code, body, gone):
    response = type("Response", (), {"status_code": status_code, "json": lambda self: body})()
    assert GpuQuotaHeadroom.deployment_is_gone(response) is gone


def test_every_aim_quota_claim_first_drops_deleted_shared_aims():

    prune = robot_guards.normalize("The project's removed suite deployments stop keeping its GPUs")
    claim = next(
        found
        for file, name, kind, found in _gpu_quota_sites()
        if kind == "keyword" and name == "Set project quota for model GPU count"
    )
    called = [robot_guards.normalize(robot_guards.without_bdd_prefix(call.keyword)) for call in claim]
    assert called[0] == prune, called


def test_only_the_shared_aim_deployment_protects_a_project_s_held_gpus():
    """The shared AIM deployments mark their project, and the suite's deployment removal ends the mark.

    Without the mark the suite's re-claims would hand back the GPUs its reused AIM runs on; without the
    removal the mark would outlive the suite and let a later suite in the same project skip the queue.
    """

    keep = robot_guards.normalize("The project keeps its GPUs for a deployment the suite reuses")
    drop = robot_guards.normalize("No project keeps its GPUs for a deployment the suite reuses")
    calls = {
        name: {robot_guards.normalize(robot_guards.without_bdd_prefix(call.keyword)) for call in found}
        for file, name, kind, found in _gpu_quota_sites()
        if kind == "keyword" and file != HEADROOM_RESOURCE.name
    }
    keepers = sorted(name for name, called in calls.items() if keep in called)
    droppers = sorted(name for name, called in calls.items() if drop in called)
    assert keepers == [
        "AIM deployment without custom deployment name is running",
        "An AIM is ensured deployed and running",
    ], keepers
    assert droppers == ["AIM deployments created by this suite are removed"], droppers
