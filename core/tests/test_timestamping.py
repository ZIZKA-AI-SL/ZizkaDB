"""RFC 3161 requests and responses, and the Merkle tree of chain heads (no database)."""

import hashlib
import importlib.util
import json
from datetime import timezone
from pathlib import Path

import pytest

from services import anchoring, timestamping
from tests.local_tsa import LocalTsa, openssl_available

needs_openssl = pytest.mark.skipif(not openssl_available(), reason="openssl CLI not installed")

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "verify_anchor.py"


def _verifier():
    spec = importlib.util.spec_from_file_location("verify_anchor", _SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("n", [1, 2, 3, 4, 5, 7, 8, 9, 16, 33])
def test_every_proof_leads_to_the_root(n):
    leaves = [hashlib.sha256(bytes([i])).digest() for i in range(n)]
    root, proofs = anchoring.merkle(leaves)
    verifier = _verifier()
    for leaf, proof in zip(leaves, proofs):
        assert anchoring.root_from_proof(leaf, proof) == root
        # The standalone verifier computes the same.
        assert verifier.root_from_proof(leaf, proof) == root


def test_a_changed_leaf_does_not_reach_the_root():
    leaves = [hashlib.sha256(bytes([i])).digest() for i in range(5)]
    root, proofs = anchoring.merkle(leaves)
    assert anchoring.root_from_proof(hashlib.sha256(b"x").digest(), proofs[2]) != root


def test_leaf_hash_is_the_same_in_the_verifier():
    args = ("8f1c0f4e-0000-4000-8000-000000000001", "bot", 42, "ab" * 32)
    assert anchoring.leaf_hash(*args) == _verifier().leaf_hash(*args)


_INTACT = {"intact": True, "chain_head": {"sequence_no": 2, "chain_hash": "newer"}}
_AGENT_CHANGED = {"intact": None, "summary": {"agent_changed": 1}, "problems": [], "chain_head": None}


@pytest.mark.parametrize(
    ("full", "since", "code", "message"),
    [
        (_INTACT, _INTACT, 0, "the chain is intact"),
        (_AGENT_CHANGED, None, 2, "run it again"),
        (_INTACT, _AGENT_CHANGED, 2, "run it again"),
        ({"intact": False, "problems": [{"problem": "chain_break"}], "chain_head": None}, None, 2, "the chain is broken"),
    ],
    ids=["intact", "changed-full", "changed-anchored", "broken"],
)
def test_the_verifier_does_not_call_a_changed_agent_broken_or_verified(monkeypatch, capsys, full, since, code, message):
    verifier = _verifier()
    anchors = {"anchoring": "on", "tenant_id": "t", "anchors": [{
        "anchor_id": "x", "sequence_no": 1, "chain_hash": "stamped", "gen_time": "now", "tsa_url": "tsa",
        "proof": [], "root": verifier.leaf_hash("t", "bot", 1, "stamped").hex(),
    }]}

    def get(base, key, path, params):
        if path.endswith("/token"):
            return b""
        if path == "/compliance/anchors":
            return json.dumps(anchors).encode()
        return json.dumps(since if "after_seq" in params else full).encode()

    monkeypatch.setattr(verifier, "_get", get)
    monkeypatch.setattr("sys.argv", ["verify_anchor.py", "--agent", "bot", "--key", "k"])
    assert verifier.main() == code
    out = capsys.readouterr().out
    assert message in out
    assert ("Not verified." in out) == (code != 0)


def test_request_is_well_formed_der():
    req = timestamping.build_request(bytes(range(32)), 7)
    assert req[0] == 0x30 and req[1] == len(req) - 2
    assert bytes(range(32)) in req
    with pytest.raises(ValueError):
        timestamping.build_request(b"short", 1)


@needs_openssl
def test_real_token_round_trip(tmp_path):
    tsa = LocalTsa(tmp_path)
    digest = hashlib.sha256(b"root").digest()
    resp = tsa.reply(timestamping.build_request(digest, 99))
    ts = timestamping.parse_response(resp, digest, 99)
    assert ts.gen_time.tzinfo == timezone.utc
    assert ts.policy == "1.2.3.4.1"
    assert timestamping.read_token(resp)["imprint"] == digest
    (tmp_path / "t.tsr").write_bytes(resp)
    assert tsa.openssl_verify(digest.hex(), tmp_path / "t.tsr")


@needs_openssl
def test_token_for_another_digest_or_nonce_is_refused(tmp_path):
    tsa = LocalTsa(tmp_path)
    digest = hashlib.sha256(b"root").digest()
    resp = tsa.reply(timestamping.build_request(digest, 5))
    with pytest.raises(timestamping.TimestampError, match="different digest"):
        timestamping.parse_response(resp, hashlib.sha256(b"other").digest(), 5)
    with pytest.raises(timestamping.TimestampError, match="nonce"):
        timestamping.parse_response(resp, digest, 6)


def test_refused_response_is_an_error():
    # TimeStampResp { PKIStatusInfo { status = 2 (rejection) } }
    resp = bytes.fromhex("3005" "3003" "020102")
    with pytest.raises(timestamping.TimestampError, match="refused"):
        timestamping.parse_response(resp, bytes(32), None)


def test_generalized_time_with_fraction():
    dt = timestamping._generalized_time("20261201093005.25Z")
    assert (dt.hour, dt.second, dt.microsecond) == (9, 5, 250000)


def test_anchoring_is_off_without_tsa_url(monkeypatch):
    monkeypatch.delenv("TSA_URL", raising=False)
    assert timestamping.tsa_url() is None
    monkeypatch.setenv("TSA_URL", "  ")
    assert timestamping.tsa_url() is None
