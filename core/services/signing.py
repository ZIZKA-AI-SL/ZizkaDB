"""Authenticity for events and erasures: signatures a DB-access party can't forge.

EXPERIMENTAL / opt-in, off by default. This closes the two attacks (A7, A10)
that only matter against an adversary who can already write the database. For
most deployments the hash chain plus anchoring (services/anchoring.py, enable
with TSA_URL) is the proportionate defence; turn that on first. These
signatures are server-side only so far: the SDK does not yet generate agent
keys or sign events, and the check is additive (attest.verify_agent_events),
not folded into the default /events/verify path. Do not build the SDK-signing
and verifier-integration rollout without a concrete driver (a paper claim or a
customer/regulator needing per-agent non-repudiation).

The hash chain (services/audit_chain.py) shows that nothing was changed after a
recorded head, and anchoring (services/anchoring.py) binds heads to a time. But
a party who can write the database can still do two things the chain alone does
not catch (paper 2, E1):

- A10, append a fabricated event with valid links, and
- A7, forge an erasure that looks exactly like a lawful one.

Both are closed by a signature over content, made with a private key the server
never holds:

- An **agent** signs each event over its client-supplied content (tenant, agent,
  event type, data, parent, session, metadata). The server stores the signature
  and the agent's registered public key; it cannot mint a new signed event,
  because it does not have the private key. A fabricated event has no valid
  signature (A10 closed).
- An **erasure authoriser** (e.g. a DPO) signs each erasure receipt's digest.
  A forged receipt carries no valid authorisation signature (A7 closed).

Ed25519 (deterministic, 32-byte keys, 64-byte signatures). This module is the
primitive + canonical-message layer; storage, the write path and the verifier
call it. Keys are registered out of band; private keys never reach the server.
"""

from __future__ import annotations

import json
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)


def generate_keypair() -> tuple[bytes, bytes]:
    """A new (private, public) Ed25519 key pair, raw 32-byte encodings."""
    priv = Ed25519PrivateKey.generate()
    from cryptography.hazmat.primitives import serialization

    raw_priv = priv.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    raw_pub = priv.public_key().public_bytes(
        encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw
    )
    return raw_priv, raw_pub


def sign(private_key: bytes, message: bytes) -> bytes:
    return Ed25519PrivateKey.from_private_bytes(private_key).sign(message)


def verify(public_key: bytes, message: bytes, signature: bytes) -> bool:
    try:
        Ed25519PublicKey.from_public_bytes(public_key).verify(signature, message)
        return True
    except (InvalidSignature, ValueError):
        return False


def _canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")


_EVENT_PREFIX = b"zizkadb-event-v1\n"


def parse_event_message(payload: bytes) -> dict | None:
    """Recover the content dict from a stored signed payload, or None if it is
    not a valid event message."""
    if not payload.startswith(_EVENT_PREFIX):
        return None
    try:
        obj = json.loads(payload[len(_EVENT_PREFIX):].decode("utf-8"))
        return obj if isinstance(obj, dict) else None
    except (ValueError, UnicodeDecodeError):
        return None


def event_message(
    *,
    agent: str,
    event: str,
    data: Any,
    parent_id: str | None,
    session_id: str | None,
    metadata: Any,
) -> bytes:
    """The bytes an agent signs for an event: its client-supplied content, in a
    canonical form. No tenant_id: the agent's key is registered per (tenant,
    agent), so the tenant is bound by which key verifies, and the SDK only has
    an API key, not the tenant UUID. Server-assigned fields (sequence_no,
    timestamp) are covered by the hash chain and anchoring, not by this
    signature, since the agent does not know them at signing time. The SDK and
    the server build this identically (json, sorted keys, no spaces)."""
    return _EVENT_PREFIX + _canonical({
        "agent": agent,
        "event": event,
        "data": data,
        "parent_id": parent_id,
        "session_id": session_id,
        "metadata": metadata,
    })


def authorization_message(*, tenant_id: str, subject_id: str, reason: str, issued_at: str) -> bytes:
    """The bytes an erasure authoriser (e.g. a DPO) signs to authorise erasing a
    subject: who, why and when. An erasure without a matching valid signature is
    not lawful, so a forged one is caught (A7)."""
    return b"zizkadb-erasure-v1\n" + _canonical({
        "tenant_id": tenant_id,
        "subject_id": subject_id,
        "reason": reason,
        "issued_at": issued_at,
    })
