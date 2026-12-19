"""ZizkaDBCrewAIListener against a stand-in for CrewAI's event bus.

CrewAI is not installed in CI. The stand-in follows ``crewai.events`` 1.15:
handlers are registered by event class and run on the bus's own event loop.
"""

from __future__ import annotations

import asyncio
import importlib
import sys
import threading
from types import ModuleType, SimpleNamespace

import pytest

EVENTS = (
    "CrewKickoffStartedEvent", "CrewKickoffCompletedEvent", "CrewKickoffFailedEvent",
    "TaskCompletedEvent", "TaskFailedEvent",
)


class _Bus:
    def __init__(self) -> None:
        self.handlers: dict[type, list] = {}
        self.pending: list = []
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()

    def on(self, event_type):
        assert isinstance(event_type, type), "CrewAI registers handlers by event class"
        return lambda fn: self.handlers.setdefault(event_type, []).append(fn) or fn

    def emit(self, event) -> None:
        for fn in self.handlers.get(type(event), []):
            self.pending.append(asyncio.run_coroutine_threadsafe(fn(None, event), self.loop))

    def flush(self, timeout=30.0) -> bool:
        for future in self.pending:
            future.result(timeout)
        return True


@pytest.fixture
def crewai(monkeypatch):
    bus = _Bus()

    class BaseEventListener:
        def __init__(self) -> None:
            self.setup_listeners(bus)

    events = ModuleType("crewai.events")
    events.BaseEventListener = BaseEventListener
    events.crewai_event_bus = bus
    for name in EVENTS:
        setattr(events, name, type(name, (SimpleNamespace,), {}))
    package = ModuleType("crewai")
    package.events = events
    monkeypatch.setitem(sys.modules, "crewai", package)
    monkeypatch.setitem(sys.modules, "crewai.events", events)
    yield events
    bus.loop.call_soon_threadsafe(bus.loop.stop)


class _DB:
    """Slower for earlier events, so unordered writes would show."""

    def __init__(self) -> None:
        self.logged: list[dict] = []
        self.delay = 0.05

    async def log(self, **kwargs):
        self.delay /= 2
        await asyncio.sleep(self.delay)
        self.logged.append(kwargs)
        return SimpleNamespace(event_id=f"evt-{len(self.logged)}")


def _listener(db):
    module = importlib.reload(importlib.import_module("zizkadb_crewai.listener"))
    return module.ZizkaDBCrewAIListener(db, agent="crew", session_id="s1")


def _task(description: str):
    return SimpleNamespace(description=description)


def test_run_is_one_ordered_chain(crewai):
    db = _DB()
    listener = _listener(db)
    bus = crewai.crewai_event_bus
    bus.emit(crewai.CrewKickoffStartedEvent(crew_name="research", inputs={"topic": "x"}))
    bus.emit(crewai.TaskCompletedEvent(task=_task("look"), output=SimpleNamespace(raw="found")))
    bus.emit(crewai.TaskCompletedEvent(task=_task("write"), output=SimpleNamespace(raw="text")))
    bus.emit(crewai.CrewKickoffCompletedEvent(output="done"))
    assert listener.flush()

    assert [e["event"] for e in db.logged] == ["crew_kickoff", "crew_task", "crew_task", "crew_output"]
    assert [e.get("parent_id") for e in db.logged] == [None, "evt-1", "evt-2", "evt-3"]
    assert db.logged[1]["data"] == {"description": "look", "output": "found"}
    assert {e["session_id"] for e in db.logged} == {"s1"}


def test_failures_are_recorded(crewai):
    db = _DB()
    listener = _listener(db)
    bus = crewai.crewai_event_bus
    bus.emit(crewai.CrewKickoffStartedEvent(crew_name="research", inputs=None))
    bus.emit(crewai.TaskFailedEvent(task=_task("look"), error="no access"))
    bus.emit(crewai.CrewKickoffFailedEvent(error="no access"))
    listener.flush()

    assert [e["event"] for e in db.logged] == ["crew_kickoff", "crew_task", "crew_error"]
    assert db.logged[0]["data"]["goal"] == "research"
    assert db.logged[1]["data"]["error"] == "no access"
    assert db.logged[2] == {
        "agent": "crew", "event": "crew_error", "data": {"error": "no access"},
        "parent_id": "evt-2", "session_id": "s1",
    }


def test_missing_crewai_gives_a_working_install_hint(monkeypatch):
    monkeypatch.setitem(sys.modules, "crewai", None)
    monkeypatch.setitem(sys.modules, "crewai.events", None)
    with pytest.raises(ImportError, match=r"pip install -U crewai"):
        _listener(_DB())
