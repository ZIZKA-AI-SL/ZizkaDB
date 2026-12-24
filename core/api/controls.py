"""One-agent controls, mounted under /v1/compliance.

- suspend switch:  status, suspend, resume, history
- oversight:       how the agent's decisions were reviewed (reviews are events
                   of type ``review`` logged with the SDK, ``log_review``)
- change register: versions of the agent, what changed, who approved it
- accuracy:        declared check thresholds and pass rates against them
- people:          export what is recorded about one subject_id (erase is
                   ``DELETE /v1/memory/forget`` with ``field: "metadata"``)

Reads need a key of that agent or a dashboard session; changes need a
read-write key of that agent or a dashboard session.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from api.deps import assert_agent_allowed, get_tenant, get_writer_tenant, is_unbound_api_key
from db.connection import get_pool
from services import accuracy, agent_changes, oversight, subjects
from services.export_log import record_export, subject_hash
from services.controls_common import actor_name, agent_exists, now, utc
from services.exceptions import bad_request, conflict, not_found

router = APIRouter()

MAX_PERIOD = timedelta(days=366)


def _period(from_: datetime | None, to: datetime | None, default_days: int = 30) -> tuple[datetime, datetime]:
    end = utc(to) or now()
    start = utc(from_) or end - timedelta(days=default_days)
    if start >= end:
        raise bad_request("'from' must be before 'to'")
    if end - start > MAX_PERIOD:
        raise bad_request("The period can be at most 366 days")
    return start, end


async def _known_agent(tenant: dict, agent: str) -> None:
    await assert_agent_allowed(tenant, agent)
    if not await agent_exists(get_pool(), tenant["tenant_id"], agent):
        raise not_found(f"No agent named {agent}. Log an event for it first.")


# ── Suspend switch ────────────────────────────────────────────────────────


@router.get("/agents/{agent}/status")
async def agent_status(agent: str, tenant: dict = Depends(get_tenant)):
    """Whether the agent is suspended. Agents call this before acting."""
    await assert_agent_allowed(tenant, agent)
    return await oversight.suspension_status(get_pool(), tenant["tenant_id"], agent)


class ReasonBody(BaseModel):
    reason: str = Field(..., min_length=3, max_length=1000)


@router.post("/agents/{agent}/suspend")
async def suspend_agent(agent: str, body: ReasonBody, tenant: dict = Depends(get_writer_tenant)):
    """Suspend the agent (EU AI Act Art. 14(4)(e), 26(5)). Recorded in its chain."""
    await _known_agent(tenant, agent)
    pool = get_pool()
    return await oversight.suspend(pool, tenant["tenant_id"], agent, body.reason, await actor_name(pool, tenant))


@router.post("/agents/{agent}/resume")
async def resume_agent(agent: str, body: ReasonBody, tenant: dict = Depends(get_writer_tenant)):
    await assert_agent_allowed(tenant, agent)
    pool = get_pool()
    out = await oversight.resume(pool, tenant["tenant_id"], agent, body.reason, await actor_name(pool, tenant))
    if out is None:
        raise conflict(f"{agent} is not suspended")
    return out


@router.get("/agents/{agent}/suspensions")
async def agent_suspensions(agent: str, tenant: dict = Depends(get_tenant)):
    await assert_agent_allowed(tenant, agent)
    return {"suspensions": await oversight.suspension_history(get_pool(), tenant["tenant_id"], agent)}


# ── Oversight ─────────────────────────────────────────────────────────────


@router.get("/agents/{agent}/oversight")
async def agent_oversight(
    agent: str,
    from_: datetime | None = Query(default=None, alias="from"),
    to: datetime | None = None,
    decision_events: list[str] | None = Query(default=None, max_length=20),
    tenant: dict = Depends(get_tenant),
):
    """How the agent's decisions in the period were reviewed (default: last 30 days)."""
    await assert_agent_allowed(tenant, agent)
    start, end = _period(from_, to)
    return await oversight.oversight_summary(get_pool(), tenant["tenant_id"], agent, start, end, decision_events)


# ── Change register ───────────────────────────────────────────────────────


class ChangeBody(BaseModel):
    version: str = Field(..., min_length=1, max_length=100)
    summary: str = Field(..., min_length=3, max_length=5000)
    model: str | None = Field(default=None, max_length=200)
    prompt_sha256: str | None = None
    tools: list[str] = Field(default_factory=list, max_length=200)
    config: dict[str, Any] = Field(default_factory=dict)
    tested: str | None = Field(default=None, max_length=2000)
    approved_by: str | None = Field(default=None, max_length=300)


@router.post("/agents/{agent}/changes", status_code=201)
async def register_change(agent: str, body: ChangeBody, tenant: dict = Depends(get_writer_tenant)):
    """Register a new version of the agent (a deployment pipeline can call this)."""
    await _known_agent(tenant, agent)
    pool = get_pool()
    try:
        return await agent_changes.register_change(pool, tenant["tenant_id"], agent, **body.model_dump(),
                                                   actor=await actor_name(pool, tenant))
    except agent_changes.ChangeError as e:
        raise bad_request(str(e))


@router.get("/agents/{agent}/changes")
async def get_agent_changes(agent: str, tenant: dict = Depends(get_tenant)):
    await assert_agent_allowed(tenant, agent)
    pool = get_pool()
    return {"changes": await agent_changes.list_changes(pool, tenant["tenant_id"], agent),
            "versions_logged": await agent_changes.version_usage(pool, tenant["tenant_id"], agent)}


# ── Accuracy ──────────────────────────────────────────────────────────────


@router.get("/agents/{agent}/accuracy")
async def get_accuracy(agent: str, from_: datetime | None = Query(default=None, alias="from"),
                       to: datetime | None = None, group_by: str = Query(default="group", max_length=64),
                       tenant: dict = Depends(get_tenant)):
    """Each check's pass rate against its declared threshold, overall and by group."""
    await assert_agent_allowed(tenant, agent)
    start, end = _period(from_, to)
    try:
        return await accuracy.accuracy(get_pool(), tenant["tenant_id"], agent, start, end, group_by)
    except accuracy.AccuracyError as e:
        raise bad_request(str(e))


class ThresholdBody(BaseModel):
    min_pass_pct: float = Field(..., ge=0, le=100)
    min_samples: int = Field(default=30, ge=1, le=1_000_000)
    note: str | None = Field(default=None, max_length=2000)


@router.put("/agents/{agent}/thresholds/{check}")
async def put_threshold(agent: str, check: str, body: ThresholdBody, tenant: dict = Depends(get_writer_tenant)):
    """Declare the minimum pass rate of a check, before measuring against it."""
    await _known_agent(tenant, agent)
    if not 1 <= len(check) <= 200:
        raise bad_request("check must be 1 to 200 characters")
    pool = get_pool()
    return await accuracy.declare_threshold(pool, tenant["tenant_id"], agent, check, body.min_pass_pct,
                                            body.min_samples, body.note, await actor_name(pool, tenant))


@router.get("/agents/{agent}/thresholds")
async def get_thresholds(agent: str, tenant: dict = Depends(get_tenant)):
    await assert_agent_allowed(tenant, agent)
    return {"thresholds": await accuracy.list_thresholds(get_pool(), tenant["tenant_id"], agent)}


# ── People affected ───────────────────────────────────────────────────────


@router.get("/subjects/{subject_id}/export")
async def export_subject(subject_id: str, tenant: dict = Depends(get_tenant)):
    """Every event linked to metadata.subject_id (GDPR Art. 15, 20).

    An agent's key exports that agent's events; a dashboard session all of them.
    Each agent whose events were exported gets a ``data_exported`` record.
    """
    if is_unbound_api_key(tenant):
        raise bad_request("Export needs an agent's API key: log an event with this key first, or use the dashboard.")
    if not 1 <= len(subject_id) <= 255:
        raise bad_request("subject_id must be 1 to 255 characters")
    pool = get_pool()
    result = await subjects.export_subject(pool, tenant["tenant_id"], subject_id, tenant.get("agent_id"))
    # One record per agent whose events were exported; the person only by hash.
    for agent in result["agents"]:
        await record_export(
            pool, tenant, agent, "subject", subject_sha256=subject_hash(subject_id),
            events=sum(1 for e in result["events"] if e["agent"] == agent),
        )
    return result
