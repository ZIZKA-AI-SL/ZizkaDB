"""Evidence bundle: everything an auditor needs to check one agent's record offline.

``GET /v1/compliance/evidence?agent=`` streams it as NDJSON; the standalone
verifier (``verifier/zizkadb_verify.py``, standard library only) recomputes
every checksum, link, erasure receipt and Merkle proof from it, and checks the
Time-Stamping Authority's signatures with ``openssl``. Nothing in the check
asks ZizkaDB whether the record is intact, so the auditor trusts only the
maths and the TSA, not the operator.

Lines, in this order:

- ``header``: format, tenant, agent, export time, the cutoffs the chain rules
  depend on, and the head the write path recorded.
- ``event`` and ``tombstone`` rows, merged in ``sequence_no`` order (receipts
  are tombstones with ``reason = "erasure_receipt"``).
- ``head_break``: discrepancies the write path recorded (ADR-009 H5).
- ``anchor``: each trusted timestamp over this agent's chain, with its Merkle
  proof and the TSA's signed token (base64 DER).
- ``end``: counts, so a cut-off file is detected.

All lines are read in one read-only, repeatable-read transaction: one snapshot,
so an erasure or write during the export cannot leave a half-applied state.

With ``include_content=False`` event lines carry no ``data`` or ``metadata``:
the bundle holds no personal data, and the verifier checks the links and
receipts from the stored checksums but cannot recompute those checksums.
"""

from __future__ import annotations

import base64
import json
from datetime import datetime, timezone
from typing import Any, AsyncIterator

from services.audit_chain import RECEIPT_REASON
from services.checksum import fetch_legacy_cutoff

FORMAT = "zizkadb-evidence"
FORMAT_VERSION = 1
PAGE = 2000


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _json(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


def _line(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n"


async def evidence_lines(
    pool, tenant_id: str, agent_id: str, *, include_content: bool = True
) -> AsyncIterator[str]:
    async with pool.acquire() as conn:
        async with conn.transaction(isolation="repeatable_read", readonly=True):
            head = await conn.fetchrow(
                "SELECT chain_head_seq, chain_head_hash FROM agents WHERE tenant_id = $1 AND agent_id = $2",
                tenant_id, agent_id,
            )
            yield _line({
                "type": "header",
                "format": FORMAT,
                "version": FORMAT_VERSION,
                "tenant_id": str(tenant_id),
                "agent": agent_id,
                "exported_at": _iso(datetime.now(timezone.utc)),
                "content": include_content,
                "legacy_until_seq": await fetch_legacy_cutoff(conn),
                "tombstone_checksum_since": _iso(
                    await conn.fetchval("SELECT since FROM tombstone_checksum_cutoff")
                ),
                "tombstone_receipt_since": _iso(
                    await conn.fetchval("SELECT since FROM tombstone_receipt_cutoff")
                ),
                "recorded_head": (
                    {"sequence_no": head["chain_head_seq"], "chain_hash": head["chain_head_hash"]}
                    if head is not None and head["chain_head_seq"] is not None else None
                ),
            })

            counts = {"events": 0, "tombstones": 0, "head_breaks": 0, "anchors": 0}
            cursor = 0
            while True:
                rows = await conn.fetch(
                    # Each side limited on its own index first (see verify_chain).
                    """
                    (SELECT 'event' AS kind, event_id, timestamp AS at, event_type, data, metadata,
                            parent_event_id, session_id, sequence_no, checksum, chain_hash,
                            NULL AS reason, NULL::uuid AS receipt_id, NULL::int AS erased_count
                     FROM events
                     WHERE tenant_id = $1 AND agent_id = $2 AND sequence_no > $3
                     ORDER BY sequence_no
                     LIMIT $4)
                    UNION ALL
                    (SELECT 'tombstone', event_id, deleted_at, NULL, NULL, NULL, NULL, NULL,
                            sequence_no, checksum, chain_hash, reason, receipt_id, erased_count
                     FROM event_tombstones
                     WHERE tenant_id = $1 AND agent_id = $2 AND sequence_no > $3
                     ORDER BY sequence_no
                     LIMIT $4)
                    ORDER BY sequence_no
                    LIMIT $4
                    """,
                    tenant_id, agent_id, cursor, PAGE,
                )
                for r in rows:
                    if r["kind"] == "event":
                        counts["events"] += 1
                        line = {
                            "type": "event",
                            "event_id": str(r["event_id"]),
                            "sequence_no": r["sequence_no"],
                            "timestamp": _iso(r["at"]),
                            "event_type": r["event_type"],
                            "parent_event_id": str(r["parent_event_id"]) if r["parent_event_id"] else None,
                            "session_id": r["session_id"],
                            "checksum": r["checksum"],
                            "chain_hash": r["chain_hash"],
                        }
                        if include_content:
                            line["data"] = _json(r["data"])
                            line["metadata"] = _json(r["metadata"])
                    else:
                        counts["tombstones"] += 1
                        line = {
                            "type": "tombstone",
                            "event_id": str(r["event_id"]),
                            "sequence_no": r["sequence_no"],
                            "deleted_at": _iso(r["at"]),
                            "reason": r["reason"],
                            "receipt_id": str(r["receipt_id"]) if r["receipt_id"] else None,
                            "erased_count": r["erased_count"] if r["reason"] == RECEIPT_REASON else None,
                            "checksum": r["checksum"],
                            "chain_hash": r["chain_hash"],
                        }
                    yield _line(line)
                if len(rows) < PAGE:
                    break
                cursor = rows[-1]["sequence_no"]

            for b in await conn.fetch(
                """
                SELECT expected_seq, expected_hash, found_seq, found_hash, detected_at
                FROM chain_head_breaks WHERE tenant_id = $1 AND agent_id = $2
                ORDER BY expected_seq
                """,
                tenant_id, agent_id,
            ):
                counts["head_breaks"] += 1
                yield _line({
                    "type": "head_break",
                    "expected_seq": b["expected_seq"],
                    "expected_hash": b["expected_hash"],
                    "found_seq": b["found_seq"],
                    "found_hash": b["found_hash"],
                    "detected_at": _iso(b["detected_at"]),
                })

            for a in await conn.fetch(
                """
                SELECT a.anchor_id, a.root, a.tsa_url, a.token, a.gen_time, a.serial,
                       l.sequence_no, l.chain_hash, l.proof
                FROM chain_anchor_leaves l JOIN chain_anchors a USING (anchor_id)
                WHERE l.tenant_id = $1 AND l.agent_id = $2
                ORDER BY l.sequence_no
                """,
                tenant_id, agent_id,
            ):
                counts["anchors"] += 1
                yield _line({
                    "type": "anchor",
                    "anchor_id": str(a["anchor_id"]),
                    "sequence_no": a["sequence_no"],
                    "chain_hash": a["chain_hash"],
                    "root": a["root"],
                    "proof": _json(a["proof"]),
                    "gen_time": _iso(a["gen_time"]),
                    "tsa_url": a["tsa_url"],
                    "serial": a["serial"],
                    "token": base64.b64encode(bytes(a["token"])).decode("ascii"),
                })

            yield _line({"type": "end", **counts})
