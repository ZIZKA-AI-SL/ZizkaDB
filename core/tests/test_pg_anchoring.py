"""Hourly RFC 3161 anchors of chain heads, on real Postgres."""

import httpx
import pytest

from api.deps import get_tenant
from main import app
from services import anchoring
from services.event_write import write_event
from tests.local_tsa import LocalTsa, openssl_available

pytestmark = pytest.mark.postgres
needs_openssl = pytest.mark.skipif(not openssl_available(), reason="openssl CLI not installed")

AGENT = "claims-bot"


async def _tenant(pool, name="Acme Insurance") -> str:
    return str(await pool.fetchval("INSERT INTO tenants (name) VALUES ($1) RETURNING tenant_id", name))


async def _write(tenant, n, start=0):
    return [
        await write_event(tenant_id=tenant, agent=AGENT, event="decision", data={"claim": f"C-{i}"})
        for i in range(start, start + n)
    ]


async def _call(tenant, path, **params):
    app.dependency_overrides[get_tenant] = lambda: {"tenant_id": tenant, "user_id": "u1", "auth": "dashboard"}
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://t"
        ) as c:
            return await c.get(f"/v1{path}", params=params)
    finally:
        app.dependency_overrides.clear()


@needs_openssl
async def test_heads_are_stamped_once_and_the_token_verifies(pg_db, tmp_path):
    tenant = await _tenant(pg_db)
    written = await _write(tenant, 4)
    tsa = LocalTsa(tmp_path)

    result = await anchoring.anchor_once(pg_db, "http://tsa.test", stamp=tsa.stamp)
    assert result and result["leaves"] == 1
    # Nothing new: no second request to the TSA.
    assert await anchoring.anchor_once(pg_db, "http://tsa.test", stamp=tsa.stamp) is None

    r = await _call(tenant, "/compliance/anchors", agent=AGENT)
    body = r.json()
    assert r.status_code == 200 and body["tenant_id"] == tenant
    (a,) = body["anchors"]
    assert a["sequence_no"] == written[-1]["sequence_no"]
    assert a["chain_hash"] == written[-1]["chain_hash"]
    leaf = anchoring.leaf_hash(tenant, AGENT, a["sequence_no"], a["chain_hash"])
    assert anchoring.root_from_proof(leaf, a["proof"]).hex() == a["root"]

    r = await _call(tenant, f"/compliance/anchors/{a['anchor_id']}/token", agent=AGENT)
    assert r.status_code == 200 and r.headers["content-type"] == "application/timestamp-reply"
    (tmp_path / "a.tsr").write_bytes(r.content)
    assert tsa.openssl_verify(a["root"], tmp_path / "a.tsr")

    # New events: the new head is stamped on the next pass, the old anchor stays.
    await _write(tenant, 2, start=4)
    assert (await anchoring.anchor_once(pg_db, "http://tsa.test", stamp=tsa.stamp))["leaves"] == 1
    anchors = (await _call(tenant, "/compliance/anchors", agent=AGENT)).json()["anchors"]
    assert [x["sequence_no"] for x in anchors] == [written[-1]["sequence_no"] + 2, written[-1]["sequence_no"]]


async def test_without_tsa_url_nothing_is_stamped(pg_db, monkeypatch):
    monkeypatch.delenv("TSA_URL", raising=False)
    tenant = await _tenant(pg_db)
    await _write(tenant, 2)
    assert await anchoring.run_once(pg_db) is None
    body = (await _call(tenant, "/compliance/anchors", agent=AGENT)).json()
    assert body["anchoring"] == "off" and body["anchors"] == []


@needs_openssl
async def test_other_accounts_cannot_read_anchors_or_tokens(pg_db, tmp_path):
    tenant = await _tenant(pg_db)
    await _write(tenant, 2)
    await anchoring.anchor_once(pg_db, "http://tsa.test", stamp=LocalTsa(tmp_path).stamp)
    anchor_id = (await _call(tenant, "/compliance/anchors", agent=AGENT)).json()["anchors"][0]["anchor_id"]

    other = await _tenant(pg_db, "Other")
    r = await _call(other, "/compliance/anchors", agent=AGENT)
    assert r.json()["anchors"] == []
    r = await _call(other, f"/compliance/anchors/{anchor_id}/token", agent=AGENT)
    assert r.status_code == 404
