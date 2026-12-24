# Controls for one agent

Recording what an agent did is half of oversight. The other half is being
able to show that people checked it, could stop it, knew what changed and held
it to a standard set in advance. These controls add that to a single agent,
in the SDKs (Python and TypeScript), the REST API and the MCP server.

| Control | Python | TypeScript | Supports |
|---------|--------|------------|----------|
| [Human review records](#human-review-records) | `log_review`, `oversight` | `logReview`, `oversight` | EU AI Act Art. 14, 26(2); GDPR Art. 22(3) |
| [Suspend switch](#suspend-switch) | `guard`, `is_suspended`, `suspend`, `resume`, `status` | `guard`, `isSuspended`, `suspend`, `resume`, `status` | EU AI Act Art. 14(4)(e), 26(5) |
| [Change register](#change-register) | `log_change`, `changes` | `logChange`, `changes` | DORA Art. 9(4)(e); EU AI Act Annex IV |
| [Accuracy thresholds](#accuracy-thresholds) | `set_threshold`, `accuracy` | `setThreshold`, `accuracy` | EU AI Act Art. 9(8), 15 |
| [Redaction before sending](#redaction-before-sending) | `ZizkaDB(redact=..., redact_keys=...)` | `new ZizkaDB({ redact, redactKeys })` | GDPR Art. 5(1)(c), 25 |
| [One person's records](#one-persons-records) | `export_subject`, `erase_subject` | `exportSubject`, `eraseSubject` | GDPR Art. 15, 17, 20 |

Every control action (a suspension, a version, a threshold) is also written
into the agent's hash chain, so it is tamper-evident and covered by
[trusted timestamps](trusted-timestamps.md) like any other event.
`report()` brings them together: its `controls` section, health and
recommendations show suspension, review coverage, thresholds and versions.

These are tools that support obligations; they do not make a system
compliant on their own.

---

## Human review records

A review is an event of type `review` whose parent is the decision it
reviews. Name the reviewer as your own system knows them.

```python
d = await db.log("loan-agent", "decision", {"outcome": "decline"}, metadata={"subject_id": "cust-42"})
await db.log_review("loan-agent", d.event_id, "overridden", "anna@bank.eu",
                    reason="income was misread")

o = await db.oversight("loan-agent")             # last 30 days
print(o["reviewed_pct"], o["overridden_pct"], o["median_seconds_to_review"])
```

```ts
await db.logReview({ agent: 'loan-agent', decisionId: d.eventId, decision: 'approved', reviewer: 'anna@bank.eu' })
```

`decision` is `approved`, `overridden` or `rejected`. Decisions are events of
type `decision` by default; pass `decision_events=["decision", "offer"]` to
count other types. `oversight()` returns the share of decisions reviewed and
overridden, distinct reviewers, the median time to review, the decisions not
yet reviewed, and two signs of rubber-stamping once there are 30 reviews:
almost every review approves, or half come within 10 seconds.

## Suspend switch

```python
await db.guard("loan-agent")        # raises AgentSuspendedError while suspended
decision = decide(application)
```

Call `guard()` (or `is_suspended()`) at the start of each task. Someone with
a read-write key, or the dashboard, suspends and resumes with a reason:

```python
await db.suspend("loan-agent", "quoting outdated rates")
await db.resume("loan-agent", "rates table fixed and tested")
```

ZizkaDB keeps recording while an agent is suspended, and both actions are in
its chain with who did it and why. `status()` returns the active suspension.

## Change register

Register each version of the agent once, from your deployment pipeline:

```python
await db.log_change("loan-agent", "2.4", "Moved to a newer model",
                    model="model-b", prompt=SYSTEM_PROMPT, tools=["score", "fetch_bureau"],
                    tested="eval suite 212/215 passed", approved_by="head of credit")
```

`prompt` is hashed in the SDK; only its SHA-256 is sent. A version cannot be
registered twice. Set the same version on the client
(`ZizkaDB(agent_version="2.4")` or `ZIZKADB_AGENT_VERSION`) so every event
carries it; `changes()` lists the register and every version seen in events,
and the report flags versions that are in events but not in the register.

## Accuracy thresholds

Declare the pass rate a check must reach before you measure against it:

```python
await db.set_threshold("loan-agent", "cites_source", 95, min_samples=50)
await db.log_check("loan-agent", "cites_source", passed=True, answer_id=answer.event_id)
acc = await db.accuracy("loan-agent", group_by="segment")
```

The declaration is written into the chain, so its timestamp shows it came
before the results. `accuracy()` gives each check's pass rate against its
threshold (`meets`, `below`, `too_few_results`, `no_threshold`), overall and
split by a field of the check data (`data.group` by default). While a check
is below its threshold, `report()` health is `error`.

## Redaction before sending

```python
db = ZizkaDB(host="http://localhost:8000", redact=["email", "iban", "phone"],
             redact_keys=["customer_name", "address"])
```

```ts
const db = new ZizkaDB({ host: 'http://localhost:8000', redact: ['email', 'iban'], redactKeys: ['customer_name'] })
```

Matches inside any string of `data` and `metadata` become
`[REDACTED:<kind>]` (`email`, `phone`, `card` with a Luhn check, `iban`,
`ipv4`); values under the named keys become `[REDACTED]`, as do common
secret names (`password`, `api_key`, `authorization`...). This runs in your
process, so the original never leaves it. `metadata.subject_id` and
`metadata.agent_version` are kept; the number of values redacted is recorded
as `metadata.sdk_redacted`. Environment variables: `ZIZKADB_REDACT`,
`ZIZKADB_REDACT_KEYS`. The server applies the same rules with
`REDACT_PATTERNS` / `REDACT_KEYS`.

## One person's records

Link events to the person a decision is about with `metadata.subject_id` (a
customer number or a pseudonym of your choosing):

```python
await db.log("loan-agent", "decision", {"outcome": "decline"}, metadata={"subject_id": "cust-42"})

export = await db.export_subject("cust-42")   # access and portability
await db.erase_subject("cust-42")             # erasure
```

The export has every event with its checksum and chain hash. Erasure leaves a
content-free tombstone and a receipt for each event, so the chain still
verifies. An agent's key exports and erases that agent's events.

---

## REST API

| Call | Purpose |
|------|---------|
| `POST /v1/events` with `"event": "review"`, `parent_id` = the decision | Record a review |
| `GET /v1/compliance/agents/{agent}/oversight?from=&to=&decision_events=` | Review coverage |
| `GET /v1/compliance/agents/{agent}/status` | Is the agent suspended |
| `POST /v1/compliance/agents/{agent}/suspend` · `/resume` with `{"reason"}` | Suspend, resume |
| `GET /v1/compliance/agents/{agent}/suspensions` | Suspension history |
| `POST /v1/compliance/agents/{agent}/changes` · `GET` the same | Change register |
| `PUT /v1/compliance/agents/{agent}/thresholds/{check}` with `{"min_pass_pct", "min_samples"}` | Declare a threshold |
| `GET /v1/compliance/agents/{agent}/thresholds` · `/accuracy?group_by=` | Thresholds, pass rates |
| `GET /v1/compliance/subjects/{subject_id}/export` | One person's records. Each export is recorded as `data_exported` in the chain of each agent whose records it contains, naming the person only by the SHA-256 of their `subject_id` |
| `DELETE /v1/memory/forget` with `{"filter_key": "subject_id", "filter_value", "field": "metadata"}` | Erase one person |

Reads need a key of that agent or a dashboard session; changes need a
read-write key of that agent or a dashboard session.

## MCP

`log_review`, `get_oversight`, `agent_status`, `get_accuracy`, `get_changes`,
`export_subject`, `log_check` and `get_report`. Suspending, resuming and
declaring thresholds are left out of MCP on purpose: an assistant should not
change the controls it is held to.

## ZizkaDB Cloud

The same calls work against ZizkaDB Cloud, where the controls run across
many agents and add: reviews signed in by named people with review policies,
suspension and thresholds set by signed-in people, alerts and incidents with
reporting deadlines, an access log, signed evidence packs, restriction of
processing and request deadlines for the people affected, and documents for
auditors and regulators. On Cloud, `suspend()`, `resume()` and
`set_threshold()` from an API key return 403, because a signed-in person does
them in the dashboard, and `export_subject()` needs the dashboard or an
auditor key, because it covers every agent of the account.
