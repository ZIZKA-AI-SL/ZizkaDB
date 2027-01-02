"""Postgres-backed wrapped-key store and the process-wide key provider.

The wrapped per-subject DEKs live in the ``subject_keys`` table (created by
db/connection.py). Destroying a row crypto-shreds the subject: see
:mod:`services.subject_crypto` for the guarantee. The master key that wraps
them comes from the environment via :func:`subject_crypto.master_key_from_env`.

Backup note: for the erasure guarantee to hold across backups, the key
material must not be resurrectable from a backup that restores the ciphertext.
With this local store the keys live in the same database as the data, so a
deployment that needs the backup guarantee must back ``subject_keys`` up
separately (or not at all) from the rest, or use a KMS-backed provider. A KMS
provider can replace :func:`get_key_provider` without touching callers.
"""

from __future__ import annotations

import json
from typing import Any

from db.connection import get_pool
from services import subject_crypto as sc

# Shown in place of content whose key has been destroyed (crypto-shredded) or
# that cannot be opened. A live read surfaces this instead of ciphertext.
ERASED_MARKER = {"__erased__": True}


class PgWrappedKeyStore:
    """Stores wrapped DEKs in the ``subject_keys`` table.

    A key is written once and never overwritten (``ON CONFLICT DO NOTHING``),
    so a racing creator cannot replace a key already sealing rows."""

    async def get(self, tenant_id: str, subject_id: str) -> bytes | None:
        row = await get_pool().fetchval(
            "SELECT wrapped_key FROM subject_keys WHERE tenant_id = $1 AND subject_id = $2",
            tenant_id,
            subject_id,
        )
        return bytes(row) if row is not None else None

    async def put(self, tenant_id: str, subject_id: str, wrapped: bytes) -> None:
        await get_pool().execute(
            """
            INSERT INTO subject_keys (tenant_id, subject_id, wrapped_key)
            VALUES ($1, $2, $3)
            ON CONFLICT (tenant_id, subject_id) DO NOTHING
            """,
            tenant_id,
            subject_id,
            wrapped,
        )

    async def delete(self, tenant_id: str, subject_id: str) -> bool:
        tag = await get_pool().execute(
            "DELETE FROM subject_keys WHERE tenant_id = $1 AND subject_id = $2",
            tenant_id,
            subject_id,
        )
        # asyncpg returns e.g. "DELETE 1"; a non-zero count means a row was shred.
        return tag.rsplit(" ", 1)[-1] != "0"


_provider: sc.KeyProvider | None = None


def get_key_provider() -> sc.KeyProvider:
    """The process-wide key provider (local master key + Postgres store).

    Cached after first use. A KMS-backed provider would be swapped in here."""
    global _provider
    if _provider is None:
        _provider = sc.LocalKeyProvider(sc.master_key_from_env(), PgWrappedKeyStore())
    return _provider


def reset_key_provider() -> None:
    """Drop the cached provider (tests that change the master key / env)."""
    global _provider
    _provider = None


def _as_obj(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (ValueError, TypeError):
            return value
    return value


async def reveal(tenant_id: str, data: Any, metadata: Any) -> Any:
    """Return event data for live display, opening a sealed envelope if present.

    Plain (unsealed) data is returned unchanged. A sealed envelope is opened
    with the subject's key; if the key is gone (crypto-shredded) or the
    envelope cannot be opened, returns :data:`ERASED_MARKER` rather than
    ciphertext. Evidence bundles and exports do not call this: they keep the
    sealed form on purpose, so an erased subject's content stays unreadable
    there too."""
    data = _as_obj(data)
    if not sc.is_envelope(data):
        return data
    subject_id = (_as_obj(metadata) or {}).get("subject_id") if metadata else None
    if not subject_id:
        # No subject to find the key by: leave the envelope as-is rather than
        # claim the content was erased.
        return data
    dek = await get_key_provider().data_key(tenant_id, str(subject_id), create=False)
    if dek is None:
        return dict(ERASED_MARKER)  # key destroyed: crypto-shredded
    try:
        return _as_obj(sc.open_envelope(dek, data, tenant_id, str(subject_id)))
    except sc.CryptoShredded:
        return dict(ERASED_MARKER)
