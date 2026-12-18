# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Robot Framework support for reproducing quota snapshot races."""

import asyncio
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import aio_pika
from robot.api import logger
from robot.libraries.BuiltIn import BuiltIn


class QuotaSnapshot:
    """Publishes simulated cluster status messages through RabbitMQ."""

    ROBOT_LIBRARY_SCOPE = "TEST"

    def make_simulated_cluster_ready(
        self,
        cluster_id: str,
        cluster_secret: str,
        cluster_name: str,
        rabbitmq_host: str,
        rabbitmq_port: int,
    ) -> str:
        """Publish heartbeat and node capacity, followed by a processing marker."""
        now = datetime.now(UTC).isoformat()
        messages: list[dict[str, object]] = [
            {
                "message_type": "heartbeat",
                "last_heartbeat_at": now,
                "cluster_name": cluster_name,
            },
            {
                "message_type": "cluster_nodes",
                "updated_at": now,
                "cluster_nodes": [
                    {
                        "name": "simulated-node",
                        "cpu_milli_cores": 4000,
                        "memory_bytes": 4294967296,
                        "ephemeral_storage_bytes": 4294967296,
                        "gpu_information": None,
                        "status": "Ready",
                        "is_ready": True,
                    }
                ],
            },
        ]
        return asyncio.run(
            self._publish_with_marker(
                cluster_id,
                cluster_secret,
                cluster_name,
                rabbitmq_host,
                rabbitmq_port,
                messages,
            )
        )

    def publish_quota_snapshot_without_project(
        self,
        cluster_id: str,
        cluster_secret: str,
        cluster_name: str,
        rabbitmq_host: str,
        rabbitmq_port: int,
    ) -> str:
        """Publish an empty allocation snapshot, followed by a processing marker."""
        messages: list[dict[str, object]] = [
            {
                "message_type": "cluster_quotas_status",
                "updated_at": datetime.now(UTC).isoformat(),
                "quota_allocations": [],
            }
        ]
        return asyncio.run(
            self._publish_with_marker(
                cluster_id,
                cluster_secret,
                cluster_name,
                rabbitmq_host,
                rabbitmq_port,
                messages,
            )
        )

    def publish_quota_allocation(
        self,
        cluster_id: str,
        cluster_secret: str,
        cluster_name: str,
        rabbitmq_host: str,
        rabbitmq_port: int,
        project_name: str,
        cpu_milli_cores: int,
        memory_bytes: int,
        ephemeral_storage_bytes: int,
        gpu_count: int,
    ) -> str:
        """Publish a snapshot carrying one named allocation, followed by a processing marker."""
        messages: list[dict[str, object]] = [
            {
                "message_type": "cluster_quotas_status",
                "updated_at": datetime.now(UTC).isoformat(),
                "quota_allocations": [
                    {
                        "quota_name": project_name,
                        "namespaces": [project_name],
                        "cpu_milli_cores": int(cpu_milli_cores),
                        "memory_bytes": int(memory_bytes),
                        "ephemeral_storage_bytes": int(ephemeral_storage_bytes),
                        "gpu_count": int(gpu_count),
                    }
                ],
            }
        ]
        return asyncio.run(
            self._publish_with_marker(
                cluster_id,
                cluster_secret,
                cluster_name,
                rabbitmq_host,
                rabbitmq_port,
                messages,
            )
        )

    def publish_quota_failure_without_reason(
        self,
        cluster_id: str,
        cluster_secret: str,
        cluster_name: str,
        rabbitmq_host: str,
        rabbitmq_port: int,
    ) -> str:
        """Publish a quota failure carrying no reason, followed by a processing marker."""
        return self.publish_quota_failure(
            cluster_id, cluster_secret, cluster_name, rabbitmq_host, rabbitmq_port, reason=None
        )

    def publish_quota_failure(
        self,
        cluster_id: str,
        cluster_secret: str,
        cluster_name: str,
        rabbitmq_host: str,
        rabbitmq_port: int,
        reason: str | None,
    ) -> str:
        """Publish a quota failure with the given reason, followed by a processing marker."""
        messages: list[dict[str, object]] = [
            {
                "message_type": "cluster_quotas_failure",
                "updated_at": datetime.now(UTC).isoformat(),
                "reason": reason,
            }
        ]
        return asyncio.run(
            self._publish_with_marker(
                cluster_id,
                cluster_secret,
                cluster_name,
                rabbitmq_host,
                rabbitmq_port,
                messages,
            )
        )

    def publish_project_ready(
        self,
        cluster_id: str,
        cluster_secret: str,
        cluster_name: str,
        rabbitmq_host: str,
        rabbitmq_port: int,
        project_id: str,
        project_name: str,
        cpu_milli_cores: int,
        memory_bytes: int,
        ephemeral_storage_bytes: int,
        gpu_count: int,
    ) -> str:
        """Publish matching quota and namespace state, followed by a processing marker."""
        messages: list[dict[str, object]] = [
            {
                "message_type": "cluster_quotas_status",
                "updated_at": datetime.now(UTC).isoformat(),
                "quota_allocations": [
                    {
                        "quota_name": project_name,
                        "namespaces": [project_name],
                        "cpu_milli_cores": int(cpu_milli_cores),
                        "memory_bytes": int(memory_bytes),
                        "ephemeral_storage_bytes": int(ephemeral_storage_bytes),
                        "gpu_count": int(gpu_count),
                    }
                ],
            },
            {
                "message_type": "project_namespace_status",
                "project_id": project_id,
                "status": "Active",
                "status_reason": None,
            },
        ]
        return asyncio.run(
            self._publish_with_marker(
                cluster_id,
                cluster_secret,
                cluster_name,
                rabbitmq_host,
                rabbitmq_port,
                messages,
            )
        )

    def publish_project_deleted(
        self,
        cluster_id: str,
        cluster_secret: str,
        cluster_name: str,
        rabbitmq_host: str,
        rabbitmq_port: int,
        project_id: str,
    ) -> str:
        """Publish deleted quota and namespace state, followed by a processing marker."""
        # The API stamps the quota when the project is deleted and ignores snapshots stamped
        # before that. The runner's clock can trail the API's, so a snapshot stamped "now" is
        # dropped and the project never finishes deleting; stamp it ahead of any plausible skew.
        messages: list[dict[str, object]] = [
            {
                "message_type": "cluster_quotas_status",
                "updated_at": (datetime.now(UTC) + timedelta(seconds=30)).isoformat(),
                "quota_allocations": [],
            },
            {
                "message_type": "project_namespace_status",
                "project_id": project_id,
                "status": "Deleted",
                "status_reason": None,
            },
        ]
        return asyncio.run(
            self._publish_with_marker(
                cluster_id,
                cluster_secret,
                cluster_name,
                rabbitmq_host,
                rabbitmq_port,
                messages,
            )
        )

    async def _publish_with_marker(
        self,
        cluster_id: str,
        cluster_secret: str,
        cluster_name: str,
        rabbitmq_host: str,
        rabbitmq_port: int,
        messages: list[dict[str, object]],
    ) -> str:
        marker = datetime.now(UTC).isoformat()
        messages.append(
            {
                "message_type": "heartbeat",
                "last_heartbeat_at": marker,
                "cluster_name": cluster_name,
            }
        )

        connection = await aio_pika.connect_robust(
            host=rabbitmq_host,
            port=int(rabbitmq_port),
            virtualhost="vh_airm_common",
            login=cluster_id,
            password=cluster_secret,
        )
        try:
            channel = await connection.channel()
            for body in messages:
                message = aio_pika.Message(
                    json.dumps(body).encode(),
                    delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
                    user_id=cluster_id,
                )
                await channel.default_exchange.publish(message, routing_key="airm_common")
        finally:
            await connection.close()
        return marker

    def publish_namespace_deleted(
        self,
        cluster_id: str,
        cluster_secret: str,
        cluster_name: str,
        rabbitmq_host: str,
        rabbitmq_port: int,
        project_id: str,
    ) -> str:
        """Publish only the namespace deletion of a project, leaving its quota alone, then a processing marker."""
        messages: list[dict[str, object]] = [
            {
                "message_type": "project_namespace_status",
                "project_id": project_id,
                "status": "Deleted",
                "status_reason": None,
            }
        ]
        return asyncio.run(
            self._publish_with_marker(cluster_id, cluster_secret, cluster_name, rabbitmq_host, rabbitmq_port, messages)
        )

    def publish_quota_allocations(
        self,
        cluster_id: str,
        cluster_secret: str,
        cluster_name: str,
        rabbitmq_host: str,
        rabbitmq_port: int,
        allocations: list[dict[str, object]],
    ) -> str:
        """Publish one snapshot carrying every given allocation (name, cpu, memory, storage, gpu), then a marker."""
        messages: list[dict[str, object]] = [
            {
                "message_type": "cluster_quotas_status",
                "updated_at": datetime.now(UTC).isoformat(),
                "quota_allocations": [
                    {
                        "quota_name": str(allocation["name"]),
                        "namespaces": [str(allocation["name"])],
                        "cpu_milli_cores": int(str(allocation["cpu"])),
                        "memory_bytes": int(str(allocation["memory"])),
                        "ephemeral_storage_bytes": int(str(allocation["storage"])),
                        "gpu_count": int(str(allocation["gpu"])),
                    }
                    for allocation in allocations
                ],
            }
        ]
        return asyncio.run(
            self._publish_with_marker(cluster_id, cluster_secret, cluster_name, rabbitmq_host, rabbitmq_port, messages)
        )

    def publish_namespace_active(
        self,
        cluster_id: str,
        cluster_secret: str,
        cluster_name: str,
        rabbitmq_host: str,
        rabbitmq_port: int,
        project_id: str,
    ) -> str:
        """Publish only a project's Active namespace status, leaving every quota alone, then a marker."""
        messages: list[dict[str, object]] = [
            {
                "message_type": "project_namespace_status",
                "project_id": project_id,
                "status": "Active",
                "status_reason": None,
            }
        ]
        return asyncio.run(
            self._publish_with_marker(cluster_id, cluster_secret, cluster_name, rabbitmq_host, rabbitmq_port, messages)
        )

    def discard_allocations_sent_to_cluster(
        self, cluster_id: str, cluster_secret: str, rabbitmq_host: str, rabbitmq_port: int
    ) -> None:
        """Empty the simulated cluster's inbound queue so the next read only sees newer allocations."""
        asyncio.run(self._drain_allocations(cluster_id, cluster_secret, rabbitmq_host, rabbitmq_port))

    def quota_names_in_latest_allocation_sent_to_cluster(
        self, cluster_id: str, cluster_secret: str, rabbitmq_host: str, rabbitmq_port: int
    ) -> list[str]:
        """Return the quota names in the newest allocation AIRM sent to the simulated cluster."""
        allocations = asyncio.run(self._drain_allocations(cluster_id, cluster_secret, rabbitmq_host, rabbitmq_port))
        if not allocations:
            raise AssertionError("AIRM has sent no quota allocation to the simulated cluster")
        quotas: list[dict[str, str]] = allocations[-1]["quota_allocations"]  # type: ignore[assignment]
        return [quota["quota_name"] for quota in quotas]

    async def _drain_allocations(
        self, cluster_id: str, cluster_secret: str, rabbitmq_host: str, rabbitmq_port: int
    ) -> list[dict[str, object]]:
        connection = await aio_pika.connect_robust(
            host=rabbitmq_host,
            port=int(rabbitmq_port),
            virtualhost=f"vh_{cluster_id}",
            login=cluster_id,
            password=cluster_secret,
        )
        allocations: list[dict[str, object]] = []
        try:
            channel = await connection.channel()
            queue = await channel.get_queue(cluster_id, ensure=False)
            while (message := await queue.get(no_ack=True, fail=False)) is not None:
                body = json.loads(message.body)
                if body.get("message_type") == "cluster_quotas_allocation":
                    allocations.append(body)
        finally:
            await connection.close()
        return allocations

    @staticmethod
    def orphaned_project_ids_to_delete_first(orphaned_id: str | None, current_id: str | None) -> list[str]:
        """Return the orphaned project's id when it is a project of its own, apart from the current one."""
        return [orphaned_id] if orphaned_id is not None and orphaned_id != current_id else []

    def delete_orphaned_project_before_cleanup(
        self,
        orphaned_id: str | None,
        current_id: str | None,
        delete_project: Callable[[str], object] | None = None,
    ) -> None:
        """Delete the orphaned project when it is separate from the current one; a failure is warned, not raised.

        The caller's normal cleanup runs afterwards either way, so one failed deletion cannot cascade into a
        leaked cluster.
        """
        run = delete_project or (
            lambda project_id: BuiltIn().run_keyword("Delete the simulated project with id", project_id)
        )
        for project_id in self.orphaned_project_ids_to_delete_first(orphaned_id, current_id):
            try:
                run(project_id)
            except Exception as error:
                logger.warn(f"Orphaned project {project_id} cleanup failed: {error}")

    @staticmethod
    def current_utc_timestamp() -> str:
        """Return the runner's current UTC time, as stamped onto published messages."""
        return datetime.now(UTC).isoformat()

    @staticmethod
    def timestamp_should_be_at_or_after(actual: str, expected: str) -> None:
        """Assert that an API timestamp is at or after the expected marker."""
        actual_timestamp = datetime.fromisoformat(actual.replace("Z", "+00:00"))
        expected_timestamp = datetime.fromisoformat(expected.replace("Z", "+00:00"))
        if actual_timestamp < expected_timestamp:
            raise AssertionError(f"Timestamp {actual} is before marker {expected}")

    @staticmethod
    def deleting_project_should_explain(project: dict[str, Any], reason: str) -> None:
        """Assert a project whose deletion is blocked is still deleting and carries the blocking reason.

        Takes the decoded project body. A project that only says it is being deleted gives a user or a
        test teardown nothing to act on, which is the regression this check exists to catch.
        """
        quota_status = (project.get("quota") or {}).get("status")
        if project.get("status") != "Deleting" or quota_status != "Deleting":
            raise AssertionError(
                f"Expected project and quota to be Deleting, got project={project.get('status')} quota={quota_status}"
            )
        status_reason = project.get("statusReason") or ""
        if reason not in status_reason:
            raise AssertionError(f"Deleting project reason {status_reason!r} does not explain {reason!r}")
