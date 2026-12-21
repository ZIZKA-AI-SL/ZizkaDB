# MCP and Cursor

**Package:** `zizkadb-mcp` on PyPI (**0.2.1**)  
**Run:** `uvx zizkadb-mcp`

## Install uv (for uvx)

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

## Setup (managed cloud)

1. [Sign up](https://db.zizka.ai/signup)
2. Dashboard → **Create agent** (e.g. `cursor-agent`) → copy key
3. Add to Cursor MCP config
4. Quit Cursor (`Cmd+Q`) and reopen
5. Use the **same agent name** when logging via MCP tools

## Cursor config (cloud)

`~/.cursor/mcp.json` or `.cursor/mcp.json` in your project:

```json
{
  "mcpServers": {
    "zizkadb": {
      "command": "uvx",
      "args": ["zizkadb-mcp"],
      "env": {
        "ZIZKADB_API_KEY": "zizkadb_live_xxxx"
      }
    }
  }
}
```

## Self-hosted

After `bash scripts/setup-local.sh`:

```json
{
  "mcpServers": {
    "zizkadb": {
      "command": "uvx",
      "args": ["zizkadb-mcp"],
      "env": {
        "ZIZKADB_HOST": "http://localhost:8000"
      }
    }
  }
}
```

Dev key `zizkadb_dev_local` is auto-injected on localhost (matches `DEV_API_KEY` in `infra/.env`).

## MCP tools

| Tool | Purpose |
|------|---------|
| `log_event` | Record decision / action |
| `search_memory` | Keyword or hybrid search (`mode` optional) |
| `verify_chain` | Check the agent's hash chain: no event edited, removed or reordered |
| `get_context` | Memory for system prompt |
| `why` | Causal chain |
| `impact` | Downstream impact tree (what an event caused) |
| `query_events` | List/filter recent events |
| `time_travel` | State at timestamp |
| `get_baseline` | Older drift score: recent sessions vs history |
| `get_behavior_change` | What changed vs the previous period of the same length (24h, 7d, 30d, 90d), as measured checks |
| `get_token_usage` | Token/cost aggregation for an agent |
| `get_token_optimization` | Deterministic token-waste suggestions |
| `memory_diff` | What changed after a session |
| `get_report` | Health, checks, behavior change, review coverage, suspension, thresholds, versions and recommendations for a period |
| `log_check` | Record a check result on an answer (passed or failed) |
| `get_suggestions` | Improvement suggestions grounded in recorded events (needs an AI key on the server) |
| `log_review` | Record a person's review of a decision (approved, overridden, rejected) |
| `get_oversight` | Share of decisions reviewed and overridden, reviewers, time to review |
| `agent_status` | Whether the agent is suspended, by whom and why |
| `get_accuracy` | Each check's pass rate against its declared threshold |
| `get_changes` | The change register and the versions seen in events |
| `export_subject` | Everything recorded about one `metadata.subject_id` |
| `forget` | GDPR erasure by a data field, or `field="metadata"` for `subject_id` |

## Example prompt in Cursor

> "Log that we chose Postgres for the agent store with parent reasoning."

Agent name in tool calls must match your dashboard agent (unless using tenant-wide key).
