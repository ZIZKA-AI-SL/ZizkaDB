"""Verify event and erasure authenticity against registered public keys.

EXPERIMENTAL / opt-in (see services/signing.py). Default off; when off the write
and erase paths are unchanged. Prefer enabling anchoring (TSA_URL) first, which
is the proportionate defence for most deployments.

Sits on top of services/signing.py and the key tables (db/connection.py):

- An agent registers an Ed25519 public key. Once it has one, every event of
  that agent must carry a signature that verifies over its content, so a
  fabricated appended event is caught (A10).
- An erasure authoriser (e.g. a DPO) registers a key and signs an authorisation
  to erase a subject. With REQUIRE_ERASURE_AUTH on, a whole-subject erasure is
  refused unless a valid authorisation is on record, so a forged erasure cannot
  be made through the API (A7); and verify reports any erased subject lacking
  one.

Private keys never reach the server; only public keys and signatures are stored.
"""

from __future__ import annotations

import json
import os

from db.connection import get_pool
from services import signing


def require_event_signatures() -> bool:
    return os.getenv("REQUIRE_EVENT_SIGNATURES", "").lower() in ("1", "true", "yes", "on")


def require_erasure_auth() -> bool:
    return os.getenv("REQUIRE_ERASURE_AUTH", "").lower() in ("1", "true", "yes", "on")


# --- agent event signatures (A10) -------------------------------------------


async def register_agent_key(tenant_id: str, agent_id: str, public_key: bytes) -> None:
    await get_pool().execute(
        """
        INSERT INTO agent_signing_keys (tenant_id, agent_id, public_key)
        VALUES ($1, $2, $3)
        ON CONFLICT (tenant_id, agent_id) DO UPDATE SET public_key = EXCLUDED.public_key
        """,
        tenant_id, agent_id, public_key,
    )


async def agent_public_key(tenant_id: str, agent_id: str) -> bytes | None:
    row = await get_pool().fetchval(
        "SELECT public_key FROM agent_signing_keys WHERE tenant_id = $1 AND agent_id = $2",
        tenant_id, agent_id)
    return bytes(row) if row is not None else None


async def verify_ingest(
    tenant_id: str, *, agent: str, event: str, data, parent_id, session_id, metadata,
    signature: bytes | None,
) -> str:
    """Check an incoming event's signature at write time, over exactly the
    content the SDK signed (before the server augments metadata or redacts).
    Returns: 'no_key' (agent has registered none), 'missing' (key but no
    signature), 'invalid', or 'ok'."""
    key = await agent_public_key(tenant_id, agent)
    if key is None:
        return "no_key"
    if signature is None:
        return "missing"
    msg = signing.event_message(
        agent=agent, event=event, data=data,
        parent_id=parent_id, session_id=session_id, metadata=metadata)
    return "ok" if signing.verify(key, msg, signature) else "invalid"


def _obj(v):
    if isinstance(v, str):
        try:
            return json.loads(v)
        except (ValueError, TypeError):
            return v
    return v


def _binds_to_row(content: dict, agent_id: str, r) -> bool:
    """Whether the signed content matches the stored row, so a valid signature
    cannot be kept while the row's data is changed. Server-added metadata keys
    (written_by, supersedes, importance) are a superset, so the signed metadata
    only has to be contained in the row's. Sealed data is ciphertext and cannot
    be compared, so for it the signature alone is trusted."""
    from services import subject_crypto

    if content.get("agent") != agent_id or content.get("event") != r["event_type"]:
        return False
    row_parent = str(r["parent_event_id"]) if r["parent_event_id"] else None
    if content.get("parent_id") != row_parent or content.get("session_id") != r["session_id"]:
        return False
    row_data = _obj(r["data"])
    if not subject_crypto.is_envelope(row_data) and content.get("data") != row_data:
        return False
    row_meta = _obj(r["metadata"]) or {}
    for k, v in (content.get("metadata") or {}).items():
        if row_meta.get(k) != v:
            return False
    return True


# How many rows to hold in memory at once, and how many ids to keep as a sample
# for each problem category (the counts are exact; the id lists are bounded so a
# 100M-event agent cannot blow memory through the result).
_VERIFY_BATCH = 5000
_SAMPLE_CAP = 1000


async def verify_agent_events(tenant_id: str, agent_id: str) -> dict:
    """Offline-verify every event of an agent that has a registered key. A
    signature is checked against the exact bytes the agent signed (stored in
    signed_payload), then those bytes are bound to the stored row. Streams the
    events in batches (keyset by sequence_no) so it runs in bounded memory at any
    scale. Returns exact counts plus a bounded sample of ids per category:
    signature_missing (no signature), signature_invalid (bad signature),
    payload_mismatch (valid signature but the row's content was changed since)."""
    key = await agent_public_key(tenant_id, agent_id)
    if key is None:
        return {"enforced": False, "checked": 0, "verified": 0,
                "signature_missing": [], "signature_invalid": [], "payload_mismatch": [],
                "signature_missing_count": 0, "signature_invalid_count": 0,
                "payload_mismatch_count": 0}

    missing: list[str] = []
    invalid: list[str] = []
    mismatch: list[str] = []
    n_missing = n_invalid = n_mismatch = verified = checked = 0
    pool = get_pool()
    after = 0

    def _flag(bucket: list[str], count: int, eid: str) -> int:
        if count < _SAMPLE_CAP:
            bucket.append(eid)
        return count + 1

    while True:
        rows = await pool.fetch(
            """
            SELECT event_id, event_type, data, parent_event_id, session_id, metadata,
                   signature, signed_payload, sequence_no
            FROM events
            WHERE tenant_id = $1 AND agent_id = $2 AND sequence_no > $3
            ORDER BY sequence_no
            LIMIT $4
            """,
            tenant_id, agent_id, after, _VERIFY_BATCH)
        if not rows:
            break
        for r in rows:
            checked += 1
            eid = str(r["event_id"])
            if r["signature"] is None:
                n_missing = _flag(missing, n_missing, eid)
                continue
            sig = bytes(r["signature"])
            if r["signed_payload"] is not None:
                payload = bytes(r["signed_payload"])
                if not signing.verify(key, payload, sig):
                    n_invalid = _flag(invalid, n_invalid, eid)
                    continue
                content = signing.parse_event_message(payload)
                if content is None or not _binds_to_row(content, agent_id, r):
                    n_mismatch = _flag(mismatch, n_mismatch, eid)
                    continue
                verified += 1
            else:
                # Legacy signed event with no stored payload: best-effort recompute
                # from the row (can drift with jsonb normalisation).
                msg = signing.event_message(
                    agent=agent_id, event=r["event_type"], data=_obj(r["data"]),
                    parent_id=str(r["parent_event_id"]) if r["parent_event_id"] else None,
                    session_id=r["session_id"], metadata=_obj(r["metadata"]))
                if signing.verify(key, msg, sig):
                    verified += 1
                else:
                    n_invalid = _flag(invalid, n_invalid, eid)
        after = rows[-1]["sequence_no"]
        if len(rows) < _VERIFY_BATCH:
            break

    return {"enforced": True, "checked": checked, "verified": verified,
            "signature_missing": missing, "signature_invalid": invalid,
            "payload_mismatch": mismatch,
            "signature_missing_count": n_missing, "signature_invalid_count": n_invalid,
            "payload_mismatch_count": n_mismatch}


# --- erasure authorisation (A7) ---------------------------------------------


async def register_authorizer(tenant_id: str, label: str, public_key: bytes) -> None:
    await get_pool().execute(
        """
        INSERT INTO erasure_authorizers (tenant_id, label, public_key)
        VALUES ($1, $2, $3)
        ON CONFLICT (tenant_id, label) DO UPDATE SET public_key = EXCLUDED.public_key
        """,
        tenant_id, label, public_key,
    )


async def _authorizer_keys(tenant_id: str) -> list[bytes]:
    rows = await get_pool().fetch(
        "SELECT public_key FROM erasure_authorizers WHERE tenant_id = $1", tenant_id)
    return [bytes(r["public_key"]) for r in rows]


async def record_authorization(
    tenant_id: str, *, subject_id: str, reason: str, issued_at: str,
    public_key: bytes, signature: bytes,
) -> bool:
    """Record a signed authorisation to erase a subject. The signer's key must
    be a registered authoriser and the signature must verify; otherwise nothing
    is stored and this returns False."""
    if public_key not in await _authorizer_keys(tenant_id):
        return False
    msg = signing.authorization_message(
        tenant_id=tenant_id, subject_id=subject_id, reason=reason, issued_at=issued_at)
    if not signing.verify(public_key, msg, signature):
        return False
    await get_pool().execute(
        """
        INSERT INTO erasure_authorizations
            (tenant_id, subject_id, issued_at, reason, public_key, signature)
        VALUES ($1, $2, $3, $4, $5, $6)
        ON CONFLICT (tenant_id, subject_id, issued_at) DO NOTHING
        """,
        tenant_id, subject_id, issued_at, reason, public_key, signature,
    )
    return True


async def has_valid_authorization(tenant_id: str, subject_id: str) -> bool:
    """Whether a recorded authorisation for the subject still verifies against a
    currently-registered authoriser key (revoking a key revokes its erasures)."""
    rows = await get_pool().fetch(
        """
        SELECT reason, issued_at, public_key, signature
        FROM erasure_authorizations WHERE tenant_id = $1 AND subject_id = $2
        """,
        tenant_id, subject_id)
    if not rows:
        return False
    keys = await _authorizer_keys(tenant_id)
    for r in rows:
        pk = bytes(r["public_key"])
        if pk not in keys:
            continue
        msg = signing.authorization_message(
            tenant_id=tenant_id, subject_id=subject_id, reason=r["reason"],
            issued_at=r["issued_at"])
        if signing.verify(pk, msg, bytes(r["signature"])):
            return True
    return False
