"""Tests for ZizkaDB.impact(), ImpactNode, and ImpactTree."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import httpx
import pytest

from zizkadb import ImpactNode, ImpactTree, ZizkaDB
from zizkadb.exceptions import AgentScopeError, NotFoundError
from zizkadb.models import Event


def _prevent_telemetry(monkeypatch):
    """Stop telemetry from firing before/inside ZizkaDB.__init__."""
    monkeypatch.setattr("zizkadb.client._telemetry_ping", lambda mode, sdk="python": None)
    monkeypatch.setenv("ZIZKADB_TELEMETRY", "false")


def _client(monkeypatch, response_handler, api_key="zizkadb_live_test", host="https://example.test"):
    _prevent_telemetry(monkeypatch)
    db = ZizkaDB(api_key=api_key, host=host)
    db._client = httpx.AsyncClient(
        transport=httpx.MockTransport(response_handler),
        base_url=db._base_url,
        headers=db._headers(),
    )
    return db


async def _close(db):
    await db._client.aclose()


def _node_dict(
    event_id: str,
    event: str,
    *,
    parent_id: str | None = None,
    depth: int = 0,
    sequence_no: int = 1,
    data: dict | None = None,
) -> dict:
    return {
        "event_id": event_id,
        "agent": "my-bot",
        "timestamp": "2026-12-20T10:00:00+00:00",
        "event": event,
        "data": data if data is not None else {"step": sequence_no},
        "parent_id": parent_id,
        "session_id": "sess-1",
        "sequence_no": sequence_no,
        "metadata": None,
        "depth": depth,
    }


def _make_node(
    event_id: str,
    event: str,
    *,
    parent_id: str | None = None,
    depth: int = 0,
    sequence_no: int = 1,
) -> ImpactNode:
    return ImpactNode(
        event_id=event_id,
        agent="my-bot",
        timestamp=datetime(2026, 12, 20, 10, 0, 0, tzinfo=timezone.utc),
        event=event,
        data={"id": event_id},
        parent_id=parent_id,
        session_id="sess-1",
        sequence_no=sequence_no,
        depth=depth,
    )


def test_impact_parses_branching_tree_and_uses_default_depth(monkeypatch):
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["path"] = request.url.path
        captured["query"] = dict(request.url.params)
        return httpx.Response(
            200,
            json={
                "event_id": "evt-0",
                "node_count": 4,
                "truncated": False,
                "depth_truncated": True,
                "nodes": [
                    _node_dict("evt-0", "user_message", depth=0, sequence_no=1),
                    _node_dict("evt-1", "tool_call", parent_id="evt-0", depth=1, sequence_no=2),
                    _node_dict("evt-2", "tool_call", parent_id="evt-0", depth=1, sequence_no=3),
                    _node_dict("evt-3", "llm_end", parent_id="evt-1", depth=2, sequence_no=4),
                ],
            },
        )

    db = _client(monkeypatch, handler)
    try:
        tree = asyncio.run(db.impact("evt-0"))
    finally:
        asyncio.run(_close(db))

    assert captured["method"] == "GET"
    assert captured["path"] == "/v1/events/evt-0/impact"
    assert captured["query"] == {"depth": "10"}

    assert isinstance(tree, ImpactTree)
    assert tree.event_id == "evt-0"
    assert tree.node_count == 4
    assert tree.truncated is False
    assert tree.depth_truncated is True
    assert repr(tree) == "ImpactTree(nodes=4)"
    assert len(tree.nodes) == 4
    assert all(isinstance(n, ImpactNode) and isinstance(n, Event) for n in tree.nodes)
    assert [n.depth for n in tree.nodes] == [0, 1, 1, 2]
    assert [n.parent_id for n in tree.nodes] == [None, "evt-0", "evt-0", "evt-1"]


def test_impact_sends_custom_depth_and_encodes_event_id_once(monkeypatch):
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["raw_path"] = request.url.raw_path.decode()
        return httpx.Response(
            200,
            json={
                "event_id": "a/b?c#d%e f",
                "node_count": 0,
                "truncated": False,
                "depth_truncated": False,
                "nodes": [],
            },
        )

    db = _client(monkeypatch, handler)
    try:
        asyncio.run(db.impact("a/b?c#d%e f", depth=25))
    finally:
        asyncio.run(_close(db))

    assert captured["raw_path"] == "/v1/events/a%2Fb%3Fc%23d%25e%20f/impact?depth=25"


@pytest.mark.parametrize("bad_id", ["", "   ", None])
def test_impact_rejects_empty_or_none_event_id_without_request(monkeypatch, bad_id):
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json={})

    db = _client(monkeypatch, handler)
    try:
        with pytest.raises(ValueError, match="event_id"):
            asyncio.run(db.impact(bad_id))
    finally:
        asyncio.run(_close(db))

    assert called is False


def test_impact_maps_404_and_403_errors(monkeypatch):
    for status, exc in ((404, NotFoundError), (403, AgentScopeError)):
        def handler(request: httpx.Request, code=status) -> httpx.Response:
            return httpx.Response(code, json={"detail": "nope"})

        db = _client(monkeypatch, handler)
        try:
            with pytest.raises(exc):
                asyncio.run(db.impact("evt-missing"))
        finally:
            asyncio.run(_close(db))


def test_impact_tree_print_empty(capsys):
    tree = ImpactTree(event_id="evt-0", node_count=0, nodes=[])
    tree.print()
    assert "(empty impact tree)" in capsys.readouterr().out


def test_impact_tree_print_single_leaf(capsys):
    tree = ImpactTree(
        event_id="evt-0",
        node_count=1,
        nodes=[_make_node("evt-0", "decision", depth=0, sequence_no=1)],
    )
    tree.print()
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 1
    assert "decision:" in lines[0]
    assert "├──" not in lines[0] and "└──" not in lines[0]


def test_impact_tree_print_branching_and_warnings(capsys):
    nodes = [
        _make_node("r", "user_message", depth=0, sequence_no=1),
        _make_node("a", "tool_call", parent_id="r", depth=1, sequence_no=2),
        _make_node("b", "tool_call", parent_id="r", depth=1, sequence_no=3),
        _make_node("a1", "llm_end", parent_id="a", depth=2, sequence_no=4),
    ]
    tree = ImpactTree(
        event_id="r",
        node_count=4,
        nodes=nodes,
        truncated=True,
        depth_truncated=True,
    )
    tree.print()
    lines = capsys.readouterr().out.strip().splitlines()
    assert "Incomplete impact tree" in lines[0]
    assert "node limit reached" in lines[0]
    assert "depth limit reached" in lines[0]
    assert lines[1].startswith("user_message:")
    assert lines[2].startswith("├── tool_call:")
    assert lines[3].startswith("│   └── llm_end:")
    assert lines[4].startswith("└── tool_call:")


def test_impact_tree_print_guards_against_cycles(capsys):
    # If nodes reference each other in a cycle, print() must terminate without recursing forever.
    n1 = _make_node("a", "first", parent_id="b", depth=0, sequence_no=1)
    n2 = _make_node("b", "second", parent_id="a", depth=1, sequence_no=2)
    tree = ImpactTree(event_id="a", node_count=2, nodes=[n1, n2])
    tree.print()
    out = capsys.readouterr().out
    assert "first:" in out
    assert "second:" in out
