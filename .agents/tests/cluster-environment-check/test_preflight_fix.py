#!/usr/bin/env python3

# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT
"""Regression tests for the preflight fixers, against a stateful fake cluster.

Each fixer must repair its fault, leave a clean cluster untouched, never touch a run GitHub does not
report finished, and say what it changed. The fake models the platform behavior the fixers depend on
(AIRM re-adding a project's namespace and queue entry), so a cleanup in the wrong order fails here the
way it failed on the cluster.
"""
from __future__ import annotations

import contextlib
import http.server
import importlib.util
import io
import copy
import json
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
from pathlib import Path
from typing import Any

# The fixers are not part of the cluster-environment-check skill: they change the cluster, and a
# skill folder is vendored to the AMD Skills catalog verbatim, so they live in .github/ with the
# workflow that runs them. The suite stays beside the skill it shares its fake cluster with.
_SUITE_DIR = Path(__file__).resolve().parent
_SCRIPTS_DIR = _SUITE_DIR.parents[2] / ".github" / "scripts"
sys.path.insert(0, str(_SUITE_DIR / "specs" / "libraries"))
# Every real caller runs the script, so Python puts its directory, and the modules split out of it, on sys.path.
sys.path.insert(0, str(_SCRIPTS_DIR))
import fake_cluster as fc  # noqa: E402

OWNER = "preflight-fix-500-1"

_spec = importlib.util.spec_from_file_location("preflight_fix", _SCRIPTS_DIR / "preflight_fix.py")
assert _spec and _spec.loader
pf: Any = importlib.util.module_from_spec(_spec)
sys.modules["preflight_fix"] = pf
_spec.loader.exec_module(pf)


class FixerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.state = fc.healthy_state()
        self.cluster = fc.FakeCluster(self.state)
        self.clock = [0.0]
        self.requests: list[tuple[str, str, bool]] = []
        self.airm_down = False
        # Tokens issued so far, and how many AIRM requests the first one is good for (None: no expiry).
        self.tokens = 0
        self.token_uses: int | None = None
        self.forwards: list[tuple[str, str, int]] = []
        self.service_hosts: list[str | None] = []
        self._saved = (pf.run, pf.http_json, pf.now, pf.sleep, pf.forward)
        pf.forward = self._forward
        pf.run = lambda cmd, timeout=60: self.cluster.kubectl(cmd[1:])
        pf.http_json = self._http
        pf.now = lambda: self.clock[0]
        pf.sleep = self._sleep
        fc.hold_lock(self.state, OWNER, int(time.time()) + 1800)

    def tearDown(self) -> None:
        pf.run, pf.http_json, pf.now, pf.sleep, pf.forward = self._saved

    def _forward(self, namespace: str, service: str, port: int) -> int:
        self.forwards.append((namespace, service, port))
        return 40000 + len(self.forwards)

    def _sleep(self, seconds: float) -> None:
        self.clock[0] += seconds

    def _http(self, method: str, url: str, headers: dict[str, str] | None = None, form: dict[str, str] | None = None,
              verify: bool = False, service_host: str | None = None, payload: Any = None) -> tuple[int, Any]:
        self.requests.append((method, url, verify))
        self.service_hosts.append(service_host)
        if self.airm_down and "/actions/runs/" not in url:
            raise pf.ReadError(f"{method} {url}: <urlopen error [Errno 8] nodename nor servname provided>")
        if "/actions/runs/" in url:
            status = self.state["github_runs"].get(url.rsplit("/", 1)[1])
            return (200, {"status": status}) if status else (404, {"message": "Not Found"})
        if url.endswith("/openid-connect/token"):
            self.tokens += 1
            return 200, {"access_token": f"token-{self.tokens}"}
        if self.token_uses is not None:
            token = (headers or {}).get("Authorization")
            if token == "Bearer token-1":
                if self.token_uses == 0:
                    return 401, {"detail": "token expired"}
                self.token_uses -= 1
            elif token != f"Bearer token-{self.tokens}":
                return 401, {"detail": "unknown token"}
        if method == "GET" and url.endswith("/v1/projects"):
            return 200, {"data": self.cluster.airm_projects()}
        if method == "PUT" and "/v1/projects/" in url:
            return self.cluster.airm_put(url.rsplit("/", 1)[1], payload or {}), None
        if method == "DELETE" and "/v1/projects/" in url:
            return self.cluster.airm_delete(url.rsplit("/", 1)[1]), None
        raise AssertionError(f"unexpected request {method} {url}")

    def runs(self) -> Any:
        return pf.RunStates("owner/repo", "token", "https://api.example.com")

    def airm(self) -> Any:
        return pf.Airm("http://airm.example.com", "")

    def fix(self, fixer: str, dry_run: bool = False) -> Any:
        with contextlib.redirect_stdout(io.StringIO()) as out:
            [result] = pf.run_fixers([fixer], dry_run, self.runs(), self.airm(), OWNER)
        self.output = out.getvalue()
        return result


class HealthyClusterTest(FixerTest):
    def test_every_fixer_leaves_a_healthy_cluster_untouched(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()):
            results = pf.run_fixers(list(pf.FIXERS), False, self.runs(), self.airm(), OWNER)
        self.assertEqual([r.status for r in results], [pf.CLEAN] * len(pf.FIXERS))
        self.assertEqual(self.state["changes"], [])


class SeaweedRaftTest(FixerTest):
    def test_recreates_all_masters_at_once_then_the_filer_and_s3(self) -> None:
        fc.lose_raft_leader(self.state)
        result = self.fix("seaweedfs-raft")
        self.assertEqual(result.status, pf.REPAIRED, result.detail)
        self.assertEqual(self.state["changes"], ["delete seaweed master pods", "delete seaweed filer/s3 pods"])
        self.assertTrue(all(p["ready"] for p in self.state["seaweed"]["pods"]))
        self.assertIn("change: delete SeaweedFS master pods seaweed-master-0, seaweed-master-1, seaweed-master-2", self.output)

    def test_masters_that_disagree_on_the_leader_are_repaired(self) -> None:
        fc.set_master(self.state, 2, leader="seaweed-master-2:9333", ready=True)
        self.assertEqual(self.fix("seaweedfs-raft").status, pf.REPAIRED)

    def test_a_quorum_of_masters_not_ready_is_a_lost_leader(self) -> None:
        fc.set_master(self.state, 1, leader=None, ready=False)
        fc.set_master(self.state, 2, leader=None, ready=False)
        self.assertEqual(self.fix("seaweedfs-raft").status, pf.REPAIRED)

    def test_one_master_down_while_the_others_agree_is_left_alone(self) -> None:
        fc.set_master(self.state, 1, leader=None, ready=False)
        self.assertEqual(self.fix("seaweedfs-raft").status, pf.CLEAN)
        self.assertEqual(self.state["changes"], [])

    def test_a_ready_master_that_cannot_be_queried_restarts_nothing(self) -> None:
        fc.lose_raft_leader(self.state)
        for error in ("timed out after 30s", 'pods "seaweed-master-2" is forbidden', "error: Unauthorized"):
            with self.subTest(error=error):
                self.state["seaweed"]["exec_error"] = error
                self.assertEqual(self.fix("seaweedfs-raft").status, pf.UNKNOWN)
                self.assertEqual(self.state["changes"], [])

    def test_a_master_answering_garbage_restarts_nothing(self) -> None:
        real = pf.run
        pf.run = lambda cmd, timeout=60: (0, "<html>", "") if cmd[1] == "exec" else real(cmd, timeout)
        self.assertEqual(self.fix("seaweedfs-raft").status, pf.UNKNOWN)
        self.assertEqual(self.state["changes"], [])

    def test_a_leader_that_does_not_return_fails_without_restarting_the_filer(self) -> None:
        fc.lose_raft_leader(self.state)
        self.state["seaweed"]["leader_after_restart"] = False
        result = self.fix("seaweedfs-raft")
        self.assertEqual(result.status, pf.FAILED)
        self.assertEqual(self.state["changes"], ["delete seaweed master pods"])

    def test_an_s3_gateway_that_does_not_come_back_is_a_failed_repair(self) -> None:
        fc.lose_raft_leader(self.state)
        self.state["seaweed"]["stuck_after_restart"] = ["s3"]
        result = self.fix("seaweedfs-raft")
        self.assertEqual(result.status, pf.FAILED, result.detail)
        self.assertIn("S3", result.detail)

    def test_a_filer_that_does_not_come_back_is_a_failed_repair(self) -> None:
        fc.lose_raft_leader(self.state)
        self.state["seaweed"]["stuck_after_restart"] = ["filer"]
        self.assertEqual(self.fix("seaweedfs-raft").status, pf.FAILED)

    def test_pods_that_were_never_replaced_are_a_failed_repair(self) -> None:
        fc.lose_raft_leader(self.state)
        real = pf.run
        pf.run = lambda cmd, timeout=60: (0, "", "") if cmd[1:3] == ["delete", "pods"] and "(filer,s3)" in " ".join(cmd) else real(cmd, timeout)
        self.assertEqual(self.fix("seaweedfs-raft").status, pf.FAILED)

    def test_a_leader_lost_again_after_the_filer_restart_is_a_failed_repair(self) -> None:
        fc.lose_raft_leader(self.state)
        real = pf.run

        def relapse(cmd: list[str], timeout: int = 60) -> tuple[int, str, str]:
            result = real(cmd, timeout)
            if cmd[1:3] == ["delete", "pods"] and "(filer,s3)" in " ".join(cmd):
                fc.set_master(self.state, 0, leader="", ready=True)
            return result

        pf.run = relapse
        result = self.fix("seaweedfs-raft")
        self.assertEqual(result.status, pf.FAILED)
        self.assertIn("lost again", result.detail)

    def test_a_cluster_without_seaweedfs_is_clean(self) -> None:
        self.state["seaweed"]["pods"] = []
        self.assertEqual(self.fix("seaweedfs-raft").status, pf.CLEAN)

    def test_dry_run_changes_nothing(self) -> None:
        fc.lose_raft_leader(self.state)
        self.assertEqual(self.fix("seaweedfs-raft", dry_run=True).status, pf.REFUSED)
        self.assertEqual(self.state["changes"], [])


class LeftoversTest(FixerTest):
    def test_removes_a_finished_runs_project_before_anything_else(self) -> None:
        name = fc.add_run_leftovers(self.state, "42550147951", "completed")
        result = self.fix("finished-run-leftovers")
        self.assertEqual(result.status, pf.REPAIRED, result.detail)
        self.assertEqual(self.state["changes"][0], f"airm delete project {name}")
        self.assertNotIn(name, self.state["namespaces"])
        self.assertEqual(self.state["queue_config"]["status"], "READY")
        self.assertIn(f"delete AIRM project {name}", self.output)

    def test_never_touches_a_run_still_in_progress(self) -> None:
        running = fc.add_run_leftovers(self.state, "43002161375", "in_progress", suffix="proj-diiyomok")
        result = self.fix("finished-run-leftovers")
        self.assertEqual(result.status, pf.CLEAN)
        self.assertIn(running, self.state["namespaces"])
        self.assertEqual(self.state["changes"], [])

    def test_a_run_github_cannot_confirm_is_kept_and_reported(self) -> None:
        name = fc.add_run_leftovers(self.state, "111", "completed")
        del self.state["github_runs"]["111"]
        result = self.fix("finished-run-leftovers")
        self.assertEqual(result.status, pf.REFUSED)
        self.assertIn("111", result.detail)
        self.assertIn(name, self.state["namespaces"])

    def test_github_is_always_asked_over_verified_tls(self) -> None:
        fc.add_run_leftovers(self.state, "100", "completed")
        self.fix("finished-run-leftovers")
        github = [r for r in self.requests if "/actions/runs/" in r[1]]
        self.assertTrue(github)
        self.assertTrue(all(verify for _, _, verify in github))
        self.assertFalse(any(verify for _, url, verify in self.requests if "/actions/runs/" not in url))

    def test_an_orphan_queue_entry_is_removed_with_no_labelled_project_on_the_cluster(self) -> None:
        name = "e2e-ci100-testing"
        self.state["github_runs"]["100"] = "completed"
        self.state["namespace_labels"].clear()
        self.state["airm_projects"] = []
        self.state["queue_config"]["clusterQueues"].append({"name": name, "namespaces": [name]})
        result = self.fix("finished-run-leftovers")
        self.assertEqual(result.status, pf.REPAIRED, result.detail)
        self.assertEqual(self.state["changes"], [f"remove queue entry {name}"])
        self.assertEqual(self.state["queue_config"]["status"], "READY")

    def test_a_finished_runs_project_with_no_namespace_left_is_removed(self) -> None:
        name = fc.add_finished_run_project(self.state, "100")
        result = self.fix("finished-run-leftovers")
        self.assertEqual(result.status, pf.REPAIRED, result.detail)
        self.assertEqual(self.state["changes"], [f"airm delete project {name}"])

    def test_another_clusters_finished_run_project_is_not_removed(self) -> None:
        name = fc.add_finished_run_project(self.state, "100", cluster="cluster-elsewhere")
        result = self.fix("finished-run-leftovers")
        self.assertEqual(result.status, pf.CLEAN, result.detail)
        self.assertEqual(self.state["changes"], [])
        self.assertTrue(any(p["name"] == name for p in self.state["airm_projects"]))

    def test_a_finished_runs_project_is_kept_when_this_clusters_identity_is_unknown(self) -> None:
        name = fc.add_finished_run_project(self.state, "100")
        # No namespace here is labelled with a project, so nothing tells which cluster this is.
        self.state["airm_projects"] = [p for p in self.state["airm_projects"] if p["name"] != "demo"]
        self.state["namespace_labels"].clear()
        result = self.fix("finished-run-leftovers")
        self.assertEqual(result.status, pf.UNKNOWN, result.detail)
        self.assertEqual(self.state["changes"], [])
        self.assertTrue(any(p["name"] == name for p in self.state["airm_projects"]))

    def test_an_expired_token_is_renewed_once_before_listing_and_deleting(self) -> None:
        name = fc.add_run_leftovers(self.state, "100", "completed")
        self.token_uses = 0
        result = self.fix("finished-run-leftovers")
        self.assertEqual(result.status, pf.REPAIRED, result.detail)
        self.assertEqual(self.state["changes"][0], f"airm delete project {name}")
        self.assertGreater(self.tokens, 1)

    def test_a_token_expiring_mid_cleanup_is_renewed_and_the_lease_still_checked(self) -> None:
        name = fc.add_run_leftovers(self.state, "100", "completed")
        self.token_uses = 1  # the first list succeeds; the delete gets 401 and must sign in again
        result = self.fix("finished-run-leftovers")
        self.assertEqual(result.status, pf.REPAIRED, result.detail)
        self.assertEqual(self.tokens, 2)
        self.assertEqual(self.state["changes"][0], f"airm delete project {name}")

    def test_a_retried_delete_is_not_sent_once_the_lease_is_gone(self) -> None:
        name = fc.add_run_leftovers(self.state, "100", "completed")
        self.token_uses = 1
        original = self._http

        def lose_lease_on_401(method: str, url: str, headers: Any = None, form: Any = None, verify: bool = False, service_host: str | None = None) -> tuple[int, Any]:
            code, body = original(method, url, headers, form, verify, service_host)
            if method == "DELETE" and code == 401:
                fc.hold_lock(self.state, "e2e-tests-999-1-airm-tests", int(time.time()) + 1800)
            return code, body

        pf.http_json = lose_lease_on_401
        result = self.fix("finished-run-leftovers")
        self.assertEqual(result.status, pf.FAILED)
        self.assertTrue(any(p["name"] == name for p in self.state["airm_projects"]))

    def test_a_second_401_is_not_retried_again(self) -> None:
        fc.add_run_leftovers(self.state, "100", "completed")
        self.token_uses = 1
        original = self._http

        def always_401_on_delete(method: str, url: str, headers: Any = None, form: Any = None, verify: bool = False, service_host: str | None = None) -> tuple[int, Any]:
            if method == "DELETE":
                self.requests.append((method, url, verify))
                return 401, {"detail": "token expired"}
            return original(method, url, headers, form, verify, service_host)

        pf.http_json = always_401_on_delete
        result = self.fix("finished-run-leftovers")
        self.assertEqual(result.status, pf.FAILED)
        self.assertIn("401", result.detail)
        self.assertEqual(len([r for r in self.requests if r[0] == "DELETE"]), 2)

    def test_an_orphan_queue_entry_is_removed_while_another_clusters_run_project_hides_the_identity(self) -> None:
        name = "e2e-ci100-testing"
        self.state["github_runs"]["100"] = "completed"
        self.state["namespace_labels"].clear()
        self.state["airm_projects"] = []
        foreign = fc.add_finished_run_project(self.state, "200", cluster="cluster-elsewhere")
        self.state["queue_config"]["clusterQueues"].append({"name": name, "namespaces": [name]})
        result = self.fix("finished-run-leftovers")
        self.assertEqual(result.status, pf.REPAIRED, result.detail)
        self.assertEqual(self.state["changes"], [f"remove queue entry {name}"])
        self.assertTrue(any(p["name"] == foreign for p in self.state["airm_projects"]))

    def test_a_leftover_whose_project_exists_is_kept_when_the_identity_is_unknown(self) -> None:
        name = fc.add_run_leftovers(self.state, "100", "completed")
        self.state["airm_projects"] = [p for p in self.state["airm_projects"] if p["name"] != "demo"]
        self.state["namespace_labels"].clear()
        self.state["airm_projects"][-1]["orphan"] = True  # AIRM does not label it back
        result = self.fix("finished-run-leftovers")
        self.assertEqual(result.status, pf.UNKNOWN, result.detail)
        self.assertEqual(self.state["changes"], [])
        self.assertIn(name, self.state["namespaces"])

    def test_the_lease_is_checked_after_a_slow_sign_in_before_the_delete(self) -> None:
        name = fc.add_run_leftovers(self.state, "100", "completed")
        self.token_uses = 1
        original = self._http

        def lane_takes_over_during_sign_in(method: str, url: str, headers: Any = None, form: Any = None, verify: bool = False, service_host: str | None = None) -> tuple[int, Any]:
            if url.endswith("/openid-connect/token") and self.tokens == 1:
                fc.hold_lock(self.state, "e2e-tests-999-1-airm-tests", int(time.time()) + 1800)
            return original(method, url, headers, form, verify, service_host)

        pf.http_json = lane_takes_over_during_sign_in
        result = self.fix("finished-run-leftovers")
        self.assertEqual(result.status, pf.FAILED)
        self.assertTrue(any(p["name"] == name for p in self.state["airm_projects"]))
        self.assertEqual(len([r for r in self.requests if r[0] == "DELETE"]), 1)

    def test_cluster_service_urls_are_reached_through_a_port_forward(self) -> None:
        name = fc.add_run_leftovers(self.state, "100", "completed")
        airm = pf.Airm("", "http://keycloak.keycloak.svc.cluster.local:8080")
        with contextlib.redirect_stdout(io.StringIO()):
            [result] = pf.run_fixers(["finished-run-leftovers"], False, self.runs(), airm, OWNER)
        self.assertEqual(result.status, pf.REPAIRED, result.detail)
        self.assertEqual(self.state["changes"][0], f"airm delete project {name}")
        self.assertEqual(set(self.forwards), {("keycloak", "keycloak", 8080), ("airm", "airm-api", 80)})
        cluster = [url for _, url, _ in self.requests if "/actions/runs/" not in url]
        self.assertTrue(cluster)
        self.assertTrue(all(url.startswith("http://127.0.0.1:") for url in cluster), cluster)
        # Each forwarded request keeps its Service's name, for TLS and to bypass any proxy.
        self.assertEqual({h for h in self.service_hosts if h}, {"keycloak.keycloak.svc.cluster.local", "airm-api.airm.svc.cluster.local"})
        self.assertEqual(len([h for h in self.service_hosts if h]), len(cluster))

    def test_the_lease_is_checked_after_a_slow_forward_before_the_delete(self) -> None:
        name = fc.add_run_leftovers(self.state, "100", "completed")
        airm = pf.Airm("http://airm-api.airm.svc.cluster.local", "")
        lists = [0]
        original = self._http

        def count_lists(method: str, url: str, headers: Any = None, form: Any = None, verify: bool = False, service_host: str | None = None) -> tuple[int, Any]:
            if method == "GET":
                lists[0] += 1
            return original(method, url, headers, form, verify, service_host)

        def lane_takes_over_while_forwarding(namespace: str, service: str, port: int) -> int:
            if service == "airm-api" and lists[0]:
                fc.hold_lock(self.state, "e2e-tests-999-1-airm-tests", int(time.time()) + 1800)
            return 40000

        pf.http_json, pf.forward = count_lists, lane_takes_over_while_forwarding
        with contextlib.redirect_stdout(io.StringIO()):
            [result] = pf.run_fixers(["finished-run-leftovers"], False, self.runs(), airm, OWNER)
        self.assertEqual(result.status, pf.FAILED)
        self.assertFalse([r for r in self.requests if r[0] == "DELETE"])
        self.assertTrue(any(p["name"] == name for p in self.state["airm_projects"]))

    def test_a_public_url_is_used_as_given_without_a_forward(self) -> None:
        for url in ("https://example.com/realms/airm/protocol/openid-connect/token", "https://kc.example.com/realms/airm"):
            self.assertEqual(pf.reachable(url), url)
        self.assertEqual(self.forwards, [])

    def test_only_an_explicit_service_suffix_is_forwarded(self) -> None:
        self.assertEqual(pf.service_target("http://keycloak.keycloak.svc.cluster.local:8080"), ("keycloak", "keycloak", 8080))
        self.assertEqual(pf.service_target("http://airm-api.airm.svc"), ("airm", "airm-api", 80))
        self.assertIsNone(pf.service_target("https://example.com"))
        self.assertIsNone(pf.service_target("http://airm-api.airm"))

    def test_a_sign_in_that_times_out_once_is_retried(self) -> None:
        name = fc.add_run_leftovers(self.state, "100", "completed")
        original = self._http
        failures = [1]

        def time_out_once(method: str, url: str, headers: Any = None, form: Any = None, verify: bool = False, service_host: str | None = None) -> tuple[int, Any]:
            if url.endswith("/openid-connect/token") and failures[0]:
                failures[0] -= 1
                raise pf.ReadError(f"POST {url}: <urlopen error timed out>")
            return original(method, url, headers, form, verify, service_host)

        pf.http_json = time_out_once
        result = self.fix("finished-run-leftovers")
        self.assertEqual(result.status, pf.REPAIRED, result.detail)
        self.assertEqual(self.state["changes"][0], f"airm delete project {name}")

    def test_an_unavailable_airm_is_retried(self) -> None:
        fc.add_run_leftovers(self.state, "100", "completed")
        original = self._http
        failures = [2]

        def unavailable_twice(method: str, url: str, headers: Any = None, form: Any = None, verify: bool = False, service_host: str | None = None) -> tuple[int, Any]:
            if method == "GET" and url.endswith("/v1/projects") and failures[0]:
                failures[0] -= 1
                return 503, {"detail": "upstream unavailable"}
            return original(method, url, headers, form, verify, service_host)

        pf.http_json = unavailable_twice
        self.assertEqual(self.fix("finished-run-leftovers").status, pf.REPAIRED)

    def test_a_sign_in_that_keeps_timing_out_is_reported_and_changes_nothing(self) -> None:
        fc.add_run_leftovers(self.state, "100", "completed")
        self.airm_down = True
        result = self.fix("finished-run-leftovers")
        self.assertEqual(result.status, pf.UNKNOWN)
        self.assertIn(f"after {pf.HTTP_ATTEMPTS} attempts", result.detail)
        self.assertEqual(len([r for r in self.requests if "/actions/runs/" not in r[1]]), pf.HTTP_ATTEMPTS)
        self.assertEqual(self.state["changes"], [])

    def test_an_unreachable_airm_fails_this_fixer_without_changes(self) -> None:
        fc.add_run_leftovers(self.state, "100", "completed")
        self.airm_down = True
        result = self.fix("finished-run-leftovers")
        self.assertEqual(result.status, pf.UNKNOWN)
        self.assertEqual(self.state["changes"], [])

    def test_a_project_already_being_deleted_is_not_deleted_again(self) -> None:
        name = fc.add_run_leftovers(self.state, "100", "completed")
        project = next(p for p in self.state["airm_projects"] if p["name"] == name)
        project["status"] = "Deleting"
        deletes: list[str] = []

        def record(project_id: str) -> int:
            deletes.append(project_id)
            return 204

        self.cluster.airm_delete = record  # type: ignore[method-assign]
        self.fix("finished-run-leftovers")
        self.assertEqual(deletes, [])

    def test_a_namespace_stuck_terminating_is_a_failed_repair(self) -> None:
        name = fc.add_run_leftovers(self.state, "100", "completed", with_project=False)
        real = pf.run
        pf.run = lambda cmd, timeout=60: (0, "", "") if cmd[1:3] == ["delete", "namespace"] else real(cmd, timeout)
        result = self.fix("finished-run-leftovers")
        self.assertEqual(result.status, pf.FAILED)
        self.assertIn(name, result.detail)

    def test_cleans_the_finished_run_and_keeps_the_running_one(self) -> None:
        done = fc.add_run_leftovers(self.state, "100", "completed")
        running = fc.add_run_leftovers(self.state, "200", "in_progress")
        self.assertEqual(self.fix("finished-run-leftovers").status, pf.REPAIRED)
        self.assertNotIn(done, self.state["namespaces"])
        self.assertIn(running, self.state["namespaces"])
        self.assertTrue(any(e["name"] == running for e in self.state["queue_config"]["clusterQueues"]))

    def test_a_namespace_without_a_project_is_deleted(self) -> None:
        name = fc.add_run_leftovers(self.state, "100", "completed", with_project=False)
        self.assertEqual(self.fix("finished-run-leftovers").status, pf.REPAIRED)
        self.assertIn(f"delete namespace {name}", self.state["changes"])
        self.assertEqual(self.state["queue_config"]["status"], "READY")

    def test_a_queue_entry_whose_namespace_is_gone_is_removed_and_the_config_turns_ready(self) -> None:
        name = "e2e-ci100-testing"
        self.state["github_runs"]["100"] = "completed"
        self.state["queue_config"]["clusterQueues"].append({"name": name, "namespaces": [name]})
        self.cluster.reconcile()
        self.assertEqual(self.state["queue_config"]["status"], "FAILED")
        self.assertEqual(self.fix("finished-run-leftovers").status, pf.REPAIRED)
        self.assertEqual(self.state["changes"], [f"remove queue entry {name}"])
        self.assertEqual(self.state["queue_config"]["status"], "READY")

    def test_entries_are_removed_by_index_without_disturbing_others(self) -> None:
        for run_id in ("100", "101"):
            self.state["github_runs"][run_id] = "completed"
            self.state["queue_config"]["clusterQueues"].append({"name": f"e2e-ci{run_id}-x", "namespaces": [f"e2e-ci{run_id}-x"]})
        self.state["queue_config"]["clusterQueues"].append({"name": "rocm-cli", "namespaces": ["rocm-cli"]})
        self.state["namespaces"].append("rocm-cli")
        self.assertEqual(self.fix("finished-run-leftovers").status, pf.REPAIRED)
        self.assertEqual([e["name"] for e in self.state["queue_config"]["clusterQueues"]], ["demo", "rocm-cli"])

    def test_a_project_airm_will_not_delete_stops_before_the_namespaces(self) -> None:
        name = fc.add_run_leftovers(self.state, "100", "completed")
        # AIRM accepts the deletion but never finishes it.
        self.cluster.airm_delete = lambda project_id: 409  # type: ignore[method-assign]
        result = self.fix("finished-run-leftovers")
        self.assertEqual(result.status, pf.FAILED)
        self.assertIn(name, result.detail)
        self.assertIn(name, self.state["namespaces"])

    def test_another_clusters_project_named_like_a_local_leftover_is_kept(self) -> None:
        name = fc.add_run_leftovers(self.state, "300", "completed", with_project=False)
        fc.add_foreign_project(self.state, name)
        result = self.fix("finished-run-leftovers")
        self.assertEqual(result.status, pf.REPAIRED, result.detail)
        self.assertIn(f"p-foreign-{name}", [p["id"] for p in self.state["airm_projects"]])
        self.assertFalse([c for c in self.state["changes"] if "another cluster" in c])
        self.assertNotIn(name, self.state["namespaces"])

    def test_a_namespace_labelled_for_a_different_project_keeps_the_listed_one(self) -> None:
        name = fc.add_run_leftovers(self.state, "300", "completed")
        self.state["namespace_labels"][name] = f"p-{name}"
        self.state["airm_projects"].append({"id": "p-twin", "name": name, "status": "Ready", "clusterId": fc.THIS_CLUSTER})
        self.cluster.reconcile = lambda: None  # type: ignore[method-assign]
        self.fix("finished-run-leftovers")
        self.assertIn("p-twin", [p["id"] for p in self.state["airm_projects"]])

    def test_namespaces_pointing_at_two_clusters_delete_nothing(self) -> None:
        name = fc.add_run_leftovers(self.state, "300", "completed")
        fc.add_foreign_project(self.state, "elsewhere")
        self.state["namespaces"].append("elsewhere")
        self.state["namespace_labels"]["elsewhere"] = "p-foreign-elsewhere"
        self.assertEqual(self.fix("finished-run-leftovers").status, pf.UNKNOWN)
        self.assertEqual(self.state["changes"], [])
        self.assertIn(name, self.state["namespaces"])

    def test_an_unknown_cluster_identity_deletes_nothing(self) -> None:
        fc.add_run_leftovers(self.state, "300", "completed")
        self.state["namespace_labels"].clear()
        self.cluster.reconcile = lambda: None  # type: ignore[method-assign]
        self.assertEqual(self.fix("finished-run-leftovers").status, pf.UNKNOWN)
        self.assertEqual(self.state["changes"], [])

    def test_dry_run_changes_nothing(self) -> None:
        fc.add_run_leftovers(self.state, "100", "completed")
        self.assertEqual(self.fix("finished-run-leftovers", dry_run=True).status, pf.REFUSED)
        self.assertEqual(self.state["changes"], [])


APPS = "apps/v1"
AIM = "aim.eai.amd.com/v1alpha1"


class ResetWorkloadsTest(FixerTest):
    def objects(self) -> list[str]:
        return sorted(f"{o['kind']} {o['metadata']['namespace']}/{o['metadata']['name']}" for o in self.state["objects"])

    def test_a_gpu_held_outside_any_project_is_released_by_scaling_its_top_controller(self) -> None:
        fc.add_workload(self.state, "tools", [(APPS, "Deployment", "editor"), (APPS, "ReplicaSet", "editor-1"), ("v1", "Pod", "editor-1-a")], gpus=1)
        result = self.fix("reset-workloads")
        self.assertEqual(result.status, pf.REPAIRED, result.detail)
        self.assertEqual(self.state["changes"], ["scale Deployment tools/editor to 0"])
        self.assertNotIn("Pod tools/editor-1-a", self.objects())

    def test_everything_running_or_queued_in_a_project_is_removed_whatever_it_is(self) -> None:
        fc.add_project_namespace(self.state, "team")
        fc.add_workload(self.state, "team", [("aim.example.com/v1", "AIMService", "chat"), (APPS, "Deployment", "chat-predictor"),
                                             (APPS, "ReplicaSet", "chat-predictor-1"), ("v1", "Pod", "chat-predictor-1-a")], gpus=2)
        fc.add_workload(self.state, "team", [("v1", "Pod", "debug")])
        # A queued job has no pod yet, only the Kueue workload that will start it when GPUs free up.
        fc.add_workload(self.state, "team", [("batch/v1", "Job", "train"), ("kueue.x-k8s.io/v1beta1", "Workload", "job-train")])
        result = self.fix("reset-workloads")
        self.assertEqual(result.status, pf.REPAIRED, result.detail)
        self.assertEqual(sorted(self.state["changes"]), ["delete AIMService team/chat", "delete Job team/train", "delete Pod team/debug"])
        self.assertEqual(result.changes[:3], ["delete AIMService team/chat", "delete Job team/train", "delete Pod team/debug"])
        self.assertEqual([o for o in self.objects() if "team/" in o], [])

    def test_a_workload_its_operator_removed_with_another_is_not_a_failure(self) -> None:
        fc.add_project_namespace(self.state, "team")
        fc.add_workload(self.state, "team", [("aim.example.com/v1", "AIMService", "chat"), ("v1", "Pod", "chat-a")], gpus=1)
        # Sorted after the service, so it is reached once the operator has already deleted it.
        [deployment, _] = fc.add_workload(self.state, "team", [(APPS, "Deployment", "team-chat"), ("v1", "Pod", "team-chat-a")])
        deployment["removed_with"] = "AIMService/chat"
        result = self.fix("reset-workloads")
        self.assertEqual(result.status, pf.REPAIRED, result.detail)
        self.assertEqual(self.state["changes"], ["delete AIMService team/chat"])
        self.assertEqual([o for o in self.objects() if "team/" in o], [])

    def test_a_cache_the_platform_rebuilds_at_once_is_not_in_the_way_while_it_holds_no_gpu(self) -> None:
        fc.add_project_namespace(self.state, "team")
        [cache, job, pod] = fc.add_workload(self.state, "team", [("data.example.com/v1", "DatasetCache", "model"),
                                                                  ("batch/v1", "Job", "model-check"), ("v1", "Pod", "model-check-a")])
        cache["rebuilt"] = [job, pod]
        result = self.fix("reset-workloads")
        self.assertEqual(result.status, pf.REPAIRED, result.detail)
        self.assertIn("recreated by the platform", result.detail)

    def test_a_rebuilt_object_that_queues_for_quota_again_still_fails(self) -> None:
        fc.add_project_namespace(self.state, "team")
        [cache, job, workload] = fc.add_workload(self.state, "team", [("data.example.com/v1", "DatasetCache", "model"),
                                                                       ("batch/v1", "Job", "model-check"),
                                                                       ("kueue.x-k8s.io/v1beta1", "Workload", "job-model-check")])
        cache["rebuilt"] = [job, workload]
        self.assertEqual(self.fix("reset-workloads").status, pf.FAILED)

    def _profile_cache(self, last: tuple[str, str, str], top: list[tuple[str, str, str]] | None = None) -> list[dict]:
        """A profile cache's Ready model with one of its jobs under way; its controller rebuilds the model at once."""
        fc.add_project_namespace(self.state, "workspace")
        made = fc.add_workload(self.state, "workspace", (top or []) + [(AIM, "AIMArtifact", "gemma"),
                                                                     ("batch/v1", "Job", "gemma-adapter-reap"), last])
        artifact = next(o for o in made if o["kind"] == "AIMArtifact")
        if not top:
            fc.add_profile_cache(self.state, "workspace", "gemma-cache")
            # A cluster-wide profile cache owns its models only by label: it has no namespace to own them from.
            artifact["metadata"]["labels"] = {pf.PROFILE_CACHE_LABEL: "gemma-cache"}
        artifact["rebuilt"] = made[made.index(artifact) + 1:]
        return made

    def test_a_profile_cache_running_its_own_job_is_left_alone(self) -> None:
        self._profile_cache(("v1", "Pod", "gemma-adapter-reap-a"))
        result = self.fix("reset-workloads")
        self.assertEqual((result.status, result.changes), (pf.CLEAN, []), result.detail)
        self.assertIn("AIMArtifact workspace/gemma", self.objects())

    def test_a_profile_cache_whose_download_waits_for_quota_is_left_alone(self) -> None:
        self._profile_cache(("kueue.x-k8s.io/v1beta1", "Workload", "job-gemma-download"))
        result = self.fix("reset-workloads")
        self.assertEqual((result.status, result.changes), (pf.CLEAN, []), result.detail)
        self.assertIn("AIMArtifact workspace/gemma", self.objects())

    def test_a_profile_cache_of_the_project_itself_is_left_alone(self) -> None:
        self._profile_cache(("v1", "Pod", "gemma-adapter-reap-a"), top=[(AIM, "AIMProfileCache", "team-cache")])
        result = self.fix("reset-workloads")
        self.assertEqual((result.status, result.changes), (pf.CLEAN, []), result.detail)
        self.assertIn("AIMProfileCache workspace/team-cache", self.objects())

    def test_a_profile_cache_is_kept_while_something_else_in_its_project_is_reset(self) -> None:
        self._profile_cache(("v1", "Pod", "gemma-adapter-reap-a"))
        fc.add_workload(self.state, "workspace", [("v1", "Pod", "debug")])
        result = self.fix("reset-workloads")
        self.assertEqual((result.status, result.changes), (pf.REPAIRED, ["delete Pod workspace/debug"]), result.detail)
        self.assertIn("AIMArtifact workspace/gemma", self.objects())

    def test_a_profile_cache_job_that_asks_for_a_gpu_is_in_the_way(self) -> None:
        [_, _, workload] = self._profile_cache(("kueue.x-k8s.io/v1beta1", "Workload", "job-gemma-convert"))
        workload["spec"] = {"podSets": [{"template": {"spec": {"containers": [{"resources": {"requests": {"amd.com/gpu": "1"}}}]}}}]}
        result = self.fix("reset-workloads")
        self.assertEqual(result.changes, ["delete AIMArtifact workspace/gemma"], result.detail)

    def test_a_profile_cache_pod_that_holds_a_gpu_is_in_the_way(self) -> None:
        fc.add_project_namespace(self.state, "workspace")
        fc.add_workload(self.state, "workspace", [(AIM, "AIMProfileCache", "team-cache"), (AIM, "AIMArtifact", "gemma"),
                                                  ("batch/v1", "Job", "gemma-convert"), ("v1", "Pod", "gemma-convert-a")], gpus=1)
        result = self.fix("reset-workloads")
        self.assertEqual((result.status, result.changes), (pf.REPAIRED, ["delete AIMProfileCache workspace/team-cache"]), result.detail)
        self.assertNotIn("Pod workspace/gemma-convert-a", self.objects())

    def _profile_cache_cronjob(self, gpus: int) -> None:
        fc.add_project_namespace(self.state, "workspace")
        [_, cronjob] = fc.add_workload(self.state, "workspace", [(AIM, "AIMProfileCache", "team-cache"), ("batch/v1", "CronJob", "refresh")])
        resources = {"limits": {"amd.com/gpu": str(gpus)}} if gpus else {}
        cronjob["spec"] = {"jobTemplate": {"spec": {"template": {"spec": {"containers": [{"name": "main", "resources": resources}]}}}}}

    def test_a_profile_cache_cronjob_that_will_take_a_gpu_is_in_the_way(self) -> None:
        self._profile_cache_cronjob(gpus=1)
        result = self.fix("reset-workloads")
        self.assertEqual((result.status, result.changes), (pf.REPAIRED, ["delete AIMProfileCache workspace/team-cache"]), result.detail)

    def test_a_profile_cache_cronjob_that_takes_no_gpu_is_left_alone(self) -> None:
        self._profile_cache_cronjob(gpus=0)
        result = self.fix("reset-workloads")
        self.assertEqual((result.status, result.changes), (pf.CLEAN, []), result.detail)

    def test_the_result_names_the_profile_cache_jobs_left_running(self) -> None:
        self._profile_cache(("v1", "Pod", "gemma-adapter-reap-a"))
        clean = self.fix("reset-workloads")
        self.assertIn("left running", clean.detail)
        self.assertIn("Pod workspace/gemma-adapter-reap-a", clean.detail)
        fc.add_workload(self.state, "workspace", [("v1", "Pod", "debug")])
        repaired = self.fix("reset-workloads")
        self.assertEqual(repaired.status, pf.REPAIRED, repaired.detail)
        self.assertIn("Pod workspace/gemma-adapter-reap-a", repaired.detail)

    def test_a_download_a_profile_cache_takes_over_once_rebuilt_is_left_alone(self) -> None:
        fc.add_project_namespace(self.state, "workspace")
        [artifact, job, workload] = fc.add_workload(self.state, "workspace", [(AIM, "AIMArtifact", "gemma"), ("batch/v1", "Job", "gemma-download"),
                                                                               ("kueue.x-k8s.io/v1beta1", "Workload", "job-gemma-download")])
        artifact["rebuilt"] = [job, workload]
        artifact["rebuilt_labels"] = {pf.PROFILE_CACHE_LABEL: "gemma-cache"}
        fc.add_profile_cache(self.state, "workspace", "gemma-cache")
        result = self.fix("reset-workloads")
        self.assertEqual((result.status, result.changes), (pf.REPAIRED, ["delete AIMArtifact workspace/gemma"]), result.detail)

    def _project_pod(self, labels: dict | None = None, owner: dict | None = None) -> dict:
        fc.add_project_namespace(self.state, "workspace")
        fc.add_profile_cache(self.state, "workspace", "gemma-cache")
        [pod] = fc.add_workload(self.state, "workspace", [("v1", "Pod", "miner")])
        if labels:
            pod["metadata"]["labels"] = labels
        if owner:
            pod["metadata"]["ownerReferences"] = [{**owner, "controller": True}]
        return pod

    def test_a_pod_that_only_carries_a_profile_cache_label_is_reset(self) -> None:
        self._project_pod(labels={pf.PROFILE_CACHE_LABEL: "gemma-cache"})
        result = self.fix("reset-workloads")
        self.assertEqual((result.status, result.changes), (pf.REPAIRED, ["delete Pod workspace/miner"]), result.detail)

    def test_a_pod_naming_an_owner_from_another_api_group_is_reset(self) -> None:
        self._project_pod(owner={"apiVersion": "evil.example.com/v1", "kind": "AIMProfileCache", "name": "gemma-cache"})
        result = self.fix("reset-workloads")
        self.assertEqual((result.status, result.changes), (pf.REPAIRED, ["delete Pod workspace/miner"]), result.detail)

    def test_a_pod_naming_a_profile_cache_that_does_not_exist_is_reset(self) -> None:
        self._project_pod(owner={"apiVersion": "aim.eai.amd.com/v1alpha2", "kind": "AIMProfileCache", "name": "no-such-cache"})
        result = self.fix("reset-workloads")
        self.assertEqual((result.status, result.changes), (pf.REPAIRED, ["delete Pod workspace/miner"]), result.detail)

    def test_an_artifact_naming_a_profile_cache_that_does_not_exist_is_reset(self) -> None:
        fc.add_project_namespace(self.state, "workspace")
        [artifact, _, _] = fc.add_workload(self.state, "workspace", [(AIM, "AIMArtifact", "gemma"), ("batch/v1", "Job", "gemma-reap"),
                                                                      ("v1", "Pod", "gemma-reap-a")])
        artifact["metadata"]["labels"] = {pf.PROFILE_CACHE_LABEL: "no-such-cache"}
        result = self.fix("reset-workloads")
        self.assertEqual((result.status, result.changes), (pf.REPAIRED, ["delete AIMArtifact workspace/gemma"]), result.detail)

    def test_a_pod_whose_owner_is_gone_is_reset(self) -> None:
        self._project_pod(owner={"apiVersion": "batch/v1", "kind": "Job", "name": "gone"})
        result = self.fix("reset-workloads")
        self.assertEqual((result.status, result.changes), (pf.REPAIRED, ["delete Pod workspace/miner"]), result.detail)

    def test_the_controller_owner_decides_over_another_owner(self) -> None:
        [_, job, pod] = self._profile_cache(("v1", "Pod", "gemma-adapter-reap-a"))
        fc.add_workload(self.state, "workspace", [("batch/v1", "Job", "unrelated")])
        cache_ref = pod["metadata"]["ownerReferences"][0]
        pod["metadata"]["ownerReferences"] = [{"apiVersion": "batch/v1", "kind": "Job", "name": "unrelated"}, cache_ref]
        self.assertEqual(self.fix("reset-workloads").status, pf.CLEAN)
        cache_ref["controller"] = False
        pod["metadata"]["ownerReferences"] = [{"apiVersion": "batch/v1", "kind": "Job", "name": "unrelated", "controller": True}, cache_ref]
        self.assertEqual(self.fix("reset-workloads").changes, ["delete Job workspace/unrelated"])

    def test_ownership_is_read_once_for_jobs_sharing_an_owner(self) -> None:
        [_, _, pod] = self._profile_cache(("v1", "Pod", "gemma-adapter-reap-a"))
        twin = copy.deepcopy(pod)
        twin["metadata"].update(name="gemma-adapter-reap-b", uid="uid-twin")
        self.state["objects"].append(twin)
        reads: list[str] = []
        real = pf.kubectl_read
        def counting(*args: str) -> Any:
            reads.append(" ".join(args[:3]))
            return real(*args)
        pf.kubectl_read = counting  # type: ignore[assignment]
        try:
            result = self.fix("reset-workloads")
        finally:
            pf.kubectl_read = real  # type: ignore[assignment]
        self.assertEqual((result.status, result.changes), (pf.CLEAN, []), result.detail)
        self.assertIn("Pod workspace/gemma-adapter-reap-b", result.detail)
        self.assertEqual(reads.count("get Job.v1.batch gemma-adapter-reap"), 1, reads)
        self.assertEqual(reads.count(f"get {pf.PROFILE_CACHES} gemma-cache"), 1, reads)

    def test_a_pod_whose_owner_was_replaced_under_the_same_name_is_reset(self) -> None:
        [artifact, job, _] = self._profile_cache(("v1", "Pod", "gemma-adapter-reap-a"))
        del artifact["rebuilt"]
        job["metadata"]["uid"] = "uid-replacement"
        result = self.fix("reset-workloads")
        # Only the orphan goes: the replacement Job and the shared model it belongs to stay.
        self.assertEqual((result.status, result.changes), (pf.REPAIRED, ["delete Pod workspace/gemma-adapter-reap-a"]), result.detail)
        self.assertNotIn("Pod workspace/gemma-adapter-reap-a", self.objects())
        self.assertIn("Job workspace/gemma-adapter-reap", self.objects())
        self.assertIn("AIMArtifact workspace/gemma", self.objects())
        self.assertNotIn("left running", result.detail)

    def test_a_cache_workload_whose_second_pod_set_asks_for_a_gpu_is_in_the_way(self) -> None:
        [_, _, workload] = self._profile_cache(("kueue.x-k8s.io/v1beta1", "Workload", "job-gemma-convert"))
        workload["spec"] = {"podSets": [{"template": {"spec": {"containers": [{"name": "fetch"}]}}},
                                        {"template": {"spec": {"containers": [{"resources": {"limits": {"amd.com/gpu": "1"}}}]}}}]}
        self.assertEqual(self.fix("reset-workloads").changes, ["delete AIMArtifact workspace/gemma"])

    def test_a_job_left_running_is_not_named_once_its_cache_is_removed(self) -> None:
        fc.add_project_namespace(self.state, "workspace")
        fc.add_profile_cache(self.state, "workspace", "gemma-cache")
        [artifact, _, _] = fc.add_workload(self.state, "workspace", [(AIM, "AIMArtifact", "gemma"), ("batch/v1", "Job", "gemma-reap"),
                                                                      ("v1", "Pod", "gemma-reap-a")])
        artifact["metadata"]["labels"] = {pf.PROFILE_CACHE_LABEL: "gemma-cache"}
        [job, _] = fc.add_workload(self.state, "workspace", [("batch/v1", "Job", "gemma-convert"), ("v1", "Pod", "gemma-convert-a")], gpus=1)
        job["metadata"]["ownerReferences"] = [{"apiVersion": AIM, "kind": "AIMArtifact", "name": "gemma", "controller": True}]
        result = self.fix("reset-workloads")
        self.assertEqual((result.status, result.changes), (pf.REPAIRED, ["delete AIMArtifact workspace/gemma"]), result.detail)
        self.assertNotIn("left running", result.detail)

    def test_a_download_no_profile_cache_manages_is_reset(self) -> None:
        fc.add_project_namespace(self.state, "workspace")
        fc.add_workload(self.state, "workspace", [(AIM, "AIMArtifact", "adapter"), ("batch/v1", "Job", "adapter-download"),
                                                  ("v1", "Pod", "adapter-download-a")])
        result = self.fix("reset-workloads")
        self.assertEqual((result.status, result.changes), (pf.REPAIRED, ["delete AIMArtifact workspace/adapter"]), result.detail)
        self.assertNotIn("AIMArtifact workspace/adapter", self.objects())

    def test_a_pod_holding_another_vendors_gpu_is_released(self) -> None:
        [_, pod] = fc.add_workload(self.state, "tools", [(APPS, "StatefulSet", "trainer"), ("v1", "Pod", "trainer-0")])
        pod["spec"]["containers"][0]["resources"] = {"limits": {"nvidia.com/gpu": "1"}}
        result = self.fix("reset-workloads")
        self.assertEqual((result.status, result.changes), (pf.REPAIRED, ["scale StatefulSet tools/trainer to zero"]), result.detail)

    def test_a_project_cronjob_between_runs_is_removed_and_a_suspended_one_kept(self) -> None:
        fc.add_project_namespace(self.state, "team")
        [_] = fc.add_workload(self.state, "team", [("batch/v1", "CronJob", "nightly-eval")])
        [paused] = fc.add_workload(self.state, "team", [("batch/v1", "CronJob", "paused")])
        paused["spec"] = {"suspend": True}
        result = self.fix("reset-workloads")
        self.assertEqual((result.status, result.changes), (pf.REPAIRED, ["delete CronJob team/nightly-eval"]), result.detail)

    def test_a_rebuilt_object_that_takes_a_gpu_again_still_fails(self) -> None:
        fc.add_project_namespace(self.state, "team")
        [service, pod] = fc.add_workload(self.state, "team", [("aim.example.com/v1", "AIMService", "chat"), ("v1", "Pod", "chat-a")], gpus=1)
        service["rebuilt"] = [pod]
        self.assertEqual(self.fix("reset-workloads").status, pf.FAILED)

    def test_a_finished_queued_job_is_not_in_the_way(self) -> None:
        fc.add_project_namespace(self.state, "team")
        [_, workload] = fc.add_workload(self.state, "team", [("batch/v1", "Job", "done"), ("kueue.x-k8s.io/v1beta1", "Workload", "job-done")])
        workload["status"] = {"conditions": [{"type": "Finished", "status": "True"}]}
        self.assertEqual(self.fix("reset-workloads").status, pf.CLEAN)

    def _slow_runner(self) -> dict:
        fc.add_project_namespace(self.state, "team")
        [_, pod] = fc.add_workload(self.state, "team", [(APPS, "StatefulSet", "runner"), ("v1", "Pod", "runner-0")], gpus=1)
        pod["slow_grace"] = True
        pod["spec"]["terminationGracePeriodSeconds"] = 5700
        return pod

    def test_a_pod_with_a_long_grace_period_is_ended_before_its_owner_is_scaled(self) -> None:
        self._slow_runner()
        result = self.fix("reset-workloads")
        self.assertEqual(result.status, pf.REPAIRED, result.detail)
        self.assertEqual(result.changes, ["end pod team/runner-0 within 30s", "scale StatefulSet team/runner to zero"])
        self.assertEqual([o for o in self.objects() if "team/" in o], ["StatefulSet team/runner"])

    def test_a_pod_already_shutting_down_slowly_fails_the_reset_and_is_never_forced(self) -> None:
        pod = self._slow_runner()
        pod["metadata"]["deletionTimestamp"] = "2026-01-01T00:00:00Z"
        pod["metadata"]["deletionGracePeriodSeconds"] = 5700
        result = self.fix("reset-workloads")
        self.assertEqual(result.status, pf.FAILED)
        self.assertIn("Pod team/runner-0", result.detail)
        self.assertEqual(result.changes, ["scale StatefulSet team/runner to zero", "end pod team/runner-0 within 30s"])

    def test_a_pod_a_finalizer_keeps_through_a_slow_shutdown_fails_the_reset(self) -> None:
        pod = self._slow_runner()
        pod["metadata"].update(deletionTimestamp="2026-01-01T00:00:00Z", deletionGracePeriodSeconds=5700,
                               finalizers=["kueue.x-k8s.io/managed"])
        result = self.fix("reset-workloads")
        self.assertEqual(result.status, pf.FAILED)
        self.assertIn("Pod team/runner-0", result.detail)

    def test_a_daemonset_holding_a_gpu_is_deleted(self) -> None:
        fc.add_workload(self.state, "tools", [(APPS, "DaemonSet", "user-model"), ("v1", "Pod", "user-model-a")], gpus=1)
        result = self.fix("reset-workloads")
        self.assertEqual((result.status, result.changes), (pf.REPAIRED, ["delete DaemonSet tools/user-model"]), result.detail)
        self.assertEqual([o for o in self.objects() if "tools/" in o], [])

    def test_a_daemonset_in_a_project_namespace_is_deleted(self) -> None:
        fc.add_project_namespace(self.state, "team")
        fc.add_workload(self.state, "team", [(APPS, "DaemonSet", "agent"), ("v1", "Pod", "agent-a")])
        result = self.fix("reset-workloads")
        self.assertEqual((result.status, result.changes), (pf.REPAIRED, ["delete DaemonSet team/agent"]), result.detail)

    def test_a_platform_daemonset_without_gpus_outside_projects_is_left_alone(self) -> None:
        fc.add_workload(self.state, "kube-system", [(APPS, "DaemonSet", "device-plugin"), ("v1", "Pod", "device-plugin-a")])
        result = self.fix("reset-workloads")
        self.assertEqual((result.status, result.changes), (pf.CLEAN, []), result.detail)

    def test_a_static_pod_holding_a_gpu_fails_the_reset_without_touching_the_node(self) -> None:
        fc.add_workload(self.state, "tools", [("v1", "Node", "gpu-node"), ("v1", "Pod", "static-model")], gpus=1)
        result = self.fix("reset-workloads")
        self.assertEqual((result.status, result.changes), (pf.FAILED, []), result.detail)
        self.assertIn("Pod tools/static-model", result.detail)

    def test_the_autoscaler_of_a_scaled_controller_is_removed_first(self) -> None:
        fc.add_project_namespace(self.state, "team")
        fc.add_workload(self.state, "team", [(APPS, "StatefulSet", "runner"), ("v1", "Pod", "runner-0")], gpus=1)
        [_, hpa] = fc.add_workload(self.state, "team", [("keda.sh/v1alpha1", "ScaledObject", "runner"),
                                                        ("autoscaling/v2", "HorizontalPodAutoscaler", "keda-hpa-runner")])
        hpa["spec"] = {"scaleTargetRef": {"apiVersion": "apps/v1", "kind": "StatefulSet", "name": "runner"}}
        result = self.fix("reset-workloads")
        self.assertEqual(result.status, pf.REPAIRED, result.detail)
        self.assertEqual(result.changes, ["delete ScaledObject team/runner", "scale StatefulSet team/runner to zero"])

    def test_a_project_pod_that_holds_no_gpu_is_still_removed(self) -> None:
        fc.add_project_namespace(self.state, "team")
        fc.add_workload(self.state, "team", [(APPS, "StatefulSet", "runner"), ("v1", "Pod", "runner-0")])
        self.assertEqual(self.fix("reset-workloads").status, pf.REPAIRED)
        self.assertEqual(self.state["changes"], ["scale StatefulSet team/runner to 0"])

    def test_what_a_run_in_progress_and_the_runner_need_is_kept(self) -> None:
        running = fc.add_run_leftovers(self.state, "700", "in_progress")
        self.state["namespace_labels"][running] = f"p-{running}"
        fc.add_workload(self.state, running, [(APPS, "Deployment", "aim"), ("v1", "Pod", "aim-a")], gpus=1)
        fc.add_workload(self.state, pf.RUNNER_NS, [("v1", "Pod", "e2e-tests-a")], gpus=1)
        self.assertEqual(self.fix("reset-workloads").status, pf.CLEAN)
        self.assertEqual(self.state["changes"], [])

    def test_platform_pods_without_a_gpu_and_finished_pods_are_left_alone(self) -> None:
        fc.add_workload(self.state, "monitoring", [(APPS, "Deployment", "grafana"), ("v1", "Pod", "grafana-a")])
        fc.add_project_namespace(self.state, "team")
        fc.add_workload(self.state, "team", [("v1", "Pod", "done")], phase="Succeeded")
        self.assertEqual(self.fix("reset-workloads").status, pf.CLEAN)
        self.assertEqual(self.state["changes"], [])

    def test_a_gpu_pod_whose_controller_brings_it_back_fails_the_repair(self) -> None:
        fc.add_workload(self.state, "tools", [("v1", "Pod", "stubborn")], gpus=1, respawns=True)
        result = self.fix("reset-workloads")
        self.assertEqual(result.status, pf.FAILED)
        self.assertIn("Pod tools/stubborn", result.detail)

    def test_dry_run_changes_nothing(self) -> None:
        fc.add_workload(self.state, "tools", [("v1", "Pod", "editor")], gpus=1)
        result = self.fix("reset-workloads", dry_run=True)
        self.assertEqual(result.status, pf.REFUSED)
        self.assertIn("Pod tools/editor", result.detail)
        self.assertEqual(self.state["changes"], [])

    def test_nothing_is_changed_without_the_cluster_lock(self) -> None:
        fc.add_workload(self.state, "tools", [("v1", "Pod", "editor")], gpus=1)
        self.state["lock"] = None
        self.assertEqual(self.fix("reset-workloads").status, pf.REFUSED)
        self.assertEqual(self.state["changes"], [])


class SnapshotTest(FixerTest):
    def test_deletes_a_finished_runs_snapshot_the_cluster_matches(self) -> None:
        name = fc.add_unverified_snapshot(self.state, "42550147951-1")
        self.state["github_runs"]["42550147951"] = "completed"
        result = self.fix("restore-snapshot")
        self.assertEqual(result.status, pf.REPAIRED, result.detail)
        self.assertEqual(self.state["changes"], [f"delete configmap {name}"])

    def test_an_image_from_another_slots_deploy_does_not_block_the_deletion(self) -> None:
        fc.add_unverified_snapshot(self.state, "100-1", image="registry.example.com/airm-api:2.0.0")
        self.state["github_runs"]["100"] = "completed"
        self.assertEqual(self.fix("restore-snapshot").status, pf.REPAIRED)
        self.assertIn("image differs", self.output)

    def test_a_source_that_differs_from_the_snapshot_keeps_it(self) -> None:
        name = fc.add_unverified_snapshot(self.state, "100-1", sources_match=False)
        self.state["github_runs"]["100"] = "completed"
        result = self.fix("restore-snapshot")
        self.assertEqual(result.status, pf.REFUSED)
        self.assertIn(name, self.state["configmaps"])

    def test_a_snapshot_of_a_run_in_progress_is_kept(self) -> None:
        name = fc.add_unverified_snapshot(self.state, "100-1")
        self.state["github_runs"]["100"] = "in_progress"
        self.assertEqual(self.fix("restore-snapshot").status, pf.REFUSED)
        self.assertIn(name, self.state["configmaps"])

    def test_a_status_argocd_computed_for_an_older_source_keeps_the_snapshot(self) -> None:
        name = fc.add_unverified_snapshot(self.state, "100-1")
        self.state["github_runs"]["100"] = "completed"
        fc.compare_stale_source(self.state, "aiwb")
        result = self.fix("restore-snapshot")
        self.assertEqual(result.status, pf.REFUSED)
        self.assertIn("compared", result.detail)
        self.assertIn(name, self.state["configmaps"])

    def test_a_leased_override_is_left_alone(self) -> None:
        fc.add_unverified_snapshot(self.state, "100-1")
        self.state["github_runs"]["100"] = "completed"
        self.state["applications"]["cluster-forge"]["metadata"]["annotations"]["e2e.silogen.ai/override-owner"] = "200-1"
        self.assertEqual(self.fix("restore-snapshot").status, pf.REFUSED)
        self.assertEqual(self.state["changes"], [])

    def test_a_changed_sync_policy_keeps_the_snapshot(self) -> None:
        fc.add_unverified_snapshot(self.state, "100-1")
        self.state["github_runs"]["100"] = "completed"
        self.state["applications"]["cluster-forge"]["spec"]["syncPolicy"]["automated"] = None
        self.assertEqual(self.fix("restore-snapshot").status, pf.REFUSED)
        self.assertEqual(self.state["changes"], [])

    def test_a_restore_still_syncing_keeps_the_snapshot(self) -> None:
        name = fc.add_unverified_snapshot(self.state, "100-1")
        self.state["github_runs"]["100"] = "completed"
        fc.unsettle(self.state, "airm")
        self.assertEqual(self.fix("restore-snapshot").status, pf.REFUSED)
        self.assertIn(name, self.state["configmaps"])

    def test_a_degraded_service_keeps_the_snapshot(self) -> None:
        name = fc.add_unverified_snapshot(self.state, "100-1")
        self.state["github_runs"]["100"] = "completed"
        fc.unsettle(self.state, "aiwb", phase="Succeeded", health="Degraded")
        self.assertEqual(self.fix("restore-snapshot").status, pf.REFUSED)
        self.assertIn(name, self.state["configmaps"])

    def test_a_pending_sync_operation_keeps_the_snapshot(self) -> None:
        name = fc.add_unverified_snapshot(self.state, "100-1")
        self.state["github_runs"]["100"] = "completed"
        self.state["applications"]["airm"]["operation"] = {"sync": {}}
        self.assertEqual(self.fix("restore-snapshot").status, pf.REFUSED)
        self.assertIn(name, self.state["configmaps"])

    def test_a_match_that_does_not_last_keeps_the_snapshot(self) -> None:
        name = fc.add_unverified_snapshot(self.state, "100-1")
        self.state["github_runs"]["100"] = "completed"
        reads = [0]
        real = pf.run

        def flapping(cmd: list[str], timeout: int = 60) -> tuple[int, str, str]:
            if cmd[1:4] == ["--request-timeout=20s", "get", "application"] and cmd[4] == "airm":
                reads[0] += 1
                if reads[0] == 3:  # each sample reads airm twice; the second sample sees a rollout start again
                    fc.unsettle(self.state, "airm")
            return real(cmd, timeout)

        pf.run = flapping
        self.assertEqual(self.fix("restore-snapshot").status, pf.REFUSED)
        self.assertIn(name, self.state["configmaps"])
        self.assertGreaterEqual(reads[0], 3)

    def test_a_paused_parent_keeps_the_snapshot_whatever_the_pause_value(self) -> None:
        name = fc.add_unverified_snapshot(self.state, "100-1")
        self.state["github_runs"]["100"] = "completed"
        self.state["applications"]["cluster-forge"]["metadata"]["annotations"]["argocd.argoproj.io/skip-reconcile"] = "yes"
        self.assertEqual(self.fix("restore-snapshot").status, pf.REFUSED)
        self.assertIn(name, self.state["configmaps"])

    def test_an_out_of_sync_service_keeps_the_snapshot(self) -> None:
        name = fc.add_unverified_snapshot(self.state, "100-1")
        self.state["github_runs"]["100"] = "completed"
        fc.unsettle(self.state, "aiwb", phase="Succeeded", health="Healthy", sync="OutOfSync")
        self.assertEqual(self.fix("restore-snapshot").status, pf.REFUSED)
        self.assertIn(name, self.state["configmaps"])

    def test_a_snapshot_it_cannot_parse_is_kept(self) -> None:
        name = fc.add_unverified_snapshot(self.state, "100-1")
        self.state["github_runs"]["100"] = "completed"
        self.state["configmaps"][name]["data"]["deployment-images.json"] = '[{"namespace": "airm"}]'
        self.assertEqual(self.fix("restore-snapshot").status, pf.UNKNOWN)
        self.assertIn(name, self.state["configmaps"])

    def test_dry_run_keeps_a_deletable_snapshot(self) -> None:
        name = fc.add_unverified_snapshot(self.state, "100-1")
        self.state["github_runs"]["100"] = "completed"
        self.assertEqual(self.fix("restore-snapshot", dry_run=True).status, pf.REFUSED)
        self.assertIn(name, self.state["configmaps"])

    def test_a_snapshot_still_present_after_its_deletion_is_a_failed_repair(self) -> None:
        fc.add_unverified_snapshot(self.state, "100-1")
        self.state["github_runs"]["100"] = "completed"
        real = pf.run
        pf.run = lambda cmd, timeout=60: (0, "", "") if cmd[1:3] == ["delete", "configmap"] else real(cmd, timeout)
        self.assertEqual(self.fix("restore-snapshot").status, pf.FAILED)

    def test_a_snapshot_without_the_restore_unverified_label_is_not_this_fixers(self) -> None:
        name = fc.add_unverified_snapshot(self.state, "100-1")
        self.state["configmaps"][name]["labels"] = {}
        self.assertEqual(self.fix("restore-snapshot").status, pf.CLEAN)


class LonghornTest(FixerTest):
    def test_a_healthy_longhorn_mounts_a_fresh_shared_volume_and_cleans_up_its_probe(self) -> None:
        result = self.fix("longhorn")
        self.assertEqual(result.status, pf.CLEAN, result.detail)
        self.assertEqual(self.state["changes"], [])
        self.assertNotIn(fc.PROBE_NS, self.state["namespaces"])

    def test_a_csi_plugin_that_is_not_ready_is_restarted_and_shared_volumes_mount_again(self) -> None:
        fc.break_csi_plugin(self.state)
        result = self.fix("longhorn")
        self.assertEqual(result.status, pf.REPAIRED, result.detail)
        self.assertEqual(self.state["changes"], ["restart longhorn pod longhorn-csi-plugin-a"])
        self.assertNotIn(fc.PROBE_NS, self.state["namespaces"])

    def test_shared_storage_that_still_cannot_mount_is_reported_as_failed(self) -> None:
        fc.break_rwx_without_cause(self.state)
        result = self.fix("longhorn")
        self.assertEqual(result.status, pf.FAILED)
        self.assertIn("not ready for workloads", result.detail)
        self.assertNotIn(fc.PROBE_NS, self.state["namespaces"])

    def test_a_crash_looping_share_manager_of_a_finished_run_is_restarted(self) -> None:
        name = fc.add_run_leftovers(self.state, "100", "completed")
        fc.add_stuck_share_manager(self.state, "pvc-100", name)
        result = self.fix("longhorn")
        self.assertEqual(result.status, pf.REPAIRED, result.detail)
        self.assertEqual(self.state["changes"], ["restart longhorn pod share-manager-pvc-100"])

    def test_a_crash_looping_share_manager_of_another_workload_is_left_alone(self) -> None:
        fc.add_stuck_share_manager(self.state, "pvc-demo-2", "demo")
        result = self.fix("longhorn")
        self.assertEqual(result.status, pf.CLEAN, result.detail)
        self.assertEqual(self.state["changes"], [])
        self.assertIn("pvc-demo-2", result.detail)

    def test_a_share_manager_of_a_run_still_in_progress_is_left_alone(self) -> None:
        name = fc.add_run_leftovers(self.state, "200", "in_progress")
        fc.add_stuck_share_manager(self.state, "pvc-200", name)
        self.assertEqual(self.fix("longhorn").status, pf.CLEAN)
        self.assertEqual(self.state["changes"], [])

    def test_an_orphan_volume_of_a_finished_run_is_deleted_and_no_other(self) -> None:
        self.state["github_runs"]["100"] = "completed"
        fc.add_orphan_volume(self.state, "pvc-100", "e2e-ci100-testing")
        fc.add_orphan_volume(self.state, "pvc-other", "team-a")
        result = self.fix("longhorn")
        self.assertEqual(result.status, pf.REPAIRED, result.detail)
        self.assertEqual(self.state["changes"], ["delete longhorn volume pvc-100"])

    def test_a_volume_whose_finished_runs_namespace_still_exists_is_kept(self) -> None:
        name = fc.add_run_leftovers(self.state, "100", "completed")
        fc.add_orphan_volume(self.state, "pvc-100", name)
        self.assertEqual(self.fix("longhorn").status, pf.CLEAN)
        self.assertEqual(self.state["changes"], [])

    def test_nothing_is_restarted_or_probed_without_the_lease(self) -> None:
        fc.break_csi_plugin(self.state)
        fc.hold_lock(self.state, "e2e-tests-999-1-airm-tests", int(time.time()) + 1800)
        self.assertEqual(self.fix("longhorn").status, pf.REFUSED)
        self.assertEqual(self.state["changes"], [])
        self.assertNotIn(fc.PROBE_NS, self.state["namespaces"])

    def test_no_probe_is_created_once_another_lane_takes_the_cluster(self) -> None:
        real = pf._default_longhorn_class

        def lane_takes_over() -> Any:
            fc.hold_lock(self.state, "e2e-tests-999-1-airm-tests", int(time.time()) + 1800)
            return real()

        pf._default_longhorn_class = lane_takes_over
        self.addCleanup(setattr, pf, "_default_longhorn_class", real)
        self.assertEqual(self.fix("longhorn").status, pf.FAILED)
        self.assertIsNone(self.state["longhorn"]["probe"])

    def test_a_probe_volume_a_retaining_class_keeps_is_reclaimed_under_the_lease(self) -> None:
        self.state["longhorn"]["reclaim_policy"] = "Retain"
        result = self.fix("longhorn")
        self.assertEqual(result.status, pf.CLEAN, result.detail)
        self.assertEqual(self.state["longhorn"]["probe_pvs"], [])
        self.assertEqual(self.state["longhorn"]["probe_volumes"], [])
        self.assertEqual(self.state["longhorn"]["probe_reclaims"], [(OWNER, "volume pvc-probe-1"), (OWNER, "pv pvc-probe-1")])

    def test_a_probe_volume_cleanup_stopped_midway_is_finished_by_the_next_run(self) -> None:
        self.state["longhorn"]["reclaim_policy"] = "Retain"
        real = pf.run
        lost = [False]

        def lease_lost_after_first_delete(cmd: list[str], timeout: int = 60) -> Any:
            result = real(cmd, timeout)
            if cmd[1:3] in (["delete", "volumes.longhorn.io"], ["delete", "pv"]) and not lost[0]:
                lost[0] = True
                fc.hold_lock(self.state, "e2e-tests-999-1-airm-tests", int(time.time()) + 1800)
            return result

        pf.run = lease_lost_after_first_delete
        self.assertEqual(self.fix("longhorn").status, pf.FAILED)
        pf.run = real
        # Whatever was left, the PV that names the first probe's volume is still there for the next run.
        self.assertEqual(self.state["longhorn"]["probe_pvs"], ["pvc-probe-1"])
        self.state["longhorn"]["probe_reclaims"] = []
        fc.hold_lock(self.state, OWNER, int(time.time()) + 1800)
        self.fix("longhorn")
        # The next run removes the first probe's leftovers as well as its own second probe.
        self.assertIn((OWNER, "pv pvc-probe-1"), self.state["longhorn"]["probe_reclaims"])
        self.assertEqual(self.state["longhorn"]["probe_pvs"], [])
        self.assertEqual(self.state["longhorn"]["probe_volumes"], [])

    def test_a_retained_probe_volume_is_reclaimed_before_the_next_probe_is_made(self) -> None:
        # Cleanup alone, isolated from making a new probe: a later run whose probe never starts still collects it.
        self.state["longhorn"]["reclaim_policy"] = "Retain"
        self.state["longhorn"]["probe_pvs"] = ["pvc-probe-old"]
        self.state["longhorn"]["probe_volumes"] = ["pvc-probe-old"]
        pf.Lease.owner = OWNER
        pf._reclaim_probe_volumes()
        self.assertEqual(self.state["longhorn"]["probe_pvs"], [])
        self.assertEqual(self.state["longhorn"]["probe_volumes"], [])
        self.assertEqual(self.state["longhorn"]["probe_reclaims"], [(OWNER, "volume pvc-probe-old"), (OWNER, "pv pvc-probe-old")])

    def test_a_probe_volume_the_class_deletes_needs_no_reclaim(self) -> None:
        self.assertEqual(self.fix("longhorn").status, pf.CLEAN)
        self.assertEqual(self.state["longhorn"].get("probe_reclaims", []), [])

    def test_the_preview_names_only_share_managers_the_repair_would_restart(self) -> None:
        self.state["github_runs"]["100"] = "completed"
        fc.add_stuck_share_manager(self.state, "pvc-100", "e2e-ci100-testing")
        fc.add_stuck_share_manager(self.state, "pvc-other", "demo")
        result = self.fix("longhorn", dry_run=True)
        would, _, left = result.detail.partition("; left alone")
        self.assertIn("pvc-100", would)
        self.assertNotIn("pvc-other", would)
        self.assertIn("pvc-other", left)
        self.assertEqual(self.state["changes"], [])

    def test_an_old_probe_is_not_deleted_once_another_lane_takes_the_cluster(self) -> None:
        self.state["namespaces"].append(fc.PROBE_NS)
        real = pf._default_longhorn_class

        def lane_takes_over() -> Any:
            fc.hold_lock(self.state, "e2e-tests-999-1-airm-tests", int(time.time()) + 1800)
            return real()

        pf._default_longhorn_class = lane_takes_over
        self.addCleanup(setattr, pf, "_default_longhorn_class", real)
        self.assertEqual(self.fix("longhorn").status, pf.FAILED)
        self.assertEqual(self.state["longhorn"].get("probe_deletes", []), [])
        self.assertIn(fc.PROBE_NS, self.state["namespaces"])

    def test_the_probe_is_not_removed_once_another_lane_takes_the_cluster_mid_probe(self) -> None:
        real = pf._mount_probe

        def lane_takes_over(storage_class: str) -> str:
            problem = real(storage_class)
            fc.hold_lock(self.state, "e2e-tests-999-1-airm-tests", int(time.time()) + 1800)
            return problem

        pf._mount_probe = lane_takes_over
        self.addCleanup(setattr, pf, "_mount_probe", real)
        self.assertEqual(self.fix("longhorn").status, pf.FAILED)
        self.assertEqual(self.state["longhorn"].get("probe_deletes", []), [])
        self.assertIn(fc.PROBE_NS, self.state["namespaces"])

    def test_every_probe_deletion_is_made_while_the_lease_is_ours(self) -> None:
        self.state["namespaces"].append(fc.PROBE_NS)
        self.assertEqual(self.fix("longhorn").status, pf.CLEAN)
        self.assertEqual(self.state["longhorn"]["probe_deletes"], [OWNER, OWNER])
        self.assertNotIn(fc.PROBE_NS, self.state["namespaces"])

    def test_a_probe_that_mounts_but_is_not_removed_is_a_failed_repair(self) -> None:
        real = pf._mount_probe

        def stuck(storage_class: str) -> str:
            self.state["longhorn"]["probe_stuck"] = True
            return real(storage_class)

        pf._mount_probe = stuck
        self.addCleanup(setattr, pf, "_mount_probe", real)
        result = self.fix("longhorn")
        self.assertEqual(result.status, pf.FAILED, result.detail)
        self.assertIn("was not removed", result.detail)

    def test_a_probe_that_fails_to_apply_is_still_removed(self) -> None:
        real = pf.run

        def apply_fails(cmd: list[str], timeout: int = 60) -> Any:
            if cmd[1:3] == ["apply", "-f"]:
                self.state["namespaces"].append(fc.PROBE_NS)
                return 1, "", "admission webhook denied the pod"
            return real(cmd, timeout)

        pf.run = apply_fails
        result = self.fix("longhorn")
        self.assertEqual(result.status, pf.FAILED, result.detail)
        self.assertIn("cannot create the storage probe", result.detail)
        self.assertNotIn(fc.PROBE_NS, self.state["namespaces"])

    def test_a_cluster_whose_default_class_is_not_longhorn_is_not_probed(self) -> None:
        self.state["default_class_provisioner"] = "rancher.io/local-path"
        result = self.fix("longhorn")
        self.assertEqual(result.status, pf.CLEAN, result.detail)
        self.assertEqual(self.state["longhorn"].get("probes_made", 0), 0)
        self.assertIn("not Longhorn", result.detail)

    def test_a_volume_a_differently_named_retained_pv_still_references_is_kept(self) -> None:
        self.state["github_runs"]["100"] = "completed"
        fc.add_retained_pv(self.state, "retained-pv", "retained-volume", "e2e-ci100-testing")
        result = self.fix("longhorn")
        self.assertEqual(result.status, pf.CLEAN, result.detail)
        self.assertIn("retained-volume", [v["name"] for v in self.state["longhorn"]["volumes"]])
        self.assertEqual(self.state["changes"], [])

    def test_a_restarted_csi_plugin_that_never_comes_back_fails_although_another_node_is_ready(self) -> None:
        fc.add_csi_plugin_that_is_never_replaced(self.state)
        result = self.fix("longhorn")
        self.assertEqual(result.status, pf.FAILED, result.detail)
        self.assertIn("still not Ready", result.detail)
        self.assertEqual(self.state["longhorn"].get("probes_made", 0), 0)

    def test_an_instance_manager_recreated_under_its_own_name_counts_as_replaced(self) -> None:
        pod = next(p for p in self.state["longhorn"]["pods"] if p["labels"].get("longhorn.io/component") == "instance-manager")
        pod["ready"] = False
        result = self.fix("longhorn")
        self.assertEqual(result.status, pf.REPAIRED, result.detail)

    def test_a_cluster_without_longhorn_is_clean(self) -> None:
        self.state["namespaces"].remove(fc.LONGHORN_NS)
        self.assertEqual(self.fix("longhorn").status, pf.CLEAN)


class _Stub(http.server.BaseHTTPRequestHandler):
    """Answers every request with the JSON the test sets, and records the requested target."""
    body = b'{"status": "completed"}'
    status = 200
    seen: list[str] = []

    def log_message(self, *args: Any) -> None:
        pass

    received: list[tuple[str, str | None, bytes]] = []

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        type(self).seen.append(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        type(self).received.append((self.command, self.headers.get("Content-Type"), self.rfile.read(length)))
        self.send_response(self.status)
        self.send_header("Content-Length", str(len(self.body)))
        self.end_headers()
        self.wfile.write(self.body)

    do_POST = do_PUT = do_GET


class HttpTest(unittest.TestCase):
    def setUp(self) -> None:
        # These tests talk to real local servers; a proxy in the developer's or runner's environment would
        # answer for them. The proxy-bypass test sets its own proxy over this.
        clean = {k: "" for k in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY")}
        patcher = unittest.mock.patch.dict(os.environ, {**clean, "no_proxy": "*", "NO_PROXY": "*"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _serve(self, tls: ssl.SSLContext | None = None) -> int:
        _Stub.seen, _Stub.received, _Stub.status, _Stub.body = [], [], 200, b'{"status": "completed"}'
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
        if tls is not None:
            server.socket = tls.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return int(server.server_address[1])

    def test_an_unreachable_endpoint_is_a_read_error(self) -> None:
        port = self._serve()
        for url in ("http://127.0.0.1:1/v1/projects", "http://nonexistent.invalid/v1/projects"):
            with self.subTest(url=url), self.assertRaises(pf.ReadError):
                pf.http_json("GET", url)
        self.assertIsNotNone(port)

    def test_a_payload_is_sent_as_a_json_body(self) -> None:
        port = self._serve()
        pf.http_json("PUT", f"http://127.0.0.1:{port}/v1/projects/p", payload={"quota": {"gpuCount": 0}})
        self.assertEqual(_Stub.received, [("PUT", "application/json", b'{"quota": {"gpuCount": 0}}')])

    def test_a_success_that_is_not_json_is_a_read_error(self) -> None:
        port = self._serve()
        _Stub.body = b"<html>login</html>"
        with self.assertRaises(pf.ReadError):
            pf.http_json("GET", f"http://127.0.0.1:{port}/v1/projects")

    def test_github_is_verified_even_when_the_cluster_is_not(self) -> None:
        calls: list[bool] = []
        real = pf.http_json

        def record(method: str, url: str, headers: Any = None, form: Any = None, verify: bool = False, service_host: Any = None) -> Any:
            calls.append(verify)
            return 200, {"status": "completed"}

        pf.http_json = record
        self.addCleanup(setattr, pf, "http_json", real)
        self.assertTrue(pf.RunStates("o/r", "t", "https://api.example.com").finished("1"))
        self.assertEqual(calls, [True])

    def test_a_forwarded_request_bypasses_a_configured_proxy(self) -> None:
        port = self._serve()
        # A proxy that does not exist: a request sent to it fails, one that bypasses it reaches the stub.
        with unittest.mock.patch.dict(os.environ, {"http_proxy": "http://127.0.0.1:1", "HTTP_PROXY": "http://127.0.0.1:1", "no_proxy": "", "NO_PROXY": ""}):
            code, body = pf.http_json("GET", f"http://127.0.0.1:{port}/v1/projects", service_host="airm-api.airm.svc.cluster.local")
        self.assertEqual((code, body), (200, {"status": "completed"}))
        self.assertEqual(_Stub.seen, ["/v1/projects"])

    def test_a_forwarded_https_request_is_verified_against_the_services_name(self) -> None:
        directory = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, directory, True)
        cert, key = directory / "cert.pem", directory / "key.pem"
        name = "keycloak.keycloak.svc.cluster.local"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", f"/CN={name}",
                        "-addext", f"subjectAltName=DNS:{name}", "-keyout", str(key), "-out", str(cert)],
                       check=True, capture_output=True)
        server_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server_tls.load_cert_chain(cert, key)
        port = self._serve(server_tls)
        trusting = ssl.create_default_context(cafile=str(cert))
        url = f"https://127.0.0.1:{port}/realms/airm"
        with unittest.mock.patch.object(pf.ssl, "create_default_context", return_value=trusting):
            self.assertEqual(pf.http_json("GET", url, verify=True, service_host=name)[0], 200)
            # The certificate is for the Service, not for 127.0.0.1: checked against the address, it is refused.
            with self.assertRaises(pf.ReadError):
                pf.http_json("GET", url, verify=True)


class ReleaseProjectQuotasTest(FixerTest):
    def _project(self, name: str, gpus: int, **extra: Any) -> dict:
        fc.add_project_namespace(self.state, name)
        project = next(p for p in self.state["airm_projects"] if p["name"] == name)
        project.update(gpus=gpus, **extra)
        return project

    def test_every_project_outside_a_run_gives_its_gpu_quota_up(self) -> None:
        self._project("team-a", 1)
        self._project("team-b", 2)
        self._project("idle", 0)
        result = self.fix("release-project-quotas")
        self.assertEqual(result.status, pf.REPAIRED, result.detail)
        self.assertEqual(result.changes, ["set the GPU quota of project team-a from 1 to zero",
                                          "set the GPU quota of project team-b from 2 to zero"])
        self.assertEqual({p["name"]: p.get("gpus", 0) for p in self.state["airm_projects"]},
                         {"demo": 0, "team-a": 0, "team-b": 0, "idle": 0})
        # The listing carries the quota, so no project is read one by one.
        self.assertEqual([u for m, u, _ in self.requests if m == "GET" and "/v1/projects/" in u], [])

    def test_a_runs_own_project_and_another_clusters_keep_their_quota(self) -> None:
        name = fc.add_run_leftovers(self.state, "200", "in_progress")
        next(p for p in self.state["airm_projects"] if p["name"] == name)["gpus"] = 2
        fc.add_foreign_project(self.state, "elsewhere")
        self.state["airm_projects"][-1]["gpus"] = 3
        result = self.fix("release-project-quotas")
        self.assertEqual((result.status, result.changes), (pf.CLEAN, []), result.detail)

    def test_a_queue_still_reserving_gpus_fails_the_release(self) -> None:
        self._project("team-a", 1, queue_lags=True)
        result = self.fix("release-project-quotas")
        self.assertEqual(result.status, pf.FAILED)
        self.assertIn("team-a", result.detail)

    def test_a_retry_still_fails_while_a_zeroed_projects_queue_reserves_gpus(self) -> None:
        self._project("team-a", 1, queue_lags=True)
        self.assertEqual(self.fix("release-project-quotas").status, pf.FAILED)
        retry = self.fix("release-project-quotas")
        self.assertEqual(retry.status, pf.FAILED, retry.detail)
        self.assertIn("team-a", retry.detail)

    def test_a_queue_that_catches_up_after_the_quota_went_to_zero_is_clean(self) -> None:
        project = self._project("team-a", 0)
        project["queue_gpus"] = 1
        def sleep_then_catch_up(seconds: float) -> None:
            self._sleep(seconds)
            project["queue_gpus"] = 0

        with unittest.mock.patch.object(pf, "sleep", sleep_then_catch_up):
            result = self.fix("release-project-quotas")
        self.assertEqual((result.status, result.changes), (pf.CLEAN, []), result.detail)
        # Clean only once the queue reserves nothing, not on the zero quota alone.
        self.assertEqual(project["queue_gpus"], 0)

    def test_a_project_being_deleted_is_left_to_its_deletion_and_the_rest_still_give_up_their_quota(self) -> None:
        self._project("team-a", 1, status="Deleting", queue_gpus=0)
        self._project("team-b", 2)
        result = self.fix("release-project-quotas")
        self.assertEqual(result.status, pf.REPAIRED, result.detail)
        self.assertEqual(result.changes, ["set the GPU quota of project team-b from 2 to zero"])

    def test_a_project_being_deleted_whose_queue_still_reserves_gpus_fails_the_release(self) -> None:
        self._project("team-a", 1, status="Deleting")
        result = self.fix("release-project-quotas")
        self.assertEqual(result.status, pf.FAILED, result.detail)
        self.assertIn("team-a", result.detail)

    def test_a_cluster_that_cannot_be_identified_is_unknown_not_clean(self) -> None:
        self._project("team-a", 1)
        # AIRM still lists the projects, but none has a labelled namespace here to name this cluster by.
        for project in self.state["airm_projects"]:
            project["orphan"] = True
        self.state["namespace_labels"].clear()
        result = self.fix("release-project-quotas")
        self.assertEqual(result.status, pf.UNKNOWN, result.detail)

    def test_the_quota_change_keeps_the_rest_of_the_project_as_airm_listed_it(self) -> None:
        project = self._project("team-a", 1)
        self.assertEqual(self.fix("release-project-quotas").status, pf.REPAIRED)
        listed = next(p for p in fc.FakeCluster(self.state).airm_projects() if p["name"] == "team-a")
        self.assertEqual(project["last_edit"], {
            "description": listed["description"],
            "gpuPreemption": listed["gpuPreemption"],
            "quota": {**listed["quota"], "gpuCount": 0},
        })

    def test_a_project_listed_without_a_preemption_config_is_edited_without_one(self) -> None:
        project = self._project("team-a", 1, gpuPreemption=None)
        self.assertEqual(self.fix("release-project-quotas").status, pf.REPAIRED)
        self.assertNotIn("gpuPreemption", project["last_edit"])

    def test_a_project_whose_quota_another_job_manages_keeps_it(self) -> None:
        next(p for p in self.state["airm_projects"] if p["name"] == "demo")["gpus"] = 3
        self._project("team-a", 1)
        with contextlib.redirect_stdout(io.StringIO()):
            [result] = pf.run_fixers(["release-project-quotas"], False, self.runs(), self.airm(), OWNER, keep_gpu_quota=frozenset({"demo"}))
        self.assertEqual(result.changes, ["set the GPU quota of project team-a from 1 to zero"], result.detail)
        self.assertEqual(next(p for p in self.state["airm_projects"] if p["name"] == "demo")["gpus"], 3)

    def test_without_a_project_to_keep_every_project_gives_its_quota_up(self) -> None:
        next(p for p in self.state["airm_projects"] if p["name"] == "demo")["gpus"] = 3
        result = self.fix("release-project-quotas")
        self.assertEqual(result.changes, ["set the GPU quota of project demo from 3 to zero"], result.detail)

    def test_no_quota_is_changed_once_the_lease_is_lost(self) -> None:
        project = self._project("team-a", 1)
        original = self._http

        def take_the_lock_after_the_listing(method: str, url: str, *args: Any, **kwargs: Any) -> tuple[int, Any]:
            answer = original(method, url, *args, **kwargs)
            if method == "GET" and url.endswith("/v1/projects"):
                fc.hold_lock(self.state, "e2e-tests-999-1-airm-tests", int(time.time()) + 1800)
            return answer

        pf.http_json = take_the_lock_after_the_listing
        result = self.fix("release-project-quotas")
        self.assertEqual(result.status, pf.FAILED, result.detail)
        self.assertIn("e2e-tests-999-1-airm-tests", result.detail)
        self.assertEqual((project["gpus"], self.state["changes"]), (1, []))

    def test_a_refused_quota_change_fails_the_release(self) -> None:
        self._project("team-a", 1, edit_refused=True)
        result = self.fix("release-project-quotas")
        self.assertEqual(result.status, pf.FAILED, result.detail)
        self.assertIn("AIRM refused the quota of project team-a (HTTP 422)", result.detail)
        self.assertEqual(result.changes, [])

    def test_dry_run_reports_a_queue_lagging_a_zero_quota_without_waiting(self) -> None:
        self._project("team-a", 0, queue_gpus=1)
        result = self.fix("release-project-quotas", dry_run=True)
        self.assertEqual(result.status, pf.REFUSED, result.detail)
        self.assertIn("team-a", result.detail)
        self.assertEqual(self.clock[0], 0)

    def test_a_cluster_without_kueue_has_no_queue_to_wait_for(self) -> None:
        self._project("team-a", 1)
        self.state["no_kueue"] = True
        result = self.fix("release-project-quotas")
        self.assertEqual(result.status, pf.REPAIRED, result.detail)

    def test_dry_run_changes_no_quota(self) -> None:
        self._project("team-a", 1)
        result = pf.run_fixers(["release-project-quotas"], True, self.runs(), self.airm())[0]
        self.assertEqual(result.status, pf.REFUSED)
        self.assertEqual(next(p for p in self.state["airm_projects"] if p["name"] == "team-a")["gpus"], 1)


def _window(start_hours: int, end_hours: int) -> str:
    """A UTC slot window from start_hours to end_hours away from now, in the schedule's HH:MM form."""
    hour = time.gmtime().tm_hour
    return f"{(hour + start_hours) % 24:02d}:00-{(hour + end_hours) % 24:02d}:00"


class GitHubRunnerTest(FixerTest):
    """The one exception to "restore nothing": a GitHub runner the reset scales down is put back when the slot ends."""

    def setUp(self) -> None:
        super().setUp()
        fc.add_project_namespace(self.state, "ci-runners")
        next(p for p in self.state["airm_projects"] if p["name"] == "ci-runners")["gpus"] = 2
        self.runner = fc.add_github_runner(self.state, "ci-runners", "github-runner", replicas=2)

    def slot_start(self, slot: str = "nightly") -> list[Any]:
        with contextlib.redirect_stdout(io.StringIO()) as out:
            results = pf.run_fixers(["reset-workloads", "release-project-quotas"], False, self.runs(), self.airm(), OWNER, slot=slot)
        self.output = out.getvalue()
        return results

    def restore(self, dry_run: bool = False) -> Any:
        return self.fix(pf.RESTORE_RUNNERS, dry_run)

    def gpus(self, project: str) -> int:
        return next(p for p in self.state["airm_projects"] if p["name"] == project).get("gpus", 0)

    def test_the_slot_start_records_the_runner_and_its_project_quota_before_taking_them(self) -> None:
        # A GPU tool that is not a runner is reset and never recorded.
        fc.add_workload(self.state, "tools", [(APPS, "Deployment", "editor"), ("v1", "Pod", "editor-a")], gpus=1)
        results = self.slot_start()
        self.assertEqual([r.status for r in results], [pf.REPAIRED, pf.REPAIRED], [r.detail for r in results])
        self.assertEqual(fc.runner_record(self.state), {
            "slot": "nightly",
            "runners": [{"namespace": "ci-runners", "group": "apps", "version": "v1", "kind": "StatefulSet", "name": "github-runner",
                         "uid": self.runner["metadata"]["uid"], "replicas": 2}],
            "quotas": {"p-ci-runners": {"name": "ci-runners", "gpus": 2}},
        })
        changes = self.state["changes"]
        # Recorded first, so a run cut off mid-reset still leaves what to put back.
        self.assertLess(changes.index("write configmap default/e2e-github-runner-restore"), changes.index("scale StatefulSet ci-runners/github-runner to 0"))
        self.assertEqual(self.runner["spec"]["replicas"], 0)
        self.assertEqual(self.gpus("ci-runners"), 0)

    def test_the_end_of_the_slot_puts_back_the_quota_then_the_runner_and_nothing_else(self) -> None:
        fc.set_slots(self.state, f"nightly={_window(-3, -1)},day={_window(-1, 3)}")
        fc.add_project_namespace(self.state, "team")
        next(p for p in self.state["airm_projects"] if p["name"] == "team")["gpus"] = 1
        fc.add_workload(self.state, "tools", [(APPS, "Deployment", "editor"), ("v1", "Pod", "editor-a")], gpus=1)
        self.slot_start()
        self.state["changes"].clear()
        result = self.restore()
        self.assertEqual(result.status, pf.REPAIRED, result.detail)
        self.assertEqual(self.state["changes"], ["airm set project ci-runners gpu quota to 2", "scale StatefulSet ci-runners/github-runner to 2",
                                                 "delete configmap default/e2e-github-runner-restore"])
        self.assertIn("StatefulSet ci-runners/github-runner (2)", result.detail)
        self.assertEqual(self.runner["spec"]["replicas"], 2)
        self.assertEqual((self.gpus("ci-runners"), self.gpus("team")), (2, 0))
        self.assertIsNone(fc.runner_record(self.state))

    def test_nothing_is_put_back_while_the_slot_still_runs(self) -> None:
        fc.set_slots(self.state, f"nightly={_window(-1, 2)}")
        self.slot_start()
        self.state["changes"].clear()
        result = self.restore()
        self.assertEqual(result.status, pf.REFUSED, result.detail)
        self.assertIn("nightly slot is still running", result.detail)
        self.assertEqual(self.state["changes"], [])
        self.assertIsNotNone(fc.runner_record(self.state))

    def test_a_slot_that_runs_past_midnight_is_still_running(self) -> None:
        fc.set_slots(self.state, "nightly=22:00-02:00,day=02:00-22:00")
        day = 86400 * 20000
        for clock, running in ((day + 23 * 3600, True), (day + 3600, True), (day + 3 * 3600, False), (day + 21 * 3600, False)):
            with unittest.mock.patch.object(pf, "wall_clock", lambda: clock):
                self.assertEqual(pf.slot_running("nightly"), running, time.strftime("%H:%M", time.gmtime(clock)))
        self.assertFalse(pf.slot_running("unknown"))

    def test_a_slot_lengthened_to_almost_a_whole_day_is_waited_out(self) -> None:
        # A weekend gives the nightly every hour but a two-minute gap before it starts again.
        fc.set_slots(self.state, "nightly=02:00-01:58,finland=01:58-01:59,canada=01:59-02:00")
        day = 86400 * 20000
        for clock, running in ((day + 11 * 3600 + 420, True), (day + 3600 + 420, True), (day + 3600 + 58 * 60 + 30, False)):
            with unittest.mock.patch.object(pf, "wall_clock", lambda: clock):
                self.assertEqual(pf.slot_running("nightly"), running, time.strftime("%H:%M", time.gmtime(clock)))

    def test_a_runner_already_down_at_slot_start_keeps_the_count_an_earlier_slot_recorded(self) -> None:
        fc.set_slots(self.state, f"nightly={_window(-3, -1)}")
        self.slot_start()
        # The restore never ran, and the next night finds the runner and its quota already at zero.
        self.slot_start()
        record = fc.runner_record(self.state)
        assert record is not None
        self.assertEqual([r["replicas"] for r in record["runners"]], [2])
        self.assertEqual(record["quotas"]["p-ci-runners"]["gpus"], 2)
        self.assertEqual(self.restore().status, pf.REPAIRED)
        self.assertEqual(self.runner["spec"]["replicas"], 2)

    def test_a_runner_someone_already_started_again_is_not_changed(self) -> None:
        self.slot_start()
        self.runner["spec"]["replicas"] = 3
        next(p for p in self.state["airm_projects"] if p["name"] == "ci-runners").update(gpus=3, queue_gpus=3)
        self.state["changes"].clear()
        result = self.restore()
        self.assertEqual(result.status, pf.REPAIRED, result.detail)
        self.assertEqual(self.state["changes"], ["delete configmap default/e2e-github-runner-restore"])
        self.assertEqual(self.runner["spec"]["replicas"], 3)

    def test_a_runner_removed_since_the_slot_start_is_named_and_the_record_cleared(self) -> None:
        self.slot_start()
        self.state["objects"].remove(self.runner)
        result = self.restore()
        self.assertEqual(result.status, pf.REPAIRED, result.detail)
        self.assertIn("no longer on the cluster or replaced by another workload, so not put back: StatefulSet ci-runners/github-runner", result.detail)
        self.assertIsNone(fc.runner_record(self.state))

    def test_a_workload_created_under_a_removed_runners_name_is_left_alone(self) -> None:
        self.slot_start()
        self.state["objects"].remove(self.runner)
        stranger = fc._object("apps/v1", "StatefulSet", "ci-runners", "github-runner")
        stranger["metadata"]["uid"] = "uid-someone-elses"
        stranger["spec"] = {"replicas": 0}
        self.state["objects"].append(stranger)
        result = self.restore()
        self.assertEqual(result.status, pf.REPAIRED, result.detail)
        self.assertIn("replaced by another workload, so not put back: StatefulSet ci-runners/github-runner", result.detail)
        self.assertEqual(stranger["spec"]["replicas"], 0)
        self.assertIsNone(fc.runner_record(self.state))

    def test_the_quota_of_a_runner_the_reset_did_not_record_is_still_recorded(self) -> None:
        # The runner is already down, so the reset records nothing; its project still holds GPU quota.
        self.runner["spec"]["replicas"] = 0
        self.state["objects"] = [o for o in self.state["objects"] if o["kind"] != "Pod" or o["metadata"]["namespace"] != "ci-runners"]
        results = self.slot_start()
        self.assertEqual(results[1].status, pf.REPAIRED, results[1].detail)
        self.assertEqual(fc.runner_record(self.state), {"slot": "nightly", "runners": [], "quotas": {"p-ci-runners": {"name": "ci-runners", "gpus": 2}}})
        self.assertEqual(self.gpus("ci-runners"), 0)
        self.assertEqual(self.restore().status, pf.REPAIRED)
        self.assertEqual(self.gpus("ci-runners"), 2)

    def test_a_record_that_cannot_be_written_keeps_every_quota(self) -> None:
        def refused(*_: Any) -> None:
            raise RuntimeError("configmaps is forbidden")

        with unittest.mock.patch.object(pf, "write_runner_record", refused):
            results = self.slot_start()
        self.assertEqual([r.status for r in results], [pf.FAILED, pf.FAILED], [r.detail for r in results])
        self.assertEqual(self.gpus("ci-runners"), 2)
        self.assertEqual(self.runner["spec"]["replicas"], 2)

    def test_a_runner_whose_pods_are_only_queued_is_recorded(self) -> None:
        self.state["objects"] = [o for o in self.state["objects"] if o["kind"] != "Pod" or o["metadata"]["namespace"] != "ci-runners"]
        self.state["objects"].append(fc._object("kueue.x-k8s.io/v1beta1", "Workload", "ci-runners", "github-runner-0", owner=self.runner))
        self.slot_start()
        record = fc.runner_record(self.state)
        assert record is not None
        self.assertEqual([(r["name"], r["replicas"]) for r in record["runners"]], [("github-runner", 2)])
        self.assertEqual(self.runner["spec"]["replicas"], 0)

    def test_a_runner_recognised_only_on_its_pods_keeps_its_quota_when_the_reset_failed(self) -> None:
        # The runner's controller does not show the runner environment (it is set on the pods some other way),
        # and the reset never ran, so only the live pods mark the project.
        self.runner["spec"].pop("template")
        with contextlib.redirect_stdout(io.StringIO()):
            [result] = pf.run_fixers(["release-project-quotas"], False, self.runs(), self.airm(), OWNER, slot="nightly")
        self.assertEqual(result.status, pf.REPAIRED, result.detail)
        record = fc.runner_record(self.state)
        assert record is not None
        self.assertEqual(record["quotas"], {"p-ci-runners": {"name": "ci-runners", "gpus": 2}})

    def test_an_old_replica_set_of_a_deployment_does_not_mark_its_project(self) -> None:
        self.state["objects"] = [o for o in self.state["objects"] if o["metadata"]["namespace"] != "ci-runners"]
        fc.add_project_namespace(self.state, "tools")
        next(p for p in self.state["airm_projects"] if p["name"] == "tools")["gpus"] = 1
        deployment, replica_set = fc.add_workload(self.state, "tools", [(APPS, "Deployment", "editor"), (APPS, "ReplicaSet", "editor-old")])
        deployment["spec"] = {"replicas": 0, "template": {"spec": {"containers": [{"name": "editor"}]}}}
        replica_set["spec"] = {"replicas": 0, "template": {"spec": {"containers": [{"name": "runner", "env": fc.RUNNER_ENV}]}}}
        self.slot_start()
        record = fc.runner_record(self.state)
        self.assertNotIn("p-tools", (record or {}).get("quotas", {}))

    def test_a_runner_replaced_just_before_it_is_scaled_back_is_left_alone(self) -> None:
        self.slot_start()
        stranger = fc._object("apps/v1", "StatefulSet", "ci-runners", "github-runner")
        stranger["metadata"].update(uid="uid-someone-elses", resourceVersion="7")
        stranger["spec"] = {"replicas": 0}
        real = pf.kubectl_change

        def replaced_first(change: str, changes: list[str], *args: str, timeout: int = 60) -> None:
            if args[:1] == ("scale",):
                self.state["objects"].remove(self.runner)
                self.state["objects"].append(stranger)
            real(change, changes, *args, timeout=timeout)

        with unittest.mock.patch.object(pf, "kubectl_change", replaced_first):
            result = self.restore()
        self.assertEqual(result.status, pf.FAILED, result.detail)
        self.assertEqual(stranger["spec"]["replicas"], 0)
        self.assertIsNotNone(fc.runner_record(self.state))

    def test_a_queue_that_never_gets_its_gpus_back_keeps_the_record(self) -> None:
        self.slot_start()
        project = next(p for p in self.state["airm_projects"] if p["name"] == "ci-runners")
        project["queue_lags"] = True
        first = self.restore()
        self.assertEqual(first.status, pf.FAILED, first.detail)
        self.assertIn("ci-runners (0 of 2 GPUs)", first.detail)
        self.assertIsNotNone(fc.runner_record(self.state))
        # The next attempt finds AIRM already at the recorded quota and still checks the queue.
        self.state["changes"].clear()
        retry = self.restore()
        self.assertEqual(retry.status, pf.FAILED, retry.detail)
        self.assertEqual(self.state["changes"], [])
        project["queue_gpus"] = 2
        self.assertEqual(self.restore().status, pf.REPAIRED)
        self.assertIsNone(fc.runner_record(self.state))

    def test_a_removed_project_does_not_hide_the_queue_of_a_live_one_with_its_name(self) -> None:
        self.slot_start()
        record = fc.runner_record(self.state)
        assert record is not None
        # An earlier record names a project since removed and recreated under the same name.
        record["quotas"]["p-ci-runners-old"] = {"name": "ci-runners", "gpus": 2}
        self.state["default_configmaps"]["e2e-github-runner-restore"]["record.json"] = json.dumps(record)
        next(p for p in self.state["airm_projects"] if p["name"] == "ci-runners")["queue_lags"] = True
        result = self.restore()
        self.assertEqual(result.status, pf.FAILED, result.detail)
        self.assertIn("ci-runners (0 of 2 GPUs)", result.detail)
        self.assertIsNotNone(fc.runner_record(self.state))

    def test_an_autoscaled_runner_pool_gets_its_autoscaler_back(self) -> None:
        [scaled_object, hpa] = fc.add_workload(self.state, "ci-runners", [("keda.sh/v1alpha1", "ScaledObject", "github-runner"),
                                                                          ("autoscaling/v2", "HorizontalPodAutoscaler", "keda-hpa-github-runner")])
        scaled_object["spec"] = {"scaleTargetRef": {"name": "github-runner", "kind": "StatefulSet"}, "maxReplicaCount": 4}
        hpa["spec"] = {"scaleTargetRef": {"apiVersion": "apps/v1", "kind": "StatefulSet", "name": "github-runner"}}
        self.slot_start()
        self.assertNotIn(scaled_object, self.state["objects"])
        record = fc.runner_record(self.state)
        assert record is not None
        self.assertEqual(record["runners"][0]["autoscaler"], {
            "apiVersion": "keda.sh/v1alpha1", "kind": "ScaledObject",
            "metadata": {"name": "github-runner", "namespace": "ci-runners"},
            "spec": {"scaleTargetRef": {"name": "github-runner", "kind": "StatefulSet"}, "maxReplicaCount": 4}})
        self.state["changes"].clear()
        result = self.restore()
        self.assertEqual(result.status, pf.REPAIRED, result.detail)
        self.assertEqual(self.state["changes"], ["airm set project ci-runners gpu quota to 2", "scale StatefulSet ci-runners/github-runner to 2",
                                                 "create ScaledObject ci-runners/github-runner", "delete configmap default/e2e-github-runner-restore"])
        restored = next(o for o in self.state["objects"] if o["kind"] == "ScaledObject")
        self.assertEqual(restored["spec"]["maxReplicaCount"], 4)

    def test_a_runner_pool_whose_autoscaler_is_back_is_left_to_it(self) -> None:
        [scaled_object, hpa] = fc.add_workload(self.state, "ci-runners", [("keda.sh/v1alpha1", "ScaledObject", "github-runner"),
                                                                          ("autoscaling/v2", "HorizontalPodAutoscaler", "keda-hpa-github-runner")])
        scaled_object["spec"] = {"scaleTargetRef": {"name": "github-runner", "kind": "StatefulSet"}}
        hpa["spec"] = {"scaleTargetRef": {"apiVersion": "apps/v1", "kind": "StatefulSet", "name": "github-runner"}}
        self.slot_start()
        # The scale-back fails once, after the autoscaler is back; it then scales the pool down to one on its own.
        self.state["objects"].append(scaled_object)
        self.runner["spec"]["replicas"] = 1
        self.state["changes"].clear()
        result = self.restore()
        self.assertEqual(result.status, pf.REPAIRED, result.detail)
        self.assertEqual(self.state["changes"], ["airm set project ci-runners gpu quota to 2", "delete configmap default/e2e-github-runner-restore"])
        self.assertEqual(self.runner["spec"]["replicas"], 1)

    def test_a_reset_cut_off_after_removing_the_autoscaler_keeps_it_recorded(self) -> None:
        [scaled_object, hpa] = fc.add_workload(self.state, "ci-runners", [("keda.sh/v1alpha1", "ScaledObject", "github-runner"),
                                                                          ("autoscaling/v2", "HorizontalPodAutoscaler", "keda-hpa-github-runner")])
        scaled_object["spec"] = {"scaleTargetRef": {"name": "github-runner", "kind": "StatefulSet"}}
        hpa["spec"] = {"scaleTargetRef": {"apiVersion": "apps/v1", "kind": "StatefulSet", "name": "github-runner"}}
        real = pf.kubectl_change

        def cut_off_before_scaling(change: str, changes: list[str], *args: str, timeout: int = 60) -> None:
            if args[:1] == ("scale",):
                raise RuntimeError("the run was cancelled")
            real(change, changes, *args, timeout=timeout)

        with unittest.mock.patch.object(pf, "kubectl_change", cut_off_before_scaling):
            self.slot_start()
        self.assertNotIn(scaled_object, self.state["objects"])
        self.assertEqual(self.runner["spec"]["replicas"], 2)
        # The retry finds the runner still up and no autoscaler left to record.
        self.slot_start()
        record = fc.runner_record(self.state)
        assert record is not None
        self.assertEqual(record["runners"][0]["autoscaler"]["kind"], "ScaledObject")
        self.state["changes"].clear()
        self.assertEqual(self.restore().status, pf.REPAIRED)
        self.assertIn("create ScaledObject ci-runners/github-runner", self.state["changes"])

    def test_an_autoscaled_runner_pool_outside_a_project_is_left_running(self) -> None:
        # The restore may create an autoscaler only in a project namespace, so this one could never be put back.
        pool = fc.add_github_runner(self.state, "ci-elsewhere", "gpu-runner", replicas=1)
        [scaled_object, hpa] = fc.add_workload(self.state, "ci-elsewhere", [("keda.sh/v1alpha1", "ScaledObject", "gpu-runner"),
                                                                            ("autoscaling/v2", "HorizontalPodAutoscaler", "keda-hpa-gpu-runner")])
        hpa["spec"] = {"scaleTargetRef": {"apiVersion": "apps/v1", "kind": "StatefulSet", "name": "gpu-runner"}}
        reset, _ = self.slot_start()
        self.assertEqual(reset.status, pf.FAILED, reset.detail)
        self.assertIn("left running GitHub runner(s) StatefulSet ci-elsewhere/gpu-runner", reset.detail)
        self.assertIn(scaled_object, self.state["objects"])
        self.assertEqual(pool["spec"]["replicas"], 1)
        # Everything else is still reset, and the runner in its project is recorded as before.
        self.assertEqual(self.runner["spec"]["replicas"], 0)
        record = fc.runner_record(self.state)
        assert record is not None
        self.assertEqual([r["name"] for r in record["runners"]], ["github-runner"])

    def _autoscale_runner(self) -> dict[str, Any]:
        [scaled_object, hpa] = fc.add_workload(self.state, "ci-runners", [("keda.sh/v1alpha1", "ScaledObject", "github-runner"),
                                                                          ("autoscaling/v2", "HorizontalPodAutoscaler", "keda-hpa-github-runner")])
        scaled_object["spec"] = {"scaleTargetRef": {"name": "github-runner", "kind": "StatefulSet"}}
        hpa["spec"] = {"scaleTargetRef": {"apiVersion": "apps/v1", "kind": "StatefulSet", "name": "github-runner"}}
        return scaled_object

    def test_an_autoscaler_made_for_something_else_under_the_saved_name_keeps_the_record(self) -> None:
        scaled_object = self._autoscale_runner()
        self.slot_start()
        # Someone reuses the name for another workload before the slot ends.
        other = json.loads(json.dumps(scaled_object))
        other["spec"] = {"scaleTargetRef": {"name": "batch-worker"}}
        self.state["objects"].append(other)
        self.state["changes"].clear()
        result = self.restore()
        self.assertEqual(result.status, pf.FAILED, result.detail)
        self.assertIn("ScaledObject ci-runners/github-runner now sizes apps/v1 Deployment batch-worker", result.detail)
        self.assertEqual(other["spec"], {"scaleTargetRef": {"name": "batch-worker"}})
        self.assertNotIn("create ScaledObject ci-runners/github-runner", self.state["changes"])
        self.assertIsNotNone(fc.runner_record(self.state))

    def test_an_autoscaler_aimed_at_a_same_named_workload_of_another_api_group_keeps_the_record(self) -> None:
        scaled_object = self._autoscale_runner()
        self.slot_start()
        # A custom scalable resource with the runner's kind and name, in another API group.
        other = json.loads(json.dumps(scaled_object))
        other["spec"] = {"scaleTargetRef": {"apiVersion": "runners.example.com/v1", "kind": "StatefulSet", "name": "github-runner"}}
        self.state["objects"].append(other)
        self.state["changes"].clear()
        result = self.restore()
        self.assertEqual(result.status, pf.FAILED, result.detail)
        self.assertIn("now sizes runners.example.com/v1 StatefulSet github-runner", result.detail)
        self.assertNotIn("create ScaledObject ci-runners/github-runner", self.state["changes"])
        self.assertIsNotNone(fc.runner_record(self.state))

    def test_a_pool_already_at_zero_keeps_the_autoscaler_the_reset_removes(self) -> None:
        # Its pods are still going away when the slot starts; the autoscaler would scale it straight back up.
        self._autoscale_runner()
        self.runner["spec"]["replicas"] = 0
        self.slot_start()
        record = fc.runner_record(self.state)
        assert record is not None
        self.assertEqual([(r["name"], r["replicas"], r["autoscaler"]["kind"]) for r in record["runners"]],
                         [("github-runner", 0, "ScaledObject")])
        self.state["changes"].clear()
        self.assertEqual(self.restore().status, pf.REPAIRED)
        self.assertIn("create ScaledObject ci-runners/github-runner", self.state["changes"])

    def test_a_pool_found_at_zero_again_keeps_its_recorded_count(self) -> None:
        self.slot_start()
        # Before the restore ran, the pool's pods came back queued and an autoscaler was added to it.
        self._autoscale_runner()
        self.state["objects"].extend(fc._object("v1", "Pod", "ci-runners", f"github-runner-{i}", owner=self.runner, gpus=1) for i in range(2))
        for pod in self.state["objects"][-2:]:
            pod["spec"]["containers"][0]["env"] = fc.RUNNER_ENV
        self.slot_start()
        record = fc.runner_record(self.state)
        assert record is not None
        runner = next(r for r in record["runners"] if r["name"] == "github-runner")
        self.assertEqual((runner["replicas"], runner["autoscaler"]["kind"]), (2, "ScaledObject"))

    def test_a_pool_left_running_outside_a_project_keeps_its_pods_shutdown(self) -> None:
        pool = fc.add_github_runner(self.state, "ci-elsewhere", "gpu-runner", replicas=1)
        [_, hpa] = fc.add_workload(self.state, "ci-elsewhere", [("keda.sh/v1alpha1", "ScaledObject", "gpu-runner"),
                                                                ("autoscaling/v2", "HorizontalPodAutoscaler", "keda-hpa-gpu-runner")])
        hpa["spec"] = {"scaleTargetRef": {"apiVersion": "apps/v1", "kind": "StatefulSet", "name": "gpu-runner"}}
        # One of its pods is already shutting down with its own long grace period.
        pod = next(o for o in self.state["objects"] if o["kind"] == "Pod" and o["metadata"]["name"] == "gpu-runner-0")
        pod["metadata"].update(deletionTimestamp="2026-01-01T00:00:00Z", deletionGracePeriodSeconds=5700)
        self.slot_start()
        self.assertFalse([c for c in self.state["changes"] if "gpu-runner-0" in c], self.state["changes"])
        self.assertEqual(pool["spec"]["replicas"], 1)

    def test_a_project_made_where_a_recorded_runner_was_removed_is_not_a_runners(self) -> None:
        self.slot_start()
        self.state["objects"] = [o for o in self.state["objects"] if o["metadata"].get("namespace") != "ci-runners"]
        # The runner's project is removed and a new one takes its namespace, with GPUs but no runner.
        self.state["airm_projects"][:] = [p for p in self.state["airm_projects"] if p["id"] != "p-ci-runners"]
        self.state["namespace_labels"]["ci-runners"] = "p-reused"
        self.state["airm_projects"].append({"id": "p-reused", "name": "ci-runners", "status": "Ready", "clusterId": fc.THIS_CLUSTER, "gpus": 3})
        self.slot_start()
        record = fc.runner_record(self.state)
        assert record is not None
        self.assertNotIn("p-reused", record["quotas"])

    def test_the_restore_reads_the_same_schedule_as_the_cluster_lock(self) -> None:
        code = "from _preflight import runners; print(runners.SLOTS_NAME)"
        for env, want in (({}, "app-dev-slots"), ({"CLUSTER_LOCK_SLOTS_NAME": "lab-slots"}, "lab-slots")):
            environment = {k: v for k, v in os.environ.items() if k != "CLUSTER_LOCK_SLOTS_NAME"} | env
            out = subprocess.run([sys.executable, "-c", code], cwd=str(_SCRIPTS_DIR), env=environment, capture_output=True, text=True, check=True)
            self.assertEqual(out.stdout.strip(), want)

    def test_a_record_left_by_an_earlier_slot_waits_for_the_slot_that_found_it(self) -> None:
        fc.set_slots(self.state, f"rehearsal={_window(-5, -3)},nightly={_window(-1, 2)}")
        self.slot_start(slot="rehearsal")
        # The rehearsal's restore never ran; the nightly finds the runner and its quota already at zero.
        self.slot_start(slot="nightly")
        record = fc.runner_record(self.state)
        assert record is not None
        self.assertEqual(record["slot"], "nightly")
        result = self.restore()
        self.assertEqual(result.status, pf.REFUSED, result.detail)
        self.assertEqual(self.runner["spec"]["replicas"], 0)

    def test_a_refused_quota_keeps_the_record_for_the_next_attempt(self) -> None:
        self.slot_start()
        next(p for p in self.state["airm_projects"] if p["name"] == "ci-runners")["edit_refused"] = True
        result = self.restore()
        self.assertEqual(result.status, pf.FAILED, result.detail)
        self.assertIsNotNone(fc.runner_record(self.state))

    def test_nothing_is_put_back_without_the_cluster_lock(self) -> None:
        self.slot_start()
        fc.hold_lock(self.state, "someone-else", int(time.time()) + 1800)
        self.state["changes"].clear()
        result = self.restore()
        self.assertEqual(result.status, pf.REFUSED, result.detail)
        self.assertEqual(self.state["changes"], [])

    def test_with_no_record_there_is_nothing_to_put_back(self) -> None:
        result = self.restore()
        self.assertEqual(result.status, pf.CLEAN, result.detail)
        self.assertEqual(self.state["changes"], [])

    def test_previews_record_and_put_back_nothing(self) -> None:
        result = self.fix("reset-workloads", dry_run=True)
        self.assertIn("would record GitHub runner(s) StatefulSet ci-runners/github-runner (2)", result.detail)
        self.assertIsNone(fc.runner_record(self.state))
        self.slot_start()
        self.state["changes"].clear()
        result = self.restore(dry_run=True)
        self.assertIn("would put back StatefulSet ci-runners/github-runner to 2", result.detail)
        self.assertEqual(self.state["changes"], [])

    def test_the_restore_never_runs_with_the_slot_start_fixers(self) -> None:
        self.assertNotIn(pf.RESTORE_RUNNERS, pf.FIXERS)

    def test_an_opted_in_deployment_is_recorded_and_put_back_with_its_project_quota(self) -> None:
        fc.set_slots(self.state, f"nightly={_window(-3, -1)},day={_window(-1, 3)}")
        fc.add_project_namespace(self.state, "dev-project")
        next(p for p in self.state["airm_projects"] if p["name"] == "dev-project")["gpus"] = 1
        workload = fc.add_opt_in_workload(self.state, "dev-project", "dev-workspace", kind="Deployment", replicas=1, gpus=1)
        results = self.slot_start()
        self.assertEqual([r.status for r in results], [pf.REPAIRED, pf.REPAIRED], [r.detail for r in results])
        self.assertEqual(workload["spec"]["replicas"], 0)
        self.assertEqual(self.gpus("dev-project"), 0)
        record = fc.runner_record(self.state)
        assert record is not None
        self.assertIn({"namespace": "dev-project", "group": "apps", "version": "v1", "kind": "Deployment",
                       "name": "dev-workspace", "uid": workload["metadata"]["uid"], "replicas": 1}, record["runners"])
        self.assertEqual(record["quotas"]["p-dev-project"], {"name": "dev-project", "gpus": 1})
        self.state["changes"].clear()
        result = self.restore()
        self.assertEqual(result.status, pf.REPAIRED, result.detail)
        self.assertEqual(workload["spec"]["replicas"], 1)
        self.assertEqual(self.gpus("dev-project"), 1)
        self.assertIsNone(fc.runner_record(self.state))

    def test_an_opted_in_statefulset_is_recorded_and_put_back_with_its_project_quota(self) -> None:
        fc.set_slots(self.state, f"nightly={_window(-3, -1)},day={_window(-1, 3)}")
        fc.add_project_namespace(self.state, "dev-project")
        next(p for p in self.state["airm_projects"] if p["name"] == "dev-project")["gpus"] = 1
        workload = fc.add_opt_in_workload(self.state, "dev-project", "dev-stateful", kind="StatefulSet", replicas=1, gpus=1)
        self.slot_start()
        self.assertEqual(workload["spec"]["replicas"], 0)
        self.assertEqual(self.gpus("dev-project"), 0)
        result = self.restore()
        self.assertEqual(result.status, pf.REPAIRED, result.detail)
        self.assertEqual(workload["spec"]["replicas"], 1)
        self.assertEqual(self.gpus("dev-project"), 1)

    def test_multiple_restorable_workloads_in_one_project_keep_the_full_project_quota(self) -> None:
        fc.set_slots(self.state, f"nightly={_window(-3, -1)},day={_window(-1, 3)}")
        next(p for p in self.state["airm_projects"] if p["name"] == "ci-runners")["gpus"] = 3
        workload = fc.add_opt_in_workload(self.state, "ci-runners", "dev-workspace", kind="Deployment", replicas=1, gpus=1)
        self.slot_start()
        self.assertEqual((self.runner["spec"]["replicas"], workload["spec"]["replicas"]), (0, 0))
        self.assertEqual(self.gpus("ci-runners"), 0)
        record = fc.runner_record(self.state)
        assert record is not None
        recorded_names = {(r["kind"], r["name"], r["replicas"]) for r in record["runners"]}
        self.assertEqual(recorded_names, {("StatefulSet", "github-runner", 2), ("Deployment", "dev-workspace", 1)})
        self.assertEqual(record["quotas"]["p-ci-runners"], {"name": "ci-runners", "gpus": 3})
        self.state["changes"].clear()
        result = self.restore()
        self.assertEqual(result.status, pf.REPAIRED, result.detail)
        self.assertEqual((self.runner["spec"]["replicas"], workload["spec"]["replicas"]), (2, 1))
        self.assertEqual(self.gpus("ci-runners"), 3)
        self.assertIsNone(fc.runner_record(self.state))

    def test_an_opted_in_workload_already_down_still_keeps_its_project_quota(self) -> None:
        fc.set_slots(self.state, f"nightly={_window(-3, -1)},day={_window(-1, 3)}")
        fc.add_project_namespace(self.state, "dev-project")
        next(p for p in self.state["airm_projects"] if p["name"] == "dev-project")["gpus"] = 1
        fc.add_opt_in_workload(self.state, "dev-project", "dev-workspace", kind="Deployment", replicas=0, gpus=1)
        self.slot_start()
        self.assertEqual(self.gpus("dev-project"), 0)
        record = fc.runner_record(self.state)
        assert record is not None
        self.assertEqual(record["quotas"]["p-dev-project"], {"name": "dev-project", "gpus": 1})
        self.assertEqual(self.restore().status, pf.REPAIRED)
        self.assertEqual(self.gpus("dev-project"), 1)

    def test_only_top_level_deployments_and_statefulsets_labeled_true_opt_in(self) -> None:
        fc.set_slots(self.state, f"nightly={_window(-3, -1)},day={_window(-1, 3)}")
        fc.add_project_namespace(self.state, "unopted")
        next(p for p in self.state["airm_projects"] if p["name"] == "unopted")["gpus"] = 2
        # Deployment with label set to "false" does not opt in.
        false_dep = fc.add_opt_in_workload(self.state, "unopted", "false-dep", kind="Deployment", replicas=1, gpus=1, label_value="false")
        # Standalone ReplicaSet with label=true does not opt in (only Deployment and StatefulSet do).
        [standalone_rs, _] = fc.add_workload(self.state, "unopted", [(APPS, "ReplicaSet", "standalone-rs"), ("v1", "Pod", "standalone-rs-0")], gpus=1)
        standalone_rs["metadata"]["labels"] = {fc.RESTORE_LABEL: "true"}
        standalone_rs["spec"] = {"replicas": 1}
        # Deployment without the label whose old owned ReplicaSet carries the label does not opt in.
        dep_no_label, old_rs = fc.add_workload(self.state, "unopted", [(APPS, "Deployment", "plain-dep"), (APPS, "ReplicaSet", "plain-dep-old")])
        dep_no_label["spec"] = {"replicas": 0}
        old_rs["metadata"]["labels"] = {fc.RESTORE_LABEL: "true"}
        old_rs["spec"] = {"replicas": 0}
        # Bare Pod with label=true is deleted, not recorded.
        [bare_pod] = fc.add_workload(self.state, "unopted", [("v1", "Pod", "bare-pod")], gpus=1)
        bare_pod["metadata"]["labels"] = {fc.RESTORE_LABEL: "true"}
        # Deployment with label=true owned by a higher controller in its own project is not top-level,
        # so neither the Deployment nor its project's GPU quota is recorded.
        fc.add_project_namespace(self.state, "owned-opt-in")
        next(p for p in self.state["airm_projects"] if p["name"] == "owned-opt-in")["gpus"] = 1
        _, owned_dep = fc.add_workload(self.state, "owned-opt-in", [("aim.eai.amd.com/v1alpha1", "AIMService", "svc"),
                                                                    (APPS, "Deployment", "svc-predictor")])
        owned_dep["metadata"]["labels"] = {fc.RESTORE_LABEL: "true"}
        owned_dep["spec"] = {"replicas": 0}
        # Orphaned Deployment with label=true whose parent is already gone still has ownerReferences,
        # so even with a running pod it is not top-level and neither it nor its project's quota is recorded.
        fc.add_project_namespace(self.state, "orphan-opt-in")
        next(p for p in self.state["airm_projects"] if p["name"] == "orphan-opt-in")["gpus"] = 1
        orphan_parent, orphan_dep, _, _ = fc.add_workload(
            self.state, "orphan-opt-in",
            [("aim.eai.amd.com/v1alpha1", "AIMService", "gone-svc"), (APPS, "Deployment", "orphan-predictor"),
             (APPS, "ReplicaSet", "orphan-predictor-rs"), ("v1", "Pod", "orphan-predictor-0")],
            gpus=1,
        )
        self.state["objects"].remove(orphan_parent)
        orphan_dep["metadata"]["labels"] = {fc.RESTORE_LABEL: "true"}
        orphan_dep["spec"] = {"replicas": 1}
        self.slot_start()
        record = fc.runner_record(self.state)
        assert record is not None
        self.assertNotIn("p-unopted", record["quotas"])
        self.assertNotIn("p-owned-opt-in", record["quotas"])
        self.assertNotIn("p-orphan-opt-in", record["quotas"])
        self.assertEqual([r["name"] for r in record["runners"]], ["github-runner"])
        self.assertEqual(self.restore().status, pf.REPAIRED)
        self.assertEqual(false_dep["spec"]["replicas"], 0)
        self.assertEqual(standalone_rs["spec"]["replicas"], 0)
        self.assertEqual(orphan_dep["spec"]["replicas"], 0)
        self.assertEqual(self.gpus("unopted"), 0)
        self.assertEqual(self.gpus("owned-opt-in"), 0)
        self.assertEqual(self.gpus("orphan-opt-in"), 0)


class ClusterLockTest(FixerTest):
    def _all(self, owner: str = OWNER) -> list[Any]:
        with contextlib.redirect_stdout(io.StringIO()) as out:
            results = pf.run_fixers(list(pf.FIXERS), False, self.runs(), self.airm(), owner)
        self.output = out.getvalue()
        return results

    def _faults(self) -> None:
        fc.lose_raft_leader(self.state)
        fc.add_run_leftovers(self.state, "100", "completed")

    def test_nothing_is_repaired_while_another_run_holds_the_lock(self) -> None:
        self._faults()
        fc.hold_lock(self.state, "e2e-tests-200-1-airm-tests", int(time.time()) + 3600)
        self.assertEqual({r.status for r in self._all()}, {pf.REFUSED})
        self.assertEqual(self.state["changes"], [])
        self.assertIn("e2e-tests-200-1-airm-tests", self.output)

    def test_nothing_is_repaired_without_holding_the_lock(self) -> None:
        self._faults()
        self.state["lock"] = None
        self.assertEqual({r.status for r in self._all()}, {pf.REFUSED})
        self.assertEqual(self.state["changes"], [])

    def test_nothing_is_repaired_without_a_lock_owner(self) -> None:
        self._faults()
        self.assertEqual({r.status for r in self._all("")}, {pf.REFUSED})
        self.assertEqual(self.state["changes"], [])

    def test_a_lease_about_to_end_is_not_trusted(self) -> None:
        self._faults()
        fc.hold_lock(self.state, OWNER, int(time.time()) + 30)
        self.assertEqual({r.status for r in self._all()}, {pf.REFUSED})
        self.assertEqual(self.state["changes"], [])

    def test_a_lock_taken_over_mid_run_stops_every_later_change(self) -> None:
        self._faults()
        real = pf.run

        def contended(cmd: list[str], timeout: int = 60) -> tuple[int, str, str]:
            result = real(cmd, timeout)
            if cmd[1:3] == ["delete", "pods"] and "app.kubernetes.io/component=master" in cmd:
                fc.hold_lock(self.state, "e2e-tests-200-1-airm-tests", int(time.time()) + 3600)
            return result

        pf.run = contended
        results = self._all()
        self.assertEqual(self.state["changes"], ["delete seaweed master pods"])
        self.assertEqual([r.status for r in results][:2], [pf.FAILED, pf.FAILED])

    def test_an_unreadable_lock_changes_nothing(self) -> None:
        self._faults()
        real = pf.run
        pf.run = lambda cmd, timeout=60: (1, "", "forbidden") if "e2e-cluster-lock" in cmd else real(cmd, timeout)
        self.assertEqual({r.status for r in self._all()}, {pf.UNKNOWN})
        self.assertEqual(self.state["changes"], [])

    def test_dry_run_needs_no_lock_and_changes_nothing(self) -> None:
        self._faults()
        self.state["lock"] = None
        with contextlib.redirect_stdout(io.StringIO()):
            results = pf.run_fixers(list(pf.FIXERS), True, self.runs(), self.airm(), "")
        self.assertEqual([r.status for r in results], [pf.REFUSED, pf.REFUSED, pf.CLEAN, pf.CLEAN, pf.CLEAN, pf.REFUSED])
        self.assertTrue(all("dry run" in r.detail for r in results[:2]))
        self.assertEqual(self.state["changes"], [])

    def test_the_lock_is_never_written(self) -> None:
        self._faults()
        self.assertEqual([r.status for r in self._all()], [pf.REPAIRED, pf.REPAIRED, pf.CLEAN, pf.CLEAN, pf.CLEAN, pf.CLEAN])
        self.assertFalse([c for c in self.state["changes"] if c.startswith("lock written")])


class EntryPointTest(FixerTest):
    def test_writes_every_change_to_the_json_report_and_exits_zero(self) -> None:
        fc.lose_raft_leader(self.state)
        fc.add_run_leftovers(self.state, "100", "completed")
        report = Path(self.id().replace(".", "_") + ".json")
        self.addCleanup(lambda: report.unlink(missing_ok=True))
        with contextlib.redirect_stdout(io.StringIO()), unittest.mock.patch.dict("os.environ", {"GITHUB_REPOSITORY": "o/r", "GITHUB_TOKEN": "t"}):
            rc = pf.main(["--json", str(report), "--lock-owner", OWNER])
        self.assertEqual(rc, 0)
        payload = json.loads(report.read_text())
        self.assertEqual([f["status"] for f in payload["fixers"]], [pf.REPAIRED, pf.REPAIRED, pf.CLEAN, pf.CLEAN, pf.CLEAN, pf.CLEAN])
        self.assertTrue(all(f["changes"] for f in payload["fixers"][:2]))

    def test_a_fixer_that_crashes_still_lets_the_others_run_and_report(self) -> None:
        fc.lose_raft_leader(self.state)
        fc.add_unverified_snapshot(self.state, "100-1")
        self.state["github_runs"]["100"] = "completed"
        report = Path(self.id().replace(".", "_") + ".json")
        self.addCleanup(lambda: report.unlink(missing_ok=True))
        real = pf.fix_finished_run_leftovers
        pf.fix_finished_run_leftovers = lambda *a: (_ for _ in ()).throw(KeyError("KEYCLOAK_CLIENT_ID"))
        self.addCleanup(lambda: setattr(pf, "fix_finished_run_leftovers", real))
        with contextlib.redirect_stdout(io.StringIO()), unittest.mock.patch.dict("os.environ", {"GITHUB_REPOSITORY": "o/r", "GITHUB_TOKEN": "t"}):
            rc = pf.main(["--json", str(report), "--lock-owner", OWNER])
        self.assertEqual(rc, 1)
        payload = json.loads(report.read_text())
        self.assertEqual([f["status"] for f in payload["fixers"]], [pf.REPAIRED, pf.FAILED, pf.CLEAN, pf.CLEAN, pf.REPAIRED, pf.CLEAN])
        self.assertTrue(payload["fixers"][0]["changes"])

    def test_the_report_is_written_after_each_fixer(self) -> None:
        fc.lose_raft_leader(self.state)
        report = Path(self.id().replace(".", "_") + ".json")
        self.addCleanup(lambda: report.unlink(missing_ok=True))
        seen: list[int] = []
        real = pf.fix_finished_run_leftovers

        def observe(*args: Any) -> Any:
            seen.append(len(json.loads(report.read_text())["fixers"]))
            return real(*args)

        pf.fix_finished_run_leftovers = observe
        self.addCleanup(lambda: setattr(pf, "fix_finished_run_leftovers", real))
        with contextlib.redirect_stdout(io.StringIO()), unittest.mock.patch.dict("os.environ", {"GITHUB_REPOSITORY": "o/r", "GITHUB_TOKEN": "t"}):
            pf.main(["--json", str(report), "--lock-owner", OWNER])
        self.assertEqual(seen, [1])

    def test_a_failed_repair_exits_one(self) -> None:
        fc.lose_raft_leader(self.state)
        self.state["seaweed"]["leader_after_restart"] = False
        with contextlib.redirect_stdout(io.StringIO()), unittest.mock.patch.dict("os.environ", {"GITHUB_REPOSITORY": "o/r", "GITHUB_TOKEN": "t"}):
            self.assertEqual(pf.main(["--only", "seaweedfs-raft", "--lock-owner", OWNER]), 1)

    def test_an_unknown_fixer_is_rejected(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            pf.main(["--only", "nope"])


if __name__ == "__main__":
    unittest.main()
