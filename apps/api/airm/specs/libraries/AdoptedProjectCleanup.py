# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Tracking-list logic for the run-root ``Clean Up Adopted Projects`` teardown.

A pure function so "an id stays tracked until its deletion is confirmed" is unit-testable
without a cluster.

The non-obvious constraint is on the CALLER: ``deleted_ids`` must come from the confirmed ids that
``Confirm Project Deletions Within Budget`` returns, never from Robot statements around a wait.
Robot's teardown continue-on-failure is on at every keyword-call depth and executes statements
after a failing call, so such a statement would record ids whose deletion never succeeded.
"""

from collections.abc import Callable
from typing import Any

from robot.api.deco import keyword
from robot.libraries.BuiltIn import BuiltIn


@keyword
def ids_pending_confirmed_deletion(adopted_ids: list, deleted_ids: list) -> list:
    """Returns the ids from ``adopted_ids`` that are NOT in ``deleted_ids``, in original order."""
    deleted = set(deleted_ids)
    return [pid for pid in adopted_ids if pid not in deleted]


@keyword
def record_project_pending_deletion(project_id: str) -> None:
    """Records a project whose deletion was attempted and not confirmed, once, in a run-wide list."""
    builtin = BuiltIn()
    pending = builtin.get_variable_value("${PROJECTS_PENDING_DELETION}", None)
    if pending is None:
        pending = []
        builtin.set_global_variable("${PROJECTS_PENDING_DELETION}", pending)
    if project_id not in pending:
        pending.append(project_id)


@keyword
def record_accepted_deletion_of_adopted_project(project_id: str, status_code: Any) -> None:
    """Records an accepted deletion of a shared project as pending, so a run that keeps its shared
    projects still confirms its cleanup: a deleted project is no longer a fixture to keep."""
    adopted = BuiltIn().get_variable_value("${ADOPTED_PROJECT_IDS}", None) or []
    if int(status_code) < 300 and project_id in adopted:
        record_project_pending_deletion(project_id)


@keyword
def ids_a_kept_run_still_deletes(adopted_ids: list) -> list:
    """The adopted ids a run that keeps its shared projects must still delete: those recorded by
    ``Track Project Pending Deletion``, whose deletion was attempted and never confirmed. Keeping
    is for fixtures meant for reuse, never for a project already being removed."""
    pending = BuiltIn().get_variable_value("${PROJECTS_PENDING_DELETION}", []) or []
    return [pid for pid in adopted_ids if pid in pending]


@keyword
def ids_the_teardown_deletes(adopted_ids: list, keep_projects: Any, donor_name: str) -> list | None:
    """The adopted ids the run-root teardown deletes. A run that keeps its projects deletes only those
    already being removed, and None when that is none: then it must not restore a donor either. One
    that borrowed a donor anyway deletes them all, so the donor's quota can be given back."""
    if not keep_projects_setting(keep_projects) or donor_name:
        return list(adopted_ids)
    pending = ids_a_kept_run_still_deletes(adopted_ids)
    BuiltIn().log(
        f"Keeping the shared projects other than {pending} for the next run; the quota they hold stays allocated",
        "INFO",
    )
    return pending or None


@keyword
def refuse_a_donor_when_projects_are_kept(keep_projects: Any, donor_name: str) -> None:
    """Kept projects would hold a donor's lent quota for good, so a run that keeps them may not borrow one."""
    if keep_projects_setting(keep_projects) and donor_name:
        raise AssertionError(
            "Keeping projects and borrowing a donor's quota cannot be combined: the donor's quota would never be restored"
        )


@keyword
def adopted_cleanup_outcome(
    adopted_ids: list, api_pending_ids: list, settle_error: str = "", causes: list | None = None
) -> dict:
    """Decide what the run-root adopted cleanup tracks, restores and reports.

    ``api_pending_ids`` are the ids whose API deletion was not confirmed, and ``causes`` says why for each.
    A settlement failure keeps every adopted id tracked for a retry by name, and fails loudly, but must not
    keep the donor quota lowered once every API deletion is confirmed: that quota is already released.

    Each failure is reported separately, in the same words every project cleanup uses, so a reader of the
    run can tell a deletion the API accepted but had not finished in time from any other cleanup failure.
    """
    still_adopted = list(adopted_ids) if settle_error else list(api_pending_ids)
    failures = []
    if api_pending_ids:
        # The words ProjectDeletion.unconfirmed_deletion_failure uses, which the run reconciler recognises.
        failures.append(
            f"Project deletion was not confirmed for: {list(api_pending_ids)}. Causes: {'; '.join(causes or [])}"
        )
    if settle_error:
        failures.append(str(settle_error))
    return {
        "still_adopted": still_adopted,
        "restore_donor": not api_pending_ids,
        "record_evidence": bool(api_pending_ids),
        "failures": failures,
    }


_ZERO_QUOTA = {"cpuMilliCores": 0, "memoryBytes": 0, "ephemeralStorageBytes": 0, "gpuCount": 0}


def release_project_quotas(
    project_ids: list,
    get_project: Callable[[str], Any],
    update_project: Callable[[str, dict], Any],
    warn: Callable[[str], Any] = lambda message: None,
) -> list:
    """Sets each project's quota to zero, returning the ids that could not be released.

    Best-effort by design: a project that is gone or refuses the update must not fail the suite
    teardown that calls this, so failures are reported through ``warn`` and returned instead.
    """
    failed = []
    for project_id in project_ids:
        try:
            response = get_project(project_id)
            if response.status_code == 404:
                continue
            if response.status_code != 200:
                raise RuntimeError(f"GET returned {response.status_code}")
            project = response.json()
            payload = {"description": project["description"], "quota": dict(_ZERO_QUOTA)}
            if "gpuPreemption" in project:
                payload["gpuPreemption"] = project["gpuPreemption"]
            update_project(project_id, payload)
        except Exception as error:  # noqa: BLE001 - teardown must survive any per-project failure
            warn(f"Could not release quota of shared project {project_id}: {error}")
            failed.append(project_id)
    return failed


@keyword
def release_quota_of_projects(project_ids: list) -> list:
    """Robot entry point: zeroes the quota of the given projects via the AIRM API keywords."""
    builtin = BuiltIn()
    return release_project_quotas(
        project_ids,
        lambda pid: builtin.run_keyword("Get project", pid, "expected_status=any"),
        lambda pid, data: builtin.run_keyword("Update project", pid, data, "expected_status=200"),
        lambda message: builtin.log(message, "WARN"),
    )


@keyword
def keep_projects_setting(value: Any) -> bool:
    """Reads ``KEEP_ADOPTED_PROJECTS`` as given on the command line, where it arrives as text.

    Read rather than evaluated as an expression, where a lowercase "false" would stop the run and
    "0" would quietly mean something else. Anything that is not a recognised spelling fails.
    """
    text = str(value).strip().lower()
    if text in ("true", "yes", "on", "1"):
        return True
    if text in ("false", "no", "off", "0", ""):
        return False
    raise ValueError(f'KEEP_ADOPTED_PROJECTS must be true or false, not "{value}"')
