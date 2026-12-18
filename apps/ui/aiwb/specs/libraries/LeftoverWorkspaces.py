# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Robot Framework library that picks the workspaces a previous run left behind."""

import importlib.util
import sys
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

_kca_path = Path(__file__).resolve().parents[5] / "testing" / "libraries" / "KubeconfigAuth.py"
_spec = importlib.util.spec_from_file_location("KubeconfigAuth", _kca_path)
if _spec is None or _spec.loader is None:
    raise ImportError(f"Failed to create module spec from {_kca_path}")
_module = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("KubeconfigAuth", _module)
_spec.loader.exec_module(_module)

ACTIVE_STATUSES = frozenset({"Pending", "Starting", "Running", "Failed", "Unknown"})
_RUN_STARTED_AT = datetime.now(timezone.utc)
PAGE_SIZE = 100
MAX_PAGES = 50


class LeftoverWorkspaces:
    ROBOT_LIBRARY_SCOPE = "GLOBAL"

    def current_user_identity(self) -> str:
        """The identity workspaces record as their creator, read from the test user's token.

        Raises when it cannot be resolved, so a cleanup never silently does nothing or
        widens to other users' workspaces.
        """
        auth = _module.KubeconfigAuth()
        return auth.get_jwt_email_from_token(auth.get_authorization_token())

    def leftover_workspace_ids(self, namespace: str, owner: str, allowed: bool = False) -> list[str]:
        """Ids of the owner's active workspaces created before this run, or an error when unsure.

        Nothing proves a same-user workspace is abandoned rather than another live session's,
        so it is only deleted when the operator states they own the cluster for this run
        (``--variable ALLOW_LEFTOVER_WORKSPACE_CLEANUP:true``). Otherwise this refuses and names
        the workspaces instead of deleting any.
        """
        return leftovers_or_refusal(self._list_workspaces(namespace), owner, namespace, allowed, _RUN_STARTED_AT)

    def assert_no_foreign_workspace_of_chart_exists(self, namespace: str, owner: str, chart_name: str) -> None:
        """Fails naming other users' active workspaces of the given chart, which are never deleted.

        A namespace-scoped workspace (MLflow) is limited to one per namespace regardless of
        owner, so another user's active workspace of the same chart makes the deploy fail
        with 409. Workspaces of other charts do not conflict.
        """
        from robot.libraries.BuiltIn import BuiltIn  # noqa: PLC0415

        builtin = BuiltIn()
        refuse_on_foreign_workspaces(
            self._list_workspaces(namespace),
            owner,
            namespace,
            chart_name,
            lambda chart_id: builtin.run_keyword("Chart name for ID", chart_id),
        )

    def _list_workspaces(self, namespace: str) -> list[dict]:
        from robot.libraries.BuiltIn import BuiltIn  # noqa: PLC0415

        builtin = BuiltIn()
        return collect_paged_workloads(
            lambda page: builtin.run_keyword(
                "Get AIWB workloads",
                namespace,
                "workload_type=WORKSPACE",
                f"page={page}",
                f"page_size={PAGE_SIZE}",
                "expected_status=200",
            ).json()
        )


def collect_paged_workloads(fetch_page: Callable[[int], dict]) -> list[dict]:
    """Collect every listed workload up to ``pagination.total``, failing if the listing is incomplete.

    A partial list would let an older active workspace go unnoticed and the deploy still hit
    the conflict this cleanup exists to prevent, so a cap or early empty page is an error.
    """
    workloads: list[dict] = []
    total = 0
    for page in range(1, MAX_PAGES + 1):
        body = fetch_page(page)
        pagination = body.get("pagination") or {}
        if "total" not in pagination:
            raise AssertionError("Workspace listing reported no pagination total, so completeness cannot be verified")
        total = int(pagination["total"])
        batch = body.get("data") or []
        workloads.extend(batch)
        if len(workloads) >= total:
            return workloads
        if not batch:
            break
    raise AssertionError(
        f"Workspace listing ended after {len(workloads)} of {total} records reported by its pagination"
    )


def leftovers_or_refusal(
    workloads: list[dict], owner: str, namespace: str, allowed: bool, run_started_at: datetime
) -> list[str]:
    leftovers = select_leftovers(workloads, owner, run_started_at)
    if leftovers and not allowed:
        raise AssertionError(
            f"Active workspaces of {owner} exist in {namespace} ({', '.join(leftovers)}). "
            "They may belong to another live session, so they are not deleted. Remove them if "
            "abandoned, or rerun with --variable ALLOW_LEFTOVER_WORKSPACE_CLEANUP:true when this "
            "run owns the cluster."
        )
    return leftovers


# "Starting" is redundant for workspace workloads today (the backend conflict check omits it); kept so
# the refusal stays safe if workspaces ever report it.
def refuse_on_foreign_workspaces(
    workloads: list[dict], owner: str, namespace: str, chart_name: str, chart_name_of: Callable[[str], str]
) -> None:
    names: dict[str, str] = {}

    def name_of(chart_id: str) -> str:
        if chart_id not in names:
            names[chart_id] = chart_name_of(chart_id)
        return names[chart_id]

    foreign = [
        w["id"]
        for w in workloads
        if w.get("createdBy") != owner
        and w.get("status") in ACTIVE_STATUSES
        and w.get("chartId")
        and name_of(w["chartId"]) == chart_name
    ]
    if foreign:
        raise AssertionError(
            f"Active {chart_name} workspaces of other users exist in {namespace} ({', '.join(foreign)}). "
            "A namespace-scoped workspace allows one per namespace regardless of owner, so this "
            "deploy would fail with 409. They are not deleted; remove them or use another project."
        )


def select_leftovers(workloads: list[dict], owner: str, run_started_at: datetime) -> list[str]:
    return [
        w["id"]
        for w in workloads
        if w.get("createdBy") == owner
        and w.get("status") in ACTIVE_STATUSES
        and _created_before(w.get("createdAt"), run_started_at)
    ]


def _created_before(created_at: str | None, moment: datetime) -> bool:
    if not created_at:
        return False
    return datetime.fromisoformat(created_at.replace("Z", "+00:00")) < moment
