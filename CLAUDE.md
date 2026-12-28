# ZizkaDB — Claude Code Guide

ZizkaDB is a causal event database for AI agents. It lets you log every agent action, trace exactly why a decision was made (`db.why()`), time-travel to any past state (`db.at()`), and inject relevant memory into future runs (`db.context_for()`). It is an open-source (AGPL-3.0) FastAPI + Next.js 14 product deployed on a single EC2 instance.

---

## Stack at a glance

| Layer | Technology | Entry point |
|---|---|---|
| API | FastAPI 0.111 + asyncpg (no ORM) | `core/main.py` — 13 routers at `/v1/` |
| Database | PostgreSQL 16 + pgvector | `core/db/schema.sql` + `core/db/connection.py` |
| Vector search | pgvector 0.8+ (in Postgres) | `events.embedding vector(1536)`, HNSW cosine index `idx_events_embedding` |
| Cache | Redis 7 | Embedding cache (24 h TTL) — cache key uses `hashlib.sha256`, not `hash()` |
| Dashboard | Next.js 14 App Router | `dashboard/app/` |
| Python SDK | `zizkadb-sdk` (PyPI) | `sdk/python/zizkadb/client.py` |
| TypeScript SDK | `zizkadb-sdk` (npm) | `sdk/typescript/src/index.ts` |
| Integrations | `zizkadb-langchain`, `zizkadb-crewai`, `zizkadb-livekit`, `zizkadb-langgraph`, OpenClaw plugin (`zizkadb-openclaw` npm / `@zizka-ai/zizkadb` ClawHub) | `integrations/` (standalone) + LangChain/CrewAI bundled in `sdk/python/zizkadb/integrations/` |
| MCP server | `zizkadb-mcp` (PyPI, **MIT**) | `mcp/zizkadb_mcp/server.py` |
| Infra | Docker Compose + single image | `infra/docker-compose.yml` (prod) + `infra/docker-compose.dev.yml` (dev overlay) · `infra/allinone/` (one container: Postgres, Redis, API, dashboard; used by the quickstart and Redu Cloud via `redu.md`) |
| CI | GitHub Actions | `.github/workflows/ci.yml` (lint+tests+vitest) · `integration.yml` (weekly stack) · `publish-images.yml` (GHCR on `v*` tag) |

---

## Module map

| Directory | What it is |
|---|---|
| `core/` | FastAPI backend — all business logic, auth, DB, vector search, Redis |
| `dashboard/` | Next.js 14 marketing + authenticated dashboard. Source of truth: `dashboard/DASHBOARD_KNOWLEDGE_BASE.md` |
| `sdk/python/` | Async Python client + `zizkadb init` CLI |
| `sdk/typescript/` | TypeScript/JS HTTP client |
| `integrations/` | Standalone LangChain, CrewAI, LiveKit and LangGraph adapter packages, plus the OpenClaw plugin (TypeScript) |
| `mcp/` | MCP server (MIT license — not AGPL) |
| `infra/` | Docker Compose files, nginx, deploy scripts |
| `scripts/` | Dev setup, release, smoke test, DB seed scripts |
| `docs/adr/` | Architecture Decision Records — explains *why* key decisions were made |
| `wiki/` | GitHub wiki source (14 pages, pushed separately) |
| `examples/` | 6 self-contained runnable example agents (+ `examples/CLAUDE.md`) |
| `worked/` | Worked debugging demos |

---

## Local dev setup

```bash
git clone https://github.com/ZIZKA-AI-SL/ZizkaDB.git && cd ZizkaDB
bash scripts/setup-local.sh
```

Services after startup:

| Service | URL |
|---|---|
| API | http://localhost:8000 |
| Swagger | http://localhost:8000/swagger |
| Dashboard | http://localhost:3001 |
| Postgres | localhost:5432 |
| Redis | localhost:6379 |

Dev login: http://localhost:3001/login → "Open my dashboard" (no email needed).
Dev API key: `zizkadb_dev_local` (auto-accepted when `ENV=development`).

---

## Running tests

```bash
# Python linter (ruff binary location on this machine)
/Users/apple/Library/Python/3.14/bin/ruff check core/ sdk/python/ mcp/ integrations/

# Core API unit tests
pytest core/tests/ -m "not integration" -v

# Core API integration tests (requires running stack)
ZIZKADB_RUN_INTEGRATION=1 pytest core/tests/ -m integration -v

# Python SDK tests
pytest sdk/python/tests/ -v

# MCP server tests
pytest mcp/tests/ -v

# TypeScript SDK tests
cd sdk/typescript && npm test

# Dashboard (vitest + build gate)
cd dashboard && npm run lint && npm test && npm run build
```

---

## Key architectural decisions

> Full rationale in `docs/adr/`. Summary:

**Causal lineage** — `parent_event_id` on the `events` table + PostgreSQL recursive CTE. `db.why(event_id)` walks backward through the chain. No separate causality table.

**Vectors in Postgres** — Each event's embedding is stored in `events.embedding` and searched with pgvector (`core/services/vector_search.py`: tenant and agent filter, iterative scan on 0.8+, a custom plan per query). There is no second store: erasing an event removes its vector in the same transaction (ADR-010).

**Auth split** — Two FastAPI dependency functions:
- `get_tenant` (`core/api/deps.py`): accepts API keys + JWTs. Use for SDK-callable routes (`/v1/events`, `/v1/search`, `/v1/memory`, etc.)
- `require_dashboard_session` (`core/api/deps.py`): JWT only, rejects API keys. Use for any route that accesses `user_id`, manages API keys, or performs destructive ops. (There is no admin router / `require_admin` in this codebase.)
- `assert_agent_allowed(tenant, agent_id)` (`core/api/deps.py`): call at the top of any per-agent analytics route AND any SDK read scoped to one agent (`memory/context`, `memory/diff`, `events/why`, `events/impact`) to enforce scoped-key isolation.

**Billing stub** — `billing_status_payload()` always returns `has_access: True`. No Stripe or payment provider is wired. The architecture is ready for Stripe to be added; billing routes exist but are stubs.

**Rate limiting** — `core/services/rate_limiter.py` (`RateLimiter` + `RedisStorage`/`InMemoryStorage`). OTP login, the AI `/v1/agents/{id}/suggestions` throttle, community and demo-request routes use Redis-backed limits shared across workers, falling back to in-memory (per-worker) only if Redis is unavailable (`check_rate_fail_open`). OTP uses Redis when `ENV=production` or `OTP_RATE_LIMIT_STORAGE=redis`. Background: `docs/adr/005-in-process-rate-limiting.md`.

**Single-container image** (`infra/allinone/`) — `ENV=production` by default; the quickstart passes `ENV=development`. The entrypoint generates the JWT secrets, `SELFHOST_ADMIN_TOKEN` and the Postgres password into `/data/secrets.env` (missing keys only, atomic write) and re-applies the role password when it changes. `front-proxy.js` owns port 3001: `/v1`, `/health`, `/swagger`, `/openapi.json` go to the API (:8000), the rest to the dashboard (127.0.0.1:3002, built with an empty `NEXT_PUBLIC_API_URL`). It appends the peer to `X-Forwarded-For`; the image trusts only loopback (`TRUSTED_PROXIES=127.0.0.1,::1`), so a platform proxy's range must be added per deployment. CORS defaults to the dashboard address in both modes (local mode also accepts the well-known dev key, so never widen it to `*`). Without `ZIZKADB_PUBLIC_URL`, production leaves `PUBLIC_API_URL` unset so links follow the request address. A well-known `DEV_API_KEY` is dropped in production with a warning; an operator's unique one is kept. Image checks live in CI as `node --test infra/allinone/`; run the full container verification before changing the entrypoint.

**SDK host resolution** — explicit `host` → `ZIZKADB_HOST` → legacy `AGENTDB_HOST` → ZizkaDB Cloud when an API key is given (Python `client.py`, TypeScript `index.ts`; blank values count as unset). Templates and examples pass `host = HOST or (None if API_KEY else "http://localhost:8000")` so they also work with the SDK already on PyPI.

**Audit chain** — `services/audit_chain.py`: each event stores `chain_hash = sha256(prev + ":" + checksum)` per agent, written under the `agents` row lock. Any code that deletes events must do it through `delete_and_tombstone()` (one statement: the `DELETE`, its tombstones with the row's checksum, and the real count; then one chained erasure receipt per affected agent, ADR-009 H3), after taking the per-event locks with `lock_events()` (forget and retention do; deleting a whole agent drops its tombstones too), or `GET /v1/events/chain` reports a break (the verifier also checks each receipt's count and digest against the tombstones that name it). Retention (`services/retention.py`, background task under an advisory lock) does the same. The write path also records each agent's newest link (`agents.chain_head_seq` / `chain_head_hash`) for the verifier only, and keeps evidence in `chain_head_breaks` when it finds that link gone; never compute a link from the head. **Trusted timestamps** (`services/anchoring.py` + `services/timestamping.py`, on when `TSA_URL` is set): an hourly background task under an advisory lock puts each agent's newest link into a Merkle tree and has an RFC 3161 TSA sign the root (`chain_anchors`, `chain_anchor_leaves`); only the root leaves the server. Keep `leaf_hash()` identical in `scripts/verify_anchor.py`. `parent_event_id` is a soft link (no foreign key), so a deleted parent never blocks deletes or changes a child's checksum.

**Who wrote an event** — `services/writer.py`: every API write passes `written_by=writer_of(tenant)` to `write_event()`, which stores it as `metadata.written_by` (`api_key` with `key_id`/`key_prefix`, `dashboard` with `user_id`, or `dev_key`), replacing any client value, so the checksum and hash chain seal it. Imports keep the exporting server's writer as `metadata.written_by_original`. A new route that writes events must pass `written_by` too.

**Redaction** — `services/redaction.py` runs in `write_event()` before the size check and the checksum: secret-named keys are always redacted, patterns only with `REDACT_PATTERNS`. Never store or log the pre-redaction payload.

**Health** — `/health` is liveness only (always 200). `/health/deep` returns 503 when Postgres or Redis is down, or (with embeddings enabled) pgvector is missing.

**Schema migrations** — Fresh install: `core/db/schema.sql` (run by Docker on first boot). Running install: `ALTER TABLE IF EXISTS` in `core/db/connection.py::init_db()` (runs on every startup). Always write idempotent DDL.

**Entitlements** — `PLAN_ENTITLEMENTS` dict in `core/services/entitlements.py` is the single source of truth for per-plan caps (API keys and agents). **Self-hosted is one agent with one API key**, always enforced (`limits_enforced()` is true whenever `DEPLOYMENT_MODE=self_hosted`) and not overridable by env. The agent cap is applied in `core/services/agent_limits.py` on every path that can create an agent (dashboard create, first event for a new agent name, key binding); existing agents are never blocked. Multi-agent features are ZizkaDB Cloud only — never add multi-agent capability to self-hosted. Managed plans can be tuned with `API_KEY_LIMIT_<PLAN>` / `MAX_AGENTS_<PLAN>`. Never hardcode plan limits anywhere else.

---

## Coding conventions

### Python (core/, sdk/python/, mcp/, integrations/)
- Async everywhere — `async def`, `await`, `asyncpg` (never SQLAlchemy)
- Connection pool from `core/db/connection.py::get_pool()` — never open connections directly
- FastAPI `Depends()` for auth — see auth split above
- Style: follow surrounding code; ruff is the linter and enforcer
- `core/api/utils.py` has shared `client_ip()` and `check_rate()` — use these, never duplicate

### TypeScript / Dashboard (dashboard/)
- Next.js 14 App Router; interactive pages are Client Components (`'use client'`)
- No React Query, SWR, Redux, Zustand, or Context — local `useState`/`useEffect` only
- All API calls go through `dashboard/lib/api.ts::apiFetch` — never raw `fetch`
- Auth split: middleware reads `access-token` cookie; client JS reads `localStorage`
- No Prettier — match surrounding style (2-space, single quotes, no semicolons)
- Wrap `useSearchParams` pages in `<Suspense>`; guard async effects with `let cancelled = false`

### TypeScript SDK (sdk/typescript/)
- Sync constructor: `new ZizkaDB({ apiKey: '...' })`
- camelCase everywhere: `parentId`, `eventId`, `sessionId` (Python SDK is snake_case)

---

## Critical invariants — never break these

1. **Auth deps**: never put `require_dashboard_session` routes on `get_tenant` — API-key holders must not be able to manage keys or access user data. Routes that write or delete through an API key use `get_writer_tenant`, which refuses read-only keys.
2. **Route paths**: never rename `/v1/...` paths without updating `dashboard/lib/api.ts` — there is no runtime contract enforcement between backend and dashboard.
3. **`assert_agent_allowed()`**: every per-agent analytics route and scoped SDK read (`agent_stats`, `list_sessions`, `agent_baseline`, `agent_behavior_change`, `time_travel`, `report`, `token-usage`, `token-optimization`, `suggestions`, `memory/context`, `memory/diff`, `events/why`, `events/impact`, `events/verify`, `events/chain`, and every `/v1/compliance/agents/{agent}/...` control route in `api/controls.py`) must call this.
4. **Entitlements single source**: plan caps live only in `core/services/entitlements.py::PLAN_ENTITLEMENTS`.
5. **Idempotent DDL**: all schema changes must use `IF NOT EXISTS` / `IF EXISTS` — the same migration runs on fresh installs and live databases.
6. **`docker-compose.yml` is production**: never add `--reload` or `../core:/app` volume mounts to the base compose file. Those belong in `docker-compose.dev.yml`.
7. **Data ports stay private**: `infra/docker-compose.yml` publishes Postgres/Redis on `127.0.0.1` only. Never publish them on all interfaces.
8. **Self-hosted security**: development mode is opt-in. Only `ENV=development` enables the hardcoded dev API keys (`zizkadb_dev_local`), `/v1/auth/dev-token` and one-click sign-in; an unset or misspelt `ENV` is production (`core/services/runtime_env.py`). Never set `ENV=development` on a reachable deployment, and gate any new dev-only behaviour on `is_dev_mode()`, never on a raw `os.getenv("ENV")` comparison.
9. **`NEXT_PUBLIC_DEV_MODE`**: must be `false` in any public-facing deployment — when `true`, the dashboard login screen is bypassed entirely (no OTP required).

---

## Key cross-cutting update rules

| If you change… | Also update… |
|---|---|
| Any `/v1/` route or response shape | `dashboard/lib/api.ts` types + `dashboard/DASHBOARD_KNOWLEDGE_BASE.md` §17.3 |
| Auth / billing / signup flow | `dashboard/DASHBOARD_KNOWLEDGE_BASE.md` §18 |
| DB schema | `core/db/schema.sql` + `core/db/connection.py::init_db()` + KB §21 |
| Plan entitlements | Only `core/services/entitlements.py::PLAN_ENTITLEMENTS` |
| What any component sends by default (pings, third-party requests) | `docs/telemetry.md` + CHANGELOG, before it ships (Redu agreement §4) |
| Single-container image (ports, env, secrets, proxy) | `redu.md` + README single-container section + `wiki/Self-Hosting.md` |
| SDK version | Bump `sdk/python/pyproject.toml`, `sdk/typescript/package.json` and `core/main.py` `API_VERSION` together (`scripts/publish-packages.sh` refuses mismatched SDK versions). `mcp/` has its own version line, bumped by maintainers at release (not in feature PRs) if `mcp/` changed since the last one: `mcp/pyproject.toml`, `mcp/server.json`, `mcp/zizkadb_mcp/__init__.py` and the fallback in `mcp/zizkadb_mcp/server.py` |

---

## Where to find deeper context

| Resource | Location |
|---|---|
| AI-assisted development map | `docs/ai/README.md` |
| Team coding standards (44 sections) | `docs/ai/CODING_STANDARDS.md` |
| Repo mapping for AI | `docs/ai/ZIZKADB_MAPPINGS.md` |
| Dashboard source of truth (~1,100 lines) | `dashboard/DASHBOARD_KNOWLEDGE_BASE.md` |
| Architecture decisions (why) | `docs/adr/` |
| Cursor rules (per-area conventions) | `.cursor/rules/` — **`coding-standards.mdc` and `ai-knowledge-base.mdc` always apply** |
| Agent entry (all tools) | `AGENTS.md` |
| Release workflow | `.cursor/skills/zizkadb-release/SKILL.md` |
| Wiki (14 pages) | `wiki/` or https://github.com/ZIZKA-AI-SL/ZizkaDB/wiki |
| REST API explorer | http://localhost:8000/swagger |
| Self-hosting guide | `wiki/Self-Hosting.md` |
| Redu Cloud deploy recipe | `redu.md` |
| What ZizkaDB sends by default | `docs/telemetry.md` |
