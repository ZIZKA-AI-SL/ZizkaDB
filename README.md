<div align="center">

<a href="https://db.zizka.ai"><img src="docs/assets/zizkadb-logo.png" alt="ZizkaDB, the audit trail for AI agents in regulated industries" width="160"/></a>

# ZizkaDB

### Prove what your AI agents did.

A **tamper-evident record of every AI agent decision, linked to its cause**, for banks, insurers, healthcare<br/>
and the public sector in Europe. Your auditor can check that no record was changed.

Open source on Postgres · EU AI Act, DORA and GDPR record-keeping · Python & TypeScript SDKs · MCP server<br/>
Self-host, [ZizkaDB Cloud](https://db.zizka.ai) (Frankfurt) or [Enterprise](https://db.zizka.ai/enterprise) in your own VPC

**[Quickstart](#quickstart-60-seconds)** · **[Editions](#open-source-cloud-and-enterprise)** · **[Regulations](#regulations-eu-ai-act-dora-and-gdpr)** · **[Connect](CONNECT.md)** · **[Docs](DEVELOPMENT.md)** · **[Trust](https://db.zizka.ai/trust)** · **[Discussions](https://github.com/ZIZKA-AI-SL/ZizkaDB/discussions)** · **[Contributing](CONTRIBUTING.md)**

[![CI](https://github.com/ZIZKA-AI-SL/ZizkaDB/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/ZIZKA-AI-SL/ZizkaDB/actions/workflows/ci.yml)
[![License: AGPL-3.0](https://img.shields.io/badge/License-AGPL--3.0-blue.svg)](LICENSE)
[![OpenSSF Baseline](https://www.bestpractices.dev/projects/16048/baseline)](https://www.bestpractices.dev/projects/16048)
[![Audited by AddonAudit](https://addonaudit.com/badges/audited.svg)](https://addonaudit.com/addon/io-github-zizka-ai-sl-zizkadb-mcp/)
[![ZIZKA-AI-SL/ZizkaDB MCP server](https://glama.ai/mcp/servers/ZIZKA-AI-SL/ZizkaDB/badges/score.svg)](https://glama.ai/mcp/servers/ZIZKA-AI-SL/ZizkaDB)
[![Release](https://img.shields.io/github/v/release/ZIZKA-AI-SL/ZizkaDB?color=f97316&label=release)](https://github.com/ZIZKA-AI-SL/ZizkaDB/releases)
[![Python SDK](https://img.shields.io/pypi/v/zizkadb-sdk?label=Python%20SDK&logo=python&logoColor=white&cacheSeconds=3600)](https://pypi.org/project/zizkadb-sdk/)
[![TypeScript SDK](https://img.shields.io/npm/v/zizkadb-sdk?label=TypeScript%20SDK)](https://www.npmjs.com/package/zizkadb-sdk)
[![GitHub stars](https://img.shields.io/github/stars/ZIZKA-AI-SL/ZizkaDB?style=flat)](https://github.com/ZIZKA-AI-SL/ZizkaDB/stargazers)

<a href="#downloads"><img src="https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2FZIZKA-AI-SL%2FZizkaDB%2Fbadges%2Fdownloads.json&style=for-the-badge" height="36" alt="Total downloads, all packages (see the per-package breakdown)" /></a>

<a href="https://postyourstartup.co/startup/zizkadb-1?ref=award" target="_blank"><img src="https://postyourstartup.co/api/badge/zizkadb-1/award?theme=light&week=32" alt="#1 Product of the Week on PostYourStartup" width="212" height="55" /></a>

</div>

When an AI agent approves a loan, flags a claim or answers a patient, someone will later ask about that decision. Usually it is an auditor, a regulator or the customer:

| What auditors ask | Why ordinary logs fall short | With ZizkaDB |
| --- | --- | --- |
| Which AI decision affected this customer? | Logs show what happened, not why | Every decision linked to its cause |
| What did the agent know when it decided? | Anyone with database access can edit them unnoticed | SHA-256 checksum and per-agent hash chain on every event |
| Can you prove the record was not changed? | Traces are sampled, rotated or expire | Replay any session as the agent saw it |
| How long do you keep it, and where? | The data often sits outside the EU | Retention per agent; export with checksums for your auditor; your servers or Frankfurt |

ZizkaDB is an **audit trail database for AI agents**. It is built for auditability, not observability: tracing tools show span trees of what happened, while ZizkaDB records **why** each decision happened and lets anyone **prove** the record is intact.

- **Every decision linked to its cause.** Each event carries a `parent_id`. `db.why(event_id)` walks back to the user message, tool result or context that led to it.
- **Provable history.** Every event has a SHA-256 checksum and is hash-chained to the one before it, so `db.verify_chain(agent)` proves nothing was edited, removed or reordered. GDPR erasure leaves a content-free tombstone, so the chain still verifies.
- **Replay and time travel.** `db.at(agent, timestamp)` rebuilds what the agent knew at any past moment, and any session can be replayed step by step.
- **Who and which version.** The server records which credential wrote each event and, when set, the prompt or config version that ran, both sealed into the checksum.
- **Behavior change, measured.** `db.behavior_change(agent, "7d")` compares the last 24 hours, 7, 30 or 90 days with the period before and lists what changed (error rate, event types, steps, tools, session length), each with the counts on both sides. Counts, not a score.
- **Memory for the next run.** `db.context_for(agent, task)` returns the relevant past as a prompt block. Keyword search works with no OpenAI key; hybrid search with embeddings, or embed locally.
- **Your servers or ours.** Self-host on your own Postgres with one Docker command, use [ZizkaDB Cloud](https://db.zizka.ai) on AWS in Frankfurt, or run [Enterprise](https://db.zizka.ai/enterprise) single-tenant in your own VPC. See [what each edition includes](#open-source-cloud-and-enterprise).

**In plain words:** ZizkaDB is a flight recorder for AI agents. It records every step an agent takes and which step led to it, and it can show that nobody changed the recording afterwards.

### Start here

| You are… | Go to |
| --- | --- |
| A compliance, risk or audit lead | [Regulations](#regulations-eu-ai-act-dora-and-gdpr) · [Editions](#open-source-cloud-and-enterprise) · [Trust & compliance](https://db.zizka.ai/trust) |
| New to ZizkaDB, or not technical | [ZizkaDB Cloud](https://db.zizka.ai): nothing to install |
| A developer trying it on your laptop | [Quickstart](#quickstart-60-seconds): one command, about a minute |
| Adding it to an agent you already have | [Connect your agent](#connect-your-agent) |
| Running it for your team on a server | [Self-host on a server](#self-host-on-a-server) or [Deploy on Redu Cloud](#deploy-on-redu-cloud) |
| Running it in your own VPC with a commercial licence | [ZizkaDB Enterprise](https://db.zizka.ai/enterprise) |

<p align="center">
  <a href="#quickstart-60-seconds"><img src="docs/assets/why-chain.svg" alt="Causal debugging for AI agents: db.why() traces a tool call back through the LLM response to the user message that caused it" width="900"/></a>
</p>

## Contents

- [Quickstart (60 seconds)](#quickstart-60-seconds)
  - [Self-host on a server](#self-host-on-a-server) · [Deploy on Redu Cloud](#deploy-on-redu-cloud)
- [Integrations: LangChain, LangGraph, CrewAI, LiveKit, OpenClaw, MCP](#integrations-langchain-langgraph-crewai-livekit-openclaw-mcp)
- [Connect your agent](#connect-your-agent)
- [What it does](#what-it-does)
- [Regulations: EU AI Act, DORA and GDPR](#regulations-eu-ai-act-dora-and-gdpr)
- [Open source, Cloud and Enterprise](#open-source-cloud-and-enterprise)
- [How it works](#how-it-works)
- [Use with your AI assistant (MCP)](#use-with-your-ai-assistant-mcp)
- [ZizkaDB vs Langfuse, LangSmith and Mem0](#zizkadb-vs-langfuse-langsmith-and-mem0-causality-not-just-traces-or-recall)
- [FAQ and docs](#more)
- [Downloads](#downloads)
- [Contributors](#contributors)

---

## Quickstart (60 seconds)

One command, one container. No repo clone, no Python, no config files.

<p align="center">
  <a href="scripts/quickstart-remote.sh"><img src="docs/assets/quickstart-terminal.svg" alt="Self-hosted quickstart: one curl command starts the open-source ZizkaDB database on Postgres and prints an AI agent causal chain" width="900"/></a>
</p>

**1. Run it.** With [Docker](https://docs.docker.com/get-docker/) running:

```bash
curl -fsSL https://raw.githubusercontent.com/ZIZKA-AI-SL/ZizkaDB/main/scripts/quickstart-remote.sh | bash
```

This pulls a single image (Postgres, the API and the dashboard together), starts it, and logs a demo agent run. After the download, startup takes a few seconds.

**2. See why.** It prints the causal chain behind the demo agent's tool call:

```text
tool_call · lookup_order · ORD-8842
  └── llm_response · gpt-4o
        └── user_message · Why was my order delayed?
```

**3. Explore.** The dashboard opens on that agent, already signed in: [localhost:3001/dashboard/activity?agent=support-bot](http://localhost:3001/dashboard/activity?agent=support-bot). Click any event → **Why? (causal)** tab.

Now log your own agent: `pip install zizkadb-sdk`, then see [CONNECT.md](CONNECT.md). The local API is `http://localhost:8000` with key `zizkadb_dev_local`.

<details>
<summary>Prefer plain <code>docker run</code>? Day-two commands</summary>

The script is a wrapper around this:

```bash
docker run -d --name zizkadb -e ENV=development \
  -p 127.0.0.1:8000:8000 -p 127.0.0.1:3001:3001 \
  -v zizkadb_data:/data ghcr.io/zizka-ai-sl/zizkadb
```

| Do this | Command |
|---------|---------|
| Stop / start | `docker stop zizkadb` / `docker start zizkadb` |
| Logs | `docker logs -f zizkadb` |
| Upgrade (keeps data) | re-run the quickstart command |
| Erase everything | `docker rm -f zizkadb && docker volume rm zizkadb_data` |
| Dashboard port busy | `ZIZKADB_DASHBOARD_PORT=3005` before the quickstart command |

</details>

The single container has two modes:

- **On your own machine** (`-e ENV=development`, what the quickstart uses): one-click sign-in and a well-known API key, with the ports bound to `127.0.0.1` only.
- **On a server** (the default, production mode): the container generates its own secrets on first start, and the dashboard and API share port 3001. Sign in with the admin token:

  ```bash
  docker run -d --name zizkadb -p 3001:3001 -v zizkadb_data:/data ghcr.io/zizka-ai-sl/zizkadb
  docker exec zizkadb sed -n 's/^GEN_SELFHOST_ADMIN_TOKEN=//p' /data/secrets.env   # your admin token
  ```

  Put it behind HTTPS, and set `ZIZKADB_PUBLIC_URL=https://your-domain` so the links it generates are correct. If a reverse proxy on the same host forwards to it, add `-e TRUSTED_PROXIES=127.0.0.1,::1,172.16.0.0/12` so sign-in rate limits see each visitor.

The single container runs without Qdrant: search and `context_for()` use keyword search there (no setup, no OpenAI key). For vector search, use the full stack below with embeddings on.

The self-hosted dashboard is just your dashboard: no signup, no email, no account. Accounts and plans exist only on [ZizkaDB Cloud](https://db.zizka.ai).

Self-hosted is single-agent: the first agent name you log with becomes your agent, and a second name is rejected with a message naming it. The `support-bot` demo agent does not count. For several agents, use [ZizkaDB Cloud](https://db.zizka.ai) or [Enterprise](https://db.zizka.ai/enterprise) ([what each edition includes](#open-source-cloud-and-enterprise)).

### Self-host from a clone

The full stack (Postgres, Qdrant, Redis, API, dashboard as separate containers) — use this for development, vector search, or production. It generates random database, Redis and Qdrant passwords on first setup:

```bash
git clone https://github.com/ZIZKA-AI-SL/ZizkaDB.git && cd ZizkaDB
bash scripts/setup-local.sh
```

| Service | URL |
|---------|-----|
| API | http://localhost:8000 |
| Dashboard | http://localhost:3001 |
| Swagger | http://localhost:8000/swagger |

### Self-host on a server

On a machine other people can reach:

```bash
cp .env.example infra/.env
bash scripts/init-secrets.sh        # random Postgres, Redis, Qdrant and JWT secrets
```

Then set these in `infra/.env` before starting the stack:

```bash
ENV=production                      # turns off the one-click button and dev API keys
DEV_API_KEY=<random>                # must not be the default, or the API refuses to start
DEPLOYMENT_MODE=self_hosted
SELFHOST_ADMIN_TOKEN=<long-random>  # python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Optional: `EVENT_RETENTION_DAYS` (delete old events), `METRICS_TOKEN` (Prometheus `/metrics`), `REDACT_PATTERNS` (redact emails, phones, cards before storage). Data ports stay on `127.0.0.1`.

The dashboard then asks for the admin token instead of showing the one-click button. Without `SELFHOST_ADMIN_TOKEN`, dashboard login stays disabled. Everyone who has the token signs in to the same single owner workspace. Check your config with `bash scripts/validate-selfhost-config.sh --production`. Full steps: [wiki/Self-Hosting](https://github.com/ZIZKA-AI-SL/ZizkaDB/wiki/Self-Hosting).

### Deploy on Redu Cloud

[![Deploy on Redu Cloud](https://img.shields.io/badge/Deploy%20on-Redu%20Cloud-2563eb)](redu.md)

[Redu Cloud](https://redu.cloud) is ZizkaDB's recommended cloud for the open-source edition. With the redu MCP added to your coding agent, ask it to "Deploy https://github.com/ZIZKA-AI-SL/ZizkaDB to redu". The agent follows [redu.md](redu.md): the single container on one VM, the dashboard and API on one HTTPS URL, and your data kept in a volume. Then sign in with the admin token, create your API key in Settings, and set `ZIZKADB_HOST` and `ZIZKADB_API_KEY` in your agent.

Full guide: **[DEVELOPMENT.md](DEVELOPMENT.md)** · Troubleshooting: [wiki/Troubleshooting.md](wiki/Troubleshooting.md) · What ZizkaDB sends: [docs/telemetry.md](docs/telemetry.md)

---

## Integrations: LangChain, LangGraph, CrewAI, LiveKit, OpenClaw, MCP

Works with the agent framework you already use — add one package and every step is logged with its cause.

**In CI (GitHub Marketplace):** [ZizkaDB Why](https://github.com/marketplace/actions/zizkadb-why-explain-ai-agent-failures) explains agent test failures in your PR, and [ZizkaDB Audit](https://github.com/marketplace/actions/zizkadb-audit-verify-ai-agent-history) proves the recorded history is intact. One step, no account: `uses: ZIZKA-AI-SL/zizkadb-why-action@v1`. [How it works](docs/integrate/github-actions.md).

<p align="center">
  <a href="CONNECT.md"><img src="https://cdn.simpleicons.org/python/3776AB" alt="Python" height="40"/></a> &nbsp;&nbsp; <a href="CONNECT.md"><img src="https://cdn.simpleicons.org/typescript/3178C6" alt="TypeScript" height="40"/></a> &nbsp;&nbsp; <a href="CONNECT.md#langchain"><img src="https://cdn.simpleicons.org/langchain/1C9C8C" alt="LangChain" height="40"/></a> &nbsp;&nbsp; <a href="CONNECT.md#crewai"><img src="https://cdn.simpleicons.org/crewai/FF5A50" alt="CrewAI" height="40"/></a> &nbsp;&nbsp; <a href="CONNECT.md#livekit-agents-voice"><img src="https://cdn.simpleicons.org/livekit/A970FF" alt="LiveKit" height="40"/></a> &nbsp;&nbsp; <a href="integrations/openclaw/README.md"><img src="https://docs.openclaw.ai/assets/pixel-lobster.svg" alt="OpenClaw" height="40"/></a> &nbsp;&nbsp; <a href="mcp/README.md"><img src="https://cdn.simpleicons.org/modelcontextprotocol/8B949E" alt="MCP" height="40"/></a> &nbsp;&nbsp; <a href="https://db.zizka.ai/swagger"><img src="https://cdn.simpleicons.org/swagger/85EA2D" alt="REST API" height="40"/></a>
</p>

<table>
  <tr><th>Integration</th><th>Install</th><th>What you get</th></tr>
  <tr>
    <td nowrap><img src="https://cdn.simpleicons.org/python/3776AB" alt="" height="20" align="center"/>&nbsp;<a href="CONNECT.md"><strong>Python</strong></a></td>
    <td><code>pip install zizkadb-sdk</code></td>
    <td>Any Python agent</td>
  </tr>
  <tr>
    <td nowrap><img src="https://cdn.simpleicons.org/typescript/3178C6" alt="" height="20" align="center"/>&nbsp;<a href="CONNECT.md"><strong>TypeScript</strong></a></td>
    <td><code>npm install zizkadb-sdk</code></td>
    <td>Any JavaScript / TypeScript agent</td>
  </tr>
  <tr>
    <td nowrap><img src="https://cdn.simpleicons.org/langchain/1C9C8C" alt="" height="20" align="center"/>&nbsp;<a href="CONNECT.md#langchain"><strong>LangChain</strong></a></td>
    <td><code>pip install zizkadb-langchain</code></td>
    <td>Drop-in callback handler</td>
  </tr>
  <tr>
    <td nowrap><img src="https://cdn.simpleicons.org/langchain/1C9C8C" alt="" height="20" align="center"/>&nbsp;<a href="integrations/langgraph/README.md"><strong>LangGraph</strong></a></td>
    <td><code>pip install zizkadb-langgraph</code></td>
    <td>Every graph node logged with its parent</td>
  </tr>
  <tr>
    <td nowrap><img src="https://cdn.simpleicons.org/crewai/FF5A50" alt="" height="20" align="center"/>&nbsp;<a href="CONNECT.md#crewai"><strong>CrewAI</strong></a></td>
    <td><code>pip install zizkadb-crewai</code></td>
    <td>Crew logger for your agents</td>
  </tr>
  <tr>
    <td nowrap><img src="https://cdn.simpleicons.org/livekit/A970FF" alt="" height="20" align="center"/>&nbsp;<a href="CONNECT.md#livekit-agents-voice"><strong>LiveKit</strong></a></td>
    <td><code>pip install zizkadb-livekit</code></td>
    <td>Voice agents — one call, one session</td>
  </tr>
  <tr>
    <td nowrap><img src="https://docs.openclaw.ai/assets/pixel-lobster.svg" alt="" height="20" align="center"/>&nbsp;<a href="integrations/openclaw/README.md"><strong>OpenClaw</strong></a></td>
    <td><code>openclaw plugins install clawhub:@zizka-ai/zizkadb</code></td>
    <td>Plugin: every message, tool call and model output, with its cause</td>
  </tr>
  <tr>
    <td nowrap><img src="https://cdn.simpleicons.org/modelcontextprotocol/8B949E" alt="" height="20" align="center"/>&nbsp;<a href="mcp/README.md"><strong>MCP</strong></a></td>
    <td><code>uvx zizkadb-mcp</code></td>
    <td>Ask Cursor or Claude why</td>
  </tr>
  <tr>
    <td nowrap><img src="https://cdn.simpleicons.org/swagger/85EA2D" alt="" height="20" align="center"/>&nbsp;<a href="https://db.zizka.ai/swagger"><strong>REST API</strong></a></td>
    <td><a href="https://db.zizka.ai/swagger">Swagger docs</a></td>
    <td>Any language</td>
  </tr>
</table>

Click a name for its setup guide. New project? Scaffold one with `zizkadb init my-agent --template basic`.

---

## Connect your agent

```python
import asyncio
from zizkadb import ZizkaDB

async def main():
    async with ZizkaDB(host="http://localhost:8000") as db:
        user = await db.log(agent="my-bot", event="user_message", data={"text": "Why is my order late?"})
        tool = await db.log(agent="my-bot", event="tool_call", data={"tool": "lookup_order"}, parent_id=user.event_id)
        (await db.why(tool.event_id)).print()

asyncio.run(main())
```

<details>
<summary><strong>TypeScript</strong></summary>

```ts
import { ZizkaDB } from 'zizkadb-sdk'

const db = new ZizkaDB({ host: 'http://localhost:8000' })

const user = await db.log({ agent: 'my-bot', event: 'user_message', data: { text: 'Why is my order late?' } })
const tool = await db.log({ agent: 'my-bot', event: 'tool_call', data: { tool: 'lookup_order' }, parentId: user.eventId })
;(await db.why(tool.eventId)).print()
```

Or record every LLM call: `instrument(db, { agent: 'my-bot', clients: [openai, anthropic] })`, or wrap any Vercel AI SDK model with `zizkadbMiddleware(db, { agent: 'my-bot' })`.

</details>

**Or record every LLM call with one line** (Python): OpenAI and every OpenAI-compatible API (DeepSeek, GLM, Kimi, Qwen, Groq, Ollama, vLLM, ...), Anthropic, Google Gemini, Mistral, Cohere, AWS Bedrock, the native `ollama` package, LiteLLM, and models run in-process with `llama-cpp-python` or Hugging Face `transformers`:

```python
import zizkadb
from zizkadb import ZizkaDB

zizkadb.instrument(ZizkaDB(host="http://localhost:8000"), agent="my-bot")
# Use OpenAI, Anthropic or LiteLLM as usual: every call, tool call and tool
# result is recorded with its cause, plus token usage. No db.log() needed.
```

From the terminal: `zizkadb why <event_id>`, or turn a bad session into a pytest regression test with `zizkadb test from-session <session_id> --agent my-bot`. Full guide: **[CONNECT.md](CONNECT.md)**

---

## What it does

Use ZizkaDB to keep an **audit trail of AI agents** in production, explain any decision from cause to effect, and give agents memory across runs. Everything in this table is in the open-source edition.

| | Function | What you get |
| --- | --- | --- |
| **Explain** | `db.why(event_id)` | The causal chain behind any event |
| | `db.at(agent, timestamp)` | What the agent knew at a past moment |
| | `db.behavior_change(agent, window)` | What changed against the previous period, as measured checks with the counts on both sides |
| | Event timeline (dashboard) | Each agent's events over time as spikes by event type, errors in red; click any spike to open its events and why chain |
| **Memory** | `db.context_for(agent, task)` | Relevant past events as a prompt block (relevance × importance × recency) |
| | `db.search(query, mode=)` | Keyword search out of the box; hybrid keyword + vector with embeddings |
| | `db.log(..., supersedes=, importance=)` | Replace an outdated fact; weight what matters |
| **Audit** | `db.verify_chain(agent)` | Proof that no event was edited, removed or reordered |
| | `metadata.written_by` | Which credential wrote each event (API key, dashboard user or dev key), set by the server and sealed into the checksum |
| | `ZizkaDB(agent_version=...)` | The prompt or config version that ran, recorded on every event |
| | `db.forget(key, value)` | GDPR erasure, including the search index, leaving a tombstone (no content; its chain link and checksum let someone with database access confirm an exact guessed event) |
| | `db.export_events(agent)` / `db.import_events(...)` | Portable NDJSON copy; move between self-host and Cloud |
| **Control** | `db.log_review(agent, decision_id, "overridden", reviewer)` / `db.oversight(agent)` | A person's review of each decision, and the share reviewed and overridden |
| | `db.guard(agent)` / `db.suspend(agent, reason)` / `db.resume(...)` | A stop button: the agent checks it before acting, and every suspension is in its chain |
| | `db.log_change(agent, version, summary, approved_by=)` | Change register: what changed in each version, how it was tested, who approved it |
| | `db.set_threshold(agent, check, min_pass_pct)` / `db.accuracy(agent)` | The pass rate a check must reach, declared in advance; report health follows it |
| | `ZizkaDB(redact=["email", "iban"])` | Personal data masked in your process, before an event is sent |
| | `db.export_subject(id)` / `db.erase_subject(id)` | Everything recorded about one person, and its erasure |
| **Operate** | `db.log(..., idempotency_key=)` / `db.log_batch(events)` | Safe retries; up to 500 events per request |
| | `db.iter_events(agent)` | Every event, cursor-paged |
| | Server settings | Retention, redaction, read-only and expiring keys, `/metrics`, backup and restore |

The controls are explained in [docs/integrate/controls.md](docs/integrate/controls.md). `db.report(agent)` brings them together with health, failed checks and behavior change.

How the integrity checks work: every event is stored with a SHA-256 checksum over its content and audit fields (agent, session, parent, timestamp, sequence), and `GET /v1/events/verify` reports any row whose fields no longer match. Events are also hash-chained per agent, so `GET /v1/events/chain` proves no event was removed, inserted or reordered.

<p align="center">
  <a href="https://db.zizka.ai"><img src="docs/assets/readme-hero-dashboard.png" alt="ZizkaDB dashboard: causal chain of an AI agent decision and its tamper-evident audit trail" width="900"/></a>
</p>

---

## Regulations: EU AI Act, DORA and GDPR

ZizkaDB produces the records these regulations ask for. It **supports** your obligations; no tool makes a system compliant on its own, and your processes, risk management and human oversight stay yours.

| Regulation | What it asks | How ZizkaDB supports it |
| --- | --- | --- |
| **EU AI Act** (Regulation (EU) 2024/1689) | Art. 12: automatic logging of events over the system's lifetime | Every agent event recorded with its cause, checksummed and hash-chained |
| | Art. 19 and 26(6): keep logs for at least six months | Retention per agent; on Cloud and Enterprise, a minimum retention that cannot be lowered |
| | Art. 9(8) and 15: accuracy measured against thresholds set in advance | `db.set_threshold()` declares the target in the agent's chain; `db.accuracy()` measures checks against it |
| | Art. 14 and 26(5): human oversight, and the ability to stop the system | `db.log_review()` records who reviewed each decision; `db.guard()` stops a suspended agent |
| | Art. 72: post-market monitoring | Measured behavior change between periods; `db.report()` with review coverage and thresholds |
| | Annex IV: changes over the system's lifecycle | `db.log_change()` change register, with the version on every event |
| **DORA** (Regulation (EU) 2022/2554) | Art. 17: detect, record and classify ICT-related incidents | Reconstruct an incident from the agent's own record, in order |
| | Art. 9(4)(e): ICT changes recorded, tested and approved | `db.log_change()` with what was tested and who approved it |
| | Keep ICT risk inside your control | Self-host inside your own ICT environment, or Enterprise in your VPC |
| **GDPR** (Regulation (EU) 2016/679) | Art. 15 and 22: explain an automated decision | The causal chain behind the decision, from `db.why()` |
| | Art. 15 and 20: access and portability | `db.export_subject()`: every event about one person, with its checksum |
| | Art. 17: right to erasure | `db.forget()` erases personal data and leaves a content-free tombstone, so the chain still verifies; on Cloud and Enterprise, a legal hold blocks erasure of data needed for legal claims (Art. 17(3)(e)) |
| | Data minimisation and location | Personal data masked in the SDK before sending, secrets redacted before storage; your own servers, or Cloud on AWS in Frankfurt |

More detail for compliance teams, including sub-processors and data location: [db.zizka.ai/trust](https://db.zizka.ai/trust).

---

## Open source, Cloud and Enterprise

ZizkaDB comes in three editions. They share the same engine: the same event model, causal links, checksums and hash chain.

- **Open source** (this repository): free, AGPL-3.0, on your own servers. One agent with one API key.
- **[ZizkaDB Cloud](https://db.zizka.ai)**: managed by us on AWS in Frankfurt (eu-central-1). Several agents, the controls run by named people across all of them, and the records and documents auditors and regulators ask for.
- **[ZizkaDB Enterprise](https://db.zizka.ai/enterprise)**: single-tenant in your own VPC and region, with a commercial licence and a supported install.

| | Open source | Cloud (Pro / Team) | Enterprise (VPC) |
| --- | :---: | :---: | :---: |
| **Record and explain** | | | |
| Event logging with causal links, `why()`, `at()`, session replay | ✅ | ✅ | ✅ |
| Keyword search; hybrid search with embeddings; `context_for()` memory | ✅ | ✅ | ✅ |
| Behavior change between periods, as measured checks | ✅ | ✅ | ✅ |
| Python & TypeScript SDKs, MCP server, REST API, framework integrations | ✅ | ✅ | ✅ |
| **Integrity** | | | |
| SHA-256 checksum and per-agent hash chain, `verify_chain()` | ✅ | ✅ | ✅ |
| Credential and agent version sealed into each event | ✅ | ✅ | ✅ |
| GDPR erasure with content-free tombstones | ✅ | ✅ | ✅ |
| Retention, redaction before storage, NDJSON export and import | ✅ | ✅ | ✅ |
| Hourly RFC 3161 trusted timestamps of each chain head ([guide](docs/integrate/trusted-timestamps.md)) | ✅ | ✅ | ✅ |
| **Controls for an agent** ([guide](docs/integrate/controls.md)) | | | |
| Human review records, review coverage and signs of rubber-stamping | ✅ | ✅ | ✅ |
| Suspend switch the agent checks before acting | ✅ | ✅ | ✅ |
| Change register of versions, tests and approvals | ✅ | ✅ | ✅ |
| Accuracy thresholds declared in advance, pass rates by group | ✅ | ✅ | ✅ |
| Redaction in the SDK before sending | ✅ | ✅ | ✅ |
| One person's records: export and erasure | ✅ | ✅ | ✅ |
| **Compliance controls across the organisation** | | | |
| Reviews and suspensions by signed-in people, review policies (two reviewers and more) | — | ✅ | ✅ |
| Alerts by email or signed webhook, and incidents with AI Act, DORA and GDPR reporting deadlines | — | ✅ | ✅ |
| Access log: every read and export of the records, hash-chained | — | ✅ | ✅ |
| People affected: restriction of processing, requests with their deadlines, decision explanations | — | ✅ | ✅ |
| Documents for auditors and regulators: controls summary, post-market monitoring, Annex IV, FRIA, record of processing, incident report | — | ✅ | ✅ |
| Evidence pack: a ZIP of an agent's events, chain links, erasure receipts and timestamps, with a `verify.py` your auditor runs offline | — | ✅ | ✅ |
| Legal hold, per agent or account: blocks retention, erasure and deletion | — | ✅ | ✅ |
| Minimum retention that can be raised but never lowered | — | ✅ | ✅ |
| Auditor keys: read-only access to every agent | — | ✅ | ✅ |
| **Scale and operation** | | | |
| Agents (one API key each) | 1 | Pro 3 · Team 10 | 5 · 50 · unlimited |
| Events per month | No cap | Pro 500,000 · Team 1,500,000 | By agreement |
| Fleet view and ranking of every agent | — | — | ✅ |
| Where your data lives | Your servers | AWS Frankfurt (eu-central-1), multi-tenant | Your VPC and region, single-tenant |
| Licence | AGPL-3.0 (MCP server MIT) | Cloud terms | Commercial licence, no AGPL obligations |
| Support | Community ([Discussions](https://github.com/ZIZKA-AI-SL/ZizkaDB/discussions)) | Email (Pro) · Priority (Team) | Install and integration workshop |
| Price | Free | €29 / €69 per month | Annual licence |
| | [Quickstart](#quickstart-60-seconds) | [Sign up](https://db.zizka.ai/signup/plan) | [Talk to us](https://db.zizka.ai/enterprise#contact) |

Cloud and Enterprise limits are enforced by those services; this repository enforces one agent with one API key. The controls for an agent are in this repository; the organisation-wide compliance controls are not. Data moves between editions with `db.export_events()` and `db.import_events()`.

---

## How it works

```mermaid
flowchart LR
    A[Your agent<br/>SDK · LangChain · CrewAI · LiveKit · OpenClaw] -->|events + parent_id| B[ZizkaDB API]
    D[Dashboard] --> B
    M[MCP server<br/>Cursor · Claude] --> B
    B --> P[(PostgreSQL<br/>events · hash chain · keyword search)]
    B -.->|embeddings on| Q[(Qdrant<br/>vector search)]
    B --> R[(Redis<br/>cache · rate limits)]
```

- **Postgres is the source of truth.** Every event stores its parent (`why()` is one recursive query), its checksum and its link in the agent's hash chain. Keyword search is Postgres full-text search, so search works with nothing else installed.
- **Qdrant is optional.** With embeddings on (OpenAI or a local model), events are also indexed for vector search, and search becomes hybrid. Design decisions: [docs/adr/](docs/adr/).

---

## Use with your AI assistant (MCP)

Ask Cursor or Claude *"why did support-bot call lookup_order?"* and get the chain back, or *"how many of loan-agent's decisions were reviewed this month?"* and get the oversight figures. Tools include `why`, `verify_chain`, `get_report`, `log_check`, `log_review`, `get_oversight`, `agent_status`, `get_accuracy`, `get_changes` and `export_subject`. Add this to your MCP config:

```json
{
  "mcpServers": {
    "zizkadb": {
      "command": "uvx",
      "args": ["zizkadb-mcp"],
      "env": { "ZIZKADB_HOST": "http://localhost:8000" }
    }
  }
}
```

For ZizkaDB Cloud, use `ZIZKADB_API_KEY` instead. Setup for each client: [mcp/README.md](mcp/README.md). The MCP server is MIT-licensed; everything else is AGPL-3.0 ([NOTICE](NOTICE)).

---

## ZizkaDB vs Langfuse, LangSmith and Mem0: causality, not just traces or recall

LLMOps and AI observability platforms such as Langfuse and LangSmith **observe** span trees. Memory layers such as Mem0 **recall** facts. ZizkaDB **records why** each decision happened, keeps it as **auditable memory**, and lets you **prove** the record is intact. Use it alongside a tracer if you already have one.

| | ZizkaDB | LLM tracing tools | Agent memory layers |
| --- | :---: | :---: | :---: |
| Explicit cause → effect links | ✅ | Span nesting | — |
| One-call root cause (`db.why()`) | ✅ | Manual trace reading | — |
| Time-travel to past agent state | ✅ | — | — |
| Memory for future runs (`db.context_for()`) | ✅ | — | ✅ |
| Tamper-evident hash chain, verifiable in one call | ✅ | — | — |
| GDPR erasure that leaves proof (tombstones) | ✅ | — | — |
| Self-hosted search with no LLM key | ✅ | — | — |

— means not a core feature of that category; check each tool for specifics.

---

<a id="more"></a>

<details open>
<summary><strong>FAQ</strong></summary>

**What is ZizkaDB?**  
An audit trail database for AI agents, for regulated industries in Europe. It records every agent action as an event linked to the event that caused it, so you can see why a decision was made (`why()`), what the agent knew at any past moment (`at()`), and prove the history wasn't changed (`verify_chain()`). It's the record of what the agent actually did, independent of the LLM.

**Is ZizkaDB free?**  
Self-hosting is free and open source (AGPL-3.0; the MCP server is MIT): one agent with one API key, data on your own servers. [ZizkaDB Cloud](https://db.zizka.ai) is the paid managed service, with several agents and the compliance controls. [Enterprise](https://db.zizka.ai/enterprise) runs in your own VPC under a commercial licence. See [Open source, Cloud and Enterprise](#open-source-cloud-and-enterprise).

**Which features are not in the open-source edition?**  
Several agents per account, evidence packs, legal hold, minimum retention, auditor keys and the fleet view. They are part of ZizkaDB Cloud and Enterprise. Everything needed to record, explain and verify one agent's history is open source, including hourly RFC 3161 trusted timestamps.

**Where is ZizkaDB Cloud hosted?**  
On AWS in Frankfurt, Germany (eu-central-1). Events, vectors and backups stay in that region. The sub-processors are listed on [db.zizka.ai/trust](https://db.zizka.ai/trust). Self-hosted and Enterprise keep everything on your own infrastructure.

**Does ZizkaDB make us EU AI Act compliant?**  
No tool does that on its own. ZizkaDB produces the automatic, tamper-evident records that Article 12 asks for and keeps them as long as you set (Articles 19 and 26 require at least six months). Your processes, risk management and human oversight are still yours.

**Do I need to clone this repo?**  
No. The curl quickstart downloads config and Docker images only.

**Do I need an API key locally?**  
No. `http://localhost:8000` uses a built-in dev key.

**Do I need an OpenAI key?**  
No. Logging, `why()`, time travel, keyword search and `context_for()` work without one. Add an OpenAI key, or run a local embedding model (`EMBEDDINGS_PROVIDER=local` with Ollama, LM Studio or vLLM), for hybrid vector search.

**How is ZizkaDB different from an agent memory layer like Mem0?**  
A memory layer stores facts to recall. ZizkaDB stores what the agent did and *why*, linked step by step, and serves the relevant part back as memory (`context_for()`). The same record is a tamper-evident audit log, so memory, debugging and compliance come from one source.

**Is ZizkaDB an agentic database?**  
Yes. ZizkaDB is an agentic database: an operational database for AI agents rather than a general-purpose store. Its records are built for agent auditability: causal links, SHA-256 checksums and a hash chain, which together act as cryptographic telemetry for AI agents.

**Is ZizkaDB an observability tool?**  
No. Observability and LLMOps tools such as Langfuse or LangSmith show you span trees of what happened. ZizkaDB is an auditability platform: every event points to the event that caused it, `db.why()` returns the chain, and `db.verify_chain()` proves the record was never changed. It works next to an observability tool if you already have one.

**Can I use ZizkaDB as an audit log for the EU AI Act (Article 12)?**  
Yes, as the record-keeping part: every event is checksummed and hash-chained per agent, `verify_chain()` proves nothing was edited, removed or reordered, and GDPR erasure leaves a tombstone. It supports your obligations and is part of EU AI Act compliance work; it doesn't make a system compliant on its own.

**How do I prove the logs weren't changed?**  
`db.verify_chain(agent)` (or `GET /v1/events/chain`) rechecks every checksum and link and returns the chain head. Store the head somewhere else; checking again later from that head proves nothing before it was rewritten. To keep that copy out of reach of whoever controls the database, set `TSA_URL`: every hour ZizkaDB has an RFC 3161 Time-Stamping Authority sign each agent's newest link, and `scripts/verify_anchor.py` checks the stamps ([docs/integrate/trusted-timestamps.md](docs/integrate/trusted-timestamps.md)). To stamp by hand instead, see [docs/integrate/anchor-chain-head.md](docs/integrate/anchor-chain-head.md). ZizkaDB Cloud and Enterprise also put the stamps in the evidence pack.

**My server's login page asks for an admin token. Where is it?**  
A server install generates one on first start. Single container: `docker exec zizkadb sed -n 's/^GEN_SELFHOST_ADMIN_TOKEN=//p' /data/secrets.env`. Full stack: the `SELFHOST_ADMIN_TOKEN` you set in `infra/.env`. After signing in, create your API key in **Settings**.

**Where does my data go?**  
When you self-host, everything stays on your machine. The server and dashboard make no outside requests; the SDKs send one anonymous install ping, which `ZIZKADB_TELEMETRY=false` turns off. Details: [docs/telemetry.md](docs/telemetry.md).

**`zizkadb demo` says connection refused?**  
The stack isn't running. Start it with the curl command above or `bash scripts/setup-local.sh`.

</details>

<details>
<summary><strong>Docs & community</strong></summary>

| | |
| --- | --- |
| Worked example | [worked/01-support-order-delay](worked/01-support-order-delay/) |
| Examples | [examples/](examples/) |
| Self-hosting | [DEVELOPMENT.md](DEVELOPMENT.md) · [wiki/Self-Hosting](https://github.com/ZIZKA-AI-SL/ZizkaDB/wiki/Self-Hosting) |
| Integrate any agent | [docs/integrate/](docs/integrate/) |
| Issues · Discussions | [Issues](https://github.com/ZIZKA-AI-SL/ZizkaDB/issues) · [Discussions](https://github.com/ZIZKA-AI-SL/ZizkaDB/discussions) |
| Security | [SECURITY.md](SECURITY.md) |
| AI-assisted development | [AGENTS.md](AGENTS.md) |

</details>

## Downloads

All-time downloads of every ZizkaDB package, refreshed daily. The total badge at the top is the sum of these.

| Package | Registry | Downloads | Source |
| --- | --- | --- | --- |
| `zizkadb-sdk` (Python SDK) | PyPI | [![zizkadb-sdk](https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2FZIZKA-AI-SL%2FZizkaDB%2Fbadges%2Fdownloads-pypi-zizkadb-sdk.json)](https://pepy.tech/projects/zizkadb-sdk) | [pepy.tech](https://pepy.tech/projects/zizkadb-sdk) · [pypi.org](https://pypi.org/project/zizkadb-sdk/) |
| `zizkadb-mcp` (MCP server) | PyPI | [![zizkadb-mcp](https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2FZIZKA-AI-SL%2FZizkaDB%2Fbadges%2Fdownloads-pypi-zizkadb-mcp.json)](https://pepy.tech/projects/zizkadb-mcp) | [pepy.tech](https://pepy.tech/projects/zizkadb-mcp) · [pypi.org](https://pypi.org/project/zizkadb-mcp/) |
| `zizkadb-langchain` | PyPI | [![zizkadb-langchain](https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2FZIZKA-AI-SL%2FZizkaDB%2Fbadges%2Fdownloads-pypi-zizkadb-langchain.json)](https://pepy.tech/projects/zizkadb-langchain) | [pepy.tech](https://pepy.tech/projects/zizkadb-langchain) · [pypi.org](https://pypi.org/project/zizkadb-langchain/) |
| `zizkadb-crewai` | PyPI | [![zizkadb-crewai](https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2FZIZKA-AI-SL%2FZizkaDB%2Fbadges%2Fdownloads-pypi-zizkadb-crewai.json)](https://pepy.tech/projects/zizkadb-crewai) | [pepy.tech](https://pepy.tech/projects/zizkadb-crewai) · [pypi.org](https://pypi.org/project/zizkadb-crewai/) |
| `zizkadb-sdk` (TypeScript SDK) | npm | [![zizkadb-sdk npm](https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2FZIZKA-AI-SL%2FZizkaDB%2Fbadges%2Fdownloads-npm-zizkadb-sdk.json)](https://npm-stat.com/charts.html?package=zizkadb-sdk) | [npm-stat.com](https://npm-stat.com/charts.html?package=zizkadb-sdk) · [npmjs.com](https://www.npmjs.com/package/zizkadb-sdk) |
| `@zizka-ai/zizkadb` (OpenClaw plugin) | ClawHub | [![zizkadb ClawHub](https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2FZIZKA-AI-SL%2FZizkaDB%2Fbadges%2Fdownloads-clawhub-zizka-ai-zizkadb.json)](https://clawhub.ai/plugins/@zizka-ai/zizkadb) | [clawhub.ai](https://clawhub.ai/plugins/@zizka-ai/zizkadb) |
| `zizkadb-openclaw` (OpenClaw plugin) | npm | [![zizkadb-openclaw npm](https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2FZIZKA-AI-SL%2FZizkaDB%2Fbadges%2Fdownloads-npm-zizkadb-openclaw.json)](https://npm-stat.com/charts.html?package=zizkadb-openclaw) | [npm-stat.com](https://npm-stat.com/charts.html?package=zizkadb-openclaw) · [npmjs.com](https://www.npmjs.com/package/zizkadb-openclaw) |

---

## Contributors

Thanks to everyone who has helped build ZizkaDB. Want to join? Read [CONTRIBUTING.md](CONTRIBUTING.md) or pick up an [open issue](https://github.com/ZIZKA-AI-SL/ZizkaDB/issues).

<!-- CONTRIBUTORS:START -->
<table>
  <tr>
    <td align="center" width="25%"><a href="https://github.com/saadamjad"><img src="https://github.com/saadamjad.png?size=120" width="64" alt="saadamjad"/><br/><sub>saadamjad</sub></a></td>
    <td align="center" width="25%"><a href="https://github.com/Zizka-ai"><img src="https://github.com/Zizka-ai.png?size=120" width="64" alt="Zizka-ai"/><br/><sub>Zizka-ai</sub></a></td>
    <td align="center" width="25%"><a href="https://github.com/arshadgit23"><img src="https://github.com/arshadgit23.png?size=120" width="64" alt="arshadgit23"/><br/><sub>arshadgit23</sub></a></td>
    <td align="center" width="25%"><a href="https://github.com/rajandevkota98"><img src="https://github.com/rajandevkota98.png?size=120" width="64" alt="rajandevkota98"/><br/><sub>rajandevkota98</sub></a></td>
  </tr>
  <tr>
    <td align="center" width="25%"><a href="https://github.com/Subhajitdas99"><img src="https://github.com/Subhajitdas99.png?size=120" width="64" alt="Subhajitdas99"/><br/><sub>Subhajitdas99</sub></a></td>
    <td align="center" width="25%"><a href="https://github.com/saadwashmen"><img src="https://github.com/saadwashmen.png?size=120" width="64" alt="saadwashmen"/><br/><sub>saadwashmen</sub></a></td>
    <td align="center" width="25%"><a href="https://github.com/VarunGore36"><img src="https://github.com/VarunGore36.png?size=120" width="64" alt="VarunGore36"/><br/><sub>VarunGore36</sub></a></td>
    <td align="center" width="25%"><a href="https://github.com/mikeaig4real"><img src="https://github.com/mikeaig4real.png?size=120" width="64" alt="mikeaig4real"/><br/><sub>mikeaig4real</sub></a></td>
  </tr>
  <tr>
    <td align="center" width="25%"><a href="https://github.com/aqilaziz"><img src="https://github.com/aqilaziz.png?size=120" width="64" alt="aqilaziz"/><br/><sub>aqilaziz</sub></a></td>
    <td align="center" width="25%"><a href="https://github.com/pingkui"><img src="https://github.com/pingkui.png?size=120" width="64" alt="pingkui"/><br/><sub>pingkui</sub></a></td>
    <td align="center" width="25%"><a href="https://github.com/AIandI0x1"><img src="https://github.com/AIandI0x1.png?size=120" width="64" alt="AIandI0x1"/><br/><sub>AIandI0x1</sub></a></td>
    <td align="center" width="25%"><a href="https://github.com/lamenting-hawthorn"><img src="https://github.com/lamenting-hawthorn.png?size=120" width="64" alt="lamenting-hawthorn"/><br/><sub>lamenting-hawthorn</sub></a></td>
  </tr>
  <tr>
    <td align="center" width="25%"><a href="https://github.com/nabeeltahirdeveloper"><img src="https://github.com/nabeeltahirdeveloper.png?size=120" width="64" alt="nabeeltahirdeveloper"/><br/><sub>nabeeltahirdeveloper</sub></a></td>
    <td align="center" width="25%"><a href="https://github.com/s0sta"><img src="https://github.com/s0sta.png?size=120" width="64" alt="s0sta"/><br/><sub>s0sta</sub></a></td>
    <td align="center" width="25%"><a href="https://github.com/abdurrehman616"><img src="https://github.com/abdurrehman616.png?size=120" width="64" alt="abdurrehman616"/><br/><sub>abdurrehman616</sub></a></td>
    <td align="center" width="25%"><a href="https://github.com/danielhagever"><img src="https://github.com/danielhagever.png?size=120" width="64" alt="danielhagever"/><br/><sub>danielhagever</sub></a></td>
  </tr>
  <tr>
    <td align="center" width="25%"><a href="https://github.com/eaz1337"><img src="https://github.com/eaz1337.png?size=120" width="64" alt="eaz1337"/><br/><sub>eaz1337</sub></a></td>
    <td align="center" width="25%"><a href="https://github.com/HafizHamzaShahid"><img src="https://github.com/HafizHamzaShahid.png?size=120" width="64" alt="HafizHamzaShahid"/><br/><sub>HafizHamzaShahid</sub></a></td>
    <td align="center" width="25%"><a href="https://github.com/mbilalzeeshan"><img src="https://github.com/mbilalzeeshan.png?size=120" width="64" alt="mbilalzeeshan"/><br/><sub>mbilalzeeshan</sub></a></td>
    <td align="center" width="25%"><a href="https://github.com/nabeeltahirpsy"><img src="https://github.com/nabeeltahirpsy.png?size=120" width="64" alt="nabeeltahirpsy"/><br/><sub>nabeeltahirpsy</sub></a></td>
  </tr>
  <tr>
    <td align="center" width="25%"><a href="https://github.com/AbdelazizBs"><img src="https://github.com/AbdelazizBs.png?size=120" width="64" alt="AbdelazizBs"/><br/><sub>AbdelazizBs</sub></a></td>
    <td align="center" width="25%"><a href="https://github.com/Mephistopheles9631"><img src="https://github.com/Mephistopheles9631.png?size=120" width="64" alt="Mephistopheles9631"/><br/><sub>Mephistopheles9631</sub></a></td>
    <td align="center" width="25%"><a href="https://github.com/Qalbeabbas-12"><img src="https://github.com/Qalbeabbas-12.png?size=120" width="64" alt="Qalbeabbas-12"/><br/><sub>Qalbeabbas-12</sub></a></td>
    <td align="center" width="25%"><a href="https://github.com/towfiq-ul"><img src="https://github.com/towfiq-ul.png?size=120" width="64" alt="towfiq-ul"/><br/><sub>towfiq-ul</sub></a></td>
  </tr>
</table>
<!-- CONTRIBUTORS:END -->

---

<p align="center">
  <sub>AGPL-3.0 · MCP server MIT · Disable telemetry: <code>export ZIZKADB_TELEMETRY=false</code><br/>
  This repo is the open-source self-host stack. The operator console and VPC deploy live in a private repo (<a href="docs/REPO_SPLIT.md">why</a>).</sub>
</p>
