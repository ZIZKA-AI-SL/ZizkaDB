"""Crypto-shredding wired to Postgres: the key store and the forget path.

On real Postgres (schema + migrations, so subject_keys exists). Proves that a
tenant-wide subject erasure destroys the subject's data key and that the
ciphertext is then unreadable, with no VACUUM involved, and that an
agent-scoped forget leaves the shared key alone.
"""

import base64

import pytest

from api.memory import ForgetRequest, forget
from services import subject_crypto as sc
from services.event_write import write_event
from services.subject_keys import get_key_provider, reset_key_provider

pytestmark = pytest.mark.postgres

SUBJECT = "anna.berg"
SECRET = "Anna Berg, anna.berg@example.com, +34 600 112 233"


@pytest.fixture(autouse=True)
def _master_key(monkeypatch):
    monkeypatch.setenv("ZIZKADB_MASTER_KEY", base64.b64encode(sc.new_data_key()).decode())
    reset_key_provider()
    yield
    reset_key_provider()


async def _new_tenant(pg_db, name="acme"):
    return str(await pg_db.fetchval("INSERT INTO tenants (name) VALUES ($1) RETURNING tenant_id", name))


async def test_store_creates_persists_and_shreds(pg_db):
    provider = get_key_provider()
    tenant = await _new_tenant(pg_db)

    dek = await provider.data_key(tenant, SUBJECT)
    env = sc.seal(dek, SECRET, tenant, SUBJECT)
    assert sc.open_envelope(dek, env, tenant, SUBJECT) == SECRET

    # The wrapped key is persisted, and it is not the raw key or the plaintext.
    wrapped = await pg_db.fetchval(
        "SELECT wrapped_key FROM subject_keys WHERE tenant_id = $1 AND subject_id = $2", tenant, SUBJECT)
    assert wrapped is not None and bytes(wrapped) != dek

    # Crypto-shred: destroy the key. The row goes; the ciphertext in `env`
    # (standing in for any dead tuple / WAL / backup copy) is now unreadable
    # with no vacuum. A fresh key for the same subject cannot open the old data.
    assert await provider.destroy(tenant, SUBJECT) is True
    assert await pg_db.fetchval(
        "SELECT 1 FROM subject_keys WHERE tenant_id = $1 AND subject_id = $2", tenant, SUBJECT) is None
    assert await provider.destroy(tenant, SUBJECT) is False  # idempotent

    reset_key_provider()
    dek2 = await get_key_provider().data_key(tenant, SUBJECT)
    with pytest.raises(sc.CryptoShredded):
        sc.open_envelope(dek2, env, tenant, SUBJECT)


async def test_key_is_stable_and_per_subject(pg_db):
    provider = get_key_provider()
    tenant = await _new_tenant(pg_db)
    assert await provider.data_key(tenant, SUBJECT) == await provider.data_key(tenant, SUBJECT)
    await provider.data_key(tenant, "ben.okafor")
    await provider.destroy(tenant, SUBJECT)
    assert await provider.data_key(tenant, "ben.okafor", create=False) is not None


async def test_tenant_wide_subject_forget_shreds_the_key(pg_db, monkeypatch):
    monkeypatch.setattr("services.embeddings.get_redis", lambda: (_ for _ in ()).throw(RuntimeError("no redis")))
    provider = get_key_provider()
    tenant = await _new_tenant(pg_db)

    dek = await provider.data_key(tenant, SUBJECT)
    env = sc.seal(dek, SECRET, tenant, SUBJECT)
    await write_event(tenant_id=tenant, agent="bot", event="claim",
                      data=env, metadata={"subject_id": SUBJECT})

    # A full (tenant-wide) credential: no agent_id, no key_id.
    out = await forget(
        ForgetRequest(field="metadata", filter_key="subject_id", filter_value=SUBJECT),
        tenant={"tenant_id": tenant},
    )
    assert out["deleted_events"] == 1
    assert out["key_shredded"] is True
    assert await pg_db.fetchval(
        "SELECT 1 FROM subject_keys WHERE tenant_id = $1 AND subject_id = $2", tenant, SUBJECT) is None


async def test_agent_scoped_forget_does_not_shred_shared_key(pg_db, monkeypatch):
    monkeypatch.setattr("services.embeddings.get_redis", lambda: (_ for _ in ()).throw(RuntimeError("no redis")))
    provider = get_key_provider()
    tenant = await _new_tenant(pg_db)
    await provider.data_key(tenant, SUBJECT)
    await write_event(tenant_id=tenant, agent="bot", event="claim",
                      data={"note": "x"}, metadata={"subject_id": SUBJECT})

    out = await forget(
        ForgetRequest(field="metadata", filter_key="subject_id", filter_value=SUBJECT),
        tenant={"tenant_id": tenant, "agent_id": "bot"},
    )
    assert out["key_shredded"] is False
    assert await pg_db.fetchval(
        "SELECT 1 FROM subject_keys WHERE tenant_id = $1 AND subject_id = $2", tenant, SUBJECT) is not None
