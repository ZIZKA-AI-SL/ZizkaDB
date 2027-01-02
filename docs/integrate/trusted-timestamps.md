# Trusted timestamps (RFC 3161)

The hash chain shows that nothing in an agent's history was edited, removed or reordered, as long as its newest link is still the one recorded. Someone with write access to the database could cut the newest events and move the head back. A trusted timestamp closes that gap: an independent Time-Stamping Authority (TSA) signs "this link existed at this time", and nobody can get a signature for an earlier time afterwards.

ZizkaDB does this for you every hour when `TSA_URL` is set.

## Turn it on

In `infra/.env`:

```bash
# Production: a qualified eIDAS TSA from a QTSP on the EU Trusted List
TSA_URL=https://<your-qualified-eidas-qtsp-endpoint>/tsr
# FreeTSA is for trying it out only and is NOT eIDAS qualified:
# TSA_URL=https://freetsa.org/tsr
ANCHOR_INTERVAL_SECONDS=3600         # optional, default one hour, minimum 60
```

Restart the API. The log shows `Anchored N chain heads at ...` after each pass, or `Chain anchoring is off (TSA_URL not set)`.

**Choosing a TSA.** [FreeTSA](https://freetsa.org) needs no account and is fine for trying it. For records you will show an auditor, use a TSA you would rely on in front of one. In the EU, a **qualified** TSA from the [EU Trusted List](https://eidas.ec.europa.eu/efda/trust-services/browse/eidas/tls) gives the timestamp a legal presumption of accurate date and time and data integrity (eIDAS, Article 41).

## What is sent

Only a 32-byte SHA-256 digest. Each pass collects every agent's newest link that is not stamped yet, puts them in a Merkle tree and sends the root:

```
leaf = SHA-256(0x00 || "zizkadb-anchor-v1\n<tenant_id>\n<agent>\n<sequence_no>\n<chain_hash>")
node = SHA-256(0x01 || left || right)        (domain separation as in RFC 6962)
```

No event content, agent name or account identifier leaves your server. Agents with no new events since the last pass are not stamped again.

## Check a timestamp

To check the whole record offline, timestamps included, without contacting the server, use the evidence bundle: [offline-verification.md](offline-verification.md). The script below checks one timestamp against a running server.

```bash
curl -s -o cacert.pem https://freetsa.org/files/cacert.pem
curl -s -o tsa.crt    https://freetsa.org/files/tsa.crt

ZIZKADB_API_KEY=zizkadb_live_... python3 scripts/verify_anchor.py \
  --url http://localhost:8000 --agent support-bot --ca cacert.pem --tsa-cert tsa.crt
```

```
Anchor 6f0c...: event #1284 of support-bot, stamped 2026-12-06T10:00:02+00:00 by https://freetsa.org/tsr
  [ok]   the stamped link leads to the signed root
  [ok]   the TSA's signature is valid for that root
  [ok]   the chain is intact and runs through the stamped link (head #1391)
Verified: every event up to #1284 existed unchanged at 2026-12-06T10:00:02+00:00.
```

The script uses the Python standard library and the `openssl` CLI. It checks:

1. **The Merkle proof:** the agent's stamped link leads to the root the TSA signed.
2. **The TSA's signature** over that root (`openssl ts -verify`). This needs no trust in ZizkaDB.
3. **Today's chain:** it is intact, and the events after the stamped link follow from it (`GET /v1/events/chain` with `after_seq` and `anchor`).

Pass `--anchor <anchor_id>` to check an older anchor.

## API

| Request | Returns |
|---|---|
| `GET /v1/compliance/anchors?agent=` | `anchoring` (`on`/`off`), `tenant_id`, and the agent's anchors, newest first: `anchor_id`, `sequence_no`, `chain_hash`, `root`, `proof`, `gen_time`, `tsa_url`, `serial` |
| `GET /v1/compliance/anchors/{anchor_id}/token?agent=` | The TSA's `TimeStampResp` (DER, `application/timestamp-reply`), for `openssl ts -verify -digest <root>` |
| `GET /v1/compliance/evidence?agent=` | The evidence bundle (NDJSON) for checking the whole record offline: [offline-verification.md](offline-verification.md) |

## What it proves, and what it doesn't

- **Proves:** every event up to a stamped link existed, unchanged, at the TSA's time, and none was removed since (erasures leave tombstones that keep the chain valid).
- **Doesn't prove:** anything about events written after the newest stamp. The gap is at most one interval.
- **Keep a copy elsewhere.** The tokens are stored in your database; someone who controls it could delete them. For the strongest evidence, also send the tokens (or `scripts/verify_anchor.py` output) to a party who does not control the database, as described in [anchor-chain-head.md](anchor-chain-head.md).

ZizkaDB Cloud and Enterprise also put the stamps, their proofs and an offline verifier into an evidence pack for auditors.
