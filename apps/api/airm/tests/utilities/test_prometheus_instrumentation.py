# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Guards Prometheus instrumentation against FastAPI's lazy router inclusion.

FastAPI 0.137 stopped flattening child routes on ``include_router`` and instead
appends a lazy wrapper object that exposes no ``path``. Instrumentation that walks
``app.routes`` naively either raises on every request or silently labels nested
routes as untemplated. Every ``/v1/*`` endpoint of this API is mounted through two
levels of ``include_router``, and the instrumentation middleware runs on every
request, so a regression here takes down the whole service rather than just its
metrics.

This is a forward guard. On the fastapi currently pinned here the lazy wrapper is
never constructed, so the test exercises only ordinary nested routing and cannot
fail. It arms itself the moment fastapi crosses 0.137: against that version it
fails on any instrumentator older than 8.0.1 with ``AttributeError:
'_IncludedRouter' object has no attribute 'path'``. Keep it after that bump lands
rather than treating it as redundant.
"""

import asyncio
import threading
from collections.abc import Iterator
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from prometheus_client import CollectorRegistry
from prometheus_fastapi_instrumentator import Instrumentator

from app.clusters.models import Cluster, ClusterNode
from app.projects.models import Project
from app.quotas.models import Quota
from app.utilities import prometheus_instrumentation
from app.utilities.enums import GPUVendor
from app.utilities.prometheus_instrumentation import GPUQuotaMetricsCollector


@pytest.fixture
def nested_route_app() -> FastAPI:
    """App whose only endpoint sits behind two levels of ``include_router``, mirroring ``app/__init__.py``."""
    leaf_router = APIRouter()

    @leaf_router.get("/widgets/{widget_id}")
    async def read_widget(widget_id: str) -> dict[str, str]:
        return {"widgetId": widget_id}

    versioned_router = APIRouter()
    versioned_router.include_router(leaf_router, prefix="/v1")

    app = FastAPI()
    app.include_router(versioned_router)
    return app


def test_instrumentation_labels_nested_route_with_its_path_template(nested_route_app: FastAPI) -> None:
    registry = CollectorRegistry()
    Instrumentator(registry=registry).instrument(nested_route_app)

    with TestClient(nested_route_app) as client:
        response = client.get("/v1/widgets/abc123")

    assert response.status_code == 200

    observed_handlers = {
        sample.labels["handler"]
        for metric in registry.collect()
        for sample in metric.samples
        if "handler" in sample.labels
    }
    # A bare "/v1/widgets/abc123" would mean the path parameter leaked into the
    # label; "none" would mean the route was written off as untemplated.
    assert observed_handlers == {"/v1/widgets/{widget_id}"}


@pytest.fixture
def app_event_loop() -> Iterator[asyncio.AbstractEventLoop]:
    """A loop running on its own thread, standing in for the API's loop during a scrape.

    Prometheus calls ``collect`` on a thread owned by the metrics HTTP server, which has no
    loop of its own, so the collector has to hand the database work to the API's loop. The
    loop therefore has to live on a different thread than the one driving the collection.
    """
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    yield loop
    loop.call_soon_threadsafe(loop.stop)
    thread.join()
    loop.close()


@asynccontextmanager
async def _stub_session_scope():
    yield AsyncMock()


def test_collector_reports_allocated_gpus_and_vram_per_project(
    app_event_loop: asyncio.AbstractEventLoop, monkeypatch: pytest.MonkeyPatch
) -> None:
    cluster_id = uuid4()
    project = Project(id=uuid4(), cluster_id=cluster_id)
    project.cluster = Cluster(id=cluster_id, name="test-cluster")
    project.quota = Quota(gpu_count=3)
    gpu_node = ClusterNode(cluster_id=cluster_id, gpu_vendor=GPUVendor.AMD, gpu_vram_bytes_per_device=8 * 1024**3)

    monkeypatch.setattr(prometheus_instrumentation, "_asyncio_event_loop", app_event_loop)
    monkeypatch.setattr(prometheus_instrumentation, "session_scope", _stub_session_scope)
    monkeypatch.setattr(prometheus_instrumentation, "get_projects", AsyncMock(return_value=[project]))
    monkeypatch.setattr(prometheus_instrumentation, "get_cluster_nodes", AsyncMock(return_value=[gpu_node]))

    collected = {metric.name: metric for metric in GPUQuotaMetricsCollector().collect()}

    expected_labels = {
        "project_id": str(project.id),
        "cluster_id": str(cluster_id),
        "cluster_name": "test-cluster",
    }
    (gpu_sample,) = collected["allocated_gpus"].samples
    assert gpu_sample.labels == expected_labels
    assert gpu_sample.value == 3

    (vram_sample,) = collected["allocated_gpu_vram"].samples
    assert vram_sample.labels == expected_labels
    assert vram_sample.value == 3 * 8 * 1024, "VRAM is published in MB, not bytes"


def test_collector_yields_no_metrics_when_the_allocation_lookup_fails(
    app_event_loop: asyncio.AbstractEventLoop, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A scrape that cannot reach the database degrades to empty rather than breaking the endpoint."""
    monkeypatch.setattr(prometheus_instrumentation, "_asyncio_event_loop", app_event_loop)
    monkeypatch.setattr(prometheus_instrumentation, "session_scope", _stub_session_scope)
    monkeypatch.setattr(prometheus_instrumentation, "get_projects", AsyncMock(side_effect=RuntimeError("no database")))

    assert GPUQuotaMetricsCollector().collect() == []


@pytest.mark.asyncio
async def test_start_metrics_server_publishes_on_the_configured_port(monkeypatch: pytest.MonkeyPatch) -> None:
    """The loop recorded here is the one collect() hands work to, so it must be the API's own."""
    monkeypatch.setattr(prometheus_instrumentation, "_asyncio_event_loop", None)
    start_http_server = MagicMock()
    monkeypatch.setattr(prometheus_instrumentation, "start_http_server", start_http_server)

    prometheus_instrumentation.start_metrics_server()

    start_http_server.assert_called_once_with(int(prometheus_instrumentation.METRICS_PORT))
    assert prometheus_instrumentation._asyncio_event_loop is asyncio.get_running_loop()
