# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Tests for the suite deployment record kept for teardown."""

from SuiteDeployments import delete_project_and_forget_deployments, deployments_outside_namespace


def test_drops_only_the_deleted_projects_deployments():
    records = [{"id": "a", "namespace": "gone"}, {"id": "b", "namespace": "shared"}]
    assert deployments_outside_namespace(records, "gone") == [{"id": "b", "namespace": "shared"}]


def test_keeps_every_record_when_none_match():
    records = [{"id": "a", "namespace": "shared"}]
    assert deployments_outside_namespace(records, "other") == records


def test_empty_record_stays_empty():
    assert deployments_outside_namespace([], "any") == []


RECORDS = [{"id": "a", "namespace": "mine"}, {"id": "b", "namespace": "shared"}]


def _run(project_id="p", fail_at=None):
    calls = []

    def step(name):
        def run(*_args):
            calls.append(name)
            if fail_at == name:
                raise RuntimeError(f"{name} failed")
            return "mine"

        return run

    result = delete_project_and_forget_deployments(
        project_id, step("namespace"), step("delete"), step("wait"), list(RECORDS)
    )
    return result, calls


def test_no_project_leaves_the_records_and_deletes_nothing():
    result, calls = _run(project_id=None)
    assert result == RECORDS and calls == []


def test_confirmed_deletion_drops_that_projects_deployments():
    result, calls = _run()
    assert result == [{"id": "b", "namespace": "shared"}] and calls == ["namespace", "delete", "wait"]


def test_failed_delete_keeps_every_record_and_does_not_raise():
    result, _ = _run(fail_at="delete")
    assert result == RECORDS


def test_unconfirmed_deletion_keeps_every_record_and_does_not_raise():
    result, _ = _run(fail_at="wait")
    assert result == RECORDS


def test_unresolvable_namespace_keeps_records_and_deletes_nothing():
    result, calls = _run(fail_at="namespace")
    assert result == RECORDS and calls == ["namespace"]
