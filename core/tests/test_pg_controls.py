"""One-agent controls against real Postgres: suspend switch, review records,
change register, check thresholds, and per-person export and erasure."""

import hashlib
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from api.deps import get_tenant
from main import app
from services.event_write import write_event

pytestmark = pytest.mark.postgres

AGENT = "loan-agent"
T0 = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
WINDOW = {"from": T0.isoformat(), "to": (T0 + timedelta(days=1)).isoformat()}


async def _tenant(pg_db):
    return str(await pg_db.fetchval("INSERT INTO tenants (name) VALUES ('t') RETURNING tenant_id"))


async def _log(tenant_id, event, minutes, data, parent=None, metadata=None, agent=AGENT):
    row = await write_event(
        tenant_id=tenant_id, agent=agent, event=event, data=data, parent_id=parent,
        metadata=metadata, occurred_at=T0 + timedelta(minutes=minutes),
    )
    return str(row["event_id"])


class _Client:
    def __init__(self, tenant: dict):
        self.tenant = tenant

    async def __aenter__(self):
        app.dependency_overrides[get_tenant] = lambda: dict(self.tenant)
        self.c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        return self.c

    async def __aexit__(self, *exc):
        await self.c.aclose()
        app.dependency_overrides.pop(get_tenant, None)


def _session(tenant_id):
    return {"tenant_id": tenant_id, "user_id": None}


async def test_suspend_and_resume_are_recorded_in_the_chain(pg_db):
    tenant_id = await _tenant(pg_db)
    await _log(tenant_id, "decision", 0, {"outcome": "approve"})

    async with _Client(_session(tenant_id)) as c:
        assert (await c.get(f"/v1/compliance/agents/{AGENT}/status")).json()["suspended"] is False

        r = await c.post(f"/v1/compliance/agents/{AGENT}/suspend", json={"reason": "wrong rates quoted"})
        assert r.status_code == 200, r.text
        assert r.json()["suspended"] is True
        # Suspending twice keeps the one active suspension.
        again = await c.post(f"/v1/compliance/agents/{AGENT}/suspend", json={"reason": "again"})
        assert again.json()["suspension_id"] == r.json()["suspension_id"]

        status = (await c.get(f"/v1/compliance/agents/{AGENT}/status")).json()
        assert status["suspended"] is True and status["reason"] == "wrong rates quoted"

        r = await c.post(f"/v1/compliance/agents/{AGENT}/resume", json={"reason": "rates fixed"})
        assert r.status_code == 200 and r.json()["suspended"] is False
        assert (await c.post(f"/v1/compliance/agents/{AGENT}/resume", json={"reason": "x" * 5})).status_code == 409

        history = (await c.get(f"/v1/compliance/agents/{AGENT}/suspensions")).json()["suspensions"]
        assert len(history) == 1 and history[0]["resume_reason"] == "rates fixed"

    types = [r["event_type"] for r in await pg_db.fetch(
        "SELECT event_type FROM events WHERE tenant_id = $1::uuid ORDER BY sequence_no", tenant_id)]
    assert types == ["decision", "agent_suspended", "agent_resumed"]


async def test_suspend_needs_an_existing_agent_and_a_writer(pg_db):
    tenant_id = await _tenant(pg_db)
    async with _Client(_session(tenant_id)) as c:
        r = await c.post("/v1/compliance/agents/nobody/suspend", json={"reason": "test"})
        assert r.status_code == 404
    await _log(tenant_id, "decision", 0, {})
    async with _Client({**_session(tenant_id), "key_id": "k1", "agent_id": AGENT, "scope": "read_only"}) as c:
        r = await c.post(f"/v1/compliance/agents/{AGENT}/suspend", json={"reason": "test"})
        assert r.status_code == 403
    async with _Client({**_session(tenant_id), "key_id": "k1", "agent_id": "other"}) as c:
        r = await c.get(f"/v1/compliance/agents/{AGENT}/status")
        assert r.status_code == 403


async def test_oversight_counts_reviews_per_decision(pg_db):
    tenant_id = await _tenant(pg_db)
    d1 = await _log(tenant_id, "decision", 0, {"outcome": "approve"})
    d2 = await _log(tenant_id, "decision", 1, {"outcome": "decline"})
    await _log(tenant_id, "decision", 2, {"outcome": "approve"})
    await _log(tenant_id, "review", 5, {"decision": "approved", "reviewer": "anna"}, parent=d1)
    await _log(tenant_id, "review", 6, {"decision": "overridden", "reviewer": "ben", "reason": "income misread"},
               parent=d2)

    async with _Client(_session(tenant_id)) as c:
        r = await c.get(f"/v1/compliance/agents/{AGENT}/oversight", params=WINDOW)
    assert r.status_code == 200, r.text
    o = r.json()
    assert o["decisions"] == 3 and o["reviewed"] == 2 and o["overridden"] == 1
    assert o["distinct_reviewers"] == 2 and o["approval_pct"] == 50.0
    assert len(o["pending"]) == 1
    assert o["median_seconds_to_review"] == 300.0

    async with _Client(_session(tenant_id)) as c:
        r = await c.get(f"/v1/compliance/agents/{AGENT}/oversight",
                        params={**WINDOW, "decision_events": "review"})
    assert r.json()["decisions"] == 2


async def test_change_register_keeps_versions_unique_and_flags_unregistered(pg_db):
    tenant_id = await _tenant(pg_db)
    await _log(tenant_id, "decision", 0, {}, metadata={"agent_version": "1.0"})
    await _log(tenant_id, "decision", 1, {}, metadata={"agent_version": "1.1"})

    async with _Client(_session(tenant_id)) as c:
        body = {"version": "1.1", "summary": "Switched to a newer model", "model": "model-b",
                "prompt_sha256": "a" * 64, "approved_by": "head of credit"}
        r = await c.post(f"/v1/compliance/agents/{AGENT}/changes", json=body)
        assert r.status_code == 201, r.text
        assert r.json()["event_id"]
        assert (await c.post(f"/v1/compliance/agents/{AGENT}/changes", json=body)).status_code == 400
        bad = await c.post(f"/v1/compliance/agents/{AGENT}/changes",
                           json={**body, "version": "1.2", "prompt_sha256": "nothex"})
        assert bad.status_code == 400
        out = (await c.get(f"/v1/compliance/agents/{AGENT}/changes")).json()

    assert [c["version"] for c in out["changes"]] == ["1.1"]
    logged = {v["version"]: v["registered"] for v in out["versions_logged"]}
    assert logged == {"1.0": False, "1.1": True}


async def test_threshold_below_makes_the_report_an_error(pg_db):
    tenant_id = await _tenant(pg_db)
    answer = await _log(tenant_id, "answer", 0, {"text": "a"})
    # 9 of 10 pass: 90%, under the declared 95%, and few enough failures
    # (10%) that without the threshold the report would only say "attention".
    for i in range(10):
        await _log(tenant_id, "check", i + 1, {"check": "cites_source", "passed": i != 0}, parent=answer)

    async with _Client(_session(tenant_id)) as c:
        r = await c.put(f"/v1/compliance/agents/{AGENT}/thresholds/cites_source",
                        json={"min_pass_pct": 95, "min_samples": 5})
        assert r.status_code == 200, r.text
        acc = (await c.get(f"/v1/compliance/agents/{AGENT}/accuracy", params=WINDOW)).json()
        report = (await c.get(f"/v1/agents/{AGENT}/report", params=WINDOW)).json()

    assert acc["below_threshold"] == ["cites_source"]
    assert report["controls"]["thresholds"][0]["status"] == "below"
    assert report["summary"]["health"] == "error"
    assert any(r["severity"] == "critical" and "declared threshold" in r["title"]
               for r in report["recommendations"])


async def test_report_shows_suspension_reviews_and_changes(pg_db):
    tenant_id = await _tenant(pg_db)
    d1 = await _log(tenant_id, "decision", 0, {}, metadata={"agent_version": "2.0"})
    await _log(tenant_id, "decision", 1, {}, metadata={"agent_version": "2.0"})
    await _log(tenant_id, "review", 2, {"decision": "approved", "reviewer": "anna"}, parent=d1)
    await pg_db.execute(
        "INSERT INTO agent_changes (tenant_id, agent_id, version, summary, approved_by, created_at) "
        "VALUES ($1::uuid, $2, '2.0', 'New prompt', 'cro', $3)", tenant_id, AGENT, T0 + timedelta(minutes=3))

    async with _Client(_session(tenant_id)) as c:
        await c.post(f"/v1/compliance/agents/{AGENT}/suspend", json={"reason": "under review"})
        report = (await c.get(f"/v1/agents/{AGENT}/report", params=WINDOW)).json()

    controls = report["controls"]
    assert controls["suspension"]["suspended"] is True
    assert controls["oversight"]["decisions"] == 2 and controls["oversight"]["reviewed"] == 1
    assert [c["version"] for c in controls["changes"]] == ["2.0"]
    assert controls["unregistered_versions"] == []
    assert report["summary"]["health"] == "attention"
    titles = [r["title"] for r in report["recommendations"]]
    assert "The agent is suspended" in titles
    assert "1 of 2 decisions have no recorded human review" in titles
    assert "Version 2.0 registered, approved by cro" in titles


async def test_export_and_erase_one_person(pg_db):
    tenant_id = await _tenant(pg_db)
    await _log(tenant_id, "decision", 0, {"outcome": "decline"}, metadata={"subject_id": "cust-42"})
    await _log(tenant_id, "decision", 1, {"outcome": "approve"}, metadata={"subject_id": "cust-7"})
    await _log(tenant_id, "decision", 2, {"note": "cust-42 in data, not metadata"})
    await _log(tenant_id, "decision", 3, {}, metadata={"subject_id": "cust-42"}, agent="support-bot")  # the demo agent, outside the one-agent cap

    key = {**_session(tenant_id), "key_id": "k1", "agent_id": AGENT}
    async with _Client(key) as c:
        r = await c.get("/v1/compliance/subjects/cust-42/export")
        assert r.status_code == 200, r.text
        export = r.json()
        # The agent's key sees its own agent only.
        assert [e["agent"] for e in export["events"]] == [AGENT]
        assert export["events"][0]["checksum"] and export["events"][0]["chain_hash"]

        r = await c.request("DELETE", "/v1/memory/forget",
                            json={"filter_key": "subject_id", "filter_value": "cust-42", "field": "metadata"})
        assert r.status_code == 200, r.text
        assert r.json()["deleted_events"] == 1
        assert (await c.get("/v1/compliance/subjects/cust-42/export")).json()["events"] == []
        assert (await c.get("/v1/events/chain", params={"agent": AGENT})).json()["intact"] is True

    async with _Client({**_session(tenant_id), "key_id": "k2"}) as c:
        assert (await c.get("/v1/compliance/subjects/cust-42/export")).status_code == 400

    left = await pg_db.fetchval(
        "SELECT COUNT(*) FROM events WHERE tenant_id = $1::uuid AND event_type <> 'data_exported'", tenant_id
    )
    assert left == 3  # cust-7, the data mention and the other agent's event remain
    # The first export is recorded in the agent's chain, naming the person only
    # by hash; the second exported nothing, so it left no record.
    [record] = await pg_db.fetch(
        "SELECT agent_id, data FROM events WHERE tenant_id = $1::uuid AND event_type = 'data_exported'", tenant_id
    )
    data = json.loads(record["data"]) if isinstance(record["data"], str) else record["data"]
    assert record["agent_id"] == AGENT and "cust-42" not in json.dumps(data)
    assert data["export"] == "subject" and data["events"] == 1
    assert data["subject_sha256"] == hashlib.sha256(b"cust-42").hexdigest()
