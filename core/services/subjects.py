"""What is recorded about one person (data subject), and erasing it.

Supports GDPR Art. 15 and 20 (access, portability) and Art. 17 (erasure).

Events are linked to a person through ``metadata.subject_id``: an identifier
of the customer's choosing (a customer number, a pseudonym), never needed in
clear.

- **Export** returns every event linked to the person, with the checksum and
  chain hash that prove each one is unchanged.
- **Erase** is ``DELETE /v1/memory/forget`` with ``field: "metadata"`` and
  ``filter_key: "subject_id"``: each event leaves a content-free tombstone
  and an erasure receipt, so the chain still verifies.
"""

from __future__ import annotations

from services.controls_common import as_dict, iso, now

EXPORT_LIMIT = 50_000


async def export_subject(pool, tenant_id: str, subject_id: str, agent_id: str | None = None) -> dict:
    """Every event linked to ``subject_id``; only ``agent_id``'s when given (an agent-scoped key)."""
    rows = await pool.fetch(
        """
        SELECT event_id::text AS event_id, agent_id, event_type, timestamp, data, metadata,
               parent_event_id::text AS parent_id, session_id, sequence_no, checksum, chain_hash
        FROM events
        WHERE tenant_id = $1::uuid AND metadata ? 'subject_id' AND metadata->>'subject_id' = $2
          AND ($4::text IS NULL OR agent_id = $4)
        ORDER BY timestamp LIMIT $3
        """,
        tenant_id, subject_id, EXPORT_LIMIT, agent_id,
    )
    return {
        "subject_id": subject_id,
        "exported_at": iso(now()),
        "events": [
            {"event_id": r["event_id"], "agent": r["agent_id"], "event": r["event_type"],
             "timestamp": iso(r["timestamp"]), "data": as_dict(r["data"]), "metadata": as_dict(r["metadata"]),
             "parent_id": r["parent_id"], "session_id": r["session_id"], "sequence_no": r["sequence_no"],
             "checksum": r["checksum"], "chain_hash": r["chain_hash"]}
            for r in rows
        ],
        "truncated": len(rows) >= EXPORT_LIMIT,
        "agents": sorted({r["agent_id"] for r in rows}),
    }
