"""Automatic CrewAI event logging through CrewAI's event bus."""

from __future__ import annotations

import asyncio
from typing import Any

from zizkadb import ZizkaDB
from zizkadb.integrations.crewai.logger import ZizkaDBCrewLogger

try:
    from crewai import events as _events

    _Base: type = _events.BaseEventListener
except ImportError:  # optional: ZizkaDBCrewLogger works without it
    _events = None
    _Base = object


class ZizkaDBCrewAIListener(_Base):
    """
    Records every crew run in this process: kickoff, each task with its output,
    the final result, and failures.

    Usage:
        listener = ZizkaDBCrewAIListener(db, agent="research-crew")
        await crew.kickoff_async()
        listener.flush()   # wait until everything is stored, before closing db

    CrewAI's event bus is shared by the whole process, so create one listener and
    run crews one after another. For crews that run at the same time, use one
    ``ZizkaDBCrewLogger`` per crew instead.
    """

    def __init__(self, db: ZizkaDB, agent: str, session_id: str | None = None) -> None:
        if _events is None:
            raise ImportError(
                "ZizkaDBCrewAIListener needs a CrewAI version with crewai.events: pip install -U crewai"
            )
        self._logger = ZizkaDBCrewLogger(db, agent=agent, session_id=session_id)
        # The bus starts handlers in order but runs them at the same time. The
        # lock is first come, first served, so each event links to the one before.
        self._lock = asyncio.Lock()
        super().__init__()  # calls setup_listeners()

    def flush(self, timeout: float | None = 30.0) -> bool:
        """Wait until all events so far are stored. False if that timed out."""
        return _events.crewai_event_bus.flush(timeout)

    def setup_listeners(self, crewai_event_bus: Any) -> None:
        log = self._logger

        @crewai_event_bus.on(_events.CrewKickoffStartedEvent)
        async def on_kickoff(source: Any, event: Any) -> None:
            inputs = getattr(event, "inputs", None)
            goal = str(inputs or getattr(event, "crew_name", None) or "crew")
            async with self._lock:
                await log.log_kickoff(goal=goal[:2000])

        @crewai_event_bus.on(_events.TaskCompletedEvent)
        async def on_task_completed(source: Any, event: Any) -> None:
            output = getattr(event, "output", None)
            async with self._lock:
                await log.log_task(
                    description=_description(event),
                    output=str(getattr(output, "raw", output))[:2000],
                )

        @crewai_event_bus.on(_events.TaskFailedEvent)
        async def on_task_failed(source: Any, event: Any) -> None:
            async with self._lock:
                await log.log_task(description=_description(event), error=_error(event))

        @crewai_event_bus.on(_events.CrewKickoffCompletedEvent)
        async def on_complete(source: Any, event: Any) -> None:
            async with self._lock:
                await log.log_output(str(getattr(event, "output", "") or ""))

        @crewai_event_bus.on(_events.CrewKickoffFailedEvent)
        async def on_failed(source: Any, event: Any) -> None:
            async with self._lock:
                result = await log.db.log(
                    agent=log.agent,
                    event="crew_error",
                    data={"error": _error(event)},
                    parent_id=log.last_event_id,
                    session_id=log.session_id,
                )
                log.last_event_id = result.event_id


def _description(event: Any) -> str:
    return str(getattr(getattr(event, "task", None), "description", "") or "")[:2000]


def _error(event: Any) -> str:
    return str(getattr(event, "error", "") or "unknown error")[:2000]
