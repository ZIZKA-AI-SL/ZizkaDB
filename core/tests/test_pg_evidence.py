"""Evidence bundles on real Postgres, checked by the standalone verifier.

Each attack is made directly in the database, as someone with database access
would. The verifier only sees the exported file; the server's own check
(verify_chain) is run alongside so the two are known to agree.
"""

import importlib.util
from pathlib import Path

import httpx
import pytest

from api.deps import get_tenant
from api.memory import ForgetRequest, forget
from main import app
from services import anchoring
from services.audit_chain import compute_chain_hash, verify_chain
from services.checksum import compute_row_checksum_v2
from services.event_write import write_event
from tests.local_tsa import LocalTsa, openssl_available

pytestmark = pytest.mark.postgres
needs_openssl = pytest.mark.skipif(not openssl_available(), reason="openssl CLI not installed")

_PATH = Path(__file__).resolve().parents[2] / "verifier" / "zizkadb_verify.py"
_spec = importlib.util.spec_from_file_location("zizkadb_verify", _PATH)
zv = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(zv)

AGENT = "claims-bot"


async def _tenant(pool) -> str:
    return str(await pool.fetchval("INSERT INTO tenants (name) VALUES ('Acme') RETURNING tenant_id"))


async def _write(tenant, users):
    return [await write_event(tenant_id=tenant, agent=AGENT, event="decision",
                              data={"user": u, "note": "Café über"}, metadata={"model": "m1"})
            for u in users]


async def _export(tenant, tmp_path, name="bundle.ndjson", **params) -> Path:
    app.dependency_overrides[get_tenant] = lambda: {"tenant_id": tenant, "user_id": "u1", "auth": "dashboard"}
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://t"
        ) as c:
            r = await c.get("/v1/compliance/evidence", params={"agent": AGENT, **params})
    finally:
        app.dependency_overrides.clear()
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/x-ndjson")
    path = tmp_path / name
    path.write_bytes(r.content)
    return path


def _check(path: Path, tsa=None, **kw) -> dict:
    if tsa is not None:
        kw.update(ca=str(tsa.ca), untrusted=str(tsa.dir / "tsa.crt"))
    return zv.verify(zv.read_bundle(str(path)), **kw)


def _kinds(result) -> set:
    return {p["problem"] for p in result["problems"]}


async def _rebuild_from(pool, tenant, seq):
    """Recompute every link after ``seq`` and the recorded head: what someone
    with write access does to hide a change. Returns the new head."""
    prev = await pool.fetchval(
        """SELECT chain_hash FROM events WHERE tenant_id = $1 AND agent_id = $2 AND sequence_no < $3
           ORDER BY sequence_no DESC LIMIT 1""", tenant, AGENT, seq)
    rows = await pool.fetch(
        """SELECT event_id, tenant_id, agent_id, timestamp, event_type, data, parent_event_id, session_id,
                  sequence_no, metadata FROM events
           WHERE tenant_id = $1 AND agent_id = $2 AND sequence_no >= $3 ORDER BY sequence_no""", tenant, AGENT, seq)
    for r in rows:
        checksum = compute_row_checksum_v2(r)
        prev = compute_chain_hash(prev, checksum)
        await pool.execute("UPDATE events SET checksum = $1, chain_hash = $2 WHERE event_id = $3",
                           checksum, prev, r["event_id"])
    last = rows[-1]["sequence_no"]
    await pool.execute("UPDATE agents SET chain_head_seq = $1, chain_head_hash = $2 WHERE tenant_id = $3",
                       last, prev, tenant)
    return last, prev


@needs_openssl
async def test_an_erased_and_anchored_record_verifies_offline(pg_db, tmp_path):
    tenant = await _tenant(pg_db)
    await _write(tenant, ["anna", "ben", "anna", "carl"])
    tsa = LocalTsa(tmp_path)
    await anchoring.anchor_once(pg_db, "http://tsa.test", stamp=tsa.stamp)
    await forget(ForgetRequest(filter_key="user", filter_value="anna"), tenant={"tenant_id": tenant, "agent_id": AGENT})

    path = await _export(tenant, tmp_path)
    assert "anna" not in path.read_text()  # erased content is not in the evidence
    result = _check(path, tsa)
    assert result["verified"], result["problems"]
    s = result["summary"]
    # Two kept events, and this export's own record (data_exported).
    assert (s["events"], s["tombstones"], s["receipts"]) == (3, 2, 1)
    exported = [line for line in path.read_text().splitlines() if '"data_exported"' in line]
    assert len(exported) == 1 and '"export":"evidence"' in exported[0].replace(" ", "")
    assert [e["erased"] for e in s["erasures"]] == [2] and s["erasures"][0]["valid"]
    assert s["anchors"][0]["signature"] == "valid" and s["anchors"][0]["gen_time"]
    # The anchored link (#4) was erased later: its tombstone keeps the link.
    assert s["anchored_through"]["signature"] == "valid"
    assert s["links_after_newest_anchor"] == 2  # the receipt and the export record
    assert (await verify_chain(pg_db, tenant, AGENT))["intact"]


async def test_without_content_the_bundle_holds_no_personal_data(pg_db, tmp_path):
    tenant = await _tenant(pg_db)
    await _write(tenant, ["dora", "emil"])
    path = await _export(tenant, tmp_path, include_content="false")
    text = path.read_text()
    assert "dora" not in text and "Café" not in text and '"data"' not in text
    result = _check(path)
    assert result["verified"] and result["summary"]["checksums_recomputed"] == 0


async def test_an_edit_in_place_is_found(pg_db, tmp_path):
    tenant = await _tenant(pg_db)
    written = await _write(tenant, ["a", "b", "c"])
    await pg_db.execute("""UPDATE events SET data = '{"user": "z"}' WHERE event_id = $1""", written[1]["event_id"])
    result = _check(await _export(tenant, tmp_path))
    assert "checksum_mismatch" in _kinds(result)
    assert not (await verify_chain(pg_db, tenant, AGENT))["intact"]


@needs_openssl
async def test_a_rebuilt_history_is_found_by_the_trusted_timestamp(pg_db, tmp_path):
    tenant = await _tenant(pg_db)
    written = await _write(tenant, ["a", "b", "c", "d"])
    tsa = LocalTsa(tmp_path)
    await anchoring.anchor_once(pg_db, "http://tsa.test", stamp=tsa.stamp)
    await _write(tenant, ["e"])

    # Change event #2 and rebuild every later link and the head.
    await pg_db.execute("""UPDATE events SET data = '{"user": "z"}' WHERE event_id = $1""", written[1]["event_id"])
    await _rebuild_from(pg_db, tenant, written[1]["sequence_no"])

    # The server's own check is fooled without an anchor passed in...
    assert (await verify_chain(pg_db, tenant, AGENT))["intact"]
    # ...the offline check is not: the stamped link is gone.
    result = _check(await _export(tenant, tmp_path), tsa)
    assert _kinds(result) == {"anchor_mismatch"}


async def test_without_anchors_a_rebuild_is_found_only_against_a_head_you_kept(pg_db, tmp_path):
    tenant = await _tenant(pg_db)
    written = await _write(tenant, ["a", "b", "c"])
    before = await _export(tenant, tmp_path, "before.ndjson")
    await pg_db.execute("""UPDATE events SET data = '{"user": "z"}' WHERE event_id = $1""", written[1]["event_id"])
    await _rebuild_from(pg_db, tenant, written[1]["sequence_no"])

    after = await _export(tenant, tmp_path, "after.ndjson")
    alone = _check(after)
    assert alone["verified"]  # consistent: no anchor and no kept head to compare with
    assert any("No trusted timestamps" in n for n in alone["notes"])
    heads = zv.heads_from_previous(str(before), AGENT, tenant)
    assert "known_head_mismatch" in _kinds(_check(after, known_heads=heads))


@needs_openssl
async def test_a_restored_backup_is_found_against_the_previous_bundle(pg_db, tmp_path):
    tenant = await _tenant(pg_db)
    await _write(tenant, ["a", "b"])
    tsa = LocalTsa(tmp_path)
    await anchoring.anchor_once(pg_db, "http://tsa.test", stamp=tsa.stamp)
    newer = await _write(tenant, ["c", "d"])
    await anchoring.anchor_once(pg_db, "http://tsa.test", stamp=tsa.stamp)
    previous = await _export(tenant, tmp_path, "previous.ndjson")

    # A restore to the state after the first anchor: the newer events, their
    # anchor and the head go back together, as they would with a backup.
    newest_anchor = await pg_db.fetchval("SELECT anchor_id FROM chain_anchor_leaves ORDER BY sequence_no DESC LIMIT 1")
    await pg_db.execute("DELETE FROM chain_anchors WHERE anchor_id = $1", newest_anchor)
    head = await pg_db.fetchrow("SELECT sequence_no, chain_hash FROM chain_anchor_leaves")
    # Everything after it goes: the newer events and the record of the export.
    assert newer[0]["sequence_no"] > head["sequence_no"]
    await pg_db.execute("DELETE FROM events WHERE sequence_no > $1", head["sequence_no"])
    await pg_db.execute("UPDATE agents SET chain_head_seq = $1, chain_head_hash = $2",
                        head["sequence_no"], head["chain_hash"])

    after = await _export(tenant, tmp_path, "after.ndjson")
    assert _check(after, tsa)["verified"]  # on its own the restored state is consistent
    heads = zv.heads_from_previous(str(previous), AGENT, tenant)
    # This export was recorded after the restore, so the chain goes on past the
    # lost head: the head is missing rather than ahead of the chain.
    assert _kinds(_check(after, tsa, known_heads=heads)) == {"known_head_mismatch"}

    # Before anything is written after the restore, the chain simply ends
    # before the lost head.
    bundle = zv.read_bundle(str(after))
    bundle["rows"] = [r for r in bundle["rows"] if r["sequence_no"] <= head["sequence_no"]]
    bundle["header"]["recorded_head"] = {"sequence_no": head["sequence_no"], "chain_hash": head["chain_hash"]}
    assert {p["problem"] for p in zv.verify(bundle, known_heads=heads)["problems"]} == {"history_rolled_back"}


async def test_a_removed_erasure_receipt_is_found(pg_db, tmp_path):
    tenant = await _tenant(pg_db)
    await _write(tenant, ["anna", "ben", "anna"])
    await forget(ForgetRequest(filter_key="user", filter_value="anna"), tenant={"tenant_id": tenant, "agent_id": AGENT})
    await pg_db.execute("DELETE FROM event_tombstones WHERE reason = 'erasure_receipt'")
    result = _check(await _export(tenant, tmp_path))
    assert {"receipt_missing", "head_mismatch"} <= _kinds(result)
    assert not (await verify_chain(pg_db, tenant, AGENT))["intact"]


async def test_another_accounts_agent_is_not_exported(pg_db, tmp_path):
    tenant = await _tenant(pg_db)
    other = await _tenant(pg_db)
    await _write(other, ["secret"])
    path = await _export(tenant, tmp_path)
    assert "secret" not in path.read_text()
    assert zv.read_bundle(str(path))["rows"] == []
