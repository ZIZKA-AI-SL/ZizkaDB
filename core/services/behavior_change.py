"""Behavior change: what changed in an agent's behavior, measured, not scored.

Compares one period with the period of the same length just before it:
the last 7 days with the 7 days before them, the last 24 hours with the
24 hours before them, and so on (24h, 7d, 30d, 90d or exact from/to).

The result is a list of checks. Each check is one measured fact with the
counts behind it on both sides (error rate 1.7% → 3.0%, 68 of 4,000 events
vs 120 of 4,000), and the rule that decides whether it is flagged as a change.
There is no composite score and no weighting: anyone can recount a check from
the raw events and reach the same numbers.

Deterministic: the same request returns the same response. Preset windows
end on a whole UTC hour (``to`` is rounded down), so a result can be linked
and opened again later with the same answer. Numbers only change if events
are later written or imported into one of the two periods.

A change is flagged only when it is both large enough to matter (an absolute
minimum, e.g. 5 percentage points) and larger than chance at that sample size
(a two-proportion z-test, or Welch's t for averages, of at least ``min_z``).
Both are plain arithmetic on the counts and are returned with every check.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

from services.actions import action_breakdown

# ── Rules (returned with every response, so a result explains itself) ──────

RULES: dict[str, float | int] = {
    # Below either minimum, a period is too small to compare.
    "min_events_per_period": 100,
    "min_sessions_per_period": 10,
    # A difference must be at least this many standard errors to be flagged.
    "min_z": 3.0,
    # Error rate of all events, in percentage points.
    "error_rate_min_change_pp": 1.0,
    # Share of events / transitions / tool calls, in percentage points.
    "share_min_change_pp": 5.0,
    # An event type, transition or tool "appeared" / "stopped" only with at
    # least this many occurrences on the side where it exists.
    "appear_min_count": 5,
    # Error rate of one tool or API.
    "tool_error_min_calls": 20,
    "tool_error_min_change_pp": 5.0,
    # Averages per session, relative change in percent.
    "session_events_min_change_pct": 20.0,
    "session_duration_min_change_pct": 25.0,
}

WINDOWS: dict[str, timedelta] = {
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
    "30d": timedelta(days=30),
    "90d": timedelta(days=90),
}

MAX_CUSTOM_DAYS = 366
# Transitions are checked for the most frequent pairs only, to bound the list.
MAX_TRANSITIONS = 40
MAX_ACTIONS = 50

_ERROR = "(event_type ILIKE '%error%' OR event_type ILIKE '%fail%' OR data ? 'error')"

# Order in which groups are listed (flagged checks first, then this order).
_GROUP_ORDER = [
    "error_rate", "tool_error_rate", "event_type", "tool", "transition",
    "session_events", "session_duration",
]


# ── Periods ────────────────────────────────────────────────────────────────


def _naive_utc(dt: datetime) -> datetime:
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def floor_hour(dt: datetime) -> datetime:
    return _naive_utc(dt).replace(minute=0, second=0, microsecond=0)


def resolve_periods(
    window: str,
    *,
    to: datetime | None = None,
    from_: datetime | None = None,
    now: datetime | None = None,
) -> tuple[datetime, datetime, datetime]:
    """``(previous_from, current_from, current_to)`` as naive UTC.

    Presets end on a whole hour: ``to`` (default now) rounded down. ``custom``
    uses ``from_`` and ``to`` exactly. The previous period always has the same
    length and ends where the current one starts.
    """
    if window == "custom":
        if from_ is None or to is None:
            raise ValueError("from and to are required for a custom window")
        cur_from, cur_to = _naive_utc(from_), _naive_utc(to)
        if cur_from >= cur_to:
            raise ValueError("'from' must be earlier than 'to'")
        if (cur_to - cur_from).days > MAX_CUSTOM_DAYS:
            raise ValueError(f"A custom window is limited to {MAX_CUSTOM_DAYS} days")
    elif window in WINDOWS:
        cur_to = floor_hour(to or now or datetime.now(timezone.utc))
        cur_from = cur_to - WINDOWS[window]
    else:
        raise ValueError(f"window must be one of {', '.join([*WINDOWS, 'custom'])}")
    return cur_from - (cur_to - cur_from), cur_from, cur_to


def _iso(dt: datetime) -> str:
    return dt.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")


# ── Arithmetic ─────────────────────────────────────────────────────────────


def _pct(x: int, n: int) -> float:
    return x * 100.0 / n if n else 0.0


def two_proportion_z(x1: int, n1: int, x2: int, n2: int) -> float | None:
    """z for the difference between x1/n1 and x2/n2 (pooled standard error).

    ``None`` when a side is empty. 0 when both proportions are equal.
    """
    if n1 <= 0 or n2 <= 0:
        return None
    p = (x1 + x2) / (n1 + n2)
    se = math.sqrt(p * (1 - p) * (1 / n1 + 1 / n2))
    if se == 0:
        return 0.0
    return (x2 / n2 - x1 / n1) / se


def welch_t(m1: float, s1: float, n1: int, m2: float, s2: float, n2: int) -> float | None:
    """Welch's t for the difference of two means. ``None`` when undefined."""
    if n1 < 2 or n2 < 2:
        return None
    se = math.sqrt(s1 * s1 / n1 + s2 * s2 / n2)
    if se == 0:
        return 0.0 if m1 == m2 else None
    return (m2 - m1) / se


def _r(v: float | None, nd: int = 2) -> float | None:
    return None if v is None else round(v, nd)


def _significant(z: float | None, *, undefined_counts: bool = False) -> bool:
    if z is None:
        return undefined_counts
    return abs(z) >= RULES["min_z"]


# ── Checks ─────────────────────────────────────────────────────────────────


def _rate_check(group, key, label, x1, n1, x2, n2, min_pp, unit_of="events") -> dict:
    p1, p2 = _pct(x1, n1), _pct(x2, n2)
    change = p2 - p1
    z = two_proportion_z(x1, n1, x2, n2)
    flagged = abs(change) >= min_pp and _significant(z)
    return {
        "group": group,
        "key": key,
        "metric": label,
        "kind": "rate",
        "previous": {"value": _r(p1), "count": x1, "of": n1},
        "current": {"value": _r(p2), "count": x2, "of": n2},
        "unit": "%",
        "change": _r(change),
        "change_unit": "pp",
        "z": _r(z),
        "flagged": flagged,
        "rule": f"flag if the change is at least {min_pp:g} points and |z| ≥ {RULES['min_z']:g}",
        "counted_in": unit_of,
    }


def _share_checks(group, label_fmt, prev: dict[str, int], cur: dict[str, int], unit_of) -> list[dict]:
    """One check per key of two count maps: share change, or appeared / stopped."""
    n1, n2 = sum(prev.values()), sum(cur.values())
    out = []
    min_count = RULES["appear_min_count"]
    for key in sorted(set(prev) | set(cur)):
        x1, x2 = prev.get(key, 0), cur.get(key, 0)
        check = _rate_check(
            group, key, label_fmt.format(key=key), x1, n1, x2, n2,
            RULES["share_min_change_pp"], unit_of,
        )
        check["kind"] = "share"
        if x1 == 0 and x2 > 0:
            check["kind"] = "appeared"
            check["flagged"] = x2 >= min_count and n1 > 0
            check["rule"] = f"flag if it appears at least {min_count} times and never occurred before"
        elif x2 == 0 and x1 > 0:
            check["kind"] = "stopped"
            check["flagged"] = x1 >= min_count and n2 > 0
            check["rule"] = f"flag if it occurred at least {min_count} times before and not at all now"
        out.append(check)
    return out


def _mean_check(group, label, unit, prev: dict, cur: dict, min_pct) -> dict:
    m1, m2 = prev["mean"] or 0.0, cur["mean"] or 0.0
    rel = ((m2 - m1) / m1 * 100.0) if m1 else (0.0 if m2 == 0 else None)
    t = welch_t(m1, prev["sd"] or 0.0, prev["n"], m2, cur["sd"] or 0.0, cur["n"])
    enough = prev["n"] >= RULES["min_sessions_per_period"] and cur["n"] >= RULES["min_sessions_per_period"]
    flagged = bool(enough and rel is not None and abs(rel) >= min_pct and _significant(t))
    return {
        "group": group,
        "key": group,
        "metric": label,
        "kind": "mean",
        "previous": {"value": _r(m1), "sd": _r(prev["sd"]), "sessions": prev["n"]},
        "current": {"value": _r(m2), "sd": _r(cur["sd"]), "sessions": cur["n"]},
        "unit": unit,
        "change": _r(rel, 1),
        "change_unit": "%",
        "z": _r(t),
        "flagged": flagged,
        "rule": (
            f"flag if the average changes by at least {min_pct:g}% and |t| ≥ {RULES['min_z']:g}, "
            f"with at least {RULES['min_sessions_per_period']} sessions on each side"
        ),
        "counted_in": "sessions",
    }


def describe_check(c: dict) -> str:
    """One line for a check: "Error rate of all events: 1.7% → 3.0%"."""
    p, n = c["previous"]["value"], c["current"]["value"]
    if c["kind"] == "appeared":
        return f"{c['metric']}: new, {c['current']['count']:,} times"
    if c["kind"] == "stopped":
        return f"{c['metric']}: stopped, {c['previous']['count']:,} times before"
    if c["unit"] == "%":
        return f"{c['metric']}: {p}% → {n}%"
    return f"{c['metric']}: {p} → {n} {c['unit']}"


def _sort_key(c: dict):
    group_rank = _GROUP_ORDER.index(c["group"]) if c["group"] in _GROUP_ORDER else 99
    return (not c["flagged"], group_rank, -abs(c["change"] or 0), c["key"])


# ── Queries ────────────────────────────────────────────────────────────────


async def _type_counts(pool, tenant_id, agent_id, p_from, c_from, c_to):
    return await pool.fetch(
        f"""
        SELECT (timestamp >= $4) AS cur, event_type, COUNT(*) AS n,
               COUNT(*) FILTER (WHERE {_ERROR}) AS errors
        FROM events
        WHERE tenant_id = $1 AND agent_id = $2 AND timestamp >= $3 AND timestamp < $5
        GROUP BY 1, 2
        """,
        tenant_id, agent_id, p_from, c_from, c_to,
    )


async def _transition_counts(pool, tenant_id, agent_id, p_from, c_from, c_to):
    return await pool.fetch(
        """
        SELECT (c.timestamp >= $4) AS cur, p.event_type || ' -> ' || c.event_type AS key,
               COUNT(*) AS n
        FROM events c
        JOIN events p ON c.parent_event_id = p.event_id AND p.tenant_id = c.tenant_id
        WHERE c.tenant_id = $1 AND c.agent_id = $2 AND c.timestamp >= $3 AND c.timestamp < $5
        GROUP BY 1, 2
        """,
        tenant_id, agent_id, p_from, c_from, c_to,
    )


async def _session_stats(pool, tenant_id, agent_id, p_from, c_from, c_to):
    # A session belongs to the period it started in; only its events inside
    # the two periods are counted.
    return await pool.fetch(
        """
        SELECT cur, COUNT(*) AS n,
               AVG(events)::float AS ev_mean, COALESCE(STDDEV_SAMP(events), 0)::float AS ev_sd,
               AVG(seconds)::float AS dur_mean, COALESCE(STDDEV_SAMP(seconds), 0)::float AS dur_sd
        FROM (
            SELECT session_id, (MIN(timestamp) >= $4) AS cur, COUNT(*) AS events,
                   EXTRACT(EPOCH FROM MAX(timestamp) - MIN(timestamp)) AS seconds
            FROM events
            WHERE tenant_id = $1 AND agent_id = $2 AND session_id IS NOT NULL
              AND timestamp >= $3 AND timestamp < $5
            GROUP BY session_id
        ) s
        GROUP BY cur
        """,
        tenant_id, agent_id, p_from, c_from, c_to,
    )


async def _version_counts(pool, tenant_id, agent_id, p_from, c_from, c_to):
    return await pool.fetch(
        """
        SELECT (timestamp >= $4) AS cur, metadata->>'agent_version' AS version, COUNT(*) AS n,
               MIN(timestamp) AS first_seen
        FROM events
        WHERE tenant_id = $1 AND agent_id = $2 AND timestamp >= $3 AND timestamp < $5
          AND metadata ? 'agent_version'
        GROUP BY 1, 2
        """,
        tenant_id, agent_id, p_from, c_from, c_to,
    )


def _split(rows, key: str, value: str = "n") -> tuple[dict, dict]:
    prev, cur = {}, {}
    for r in rows:
        (cur if r["cur"] else prev)[r[key]] = r[value]
    return prev, cur


# ── Composition ────────────────────────────────────────────────────────────


async def compute_behavior_change(
    pool,
    tenant_id: str,
    agent_id: str,
    p_from: datetime,
    c_from: datetime,
    c_to: datetime,
    *,
    window: str = "custom",
) -> dict:
    """All checks for ``[c_from, c_to)`` against ``[p_from, c_from)``."""
    types = await _type_counts(pool, tenant_id, agent_id, p_from, c_from, c_to)
    transitions = await _transition_counts(pool, tenant_id, agent_id, p_from, c_from, c_to)
    sessions = await _session_stats(pool, tenant_id, agent_id, p_from, c_from, c_to)
    versions = await _version_counts(pool, tenant_id, agent_id, p_from, c_from, c_to)
    prev_actions = await action_breakdown(pool, tenant_id, agent_id, from_ts=p_from, to_ts=c_from, limit=MAX_ACTIONS)
    cur_actions = await action_breakdown(pool, tenant_id, agent_id, from_ts=c_from, to_ts=c_to, limit=MAX_ACTIONS)

    type_prev, type_cur = _split(types, "event_type")
    err_prev, err_cur = _split(types, "event_type", "errors")
    n1, n2 = sum(type_prev.values()), sum(type_cur.values())
    e1, e2 = sum(err_prev.values()), sum(err_cur.values())

    sess = {bool(r["cur"]): r for r in sessions}
    empty = {"n": 0, "ev_mean": None, "ev_sd": None, "dur_mean": None, "dur_sd": None}
    s1, s2 = sess.get(False, empty), sess.get(True, empty)

    def period(f, t, events, errors, s):
        return {"from": _iso(f), "to": _iso(t), "events": events, "errors": errors, "sessions": s["n"]}

    result = {
        "agent": agent_id,
        "window": window,
        "current": period(c_from, c_to, n2, e2, s2),
        "previous": period(p_from, c_from, n1, e1, s1),
        "rules": RULES,
    }

    min_events = RULES["min_events_per_period"]
    if n1 < min_events or n2 < min_events:
        side = "previous" if n1 < min_events else "current"
        result.update({
            "status": "insufficient_data",
            "message": (
                f"Each period needs at least {min_events} events to compare. "
                f"The current period has {n2:,} and the previous period {n1:,}. "
                + ("Pick a shorter window, or wait for more history." if side == "previous"
                   else "Pick a longer window, or check back after the agent runs more.")
            ),
            "checks": [],
            "context": [],
            "summary": {"checks": 0, "flagged": 0},
        })
        return result

    checks: list[dict] = [
        _rate_check("error_rate", "error_rate", "Error rate of all events", e1, n1, e2, n2,
                    RULES["error_rate_min_change_pp"]),
    ]
    checks += _share_checks("event_type", "Share of events that are {key}", type_prev, type_cur, "events")

    trans_prev, trans_cur = _split(transitions, "key")
    top = sorted(set(trans_prev) | set(trans_cur),
                 key=lambda k: (-(trans_prev.get(k, 0) + trans_cur.get(k, 0)), k))[:MAX_TRANSITIONS]
    keep = set(top)
    # Shares are of all transitions in the period, not only the listed ones.
    t_checks = _share_checks("transition", "Share of steps that are {key}", trans_prev, trans_cur, "transitions")
    checks += [c for c in t_checks if c["key"] in keep]

    def by_action(actions):
        return {f"{a['kind']}:{a['name']}": a for a in actions}

    a_prev, a_cur = by_action(prev_actions), by_action(cur_actions)
    checks += _share_checks(
        "tool", "Share of tool / API calls that are {key}",
        {k: a["calls"] for k, a in a_prev.items() if a["calls"]},
        {k: a["calls"] for k, a in a_cur.items() if a["calls"]},
        "calls",
    )
    for key in sorted(set(a_prev) & set(a_cur)):
        p, c = a_prev[key], a_cur[key]
        att1, att2 = max(p["calls"], p["errors"]), max(c["calls"], c["errors"])
        if att1 < RULES["tool_error_min_calls"] or att2 < RULES["tool_error_min_calls"]:
            continue
        checks.append(_rate_check(
            "tool_error_rate", key, f"Error rate of {key}", p["errors"], att1, c["errors"], att2,
            RULES["tool_error_min_change_pp"], "calls",
        ))

    checks.append(_mean_check(
        "session_events", "Events per session", "events",
        {"mean": s1["ev_mean"], "sd": s1["ev_sd"], "n": s1["n"]},
        {"mean": s2["ev_mean"], "sd": s2["ev_sd"], "n": s2["n"]},
        RULES["session_events_min_change_pct"],
    ))
    checks.append(_mean_check(
        "session_duration", "Session duration", "seconds",
        {"mean": s1["dur_mean"], "sd": s1["dur_sd"], "n": s1["n"]},
        {"mean": s2["dur_mean"], "sd": s2["dur_sd"], "n": s2["n"]},
        RULES["session_duration_min_change_pct"],
    ))

    checks.sort(key=_sort_key)

    # Context: facts that explain a change but are not a change in behavior.
    v_prev, v_cur = _split(versions, "version")
    first_seen = {r["version"]: r["first_seen"] for r in versions if r["cur"]}
    context = [{
        "group": "volume",
        "metric": "Events recorded",
        "previous": n1,
        "current": n2,
        "change": _r((n2 - n1) / n1 * 100.0, 1) if n1 else None,
        "change_unit": "%",
    }]
    for v in sorted(set(v_prev) | set(v_cur)):
        item = {
            "group": "agent_version",
            "metric": f"Agent version {v}",
            "previous": v_prev.get(v, 0),
            "current": v_cur.get(v, 0),
            "new": v not in v_prev,
        }
        if item["new"] and v in first_seen:
            fs = first_seen[v]
            item["first_seen"] = _iso(_naive_utc(fs) if isinstance(fs, datetime) else fs)
        context.append(item)

    flagged = sum(1 for c in checks if c["flagged"])
    result.update({
        "status": "ok",
        "checks": checks,
        "context": context,
        "summary": {"checks": len(checks), "flagged": flagged},
    })
    return result


async def behavior_change(
    pool,
    tenant_id: str,
    agent_id: str,
    window: str,
    *,
    to: datetime | None = None,
    from_: datetime | None = None,
    now: datetime | None = None,
) -> dict:
    p_from, c_from, c_to = resolve_periods(window, to=to, from_=from_, now=now)
    return await compute_behavior_change(pool, tenant_id, agent_id, p_from, c_from, c_to, window=window)
