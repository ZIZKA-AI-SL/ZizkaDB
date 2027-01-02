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
from services.subject_keys import ERASED_MARKER, get_key_provider, reset_key_provider, reveal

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
    monkeypatch.setenv("SUBJECT_CRYPTO_SEAL", "1")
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


async def _stored(pg_db, tenant, event_id):
    return await pg_db.fetchval(
        "SELECT data::text FROM events WHERE event_id = $1 AND tenant_id = $2", event_id, tenant)


async def test_seal_on_write_is_opaque_at_rest_and_revealed_on_read(pg_db, monkeypatch):
    monkeypatch.setenv("SUBJECT_CRYPTO_SEAL", "1")
    tenant = await _new_tenant(pg_db)
    data = {"text": SECRET, "claim": "C-A1"}

    res = await write_event(tenant_id=tenant, agent="bot", event="claim",
                            data=data, metadata={"subject_id": SUBJECT})
    event_id = res["event_id"]

    # At rest the row holds a sealed envelope, no plaintext, and is not indexed.
    raw = await _stored(pg_db, tenant, event_id)
    assert sc.ENVELOPE_MARKER in raw
    for marker in ("Anna Berg", "anna.berg@example.com", "+34 600 112 233"):
        assert marker not in raw
    assert res["index_status"] == "skipped"

    # A live read reveals the original data.
    row = await pg_db.fetchrow(
        "SELECT data, metadata FROM events WHERE event_id = $1", event_id)
    assert await reveal(tenant, row["data"], row["metadata"]) == data


async def test_forget_then_read_shows_erased_not_ciphertext(pg_db, monkeypatch):
    monkeypatch.setenv("SUBJECT_CRYPTO_SEAL", "1")
    monkeypatch.setattr("services.embeddings.get_redis", lambda: (_ for _ in ()).throw(RuntimeError("no redis")))
    tenant = await _new_tenant(pg_db)
    # Two sealed events for Anna, plus one event for another subject.
    for i in range(2):
        await write_event(tenant_id=tenant, agent="bot", event="claim",
                          data={"text": SECRET, "i": i}, metadata={"subject_id": SUBJECT})
    keep = await write_event(tenant_id=tenant, agent="bot", event="note",
                             data={"text": "unrelated"}, metadata={"subject_id": "ben.okafor"})

    out = await forget(
        ForgetRequest(field="metadata", filter_key="subject_id", filter_value=SUBJECT),
        tenant={"tenant_id": tenant},
    )
    assert out["deleted_events"] == 2 and out["key_shredded"] is True

    # Ben's event is untouched and still readable.
    row = await pg_db.fetchrow("SELECT data, metadata FROM events WHERE event_id = $1", keep["event_id"])
    assert (await reveal(tenant, row["data"], row["metadata"]))["text"] == "unrelated"

    # Had a sealed Anna row survived (e.g. a tombstoned copy elsewhere), a read
    # would show the erased marker, never the ciphertext. Prove the key is gone.
    reset_key_provider()
    assert await get_key_provider().data_key(tenant, SUBJECT, create=False) is None
    env = sc.seal(sc.new_data_key(), SECRET, tenant, SUBJECT)  # stand-in sealed row
    # reveal cannot open it (its real key is destroyed); a fresh provider has no key.
    assert await reveal(tenant, env, {"subject_id": SUBJECT}) == ERASED_MARKER
