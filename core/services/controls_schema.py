"""Tables for the one-agent controls.

Each control keeps its state in a table and also records what happened as an
event in the agent's hash chain (services/controls_common.record_event), so
the record is tamper-evident and covered by trusted timestamps like any other
event.

- suspension: agent_suspensions (reviews are events of type ``review``)
- changes:    agent_changes
- accuracy:   check_thresholds
"""

CONTROLS_DDL = """
CREATE TABLE IF NOT EXISTS agent_suspensions (
    suspension_id  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id      UUID NOT NULL REFERENCES tenants(tenant_id) ON DELETE CASCADE,
    agent_id       VARCHAR(255) NOT NULL,
    reason         TEXT NOT NULL,
    suspended_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    suspended_by   TEXT,
    incident_id    UUID,
    resumed_at     TIMESTAMPTZ,
    resumed_by     TEXT,
    resume_reason  TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_suspensions_active
    ON agent_suspensions (tenant_id, agent_id) WHERE resumed_at IS NULL;

CREATE TABLE IF NOT EXISTS agent_changes (
    change_id       UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL REFERENCES tenants(tenant_id) ON DELETE CASCADE,
    agent_id        VARCHAR(255) NOT NULL,
    version         VARCHAR(100) NOT NULL,
    model           TEXT,
    prompt_sha256   VARCHAR(64),
    tools           JSONB NOT NULL DEFAULT '[]'::jsonb,
    config          JSONB NOT NULL DEFAULT '{}'::jsonb,
    summary         TEXT NOT NULL,
    tested          TEXT,
    approved_by     TEXT,
    event_id        UUID,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_by      TEXT,
    UNIQUE (tenant_id, agent_id, version)
);

CREATE TABLE IF NOT EXISTS check_thresholds (
    tenant_id      UUID NOT NULL REFERENCES tenants(tenant_id) ON DELETE CASCADE,
    agent_id       VARCHAR(255) NOT NULL,
    check_name     VARCHAR(200) NOT NULL,
    min_pass_pct   DOUBLE PRECISION NOT NULL CHECK (min_pass_pct BETWEEN 0 AND 100),
    min_samples    INTEGER NOT NULL DEFAULT 30,
    note           TEXT,
    declared_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    declared_by    TEXT,
    event_id       UUID,
    PRIMARY KEY (tenant_id, agent_id, check_name)
);
"""

# Built CONCURRENTLY (db/connection.py) so a large events table keeps
# accepting writes while it builds.
SUBJECT_INDEX_NAME = "idx_events_subject"
SUBJECT_INDEX_DEFINITION = "ON events (tenant_id, (metadata->>'subject_id')) WHERE metadata ? 'subject_id'"
