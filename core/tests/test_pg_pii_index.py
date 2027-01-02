"""Untagged personal data is found at erasure (paper 2, E2 residual mention).

On real Postgres with sealing on. Reproduces the E2 leftover: a note on Ben's
case that carries Anna's email and names her. Erasing Anna by subject_id never
touched it; the residual scan now reports it, identifier as auto, name as
review, while Ben's record stays intact.
"""

import base64

import pytest

from api.memory import ForgetRequest, forget
from services import subject_crypto as sc
from services.event_write import write_event
from services.subject_keys import reset_key_provider

pytestmark = pytest.mark.postgres

NAME, EMAIL, PHONE = "Anna Berg", "anna.berg@example.com", "+34 600 112 233"


@pytest.fixture(autouse=True)
def _seal_on(monkeypatch):
    monkeypatch.setenv("ZIZKADB_MASTER_KEY", base64.b64encode(sc.new_data_key()).decode())
    monkeypatch.setenv("SUBJECT_CRYPTO_SEAL", "1")
    monkeypatch.setattr("services.embeddings.get_redis", lambda: (_ for _ in ()).throw(RuntimeError("no redis")))
    reset_key_provider()
    yield
    reset_key_provider()


async def _tenant(pg_db):
    return str(await pg_db.fetchval("INSERT INTO tenants (name) VALUES ('acme') RETURNING tenant_id"))


async def test_residual_identifier_and_name_found_at_erasure(pg_db):
    tenant = await _tenant(pg_db)
    # Anna's own events teach her identifiers.
    await write_event(tenant_id=tenant, agent="bot", event="claim",
                      data={"text": f"{NAME} ({EMAIL}, {PHONE}) claim C-A1"},
                      metadata={"subject_id": "anna.berg"})
    # A note on Ben's case that carries Anna's email and names her (untagged).
    ben_note = await write_event(
        tenant_id=tenant, agent="bot", event="note",
        data={"text": f"Ben's neighbour {NAME} ({EMAIL}) saw the accident"},
        metadata={"subject_id": "ben.okafor"})

    out = await forget(
        ForgetRequest(field="metadata", filter_key="subject_id",
                      filter_value="anna.berg", also_forget_names=[NAME]),
        tenant={"tenant_id": tenant},
    )
    assert out["deleted_events"] == 1  # only Anna's own event
    mentions = {(m["event_id"], m["kind"], m["confidence"]) for m in out["residual_mentions"]}
    assert (ben_note["event_id"], "email", "auto") in mentions
    assert (ben_note["event_id"], "name", "review") in mentions


async def test_no_residual_when_no_other_event_mentions_the_subject(pg_db):
    tenant = await _tenant(pg_db)
    await write_event(tenant_id=tenant, agent="bot", event="claim",
                      data={"text": f"{NAME} ({EMAIL})"}, metadata={"subject_id": "anna.berg"})
    await write_event(tenant_id=tenant, agent="bot", event="note",
                      data={"text": "unrelated case for ben"}, metadata={"subject_id": "ben.okafor"})

    out = await forget(
        ForgetRequest(field="metadata", filter_key="subject_id", filter_value="anna.berg"),
        tenant={"tenant_id": tenant},
    )
    assert out["residual_mentions"] == []


async def test_index_is_dropped_with_the_subject(pg_db):
    tenant = await _tenant(pg_db)
    await write_event(tenant_id=tenant, agent="bot", event="claim",
                      data={"text": EMAIL}, metadata={"subject_id": "anna.berg"})
    assert await pg_db.fetchval(
        "SELECT count(*) FROM subject_pii WHERE tenant_id = $1 AND subject_id = 'anna.berg'", tenant) > 0
    await forget(
        ForgetRequest(field="metadata", filter_key="subject_id", filter_value="anna.berg"),
        tenant={"tenant_id": tenant},
    )
    assert await pg_db.fetchval(
        "SELECT count(*) FROM subject_pii WHERE tenant_id = $1 AND subject_id = 'anna.berg'", tenant) == 0
