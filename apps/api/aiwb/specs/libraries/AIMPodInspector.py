# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Kubectl-based inference-pod inspection helpers for AIWB E2E tests.

The runtime-profile E2E scenarios must prove that profile values —
container image, accelerator product and count, precision, engine args, and
env vars — actually reach the *live inference pod*, not just the AIMService /
AIMProfile custom resources. The existing kubectl keywords stop at the CR
boundary (``AIMService CR should have runtime profile overrides``) and at pod
*count* (``Get AIM running pod count``); none of them read the running
container's spec.

This library resolves the predictor pod for an AIMService and exposes its
effective runtime configuration so behavioural keywords can assert on it.
Shell invocation and JSON parsing live here, per the project convention that
keyword bodies in ``.resource`` files delegate real logic to Python libraries
(see ``AIMModelHelper.py``).

aim-engine (an external operator) owns the exact pod shape, so the extractors
search across containers and both supported engine contracts. Direct engines
receive engine settings in container ``env``/``args``; AIM-runtime images
receive them in the profile YAML ConfigMap mounted by the running pod. Resource
limits and node placement remain direct pod properties. This keeps assertions
resilient to aim-engine-side layout changes while still proving the values
reached the runtime used by the pod.
"""

import json
import subprocess
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime

import yaml
from robot.api import logger
from robot.api.deco import keyword

_KUBECTL_TIMEOUT = 60

# Sidecars/init containers injected by the serving stack (KServe, service mesh,
# weight loaders) are not the inference container. Skip them when locating the
# container that carries the runtime profile so assertions target the real
# model server.
_NON_INFERENCE_CONTAINERS = frozenset(
    {
        "queue-proxy",
        "storage-initializer",
        "istio-proxy",
        "istio-init",
        "aim-sidecar",
    }
)

# Container waiting reasons a pod never recovers from on its own. Seeing one of
# these means the deploy is broken now, not slow, so a test can stop waiting.
_TERMINAL_WAITING_REASONS = frozenset(
    {
        "ImagePullBackOff",
        "ErrImagePull",
        "InvalidImageName",
        "CrashLoopBackOff",
        "CreateContainerConfigError",
    }
)


# aim-engine stamps every pod and Deployment it creates for an AIMService with this label.
# The resource names cannot be used instead: aim-engine truncates the AIMService name when
# it names the InferenceService, so AIMService "wb-aim-0a1b2c3d" is served by
# "wb-aim-0a1b2c3-deadbeef-predictor", which does not start with the service name.
_SERVICE_LABEL = "aim.eai.amd.com/service.name"

_FINISHED_PHASES = frozenset({"Succeeded", "Failed"})


def _belongs_to_service(resource: dict, service_name: str) -> bool:
    return (resource.get("metadata", {}).get("labels") or {}).get(_SERVICE_LABEL) == service_name


@keyword("Terminal AIM Pod States")
def terminal_aim_pod_states(pods_json: str, service_name: str, superseded: set[str] | None = None) -> list[str]:
    """Return terminal waiting states for pods belonging to an AIM service.

    ``superseded`` names ReplicaSets a newer revision has already replaced; their pods
    are skipped. Callers that cannot resolve supersession omit it and every matching pod
    is judged, which is the historical behaviour.
    """
    terminal_states = []
    for pod in json.loads(pods_json).get("items", []):
        pod_name = pod.get("metadata", {}).get("name", "")
        if not _belongs_to_service(pod, service_name):
            continue
        if superseded and _owning_replica_set(pod) in superseded:
            continue
        status = pod.get("status") or {}
        containers = (status.get("containerStatuses") or []) + (status.get("initContainerStatuses") or [])
        for container in containers:
            reason = ((container.get("state") or {}).get("waiting") or {}).get("reason")
            if reason in _TERMINAL_WAITING_REASONS:
                terminal_states.append(f"{pod_name}/{container['name']}={reason}")
    return terminal_states


def _run_kubectl(args: list[str], action: str) -> str:
    try:
        result = subprocess.run(
            ["kubectl", *args],
            capture_output=True,
            text=True,
            check=False,
            timeout=_KUBECTL_TIMEOUT,
        )
    except FileNotFoundError:
        raise RuntimeError(f"kubectl not found on PATH — cannot {action}")
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"kubectl timed out after {_KUBECTL_TIMEOUT}s while trying to {action}")
    if result.returncode != 0:
        raise RuntimeError(f"kubectl failed while trying to {action}: {result.stderr}")
    return result.stdout


def _try_kubectl_json(args: list[str], action: str) -> dict | None:
    """Return parsed kubectl JSON, or None when kubectl is unavailable or the call fails.

    Callers use this for best-effort inspection that must never turn a missing or
    misconfigured kubectl into a test failure of its own.
    """
    try:
        raw = _run_kubectl(args, action)
    except RuntimeError:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


@keyword("AIM Service Pods Should Be Gone")
def aim_service_pods_should_be_gone(service_name: str, namespace: str) -> None:
    """Fail while any pod of the AIM service still holds resources, Terminating ones included.

    The deployment disappears from the API as soon as its AIMService is deleted, but the
    predictor pod keeps its GPU until Kubernetes has finished removing it, so only the pods'
    absence shows the GPU is free for the next deployment. Pods that already finished
    (Succeeded or Failed, e.g. a completed model-download pod) hold no GPU and linger until
    garbage-collected, so they are ignored, unless they are still being deleted.
    """
    if not service_name:
        # An empty label value would match pods carrying the label with no value, not this service.
        raise ValueError("service_name is required to find the AIM service's pods")
    raw = _run_kubectl(
        ["get", "pods", "-n", namespace, "-l", f"{_SERVICE_LABEL}={service_name}", "-o", "json"],
        f"list pods of AIM service {service_name} in namespace {namespace}",
    )
    remaining = [
        pod["metadata"]["name"]
        for pod in json.loads(raw).get("items", [])
        if pod["metadata"].get("deletionTimestamp") or (pod.get("status") or {}).get("phase") not in _FINISHED_PHASES
    ]
    if remaining:
        raise AssertionError(
            f"AIM service {service_name} still has {len(remaining)} pod(s) in namespace {namespace}: "
            + ", ".join(remaining)
        )


def _replica_set_revision(replica_set: dict) -> int:
    raw = replica_set.get("metadata", {}).get("annotations", {}).get("deployment.kubernetes.io/revision")
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 0


def _superseded_replica_sets(replica_sets: list[dict]) -> set[str]:
    """Names of ReplicaSets a newer revision of the same Deployment has already replaced.

    During a rollout both revisions are desired=1 until the new pod turns Ready, so
    "desired replicas" cannot distinguish them; rank by the revision annotation the
    Deployment controller stamps, falling back to creation order when it is absent.
    """
    newest: dict[str, tuple[tuple, str]] = {}
    owned: list[tuple[str, str]] = []
    for replica_set in replica_sets:
        meta = replica_set.get("metadata", {})
        name = meta.get("name")
        owner = next(
            (o.get("name") for o in meta.get("ownerReferences", []) if o.get("kind") == "Deployment"),
            None,
        )
        if not name or owner is None:
            continue
        owned.append((owner, name))
        rank = (_replica_set_revision(replica_set), meta.get("creationTimestamp", ""), name)
        if owner not in newest or rank > newest[owner][0]:
            newest[owner] = (rank, name)
    current = {name for _, name in newest.values()}
    return {name for _, name in owned if name not in current}


def _owning_replica_set(pod: dict) -> str | None:
    return next(
        (o.get("name") for o in pod.get("metadata", {}).get("ownerReferences", []) if o.get("kind") == "ReplicaSet"),
        None,
    )


@keyword("AIM Pods Should Not Be In A Terminal State")
def aim_pods_should_not_be_in_a_terminal_state(name: str, namespace: str) -> None:
    """Fail when a *live* pod of AIM ``name`` is stuck in a terminal image or crash state.

    Pods belonging to a superseded ReplicaSet are ignored. aim-engine can publish the
    predictor Deployment before the profile ConfigMap it mounts exists, so revision 1
    starts without the profile and crash-loops while revision 2 — the one that will
    actually serve — is still pulling weights. Failing on the abandoned pod reports a
    broken deploy for one that is recovering on its own. A genuinely broken image still
    fails in seconds, because there the crash-looping pod *is* the current revision.

    No-op when the pod listing is unavailable, and silent when no pods exist yet (early
    Pending is normal). When only the ReplicaSet listing is unavailable the check narrows
    rather than stopping: a pod with no ReplicaSet owner cannot be superseded by a newer
    revision, so it is still judged, while owned pods are skipped because there is no way
    to tell a superseded one from a current one. Skips are logged at DEBUG (not INFO —
    this runs on every poll, and an INFO line per poll floods output.xml).
    """
    pods = _try_kubectl_json(["get", "pods", "-n", namespace, "-o", "json"], f"list pods in namespace {namespace}")
    if pods is None:
        logger.debug(f"Terminal-state check skipped for AIM {name}: cannot list pods in namespace {namespace}")
        return
    replica_sets = _try_kubectl_json(
        ["get", "replicasets", "-n", namespace, "-o", "json"],
        f"list replicasets in namespace {namespace}",
    )
    # None means "supersession is unknowable", which is not the same as "nothing is
    # superseded" — the latter would judge every pod and reintroduce the false failure.
    superseded = None if replica_sets is None else _superseded_replica_sets(replica_sets.get("items", []))
    if superseded is None:
        logger.debug(
            f"Terminal-state check narrowed for AIM {name}: cannot list replicasets in namespace "
            f"{namespace}, so only pods with no ReplicaSet owner are checked"
        )

    if superseded is None:
        # Without ReplicaSets, only unowned pods are safe to judge: an owned one could be
        # a superseded revision. Preserve that uncertainty in the JSON handed to the
        # shared state extractor rather than teaching it about kubectl failures.
        pods = {"items": [pod for pod in pods.get("items", []) if _owning_replica_set(pod) is None]}
        superseded = set()
    offenders = terminal_aim_pod_states(json.dumps(pods), name, superseded)

    # Only the short "pod/container=reason" strings reach the failure message — never the
    # full pod JSON — because this runs on every poll and Robot records each failure.
    if offenders:
        raise AssertionError(
            f"AIM {name} pod(s) in a terminal state: {offenders}. "
            "Failing fast (broken image / crash-loop) instead of waiting for Running."
        )


# The engine also reports Failed for states that can clear, such as a storage quota that frees up
# when another deployment is removed, so a model cache or artifact must stay Failed this long.
_FAILED_SECONDS = 300
# The check reads two resources, so it runs at most this often per AIM, not on every poll.
_DOWNLOAD_CHECK_INTERVAL_SECONDS = 60
_last_download_check: dict[tuple[str, str], float] = {}


# A wait checks at most once per interval, so a longer silence means no wait was watching: a
# failure seen before it may have cleared unseen, and the timers restart.
_MAX_UNWATCHED_SECONDS = 3 * _DOWNLOAD_CHECK_INTERVAL_SECONDS


@dataclass
class DownloadWatch:
    """When this check first saw each of one AIM's model caches and artifacts Failed.

    Each resource has its own timer, keyed by its UID so a replacement under the same name starts
    afresh, and cleared as soon as that resource is no longer Failed, so one artifact recovering
    never hands its time over to another that only just failed.
    """

    failed_since: dict[str, datetime] = field(default_factory=dict)


_download_watches: dict[tuple[str, str], DownloadWatch] = {}


# How aim-engine ranks cache health when it picks one of several Shared caches; unknown is worst.
_STATUS_RANK = {
    "Running": 7,
    "Ready": 6,
    "Progressing": 5,
    "Starting": 4,
    "Pending": 3,
    "Degraded": 2,
    "NotAvailable": 1,
    "Failed": 0,
}


def _scope(value: object) -> str:
    return str(value or "Namespace")


def select_profile_cache(service: dict, caches: list[dict]) -> dict | None:
    """The AIMProfileCache the operator has the AIM consume, found the way the operator finds it.

    The AIMService only records its cache once that cache is Ready, so a first download that fails
    never shows up there; this repeats the operator's own choice instead. In Dedicated mode (or
    Never) the cache is the one the service owns; otherwise it is the healthiest Shared cache for
    the AIM's resolved profile and scope whose status is current, the first by name on a tie.
    """
    profile = (service.get("status") or {}).get("resolvedProfile") or {}
    profile_name, scope = profile.get("name"), _scope(profile.get("scope"))
    if not profile_name:
        return None
    mode = ((service.get("spec") or {}).get("caching") or {}).get("mode") or "Shared"
    service_uid = (service.get("metadata") or {}).get("uid")
    candidates = sorted(
        (
            c
            for c in caches
            if (c.get("spec") or {}).get("profileName") == profile_name
            and _scope((c.get("spec") or {}).get("profileScope")) == scope
        ),
        key=lambda c: (c.get("metadata") or {}).get("name") or "",
    )
    if mode in ("Dedicated", "Never"):
        return next(
            (
                c
                for c in candidates
                if (c.get("spec") or {}).get("mode") == "Dedicated"
                and any(o.get("uid") == service_uid for o in (c.get("metadata") or {}).get("ownerReferences") or [])
            ),
            None,
        )
    best = None
    for cache in candidates:
        if (cache.get("spec") or {}).get("mode") != "Shared" or (cache.get("status") or {}).get(
            "observedGeneration"
        ) != (cache.get("metadata") or {}).get("generation"):
            continue
        rank = _STATUS_RANK.get(str((cache.get("status") or {}).get("status")), -1)
        if best is None or rank > best[0]:
            best = (rank, cache)
    return best[1] if best else None


def _failed_cause(resource: dict) -> str:
    conditions = (resource.get("status") or {}).get("conditions") or []
    causes = [
        f"{c.get('type')}={c.get('reason') or '?'}" + (f" ({c['message']})" if c.get("message") else "")
        for c in conditions
        if isinstance(c, dict) and c.get("status") == "False"
    ]
    return "; ".join(causes) or "no cause reported"


def _settled(resource: dict) -> bool:
    """Whether the resource's reported state is about the resource as it now stands.

    One being deleted is about to be replaced, and one whose status trails its spec reports on an
    earlier spec; a Failed state from either may not apply to the attempt now underway.
    """
    meta = resource.get("metadata") or {}
    observed = (resource.get("status") or {}).get("observedGeneration")
    return not meta.get("deletionTimestamp") and (observed is None or observed == meta.get("generation"))


def _failed_resources(profile_cache: dict, artifacts: list[dict]) -> dict[str, str]:
    """The AIM's Failed model artifacts and cache, by UID, each with how to name it.

    An artifact's state is read from the AIMArtifact itself: the engine keeps the cache's copy of
    it while it cannot list artifacts, so that copy can still say Failed after a recovery. Only the
    artifacts the cache resolved count, matched by UID so a replacement is not taken for them.

    Nothing is judged from a cache that is not ``_settled``. An artifact that is not settled is not
    judged either, and neither is the cache while one of its artifacts is unsettled or already
    gone, since its failure may only reflect that one.
    """
    if not _settled(profile_cache):
        return {}
    resolved = {
        a.get("uid") or a.get("name"): a
        for a in ((profile_cache.get("status") or {}).get("artifacts") or {}).values()
        if isinstance(a, dict)
    }
    failed = {}
    departing = False
    present = set()
    for artifact in artifacts:
        meta = artifact.get("metadata") or {}
        # An entry without a UID (older engines) can only be matched by name.
        key = meta.get("uid") if meta.get("uid") in resolved else meta.get("name")
        ref = resolved.get(key)
        if ref is None:
            continue
        present.add(key)
        if not _settled(artifact):
            departing = True
        elif (artifact.get("status") or {}).get("status") == "Failed":
            name = meta.get("name")
            failed[f"artifact/{meta.get('uid') or name}"] = (
                f"model artifact {name} ({ref.get('model') or 'unknown model'})"
            )
    departing = departing or len(present) < len(resolved)
    if not departing and (profile_cache.get("status") or {}).get("status") == "Failed":
        meta = profile_cache.get("metadata") or {}
        name = meta.get("name") or "of the AIM"
        failed[f"cache/{meta.get('uid') or name}"] = f"model cache {name}"
    return failed


def model_download_blockers(
    watch: DownloadWatch, profile_cache: dict, artifacts: list[dict], now: datetime
) -> list[str]:
    """Why the AIM's model can never become available, or an empty list while it still can.

    Only the AIM's own profile cache and the artifacts it lists are judged, and only one the engine
    has kept reporting Failed for ``_FAILED_SECONDS`` ends the wait. The cache and each artifact are
    timed on their own. A Failed artifact usually fails its cache too, so the cache is named only
    when no artifact is, but its reported cause is always carried. A download that is merely slow
    is never Failed, so a large model is never failed for its size. ``watch`` is updated with what
    this poll saw.
    """
    failed = _failed_resources(profile_cache, artifacts)
    watch.failed_since = {key: watch.failed_since.get(key, now) for key in failed}
    due = {
        key: int((now - since).total_seconds() // 60)
        for key, since in watch.failed_since.items()
        if (now - since).total_seconds() >= _FAILED_SECONDS
    }
    reported = sorted(k for k in due if k.startswith("artifact/")) or sorted(due)
    cause = f" (cache reports {_failed_cause(profile_cache)})" if any(k.startswith("cache/") for k in failed) else ""
    return [f"{failed[key]} has been Failed for {due[key]} min{cause}" for key in reported]


def _forget_download_watch(key: tuple[str, str]) -> None:
    """A poll that cannot see the cache cannot tell whether a failure cleared, so timing restarts."""
    _download_watches.pop(key, None)


# An AIM serving adapters needs its base model's artifact to carry an adapter disk. When the
# artifact was first downloaded for a deployment without adapters it has none, and the engine then
# keeps the AIM Starting without ever creating its server, while a healthy one moves on to staging
# its adapters within seconds. The state is judged only once the model cache is ready, so a model
# still downloading is never failed for it, and it must hold this long.
_ADAPTER_DISK_SECONDS = 120
_adapter_disk_missing_since: dict[tuple[str, str], datetime] = {}


def _condition(service: dict, condition_type: str) -> dict:
    for condition in (service.get("status") or {}).get("conditions") or []:
        if isinstance(condition, dict) and condition.get("type") == condition_type:
            return condition
    return {}


def adapter_disk_blocker(service: dict, missing_since: datetime | None, now: datetime) -> tuple[str, datetime | None]:
    """Why the AIM's adapters can never be served, or "", and when the state was first seen.

    Returns the blocker and the start time to remember for the next poll (None once the state is gone).
    """
    adapters = _condition(service, "AdaptersReady")
    blocked = (
        _settled(service)
        and adapters.get("status") == "False"
        and adapters.get("reason") == "ParentLacksAdapterDisk"
        and _condition(service, "ProfileCacheReady").get("status") == "True"
    )
    if not blocked:
        return "", None
    since = missing_since or now
    if (now - since).total_seconds() < _ADAPTER_DISK_SECONDS:
        return "", since
    minutes = int((now - since).total_seconds() // 60)
    return (
        f"its model cache is ready but the base model artifact has had no adapter disk for {minutes} min "
        f"(ParentLacksAdapterDisk), so its adapters can never be served",
        since,
    )


@keyword("AIM Model Download Should Not Be Stuck")
def aim_model_download_should_not_be_stuck(name: str, namespace: str) -> None:
    """Fail when the AIM's model can never be downloaded, or its adapters never served; see
    ``model_download_blockers`` and ``adapter_disk_blocker``.

    Without this a failed download leaves the AIM Starting, and the wait runs out its whole
    deploy timeout (up to 90 minutes in the catalog) before reporting a bare timeout. Best-effort
    like the terminal-state check: anything unreadable skips the check, it never invents a failure.
    """
    key = (namespace, name)
    now = time.monotonic()
    previous = _last_download_check.get(key)
    if previous is not None and now - previous < _DOWNLOAD_CHECK_INTERVAL_SECONDS:
        return
    _last_download_check[key] = now
    if previous is not None and now - previous > _MAX_UNWATCHED_SECONDS:
        _forget_download_watch(key)
        _adapter_disk_missing_since.pop(key, None)
    service = _try_kubectl_json(
        ["get", "aimservices.aim.eai.amd.com", name, "-n", namespace, "-o", "json"], f"read AIMService {name}"
    )
    if service is None:
        _forget_download_watch(key)
        _adapter_disk_missing_since.pop(key, None)
        return
    adapter_blocker, since = adapter_disk_blocker(service, _adapter_disk_missing_since.get(key), datetime.now(UTC))
    if since is None:
        _adapter_disk_missing_since.pop(key, None)
    else:
        _adapter_disk_missing_since[key] = since
    if adapter_blocker:
        raise AssertionError(
            f"AIM {name} cannot start: {adapter_blocker}. Failing fast instead of waiting for Running."
        )
    caches = _try_kubectl_json(
        ["get", "aimprofilecaches.aim.eai.amd.com", "-n", namespace, "-o", "json"],
        f"list AIMProfileCaches in namespace {namespace}",
    )
    if caches is None:
        logger.debug(f"Model download check skipped for AIM {name}: cannot list AIMProfileCaches in {namespace}")
        _forget_download_watch(key)
        return
    cache = select_profile_cache(service, caches.get("items", []))
    if cache is None:
        _forget_download_watch(key)
        return
    artifacts = _try_kubectl_json(
        ["get", "aimartifacts.aim.eai.amd.com", "-n", namespace, "-o", "json"],
        f"list AIMArtifacts in namespace {namespace}",
    )
    if artifacts is None:
        _forget_download_watch(key)
        return
    blockers = model_download_blockers(
        _download_watches.setdefault(key, DownloadWatch()), cache, artifacts.get("items", []), datetime.now(UTC)
    )
    if blockers:
        raise AssertionError(
            f"AIM {name} model download cannot complete: {'; '.join(blockers)}. "
            "Failing fast instead of waiting for Running."
        )


def _predictor_pod(service_name: str, namespace: str) -> dict:
    """Return the JSON of the most recently created Running predictor pod for ``service_name``.

    Mirrors ``Get AIM predictor deployments`` (``aiwb_aims.resource``): the predictor
    Deployment is the one aim-engine labels with the service name, and its pods are
    prefixed with the Deployment name.
    """
    deployments_raw = _run_kubectl(
        [
            "get",
            "deployments",
            "-n",
            namespace,
            "-l",
            f"{_SERVICE_LABEL}={service_name},component=predictor",
            "-o",
            "json",
        ],
        f"list predictor deployments for {service_name} in namespace {namespace}",
    )
    predictor_names = [d["metadata"]["name"] for d in json.loads(deployments_raw).get("items", [])]
    if not predictor_names:
        raise AssertionError(f"No predictor Deployment for AIM {service_name} found in namespace {namespace}")

    # A rollout can leave more than one predictor Deployment (old + new) around,
    # each with Running pods at the same time. Scope the query to Running pods and,
    # among those belonging to any matching predictor Deployment, return the most
    # recently created one so assertions track the latest rollout rather than an
    # arbitrary stale revision. creationTimestamp is RFC3339 and therefore sorts
    # correctly lexicographically.
    pods_raw = _run_kubectl(
        ["get", "pods", "-n", namespace, "--field-selector=status.phase=Running", "-o", "json"],
        f"list Running pods in namespace {namespace}",
    )
    pods = json.loads(pods_raw).get("items", [])
    matching = [
        pod
        for pod in pods
        if any(pod["metadata"]["name"].startswith(f"{deployment_name}-") for deployment_name in predictor_names)
    ]
    if not matching:
        raise AssertionError(f"No Running pod for any predictor Deployment {predictor_names} in namespace {namespace}")
    return max(matching, key=lambda pod: pod["metadata"].get("creationTimestamp", ""))


def _inference_containers(pod: dict) -> list[dict]:
    containers = pod.get("spec", {}).get("containers", [])
    inference = [c for c in containers if c.get("name") not in _NON_INFERENCE_CONTAINERS]
    # Fall back to every container rather than raising: a cluster may name the
    # inference container something this list does not anticipate, and an
    # over-eager skip would hide a real value that did reach the pod.
    return inference or containers


def _gpu_limit(container: dict) -> int:
    limits = container.get("resources", {}).get("limits", {})
    for resource_name, value in limits.items():
        if "gpu" in resource_name.lower():
            return int(value)
    return 0


def _env_map(container: dict) -> dict[str, str]:
    env_map: dict[str, str] = {}
    for entry in container.get("env", []):
        name = entry.get("name")
        if name is not None and "value" in entry:
            env_map[name] = entry["value"]
    return env_map


def _arg_tokens(container: dict) -> list[str]:
    return [str(token) for token in (container.get("command", []) + container.get("args", []))]


def _volume_by_name(pod: dict, name: str) -> dict | None:
    return next((volume for volume in pod.get("spec", {}).get("volumes", []) if volume.get("name") == name), None)


def _mounted_profile_config_map(pod: dict, container: dict) -> tuple[str, str] | None:
    """Return the ConfigMap and key selected by AIM_PROFILE_ID."""
    profile_id = _env_map(container).get("AIM_PROFILE_ID")
    if not profile_id:
        return None

    profile_filename = f"{profile_id.rsplit('/', 1)[-1]}.yaml"
    for mount in container.get("volumeMounts", []):
        if "/profiles/" not in mount.get("mountPath", ""):
            continue
        volume = _volume_by_name(pod, mount.get("name", ""))
        config_map_name = (volume or {}).get("configMap", {}).get("name")
        if config_map_name:
            return config_map_name, profile_filename
    return None


def _profile_runtime_config(pod: dict, container: dict, namespace: str) -> dict:
    mounted_profile = _mounted_profile_config_map(pod, container)
    if mounted_profile is None:
        return {"env": {}, "args": {}}

    config_map_name, profile_filename = mounted_profile
    config_map_raw = _run_kubectl(
        ["get", "configmap", config_map_name, "-n", namespace, "-o", "json"],
        f"read runtime profile ConfigMap {config_map_name} in namespace {namespace}",
    )
    config_map = json.loads(config_map_raw)
    data = config_map.get("data", {})
    profile_yaml = data.get(profile_filename)
    if profile_yaml is None:
        raise AssertionError(
            f"Runtime profile '{profile_filename}' selected by pod {pod['metadata']['name']} "
            f"is absent from ConfigMap {config_map_name}; keys: {sorted(data)}"
        )

    try:
        profile = yaml.safe_load(profile_yaml) or {}
    except yaml.YAMLError as error:
        raise AssertionError(
            f"Runtime profile '{profile_filename}' in ConfigMap {config_map_name} is not valid YAML: {error}"
        ) from error
    if not isinstance(profile, dict):
        raise AssertionError(
            f"Runtime profile '{profile_filename}' in ConfigMap {config_map_name} must contain a YAML mapping"
        )
    engine_env = profile.get("env_vars") or {}
    engine_args = profile.get("engine_args") or {}
    if not isinstance(engine_env, dict) or not isinstance(engine_args, dict):
        raise AssertionError(
            f"Runtime profile '{profile_filename}' in ConfigMap {config_map_name} "
            "must contain map-shaped env_vars and engine_args"
        )
    return {"env": engine_env, "args": engine_args}


def _engine_runtime_config(pod: dict, container: dict, namespace: str) -> dict:
    """Return effective engine settings for direct and AIM-runtime images."""
    container_env = _env_map(container)
    container_args = _arg_tokens(container)
    profile = _profile_runtime_config(pod, container, namespace)
    return {
        "env": {**container_env, **profile["env"]},
        "args": profile["args"],
        "argTokens": container_args,
    }


@keyword("Get Inference Pod Runtime Config")
def get_inference_pod_runtime_config(service_name: str, namespace: str) -> dict:
    """Return the effective runtime config of the inference container.

    Shape::

        {
            "podName": str,
            "containerName": str,
            "image": str,
            "acceleratorCount": int,        # from resources.limits *gpu*
            "nodeSelector": dict,
            "env": {name: value, ...},          # effective engine + container env
            "engineArgs": {name: value, ...},   # mounted AIM profile engine_args
            "argTokens": [token, ...],          # direct-engine command + args
        }

    Picks the inference container with a GPU limit when one is present,
    otherwise the first non-sidecar container.
    """
    pod = _predictor_pod(service_name, namespace)
    containers = _inference_containers(pod)
    primary = next((c for c in containers if _gpu_limit(c) > 0), containers[0])
    engine_runtime = _engine_runtime_config(pod, primary, namespace)
    return {
        "podName": pod["metadata"]["name"],
        "containerName": primary.get("name", ""),
        "image": primary.get("image", ""),
        "acceleratorCount": _gpu_limit(primary),
        "nodeSelector": pod.get("spec", {}).get("nodeSelector", {}),
        "env": engine_runtime["env"],
        "engineArgs": engine_runtime["args"],
        "argTokens": engine_runtime["argTokens"],
    }


@keyword("Inference Pod Should Use Image")
def inference_pod_should_use_image(service_name: str, namespace: str, expected_image: str) -> None:
    """Assert at least one inference container runs ``expected_image``.

    Substring match: aim-engine may resolve a family/tag to a fully qualified
    reference (registry host, digest), so the chosen image is expected to
    *contain* the value the user supplied rather than equal it byte-for-byte.
    """
    pod = _predictor_pod(service_name, namespace)
    images = [c.get("image", "") for c in _inference_containers(pod)]
    if not any(expected_image in image for image in images):
        raise AssertionError(
            f"No inference container uses image containing '{expected_image}'. "
            f"Container images on pod {pod['metadata']['name']}: {images}"
        )


@keyword("Inference Pod Should Use Image Pull Secrets")
def inference_pod_should_use_image_pull_secrets(service_name: str, namespace: str, *expected_secrets: str) -> None:
    """Assert the inference pod pulls its images with every one of ``expected_secrets``.

    Containment rather than equality: the cluster may add its own registry
    credentials to the pod alongside the ones the user selected.
    """
    if not expected_secrets:
        raise ValueError("At least one expected image pull secret is required")
    pod = _predictor_pod(service_name, namespace)
    # The pod spec allows a null list and entries without a name; neither names a secret.
    actual = {s["name"] for s in pod["spec"].get("imagePullSecrets") or [] if s.get("name")}
    missing = sorted(set(expected_secrets) - actual)
    if missing:
        raise AssertionError(
            f"Inference pod {pod['metadata']['name']} is missing image pull secrets {missing}; it uses {sorted(actual)}"
        )


@keyword("Inference Pod Should Request Accelerator Count")
def inference_pod_should_request_accelerator_count(service_name: str, namespace: str, expected_count: int) -> None:
    """Assert the inference container requests ``expected_count`` accelerators."""
    expected = int(expected_count)
    pod = _predictor_pod(service_name, namespace)
    counts = [_gpu_limit(c) for c in _inference_containers(pod)]
    if expected not in counts:
        raise AssertionError(
            f"No inference container requests {expected} accelerators "
            f"(found GPU limits {counts} on pod {pod['metadata']['name']})"
        )


@keyword("Inference Pod Should Request Resources")
def inference_pod_should_request_resources(service_name: str, namespace: str, cpu: str, memory: str) -> None:
    """Assert the inference container requests exactly this CPU and memory."""
    pod = _predictor_pod(service_name, namespace)
    requested = [
        {key: c.get("resources", {}).get("requests", {}).get(key) for key in ("cpu", "memory")}
        for c in _inference_containers(pod)
    ]
    if {"cpu": cpu, "memory": memory} not in requested:
        raise AssertionError(
            f"No inference container requests cpu={cpu} memory={memory} (found {requested} on pod {pod['metadata']['name']})"
        )


@keyword("Inference Pod Should Request No Accelerators")
def inference_pod_should_request_no_accelerators(service_name: str, namespace: str) -> None:
    """Assert *no* inference container requests a GPU (CPU/EPYC serving).

    Requires every candidate inference container to have a zero GPU limit, so a
    GPU-pinned model server alongside a no-GPU sidecar cannot pass — unlike checking
    that a zero merely appears among the per-container counts.
    """
    pod = _predictor_pod(service_name, namespace)
    spec = pod.get("spec", {})
    containers = [*spec.get("containers", []), *spec.get("initContainers", [])]
    if not containers:
        raise AssertionError(f"Inference pod {pod['metadata']['name']} has no regular or init containers")
    counts = [_gpu_limit(c) for c in containers]
    if any(count > 0 for count in counts):
        raise AssertionError(
            f"Inference pod {pod['metadata']['name']} has a GPU-requesting container "
            f"(GPU limits {counts}); expected all zero for CPU/EPYC serving"
        )


def _is_positive_label_value(value: object) -> bool:
    return str(value).strip().lower() not in {"", "0", "false", "no", "off"}


def _label_or_selector_matches_product(key: object, value: object, expected_product: str) -> bool:
    """Match positive labels/selectors without treating generic CPU keys as placement proof."""
    key_text = str(key)
    value_text = str(value)
    positive = _is_positive_label_value(value)
    # aim-accelerator.CPU is written on every node, including GPU nodes. Its key
    # is therefore never evidence of CPU placement; a literal selector value
    # such as accelerator=CPU remains meaningful.
    key_match = expected_product.upper() != "CPU" and expected_product in key_text and positive
    value_match = expected_product in value_text and positive
    return key_match or value_match


def _node_has_gpu_accelerator(labels: dict) -> bool:
    return any("aim-accelerator.GPU" in str(key) and _is_positive_label_value(value) for key, value in labels.items())


@keyword("Inference Pod Should Be Scheduled On Accelerator")
def inference_pod_should_be_scheduled_on_accelerator(service_name: str, namespace: str, expected_product: str) -> None:
    """Assert the pod is positively constrained to ``expected_product`` accelerators."""
    pod = _predictor_pod(service_name, namespace)
    spec = pod.get("spec", {})

    node_selector = spec.get("nodeSelector", {})
    product_matches = any(
        _label_or_selector_matches_product(key, value, expected_product) for key, value in node_selector.items()
    )

    affinity = spec.get("affinity", {}).get("nodeAffinity", {})
    required = affinity.get("requiredDuringSchedulingIgnoredDuringExecution", {})
    for term in required.get("nodeSelectorTerms", []):
        for expr in term.get("matchExpressions", []):
            operator = expr.get("operator")
            if operator == "Exists":
                key = str(expr.get("key", ""))
                product_matches |= expected_product.upper() != "CPU" and expected_product in key
            elif operator == "In":
                product_matches |= any(expected_product in str(v) for v in expr.get("values", []))

    node_name = spec.get("nodeName")
    if node_name:
        node_raw = _run_kubectl(["get", "node", node_name, "-o", "json"], f"read node {node_name}")
        node_labels = json.loads(node_raw).get("metadata", {}).get("labels", {})
        expects_cpu = expected_product.upper() == "CPU" or expected_product.upper().startswith("EPYC_")
        if expects_cpu and _node_has_gpu_accelerator(node_labels):
            raise AssertionError(
                f"Inference pod {pod['metadata']['name']} is scheduled on GPU node {node_name}; "
                f"expected CPU/EPYC-only placement"
            )
        product_matches |= any(
            _label_or_selector_matches_product(key, value, expected_product) for key, value in node_labels.items()
        )

    if product_matches:
        return

    raise AssertionError(
        f"Inference pod {pod['metadata']['name']} is not constrained to accelerator product "
        f"'{expected_product}' via nodeSelector, node affinity, or scheduled-node labels"
    )


@keyword("Inference Pod Should Use Engine Env")
def inference_pod_should_use_engine_env(service_name: str, namespace: str, name: str, expected_value: str) -> None:
    """Assert the effective inference runtime env includes the expected value."""
    config = get_inference_pod_runtime_config(service_name, namespace)
    actual = config["env"].get(name)
    if actual is None:
        raise AssertionError(
            f"Env var '{name}' not present in effective runtime config for inference container "
            f"{config['containerName']} (pod {config['podName']}); env keys: {sorted(config['env'])}"
        )
    if str(actual) != expected_value:
        raise AssertionError(
            f"Env var '{name}' is '{actual}', expected '{expected_value}' in effective runtime config "
            f"for inference container {config['containerName']} (pod {config['podName']})"
        )


@keyword("Inference Pod Should Carry Engine Arg")
def inference_pod_should_carry_engine_arg(service_name: str, namespace: str, expected_value: str) -> None:
    """Assert ``expected_value`` appears in the effective engine arguments.

    AIM-runtime images load ``engineArgs`` from the mounted runtime profile;
    direct engines receive them in the container command/args. Check both
    supported contracts so the assertion follows the selected runtime.
    """
    config = get_inference_pod_runtime_config(service_name, namespace)
    profile_args = json.dumps(config["engineArgs"], sort_keys=True)
    tokens = config["argTokens"]
    if expected_value not in profile_args and not any(expected_value in token for token in tokens):
        raise AssertionError(
            f"Engine arg containing '{expected_value}' not found in effective runtime config for "
            f"inference container {config['containerName']} (pod {config['podName']}); "
            f"profile args: {config['engineArgs']}; command/args: {tokens}"
        )
