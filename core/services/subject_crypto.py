"""Crypto-shredding: make erasure destroy a key, not overwrite bytes.

GDPR Article 17 erasure on an append-only store cannot rely on physically
overwriting rows: Postgres keeps the old tuple until a vacuum, the write-ahead
log keeps it until it recycles, and backups taken earlier keep it for good. A
``VACUUM FULL`` scrubs only the live data files, never the WAL or the backups.

Instead, personal data is stored encrypted under a per-subject data key (DEK).
Erasing a subject destroys that subject's DEK; every copy of the ciphertext
(live rows, dead tuples, WAL, old backups) becomes unrecoverable noise at once,
with no rewrite and no ``VACUUM FULL``. Reclaiming the dead bytes is then just
housekeeping that autovacuum does on its own schedule, and timing no longer
affects the erasure guarantee.

Layout (envelope encryption):

- Each (tenant, subject) has a 256-bit DEK. The DEK is wrapped (encrypted) with
  a master key held by the key provider, and only the wrapped form is stored.
- Event content is sealed with the DEK into a JSON-serialisable envelope that
  carries no plaintext, so it can live in the ``events.data`` column and be
  hashed into the checksum like any other value. The verifier hashes the
  ciphertext, so the chain still verifies after the key is gone.
- The master key never leaves the provider. The provider is pluggable
  (:class:`KeyProvider`): self-hosted uses a local master key, managed cloud
  can back it with a KMS whose destroys are global and cannot be restored from
  a backup (the one requirement for the backup guarantee to hold).

This module is the primitive layer: AEAD seal/open, key wrap/unwrap and a key
provider over a pluggable store. Binding to Postgres and to the write and
forget paths lives in the services that call it.
"""

from __future__ import annotations

import base64
import os
import secrets
from typing import Any, Protocol

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

# Marks a value in event data/metadata as a sealed envelope, and versions the
# format so the reader knows how to open it (and future formats stay distinct).
ENVELOPE_MARKER = "__zenc__"
ENVELOPE_VERSION = 1
ALG = "A256GCM"  # AES-256-GCM, 96-bit nonce, 128-bit tag (AEAD)

_NONCE_BYTES = 12
_KEY_BYTES = 32


class CryptoShredded(Exception):
    """The data key is gone: the content was crypto-shredded and cannot be read.

    Raised instead of returning plaintext so a caller never silently treats an
    erased value as missing-but-recoverable."""


def _b64e(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _b64d(text: str) -> bytes:
    return base64.b64decode(text)


def new_data_key() -> bytes:
    """A fresh 256-bit data key."""
    return AESGCM.generate_key(bit_length=256)


def _aad(tenant_id: str, subject_id: str) -> bytes:
    """Bind ciphertext to its (tenant, subject) so an envelope cannot be moved
    under a different subject's key and opened. Authenticated, not encrypted."""
    return f"zizkadb-subject-v1\n{tenant_id}\n{subject_id}".encode()


def wrap_key(master_key: bytes, dek: bytes, tenant_id: str, subject_id: str) -> bytes:
    """Encrypt (wrap) a DEK under the master key. Returns nonce || ciphertext."""
    nonce = secrets.token_bytes(_NONCE_BYTES)
    ct = AESGCM(master_key).encrypt(nonce, dek, _aad(tenant_id, subject_id))
    return nonce + ct


def unwrap_key(master_key: bytes, wrapped: bytes, tenant_id: str, subject_id: str) -> bytes:
    """Recover a DEK wrapped by :func:`wrap_key`. Raises on a wrong master key
    or tampered wrap."""
    nonce, ct = wrapped[:_NONCE_BYTES], wrapped[_NONCE_BYTES:]
    return AESGCM(master_key).decrypt(nonce, ct, _aad(tenant_id, subject_id))


def seal(dek: bytes, plaintext: str, tenant_id: str, subject_id: str) -> dict[str, Any]:
    """Seal plaintext into a JSON-serialisable envelope. No plaintext remains in
    the result; the nonce and ciphertext are base64."""
    nonce = secrets.token_bytes(_NONCE_BYTES)
    ct = AESGCM(dek).encrypt(nonce, plaintext.encode("utf-8"), _aad(tenant_id, subject_id))
    return {ENVELOPE_MARKER: ENVELOPE_VERSION, "alg": ALG, "n": _b64e(nonce), "ct": _b64e(ct)}


def open_envelope(dek: bytes, envelope: dict[str, Any], tenant_id: str, subject_id: str) -> str:
    """Open an envelope sealed by :func:`seal`. Raises :class:`CryptoShredded`
    if the key no longer opens it (wrong/destroyed key or tampering)."""
    if not is_envelope(envelope):
        raise ValueError("not a sealed envelope")
    try:
        nonce = _b64d(envelope["n"])
        ct = _b64d(envelope["ct"])
        return AESGCM(dek).decrypt(nonce, ct, _aad(tenant_id, subject_id)).decode("utf-8")
    except InvalidTag as e:
        raise CryptoShredded("data key does not open this envelope") from e


def is_envelope(value: Any) -> bool:
    """True for a dict produced by :func:`seal`."""
    return isinstance(value, dict) and value.get(ENVELOPE_MARKER) == ENVELOPE_VERSION


# --- Key provider: DEKs over a pluggable wrapped-key store -------------------


class WrappedKeyStore(Protocol):
    """Persists wrapped DEKs. The production store is a Postgres table; tests
    use the in-memory one below. A destroy must be permanent and must not be
    resurrectable from a backup (see module docstring)."""

    async def get(self, tenant_id: str, subject_id: str) -> bytes | None: ...

    async def put(self, tenant_id: str, subject_id: str, wrapped: bytes) -> None: ...

    async def delete(self, tenant_id: str, subject_id: str) -> bool: ...


class InMemoryWrappedKeyStore:
    """Non-persistent store for tests and single-process dev."""

    def __init__(self) -> None:
        self._keys: dict[tuple[str, str], bytes] = {}

    async def get(self, tenant_id: str, subject_id: str) -> bytes | None:
        return self._keys.get((tenant_id, subject_id))

    async def put(self, tenant_id: str, subject_id: str, wrapped: bytes) -> None:
        # A subject's key is written once and never overwritten, so a racing
        # creator cannot replace a key already in use (matches the Postgres
        # store's ON CONFLICT DO NOTHING).
        self._keys.setdefault((tenant_id, subject_id), wrapped)

    async def delete(self, tenant_id: str, subject_id: str) -> bool:
        return self._keys.pop((tenant_id, subject_id), None) is not None


class KeyProvider(Protocol):
    """Hands out per-subject DEKs and destroys them. The envelope in a row never
    holds the key, only the provider can produce it, so destroying it here is
    what makes every copy of the ciphertext unreadable."""

    async def data_key(self, tenant_id: str, subject_id: str, *, create: bool = True) -> bytes | None: ...

    async def destroy(self, tenant_id: str, subject_id: str) -> bool: ...


class LocalKeyProvider:
    """Wraps DEKs under a local master key and keeps them in a store.

    The master key is 32 bytes. In production it must be supplied out of band
    (``ZIZKADB_MASTER_KEY``, base64); a missing key is an error there rather
    than a silent dev key that would make "encrypted" meaningless."""

    def __init__(self, master_key: bytes, store: WrappedKeyStore | None = None) -> None:
        if len(master_key) != _KEY_BYTES:
            raise ValueError(f"master key must be {_KEY_BYTES} bytes, got {len(master_key)}")
        self._master = master_key
        self._store = store if store is not None else InMemoryWrappedKeyStore()

    async def data_key(self, tenant_id: str, subject_id: str, *, create: bool = True) -> bytes | None:
        wrapped = await self._store.get(tenant_id, subject_id)
        if wrapped is None:
            if not create:
                return None
            dek = new_data_key()
            await self._store.put(tenant_id, subject_id, wrap_key(self._master, dek, tenant_id, subject_id))
            # Re-read so a racing creator's key wins for everyone (the store
            # does not overwrite), rather than returning a key that was never
            # stored and could not open rows the winner sealed.
            wrapped = await self._store.get(tenant_id, subject_id)
            if wrapped is None:
                return None
        return unwrap_key(self._master, wrapped, tenant_id, subject_id)

    async def destroy(self, tenant_id: str, subject_id: str) -> bool:
        """Crypto-shred: drop the wrapped DEK. After this, no copy of the
        subject's ciphertext can be opened. Idempotent: ``False`` if already
        gone."""
        return await self._store.delete(tenant_id, subject_id)


def seal_enabled() -> bool:
    """Whether the write path seals subject data at rest. Off by default:
    turning it on makes sealed events' content encrypted at rest (so it is not
    keyword- or semantically searchable) and readable only through the live
    display paths that decrypt. Set ``SUBJECT_CRYPTO_SEAL=1`` to enable."""
    return os.getenv("SUBJECT_CRYPTO_SEAL", "").lower() in ("1", "true", "yes", "on")


def master_key_from_env(env: str = "ZIZKADB_MASTER_KEY") -> bytes:
    """Read the base64 master key from the environment.

    Outside production a missing key yields a deterministic, clearly-marked dev
    key so tests and local runs work; in production (``ENV=production``) a
    missing or malformed key is fatal, because a wrong key silently turns
    crypto-shredding into plaintext-in-a-box."""
    raw = os.getenv(env)
    if raw:
        key = _b64d(raw)
        if len(key) != _KEY_BYTES:
            raise ValueError(f"{env} must decode to {_KEY_BYTES} bytes, got {len(key)}")
        return key
    if os.getenv("ENV", "").lower() == "production":
        raise RuntimeError(f"{env} must be set in production for crypto-shredding")
    # Dev only: a fixed, obviously-not-secret key. Never reached in production.
    return b"zizkadb-dev-master-key-not-secret"[:_KEY_BYTES].ljust(_KEY_BYTES, b"0")
