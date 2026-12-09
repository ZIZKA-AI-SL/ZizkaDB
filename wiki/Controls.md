# Controls

Controls for one agent, in the Python and TypeScript SDKs, the REST API and MCP. Each control action (a suspension, a version, a threshold) is written into the agent's hash chain. `report()` brings them together in its `controls` section, health and recommendations.

Full guide: [docs/integrate/controls.md](https://github.com/ZIZKA-AI-SL/ZizkaDB/blob/main/docs/integrate/controls.md)

| Control | Python | Supports |
|---------|--------|----------|
| Human review records | `log_review(agent, decision_id, decision, reviewer)`, `oversight(agent)` | EU AI Act Art. 14, 26(2); GDPR Art. 22(3) |
| Suspend switch | `guard(agent)`, `is_suspended`, `suspend(agent, reason)`, `resume`, `status` | EU AI Act Art. 14(4)(e), 26(5) |
| Change register | `log_change(agent, version, summary, prompt=, approved_by=)`, `changes(agent)` | DORA Art. 9(4)(e); EU AI Act Annex IV |
| Accuracy thresholds | `set_threshold(agent, check, min_pass_pct)`, `accuracy(agent)` | EU AI Act Art. 9(8), 15 |
| Redaction before sending | `ZizkaDB(redact=["email", "iban"], redact_keys=[...])` | GDPR Art. 5(1)(c), 25 |
| One person's records | `export_subject(subject_id)`, `erase_subject(subject_id)` | GDPR Art. 15, 17, 20 |

TypeScript uses the same names in camelCase (`logReview`, `setThreshold`, `exportSubject`...). REST routes: [[REST API]]. MCP tools: [[MCP and Cursor]].

```python
db = ZizkaDB(host="http://localhost:8000", redact=["email", "iban"])

await db.guard("loan-agent")                       # raises AgentSuspendedError while suspended
d = await db.log("loan-agent", "decision", {"outcome": "decline"}, metadata={"subject_id": "cust-42"})
await db.log_review("loan-agent", d.event_id, "overridden", "anna@bank.eu", reason="income misread")

await db.log_change("loan-agent", "2.4", "Newer model", prompt=SYSTEM_PROMPT, approved_by="head of credit")
await db.set_threshold("loan-agent", "cites_source", 95, min_samples=50)

report = await db.report("loan-agent", "2026-11-01", "2026-12-01")
print(report["summary"]["health"], report["controls"]["oversight"]["reviewed_pct"])
```

These tools support obligations; they do not make a system compliant on their own.

On [ZizkaDB Cloud](https://db.zizka.ai) the controls run across many agents and add reviews and suspensions by signed-in people, review policies, alerts and incidents with reporting deadlines, an access log, signed evidence packs, restriction and request deadlines for the people affected, and documents for auditors and regulators.
