"""The standalone verifier (verifier/zizkadb_verify.py) computes exactly what the server does.

It cannot import the server's code (auditors run it alone), so these tests keep
its copies of the formulas in step with services/checksum.py, audit_chain.py
and anchoring.py, and check how it reads bundles.
"""

import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from services import anchoring
from services.audit_chain import compute_chain_hash, erasure_digest
from services.checksum import compute_event_checksum_v2, compute_legacy_checksum

_PATH = Path(__file__).resolve().parents[2] / "verifier" / "zizkadb_verify.py"
_spec = importlib.util.spec_from_file_location("zizkadb_verify", _PATH)
zv = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(zv)

TENANT = "6f1c2a3e-5b7d-4e8f-9a0b-1c2d3e4f5a6b"
AGENT = "claims-bot"

EVENTS = [
    {"event_type": "decision", "data": {"claim": "C-1", "amount": 1250.5, "ok": True}, "metadata": None,
     "parent_event_id": None, "session_id": None},
    {"event_type": "tool_call", "data": {"name": "José Müller", "nested": {"b": [1, 2.0, None], "a": "ü"}},
     "metadata": {"model": "gpt-x", "temperature": 0.2}, "parent_event_id": "AAAAAAAA-BBBB-4CCC-8DDD-EEEEEEEEEEEE",
     "session_id": "s-1"},
    {"event_type": "step", "data": {}, "metadata": {}, "parent_event_id": None, "session_id": ""},
    {"event_type": "big", "data": {"n": 12345678901234567890, "f": 1e-7, "emoji": "🙂"}, "metadata": None,
     "parent_event_id": None, "session_id": "s-2"},
]


@pytest.mark.parametrize("e", EVENTS)
@pytest.mark.parametrize("at", [
    datetime(2026, 12, 24, 9, 30, 0, 123456, tzinfo=timezone.utc),
    datetime(2026, 12, 24, 10, 30, 0, tzinfo=timezone(timedelta(hours=1))),
    datetime(2026, 1, 1, 0, 0, 0),  # naive: UTC on both sides
])
def test_event_checksum_matches_the_server(e, at):
    server = compute_event_checksum_v2(
        tenant_id=TENANT, agent_id=AGENT, event_type=e["event_type"], data=e["data"],
        parent_event_id=e["parent_event_id"], session_id=e["session_id"], timestamp=at,
        sequence_no=42, metadata=e["metadata"],
    )
    # What the bundle carries: the line as JSON, read back.
    line = json.loads(json.dumps({**e, "timestamp": at.isoformat(), "sequence_no": 42}))
    assert zv.event_checksum_v2(TENANT, AGENT, line) == server
    assert zv.event_checksum_v1(line) == compute_legacy_checksum(e["event_type"], e["data"])


def test_links_receipts_and_merkle_proofs_match_the_server():
    assert zv.chain_link(None, "ab") == compute_chain_hash(None, "ab") == compute_chain_hash("", "ab")
    assert zv.chain_link("cd" * 32, "ef") == compute_chain_hash("cd" * 32, "ef")
    links = [(3, "a" * 64), (7, "b" * 64)]
    assert zv.erasure_digest(links, "forget") == erasure_digest(links, "forget")
    for n in (1, 2, 3, 5, 8):
        heads = [(f"agent-{i}", 10 + i, f"{i:x}" * 64) for i in range(n)]
        leaves = [anchoring.leaf_hash(TENANT, a, s, c) for a, s, c in heads]
        root, proofs = anchoring.merkle(leaves)
        for (a, s, c), proof in zip(heads, proofs):
            assert zv.anchor_leaf(TENANT, a, s, c) == anchoring.leaf_hash(TENANT, a, s, c)
            assert zv.root_from_proof(zv.anchor_leaf(TENANT, a, s, c), proof) == root


# ── A bundle built by hand ────────────────────────────────────────────────


def _bundle(n=4, erase=(), content=True):
    """n events; the ones at the positions in ``erase`` erased by one forget."""
    header = {"type": "header", "format": zv.FORMAT, "version": 1, "tenant_id": TENANT, "agent": AGENT,
              "exported_at": "2026-12-24T12:00:00+00:00", "content": content, "legacy_until_seq": None,
              "tombstone_checksum_since": "2026-01-01T00:00:00+00:00",
              "tombstone_receipt_since": "2026-01-01T00:00:00+00:00", "recorded_head": None}
    rows, prev = [], None
    for i in range(n):
        e = {"type": "event", "event_id": f"00000000-0000-4000-8000-{i:012d}", "sequence_no": i + 1,
             "timestamp": f"2026-12-24T10:00:0{i}+00:00", "event_type": "step", "parent_event_id": None,
             "session_id": None, "data": {"user": f"u{i}"}, "metadata": None}
        e["checksum"] = zv.event_checksum_v2(TENANT, AGENT, e)
        e["chain_hash"] = prev = zv.chain_link(prev, e["checksum"])
        rows.append(e)
    if erase:
        receipt_id = "11111111-1111-4111-8111-111111111111"
        for i in erase:
            e = rows[i]
            rows[i] = {"type": "tombstone", "event_id": e["event_id"], "sequence_no": e["sequence_no"],
                       "deleted_at": "2026-12-24T11:00:00+00:00", "reason": "forget", "receipt_id": receipt_id,
                       "erased_count": None, "checksum": e["checksum"], "chain_hash": e["chain_hash"]}
        sealed = [(rows[i]["sequence_no"], rows[i]["chain_hash"]) for i in erase]
        digest = zv.erasure_digest(sealed, "forget")
        rows.append({"type": "tombstone", "event_id": receipt_id, "sequence_no": n + 1,
                     "deleted_at": "2026-12-24T11:00:00+00:00", "reason": "erasure_receipt", "receipt_id": None,
                     "erased_count": len(erase), "checksum": digest, "chain_hash": zv.chain_link(prev, digest)})
    if not content:
        for r in rows:
            r.pop("data", None)
            r.pop("metadata", None)
    last = rows[-1]
    header["recorded_head"] = {"sequence_no": last["sequence_no"], "chain_hash": last["chain_hash"]}
    return {"header": header, "rows": rows, "head_breaks": [], "anchors": []}


def _write(tmp_path, b, name="b.ndjson"):
    lines = [b["header"], *b["rows"], *b["head_breaks"], *b["anchors"],
             {"type": "end", "events": sum(r["type"] == "event" for r in b["rows"]),
              "tombstones": sum(r["type"] == "tombstone" for r in b["rows"]),
              "head_breaks": len(b["head_breaks"]), "anchors": len(b["anchors"])}]
    path = tmp_path / name
    path.write_text("".join(json.dumps(x) + "\n" for x in lines))
    return path


def _problems(b, **kw):
    return [p["problem"] for p in zv.verify(b, **kw)["problems"]]


def test_an_intact_bundle_with_an_erasure_verifies(tmp_path):
    b = _bundle(5, erase=(1, 3))
    result = zv.verify(b)
    assert result["verified"], result["problems"]
    assert result["summary"]["erasures"][0] | {"valid": True} == result["summary"]["erasures"][0]
    assert result["summary"]["erasures"][0]["erased"] == 2
    assert zv.main([str(_write(tmp_path, b))]) == 0


@pytest.mark.parametrize("tamper, expected", [
    (lambda b: b["rows"][0]["data"].update(user="someone else"), "checksum_mismatch"),
    (lambda b: b["rows"].pop(1), "chain_break"),
    (lambda b: b["rows"].__setitem__(slice(1, 3), [b["rows"][2], b["rows"][1]]), "out_of_order"),
    (lambda b: b["rows"].pop(), "receipt_missing"),               # the receipt removed
    (lambda b: b["rows"][3].update(chain_hash="0" * 64), "chain_break"),
    (lambda b: b["header"].update(recorded_head={"sequence_no": 99, "chain_hash": "f" * 64}), "head_mismatch"),
])
def test_changes_are_found(tamper, expected):
    b = _bundle(5, erase=(1, 3))
    tamper(b)
    assert expected in _problems(b)


def test_a_rolled_back_or_rebuilt_history_is_found_against_a_known_head(tmp_path):
    old = _bundle(5)
    old_path = _write(tmp_path, old, "old.ndjson")
    # Rolled back: the newest event is gone, head and all (a restored backup).
    rolled = _bundle(4)
    heads = zv.heads_from_previous(str(old_path), AGENT, TENANT)
    assert zv.verify(rolled)["verified"]  # consistent on its own...
    assert "history_rolled_back" in _problems(rolled, known_heads=heads)  # ...but not against the old head
    # Rebuilt: one event's content changed and every later link recomputed.
    rebuilt = _bundle(5)
    rebuilt["rows"][4]["data"]["user"] = "x"
    prev = rebuilt["rows"][3]["chain_hash"]
    rebuilt["rows"][4]["checksum"] = zv.event_checksum_v2(TENANT, AGENT, rebuilt["rows"][4])
    rebuilt["rows"][4]["chain_hash"] = zv.chain_link(prev, rebuilt["rows"][4]["checksum"])
    rebuilt["header"]["recorded_head"]["chain_hash"] = rebuilt["rows"][4]["chain_hash"]
    assert zv.verify(rebuilt)["verified"]
    assert "known_head_mismatch" in _problems(rebuilt, known_heads=heads)


def test_a_bundle_without_content_still_checks_links_and_receipts():
    b = _bundle(5, erase=(2,), content=False)
    result = zv.verify(b)
    assert result["verified"] and result["summary"]["checksums_recomputed"] == 0
    assert any("no event content" in n for n in result["notes"])
    b["rows"].pop(1)
    assert "chain_break" in _problems(b)


def test_cut_off_or_foreign_files_are_refused(tmp_path):
    path = _write(tmp_path, _bundle(3))
    lines = path.read_text().splitlines()
    path.write_text("\n".join(lines[:-1]) + "\n")
    with pytest.raises(zv.BundleError, match="cut off"):
        zv.read_bundle(str(path))
    path.write_text("\n".join(lines[:2] + lines[3:]) + "\n")
    with pytest.raises(zv.BundleError, match="end line counts"):
        zv.read_bundle(str(path))
    path.write_text('{"type": "header", "format": "something-else"}\n')
    with pytest.raises(zv.BundleError, match="not a ZizkaDB evidence header"):
        zv.read_bundle(str(path))
    assert zv.main([str(path)]) == 1


def test_against_an_earlier_export_event_by_event():
    old = _bundle(6)
    # Hidden as erased, without a receipt: the links do not change, the
    # earlier export is what shows it.
    hidden = _bundle(6)
    r = hidden["rows"][2]
    hidden["rows"][2] = {"type": "tombstone", "event_id": r["event_id"], "sequence_no": r["sequence_no"],
                         "deleted_at": "2026-12-24T11:00:00+00:00", "reason": "forget", "receipt_id": None,
                         "erased_count": None, "checksum": r["checksum"], "chain_hash": r["chain_hash"]}
    assert zv.verify(hidden)["verified"]  # consistent on its own (counted as unsealed)
    found = zv.verify(hidden, previous=[("old", old)])
    assert [p["problem"] for p in found["problems"]] == ["unsealed_erasure_since_previous"]
    # A lawful erasure since: a note, not a problem.
    lawful = _bundle(6, erase=(2,))
    result = zv.verify(lawful, previous=[("old", old)])
    assert result["verified"] and result["summary"]["since_previous"][0]["erased_lawfully"] == 1
    assert any("erased since" in n for n in result["notes"])
    # An erased event back again (a restored backup).
    back = zv.verify(old, previous=[("lawful", lawful)])
    assert "erased_event_back" in [p["problem"] for p in back["problems"]]


def test_previous_from_the_command_line(tmp_path):
    old = _write(tmp_path, _bundle(6), "old.ndjson")
    hidden = _bundle(6)
    r = hidden["rows"][3]
    hidden["rows"][3] = {"type": "tombstone", "event_id": r["event_id"], "sequence_no": r["sequence_no"],
                         "deleted_at": "2026-12-24T11:00:00+00:00", "reason": "forget", "receipt_id": None,
                         "erased_count": None, "checksum": r["checksum"], "chain_hash": r["chain_hash"]}
    new = _write(tmp_path, hidden, "new.ndjson")
    assert zv.main([str(new)]) == 0
    assert zv.main([str(new), "--previous", str(old)]) == 2


def test_streaming_gives_the_same_result_without_holding_the_rows(tmp_path):
    old = _write(tmp_path, _bundle(6), "old.ndjson")
    erased = _bundle(6, erase=(2,))
    erased["rows"][0]["data"]["user"] = "changed"  # and one edit
    new = _write(tmp_path, erased, "new.ndjson")
    in_memory = zv.verify(zv.read_bundle(str(new)), previous=[("old", zv.read_bundle(str(old)))])
    streamed_bundle = zv.read_bundle(str(new), stream=True)
    assert isinstance(streamed_bundle["rows"], zv.LazyRows)
    streamed = zv.verify(streamed_bundle, previous=[("old", zv.read_bundle(str(old), stream=True))])
    assert [p["problem"] for p in streamed["problems"]] == [p["problem"] for p in in_memory["problems"]]
    assert streamed["summary"]["since_previous"] == in_memory["summary"]["since_previous"]
    assert streamed["notes"] == in_memory["notes"]
