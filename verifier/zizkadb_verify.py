#!/usr/bin/env python3
"""Check a ZizkaDB evidence bundle offline, without trusting the operator.

    python zizkadb_verify.py bundle.ndjson --ca tsa-ca.pem
    python zizkadb_verify.py bundle.ndjson --ca tsa-ca.pem --previous last-month.ndjson
    python zizkadb_verify.py bundle.ndjson --known-head 18423:9f2c...e1 --json

Get the bundle from GET /v1/compliance/evidence?agent=<agent> (or the SDKs'
``export_evidence``). This script never contacts ZizkaDB: it recomputes, from
the file alone,

1. every event's checksum (SHA-256 over the canonical event, format v2);
2. every link of the agent's hash chain, through events, tombstones of erased
   events and erasure receipts;
3. every erasure receipt's count and digest from the tombstones it seals;
4. every trusted timestamp: the stamped link is in the chain, its Merkle proof
   leads to the signed root, and (with --ca) the Time-Stamping Authority's
   signature is valid for that root (``openssl ts -verify``);
5. heads you recorded yourself (--known-head, --previous): the chain still
   runs through them, so history was not rolled back or rebuilt;
6. with --previous, event by event against that earlier export: every link it
   had is still there and unchanged, and an event erased since has an erasure
   receipt (an event hidden as a tombstone without one is reported).

What a pass proves: nothing in the chain was edited, removed, inserted or
reordered relative to itself; every erasure is accounted for by a receipt; and
everything up to the newest trusted timestamp existed, unchanged, at the time
the TSA signed. Links after the newest timestamp are consistent but rest on
the operator until the next timestamp; the report says how many.

Standard library only (Python 3.8+), plus the ``openssl`` CLI for step 4's
signature check. Exit code 0: verified; 2: problems found; 1: unusable input.
The formulas are those of core/services/checksum.py, audit_chain.py and
anchoring.py; core/tests/test_offline_verifier.py keeps them in step.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime, timezone

FORMAT = "zizkadb-evidence"
SUPPORTED_VERSIONS = (1,)
RECEIPT_REASON = "erasure_receipt"
LEAF_PREFIX = "zizkadb-anchor-v1"


class BundleError(Exception):
    """The file is not a complete, well-formed evidence bundle."""


# ── Formulas ───────────────────────────────────────────────────────────────


def canonical_json(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _uuid_str(value):
    if value is None or value == "":
        return None
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        return str(value)


def _utc_iso(text: str) -> str:
    return parse_time(text).astimezone(timezone.utc).isoformat()


def parse_time(text: str) -> datetime:
    value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def event_checksum_v2(tenant_id: str, agent: str, e: dict) -> str:
    preimage = {
        "v": 2,
        "tenant_id": _uuid_str(tenant_id),
        "agent_id": agent,
        "event_type": e["event_type"],
        "data": e["data"],
        "parent_event_id": _uuid_str(e.get("parent_event_id")),
        "session_id": e.get("session_id"),
        "timestamp": _utc_iso(e["timestamp"]),
        "sequence_no": int(e["sequence_no"]),
        "metadata": e.get("metadata") or None,
    }
    return hashlib.sha256(canonical_json(preimage).encode("utf-8")).hexdigest()


def event_checksum_v1(e: dict) -> str:
    content = json.dumps({"event": e["event_type"], "data": e["data"]}, sort_keys=True)
    return hashlib.sha256(content.encode()).hexdigest()


def chain_link(prev, checksum: str) -> str:
    return hashlib.sha256(f"{prev or ''}:{checksum}".encode()).hexdigest()


def erasure_digest(links, reason: str) -> str:
    h = hashlib.sha256()
    for sequence_no, chain_hash in links:
        h.update(f"{sequence_no}:{chain_hash}\n".encode())
    h.update(f"{reason}\n{len(links)}".encode())
    return h.hexdigest()


def anchor_leaf(tenant_id: str, agent: str, sequence_no: int, chain_hash: str) -> bytes:
    data = f"{LEAF_PREFIX}\n{tenant_id}\n{agent}\n{int(sequence_no)}\n{chain_hash}".encode()
    return hashlib.sha256(b"\x00" + data).digest()


def root_from_proof(leaf: bytes, proof) -> bytes:
    h = leaf
    for step in proof:
        sibling = bytes.fromhex(step["hash"])
        pair = sibling + h if step["side"] == "L" else h + sibling
        h = hashlib.sha256(b"\x01" + pair).digest()
    return h


# ── Reading ────────────────────────────────────────────────────────────────


class LazyRows:
    """The event and tombstone rows of a bundle file, read from disk each time
    they are iterated: a bundle of millions of events is never held in memory."""

    def __init__(self, path: str):
        self.path = path

    def __iter__(self):
        with open(self.path, encoding="utf-8") as f:
            for raw in f:
                if raw.strip():
                    line = json.loads(raw)
                    if line.get("type") in ("event", "tombstone"):
                        yield line


def read_bundle(path: str, *, stream: bool = False) -> dict:
    """The bundle's lines, checked for completeness against its end line.
    With ``stream``, the rows stay on disk (``LazyRows``) and are read again
    by each check that walks them."""
    header, rows, breaks, anchors, end = None, [], [], [], None
    counts = {"events": 0, "tombstones": 0}
    last_link = None
    with open(path, encoding="utf-8") as f:
        for number, raw in enumerate(f, 1):
            if not raw.strip():
                continue
            if end is not None:
                raise BundleError(f"line {number}: content after the end line")
            try:
                line = json.loads(raw)
            except ValueError as exc:
                raise BundleError(f"line {number}: not JSON ({exc})") from None
            kind = line.get("type")
            if header is None:
                if kind != "header" or line.get("format") != FORMAT:
                    raise BundleError("the first line is not a ZizkaDB evidence header")
                if line.get("version") not in SUPPORTED_VERSIONS:
                    raise BundleError(f"bundle format version {line.get('version')} is not supported; "
                                      "use a newer verifier")
                header = line
            elif kind in ("event", "tombstone"):
                counts["events" if kind == "event" else "tombstones"] += 1
                if line.get("chain_hash"):
                    last_link = (int(line["sequence_no"]), line["chain_hash"])
                if not stream:
                    rows.append(line)
            elif kind == "head_break":
                breaks.append(line)
            elif kind == "anchor":
                anchors.append(line)
            elif kind == "end":
                end = line
            else:
                raise BundleError(f"line {number}: unknown line type {kind!r}")
    if header is None:
        raise BundleError("empty file")
    if end is None:
        raise BundleError("no end line: the file is cut off")
    found = {**counts, "head_breaks": len(breaks), "anchors": len(anchors)}
    for key, count in found.items():
        if end.get(key) != count:
            raise BundleError(f"the end line counts {end.get(key)} {key}, the file has {count}")
    return {"header": header, "rows": LazyRows(path) if stream else rows, "head_breaks": breaks,
            "anchors": anchors, "last_link": last_link}


class Links:
    """The chain's links as the walk meets them: how many, the newest, and the
    hash of those asked for (``keep``; None keeps all). The checks after the
    walk only ever look up timestamped, recorded or known heads, so a large
    bundle keeps a handful of links, not millions."""

    def __init__(self, keep: set | None = None):
        self.keep, self.kept, self.ordinal, self.total, self.newest = keep, {}, {}, 0, None

    def add(self, seq: int, chain_hash: str) -> None:
        self.total += 1
        self.newest = seq if self.newest is None else max(self.newest, seq)
        if self.keep is None or seq in self.keep:
            self.kept[seq] = chain_hash
            self.ordinal[seq] = self.total

    def get(self, seq: int):
        return self.kept.get(seq)

    def after(self, seq: int | None) -> int:
        """How many links come after the one at seq (all of them for None)."""
        return self.total - self.ordinal.get(seq, 0) if seq is not None else self.total

    def __len__(self) -> int:
        return self.total


# ── Checks ─────────────────────────────────────────────────────────────────


class Report:
    def __init__(self):
        self.problems = []
        self.notes = []
        self.summary = {}

    def problem(self, kind: str, detail: str, **where):
        self.problems.append({"problem": kind, "detail": detail, **where})

    def note(self, text: str):
        self.notes.append(text)


def check_chain(bundle: dict, report: Report, keep: set | None = None) -> Links:
    """Walk the rows in order, once; returns the links (see ``Links``)."""
    h = bundle["header"]
    tenant, agent, with_content = h["tenant_id"], h["agent"], h.get("content", True)
    legacy_until = h.get("legacy_until_seq")
    checksum_since = parse_time(h["tombstone_checksum_since"]) if h.get("tombstone_checksum_since") else None
    receipt_since = parse_time(h["tombstone_receipt_since"]) if h.get("tombstone_receipt_since") else None

    s = {k: 0 for k in ("events", "checksums_recomputed", "legacy_checksums", "chained", "unchained_legacy",
                        "tombstones", "legacy_tombstones", "unsealed_tombstones", "receipts")}
    links = Links(keep)
    prev, started, last_seq = None, False, None
    sealed = {}      # receipt_id -> [(sequence_no, chain_hash, reason)]
    receipts = []

    for r in bundle["rows"]:
        seq = int(r["sequence_no"])
        where = {"sequence_no": seq, "event_id": r.get("event_id")}
        if last_seq is not None and seq <= last_seq:
            report.problem("out_of_order", "Rows are not in strictly increasing sequence order.", **where)
        last_seq = seq

        if r["type"] == "event":
            s["events"] += 1
            stored = r.get("checksum")
            if not stored:
                report.problem("checksum_missing", "The event has no checksum.", **where)
            elif with_content:
                s["checksums_recomputed"] += 1
                if stored != event_checksum_v2(tenant, agent, r):
                    if legacy_until is not None and seq <= legacy_until and stored == event_checksum_v1(r):
                        s["legacy_checksums"] += 1
                    else:
                        report.problem("checksum_mismatch",
                                       "The event's content does not match its checksum: it was changed.",
                                       **where)
            if r.get("chain_hash") is None:
                if started:
                    report.problem("unchained_after_chain_start",
                                   "An event without a link after the chain began: inserted directly.", **where)
                else:
                    s["unchained_legacy"] += 1
                continue
            s["chained"] += 1
        else:
            is_receipt = r.get("reason") == RECEIPT_REASON
            s["receipts" if is_receipt else "tombstones"] += 1
            if is_receipt:
                receipts.append(r)
            elif r.get("receipt_id"):
                sealed.setdefault(r["receipt_id"], []).append((seq, r.get("chain_hash"), r.get("reason")))
            elif receipt_since is not None and parse_time(r["deleted_at"]) >= receipt_since:
                s["unsealed_tombstones"] += 1
            if r.get("checksum") is None and not is_receipt:
                if checksum_since is None or parse_time(r["deleted_at"]) < checksum_since:
                    s["legacy_tombstones"] += 1
                else:
                    report.problem("tombstone_missing_checksum",
                                   "A tombstone written after the upgrade has no checksum, so its link "
                                   "cannot be checked.", **where)
                if r.get("chain_hash") is not None:
                    prev, started = r["chain_hash"], True
                    links.add(seq, r["chain_hash"])
                continue

        if r.get("chain_hash") != chain_link(prev, r.get("checksum") or ""):
            report.problem("chain_break",
                           "This link does not follow the previous one: a row before it was removed, "
                           "inserted or changed, or this row was changed.", **where)
        if r.get("chain_hash") is not None:
            prev, started = r["chain_hash"], True
            links.add(seq, r["chain_hash"])

    # Erasure receipts: each one's count and digest, from the tombstones that name it.
    receipt_ids = set()
    erasures = []
    for r in receipts:
        receipt_ids.add(r["event_id"])
        mine = sorted(sealed.get(r["event_id"], []))
        reasons = {reason for _, _, reason in mine}
        ok_count = r.get("erased_count") == len(mine)
        ok_digest = len(reasons) == 1 and erasure_digest(
            [(q, c) for q, c, _ in mine], next(iter(reasons))
        ) == r.get("checksum")
        erasures.append({
            "receipt": r["event_id"], "sequence_no": int(r["sequence_no"]), "deleted_at": r.get("deleted_at"),
            "reason": next(iter(reasons)) if len(reasons) == 1 else None, "erased": len(mine),
            "valid": ok_count and ok_digest,
        })
        if not (ok_count and ok_digest):
            found = (f"it seals {r.get('erased_count')} tombstone(s) but {len(mine)} name it" if not ok_count
                     else "the links of the tombstones it seals do not match its digest")
            report.problem("receipt_digest_mismatch",
                           f"Erasure receipt does not match its tombstones: {found}.",
                           sequence_no=int(r["sequence_no"]), event_id=r["event_id"])
    receipt_seq = {e["receipt"]: e["sequence_no"] for e in erasures}
    for receipt_id, mine in sealed.items():
        if receipt_id not in receipt_ids:
            report.problem("receipt_missing",
                           f"{len(mine)} tombstone(s) name an erasure receipt that is not in the chain: the "
                           "receipt was removed, or the tombstones were inserted or changed.",
                           sequence_no=min(q for q, _, _ in mine), receipt_id=receipt_id)
        elif any(q > receipt_seq[receipt_id] for q, _, _ in mine):
            report.problem("receipt_before_tombstones",
                           "A receipt comes before a tombstone it seals: the rows were reordered.",
                           receipt_id=receipt_id)

    # The head the write path recorded must still be a link, and the newest one.
    recorded = h.get("recorded_head")
    newest = links.newest
    if recorded:
        rseq = int(recorded["sequence_no"])
        if links.get(rseq) != recorded["chain_hash"]:
            report.problem("head_mismatch",
                           "The agent's recorded newest link is missing or different: the newest events "
                           "were removed or changed without going through an erasure.", sequence_no=rseq)
        elif newest is not None and rseq < newest:
            report.note(f"The recorded head (#{rseq}) is older than the newest link (#{newest}): an older "
                        "server version wrote after it, or the head was moved back.")
    for b in bundle["head_breaks"]:
        report.problem("head_mismatch",
                       f"When a later event was written, the recorded newest link was missing or different "
                       f"(detected {b.get('detected_at')}): the newest events had been removed or changed "
                       "without going through an erasure.", sequence_no=b.get("expected_seq"))

    if not with_content:
        report.note("This bundle has no event content, so checksums were taken as stored: the check proves "
                    "the order and completeness of the record and its erasures, not the content of each event.")
    s["newest_link"] = newest
    s["erasures"] = erasures
    report.summary.update(s)
    return links


def _token_time(text: str):
    """The signing time printed by ``openssl ts -reply -text``, e.g. "Dec 24 10:00:00.5 2026 GMT"."""
    m = re.search(r"^Time stamp:\s*(.+)$", text, re.M)
    if not m:
        return None
    stamp = re.sub(r"\.\d+", "", m.group(1).strip()).replace(" GMT", "")
    try:
        return datetime.strptime(stamp, "%b %d %H:%M:%S %Y").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _openssl_ts(token: bytes, root_hex: str, ca, untrusted):
    """(signature valid: True/False, or None if not checked; signing time read from the token; error)."""
    if shutil.which("openssl") is None:
        return None, None, "openssl is not installed"
    fd, path = tempfile.mkstemp(suffix=".tsr")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(token)
        text = subprocess.run(["openssl", "ts", "-reply", "-in", path, "-text"], capture_output=True, text=True)
        gen_time = _token_time(text.stdout)
        if not ca:
            return None, gen_time, "pass --ca"
        cmd = ["openssl", "ts", "-verify", "-digest", root_hex, "-in", path, "-CAfile", ca]
        if untrusted:
            cmd += ["-untrusted", untrusted]
        r = subprocess.run(cmd, capture_output=True, text=True)
        ok = r.returncode == 0 and "Verification: OK" in r.stdout
        last = (r.stdout + r.stderr).strip().splitlines()
        return ok, gen_time, None if ok else (last[-1] if last else "openssl ts -verify failed")
    finally:
        os.unlink(path)


def check_anchors(bundle: dict, links: Links, report: Report, ca: str | None, untrusted: str | None) -> None:
    h = bundle["header"]
    checked = []
    for a in bundle["anchors"]:
        seq = int(a["sequence_no"])
        where = {"sequence_no": seq, "anchor_id": a.get("anchor_id")}
        item = {"anchor_id": a.get("anchor_id"), "sequence_no": seq, "tsa_url": a.get("tsa_url"),
                "gen_time": None, "signature": "not checked", "valid": True}
        if links.get(seq) != a["chain_hash"]:
            item["valid"] = False
            report.problem("anchor_mismatch",
                           "The timestamped link is not in today's chain: history up to it was rebuilt, "
                           "or rolled back to before it.", **where)
        leaf = anchor_leaf(h["tenant_id"], h["agent"], seq, a["chain_hash"])
        if root_from_proof(leaf, a.get("proof") or []).hex() != a["root"]:
            item["valid"] = False
            report.problem("anchor_proof_invalid", "The Merkle proof does not lead to the signed root.", **where)
        try:
            token = base64.b64decode(a["token"], validate=True)
        except (ValueError, KeyError):
            token = b""
        if not token:
            item["valid"] = False
            report.problem("anchor_token_missing", "The anchor has no readable TSA token.", **where)
        else:
            ok, gen_time, err = _openssl_ts(token, a["root"], ca, untrusted)
            # The signing time is read from the signed token, not from the bundle.
            item["gen_time"] = gen_time.isoformat() if gen_time else None
            if gen_time is None:
                item["gen_time_stated"] = a.get("gen_time")
            if ok is True:
                item["signature"] = "valid"
            elif ok is False:
                item["valid"] = False
                item["signature"] = "invalid"
                report.problem("anchor_signature_invalid", f"The TSA token does not verify: {err}.", **where)
            elif err:
                item["signature"] = f"not checked ({err})"
        checked.append(item)

    valid = [x for x in checked if x["valid"]]
    report.summary["anchors"] = checked
    newest_link = report.summary.get("newest_link")
    if not bundle["anchors"]:
        report.note("No trusted timestamps in this bundle (anchoring is off on this server, or it has not run "
                    "yet): the check shows the record is consistent, but someone with database access could "
                    "rebuild it consistently. Compare with heads you recorded (--known-head, --previous).")
        report.summary["anchored_through"] = None
        report.summary["links_after_newest_anchor"] = links.after(None)
        return
    best = max(valid, key=lambda x: x["sequence_no"]) if valid else None
    report.summary["anchored_through"] = best and {"sequence_no": best["sequence_no"], "gen_time": best["gen_time"],
                                                   "signature": best["signature"]}
    report.summary["links_after_newest_anchor"] = links.after(best["sequence_no"] if best else None)
    if not ca:
        report.note("TSA signatures were not checked: pass --ca with the Time-Stamping Authority's CA "
                    "certificate. Without it the timestamps are only as trustworthy as the bundle.")
    if best and newest_link is not None and newest_link > best["sequence_no"]:
        report.note(f"{report.summary['links_after_newest_anchor']} link(s) after #{best['sequence_no']} are not "
                    "covered by a trusted timestamp yet; they rest on the operator until the next one.")


def check_known_heads(heads, links: Links, report: Report) -> None:
    newest = links.newest or 0
    results = []
    for seq, chain_hash, source in heads:
        ok = links.get(seq) == chain_hash
        results.append({"sequence_no": seq, "source": source, "valid": ok})
        if ok:
            continue
        if seq > newest:
            report.problem("history_rolled_back",
                           f"A head you recorded ({source}, #{seq}) is newer than anything in this bundle: "
                           "the record was rolled back, for example by restoring an older backup.",
                           sequence_no=seq)
        else:
            report.problem("known_head_mismatch",
                           f"A head you recorded ({source}, #{seq}) is not in this chain: the history up to "
                           "it was rebuilt, or rolled back (for example by restoring a backup) and written to "
                           "since.", sequence_no=seq)
    report.summary["known_heads"] = results


def heads_from_previous(path: str, agent: str, tenant: str) -> list:
    prev = read_bundle(path, stream=True)
    ph = prev["header"]
    if ph["agent"] != agent or ph["tenant_id"] != tenant:
        raise BundleError("--previous is a bundle of a different agent or account")
    heads = []
    if prev["last_link"]:
        seq, chain_hash = prev["last_link"]
        heads.append((seq, chain_hash, f"newest link of {os.path.basename(path)}"))
    for a in prev["anchors"]:
        heads.append((int(a["sequence_no"]), a["chain_hash"], f"anchor {a.get('anchor_id')} of {os.path.basename(path)}"))
    return heads


def compare_previous(previous: dict, bundle: dict, report: Report, source: str = "the earlier export") -> None:
    """Event by event against an earlier export of the same agent.

    Every link the earlier export had must still be there, unchanged. An event
    it had as an event may since have been erased, but only by an erasure with
    a receipt: that is lawful and reported as a note. An event erased without
    a receipt, or erased before and present again, is a problem.
    """
    ph, h = previous["header"], bundle["header"]
    if (ph["agent"], ph["tenant_id"]) != (h["agent"], h["tenant_id"]):
        report.problem("previous_other_agent", f"{source} is of a different agent or account.")
        return
    # Both exports are in sequence order: walk them side by side, so neither is
    # held in memory. The receipts and the newest link come from check_chain.
    receipts = {e["receipt"]: e["sequence_no"] for e in report.summary.get("erasures", [])}
    newest = report.summary.get("newest_link") or 0
    found = {"removed": [], "changed": [], "unsealed": [], "back": []}
    erased_since: dict[str, int] = {}
    current = iter(bundle["rows"])
    cur_row = next(current, None)
    for r in previous["rows"]:
        if r.get("chain_hash") is None:
            continue
        seq = int(r["sequence_no"])
        while cur_row is not None and int(cur_row["sequence_no"]) < seq:
            cur_row = next(current, None)
        cur = cur_row if cur_row is not None and int(cur_row["sequence_no"]) == seq else None
        if cur is None:
            if seq <= newest:
                found["removed"].append(seq)
            continue  # beyond the newest link: reported as a rolled-back head
        if cur.get("chain_hash") != r["chain_hash"]:
            found["changed"].append(seq)
        elif r["type"] == "event" and cur["type"] == "tombstone":
            if cur.get("receipt_id") in receipts:
                erased_since[cur["receipt_id"]] = erased_since.get(cur["receipt_id"], 0) + 1
            else:
                found["unsealed"].append(seq)
        elif r["type"] == "tombstone" and cur["type"] == "event":
            found["back"].append(seq)
    text = {
        "removed": ("removed_since_previous", "link(s) in {src} are gone, without a tombstone"),
        "changed": ("changed_since_previous", "link(s) in {src} are different now"),
        "unsealed": ("unsealed_erasure_since_previous",
                     "event(s) in {src} are now tombstones without an erasure receipt: hidden, not lawfully erased"),
        "back": ("erased_event_back", "event(s) erased in {src} are present again, for example after restoring a backup"),
    }
    for key, seqs in found.items():
        if seqs:
            kind, detail = text[key]
            report.problem(kind, f"{len(seqs)} {detail.format(src=source)} (first #{seqs[0]}).", sequence_no=seqs[0])
    if erased_since:
        report.note(f"{sum(erased_since.values())} event(s) in {source} were erased since, by "
                    f"{len(erased_since)} erasure receipt(s): "
                    + ", ".join(f"#{receipts[rid]}" for rid in erased_since) + ".")
    report.summary.setdefault("since_previous", []).append(
        {"source": source, **{k: len(v) for k, v in found.items()}, "erased_lawfully": sum(erased_since.values())})


def verify(bundle: dict, *, ca=None, untrusted=None, known_heads=(), previous=()) -> dict:
    report = Report()
    # The only links looked up after the walk: timestamped, recorded and known heads.
    recorded = bundle["header"].get("recorded_head")
    keep = {int(a["sequence_no"]) for a in bundle["anchors"]} | {int(q) for q, _, _ in known_heads}
    if recorded:
        keep.add(int(recorded["sequence_no"]))
    links = check_chain(bundle, report, keep)
    check_anchors(bundle, links, report, ca, untrusted)
    if known_heads:
        check_known_heads(known_heads, links, report)
    for name, prev in previous:
        compare_previous(prev, bundle, report, name)
    h = bundle["header"]
    return {
        "verified": not report.problems,
        "agent": h["agent"],
        "tenant_id": h["tenant_id"],
        "exported_at": h.get("exported_at"),
        "summary": report.summary,
        "problems": report.problems,
        "notes": report.notes,
    }


# ── Output ─────────────────────────────────────────────────────────────────


def print_report(result: dict) -> None:
    s = result["summary"]
    print(f"ZizkaDB evidence: agent {result['agent']} (account {result['tenant_id']}), exported {result['exported_at']}")
    print(f"  events {s['events']} (checksums recomputed {s['checksums_recomputed']}), "
          f"tombstones {s['tombstones']}, erasure receipts {s['receipts']}, links {s['chained'] + s['tombstones'] + s['receipts']}")
    for e in s["erasures"]:
        print(f"  erasure #{e['sequence_no']} ({e['reason']}, {e['deleted_at']}): {e['erased']} event(s) "
              f"{'receipt valid' if e['valid'] else 'RECEIPT INVALID'}")
    for a in s["anchors"]:
        when = a["gen_time"] or f"{a.get('gen_time_stated')} (as stated in the bundle)"
        print(f"  timestamp over #{a['sequence_no']} at {when} by {a['tsa_url']}: "
              f"signature {a['signature']}{'' if a['valid'] else ', INVALID'}")
    for c in s.get("since_previous", []):
        print(f"  since {c['source']}: {c['erased_lawfully']} erased with a receipt, {c['unsealed']} hidden without one, "
              f"{c['changed']} changed, {c['removed']} removed, {c['back']} erased events back")
    for k in s.get("known_heads", []):
        print(f"  your head #{k['sequence_no']} ({k['source']}): {'in the chain' if k['valid'] else 'NOT IN THE CHAIN'}")
    for p in result["problems"][:50]:
        where = f"#{p['sequence_no']}" if p.get("sequence_no") is not None else ""
        print(f"  [FAIL] {p['problem']} {where}: {p['detail']}")
    if len(result["problems"]) > 50:
        print(f"  ... and {len(result['problems']) - 50} more problems (use --json for all)")
    for n in result["notes"]:
        print(f"  [note] {n}")
    if result["verified"]:
        through = s.get("anchored_through")
        print("VERIFIED: the chain and its erasures are consistent"
              + (", and so are its timestamps" if s["anchors"] else "")
              + (f"; everything up to #{through['sequence_no']} existed unchanged at {through['gen_time']}"
                 if through and through["signature"] == "valid" else "") + ".")
    else:
        print(f"NOT VERIFIED: {len(result['problems'])} problem(s).")


def _known_head(text: str):
    seq, _, chain_hash = text.partition(":")
    if not seq.isdigit() or not re.fullmatch(r"[0-9a-f]{64}", chain_hash):
        raise argparse.ArgumentTypeError("expected SEQUENCE_NO:CHAIN_HASH (64 hex characters)")
    return int(seq), chain_hash, "--known-head"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Check a ZizkaDB evidence bundle offline.")
    ap.add_argument("bundle", help="the NDJSON file from GET /v1/compliance/evidence")
    ap.add_argument("--ca", help="the Time-Stamping Authority's CA certificate (PEM), to check its signatures")
    ap.add_argument("--tsa-cert", help="the TSA's own certificate, if its tokens do not include it")
    ap.add_argument("--known-head", action="append", default=[], type=_known_head, metavar="SEQ:HASH",
                    help="a chain head you recorded yourself earlier; repeatable")
    ap.add_argument("--previous", action="append", default=[], metavar="BUNDLE",
                    help="an earlier bundle of the same agent: every link it had must still be there, unchanged, "
                         "and events erased since must have a receipt")
    ap.add_argument("--json", action="store_true", help="print the full result as JSON")
    a = ap.parse_args(argv)
    try:
        bundle = read_bundle(a.bundle, stream=True)
        heads = list(a.known_head)
        previous = []
        for path in a.previous:
            heads += heads_from_previous(path, bundle["header"]["agent"], bundle["header"]["tenant_id"])
            previous.append((os.path.basename(path), read_bundle(path, stream=True)))
    except (OSError, BundleError, KeyError, ValueError) as exc:
        print(f"Cannot read the bundle: {exc}", file=sys.stderr)
        return 1
    result = verify(bundle, ca=a.ca, untrusted=a.tsa_cert, known_heads=heads, previous=previous)
    if a.json:
        print(json.dumps(result, indent=2, default=str))
    else:
        print_report(result)
    return 0 if result["verified"] else 2


if __name__ == "__main__":
    sys.exit(main())
