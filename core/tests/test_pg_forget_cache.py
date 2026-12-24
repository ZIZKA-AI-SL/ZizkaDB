"""Erasures also clear the account's cached vectors, on real Postgres."""

import pytest

from api.memory import ForgetRequest, forget
from services.embeddings import _cache_key_for
from services.event_write import write_event
from tests.test_embeddings import _FakeRedis

pytestmark = pytest.mark.postgres


async def test_forget_clears_the_accounts_embedding_cache(pg_db, monkeypatch):
    tenant = str(await pg_db.fetchval("INSERT INTO tenants (name) VALUES ('acme') RETURNING tenant_id"))
    other = str(await pg_db.fetchval("INSERT INTO tenants (name) VALUES ('other') RETURNING tenant_id"))
    await write_event(tenant_id=tenant, agent="bot", event="step", data={"user": "anna"})
    redis = _FakeRedis([
        _cache_key_for(tenant, "openai", "m", "user:anna"),
        _cache_key_for(tenant, "openai", "m", "what did anna ask"),
        _cache_key_for(other, "openai", "m", "user:anna"),
    ])
    monkeypatch.setattr("services.embeddings.get_redis", lambda: redis)

    out = await forget(ForgetRequest(filter_key="user", filter_value="anna"),
                       tenant={"tenant_id": tenant, "agent_id": "bot"})

    assert out["deleted_events"] == 1 and out["cache_cleared"] is True
    assert list(redis.keys) == [_cache_key_for(other, "openai", "m", "user:anna")]


async def test_forget_says_so_when_the_cache_could_not_be_cleared(pg_db, monkeypatch):
    tenant = str(await pg_db.fetchval("INSERT INTO tenants (name) VALUES ('acme') RETURNING tenant_id"))
    await write_event(tenant_id=tenant, agent="bot", event="step", data={"user": "ben"})

    def down():
        raise RuntimeError("Redis not initialized")

    monkeypatch.setattr("services.embeddings.get_redis", down)
    out = await forget(ForgetRequest(filter_key="user", filter_value="ben"),
                       tenant={"tenant_id": tenant, "agent_id": "bot"})
    assert out["deleted_events"] == 1 and out["cache_cleared"] is False
