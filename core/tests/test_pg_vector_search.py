"""Vector search on a real Postgres with pgvector: scoping, ranking, erasure."""

import math

import pytest

from services import vector_search
from services.event_write import write_event
from services.vector_search import nearest_events, pgvector_literal

pytestmark = pytest.mark.postgres

DIMS = 1536


def _unit(*hot: int) -> list[float]:
    """A unit vector with weight on the given dimensions."""
    v = [0.0] * DIMS
    for i in hot:
        v[i] = 1.0
    n = math.sqrt(len(hot))
    return [x / n for x in v]


async def _event(pool, tenant, agent, vector, data=None):
    out = await write_event(tenant_id=tenant, agent=agent, event="note", data=data or {})
    await pool.execute(
        "UPDATE events SET embedding = $1::vector, index_status = 'indexed' WHERE event_id = $2::uuid",
        pgvector_literal(vector),
        out["event_id"],
    )
    return out["event_id"]


@pytest.fixture(autouse=True)
def _cloud(pg_db, monkeypatch):
    # Several agents per tenant is Cloud only (self-hosted runs one agent).
    # After pg_db, which sets self-hosted mode.
    monkeypatch.setenv("DEPLOYMENT_MODE", "managed")


async def _tenant(pool, name):
    return str(await pool.fetchval("INSERT INTO tenants (name) VALUES ($1) RETURNING tenant_id", name))


async def test_nearest_is_ranked_and_scoped_to_tenant_and_agent(pg_db):
    a, b = await _tenant(pg_db, "a"), await _tenant(pg_db, "b")
    exact = await _event(pg_db, a, "bot", _unit(0))
    close = await _event(pg_db, a, "bot", _unit(0, 1))
    other_agent = await _event(pg_db, a, "other", _unit(0))
    await _event(pg_db, b, "bot", _unit(0))  # same vector, other tenant

    hits = await nearest_events(pg_db, a, _unit(0), agent="bot", limit=10)
    assert [h[0] for h in hits] == [exact, close]
    assert hits[0][1] == pytest.approx(1.0)
    assert hits[1][1] == pytest.approx(1 / math.sqrt(2), abs=1e-6)

    tenant_wide = {h[0] for h in await nearest_events(pg_db, a, _unit(0), agent=None, limit=10)}
    assert tenant_wide == {exact, close, other_agent}


async def test_events_without_embeddings_are_not_returned(pg_db):
    t = await _tenant(pg_db, "t")
    await write_event(tenant_id=t, agent="bot", event="note", data={})
    assert await nearest_events(pg_db, t, _unit(0), agent=None, limit=5) == []


async def test_filtered_search_fills_the_limit(pg_db):
    """A small agent among many rows still gets `limit` results (exact sort for
    a small agent, iterative scan with pgvector 0.8 for a large one)."""
    t = await _tenant(pg_db, "t")
    for i in range(300):
        await _event(pg_db, t, "big", _unit(i % 50, 50 + i % 7))
    wanted = [await _event(pg_db, t, "small", _unit(i, 100 + i)) for i in range(12)]

    hits = await nearest_events(pg_db, t, _unit(0), agent="small", limit=10)
    assert len(hits) == 10
    assert {h[0] for h in hits} <= set(wanted)


async def test_erased_event_cannot_be_found(pg_db):
    """GDPR erasure deletes the row, and with it the only copy of its vector."""
    from services.audit_chain import delete_and_tombstone, lock_events

    t = await _tenant(pg_db, "t")
    gone = await _event(pg_db, t, "bot", _unit(3), {"user": "u-1"})
    keep = await _event(pg_db, t, "bot", _unit(3, 4))

    async with pg_db.acquire() as conn, conn.transaction():
        await lock_events(conn, [gone])
        await delete_and_tombstone(conn, t, [gone], "forget")

    hits = await nearest_events(pg_db, t, _unit(3), agent=None, limit=10)
    assert [h[0] for h in hits] == [keep]


async def test_startup_detects_iterative_scan(pg_db):
    version = await pg_db.fetchval("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
    assert vector_search._iterative_scan is vector_search.supports_iterative_scan(version)
