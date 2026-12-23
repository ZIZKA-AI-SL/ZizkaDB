"""Round-trip tests for POST /v1/search.

Covers the write -> search path end to end at the router level: an event is
written (mocked), then searched back (mocked vector query + Postgres), verifying
results are non-empty, correctly scored, and correctly scoped to the
requesting tenant.
"""

from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from main import app
from api.deps import get_tenant

client = TestClient(app)

_TENANT = {"tenant_id": "11111111-1111-1111-1111-111111111111"}
_EVENT_ID = "22222222-2222-2222-2222-222222222222"


def _override_tenant():
    return _TENANT


class TestSearchRoundTrip:
    def setup_method(self):
        app.dependency_overrides[get_tenant] = _override_tenant

    def teardown_method(self):
        app.dependency_overrides.pop(get_tenant, None)

    @pytest.fixture
    def mock_row(self):
        import datetime

        return {
            "event_id": _EVENT_ID,
            "agent_id": "agent1",
            "timestamp": datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc),
            "event_type": "message",
            "data": {"text": "hello"},
            "parent_event_id": None,
            "session_id": None,
            "sequence_no": 1,
        }

    @staticmethod
    def _patch(monkeypatch, hits, rows=()):
        nearest = AsyncMock(return_value=hits)
        monkeypatch.setattr("api.search.nearest_events", nearest)
        pool = AsyncMock()
        pool.fetch.return_value = list(rows)
        monkeypatch.setattr("api.search.get_pool", lambda: pool)
        monkeypatch.setattr("api.search.generate_embedding", AsyncMock(return_value=[0.1] * 1536))
        return nearest, pool

    def test_search_returns_indexed_event(self, monkeypatch, mock_row):
        """An event that was embedded comes back in search results with its
        similarity as the score: the core write-then-search round trip."""
        self._patch(monkeypatch, [(_EVENT_ID, 0.87)], [mock_row])

        response = client.post("/v1/search", json={"query": "hello", "mode": "semantic", "include_superseded": True})

        assert response.status_code == 200
        body = response.json()
        assert len(body["results"]) == 1
        assert body["results"][0]["event_id"] == _EVENT_ID
        assert body["results"][0]["score"] == 0.87

    def test_search_empty_when_no_vector_hits(self, monkeypatch):
        """No vectors matched (e.g. nothing indexed yet) -> empty results,
        not an error, and the events are never fetched."""
        _, pool = self._patch(monkeypatch, [])

        response = client.post("/v1/search", json={"query": "hello", "mode": "semantic", "include_superseded": True})

        assert response.status_code == 200
        assert response.json()["results"] == []
        pool.fetch.assert_not_called()

    def test_search_fails_clearly_without_embeddings_configured(self, monkeypatch):
        """If embedding generation fails (e.g. no API key configured for the
        tenant), the request must fail with a clear 400 instead of silently
        returning empty results that look like 'nothing was found'."""
        monkeypatch.setattr(
            "api.search.generate_embedding",
            AsyncMock(return_value=None),
        )

        response = client.post("/v1/search", json={"query": "hello", "mode": "semantic", "include_superseded": True})

        assert response.status_code == 400
        assert "embedding" in response.json()["detail"].lower()

    def test_search_is_scoped_to_the_requesting_tenant(self, monkeypatch, mock_row):
        """The vector query and the event fetch both use the caller's tenant."""
        nearest, pool = self._patch(monkeypatch, [(_EVENT_ID, 0.5)], [mock_row])

        client.post("/v1/search", json={"query": "hello", "mode": "semantic", "include_superseded": True})

        args, kwargs = nearest.call_args
        assert args[1] == _TENANT["tenant_id"]
        assert kwargs["agent"] is None
        assert pool.fetch.call_args.args[-1] == _TENANT["tenant_id"]


class TestSearchAgentScope:
    def teardown_method(self):
        app.dependency_overrides.pop(get_tenant, None)

    def test_unassigned_api_key_requires_agent(self):
        """Unassigned keys must not search the whole tenant without an agent."""
        app.dependency_overrides[get_tenant] = lambda: {
            "tenant_id": _TENANT["tenant_id"],
            "key_id": "key-1",
        }
        response = client.post("/v1/search", json={"query": "hello", "mode": "semantic", "include_superseded": True})
        assert response.status_code == 400
        assert "agent is required" in response.json()["detail"]


class TestSearchModes:
    def setup_method(self):
        app.dependency_overrides[get_tenant] = _override_tenant

    def teardown_method(self):
        app.dependency_overrides.pop(get_tenant, None)

    def test_auto_uses_keywords_when_embeddings_are_off(self, monkeypatch):
        monkeypatch.setattr("api.search.embeddings_enabled", lambda: False)
        keyword = AsyncMock(return_value=[])
        monkeypatch.setattr("api.search.keyword_search", keyword)
        monkeypatch.setattr("api.search.get_pool", lambda: AsyncMock())

        r = client.post("/v1/search", json={"query": "refund"})

        assert r.status_code == 200
        assert r.json()["mode"] == "keyword"
        keyword.assert_awaited_once()

    def test_semantic_is_refused_when_embeddings_are_off(self, monkeypatch):
        monkeypatch.setattr("api.search.embeddings_enabled", lambda: False)
        monkeypatch.setattr("api.search.is_self_hosted_deployment", lambda: True)
        r = client.post("/v1/search", json={"query": "refund", "mode": "semantic"})
        assert r.status_code == 400
        assert "keyword" in r.json()["detail"]

    def test_auto_falls_back_to_keywords_when_embedding_fails(self, monkeypatch):
        monkeypatch.setattr("api.search.embeddings_enabled", lambda: True)
        monkeypatch.setattr("api.search.generate_embedding", AsyncMock(return_value=None))
        monkeypatch.setattr("api.search.keyword_search", AsyncMock(return_value=[]))
        monkeypatch.setattr("api.search.get_pool", lambda: AsyncMock())

        body = client.post("/v1/search", json={"query": "refund"}).json()

        assert body["mode"] == "keyword"
        assert "keyword search only" in body["warning"]
