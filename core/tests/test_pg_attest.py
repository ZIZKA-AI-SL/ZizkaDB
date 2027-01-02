"""Event and erasure authenticity on real Postgres (paper 2, A10 and A7)."""

import pytest

from api.memory import ForgetRequest, forget
from services import attest, signing
from services.event_write import write_event

pytestmark = pytest.mark.postgres


async def _tenant(pg_db):
    return str(await pg_db.fetchval("INSERT INTO tenants (name) VALUES ('acme') RETURNING tenant_id"))


def _sign_event(priv, *, agent, event, data, parent_id=None, session_id=None, metadata=None):
    return signing.sign(priv, signing.event_message(
        agent=agent, event=event, data=data,
        parent_id=parent_id, session_id=session_id, metadata=metadata))


async def test_ingest_accepts_signed_and_rejects_forged(pg_db):
    tenant = await _tenant(pg_db)
    priv, pub = signing.generate_keypair()
    await attest.register_agent_key(tenant, "bot", pub)

    data = {"outcome": "approved", "amount": 1830.5}
    res = await write_event(tenant_id=tenant, agent="bot", event="decision", data=data,
                            signature=_sign_event(priv, agent="bot", event="decision", data=data))
    assert res["event_id"]

    v = await attest.verify_agent_events(tenant, "bot")
    assert v["enforced"] and v["verified"] == 1 and v["signature_invalid"] == []

    # A forger (a different key) cannot get an event accepted: rejected at ingest.
    forger_priv, _ = signing.generate_keypair()
    bad = {"outcome": "approved", "amount": 1_000_000}
    with pytest.raises(Exception) as ei:
        await write_event(tenant_id=tenant, agent="bot", event="payout", data=bad,
                          signature=_sign_event(forger_priv, agent="bot", event="payout", data=bad))
    assert getattr(ei.value, "status_code", None) == 400


async def test_offline_flags_a_directly_inserted_event(pg_db):
    # A row inserted straight into the database (bypassing write_event) has no
    # valid signature for the agent's key, so offline verification flags it (A10).
    tenant = await _tenant(pg_db)
    priv, pub = signing.generate_keypair()
    await attest.register_agent_key(tenant, "bot", pub)
    data = {"ok": True}
    await write_event(tenant_id=tenant, agent="bot", event="step", data=data,
                      signature=_sign_event(priv, agent="bot", event="step", data=data))
    await pg_db.execute(
        "INSERT INTO events (tenant_id, agent_id, event_type, data) "
        "VALUES ($1, 'bot', 'payout', '{\"amount\": 999}'::jsonb)", tenant)

    v = await attest.verify_agent_events(tenant, "bot")
    assert v["enforced"] and v["verified"] == 1 and len(v["signature_missing"]) == 1


async def test_require_signatures_rejects_unsigned(pg_db, monkeypatch):
    monkeypatch.setenv("REQUIRE_EVENT_SIGNATURES", "1")
    tenant = await _tenant(pg_db)
    _, pub = signing.generate_keypair()
    await attest.register_agent_key(tenant, "bot", pub)
    with pytest.raises(Exception) as ei:
        await write_event(tenant_id=tenant, agent="bot", event="step", data={"x": 1})
    assert getattr(ei.value, "status_code", None) == 400


async def test_a7_erasure_requires_a_valid_authorisation(pg_db, monkeypatch):
    monkeypatch.setenv("REQUIRE_ERASURE_AUTH", "1")
    monkeypatch.setattr("services.embeddings.get_redis", lambda: (_ for _ in ()).throw(RuntimeError("no redis")))
    tenant = await _tenant(pg_db)
    await write_event(tenant_id=tenant, agent="bot", event="claim",
                      data={"text": "x"}, metadata={"subject_id": "anna.berg"})

    req = ForgetRequest(field="metadata", filter_key="subject_id", filter_value="anna.berg")

    # No authorisation on record: the erasure is refused (A7 path).
    with pytest.raises(Exception) as ei:
        await forget(req, tenant={"tenant_id": tenant})
    assert getattr(ei.value, "status_code", None) == 403

    dpo_priv, dpo_pub = signing.generate_keypair()
    await attest.register_authorizer(tenant, "dpo", dpo_pub)

    issued = "2027-01-02T00:00:00+00:00"
    msg = signing.authorization_message(tenant_id=tenant, subject_id="anna.berg",
                                        reason="DSAR", issued_at=issued)
    # A forged authorisation (signed by a non-authoriser) is rejected.
    forger_priv, forger_pub = signing.generate_keypair()
    assert await attest.record_authorization(
        tenant, subject_id="anna.berg", reason="DSAR", issued_at=issued,
        public_key=forger_pub, signature=signing.sign(forger_priv, msg)) is False

    # The DPO's real authorisation is accepted, and the erasure now proceeds.
    assert await attest.record_authorization(
        tenant, subject_id="anna.berg", reason="DSAR", issued_at=issued,
        public_key=dpo_pub, signature=signing.sign(dpo_priv, msg)) is True

    out = await forget(req, tenant={"tenant_id": tenant})
    assert out["deleted_events"] == 1


async def test_sdk_signer_interops_with_server(pg_db):
    """The published SDK's signer and the server agree byte-for-byte: an event
    signed by the SDK is accepted and verifies (covers floats and non-ascii)."""
    import base64

    from zizkadb import signing as sdk_signing

    tenant = await _tenant(pg_db)
    signer = sdk_signing.Signer.load_or_create()
    await attest.register_agent_key(tenant, "bot", base64.b64decode(signer.public_key_b64()))

    data = {"amount": 1830.5, "note": "héllo", "n": 900}
    sig = signer.sign_event(agent="bot", event="decision", data=data,
                            parent_id=None, session_id=None, metadata={"subject_id": "anna.berg"})
    res = await write_event(tenant_id=tenant, agent="bot", event="decision", data=data,
                            metadata={"subject_id": "anna.berg"}, signature=base64.b64decode(sig))
    assert res["event_id"]

    v = await attest.verify_agent_events(tenant, "bot")
    assert v["verified"] == 1 and v["signature_invalid"] == []


async def test_offline_detects_data_changed_after_signing(pg_db):
    """A DB-access attacker edits a signed event's data but keeps the signature.
    Offline verification binds the signed payload to the row, so it is caught."""
    tenant = await _tenant(pg_db)
    priv, pub = signing.generate_keypair()
    await attest.register_agent_key(tenant, "bot", pub)
    data = {"amount": 100}
    res = await write_event(tenant_id=tenant, agent="bot", event="decision", data=data,
                            signature=_sign_event(priv, agent="bot", event="decision", data=data))
    await pg_db.execute(
        "UPDATE events SET data = '{\"amount\": 1000000}'::jsonb WHERE event_id = $1", res["event_id"])

    v = await attest.verify_agent_events(tenant, "bot")
    assert v["verified"] == 0 and v["payload_mismatch"] == [res["event_id"]]


async def test_verify_streams_across_batches(pg_db, monkeypatch):
    """Verification pages through events in batches; a tiny batch size must not
    miss, duplicate, or mis-flag any event across the boundaries."""
    monkeypatch.setattr(attest, "_VERIFY_BATCH", 2)
    tenant = await _tenant(pg_db)
    priv, pub = signing.generate_keypair()
    await attest.register_agent_key(tenant, "bot", pub)
    ids = []
    for i in range(5):
        d = {"i": i}
        r = await write_event(tenant_id=tenant, agent="bot", event="step", data=d,
                              signature=_sign_event(priv, agent="bot", event="step", data=d))
        ids.append(r["event_id"])

    v = await attest.verify_agent_events(tenant, "bot")
    assert v["checked"] == 5 and v["verified"] == 5

    # Tamper with an event in the first batch.
    await pg_db.execute("UPDATE events SET data='{\"i\": 99}'::jsonb WHERE event_id=$1", ids[0])
    v = await attest.verify_agent_events(tenant, "bot")
    assert v["checked"] == 5 and v["verified"] == 4 and v["payload_mismatch"] == [ids[0]]
