# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

import asyncio
import time
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin, urlparse

import yaml
from kubernetes.client import ApiException, V1DeploymentStatus, V1JobStatus
from loguru import logger

from api_common.exceptions import InconsistentStateException

from ..cluster.constants import AMD_GPU_DEVICE_ID_LABEL, AMD_GPU_DEVICE_ID_LABEL_BETA
from ..config import BLUEPRINTS_EXPERIMENTAL_ENABLED, CLUSTER_HOST, SUBMITTER_ANNOTATION
from ..dispatch.kube_client import KubernetesClient, get_dynamic_client
from ..dispatch.utils import sanitize_label_value
from .constants import (
    ALLOWED_WORKLOAD_KINDS,
    CHART_ID_LABEL,
    DATASET_ID_LABEL,
    DEPLOYMENT_COND_AVAILABLE,
    DEPLOYMENT_COND_PROGRESSING,
    DEPLOYMENT_COND_REPLICA_FAILURE,
    DEPLOYMENT_REASON_DEADLINE_EXCEEDED,
    DEPLOYMENT_RESOURCE,
    DISPLAY_NAME_ANNOTATION,
    JOB_COND_COMPLETE,
    JOB_COND_FAILED,
    JOB_COND_FAILURE_TARGET,
    JOB_COND_SUSPENDED,
    JOB_RESOURCE,
    PUBLISHED_CHART_NAME_PREFIX,
    WORKLOAD_ID_LABEL,
    WORKLOAD_TYPE_LABEL,
)
from .enums import WorkloadStatus
from .models import Workload

if TYPE_CHECKING:
    # Imported under TYPE_CHECKING to avoid circular import with schemas.py at runtime.
    from .schemas import WorkloadResourceType

_HOST_NAMESPACE_FIELDS = ("hostNetwork", "hostPID", "hostIPC")


def get_resource_type(manifest: str) -> "WorkloadResourceType":
    """Extract the WorkloadResourceType from an AIWB workload manifest.

    AIWB chart-based workloads always contain either a Deployment or a Job as the
    primary resource — the Helm chart guarantees this.

    Raises:
        ValueError: If the manifest is empty, malformed, or lacks a Deployment/Job.
    """
    # Local import to avoid circular dependency with schemas.py at runtime.
    from .schemas import WorkloadResourceType  # noqa: PLC0415

    try:
        for doc in yaml.safe_load_all(manifest):
            if not doc or not isinstance(doc, dict):
                continue
            kind = doc.get("kind")
            if kind in {DEPLOYMENT_RESOURCE, JOB_RESOURCE}:
                return WorkloadResourceType(kind)
    except yaml.YAMLError as e:
        raise ValueError(f"Malformed manifest YAML: {e}") from e
    raise ValueError("Manifest has no Deployment or Job")


def pin_jobs_to_gpu_devices(manifest: str, device_ids: list[str]) -> str:
    """Restrict every Job in the manifest to nodes carrying one of the given AMD GPU device IDs.

    `device_ids` must be written as the nodes' labels write them. Nodes carry the device ID under
    either the current or the beta label, so a node matching either qualifies. A node affinity the
    chart already requires is kept: each of its terms must now also match a device ID.
    """
    gpu_terms = [
        {"matchExpressions": [{"key": label, "operator": "In", "values": device_ids}]}
        for label in (AMD_GPU_DEVICE_ID_LABEL, AMD_GPU_DEVICE_ID_LABEL_BETA)
    ]
    documents = list(yaml.safe_load_all(manifest))
    for doc in documents:
        if not isinstance(doc, dict) or doc.get("kind") != JOB_RESOURCE:
            continue
        pod_spec = doc.setdefault("spec", {}).setdefault("template", {}).setdefault("spec", {})
        affinity = pod_spec["affinity"] = pod_spec.get("affinity") or {}
        node_affinity = affinity["nodeAffinity"] = affinity.get("nodeAffinity") or {}
        required = node_affinity["requiredDuringSchedulingIgnoredDuringExecution"] = (
            node_affinity.get("requiredDuringSchedulingIgnoredDuringExecution") or {}
        )
        # Node selector terms are alternatives, so the GPU constraint is combined into each one.
        existing_terms = required.get("nodeSelectorTerms") or [{}]
        required["nodeSelectorTerms"] = [
            {**term, "matchExpressions": [*(term.get("matchExpressions") or []), *gpu_term["matchExpressions"]]}
            for term in existing_terms
            for gpu_term in gpu_terms
        ]
    return yaml.safe_dump_all(documents, sort_keys=False)


def derive_deployment_status(status: V1DeploymentStatus | None) -> WorkloadStatus:
    """Derive a WorkloadStatus from a V1DeploymentStatus.

    Checks conditions first (failure, available, deadline exceeded),
    then falls back to replica counts.
    """
    if status is None:
        return WorkloadStatus.PENDING

    conditions = {c.type: c for c in (status.conditions or [])}

    replica_failure = conditions.get(DEPLOYMENT_COND_REPLICA_FAILURE)
    if replica_failure and replica_failure.status == "True":
        return WorkloadStatus.FAILED

    available = conditions.get(DEPLOYMENT_COND_AVAILABLE)
    if available and available.status == "True":
        return WorkloadStatus.RUNNING

    progressing = conditions.get(DEPLOYMENT_COND_PROGRESSING)
    if progressing:
        if getattr(progressing, "reason", None) == DEPLOYMENT_REASON_DEADLINE_EXCEEDED:
            return WorkloadStatus.FAILED
        if progressing.status == "True":
            return WorkloadStatus.PENDING

    if status.ready_replicas and status.ready_replicas > 0:
        return WorkloadStatus.RUNNING

    return WorkloadStatus.PENDING


def derive_job_status(status: V1JobStatus | None) -> WorkloadStatus:
    """Derive a WorkloadStatus from a V1JobStatus.

    Checks conditions first (failed, complete, suspended),
    then falls back to pod counters (active, ready, succeeded, failed).
    Active pods that aren't ready are treated as Pending.
    """
    if status is None:
        return WorkloadStatus.PENDING

    conditions = {c.type: c.status for c in (status.conditions or [])}

    if conditions.get(JOB_COND_FAILED) == "True":
        return WorkloadStatus.FAILED
    if conditions.get(JOB_COND_FAILURE_TARGET) == "True":
        return WorkloadStatus.FAILED
    if conditions.get(JOB_COND_COMPLETE) == "True":
        return WorkloadStatus.COMPLETE
    if conditions.get(JOB_COND_SUSPENDED) == "True":
        return WorkloadStatus.PENDING

    if status.active and status.active > 0:
        if status.ready and status.ready > 0:
            return WorkloadStatus.RUNNING
        return WorkloadStatus.PENDING
    if status.succeeded and status.succeeded > 0:
        return WorkloadStatus.COMPLETE
    if status.failed and status.failed > 0:
        return WorkloadStatus.FAILED

    return WorkloadStatus.PENDING


def _host_access(node: Any) -> str | None:
    """Name the first host-level access requested anywhere under a resource's spec, if any.

    Walks the whole spec rather than a fixed pod-template path, so pods nested in CronJobs and
    Kaiwo wrappers are covered too.
    """
    if isinstance(node, list):
        return next((found for item in node if (found := _host_access(item))), None)
    if not isinstance(node, dict):
        return None
    for field in _HOST_NAMESPACE_FIELDS:
        if node.get(field) is True:
            return field
    if "hostPath" in node:
        return "a hostPath volume"
    security_context = node.get("securityContext")
    if isinstance(security_context, dict) and security_context.get("privileged") is True:
        return "a privileged container"
    return next((found for value in node.values() if (found := _host_access(value))), None)


def _kinds_a_workload_may_create() -> frozenset[tuple[str, str]]:
    """The workload allowlist, plus a claim on an install whose project role can create one.

    The create grant is rendered only when blueprints are enabled. Admitting a claim on every
    install lets the chart pass and then fail after earlier documents have been created.
    """
    if BLUEPRINTS_EXPERIMENTAL_ENABLED:
        return ALLOWED_WORKLOAD_KINDS | {("", "PersistentVolumeClaim")}
    return ALLOWED_WORKLOAD_KINDS


def _malformed_document(doc: dict[str, Any]) -> str | None:
    """Name the first field that is not the type a resource document has, if any."""
    if not isinstance(doc.get("apiVersion"), str):
        return "apiVersion must be a string"
    if not isinstance(doc.get("kind"), str):
        return "kind must be a string"
    metadata = doc.get("metadata")
    if metadata is not None and not isinstance(metadata, dict):
        return "metadata must be an object"
    if doc["kind"] != "RoleBinding":
        return None
    role_ref = doc.get("roleRef")
    if role_ref is not None and not isinstance(role_ref, dict):
        return "roleRef must be an object"
    subjects = doc.get("subjects")
    if subjects is None:
        return None
    if not isinstance(subjects, list):
        return "subjects must be a list"
    if any(not isinstance(subject, dict) for subject in subjects):
        return "each subject must be an object"
    return None


def _binding_violation(binding: dict[str, Any], namespace: str) -> str | None:
    """Explain why a chart's RoleBinding reaches beyond the workload's own ServiceAccounts, if it does.

    AIWB can bind any role whose permissions it holds in the project, including its own project
    ClusterRole, so a binding is limited to a namespaced Role and to ServiceAccounts in the project.
    """
    role_ref = binding.get("roleRef") or {}
    if role_ref.get("kind") != "Role":
        return f"references {role_ref.get('kind')} '{role_ref.get('name')}' instead of a Role"
    for subject in binding.get("subjects") or []:
        if subject.get("kind") != "ServiceAccount":
            return f"binds {subject.get('kind')} '{subject.get('name')}'"
        if subject.get("namespace") not in (None, "", namespace):
            return f"binds ServiceAccount '{subject.get('name')}' from namespace '{subject.get('namespace')}'"
    return None


def ensure_workload_manifest_allowed(documents: list[dict[str, Any]], namespace: str) -> None:
    """Refuse a rendered chart that could reach beyond its own workload, before anything is created."""
    allowed = _kinds_a_workload_may_create()
    for doc in documents:
        if reason := _malformed_document(doc):
            raise InconsistentStateException(
                message="Workload chart contains a document that is not a valid resource",
                detail=f"{reason}.",
            )
        kind = doc["kind"]
        name = (doc.get("metadata") or {}).get("name", "unknown")
        group = doc["apiVersion"].rpartition("/")[0]
        if (group, kind) not in allowed:
            raise InconsistentStateException(
                message="Workload chart contains a resource kind that is not allowed",
                detail=f"{kind} ({doc['apiVersion']}) is not allowed.",
            )
        if violation := _host_access(doc.get("spec")):
            raise InconsistentStateException(
                message="Workload chart requests host access that is not allowed",
                detail=f"{kind}/{name} uses {violation}.",
            )
        if kind == "RoleBinding" and (violation := _binding_violation(doc, namespace)):
            raise InconsistentStateException(
                message="Workload chart grants access that is not allowed",
                detail=f"RoleBinding/{name} {violation}.",
            )


async def apply_manifest(
    kube_client: KubernetesClient,
    manifest: str,
    workload: Workload,
    namespace: str,
    submitter: str,
    extra_labels: dict[str, str] | None = None,
    extra_annotations: dict[str, str] | None = None,
) -> None:
    """Apply Kubernetes manifest with workload metadata injection.

    This function:
    - Parses the YAML manifest
    - Refuses the whole manifest if any resource could reach beyond the workload
    - Injects namespace, workload labels, and submitter annotation into each resource
    - Applies resources using Kubernetes Python client (create or update)

    Args:
        kube_client: KubernetesClient instance for Kubernetes operations
        manifest: YAML manifest string to apply (can contain multiple documents)
        workload: The workload instance containing metadata to inject
        namespace: Kubernetes namespace
        submitter: User identifier (e.g. email) who submitted the workload
        extra_labels: Additional labels to inject into primary workload resources (Job/Deployment)
        extra_annotations: Additional annotations to inject into primary workload resources

    Raises:
        InconsistentStateException: If the manifest contains a resource a workload chart may not create
        RuntimeError: If applying manifest fails
    """
    dyn_client = await asyncio.to_thread(get_dynamic_client)
    documents = [
        doc
        for doc in yaml.safe_load_all(manifest)
        if doc and isinstance(doc, dict) and doc.get("apiVersion") and doc.get("kind")
    ]
    ensure_workload_manifest_allowed(documents, namespace)

    for doc in documents:
        kind = doc["kind"]

        # Ensure metadata exists
        if "metadata" not in doc:
            doc["metadata"] = {}

        # Inject namespace
        doc["metadata"]["namespace"] = namespace

        # Inject workload labels for tracking and auto-discovery
        if "labels" not in doc["metadata"]:
            doc["metadata"]["labels"] = {}

        labels = doc["metadata"]["labels"]

        # All resources get workload-id for tracking
        labels[WORKLOAD_ID_LABEL] = str(workload.id)

        # Only primary workload resources get full metadata for auto-discovery.
        if kind in {DEPLOYMENT_RESOURCE, JOB_RESOURCE}:
            labels[CHART_ID_LABEL] = str(workload.chart_id)
            labels[WORKLOAD_TYPE_LABEL] = sanitize_label_value(str(workload.type))
            if workload.dataset_id:
                labels[DATASET_ID_LABEL] = str(workload.dataset_id)
            if extra_labels:
                for key, value in extra_labels.items():
                    labels[key] = sanitize_label_value(value)

        # Inject submitter annotation
        if "annotations" not in doc["metadata"]:
            doc["metadata"]["annotations"] = {}
        doc["metadata"]["annotations"][SUBMITTER_ANNOTATION] = submitter
        if kind in {DEPLOYMENT_RESOURCE, JOB_RESOURCE}:
            doc["metadata"]["annotations"][DISPLAY_NAME_ANNOTATION] = workload.display_name
            if extra_annotations:
                doc["metadata"]["annotations"].update(extra_annotations)

        name = doc["metadata"].get("name", "unknown")
        logger.debug(f"Applying {kind}/{name} with workload-id {workload.id}")

        try:
            api_resource = dyn_client.resources.get(api_version=doc["apiVersion"], kind=kind)
            api_resource.create(body=doc, namespace=namespace)
            logger.debug(f"Created {kind}/{name}")
        except ApiException as e:
            if e.status == 409:
                # Resource already exists - log and continue (idempotent behavior)
                logger.debug(f"{kind}/{name} already exists, skipping")
            else:
                error_msg = f"Failed to create {kind}/{name}: {e.body if hasattr(e, 'body') else str(e)}"
                logger.error(error_msg)
                raise RuntimeError(error_msg) from e


def generate_workload_name(workload: Workload) -> str:
    """
    Generate a unique name for a managed workload.

    mw-{chart_name}-{timestamp}-{uuid_prefix} (max 53 chars)
    """
    uuid_prefix = str(workload.id)[:4]
    timestamp = str(int(time.time()))[:10]
    prefix = _short_chart_name(workload).replace(" ", "-").replace("_", "-")[:33]
    return f"wb-{prefix}-{timestamp}-{uuid_prefix}"[:53]


def generate_display_name(workload: Workload) -> str:
    """
    Generate a display name for a managed workload.

    Callers that know a human-readable handle (e.g. the FT flow uses the
    finetuning job name) should set ``workload.display_name`` explicitly
    before creation; this fallback only runs when no display name was
    provided.
    """
    uuid_prefix = str(workload.id)[:8]
    return f"{_short_chart_name(workload)}-{uuid_prefix}"  # caller must pass a DB-attached Workload so chart is loaded


def _short_chart_name(workload: Workload) -> str:
    return workload.chart.name.removeprefix(PUBLISHED_CHART_NAME_PREFIX)


def get_workload_internal_url(workload_name: str, namespace: str) -> str:
    """Get the full internal URL for a workload.

    Returns the complete URL with http:// protocol for accessing the workload internally.

    Args:
        workload_name: Name of the workload resource
        namespace: Kubernetes namespace

    Returns:
        Full internal URL with protocol (e.g., http://workload-name.namespace.svc.cluster.local)
    """
    return f"http://{workload_name}.{namespace}.svc.cluster.local"


def get_workload_host_from_HTTPRoute_manifest(
    *, manifest: str, cluster_host: str = CLUSTER_HOST, route_expected: bool = False
) -> str | None:
    """Extract the external URL from an HTTPRoute manifest, or None if undeterminable.

    The host is taken from the route's own ``spec.hostnames`` when present, so the
    advertised URL always matches the host the route is actually served on
    (workspaces land on ``workspaces.<domain>`` once pinned by ``apply_manifest``;
    anything on ``workloads.<domain>`` — e.g. inference — keeps that host). A pinned
    hostname only replaces the host portion of ``cluster_host``; its scheme and port
    are preserved so non-default ports (e.g. local ``http://localhost:8080``) survive.
    Routes that declare no hostnames fall back to ``cluster_host`` verbatim.
    """
    try:
        docs = list(yaml.safe_load_all(manifest))
    except yaml.YAMLError as e:
        logger.error(f"Failed to parse manifest YAML: {e}")
        return None

    found_route = False
    for doc in docs:
        if not doc or not isinstance(doc, dict):
            continue

        if doc.get("kind") != "HTTPRoute":
            continue
        found_route = True

        # Prefer the route's own pinned hostname; fall back to the configured host.
        # Swap only the host of cluster_host, keeping its scheme and port so a pinned
        # hostname stays reachable on non-default ports (e.g. local http://localhost:8080).
        hostnames = doc.get("spec", {}).get("hostnames") or []
        if hostnames:
            parsed = urlparse(cluster_host)
            scheme = parsed.scheme or "https"
            netloc = f"{hostnames[0]}:{parsed.port}" if parsed.port else hostnames[0]
            base_url = f"{scheme}://{netloc}"
        else:
            base_url = cluster_host
        if not base_url:
            logger.warning("No route hostname and cluster host is not set - external URL unavailable")
            return None

        for rule in doc.get("spec", {}).get("rules", []):
            for match in rule.get("matches", []):
                path = match.get("path", {})

                if path.get("type") == "PathPrefix":
                    path_value = path.get("value")
                    if path_value:
                        return urljoin(base_url, path_value)

    # Many workloads, and every workspace with routing off, have no HTTPRoute by design. Only the
    # caller knows when one was expected, so that a chart that stopped rendering it is still noticed.
    if found_route:
        logger.warning("Could not determine external URL from HTTPRoute manifest: no PathPrefix found")
    elif route_expected:
        logger.warning("Could not determine external URL: the manifest has no HTTPRoute")
    return None


def sanitize_user_id(email: str) -> str:
    """
    Sanitize user email to be used as Kubernetes resource name components.
    Replaces @, ., _, and + with dashes to ensure valid DNS-compatible names.
    """
    return email.lower().replace("@", "-").replace(".", "-").replace("_", "-").replace("+", "-")
