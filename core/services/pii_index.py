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

    events = await pool.fetch(
        "SELECT event_id, data, metadata FROM events WHERE tenant_id = $1", tenant_id)
    found: list[dict] = []
    seen: set[tuple[str, str]] = set()

    def add(event_id: str, kind: str, confidence: str) -> None:
        key = (event_id, kind)
        if key not in seen:
            seen.add(key)
            found.append({"event_id": event_id, "kind": kind, "confidence": confidence})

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

    return found
