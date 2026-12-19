"""LangGraph middleware keeps graph state lineage in sync."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from zizkadb_langgraph.middleware import STATE_LAST_EVENT_KEY, ZizkaDBLangGraphMiddleware, wrap_node


def _make_db() -> MagicMock:
    counter = iter(range(1, 100))
    db = MagicMock()

    async def _log(**kwargs):
        result = MagicMock()
        result.event_id = f"evt-{next(counter)}"
        return result

    db.log = AsyncMock(side_effect=_log)
    return db


@pytest.mark.asyncio
async def test_wrap_node_updates_caller_state_after_done():
    db = _make_db()
    mw = ZizkaDBLangGraphMiddleware(db, agent="bot", session_id="sess-1")
    state = {STATE_LAST_EVENT_KEY: "evt-root"}

    async def node(state: dict) -> dict:
        return {"docs": [1]}

    wrapped = wrap_node(mw, "retrieve", node)
    await wrapped(state)

    assert state[STATE_LAST_EVENT_KEY] == "evt-2"
    calls = db.log.call_args_list
    assert len(calls) == 2
    assert calls[0].kwargs["parent_id"] == "evt-root"
    assert calls[1].kwargs["parent_id"] == "evt-1"


def _node(mw, name):
    async def fn(state):
        return {name: True}

    return wrap_node(mw, name, fn)


def _links(db) -> list[tuple[str, str | None]]:
    """(event id, parent id) for every logged event."""
    return [(f"evt-{i}", c.kwargs["parent_id"]) for i, c in enumerate(db.log.call_args_list, 1)]


@pytest.mark.asyncio
async def test_nodes_chain_when_langgraph_copies_the_state():
    """LangGraph hands each node a new dict without undeclared keys."""
    db = _make_db()
    mw = ZizkaDBLangGraphMiddleware(db, agent="bot", session_id="s1")
    await _node(mw, "retrieve")({"q": "x"})
    await _node(mw, "answer")({"q": "x"})
    assert _links(db) == [("evt-1", None), ("evt-2", "evt-1"), ("evt-3", "evt-2"), ("evt-4", "evt-3")]


@pytest.mark.asyncio
async def test_parallel_nodes_fork_from_the_same_parent():
    db = _make_db()
    mw = ZizkaDBLangGraphMiddleware(db, agent="bot", session_id="s1")
    await _node(mw, "plan")({})
    both = asyncio.Event()
    entered = []

    async def wait_for_the_other(state):
        entered.append(1)
        if len(entered) == 2:
            both.set()
        await both.wait()
        return {}

    await asyncio.gather(*[wrap_node(mw, n, wait_for_the_other)({}) for n in ("a", "b")])
    enters = [c.kwargs["parent_id"] for c in db.log.call_args_list if c.kwargs["data"]["phase"] == "enter"]
    assert enters == [None, "evt-2", "evt-2"]


@pytest.mark.asyncio
async def test_sessions_are_never_mixed():
    db = _make_db()
    mw = ZizkaDBLangGraphMiddleware(db, agent="bot")
    await _node(mw, "n")({"session_id": "s1"})
    await _node(mw, "n")({"session_id": "s2"})
    await _node(mw, "n")({})  # no session: nothing safe to link to
    await _node(mw, "n")({})
    assert [c.kwargs["parent_id"] for c in db.log.call_args_list if c.kwargs["data"]["phase"] == "enter"] == [None] * 4


@pytest.mark.asyncio
async def test_track_still_decides_the_parent(monkeypatch):
    db = _make_db()
    mw = ZizkaDBLangGraphMiddleware(db, agent="bot", session_id="s1")
    await _node(mw, "a")({})
    monkeypatch.setattr("zizkadb_langgraph.middleware.get_lineage_state", lambda: object())
    await _node(mw, "b")({})
    assert db.log.call_args_list[2].kwargs["parent_id"] is None  # left to db.track()
