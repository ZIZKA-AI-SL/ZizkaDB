"""Tamper-detection experiment for ZizkaDB 1.0, run inside the all-in-one container.

Each attack is applied directly in Postgres (as a database writer would), the
chain is verified through the public API (GET /v1/events/chain), and the
agent's rows are restored from a snapshot before the next trial.

Usage (inside the container, as the postgres OS user):
    python attacks.py <trials-per-attack> <seed>
Prints one JSON line per attack with detection counts and problem kinds.
"""
import asyncio
import hashlib
import json
import random
import sys
import time
import urllib.request
from collections import Counter

import asyncpg

sys.path.insert(0, "/app/api")
from services.checksum import compute_row_checksum_v2  # noqa: E402

AG = "support-bot"
API = "http://127.0.0.1:8000"
HDR = {"Authorization": "Bearer zizkadb_dev_local", "Content-Type": "application/json"}


def api(method, path, body=None):
    req = urllib.request.Request(API + path, method=method, headers=HDR,
                                 data=json.dumps(body).encode() if body is not None else None)
    with urllib.request.urlopen(req) as r:
        return json.load(r)


def verify(after=None):
    q = f"/v1/events/chain?agent={AG}"
    if after:
        q += f"&after_seq={after['sequence_no']}&anchor={after['chain_hash']}"
    try:
        return api("GET", q)
    except urllib.error.HTTPError as e:  # an anchor that no longer matches may be refused
        return {"intact": False, "problems": [{"problem": f"http_{e.code}"}], "summary": {}, "http_error": e.read().decode()[:200]}


def link(prev, checksum):
    return hashlib.sha256(f"{prev or ''}:{checksum}".encode()).hexdigest()


async def snapshot(c):
    await c.execute("DROP TABLE IF EXISTS bak_events, bak_tomb, bak_agent")
    await c.execute("CREATE TABLE bak_events AS SELECT * FROM events WHERE agent_id=$1", AG)
    await c.execute("CREATE TABLE bak_tomb AS SELECT * FROM event_tombstones WHERE agent_id=$1", AG)
    await c.execute("CREATE TABLE bak_agent AS SELECT * FROM agents WHERE agent_id=$1", AG)


async def restore(c):
    async with c.transaction():
        await c.execute("DELETE FROM events WHERE agent_id=$1", AG)
        await c.execute("INSERT INTO events SELECT * FROM bak_events")
        await c.execute("DELETE FROM event_tombstones WHERE agent_id=$1", AG)
        await c.execute("ALTER TABLE event_tombstones DISABLE TRIGGER trg_tombstone_checksum")
        await c.execute("INSERT INTO event_tombstones SELECT * FROM bak_tomb")
        await c.execute("ALTER TABLE event_tombstones ENABLE TRIGGER trg_tombstone_checksum")
        await c.execute("UPDATE agents a SET chain_head_seq=b.chain_head_seq, chain_head_hash=b.chain_head_hash FROM bak_agent b WHERE a.agent_id=b.agent_id")
        await c.execute("DELETE FROM chain_head_breaks WHERE agent_id=$1", AG)


async def rows(c):
    return await c.fetch("SELECT * FROM events WHERE agent_id=$1 ORDER BY sequence_no", AG)


async def recompute_from(c, start_seq):
    """Recompute every link from start_seq on, as an attacker hiding a change would."""
    prev = await c.fetchval("SELECT chain_hash FROM events WHERE agent_id=$1 AND sequence_no<$2 ORDER BY sequence_no DESC LIMIT 1", AG, start_seq)
    for r in await c.fetch("SELECT event_id, checksum FROM events WHERE agent_id=$1 AND sequence_no>=$2 ORDER BY sequence_no", AG, start_seq):
        prev = link(prev, r["checksum"])
        await c.execute("UPDATE events SET chain_hash=$1 WHERE event_id=$2", prev, r["event_id"])
    return prev


async def set_head(c):
    r = await c.fetchrow("SELECT sequence_no, chain_hash FROM events WHERE agent_id=$1 ORDER BY sequence_no DESC LIMIT 1", AG)
    await c.execute("UPDATE agents SET chain_head_seq=$1, chain_head_hash=$2 WHERE agent_id=$3", r["sequence_no"], r["chain_hash"], AG)


def middle(rs):
    return rs[random.randint(10, len(rs) - 11)]


# Each attack returns the anchor to verify against (None = plain verify).
async def a_edit(c, rs, anchor):
    r = middle(rs)
    await c.execute("UPDATE events SET data = data || '{\"outcome\":\"approved\"}' WHERE event_id=$1", r["event_id"])


async def a_edit_checksum(c, rs, anchor):
    r = middle(rs)
    await c.execute("UPDATE events SET data = data || '{\"outcome\":\"approved\"}' WHERE event_id=$1", r["event_id"])
    row = await c.fetchrow("SELECT * FROM events WHERE event_id=$1", r["event_id"])
    await c.execute("UPDATE events SET checksum=$1 WHERE event_id=$2", compute_row_checksum_v2(dict(row)), r["event_id"])


async def a_edit_checksum_own_link(c, rs, anchor):
    r = middle(rs)
    await c.execute("UPDATE events SET data = data || '{\"outcome\":\"approved\"}' WHERE event_id=$1", r["event_id"])
    row = await c.fetchrow("SELECT * FROM events WHERE event_id=$1", r["event_id"])
    cs = compute_row_checksum_v2(dict(row))
    prev = await c.fetchval("SELECT chain_hash FROM events WHERE agent_id=$1 AND sequence_no<$2 ORDER BY sequence_no DESC LIMIT 1", AG, r["sequence_no"])
    await c.execute("UPDATE events SET checksum=$1, chain_hash=$2 WHERE event_id=$3", cs, link(prev, cs), r["event_id"])


async def a_delete(c, rs, anchor):
    await c.execute("DELETE FROM events WHERE event_id=$1", middle(rs)["event_id"])


async def a_swap(c, rs, anchor):
    i = rs.index(middle(rs))
    x, y = rs[i], rs[i + 1]
    await c.execute("UPDATE events SET sequence_no=-1 WHERE event_id=$1", x["event_id"])
    await c.execute("UPDATE events SET sequence_no=$1 WHERE event_id=$2", x["sequence_no"], y["event_id"])
    await c.execute("UPDATE events SET sequence_no=$1 WHERE event_id=$2", y["sequence_no"], x["event_id"])


async def a_forged_tombstone(c, rs, anchor):
    r = middle(rs)
    await c.execute("""INSERT INTO event_tombstones (tenant_id, agent_id, event_id, sequence_no, chain_hash, checksum, reason, deleted_at)
                       SELECT tenant_id, agent_id, event_id, sequence_no, chain_hash, checksum, 'forget', now() FROM events WHERE event_id=$1""", r["event_id"])
    await c.execute("DELETE FROM events WHERE event_id=$1", r["event_id"])


async def a_delete_tail(c, rs, anchor):
    await c.execute("DELETE FROM events WHERE event_id=$1", rs[-1]["event_id"])


async def a_delete_tail_rollback_head(c, rs, anchor):
    await c.execute("DELETE FROM events WHERE event_id=$1", rs[-1]["event_id"])
    await set_head(c)


async def a_append_fabricated(c, rs, anchor):
    last = rs[-1]
    row = dict(last)
    row["event_id"] = __import__("uuid").uuid4()
    row["sequence_no"] = last["sequence_no"] + 1
    row["data"] = json.dumps({"outcome": "approved", "fabricated": True})
    row["parent_event_id"] = None
    cs = compute_row_checksum_v2(row)
    await c.execute("""INSERT INTO events (event_id, tenant_id, agent_id, timestamp, event_type, data, parent_event_id, session_id, sequence_no, metadata, checksum, chain_hash)
                       VALUES ($1,$2,$3,$4,$5,$6::jsonb,$7,$8,$9,$10::jsonb,$11,$12)""",
                    row["event_id"], row["tenant_id"], AG, row["timestamp"], row["event_type"], row["data"], None, row["session_id"],
                    row["sequence_no"], row["metadata"], cs, link(last["chain_hash"], cs))
    await set_head(c)


async def a_rewrite_suffix(c, rs, anchor):
    r = middle(rs)
    await c.execute("DELETE FROM events WHERE event_id=$1", r["event_id"])
    await recompute_from(c, r["sequence_no"])
    await set_head(c)


ATTACKS = [
    ("edit content", a_edit, False),
    ("edit content, recompute checksum", a_edit_checksum, False),
    ("edit content, recompute checksum and own link", a_edit_checksum_own_link, False),
    ("delete an event in the middle", a_delete, False),
    ("swap two adjacent events", a_swap, False),
    ("delete an event, forge a tombstone", a_forged_tombstone, False),
    ("delete the newest event, head left", a_delete_tail, False),
    ("delete the newest event, roll back head", a_delete_tail_rollback_head, False),
    ("delete the newest event, roll back head (anchored)", a_delete_tail_rollback_head, True),
    ("append a fabricated event with valid links", a_append_fabricated, False),
    ("delete an event, recompute later links and head", a_rewrite_suffix, False),
    ("delete an event, recompute later links and head (anchored)", a_rewrite_suffix, True),
]


async def main(trials, seed):
    random.seed(seed)
    c = await asyncpg.connect(host="/var/run/postgresql", database="zizkadb", user="postgres")
    assert verify()["intact"], "chain must start intact"
    await snapshot(c)
    anchor = verify()["chain_head"]
    for name, fn, anchored in ATTACKS:
        detected, kinds, counted, ms = 0, Counter(), Counter(), []
        for _ in range(trials):
            rs = await rows(c)
            await fn(c, rs, anchor)
            t0 = time.perf_counter()
            res = verify(anchor if anchored else None)
            ms.append((time.perf_counter() - t0) * 1000)
            if not res["intact"]:
                detected += 1
            kinds.update(p["problem"] for p in res.get("problems", []))
            s = res.get("summary") or {}
            for k in ("unsealed_tombstones", "stale_head"):
                if s.get(k):
                    counted[k] += 1
            await restore(c)
        assert verify()["intact"], f"restore failed after {name}"
        print(json.dumps({"attack": name, "anchored": anchored, "trials": trials, "detected": detected,
                          "problems": dict(kinds), "flagged_in_summary": dict(counted),
                          "verify_ms_median": round(sorted(ms)[len(ms) // 2], 1)}), flush=True)

    # Lawful erasure through the API must never be reported as tampering.
    ok = 0
    for i in range(trials):
        api("DELETE", "/v1/memory/forget", {"filter_key": "subject_id", "filter_value": f"cust-{i % 100}", "field": "metadata"})
        ok += verify()["intact"]
        await restore(c)
    print(json.dumps({"attack": "lawful erasure through the API (control)", "trials": trials, "reported_intact": ok}), flush=True)
    await c.execute("DROP TABLE IF EXISTS bak_events, bak_tomb, bak_agent")
    await c.close()


asyncio.run(main(int(sys.argv[1]), int(sys.argv[2])))
