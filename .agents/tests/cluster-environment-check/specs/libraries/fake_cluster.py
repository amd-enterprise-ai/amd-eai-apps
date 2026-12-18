#!/usr/bin/env python3

# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT
"""A stateful fake of the cluster the preflight fixers repair, answering kubectl and the AIRM API.

Unlike fake_kubectl.py, which replays a fixed transcript, this keeps state: a deletion is visible to
the next read, and the platform's own reconciliation is modelled where the fixers depend on it. AIRM
keeps the namespace and Kaiwo queue entry of every project it holds, re-adding them when they are
removed, and the queue config is FAILED while it lists a namespace that does not exist. That is what
makes the order of the leftover cleanup observable.

Used two ways: imported by the unit tests, and run as a `kubectl` executable by the Robot suite, with
the state in the JSON file named by FAKE_CLUSTER_STATE.
"""
from __future__ import annotations

import copy
import json
import os
import signal
import sys
from pathlib import Path
from typing import Any

SEAWEED_NS = "seaweedfs-instance"
LONGHORN_NS = "longhorn"
PROBE_NS = "e2e-preflight-storage"
LEADER = "seaweed-master-0.seaweed-master-peer.seaweedfs-instance:9333"
THIS_CLUSTER = "cluster-here"


def _status(source: dict[str, Any], *, phase: str = "Succeeded", health: str = "Healthy", sync: str = "Synced") -> dict[str, Any]:
    return {"health": {"status": health}, "sync": {"status": sync, "comparedTo": {"source": dict(source)}},
            "operationState": {"phase": phase}}


def _app(chart: str) -> dict[str, Any]:
    source = {"chart": chart, "repoURL": "registry.example.com/charts", "targetRevision": "2.1.0"}
    return {"metadata": {}, "spec": {"source": source}, "status": _status(source)}


def _pod(name: str, component: str, leader: str | None = None) -> dict[str, Any]:
    # A master's readiness probe is its /cluster/status, so a master without a leader is not Ready.
    return {"name": name, "uid": name, "component": component, "leader": leader,
            "ready": component != "master" or bool(leader)}


def _longhorn_pod(name: str, labels: dict[str, str], *, ready: bool = True, restarts: int = 0) -> dict[str, Any]:
    return {"name": name, "uid": f"uid-{name}", "labels": labels, "ready": ready, "restarts": restarts}


def _object(api_version: str, kind: str, namespace: str, name: str, *, owner: dict[str, Any] | None = None,
            gpus: int = 0, phase: str = "Running") -> dict[str, Any]:
    obj: dict[str, Any] = {"apiVersion": api_version, "kind": kind,
                           "metadata": {"namespace": namespace, "name": name, "uid": f"uid-{kind}-{namespace}-{name}"}}
    if owner is not None:
        obj["metadata"]["ownerReferences"] = [{"apiVersion": owner["apiVersion"], "kind": owner["kind"],
                                               "name": owner["metadata"]["name"], "uid": owner["metadata"]["uid"],
                                               "controller": True}]
    if kind == "Pod":
        resources = {"requests": {"amd.com/gpu": str(gpus)}} if gpus else {}
        obj["spec"] = {"containers": [{"name": "main", "resources": resources}]}
        obj["status"] = {"phase": phase}
    return obj


def add_profile_cache(state: dict[str, Any], namespace: str, name: str) -> dict[str, Any]:
    """An AIM profile cache: it owns its models only by label, so it stands alone in the namespace."""
    cache = _object("aim.eai.amd.com/v1alpha2", "AIMProfileCache", namespace, name)
    state["objects"].append(cache)
    return cache


def add_workload(state: dict[str, Any], namespace: str, chain: list[tuple[str, str, str]], *, gpus: int = 0,
                 phase: str = "Running", respawns: bool = False) -> list[dict[str, Any]]:
    """A pod under a controller chain, top first: [(apiVersion, kind, name), ...]; the pod itself comes last.

    A respawning top is one whose controller lives outside the namespace (and the fake), so the pod comes
    straight back however its chain is removed."""
    made: list[dict[str, Any]] = []
    owner = None
    for api_version, kind, name in chain:
        obj = _object(api_version, kind, namespace, name, owner=owner, gpus=gpus if kind == "Pod" else 0, phase=phase)
        if respawns:
            obj["respawns"] = True
        made.append(obj)
        owner = obj
    state["objects"].extend(made)
    return made


RUNNER_ENV = [{"name": "GH_REPO", "value": "example/repo"}, {"name": "RUNNER_LABELS", "value": "gpu"}]
RESTORE_LABEL = "e2e.silogen.ai/restore-after-slot"
CONTROLLERS = "deployments.apps,statefulsets.apps,replicasets.apps"


def add_github_runner(state: dict[str, Any], namespace: str, name: str, *, replicas: int = 2, gpus: int = 1) -> dict[str, Any]:
    """A self-hosted GitHub Actions runner pool: a StatefulSet whose pods each hold a GPU."""
    statefulset = _object("apps/v1", "StatefulSet", namespace, name)
    statefulset["metadata"]["resourceVersion"] = "1"
    statefulset["spec"] = {"replicas": replicas, "template": {"spec": {"containers": [{"name": "runner", "env": RUNNER_ENV}]}}}
    state["objects"].append(statefulset)
    for index in range(replicas):
        pod = _object("v1", "Pod", namespace, f"{name}-{index}", owner=statefulset, gpus=gpus)
        pod["spec"]["containers"][0]["env"] = RUNNER_ENV
        state["objects"].append(pod)
    return statefulset


def add_opt_in_workload(state: dict[str, Any], namespace: str, name: str, *, kind: str = "Deployment",
                        replicas: int = 1, gpus: int = 1, label_value: str | None = "true") -> dict[str, Any]:
    """A top-level Deployment or StatefulSet opted into post-slot restore (or not, when label_value differs)."""
    controller = _object("apps/v1", kind, namespace, name)
    controller["metadata"]["resourceVersion"] = "1"
    if label_value is not None:
        controller["metadata"]["labels"] = {RESTORE_LABEL: label_value}
    controller["spec"] = {"replicas": replicas, "template": {"spec": {"containers": [{"name": "dev"}]}}}
    state["objects"].append(controller)
    pod_owner = controller
    if kind == "Deployment":
        replica_set = _object("apps/v1", "ReplicaSet", namespace, f"{name}-rs", owner=controller)
        state["objects"].append(replica_set)
        pod_owner = replica_set
    for index in range(replicas):
        pod = _object("v1", "Pod", namespace, f"{name}-{index}", owner=pod_owner, gpus=gpus)
        state["objects"].append(pod)
    return controller


def set_slots(state: dict[str, Any], schedule: str) -> None:
    state.setdefault("default_configmaps", {})["app-dev-slots"] = {"schedule": schedule, "timezone": "UTC"}


def runner_record(state: dict[str, Any]) -> dict[str, Any] | None:
    data = state.get("default_configmaps", {}).get("e2e-github-runner-restore")
    return json.loads(data["record.json"]) if data else None


def add_project_namespace(state: dict[str, Any], name: str) -> None:
    """A user's AIRM project: a labelled namespace whose project AIRM holds."""
    state["namespaces"].append(name)
    state["namespace_labels"][name] = f"p-{name}"
    state["airm_projects"].append({"id": f"p-{name}", "name": name, "status": "Ready", "clusterId": THIS_CLUSTER})


def healthy_state() -> dict[str, Any]:
    """A cluster with nothing to repair."""
    return {
        "namespaces": ["default", "demo", SEAWEED_NS, "argocd", LONGHORN_NS],
        "namespace_labels": {"demo": "p-demo"},
        "airm_projects": [{"id": "p-demo", "name": "demo", "status": "Ready", "clusterId": THIS_CLUSTER}],
        "queue_config": {"status": "READY", "clusterQueues": [{"name": "demo", "namespaces": ["demo"]}]},
        "seaweed": {
            "pods": [*(_pod(f"seaweed-master-{i}", "master", LEADER) for i in range(3)),
                     _pod("seaweed-filer-0", "filer"), _pod("seaweed-s3-abc", "s3")],
            "leader_after_restart": True,
            # Components whose recreated pods never turn Ready.
            "stuck_after_restart": [],
            "exec_error": None,
        },
        "configmaps": {},
        "applications": {
            "cluster-forge": {"metadata": {"annotations": {}}, "spec": {"syncPolicy": {"automated": {"prune": True, "selfHeal": True}}}},
            "airm": _app("airm"),
            "aiwb": _app("aiwb"),
        },
        "deployment_images": {"airm/airm-api/airm": "registry.example.com/airm-api:2.1.0"},
        "github_runs": {},
        "longhorn": {
            "pods": [_longhorn_pod("longhorn-manager-a", {"app": "longhorn-manager"}),
                     _longhorn_pod("instance-manager-a", {"longhorn.io/component": "instance-manager"}),
                     _longhorn_pod("longhorn-csi-plugin-a", {"app": "longhorn-csi-plugin"})],
            "volumes": [{"name": "pvc-demo", "namespace": "demo"}],
            "pvs": ["pvc-demo"],
            # Whether a fresh RWX volume mounts, and which pod's restart makes it mount again.
            "rwx_works": True,
            "fixed_by_restarting": None,
            "probe": None,
        },
        # Kubernetes objects for the workload reset: pods, their controllers and Kueue workloads. Platform
        # pods outside project namespaces that hold no GPU are part of every healthy cluster.
        "objects": [_object("v1", "Pod", "kube-system", "coredns-abc")],
        "default_class_provisioner": "driver.longhorn.io",
        "lock": None,
        "changes": [],
        "uid": 0,
    }


def add_run_leftovers(state: dict[str, Any], run_id: str, status: str, *, with_project: bool = True, suffix: str = "testing") -> str:
    """A run's test project as a suite leaves it: AIRM project, namespace and queue entry."""
    name = f"e2e-ci{run_id}-{suffix}"
    state["github_runs"][run_id] = status
    state["namespaces"].append(name)
    state["queue_config"]["clusterQueues"].append({"name": name, "namespaces": [name]})
    if with_project:
        state["airm_projects"].append({"id": f"p-{name}", "name": name, "status": "Ready", "clusterId": THIS_CLUSTER})
    return name


def add_running_predictor(state: dict[str, Any], name: str, gpus: int) -> None:
    """A model still served in a run's project: its inference pod holds GPUs the project's AIRM quota reserves."""
    state.setdefault("workloads", {}).setdefault(name, []).append({"kind": "AIMService", "phase": "Running", "gpus": gpus})
    state.setdefault("gpu_quota", {})[name] = gpus


def add_foreign_project(state: dict[str, Any], name: str) -> None:
    """A project another cluster holds under a name this cluster also has a namespace for."""
    state["airm_projects"].append({"id": f"p-foreign-{name}", "name": name, "status": "Ready", "clusterId": "cluster-elsewhere"})


def unsettle(state: dict[str, Any], app: str, *, phase: str = "Running", health: str = "Progressing", sync: str = "Synced") -> None:
    application = state["applications"][app]
    application["status"] = _status(application["spec"]["source"], phase=phase, health=health, sync=sync)


def compare_stale_source(state: dict[str, Any], app: str) -> None:
    """ArgoCD still reports on the source before the last change: Synced and Healthy, but for the old revision."""
    compared = state["applications"][app]["status"]["sync"]["comparedTo"]["source"]
    compared["targetRevision"] = "1.9.0"


def add_finished_run_project(state: dict[str, Any], run_id: str, *, cluster: str = THIS_CLUSTER) -> str:
    """A finished run's AIRM project whose namespace and queue entry are already gone, which AIRM does not re-create."""
    name = f"e2e-ci{run_id}-orphan"
    state["github_runs"][run_id] = "completed"
    state["airm_projects"].append({"id": f"p-{name}", "name": name, "status": "Ready", "clusterId": cluster, "orphan": True})
    return name


def add_unverified_snapshot(state: dict[str, Any], owner: str, *, sources_match: bool = True, image: str | None = None) -> str:
    name = f"e2e-cf-override-{owner}"
    apps = state["applications"]
    airm_source = dict(apps["airm"]["spec"]["source"])
    if not sources_match:
        airm_source["targetRevision"] = "1.9.0"
    state["configmaps"][name] = {
        "labels": {"e2e.silogen.ai/restore-unverified": "true"},
        "data": {
            "airm-source.json": json.dumps(airm_source),
            "aiwb-source.json": json.dumps(apps["aiwb"]["spec"]["source"]),
            "parent-automated.json": json.dumps(apps["cluster-forge"]["spec"]["syncPolicy"]["automated"]),
            "deployment-images.json": json.dumps([{"namespace": "airm", "deployment": "airm-api", "container": "airm",
                                                   "image": image or state["deployment_images"]["airm/airm-api/airm"]}]),
        },
    }
    return name


def break_csi_plugin(state: dict[str, Any]) -> None:
    """A CSI plugin that is not Ready: no new volume mounts until it is restarted."""
    lh = state["longhorn"]
    pod = next(p for p in lh["pods"] if p["labels"].get("app") == "longhorn-csi-plugin")
    pod["ready"] = False
    lh["rwx_works"], lh["fixed_by_restarting"] = False, pod["name"]


def add_csi_plugin_that_is_never_replaced(state: dict[str, Any]) -> None:
    """A second node whose CSI plugin is not Ready, and whose DaemonSet does not bring it back after a restart."""
    lh = state["longhorn"]
    lh["pods"].append(_longhorn_pod("longhorn-csi-plugin-b", {"app": "longhorn-csi-plugin"}, ready=False))
    lh["never_replaced"] = ["longhorn-csi-plugin-b"]


def add_retained_pv(state: dict[str, Any], pv: str, volume: str, namespace: str) -> None:
    """A Longhorn volume of a finished run still referenced by a differently named, retained PV."""
    state["longhorn"]["volumes"].append({"name": volume, "namespace": namespace})
    state["longhorn"]["pvs"].append([pv, volume])


def break_rwx_without_cause(state: dict[str, Any]) -> None:
    """Shared volumes fail to mount while every component reads Ready, so there is nothing known to restart."""
    state["longhorn"]["rwx_works"] = False


def add_stuck_share_manager(state: dict[str, Any], volume: str, namespace: str) -> None:
    lh = state["longhorn"]
    lh["volumes"].append({"name": volume, "namespace": namespace})
    lh["pvs"].append(volume)
    lh["pods"].append(_longhorn_pod(f"share-manager-{volume}", {"longhorn.io/component": "share-manager", "longhorn.io/share-manager": volume},
                                    ready=False, restarts=40))


def add_orphan_volume(state: dict[str, Any], volume: str, namespace: str) -> None:
    """A Longhorn volume whose claim and namespace are gone."""
    state["longhorn"]["volumes"].append({"name": volume, "namespace": namespace})


def hold_lock(state: dict[str, Any], owner: str, expires: int) -> None:
    state["lock"] = {"owner": owner, "expires": str(expires)}


def masters(state: dict[str, Any]) -> list[dict[str, Any]]:
    return [p for p in state["seaweed"]["pods"] if p["component"] == "master"]


def lose_raft_leader(state: dict[str, Any]) -> None:
    """Masters with no leader and one that disagrees, as when a master crash-loops: the leaderless are not Ready."""
    for pod, leader in zip(masters(state), ["", "", "seaweed-master-2:9333"]):
        pod["leader"], pod["ready"] = leader, bool(leader)


def set_master(state: dict[str, Any], index: int, *, leader: str | None, ready: bool) -> None:
    pod = masters(state)[index]
    pod["leader"], pod["ready"] = leader, ready


def _valid_project_edit(body: Any) -> bool:
    """What AIRM's project edit accepts: no other fields, a description of at least two characters, the
    full quota as integers, and a preemption config object when one is sent."""
    if not isinstance(body, dict) or not set(body) <= {"description", "quota", "gpuPreemption"}:
        return False
    if not isinstance(body.get("description"), str) or not 2 <= len(body["description"]) <= 1024:
        return False
    quota = body.get("quota")
    if not isinstance(quota, dict) or set(quota) != {"cpuMilliCores", "memoryBytes", "ephemeralStorageBytes", "gpuCount"}:
        return False
    if not all(isinstance(v, int) and not isinstance(v, bool) for v in quota.values()):
        return False
    preemption = body.get("gpuPreemption", {})
    return (isinstance(preemption, dict) and set(preemption) <= {"enabled", "threshold", "gracePeriod", "policy"}
            and preemption.get("policy") in {None, "OnPressure", "Always"})


class FakeCluster:
    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state

    # ---- platform reconciliation

    def reconcile(self) -> None:
        s = self.state
        entries = s["queue_config"]["clusterQueues"] if s["queue_config"] else []
        for project in s["airm_projects"]:
            if project.get("clusterId") != THIS_CLUSTER or project.get("orphan"):
                continue
            name = project["name"]
            s["namespace_labels"][name] = project["id"]
            if name not in s["namespaces"]:
                s["namespaces"].append(name)
            if s["queue_config"] is not None and not any(e["name"] == name for e in entries):
                entries.append({"name": name, "namespaces": [name]})
        if s["queue_config"] is not None:
            missing = [e for e in entries if not set(e["namespaces"]) & set(s["namespaces"])]
            s["queue_config"]["status"] = "FAILED" if missing else "READY"

    def _change(self, text: str) -> None:
        self.state["changes"].append(text)

    def _uid(self) -> str:
        self.state["uid"] += 1
        return f"uid-{self.state['uid']}"

    # ---- generic Kubernetes objects (workload reset)

    @staticmethod
    def _matches(obj: dict[str, Any], resource: str) -> bool:
        kind, _, rest = resource.partition(".")
        # A plural resource with its group and no version (aimprofilecaches.aim.eai.amd.com).
        if kind == obj["kind"].lower() + "s" and rest and rest == obj["apiVersion"].rpartition("/")[0]:
            return True
        version, _, group = rest.partition(".")
        api_version = f"{group}/{version}" if group else (version or obj["apiVersion"])
        return obj["kind"] == kind and obj["apiVersion"] == api_version

    def _children(self, parent: dict[str, Any]) -> list[dict[str, Any]]:
        found = []
        for obj in self.state["objects"]:
            refs = obj["metadata"].get("ownerReferences") or []
            if obj["metadata"]["namespace"] == parent["metadata"]["namespace"] and any(
                    r["kind"] == parent["kind"] and r["name"] == parent["metadata"]["name"]
                    and r.get("uid", parent["metadata"]["uid"]) == parent["metadata"]["uid"] for r in refs):
                found += [obj, *self._children(obj)]
        return found

    def _remove(self, objs: list[dict[str, Any]]) -> None:
        for obj in objs:
            if obj.get("respawns"):
                continue
            if obj in self.state["objects"]:
                if obj.get("slow_grace"):
                    # Deleted with its own long grace period, its shutdown hook runs that long and holds the pod,
                    # and its GPU, whatever later deletion asks.
                    if not obj["metadata"].get("deletionTimestamp"):
                        obj["metadata"]["deletionTimestamp"] = "2026-01-01T00:00:00Z"
                        obj["metadata"]["deletionGracePeriodSeconds"] = 5700
                    continue
                self.state["objects"].remove(obj)
                if obj.get("rebuilt"):
                    # The platform rebuilds it from its own records under the same name, with a new uid, and it
                    # starts its short job again.
                    rebuilt = copy.deepcopy([obj, *obj["rebuilt"]])
                    if "rebuilt_labels" in obj:
                        rebuilt[0]["metadata"]["labels"] = obj["rebuilt_labels"]
                    old = {again["metadata"]["uid"] for again in rebuilt}
                    for again in rebuilt:
                        again["metadata"]["uid"] += "-again"
                        for ref in again["metadata"].get("ownerReferences") or []:
                            if ref.get("uid") in old:
                                ref["uid"] += "-again"
                        self.state["objects"].append(again)
                # An operator that made another top-level object tears it down with its own.
                key = f"{obj['kind']}/{obj['metadata']['name']}"
                followers = [o for o in self.state["objects"] if o.get("removed_with") == key
                             and o["metadata"]["namespace"] == obj["metadata"]["namespace"]]
                self._remove([f for o in followers for f in (o, *self._children(o))])

    def _objects(self, a: list[str]) -> tuple[int, str, str]:
        verb, resource = a[0], a[1]
        objects = self.state["objects"]
        if a[2:3] == ["-A"] and resource == CONTROLLERS:
            return self._items([o for o in objects if o["kind"] in ("Deployment", "StatefulSet", "ReplicaSet")])
        if a[2:3] == ["-A"]:
            kind = {"pods": "Pod", "workloads.kueue.x-k8s.io": "Workload", "cronjobs.batch": "CronJob"}.get(resource, "HorizontalPodAutoscaler")
            return self._items([o for o in objects if o["kind"] == kind])
        name, namespace = a[2], a[a.index("-n") + 1]
        target = next((o for o in objects if self._matches(o, resource) and o["metadata"]["name"] == name
                       and o["metadata"]["namespace"] == namespace), None)
        if target is None:
            if "--ignore-not-found" in a:
                return 0, "", ""
            return 1, "", f'Error from server (NotFound): {resource} "{name}" not found'
        if verb == "get":
            return 0, json.dumps(target), ""
        if verb == "scale":
            precondition = next((x.split("=", 1)[1] for x in a if x.startswith("--resource-version=")), None)
            if precondition is not None and precondition != target["metadata"].get("resourceVersion"):
                return 1, "", f'Error from server (Conflict): the object has been modified; precondition resourceVersion {precondition} failed'
            target.setdefault("spec", {})["replicas"] = int(next(x for x in a if x.startswith("--replicas=")).split("=")[1])
            # An autoscaler still targeting it scales it straight back up, so nothing it runs goes away.
            if any(o["kind"] == "HorizontalPodAutoscaler" and o["metadata"]["namespace"] == namespace
                   and o["spec"]["scaleTargetRef"]["name"] == name for o in objects):
                self._change(f"scale {target['kind']} {namespace}/{name} to 0, undone by its autoscaler")
                return 0, "", ""
            self._change(f"scale {target['kind']} {namespace}/{name} to {target['spec']['replicas']}")
            if not target["spec"]["replicas"]:
                self._remove(self._children(target))
            return 0, "", ""
        if verb == "delete":
            # A shorter grace period ends a slow shutdown, unless a hook already running holds the pod; only a
            # forced deletion removes that one.
            if (target.get("slow_grace") and not target["metadata"].get("deletionTimestamp")
                    and any(x.startswith("--grace-period=") for x in a)):
                target["slow_grace"] = False
            # A forced deletion takes the pod out of the API at once, finalizers aside, whether or not its
            # containers stopped; nothing then shows the GPU they may still hold.
            if target["kind"] == "Pod" and ("--force" in a or "--grace-period=0" in a) and not target["metadata"].get("finalizers"):
                self._change(f"force {namespace}/{name} out of the API")
                objects.remove(target)
                return 0, "", ""
            self._change(f"delete {target['kind']} {namespace}/{name}")
            self._remove([target, *self._children(target)])
            return 0, "", ""
        return 99, "", f"unmodelled kubectl command: {' '.join(a)}"

    # ---- AIRM API

    def airm_projects(self) -> list[dict[str, Any]]:
        """AIRM's project listing, which carries each project's quota."""
        default_preemption = {"enabled": True, "threshold": 50, "gracePeriod": 900, "policy": "OnPressure"}
        listing = []
        for p in self.state["airm_projects"]:
            listed = {**copy.deepcopy(p), "description": f"Project {p['name']}",
                      "gpuPreemption": copy.deepcopy(p.get("gpuPreemption", default_preemption)),
                      "quota": {"cpuMilliCores": 4000, "memoryBytes": 2**34, "ephemeralStorageBytes": 0, "gpuCount": p.get("gpus", 0)}}
            # A project can be listed without a preemption config at all.
            if listed["gpuPreemption"] is None:
                del listed["gpuPreemption"]
            listing.append(listed)
        return listing

    def airm_put(self, project_id: str, body: dict[str, Any]) -> int:
        """A quota change: AIRM keeps the project's Kueue queue in step, unless the fake says it lags."""
        match = next((p for p in self.state["airm_projects"] if p["id"] == project_id), None)
        if match is None:
            return 404
        if match.get("status") == "Deleting":
            return 409
        if not _valid_project_edit(body) or match.get("edit_refused"):
            return 422
        match["last_edit"] = copy.deepcopy(body)
        if match.get("queue_lags"):
            match.setdefault("queue_gpus", match.get("gpus", 0))
        match["gpus"] = int(body["quota"]["gpuCount"])
        if not match.get("queue_lags"):
            match["queue_gpus"] = match["gpus"]
        self._change(f"airm set project {match['name']} gpu quota to {match['gpus']}")
        return 200

    def airm_delete(self, project_id: str) -> int:
        projects = self.state["airm_projects"]
        match = [p for p in projects if p["id"] == project_id]
        if not match:
            return 404
        name = match[0]["name"]
        projects.remove(match[0])
        # AIRM releases the project's quota and tears its workloads down only when the project goes.
        if match[0].get("clusterId") == THIS_CLUSTER:
            self.state.get("gpu_quota", {}).pop(name, None)
            self.state.get("workloads", {}).pop(name, None)
        # AIRM tears down what it created for the project.
        if match[0].get("clusterId") != THIS_CLUSTER:
            self._change(f"airm delete project {name} of another cluster")
            return 204
        if name in self.state["namespaces"]:
            self.state["namespaces"].remove(name)
        if self.state["queue_config"] is not None:
            self.state["queue_config"]["clusterQueues"] = [e for e in self.state["queue_config"]["clusterQueues"] if e["name"] != name]
        self._change(f"airm delete project {name}")
        self.reconcile()
        return 204

    # ---- kubectl

    def kubectl(self, argv: list[str]) -> tuple[int, str, str]:
        args = [a for a in argv if not a.startswith("--request-timeout")]
        result = self._dispatch(args)
        self.reconcile()
        return result

    def _items(self, items: list[dict[str, Any]]) -> tuple[int, str, str]:
        return 0, json.dumps({"items": items}), ""

    def _dispatch(self, a: list[str]) -> tuple[int, str, str]:
        s = self.state
        verb = a[0]
        if len(a) > 1 and (a[1][:1].isupper() or (verb == "get" and a[1:3] == ["pods", "-A"])
                           or a[1] in ("workloads.kueue.x-k8s.io", "horizontalpodautoscalers.autoscaling", "cronjobs.batch", CONTROLLERS,
                                        "aimprofilecaches.aim.eai.amd.com")):
            return self._objects(a)
        if verb in ("get", "delete") and a[1] == "pods" and SEAWEED_NS in a:
            selector = a[a.index("-l") + 1]
            components = {"master"} if "=master" in selector else {"filer", "s3"} if "(filer,s3)" in selector else None
            if components is None:
                return 99, "", f"unmodelled selector {selector}"
            matched = [p for p in s["seaweed"]["pods"] if p["component"] in components]
            if verb == "get":
                return self._items([
                    {"metadata": {"name": p["name"], "uid": p["uid"], "labels": {"app.kubernetes.io/component": p["component"]}},
                     "status": {"conditions": [{"type": "Ready", "status": "True" if p["ready"] else "False"}]}}
                    for p in matched
                ])
            self._change(f"delete seaweed {'/'.join(sorted(components))} pods")
            leader = LEADER if s["seaweed"]["leader_after_restart"] else ""
            for pod in matched:
                pod["uid"] = self._uid()
                stuck = pod["component"] in s["seaweed"]["stuck_after_restart"]
                if pod["component"] == "master":
                    pod["leader"] = leader
                    pod["ready"] = bool(leader) and not stuck
                else:
                    pod["ready"] = not stuck
            return 0, "", ""
        if verb == "exec":
            name = a[a.index(SEAWEED_NS) + 1]
            if s["seaweed"]["exec_error"]:
                return 1, "", s["seaweed"]["exec_error"]
            pod = next(p for p in s["seaweed"]["pods"] if p["name"] == name)
            if pod["leader"] is None:
                return 1, "", "container not running (CrashLoopBackOff)"
            return 0, json.dumps({"IsLeader": pod["leader"].startswith(name), "Leader": pod["leader"]}), ""
        if verb == "get" and a[1] == "clusterqueues.kueue.x-k8s.io":
            if s.get("no_kueue"):
                return 1, "", 'error: the server doesn\'t have a resource type "clusterqueues"'
            match = next((p for p in s["airm_projects"] if p["name"] == a[2] and "gpus" in p), None)
            if match is None:
                return 1, "", f'clusterqueues.kueue.x-k8s.io "{a[2]}" not found'
            gpus = match.get("queue_gpus", match["gpus"])
            # A real queue also covers CPU and memory, with quantities that are not plain integers.
            resources = [{"name": "cpu", "nominalQuota": "16"}, {"name": "memory", "nominalQuota": "64Gi"},
                         {"name": "amd.com/gpu", "nominalQuota": str(gpus)}]
            return 0, json.dumps({"spec": {"resourceGroups": [{"coveredResources": [r["name"] for r in resources],
                                                                "flavors": [{"name": "default", "resources": resources}]}]}}), ""
        if verb == "get" and a[1] == "namespaces":
            return self._items([
                {"metadata": {"name": n, "labels": {"airm.silogen.ai/project-id": s["namespace_labels"][n]} if n in s["namespace_labels"] else {}}}
                for n in s["namespaces"]
            ])
        lh = s["longhorn"]
        if verb == "get" and a[1] == "namespace":
            return (0, json.dumps({"metadata": {"name": a[2]}}), "") if a[2] in s["namespaces"] else (1, "", f'namespaces "{a[2]}" not found')
        if verb == "get" and a[1] == "pods" and LONGHORN_NS in a:
            return self._items([{"metadata": {"name": p["name"], "uid": p["uid"], "labels": p["labels"]},
                                 "status": {"conditions": [{"type": "Ready", "status": "True" if p["ready"] else "False"}],
                                            "containerStatuses": [{"restartCount": p["restarts"]}]}} for p in lh["pods"]])
        if verb == "get" and a[1] == "volumes.longhorn.io":
            return self._items([{"metadata": {"name": v["name"]}, "status": {"kubernetesStatus": {"namespace": v["namespace"]}}} for v in lh["volumes"]])
        if verb == "get" and a[1] == "pv":
            # An entry is a PV named for its volume, or (name, volumeHandle) for a static or imported PV.
            pvs = [{"metadata": {"name": v}, "spec": {"csi": {"driver": "driver.longhorn.io", "volumeHandle": v}}}
                   if isinstance(v, str) else {"metadata": {"name": v[0]}, "spec": {"csi": {"volumeHandle": v[1]}}}
                   for v in lh["pvs"]]
            # Every probe gets its own PV and Longhorn volume, as dynamic provisioning names each claim's anew.
            for name in lh.get("probe_pvs", []):
                pvs.append({"metadata": {"name": name}, "spec": {"csi": {"volumeHandle": name},
                            "claimRef": {"namespace": PROBE_NS, "name": "rwx-probe"}}})
            return self._items(pvs)
        if verb == "delete" and a[1] == "pv":
            if a[2] in lh.get("probe_pvs", []):
                lh["probe_pvs"].remove(a[2])
                lh.setdefault("probe_reclaims", []).append(((s.get("lock") or {}).get("owner", ""), f"pv {a[2]}"))
            return 0, "", ""
        if verb == "get" and a[1] == "storageclass":
            return self._items([{"metadata": {"name": "default", "annotations": {"storageclass.kubernetes.io/is-default-class": "true"}},
                                 "provisioner": s["default_class_provisioner"]}])
        if verb == "delete" and a[1] == "volumes.longhorn.io" and a[2].startswith("pvc-probe-"):
            if a[2] in lh.get("probe_volumes", []):
                lh["probe_volumes"].remove(a[2])
            lh.setdefault("probe_reclaims", []).append(((s.get("lock") or {}).get("owner", ""), f"volume {a[2]}"))
            return 0, "", ""
        if verb == "delete" and a[1] == "volumes.longhorn.io":
            lh["volumes"] = [v for v in lh["volumes"] if v["name"] != a[2]]
            self._change(f"delete longhorn volume {a[2]}")
            return 0, "", ""
        if verb == "delete" and a[1] == "pod" and LONGHORN_NS in a:
            pod = next((p for p in lh["pods"] if p["name"] == a[2]), None)
            if pod is None:
                return 1, "", f'pods "{a[2]}" not found'
            if a[2] in lh.get("never_replaced", ()):
                lh["pods"].remove(pod)
                self._change(f"restart longhorn pod {a[2]}")
                return 0, "", ""
            pod["ready"], pod["restarts"], pod["uid"] = True, 0, f"{pod['uid']}-new"
            if lh["fixed_by_restarting"] == a[2]:
                lh["rwx_works"] = True
            self._change(f"restart longhorn pod {a[2]}")
            return 0, "", ""
        if verb == "apply" and a[1] == "-f" and json.loads(Path(a[2]).read_text()).get("kind") == "List":
            items = json.loads(Path(a[2]).read_text())["items"]
            assert [i["kind"] for i in items] == ["Namespace", "PersistentVolumeClaim", "Pod"], items
            if PROBE_NS not in s["namespaces"]:
                s["namespaces"].append(PROBE_NS)
            lh["probe"] = "Succeeded" if lh["rwx_works"] else "Pending"
            lh["probes_made"] = lh.get("probes_made", 0) + 1
            name = f"pvc-probe-{lh['probes_made']}"
            lh.setdefault("probe_pvs", []).append(name)
            lh.setdefault("probe_volumes", []).append(name)
            lh["current_probe"] = name
            return 0, "", ""
        if verb == "get" and a[1:3] == ["pod", "rwx-probe"]:
            return 0, json.dumps({"status": {"phase": lh["probe"]}}), ""
        if verb == "get" and a[1] == "events" and PROBE_NS in a:
            warning = [{"type": "Warning", "reason": "FailedAttachVolume", "message": "volume is not ready for workloads"}]
            return self._items([] if lh["rwx_works"] else warning)
        if verb == "delete" and a[1:3] == ["namespace", PROBE_NS]:
            lh.setdefault("probe_deletes", []).append((s.get("lock") or {}).get("owner", ""))
            # A namespace whose finalizers never finish stays Terminating.
            if PROBE_NS in s["namespaces"] and not lh.get("probe_stuck"):
                s["namespaces"].remove(PROBE_NS)
                lh["probe"] = None
                # A Delete reclaim policy removes the claim's PV with it; Retain keeps it.
                current = lh.pop("current_probe", None)
                if current and lh.get("reclaim_policy", "Delete") == "Delete":
                    lh["probe_pvs"].remove(current)
                    lh["probe_volumes"].remove(current)
            return 0, "", ""
        if verb == "delete" and a[1] == "namespace":
            if a[2] not in s["namespaces"]:
                return 1, "", f'namespaces "{a[2]}" not found'
            s["namespaces"].remove(a[2])
            s["namespace_labels"].pop(a[2], None)
            s.get("workloads", {}).pop(a[2], None)
            self._change(f"delete namespace {a[2]}")
            return 0, "", ""
        if verb == "get" and a[1] == "kaiwoqueueconfig":
            if s["queue_config"] is None:
                return 1, "", 'kaiwoqueueconfigs.kaiwo.silogen.ai "kaiwo" not found'
            qc = s["queue_config"]
            return 0, json.dumps({"metadata": {"name": "kaiwo"}, "spec": {"clusterQueues": qc["clusterQueues"]}, "status": {"status": qc["status"]}}), ""
        if verb == "patch" and a[1] == "kaiwoqueueconfig":
            entries = s["queue_config"]["clusterQueues"]
            for op in json.loads(a[a.index("-p") + 1]):
                index = int(op["path"].split("/")[3])
                if op["op"] == "test" and (index >= len(entries) or entries[index]["name"] != op["value"]):
                    return 1, "", "the server rejected our request: test operation failed"
                if op["op"] == "remove":
                    removed = entries.pop(index)
                    self._change(f"remove queue entry {removed['name']}")
            return 0, "", ""
        if verb == "get" and a[1:3] == ["configmap", "e2e-cluster-lock"]:
            return 0, (json.dumps({"data": s["lock"]}) if s["lock"] else ""), ""
        if "e2e-cluster-lock" in a:
            self._change(f"lock written: {' '.join(a)}")
            return 0, "", ""
        # The default namespace's other ConfigMaps: the slot schedule and the GitHub runner record.
        defaults = s.setdefault("default_configmaps", {})
        if verb == "get" and a[1] == "configmap" and "default" in a:
            data = defaults.get(a[2])
            return 0, (json.dumps({"metadata": {"name": a[2], "namespace": "default"}, "data": data}) if data is not None else ""), ""
        if verb == "delete" and a[1] == "configmap" and "default" in a:
            if defaults.pop(a[2], None) is not None:
                self._change(f"delete configmap default/{a[2]}")
            return 0, "", ""
        if verb == "create" and a[1] == "-f":
            obj = json.loads(Path(a[2]).read_text())
            metadata = obj["metadata"]
            if any(o["kind"] == obj["kind"] and o["metadata"]["name"] == metadata["name"]
                   and o["metadata"]["namespace"] == metadata["namespace"] for o in s["objects"]):
                return 1, "", f'Error from server (AlreadyExists): {obj["kind"]} "{metadata["name"]}" already exists'
            metadata["uid"] = self._uid()
            s["objects"].append(obj)
            self._change(f"create {obj['kind']} {metadata['namespace']}/{metadata['name']}")
            return 0, "", ""
        if verb == "apply" and a[1] == "-f" and json.loads(Path(a[2]).read_text()).get("kind") == "ConfigMap":
            manifest = json.loads(Path(a[2]).read_text())
            defaults[manifest["metadata"]["name"]] = manifest["data"]
            self._change(f"write configmap {manifest['metadata']['namespace']}/{manifest['metadata']['name']}")
            return 0, "", ""
        if verb == "get" and a[1] in ("configmaps", "configmap") and "argocd" in a:
            if "--ignore-not-found" in a:
                return 0, (f"configmap/{a[2]}" if a[2] in s["configmaps"] else ""), ""
            label = a[a.index("-l") + 1].split("=")[0]
            return self._items([
                {"metadata": {"name": n, "labels": cm["labels"]}, "data": cm["data"]}
                for n, cm in s["configmaps"].items() if cm["labels"].get(label) == "true"
            ])
        if verb == "delete" and a[1] == "configmap":
            s["configmaps"].pop(a[2], None)
            self._change(f"delete configmap {a[2]}")
            return 0, "", ""
        if verb == "get" and a[1] == "application":
            return 0, json.dumps(s["applications"][a[2]]), ""
        if verb == "get" and a[1] == "deployment":
            ns = a[a.index("-n") + 1]
            image = s["deployment_images"][f"{ns}/{a[2]}/airm"]
            return 0, json.dumps({"spec": {"template": {"spec": {"containers": [{"name": "airm", "image": image}]}}}}), ""
        if verb == "get" and a[1] == "secret":
            return 0, json.dumps({"data": {"E2E_PASSWORD": "cGFzcw==", "KEYCLOAK_CLIENT_SECRET": ""}}), ""
        if verb == "get" and a[1] == "configmap" and "keycloak-config" in a:
            return 0, json.dumps({"data": {"KEYCLOAK_CLIENT_ID": "e2e", "E2E_USERNAME": "admin@example.com",
                                           "KEYCLOAK_SERVER_URL": "http://keycloak.keycloak.svc.cluster.local:8080", "KEYCLOAK_REALM": "airm"}}), ""
        return 99, "", f"unmodelled kubectl command: {' '.join(a)}"


def port_forward() -> int:
    """`kubectl port-forward`: every Service is served by the one local stub named in FAKE_FORWARD_PORT."""
    port = os.environ.get("FAKE_FORWARD_PORT")
    if not port:
        sys.stderr.write("error: unable to forward port: no stub to forward to\n")
        return 1
    sys.stdout.write(f"Forwarding from 127.0.0.1:{port} -> {sys.argv[-3].rsplit(':', 1)[-1]}\n")
    sys.stdout.flush()
    signal.pause()
    return 0


def main() -> int:
    if sys.argv[1:2] == ["port-forward"]:
        return port_forward()
    path = Path(os.environ["FAKE_CLUSTER_STATE"])
    cluster = FakeCluster(json.loads(path.read_text()))
    rc, out, err = cluster.kubectl(sys.argv[1:])
    path.write_text(json.dumps(cluster.state))
    sys.stdout.write(out)
    sys.stderr.write(err)
    return rc


if __name__ == "__main__":
    sys.exit(main())
