"""Learn each subject's personal data at write time, find it at erasure time.

Erasure works by ``subject_id``, so personal data that arrives in an event not
tagged with that subject is missed (paper 2, E2: a note on Ben's case that
names Anna). This module closes that gap:

- At ingest, for an event tagged with a ``subject_id``, the strong identifiers
  in its content (email, phone, card, IBAN) are hashed into ``subject_pii``, so
  the subject is known by those values.
- At erasure of a subject, the retained events (everyone else's) are scanned
  for that subject's hashed identifiers, and for any names the caller supplies.
  The matches are reported, so nothing personal is silently left behind:
  identifier matches are ``auto`` (safe to act on), name matches are ``review``
  (a human confirms, because names collide).

Only hashes are stored, so the index is not itself a new plaintext store of
personal data; erasing a subject drops their hashes too.
"""

from __future__ import annotations

import json
import re
from typing import Any

from db.connection import get_pool
from services import pii_match
from services.subject_keys import reveal

# Stream the residual scan in batches (keyset by sequence_no) and cap the number
# of reported matches, so a scan over a very large tenant stays in bounded memory.
_SCAN_BATCH = 5000
_MAX_RESIDUAL = 1000


async def learn(tenant_id: str, subject_id: str, data: Any) -> int:
    """Index the strong identifiers found in a tagged event's data. Returns how
    many (value, subject) pairs were recorded."""
    text = data if isinstance(data, str) else json.dumps(data, default=str)
    pool = get_pool()
    n = 0
    for kind, literal, _s, _e in pii_match.detect_identifiers(text):
        await pool.execute(
            """
            INSERT INTO subject_pii (tenant_id, value_hash, subject_id, kind)
            VALUES ($1, $2, $3, $4)
            ON CONFLICT (tenant_id, value_hash, subject_id) DO NOTHING
            """,
            tenant_id,
            pii_match.value_hash(literal, identifier=True),
            subject_id,
            kind,
        )
        n += 1
    return n


async def forget(tenant_id: str, subject_id: str) -> None:
    """Drop a subject's indexed hashes (part of erasing the subject)."""
    await get_pool().execute(
        "DELETE FROM subject_pii WHERE tenant_id = $1 AND subject_id = $2", tenant_id, subject_id)


async def residual_mentions(
    tenant_id: str, subject_id: str, *, names: list[str] | None = None
) -> list[dict]:
    """Find the subject's personal data still present in retained events.

    Call after the subject's own events are deleted, so only *other* events are
    scanned. Returns one entry per (event, value) match: identifiers from the
    index as ``auto``; supplied names as ``review``. Deduplicated per event and
    kind."""
    pool = get_pool()
    rows = await pool.fetch(
        "SELECT value_hash, kind FROM subject_pii WHERE tenant_id = $1 AND subject_id = $2",
        tenant_id, subject_id)
    hashes = {r["value_hash"]: r["kind"] for r in rows}
    wanted_names = [n.lower() for n in (names or []) if n.strip()]
    if not hashes and not wanted_names:
        return []

    found: list[dict] = []
    seen: set[tuple[str, str]] = set()

    def add(event_id: str, kind: str, confidence: str) -> None:
        key = (event_id, kind)
        if key not in seen and len(found) < _MAX_RESIDUAL:
            seen.add(key)
            found.append({"event_id": event_id, "kind": kind, "confidence": confidence})

    # Stream the tenant's events in batches (keyset by sequence_no) so a scan at
    # any scale runs in bounded memory instead of loading every row at once.
    after = 0
    while len(found) < _MAX_RESIDUAL:
        events = await pool.fetch(
            """
            SELECT event_id, data, metadata, sequence_no FROM events
            WHERE tenant_id = $1 AND sequence_no > $2
            ORDER BY sequence_no LIMIT $3
            """,
            tenant_id, after, _SCAN_BATCH)
        if not events:
            break
        for e in events:
            eid = str(e["event_id"])
            # Open a sealed event so a mention inside it is scanned: while the
            # holding subject's key lives, that mention is still recoverable. An
            # event whose key is gone reveals the erased marker, so it is skipped.
            data = await reveal(tenant_id, e["data"], e["metadata"])
            text = data if isinstance(data, str) else json.dumps(data, default=str)
            for kind, literal, _s, _e in pii_match.detect_identifiers(text):
                if pii_match.value_hash(literal, identifier=True) in hashes:
                    add(eid, kind, "auto")
            low = text.lower()
            for name in wanted_names:
                # Whole-word, so "anna" does not hit "annabelle".
                if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", low):
                    add(eid, "name", "review")
        after = events[-1]["sequence_no"]
        if len(events) < _SCAN_BATCH:
            break

    return found
