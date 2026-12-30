"""Keyword search over events with Postgres full-text search: no embeddings needed.

Self-hosted installs run with embeddings off by default, so search and
context_for() fall back to this. With embeddings on, /v1/search combines it
with vector search (hybrid, reciprocal rank fusion).

The document is the event type plus every string and number in ``data``,
with the language-neutral ``simple`` configuration (no stemming or stop words,
so it works the same for any language). The expression must stay identical to
the ``idx_events_fts`` index (schema.sql and init_db) or the index is not used.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any

FTS_DOCUMENT = (
    "(to_tsvector('simple', event_type) || "
    "jsonb_to_tsvector('simple', data, '[\"string\", \"numeric\"]'))"
)

# Terms beyond this add little and make the query slower.
MAX_TERMS = 32
RRF_K = 60

_WORD_RE = re.compile(r"\w+", re.UNICODE)


def to_tsquery_text(query: str) -> str | None:
    """Any term may match (OR), each as a prefix, so "refund" finds "refunded".

    Only word characters reach to_tsquery, so its operators cannot be injected.
    """
    terms = list(dict.fromkeys(w.lower() for w in _WORD_RE.findall(query)))[:MAX_TERMS]
    if not terms:
        return None
    return " | ".join(f"{t}:*" for t in terms)


# Shorter terms are not searched as prefixes: "c" (from an id like C-123457)
# would match every word that starts with c, which is nearly every event.
MIN_PREFIX_LEN = 3


def fill_tsquery_text(query: str) -> str | None:
    """The prefix query of the fill pass: like to_tsquery_text, without short terms."""
    terms = [w.lower() for w in _WORD_RE.findall(query) if len(w) >= MIN_PREFIX_LEN]
    terms = list(dict.fromkeys(terms))[:MAX_TERMS]
    return " | ".join(f"{t}:*" for t in terms) or None


# At most this many of the newest matching events are ranked. A word that
# appears in most events (a constant phrase, a letter of an id) would otherwise
# make every query rank the whole history: seconds at a million events.
CANDIDATES = 2000

# A query the planner expects to match a large share of the agent's events is
# answered by reading the agent's newest events instead of the full-text index,
# which would list every match first (a second at ten million events). The
# window is twice what the estimate says is needed, and never more than this,
# so a wrong estimate costs at most one bounded read before the index is used.
WINDOW_MAX = 20000


async def _plan_rows(conn, sql: str, *args) -> float:
    plan = await conn.fetchval("EXPLAIN (FORMAT JSON) " + sql, *args)
    return float((json.loads(plan) if isinstance(plan, str) else plan)[0]["Plan"]["Plan Rows"])


async def _matches(conn, tsquery_sql: str, args: list, limit: int, exclude_ids: list) -> list:
    """Matches of one query ($3, read by ``tsquery_sql``), best first.

    How many events a query matches decides how to find them, and the planner's
    estimate for a tsquery can be far off. So: first look the matches up through
    the full-text index, stopping after CANDIDATES + 1. If there are no more than
    CANDIDATES, those are all of them, and they are ranked. If there are more,
    the query is broad: walk the agent's newest events instead and rank the
    newest CANDIDATES matches. Each step forces the plan it needs.
    ``args`` are tenant, agent, query and the session to leave out.
    """
    doc = FTS_DOCUMENT.replace("event_type", "e.event_type").replace(" data,", " e.data,")
    # A plain equality (not "$2 IS NULL OR ..."), so idx_events_agent_seq can be used.
    agent_filter = "AND e.agent_id = $2" if args[1] is not None else "AND $2::text IS NULL"
    select = f"""
        SELECT e.event_id, e.agent_id, e.timestamp, e.event_type, e.data, e.parent_event_id,
               e.session_id, e.sequence_no, e.metadata, ts_rank_cd({doc}, {tsquery_sql}) AS score
        FROM events e
        WHERE e.tenant_id = $1
          {agent_filter}
          AND ($4::text IS NULL OR e.session_id::text IS DISTINCT FROM $4)
          AND NOT (e.event_id = ANY($5::uuid[]))
          AND {doc} @@ {tsquery_sql}
    """
    if args[1] is not None:
        matching = await _plan_rows(conn, select, *args, exclude_ids)
        total = await _plan_rows(conn, "SELECT 1 FROM events WHERE tenant_id = $1 AND agent_id = $2",
                                 args[0], args[1])
        window = math.ceil(2 * CANDIDATES * total / matching) if matching >= 1 else WINDOW_MAX + 1
        if window <= WINDOW_MAX:
            newest = select.replace(
                "FROM events e",
                f"FROM (SELECT * FROM events WHERE tenant_id = $1 AND agent_id = $2 "
                f"ORDER BY sequence_no DESC LIMIT {window}) e", 1)
            rows = await conn.fetch(newest + f" ORDER BY e.sequence_no DESC LIMIT {CANDIDATES}",
                                    *args, exclude_ids)
            if len(rows) == CANDIDATES:  # the newest CANDIDATES matches
                rows = sorted(rows, key=lambda r: (r["score"], r["timestamp"]), reverse=True)
                return rows[:limit]
    await conn.execute("SET LOCAL enable_indexscan = off")
    await conn.execute("SET LOCAL enable_seqscan = off")
    rows = await conn.fetch(select + f" LIMIT {CANDIDATES + 1}", *args, exclude_ids)
    await conn.execute("SET LOCAL enable_indexscan = on")
    await conn.execute("SET LOCAL enable_seqscan = on")
    if len(rows) > CANDIDATES:
        await conn.execute("SET LOCAL enable_bitmapscan = off")
        rows = await conn.fetch(select + f" ORDER BY e.sequence_no DESC LIMIT {CANDIDATES}", *args, exclude_ids)
        await conn.execute("SET LOCAL enable_bitmapscan = on")
    rows = sorted(rows, key=lambda r: (r["score"], r["timestamp"]), reverse=True)
    return rows[:limit]


async def keyword_search(
    pool,
    tenant_id: str,
    query: str,
    *,
    agent: str | None,
    limit: int,
    exclude_session: str | None = None,
) -> list[tuple[Any, float]]:
    """(row, score) pairs, best first. Rows carry the usual event columns.

    First the events that contain every word of the query, parsed the way the
    index parsed the events (so an identifier such as ``C-123457`` is matched
    as stored); then, if that finds fewer than ``limit``, events that contain
    any word of three or more letters as a prefix ("refund" finds "refunded"). Each pass ranks at most
    the ``CANDIDATES`` newest matches.
    """
    if to_tsquery_text(query) is None:
        return []
    prefix_query = fill_tsquery_text(query)
    args = [tenant_id, agent, query, exclude_session]
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("SET LOCAL plan_cache_mode = force_custom_plan")
        hits = await _matches(conn, "plainto_tsquery('simple', $3)", args, limit, [])
        seen = [r["event_id"] for r in hits]
        more = [] if len(hits) >= limit or prefix_query is None else await _matches(
            conn, "to_tsquery('simple', $3)", [tenant_id, agent, prefix_query, exclude_session],
            limit - len(hits), seen)
    if more:
        # The prefix matches come after the events that contain every word.
        hits = list(hits) + list(more)
        return [(r, float(r["score"]) + (1.0 if i < len(seen) else 0.0)) for i, r in enumerate(hits)]
    return [(r, float(r["score"]) + 1.0) for r in hits]


def reciprocal_rank_fusion(*ranked_id_lists: list[str], k: int = RRF_K) -> dict[str, float]:
    """Merge best-first id lists: score = sum of 1 / (k + rank) over the lists."""
    scores: dict[str, float] = {}
    for ids in ranked_id_lists:
        for rank, event_id in enumerate(ids, start=1):
            scores[event_id] = scores.get(event_id, 0.0) + 1.0 / (k + rank)
    return scores
