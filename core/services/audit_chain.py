"""Per-agent hash chain over event checksums: proves nothing was removed or reordered.

Each event stores ``chain_hash = sha256(prev_chain_hash + ":" + checksum)``,
where ``prev_chain_hash`` is the agent's previous link ("" for the first one).
The checksum (services/checksum.py) covers the row's content; the chain covers
the sequence, so deleting, inserting or reordering a row breaks every later link.

Legitimate deletions (GDPR forget, retention) copy each deleted row's
``chain_hash`` and ``checksum`` into ``event_tombstones``. The tombstone keeps
the link, not the content, so the chain still verifies and shows where and why
rows were removed. Because it keeps the checksum, the verifier recomputes a
tombstone's link exactly like an event's, so the chain doesn't restart at an
erasure. A trigger fills the checksum when an older image writes the
tombstone, so tombstones stay checkable through a rolling deploy or downgrade.
Tombstones written before the upgrade (0.5.0) have no checksum; they are
accepted only if deleted before ``tombstone_checksum_cutoff.since``, which
``init_db()`` records once the trigger exists.

Each erasure also appends one receipt per agent that commits to the tombstones
it made (``erasure_digest``), and every tombstone names its receipt. The
verifier recomputes each receipt's count and digest from the tombstones that
name it (``receipt_digest_mismatch``) and reports tombstones whose receipt is
gone (``receipt_missing``, one per receipt). A tombstone without a receipt, deleted after
``tombstone_receipt_cutoff.since``, is counted in
``summary.unsealed_tombstones`` (ADR-009 H3).

Writes for one agent are serialised by the ``agents`` row lock the write path
takes (``INSERT ... ON CONFLICT DO UPDATE``), so the previous link read here is
the one the new event follows.

Threat model: like the checksum, the chain is unkeyed. Someone with write
access to the database could rebuild it end to end. Recording the head
(``chain_head``) outside ZizkaDB and passing it back as an anchor detects that.
"""

from __future__ import annotations

import hashlib
from typing import Any, Mapping

from services.checksum import CHECKSUM_COLUMNS, verify_stored_checksum

# Reads for verification, in sequence order.
CHAIN_PAGE_SIZE = 2000


def compute_chain_hash(prev_chain_hash: str | None, checksum: str) -> str:
    return hashlib.sha256(f"{prev_chain_hash or ''}:{checksum}".encode()).hexdigest()


async def latest_link(conn, tenant_id: str, agent_id: str) -> tuple[int, str] | None:
    """The agent's latest link as (sequence_no, chain_hash): its newest chained
    event or tombstone. Rows without a link (inserted outside the write path)
    are skipped, as the verifier does when it follows the chain."""
    row = await conn.fetchrow(
        """
        SELECT sequence_no, chain_hash FROM (
            (SELECT sequence_no, chain_hash FROM events
             WHERE tenant_id = $1 AND agent_id = $2 AND chain_hash IS NOT NULL
             ORDER BY sequence_no DESC LIMIT 1)
            UNION ALL
            (SELECT sequence_no, chain_hash FROM event_tombstones
             WHERE tenant_id = $1 AND agent_id = $2
             ORDER BY sequence_no DESC LIMIT 1)
        ) latest
        ORDER BY sequence_no DESC
        LIMIT 1
        """,
        tenant_id,
        agent_id,
    )
    if row is None or row.get("chain_hash") is None:
        return None
    return row["sequence_no"], row["chain_hash"]


async def record_head_break(conn, tenant_id: str, agent_id: str, stored_head, latest) -> None:
    """Keep evidence when a write finds the agent's recorded head gone (ADR-009 H5).

    Called by the write path under the agent's row lock, before it links the
    new event to ``latest``. If the recorded head's link is missing or has a
    different hash, the newest events were removed or changed outside an
    erasure; the new event would link past the gap and hide it for good, so the
    discrepancy is stored and the verifier keeps reporting it. A head that is
    an existing older link was left behind by an older image: not a break.
    """
    if not stored_head or stored_head.get("chain_head_seq") is None:
        return
    seq, expected = stored_head["chain_head_seq"], stored_head["chain_head_hash"]
    if latest is not None and latest == (seq, expected):
        return
    if (
        latest is not None
        and seq < latest[0]
        and await _link_hash_at(conn, tenant_id, agent_id, seq) == expected
    ):
        return
    await conn.execute(
        """
        INSERT INTO chain_head_breaks
            (tenant_id, agent_id, expected_seq, expected_hash, found_seq, found_hash)
        VALUES ($1, $2, $3, $4, $5, $6)
        """,
        tenant_id,
        agent_id,
        seq,
        expected,
        latest[0] if latest else None,
        latest[1] if latest else None,
    )


async def lock_events(conn, event_ids: list) -> None:
    """Take each event's advisory lock for this transaction, before deleting it.

    The key is ``hashtext`` of the id, the one the embed worker takes, so it
    cannot re-create a vector for a row being erased. Locks are taken in id
    order, byte-wise (``COLLATE "C"``), which is the order 0.5.0 used
    (``sorted(..., key=str)``): an older and a newer image erasing the same
    events during a rolling deploy lock in the same order and cannot deadlock.
    Two ids sharing a 32-bit key could still interleave badly; Postgres then
    aborts one transaction, which is retried, and that needs two collisions.
    """
    await conn.execute(
        """
        SELECT pg_advisory_xact_lock(hashtext(id))
        FROM (
            SELECT DISTINCT e::text COLLATE "C" AS id
            FROM unnest($1::uuid[]) AS e
            ORDER BY id
        ) ids
        """,
        event_ids,
    )


RECEIPT_REASON = "erasure_receipt"


def erasure_digest(links: list[tuple[int, str]], reason: str) -> str:
    """What a receipt commits to: its tombstones' links in sequence order, the
    erasure's reason and how many there are (ADR-009 H3)."""
    h = hashlib.sha256()
    for sequence_no, chain_hash in links:
        h.update(f"{sequence_no}:{chain_hash}\n".encode())
    h.update(f"{reason}\n{len(links)}".encode())
    return h.hexdigest()


async def delete_and_tombstone(conn, tenant_id: str, event_ids: list, reason: str) -> int:
    """Delete events, keeping a tombstone for each chained one; returns how many were deleted.

    One statement, so the tombstones and the count come from the rows this call
    actually deleted: an erasure that overlaps another one (which already
    deleted some of the rows) neither tombstones nor counts them twice.

    First locks the affected agents' rows, in ``agent_id`` order, the order
    agent and account delete use (agent rows, then their events): an erasure
    that deleted event rows before its agent row would deadlock with them.
    Call it after ``lock_events()`` and any network call, since writers to
    these agents wait until the transaction ends.

    Then seals each agent's tombstones with a receipt (``_append_receipts``).
    """
    await conn.execute(
        """
        SELECT 1 FROM agents
        WHERE tenant_id = $1
          AND agent_id IN (
              SELECT agent_id FROM events
              WHERE tenant_id = $1 AND event_id = ANY($2::uuid[])
          )
        ORDER BY agent_id COLLATE "C"
        FOR NO KEY UPDATE
        """,
        tenant_id,
        event_ids,
    )
    rows = await conn.fetch(
        """
        WITH gone AS (
            DELETE FROM events
            WHERE tenant_id = $1 AND event_id = ANY($2::uuid[])
            RETURNING tenant_id, agent_id, event_id, sequence_no, chain_hash, checksum
        ), receipts AS (
            SELECT agent_id, gen_random_uuid() AS receipt_id
            FROM gone WHERE chain_hash IS NOT NULL
            GROUP BY agent_id
        ), kept AS (
            INSERT INTO event_tombstones
                (tenant_id, agent_id, event_id, sequence_no, chain_hash, checksum, reason, receipt_id)
            SELECT g.tenant_id, g.agent_id, g.event_id, g.sequence_no, g.chain_hash, g.checksum,
                   $3, r.receipt_id
            FROM gone g JOIN receipts r USING (agent_id)
            WHERE g.chain_hash IS NOT NULL
            ON CONFLICT DO NOTHING
            RETURNING agent_id, receipt_id, sequence_no, chain_hash
        )
        -- The digest of each agent's sealed links, as erasure_digest() computes it.
        SELECT NULL AS agent_id, NULL::uuid AS receipt_id, NULL::int AS erased_count,
               NULL AS digest, (SELECT COUNT(*) FROM gone) AS deleted
        UNION ALL
        SELECT agent_id, receipt_id, COUNT(*)::int,
               encode(sha256(convert_to(
                   string_agg(sequence_no || ':' || chain_hash || E'\\n', '' ORDER BY sequence_no)
                   || $3 || E'\\n' || COUNT(*), 'UTF8')), 'hex'),
               NULL
        FROM kept GROUP BY agent_id, receipt_id
        """,
        tenant_id,
        event_ids,
        reason,
    )
    deleted = next(r["deleted"] for r in rows if r["deleted"] is not None)
    sealed = [r for r in rows if r["deleted"] is None]
    if sealed:
        await _append_receipts(conn, tenant_id, sealed)
    return deleted


async def _append_receipts(conn, tenant_id: str, sealed: list) -> None:
    """Seal an erasure's tombstones with one chained receipt per agent (ADR-009 H3).

    A receipt is a row in ``event_tombstones`` whose checksum is the digest of
    the tombstones it seals, linked like any other row. Older images read it as
    a tombstone, so they link after it and their verifier accepts it. The
    caller holds each agent's row lock (every event has one: ``fk_agent``), so
    no write takes a later ``sequence_no`` first, and the receipt becomes the agent's newest link (recorded as the head, ADR-009 H5).
    One statement for all agents; the link is computed as compute_chain_hash().
    """
    await conn.execute(
        """
        WITH s AS (
            SELECT * FROM unnest($2::text[], $3::uuid[], $4::int[], $5::text[])
                AS s(agent_id, receipt_id, erased_count, digest)
        ), receipt AS (
            INSERT INTO event_tombstones
                (tenant_id, agent_id, event_id, sequence_no, chain_hash, checksum,
                 reason, erased_count)
            SELECT $1, s.agent_id, s.receipt_id,
                   nextval(pg_get_serial_sequence('events', 'sequence_no')),
                   encode(sha256(convert_to(COALESCE(prev.chain_hash, '') || ':' || s.digest, 'UTF8')), 'hex'),
                   s.digest, $6, s.erased_count
            FROM s
            LEFT JOIN LATERAL (
                SELECT chain_hash FROM (
                    (SELECT sequence_no, chain_hash FROM events
                     WHERE tenant_id = $1 AND agent_id = s.agent_id AND chain_hash IS NOT NULL
                     ORDER BY sequence_no DESC LIMIT 1)
                    UNION ALL
                    (SELECT sequence_no, chain_hash FROM event_tombstones
                     WHERE tenant_id = $1 AND agent_id = s.agent_id
                     ORDER BY sequence_no DESC LIMIT 1)
                ) latest
                ORDER BY sequence_no DESC LIMIT 1
            ) prev ON TRUE
            RETURNING agent_id, sequence_no, chain_hash
        )
        UPDATE agents SET chain_head_seq = receipt.sequence_no, chain_head_hash = receipt.chain_hash
        FROM receipt
        WHERE agents.tenant_id = $1 AND agents.agent_id = receipt.agent_id
        """,
        tenant_id,
        [r["agent_id"] for r in sealed],
        [r["receipt_id"] for r in sealed],
        [r["erased_count"] for r in sealed],
        [r["digest"] for r in sealed],
        RECEIPT_REASON,
    )


async def verify_chain(
    pool,
    tenant_id: str,
    agent_id: str,
    *,
    after_seq: int | None = None,
    anchor: str | None = None,
    legacy_until_seq: int | None = None,
) -> dict:
    """Walk an agent's events and tombstones in order and check every link.

    ``after_seq`` + ``anchor`` resume from a head recorded earlier: the walk
    starts after that sequence number and expects ``anchor`` as the previous link.

    If the agent is deleted, or deleted and created again, during the check,
    the walk stops and ``summary.agent_changed`` is 1: ``intact`` is then None
    unless a break was already found, and ``chain_head`` is None.
    """
    summary = {
        "events": 0,
        "chained": 0,
        "unchained_legacy": 0,
        "tombstones": 0,
        "receipts": 0,
        "legacy_tombstones": 0,
        "unsealed_tombstones": 0,
        "stale_head": 0,
        "head_checked": 0,
        "recorded_head_breaks": 0,
        "checksum_mismatch": 0,
        "breaks": 0,
        "agent_changed": 0,
    }
    problems: list[dict[str, Any]] = []
    prev: str | None = anchor
    started = anchor is not None
    head: dict[str, Any] | None = None
    cursor = after_seq or 0
    # Tombstones without a checksum are accepted only from before this point.
    checksum_since = await pool.fetchval("SELECT since FROM tombstone_checksum_cutoff")
    # Tombstones without an erasure receipt likewise (ADR-009 H3).
    receipt_since = await pool.fetchval("SELECT since FROM tombstone_receipt_cutoff")
    # Walked tombstones by the receipt they name, until that receipt is checked:
    # [count, first sequence_no, last sequence_no].
    awaiting: dict[Any, list[int]] = {}
    # The agent row is read again after every page: rows of an agent created
    # again under this name must not be checked against the old agent's links.
    # One snapshot for the whole walk would hold a connection and block vacuum.
    stored_head = agent_row = await _stored_head(pool, tenant_id, agent_id)
    anchor_ok = True

    if anchor is not None and after_seq is not None:
        if await _link_hash_at(pool, tenant_id, agent_id, after_seq) != anchor:
            if _agent_changed(stored_head, await _stored_head(pool, tenant_id, agent_id)):
                summary["agent_changed"] = 1
            else:
                anchor_ok = False
                summary["breaks"] += 1
                problems.append({
                    "sequence_no": after_seq,
                    "problem": "anchor_mismatch",
                    "detail": "No event or tombstone at this sequence number has the anchor hash.",
                })

    while not summary["agent_changed"]:
        rows = await pool.fetch(
            # Each side is ordered and limited on its own index first: one
            # ORDER BY ... LIMIT over the whole UNION made Postgres read and
            # sort every remaining event for each page, so a full check grew
            # with the square of the chain length.
            f"""
            (SELECT 'event' AS kind, {CHECKSUM_COLUMNS}, chain_hash, NULL AS reason,
                    NULL::uuid AS receipt_id, NULL::int AS erased_count
             FROM events
             WHERE tenant_id = $1 AND agent_id = $2 AND sequence_no > $3
             ORDER BY sequence_no
             LIMIT {CHAIN_PAGE_SIZE})
            UNION ALL
            (SELECT 'tombstone', event_id, tenant_id, agent_id, deleted_at, NULL, NULL,
                    NULL, NULL, sequence_no, NULL, checksum, chain_hash, reason,
                    receipt_id, erased_count
             FROM event_tombstones
             WHERE tenant_id = $1 AND agent_id = $2 AND sequence_no > $3
             ORDER BY sequence_no
             LIMIT {CHAIN_PAGE_SIZE})
            ORDER BY sequence_no
            LIMIT {CHAIN_PAGE_SIZE}
            """,
            tenant_id, agent_id, cursor,
        )
        # Before any row is checked, and even when the page is empty.
        previous_row, agent_row = agent_row, await _stored_head(pool, tenant_id, agent_id)
        if _agent_changed(previous_row, agent_row):
            summary["agent_changed"] = 1
            break
        if not rows:
            break
        receipts = []
        for r in rows:
            _check_link(r, summary, problems, legacy_until_seq, prev, started, checksum_since)
            if r["kind"] == "tombstone":
                if r["reason"] == RECEIPT_REASON:
                    receipts.append(r)
                else:
                    _expect_receipt(r, awaiting, summary, receipt_since)
            if r["chain_hash"] is not None:
                prev = r["chain_hash"]
                started = True
                head = {"sequence_no": r["sequence_no"], "chain_hash": r["chain_hash"]}
            cursor = r["sequence_no"]
        if receipts:
            await _check_receipts(pool, tenant_id, agent_id, receipts, awaiting, summary, problems)
        if len(rows) < CHAIN_PAGE_SIZE:
            break

    # After a change these would describe the new agent, or rows deleted with
    # the old one (such as the receipt of an erasure split over two pages).
    if not summary["agent_changed"]:
        # A receipt always comes after the tombstones it seals, so the walk has
        # passed the receipt of every tombstone left here: it is missing, a
        # break (see _expect_receipt).
        _report_missing_receipts(awaiting, summary, problems)

        last_link = head
        if last_link is None and anchor is not None and after_seq is not None and anchor_ok:
            last_link = {"sequence_no": after_seq, "chain_hash": anchor}
        recorded = await _report_recorded_head_breaks(pool, tenant_id, agent_id, after_seq, summary, problems)
        await _check_stored_head(pool, tenant_id, agent_id, stored_head, last_link, recorded, summary, problems)

    intact: bool | None = summary["breaks"] == 0 and summary["checksum_mismatch"] == 0
    if intact and summary["agent_changed"]:
        intact = None

    return {
        "agent": agent_id,
        "intact": intact,
        "summary": summary,
        "problems": problems[:100],
        # A deleted agent's head must not be stored as an anchor.
        "chain_head": None if summary["agent_changed"] else head,
    }


def _check_link(
    r: Mapping[str, Any],
    summary: dict,
    problems: list,
    legacy_until_seq: int | None,
    prev: str | None,
    started: bool,
    checksum_since: Any,
) -> None:
    where = {"sequence_no": r["sequence_no"], "event_id": str(r["event_id"])}
    if r["kind"] == "tombstone":
        _check_tombstone(r, where, summary, problems, prev, checksum_since)
        return

    summary["events"] += 1
    status = verify_stored_checksum(r, legacy_until_seq)["status"]
    if status in ("mismatch", "missing"):
        summary["checksum_mismatch"] += 1
        problems.append({**where, "problem": f"checksum_{status}"})

    if r["chain_hash"] is None:
        if started:
            # A row without a link after the chain began was not written by
            # the write path: inserted directly into the table.
            summary["breaks"] += 1
            problems.append({**where, "problem": "unchained_after_chain_start"})
        else:
            summary["unchained_legacy"] += 1
        return

    summary["chained"] += 1
    if r["chain_hash"] != compute_chain_hash(prev, r["checksum"] or ""):
        summary["breaks"] += 1
        problems.append({
            **where,
            "problem": "chain_break",
            "detail": "The link does not follow the previous one: a row before it was "
                      "removed, inserted or changed, or this row's checksum was changed.",
        })


def _check_tombstone(
    r: Mapping[str, Any],
    where: dict,
    summary: dict,
    problems: list,
    prev: str | None,
    checksum_since: Any,
) -> None:
    """A tombstone's link is checked like an event's, from the checksum it kept.
    A receipt's checksum is its erasure digest, so its link is checked the same way."""
    is_receipt = r["reason"] == RECEIPT_REASON
    summary["receipts" if is_receipt else "tombstones"] += 1
    if r["checksum"] is None and not is_receipt:
        # The timestamp column carries deleted_at for tombstones.
        if checksum_since is None or r["timestamp"] < checksum_since:
            summary["legacy_tombstones"] += 1
        else:
            summary["breaks"] += 1
            problems.append({
                **where,
                "problem": "tombstone_missing_checksum",
                "detail": "This tombstone has no checksum, but every tombstone written "
                          "since the upgrade gets one, so its link cannot be checked.",
            })
        return

    # Receipts are newer than the checksum cutoff, so they always need one.
    if r["chain_hash"] != compute_chain_hash(prev, r["checksum"] or ""):
        summary["breaks"] += 1
        problems.append({
            **where,
            "problem": "chain_break",
            "detail": "The tombstone's link does not follow the previous one: a row "
                      "before it was removed, inserted or changed, or the tombstone was changed.",
        })


def _expect_receipt(
    r: Mapping[str, Any],
    awaiting: dict,
    summary: dict,
    receipt_since: Any,
) -> None:
    """Every erasure seals its tombstones with a receipt (ADR-009 H3).

    A tombstone that names a receipt waits for it: the erasure writes the
    receipt after its tombstones, in the same transaction, so the walk meets
    it later. If it never comes, that is a break (``receipt_missing``). This
    relies on one assumption: no version sets ``receipt_id`` without writing
    that receipt (older images never set it). A future migration that fills
    ``receipt_id`` on existing tombstones must write their receipts too.

    A tombstone without one is normal if it was deleted before receipts were
    checked (``tombstone_receipt_cutoff``). After that it was written by an
    older image (0.5.0 during a rolling deploy or after a downgrade, whose
    erasures must keep verifying) or straight into the table. Without a key
    the two look the same, so it is counted, not a break, like a stale head:
    ``summary.unsealed_tombstones`` tells an auditor to look.
    """
    if r["receipt_id"] is not None:
        # [count, first sequence_no, last sequence_no]: the walk is in order.
        seen = awaiting.setdefault(r["receipt_id"], [0, r["sequence_no"], r["sequence_no"]])
        seen[0] += 1
        seen[2] = r["sequence_no"]
        return
    # The timestamp column carries deleted_at for tombstones.
    if receipt_since is not None and r["timestamp"] >= receipt_since:
        summary["unsealed_tombstones"] += 1


def _agent_changed(before: tuple | None, after: tuple | None) -> bool:
    """Whether the agent row read earlier (``_stored_head``) was since deleted,
    or deleted and created again (a new ``first_seen``). An agent that had no
    row then is new, not changed."""
    return before is not None and (after is None or after[2] != before[2])


def _report_missing_receipts(awaiting: dict, summary: dict, problems: list) -> None:
    """One problem per missing receipt, not per tombstone: a retention batch
    can seal tens of thousands of them."""
    for receipt_id, (count, first, last) in awaiting.items():
        summary["breaks"] += 1
        problems.append({
            "sequence_no": first,
            "last_sequence_no": last,
            "tombstones": count,
            "receipt_id": str(receipt_id),
            "problem": "receipt_missing",
            "detail": f"{count} tombstone(s), sequence {first} to {last}, name an erasure receipt "
                      "that is not in the chain after them: the receipt was removed, or the "
                      "tombstones were inserted or changed.",
        })


async def _check_receipts(
    pool,
    tenant_id: str,
    agent_id: str,
    receipts: list,
    awaiting: dict,
    summary: dict,
    problems: list,
) -> None:
    """Recompute each receipt's count and digest from the tombstones that name it.

    The tombstones are read by ``receipt_id``, not taken from the walk: a check
    resumed from an anchor has not walked tombstones before it, and an erasure
    that commits during the walk can tombstone rows the walk already passed as
    events. A receipt and its tombstones are written in one transaction, so
    this read sees all of them (one statement, one snapshot). A receipt that
    is gone by now went with its agent (agent delete during the check), so it
    is not reported.

    The two branches are disjoint (by ``reason``) and each has its own index:
    the sealed tombstones by ``idx_event_tombstones_receipt``, the receipts
    themselves by the primary key.
    """
    ids = [r["event_id"] for r in receipts]
    rows = await pool.fetch(
        """
        SELECT event_id, receipt_id, sequence_no, chain_hash, reason
        FROM event_tombstones
        WHERE tenant_id = $1 AND agent_id = $2
          AND receipt_id = ANY($3::uuid[]) AND reason <> $4
        UNION ALL
        SELECT event_id, receipt_id, sequence_no, chain_hash, reason
        FROM event_tombstones
        WHERE tenant_id = $1 AND agent_id = $2
          AND event_id = ANY($3::uuid[]) AND reason = $4
        ORDER BY sequence_no
        """,
        tenant_id,
        agent_id,
        ids,
        RECEIPT_REASON,
    )
    still_there = {row["event_id"] for row in rows if row["reason"] == RECEIPT_REASON}
    sealed: dict[Any, list] = {}
    for row in rows:
        if row["receipt_id"] is not None and row["reason"] != RECEIPT_REASON:
            sealed.setdefault(row["receipt_id"], []).append(row)

    for r in receipts:
        awaiting.pop(r["event_id"], None)
        if r["event_id"] not in still_there:
            continue
        links = sealed.get(r["event_id"], [])
        reasons = {row["reason"] for row in links}
        digest_ok = len(reasons) == 1 and erasure_digest(
            [(row["sequence_no"], row["chain_hash"]) for row in links], reasons.pop()
        ) == r["checksum"]
        if r["erased_count"] == len(links) and digest_ok:
            continue
        if r["erased_count"] != len(links):
            found = f"It seals {r['erased_count']} tombstone(s), but {len(links)} name it"
        else:
            found = "The links of the tombstones it seals do not match its digest"
        summary["breaks"] += 1
        problems.append({
            "sequence_no": r["sequence_no"],
            "event_id": str(r["event_id"]),
            "problem": "receipt_digest_mismatch",
            "detail": f"Erasure receipt does not match its tombstones. {found}: "
                      "a sealed tombstone was removed, added or changed.",
        })


async def _link_hash_at(pool, tenant_id: str, agent_id: str, sequence_no: int) -> str | None:
    """The agent's link at this sequence number, from an event or a tombstone."""
    return await pool.fetchval(
        """
        SELECT chain_hash FROM events
        WHERE tenant_id = $1 AND agent_id = $2 AND sequence_no = $3
        UNION ALL
        SELECT chain_hash FROM event_tombstones
        WHERE tenant_id = $1 AND agent_id = $2 AND sequence_no = $3
        LIMIT 1
        """,
        tenant_id,
        agent_id,
        sequence_no,
    )


async def _stored_head(pool, tenant_id: str, agent_id: str) -> tuple | None:
    """(head seq, head hash, first_seen), or None when the agent row is gone."""
    row = await pool.fetchrow(
        """
        SELECT chain_head_seq, chain_head_hash, first_seen
        FROM agents WHERE tenant_id = $1 AND agent_id = $2
        """,
        tenant_id,
        agent_id,
    )
    return None if row is None else (row["chain_head_seq"], row["chain_head_hash"], row["first_seen"])


async def _check_stored_head(
    pool,
    tenant_id: str,
    agent_id: str,
    before: tuple | None,
    last_link: Mapping[str, Any] | None,
    recorded_seqs: set,
    summary: dict,
    problems: list,
) -> None:
    """Check the head the write path recorded, as read before the walk.

    Its link must still exist with the same hash: forget and retention keep a
    tombstone with it, so only removing or changing the newest events outside
    an erasure loses it. That holds even if a write moved the head during the
    walk. The head is read again only after the link lookup, and the check is
    skipped when the agent row disappeared or was re-created meanwhile
    (``first_seen`` changed), or when no head was recorded yet (no write since
    the upgrade). A discrepancy a write already recorded is not counted twice.

    A head that is an existing older link, unchanged during the check, is
    stale: an older image (which does not record heads) wrote after it. Not a
    break, but on a deployment that never ran an older image it means the head
    was moved back.
    """
    if before is None or before[0] is None:
        return  # Not recorded yet: no write since the upgrade that added it.
    seq, expected = before[0], before[1]
    found = await _link_hash_at(pool, tenant_id, agent_id, seq)
    after = await _stored_head(pool, tenant_id, agent_id)
    if _agent_changed(before, after):
        return  # The agent was deleted or re-created during the check.
    summary["head_checked"] = 1
    if found != expected:
        if seq not in recorded_seqs:
            summary["breaks"] += 1
            problems.append({
                "sequence_no": seq,
                "problem": "head_mismatch",
                "detail": "The agent's recorded newest link is missing or different: the newest "
                          "events were removed or changed without going through an erasure.",
            })
        return
    if after == before and last_link is not None and seq < last_link["sequence_no"]:
        summary["stale_head"] = 1


async def _report_recorded_head_breaks(
    pool, tenant_id: str, agent_id: str, after_seq: int | None, summary: dict, problems: list
) -> set:
    """Discrepancies a later write found and kept (see record_head_break).

    A check resumed from an anchor (``after_seq``) reports only those about
    links after it, so an incident the caller already saw doesn't block every
    later incremental check. Returns the reported head sequence numbers.
    """
    rows = await pool.fetch(
        """
        SELECT expected_seq, found_seq, detected_at FROM chain_head_breaks
        WHERE tenant_id = $1 AND agent_id = $2 AND expected_seq > $3
        ORDER BY expected_seq
        """,
        tenant_id,
        agent_id,
        after_seq or 0,
    )
    for r in rows:
        summary["breaks"] += 1
        summary["recorded_head_breaks"] += 1
        problems.append({
            "sequence_no": r["expected_seq"],
            "problem": "head_mismatch",
            "detail": "When a later event was written, the agent's recorded newest link was "
                      "missing or different: the newest events had been removed or changed "
                      f"without going through an erasure (found sequence {r['found_seq']}, "
                      f"detected {r['detected_at'].isoformat()}).",
        })
    return {r["expected_seq"] for r in rows}
