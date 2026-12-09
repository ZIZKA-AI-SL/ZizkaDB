"""Accuracy evidence: declared thresholds and pass rates by group.

Supports EU AI Act Art. 9(8) (test against metrics and thresholds defined in
advance), Art. 15(1) and (3) (accuracy levels, declared) and Annex IV 3
(accuracy for specific persons or groups).

- A **threshold** is the minimum pass rate a check must reach (for example
  ``cites_source`` at 95%). Declaring one is recorded in the agent's chain, so
  the trusted timestamps show it was set before the results it is measured on.
- The **accuracy** view gives each check's pass rate against its threshold,
  overall and split by a field of the check result (``data.group`` by default).
"""

from __future__ import annotations

from datetime import datetime

from services.controls_common import EVENT_THRESHOLD, iso, record_event
from services.reports import _CHECK_PREDICATE

_GROUP_KEY_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")


class AccuracyError(ValueError):
    pass


async def declare_threshold(pool, tenant_id: str, agent_id: str, check: str, min_pass_pct: float,
                            min_samples: int, note: str | None, actor: str) -> dict:
    if not 0 <= min_pass_pct <= 100:
        raise AccuracyError("min_pass_pct must be between 0 and 100")
    previous = await pool.fetchrow(
        "SELECT min_pass_pct FROM check_thresholds WHERE tenant_id = $1::uuid AND agent_id = $2 AND check_name = $3",
        tenant_id, agent_id, check,
    )
    event_id = await record_event(tenant_id, agent_id, EVENT_THRESHOLD, {
        "check": check, "min_pass_pct": min_pass_pct, "min_samples": min_samples,
        **({"previous_min_pass_pct": previous["min_pass_pct"]} if previous else {}),
        **({"note": note} if note else {}),
    }, actor=actor)
    row = await pool.fetchrow(
        """
        INSERT INTO check_thresholds (tenant_id, agent_id, check_name, min_pass_pct, min_samples, note,
                                      declared_by, event_id)
        VALUES ($1::uuid, $2, $3, $4, $5, $6, $7, $8::uuid)
        ON CONFLICT (tenant_id, agent_id, check_name) DO UPDATE
        SET min_pass_pct = EXCLUDED.min_pass_pct, min_samples = EXCLUDED.min_samples, note = EXCLUDED.note,
            declared_at = NOW(), declared_by = EXCLUDED.declared_by, event_id = EXCLUDED.event_id
        RETURNING *
        """,
        tenant_id, agent_id, check, min_pass_pct, max(min_samples, 1), note, actor, event_id,
    )
    return _threshold(row)


def _threshold(r) -> dict:
    return {"check": r["check_name"], "min_pass_pct": r["min_pass_pct"], "min_samples": r["min_samples"],
            "note": r["note"], "declared_at": iso(r["declared_at"]), "declared_by": r["declared_by"],
            "event_id": str(r["event_id"]) if r["event_id"] else None}


async def list_thresholds(pool, tenant_id: str, agent_id: str) -> list[dict]:
    rows = await pool.fetch(
        "SELECT * FROM check_thresholds WHERE tenant_id = $1::uuid AND agent_id = $2 ORDER BY check_name",
        tenant_id, agent_id,
    )
    return [_threshold(r) for r in rows]


async def accuracy(pool, tenant_id: str, agent_id: str, from_ts: datetime, to_ts: datetime,
                   group_by: str = "group") -> dict:
    if not group_by or set(group_by) - _GROUP_KEY_CHARS or len(group_by) > 64:
        raise AccuracyError("group_by must be a simple field name of the check data")
    rows = await pool.fetch(
        f"""
        SELECT data->>'check' AS check_name, data->>$5::text AS grp,
               COUNT(*) AS total, COUNT(*) FILTER (WHERE data->>'passed' = 'true') AS passed
        FROM events
        WHERE tenant_id = $1::uuid AND agent_id = $2 AND timestamp >= $3 AND timestamp < $4
          AND {_CHECK_PREDICATE}
        GROUP BY 1, 2
        """,
        tenant_id, agent_id, from_ts, to_ts, group_by,
    )
    thresholds = {t["check"]: t for t in await list_thresholds(pool, tenant_id, agent_id)}
    checks: dict[str, dict] = {}
    for r in rows:
        name = r["check_name"] or "(unnamed)"
        c = checks.setdefault(name, {"check": name, "total": 0, "passed": 0, "groups": []})
        c["total"] += r["total"]
        c["passed"] += r["passed"]
        if r["grp"] is not None:
            c["groups"].append({"group": r["grp"], "total": r["total"], "passed": r["passed"],
                                "pass_pct": round(r["passed"] * 100.0 / r["total"], 2)})
    for name in thresholds:
        checks.setdefault(name, {"check": name, "total": 0, "passed": 0, "groups": []})
    out = []
    for c in sorted(checks.values(), key=lambda c: c["check"]):
        c["pass_pct"] = round(c["passed"] * 100.0 / c["total"], 2) if c["total"] else None
        t = thresholds.get(c["check"])
        c["threshold"] = t
        if t is None:
            c["status"] = "no_threshold"
        elif c["total"] < t["min_samples"]:
            c["status"] = "too_few_results"
        else:
            c["status"] = "meets" if c["pass_pct"] >= t["min_pass_pct"] else "below"
            for g in c["groups"]:
                g["status"] = "too_few_results" if g["total"] < t["min_samples"] else (
                    "meets" if g["pass_pct"] >= t["min_pass_pct"] else "below")
        c["groups"].sort(key=lambda g: g["pass_pct"])
        out.append(c)
    return {"agent": agent_id, "period": {"from": iso(from_ts), "to": iso(to_ts)}, "group_by": group_by,
            "checks": out,
            "below_threshold": [c["check"] for c in out if c["status"] == "below"]}
