#!/usr/bin/env python3
"""Check an agent's trusted timestamp (RFC 3161) against a running ZizkaDB.

Standard library only, plus the ``openssl`` CLI for the TSA's signature.

    python scripts/verify_anchor.py --agent my-agent --ca tsa-ca.pem [--tsa-cert tsa.crt]

It checks three things for the newest anchor (or ``--anchor <id>``):

1. The agent's stamped chain link leads, through its Merkle proof, to the
   root the Time-Stamping Authority signed.
2. The TSA's token is valid for that root (``openssl ts -verify``). Needs the
   TSA's CA certificate (``--ca``); skipped without it.
3. Today's chain still runs through the stamped link: the whole chain is
   intact, and the events after the stamped link follow from it.

If all three pass, every event up to the stamped sequence number existed,
unchanged, at the TSA's time. See docs/integrate/trusted-timestamps.md.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request

LEAF_PREFIX = "zizkadb-anchor-v1"


def leaf_hash(tenant_id: str, agent_id: str, sequence_no: int, chain_hash: str) -> bytes:
    data = f"{LEAF_PREFIX}\n{tenant_id}\n{agent_id}\n{int(sequence_no)}\n{chain_hash}".encode()
    return hashlib.sha256(b"\x00" + data).digest()


def root_from_proof(leaf: bytes, proof: list[dict]) -> bytes:
    h = leaf
    for step in proof:
        sib = bytes.fromhex(step["hash"])
        pair = sib + h if step["side"] == "L" else h + sib
        h = hashlib.sha256(b"\x01" + pair).digest()
    return h


def _get(base: str, key: str, path: str, params: dict) -> bytes:
    url = f"{base.rstrip('/')}/v1{path}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--agent", required=True)
    ap.add_argument("--url", default=os.getenv("ZIZKADB_URL", "http://localhost:8000"))
    ap.add_argument("--key", default=os.getenv("ZIZKADB_API_KEY"), help="API key (or ZIZKADB_API_KEY)")
    ap.add_argument("--anchor", help="anchor_id to check (default: the newest)")
    ap.add_argument("--ca", help="the TSA's CA certificate (PEM), for openssl ts -verify")
    ap.add_argument("--tsa-cert", help="the TSA's own certificate, if the token does not include it")
    a = ap.parse_args()
    if not a.key:
        ap.error("pass --key or set ZIZKADB_API_KEY")

    listing = json.loads(_get(a.url, a.key, "/compliance/anchors", {"agent": a.agent}))
    anchors = listing["anchors"]
    if not anchors:
        print(f"No anchors yet for {a.agent} (anchoring is {listing['anchoring']}).")
        return 1
    anchor = next((x for x in anchors if x["anchor_id"] == a.anchor), None) if a.anchor else anchors[0]
    if anchor is None:
        print(f"Anchor {a.anchor} not found for {a.agent}.")
        return 1
    seq, link = anchor["sequence_no"], anchor["chain_hash"]
    print(f"Anchor {anchor['anchor_id']}: event #{seq} of {a.agent}, stamped {anchor['gen_time']} by {anchor['tsa_url']}")
    ok = True

    # 1. Merkle proof
    root = root_from_proof(leaf_hash(listing["tenant_id"], a.agent, seq, link), anchor["proof"])
    if root.hex() == anchor["root"]:
        print("  [ok]   the stamped link leads to the signed root")
    else:
        print("  [FAIL] the Merkle proof does not lead to the signed root")
        ok = False

    # 2. TSA signature
    token = _get(a.url, a.key, f"/compliance/anchors/{anchor['anchor_id']}/token", {"agent": a.agent})
    if a.ca:
        with tempfile.NamedTemporaryFile(suffix=".tsr", delete=False) as f:
            f.write(token)
        cmd = ["openssl", "ts", "-verify", "-digest", root.hex(), "-in", f.name, "-CAfile", a.ca]
        if a.tsa_cert:
            cmd += ["-untrusted", a.tsa_cert]
        r = subprocess.run(cmd, capture_output=True, text=True)
        os.unlink(f.name)
        if r.returncode == 0 and "Verification: OK" in r.stdout:
            print("  [ok]   the TSA's signature is valid for that root")
        else:
            print("  [FAIL] openssl ts -verify: " + (r.stdout + r.stderr).strip().splitlines()[-1])
            ok = False
    else:
        print("  [skip] TSA signature: pass --ca <TSA CA certificate> to check it")

    # 3. Today's chain runs through the stamped link
    full = json.loads(_get(a.url, a.key, "/events/chain", {"agent": a.agent}))
    head = full.get("chain_head") or {}
    changed = "  [FAIL] the agent changed during the check: run it again"
    if full.get("intact") is None:
        print(changed)
        ok = False
    elif not full["intact"]:
        print(f"  [FAIL] the chain is broken: {full.get('problems', [])[:3]}")
        ok = False
    elif head.get("sequence_no") == seq:
        if head.get("chain_hash") == link:
            print("  [ok]   the chain is intact and its head is the stamped link")
        else:
            print("  [FAIL] the chain head at the stamped event differs from the stamped link")
            ok = False
    else:
        since = json.loads(_get(a.url, a.key, "/events/chain",
                                {"agent": a.agent, "after_seq": seq, "anchor": link}))
        if since.get("intact") is None:
            print(changed)
            ok = False
        elif since["intact"]:
            print(f"  [ok]   the chain is intact and runs through the stamped link (head #{head.get('sequence_no')})")
        else:
            print("  [FAIL] the events after the stamped link do not follow from it")
            ok = False

    print("Verified: every event up to #%s existed unchanged at %s." % (seq, anchor["gen_time"]) if ok
          else "Not verified.")
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
