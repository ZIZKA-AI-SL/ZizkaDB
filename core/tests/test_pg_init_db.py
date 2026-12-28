"""init_db() against a real Postgres: fresh install and restart behaviour."""

import asyncio
import os

import asyncpg
import pytest

import db.connection as connection

pytestmark = pytest.mark.postgres


async def _schema_snapshot(pool) -> dict:
    columns = await pool.fetch(
        """
        SELECT table_name, column_name, data_type, is_nullable, column_default
        FROM information_schema.columns
        WHERE table_schema = 'public'
        ORDER BY table_name, column_name
        """
    )
    indexes = await pool.fetch(
        """
        SELECT tablename, indexname, indexdef
        FROM pg_indexes
        WHERE schemaname = 'public'
        ORDER BY tablename, indexname
        """
    )
    constraints = await pool.fetch(
        """
        SELECT conrelid::regclass::text AS table_name, conname,
               pg_get_constraintdef(oid) AS definition
        FROM pg_constraint
        WHERE connamespace = 'public'::regnamespace
        ORDER BY 1, 2
        """
    )
    return {
        "columns": [tuple(r) for r in columns],
        "indexes": [tuple(r) for r in indexes],
        "constraints": [tuple(r) for r in constraints],
    }


async def test_init_db_is_idempotent(pg_db):
    """A restart re-runs every migration; it must not fail or change the schema."""
    before = await _schema_snapshot(pg_db)

    await connection.close_db()
    await connection.init_db()

    after = await _schema_snapshot(connection.get_pool())
    assert after == before


async def test_fresh_install_has_columns_the_write_path_needs(pg_db):
    """schema.sql + init_db() together must provide every column write_event inserts."""
    rows = await pg_db.fetch(
        """
        SELECT column_name FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'events'
        """
    )
    columns = {r["column_name"] for r in rows}
    assert {
        "tenant_id", "agent_id", "event_type", "data", "parent_event_id",
        "session_id", "checksum", "metadata", "index_status",
    } <= columns


async def test_restart_keeps_existing_rows(pg_db):
    tenant_id = await pg_db.fetchval(
        "INSERT INTO tenants (name) VALUES ('acme') RETURNING tenant_id"
    )

    await connection.close_db()
    await connection.init_db()

    name = await connection.get_pool().fetchval(
        "SELECT name FROM tenants WHERE tenant_id = $1", tenant_id
    )
    assert name == "acme"


async def test_vector_search_is_ready_after_init(pg_db):
    """Start-up leaves pgvector, the embedding column and its HNSW index in
    place, and reports them in /health/deep."""
    assert await pg_db.fetchval(
        "SELECT 1 FROM information_schema.columns WHERE table_name = 'events' AND column_name = 'embedding'"
    ) == 1
    assert await pg_db.fetchval(
        "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
        "WHERE c.relname = 'idx_events_embedding'"
    ) is True
    health = await connection.check_vector_search()
    assert health["ok"] is True
    assert health["pgvector"]


async def test_old_install_without_embedding_column_gets_it(pg_db):
    await pg_db.execute("DROP INDEX idx_events_embedding")
    await pg_db.execute("ALTER TABLE events DROP COLUMN embedding")
    await connection.close_db()

    await connection.init_db()

    pool = connection.get_pool()
    assert await pool.fetchval(
        "SELECT 1 FROM pg_class WHERE relname = 'idx_events_embedding'"
    ) == 1


async def test_leftover_qdrant_url_only_warns(pg_db, monkeypatch, caplog):
    await connection.close_db()
    monkeypatch.setenv("QDRANT_URL", "http://qdrant:6333")
    monkeypatch.setenv("EMBEDDINGS_ENABLED", "true")

    with caplog.at_level("WARNING"):
        await connection.init_db()

    assert "QDRANT_URL is set but no longer used" in caplog.text


async def test_restart_does_not_wait_for_a_reader_of_events(pg_db):
    """A normal start changes nothing on events, so it takes no exclusive lock.

    An ALTER would wait for the reader, and every event write would queue
    behind it (#327).
    """
    async with pg_db.acquire() as reader, reader.transaction():
        await reader.execute("LOCK TABLE events IN ACCESS SHARE MODE")
        await asyncio.wait_for(connection._run_migrations(), timeout=20)


async def test_old_install_gets_the_same_events_schema_as_a_new_one(pg_db):
    before = await _schema_snapshot(pg_db)
    # Dropping a column also drops the indexes that use it.
    await pg_db.execute("""
        ALTER TABLE events
            DROP COLUMN index_status, DROP COLUMN index_attempts, DROP COLUMN index_retry_at,
            DROP COLUMN idempotency_key, DROP COLUMN chain_hash, DROP COLUMN embedding,
            ADD CONSTRAINT events_parent_event_id_fkey
                FOREIGN KEY (parent_event_id) REFERENCES events (event_id)
    """)
    assert await _schema_snapshot(pg_db) != before

    await connection._run_migrations()

    assert await _schema_snapshot(pg_db) == before


async def test_waiting_worker_does_not_block_an_index_build(pg_db):
    """While one worker migrates, a second one waits for the migration lock.

    CREATE INDEX CONCURRENTLY waits for every older snapshot, so the waiting
    worker must not hold one, or neither ever starts (#520).
    """
    await connection.close_db()
    dsn = os.environ["DATABASE_URL"]
    migrating = await asyncpg.connect(dsn)
    building = await asyncpg.connect(dsn)
    await migrating.execute("SELECT pg_advisory_lock($1)", connection.MIGRATION_LOCK_ID)
    second_worker = asyncio.create_task(connection.init_db())
    try:
        async with asyncio.timeout(10):
            while not await building.fetchval(
                """
                SELECT count(*) FROM pg_stat_activity
                WHERE datname = current_database() AND query LIKE '%advisory_lock(%'
                  AND pid <> ALL($1::int[])
                """,
                [migrating.get_server_pid(), building.get_server_pid()],
            ):
                await asyncio.sleep(0.05)

        await building.execute(
            "CREATE INDEX CONCURRENTLY idx_test_build ON events (event_type)", timeout=10
        )
        assert not second_worker.done()  # still waiting for its turn
    finally:
        await migrating.close()  # releases the lock
        await building.close()
        await asyncio.wait_for(second_worker, 20)
