# Changelog

All notable changes to this project are documented here.

Format based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Fixed

- **Keyword search finds identifiers and stays fast at scale.** Found by the second paper's cost experiment:
  - A hyphenated identifier such as `C-123457` is indexed by Postgres as `c` and `-123457`. The query side dropped the sign, so the id itself never matched: at a million events, searching it took 12 s and returned other claims. Events containing every word of the query, parsed the way the index parsed them, now come first; prefix matches fill up after them.
  - Only the 2,000 newest matching events are ranked. A word found in most events no longer makes a query rank the whole history.
  - The check that hides superseded facts now uses its index (`metadata ? 'supersedes'`). It was scanning every event for each result.

  At a million events, queries take 3 to 150 ms instead of 3 to 12 s.
- **Start-up no longer hangs when several workers start together.** If an index had to be built (a new database, or an upgrade that adds one), the worker building it and the workers waiting for it waited for each other forever (#520).

### Changed

- **The offline verifier compares with an earlier export event by event.** `--previous` used to check only that the earlier export's newest link and timestamps were still in the chain. It now also checks every link it had, so it reports:
  - an event hidden as a tombstone without an erasure receipt, which the chain alone cannot show because the tombstone keeps the link;
  - an erased event that came back;
  - links removed or changed.

  Erasures with a receipt since the earlier export are listed as notes. Found while preparing the second paper's tamper experiment.
- **The offline verifier streams the bundle.** It no longer loads every event: it reads the file in passes and keeps only the links it looks up later. It compares with an earlier export side by side, in sequence order. Checking a 300,000-event bundle against an earlier one took 1.5 GB of memory before and 24 MB now, so a 10-million-event record can be checked on an ordinary laptop.

### Added

- **Exports are recorded.** The evidence bundle, the event export and the export of one person's records each add a `data_exported` record to the chain of the agent whose data left. It says who exported, when and with what options, and holds no exported content. A person is named only by the SHA-256 of their `subject_id`. The event export file stops just before its own record, so importing it elsewhere does not carry it.
- **Offline verification for auditors.** `GET /v1/compliance/evidence?agent=` exports one agent's record as an evidence bundle (NDJSON, one snapshot): events, tombstones, erasure receipts, recorded head breaks, and trusted timestamps with their signed tokens. `verifier/zizkadb_verify.py` checks it without contacting ZizkaDB. It is one file, uses only the standard library and `openssl`, and recomputes every checksum, link, receipt and Merkle proof and the TSA signatures. `--previous` and `--known-head` catch a history that was rebuilt or rolled back, for example by a restored backup. `include_content=false` exports without event content, for auditors who must not see personal data. See docs/integrate/offline-verification.md.

### Fixed

- **A large forget can finish (#324).** A forget took one advisory lock per matching event, all in one transaction. On default Postgres settings a forget matching more than about 12,000 events ran out of shared memory and returned 500 on every retry, so that data could not be erased through the API. It now erases in batches of 1,000, one transaction each, as retention does. Each batch writes its own tombstones and erasure receipt, so a forget of 2,500 events adds three receipts. If a batch fails, the batches before it stay erased and a retry erases the rest.
- **Forget keeps agents' event counts right (#322).** A forget did not lower `agents.event_count`, so the agent list reported more events than existed. Every erasure now lowers each agent's count by the rows it deleted, in the same statement.
- **Erasures also clear cached vectors.** The Redis embedding cache kept the vector of each embedded text, including search queries, for up to 24 hours after the text was erased, and a vector can reveal part of its text. Cache keys are now per account. `forget`, agent delete and account delete clear that account's cache, and report `cache_cleared` (false if Redis could not be reached, in which case entries expire within 24 hours). Old cache entries, which were shared between accounts, are removed at startup. Retention deletes are not affected: events old enough to be retained are not in a 24-hour cache.

## [1.1.0] - 2026-12-23

Released packages: `zizkadb-sdk` 1.1.0 (PyPI and npm), `zizkadb-crewai` 0.1.6, `zizkadb-langgraph` 0.1.3, `zizkadb-livekit` 0.2.4, server images `v1.1.0`. `zizkadb-mcp` 0.2.1, `zizkadb-langchain` 0.1.5 and `zizkadb-openclaw` 0.1.2 are unchanged. This release also ships every fix listed under [1.0.1], which was withdrawn before its packages were published.

**Before upgrading:**

- **A `infra/docker-compose.yml` install:** settings in `infra/.env` that were silently ignored now take effect (from 1.0.1). If `EVENT_RETENTION_DAYS` is set there, events older than that **are deleted** within the hour, as documented. Remove the line first if you want to keep them.
- **Monitoring that reads `/health/deep`:** the `qdrant` check is now `vector_search`. The REST API under `/v1` is unchanged.
- **Qdrant:** see "Upgrading" under Changed. There is nothing to migrate.

### Security

- **Self-hosted instances no longer expose the website's public forms.** The community board, image upload, demo requests and newsletter sign-up took anonymous writes on every install. They now return 404 on self-hosted, except in local development.
- **Strangers cannot sign up on a self-hosted instance.** With email configured, `POST /v1/auth/request-otp` accepted sign-ups from anyone. New accounts were separate from the owner's data.
- **Sign-in codes are limited per client** (30 in 15 minutes), as well as per email address.
- **Data nested more than 200 levels deep is a 400** instead of a 500.

### Changed

- **Qdrant is removed: vectors are stored and searched in Postgres with pgvector.** Every embedding was already written to `events.embedding` with an HNSW index; search now reads it there.
  - **Erasure is one transaction.** `forget`, `erase_subject`, retention and agent and account deletion remove an event and its vector together. Before, the vector was deleted from Qdrant in a separate call, and `forget` refused to run while Qdrant was down.
  - **Filtered search is complete.** With pgvector 0.8 or later, search keeps scanning until it has the number of results asked for (`hnsw.iterative_scan`), and each query is planned for its own tenant and agent. Postgres can answer a narrow search by sorting that agent's vectors exactly. `VECTOR_EF_SEARCH` (default 40) trades speed for recall on large tenants.
  - **One container fewer.** The quickstart no longer downloads Qdrant (77.5 MB of the 440 MB of images). The single-container image can turn on semantic search with `EMBEDDINGS_ENABLED=true`, because the vectors live in its bundled Postgres.
  - **Backups and restores include the vectors.** `infra/backup-qdrant.sh` and `scripts/download-qdrant.sh` are removed.
  - `/health/deep` reports `vector_search` (the pgvector version, and whether iterative scan is available) instead of `qdrant`. `vector_cleanup` in delete responses is always `true`, and is kept for existing clients.
  - **Upgrading:** nothing to migrate, because the vectors are already in Postgres. Start-up updates the pgvector extension when a newer one is installed (the `pgvector/pgvector:pg16` image has it). It also adds the embedding column and index on installs that lack them. Then remove the old container and its data: `docker rm -f zizkadb_qdrant`, and `docker volume ls | grep qdrant_data` to find the volume to delete. A leftover `QDRANT_URL` only logs a warning.
- An API key's "last used" time is updated at most once a minute, so requests with the same key no longer wait for each other.

### Fixed

- **Report windows are UTC on every server.** Times without a zone were sent to Postgres as the server's local time. On a server whose clock is not UTC, the timeline, token usage, reports and other date filters were shifted by the offset. An hour-long timeline on a UTC+1 server showed no events. Docker images run in UTC and were not affected. Every database connection now reads such times as UTC.

### Integrations

`zizkadb-crewai` 0.1.6 (needs `zizkadb-sdk` 1.1.0), `zizkadb-langgraph` 0.1.3 and `zizkadb-livekit` 0.2.4 ([#488](https://github.com/ZIZKA-AI-SL/ZizkaDB/issues/488)).

- **CrewAI:** `ZizkaDBCrewAIListener` works with current CrewAI. It records kickoff, tasks with their output, the result and failures as one ordered chain. `listener.flush()` waits until everything is stored.
- **LangGraph:** nodes form one chain within a session without `db.track()`, and parallel nodes fork from the same parent.
- **LiveKit:** each tool call and its result are recorded once, in order, with the output. Before, the result appeared twice: live without the output, and again from the session report.

## [1.0.1] - withdrawn

**Withdrawn:** the packages were not published and `latest` stays on 1.0.0. These fixes ship in [1.1.0]. Fixes found while testing the 1.0.0 release ([#486](https://github.com/ZIZKA-AI-SL/ZizkaDB/issues/486)).

**Before upgrading a `infra/docker-compose.yml` install:** settings in `infra/.env` that were silently ignored now take effect. If `EVENT_RETENTION_DAYS` is set there, events older than that **are deleted** within the hour, as documented. Remove the line first if you want to keep them.

### Fixed

- **Documented settings reach the containers.** `infra/docker-compose.yml` did not pass on `REDACT_KEYS`, `REDACT_PATTERNS`, `EVENT_RETENTION_DAYS`, `RETENTION_INTERVAL_SECONDS`, `METRICS_TOKEN`, `MAX_EVENT_BYTES`, `MAX_REQUEST_BYTES`, `CONTEXT_RECENCY_HALF_LIFE_DAYS`, `EMBEDDINGS_PROVIDER`, `LOCAL_EMBEDDINGS_*`, `ANTHROPIC_BASE_URL`, `ANTHROPIC_VERSION`, `EMAIL_SMTP_TIMEOUT` or `OTP_RATE_LIMIT_STORAGE`, so personal data that `REDACT_PATTERNS` should have removed was stored. Events already stored are not changed. The single-container image was not affected.
- **Email redaction no longer stalls on long text.** The `email` pattern took quadratic time on text without spaces (about 6 seconds for 100 KB) in the server and in both SDKs. It now takes linear time and matches exactly the same addresses.
- **LangChain 1.x runs form one causal chain.** Agents and `prompt | llm | parser` chains raised callback errors and split into unconnected events.
- **One Python client works from several event loops.** LangChain and CrewAI run some callbacks in another thread's event loop, where logging failed with "bound to a different event loop".
- **`zizkadb why <event_id>` prints the chain** instead of `CausalChain(length=1)`.
- **The CrewAI template and example run on current CrewAI**, which no longer accepts LangChain's `ChatOpenAI`. They use CrewAI's own `LLM` class.
- **Network failures raise `ZizkaDBError`** in both SDKs: server down, dropped connection, timeout. The original error is the cause (`__cause__` in Python, `cause` in TypeScript). Code that caught `httpx` errors or `TypeError` from SDK calls should catch `ZizkaDBError`.
- **Phone and card redaction leave UUIDs alone.** Digit groups inside event, run and tool-call ids were replaced with `[REDACTED:phone]`.
- **Card numbers are labelled `[REDACTED:card]`** when `phone` is listed before `card`.
- **A NUL character (`%00`) in a URL is a 400** instead of a 500 or, on `GET /v1/events/export`, a dropped connection.
- **`scripts/setup-local.sh` works next to a running Postgres or Redis.** It picks free ports for the data services and saves them as `POSTGRES_PORT`, `REDIS_PORT`, `QDRANT_PORT` and `QDRANT_GRPC_PORT`.
- **Suggestions says "not configured" on a fresh clone** instead of failing with a 401: the sample AI keys in `.env.example` are gone, and older copies of them count as unset.
- **`zizkadb init` templates are complete:** `openai` lists its dependency, `livekit` includes a runnable agent, and every template has the `.env.example` its instructions mention. The agents now load `.env`, which they ignored before, and the samples no longer contain a fake key.

## [1.0.0] - 2026-12-16

Released packages: `zizkadb-sdk` 1.0.0 (PyPI and npm), server images `v1.0.0`. `zizkadb-mcp` keeps its own version numbers (0.2.1, MCP Registry listing 0.2.2). No breaking changes from 0.9.1: upgrade by installing the new packages.

**ZizkaDB 1.0 is stable.** From this release ZizkaDB follows semantic versioning. Within 1.x the REST API under `/v1`, the public SDK methods, the MCP tools and the record format stay compatible, and records written by any 1.x release verify with every later 1.x release. Breaking changes wait for 2.0 and come with a migration guide. See [Versioning and stability](README.md#versioning-and-stability).

### Documentation

- The MCP Registry entry (`mcp/server.json`, listing version 0.2.2) adds the hosted server at `https://db.zizka.ai/mcp` next to the `zizkadb-mcp` 0.2.1 package. The README and `mcp/README.md` show how to connect by URL.
- The README states the versioning and stability promise, and `SECURITY.md` names the supported release line.

## [0.9.1] - 2026-12-09

Released packages: `zizkadb-sdk` 0.9.1 (PyPI and npm), `zizkadb-mcp` 0.2.1 (PyPI and the MCP Registry), server images `v0.9.1`. No code changes from 0.9.0.

### Changed

- **Package metadata follows the compliance positioning.** The PyPI and npm descriptions, keywords and README introductions now describe ZizkaDB as the compliance database for AI agents in regulated industries: decisions recorded with their cause, human review, a suspend switch, a change register and accuracy thresholds that support EU AI Act, DORA and GDPR obligations. PyPI classifiers add the financial and insurance audience and the database, security and logging topics; the PyPI pages link the changelog and the compliance guide; the npm package links its issues and its folder in the repository. The MCP Registry description is updated to match.

## [0.9.0] - 2026-12-09

Released packages: `zizkadb-sdk` 0.9.0 (PyPI and npm), `zizkadb-mcp` 0.2.0 (PyPI and the MCP Registry), server images `v0.9.0`. The LangChain, CrewAI, LangGraph, LiveKit and OpenClaw integrations are unchanged and work with SDK 0.9.0.

**Highlights**

- **Controls for one agent:** human review records, a suspend switch, a change register, accuracy thresholds, redaction in the SDKs before sending, and export and erasure of one person's records ([guide](docs/integrate/controls.md)).
- **Check results:** reports count failed checks on answers apart from runtime errors, and say when answer quality is not measured.
- **Trusted timestamps in open source:** hourly RFC 3161 timestamps of each agent's chain head.
- **Behavior change, measured:** a period against the period before it, as checks with the counts on both sides.
- **MCP 0.2.0:** `get_report`, `log_check`, `get_suggestions`, `log_review`, `get_oversight`, `agent_status`, `get_accuracy`, `get_changes`, `export_subject`.

**Upgrading:** `GET /v1/agents/{agent}/behavior-change` returns measured checks instead of `behavior_change_pct` and its verdicts, and the agent report's `drift` field is now `behavior_change`. The new SDK methods need a 0.9.0 server; older servers return 404 for them.

### Added

- **Controls for one agent: human review, a suspend switch, a change register, accuracy thresholds, redaction in the SDKs and one person's records.** In the Python and TypeScript SDKs, the REST API and MCP. Guide: [docs/integrate/controls.md](docs/integrate/controls.md).
  - **Human review records:** `log_review(agent, decision_id, decision, reviewer, reason=)` / `logReview(...)` records a person's review (approved, overridden, rejected) as a child of the decision. `GET /v1/compliance/agents/{agent}/oversight` (`oversight()`) gives the share of decisions reviewed and overridden, distinct reviewers, median time to review, unreviewed decisions and signs of rubber-stamping.
  - **Suspend switch:** `guard(agent)` raises `AgentSuspendedError` while the agent is suspended; `is_suspended`, `status`, `suspend(agent, reason)` and `resume(agent, reason)`. Routes: `GET .../status`, `POST .../suspend`, `POST .../resume`, `GET .../suspensions`. Each suspension and resumption is written into the agent's chain with who did it and why.
  - **Change register:** `log_change(agent, version, summary, model=, prompt=, tools=, tested=, approved_by=)` / `logChange(...)` registers a version once (`POST .../changes`); the prompt is hashed in the SDK and only its SHA-256 is sent. `changes()` also lists every `agent_version` seen in events and whether it is registered.
  - **Accuracy thresholds:** `set_threshold(agent, check, min_pass_pct, min_samples=)` (`PUT .../thresholds/{check}`) declares the pass rate a check must reach, recorded in the chain before the results; `accuracy()` gives each check against its threshold, overall and by group.
  - **Report:** a new `controls` section (suspension, review coverage, thresholds, versions registered in the period, versions not registered). A check below its declared threshold makes health `error`; a suspended agent makes it at least `attention`; recommendations name unreviewed decisions, rubber-stamping signs, new versions and unregistered versions.
  - **Redaction before sending:** `ZizkaDB(redact=["email", "phone", "card", "iban", "ipv4"], redact_keys=[...])` (TypeScript `redact`, `redactKeys`; env `ZIZKADB_REDACT`, `ZIZKADB_REDACT_KEYS`) masks matches and named fields in data and metadata inside your process, with the server's rules. `subject_id` and `agent_version` are kept; `metadata.sdk_redacted` counts the values masked. Off by default.
  - **One person's records:** `export_subject(subject_id)` (`GET /v1/compliance/subjects/{subject_id}/export`) returns every event linked to `metadata.subject_id` with its checksum and chain hash; `erase_subject(subject_id)` erases them with tombstones and receipts. `DELETE /v1/memory/forget` (and `forget()`) take `field: "metadata"` to match a metadata key.
  - **MCP:** new tools `get_report`, `log_check`, `get_suggestions`, `log_review`, `get_oversight`, `agent_status`, `get_accuracy`, `get_changes`, `export_subject`; `forget` takes `field`. Suspending, resuming and declaring thresholds are not MCP tools, so an assistant cannot change the controls it is held to.
- **Check results: reports now see answer quality, not only runtime errors.** An answer can run without any error and still fail your own checks. Log each result with `db.log_check(agent, check, passed, answer_id=...)` (Python) or `db.logCheck({ agent, check, passed, answerId })` (TypeScript), or over REST as event `check` with `data.passed` (a boolean) and `parent_id` set to the checked answer. The report's `summary.checks` gives total, passed, failed and the failed share. Any failed check makes health at least "needs attention", more than 10% failed makes it "error", and a recommendation says how many failed. Failed checks are not counted as runtime errors. When no check results are recorded, the report and dashboard now say that answer quality is not measured, instead of only "healthy". Guide: [docs/integrate/any-agent.md](docs/integrate/any-agent.md#check-results-answer-quality), which also lists the ways in for agents without Python code (TypeScript SDK, REST API, MCP).
- **Hourly RFC 3161 trusted timestamps, now in the open-source edition.** Set `TSA_URL` (for example `https://freetsa.org/tsr`, or a qualified eIDAS TSA for evidence) and every `ANCHOR_INTERVAL_SECONDS` (default 3600) ZizkaDB puts each agent's newest chain link into a Merkle tree and has the Time-Stamping Authority sign the root. Only the 32-byte root leaves the server; each agent's leaf keeps its inclusion proof. `GET /v1/compliance/anchors?agent=` lists the anchors; `GET /v1/compliance/anchors/{id}/token?agent=` returns the token for `openssl ts -verify`. New `scripts/verify_anchor.py` (standard library plus `openssl`) checks the proof, the TSA's signature and that today's chain still runs through the stamped link. Off when `TSA_URL` is unset. Guide: [docs/integrate/trusted-timestamps.md](docs/integrate/trusted-timestamps.md).

### Changed

- **Dashboard and site: the light ZizkaDB theme from db.zizka.ai.** Light canvas, white cards, indigo for everything interactive and a deep-indigo hero band and footer, replacing the dark slate and orange palette. Same token names (`lib/design-tokens.ts`, `components/marketing/marketing-theme.ts`), so every screen follows; event-type and status colours use deeper shades that stay readable on white, and controls show an indigo keyboard focus ring. Settings, API keys, docs, login, signup, the cookie banner and the subscribe popup were moved off hard-coded dark colours.
- **Behavior change is measured, not scored.** `GET /v1/agents/{agent}/behavior-change` now compares a period with the period of the same length just before it: the last 24 hours with the 24 hours before, the last 7 days with the 7 days before, and the same for 30 and 90 days (`window=24h|7d|30d|90d`, or `window=custom` with `from` and `to`). It returns a list of checks instead of a score: error rate, the share of each event type, step-to-step transition and tool or API, each tool's error rate, events per session and session duration. Each check has the counts on both sides (for example 68 of 4,000 events vs 120 of 4,000), the change, and the rule that flags it. A change is flagged only when it is large enough (for example 5 percentage points) and at least 3 standard errors from no change at that sample size (two-proportion z, or Welch's t for averages), so normal variation is not flagged. Each period needs at least 100 events; below that the response says `insufficient_data` with both counts. The rules are returned with every response, along with context such as a new `agent_version` and its first event. Preset periods end on a whole UTC hour, so the same request returns the same response and a result can be linked. The previous composite percentage and its verdicts (`behavior_change_pct`, `minor` / `noticeable` / `significant`) are gone from this endpoint; `from_ts` / `to_ts` still work as older names for `from` / `to`.
- **Dashboard: Agent Behavior shows those checks.** Windows are 24h, 7d (default), 30d and 90d; the page shows both periods with exact dates and counts, the checks that changed with the numbers on both sides, the checks that did not change on request, a new agent version as context, and how checks are flagged. Window and end are in the URL; **Copy link** gives a link that reopens exactly the same two periods. The "last 50 sessions" view is gone from the dashboard; `GET /v1/agents/{agent}/baseline` and `db.baseline()` are unchanged for existing callers.
- **Reports and suggestions use the same checks.** The agent report's `drift` field is replaced by `behavior_change` (the report period against the period of the same length before it). Report health is "drift" at 3 or more flagged checks and "needs attention" at 1 or more, and the recommendation lists the flagged changes. The behavior evidence given to Suggestions lists flagged checks instead of a percentage.
- **SDKs, CLI and MCP:** `db.behavior_change(agent, window, from_, to)` (Python) and `db.behaviorChange({ agent, window, from, to })` (TypeScript, typed result) accept `90d` and the new bounds; new CLI command `zizkadb behavior-change <agent> --window 7d`; new MCP tool `get_behavior_change`. `get_baseline` and `baseline()` are described as the older drift score.
- **The open-source dashboard has no Agent Fleets page.** Self-hosted is one agent; the managed-only fleet page, its table and its tab are removed from this repository, and `/dashboard/fleet` redirects to Activity. Docs and comments no longer mention agent fleets or agent-to-agent handoffs.
- **MCP server: clearer descriptions for `get_baseline`, `get_token_usage` and `get_token_optimization`.** Each now says what it measures, when to use it, every argument (allowed values, defaults, limits) and what it returns, so agents call them correctly. No behaviour change.

## [0.8.0] - 2026-11-19

Released packages: `zizkadb-sdk` 0.8.0 (PyPI and npm), server images `v0.8.0`, OpenClaw plugin 0.1.2 (ClawHub `@zizka-ai/zizkadb`, npm `zizkadb-openclaw`). `zizkadb-mcp` is unchanged at 0.1.14 (now also the latest version in the MCP Registry). The LangChain, CrewAI, LangGraph and LiveKit integrations are unchanged and work with SDK 0.8.0. OpenClaw plugin 0.1.0 and 0.1.1 were released earlier; 0.1.2 is part of this release.

**Upgrading a self-hosted install that never set `DEPLOYMENT_MODE`:** it now runs as self-hosted (one agent, one API key), so set `SELFHOST_ADMIN_TOKEN` in `infra/.env` to sign in to the dashboard.

**Highlights**

- **Event timeline.** A graph of each agent's events over time as vertical spikes, stacked by event type with errors in red; click any spike or dot to open its events, the why chain and the recorded data.
- **Every event records who wrote it.** `metadata.written_by` (API key, dashboard user or dev key) is set by the server and sealed by the checksum and hash chain.
- **Agent version.** `agent_version` / `agentVersion` / `ZIZKADB_AGENT_VERSION` stamps `metadata.agent_version` on every event, auto-capture included.
- **Open source stays one agent with one API key, by default.**

### Added
- **Agent version:** `agent_version` / `agentVersion` / `ZIZKADB_AGENT_VERSION` records `metadata.agent_version` on every event, including auto-capture.
- **Every event records who wrote it.** The server stores the credential behind each write as `metadata.written_by` (`api_key` with key id and prefix, `dashboard` with the user id, or `dev_key`). A client cannot set or change it, and the event checksum and the agent's hash chain cover it, so changing it afterwards fails `verify`. Imports keep the original writer as `written_by_original`. Events written before this release have no `written_by`.
- **Responsibility in the event timeline:** the details panel shows the agent, who wrote the event, the model and the agent version, and marks where the causal chain first went wrong (agent, writer and model of that step). Chains that cross agents name the agent of each step.
- **Event timeline in the dashboard:** an **Event timeline** button on Activity opens a graph of the agent's events against time, one colour per event type, errors as red dots with red spikes in the activity strip. Choose the window with 1h / 24h / 7 days / 30 days, exact From/To dates, a draggable 30-day overview strip, or by dragging across the graph. Clicking a dot shows its chat and step, the why chain, the chat with the event highlighted, the recorded data and the `zizkadb test from-session` command. Backed by a new endpoint, `GET /v1/agents/{agent}/timeline?from=&to=` (any key or session that can read the agent): counts per time bucket and event type, every event when the window holds at most 1,500, and error events always individually, so grouping never hides a failure.
- **OpenClaw plugin** 0.1.0 (`integrations/openclaw/`; ClawHub `@zizka-ai/zizkadb`, npm `zizkadb-openclaw`): records each OpenClaw turn as one causal chain (`user_message` → `tool_call` → `tool_result` → `llm_end` → `assistant_response`, plus `tool_error` / `agent_error`) with token usage, per conversation session. Observe-only, `captureContent: false` for metadata only, optional `zizkadb_why` and `zizkadb_search` tools. Tested inside a real OpenClaw 2026.11.3 gateway against a ZizkaDB server (`why()` complete, audit chain intact).

### Changed
- **Event timeline shows spikes.** The main graph is now vertical spikes: one bar per time slot, as tall as the number of events, coloured by event type, with errors as a red cap and count on top, so you see at a glance what spiked and where errors happened. Hover a spike for its breakdown; click a colour to list those events, or the red part to list the errors, then open any of them. The per-type lane view stays one click away (**By type**). The timeline API adds `errors_by_type` to each bucket.
- **OpenClaw plugin 0.1.2:** sends the anonymous install ping every ZizkaDB package sends, as its own package (`sdk: "openclaw"`), once per gateway process when it first connects to ZizkaDB. Before, the plugin was only counted through the bundled TypeScript SDK. Same fields as the SDKs, nothing new collected; `ZIZKADB_TELEMETRY=false` turns it off. Documented in the plugin README and `docs/telemetry.md`.

### Fixed
- **Dashboard empty states no longer say events come only "with the SDK".** The Events tab of a new agent, the agent keys section and Settings now name every way to send events: the REST API, an SDK, MCP or a framework integration.
- **Event timeline: clicking a grouped dot opens its events.** When the window holds more than 1,500 events, dots stand for groups; a click used to zoom into that time slot, which did nothing once the window was at its 5-minute minimum, so a dense run (thousands of events a minute) could never be opened. A grouped dot now lists its events in the side panel (50 at a time, up to 1,000, with "Zoom in to this time" while the window can still narrow), and each opens its full details with a link back to the list.
- **Open source stays one agent with one API key, by default and in every SDK.** `DEPLOYMENT_MODE` now defaults to `self_hosted` in the code and in `infra/docker-compose.yml` (it defaulted to `managed`, where plan caps were off, so a stack started without `infra/.env` allowed any number of agents and keys); only ZizkaDB Cloud sets `managed`. The open-source SDKs (Python, TypeScript) and MCP server have no multi-agent features: unreleased multi-agent helpers are removed. Multiple agents are a ZizkaDB Cloud feature, used through the Cloud API and hosted MCP server. **Upgrading a self-hosted install that never set `DEPLOYMENT_MODE`:** it now runs as self-hosted, so set `SELFHOST_ADMIN_TOKEN` in `infra/.env` to sign in to the dashboard (the self-hosted dashboard already expected this).
- **ZizkaDB Cloud plan numbers match the service:** Pro 3 agents and 3 API keys and 500,000 events a month, Team 10 agents and 10 API keys and 1,500,000 events a month (one API key per agent), in `PLAN_ENTITLEMENTS`, the pricing cards, the README, the trust page (now with an agents column), the docs and `.env.example`. The notes saying event caps are "not enforced" are gone: ZizkaDB Cloud enforces them. Self-hosted is unchanged: one agent, one API key, no monthly cap.
- **why() for a key scoped to one agent no longer reports a cut-off chain as complete.** When the cause was recorded by another agent, the response now says `scoped_agent_limited: true`, `chain_complete: false`, and `continues_in: {agent, event_id}` (no content), for `GET /v1/events/{id}/why` and `GET /v1/sessions/{session}/why/{id}`. Dashboard sessions still see the whole chain.
- **Creating an agent with metadata Postgres cannot store** (a lone UTF-16 surrogate, a NUL character, NaN or Infinity) returns **400** naming the field, instead of a 500, with the same check event writes use (#410 by @xh123637).

### Security
- **OpenClaw plugin dev dependencies:** `undici` 6.28.0 → 6.29.1 (TLS certificate validation bypass and denial of service; GHSA alerts #105, #108, #109) and `zod` 4.6.5 → 4.6.7 (memory exhaustion, GHSA-mrhx-c7xc-m3w5), through `overrides` in `integrations/openclaw/package.json`. Both came only from the `openclaw` dev dependency (via its bundled `npm`); the published plugin bundles neither, so installed plugins are unaffected and need no update.
- **OpenClaw plugin 0.1.1:** the optional `zizkadb_why` and `zizkadb_search` tools are limited to the conversation they run in (from OpenClaw's trusted tool context, not model arguments). Search asks the server for that conversation's events only; `why` answers "not found" for another conversation's event and drops foreign ancestors; no tools without a conversation. Results are labelled as untrusted historical data. Fixes the cross-conversation disclosure (MCP01) and stored prompt-injection (MCP06) findings of ClawHub's scan of 0.1.0. The tools were off by default; recording is unchanged.

### Documentation
- **Anchoring the chain head** (`docs/integrate/anchor-chain-head.md`): how to keep `chain_head` outside the database operator's reach (an RFC 3161 timestamp from a timestamp authority, with copies held by another party) and check later from it with `after_seq` / `anchor`. Tested: deleting the newest events and moving the recorded head back passes a full check but fails the anchored check with `anchor_mismatch`. Linked from the README FAQ, CONNECT.md, ADR-009 and the security assessment.

## [0.7.0] - 2026-11-11

Released packages: `zizkadb-sdk` 0.7.0 (PyPI and npm), `zizkadb-mcp` 0.1.14, server images `v0.7.0`. The LangChain, CrewAI, LangGraph and LiveKit integrations are unchanged and work with SDK 0.7.0. No server upgrade steps.

**Highlights**

- **One-line auto-capture.** `zizkadb.instrument(db, agent=...)` (Python) and `instrument(db, { agent, clients })` (TypeScript) record every LLM call, tool call and tool result as causally linked events with token usage, so `db.why()` works with no `db.log()` calls. Covers OpenAI (chat and Responses API) and every OpenAI-compatible API (DeepSeek, GLM, Kimi, Qwen, Groq, Ollama, vLLM, ...), Anthropic, Google Gemini, Mistral, Cohere, AWS Bedrock, LiteLLM, the native `ollama` package, and in-process `llama-cpp-python` / `transformers`; the Vercel AI SDK through `zizkadbMiddleware`. Streaming included.
- **Bad runs become regression tests.** `zizkadb test from-session` (pytest) and `npx zizkadb-sdk test from-session` (vitest) turn a recorded session into a test that checks the agent takes the same tool path without errors; `capture()` records agent calls in memory inside any test.
- **CI runs are not installs.** The install ping says where it runs (`ci`, `container`, `machine`).

### Native SDKs and in-process models

- **Python `instrument()`** now also records **Mistral** (`mistralai` v1 and v2+: `chat.complete`, `chat.stream`, async), **Cohere** (`ClientV2` / `AsyncClientV2` `chat`, `chat_stream`), **AWS Bedrock** through boto3 (`converse`, `converse_stream`; other AWS calls pass through untouched) and models run **in-process**: `llama-cpp-python` (`Llama.create_chat_completion`, streaming) and Hugging Face `transformers` text-generation pipelines. In-process libraries are patched only when the app imported them first, so `instrument()` never loads PyTorch or llama.cpp itself.
- **TypeScript `instrument()`** now also records **Mistral** (`@mistralai/mistralai`), **Cohere** (`cohere-ai` `CohereClientV2`) and **AWS Bedrock** (`@aws-sdk/client-bedrock-runtime` Converse / ConverseStream commands).
- Recorded tool results and arguments are converted to plain JSON first, so SDK objects (Cohere documents, pydantic models) never break a write.

### More providers (Python and TypeScript SDKs)

- **Python `instrument()`** now also records **Google Gemini** (`google-genai`: `generate_content`, `generate_content_stream`, chats; sync and async), the **native `ollama` package** (`ollama.chat`, `Client`, `AsyncClient`, streaming) and **Zhipu's SDKs** (`zai-sdk`, `zhipuai`). Tools without call ids (ollama, some Gemini calls) are matched to their call by tool name.
- **TypeScript `zizkadbMiddleware(db, { agent })`** for the **Vercel AI SDK**: wrap any AI SDK model (Gemini, OpenAI, Anthropic, DeepSeek, Mistral, Groq, Ollama, ...) and `generateText` / `streamText` are recorded, including multi-step tool loops. AI SDK 4, 5 and 6 (model spec v1-v3); inside `capture()` the events go to the test run.
- **OpenAI-compatible providers (DeepSeek, GLM, Kimi, ...) in both SDKs**: reasoning text (`reasoning_content`) is recorded as `reasoning` on `llm_end` (also Gemini thoughts and ollama `thinking`), and cached tokens are read from each provider's field (`prompt_cache_hit_tokens`, `cached_tokens`, `prompt_tokens_details.cached_tokens`) along with reasoning tokens. `capture_content=False` keeps reasoning out too.

### TypeScript SDK

- **`npx zizkadb-sdk test from-session <session_id> --agent <agent>`**: the TypeScript counterpart of the Python command. Writes a session snapshot and a **vitest** test that replays the inputs through your agent (`--entry src/agent.ts:fn`, `--clients openai,anthropic`) and checks the same tool path without errors.
- **`capture({ clients }, fn)`**: records an agent's OpenAI / Anthropic calls in memory for tests; any `instrument()` in the app stays quiet meanwhile.
- **`instrument()` accepts client classes** (`clients: [OpenAI, Anthropic]`), recording every instance, including ones created later.

### Python SDK

- **Anthropic `messages.stream()` is recorded** (sync and async): it posts directly instead of calling `create()`, so it is wrapped and recorded from its message snapshot when the `with` block exits (complete, `truncated`, or `llm_error`). The OpenAI `.stream()` helpers already go through `create()` and are recorded; both are now covered by tests and docs, in both SDKs.

### Python and TypeScript SDKs

- **`instrument()` records streaming calls** (`stream=True` / `stream: true`) for OpenAI chat completions, the OpenAI Responses API, Anthropic messages and LiteLLM. The caller gets the provider's stream unchanged; chunks are read as they pass, and when the stream ends `llm_end` carries the full output and token usage and each streamed tool call becomes a `tool_call` event, linked like non-streaming calls. A stream closed early is recorded with `truncated: true`; one that fails mid-way as `llm_error` with the partial output. Previously streamed calls were recorded without output or tool calls. The `.stream()` helper methods are not covered yet.

### TypeScript SDK

- **`instrument(db, { agent, clients })`: one-line auto-capture**, matching the Python SDK. Records every OpenAI (`chat.completions.create`, `responses.create`) and Anthropic (`messages.create`) call on the given clients as causally linked events: `user_message` → `llm_end` (with `token_usage`) → `tool_call` → `tool_result`. The call returns the client's own promise (`.withResponse()` keeps working); recording runs in the background, never changes the result or error, and `flush()` waits for it. `captureContent: false` keeps text out.

### Python SDK

- **`zizkadb.instrument()` covers the OpenAI Responses API** (`client.responses.create`, sync and async): string or item-list `input`, `function_call` outputs as `tool_call` events, `function_call_output` items as `tool_result` events linked to their call, and `token_usage` including cached and reasoning tokens.

- **`zizkadb.instrument(db, agent=...)`: one-line auto-capture.** Patches the OpenAI (chat completions), Anthropic (messages) and LiteLLM clients, sync and async, so every call is recorded as causally linked events with no `db.log()` calls: `user_message` → `llm_end` (model, output, `token_usage` for the cost dashboard) → `tool_call` → `tool_result` → next `llm_end`. Covers OpenAI-compatible servers (Ollama, vLLM, LM Studio). `capture_content=False` keeps text out; a failed write never breaks the LLM call.
- **`zizkadb test from-session <session_id> --agent <agent>`: a recorded session becomes a pytest regression test.** It writes a snapshot (user inputs, tool path, final answer, errors) and a test that replays the inputs through your agent (`--entry module:function`) and checks the same tool path without errors. Tests run inside the new `zizkadb.testing.capture()`, which records LLM and tool calls in memory with no server.

### Telemetry

- The install ping from the Python and TypeScript SDKs, the MCP server and `scripts/telemetry-install-ping.sh` now also says where it runs: `ci`, `container` or `machine`. It is `ci` when a CI service variable such as `CI` or `GITHUB_ACTIONS` is set; only the label is sent. ZizkaDB Cloud uses it to leave CI runs out of install counts. Details in [docs/telemetry.md](docs/telemetry.md).
- The repo's own test runs no longer ping: `integration.yml`, `publish-images.yml`, `smoke-test.sh`, `smoke-example.sh`, `run-golden-path.sh` and `verify-release.sh` set `ZIZKADB_TELEMETRY=false` (an explicit value still wins). `ci.yml` and `golden-path.yml` already did.

## [0.6.0] - 2026-11-07

> **Upgrading a self-hosted server? Check `JWT_SECRET` first.** 0.6.0 refuses to start in production if `JWT_SECRET` is one of the sample values the docs used to show. Run `scripts/init-secrets.sh` (or set a new random `JWT_SECRET`) **before** upgrading. After the change, users sign in again, saved BYOK embedding keys must be re-entered, and unsubscribe links in emails already sent stop working. Details under "Self-hosted secrets" below.

Released packages: `zizkadb-sdk` 0.6.0 (PyPI and npm), `zizkadb-mcp` 0.1.13, server images `v0.6.0`. The LangChain, CrewAI, LangGraph and LiveKit integrations are unchanged and work with SDK 0.6.0.

### API

- A request body with a lone UTF-16 surrogate (for example `"\ud800"` in `agent`) now returns **422** with the rejected field, instead of a 500. The validation handler escapes such characters before building the error response; ordinary 422 responses are unchanged (#301, #390 by @xh123637).

### Python SDK

- Event and session IDs are URL-encoded in request paths (`why()`, memory diff), so IDs with `/`, `?` or `#` reach the right endpoint (#373 by @VarunGore36). Works with a 0.5.0 server.

### MCP server (0.1.13)

- Network failures (connection refused, DNS failure, timeout) return `{"error": ..., "status": 0}` instead of crashing the tool; a timeout with no message reports `Connection error contacting <host>` (#388 by @VarunGore36).
- Non-JSON responses (for example an HTML error page from a proxy) return an error dict with the first 200 characters, an error status with an empty body reports `HTTP <status>`, and `get_context` surfaces API errors instead of an empty context (#374 by @VarunGore36).

### Dashboard

- Upgraded to Next.js 16 (#397).

### Self-hosted secrets

- Production startup and `scripts/validate-selfhost-config.sh --production` also refuse the sample `JWT_SECRET` that the Self-Host docs page used to show. Both now ignore surrounding whitespace when they compare, so a sample with extra spaces or a trailing CR is refused too.
- The Self-Host docs page now runs `scripts/init-secrets.sh`, like the README and the wiki, and no longer sets the dev API key that production refuses. `init-secrets.sh` now replaces every JWT value that production refuses, not only the `.env.example` placeholders.
- A server that uses one of the newly refused values must set a new `JWT_SECRET` before upgrading. Users then sign in again, any saved BYOK embedding key must be re-entered, and unsubscribe links in emails already sent stop working.
- New tests fail if a committed file shows a JWT secret that production would accept, or if the API, `validate-selfhost-config.sh` and `init-secrets.sh` disagree on the refused values.
- Builds on #227 by @jonathanMLDev.

### TypeScript SDK

- Added `logFork()`, which records sequentially submitted parallel lineage branches from one shared parent. It accepts an explicit agent, preserves branch metadata and importance, respects same-agent tracking sessions, and emits the standard causal-trace hint for every logged branch.

### MCP Registry

- `zizkadb-mcp` 0.1.12 is set up for the official [MCP Registry](https://registry.modelcontextprotocol.io) as `io.github.ZIZKA-AI-SL/zizkadb-mcp`: `mcp/server.json` describes the PyPI package and its environment variables, and the README carries the `mcp-name` line the registry checks. The new manual workflow `publish-mcp-registry.yml` publishes it through GitHub OIDC once 0.1.12 is on PyPI. No code change. 0.1.12 fixes the name's case: the registry matches the namespace case-sensitively against the GitHub org (`ZIZKA-AI-SL`), so the lowercase name was refused with a 403.

### GitHub Actions

- New guide `docs/integrate/github-actions.md` for the two GitHub Actions that run ZizkaDB in CI: **ZizkaDB Why** (causal chains of agent test failures in the PR) and **ZizkaDB Audit** (hash-chain check, exported history, attested report). Linked from the README and the integration guides.

### Removed

- **`POST /v1/a2a/messages`** is gone from the open-source edition. Agent-to-agent messaging needs several agents, and self-hosted ZizkaDB is one agent per install, so the route only ever returned 403 here. It remains a ZizkaDB Cloud feature. No SDK, MCP or dashboard code called it.

### Security process (OpenSSF OSPS Baseline Level 3)

- **Signed images with SBOM and provenance.** Release images are signed with Sigstore cosign (keyless, bound to the publish workflow) and carry an SPDX SBOM and SLSA provenance. How to verify: `docs/security/release-verification.md`. Applies from the next release; 0.5.0 and older images are unsigned.
- **Merge gates.** New *Dependency review* check blocks PRs that add vulnerable (moderate+) or malicious packages, or licences incompatible with AGPL. New *DCO* check requires `Signed-off-by` on every commit (`git commit -s`).
- **Least-privilege workflows.** Every workflow grants only the permissions each job needs. The contributors workflow no longer pushes to `main`: it pushes a `bot/contributors` branch and leaves a link for a maintainer to open the pull request.
- **Policies and docs.** SECURITY.md states the support period (each minor line until the next minor release), advisories, a VEX document and SCA/SAST remediation thresholds. New `MAINTAINERS.md` (access, roles, granting access), `docs/security/` (threat model, release verification, secrets policy), and CONTRIBUTING sections on DCO, when tests run, and dependency selection.

### Dependencies

- Fixed the open npm security alerts in the dashboard and the TypeScript SDK: vitest 4.1.12 (with `@vitest/mocker` and `@vitest/coverage-v8`), vite, esbuild, zod and postcss-selector-parser. All are test or build tools; nothing shipped to users changes. `npm audit` reports 0 vulnerabilities in both.

### Project

- Dependabot checks the Python, npm, Docker and GitHub Actions dependencies of the shipped packages weekly and opens security updates as they appear.
- CONTRIBUTING and the PR template now require automated tests for new features and bug fixes.
- SECURITY.md and the Production Deployment wiki page no longer say ZizkaDB Cloud is built from this repository; it is a separate product.

### Audit chain: erasure receipts are checked

- `GET /v1/events/chain` now checks every erasure receipt against the tombstones that name it: their number and the digest of their links must match what the receipt recorded. A sealed tombstone that was removed, added, moved to another erasure or changed (also in fields no link covers, like its `reason`) is reported as `receipt_digest_mismatch`, even when every link and the recorded head were recomputed. Tombstones whose receipt is gone are reported as `receipt_missing`: one problem per receipt, with `receipt_id`, the number of `tombstones` that name it and their first (`sequence_no`) and `last_sequence_no`. An agent deleted or re-created during the check is not reported.
- **Older images.** 0.5.0 erases without receipts. Its erasures during a rolling deploy or after a downgrade still verify: a tombstone without a receipt, deleted after the upgrade, is counted in the new `summary.unsealed_tombstones` field instead of failing the check, because without a key (ADR-009 H4) it looks the same as one inserted by hand. Tombstones from before the upgrade are not counted.
- **Upgrades.** The first start records when receipts started being checked (`tombstone_receipt_cutoff`) and builds the index `idx_event_tombstones_receipt` concurrently, so writes and erasures continue meanwhile.
- **Compatibility.** The response only gains the `unsealed_tombstones` summary field and the `receipt_digest_mismatch` and `receipt_missing` problem kinds; no route or SDK change. Cost: one extra query per page of the walk that contains receipts.

### Audit chain: erasure receipts

- Each forget, and each retention batch, now adds one **erasure receipt** to the chain of every agent it erased from. The receipt records how many chained events it seals (events from before the chain have no link and are not counted, so this can be lower than `deleted_events`) and a digest of their links, never the forget filter or any content. `GET /v1/events/chain` counts receipts in the new `summary.receipts` field, separately from `tombstones`, and checks their links like any other.
- The check reads receipts against their tombstones (see "erasure receipts are checked" above). Without a key (ADR-009 H4), a database writer could still forge a receipt.
- **Older images and SDKs.** Receipts are stored as tombstone rows, so 0.5.0 (rolling deploy or downgrade) links after them and reports the chain as intact. Older SDKs pass the new summary field through. Upgrading adds two nullable columns to `event_tombstones` (`erased_count`, `receipt_id`).
- **Cost.** One extra row per erasure per agent, written in one more statement (for all agents at once) while the erasure already holds those agents' rows. A 2,000-event forget took the same time as before within noise. The `zizkadb_event_tombstones` metric still counts only deleted events.

### Agent and account deletes during live writes

- **Agent delete** no longer fails with a 500 when the agent writes an event at the same moment. The delete waits for the write in flight and removes its event too. A write that arrives during the delete waits, then creates the agent again, through the plan's agent cap like any new agent (on self-hosted that is a 409 if another agent already holds the slot).
- **Account delete** (ZizkaDB Cloud) no longer deadlocks with an agent that is still writing, with a forget or retention pass, or with an API key being created or used for the first time; it waits for them to finish.
- **Forget and retention** now lock the affected agents' rows before deleting their events, the same order the deletes use. Writes to those agents wait while the rows are deleted (about 10 ms per 1,000 events); the search-index call happens before the lock.
- Account delete removes the account's search vectors after the data is gone, so vectors from a write that finished during the delete are removed too.
- **Binding a key on first use** while its agent is being deleted now re-creates the agent through the agent cap, like an event write, instead of failing with a 500.
- A write that waited out an account delete gets a 404 (the account is gone), and a key binding is simply refused, instead of a 500.
- Agent delete reports the number of events it actually deleted (`events_deleted`), not the agent's running counter, which forget does not lower.
- Ordinary write latency is unchanged (measured with 1 and 20 concurrent writers). No schema, route or response shape change.

### Audit chain: the newest events are covered too

- Each agent now records its newest chain link, and `GET /v1/events/chain` checks it. Deleting an agent's newest events, or editing the newest one with its own link recomputed, was invisible before, because nothing linked after it. It is now reported as `head_mismatch`, once the agent has written since the upgrade and its recorded link is current. The report stays after later writes: the next write would otherwise link past the gap, so it records what it found.
- **Older images.** The recorded link is only used for checking, never for writing. If an older version wrote after it (rolling deploy, downgrade), the summary shows `stale_head: 1`, which is not a break, and the next write records it again.
- **Upgrades.** Agents from before this version have no recorded link until their next write, and are checked as before.
- **Cost.** No measurable change in write latency: the link is recorded in the same statement as the event. The response only gains the `stale_head`, `head_checked` and `recorded_head_breaks` summary fields and the `head_mismatch` problem kind.

### Audit chain: erasures no longer restart the chain; exact erasure counts

- **Tombstones are checked.** A tombstone now keeps the deleted event's checksum, and `GET /v1/events/chain` checks the tombstone's link like any other. Before, the chain restarted at every erasure, so an edit to the event just before a deleted one went unnoticed.
- **Old tombstones.** Tombstones written by 0.5.0 before the upgrade have no checksum. They still verify and are counted as `legacy_tombstones`. A tombstone without a checksum written after the upgrade is reported as `tombstone_missing_checksum`.
- **Exact counts.** Forget and retention delete and keep tombstones in one statement. When two forgets overlap, each reports only the events it actually deleted (before, both reported the full count).
- **Rolling deploys and downgrades.** A database trigger fills in the checksum when an older image writes a tombstone, so 0.5.0 running on an upgraded database keeps working, and its erasures verify normally.
- **Retention and forget no longer deadlock.** Retention now takes its per-event locks before touching any row, in the same order as forget and the embedding worker.
- **Privacy.** A tombstone now keeps the deleted event's checksum, as well as its chain link. Someone with database access who already knows an erased event's exact content could use either to confirm that it existed; the content itself is gone.
- **Compatibility.** The chain response only gains the `legacy_tombstones` summary field and the `tombstone_missing_checksum` problem kind; no route or SDK change.

### Python integrations republished for SDK 0.5.0

- `zizkadb-langchain` 0.1.5, `zizkadb-crewai` 0.1.5, `zizkadb-langgraph` 0.1.2 and `zizkadb-livekit` 0.2.3 require `zizkadb-sdk>=0.5.0`, so installing any of them brings the new SDK methods.

## [0.5.0] - 2026-10-25

### Docs and project page

- `LICENSE` is now the plain AGPL-3.0 text, so GitHub and licence scanners recognise it. The MCP server's MIT licence is noted in the new `NOTICE` file.
- Every link uses the organisation's current name, `ZIZKA-AI-SL/ZizkaDB`, including the `curl` quickstart. Before, links relied on GitHub's rename redirect.
- The README describes the product as it is now: memory and audit database, hash-chained history, search without OpenAI, database operations (retention, export, read-only keys, metrics), `init-secrets.sh` for servers, and new FAQ answers. CONNECT.md and the SDK READMEs show the new methods.
- MCP server: new `verify_chain` tool; `search_memory` accepts `mode`.

### Read-only and expiring API keys

- `POST /v1/agents/{id}/api-keys` accepts `scope: "read_only"`. A read-only key can query, search, build context, export and verify, but every write or delete route (`/v1/events`, `/batch`, `/import`, `/v1/memory/forget`, A2A, test events) refuses it with 403. This suits dashboards, evaluation tools and auditors. Read-only keys always belong to one agent.
- `expires_in_days` (1–3650) on both key-creation routes makes a key stop working after that many days. Expired keys get a 401 and no longer count towards the plan's key limit. Key lists show `scope` and `expires_at`.

### Memory quality: superseded facts, importance, recency, duplicates

- **`supersedes`.** `POST /v1/events` (and the batch route) accepts `supersedes: <event_id>` for an earlier event of the same agent. The old fact stays in the log but leaves `context_for()` and search, so "the user moved to Berlin" replaces the old address instead of competing with it. Search can still include it with `include_superseded: true`.
- **`STATE_SET` supersedes automatically.** A `STATE_SET` whose keys were all set again, or deleted, by later state events leaves memory, following the same rule as time travel.
- **`importance` (0–1)** and recency now rank the relevant part of `context_for()`: score = relevance × (0.5 + importance) × recency, where recency halves every `CONTEXT_RECENCY_HALF_LIFE_DAYS` (default 30). An unset importance counts as 0.5.
- **Exact duplicates** (same type and data) appear once in `context_for()`, leaving room in the token budget.
- Both fields are stored in `metadata`, so the checksum and chain cover them. SDKs: `log(..., supersedes=, importance=)`, `search(..., include_superseded=)`, and the camelCase equivalents.

### Retention, export/import, redaction

- **Retention.** `EVENT_RETENTION_DAYS` (unset by default, meaning keep forever), or a per-agent setting via `GET/PUT /v1/agents/{id}/retention`. Events past the limit are deleted every hour (`RETENTION_INTERVAL_SECONDS`) by one worker at a time. Their vectors are removed and each leaves an audit-chain tombstone with reason `retention`.
- **Export / import.** `GET /v1/events/export?agent=` streams an agent's events as NDJSON, oldest first. `POST /v1/events/import` loads them, up to 1000 per request. Original timestamps are kept, parent links are remapped to the new ids (also across requests), and every event gets fresh checksums and chain links. Re-running an import returns duplicates instead of copies. SDKs: `export_events` / `import_events`, `exportEvents` / `importEvents`.
- **Redaction before storage.** Values under secret-named keys (`password`, `api_key`, `authorization`, `access_token` and similar) are now stored as `[REDACTED]`; extend the list with `REDACT_KEYS`, or turn it off with `REDACT_KEYS=off`. Optional `REDACT_PATTERNS=email,phone,card,iban,ipv4` redacts matches inside strings (cards must pass the Luhn check). Write responses include `redacted` with a count when anything was replaced.
- `parent_event_id` is now a soft link (the foreign key is dropped). This fixes a 500 when `forget` deleted an event that had children, and lets retention delete old parents without changing their children's checksums. The write path still requires the parent to exist in the same tenant.

### Batch writes, cursor paging, metrics

- **New `POST /v1/events/batch`** writes up to 500 events in one request, in order. Each event is checked, chained and deduplicated like a single write. One bad event does not reject the others: every result is `ok` or carries its own `status` and `error`. `parent_index` links to an earlier event in the same batch. SDKs: Python `db.log_batch(events)`, TypeScript `db.logBatch(events)`.
- **Cursor paging on `GET /v1/events`.** A full page returns an `X-Next-Cursor` header; pass it back as `cursor` for the next page. It stays fast at any depth and never repeats or skips events, unlike `offset`, which still works. Results are now ordered by `timestamp, sequence_no`, so ties are stable. SDKs: Python `async for e in db.iter_events(agent)`, TypeScript `for await (const e of db.iterEvents(agent))`.
- **New `GET /metrics`** (Prometheus text format), off unless `METRICS_TOKEN` is set. It reports Postgres/Redis up, estimated events, agents, the embedding queue, tombstones, database size and per-worker pool connections.

### Search works without OpenAI

- **Keyword search.** `POST /v1/search` and `context_for()` now work with embeddings off, which is the self-hosted default; they used to return a 400. Search uses Postgres full-text search over the event type and every string and number in `data`. Any word may match, prefixes count ("refund" finds "refunded"), it works the same in any language, and an index keeps it fast. On existing installs the index is built `CONCURRENTLY` on first start, so writes keep flowing.
- **Hybrid search.** With embeddings on, `mode: "auto"` (the default) combines vector and keyword results by reciprocal rank fusion. `mode` can also be `keyword`, `semantic` (the old behaviour) or `hybrid`. If an embedding cannot be made, `auto` still answers from keywords and adds a `warning`. Responses include `mode`. The SDKs accept `mode` in `search()`.
- **Local embeddings.** Setting `EMBEDDINGS_PROVIDER=local` with `LOCAL_EMBEDDINGS_URL` / `LOCAL_EMBEDDINGS_MODEL` uses any OpenAI-compatible `/embeddings` endpoint (Ollama, LM Studio, vLLM), so no data leaves the machine. Models of up to 1536 dimensions are supported; shorter vectors are zero-padded, which leaves cosine similarity unchanged.

### Tamper-evident audit chain

- Every new event stores a `chain_hash` that links it to the agent's previous event (SHA-256 of the previous link and the event's checksum). Deleting, inserting, reordering or editing a row now breaks the chain. The per-event checksum could not show a deleted row.
- **New `GET /v1/events/chain?agent=`** checks the whole chain and every checksum. It returns `intact`, a summary, the problems found, and `chain_head`. Keep the head outside ZizkaDB, then pass it back as `after_seq` + `anchor` to check only newer events and prove the older ones were not rewritten. SDKs: Python `db.verify_chain(agent, after_seq=, anchor=)`, TypeScript `db.verifyChain(agent, after?)`.
- **GDPR `forget` leaves a tombstone** per deleted event, holding its link and the reason but none of its content, so the chain still verifies and shows where data was removed. Events written before this release have no link and are reported as `unchained_legacy`.
- Write responses (and the SDK `LogResult`) include `chain_hash`.

### Database safety: size limits, idempotent writes, migration lock, restore

- **Event size limit.** One event's `data` + `metadata` may be up to `MAX_EVENT_BYTES` (default 256 KB). Larger events get a 413 with the limit in the message, before anything is written. Any request body over `MAX_REQUEST_BYTES` (default 10 MB) gets a 413 before it is read.
- **Idempotent writes.** `POST /v1/events` accepts an optional `idempotency_key` (body field or `Idempotency-Key` header). A retry with the same key for the same agent returns the first event, with `"duplicate": true`. It is not stored twice and does not count twice; concurrent retries are safe too. Every response now has a `duplicate` field. Python `db.log(..., idempotency_key=)` and TypeScript `db.log({ idempotencyKey })` send it.
- **Start-up migrations take a Postgres advisory lock**, so several uvicorn workers starting together no longer race on the same DDL. That race could crash a worker on start.
- **New `infra/restore-postgres.sh`** restores a `backup-postgres.sh` file. It backs up the current database first, asks for confirmation (`--yes` skips it), stops and restarts the API, and checks health.

### Security hardening, without extra setup

- **New installs get random secrets.** `scripts/setup-local.sh` runs the new `scripts/init-secrets.sh` when it creates `infra/.env`. The script replaces the defaults with a random Postgres password, Redis password, Qdrant API key and JWT secrets, and prints only the names it changed. It never changes the Postgres password of an existing database volume. Servers can run it by hand.
- **Optional Redis password and Qdrant API key** in `infra/docker-compose.yml`. Set `REDIS_PASSWORD` / `QDRANT_API_KEY` in `infra/.env` and the containers and the API use them. Empty keeps the old behaviour. `scripts/restart-native-stack.sh` ignores both, because the native Redis and Qdrant run without auth.
- **The API warns at start-up in production when Postgres uses a well-known password.** `scripts/validate-selfhost-config.sh` warns about the same thing, and also when the Redis password or Qdrant API key is missing. `wiki/Self-Hosting.md` shows how to change the password of an existing install.
- **Self-host admin login has a global attempt limit:** 60 per minute across all IPs, checked before the token is compared, on top of the per-IP limit.
- **Anonymous telemetry pings are rate-limited** to 120 per IP per hour. Pings over the limit are dropped, still with a 200, so SDKs never see an error.
- **Dashboard security headers:** `X-Frame-Options: SAMEORIGIN`, `frame-ancestors 'self'`, `nosniff`, a referrer policy and a permissions policy.
- Community image links use the request's `Host` header only when it is a plain hostname. Otherwise they use the default; set `PUBLIC_API_URL` to pin it.
- `infra/docker-compose.dashboard.yml` builds the dashboard with `NEXT_PUBLIC_DEV_MODE=false` by default. Local one-click sign-in still works through `ENV=development`.

### Python integrations and MCP republished for SDK 0.4.1

- `zizkadb-langchain` 0.1.4, `zizkadb-crewai` 0.1.4, `zizkadb-langgraph` 0.1.1 and `zizkadb-livekit` 0.2.2 require `zizkadb-sdk>=0.4.1`, so installing any of them brings the current SDK.
- `zizkadb-mcp` 0.1.9: the `log_event` tool states the agent name rule.

### Agent names on write follow the agent-route rule

- **Breaking:** a new agent can no longer be created under a name no `/v1/agents/{agent_id}` route accepts. `POST /v1/events`, and the first use of an unassigned API key, return a 400 that states the rule: 1–255 characters of letters, numbers, dots, dashes and underscores, starting with a letter or number. Before, names such as `my bot` or `team/bot` were stored but could not be opened, analysed or deleted, and an unassigned key could be bound to a new one on its first use, from any route that takes an `agent`. Leading or trailing spaces are rejected, not trimmed. Agents already stored under such names keep accepting events.

## [0.4.1] - 2026-10-24

### Single image: front proxy hardening

- The front proxy handles any redirect value from the upstreams safely; redirects it cannot parse are passed through untouched.
- Local mode (`ENV=development`) answers only on `localhost`, `127.0.0.1`, `[::1]` and the host of `ZIZKADB_PUBLIC_URL`.
- `TRUSTED_PROXIES` entries the proxy cannot parse are skipped with a warning, as the API does.
- The proxy keeps idle connections for 65 s, longer than common platform proxies pool them, so reused connections are not cut.
- `/api-explorer/...` subpaths are left to the dashboard's redirect again.
- Image publishing: a manual run with a version publishes only that version and no longer moves `latest`.
- Docs: the dashboard docs page no longer suggests exporting `ZIZKADB_HOST` together with a Cloud key; the README covers `TRUSTED_PROXIES` behind a reverse proxy; `docs/telemetry.md` lists the `/swagger` page's CDN requests.

### Single image: review fixes; README for every reader

- A production container started with a well-known `DEV_API_KEY` (`zizkadb_dev_local`) now ignores it with a warning instead of refusing to start in a loop. An operator's own unique key is left alone.
- Without `ZIZKADB_PUBLIC_URL`, production builds links from each request's own address instead of `http://localhost:8000`; the banner shows the dashboard port (3001), which serves the API too. `ZIZKADB_PUBLIC_URL` also applies in local mode.
- Browsers may call the API only from the dashboard's own address (set `CORS_ALLOWED_ORIGINS` to allow others), in both modes; in local mode this keeps other websites away from the well-known dev key.
- `/api-explorer` reaches the API through port 3001. A custom `FRONT_PORT` keeps the health check and banner correct; an invalid one, or one already used inside the container, stops with a clear message.
- TypeScript SDK: every environment read is guarded, so a `process` shim without `env` no longer breaks construction or `log()`.
- `scripts/publish-packages.sh` stops if the Python SDK version is already on PyPI, unless `PUBLISH_RESUME=1` (to finish a release whose npm step failed). An unchanged MCP version is always skipped, and the Python and TypeScript SDK versions must match before anything uploads. It runs on macOS bash 3.2.
- README: a plain-language summary, a "Start here" guide for each kind of reader, a server command for the single image, and FAQ answers about the admin token and where data goes.

## [0.4.0] - 2026-10-24

### Dashboard fonts ship with the app

- Inter and JetBrains Mono are bundled with the dashboard (`@fontsource`) instead of loaded from Google Fonts, so a visitor's browser no longer contacts Google for fonts. With that, a self-hosted dashboard makes no third-party requests. `docs/telemetry.md` is updated.

### Fixed: single image redirected browsers to localhost:3002

- On the single image (`infra/allinone/`), opening `/` or a protected page redirected to `http://localhost:3002/login`, the dashboard's internal address, so sign-in was unreachable from a browser on any public URL. The front proxy now turns redirects that point at an internal address into relative paths, so the browser stays on the address it used.

### Docs: deploy on Redu Cloud, and what ZizkaDB sends

- New `redu.md`: the recipe redu uses to deploy the open-source single container from this repository. README and wiki have a "Deploy on Redu Cloud" section.
- New `docs/telemetry.md`: every network call ZizkaDB makes on its own (SDK and install pings, dashboard fonts, optional features) and how to turn each off.
### Fixed: templates and examples ignored ZIZKADB_HOST when an API key was set

- Python and TypeScript SDKs: when no host is passed, the client now uses `ZIZKADB_HOST` if it is set, so `ZizkaDB(api_key=...)` with a self-hosted key no longer goes to ZizkaDB Cloud and fails with "Invalid API key". An explicit host still wins, a key with no `ZIZKADB_HOST` still means Cloud, and the legacy `AGENTDB_HOST` is honoured too. **Behaviour change:** a Cloud API key used while `ZIZKADB_HOST` is exported now goes to that host; unset it to reach Cloud. The TypeScript constructor reads the environment only where a `process` global exists.
  If your `.env` came from an older crewai or livekit `.env.example` and you use ZizkaDB Cloud, remove its `ZIZKADB_HOST=http://localhost:8000` line.
- `zizkadb init` templates (basic, openai, langchain, crewai, langgraph, rag) and the examples (minimal-python, openai-agent, langchain-agent, crewai-agent, livekit-agent) follow the same rule with the current SDK too: `ZIZKADB_HOST` wins, a key alone means Cloud, and neither means the local stack. The langgraph and rag templates and the crewai example no longer send a Cloud key to localhost.
- New `examples/anthropic-agent/`: the same causal-logging example with the Anthropic API (Claude).
### Single-container image runs in production mode by default

- **Breaking for plain `docker run` users:** `ghcr.io/zizka-ai-sl/zizkadb` now starts with `ENV=production`. Pass `-e ENV=development` to keep the one-click dashboard and the `zizkadb_dev_local` API key on your own machine. `scripts/quickstart-remote.sh` already does this, so the quickstart is unchanged.
- In production mode the dashboard asks for an admin token, generated on first start and kept in the volume: `docker exec <container> sed -n 's/^GEN_SELFHOST_ADMIN_TOKEN=//p' /data/secrets.env`. Setting `SELFHOST_ADMIN_TOKEN` yourself still takes precedence.
- The database password is generated per install and kept in `/data/secrets.env`. Existing volumes are moved to a generated password on first start of the new image; data is untouched.
- If `/data/secrets.env` changes, the database password is re-applied on the next start, and an interrupted first start can no longer leave an empty secret behind.
- Port 3001 now serves the whole product: a small front proxy in the image sends `/v1`, `/health` and `/swagger` to the API and everything else to the dashboard, which calls the API on its own origin. One public port is enough behind a domain or a platform proxy; 8000 still serves the API alone. The proxy appends the connecting address to `X-Forwarded-For`, and the image trusts only that proxy (`TRUSTED_PROXIES=127.0.0.1,::1`). Behind another reverse proxy, add its address range to `TRUSTED_PROXIES`; otherwise every visitor shares that proxy's address for rate limits.
- If an operator-supplied `DATABASE_URL` points at the container's own database, the role password follows the password in that URL.
- New optional `ZIZKADB_PUBLIC_URL` sets the public address used for links. `CORS_ALLOWED_ORIGINS` now defaults to the dashboard's address (that URL, or `http://localhost:3001`) instead of allowing every origin; the dashboard itself is same-origin and needs no CORS.
- Dashboard: after creating an API key, the usage snippet's `ZIZKADB_HOST` is the dashboard's own address when the API shares its origin, instead of `http://localhost:8000`.

### Fixed: agent baseline with a time window returned 500

- `GET /v1/agents/{id}/baseline?window=24h|7d|30d` failed for every window (a naive cutoff was compared with timezone-aware session times). It now splits sessions at the cutoff, using the database clock. The count-based split (`recent_window`) was not affected.
- With a window and no session inside it, the response is `no_current_data` (the status `/behavior-change` already uses) instead of a drift report against an empty window, which would have shown `significant_drift` for an agent that simply did not run. Every baseline response now includes `window`, and the warming-up message explains that a session which ended before the window is needed. A session counts as recent when its last event falls in the window.
- Dashboard: the behaviour panel names the time window in its labels, taken from the window the data was computed for.

### Embed worker backs off and gives up on events that keep failing

- A failed embedding is retried after 30 s, then 60 s, doubling up to 1 hour, instead of on every poll. After 10 attempts (about 3 hours) the event is marked `index_status = 'dead'` and no longer retried. Tunable with `EMBED_MAX_ATTEMPTS`, `EMBED_RETRY_BASE_SEC` and `EMBED_RETRY_MAX_SEC` on the worker.
- Events waiting for a retry no longer fill the batch, so they cannot stop newer events from being indexed.
- New columns `events.index_attempts` and `events.index_retry_at`, added on startup without rewriting the table. Existing `failed` events start again at attempt 0.
- Re-queue `failed` and `dead` events, with a fresh retry budget, from inside the worker container: `docker exec zizkadb_embed_worker python workers/embed_worker.py --requeue` (or `scripts/reindex-events.py` from a checkout).
- The worker keeps running when a whole batch fails (for example, Postgres briefly unreachable), backing off up to 60 s and logging the traceback once per outage.
- With `EMBED_SYNC=true` the inline attempt at write time is not counted, so such an event gets one extra try.

## [0.3.0] - 2026-10-19

Packages: `zizkadb-sdk` 0.3.0 (PyPI + npm), `zizkadb-mcp` 0.1.8, `zizkadb-livekit` 0.2.1, `zizkadb-crewai` 0.1.3, `zizkadb-langgraph` 0.1.0 (first release). `zizkadb-langchain` is unchanged at 0.1.3. API display version 0.3.0.

### Impact trace: what did this event cause?

- New `GET /v1/events/{event_id}/impact?depth=` walks the causal graph downstream, the mirror of `/why`: every event that descends from the given one through `parent_event_id`, with its `depth` (anchor first, then by depth). `depth` is 0–50 (default 10). At most 500 nodes are returned (the shallowest first); `truncated: true` says the cap was hit, and `depth_truncated: true` says more events lie below the depth limit.
- Same scoping as `/why`: an agent-scoped key anchors on and descends through its own agent's events only, and an unbound key is bound to the anchor's agent and sees only that agent's subtree.

### Event checksums cover the audit fields

- New events get a v2 checksum over tenant, agent, event type, data, `parent_event_id`, session, timestamp, sequence number and metadata — not just event type + data. Rewriting any of these in the database now shows up as a mismatch. `embedding` and `index_status` are excluded because the embedding pipeline updates them after insert.
- The checksum is computed from the values Postgres canonicalises (JSONB, UUID, `nextval`, `now()`) and written by the INSERT itself, so JSONB number normalisation, uppercase `parent_id` UUIDs and empty metadata do not cause false mismatches, and each event is still a single row write.
- New `GET /v1/events/verify?agent=&before_seq=` and `GET /v1/events/{event_id}/verify` recompute checksums and report `valid` / `valid_legacy` / `mismatch` / `missing` (status and version only; hashes are not returned). The list pages by `sequence_no`: pass `next_before_seq` as `before_seq` until it is null. The single-event route returns 404 for an API key not yet bound to an agent.
- Events written before this release keep their old checksum and verify as `valid_legacy`; nothing is rewritten. The first start records the newest such event in `checksum_v2_cutoff`, and a v1 checksum on any later event is a `mismatch`, so a row cannot be downgraded to the weaker hash.
- Scope: the checksum is unkeyed and stored in the row. It detects edits made without recomputing it, not a database writer who recomputes it, and it cannot show a deleted event.
- **Breaking:** the `checksum` returned by `POST /v1/events` (and the SDKs' `LogResult.checksum`) is now the v2 hash. Code that recomputed `sha256({"event", "data"})` client-side to compare will no longer match.

### Compose: no development defaults on servers

- **Breaking for `infra/docker-compose.yml` users whose `infra/.env` has no `ENV` line.** `ENV` is now required; `docker compose` stops with `Set ENV in infra/.env - production for a server, development for local use only`. It used to default to `development`, which turned on the dev API key and login-free dev-token on a public port. `.env.example` no longer sets `ENV` (a server copy would otherwise default to development); `scripts/setup-local.sh` adds `ENV=development` to a local `infra/.env`, new or existing, that does not set it.
- `JWT_SECRET`, `JWT_REFRESH_SECRET` and `DEV_API_KEY` no longer default to the published values. In production the API refuses to start without real secrets; in development it uses its local-only fallbacks. A local `infra/.env` without `JWT_SECRET` therefore signs and encrypts with different dev values after upgrading: sign in again, and re-enter any BYOK embedding key saved locally.
- `EMBEDDINGS_ENABLED` and `CORS_ALLOWED_ORIGINS` from `infra/.env` now reach the API container. They were documented but silently ignored, so semantic search could not be enabled on a self-hosted Docker install.
- The embed worker now receives `DEPLOYMENT_MODE`, `EMBEDDINGS_ENABLED` and `JWT_SECRET`, so it can decrypt per-tenant BYOK embedding keys.
- Postgres now has `restart: unless-stopped`, like the other services.
- The local quickstart compose (`infra/docker-compose.quickstart.yml`) publishes every port on `127.0.0.1` only, as the single-container quickstart already did.
- `infra/lib/production-guard.sh` (used by `scripts/reset-local-db.sh`) now refuses unless `infra/.env` sets `ENV=development`; an unset `ENV` counts as production, matching the API.
- `infra/backup-postgres.sh` and `infra/backup-qdrant.sh` keep working on a server whose `infra/.env` has no `ENV` line (they only read from the running containers).
- `scripts/validate-selfhost-config.sh` follows the API: an unset `ENV` is production, and an empty `DEV_API_KEY` is accepted in production (only the published dev keys are rejected).
- Unchanged for now: `EMBEDDING_ENCRYPTION_KEY` is still not passed to the containers. (The data ports were moved to `127.0.0.1` later; see Security hardening above.)

### Development mode is opt-in (unset `ENV` means production)

- **Breaking for deployments that never set `ENV`.** Only `ENV=development` (any case) enables development mode: the hardcoded dev API keys, `POST /v1/auth/dev-token`, one-click dashboard sign-in and per-process rate limits. An unset, empty or misspelt `ENV` is now treated as production. Previously an unset `ENV` meant development, so a server started without it accepted `zizkadb_dev_local` and issued dashboard tokens with no login.
- The production startup checks now run for every `ENV` other than `development` (including unset, `staging` and `Production`), not only for exactly `production`.
- Production startup refuses every published JWT placeholder for both `JWT_SECRET` and `JWT_REFRESH_SECRET`: the `.env.example` values, the Compose defaults and the `dev-secret` fallbacks (#226).
- An empty `DEV_API_KEY` is now allowed in production, as `SECURITY.md` and the staging example already said; dev keys are never accepted there anyway. A known default (`zizkadb_dev_local`, `agdb_dev_local`) is still refused.
- Not affected: the compose files, the all-in-one image, `scripts/setup-local.sh` and the hybrid setup in `CONTRIBUTING.md` already set `ENV=development` explicitly. If you run the API image or `uvicorn` yourself for local development, add `ENV=development`.

### Self-hosted is one agent, one API key

- **Breaking for multi-agent self-hosts.** A self-hosted deployment (`DEPLOYMENT_MODE=self_hosted`) now runs a single agent with a single active API key. This is always enforced and cannot be changed by env vars (`API_KEY_LIMITS_ENFORCED`, `API_KEY_LIMIT_SELF_HOSTED` and `MAX_AGENTS_SELF_HOSTED` have no effect on self-hosted).
- Logging an event under a second agent name, creating a second agent in the dashboard, or binding a key to a second agent returns `409` with `code: agent_limit_reached` and a message naming the existing agent.
- Agents that already exist keep working after upgrading; only new ones are refused. The `support-bot` demo agent and the dashboard connection test do not count toward the limit.
- `POST /v1/a2a/messages` returns 403 on self-hosted. Multiple agents are a ZizkaDB Cloud feature.
- Managed deployments: new per-plan agent caps (`max_agents`, tunable with `MAX_AGENTS_<PLAN>`), enforced only when `API_KEY_LIMITS_ENFORCED=true`, as before.

### Which tool, which API

- Events that name their tool (`data.tool`) or API (`data.api`, or `method` + `url` on `api_call`) are now shown and counted by name. Existing events are covered: the name is read from the payload, with no schema change.
- Dashboard: activity list, session timeline and the Why? chain show `tool_call · lookup_order`; Reports and Agent Behavior get a "Tools & APIs called" table with calls, share and error rate per tool/API.
- API (additive): `actions` on `GET /v1/agents/{id}/report` and `/behavior-change`; `actions` + `action_distribution` on each `/baseline` window; `top_actions` on `/stats`. `biggest_changes` can now include `actions.tool:<name>` / `actions.api:<name>` entries. Drift scores are computed exactly as before.
- SDKs: `log_tool` / `log_tool_result` / `log_api` (Python) and `logTool` / `logToolResult` / `logApi` (TypeScript). `log_api` strips the query string, fragment and credentials from the URL before logging.
- LangChain: `tool_end` and `tool_error` now carry the tool name. CrewAI logger: new `log_tool` / `log_tool_result`.
- MCP proxy: tool results were never logged (the match could not succeed); results and errors are now matched to their call by JSON-RPC id and logged with the tool name as `mcp_tool_result` / `mcp_tool_error`.

### One-container quickstart

- New single image `ghcr.io/zizka-ai-sl/zizkadb` (`infra/allinone/`): Postgres 16 + pgvector, Redis, the API and the dashboard in one container, with all data in one volume. `quickstart-remote.sh` now pulls and runs it instead of five containers, and falls back to the compose stack if the image is unavailable (`ZIZKADB_QUICKSTART=compose` forces the old path).
- The quickstart no longer needs Python on the host: the container logs the demo chain itself on first start. The script checks for busy ports first, publishes on `127.0.0.1` only, and opens the dashboard on the demo agent.
- Self-hosted dashboard in one-click mode (`ENV=development`) now signs in automatically, and a deep link such as `/dashboard/activity?agent=support-bot` survives the login redirect. Admin-token mode is unchanged.
- `QDRANT_URL=""` starts the API without Qdrant when embeddings are off (the self-host default). With embeddings on, an empty `QDRANT_URL` is a startup error.
- GHCR images are now built for `linux/arm64` as well as `linux/amd64`, so Apple Silicon runs them natively. The API image no longer ships compilers.

### Self-hosted dashboard is just the dashboard

- Self-hosted builds (`NEXT_PUBLIC_DEPLOYMENT_MODE=self_hosted`, the default for the GHCR image) no longer serve the marketing site, signup, pricing, OTP login or billing UI. `http://localhost:3001/` goes straight to **Open my dashboard**.
- New `GET /v1/auth/selfhost` and `POST /v1/auth/selfhost-login`: one-click sign-in when `ENV=development`; admin-token sign-in (`SELFHOST_ADMIN_TOKEN`) when `ENV=production`; login disabled in production without a token.
- `validate-selfhost-config.sh` now requires `SELFHOST_ADMIN_TOKEN` (not `EMAIL_*`) for production self-host.
- The API refuses to start in production when `SELFHOST_ADMIN_TOKEN` is set but shorter than 16 characters.
- Docs and `validate-selfhost-config.sh` now say production needs a **unique random** `DEV_API_KEY` (the API already refused to boot with an empty/default one; the old docs said to unset it).
- `quickstart-remote.sh` installs the demo SDK into a private venv (`~/.zizkadb/venv`), so it no longer fails on a broken active venv, pip `user = true` config, or externally-managed system Pythons.
- `setup-local.sh` no longer crashes with `BUILD_FLAG[@]: unbound variable` on macOS's bash 3.2 when using pre-built images.

### OSS improvement sprint (Days 1–11, Sep 2026)

Fifteen-day self-host / OSS hardening pass. User-visible highlights:

- **CI & quality:** dashboard vitest in CI; expanded core route and SDK tests; `check-doc-drift.sh` keeps API/SDK versions aligned
- **Ops:** `X-Request-ID` on every response; `/health` vs `/health/deep` operator guidance; production startup refuses default `JWT_SECRET` / `DEV_API_KEY`; Redis-backed rate limits with fail-open in-memory fallback; CORS wildcard warning in production
- **Onboarding:** [DEVELOPMENT.md](DEVELOPMENT.md), [dashboard/README.md](dashboard/README.md), `smoke-test.sh` (curl + minimal-python example), [examples/minimal-python/README.md](examples/minimal-python/README.md) dashboard expectations
- **Docs & scope:** README self-host first + [REPO_SPLIT](docs/REPO_SPLIT.md); enterprise tier removed from OSS tree; [dependency audit snapshot](docs/ai/DEPENDENCY_AUDIT.md)
- **SDK parity:** TypeScript 0.2.8 aligned with API; vitest for `contextFor()`, `memoryDiff()`, `agents()`; `token_usage` on `log()` documented as Python-only

### Removed

- Enterprise marketing (`/enterprise`), enterprise pricing tier, and enterprise-specific docs — OSS repo is self-host only; commercial VPC lives in the private cloud repo ([docs/REPO_SPLIT.md](docs/REPO_SPLIT.md))
- `enterprise` plan from `PLAN_ENTITLEMENTS`; demo-request `source` allowlist is now `landing` and `newsletter` only

### Security

- Dev API keys (`zizkadb_dev_local`) are accepted only when `ENV` is `development` (or unset). Previously any value other than exactly `production` (e.g. `staging`, `prod`) accepted them. The API logs a `DEV MODE` warning on startup whenever they are active.
- API keys not yet bound to an agent (e.g. the key issued at signup) no longer get tenant-wide access: `GET /v1/agents` returns `[]`, `GET /v1/sessions` and `GET /v1/sessions/{id}/events` require `?agent=` (which binds the key), and `DELETE /v1/memory/forget` returns 400. Dashboard sessions keep tenant-wide access.
- `GET /v1/sessions/{id}/events` no longer binds the key to the first returned event's agent; it accepts an optional `?agent=` filter.
- `GET /v1/sessions/{id}/why/{event_id}` and `GET /v1/events/{id}/why` no longer return other agents' ancestor events to an agent-scoped key.
- `GET /v1/sessions?agent=X` with a key scoped to another agent now returns 403 (previously silently returned the key's own sessions).
- Client IPs for rate limiting are taken from `X-Forwarded-For` only when the peer is a trusted proxy (new `TRUSTED_PROXIES` env var, default `127.0.0.1,::1,172.16.0.0/12` to cover nginx → Docker bridge). The header is walked from the right and the first untrusted hop is used, so a client-supplied left-most value can no longer spoof its rate-limit bucket.
- OTP codes are burned after 5 wrong guesses. The attempt counter (`auth_otps.attempts`) is incremented atomically, so concurrent guesses cannot bypass the lockout.
- Rate limits are checked and recorded atomically (Redis Lua script via EVALSHA; locked in memory), closing the check-then-record race under concurrent requests.
- `GET /v1/memory/diff/{session_id}` with an agent-scoped key filters events by agent in SQL: other agents' events are never returned, a key whose agent was not first in the session can still diff it, and a session with none of the key's events returns 404 (was 403).
- `POST /v1/auth/test-event` requires a dashboard session (API keys are rejected).
- Community image uploads are checked against PNG/JPEG/GIF/WebP magic bytes; served uploads send `X-Content-Type-Options: nosniff` and `Content-Security-Policy: default-src 'none'`. The community list `LIMIT` is now a bound parameter.
- Malformed `parent_id` on event writes returns 400 instead of a 500.
- Incoming `X-Request-ID` values must match `[A-Za-z0-9_.-]{1,64}`; anything else is replaced with a fresh UUID (prevents log injection).
- `infra/docker-compose.yml` binds Postgres, Qdrant and Redis to `127.0.0.1` only.

### Fixed

- `DELETE /v1/memory/forget` now deletes search vectors **before** Postgres rows. If Qdrant is unreachable (with embeddings enabled) it returns **503 and deletes nothing**, so a retry is safe and no orphan vectors are left behind. The response adds `vector_cleanup: bool`.
- `forget` no longer writes the forgotten value (e.g. an email) to logs; a 12-char SHA-256 fingerprint is logged instead.
- `/health/deep` returns **503** when a required subsystem is down (was always 200). Qdrant is required only when embeddings are enabled; each check reports `required`. `scripts/run-golden-path.sh` and `scripts/smoke-test.sh` no longer use `curl -f` on it, so failures show which subsystem is down.
- `GET /v1/events/at` (`db.at()`) now returns the exact state at the requested time for any history length. It used to rebuild state from the agent's **oldest** 10,000 events (`EVENTS_AT_MAX_ROWS`), so agents with longer histories got an early state back under the requested timestamp; the response's `truncated` flag was dropped by both SDKs and the dashboard. The newest write per key is now picked in Postgres, ties on `timestamp` go to `sequence_no`, `truncated` is always `false`, `max_rows` is gone and `EVENTS_AT_MAX_ROWS` no longer has any effect. A new partial index, `idx_events_state_writes`, holds only `STATE_SET`/`STATE_DELETE` events, so agents that never write state answer without scanning their history; `init_db()` builds it on the next start, which on a large `events` table holds writes while it builds (create it `CONCURRENTLY` beforehand to avoid that).
- A `STATE_DELETE` whose `key` is not a string (a list or an object) no longer makes `GET /v1/events/at` return 500 for later timestamps of that agent; it is ignored, as a numeric or null key already was.

### Changed

- Dashboard CI runs `npm test` (vitest) alongside lint and build
- Suggestions endpoint rate limit uses Redis in production (`SUGGESTIONS_RATE_LIMIT_STORAGE`) with fail-open in-memory fallback when Redis is unavailable
- Public demo-request and community rate limits fail-open to per-worker memory when Redis is unavailable
- Production startup logs a warning when `CORS_ALLOWED_ORIGINS` is unset (wildcard `*` allowed)
- TypeScript SDK 0.2.8; API `/health` and OpenAPI version aligned with Python SDK release line; `check-doc-drift.sh` enforces version sync
- API responses include `X-Request-ID`; request start/end logged for operator tracing

### Added

- `scripts/smoke-test.sh` runs `scripts/smoke-example.sh` by default (`SKIP_EXAMPLE=1` to skip)
- TypeScript SDK vitest coverage for `contextFor()`, `memoryDiff()`, and `agents()`
- Production startup guard tests (`validate_production_startup`, dev key rejected when `ENV=production`)

### Documentation

- [examples/minimal-python/README.md](examples/minimal-python/README.md): expected `why()` output and dashboard Activity view
- [sdk/typescript/README.md](sdk/typescript/README.md): `token_usage` on `log()` is Python SDK only
- Expanded [DEVELOPMENT.md](DEVELOPMENT.md) with first SDK call and `scripts/smoke-example.sh`
- Added [dashboard/README.md](dashboard/README.md); CONTRIBUTING cross-links and clarifies dashboard ports 3000 vs 3001
- README self-host first with REPO_SPLIT link; dashboard KB middleware matcher and vitest-in-CI accuracy (§4, §13, §15)
- [DEVELOPMENT.md](DEVELOPMENT.md) operator section: `/health` liveness vs `/health/deep` readiness, `X-Request-ID` tracing
- [docs/ai/DEPENDENCY_AUDIT.md](docs/ai/DEPENDENCY_AUDIT.md): Day 11 `pip-audit` / `npm audit` snapshot (critical Next.js CVEs deferred to major upgrade)
- CHANGELOG sprint summary (Days 1–11); PR template aligned with CI jobs; release skill uses `smoke-test.sh` instead of removed `test-e2e-workflow.sh`
- README OSS scope one-liner + [REPO_SPLIT](docs/REPO_SPLIT.md); robots/sitemap comments no longer reference `/admin` in OSS tree

### Integrations

- **`zizkadb-livekit` 0.2.0** (PyPI) — LiveKit Agents voice calls → ZizkaDB Sessions + Events (transcript only, no audio stored). Depends on `zizkadb-sdk>=0.2.8` + `livekit-agents>=1.3.0`. Docs: [docs/integrations/livekit.md](docs/integrations/livekit.md), example: [examples/livekit-agent/](examples/livekit-agent/).
  - **Non-blocking writes** — events go onto a bounded background queue, so no HTTP round trip sits on the audio path
  - **Live event stream** — `attach()` captures `eot_prediction` and `user_turn_exceeded`, which never reach the session report
  - **Explicit event mapping** — ~15 LiveKit pipeline events map to distinct ZizkaDB types instead of collapsing to `livekit_event`; `agent_handoff` and `agent_config_update` chat items are no longer dropped
  - **Verbosity tiers** — `transcript` / `standard` / `verbose` via `level=` or `ZIZKADB_EVENT_LEVEL`
  - **Per-call observer registry** — `register_observer` / `pop_observer` replace the module-global observer, which let concurrent calls on one worker overwrite each other's transcripts
  - **Causal chain integrity** — writes are serialized so the background writer and `ingest_session_report()` cannot fork `parent_id` into parallel strands
  - **Connection pooling** — one keep-alive connection per call instead of one per event
  - **Lifecycle** — `flush()`, idempotent `aclose()`, and async-context-manager support


## [0.2.8] — 2026-09-02

### Python SDK (`zizkadb-sdk` 0.2.8, PyPI)

- Mark **Production/Stable** on PyPI with full package metadata (keywords, audit-trail description)

### MCP (`zizkadb-mcp` 0.1.7)

- Mark **Production/Stable** on PyPI; updated description and keywords

### Integrations

- `zizkadb-langchain` **0.1.3** — Production/Stable; requires `zizkadb-sdk>=0.2.8`
- `zizkadb-crewai` **0.1.3** — Production/Stable; requires `zizkadb-sdk>=0.2.8`

### Install telemetry (OSS adoption)

- **Python SDK 0.2.8**, **MCP 0.1.7**, **langchain 0.1.3**, **crewai 0.1.3**: count **installs** at import/client/server start (including self-hosted localhost), not on first API call
- Per-package telemetry keys: `python`, `langchain`, `crewai`, `livekit`, `mcp`, `typescript`, `docker`
- **Docker quickstart**: anonymous install ping (`sdk=docker`, `mode=self-hosted`) after stack is healthy
- **`sdk_telemetry`**: composite primary key `(install_id, sdk)` so Python + MCP + Docker on one machine each count separately

## [0.2.7] — 2026-08-22

### Python SDK (`zizkadb-sdk` 0.2.7, PyPI)

- Restore telemetry ping on client construct (process start), including self-hosted localhost

### TypeScript SDK (`zizkadb-sdk` 0.2.7, npm)

- Restore telemetry ping on client construct (process start), including self-hosted localhost

### MCP (`zizkadb-mcp` 0.1.6)

- Restore telemetry ping on MCP server startup (not first tool call only)

### Integrations

- `zizkadb-langchain` **0.1.2** — requires `zizkadb-sdk>=0.2.7`
- `zizkadb-crewai` **0.1.2** — requires `zizkadb-sdk>=0.2.7`

## [0.2.6] — 2026-08-21

### Python SDK (`zizkadb-sdk` 0.2.6, PyPI)

- Telemetry pings after the first successful `log()` (usage, not import)
- Stable anonymous `install_id` per machine (`~/.zizkadb` + machine-id fallback)

### TypeScript SDK (`zizkadb-sdk` 0.2.6, npm)

- Telemetry pings after the first successful `log()` (usage, not constructor)
- Stable anonymous `install_id` per machine (`~/.zizkadb` + machine-id fallback)
- Self-hosted / local installs skip telemetry (matches Python SDK)

### MCP (`zizkadb-mcp` 0.1.5)

- Telemetry pings after the first successful tool call (not server startup)
- Stable `install_id` fallback for CI/Docker

### Integrations

- `zizkadb-langchain` **0.1.1** — requires `zizkadb-sdk>=0.2.6`
- `zizkadb-crewai` **0.1.1** — requires `zizkadb-sdk>=0.2.6`

### Documentation

- Telemetry copy updated (trust page, technical brief, READMEs)
- Examples and templates pin `zizkadb-sdk>=0.2.6`

## [0.1.0] — 2026-08-21

Production-hardening sprint merged to `main` (via stacked PRs #125–#139), including:

- CI: dashboard vitest, integration workflow
- Security: scoped-key isolation on `why()`, search, verify-otp rate limits
- Dashboard: `apiFetch` timeout, 401 handling, `lib/plans.ts`
- SDK: analytics methods (`baseline`, `token_usage`, `token_optimization`)
- MCP: analytics tools
- CLI: `why`, `baseline`, `token-usage`, `token-opt`
- Docs: always-on Cursor coding standards, KB OSS scope updates

See [GitHub releases](https://github.com/ZIZKA-AI-SL/ZizkaDB/releases) for tagged artifacts.

[Unreleased]: https://github.com/ZIZKA-AI-SL/ZizkaDB/compare/v1.1.0...HEAD
[1.1.0]: https://github.com/ZIZKA-AI-SL/ZizkaDB/compare/v1.0.0...v1.1.0
[1.0.1]: https://github.com/ZIZKA-AI-SL/ZizkaDB/compare/v1.0.0...v1.0.1
[1.0.0]: https://github.com/ZIZKA-AI-SL/ZizkaDB/compare/v0.9.1...v1.0.0
[0.9.1]: https://github.com/ZIZKA-AI-SL/ZizkaDB/compare/v0.9.0...v0.9.1
[0.9.0]: https://github.com/ZIZKA-AI-SL/ZizkaDB/compare/v0.8.0...v0.9.0
[0.8.0]: https://github.com/ZIZKA-AI-SL/ZizkaDB/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/ZIZKA-AI-SL/ZizkaDB/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/ZIZKA-AI-SL/ZizkaDB/compare/V0.5.0...v0.6.0
[0.2.8]: https://github.com/ZIZKA-AI-SL/ZizkaDB/compare/v0.2.7...v0.2.8
[0.2.7]: https://github.com/ZIZKA-AI-SL/ZizkaDB/compare/v0.2.6...v0.2.7
[0.2.6]: https://github.com/ZIZKA-AI-SL/ZizkaDB/compare/v0.1.0...v0.2.6
[0.1.0]: https://github.com/ZIZKA-AI-SL/ZizkaDB/releases
