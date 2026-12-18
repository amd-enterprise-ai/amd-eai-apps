# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT
"""Black-box Robot keywords for the preflight fixers: run the shipped CLI against a stateful fake cluster.

kubectl is fake_cluster.py; GitHub, Keycloak and the AIRM API are one local HTTP stub over the same state
file, so a project deleted through AIRM is gone from the next kubectl read, as on a real cluster.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from robot.api.deco import keyword, library

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fake_cluster as fc  # noqa: E402

_FINISHED_RUN = "42550147951"
_RUNNING_RUN = "43002161375"
# The lock owner the nightly holds the cluster as while it repairs it.
_OWNER = "preflight-fix-43100000000-1"
# The lock owner the end-of-slot job holds the cluster as while it puts GitHub runners back.
_RESTORE_OWNER = "restore-github-runners-43100000001-1"
# What another workload's autoscaler sizes once it has taken the name of the runners' autoscaler.
_OTHER_TARGET = {"scaleTargetRef": {"apiVersion": "apps/v1", "kind": "Deployment", "name": "batch-worker"}}


@library(scope="TEST")
class PreflightFix:
    def __init__(self) -> None:
        # parents[2] is this suite; the fixers it drives are CI tooling rather than part of the
        # skill it is named for, so they live under .github/ with the workflow that runs them.
        suite = Path(__file__).resolve().parents[2]
        self._repo = suite.parents[2]
        self._suite = suite
        self._temp: Path | None = None
        self._server: ThreadingHTTPServer | None = None
        self._result: subprocess.CompletedProcess[str] | None = None
        self._report: dict[str, Any] | None = None
        self._names: dict[str, str] = {}
        self._keep_gpu_quota: list[str] = []

    # ---- state

    def _edit(self, change: Any) -> None:
        path = self._state_path()
        state = json.loads(path.read_text())
        change(state)
        path.write_text(json.dumps(state))

    def _state(self) -> dict[str, Any]:
        return json.loads(self._state_path().read_text())

    # ---- Given

    def _state_path(self) -> Path:
        return self._new_state() if self._temp is None else self._temp / "state.json"

    def _new_state(self) -> Path:
        self._temp = Path(tempfile.mkdtemp(prefix="preflight-fix-"))
        state = fc.healthy_state()
        # The nightly takes the cluster lock before it repairs anything; a scenario may hand it to another lane.
        fc.hold_lock(state, _OWNER, int(time.time()) + 1800)
        path = self._temp / "state.json"
        path.write_text(json.dumps(state))
        return path

    @keyword("a test cluster with nothing to repair")
    def healthy(self) -> None:
        self._state_path()

    @keyword("object storage whose masters have lost their leader")
    def lost_leader(self) -> None:
        self._edit(fc.lose_raft_leader)

    @keyword("a finished nightly that left its test project behind")
    def finished_leftovers(self) -> None:
        self._edit(lambda s: self._names.__setitem__("finished", fc.add_run_leftovers(s, _FINISHED_RUN, "completed")))

    @keyword("shared storage whose volume driver on another node is not replaced after a restart")
    def csi_never_replaced(self) -> None:
        self._edit(fc.add_csi_plugin_that_is_never_replaced)

    @keyword("a finished nightly whose test project still serves a model on GPUs")
    def finished_serving(self) -> None:
        def add(s: dict[str, Any]) -> None:
            name = fc.add_run_leftovers(s, _FINISHED_RUN, "completed")
            fc.add_running_predictor(s, name, gpus=2)
            self._names["finished"] = name
        self._edit(add)

    @keyword("a nightly that is still running with its test project")
    def running_leftovers(self) -> None:
        self._edit(lambda s: self._names.__setitem__("running", fc.add_run_leftovers(s, _RUNNING_RUN, "in_progress", suffix="proj-a")))

    @keyword("a queue entry for a finished nightly whose namespace is gone")
    def orphan_queue_entry(self) -> None:
        def change(state: dict[str, Any]) -> None:
            name = f"e2e-ci{_FINISHED_RUN}-orphan"
            state["github_runs"][_FINISHED_RUN] = "completed"
            state["queue_config"]["clusterQueues"].append({"name": name, "namespaces": [name]})
            state["queue_config"]["status"] = "FAILED"
            self._names["orphan"] = name
        self._edit(change)

    @keyword("an unverified restore snapshot of a finished nightly that the cluster already matches")
    def matching_snapshot(self) -> None:
        def change(state: dict[str, Any]) -> None:
            state["github_runs"][_FINISHED_RUN] = "completed"
            self._names["snapshot"] = fc.add_unverified_snapshot(state, f"{_FINISHED_RUN}-1", image="registry.example.com/airm-api:other-slot")
        self._edit(change)

    @keyword("an unverified restore snapshot of a finished nightly that the cluster does not match")
    def mismatching_snapshot(self) -> None:
        def change(state: dict[str, Any]) -> None:
            state["github_runs"][_FINISHED_RUN] = "completed"
            self._names["snapshot"] = fc.add_unverified_snapshot(state, f"{_FINISHED_RUN}-1", sources_match=False)
        self._edit(change)

    @keyword("another project of the same name on a different cluster")
    def foreign_twin(self) -> None:
        self._edit(lambda s: fc.add_foreign_project(s, self._names["leftover"]))

    @keyword("a finished nightly that left only its namespace behind")
    def finished_namespace_only(self) -> None:
        self._edit(lambda s: self._names.__setitem__("leftover", fc.add_run_leftovers(s, _FINISHED_RUN, "completed", with_project=False)))

    @keyword("services that are still rolling out after a finished nightly's restore")
    def unsettled_restore(self) -> None:
        def change(state: dict[str, Any]) -> None:
            state["github_runs"][_FINISHED_RUN] = "completed"
            self._names["snapshot"] = fc.add_unverified_snapshot(state, f"{_FINISHED_RUN}-1")
            fc.unsettle(state, "airm")
        self._edit(change)

    @keyword("services whose restore the deployer has not yet checked after a finished nightly")
    def stale_comparison(self) -> None:
        def change(state: dict[str, Any]) -> None:
            state["github_runs"][_FINISHED_RUN] = "completed"
            self._names["snapshot"] = fc.add_unverified_snapshot(state, f"{_FINISHED_RUN}-1")
            fc.compare_stale_source(state, "aiwb")
        self._edit(change)

    @keyword("a finished nightly whose test project outlived its namespace")
    def orphan_project(self) -> None:
        self._edit(lambda s: self._names.__setitem__("orphan_project", fc.add_finished_run_project(s, _FINISHED_RUN)))

    @keyword("shared storage whose volume driver on a node has stopped serving")
    def csi_down(self) -> None:
        self._edit(fc.break_csi_plugin)

    @keyword("shared storage that cannot mount a new volume for no known reason")
    def rwx_broken(self) -> None:
        self._edit(fc.break_rwx_without_cause)

    @keyword("a finished nightly whose shared volume server keeps crashing")
    def finished_share(self) -> None:
        def change(state: dict[str, Any]) -> None:
            name = fc.add_run_leftovers(state, _FINISHED_RUN, "completed")
            fc.add_stuck_share_manager(state, "pvc-finished", name)
            self._names["share"] = "pvc-finished"
        self._edit(change)

    @keyword("another workload whose shared volume server keeps crashing")
    def other_share(self) -> None:
        self._edit(lambda s: fc.add_stuck_share_manager(s, "pvc-team-volume", "demo"))
        self._names["other volume"] = "pvc-team-volume"

    @keyword("a platform the repair cannot sign in to")
    def sign_in_down(self) -> None:
        self._edit(lambda s: s.__setitem__("sign_in_down", True))

    @keyword("a team's tool holding a GPU outside any project")
    def gpu_outside_project(self) -> None:
        self._edit(lambda s: fc.add_workload(s, "tools", [("apps/v1", "Deployment", "editor"), ("apps/v1", "ReplicaSet", "editor-1"),
                                                          ("v1", "Pod", "editor-1-a")], gpus=1))

    @keyword("a user project serving a model and queueing a job")
    def busy_project(self) -> None:
        def change(state: dict[str, Any]) -> None:
            fc.add_project_namespace(state, "team")
            fc.add_workload(state, "team", [("aim.example.com/v1", "AIMService", "chat"), ("apps/v1", "Deployment", "chat-predictor"),
                                            ("v1", "Pod", "chat-predictor-a")], gpus=2)
            fc.add_workload(state, "team", [("batch/v1", "Job", "train"), ("kueue.x-k8s.io/v1beta1", "Workload", "job-train")])
        self._edit(change)

    @keyword("a shared model cache refreshing itself in a user project")
    def refreshing_cache(self) -> None:
        def change(state: dict[str, Any]) -> None:
            fc.add_project_namespace(state, "workspace")
            fc.add_profile_cache(state, "workspace", "shared-cache")
            [model, *jobs] = fc.add_workload(state, "workspace", [("aim.eai.amd.com/v1alpha1", "AIMArtifact", "shared-model"),
                                                                  ("batch/v1", "Job", "shared-model-refresh"),
                                                                  ("v1", "Pod", "shared-model-refresh-a")])
            model["metadata"]["labels"] = {"aim.eai.amd.com/profile-cache.name": "shared-cache"}
            # Its controller downloads the whole model again the moment it is deleted.
            model["rebuilt"] = jobs
        self._edit(change)

    @keyword("a one-off model download in a user project")
    def one_off_download(self) -> None:
        def change(state: dict[str, Any]) -> None:
            fc.add_project_namespace(state, "workspace")
            fc.add_workload(state, "workspace", [("aim.eai.amd.com/v1alpha1", "AIMArtifact", "one-off"),
                                                 ("batch/v1", "Job", "one-off-download"), ("v1", "Pod", "one-off-download-a")])
        self._edit(change)

    @keyword("a nightly that is still running a model on GPUs")
    def running_model(self) -> None:
        def change(state: dict[str, Any]) -> None:
            name = fc.add_run_leftovers(state, _RUNNING_RUN, "in_progress", suffix="proj-a")
            state["namespace_labels"][name] = f"p-{name}"
            fc.add_workload(state, name, [("apps/v1", "Deployment", "aim"), ("v1", "Pod", "aim-a")], gpus=1)
            self._names["running"] = name
        self._edit(change)

    @keyword("a user project reserving GPUs while nothing runs in it")
    def idle_quota(self) -> None:
        def change(state: dict[str, Any]) -> None:
            fc.add_project_namespace(state, "team")
            state["airm_projects"][-1]["gpus"] = 2
        self._edit(change)

    @keyword("the nightly's quota window managing that project")
    def quota_window(self) -> None:
        self._keep_gpu_quota.append("team")

    @keyword("a nightly that is still running with GPUs reserved for its test project")
    def running_quota(self) -> None:
        def change(state: dict[str, Any]) -> None:
            name = fc.add_run_leftovers(state, _RUNNING_RUN, "in_progress", suffix="proj-a")
            state["namespace_labels"][name] = f"p-{name}"
            state["airm_projects"][-1]["gpus"] = 1
            self._names["running"] = name
        self._edit(change)

    @keyword("GitHub runners holding GPUs in their own project")
    def github_runners(self) -> None:
        def change(state: dict[str, Any]) -> None:
            fc.add_project_namespace(state, "ci-runners")
            state["airm_projects"][-1]["gpus"] = 2
            fc.add_github_runner(state, "ci-runners", "github-runner", replicas=2)
            # The nightly's slot is the current one while it repairs the cluster.
            hour = time.gmtime().tm_hour
            fc.set_slots(state, f"nightly={(hour - 1) % 24:02d}:00-{(hour + 2) % 24:02d}:00")
        self._edit(change)

    @keyword("GitHub runners sized by their own autoscaler")
    def autoscaled_github_runners(self) -> None:
        self.github_runners()

        def change(state: dict[str, Any]) -> None:
            [scaled_object, hpa] = fc.add_workload(state, "ci-runners", [("keda.sh/v1alpha1", "ScaledObject", "github-runner"),
                                                                     ("autoscaling/v2", "HorizontalPodAutoscaler", "keda-hpa-github-runner")])
            scaled_object["spec"] = {"scaleTargetRef": {"name": "github-runner", "kind": "StatefulSet"}}
            hpa["spec"] = {"scaleTargetRef": {"apiVersion": "apps/v1", "kind": "StatefulSet", "name": "github-runner"}}
        self._edit(change)

    @keyword("an opted-in developer workload sharing that project with its own GPU")
    def opted_in_shared_workload(self) -> None:
        def change(state: dict[str, Any]) -> None:
            project = next(p for p in state["airm_projects"] if p["name"] == "ci-runners")
            project["gpus"] = project.get("gpus", 0) + 1
            fc.add_opt_in_workload(state, "ci-runners", "dev-workspace", kind="Deployment", replicas=1, gpus=1)
        self._edit(change)

    @keyword("an opted-in developer workload holding a GPU in its own project")
    def opted_in_own_project(self) -> None:
        def change(state: dict[str, Any]) -> None:
            fc.add_project_namespace(state, "dev-project")
            state["airm_projects"][-1]["gpus"] = 1
            fc.add_opt_in_workload(state, "dev-project", "dev-workspace", kind="Deployment", replicas=1, gpus=1)
            hour = time.gmtime().tm_hour
            fc.set_slots(state, f"nightly={(hour - 1) % 24:02d}:00-{(hour + 2) % 24:02d}:00")
        self._edit(change)

    @keyword("an unopted workload in another user project")
    def unopted_user_workload(self) -> None:
        def change(state: dict[str, Any]) -> None:
            fc.add_project_namespace(state, "other-team")
            state["airm_projects"][-1]["gpus"] = 1
            fc.add_opt_in_workload(state, "other-team", "scratch", kind="Deployment", replicas=1, gpus=1, label_value=None)
        self._edit(change)

    @keyword("a GPU holder whose controller keeps bringing it back")
    def stubborn_gpu(self) -> None:
        self._edit(lambda s: fc.add_workload(s, "tools", [("v1", "Pod", "stubborn")], gpus=1, respawns=True))

    @keyword("another nightly lane holding the cluster")
    def lock_held(self) -> None:
        self._edit(lambda s: fc.hold_lock(s, f"e2e-tests-{_RUNNING_RUN}-1-airm-tests", int(time.time()) + 3600))

    # ---- When

    @keyword("the nightly repairs the cluster before its health check")
    def run_fixers(self) -> None:
        self._run([])

    @keyword("the nightly repairs the cluster and judges its health")
    def run_and_judge(self) -> None:
        self._run([])
        assert self._temp is not None
        # The checks themselves pass; only what the repair reports can hold the run back here.
        checker = self._temp / "checker.json"
        checker.write_text(json.dumps({"overall": "ok", "checks": []}))
        verdict = self._temp / "health.json"
        gate = self._repo / "tooling" / "nightly_health.py"
        subprocess.run([sys.executable, str(gate), str(checker), str(verdict), "--checker-exit", "0",
                        "--repairs", str(self._temp / "report.json")], capture_output=True, text=True, timeout=60)
        self._verdict = json.loads(verdict.read_text())

    @keyword("the nightly's slot ends")
    def slot_ends(self) -> None:
        hour = time.gmtime().tm_hour
        self._edit(lambda s: fc.set_slots(s, f"nightly={(hour - 3) % 24:02d}:00-{(hour - 1) % 24:02d}:00,"
                                             f"day={(hour - 1) % 24:02d}:00-{(hour - 3) % 24:02d}:00"))

    @keyword("the nightly is cut off")
    def cut_off(self) -> None:
        # Its lanes never ran and nothing after the repairs happened; only the lock it held is gone.
        self._edit(lambda s: s.__setitem__("lock", None))

    @keyword("the end of the slot puts the GitHub runners back")
    def put_back(self) -> None:
        self._before_restore = [c for c in self._state()["changes"]]
        # The end-of-slot job holds the cluster lock under its own name.
        self._edit(lambda s: fc.hold_lock(s, _RESTORE_OWNER, int(time.time()) + 1800))
        self._run(["--only", "restore-github-runners"], owner=_RESTORE_OWNER)

    @keyword("the post-slot restore runs")
    def run_post_slot_restore(self) -> None:
        self.put_back()

    @keyword("another workload's autoscaler takes the name of the runners' autoscaler")
    def autoscaler_name_taken(self) -> None:
        def change(state: dict[str, Any]) -> None:
            [other] = fc.add_workload(state, "ci-runners", [("keda.sh/v1alpha1", "ScaledObject", "github-runner")])
            other["spec"] = _OTHER_TARGET
        self._edit(change)

    @keyword("the operator previews the repairs")
    def run_dry(self) -> None:
        self._run(["--dry-run"])

    def _run(self, extra: list[str], owner: str = _OWNER) -> None:
        state = self._state_path()
        assert self._temp is not None
        kubectl = self._temp / "kubectl"
        kubectl.write_text(f"#!/bin/sh\nexec {sys.executable} {Path(fc.__file__)} \"$@\"\n")
        kubectl.chmod(0o755)
        url = self._serve(state)
        report = self._temp / "report.json"
        env = {
            **os.environ,
            "PATH": f"{self._temp}{os.pathsep}{os.environ.get('PATH', '')}",
            "FAKE_CLUSTER_STATE": str(state),
            "GITHUB_REPOSITORY": "owner/repo",
            "GITHUB_TOKEN": "token",
            "GITHUB_API_URL": url,
            # AIRM and Keycloak are left to their cluster Service names, as in CI, and reached through
            # the fake kubectl's port-forward to the stub.
            "AIRM_API_URL": "",
            "KEYCLOAK_SERVER_URL": "",
            "FAKE_FORWARD_PORT": url.rsplit(":", 1)[1],
            "PREFLIGHT_PROBE_SECONDS": "20",
            "PREFLIGHT_POD_READY_SECONDS": "20",
            "PREFLIGHT_RESET_SECONDS": "20",
        }
        script = self._repo / ".github" / "scripts" / "preflight_fix.py"
        keep = [arg for name in self._keep_gpu_quota for arg in ("--keep-gpu-quota", name)]
        self._result = subprocess.run([sys.executable, str(script), "--json", str(report), "--lock-owner", owner, "--slot", "nightly", *keep, *extra],
                                      capture_output=True, text=True, env=env, timeout=120)
        self._report = json.loads(report.read_text()) if report.exists() else None

    def _serve(self, state_path: Path) -> str:
        lock = threading.Lock()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def _answer(self, code: int, body: Any) -> None:
                payload = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def _handle(self) -> None:
                with lock:
                    cluster = fc.FakeCluster(json.loads(state_path.read_text()))
                    if "/actions/runs/" in self.path:
                        status = cluster.state["github_runs"].get(self.path.rsplit("/", 1)[1])
                        code, body = (200, {"status": status}) if status else (404, {"message": "Not Found"})
                    elif self.path.endswith("/openid-connect/token"):
                        code, body = (503, {"error": "unavailable"}) if cluster.state.get("sign_in_down") else (200, {"access_token": "token"})
                    elif self.command == "GET" and self.path == "/v1/projects":
                        code, body = 200, {"data": cluster.airm_projects()}
                    elif self.command == "PUT" and self.path.startswith("/v1/projects/"):
                        sent = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                        code, body = cluster.airm_put(self.path.rsplit("/", 1)[1], sent), {}
                    elif self.command == "DELETE" and self.path.startswith("/v1/projects/"):
                        code, body = cluster.airm_delete(self.path.rsplit("/", 1)[1]), {}
                    else:
                        code, body = 404, {"message": f"unmodelled {self.command} {self.path}"}
                    state_path.write_text(json.dumps(cluster.state))
                if "Content-Length" in self.headers and self.command != "PUT":
                    self.rfile.read(int(self.headers["Content-Length"]))
                self._answer(code, body)

            do_GET = do_POST = do_PUT = do_DELETE = _handle

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    # ---- Then

    def _output(self) -> str:
        return (self._result.stdout + self._result.stderr) if self._result else ""

    def _ran(self) -> None:
        # A crash or a refusal to run leaves no report; every outcome below needs the repair to have finished.
        assert self._result is not None and self._report is not None, f"the repair did not finish:\n{self._output()}"
        assert self._result.returncode == 0, f"the repair reported a failure:\n{self._output()}"

    @keyword("the cluster should not have been changed")
    def unchanged(self) -> None:
        assert self._result is not None and self._result.returncode == 0, f"the repair did not finish cleanly:\n{self._output()}"
        changes = self._state()["changes"]
        assert not changes, f"the cluster was changed: {changes}"

    @keyword("the repair should name ${what} as left in place")
    def names_kept(self, what: str) -> None:
        # Leaving a fault alone must be a decision the repair reports, not a fault it never looked at: the
        # operator reads this line to learn why the health check still fails.
        assert self._report is not None, f"the repair did not finish:\n{self._output()}"
        detail = " ".join(f["detail"] for f in self._report["fixers"])
        needle = {
            "the other lane": f"e2e-tests-{_RUNNING_RUN}-1-airm-tests",
            "the restore snapshot": self._names.get("snapshot", "?"),
            "the leftovers": self._names.get("finished", "?"),
            "the lost leader": "seaweed-master",
            "the other workload's volume": self._names.get("other volume", "?"),
        }[what]
        assert needle in detail or needle in self._output(), f"{needle!r} is not named:\n{self._output()}"

    @keyword("object storage should have a leader again")
    def has_leader(self) -> None:
        self._ran()
        state = self._state()
        masters = fc.masters(state)
        assert all(p["ready"] for p in state["seaweed"]["pods"]), state["seaweed"]["pods"]
        assert len({p["leader"] for p in masters}) == 1 and all(p["leader"] for p in masters), masters

    @keyword("a new shared volume should mount again")
    def rwx_mounts(self) -> None:
        self._ran()
        state = self._state()
        assert state["longhorn"]["rwx_works"], state["longhorn"]
        assert fc.PROBE_NS not in state["namespaces"], "the storage probe was left behind"

    @keyword("the finished nightly's volume server should be running again")
    def share_running(self) -> None:
        self._ran()
        pod = next(p for p in self._state()["longhorn"]["pods"] if p["name"] == f"share-manager-{self._names['share']}")
        assert pod["ready"], pod

    @keyword("the run should be held back because of ${cause}")
    def held_back(self, cause: str) -> None:
        verdict = getattr(self, "_verdict", None)
        assert verdict is not None, "the health was not judged"
        assert verdict["eligible"] is False, verdict
        needle = {"shared storage": "repair longhorn", "the leftovers": "repair finished-run-leftovers",
                  "the workloads in the way": "repair reset-workloads"}[cause]
        assert any(needle in reason for reason in verdict["reasons"]), verdict["reasons"]

    @keyword("the cluster should be left as the repair found it")
    def nothing_changed(self) -> None:
        state = self._state()
        assert not state["changes"], state["changes"]
        assert fc.PROBE_NS not in state["namespaces"], "the storage probe was left behind"

    @keyword("the finished nightly's test project should still exist")
    def finished_kept(self) -> None:
        name = self._names["finished"]
        assert any(p["name"] == name for p in self._state()["airm_projects"]), "the project was removed"

    @keyword("no GPU should be held outside a running nightly")
    def gpus_free(self) -> None:
        holders = [o["metadata"]["namespace"] + "/" + o["metadata"]["name"] for o in self._state()["objects"]
                   if o["kind"] == "Pod" and o.get("spec", {}).get("containers", [{}])[0].get("resources", {}).get("requests")
                   and not o["metadata"]["namespace"].startswith(f"e2e-ci{_RUNNING_RUN}-")]
        assert not holders, f"GPUs still held by {holders}\n{self._output()}"

    @keyword("nothing should run or wait in the user project")
    def project_empty(self) -> None:
        left = [o["kind"] + " " + o["metadata"]["name"] for o in self._state()["objects"] if o["metadata"]["namespace"] == "team"]
        assert not left, f"still in the project: {left}\n{self._output()}"

    def _reset_succeeded(self) -> None:
        # A refusal (another run holds the lock) also exits cleanly with a report, yet blocks the nightly.
        self._ran()
        assert self._report is not None
        statuses = {f["name"]: f["status"] for f in self._report["fixers"]}
        assert statuses.get("reset-workloads") in ("clean", "repaired"), f"reset-workloads did not succeed: {statuses}\n{self._output()}"

    @keyword("the shared model cache should still be there")
    def cache_kept(self) -> None:
        self._reset_succeeded()
        state = self._state()
        assert not state["changes"], f"{state['changes']}\n{self._output()}"
        assert any(o["kind"] == "AIMArtifact" and o["metadata"]["name"] == "shared-model" for o in state["objects"]), self._output()

    @keyword("the one-off model download should be gone")
    def download_gone(self) -> None:
        self._reset_succeeded()
        left = [o["kind"] + " " + o["metadata"]["name"] for o in self._state()["objects"] if o["metadata"]["name"].startswith("one-off")]
        assert not left, f"still there: {left}\n{self._output()}"

    @keyword("the running nightly's model should still hold its GPU")
    def running_model_kept(self) -> None:
        name = self._names["running"]
        assert any(o["metadata"]["namespace"] == name and o["kind"] == "Pod" for o in self._state()["objects"]), self._output()

    @keyword("no user project should reserve a GPU")
    def no_user_quota(self) -> None:
        running = self._names.get("running")
        reserving = [p["name"] for p in self._state()["airm_projects"]
                     if p["name"] != running and (p.get("gpus", 0) or p.get("queue_gpus", 0))]
        assert not reserving, f"still reserving GPUs: {reserving}\n{self._output()}"

    @keyword("the user project should still reserve its GPUs")
    def user_quota_kept(self) -> None:
        project = next(p for p in self._state()["airm_projects"] if p["name"] == "team")
        assert project.get("gpus") == 2, f"team reserves {project.get('gpus')} GPUs\n{self._output()}"

    @keyword("the running nightly's test project should keep its GPUs")
    def running_quota_kept(self) -> None:
        name = self._names["running"]
        project = next(p for p in self._state()["airm_projects"] if p["name"] == name)
        assert project.get("gpus") == 1, f"{name} reserves {project.get('gpus')} GPUs\n{self._output()}"

    @keyword("the finished nightly's GPUs should still be held")
    def finished_gpus_held(self) -> None:
        state = self._state()
        name = self._names["finished"]
        assert state.get("gpu_quota", {}).get(name) == 2, state.get("gpu_quota")

    @keyword("the finished nightly's test project should be gone")
    def finished_gone(self) -> None:
        self._ran()
        state = self._state()
        name = self._names["finished"]
        assert name not in state["namespaces"], state["namespaces"]
        assert all(p["name"] != name for p in state["airm_projects"])
        assert state["changes"][0] == f"airm delete project {name}", f"the project was not removed first: {state['changes']}"

    @keyword("the finished nightly's orphaned project should be gone")
    def orphan_project_gone(self) -> None:
        self._ran()
        assert all(p["name"] != self._names["orphan_project"] for p in self._state()["airm_projects"]), self._state()["airm_projects"]

    @keyword("the running nightly's test project should still exist")
    def running_kept(self) -> None:
        state = self._state()
        name = self._names["running"]
        assert name in state["namespaces"] and any(p["name"] == name for p in state["airm_projects"]), state

    @keyword("the queue configuration should be ready")
    def queue_ready(self) -> None:
        self._ran()
        state = self._state()
        assert state["queue_config"]["status"] == "READY", state["queue_config"]
        assert all(e["name"] != self._names.get("orphan") for e in state["queue_config"]["clusterQueues"])

    @keyword("the restore snapshot should be gone")
    def snapshot_gone(self) -> None:
        self._ran()
        assert self._names["snapshot"] not in self._state()["configmaps"]

    @keyword("the restore snapshot should be kept")
    def snapshot_kept(self) -> None:
        self._ran()
        assert self._names["snapshot"] in self._state()["configmaps"]

    @keyword("the log should say what was changed")
    def log_names_changes(self) -> None:
        assert self._report is not None
        changes = [c for f in self._report["fixers"] for c in f["changes"]]
        assert changes, f"no change recorded:\n{self._output()}"
        for change in changes:
            assert f"change: {change}" in self._output(), f"{change!r} is not in the log:\n{self._output()}"

    @keyword("the leftover namespace should be gone")
    def leftover_namespace_gone(self) -> None:
        self._ran()
        assert self._names["leftover"] not in self._state()["namespaces"]

    @keyword("the other cluster's project should still exist")
    def foreign_kept(self) -> None:
        state = self._state()
        assert any(p["id"] == f"p-foreign-{self._names['leftover']}" for p in state["airm_projects"]), state["airm_projects"]
        assert not [c for c in state["changes"] if "another cluster" in c], state["changes"]

    def _runner(self) -> dict[str, Any]:
        return next(o for o in self._state()["objects"] if o["kind"] == "StatefulSet" and o["metadata"]["name"] == "github-runner")

    def _project_gpus(self, name: str) -> int:
        return next(p for p in self._state()["airm_projects"] if p["name"] == name).get("gpus", 0)

    @keyword("the GitHub runners should be running again with their GPUs")
    def runners_back(self) -> None:
        self._ran()
        assert self._runner()["spec"]["replicas"] == 2, f"{self._runner()}\n{self._output()}"
        assert self._project_gpus("ci-runners") == 2, self._output()
        assert fc.runner_record(self._state()) is None, "the record of what to put back was left behind"

    @keyword("the GitHub runners should still be down")
    def runners_down(self) -> None:
        self._ran()
        assert self._runner()["spec"]["replicas"] == 0, self._runner()
        assert self._project_gpus("ci-runners") == 0, self._output()
        assert fc.runner_record(self._state()) is not None, "the record was dropped before the runners were put back"

    def _dev_workspace(self) -> dict[str, Any]:
        return next(o for o in self._state()["objects"] if o["kind"] == "Deployment" and o["metadata"]["name"] == "dev-workspace")

    @keyword("both the GitHub runners and the opted-in developer workload should be running again with their project's full GPU quota")
    def runners_and_opted_in_back(self) -> None:
        self._ran()
        assert self._runner()["spec"]["replicas"] == 2, f"{self._runner()}\n{self._output()}"
        assert self._dev_workspace()["spec"]["replicas"] == 1, f"{self._dev_workspace()}\n{self._output()}"
        assert self._project_gpus("ci-runners") == 3, self._output()
        assert fc.runner_record(self._state()) is None, "the record of what to put back was left behind"

    @keyword("the unopted workload should still be down")
    def unopted_down(self) -> None:
        scratch = next(o for o in self._state()["objects"] if o["kind"] == "Deployment" and o["metadata"]["name"] == "scratch")
        assert scratch["spec"]["replicas"] == 0, scratch
        assert self._project_gpus("other-team") == 0, self._output()

    @keyword("the opted-in developer workload should still be down")
    def opted_in_down(self) -> None:
        self._ran()
        assert self._dev_workspace()["spec"]["replicas"] == 0, self._dev_workspace()
        assert self._project_gpus("dev-project") == 0, self._output()
        assert fc.runner_record(self._state()) is not None, "the record was dropped before the opted-in workload was put back"

    @keyword("nothing but the GitHub runners should have been put back")
    def only_runners(self) -> None:
        after = self._state()["changes"][len(self._before_restore):]
        assert after == ["airm set project ci-runners gpu quota to 2", "scale StatefulSet ci-runners/github-runner to 2",
                         "delete configmap default/e2e-github-runner-restore"], after
        tool = next(o for o in self._state()["objects"] if o["kind"] == "Deployment" and o["metadata"]["name"] == "editor")
        assert not tool.get("spec", {}).get("replicas"), tool

    @keyword("the log should name every GitHub runner put back")
    def log_names_runners(self) -> None:
        assert "change: scale GitHub runner StatefulSet ci-runners/github-runner back to 2" in self._output(), self._output()

    @keyword("putting the GitHub runners back should fail and name the other workload")
    def put_back_failed(self) -> None:
        assert self._result is not None and self._report is not None, f"the restore did not finish:\n{self._output()}"
        assert self._result.returncode == 1, f"the restore did not fail:\n{self._output()}"
        [restore] = self._report["fixers"]
        assert restore["status"] == "failed" and "batch-worker" in restore["detail"], restore

    @keyword("what to put back should be kept for the next attempt")
    def record_kept(self) -> None:
        assert fc.runner_record(self._state()) is not None, "the record was dropped although the runners were not put back"

    @keyword("the other workload's autoscaler should be left as it was")
    def other_autoscaler_untouched(self) -> None:
        [scaled_object] = [o for o in self._state()["objects"] if o["kind"] == "ScaledObject"]
        assert scaled_object["spec"] == _OTHER_TARGET, scaled_object
        after = self._state()["changes"][len(self._before_restore):]
        assert not [c for c in after if "ScaledObject" in c], after

    @keyword("Clean Up Preflight Fix")
    def cleanup(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._temp is not None:
            shutil.rmtree(self._temp, ignore_errors=True)
            self._temp = None
