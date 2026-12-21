# zizkadb-sdk

**PyPI:** [zizkadb-sdk 1.0.0](https://pypi.org/project/zizkadb-sdk/1.0.0/)

Python SDK for [ZizkaDB](https://db.zizka.ai), the compliance database for AI agents in regulated industries.

- **Record:** every decision your agent makes, with its cause, in a tamper-evident hash chain. `db.why(event_id)` shows the path behind any decision.
- **Control:** human review records, a suspend switch the agent checks before acting, a change register and accuracy thresholds declared in advance.
- **Prove:** verify that no record was edited, removed or reordered; export or erase one person's records.

These support obligations under the EU AI Act (Art. 12, 14, 26), DORA and GDPR. Your processes and human oversight stay yours: no tool makes a system compliant on its own. Guide: [controls](https://github.com/ZIZKA-AI-SL/ZizkaDB/blob/main/docs/integrate/controls.md) · [regulations](https://db.zizka.ai/eu-ai-act).

## Setup (managed cloud)

1. [Sign up](https://db.zizka.ai/signup) at db.zizka.ai  
2. **Dashboard → Create agent** (e.g. `my-bot`) — you get an API key for that agent  
3. Use the **same agent name** in every `db.log()` call  
4. Set `ZIZKADB_API_KEY` (or pass the key to the constructor)

> **Important:** The `agent` in `db.log(agent="...", ...)` must match the agent you created in the dashboard. A mismatch returns **403 AgentScopeError**.

## Install

```bash
pip install zizkadb-sdk
```

> **Note:** There is an unrelated package called `agentdb` on PyPI. Install **`zizkadb-sdk`**. Import: `from zizkadb import ZizkaDB`.

## Scaffold a project

```bash
pip install zizkadb-sdk
zizkadb init my-agent --template basic
cd my-agent && cp .env.example .env   # paste your key into ZIZKADB_API_KEY
pip install -r requirements.txt
python agent.py
```

Templates: `basic`, `openai`, `langchain`, `crewai`, `mcp-cursor`.

## Framework packages (optional)

| Package | Install | Use case |
|---------|---------|----------|
| `zizkadb-langchain` | `pip install zizkadb-langchain` | LangChain callbacks |
| `zizkadb-crewai` | `pip install zizkadb-crewai` | CrewAI crew logger |
| `zizkadb-livekit` | `pip install zizkadb-livekit` | LiveKit voice → Sessions + Events |

See [integrations/](https://github.com/ZIZKA-AI-SL/ZizkaDB/tree/main/integrations) and the [LiveKit guide](https://github.com/ZIZKA-AI-SL/ZizkaDB/blob/main/docs/integrations/livekit.md).

## Quickstart

```python
from zizkadb import ZizkaDB

# Key from Dashboard → Settings → API keys → create "my-bot" → copy key
db = ZizkaDB("zizkadb_live_xxxx")

async with db:
    result = await db.log(
        agent="my-bot",  # must match dashboard agent name
        event="tool_call",
        data={"tool": "search", "query": "billing"},
    )
    chain = await db.why(result.event_id)
    chain.print()
```

## Auto-capture LLM calls (one line)

```python
import zizkadb
from zizkadb import ZizkaDB

db = ZizkaDB("zizkadb_live_xxxx")
zizkadb.instrument(db, agent="my-bot")
```

Then call your model as usual (sync or async). Each call is recorded as causally linked events, so `db.why()` works without any `db.log()`:

`user_message` → `llm_end` (model, output, `token_usage`) → `tool_call` → `tool_result` → `llm_end` …

| You call models through | Covered |
| --- | --- |
| `openai` (chat completions, Responses API) | OpenAI, Azure OpenAI, and every OpenAI-compatible API: **DeepSeek, GLM (Zhipu), Kimi (Moonshot)**, Qwen, Mistral, Groq, Together, Fireworks, OpenRouter, xAI, and local servers (**Ollama**, vLLM, LM Studio, llama.cpp, TGI) |
| `anthropic` (messages, `messages.stream`) | Claude, including on AWS Bedrock and Google Vertex |
| `google-genai` (`models.generate_content`, `generate_content_stream`, chats) | Gemini |
| `ollama` (native package: `ollama.chat`, `Client`, `AsyncClient`) | any local Ollama model |
| `zai-sdk` / `zhipuai` | GLM through Zhipu's own SDK |
| `mistralai` (`chat.complete`, `chat.stream`, async) | Mistral |
| `cohere` (`ClientV2.chat`, `chat_stream`, async) | Cohere Command |
| `boto3` `bedrock-runtime` (`converse`, `converse_stream`) | every model on AWS Bedrock (Claude, Llama, Mistral, Nova, ...) |
| `litellm` | 100+ providers behind LiteLLM (Vertex, Hugging Face, ...) |
| `llama-cpp-python` (`Llama.create_chat_completion`) | GGUF models run in your process |
| `transformers` (`pipeline("text-generation")`) | Hugging Face models run in your process |

Reasoning models are covered too: the thinking text (`reasoning_content` from DeepSeek, GLM and Kimi; Gemini thoughts; Ollama `thinking`) lands in `llm_end` as `reasoning`, and cached and reasoning tokens are read from each provider's own usage fields. In-process models are recorded when their library is imported before `instrument()` runs (it never imports PyTorch or llama.cpp itself, so startup stays fast). Calls below those entry points (a raw `model.generate()` on tensors) are not recorded: log them with `db.log()`.

- Tool results are linked to the tool call that asked for them (OpenAI `role="tool"` or Responses API `function_call_output`, Anthropic `tool_result`), each recorded once even though chat APIs resend the history.
- Inside `async with db.track(agent="my-bot")` the events share that session.
- `capture_content=False` stores only models, tool names, token usage and the links, no prompt or output text. Text is otherwise clipped to 4,000 characters.
- Tools without call ids (the native `ollama` package, some Gemini calls) are matched to their call by tool name.
- **Streaming** (`stream=True`) is recorded too: you get the provider's stream unchanged, and once it ends the events carry the full output, tool calls and token usage (for OpenAI chat, usage needs `stream_options={"include_usage": True}`). A stream closed early is marked `"truncated": true`; one that fails mid-way becomes `llm_error` with the partial output. The `.stream()` helpers are recorded too: OpenAI `chat.completions.stream()` / `responses.stream()` and Anthropic `messages.stream()` (recorded when its `with` block exits).
- A failed write is logged as a warning; your LLM call is never affected. `inst.uninstrument()` restores the original methods.

## Turn a bad session into a test

```bash
zizkadb test from-session <session_id> --agent my-bot --entry my_app.agent:answer
pytest tests/test_session_<id>.py
```

Writes a snapshot of the session (`tests/zizkadb_sessions/<name>.json`: user inputs, tool path, final answer, errors) and a pytest test that replays the user inputs through your agent and checks it calls the same tools, in the same order, without errors. Without `--entry`, connect `run_agent()` in the generated file to your agent. If the recorded run was the bug, edit `EXPECTED_TOOL_CALLS` to the path the agent should take.

The test runs inside `zizkadb.testing.capture()`, which records OpenAI / Anthropic / LiteLLM calls in memory (no ZizkaDB server needed). Use it in your own tests too:

```python
from zizkadb.testing import capture

def test_refund_question():
    with capture() as run:
        my_agent("How long do refunds take?")
    assert run.tool_calls == ["search_policies"] and not run.errors
```

## Multi-agent apps (ZizkaDB Cloud)

An API key works for one agent name. Running several agents is a [ZizkaDB Cloud](https://db.zizka.ai) feature; create each agent and its key in the dashboard.

Self-hosted ZizkaDB is single-agent: log everything under one agent name and use `session_id` to separate users or conversations. A second agent name is rejected with `409 agent_limit_reached`.

## More than logging

| Method | What it does |
|---|---|
| `log(..., idempotency_key=, supersedes=, importance=)` | Safe retries; replace an outdated fact; weight it in memory |
| `log_batch(events)` | Up to 500 events in one request |
| `impact(event_id, depth=10)` | Downstream causal tree — what an event caused (CLI: `zizkadb impact <event_id>`) |
| `search(query, mode=)` | Keyword out of the box, hybrid with embeddings |
| `context_for(agent, task)` | Relevant past as a prompt block (no OpenAI key needed) |
| `verify_chain(agent, after_seq=, anchor=)` | Prove no event was edited, removed or reordered |
| `iter_events(agent)` | Every event, cursor-paged |
| `export_events(agent)` / `import_events(lines)` | Portable NDJSON copy and import |

Needs a server from release 0.5.0. Full guide: [CONNECT.md](https://github.com/ZIZKA-AI-SL/ZizkaDB/blob/main/CONNECT.md#beyond-log-and-why).

## Controls for one agent

| Method | What it does |
|---|---|
| `log_review(agent, decision_id, decision, reviewer)` / `oversight(agent)` | Record a person's review of a decision; share reviewed and overridden |
| `guard(agent)` / `is_suspended(agent)` / `suspend` / `resume` | A stop button the agent checks before acting |
| `log_change(agent, version, summary, prompt=, approved_by=)` / `changes(agent)` | Change register: what changed in each version and who approved it |
| `set_threshold(agent, check, min_pass_pct)` / `accuracy(agent)` | Declare the pass rate a check must reach; report health follows it |
| `ZizkaDB(redact=["email", "iban"], redact_keys=[...])` | Mask personal data and secrets before an event leaves your app |
| `export_subject(subject_id)` / `erase_subject(subject_id)` | One person's records by `metadata.subject_id`: export and erasure |

Needs a server from release 0.9.0. Guide: [controls.md](https://github.com/ZIZKA-AI-SL/ZizkaDB/blob/main/docs/integrate/controls.md).

## Errors

| Exception | Meaning |
|-----------|---------|
| `AuthError` | Invalid or revoked API key |
| `AgentScopeError` | Key is for agent A but you logged to agent B |
| `NotFoundError` | Event or agent not found |
| `AgentSuspendedError` | Raised by `guard()` while the agent is suspended |

## Environment variables

| Variable | Purpose |
|----------|---------|
| `ZIZKADB_API_KEY` | Your cloud API key (preferred) |
| `AGENTDB_API_KEY` | Legacy alias for `ZIZKADB_API_KEY` |
| `ZIZKADB_AGENT` | Default agent name (used in templates/examples) |
| `ZIZKADB_HOST` | Self-hosted API URL. Used when the client gets no `host` argument, so with an API key it sends requests here instead of ZizkaDB Cloud (legacy alias `AGENTDB_HOST`) |
| `ZIZKADB_REDACT` / `ZIZKADB_REDACT_KEYS` | Default `redact` patterns and `redact_keys` (comma-separated) |
| `ZIZKADB_TELEMETRY` | Set `false` to opt out (anonymous ping on client construct) |

## Self-host dashboard

1. `bash scripts/setup-local.sh` (API + dashboard on port **3001**)
2. Open http://localhost:3001/login → **Open my dashboard →**

## Links

- [Docs](https://db.zizka.ai/docs)
- [API explorer](https://db.zizka.ai/swagger)
- [GitHub](https://github.com/ZIZKA-AI-SL/ZizkaDB)
