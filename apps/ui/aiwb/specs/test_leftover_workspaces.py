# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "libraries"))
import pytest  # noqa: E402
from LeftoverWorkspaces import (  # noqa: E402
    collect_paged_workloads,
    leftovers_or_refusal,
    refuse_on_foreign_workspaces,
    select_leftovers,
)

OWNER = "tester@example.com"
RUN_START = datetime(2026, 10, 9, 12, 0, tzinfo=timezone.utc)


def _ws(id_, created_by=OWNER, status="Running", offset=timedelta(hours=-1)):
    return {"id": id_, "createdBy": created_by, "status": status, "createdAt": (RUN_START + offset).isoformat()}


def test_picks_only_owners_active_workspaces_created_before_this_run():
    workloads = [
        _ws("earlier-run"),
        _ws("earlier-run-deleted", status="Deleted"),
        _ws("other-user", created_by="someone@example.com"),
        _ws("created-after-run-start", offset=timedelta(minutes=5)),
        {"id": "no-timestamp", "createdBy": OWNER, "status": "Running"},
    ]
    assert select_leftovers(workloads, OWNER, RUN_START) == ["earlier-run"]


def test_opted_in_run_deletes_leftovers():
    assert leftovers_or_refusal([_ws("earlier-run")], OWNER, "ns", True, RUN_START) == ["earlier-run"]


def test_run_without_opt_in_refuses_instead_of_deleting_possible_live_sessions():
    with pytest.raises(AssertionError, match="earlier-run"):
        leftovers_or_refusal([_ws("earlier-run")], OWNER, "ns", False, RUN_START)


def test_run_without_opt_in_and_no_leftovers_proceeds():
    assert leftovers_or_refusal([_ws("other", created_by="someone@example.com")], OWNER, "ns", False, RUN_START) == []


def _pages(*pages, total):
    return lambda n: {"data": pages[n - 1] if n <= len(pages) else [], "pagination": {"total": total}}


def test_collects_every_page_up_to_the_reported_total():
    assert collect_paged_workloads(_pages([{"id": "a"}, {"id": "b"}], [{"id": "c"}], total=3)) == [
        {"id": "a"},
        {"id": "b"},
        {"id": "c"},
    ]


def test_listing_that_ends_before_the_reported_total_fails():
    with pytest.raises(AssertionError, match="1 of 5"):
        collect_paged_workloads(_pages([{"id": "a"}], total=5))


def test_listing_without_a_reported_total_fails():
    with pytest.raises(AssertionError, match="no pagination total"):
        collect_paged_workloads(lambda n: {"data": [{"id": "a"}]})


def _charts(workloads_chart):
    return lambda chart_id: workloads_chart[chart_id]


def test_another_users_active_mlflow_workspace_blocks_the_deployment():
    foreign = {**_ws("their-mlflow", created_by="someone@example.com"), "chartId": "c-mlflow"}
    with pytest.raises(AssertionError, match="their-mlflow"):
        refuse_on_foreign_workspaces([foreign], OWNER, "ns", "mlflow", _charts({"c-mlflow": "mlflow"}))


def test_each_distinct_chart_is_looked_up_once_however_many_foreign_workspaces_use_it():
    calls = []

    def chart_name_of(chart_id):
        calls.append(chart_id)
        return "jupyterlab"

    foreign = [{**_ws(f"w{i}", created_by="someone@example.com"), "chartId": "c-jupyter"} for i in range(5)]
    refuse_on_foreign_workspaces(foreign, OWNER, "ns", "mlflow", chart_name_of)
    assert calls == ["c-jupyter"]


def test_other_workspace_types_owned_by_others_do_not_block_mlflow():
    foreign = {**_ws("their-jupyter", created_by="someone@example.com"), "chartId": "c-jupyter"}
    refuse_on_foreign_workspaces([foreign], OWNER, "ns", "mlflow", _charts({"c-jupyter": "jupyterlab"}))


def test_ones_own_workspace_does_not_trigger_the_foreign_refusal():
    refuse_on_foreign_workspaces(
        [{**_ws("mine"), "chartId": "c-mlflow"}], OWNER, "ns", "mlflow", _charts({"c-mlflow": "mlflow"})
    )


def test_a_deleted_foreign_workspace_does_not_trigger_the_refusal():
    gone = {**_ws("gone", created_by="someone@example.com", status="Deleted"), "chartId": "c-mlflow"}
    refuse_on_foreign_workspaces([gone], OWNER, "ns", "mlflow", _charts({"c-mlflow": "mlflow"}))


def test_a_workspace_without_a_creator_counts_as_foreign():
    orphan = {"id": "no-creator", "status": "Running", "chartId": "c-mlflow"}
    with pytest.raises(AssertionError, match="no-creator"):
        refuse_on_foreign_workspaces([orphan], OWNER, "ns", "mlflow", _charts({"c-mlflow": "mlflow"}))


def test_a_foreign_workspace_without_a_chart_does_not_block_or_look_up_a_chart():
    foreign = _ws("their-unknown", created_by="someone@example.com")
    refuse_on_foreign_workspaces([foreign], OWNER, "ns", "mlflow", lambda chart_id: pytest.fail(f"looked up {chart_id!r}"))
