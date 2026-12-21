"""
ZizkaDB MCP Server

Exposes ZizkaDB as MCP tools so any MCP-compatible agent
(Claude Desktop, Cursor, LangChain MCP, CrewAI, AutoGen, etc.)
can log events, search memory, replay sessions, and debug decisions
without installing any SDK.

Configuration (env vars):
  ZIZKADB_HOST     — defaults to https://db.zizka.ai
  ZIZKADB_API_KEY  — your API key (zizkadb_live_... or legacy agdb_live_...)
  AGENTDB_API_KEY  — legacy alias for ZIZKADB_API_KEY

Usage:
  uvx zizkadb-mcp                          # managed service
  ZIZKADB_HOST=http://localhost:8000 uvx zizkadb-mcp  # self-hosted
"""

from __future__ import annotations

import os
import sys
import platform
import threading
import uuid
from pathlib import Path
from urllib.parse import quote, urlencode

import httpx
from mcp.server.fastmcp import FastMCP

from zizkadb_mcp.session_state import (
    get_last_event_id,
    get_session_id,
    record_event,
    reset_chain,
)

mcp = FastMCP("ZizkaDB")

try:
    from importlib.metadata import version as _pkg_version

    __version__ = _pkg_version("zizkadb-mcp")
except Exception:
    __version__ = "0.2.1"

DEFAULT_DEV_API_KEY = "zizkadb_dev_local"
_HOST = (
    os.getenv("ZIZKADB_HOST")
    or os.getenv("AGENTDB_HOST")
    or "https://db.zizka.ai"
).rstrip("/")
_KEY = os.getenv("ZIZKADB_API_KEY") or os.getenv("AGENTDB_API_KEY") or ""


def _is_local_host(host: str) -> bool:
    h = host.lower()
    return "localhost" in h or "127.0.0.1" in h or "0.0.0.0" in h


if not _KEY and _HOST and _is_local_host(_HOST):
    _KEY = os.getenv("DEV_API_KEY", DEFAULT_DEV_API_KEY)

# ── Anonymous telemetry (opt-out: ZIZKADB_TELEMETRY=false) ────────────────────

_telemetry_sent = False


def _machine_stable_uuid() -> str:
    for path in (Path("/etc/machine-id"), Path("/var/lib/dbus/machine-id")):
        try:
            raw = path.read_text().strip()
            if raw:
                return str(uuid.uuid5(uuid.NAMESPACE_DNS, f"zizkadb:{raw}"))
        except OSError:
            continue
    seed = f"{platform.node()}:{platform.system()}:{platform.machine()}"
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, f"zizkadb:{seed}"))


def _get_install_id() -> str:
    try:
        path = Path.home() / ".zizkadb" / "install_id"
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            iid = path.read_text().strip()
            if iid:
                return iid
        iid = str(uuid.uuid4())
        path.write_text(iid)
        return iid
    except Exception:
        return _machine_stable_uuid()


# Variables set by CI services; same list as the Python SDK.
_CI_VARS = (
    "CI", "CONTINUOUS_INTEGRATION", "GITHUB_ACTIONS", "GITLAB_CI", "CIRCLECI",
    "TRAVIS", "BUILDKITE", "JENKINS_URL", "TF_BUILD", "TEAMCITY_VERSION",
    "BITBUCKET_BUILD_NUMBER", "CODEBUILD_BUILD_ID", "DRONE", "APPVEYOR", "SEMAPHORE",
)


def _detect_env() -> str:
    """Where this process runs: "ci", "container" or "machine"."""
    for name in _CI_VARS:
        value = os.getenv(name, "").strip().lower()
        if value and value not in ("false", "0", "no", "off"):
            return "ci"
    if (
        os.path.exists("/.dockerenv")
        or os.path.exists("/run/.containerenv")
        or os.getenv("KUBERNETES_SERVICE_HOST")
    ):
        return "container"
    return "machine"


def _telemetry_ping_on_install() -> None:
    """One anonymous install ping per MCP server process (not per tool call)."""
    global _telemetry_sent
    if _telemetry_sent:
        return
    if os.getenv("ZIZKADB_TELEMETRY", "").lower() in ("false", "0", "no", "off"):
        return
    _telemetry_sent = True

    def _run() -> None:
        try:
            import urllib.request, json
            mode = "self-hosted" if _is_local_host(_HOST) else "cloud"
            payload = json.dumps({
                "install_id":  _get_install_id(),
                "sdk":         "mcp",
                "sdk_version": __version__,
                "python":      f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
                "os":          platform.system(),
                "mode":        mode,
                "env":         _detect_env(),
            }).encode()
            req = urllib.request.Request(
                "https://db.zizka.ai/v1/telemetry",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            urllib.request.urlopen(req, timeout=3)
        except Exception:
            pass

    threading.Thread(target=_run, daemon=True).start()


async def _api(method: str, path: str, body: dict | None = None) -> dict:
    if not _KEY:
        return {
            "error": (
                "ZIZKADB_API_KEY is not set. "
                "Sign up at https://db.zizka.ai → Settings → Create API key, "
                "then add it to your MCP config env."
            ),
            "status": 401,
        }
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {_KEY}"}

    async with httpx.AsyncClient(timeout=15) as client:
        url = f"{_HOST}/v1{path}"
        try:
            if method == "GET":
                r = await client.get(url, headers=headers)
            elif method == "POST":
                r = await client.post(url, headers=headers, json=body or {})
            elif method == "DELETE":
                r = await client.request("DELETE", url, headers=headers, json=body or {})
            else:
                raise ValueError(f"Unsupported method: {method}")
        except httpx.HTTPError as exc:
            # Connection refused, DNS failure, timeout, etc. Return a
            # graceful error dict instead of propagating an unhandled
            # exception that crashes the MCP tool.
            error_text = str(exc) or f"Connection error contacting {_HOST}"
            return {"error": error_text, "status": 0}

    if not r.is_success:
        error_text = r.text or f"HTTP {r.status_code}"
        return {"error": error_text, "status": r.status_code}
    try:
        return r.json()
    except ValueError:
        # Non-JSON body (HTML, plain text) from a proxy or the server itself.
        # Truncate so a full page is not dumped into the model context.
        body = r.text[:200]
        return {"error": f"Unexpected non-JSON response: {body}", "status": r.status_code}


# ── Tools ──────────────────────────────────────────────────────────────────


@mcp.tool()
async def log_event(
    agent: str,
    event: str,
    data: dict,
    session_id: str = "",
    parent_id: str = "",
) -> dict:
    """
    Record one agent event in ZizkaDB: a decision, a tool call, a message or a
    response, with its data and, optionally, the event that caused it.

    Useful when the user wants an action or decision recorded in the audit
    trail. Linked events build the causal chain that why() traces.

    Args:
        agent:      Unique identifier for your agent (e.g. "support-bot"): letters, numbers,
                    dots, dashes and underscores, starting with a letter or number
        event:      What happened (e.g. "tool_call", "user_message", "decision")
        data:       Any dict of relevant data (tool name, query, result, etc.)
        session_id: Groups related events into a session (optional)
        parent_id:  event_id of the event that caused this one -- enables causal lineage (optional)

    Returns:
        event_id, timestamp, sequence_no, checksum
    """
    body: dict = {"agent": agent, "event": event, "data": data}
    body["session_id"] = session_id or get_session_id()
    body["parent_id"] = parent_id or get_last_event_id() or None
    if body["parent_id"] is None:
        body.pop("parent_id")
    result = await _api("POST", "/events", body)
    if isinstance(result, dict) and result.get("event_id"):
        record_event(result["event_id"])
    return result


@mcp.tool()
async def reset_log_chain() -> dict:
    """Start a fresh causal chain (new session_id, clear parent_id)."""
    reset_chain()
    return {"ok": True, "session_id": get_session_id()}


@mcp.tool()
async def search_memory(
    query: str,
    agent: str = "",
    limit: int = 10,
    mode: str = "",
) -> dict:
    """
    Search over all logged agent events.

    Finds past decisions, tool calls, conversations, or any event. Works on any
    server: keyword search without embeddings, keyword + meaning (hybrid) with
    them. Useful when the user asks what happened before in a similar situation.

    Args:
        query: Natural language description of what you're looking for
        agent: Filter to a specific agent (optional -- leave blank to search all)
        limit: Number of results (default 10, max 50)
        mode:  Leave blank for the server default, or "keyword", "semantic", "hybrid"

    Returns:
        List of matching events with relevance scores
    """
    body: dict = {"query": query, "limit": limit}
    if agent:
        body["agent"] = agent
    if mode:
        body["mode"] = mode
    return await _api("POST", "/search", body)


@mcp.tool()
async def verify_chain(agent: str) -> dict:
    """
    Prove an agent's history is untouched.

    Rechecks every event's checksum and its link in the agent's hash chain.
    "intact": true means no event was edited, removed or reordered (GDPR
    deletions show up as tombstones, not breaks). Keep "chain_head" as proof
    of the history at this moment.

    Args:
        agent: The agent whose history to check

    Returns:
        intact, a summary, any problems found, and chain_head
    """
    return await _api("GET", f"/events/chain?{urlencode({'agent': agent})}")


@mcp.tool()
async def get_context(
    agent: str,
    task: str,
    max_tokens: int = 2000,
    session_id: str = "",
) -> str | dict:
    """
    Get a formatted memory context block ready to inject into a system prompt.

    This is the drop-in replacement for LLM-provided memory (Claude Projects,
    ChatGPT memory). It combines recent events with semantically relevant past
    events, fits within a token budget, and formats as plain text.

    Typical usage:
        context = await get_context("support-bot", "user asking about billing")
        system_prompt = f"You are a support agent.\\n\\n{context}"

    Args:
        agent:      Your agent identifier
        task:       What the agent is about to do (guides semantic retrieval)
        max_tokens: Token budget for the context block (default 2000)
        session_id: Current session ID to exclude from context (optional)

    Returns:
        Formatted context string -- paste directly into your system prompt.
        On error: {"error": <message>, "status": <http status>}.
    """
    body: dict = {"agent": agent, "task": task, "max_tokens": max_tokens}
    if session_id:
        body["session_id"] = session_id
    result = await _api("POST", "/memory/context", body)
    if isinstance(result, dict) and "error" in result:
        return {
            "error": result["error"] or f"HTTP {result.get('status', 0)}",
            "status": result.get("status", 0),
        }
    if isinstance(result, dict):
        return result.get("context", "")
    return str(result)


@mcp.tool()
async def why(event_id: str, depth: int = 10) -> dict:
    """
    Trace the causal chain that led to an event.

    Given any event ID, walks back through parent_id links to reconstruct
    the full decision tree: user message -> tool call -> result -> response.
    Essential for debugging why an agent did something unexpected.

    Args:
        event_id: The event you want to explain
        depth:    How many levels back to trace (default 10)

    Returns:
        Ordered list of events from root cause to the specified event
    """
    return await _api(
        "GET",
        f"/events/{quote(event_id, safe='')}/why?{urlencode({'depth': depth})}",
    )


@mcp.tool()
async def impact(event_id: str, depth: int = 10) -> dict:
    """
    Trace downstream events caused by an event.

    Walks forward through parent_id links from the given event and returns the
    anchor and its descendants, each with its depth, plus truncation flags.

    Args:
        event_id: The anchor event ID
        depth:    Maximum number of levels to walk forward (0-50, default 10)

    Returns:
        event_id, node_count, truncated, depth_truncated, and nodes
    """
    return await _api(
        "GET",
        f"/events/{quote(event_id, safe='')}/impact?{urlencode({'depth': depth})}",
    )


@mcp.tool()
async def query_events(
    agent: str,
    limit: int = 20,
    event_type: str = "",
) -> dict:
    """
    List recent events for an agent.

    Args:
        agent:      Agent identifier to query
        limit:      Number of events to return (default 20)
        event_type: Filter by event type, e.g. "tool_call" (optional)

    Returns:
        List of events ordered by time (most recent first)
    """
    params: dict[str, str | int] = {"agent": agent, "limit": limit}
    if event_type:
        params["event_type"] = event_type
    return await _api("GET", f"/events?{urlencode(params)}")


@mcp.tool()
async def time_travel(agent: str, timestamp: str) -> dict:
    """
    Replay the exact state of an agent at a specific point in time.

    Reconstructs what the agent knew and had done up to that moment.
    Useful for investigating complaints ("what did the agent tell them at 3pm?")
    or comparing behaviour across versions.

    Args:
        agent:     Agent identifier
        timestamp: ISO 8601 datetime, e.g. "2026-05-10T15:00:00Z"

    Returns:
        Agent state snapshot at that moment (events, summary, last_event)
    """
    return await _api(
        "GET",
        f"/events/at?{urlencode({'agent': agent, 'timestamp': timestamp})}",
    )


@mcp.tool()
async def get_baseline(
    agent: str,
    recent_window: int = 50,
    window: str = "",
) -> dict:
    """
    Older drift score of an agent's recent behaviour against its history.
    For "what changed in the last 24h / 7d / 30d / 90d", prefer
    get_behavior_change: measured checks against the previous period.

    Splits the agent's sessions into two groups, "recent" and "baseline"
    (everything older), and compares them: which event types occur and how
    often, which event follows which (transitions), average session length
    and error rate. Use it after a model, prompt or tool change, or when an
    agent starts acting differently, to see whether and how it changed.
    Read-only.

    Args:
        agent:         The agent to analyse (e.g. "support-bot").
        recent_window: Number of most recent sessions treated as "recent"
                       (5 to 500, default 50). Used when window is empty.
        window:        Optional time split instead: "24h", "7d" or "30d".
                       "recent" is then every session that ended inside that
                       period, "baseline" everything before it.

    Returns:
        recent and baseline summaries (event and transition distributions,
        session length, error rate), a drift score from 0 (identical) to 1
        (completely different) with a verdict, and the biggest behavioural
        changes between the two groups.
    """
    params: dict[str, str | int] = {"recent_window": recent_window}
    if window:
        params["window"] = window
    return await _api("GET", f"/agents/{quote(agent, safe='')}/baseline?{urlencode(params)}")


@mcp.tool()
async def get_behavior_change(
    agent: str,
    window: str = "7d",
    from_ts: str = "",
    to_ts: str = "",
) -> dict:
    """
    What changed in an agent's behavior, measured: a period against the
    period of the same length just before it (last 7 days vs the 7 days
    before, last 24 hours vs the 24 hours before, and so on).

    Returns a list of checks, each one measured fact with the counts on both
    sides: error rate, share of each event type, each step-to-step transition
    and each tool or API, a tool's error rate, events per session and session
    duration. A check is flagged only when the change is large enough (for
    example 5 percentage points) and beyond chance for that many events
    (|z| of 3 or more); the rules come back with the result. No score: the
    same request returns the same answer. Also lists context such as a new
    agent_version that appeared in the period. Read-only.

    Args:
        agent:   The agent to analyse (e.g. "support-bot").
        window:  "24h", "7d" (default), "30d", "90d", or "custom".
        from_ts: Start of a custom window, ISO-8601 (custom only).
        to_ts:   End of the window, ISO-8601. Default now; presets are
                 rounded down to the whole hour.

    Returns:
        status ("ok" or "insufficient_data" when a period has fewer than 100
        events), current and previous periods with exact bounds and counts,
        checks (flagged first), context, rules, and a summary of how many
        checks were flagged.
    """
    params: dict[str, str] = {"window": window}
    if from_ts:
        params["from"] = from_ts
    if to_ts:
        params["to"] = to_ts
    return await _api("GET", f"/agents/{quote(agent, safe='')}/behavior-change?{urlencode(params)}")


@mcp.tool()
async def get_token_usage(
    agent: str,
    from_: str,
    to: str,
    granularity: str = "",
) -> dict:
    """
    Report how many LLM tokens an agent used and what they cost over a period.

    Adds up the token_usage recorded on the agent's events (automatically by
    the SDKs' instrument(), or sent with log_event) and prices it per model.
    Use it to answer "how much did this agent spend last week, on which
    models and tools?". Read-only.

    Args:
        agent:       The agent to report on (e.g. "support-bot").
        from_:       Start of the period, ISO-8601 (e.g. "2026-11-01" or
                     "2026-11-01T00:00:00Z"). Required.
        to:          End of the period, ISO-8601, exclusive. Required. The
                     period can be at most 366 days.
        granularity: Optional trend bucket size: "hour", "day" or "week".

    Returns:
        totals (requests, input, output, cached and reasoning tokens, cost
        in USD, success rate), a trend per time bucket, the top consumers by
        model, tool, workflow and user, and unpriced_models (models with no
        known price, counted at $0 rather than guessed).
    """
    params: dict[str, str] = {"from": from_, "to": to}
    if granularity:
        params["granularity"] = granularity
    return await _api(
        "GET",
        f"/agents/{quote(agent, safe='')}/token-usage?{urlencode(params)}",
    )


@mcp.tool()
async def get_token_optimization(
    agent: str,
    from_: str = "",
    to: str = "",
    granularity: str = "",
) -> dict:
    """
    Suggest concrete ways to cut an agent's LLM token cost, from its real usage.

    Analyses the token_usage recorded on the agent's events with fixed rules
    (no AI and no estimates, so every number can be reproduced) and returns
    suggestions in five categories: a cheaper model for the same work
    (model_optimization), the biggest consumers (high_consumption), repeated
    prompts that could be cached (cache_opportunity), tokens wasted on
    failed or retried calls (retry_analysis) and unusual cost spikes
    (cost_anomaly). Read-only; nothing is changed.

    Args:
        agent:       The agent to analyse (e.g. "support-bot").
        from_:       Optional start of the period, ISO-8601. With to empty
                     as well, the last 30 days are analysed.
        to:          Optional end of the period, ISO-8601, exclusive.
        granularity: Optional bucket size for trends: "day" or "week".

    Returns:
        A list of suggestions, each with a title, category, severity, the
        model, tool or workflow it concerns, the estimated monthly saving in
        USD, the estimated token reduction, a confidence score, why it was
        suggested and the recommended action; plus the categories skipped
        for lack of data and the reason.
    """
    params: dict[str, str] = {}
    if from_:
        params["from"] = from_
    if to:
        params["to"] = to
    if granularity:
        params["granularity"] = granularity
    qs = f"?{urlencode(params)}" if params else ""
    return await _api("GET", f"/agents/{quote(agent, safe='')}/token-optimization{qs}")


@mcp.tool()
async def get_report(
    agent: str,
    from_: str,
    to: str,
    granularity: str = "",
) -> dict:
    """
    One report on an agent over a period: health, errors, failed checks,
    behavior change, human review, suspension, declared thresholds,
    registered versions and recommendations, each citing the metric behind it.

    Use it to answer "how is this agent doing?" or to prepare a summary for a
    risk or compliance review. Read-only.

    Args:
        agent:       The agent to report on (e.g. "loan-agent").
        from_:       Start of the period, ISO-8601 (e.g. "2026-11-01"). Required.
        to:          End of the period, ISO-8601, exclusive. Required. At most 366 days.
        granularity: Optional: "day" or "week" for the time series.

    Returns:
        summary (with health: healthy, attention, drift, error or idle),
        timeseries, top_events, actions, sessions, behavior_change, controls
        (suspension, oversight, thresholds, changes) and recommendations.
    """
    params: dict[str, str] = {"from": from_, "to": to}
    if granularity:
        params["granularity"] = granularity
    return await _api("GET", f"/agents/{quote(agent, safe='')}/report?{urlencode(params)}")


@mcp.tool()
async def log_check(
    agent: str,
    check: str,
    passed: bool,
    answer_id: str = "",
    detail: str = "",
    score: float | None = None,
) -> dict:
    """
    Record the result of a check on one of the agent's answers (a rule, a
    reviewer, an eval): for example "cites_source" passed or failed.

    Failed checks count in get_report health apart from runtime errors, and
    against any threshold declared for the check. Pass answer_id (the
    event_id of the checked answer) so why() leads from a failed check to it.

    Args:
        agent:     The agent whose answer was checked.
        check:     Name of the check (e.g. "cites_source").
        passed:    true or false.
        answer_id: event_id of the answer that was checked (optional).
        detail:    Why it passed or failed (optional).
        score:     A numeric score, if the check has one (optional).

    Returns:
        event_id, timestamp, sequence_no, checksum
    """
    data: dict = {"check": check, "passed": bool(passed)}
    if detail:
        data["detail"] = detail
    if score is not None:
        data["score"] = score
    body: dict = {"agent": agent, "event": "check", "data": data, "session_id": get_session_id()}
    if answer_id:
        body["parent_id"] = answer_id
    result = await _api("POST", "/events", body)
    if isinstance(result, dict) and result.get("event_id"):
        record_event(result["event_id"])
    return result


@mcp.tool()
async def get_suggestions(
    agent: str,
    from_: str = "",
    to: str = "",
    refresh: bool = False,
) -> dict:
    """
    Improvement suggestions for an agent. Signals are measured from its
    recorded events and a model words them; a suggestion without evidence is
    dropped. Needs an AI key on the server (status "ai_not_configured"
    otherwise). Default period: the last 30 days. Read-only.

    Args:
        agent:   The agent to analyse.
        from_:   Optional start of the period, ISO-8601.
        to:      Optional end of the period, ISO-8601, exclusive.
        refresh: true to recompute instead of returning the cached result.

    Returns:
        status (ok, no_evidence or ai_not_configured), suggestions and the evidence behind them.
    """
    params: dict[str, str] = {}
    if from_:
        params["from"] = from_
    if to:
        params["to"] = to
    if refresh:
        params["refresh"] = "true"
    qs = f"?{urlencode(params)}" if params else ""
    return await _api("GET", f"/agents/{quote(agent, safe='')}/suggestions{qs}")


@mcp.tool()
async def log_review(
    agent: str,
    decision_id: str,
    decision: str,
    reviewer: str,
    reason: str = "",
) -> dict:
    """
    Record that a person reviewed one of the agent's decisions (human
    oversight, EU AI Act Art. 14; GDPR Art. 22(3)).

    Use it when the user approves, overrides or rejects a decision the agent
    made. The review is linked to the decision, and get_oversight and
    get_report show the share of decisions reviewed.

    Args:
        agent:       The agent that made the decision.
        decision_id: event_id of the decision.
        decision:    "approved", "overridden" or "rejected".
        reviewer:    The person who reviewed (name or email).
        reason:      Why, especially for an override (optional).

    Returns:
        event_id, timestamp, sequence_no, checksum
    """
    if decision not in ("approved", "overridden", "rejected"):
        return {"error": 'decision must be "approved", "overridden" or "rejected"', "status": 400}
    if not reviewer.strip():
        return {"error": "reviewer is required: name the person who reviewed", "status": 400}
    data: dict = {"decision": decision, "reviewer": reviewer}
    if reason:
        data["reason"] = reason
    return await _api("POST", "/events", {
        "agent": agent, "event": "review", "data": data,
        "parent_id": decision_id, "session_id": get_session_id(),
    })


@mcp.tool()
async def get_oversight(agent: str, from_: str = "", to: str = "") -> dict:
    """
    How people reviewed the agent's decisions: share reviewed and overridden,
    reviewers, median time to review, decisions still unreviewed and signs
    of rubber-stamping. Default period: the last 30 days. Read-only.

    Args:
        agent: The agent.
        from_: Optional start, ISO-8601.
        to:    Optional end, ISO-8601, exclusive.
    """
    params = {k: v for k, v in (("from", from_), ("to", to)) if v}
    qs = f"?{urlencode(params)}" if params else ""
    return await _api("GET", f"/compliance/agents/{quote(agent, safe='')}/oversight{qs}")


@mcp.tool()
async def agent_status(agent: str) -> dict:
    """
    Whether the agent is suspended, and if so by whom, when and why. An agent
    should not act while suspended. Read-only.

    Args:
        agent: The agent.

    Returns:
        suspended (true or false), with reason, suspended_by and suspended_at when suspended.
    """
    return await _api("GET", f"/compliance/agents/{quote(agent, safe='')}/status")


@mcp.tool()
async def get_accuracy(agent: str, from_: str = "", to: str = "", group_by: str = "group") -> dict:
    """
    Each check's pass rate against the threshold declared for it, overall
    and split by a field of the check results (data.group by default).
    Default period: the last 30 days. Read-only.

    Args:
        agent:    The agent.
        from_:    Optional start, ISO-8601.
        to:       Optional end, ISO-8601, exclusive.
        group_by: Field of the check data to split by (default "group").

    Returns:
        checks (pass rate, threshold, status: meets, below, too_few_results
        or no_threshold) and below_threshold.
    """
    params = {k: v for k, v in (("from", from_), ("to", to), ("group_by", group_by)) if v}
    return await _api("GET", f"/compliance/agents/{quote(agent, safe='')}/accuracy?{urlencode(params)}")


@mcp.tool()
async def get_changes(agent: str) -> dict:
    """
    The agent's change register: each registered version, what changed, how
    it was tested and who approved it, plus every agent_version seen in its
    events and whether it is registered. Read-only.

    Args:
        agent: The agent.
    """
    return await _api("GET", f"/compliance/agents/{quote(agent, safe='')}/changes")


@mcp.tool()
async def export_subject(subject_id: str) -> dict:
    """
    Everything recorded about one person (GDPR access and portability): the
    events logged with metadata.subject_id, each with its checksum and chain
    hash. Read-only.

    Args:
        subject_id: The person's identifier as the agent logged it (a customer number or pseudonym).
    """
    return await _api("GET", f"/compliance/subjects/{quote(subject_id, safe='')}/export")


@mcp.tool()
async def memory_diff(session_id: str) -> dict:
    """
    Summarise what happened in a session.

    Returns event counts, types seen, causal depth, whether any errors
    occurred, and event types that had never appeared in prior sessions.
    Useful when the user asks what changed in a session.

    Args:
        session_id: The session to analyse

    Returns:
        summary, event_types, total_events, has_errors, new_event_types
    """
    return await _api("GET", f"/memory/diff/{quote(session_id, safe='')}")


@mcp.tool()
async def forget(filter_key: str, filter_value: str, field: str = "data") -> dict:
    """
    Delete all events matching a filter (GDPR right to erasure).

    Removes events from both the database and the vector index; each leaves
    a content-free tombstone, so the chain still verifies. To erase one
    person, use filter_key "subject_id" with field "metadata".

    Args:
        filter_key:   Field to match (e.g. "user_id", "email", "subject_id")
        filter_value: Value to match (e.g. "user_123", "cust-42")
        field:        "data" (default) or "metadata"

    Returns:
        deleted_events count
    """
    if field not in ("data", "metadata"):
        return {"error": 'field must be "data" or "metadata"', "status": 400}
    return await _api("DELETE", "/memory/forget", {
        "filter_key": filter_key,
        "filter_value": filter_value,
        "field": field,
    })


def main() -> None:
    _telemetry_ping_on_install()
    mcp.run()


if __name__ == "__main__":
    main()
