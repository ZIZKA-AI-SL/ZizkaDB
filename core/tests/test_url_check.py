"""A NUL character in the URL is a 400: Postgres text cannot hold it (it was a 500)."""

import pytest
from fastapi.testclient import TestClient

from main import app

client = TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize("url", [
    "/v1/events?agent=%00x",
    "/v1/events/export?agent=bot%00",
    "/v1/memory/diff/%00x",
    "/v1/compliance/agents/a%00b/status",
])
def test_nul_in_url_is_400(url):
    response = client.get(url, headers={"Authorization": "Bearer zizkadb_live_x"})
    assert response.status_code == 400
    assert "NUL" in response.json()["detail"]


def test_escaped_percent_is_not_a_nul():
    assert client.get("/health?q=%2500").status_code == 200
