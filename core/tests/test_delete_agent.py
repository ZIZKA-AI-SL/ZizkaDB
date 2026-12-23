"""Tests for agent deletion (rows, chain and the embeddings stored in them)."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from api import agents as agents_api
from api.deps import require_dashboard_session


DASHBOARD_TENANT = {"tenant_id": "t-1", "user_id": "u-1"}


def _make_pool_conn(order=None):
    """A pool whose one connection runs main's delete transaction. When
    ``order`` is a list, the transaction appends "commit" to it on exit."""
    pool = AsyncMock()
    conn = AsyncMock()

    async def _commit(*_exc):
        if order is not None:
            order.append("commit")
        return False

    conn.transaction = MagicMock(return_value=AsyncMock())
    conn.transaction.return_value.__aenter__ = AsyncMock(return_value=None)
    conn.transaction.return_value.__aexit__ = AsyncMock(side_effect=_commit)
    conn.execute = AsyncMock(return_value="DELETE 5")
    conn.fetchval = AsyncMock(return_value=1)
    pool.acquire = MagicMock(return_value=AsyncMock())
    pool.acquire.return_value.__aenter__ = AsyncMock(return_value=conn)
    pool.acquire.return_value.__aexit__ = AsyncMock(return_value=None)
    return pool, conn


@pytest.mark.asyncio
async def test_delete_agent_removes_rows_and_embeddings(monkeypatch):
    pool, conn = _make_pool_conn()
    monkeypatch.setattr("api.agents.get_pool", lambda: pool)

    result = await agents_api.delete_agent("my-agent", tenant=DASHBOARD_TENANT)

    # The agent row is locked before anything is deleted.
    assert "FOR UPDATE" in conn.fetchval.await_args.args[0]
    assert result["deleted"] is True
    assert result["events_deleted"] == 5  # from the DELETE's row count
    assert result["agent"] == "my-agent"
    # Embeddings are columns of the deleted events: gone in the same transaction.
    assert result["vector_cleanup"] is True
    conn.execute.assert_any_await(
        "DELETE FROM agents WHERE tenant_id = $1 AND agent_id = $2",
        "t-1", "my-agent",
    )


@pytest.mark.asyncio
async def test_delete_agent_not_found(monkeypatch):
    pool = AsyncMock()
    conn = AsyncMock()
    conn.transaction = MagicMock(return_value=AsyncMock())
    conn.fetchval = AsyncMock(return_value=None)
    pool.acquire = MagicMock(return_value=AsyncMock())
    pool.acquire.return_value.__aenter__ = AsyncMock(return_value=conn)
    monkeypatch.setattr("api.agents.get_pool", lambda: pool)

    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        await agents_api.delete_agent("missing", tenant=DASHBOARD_TENANT)
    assert exc.value.status_code == 404
    conn.execute.assert_not_awaited()


def test_delete_agent_requires_dashboard_session():
    import inspect

    dep = None
    for p in inspect.signature(agents_api.delete_agent).parameters.values():
        d = getattr(p.default, "dependency", None)
        if d is not None:
            dep = d
    assert dep is require_dashboard_session
