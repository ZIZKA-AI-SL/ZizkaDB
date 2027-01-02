"""Mock-based round trip for 'ghost records': an event written through
POST /v1/events is found by POST /v1/search, and DELETE /v1/memory/forget
removes its row and with it its embedding, so nothing is left to search.

Postgres is an in-memory store (embeddings are a column of the event row, as
in events.embedding) and OpenAI is a fixed embedding. The vector query reads
the same store, so a forgotten event cannot come back from search. The forget
path's locks are covered call by call in test_forget_and_health.py.
"""

import datetime
import json
import uuid
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from main import app
from api.deps import get_tenant

client = TestClient(app)

_TENANT_ID = "00000000-0000-0000-0000-000000000001"
_USER_ID = "00000000-0000-0000-0000-000000000002"
_FIXED_EMBEDDING = [0.1] * 1536
_AUTH = {"Authorization": "Bearer zizkadb_dev_local"}


class _InMemoryStore:
    """Events as simulated Postgres rows, keyed by event id."""

    def __init__(self):
        self.postgres: dict[str, dict] = {}

    def embedded(self) -> set[str]:
        return {eid for eid, r in self.postgres.items() if r["embedding"] is not None}


def _make_row(event_id, tenant_id, agent_id, event_type, data):
    return {
        "event_id": uuid.UUID(event_id),
        "tenant_id": uuid.UUID(tenant_id),
        "agent_id": agent_id,
        "event_type": event_type,
        "data": data,
        "parent_event_id": None,
        "session_id": None,
        "sequence_no": 1,
        "timestamp": datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc),
        "embedding": None,
    }


def _data_matches(row, key, value):
    """Simulate PostgreSQL JSONB query: data->$key = to_jsonb($value::text)."""
    data = row.get("data", "{}")
    if isinstance(data, str):
        data = json.loads(data)
    return str(data.get(key)) == value


@pytest.fixture(autouse=True)
def _bypass_auth():
    """A dashboard-style tenant: tenant-wide, no API key binding."""
    app.dependency_overrides[get_tenant] = lambda: {
        "tenant_id": _TENANT_ID,
        "user_id": _USER_ID,
    }
    yield
    app.dependency_overrides.pop(get_tenant, None)


@pytest.fixture()
def store():
    return _InMemoryStore()


def _patch_all(monkeypatch, store):
    """Wire the fakes into the write, search and forget paths.

    """
    embed = AsyncMock(return_value=_FIXED_EMBEDDING)
    monkeypatch.setattr("api.search.generate_embedding", embed)
    monkeypatch.setattr("services.event_write.generate_embedding", embed)
    monkeypatch.setattr("services.event_write.event_to_text", lambda event, data: "test")

    async def fetchrow(query, *args):
        q = " ".join(query.split())
        if "INSERT INTO agents" in q:
            return {"chain_head_seq": None, "chain_head_hash": None}
        if "INSERT INTO events" in q:
            event_id = str(uuid.uuid4())
            row = _make_row(event_id, args[0], args[1], args[2], args[3])
            store.postgres[event_id] = row
            return row
        if "nextval" in q:
            # write_event precomputes the canonical row for its checksum.
            return {
                "sequence_no": 1,
                "timestamp": datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc),
                "data": args[0],
                "metadata": args[1],
                "parent_event_id": args[2],
            }
        return None

    async def fetch(query, *args):
        q = " ".join(query.split())
        if "DELETE FROM events" in q:
            # delete_and_tombstone(): one statement that deletes the rows and
            # reports how many it removed (no chained rows, so no receipts).
            ids = {str(e) for e in args[1]}
            gone = [eid for eid in store.postgres if eid in ids]
            for eid in gone:
                del store.postgres[eid]
            return [{"deleted": len(gone), "agent_id": None}]
        if "SELECT event_id FROM events" in q and "data->" in q:
            # forget's match: tenant, data->key = value, optional scoped agent.
            tenant, key, value, agent = args
            return [
                {"event_id": r["event_id"]}
                for r in store.postgres.values()
                if str(r["tenant_id"]) == str(tenant)
                and _data_matches(r, key, str(value))
                and (agent is None or r["agent_id"] == agent)
            ]
        if "SELECT event_id, agent_id" in q:
            # search hydrates its hits from Postgres.
            wanted = {str(e) for e in args[0]}
            return [r for r in store.postgres.values() if str(r["event_id"]) in wanted]
        return []

    async def execute(query, *args):
        q = " ".join(query.split())
        if "SET embedding" in q:
            row = store.postgres.get(str(args[1]))
            if row is not None:
                row["embedding"] = args[0]
        # Advisory locks and agent row locks: nothing to simulate.
        return "OK"

    class _Tx:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    class _Conn:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        def transaction(self):
            return _Tx()

        async def execute(self, q, *a):
            return await execute(q, *a)

        async def fetchrow(self, q, *a):
            return await fetchrow(q, *a)

        async def fetch(self, q, *a):
            return await fetch(q, *a)

        async def fetchval(self, q, *a):
            # Keyword search asks the planner for row estimates first.
            return '[{"Plan": {"Plan Rows": 1}}]' if q.startswith("EXPLAIN") else None

    pool = AsyncMock()
    pool.fetchrow = AsyncMock(side_effect=fetchrow)
    pool.fetch = AsyncMock(side_effect=fetch)
    pool.execute = AsyncMock(side_effect=execute)
    pool.acquire = _Conn

    for target in ("services.event_write", "api.search", "api.memory"):
        monkeypatch.setattr(f"{target}.get_pool", lambda: pool)

    async def nearest(_pool, tenant_id, embedding, *, agent, limit):
        hits = [
            (str(r["event_id"]), 0.99)
            for r in store.postgres.values()
            if r["embedding"] is not None
            and str(r["tenant_id"]) == str(tenant_id)
            and (agent is None or r["agent_id"] == agent)
        ]
        return hits[:limit]

    monkeypatch.setattr("api.search.nearest_events", nearest)

    # Embeddings on, indexed synchronously, so the write lands in the fake
    # index before the request returns.
    monkeypatch.setenv("EMBED_SYNC", "true")
    for target in ("services.event_write", "api.search", "api.memory"):
        monkeypatch.setattr(f"{target}.embeddings_enabled", lambda: True)


def _create_event(agent, event, data):
    resp = client.post(
        "/v1/events", headers=_AUTH, json={"agent": agent, "event": event, "data": data}
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["event_id"]


def _search(query, agent=None):
    body = {"query": query, "limit": 10}
    if agent:
        body["agent"] = agent
    resp = client.post("/v1/search", headers=_AUTH, json=body)
    assert resp.status_code == 200, resp.text
    return [r["event_id"] for r in resp.json()["results"]]


def _forget(key, value):
    return client.request(
        "DELETE", "/v1/memory/forget", headers=_AUTH,
        json={"filter_key": key, "filter_value": value},
    )


def test_forget_removes_row_and_its_embedding(monkeypatch, store):
    _patch_all(monkeypatch, store)
    event_id = _create_event("ghost-test-agent", "tool_call", {"tool": "search", "query": "weather"})
    keep_id = _create_event("ghost-test-agent", "tool_call", {"tool": "browse", "query": "weather"})

    # The write stored both embeddings in their rows, and search finds them.
    assert store.embedded() == {event_id, keep_id}
    assert set(_search("weather", agent="ghost-test-agent")) == {event_id, keep_id}

    resp = _forget("tool", "search")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["vector_cleanup"] is True
    assert body["deleted_events"] == 1

    # No ghost: the row is gone and its embedding with it; the other stays.
    assert event_id not in store.postgres
    assert store.embedded() == {keep_id}
    assert _search("weather") == [keep_id]


def test_forget_with_embeddings_off_still_removes_everything(monkeypatch, store):
    """Embeddings off: nothing else to clean, the response says so."""
    _patch_all(monkeypatch, store)
    event_id = _create_event("agent-off", "message", {"user_id": "user_off", "text": "hi"})
    monkeypatch.setattr("api.memory.embeddings_enabled", lambda: False)

    resp = _forget("user_id", "user_off")

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["vector_cleanup"] is True
    assert body["deleted_events"] == 1
    assert event_id not in store.postgres
