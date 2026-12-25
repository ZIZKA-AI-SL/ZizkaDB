import asyncio
import httpx
import pytest

from zizkadb.client import ZizkaDB
from zizkadb.session_scope import SessionScope


def _prevent_telemetry(monkeypatch):
    monkeypatch.setattr("zizkadb.client._telemetry_ping", lambda mode, sdk="python": None)
    monkeypatch.setenv("ZIZKADB_TELEMETRY", "false")


def _client(monkeypatch, handler):
    _prevent_telemetry(monkeypatch)
    db = ZizkaDB(api_key="zizkadb_live_test", host="https://example.test")
    db._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url=db._base_url,
        headers=db._headers(),
    )
    return db


@pytest.mark.parametrize(
    ("method_name", "call", "expected_path"),
    [
        (
            "token_usage",
            lambda db: db.token_usage("a1", "2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z"),
            "/v1/agents/a1/token-usage",
        ),
        (
            "token_optimization",
            lambda db: db.token_optimization("a1"),
            "/v1/agents/a1/token-optimization",
        ),
        (
            "suggestions",
            lambda db: db.suggestions("a1"),
            "/v1/agents/a1/suggestions",
        ),
        (
            "report",
            lambda db: db.report("a1", "2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z"),
            "/v1/agents/a1/report",
        ),
        (
            "behavior_change",
            lambda db: db.behavior_change("a1"),
            "/v1/agents/a1/behavior-change",
        ),
    ],
)
def test_analytics_methods_hit_expected_paths(monkeypatch, method_name, call, expected_path):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        return httpx.Response(200, json={"ok": True})

    db = _client(monkeypatch, handler)
    try:
        result = asyncio.run(call(db))
    finally:
        asyncio.run(db._client.aclose())

    assert seen["path"] == expected_path
    assert result == {"ok": True}


def test_behavior_change_sends_window_and_bounds(monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["params"] = dict(request.url.params)
        return httpx.Response(200, json={"status": "ok", "checks": []})

    db = _client(monkeypatch, handler)
    try:
        asyncio.run(db.behavior_change("a1", "custom", "2026-11-01T00:00:00Z", "2026-11-08T00:00:00Z"))
        assert seen["params"] == {"window": "custom", "from": "2026-11-01T00:00:00Z", "to": "2026-11-08T00:00:00Z"}
        asyncio.run(db.behavior_change("a1", "90d", to_ts="2026-11-08T00:00:00Z"))
        assert seen["params"] == {"window": "90d", "to": "2026-11-08T00:00:00Z"}
    finally:
        asyncio.run(db._client.aclose())


SPECIAL = "a/b?c#d 50%off"
ENCODED = "a%2Fb%3Fc%23d%2050%25off"


def _raw_path(monkeypatch, call, body):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.raw_path.split(b"?")[0].decode()
        return httpx.Response(200, json=body)

    db = _client(monkeypatch, handler)
    try:
        asyncio.run(call(db))
    finally:
        asyncio.run(db._client.aclose())
    return seen["path"]


@pytest.mark.parametrize(
    ("call", "suffix"),
    [
        (lambda db: db.baseline(SPECIAL), "baseline"),
        (lambda db: db.token_usage(SPECIAL, "2026-01-01", "2026-01-02"), "token-usage"),
        (lambda db: db.token_optimization(SPECIAL), "token-optimization"),
        (lambda db: db.suggestions(SPECIAL), "suggestions"),
        (lambda db: db.report(SPECIAL, "2026-01-01", "2026-01-02"), "report"),
        (lambda db: db.behavior_change(SPECIAL), "behavior-change"),
    ],
)
def test_agent_name_is_encoded_once_in_path(monkeypatch, call, suffix):
    assert _raw_path(monkeypatch, call, {}) == f"/v1/agents/{ENCODED}/{suffix}"


@pytest.mark.parametrize(
    ("call", "body", "expected_path"),
    [
        (
            lambda db: SessionScope(db, SPECIAL).why(SPECIAL),
            {"event_id": "e1", "chain_length": 0, "chain": []},
            f"/v1/sessions/{ENCODED}/why/{ENCODED}",
        ),
        (
            lambda db: SessionScope(db, SPECIAL).events(),
            {"events": []},
            f"/v1/sessions/{ENCODED}/events",
        ),
    ],
)
def test_session_ids_are_encoded_once_in_path(monkeypatch, call, body, expected_path):
    assert _raw_path(monkeypatch, call, body) == expected_path


@pytest.mark.parametrize("event_id", [None, ""])
@pytest.mark.parametrize(
    "call",
    [
        lambda db, event_id: db.why(event_id),
        lambda db, event_id: SessionScope(db, "s1").why(event_id),
    ],
    ids=["client", "session"],
)
def test_why_without_event_id_sends_no_request(monkeypatch, call, event_id):
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(404, json={})

    db = _client(monkeypatch, handler)
    try:
        with pytest.raises(ValueError, match="event_id"):
            asyncio.run(call(db, event_id))
    finally:
        asyncio.run(db._client.aclose())

    assert requests == []
