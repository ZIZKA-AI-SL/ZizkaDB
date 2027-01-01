"""Forget in batches (#324) and its event counts (#322), on a real Postgres."""

import pytest

from api import memory
from api.memory import ForgetRequest, forget
from services.audit_chain import RECEIPT_REASON, erasure_digest, verify_chain
from services.event_write import write_event

pytestmark = pytest.mark.postgres

AGENT = "bot"


async def _tenant(pool) -> str:
    return str(await pool.fetchval("INSERT INTO tenants (name) VALUES ('acme') RETURNING tenant_id"))


async def _write(tenant_id: str, user: str, agent: str = AGENT) -> dict:
    return await write_event(tenant_id=tenant_id, agent=agent, event="step", data={"user": user})


async def _forget(tenant_id: str, value: str, agent: str | None = AGENT) -> dict:
    return await forget(ForgetRequest(filter_key="user", filter_value=value),
                        tenant={"tenant_id": tenant_id, "agent_id": agent})


async def _event_count(pool, tenant_id: str, agent: str = AGENT) -> int:
    return await pool.fetchval(
        "SELECT event_count FROM agents WHERE tenant_id = $1 AND agent_id = $2", tenant_id, agent
    )


async def _receipts(pool, tenant_id: str, agent: str = AGENT) -> list:
    return await pool.fetch(
        """
        SELECT event_id, checksum, erased_count FROM event_tombstones
        WHERE tenant_id = $1 AND agent_id = $2 AND reason = $3 ORDER BY sequence_no
        """,
        tenant_id, agent, RECEIPT_REASON,
    )


async def _sealed_links(pool, tenant_id: str, receipt_id) -> list[tuple[int, str]]:
    rows = await pool.fetch(
        "SELECT sequence_no, chain_hash FROM event_tombstones "
        "WHERE tenant_id = $1 AND receipt_id = $2 ORDER BY sequence_no",
        tenant_id, receipt_id,
    )
    return [(r["sequence_no"], r["chain_hash"]) for r in rows]


async def test_a_forget_larger_than_the_lock_table_erases_everything(pg_db):
    """More matching events than the server's shared lock table holds: one transaction for all of them
    ran out of shared memory on every retry, so the data could not be erased.

    The table is sized from max_locks_per_transaction * max_connections, but Postgres lends it spare
    shared memory (on defaults one transaction fails somewhere between 2x and 3x), hence 3x."""
    slots = int(await pg_db.fetchval("SHOW max_locks_per_transaction")) * int(
        await pg_db.fetchval("SHOW max_connections")
    )
    n = slots * 3
    tenant_id = await _tenant(pg_db)
    await _write(tenant_id, "kept")
    # Bulk rows (as an import or a pre-chain install would leave them): the write path would take minutes.
    await pg_db.execute(
        """
        INSERT INTO events (tenant_id, agent_id, event_type, data)
        SELECT $1, $2, 'step', jsonb_build_object('user', 'gone') FROM generate_series(1, $3)
        """,
        tenant_id, AGENT, n,
    )
    await pg_db.execute(
        "UPDATE agents SET event_count = event_count + $3 WHERE tenant_id = $1 AND agent_id = $2",
        tenant_id, AGENT, n,
    )

    result = await _forget(tenant_id, "gone")

    assert result["deleted_events"] == n
    assert await pg_db.fetchval("SELECT COUNT(*) FROM events WHERE tenant_id = $1", tenant_id) == 1
    assert await _event_count(pg_db, tenant_id) == 1  # #322
    assert (await verify_chain(pg_db, tenant_id, AGENT))["intact"] is True


async def test_each_batch_seals_its_own_receipt_and_the_chain_verifies(pg_db, monkeypatch):
    monkeypatch.setattr(memory, "FORGET_BATCH", 2)
    tenant_id = await _tenant(pg_db)
    for user in ("gone", "kept", "gone", "gone", "kept", "gone", "gone"):
        await _write(tenant_id, user)

    assert (await _forget(tenant_id, "gone"))["deleted_events"] == 5

    receipts = await _receipts(pg_db, tenant_id)
    assert [r["erased_count"] for r in receipts] == [2, 2, 1]
    for r in receipts:
        assert r["checksum"] == erasure_digest(await _sealed_links(pg_db, tenant_id, r["event_id"]), "forget")
    assert (await verify_chain(pg_db, tenant_id, AGENT))["intact"] is True
    assert await _event_count(pg_db, tenant_id) == 2


async def test_a_tenant_wide_forget_lowers_each_agents_count(pg_db, monkeypatch):
    """#322: a forget lowers agents.event_count for every agent it erased from, like retention does."""
    monkeypatch.setenv("DEPLOYMENT_MODE", "managed")  # several agents are Cloud only
    monkeypatch.setattr(memory, "FORGET_BATCH", 3)
    tenant_id = await _tenant(pg_db)
    for agent, gone, kept in (("alpha", 4, 1), ("beta", 2, 3)):
        for _ in range(gone):
            await _write(tenant_id, "gone", agent=agent)
        for _ in range(kept):
            await _write(tenant_id, "kept", agent=agent)

    assert (await _forget(tenant_id, "gone", agent=None))["deleted_events"] == 6

    assert await _event_count(pg_db, tenant_id, "alpha") == 1
    assert await _event_count(pg_db, tenant_id, "beta") == 3
    for agent in ("alpha", "beta"):
        assert (await verify_chain(pg_db, tenant_id, agent))["intact"] is True


async def test_a_forget_with_nothing_to_erase_changes_no_count(pg_db):
    tenant_id = await _tenant(pg_db)
    await _write(tenant_id, "kept")

    result = await _forget(tenant_id, "nobody")

    assert result["deleted_events"] == 0
    assert await _event_count(pg_db, tenant_id) == 1
