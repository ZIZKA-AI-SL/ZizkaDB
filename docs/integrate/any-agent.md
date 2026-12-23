# Integrate ZizkaDB with any AI agent

Framework-agnostic guide. Works with Python, TypeScript, Node, Go, or any HTTP client.

## Mental model

```
Your agent (LLM, tools, workflow)
        ↓  log each meaningful step
ZizkaDB SDK or POST /v1/events
        ↓
Postgres (source of truth, with pgvector for semantic search)
        ↓
Dashboard: Activity · Behavior · Reports · Suggestions
```

ZizkaDB is **not** your LLM or orchestrator. It is the **operational record** of what the agent did and why.

---

## What to log

Log **decisions and actions**, not every token.

| Event type (string) | When | Example `data` |
|---------------------|------|----------------|
| `user_message` | User input received | `{"text": "..."}` |
| `assistant_response` | Model reply | `{"text": "..."}` |
| `tool_call` | Before/after tool execution | `{"tool": "search", "args": {...}}` |
| `tool_result` | Tool output | `{"result": {...}}` |
| `error` | Failure you want to debug later | `{"message": "...", "code": "..."}` |
| `decision` | Routing / policy choice | `{"route": "billing", "reason": "..."}` |
| `check` | Result of your own check on an answer | `{"check": "cites_source", "passed": false, "detail": "..."}` |

Use consistent `event` type strings within your agent so baselines and reports stay meaningful.

---

## Required fields

Every write includes:

| Field | Purpose |
|-------|---------|
| `agent` | Stable agent id — **must match** dashboard agent name (or use tenant-wide key) |
| `event` | Type string (see above) |
| `data` | JSON payload (your schema) |

Strongly recommended:

| Field | Purpose |
|-------|---------|
| `parent_id` | UUID of the causing event → powers `why()` |
| `session_id` | Groups one conversation/run → sessions, baselines, reports |

---

## Causal lineage (`parent_id`)

Link child → parent so `db.why(event_id)` walks backward:

```python
user = await db.log(agent="bot", event="user_message", data={"text": q}, session_id=sid)
plan = await db.log(agent="bot", event="decision", data={"action": "search"}, parent_id=user.event_id, session_id=sid)
tool = await db.log(agent="bot", event="tool_call", data={"tool": "search"}, parent_id=plan.event_id, session_id=sid)
await db.why(tool.event_id)  # tool → plan → user
```

---

## Check results (answer quality)

A runtime error and a wrong answer are different things. An answer can be
produced without any error and still fail your own checks (a rule, a reviewer,
an eval). Log each check result as a `check` event, with `parent_id` set to
the answer that was checked:

```python
answer = await db.log(agent="dd-agent", event="answer", data={"text": text}, session_id=sid)
await db.log_check("dd-agent", "cites_source", passed=False,
                   answer_id=answer.event_id, detail="no source for the revenue figure")
```

```ts
const answer = await db.log({ agent: 'dd-agent', event: 'answer', data: { text }, sessionId: sid })
await db.logCheck({ agent: 'dd-agent', check: 'cites_source', passed: false, answerId: answer.eventId })
```

Over REST, send `"event": "check"` with `"data": {"check": "...", "passed": false}`
and `"parent_id"`. `passed` must be a JSON boolean.

`report()` counts check results apart from runtime errors (`summary.checks`).
Any failed check makes health at least `attention`; more than 10% failed makes
it `error`. With no check results recorded, the report says that answer
quality is not measured.

To declare the pass rate a check must reach, record human reviews, suspend
the agent or register its versions, see [controls.md](controls.md).

---

## Agents without Python code

The Python SDK is one way in, not the only one:

| Your agent | Use |
|------------|-----|
| Node.js / TypeScript | `npm install zizkadb`: the same calls (`log`, `logCheck`, `why`, `verifyChain`, `report`) |
| Any other language, or a platform with an HTTP step (workflow tools, low-code agent builders) | The REST API below: `POST /v1/events` to record, `GET /v1/events/chain?agent=...` to verify, `GET /v1/agents/{agent}/report` for the report |
| An MCP client (Claude, Cursor, other MCP hosts) | The ZizkaDB MCP server (`mcp/`) |

Everything the SDKs do goes through this REST API, so nothing is Python-only.
The OpenAPI description of your own server is at `/openapi.json`.

---

## Authentication

| Environment | Auth |
|-------------|------|
| Local dev (`localhost:8000`) | Dev key auto-injected: `zizkadb_dev_local` |
| Self-host production | API key from dashboard Settings |
| Managed cloud | `zizkadb_live_...` from dashboard |

Set `ZIZKADB_HOST` when not using cloud default. Set `ZIZKADB_API_KEY` for non-localhost.

**403 agent mismatch:** per-agent keys only work for that agent name. Multi-user SaaS apps often need a **tenant-wide key** (Settings) and per-user agent ids like `conv-{userId}`.

---

## REST (any language)

```bash
curl -s -H "Authorization: Bearer $ZIZKADB_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"agent":"my-bot","event":"started","data":{"ok":true},"session_id":"run-1"}' \
  https://db.zizka.ai/v1/events
```

See [wiki/REST-API.md](../../wiki/REST-API.md) and Swagger.

---

## Errors and retries

- Log **`error`** events with `parent_id` pointing at the step that failed.
- Retries: either new events with a new `session_id` or same session with `parent_id` linking to the failed attempt — pick one convention per agent and stay consistent.
- SDK raises `AuthError`, `AgentScopeError`, `NotFoundError` — see [wiki/Troubleshooting](../../wiki/Troubleshooting.md).

---

## Production checklist

- [ ] Same `agent` string in code and dashboard
- [ ] `session_id` on every event in a conversation
- [ ] `parent_id` on tool calls and responses
- [ ] Your own checks on answers logged as `check` events (otherwise reports cannot see answer quality)
- [ ] `ENV=production` + no dev keys on public deployments
- [ ] Embeddings configured if you need search / `context_for()` (Settings → Embeddings)

---

## Next steps

- [frameworks.md](frameworks.md) — LangChain, CrewAI, LangGraph, etc.
- [CONNECT.md](../../CONNECT.md) — full SDK examples
- [examples/](../../examples/) — runnable agents
