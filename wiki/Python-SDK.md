# Python SDK

**Package:** `zizkadb-sdk` on PyPI (**1.0.0**)  
**Import:** `from zizkadb import ZizkaDB`

```bash
pip install zizkadb-sdk
```

## Quickstart

```python
import asyncio
from zizkadb import ZizkaDB

async def main():
    async with ZizkaDB("zizkadb_live_...") as db:
        user = await db.log(
            agent="my-bot",
            event="user_message",
            data={"text": "Why is my bill high?"},
            session_id="sess_001",
        )
        tool = await db.log(
            agent="my-bot",
            event="tool_call",
            data={"tool": "get_billing", "user_id": 123},
            parent_id=user.event_id,
            session_id="sess_001",
        )
        chain = await db.why(tool.event_id)
        chain.print()

asyncio.run(main())
```

## Scaffold a project

```bash
zizkadb init my-agent --template basic
zizkadb init my-agent --template langchain
zizkadb init my-agent --template crewai
zizkadb init my-agent --template openai
zizkadb init my-agent --template mcp-cursor
```

## Main methods

| Method | Description |
|--------|-------------|
| `log(agent, event, data, ...)` | Append event (embeds when tenant embeddings are configured) |
| `query(agent, ...)` | List events |
| `why(event_id)` | Causal chain via `parent_id` |
| `impact(event_id, depth=10)` | Downstream impact tree — events caused via `parent_id` (CLI: `zizkadb impact <event_id>`) |
| `search(query, agent?)` | Semantic search |
| `at(agent, timestamp)` | Time-travel state |
| `context_for(agent, task)` | Prompt-ready memory block |
| `forget(filter_key, filter_value, field=)` | GDPR delete by a data field, or `field="metadata"` |
| `report(agent, from_, to)` | Health, checks, behavior change, review coverage, suspension, thresholds, versions, recommendations |
| `log_check(agent, check, passed, answer_id=)` | A check result on an answer |
| `log_review(agent, decision_id, decision, reviewer)` / `oversight(agent)` | A person's review of a decision; share reviewed and overridden |
| `guard(agent)` / `is_suspended` / `suspend` / `resume` / `status` | Suspend switch; `guard()` raises `AgentSuspendedError` |
| `log_change(agent, version, summary, prompt=, approved_by=)` / `changes(agent)` | Change register |
| `set_threshold(agent, check, min_pass_pct)` / `accuracy(agent)` | Declared pass rates and measurement against them |
| `export_subject(subject_id)` / `erase_subject(subject_id)` | One person's records by `metadata.subject_id` |
| `ZizkaDB(redact=[...], redact_keys=[...])` | Mask personal data and secrets before sending (or `ZIZKADB_REDACT`, `ZIZKADB_REDACT_KEYS`) |
| `baseline(agent)` | Behavioral drift signal |
| `zizkadb.testing.capture()` | Record LLM and tool calls in memory inside a test (`run.tool_calls`, `run.errors`); used by `zizkadb test from-session` |
| `agents()` | List agents |
| `ZizkaDB(agent_version="v12")` | Record the prompt or config version on every event as `metadata.agent_version` (or set `ZIZKADB_AGENT_VERSION`); auto-capture included |
| `zizkadb.instrument(db, agent)` | Record every LLM call, tool call and tool result with causal links and token usage, no `log()` calls needed: OpenAI and every OpenAI-compatible API (DeepSeek, GLM, Kimi, Ollama, vLLM, ...), Anthropic, Gemini, native ollama, Zhipu, Mistral, Cohere, AWS Bedrock, LiteLLM, and in-process llama-cpp-python / transformers |

Controls guide: [docs/integrate/controls.md](https://github.com/ZIZKA-AI-SL/ZizkaDB/blob/main/docs/integrate/controls.md) · wiki: [[Controls]]

## Errors

```python
from zizkadb import AuthError, AgentScopeError, NotFoundError

try:
    await db.log(agent="wrong-name", event="x", data={})
except AgentScopeError as e:
    print(e)  # Key scoped to different agent
except AuthError:
    print("Invalid API key")
```

## Self-hosted

```python
db = ZizkaDB(host="http://localhost:8000")
```

Localhost auto-uses dev key `zizkadb_dev_local`.

## LiveKit voice agents

```bash
pip install zizkadb-livekit
```

One call → one session in Activity. Guide: [docs/integrations/livekit.md](../docs/integrations/livekit.md) · example: [examples/livekit-agent/](../examples/livekit-agent/).

## Telemetry opt-out

```bash
export ZIZKADB_TELEMETRY=false
```

What the ping contains, and every other call ZizkaDB makes on its own: [docs/telemetry.md](https://github.com/ZIZKA-AI-SL/ZizkaDB/blob/main/docs/telemetry.md).
