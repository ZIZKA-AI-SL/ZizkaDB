"""Event and erasure authenticity on real Postgres (paper 2, A10 and A7)."""

import pytest

from api.memory import ForgetRequest, forget
from services import attest, signing
from services.event_write import write_event

pytestmark = pytest.mark.postgres


async def _tenant(pg_db):
    return str(await pg_db.fetchval("INSERT INTO tenants (name) VALUES ('acme') RETURNING tenant_id"))


def _sign_event(priv, *, tenant_id, agent, event, data, parent_id=None, session_id=None, metadata=None):
    return signing.sign(priv, signing.event_message(
        tenant_id=tenant_id, agent=agent, event=event, data=data,
        parent_id=parent_id, session_id=session_id, metadata=metadata))


async def test_a10_signed_events_verify_and_a_forged_one_is_caught(pg_db):
    tenant = await _tenant(pg_db)
    priv, pub = signing.generate_keypair()
    await attest.register_agent_key(tenant, "bot", pub)

    data = {"outcome": "approved", "amount": 1830.5}
    sig = _sign_event(priv, tenant_id=tenant, agent="bot", event="decision", data=data)
    await write_event(tenant_id=tenant, agent="bot", event="decision", data=data, signature=sig)

    res = await attest.verify_agent_events(tenant, "bot")
    assert res["enforced"] and res["verified"] == 1
    assert res["signature_missing"] == [] and res["signature_invalid"] == []

    # A forger appends a fabricated event signed with their own key.
    forger_priv, _ = signing.generate_keypair()
    bad_data = {"outcome": "approved", "amount": 1_000_000}
    bad_sig = _sign_event(forger_priv, tenant_id=tenant, agent="bot", event="payout", data=bad_data)
    fabricated = await write_event(tenant_id=tenant, agent="bot", event="payout",
                                   data=bad_data, signature=bad_sig)

    res = await attest.verify_agent_events(tenant, "bot")
    assert res["verified"] == 1
    assert res["signature_invalid"] == [fabricated["event_id"]]  # A10 caught


async def test_unsigned_event_is_flagged_once_the_agent_has_a_key(pg_db):
    tenant = await _tenant(pg_db)
    unsigned = await write_event(tenant_id=tenant, agent="bot", event="step", data={"x": 1})
    # No key yet: nothing enforced.
    assert (await attest.verify_agent_events(tenant, "bot"))["enforced"] is False

    _, pub = signing.generate_keypair()
    await attest.register_agent_key(tenant, "bot", pub)
    res = await attest.verify_agent_events(tenant, "bot")
    assert res["enforced"] and res["signature_missing"] == [unsigned["event_id"]]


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
