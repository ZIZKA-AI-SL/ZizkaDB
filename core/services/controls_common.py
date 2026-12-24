"""Small helpers shared by the one-agent controls (oversight, changes, accuracy, subjects)."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any

log = logging.getLogger(__name__)

# Event types the controls write into an agent's chain. Agents may write these
# types too (a review over REST or the SDK, say); the controls read state from
# their own tables, so a client-written event cannot suspend or resume an agent.
EVENT_REVIEW = "review"
EVENT_SUSPENDED = "agent_suspended"
EVENT_RESUMED = "agent_resumed"
EVENT_CHANGE = "agent_change"
EVENT_THRESHOLD = "check_threshold_declared"
EVENT_EXPORTED = "data_exported"


def now() -> datetime:
    return datetime.now(timezone.utc)


def utc(v: datetime | None) -> datetime | None:
    if v is None:
        return None
    return v.replace(tzinfo=timezone.utc) if v.tzinfo is None else v.astimezone(timezone.utc)


def iso(v: datetime | None) -> str | None:
    v = utc(v)
    return v.isoformat() if v else None


async def actor_name(pool, tenant: dict) -> str:
    """Who is acting: the signed-in user's email, else the API key, else 'dev'."""
    if tenant.get("email"):
        return str(tenant["email"])
    user_id = tenant.get("user_id")
    if user_id:
        email = await pool.fetchval("SELECT email FROM users WHERE user_id::text = $1", str(user_id))
        if email:
            return str(email)
        return f"user:{user_id}"
    if tenant.get("key_id"):
        return f"api_key:{tenant['key_id']}"
    return "dev"


async def agent_exists(pool, tenant_id: str, agent_id: str) -> bool:
    return bool(await pool.fetchval(
        "SELECT 1 FROM agents WHERE tenant_id = $1::uuid AND agent_id = $2", tenant_id, agent_id,
    ))


async def record_event(tenant_id: str, agent: str, event: str, data: dict, *,
                       parent_id: str | None = None, actor: str | None = None) -> str | None:
    """Write a control's record into the agent's hash chain; returns its event_id.

    A control action (suspending an agent, say) must not fail because the
    record could not be written (the monthly event cap, say): the control's own
    table holds the state, so this logs and returns None.
    """
    from services.event_write import write_event

    try:
        row = await write_event(
            tenant_id=tenant_id, agent=agent, event=event, data=data, parent_id=parent_id,
            metadata={"control": True, **({"actor": actor} if actor else {})},
        )
    except Exception as e:  # noqa: BLE001 - see docstring
        log.warning("control record %s for %s not written to the chain: %s", event, agent, e)
        return None
    return str(row["event_id"])


def as_dict(value: Any) -> dict:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return dict(value) if isinstance(value, dict) else {}
