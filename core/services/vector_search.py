"""Nearest-neighbour search over event embeddings, in PostgreSQL (pgvector).

Vectors live in ``events.embedding`` with an HNSW index
(``idx_events_embedding``), so an event and its vector are written, erased and
backed up together.

Two settings matter for filtered search (every search filters on the tenant,
often on the agent too):

- ``hnsw.iterative_scan`` (pgvector 0.8+): without it, the index returns
  ``ef_search`` candidates and the filter may leave fewer than ``limit``.
  With it, the scan continues until enough rows pass the filter.
- ``plan_cache_mode = force_custom_plan``: asyncpg prepares statements, and a
  generic plan would pick one strategy for every tenant. Planned per call,
  Postgres sorts a small tenant's or agent's vectors exactly (fast, exact)
  and uses the HNSW index for large ones.
"""

from __future__ import annotations

import logging
import os

log = logging.getLogger(__name__)

# Set at start-up by db.connection from the installed extension version.
_iterative_scan = False


def set_pgvector_version(version: str | None) -> None:
    global _iterative_scan
    _iterative_scan = supports_iterative_scan(version)
    if version and not _iterative_scan:
        log.warning(
            "pgvector %s is installed; 0.8 or later is recommended (filtered searches "
            "can return fewer results than asked for). Use the pgvector/pgvector:pg16 "
            "image, or ALTER EXTENSION vector UPDATE after upgrading the package.",
            version,
        )


def supports_iterative_scan(version: str | None) -> bool:
    try:
        major, minor = (int(p) for p in (version or "").split(".")[:2])
    except ValueError:
        return False
    return (major, minor) >= (0, 8)


def ef_search() -> int:
    """Candidates the HNSW scan keeps (pgvector default 40). Higher: better
    recall, slower queries."""
    try:
        return min(1000, max(10, int(os.getenv("VECTOR_EF_SEARCH", "40"))))
    except ValueError:
        return 40


def pgvector_literal(embedding: list[float]) -> str:
    """asyncpg has no codec for pgvector's ``vector`` type; it takes the text
    form (e.g. "[0.1,0.2]") cast with ``::vector``."""
    return "[" + ",".join(repr(float(x)) for x in embedding) + "]"


_SQL = """
    SELECT event_id, embedding <=> $1::vector AS distance
    FROM events
    WHERE tenant_id = $2 AND embedding IS NOT NULL{agent}
    ORDER BY embedding <=> $1::vector
    LIMIT $3
"""
_SQL_TENANT = _SQL.format(agent="")
_SQL_AGENT = _SQL.format(agent=" AND agent_id = $4")


async def nearest_events(
    pool,
    tenant_id: str,
    embedding: list[float],
    *,
    agent: str | None,
    limit: int,
) -> list[tuple[str, float]]:
    """(event_id, cosine similarity) for the closest events, best first."""
    vector = pgvector_literal(embedding)
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("SET LOCAL plan_cache_mode = force_custom_plan")
            await conn.execute(f"SET LOCAL hnsw.ef_search = {ef_search()}")
            if _iterative_scan:
                await conn.execute("SET LOCAL hnsw.iterative_scan = relaxed_order")
            if agent:
                rows = await conn.fetch(_SQL_AGENT, vector, tenant_id, limit, agent)
            else:
                rows = await conn.fetch(_SQL_TENANT, vector, tenant_id, limit)
    # relaxed_order may return neighbours slightly out of order.
    hits = [(str(r["event_id"]), 1.0 - float(r["distance"])) for r in rows]
    hits.sort(key=lambda h: h[1], reverse=True)
    return hits
