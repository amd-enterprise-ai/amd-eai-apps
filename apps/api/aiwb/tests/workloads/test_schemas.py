# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

from unittest.mock import patch

import pytest

from app.workloads.enums import WorkloadStatus, WorkloadType
from app.workloads.schemas import WorkloadResponse


@pytest.mark.parametrize(
    ("workload_type", "routing_enabled", "expected"),
    [
        (WorkloadType.WORKSPACE, True, True),
        (WorkloadType.WORKSPACE, False, False),
        (WorkloadType.FINE_TUNING, True, False),
    ],
)
def test_a_route_is_expected_only_for_a_workspace_with_routing_on(
    workload_type: WorkloadType, routing_enabled: bool, expected: bool
) -> None:
    """Fine-tuning jobs never have a route, and workspaces lose theirs when routing is off."""
    workload = WorkloadResponse.model_construct(
        name="wb-workload",
        namespace="test-namespace",
        type=workload_type,
        status=WorkloadStatus.RUNNING,
        manifest="apiVersion: v1\nkind: Service\nmetadata:\n  name: svc\n",
        chart_name=None,
    )

    with (
        patch("app.workloads.schemas.AIM_ROUTING_ENABLED", routing_enabled),
        patch("app.workloads.schemas.get_workload_host_from_HTTPRoute_manifest", return_value=None) as extract,
    ):
        assert workload.endpoints == {"internal": "http://wb-workload.test-namespace.svc.cluster.local"}

    assert extract.call_args.kwargs["route_expected"] is expected
