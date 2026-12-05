"""Anchor agents' chain heads with trusted timestamps.

The hash chain (services/audit_chain.py) shows that nothing was changed
*after* a head someone recorded. Anchoring records the heads for you, outside
ZizkaDB: every pass collects each agent's newest link that is not anchored
yet, builds a Merkle tree over them and asks an RFC 3161 Time-Stamping
Authority to sign the root (services/timestamping.py). Rewriting an agent's
history would then need a new token from the TSA for an old time, which the
TSA will not give.

Only the 32-byte root leaves ZizkaDB. Each agent's leaf is stored with its
inclusion proof, so the evidence for one account never needs another
account's leaves: the sibling hashes reveal nothing.

Leaf = SHA-256(0x00 || "zizkadb-anchor-v1\\n<tenant>\\n<agent>\\n<sequence_no>\\n<chain_hash>")
Node = SHA-256(0x01 || left || right); an odd node at the end of a level moves up as is.
(Domain separation as in RFC 6962.)

Off unless ``TSA_URL`` is set. ``ANCHOR_INTERVAL_SECONDS`` (default 3600) sets
how often. Use a qualified TSA (eIDAS) for evidence with legal presumption of
accuracy in the EU.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os

from services.timestamping import TimestampError, request_timestamp, tsa_url

log = logging.getLogger(__name__)

ANCHOR_LOCK_ID = 7_301_884_223
LEAF_PREFIX = "zizkadb-anchor-v1"
MAX_LEAVES = 100_000


def leaf_hash(tenant_id: str, agent_id: str, sequence_no: int, chain_hash: str) -> bytes:
    data = f"{LEAF_PREFIX}\n{tenant_id}\n{agent_id}\n{int(sequence_no)}\n{chain_hash}".encode()
    return hashlib.sha256(b"\x00" + data).digest()


def _node(left: bytes, right: bytes) -> bytes:
    return hashlib.sha256(b"\x01" + left + right).digest()


def merkle(leaves: list[bytes]) -> tuple[bytes, list[list[dict]]]:
    """The root and, for each leaf, its proof: [{"side": "L"|"R", "hash": hex}, ...]."""
    if not leaves:
        raise ValueError("no leaves")
    proofs: list[list[dict]] = [[] for _ in leaves]
    # positions[i] = index of leaf i's ancestor in the current level
    positions = list(range(len(leaves)))
    level = list(leaves)
    while len(level) > 1:
        nxt = []
        for i in range(0, len(level), 2):
            nxt.append(_node(level[i], level[i + 1]) if i + 1 < len(level) else level[i])
        for leaf, pos in enumerate(positions):
            sibling = pos ^ 1
            if sibling < len(level):
                proofs[leaf].append({
                    "side": "L" if sibling < pos else "R",
                    "hash": level[sibling].hex(),
                })
            positions[leaf] = pos // 2
        level = nxt
    return level[0], proofs


def root_from_proof(leaf: bytes, proof: list[dict]) -> bytes:
    h = leaf
    for step in proof:
        sib = bytes.fromhex(step["hash"])
        h = _node(sib, h) if step["side"] == "L" else _node(h, sib)
    return h


async def pending_heads(pool, limit: int = MAX_LEAVES) -> list:
    """Each agent's recorded head, unless that exact link is anchored already."""
    return await pool.fetch(
        """
        SELECT a.tenant_id, a.agent_id, a.chain_head_seq AS sequence_no,
               a.chain_head_hash AS chain_hash
        FROM agents a
        WHERE a.chain_head_seq IS NOT NULL AND a.chain_head_hash IS NOT NULL
          AND NOT EXISTS (
              SELECT 1 FROM chain_anchor_leaves l
              WHERE l.tenant_id = a.tenant_id AND l.agent_id = a.agent_id
                AND l.sequence_no = a.chain_head_seq
          )
        ORDER BY a.tenant_id, a.agent_id COLLATE "C"
        LIMIT $1
        """,
        limit,
    )


async def anchor_once(pool, url: str, *, stamp=request_timestamp) -> dict | None:
    """Anchor every pending head under one timestamp; None when nothing changed."""
    heads = await pending_heads(pool)
    if not heads:
        return None
    leaves = [
        leaf_hash(str(h["tenant_id"]), h["agent_id"], h["sequence_no"], h["chain_hash"])
        for h in heads
    ]
    root, proofs = merkle(leaves)
    ts = await stamp(root, url)
    async with pool.acquire() as conn:
        async with conn.transaction():
            anchor_id = await conn.fetchval(
                """
                INSERT INTO chain_anchors (root, tsa_url, token, gen_time, serial, policy, leaf_count)
                VALUES ($1, $2, $3, $4, $5, $6, $7)
                RETURNING anchor_id
                """,
                root.hex(), url, ts.token, ts.gen_time, str(ts.serial), ts.policy, len(leaves),
            )
            await conn.executemany(
                """
                INSERT INTO chain_anchor_leaves
                    (anchor_id, tenant_id, agent_id, sequence_no, chain_hash, leaf_index, proof)
                SELECT $1::uuid, $2::uuid, $3::varchar, $4::bigint, $5::varchar, $6::int, $7::jsonb
                WHERE EXISTS (SELECT 1 FROM agents WHERE tenant_id = $2::uuid AND agent_id = $3::varchar)
                ON CONFLICT DO NOTHING
                """,
                [
                    (anchor_id, h["tenant_id"], h["agent_id"], h["sequence_no"], h["chain_hash"],
                     i, json.dumps(proofs[i]))
                    for i, h in enumerate(heads)
                ],
            )
    return {"anchor_id": str(anchor_id), "leaves": len(leaves), "root": root.hex(),
            "gen_time": ts.gen_time.isoformat()}


async def run_once(pool) -> dict | None:
    url = tsa_url()
    if not url:
        return None
    async with pool.acquire() as lock_conn:
        if not await lock_conn.fetchval("SELECT pg_try_advisory_lock($1)", ANCHOR_LOCK_ID):
            return None
        try:
            result = await anchor_once(pool, url)
        finally:
            await lock_conn.execute("SELECT pg_advisory_unlock($1)", ANCHOR_LOCK_ID)
    if result:
        log.info("Anchored %s chain heads at %s", result["leaves"], result["gen_time"])
    return result


async def anchoring_loop(get_pool) -> None:
    if not tsa_url():
        log.info("Chain anchoring is off (TSA_URL not set)")
        return
    interval = max(int(os.getenv("ANCHOR_INTERVAL_SECONDS", "3600")), 60)
    while True:
        try:
            await run_once(get_pool())
        except asyncio.CancelledError:
            raise
        except TimestampError as e:
            log.warning("Chain anchoring: %s; retrying next interval", e)
        except Exception:
            log.exception("Chain anchoring failed; retrying next interval")
        await asyncio.sleep(interval)


async def anchors_for_agent(conn, tenant_id: str, agent_id: str, *, limit: int = 200) -> list:
    return await conn.fetch(
        """
        SELECT a.anchor_id, a.root, a.tsa_url, a.gen_time, a.serial, a.policy,
               l.sequence_no, l.chain_hash, l.leaf_index, l.proof
        FROM chain_anchor_leaves l JOIN chain_anchors a USING (anchor_id)
        WHERE l.tenant_id = $1::uuid AND l.agent_id = $2
        ORDER BY l.sequence_no DESC
        LIMIT $3
        """,
        tenant_id, agent_id, limit,
    )
