"""Network failures become ZizkaDBError, and one client works from any event loop."""

from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

from zizkadb import ZizkaDB
from zizkadb.exceptions import ZizkaDBError

HOST = "http://localhost:8000"


def _failing_client(exc: httpx.TransportError) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        raise exc

    return httpx.AsyncClient(base_url=HOST, transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exc, text",
    [
        (httpx.ConnectError("refused"), "Could not connect to ZizkaDB"),
        (httpx.ReadError(""), "ReadError"),
        (httpx.RemoteProtocolError("Server disconnected"), "Server disconnected"),
        (httpx.ReadTimeout(""), "timed out"),
        (httpx.ConnectTimeout(""), "timed out"),
    ],
)
async def test_transport_errors_are_zizkadb_errors(exc, text):
    db = ZizkaDB(host=HOST)
    db._client = _failing_client(exc)

    with pytest.raises(ZizkaDBError, match=text) as caught:
        await db.log("bot", "x", {})
    assert HOST in str(caught.value)
    assert caught.value.__cause__ is exc

    with pytest.raises(ZizkaDBError, match=text):
        [line async for line in db.export_events("bot")]


@pytest.fixture
def server():
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"  # keep-alive: connections are pooled

        def do_GET(self):
            body = json.dumps({"agent": "bot", "suspended": False}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()


@pytest.mark.asyncio
async def test_one_client_works_from_several_event_loops(server):
    """LangChain and CrewAI run some callbacks in another thread's event loop."""
    async with ZizkaDB(host=server) as db:
        shared = db._client
        assert await db.is_suspended("bot") is False
        for _ in range(3):
            assert await asyncio.to_thread(lambda: asyncio.run(db.is_suspended("bot"))) is False
            assert await db.is_suspended("bot") is False
        assert await db._get_client() is shared  # still pooled on its own loop
        assert not shared.is_closed
