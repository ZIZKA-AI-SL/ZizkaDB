"""What someone without an account can reach, on ZizkaDB Cloud and self-hosted."""

from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from api import auth as auth_api
from main import app
from services import auth as auth_service
from services.rate_limiter import InMemoryStorage

client = TestClient(app, raise_server_exceptions=False)

WEBSITE_ROUTES = [
    ("GET", "/v1/community/posts"),
    ("POST", "/v1/community/posts"),
    ("POST", "/v1/community/upload"),
    ("POST", "/v1/community/posts/00000000-0000-0000-0000-000000000001/replies"),
    ("GET", "/v1/community/media/" + "0" * 32 + ".png"),
    ("POST", "/v1/demo-requests"),
    ("POST", "/v1/marketing-subscriptions"),
]


@pytest.fixture
def selfhost_production(monkeypatch):
    monkeypatch.setenv("DEPLOYMENT_MODE", "self_hosted")
    monkeypatch.setenv("ENV", "production")


@pytest.fixture(autouse=True)
def fresh_limits(monkeypatch):
    for name in ("otp_limiter", "otp_ip_limiter", "verify_otp_limiter"):
        if hasattr(auth_api, name):
            monkeypatch.setattr(getattr(auth_api, name), "storage", InMemoryStorage())


@pytest.mark.parametrize("method,path", WEBSITE_ROUTES)
def test_website_forms_do_not_exist_on_self_hosted(selfhost_production, method, path):
    r = client.request(method, path)
    assert (r.status_code, r.json()) == (404, {"detail": "Not found"})


def test_website_forms_exist_on_managed():
    # 422: the route runs and asks for its fields.
    for path in ("/v1/community/posts", "/v1/demo-requests", "/v1/marketing-subscriptions"):
        assert client.post(path, json={}).status_code == 422


@patch("api.auth.verify_otp", new_callable=AsyncMock)
@patch("api.auth.request_otp", new_callable=AsyncMock)
@patch("api.auth.email_exists", new_callable=AsyncMock, return_value=False)
def test_strangers_cannot_sign_up_on_self_hosted(_exists, send, verify, selfhost_production):
    body = {"email": "x@example.com", "intent": "signup"}
    assert client.post("/v1/auth/request-otp", json=body).status_code == 403
    assert client.post("/v1/auth/verify-otp", json={**body, "otp": "1", "gdpr_consent": True}).status_code == 403
    send.assert_not_called()
    verify.assert_not_called()


@patch("api.auth.request_otp", new_callable=AsyncMock)
@patch("api.auth.email_exists", new_callable=AsyncMock, return_value=False)
def test_one_client_cannot_mail_codes_to_many_people(_exists, send):
    codes = [
        client.post("/v1/auth/request-otp", json={"email": f"p{i}@example.com", "intent": "signup"}).status_code
        for i in range(40)
    ]
    assert codes == [200] * 30 + [429] * 10
    assert send.await_count == 30


@pytest.mark.parametrize("stale,writes", [(True, 1), (False, 0)])
async def test_last_used_is_not_written_on_every_request(monkeypatch, stale, writes):
    pool = AsyncMock()
    pool.fetchrow.return_value = {
        "tenant_id": "t", "key_id": "k", "agent_id": "bot", "revoked": False, "expired": False,
        "scope": "read_write", "key_prefix": "zizkadb_live_abc", "stale": stale,
    }
    monkeypatch.setattr(auth_service, "get_pool", lambda: pool)
    assert (await auth_service.verify_api_key("zizkadb_live_abc"))["agent_id"] == "bot"
    assert pool.execute.await_count == writes
