# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Bookkeeping over the deployments a suite recorded for its teardown."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from robot.api import logger
from robot.api.deco import keyword
from robot.libraries.BuiltIn import BuiltIn


@keyword("Deployments Outside Namespace")
def deployments_outside_namespace(records: list[dict], namespace: str) -> list[dict]:
    """Returns the recorded deployments that do not live in ``namespace``.

    A deleted project takes its group with it, so its deployments must leave the suite record: a
    repeated undeploy at suite teardown would be refused with 403 before the namespace is checked.
    """
    return [record for record in records if record["namespace"] != namespace]


def delete_project_and_forget_deployments(
    project_id: str | None,
    namespace: Callable[[], str],
    delete_project: Callable[[str], Any],
    wait_until_deleted: Callable[[str], Any],
    records: list[dict],
) -> list[dict]:
    """Deletes a scenario's own project and returns the suite record without its deployments.

    The records are kept until deletion is confirmed: they still let suite teardown undeploy what
    the project held if the delete or the wait fails. Never raises, so the scenario's own failure
    is what gets reported; a failed cleanup is logged and leaves the records untouched.
    """
    if project_id is None:
        return records
    try:
        project_namespace = namespace()
        delete_project(project_id)
        wait_until_deleted(project_id)
    except Exception as exc:  # noqa: BLE001 - teardown must not mask the test's own failure
        logger.warn(f"Project {project_id} cleanup failed: {exc}")
        return records
    return deployments_outside_namespace(records, project_namespace)


@keyword("Delete Project And Forget Its Deployments")
def delete_project_and_forget_deployments_keyword() -> None:
    """Teardown step: deletes this test's project and drops its deployments from the suite record."""
    builtin = BuiltIn()
    project_id = builtin.get_variable_value("${TEST_PROJECT_ID}", None)
    records = builtin.get_variable_value("${AIM_DEPLOYMENTS_CREATED_BY_SUITE}", None) or []
    remaining = delete_project_and_forget_deployments(
        project_id,
        lambda: builtin.run_keyword("Get Project Namespace"),
        lambda pid: builtin.run_keyword("Delete project", pid, "expected_status=any"),
        lambda pid: builtin.run_keyword("Wait Until Project Deleted", pid, "timeout=5 min"),
        records,
    )
    builtin.set_suite_variable("${AIM_DEPLOYMENTS_CREATED_BY_SUITE}", remaining)
