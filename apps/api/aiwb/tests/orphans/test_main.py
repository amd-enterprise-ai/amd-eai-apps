# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.orphans import __main__ as cli
from tests import factory


async def _run_cli(db_session: AsyncSession, *, dry_run: bool, key_management: bool = False) -> AsyncMock:
    @asynccontextmanager
    async def session_scope():
        yield db_session

    reclaim = AsyncMock()
    with (
        patch.object(cli, "API_KEYS_MANAGEMENT_ENABLED", key_management),
        patch.object(cli, "init_openbao_client", MagicMock(return_value=AsyncMock())),
        patch.object(cli, "init_minio_client", MagicMock()),
        patch.object(cli, "init_db", MagicMock()),
        patch.object(cli.database, "session_maker", session_scope),
        patch.object(cli, "load_k8s_config", AsyncMock()),
        patch.object(cli, "init_kube_client", AsyncMock(return_value=AsyncMock())),
        patch.object(cli, "get_namespaces", AsyncMock(return_value=[MagicMock()])),
        patch.object(cli, "dispose_db", AsyncMock()),
        patch.object(cli, "reclaim", reclaim),
    ):
        await cli.async_main(dry_run=dry_run)
    return reclaim


@pytest.mark.asyncio
async def test_a_sweep_without_key_management_is_refused_while_keys_remain(
    db_session: AsyncSession, test_namespace: str
) -> None:
    await factory.create_api_key(db_session, namespace=test_namespace)

    with pytest.raises(SystemExit, match="Refusing to reclaim anything"):
        await _run_cli(db_session, dry_run=False)


@pytest.mark.asyncio
async def test_a_sweep_without_key_management_runs_when_no_keys_remain(db_session: AsyncSession) -> None:
    reclaim = await _run_cli(db_session, dry_run=False)

    reclaim.assert_awaited_once()
    assert reclaim.await_args is not None
    assert reclaim.await_args.kwargs["reclaim_keys"] is False


@pytest.mark.asyncio
async def test_a_sweep_with_key_management_reclaims_keys(db_session: AsyncSession) -> None:
    reclaim = await _run_cli(db_session, dry_run=False, key_management=True)

    reclaim.assert_awaited_once()
    assert reclaim.await_args is not None
    assert reclaim.await_args.kwargs["reclaim_keys"] is True


@pytest.mark.asyncio
async def test_a_preview_deletes_nothing_so_remaining_keys_do_not_block_it(
    db_session: AsyncSession, test_namespace: str
) -> None:
    await factory.create_api_key(db_session, namespace=test_namespace)

    reclaim = await _run_cli(db_session, dry_run=True)

    reclaim.assert_awaited_once()
    assert reclaim.await_args is not None
    assert reclaim.await_args.kwargs["reclaim_keys"] is False
