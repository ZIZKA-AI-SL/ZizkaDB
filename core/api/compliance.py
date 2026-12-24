"""Trusted timestamps over each agent's hash chain (RFC 3161), and the evidence bundle.

With ``TSA_URL`` set, services/anchoring.py stamps every agent's newest chain
link hourly. These routes return the anchors and the TSA's signed tokens so
anyone can check them with ``openssl ts -verify`` (docs/integrate/trusted-timestamps.md),
and the evidence bundle an auditor checks offline (docs/integrate/offline-verification.md).
"""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import StreamingResponse

from api.deps import assert_agent_allowed, get_tenant
from db.connection import get_pool
from services.anchoring import anchors_for_agent
from services.evidence import evidence_lines
from services.export_log import record_export
from services.exceptions import not_found
from services.timestamping import tsa_url

router = APIRouter()


@router.get("/anchors")
async def list_anchors(agent: str, tenant: dict = Depends(get_tenant)):
    """Trusted timestamps over this agent's chain, newest first."""
    await assert_agent_allowed(tenant, agent)
    rows = await anchors_for_agent(get_pool(), tenant["tenant_id"], agent)
    return {
        "agent": agent,
        "tenant_id": str(tenant["tenant_id"]),
        "anchoring": "on" if tsa_url() else "off",
        "anchors": [
            {
                "anchor_id": str(r["anchor_id"]),
                "sequence_no": r["sequence_no"],
                "chain_hash": r["chain_hash"],
                "root": r["root"],
                "proof": json.loads(r["proof"]) if isinstance(r["proof"], str) else r["proof"],
                "gen_time": r["gen_time"].isoformat(),
                "tsa_url": r["tsa_url"],
                "serial": r["serial"],
            }
            for r in rows
        ],
    }


@router.get("/anchors/{anchor_id}/token")
async def anchor_token(anchor_id: str, agent: str, tenant: dict = Depends(get_tenant)):
    """The RFC 3161 TimeStampResp, for ``openssl ts -verify``."""
    await assert_agent_allowed(tenant, agent)
    try:
        token = await get_pool().fetchval(
            """
            SELECT a.token FROM chain_anchors a
            WHERE a.anchor_id = $1::uuid AND EXISTS (
                SELECT 1 FROM chain_anchor_leaves l
                WHERE l.anchor_id = a.anchor_id AND l.tenant_id = $2::uuid AND l.agent_id = $3
            )
            """,
            anchor_id, tenant["tenant_id"], agent,
        )
    except Exception:
        token = None
    if token is None:
        raise not_found("Anchor not found for this agent")
    return Response(
        content=bytes(token),
        media_type="application/timestamp-reply",
        headers={"Content-Disposition": f'attachment; filename="{anchor_id}.tsr"'},
    )


@router.get("/evidence")
async def evidence_bundle(
    agent: str,
    include_content: bool = Query(default=True),
    tenant: dict = Depends(get_tenant),
):
    """Everything needed to check this agent's record offline, as NDJSON.

    Events, tombstones, erasure receipts, recorded head breaks and trusted
    timestamps with their tokens, from one snapshot. Check it with
    ``verifier/zizkadb_verify.py``, which recomputes everything itself and
    never contacts ZizkaDB. ``include_content=false`` leaves out event data and
    metadata, so the file holds no personal data; checksums are then taken as
    stored, while links, receipts and timestamps are still checked.
    """
    await assert_agent_allowed(tenant, agent)
    # Recorded first, so the bundle itself shows this export.
    await record_export(get_pool(), tenant, agent, "evidence", include_content=include_content)
    suffix = "" if include_content else "-no-content"
    return StreamingResponse(
        evidence_lines(get_pool(), tenant["tenant_id"], agent, include_content=include_content),
        media_type="application/x-ndjson",
        headers={"Content-Disposition": f'attachment; filename="{agent}-evidence{suffix}.ndjson"'},
    )
