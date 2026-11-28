"""GET /v1/agents/{id}/behavior-change against a real Postgres.

Two weeks of events: the previous week with a 2% error rate, the current week
with 20% and a new event type. The endpoint must report those as measured,
flagged checks, and give the same answer when asked twice."""

from datetime import datetime, timedelta, timezone

import httpx
import pytest

from api.deps import get_tenant
from main import app
from services.event_write import write_event

pytestmark = pytest.mark.postgres

AGENT = "bot"
END = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)


async def _events(pool, tenant, n, event, start, session_prefix, per_session=5):
    ids = []
    for i in range(n):
        e = await write_event(
            tenant_id=tenant, agent=AGENT, event=event, data={"i": i},
            session_id=f"{session_prefix}-{i // per_session}",
        )
        ids.append((e["event_id"], start + timedelta(minutes=i)))
    for event_id, ts in ids:
        await pool.execute("UPDATE events SET timestamp = $2 WHERE event_id = $1::uuid", event_id, ts)


@pytest.fixture
async def history(pg_db):
    tenant = str(await pg_db.fetchval("INSERT INTO tenants (name) VALUES ('t') RETURNING tenant_id"))
    prev_start = END - timedelta(days=14) + timedelta(hours=1)
    cur_start = END - timedelta(days=7) + timedelta(hours=1)
    await _events(pg_db, tenant, 196, "step", prev_start, "prev")
    await _events(pg_db, tenant, 4, "tool_error", prev_start + timedelta(hours=5), "prev-err")
    await _events(pg_db, tenant, 150, "step", cur_start, "cur")
    await _events(pg_db, tenant, 40, "tool_error", cur_start + timedelta(hours=5), "cur-err")
    await _events(pg_db, tenant, 10, "guardrail_redacted", cur_start + timedelta(hours=8), "cur-g")
    return tenant


async def _get(tenant, **params):
    app.dependency_overrides[get_tenant] = lambda: {"tenant_id": tenant, "user_id": None}
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
        ) as client:
            return await client.get(f"/v1/agents/{AGENT}/behavior-change", params=params)
    finally:
        app.dependency_overrides.pop(get_tenant, None)


async def test_week_against_the_week_before(history):
    params = {"window": "7d", "to": END.isoformat()}
    response = await _get(history, **params)
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["status"] == "ok"
    assert body["previous"]["events"] == 200 and body["current"]["events"] == 200
    assert body["previous"]["errors"] == 4 and body["current"]["errors"] == 40

    checks = {(c["group"], c["key"]): c for c in body["checks"]}
    err = checks[("error_rate", "error_rate")]
    assert (err["previous"]["value"], err["current"]["value"], err["change"]) == (2.0, 20.0, 18.0)
    assert err["flagged"]
    new = checks[("event_type", "guardrail_redacted")]
    assert new["kind"] == "appeared" and new["flagged"] and new["current"]["count"] == 10

    again = (await _get(history, **params)).json()
    assert again == body


async def test_ninety_days_is_accepted(history):
    body = (await _get(history, window="90d", to=END.isoformat())).json()
    # Everything falls in the current 90 days; nothing before it.
    assert body["status"] == "insufficient_data"
    assert body["current"]["events"] == 400 and body["previous"]["events"] == 0


async def test_custom_window_needs_both_bounds(history):
    response = await _get(history, window="custom", to=END.isoformat())
    assert response.status_code == 400
