"""Event checksums against a real Postgres: what write_event stores must
verify as ``valid`` after the JSONB / UUID / TIMESTAMPTZ round trip, and any
rewrite of an audit field must verify as ``mismatch``."""

import json
import os

import pytest

from api.events import verify_event, verify_events
from services.checksum import compute_legacy_checksum
from services.event_write import write_event

pytestmark = pytest.mark.postgres

AGENT = "auditor"


@pytest.fixture
async def tenant(pg_db):
    tenant_id = await pg_db.fetchval(
        "INSERT INTO tenants (name) VALUES ('acme') RETURNING tenant_id"
    )
    return {"tenant_id": str(tenant_id), "agent_id": AGENT}


async def _verify(tenant, event_id):
    return (await verify_event(event_id, tenant=tenant))["status"]


async def test_round_trip_edge_cases_verify_valid(pg_db, tenant):
    root = await write_event(
        tenant_id=tenant["tenant_id"], agent=AGENT, event="root", data={"a": 1},
    )
    # JSONB rewrites these numbers (1e16 -> 10000000000000000, 1.50 -> 1.5),
    # stores {} metadata as NULL and canonicalises the uppercase UUID.
    child = await write_event(
        tenant_id=tenant["tenant_id"],
        agent=AGENT,
        event="child",
        data={"big": 1e16, "f": 1.50, "neg": -0.0, "s": "café 🚀", "nested": {"b": [1, None], "a": True}},
        parent_id=root["event_id"].upper(),
        session_id="s-1",
        metadata={},
    )
    with_meta = await write_event(
        tenant_id=tenant["tenant_id"], agent=AGENT, event="m", data={}, metadata={"k": [1.0]},
    )

    for written in (root, child, with_meta):
        assert await _verify(tenant, written["event_id"]) == "valid"
        stored = await pg_db.fetchval(
            "SELECT checksum FROM events WHERE event_id = $1", written["event_id"]
        )
        assert stored == written["checksum"]

    report = await verify_events(
        AGENT, limit=100, before=None, after=None, before_seq=None, tenant=tenant
    )
    assert report["summary"] == {"checked": 3, "valid": 3, "valid_legacy": 0, "mismatch": 0, "missing": 0}


@pytest.mark.parametrize(
    "assignment",
    [
        "data = '{\"a\": 2}'::jsonb",
        "event_type = 'other'",
        "session_id = 'forged'",
        "timestamp = timestamp - interval '1 day'",
        "sequence_no = sequence_no + 1000",
        "metadata = '{\"x\": 1}'::jsonb",
        "parent_event_id = NULL",
    ],
)
async def test_tampering_with_audit_fields_is_detected(pg_db, tenant, assignment):
    root = await write_event(tenant_id=tenant["tenant_id"], agent=AGENT, event="root", data={})
    child = await write_event(
        tenant_id=tenant["tenant_id"], agent=AGENT, event="child", data={"a": 1},
        parent_id=root["event_id"], session_id="s",
    )
    await pg_db.execute(f"UPDATE events SET {assignment} WHERE event_id = $1", child["event_id"])
    assert await _verify(tenant, child["event_id"]) == "mismatch"


async def test_embedding_pipeline_updates_do_not_invalidate(pg_db, tenant):
    written = await write_event(tenant_id=tenant["tenant_id"], agent=AGENT, event="e", data={})
    await pg_db.execute(
        "UPDATE events SET index_status = 'indexed' WHERE event_id = $1", written["event_id"]
    )
    assert await _verify(tenant, written["event_id"]) == "valid"


async def test_legacy_and_missing_rows(pg_db, tenant):
    legacy = await write_event(tenant_id=tenant["tenant_id"], agent=AGENT, event="e", data={"x": 1})
    missing = await write_event(tenant_id=tenant["tenant_id"], agent=AGENT, event="e", data={})
    await pg_db.execute(
        "UPDATE events SET checksum = $1 WHERE event_id = $2",
        compute_legacy_checksum("e", {"x": 1}), legacy["event_id"],
    )
    await pg_db.execute("UPDATE events SET checksum = NULL WHERE event_id = $1", missing["event_id"])

    # A fresh install records no legacy rows, so a v1 checksum is a downgrade.
    assert await pg_db.fetchval("SELECT legacy_until_seq FROM checksum_v2_cutoff") == 0
    assert await _verify(tenant, legacy["event_id"]) == "mismatch"

    # Once the row is below the cutoff (written before v2), v1 is accepted.
    await pg_db.execute(
        "UPDATE checksum_v2_cutoff SET legacy_until_seq = $1", legacy["sequence_no"]
    )
    assert await _verify(tenant, legacy["event_id"]) == "valid_legacy"
    assert await _verify(tenant, missing["event_id"]) == "missing"


async def test_v1_downgrade_of_v2_row_is_detected(pg_db, tenant):
    """Edit a field only v2 covers, then store the payload-only v1 hash."""
    written = await write_event(
        tenant_id=tenant["tenant_id"], agent=AGENT, event="e", data={"x": 1}, session_id="s",
    )
    await pg_db.execute(
        "UPDATE events SET session_id = 'forged', checksum = $1 WHERE event_id = $2",
        compute_legacy_checksum("e", {"x": 1}), written["event_id"],
    )
    assert await _verify(tenant, written["event_id"]) == "mismatch"


async def test_verify_pages_cover_rows_sharing_a_timestamp(pg_db, tenant):
    ids = [
        (await write_event(tenant_id=tenant["tenant_id"], agent=AGENT, event="e", data={"n": n}))["event_id"]
        for n in range(5)
    ]
    await pg_db.execute(
        "UPDATE events SET timestamp = '2026-01-01T00:00:00Z' WHERE event_id = ANY($1::uuid[])", ids,
    )
    seen, before_seq = 0, None
    while True:
        page = await verify_events(
            AGENT, limit=2, before=None, after=None, before_seq=before_seq, tenant=tenant
        )
        seen += page["summary"]["checked"]
        before_seq = page["next_before_seq"]
        if before_seq is None:
            break
    assert seen == 5


# ── checksum_v2_cutoff (#307) ──────────────────────────────────────────────
#
# The cutoff says which rows may still carry the payload-only v1 checksum.
# ``pg_db`` has already run init_db() by the time a test sees it, so the
# upgrade itself needs its own throwaway database: schema applied, no
# init_db() yet.


@pytest.fixture
async def pg_before_init_db(monkeypatch):
    """A throwaway database as the previous image left it.

    ``db/schema.sql`` is applied (what Docker runs on first boot), then
    ``checksum_v2_cutoff`` is dropped: a database created before v2 has events
    and no cutoff yet, so the first v2 start is what records it.
    """
    import uuid
    from pathlib import Path
    from urllib.parse import urlsplit, urlunsplit

    import asyncpg
    import db.connection as connection

    root = Path(__file__).resolve().parents[1]
    admin_dsn = os.environ["ZIZKADB_TEST_DATABASE_URL"]
    database = f"zizkadb_test_{uuid.uuid4().hex[:12]}"
    parts = urlsplit(admin_dsn)
    dsn = urlunsplit(parts._replace(path=f"/{database}"))

    admin = await asyncpg.connect(admin_dsn)
    try:
        await admin.execute(f'CREATE DATABASE "{database}"')
        conn = await asyncpg.connect(dsn)
        try:
            await conn.execute((root / "db" / "schema.sql").read_text())
            await conn.execute("DROP TABLE checksum_v2_cutoff")
        finally:
            await conn.close()

        monkeypatch.setenv("DATABASE_URL", dsn)
        monkeypatch.setenv("DEPLOYMENT_MODE", "self_hosted")
        monkeypatch.setenv("EMBEDDINGS_ENABLED", "false")
        monkeypatch.setattr(connection, "_pg_pool", None)
        monkeypatch.setattr(connection, "_redis", None)
        yield dsn, connection
    finally:
        await connection.close_db()
        await admin.execute(f'DROP DATABASE IF EXISTS "{database}" WITH (FORCE)')
        await admin.close()


async def _seed_v1_rows(dsn, count):
    """Committed rows as the previous (v1) image wrote them: payload-only checksum."""
    import asyncpg

    conn = await asyncpg.connect(dsn)
    try:
        tenant_id = await conn.fetchval(
            "INSERT INTO tenants (name) VALUES ('acme') RETURNING tenant_id"
        )
        await conn.execute(
            "INSERT INTO agents (agent_id, tenant_id) VALUES ($1, $2)", AGENT, tenant_id
        )
        for n in range(count):
            await conn.execute(
                "INSERT INTO events (tenant_id, agent_id, event_type, data, checksum) "
                "VALUES ($1, $2, 'e', $3::jsonb, $4)",
                tenant_id,
                AGENT,
                json.dumps({"n": n}),
                compute_legacy_checksum("e", {"n": n}),
            )
        return tenant_id
    finally:
        await conn.close()


async def test_a_sequence_number_taken_before_init_db_verifies_as_legacy(pg_before_init_db):
    """#307: the cutoff must cover a write that had taken its sequence_no.

    The upgrade records the cutoff while an old-image write is between
    ``nextval`` and its commit. That row is invisible to the rows already in
    the table, so a cutoff derived from them lands below it and the verifier
    calls the row tampered for the life of the database.

    The row itself cannot be held open across ``init_db()`` here: its index
    build waits for any open transaction, so the test would deadlock rather
    than observe the upgrade. ``nextval`` is not transactional, so taking the
    number and committing the row after ``init_db()`` is the same state the
    sequence is in during a real in-flight write.
    """
    import asyncpg
    from services.checksum import verify_stored_checksum

    dsn, connection = pg_before_init_db
    tenant_id = await _seed_v1_rows(dsn, 3)

    allocator = await asyncpg.connect(dsn)
    try:
        sequence_no = await allocator.fetchval(
            "SELECT nextval(pg_get_serial_sequence('events', 'sequence_no'))"
        )
    finally:
        await allocator.close()

    await connection.init_db()

    writer = await asyncpg.connect(dsn)
    try:
        await writer.execute(
            "INSERT INTO events (tenant_id, agent_id, event_type, data, checksum, sequence_no) "
            "VALUES ($1, $2, 'e', $3::jsonb, $4, $5)",
            tenant_id,
            AGENT,
            json.dumps({"late": True}),
            compute_legacy_checksum("e", {"late": True}),
            sequence_no,
        )
    finally:
        await writer.close()

    pool = connection.get_pool()
    cutoff = await pool.fetchval("SELECT legacy_until_seq FROM checksum_v2_cutoff")
    row = await pool.fetchrow("SELECT * FROM events WHERE sequence_no = $1", sequence_no)

    assert cutoff >= sequence_no
    assert verify_stored_checksum(row, cutoff)["status"] == "valid_legacy"


async def test_the_cutoff_predicate_accepts_v1_at_the_cutoff_and_not_above(pg_db, tenant):
    """Pin both sides of ``sequence_no <= legacy_until_seq``."""
    from services.checksum import verify_stored_checksum

    rows = []
    for n in range(2):
        written = await write_event(
            tenant_id=tenant["tenant_id"], agent=AGENT, event="e", data={"n": n}
        )
        await pg_db.execute(
            "UPDATE events SET checksum = $1 WHERE event_id = $2",
            compute_legacy_checksum("e", {"n": n}),
            written["event_id"],
        )
        rows.append(
            await pg_db.fetchrow("SELECT * FROM events WHERE event_id = $1", written["event_id"])
        )

    at_cutoff, above = sorted(rows, key=lambda r: r["sequence_no"])
    assert verify_stored_checksum(at_cutoff, at_cutoff["sequence_no"])["status"] == "valid_legacy"
    assert verify_stored_checksum(above, at_cutoff["sequence_no"])["status"] == "mismatch"


async def test_a_later_start_neither_lowers_nor_raises_the_cutoff(pg_db, tenant):
    """The cutoff is recorded once: a restart must not move it either way."""
    import db.connection as connection

    before = await pg_db.fetchval("SELECT legacy_until_seq FROM checksum_v2_cutoff")
    for n in range(3):
        await write_event(tenant_id=tenant["tenant_id"], agent=AGENT, event="e", data={"n": n})

    await connection.init_db()

    after = await connection.get_pool().fetchval("SELECT legacy_until_seq FROM checksum_v2_cutoff")
    assert after == before


async def test_the_diagnostic_lists_only_the_v1_row_above_the_cutoff(pg_db, tenant):
    """``scripts/check_checksum_cutoff.py``: the upgrade artifact, not a v2 row."""
    from services.checksum import find_legacy_above_cutoff

    legacy = await write_event(tenant_id=tenant["tenant_id"], agent=AGENT, event="e", data={"x": 1})
    modern = await write_event(tenant_id=tenant["tenant_id"], agent=AGENT, event="e", data={"y": 2})
    await pg_db.execute(
        "UPDATE events SET checksum = $1 WHERE event_id = $2",
        compute_legacy_checksum("e", {"x": 1}),
        legacy["event_id"],
    )
    # The cutoff was recorded after these rows were written, which is the
    # upgrade window the diagnostic looks at.
    await pg_db.execute("UPDATE checksum_v2_cutoff SET recorded_at = NOW() + interval '1 second'")

    statuses = {row["event_id"]: row["status"] for row in await find_legacy_above_cutoff(pg_db)}
    assert statuses[str(legacy["event_id"])] == "legacy_above_cutoff"
    assert statuses[str(modern["event_id"])] == "valid"
