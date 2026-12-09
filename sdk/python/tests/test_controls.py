"""SDK controls: review records, suspend switch, change register, thresholds,
per-person export and erase, and redaction before an event is sent."""

import asyncio
import hashlib
import json

import httpx
import pytest

from zizkadb.client import ZizkaDB
from zizkadb.exceptions import AgentSuspendedError

LOGGED = {"event_id": "00000000-0000-0000-0000-000000000009", "timestamp": "2026-12-01T00:00:00Z",
          "sequence_no": 9, "checksum": "c"}


def _client(monkeypatch, handler, **kwargs):
    monkeypatch.setattr("zizkadb.client._telemetry_ping", lambda mode, sdk="python": None)
    monkeypatch.setenv("ZIZKADB_TELEMETRY", "false")
    monkeypatch.delenv("ZIZKADB_REDACT", raising=False)
    monkeypatch.delenv("ZIZKADB_REDACT_KEYS", raising=False)
    db = ZizkaDB(api_key="zizkadb_live_test", host="https://example.test", **kwargs)
    db._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url=db._base_url,
                                   headers=db._headers())
    return db


def _recorder(response):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = request.read().decode()
        calls.append({"method": request.method, "path": request.url.raw_path.decode().split("?")[0],
                      "params": dict(request.url.params), "body": json.loads(body) if body else None})
        return httpx.Response(200, json=response)

    return calls, handler


def _run(db, coro):
    try:
        return asyncio.run(coro)
    finally:
        asyncio.run(db._client.aclose())


def test_log_review_is_a_child_of_the_decision(monkeypatch):
    calls, handler = _recorder(LOGGED)
    db = _client(monkeypatch, handler)
    _run(db, db.log_review("loan-agent", "d-1", "overridden", "anna@bank.eu", reason="income misread"))
    body = calls[0]["body"]
    assert calls[0]["path"] == "/v1/events"
    assert body["event"] == "review" and body["parent_id"] == "d-1"
    assert body["data"] == {"decision": "overridden", "reviewer": "anna@bank.eu", "reason": "income misread"}


def test_log_review_rejects_unknown_decisions_and_missing_reviewer(monkeypatch):
    db = _client(monkeypatch, _recorder(LOGGED)[1])
    with pytest.raises(ValueError):
        _run(db, db.log_review("a", "d", "maybe", "anna"))
    db = _client(monkeypatch, _recorder(LOGGED)[1])
    with pytest.raises(ValueError):
        _run(db, db.log_review("a", "d", "approved", " "))


def test_guard_raises_while_suspended(monkeypatch):
    status = {"agent": "loan-agent", "suspended": True, "reason": "wrong rates",
              "suspended_by": "anna", "suspended_at": "2026-12-01T09:00:00+00:00"}
    calls, handler = _recorder(status)
    db = _client(monkeypatch, handler)
    with pytest.raises(AgentSuspendedError) as e:
        _run(db, db.guard("loan-agent"))
    assert e.value.status["reason"] == "wrong rates"
    assert calls[0]["path"] == "/v1/compliance/agents/loan-agent/status"


def test_guard_passes_and_is_suspended_is_false_when_running(monkeypatch):
    db = _client(monkeypatch, _recorder({"agent": "a", "suspended": False})[1])
    assert _run(db, db.guard("a")) is None
    db = _client(monkeypatch, _recorder({"agent": "a", "suspended": False})[1])
    assert _run(db, db.is_suspended("a")) is False


def test_suspend_and_resume_post_a_reason(monkeypatch):
    calls, handler = _recorder({"suspended": True})
    db = _client(monkeypatch, handler)

    async def both():
        await db.suspend("loan-agent", "investigating")
        await db.resume("loan-agent", "fixed")

    _run(db, both())
    assert [(c["method"], c["path"], c["body"]) for c in calls] == [
        ("POST", "/v1/compliance/agents/loan-agent/suspend", {"reason": "investigating"}),
        ("POST", "/v1/compliance/agents/loan-agent/resume", {"reason": "fixed"}),
    ]


def test_log_change_hashes_the_prompt_and_never_sends_it(monkeypatch):
    calls, handler = _recorder({"change_id": "c"})
    db = _client(monkeypatch, handler)
    _run(db, db.log_change("loan-agent", "2.4", "New model", model="model-b", prompt="You are a credit agent",
                           tools=["score"], approved_by="cro"))
    body = calls[0]["body"]
    assert calls[0]["path"] == "/v1/compliance/agents/loan-agent/changes"
    assert body["prompt_sha256"] == hashlib.sha256(b"You are a credit agent").hexdigest()
    assert "You are a credit agent" not in json.dumps(body)
    assert body["tools"] == ["score"] and body["approved_by"] == "cro"


def test_set_threshold_and_accuracy(monkeypatch):
    calls, handler = _recorder({})
    db = _client(monkeypatch, handler)

    async def both():
        await db.set_threshold("loan-agent", "cites source", 95, min_samples=50)
        await db.accuracy("loan-agent", group_by="segment")

    _run(db, both())
    assert calls[0]["method"] == "PUT"
    assert calls[0]["path"] == "/v1/compliance/agents/loan-agent/thresholds/cites%20source"
    assert calls[0]["body"] == {"min_pass_pct": 95, "min_samples": 50, "note": None}
    assert calls[1]["params"] == {"group_by": "segment"}


def test_oversight_passes_decision_events(monkeypatch):
    calls, handler = _recorder({})
    db = _client(monkeypatch, handler)
    _run(db, db.oversight("loan-agent", decision_events=["decision", "offer"]))
    assert calls[0]["path"] == "/v1/compliance/agents/loan-agent/oversight"


def test_export_and_erase_subject(monkeypatch):
    calls, handler = _recorder({"deleted_events": 2})
    db = _client(monkeypatch, handler)

    async def both():
        await db.export_subject("cust/42")
        await db.erase_subject("cust/42")

    _run(db, both())
    assert calls[0]["path"] == "/v1/compliance/subjects/cust%2F42/export"
    assert calls[1]["method"] == "DELETE" and calls[1]["path"] == "/v1/memory/forget"
    assert calls[1]["body"] == {"filter_key": "subject_id", "filter_value": "cust/42", "field": "metadata"}


def test_redaction_masks_before_sending(monkeypatch):
    calls, handler = _recorder(LOGGED)
    db = _client(monkeypatch, handler, redact=["email", "iban", "card"], redact_keys=["customer_name"])
    _run(db, db.log("loan-agent", "decision", {
        "note": "write to jan@example.com about DE89 3704 0044 0532 0130 00",
        "customer_name": "Jan Novak",
        "nested": [{"password": "hunter2"}],
        "order": "4111 1111 1111 1112",   # fails the Luhn check: not a card
    }, metadata={"subject_id": "jan@example.com", "channel": "mail to jan@example.com"}))
    body = calls[0]["body"]
    sent = json.dumps(body["data"])
    assert "jan@example.com" not in sent and "DE89" not in sent and "Jan Novak" not in sent
    assert "hunter2" not in sent
    assert body["data"]["order"] == "4111 1111 1111 1112"
    assert body["data"]["customer_name"] == "[REDACTED]"
    # subject_id is the customer's own identifier and is kept; other metadata is masked.
    assert body["metadata"]["subject_id"] == "jan@example.com"
    assert body["metadata"]["channel"] == "mail to [REDACTED:email]"
    assert body["metadata"]["sdk_redacted"] == 5


def test_redaction_from_environment_and_batch(monkeypatch):
    calls, handler = _recorder({"written": 1, "failed": 0, "results": []})
    monkeypatch.setattr("zizkadb.client._telemetry_ping", lambda mode, sdk="python": None)
    monkeypatch.setenv("ZIZKADB_REDACT", "email")
    db = ZizkaDB(api_key="zizkadb_live_test", host="https://example.test")
    db._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url=db._base_url)
    _run(db, db.log_batch([{"agent": "a", "event": "e", "data": {"to": "x@y.eu"}}]))
    assert calls[0]["body"]["events"][0]["data"] == {"to": "[REDACTED:email]"}


def test_no_redaction_by_default(monkeypatch):
    calls, handler = _recorder(LOGGED)
    db = _client(monkeypatch, handler)
    _run(db, db.log("a", "e", {"to": "x@y.eu", "password": "p"}))
    assert calls[0]["body"]["data"] == {"to": "x@y.eu", "password": "p"}
    assert "sdk_redacted" not in (calls[0]["body"]["metadata"] or {})


def test_unknown_redact_pattern_is_an_error(monkeypatch):
    monkeypatch.setattr("zizkadb.client._telemetry_ping", lambda mode, sdk="python": None)
    with pytest.raises(ValueError):
        ZizkaDB(api_key="k", host="https://example.test", redact=["passport"])
