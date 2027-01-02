"""
ZizkaDB Python SDK

Usage:
    from zizkadb import ZizkaDB

    # Managed (cloud)
    db = ZizkaDB("zizkadb_live_xxxx")

    # Self-hosted
    db = ZizkaDB(host="http://localhost:8000")

    # Log an event
    await db.log(agent="my-bot", event="tool_call", data={"tool": "search"})

    # Why did something happen?
    chain = await db.why(event_id="...")
    chain.print()

    # Semantic search
    results = await db.search("what did the agent do about billing")

    # Time travel
    state = await db.at(agent="my-bot", timestamp=datetime(2026, 5, 1))
"""

import asyncio
import hashlib
import json
import logging
import os
import sys
import httpx

logger = logging.getLogger("zizkadb")
from datetime import datetime
from typing import TYPE_CHECKING, Any, AsyncIterator
from urllib.parse import quote

if TYPE_CHECKING:
    from .session_scope import SessionScope

from .models import Event, LogResult, CausalChain, AgentState, AgentInfo
from .exceptions import (
    ZizkaDBError, AuthError, NotFoundError, RateLimitError, AgentScopeError, AgentSuspendedError,
)
from .redaction import Redactor
from .telemetry import ping_on_install as _telemetry_ping
from .context import LineageContext, resolve_log_lineage, record_log_result

CLOUD_HOST = "https://db.zizka.ai"
DEFAULT_DEV_API_KEY = "zizkadb_dev_local"


def _running_loop() -> asyncio.AbstractEventLoop | None:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:  # not asyncio (trio)
        return None


def _is_local_host(host: str) -> bool:
    h = host.lower()
    return "localhost" in h or "127.0.0.1" in h or "0.0.0.0" in h


def _api_key_from_env() -> str | None:
    """ZIZKADB_API_KEY preferred; AGENTDB_API_KEY kept for legacy managed users."""
    return os.getenv("ZIZKADB_API_KEY") or os.getenv("AGENTDB_API_KEY")


def _parse_timestamp(timestamp: datetime | str) -> datetime:
    """Normalize an at() timestamp: datetime as-is, ISO-8601 string parsed.

    The trailing 'Z' form is rewritten to '+00:00' because
    datetime.fromisoformat only parses 'Z' from Python 3.11, and the SDK
    supports 3.10.
    """
    if isinstance(timestamp, datetime):
        return timestamp
    if isinstance(timestamp, str):
        value = timestamp.strip()
        if value.endswith(("Z", "z")):
            value = value[:-1] + "+00:00"
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            raise ValueError(f"Invalid ISO-8601 timestamp: {timestamp!r}") from None
    raise TypeError(
        "timestamp must be a datetime or an ISO-8601 string, "
        f"got {type(timestamp).__name__}"
    )


def _log_hints_enabled(base_url: str) -> bool:
    """Show CLI hints after log() on localhost unless ZIZKADB_QUIET is set."""
    quiet = os.getenv("ZIZKADB_QUIET", "").lower()
    if quiet in ("1", "true", "yes", "on"):
        return False
    if os.getenv("ZIZKADB_LOG_HINTS", "").lower() in ("1", "true", "yes", "on"):
        return True
    return _is_local_host(base_url)


# The hint is a first-run nudge, not a per-event log line. Agents that flush a
# whole session at once would otherwise print one line per event.
_hint_emitted = False


def _emit_log_hint(base_url: str, event_id: str) -> None:
    global _hint_emitted
    if _hint_emitted:
        return
    if _log_hints_enabled(base_url):
        _hint_emitted = True
        print(f"  → zizkadb why {event_id}", file=sys.stderr)


def _sanitize_url(url: str) -> tuple[str, str]:
    """Return ``(url, host+path)`` without query string, fragment or credentials."""
    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(url)
    if not parts.scheme or not parts.hostname:
        bare = url.split("?", 1)[0].split("#", 1)[0]
        return bare, bare
    host = parts.hostname
    try:
        port = parts.port
    except ValueError:
        port = None
    if port:
        host = f"{host}:{port}"
    return urlunsplit((parts.scheme, host, parts.path, "", "")), f"{host}{parts.path}"


class ZizkaDB:
    """
    ZizkaDB client.

    Args:
        api_key: Your ZizkaDB API key (zizkadb_live_... or legacy agdb_live_...).
                 Get one at db.zizka.ai
        host:    URL of your self-hosted instance. When omitted, ZIZKADB_HOST
                 (or legacy AGENTDB_HOST) from the environment is used if
                 set; otherwise an api_key means ZizkaDB Cloud.
        timeout: HTTP timeout in seconds. Default 10.
        redact:  Patterns masked in event data and metadata before they are
                 sent: "email", "phone", "card", "iban", "ipv4". Default from
                 ZIZKADB_REDACT (comma-separated).
        redact_keys: Field names whose values are masked at any depth (common
                 secret names are always included once redaction is on).
                 Default from ZIZKADB_REDACT_KEYS.
    """

    def __init__(
        self,
        api_key: str | None = None,
        host: str | None = None,
        timeout: float = 10.0,
        agent_version: str | None = None,
        redact: list[str] | None = None,
        redact_keys: list[str] | None = None,
        sign_events: bool | None = None,
    ):
        # Recorded on every event as metadata.agent_version (the prompt or
        # config version that was running), so an audit can tell which version
        # of an agent did something. ZIZKADB_AGENT_VERSION when not passed.
        self._agent_version = (agent_version or os.getenv("ZIZKADB_AGENT_VERSION") or "").strip() or None
        # Masked here, before anything is sent (zizkadb/redaction.py).
        def _env_list(name: str) -> list[str]:
            return [v.strip() for v in (os.getenv(name) or "").split(",") if v.strip()]

        self._redactor = Redactor(
            redact if redact is not None else _env_list("ZIZKADB_REDACT"),
            redact_keys if redact_keys is not None else _env_list("ZIZKADB_REDACT_KEYS"),
        )
        host = (host or "").strip() or None
        if host is None:
            # A self-hosted key with ZIZKADB_HOST set must not go to Cloud.
            # AGENTDB_HOST is the legacy name (also read by telemetry and MCP).
            # A blank value counts as unset, and each variable is tried in turn.
            host = (
                (os.getenv("ZIZKADB_HOST") or "").strip()
                or (os.getenv("AGENTDB_HOST") or "").strip()
                or None
            )
        if not api_key and not host:
            raise ZizkaDBError(
                "Provide an api_key (cloud) or host (self-hosted).\n"
                "  Cloud:       ZizkaDB('zizkadb_live_...')\n"
                "  Self-hosted: ZizkaDB(host='http://localhost:8000')"
            )

        if not api_key and host:
            if _is_local_host(host):
                api_key = (
                    _api_key_from_env()
                    or os.getenv("DEV_API_KEY")
                    or DEFAULT_DEV_API_KEY
                )
            else:
                api_key = _api_key_from_env()
                if not api_key:
                    raise ZizkaDBError(
                        "Cloud host requires an API key.\n"
                        "  ZizkaDB('zizkadb_live_...') or set ZIZKADB_API_KEY in your environment.\n"
                        f"  Host: {host}"
                    )

        self._api_key = api_key
        self._base_url = host.rstrip("/") if host else CLOUD_HOST
        self._timeout = timeout
        self._client: httpx.AsyncClient | None = None
        self._client_loop: asyncio.AbstractEventLoop | None = None
        self._telemetry_mode = "self-hosted" if host else "cloud"
        _telemetry_ping(mode=self._telemetry_mode, sdk="python")

        # Optional Ed25519 event signing (zizkadb/signing.py). Off unless asked;
        # needs the `cryptography` extra. The server verifies and, if the agent
        # requires it, rejects unsigned/forged events.
        from . import signing as _signing
        want_sign = sign_events if sign_events is not None else (
            (os.getenv("ZIZKADB_SIGN_EVENTS") or "").lower() in ("1", "true", "yes", "on"))
        self._signer = _signing.Signer.load_or_create() if (want_sign and _signing.available()) else None
        if want_sign and self._signer is None:
            logger.warning("ZizkaDB event signing requested but the 'cryptography' package is not installed; "
                           "install zizkadb-sdk[signing]. Continuing without signatures.")
        self._registered_agents: set[str] = set()

    def _stamp(self, metadata: dict[str, Any] | None) -> dict[str, Any] | None:
        """Add agent_version to event metadata (an explicit value wins)."""
        if not self._agent_version or (metadata and "agent_version" in metadata):
            return metadata
        return {**(metadata or {}), "agent_version": self._agent_version}

    # ─────────────────────────────────────────
    # CONTEXT MANAGER
    # ─────────────────────────────────────────

    async def __aenter__(self):
        self._client_loop = _running_loop()
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            headers=self._headers(),
            timeout=self._timeout,
        )
        return self

    async def __aexit__(self, *_):
        if self._client:
            await self._client.aclose()

    # ─────────────────────────────────────────
    # LOG — log a single event
    # ─────────────────────────────────────────

    async def log(
        self,
        agent: str,
        event: str,
        data: dict[str, Any],
        parent_id: str | None = None,
        session_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        token_usage: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        supersedes: str | None = None,
        importance: float | None = None,
    ) -> LogResult:
        """
        Log an event.

        Args:
            agent:      Your agent's identifier (e.g. "customer-support-bot")
            event:      Event type (e.g. "tool_call", "user_message", "error")
            data:       Event payload — any dict
            parent_id:  ID of the causing event (enables causal lineage)
            session_id: Group related events into a session
            metadata:   Optional extra metadata
            idempotency_key: Send the same key when retrying a write; the
                        server stores the event once and returns it again
            supersedes: Event id of an earlier fact this one replaces; the old
                        one leaves context_for() and search (not the log)
            importance: 0..1, weights the event in context_for() ranking

        Returns:
            LogResult with event_id, timestamp, sequence_no, checksum
        """
        explicit_parent = parent_id is not None
        parent_id, session_id = resolve_log_lineage(
            agent=agent,
            event=event,
            parent_id=parent_id,
            session_id=session_id,
            explicit_parent=explicit_parent,
        )
        payload_data = dict(data)
        if token_usage is not None:
            payload_data["token_usage"] = token_usage
        payload_data, payload_meta = self._redactor.apply(payload_data, self._stamp(metadata))
        body = {
            "agent": agent,
            "event": event,
            "data": payload_data,
            "parent_id": parent_id,
            "session_id": session_id,
            "metadata": payload_meta,
        }
        if idempotency_key is not None:
            body["idempotency_key"] = idempotency_key
        if supersedes is not None:
            body["supersedes"] = supersedes
        if importance is not None:
            body["importance"] = importance
        await self._maybe_sign(
            body, agent=agent, event=event, data=payload_data,
            parent_id=parent_id, session_id=session_id, metadata=payload_meta)
        response = await self._post("/v1/events", body)
        result = LogResult.from_dict(response)
        record_log_result(agent, result)
        _emit_log_hint(self._base_url, result.event_id)
        return result

    async def log_tool(
        self,
        agent: str,
        tool: str,
        *,
        args: Any = None,
        parent_id: str | None = None,
        session_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> LogResult:
        """
        Log a tool call by name, so the dashboard and reports show *which*
        tool ran (``tool_call · lookup_order``), not just that one did.

        Example:
            call = await db.log_tool("support-bot", "lookup_order", args={"order_id": "ORD-8842"})
            await db.log_tool_result("support-bot", "lookup_order", result=order, parent_id=call.event_id)
        """
        data: dict[str, Any] = {"tool": tool}
        if args is not None:
            data["args"] = args
        return await self.log(
            agent=agent, event="tool_call", data=data,
            parent_id=parent_id, session_id=session_id, metadata=metadata,
        )

    async def log_tool_result(
        self,
        agent: str,
        tool: str,
        *,
        result: Any = None,
        error: str | BaseException | None = None,
        duration_ms: float | None = None,
        parent_id: str | None = None,
        session_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> LogResult:
        """
        Log how a tool call ended. Pass ``error`` for a failure: the event is
        logged as ``tool_error`` and counts toward that tool's error rate.
        """
        data: dict[str, Any] = {"tool": tool}
        if error is not None:
            data["error"] = str(error)
            if isinstance(error, BaseException):
                data["type"] = type(error).__name__
        elif result is not None:
            data["result"] = result
        if duration_ms is not None:
            data["duration_ms"] = duration_ms
        return await self.log(
            agent=agent, event="tool_error" if error is not None else "tool_result", data=data,
            parent_id=parent_id, session_id=session_id, metadata=metadata,
        )

    async def log_check(
        self,
        agent: str,
        check: str,
        passed: bool,
        *,
        answer_id: str | None = None,
        detail: str | None = None,
        score: float | None = None,
        session_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> LogResult:
        """
        Log the result of your own check on an agent's answer (a rule, a
        reviewer, an eval). Failed checks are counted in ``report()``: its
        health and recommendations reflect them, apart from runtime errors.

        Pass ``answer_id`` (the ``event_id`` of the answer that was checked)
        so ``why()`` leads from a failed check to the answer and its causes.

        Example:
            answer = await db.log("dd-agent", "answer", {"text": text})
            await db.log_check("dd-agent", "cites_source", passed=False,
                               answer_id=answer.event_id, detail="no source for revenue figure")
        """
        if not isinstance(passed, bool):
            raise TypeError("passed must be True or False")
        data: dict[str, Any] = {"check": check, "passed": passed}
        if detail is not None:
            data["detail"] = detail
        if score is not None:
            data["score"] = score
        return await self.log(
            agent=agent, event="check", data=data,
            parent_id=answer_id, session_id=session_id, metadata=metadata,
        )

    async def log_api(
        self,
        agent: str,
        method: str,
        url: str,
        *,
        status: int | None = None,
        name: str | None = None,
        duration_ms: float | None = None,
        error: str | BaseException | None = None,
        parent_id: str | None = None,
        session_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> LogResult:
        """
        Log an outbound API call, named so reports show *which* API was hit.

        The query string, fragment and any credentials in ``url`` are dropped
        before logging (they often carry tokens). The call is named ``name``
        if given, else ``"GET api.stripe.com/v1/charges"``. A 4xx/5xx
        ``status`` or an ``error`` counts toward that API's error rate.

        Example:
            await db.log_api("billing-bot", "POST", "https://api.stripe.com/v1/refunds",
                             status=200, duration_ms=312)
        """
        verb = method.upper()
        clean_url, target = _sanitize_url(url)
        data: dict[str, Any] = {
            "api": name or f"{verb} {target}",
            "method": verb,
            "url": clean_url,
        }
        if status is not None:
            data["status"] = status
        if duration_ms is not None:
            data["duration_ms"] = duration_ms
        if error is not None:
            data["error"] = str(error)
            if isinstance(error, BaseException):
                data["type"] = type(error).__name__
        return await self.log(
            agent=agent, event="api_call", data=data,
            parent_id=parent_id, session_id=session_id, metadata=metadata,
        )

    def track(self, agent: str, session_id: str | None = None) -> LineageContext:
        """Auto-wire parent_id for logs inside this context."""
        return LineageContext(self, agent=agent, session_id=session_id)

    def session(self, session_id: str) -> "SessionScope":
        """Session-scoped helper for multi-agent timelines and cross-agent why()."""
        from .session_scope import SessionScope

        return SessionScope(self, session_id)

    async def log_fork(
        self,
        agent: str,
        events: list[tuple[str, dict[str, Any]]],
        *,
        session_id: str | None = None,
    ) -> list[LogResult]:
        """Log parallel branches from the same parent (e.g. parallel tool calls)."""
        from .context import get_lineage_state

        state = get_lineage_state()
        fork_parent = state.last_event_id if state and state.agent == agent else None
        results: list[LogResult] = []
        for event_type, data in events:
            results.append(
                await self.log(
                    agent=agent,
                    event=event_type,
                    data=data,
                    parent_id=fork_parent,
                    session_id=session_id or (state.session_id if state else None),
                )
            )
        if state is not None and state.agent == agent and results:
            state.last_event_id = results[-1].event_id
        return results

    # ─────────────────────────────────────────
    # QUERY — fetch events
    # ─────────────────────────────────────────

    async def query(
        self,
        agent: str,
        limit: int = 50,
        before: datetime | None = None,
        after: datetime | None = None,
        event_type: str | None = None,
        session_id: str | None = None,
    ) -> list[Event]:
        """
        Query events for an agent.

        Args:
            agent:      Agent identifier
            limit:      Max events to return (default 50, max 1000)
            before:     Only events before this time
            after:      Only events after this time
            event_type: Filter to a specific event type
            session_id: Filter to a specific session

        Returns:
            List of Event objects, newest first
        """
        params: dict[str, Any] = {"agent": agent, "limit": limit}
        if before:
            params["before"] = before.isoformat()
        if after:
            params["after"] = after.isoformat()
        if event_type:
            params["event_type"] = event_type
        if session_id:
            params["session_id"] = session_id

        response = await self._get("/v1/events", params)
        return [Event.from_dict(e) for e in response]

    async def iter_events(
        self,
        agent: str,
        page_size: int = 500,
        event_type: str | None = None,
        session_id: str | None = None,
    ) -> AsyncIterator[Event]:
        """
        Every event of an agent, newest first, fetched page by page with a
        cursor (fast at any depth, no duplicates or gaps while you read).

        Example:
            async for event in db.iter_events("my-bot"):
                ...
        """
        cursor: str | None = None
        while True:
            params: dict[str, Any] = {"agent": agent, "limit": page_size}
            if event_type:
                params["event_type"] = event_type
            if session_id:
                params["session_id"] = session_id
            if cursor:
                params["cursor"] = cursor
            page = await self._get("/v1/events", params)
            for item in page:
                yield Event.from_dict(item)
            if len(page) < page_size:
                return
            last = page[-1]
            cursor = f"{last['timestamp']}|{last['sequence_no']}"

    async def export_events(self, agent: str) -> AsyncIterator[dict[str, Any]]:
        """
        Stream every event of an agent, oldest first, as dicts (the server's
        NDJSON export). Write them to a file for an offline copy, or pass them
        to import_events() on another instance.

        Example:
            with open("bot.ndjson", "w") as f:
                async for line in db.export_events("my-bot"):
                    f.write(json.dumps(line) + "\\n")
        """
        client = await self._get_client()
        try:
            async with client.stream("GET", "/v1/events/export", params={"agent": agent}) as resp:
                if resp.status_code >= 400:
                    await resp.aread()
                    self._handle(resp)
                async for line in resp.aiter_lines():
                    if line.strip():
                        yield json.loads(line)
        except httpx.TransportError as e:
            raise self._network_error(e) from e
        finally:
            if client is not self._client:
                await client.aclose()

    async def import_events(
        self,
        events: list[dict[str, Any]],
        agent: str | None = None,
        chunk_size: int = 1000,
    ) -> dict[str, Any]:
        """
        Import events from export_events() (oldest first). Original timestamps
        are kept and parent links remapped; re-running is safe (already
        imported lines count as duplicates). ``agent`` stores everything under
        another agent name.

        Returns totals: imported, duplicates, failed, parents_dropped, errors.
        """
        totals: dict[str, Any] = {
            "imported": 0, "duplicates": 0, "failed": 0, "parents_dropped": 0, "errors": [],
        }
        for start in range(0, len(events), chunk_size):
            body: dict[str, Any] = {"events": events[start:start + chunk_size]}
            if agent:
                body["agent"] = agent
            result = await self._post("/v1/events/import", body)
            for key in ("imported", "duplicates", "failed", "parents_dropped"):
                totals[key] += result.get(key, 0)
            totals["errors"].extend(
                {**e, "index": e.get("index", 0) + start} for e in result.get("errors", [])
            )
        return totals

    async def log_batch(self, events: list[dict[str, Any]]) -> dict[str, Any]:
        """
        Write up to 500 events in one request, in order. Each item takes the
        log() fields (agent, event, data, parent_id, session_id, metadata,
        idempotency_key) plus parent_index: the position of an earlier item
        in the same batch to use as parent.

        Returns {"written", "failed", "results"}; one bad event does not
        reject the others, so check results[i]["ok"].
        """
        prepared = []
        for e in events:
            data, metadata = self._redactor.apply(e.get("data", {}), self._stamp(e.get("metadata")))
            prepared.append({**e, "data": data, "metadata": metadata})
        return await self._post("/v1/events/batch", {"events": prepared})

    # ─────────────────────────────────────────
    # WHY — causal chain for an event
    # ─────────────────────────────────────────

    async def why(self, event_id: str, depth: int = 10) -> CausalChain:
        """
        Get the causal chain for an event.
        Walks parent_id links to show WHY an event happened.

        Args:
            event_id: The event to explain
            depth:    How many levels up to trace (default 10)

        Returns:
            CausalChain — call .print() to display as a tree

        Example:
            tool = await db.log(...)
            chain = await db.why(tool.event_id)
            chain.print()
        """
        response = await self._get(
            f"/v1/events/{quote(event_id, safe='')}/why",
            {"depth": depth},
        )
        return CausalChain(
            event_id=response["event_id"],
            chain_length=response["chain_length"],
            chain=[Event.from_dict(e) for e in response["chain"]],
            chain_complete=response.get("chain_complete", True),
            orphan=response.get("orphan", False),
            depth_truncated=response.get("depth_truncated", False),
            scoped_agent_limited=response.get("scoped_agent_limited", False),
        )

    # ─────────────────────────────────────────
    # SEARCH — semantic search
    # ─────────────────────────────────────────

    async def search(
        self,
        query: str,
        agent: str | None = None,
        limit: int = 10,
        mode: str | None = None,
        include_superseded: bool = False,
    ) -> list[Event]:
        """
        Search agent history using natural language.

        Args:
            query: Natural language query
            agent: Limit search to a specific agent (optional)
            limit: Number of results (default 10)
            mode:  "auto" (server default: hybrid with embeddings, keyword
                   without), "keyword", "semantic" or "hybrid"

        Returns:
            List of Events sorted by relevance score

        Example:
            results = await db.search("what happened with billing refunds")
        """
        body: dict[str, Any] = {"query": query, "agent": agent, "limit": limit}
        if mode is not None:
            body["mode"] = mode
        if include_superseded:
            body["include_superseded"] = True
        response = await self._post("/v1/search", body)
        return [Event.from_dict(e) for e in response["results"]]

    # ─────────────────────────────────────────
    # AT — time travel
    # ─────────────────────────────────────────

    async def at(self, agent: str, timestamp: datetime | str) -> AgentState:
        """
        Reconstruct agent state at a specific point in time.

        Args:
            agent:     Agent identifier
            timestamp: Point in time to reconstruct state at — a datetime,
                       or an ISO-8601 string ("2026-05-01T15:00:00Z")

        Returns:
            AgentState with the reconstructed state dict

        Example:
            from datetime import datetime
            state = await db.at("my-bot", datetime(2026, 5, 1, 15, 0))
            print(state.state)
        """
        response = await self._get(
            "/v1/events/at",
            {"agent": agent, "timestamp": _parse_timestamp(timestamp).isoformat()},
        )
        return AgentState.from_dict(response)

    async def verify_chain(
        self,
        agent: str,
        after_seq: int | None = None,
        anchor: str | None = None,
    ) -> dict[str, Any]:
        """
        Check the agent's audit hash chain: no event removed, inserted,
        reordered or changed (deletions through forget() are allowed).

        Returns a dict with ``intact``, ``summary``, ``problems`` and
        ``chain_head``. Store ``chain_head`` outside ZizkaDB; later pass its
        ``sequence_no`` as ``after_seq`` and ``chain_hash`` as ``anchor``.
        """
        params: dict[str, Any] = {"agent": agent}
        if after_seq is not None or anchor is not None:
            params["after_seq"] = after_seq
            params["anchor"] = anchor
        return await self._get("/v1/events/chain", params)

    # ─────────────────────────────────────────
    # CONTEXT FOR — prompt-ready memory injection
    # ─────────────────────────────────────────

    async def context_for(
        self,
        agent: str,
        task: str,
        max_tokens: int = 2000,
        session_id: str | None = None,
    ) -> str:
        """
        Get a formatted memory block ready to inject into a system prompt.
        Combines recent events + semantically relevant past events.

        Args:
            agent:      Agent identifier
            task:       What the agent is about to do (natural language)
            max_tokens: Token budget for the context block (default 2000)
            session_id: Current session ID to exclude from context

        Returns:
            A formatted string — paste directly into your system prompt.

        Example:
            context = await db.context_for(
                agent="support-bot",
                task="user asking about their invoice"
            )
            messages = [
                {"role": "system", "content": f"You are a support agent.\\n\\n{context}"},
                {"role": "user",   "content": user_message},
            ]
        """
        response = await self._post(
            "/v1/memory/context",
            {
                "agent": agent,
                "task": task,
                "max_tokens": max_tokens,
                "session_id": session_id,
            },
        )
        return response.get("context", "")

    async def context_for_full(
        self,
        agent: str,
        task: str,
        max_tokens: int = 2000,
        session_id: str | None = None,
    ) -> dict:
        """
        Same as context_for() but returns the full response including
        source event references and token count.
        """
        return await self._post(
            "/v1/memory/context",
            {
                "agent": agent,
                "task": task,
                "max_tokens": max_tokens,
                "session_id": session_id,
            },
        )

    # ─────────────────────────────────────────
    # MEMORY DIFF — what changed after a session
    # ─────────────────────────────────────────

    async def memory_diff(self, session_id: str) -> dict:
        """
        Returns a summary of what happened in a session and what new
        patterns emerged compared to prior sessions.

        Args:
            session_id: The session to analyse

        Returns:
            Dict with: summary, event_count, event_types, causal_depth,
                       has_errors, new_event_types, top_events

        Example:
            diff = await db.memory_diff("sess_abc")
            print(diff["summary"])
            # "Session with agent 'support-bot': 12 events over 45s."
            if diff["has_errors"]:
                print("Errors detected:", diff["new_event_types"])
        """
        return await self._get(f"/v1/memory/diff/{quote(session_id, safe='')}", {})

    # ─────────────────────────────────────────
    # FORGET — GDPR compliance
    # ─────────────────────────────────────────

    async def forget(self, filter_key: str, filter_value: str, field: str = "data") -> dict:
        """
        Delete all events where data[filter_key] == filter_value.
        Also removes vectors from the search index.

        Use this for GDPR right-to-erasure requests.

        Args:
            filter_key:   Field in event data to match (e.g. "user_id", "email")
            filter_value: Value to match (e.g. "user_123")
            field:        "data" (default) or "metadata"; erase_subject() uses
                          metadata.subject_id

        Returns:
            Dict with deleted_events count and confirmation message

        Example:
            result = await db.forget("user_id", "user_123")
            print(result["deleted_events"])  # e.g. 47
        """
        if field not in ("data", "metadata"):
            raise ValueError('field must be "data" or "metadata"')
        return await self._delete(
            "/v1/memory/forget",
            {"filter_key": filter_key, "filter_value": filter_value, "field": field},
        )

    # ─────────────────────────────────────────
    # AGENTS — list agents
    # ─────────────────────────────────────────

    async def agents(self) -> list[AgentInfo]:
        """List all agents in your project."""
        response = await self._get("/v1/agents", {})
        return [AgentInfo.from_dict(a) for a in response]

    # ─────────────────────────────────────────
    # BASELINE — behavioral baseline + drift signal
    # ─────────────────────────────────────────

    async def baseline(
        self,
        agent: str,
        recent_window: int = 50,
        window: str | None = None,
    ) -> dict:
        """
        Get the behavioral baseline for an agent (older drift score).

        For "what changed in the last 24h / 7d / 30d / 90d", use
        :meth:`behavior_change`: measured checks instead of a score.

        Splits this agent's sessions into two windows: the most recent N
        sessions (`recent`) and everything older (`baseline`). Returns
        event-type distribution, parent->child transition distribution,
        average session shape, and error rate for each window, plus a
        drift score (0 = identical, 1 = totally different) and the
        biggest behavioural changes between the two windows.

        Use this to answer "has this agent started behaving differently
        since I shipped v2?" before users notice.

        Args:
            agent:         Agent identifier
            recent_window: Number of most-recent sessions in the "recent"
                           window. Default 50.

        Returns:
            Dict with: status, sessions, recent_window, baseline, recent,
                       drift {score, verdict, biggest_changes, ...}

        Example:
            b = await db.baseline("support-bot")
            if b["drift"]["score"] > 0.15:
                print("Drift detected:", b["drift"]["biggest_changes"])
        """
        params: dict[str, Any] = {"recent_window": recent_window}
        if window:
            params["window"] = window
        return await self._get(
            f"/v1/agents/{agent}/baseline",
            params,
        )

    async def token_usage(
        self,
        agent: str,
        from_: str,
        to: str,
        granularity: str | None = None,
    ) -> dict:
        """Token usage and cost report for an agent over a date range."""
        params: dict[str, Any] = {"from": from_, "to": to}
        if granularity:
            params["granularity"] = granularity
        return await self._get(f"/v1/agents/{agent}/token-usage", params)

    async def token_optimization(
        self,
        agent: str,
        from_: str | None = None,
        to: str | None = None,
        granularity: str | None = None,
    ) -> dict:
        """Deterministic token optimization suggestions from real usage events."""
        params: dict[str, Any] = {}
        if from_:
            params["from"] = from_
        if to:
            params["to"] = to
        if granularity:
            params["granularity"] = granularity
        return await self._get(f"/v1/agents/{agent}/token-optimization", params)

    async def suggestions(
        self,
        agent: str,
        from_: str | None = None,
        to: str | None = None,
        refresh: bool = False,
    ) -> dict:
        """AI-generated improvement suggestions for an agent."""
        params: dict[str, Any] = {}
        if from_:
            params["from"] = from_
        if to:
            params["to"] = to
        if refresh:
            params["refresh"] = "true"
        return await self._get(f"/v1/agents/{agent}/suggestions", params)

    async def report(
        self,
        agent: str,
        from_: str,
        to: str,
        granularity: str | None = None,
    ) -> dict:
        """Consolidated date-ranged report for an agent."""
        params: dict[str, Any] = {"from": from_, "to": to}
        if granularity:
            params["granularity"] = granularity
        return await self._get(f"/v1/agents/{agent}/report", params)

    async def behavior_change(
        self,
        agent: str,
        window: str = "7d",
        from_: str | None = None,
        to: str | None = None,
        *,
        from_ts: str | None = None,
        to_ts: str | None = None,
    ) -> dict:
        """What changed in an agent's behavior, measured.

        Compares a period (``window``: ``"24h"``, ``"7d"``, ``"30d"``, ``"90d"``,
        or ``"custom"`` with ``from_`` and ``to``) with the period of the same
        length just before it. Returns ``checks``: error rate, share of each
        event type, transition and tool, a tool's error rate, events per
        session and session duration, each with the counts on both sides and
        the rule that flags it. No score: the same request returns the same
        answer. Presets end on a whole UTC hour (``to`` rounded down).

        Example:
            c = await db.behavior_change("support-bot", "7d")
            for check in c["checks"]:
                if check["flagged"]:
                    print(check["metric"], check["previous"]["value"], "->", check["current"]["value"])

        ``from_ts`` / ``to_ts`` are older names for ``from_`` / ``to``.
        """
        params: dict[str, Any] = {"window": window}
        start = from_ or from_ts
        end = to or to_ts
        if start:
            params["from"] = start
        if end:
            params["to"] = end
        return await self._get(f"/v1/agents/{agent}/behavior-change", params)

    # ─────────────────────────────────────────
    # CONTROLS — human review, suspend switch, changes, thresholds, people
    # ─────────────────────────────────────────

    @staticmethod
    def _seg(value: str) -> str:
        return quote(str(value), safe="")

    async def log_review(
        self,
        agent: str,
        decision_id: str,
        decision: str,
        reviewer: str,
        *,
        reason: str | None = None,
        session_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> LogResult:
        """
        Record that a person reviewed one of the agent's decisions (EU AI Act
        Art. 14, GDPR Art. 22(3)).

        ``decision`` is ``"approved"``, ``"overridden"`` or ``"rejected"``;
        ``reviewer`` is the person, as your own system names them. The review
        is a child of the decision, so ``why()`` and ``oversight()`` connect
        them, and ``report()`` shows the share of decisions reviewed.

        Example:
            d = await db.log("loan-agent", "decision", {"outcome": "decline"})
            await db.log_review("loan-agent", d.event_id, "overridden", "anna@bank.eu",
                                reason="income was misread")
        """
        if decision not in ("approved", "overridden", "rejected"):
            raise ValueError('decision must be "approved", "overridden" or "rejected"')
        if not reviewer or not str(reviewer).strip():
            raise ValueError("reviewer is required: name the person who reviewed")
        data: dict[str, Any] = {"decision": decision, "reviewer": reviewer}
        if reason:
            data["reason"] = reason
        return await self.log(
            agent=agent, event="review", data=data,
            parent_id=decision_id, session_id=session_id, metadata=metadata,
        )

    async def oversight(
        self,
        agent: str,
        from_: str | None = None,
        to: str | None = None,
        decision_events: list[str] | None = None,
    ) -> dict:
        """How the agent's decisions were reviewed: share reviewed and
        overridden, reviewers, time to review, decisions still unreviewed.
        ``decision_events`` are the event types that count as decisions
        (default ``["decision"]``). Default period: the last 30 days."""
        params: dict[str, Any] = {}
        if from_:
            params["from"] = from_
        if to:
            params["to"] = to
        if decision_events:
            params["decision_events"] = decision_events
        return await self._get(f"/v1/compliance/agents/{self._seg(agent)}/oversight", params)

    async def status(self, agent: str) -> dict:
        """Whether the agent is suspended, and by whom, when and why."""
        return await self._get(f"/v1/compliance/agents/{self._seg(agent)}/status", {})

    async def is_suspended(self, agent: str) -> bool:
        """True when the agent is suspended. Check before acting."""
        return bool((await self.status(agent)).get("suspended"))

    async def guard(self, agent: str) -> None:
        """
        Raise ``AgentSuspendedError`` if the agent is suspended: one line at
        the start of each task turns suspension into a real stop button
        (EU AI Act Art. 14(4)(e)).

        Example:
            await db.guard("loan-agent")   # raises while suspended
            decision = decide(application)
        """
        status = await self.status(agent)
        if status.get("suspended"):
            raise AgentSuspendedError(
                f"{agent} is suspended since {status.get('suspended_at')} by "
                f"{status.get('suspended_by')}: {status.get('reason')}",
                status=status,
            )

    async def suspend(self, agent: str, reason: str) -> dict:
        """Suspend the agent; recorded in its chain. Agents that call
        ``guard()`` or ``is_suspended()`` stop acting until ``resume()``.
        On ZizkaDB Cloud a signed-in person does this in the dashboard."""
        return await self._post(f"/v1/compliance/agents/{self._seg(agent)}/suspend", {"reason": reason})

    async def resume(self, agent: str, reason: str) -> dict:
        """Lift the suspension; recorded in the agent's chain."""
        return await self._post(f"/v1/compliance/agents/{self._seg(agent)}/resume", {"reason": reason})

    async def log_change(
        self,
        agent: str,
        version: str,
        summary: str,
        *,
        model: str | None = None,
        prompt: str | None = None,
        prompt_sha256: str | None = None,
        tools: list[str] | None = None,
        config: dict[str, Any] | None = None,
        tested: str | None = None,
        approved_by: str | None = None,
    ) -> dict:
        """
        Register a new version of the agent in the change register: what
        changed, how it was tested and who approved it (DORA Art. 9(4)(e),
        EU AI Act Annex IV). Each version is registered once.

        Pass ``prompt`` to record its SHA-256 (computed here; the prompt
        itself is not sent). Log events with the same ``agent_version``
        (``ZizkaDB(agent_version=...)``) so reports split by version.

        Example:
            await db.log_change("loan-agent", "2.4", "Moved to a newer model",
                                model="model-b", prompt=SYSTEM_PROMPT,
                                tested="eval suite 212/215", approved_by="head of credit")
        """
        if prompt is not None:
            prompt_sha256 = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
        body: dict[str, Any] = {
            "version": version, "summary": summary, "model": model,
            "prompt_sha256": prompt_sha256, "tools": list(tools or []),
            "config": dict(config or {}), "tested": tested, "approved_by": approved_by,
        }
        return await self._post(f"/v1/compliance/agents/{self._seg(agent)}/changes", body)

    async def changes(self, agent: str) -> dict:
        """The change register, and every agent_version seen in events
        (with whether it is registered)."""
        return await self._get(f"/v1/compliance/agents/{self._seg(agent)}/changes", {})

    async def set_threshold(
        self,
        agent: str,
        check: str,
        min_pass_pct: float,
        *,
        min_samples: int = 30,
        note: str | None = None,
    ) -> dict:
        """
        Declare the minimum pass rate a check must reach (EU AI Act Art. 9(8),
        15). Recorded in the agent's chain before the results it is measured
        on. ``report()`` health turns to error while the check is below it.
        On ZizkaDB Cloud a signed-in person does this in the dashboard.

        Example:
            await db.set_threshold("loan-agent", "cites_source", 95, min_samples=50)
        """
        body = {"min_pass_pct": min_pass_pct, "min_samples": min_samples, "note": note}
        return await self._put(
            f"/v1/compliance/agents/{self._seg(agent)}/thresholds/{self._seg(check)}", body,
        )

    async def accuracy(
        self,
        agent: str,
        from_: str | None = None,
        to: str | None = None,
        group_by: str = "group",
    ) -> dict:
        """Each check's pass rate against its declared threshold, overall and
        split by ``data[group_by]`` of the check results. Default period: the
        last 30 days."""
        params: dict[str, Any] = {"group_by": group_by}
        if from_:
            params["from"] = from_
        if to:
            params["to"] = to
        return await self._get(f"/v1/compliance/agents/{self._seg(agent)}/accuracy", params)

    async def export_subject(self, subject_id: str) -> dict:
        """
        Everything recorded about one person (GDPR Art. 15, 20): the events
        logged with ``metadata={"subject_id": ...}``, each with its checksum
        and chain hash.

        Example:
            await db.log("loan-agent", "decision", {...}, metadata={"subject_id": "cust-42"})
            export = await db.export_subject("cust-42")
        """
        return await self._get(f"/v1/compliance/subjects/{self._seg(subject_id)}/export", {})

    async def erase_subject(self, subject_id: str) -> dict:
        """
        Erase every event linked to ``metadata.subject_id`` (GDPR Art. 17).
        Each leaves a content-free tombstone and a receipt, so the chain
        still verifies.
        """
        return await self.forget("subject_id", subject_id, field="metadata")

    # ─────────────────────────────────────────
    # HTTP HELPERS
    # ─────────────────────────────────────────

    def _headers(self) -> dict:
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    async def _get_client(self) -> httpx.AsyncClient:
        # Pooled connections belong to the event loop that opened them. LangChain
        # and CrewAI run some callbacks in another thread's loop: those calls get
        # a client of their own, which the caller closes.
        if self._client and self._client_loop in (None, _running_loop()):
            return self._client
        return httpx.AsyncClient(
            base_url=self._base_url,
            headers=self._headers(),
            timeout=self._timeout,
        )

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict | None = None,
        params: dict | None = None,
    ) -> Any:
        """Single entry point for every HTTP call.

        Handles client lifecycle, connection errors, and response mapping so the
        verb helpers (_post/_get/_delete) stay one line each.
        """
        client = await self._get_client()
        try:
            resp = await client.request(method, path, json=json, params=params)
            return self._handle(resp)
        except httpx.TransportError as e:
            raise self._network_error(e) from e
        finally:
            if client is not self._client:
                await client.aclose()

    def _network_error(self, e: httpx.TransportError) -> ZizkaDBError:
        """The server did not answer: refused, dropped or timed out."""
        if isinstance(e, httpx.TimeoutException):
            return ZizkaDBError(
                f"Request to ZizkaDB at {self._base_url} timed out ({type(e).__name__})"
            )
        reason = str(e) or type(e).__name__
        if isinstance(e, httpx.ConnectError):
            return ZizkaDBError(f"Could not connect to ZizkaDB at {self._base_url}: {reason}")
        return ZizkaDBError(f"Connection to ZizkaDB at {self._base_url} failed: {reason}")

    async def _maybe_sign(self, body: dict, **content: Any) -> None:
        """Register the agent's public key (once) and sign the event. Best-effort:
        any failure logs a warning and the event is sent unsigned."""
        if self._signer is None:
            return
        try:
            await self._ensure_agent_key(content["agent"])
            body["signature"] = self._signer.sign_event(**content)
        except Exception as exc:  # never let signing break logging
            logger.warning("ZizkaDB event signing skipped: %s", exc)

    async def _ensure_agent_key(self, agent: str) -> None:
        if agent in self._registered_agents:
            return
        await self._put(f"/v1/agents/{agent}/signing-key", {"public_key": self._signer.public_key_b64()})
        self._registered_agents.add(agent)

    async def _post(self, path: str, body: dict) -> dict:
        return await self._request("POST", path, json=body)

    async def _get(self, path: str, params: dict) -> Any:
        return await self._request("GET", path, params=params)

    async def _delete(self, path: str, body: dict) -> Any:
        return await self._request("DELETE", path, json=body)

    async def _put(self, path: str, body: dict) -> Any:
        return await self._request("PUT", path, json=body)

    def _auth_error_message(self, resp: httpx.Response) -> str:
        """Build a clear 401 message tailored to cloud vs self-hosted.

        A hardcoded "go to db.zizka.ai/dashboard" is wrong (and confusing) for a
        self-hoster whose keys live on their own instance, so point them at the
        right place and surface the server's own guidance when it sends any.
        """
        try:
            detail = resp.json().get("detail")
            # FastAPI sends a list for validation errors — only inline plain strings.
            server_detail = detail if isinstance(detail, str) else None
        except Exception:
            server_detail = None

        if self._base_url == CLOUD_HOST:
            base = "Invalid API key. Create an agent at db.zizka.ai/dashboard and copy its key."
        else:
            base = (
                f"Invalid API key for the ZizkaDB instance at {self._base_url}. "
                "Use a key generated by that instance."
            )

        if server_detail and server_detail not in base:
            return f"{base}\nServer: {server_detail}"
        return base

    def _handle(self, resp: httpx.Response) -> Any:
        if resp.status_code == 401:
            raise AuthError(self._auth_error_message(resp), status_code=401)
        if resp.status_code == 403:
            try:
                detail = resp.json().get("detail", resp.text)
            except Exception:
                detail = resp.text
            raise AgentScopeError(
                f"Agent mismatch (403): {detail}",
                status_code=403,
            )
        if resp.status_code == 404:
            raise NotFoundError("Resource not found", status_code=404)
        if resp.status_code == 429:
            raise RateLimitError("Rate limit exceeded", status_code=429)
        if resp.status_code >= 400:
            try:
                detail = resp.json().get("detail", resp.text)
            except Exception:
                detail = resp.text
            raise ZizkaDBError(
                f"ZizkaDB error ({resp.status_code}): {detail}",
                status_code=resp.status_code,
            )
        return resp.json()
