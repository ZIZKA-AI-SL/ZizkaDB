"""Change register: each version of an agent, what changed, who approved it.

Supports DORA Art. 9(4)(e) (changes recorded, tested, approved and verified),
the DORA logging RTS (Delegated Regulation (EU) 2024/1774) Art. 12(2)(c)(iii)
(log change management), and EU AI Act Annex IV points 1(c) and 6 (versions,
changes over the lifecycle) and Art. 12(2)(a) (record substantial
modifications).

A change is kept in ``agent_changes`` and recorded in the agent's chain. Tag
the agent's events with ``metadata.agent_version`` (the same string) so
behavior change, checks and reports can be split by version.
"""

from __future__ import annotations

import json
import re

from services.controls_common import EVENT_CHANGE, as_dict, iso, record_event

_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class ChangeError(ValueError):
    pass


def _change(r) -> dict:
    return {
        "change_id": str(r["change_id"]),
        "agent": r["agent_id"],
        "version": r["version"],
        "model": r["model"],
        "prompt_sha256": r["prompt_sha256"],
        "tools": r["tools"] if isinstance(r["tools"], list) else json.loads(r["tools"] or "[]"),
        "config": as_dict(r["config"]),
        "summary": r["summary"],
        "tested": r["tested"],
        "approved_by": r["approved_by"],
        "event_id": str(r["event_id"]) if r["event_id"] else None,
        "created_at": iso(r["created_at"]),
        "created_by": r["created_by"],
    }


async def register_change(pool, tenant_id: str, agent_id: str, *, version: str, summary: str,
                          model: str | None, prompt_sha256: str | None, tools: list[str],
                          config: dict, tested: str | None, approved_by: str | None, actor: str) -> dict:
    if prompt_sha256 is not None and not _SHA256.match(prompt_sha256):
        raise ChangeError("prompt_sha256 must be 64 lowercase hex characters (SHA-256 of the prompt)")
    row = await pool.fetchrow(
        """
        INSERT INTO agent_changes (tenant_id, agent_id, version, model, prompt_sha256, tools, config,
                                   summary, tested, approved_by, created_by)
        VALUES ($1::uuid, $2, $3, $4, $5, $6::jsonb, $7::jsonb, $8, $9, $10, $11)
        ON CONFLICT (tenant_id, agent_id, version) DO NOTHING
        RETURNING *
        """,
        tenant_id, agent_id, version, model, prompt_sha256, json.dumps(tools), json.dumps(config),
        summary, tested, approved_by, actor,
    )
    if row is None:
        raise ChangeError(f"Version {version} of {agent_id} is already registered; versions are not rewritten")
    data = {"version": version, "summary": summary, "model": model, "prompt_sha256": prompt_sha256,
            "tools": tools, "tested": tested, "approved_by": approved_by}
    event_id = await record_event(tenant_id, agent_id, EVENT_CHANGE,
                                  {k: v for k, v in data.items() if v not in (None, [], "")}, actor=actor)
    if event_id:
        row = await pool.fetchrow(
            "UPDATE agent_changes SET event_id = $2::uuid WHERE change_id = $1 RETURNING *",
            row["change_id"], event_id,
        )
    return _change(row)


async def list_changes(pool, tenant_id: str, agent_id: str | None = None) -> list[dict]:
    rows = await pool.fetch(
        """
        SELECT * FROM agent_changes WHERE tenant_id = $1::uuid AND ($2::text IS NULL OR agent_id = $2)
        ORDER BY created_at DESC LIMIT 500
        """,
        tenant_id, agent_id,
    )
    return [_change(r) for r in rows]


async def version_usage(pool, tenant_id: str, agent_id: str) -> list[dict]:
    """Events per logged agent_version, and whether each version is registered."""
    rows = await pool.fetch(
        """
        SELECT e.metadata->>'agent_version' AS version, COUNT(*) AS events,
               MIN(e.timestamp) AS first_seen, MAX(e.timestamp) AS last_seen,
               BOOL_OR(c.change_id IS NOT NULL) AS registered
        FROM events e
        LEFT JOIN agent_changes c
          ON c.tenant_id = e.tenant_id AND c.agent_id = e.agent_id
         AND c.version = e.metadata->>'agent_version'
        WHERE e.tenant_id = $1::uuid AND e.agent_id = $2 AND e.metadata ? 'agent_version'
        GROUP BY 1 ORDER BY MIN(e.timestamp) DESC LIMIT 100
        """,
        tenant_id, agent_id,
    )
    return [{"version": r["version"], "events": r["events"], "first_seen": iso(r["first_seen"]),
             "last_seen": iso(r["last_seen"]), "registered": bool(r["registered"])} for r in rows]
