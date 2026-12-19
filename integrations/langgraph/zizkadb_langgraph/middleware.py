"""LangGraph node wrapper — logs graph_node events with automatic parent_id."""

from __future__ import annotations

from typing import Any, Callable, Awaitable

from zizkadb import ZizkaDB
from zizkadb.context import get_lineage_state

STATE_LAST_EVENT_KEY = "zizkadb_last_event_id"
_MAX_SESSIONS = 2_000  # remembered at once by one middleware


class ZizkaDBLangGraphMiddleware:
    """
    Links each node's events to the node before it.

    The parent comes from, in order: the ``zizkadb_last_event_id`` state key, an
    active ``db.track()``, or the last node that finished in the same session.
    LangGraph gives every node its own copy of the state without undeclared keys,
    so the key alone does not survive between nodes. Runs without a session id
    are not linked: events of different runs could get mixed.
    """

    def __init__(self, db: ZizkaDB, agent: str, session_id: str | None = None) -> None:
        self.db = db
        self.agent = agent
        self.session_id = session_id
        self._last_done: dict[str, str] = {}

    async def log_node(
        self,
        state: dict[str, Any],
        node_name: str,
        *,
        input_summary: dict[str, Any] | None = None,
        output_summary: dict[str, Any] | None = None,
        phase: str = "enter",
    ) -> None:
        session_id = self.session_id or state.get("session_id")
        parent_id = state.get(STATE_LAST_EVENT_KEY)
        if not parent_id and session_id and get_lineage_state() is None:
            parent_id = self._last_done.get(session_id)
        event = "graph_node" if phase == "enter" else "graph_node_done"
        data: dict[str, Any] = {"node": node_name, "phase": phase}
        if input_summary:
            data["input"] = input_summary
        if output_summary:
            data["output"] = output_summary
        result = await self.db.log(
            agent=self.agent,
            event=event,
            data=data,
            parent_id=parent_id,
            session_id=session_id,
        )
        state[STATE_LAST_EVENT_KEY] = result.event_id
        # Only finished nodes count, so parallel nodes fork from the same parent.
        if phase != "enter" and session_id:
            self._last_done.pop(session_id, None)
            self._last_done[session_id] = result.event_id
            if len(self._last_done) > _MAX_SESSIONS:
                del self._last_done[next(iter(self._last_done))]


def wrap_node(
    middleware: ZizkaDBLangGraphMiddleware,
    node_name: str,
    fn: Callable[..., Awaitable[dict[str, Any]]],
) -> Callable[..., Awaitable[dict[str, Any]]]:
    """Wrap an async LangGraph node to log enter/exit with causal links."""

    async def wrapped(state: dict[str, Any], *args: Any, **kwargs: Any) -> dict[str, Any]:
        await middleware.log_node(
            state,
            node_name,
            input_summary={"keys": list(state.keys())[:20]},
            phase="enter",
        )
        out = await fn(state, *args, **kwargs)
        if isinstance(out, dict):
            merged = {**state, **out}
        else:
            merged = dict(state)
        await middleware.log_node(
            merged,
            node_name,
            output_summary={"keys": list(merged.keys())[:20]},
            phase="done",
        )
        # Propagate the done-phase event id back to the caller's state dict.
        # log_node updates `merged` (a copy), so without this the next node reads
        # a stale zizkadb_last_event_id and forks the causal chain.
        state[STATE_LAST_EVENT_KEY] = merged[STATE_LAST_EVENT_KEY]
        return out if isinstance(out, dict) else state

    wrapped.__name__ = getattr(fn, "__name__", node_name)
    return wrapped
