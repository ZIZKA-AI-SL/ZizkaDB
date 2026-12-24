"""Record every export of an agent's data in that agent's own hash chain.

Exported files leave ZizkaDB's control, so the record says who took what and
when: an event of type ``data_exported`` (a control record, like a
suspension), chained like any other, so it cannot be removed unnoticed and it
appears in the next evidence bundle. It holds no exported content. A subject
export names the person only by the SHA-256 of their ``subject_id``, so the
record does not keep their identifier after their events are erased.

Recording must not block the export (the monthly event cap, say): like every
control record it is logged and skipped on failure. Nothing is recorded for an
agent that does not exist, so an export never creates one.
"""

from __future__ import annotations

import hashlib

from services.controls_common import EVENT_EXPORTED, actor_name, agent_exists, record_event


def subject_hash(subject_id: str) -> str:
    return hashlib.sha256(subject_id.encode("utf-8")).hexdigest()


async def record_export(pool, tenant: dict, agent: str, kind: str, **details) -> int | None:
    """Returns the record's sequence_no, or None when nothing was recorded."""
    tenant_id = str(tenant["tenant_id"])
    if not await agent_exists(pool, tenant_id, agent):
        return None
    actor = await actor_name(pool, tenant)
    event_id = await record_event(
        tenant_id, agent, EVENT_EXPORTED, {"export": kind, "by": actor, **details}, actor=actor,
    )
    if event_id is None:
        return None
    return await pool.fetchval("SELECT sequence_no FROM events WHERE event_id = $1::uuid", event_id)
