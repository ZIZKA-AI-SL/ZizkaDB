"""Human oversight of one agent: review records and the suspend switch.

Supports EU AI Act Art. 14(4) (monitor, be aware of automation bias, override,
stop), Art. 26(5) (suspend use when there is a risk) and GDPR Art. 22(3)
(human intervention in automated decisions).

A **review** is an event of type ``review`` whose parent is the decision it
reviews, with ``data.decision`` = approved | overridden | rejected and
``data.reviewer``. Agents and back-office tools log reviews with the SDK
(``log_review``) or over REST, naming the reviewer from their own system.

A **decision** is an event whose type is one of ``decision_events`` (default
``decision``).

A **suspension** is kept in ``agent_suspensions`` and recorded in the agent's
chain. Agents check ``GET /v1/compliance/agents/{agent}/status`` (SDK:
``is_suspended`` / ``guard``) before acting; ZizkaDB keeps recording while an
agent is suspended.
"""

from __future__ import annotations

from datetime import datetime

from services.controls_common import (
    EVENT_RESUMED,
    EVENT_REVIEW,
    EVENT_SUSPENDED,
    iso,
    record_event,
)

DECISIONS = ("approved", "overridden", "rejected")
DEFAULT_DECISION_EVENTS = ["decision"]

# Automation-bias signals: shown, never enforced. With fewer reviews than this
# the numbers say too little to flag.
BIAS_MIN_REVIEWS = 30
BIAS_APPROVAL_PCT = 98.0
BIAS_MEDIAN_SECONDS = 10.0
PENDING_LIMIT = 50


def decision_events_or_default(decision_events: list[str] | None) -> list[str]:
    events = sorted({e.strip() for e in (decision_events or []) if e and e.strip()})
    return events or list(DEFAULT_DECISION_EVENTS)


def _pct(n: int, of: int) -> float:
    return round(n * 100.0 / of, 2) if of else 0.0


async def oversight_summary(pool, tenant_id: str, agent_id: str, from_ts: datetime, to_ts: datetime,
                            decision_events: list[str] | None = None) -> dict:
    """How the agent's decisions in [from, to) were reviewed by people."""
    events = decision_events_or_default(decision_events)
    rows = await pool.fetch(
        """
        WITH d AS (
            SELECT event_id, timestamp, event_type
            FROM events
            WHERE tenant_id = $1::uuid AND agent_id = $2
              AND event_type = ANY($3::text[])
              AND timestamp >= $4 AND timestamp < $5
        ),
        r AS (
            SELECT r.parent_event_id AS decision_id,
                   r.data->>'decision' AS decision,
                   COALESCE(r.data->>'reviewer', r.metadata->>'actor', 'unknown') AS reviewer,
                   EXTRACT(EPOCH FROM (r.timestamp - d.timestamp)) AS seconds
            FROM events r JOIN d ON r.parent_event_id = d.event_id
            WHERE r.tenant_id = $1::uuid AND r.event_type = $6
        )
        SELECT d.event_id::text AS event_id, d.timestamp, d.event_type,
               COUNT(r.decision) AS reviews,
               COUNT(*) FILTER (WHERE r.decision = 'approved') AS approvals,
               BOOL_OR(r.decision = 'overridden') AS overridden,
               BOOL_OR(r.decision = 'rejected') AS rejected
        FROM d LEFT JOIN r ON r.decision_id = d.event_id
        GROUP BY d.event_id, d.timestamp, d.event_type
        ORDER BY d.timestamp DESC
        """,
        tenant_id, agent_id, events, from_ts, to_ts, EVENT_REVIEW,
    )
    stats = await pool.fetchrow(
        """
        WITH d AS (
            SELECT event_id, timestamp FROM events
            WHERE tenant_id = $1::uuid AND agent_id = $2
              AND event_type = ANY($3::text[])
              AND timestamp >= $4 AND timestamp < $5
        )
        SELECT COUNT(*) AS reviews,
               COUNT(*) FILTER (WHERE r.data->>'decision' = 'approved') AS approvals,
               COUNT(DISTINCT COALESCE(r.data->>'reviewer', r.metadata->>'actor')) AS reviewers,
               percentile_cont(0.5) WITHIN GROUP (
                   ORDER BY EXTRACT(EPOCH FROM (r.timestamp - d.timestamp))
               ) AS median_seconds
        FROM events r JOIN d ON r.parent_event_id = d.event_id
        WHERE r.tenant_id = $1::uuid AND r.event_type = $6
        """,
        tenant_id, agent_id, events, from_ts, to_ts, EVENT_REVIEW,
    )

    decisions = len(rows)
    reviewed = sum(1 for r in rows if r["reviews"])
    overridden = sum(1 for r in rows if r["overridden"])
    rejected = sum(1 for r in rows if r["rejected"])
    reviews = stats["reviews"] or 0
    approvals = stats["approvals"] or 0
    median = float(stats["median_seconds"]) if stats["median_seconds"] is not None else None

    signals = []
    if reviews >= BIAS_MIN_REVIEWS:
        if _pct(approvals, reviews) >= BIAS_APPROVAL_PCT:
            signals.append({
                "signal": "almost_all_approved",
                "detail": f"{approvals} of {reviews} reviews approved the agent's decision. "
                          "Make sure reviewers can and do disagree (EU AI Act Art. 14(4)(b)).",
            })
        if median is not None and median < BIAS_MEDIAN_SECONDS:
            signals.append({
                "signal": "fast_reviews",
                "detail": f"Half of the reviews came within {median:.0f} seconds of the decision.",
            })

    pending = [
        {"event_id": r["event_id"], "event": r["event_type"], "timestamp": iso(r["timestamp"])}
        for r in rows if not r["reviews"]
    ][:PENDING_LIMIT]

    return {
        "agent": agent_id,
        "period": {"from": iso(from_ts), "to": iso(to_ts)},
        "decision_events": events,
        "decisions": decisions,
        "reviewed": reviewed,
        "reviewed_pct": _pct(reviewed, decisions),
        "overridden": overridden,
        "overridden_pct": _pct(overridden, decisions),
        "rejected": rejected,
        "reviews": reviews,
        "approval_pct": _pct(approvals, reviews),
        "distinct_reviewers": stats["reviewers"] or 0,
        "median_seconds_to_review": round(median, 1) if median is not None else None,
        "automation_bias_signals": signals,
        "pending": pending,
        "status": await suspension_status(pool, tenant_id, agent_id),
    }


# ── Suspension ────────────────────────────────────────────────────────────


def _suspension(row) -> dict:
    return {
        "suspension_id": str(row["suspension_id"]),
        "agent": row["agent_id"],
        "reason": row["reason"],
        "suspended_at": iso(row["suspended_at"]),
        "suspended_by": row["suspended_by"],
        "incident_id": str(row["incident_id"]) if row["incident_id"] else None,
        "resumed_at": iso(row["resumed_at"]),
        "resumed_by": row["resumed_by"],
        "resume_reason": row["resume_reason"],
    }


async def suspension_status(pool, tenant_id: str, agent_id: str) -> dict:
    row = await pool.fetchrow(
        "SELECT * FROM agent_suspensions WHERE tenant_id = $1::uuid AND agent_id = $2 AND resumed_at IS NULL",
        tenant_id, agent_id,
    )
    if not row:
        return {"agent": agent_id, "suspended": False}
    return {"agent": agent_id, "suspended": True, **_suspension(row)}


async def suspend(pool, tenant_id: str, agent_id: str, reason: str, actor: str,
                  incident_id: str | None = None) -> dict:
    """Suspend an agent. Already suspended: returns the active suspension."""
    row = await pool.fetchrow(
        """
        INSERT INTO agent_suspensions (tenant_id, agent_id, reason, suspended_by, incident_id)
        VALUES ($1::uuid, $2, $3, $4, $5::uuid)
        ON CONFLICT (tenant_id, agent_id) WHERE resumed_at IS NULL DO NOTHING
        RETURNING *
        """,
        tenant_id, agent_id, reason, actor, incident_id,
    )
    if row is None:
        return await suspension_status(pool, tenant_id, agent_id)
    data = {"reason": reason, "suspended_by": actor}
    if incident_id:
        data["incident_id"] = incident_id
    await record_event(tenant_id, agent_id, EVENT_SUSPENDED, data, actor=actor)
    return {"agent": agent_id, "suspended": True, **_suspension(row)}


async def resume(pool, tenant_id: str, agent_id: str, reason: str, actor: str) -> dict | None:
    row = await pool.fetchrow(
        """
        UPDATE agent_suspensions SET resumed_at = NOW(), resumed_by = $3, resume_reason = $4
        WHERE tenant_id = $1::uuid AND agent_id = $2 AND resumed_at IS NULL
        RETURNING *
        """,
        tenant_id, agent_id, actor, reason,
    )
    if row is None:
        return None
    await record_event(tenant_id, agent_id, EVENT_RESUMED,
                       {"reason": reason, "resumed_by": actor}, actor=actor)
    return {"agent": agent_id, "suspended": False, **_suspension(row)}


async def suspension_history(pool, tenant_id: str, agent_id: str | None = None) -> list[dict]:
    rows = await pool.fetch(
        """
        SELECT * FROM agent_suspensions
        WHERE tenant_id = $1::uuid AND ($2::text IS NULL OR agent_id = $2)
        ORDER BY suspended_at DESC LIMIT 200
        """,
        tenant_id, agent_id,
    )
    return [_suspension(r) for r in rows]
