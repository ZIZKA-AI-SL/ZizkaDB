# REST API

**Base URL:** `https://db.zizka.ai`  
**Prefix:** `/v1/...`  
**Auth:** `Authorization: Bearer <api_key>` or dashboard JWT  
**Explorer:** [db.zizka.ai/swagger](https://db.zizka.ai/swagger)

## Log event

```http
POST /v1/events
Content-Type: application/json
Authorization: Bearer zizkadb_live_...

{
  "agent": "my-bot",
  "event": "user_message",
  "data": { "text": "hello" },
  "parent_id": null,
  "session_id": "sess_001"
}
```

Response **201:**

```json
{
  "event_id": "...",
  "timestamp": "...",
  "sequence_no": 112,
  "checksum": "..."
}
```

A new `agent` name must be 1–255 characters of letters, numbers, dots, dashes and underscores, starting with a letter or number (the same rule as `/v1/agents/{agent_id}`). Other names get a 400 that states the rule (an empty or over-long name is a 422 from request validation). Agents stored before this rule keep accepting events. The same 400 comes from any route that takes an `agent` when an unassigned API key is first used with a name that does not exist yet, because that first use binds the key to the agent.

`checksum` is a SHA-256 over tenant, agent, event type, data, parent, session, timestamp, sequence number and metadata. Check it with `GET /v1/events/{event_id}/verify` or `GET /v1/events/verify?agent=my-bot` (page with `before_seq`).

## Query events

```http
GET /v1/events?agent=my-bot&limit=50
Authorization: Bearer ...
```

## Semantic search

```http
POST /v1/search
{"query": "billing errors", "agent": "my-bot", "limit": 10}
```

## Why (causal chain)

```http
GET /v1/events/{event_id}/why?depth=10
```

With a key scoped to one agent, a chain whose cause was recorded by another agent ends with `chain_complete: false` and `continues_in: {agent, event_id}`.

## Timeline

```http
GET /v1/agents/{agent}/timeline?from=<ISO time>&to=<ISO time>
```

Event counts per time bucket and event type for the agent's event timeline; every event when the window holds at most 1,500, and error events always individually.

## Agents

| Method | Path | Description |
|--------|------|-------------|
| GET | `/v1/agents` | List agents (a key not yet bound to an agent gets `[]`) |
| POST | `/v1/agents` | Create agent + first key (dashboard JWT only) |
| DELETE | `/v1/agents/{id}` | Delete agent + events + keys |
| POST | `/v1/agents/{id}/test-event` | Dashboard test (JWT) |
| GET | `/v1/agents/{id}/api-keys` | List keys |
| POST | `/v1/agents/{id}/api-keys` | Create key (dashboard JWT only) |
| DELETE | `/v1/agents/{id}/api-keys/{key_id}` | Revoke key |

## Auth / keys

| Method | Path | Description |
|--------|------|-------------|
| POST | `/v1/auth/request-otp` | Send OTP — body `{email, intent:"login"|"signup"}`. Login returns **404** if email unknown; signup returns **409** if already registered, and **403** on a self-hosted instance. At most 10 codes per email and 30 per client in 15 minutes (**429**). |
| POST | `/v1/auth/verify-otp` | Get JWT — body `{email, otp, intent:"login"|"signup", gdpr_consent?, marketing_consent?}`. Login only works for existing users; signup requires `gdpr_consent:true` for new accounts. |
| POST | `/v1/auth/api-keys` | Tenant-wide key (dashboard JWT only) |
| GET | `/v1/auth/api-keys` | List all keys |
| GET | `/v1/auth/api-keys/usage` | Plan key quota `{plan, limit, used, unlimited, at_limit}` |
| DELETE | `/v1/auth/api-keys/{id}` | Revoke key |

**API key creation** requires a dashboard login session (JWT), not an API key. Active keys per tenant are limited by plan (Self-Hosted 1; on ZizkaDB Cloud Pro 3, Team 10, with agents capped at the same numbers; unknown/no plan unlimited); exceeding the limit returns `409` with `{detail:{code:"api_key_limit_reached", plan, limit, used}}`. Enforcement is gated by the `API_KEY_LIMITS_ENFORCED` server flag; self-hosted deployments resolve their plan via `DEPLOYMENT_MODE=self_hosted`, not the `users.plan` column.

## Memory

| Method | Path | Description |
|--------|------|-------------|
| POST | `/v1/memory/context` | Prompt-ready context for an agent (`agent` required) |
| GET | `/v1/memory/diff` | What changed after a session |
| DELETE | `/v1/memory/forget` | GDPR-style delete by a `data` field, or a `metadata` field with `"field": "metadata"` (for one person: `filter_key: "subject_id"`) (agent-scoped key: own agent only; unbound key: 400; dashboard: tenant-wide). Embeddings are stored in the deleted rows, so they go in the same transaction; erased events leave tombstones and an erasure receipt. The account's cached vectors are cleared too: `cache_cleared` is false if Redis could not be reached, and they then expire within 24 hours |

Scoped API keys must match the `agent` on these routes (`assert_agent_allowed`).

## Analytics (per agent)

| Method | Path | Description |
|--------|------|-------------|
| GET | `/v1/agents/{id}/report` | Date-ranged report (`from`, `to`, `granularity`) |
| GET | `/v1/agents/{id}/suggestions` | Evidence-backed AI suggestions (`refresh=1` bypasses cache) |
| GET | `/v1/agents/{id}/baseline` | Behavioral baseline |
| GET | `/v1/agents/{id}/token-usage` | Token/cost aggregation |
| GET | `/v1/agents/{id}/token-optimization` | Deterministic token-waste detectors |

## Controls (per agent)

Guide: [docs/integrate/controls.md](https://github.com/ZIZKA-AI-SL/ZizkaDB/blob/main/docs/integrate/controls.md). Reads need a key of that agent or a dashboard session; changes need a read-write key of that agent or a dashboard session.

| Method | Path | Description |
|--------|------|-------------|
| POST | `/v1/events` with `"event": "review"` | A person's review: `parent_id` = the decision, `data.decision` (approved, overridden, rejected), `data.reviewer` |
| GET | `/v1/compliance/agents/{agent}/oversight` | Share of decisions reviewed and overridden, reviewers, time to review (`from`, `to`, `decision_events`) |
| GET | `/v1/compliance/agents/{agent}/status` | Whether the agent is suspended |
| POST | `/v1/compliance/agents/{agent}/suspend` · `/resume` | Suspend or resume, with `{"reason"}`; written into the agent's chain |
| GET | `/v1/compliance/agents/{agent}/suspensions` | Suspension history |
| POST · GET | `/v1/compliance/agents/{agent}/changes` | Register a version (`version`, `summary`, `model`, `prompt_sha256`, `tools`, `tested`, `approved_by`); list the register and versions seen |
| PUT | `/v1/compliance/agents/{agent}/thresholds/{check}` | Declare a pass rate (`min_pass_pct`, `min_samples`, `note`) |
| GET | `/v1/compliance/agents/{agent}/thresholds` · `/accuracy` | Declared thresholds; pass rates against them (`group_by`) |
| GET | `/v1/compliance/subjects/{subject_id}/export` | Every event linked to `metadata.subject_id` |

## Health

```http
GET /health
→ {"status":"ok","version":"0.1.0"}
```

`GET /health/deep` checks Postgres, Redis and vector search (pgvector). Use that for real dependency status; `/health` is liveness only.

## Common status codes

| Code | Meaning |
|------|---------|
| 201 | Event created |
| 401 | Invalid/revoked API key |
| 403 | Agent-scoped key used with wrong agent name |
| 404 | Agent or event not found |
| 422 | Validation error (e.g. invalid demo request source) |
| 429 | Rate limit exceeded |

## Demo requests (public, no auth)

Landing **Book demo** form.

```http
POST /v1/demo-requests
Content-Type: application/json

{
  "first_name": "Ada",
  "last_name": "Lovelace",
  "email": "ada@example.com",
  "company_name": "Example Corp",
  "website": "https://example.com",
  "position": "Head of Platform",
  "source": "landing",
  "botcheck": ""
}
```

| Field | Required | Notes |
|-------|----------|-------|
| `first_name`, `last_name`, `email`, `company_name`, `website` | yes | Trimmed server-side |
| `position` | no | Role/title (max 120 chars) |
| `source` | no | Allowlist: `landing`, `newsletter` — invalid → **422** |
| `botcheck` | no | Honeypot; non-empty → **400** |

Response **201:** `{ "id": "<uuid>", "created_at": "<iso>" }`. Rate limit: 8 requests / hour / IP (**429**). Listing demo requests is a managed-cloud operator action — there is no `/v1/admin` router in this OSS repo.
