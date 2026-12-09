"""Report against real Postgres: failed check results (event "check") show in
health even when the agent raised no runtime errors."""

from datetime import datetime, timedelta, timezone

import httpx
import pytest

from api.deps import get_tenant
from main import app
from services.event_write import write_event

pytestmark = pytest.mark.postgres

AGENT = "dd-agent"
T0 = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)


async def _log(tenant_id, event, minutes, data, parent=None):
    row = await write_event(
        tenant_id=tenant_id, agent=AGENT, event=event, data=data,
        session_id="dd-1", parent_id=parent, occurred_at=T0 + timedelta(minutes=minutes),
    )
    return row["event_id"]


async def _report(pg_db, tenant_id):
    app.dependency_overrides[get_tenant] = lambda: {"tenant_id": tenant_id, "user_id": None}
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            r = await c.get(
                f"/v1/agents/{AGENT}/report",
                params={"from": T0.isoformat(), "to": (T0 + timedelta(days=1)).isoformat()},
            )
    finally:
        app.dependency_overrides.pop(get_tenant, None)
    assert r.status_code == 200, r.text
    return r.json()


async def _tenant(pg_db):
    return str(await pg_db.fetchval("INSERT INTO tenants (name) VALUES ('t') RETURNING tenant_id"))


async def test_two_of_three_failed_checks_are_not_healthy(pg_db):
    tenant_id = await _tenant(pg_db)
    for i, passed in enumerate([True, False, False]):
        answer = await _log(tenant_id, "answer", i * 10, {"text": f"answer {i}"})
        await _log(tenant_id, "check", i * 10 + 1,
                   {"check": "cites_source", "passed": passed, "detail": "x"}, parent=answer)

    s = (await _report(pg_db, tenant_id))["summary"]

    assert s["error_count"] == 0  # failed checks are not runtime errors
    assert s["checks"] == {"total": 3, "passed": 1, "failed": 2, "failed_pct": 66.67}
    assert s["health"] == "error"


async def test_no_checks_recorded_says_quality_is_not_measured(pg_db):
    tenant_id = await _tenant(pg_db)
    await _log(tenant_id, "answer", 0, {"text": "a"})
    # A non-boolean "passed" is not a check result.
    await _log(tenant_id, "check", 1, {"check": "x", "passed": "no"})

    body = await _report(pg_db, tenant_id)

    assert body["summary"]["checks"]["total"] == 0
    assert body["summary"]["health"] == "healthy"
    positive = next(r for r in body["recommendations"] if r["severity"] == "positive")
    assert "not measured" in positive["detail"]
