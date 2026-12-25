# Verify a record offline

`GET /v1/events/chain` asks the server whether an agent's chain is intact. An auditor should not have to take the server's word for it. The evidence bundle and the standalone verifier let them check everything themselves, on their own machine, without contacting ZizkaDB.

## 1. Export the bundle

```bash
curl -s -H "Authorization: Bearer $ZIZKADB_API_KEY" \
  "http://localhost:8000/v1/compliance/evidence?agent=support-bot" -o support-bot-evidence.ndjson
```

A read-only key is enough. The bundle holds, from one snapshot:

- every event, with its checksum and link;
- the tombstones of erased events and the erasure receipts that seal them;
- head breaks the server recorded;
- every trusted timestamp over the chain, with its Merkle proof and the Time-Stamping Authority's signed token.

The last line holds the counts, so a cut-off file is refused.

Each export is recorded in the agent's own chain as a `data_exported` event: who exported, when and with what options. The bundle includes the record of its own export.

**Without personal data:** add `&include_content=false`. Event data and metadata are left out, so the file can go to an auditor who must not see them. The verifier then takes each checksum as stored. It still checks the order and completeness of the record, every erasure receipt and every timestamp.

## 2. Check it

[`verifier/zizkadb_verify.py`](../../verifier/zizkadb_verify.py) is one file. It uses only the Python standard library (3.8 or newer) and the `openssl` command line tool. Read it before you run it: it is meant to be audited.

```bash
python3 zizkadb_verify.py support-bot-evidence.ndjson --ca tsa-ca.pem --tsa-cert tsa.crt
```

It recomputes:

1. every event's checksum;
2. every link of the hash chain, through tombstones and receipts;
3. every erasure receipt's count and digest, from the tombstones it seals;
4. every trusted timestamp. The stamped link must be in the chain and its Merkle proof must lead to the signed root. With `--ca`, the TSA's signature must also be valid. The signing time is read from the signed token, not from the bundle.

Exit code `0` means verified, `2` means problems were found and `1` means the file could not be used. Add `--json` for the full result.

## 3. Compare with what you kept

A history rebuilt end to end by someone with database access is consistent with itself. So is a database restored from an older backup. Two things catch it:

- **Trusted timestamps.** With `TSA_URL` set, the server stamps each chain head every hour ([trusted-timestamps.md](trusted-timestamps.md)). A rebuilt history no longer contains the stamped link. The links after the newest timestamp are not covered yet, and the report says how many there are.
- **Heads you recorded yourself.** Keep each bundle you receive and pass it next time:

  ```bash
  python3 zizkadb_verify.py this-month.ndjson --ca tsa-ca.pem --previous last-month.ndjson
  ```

  The comparison is event by event:
  - Every link of the earlier bundle must still be there and unchanged. If the chain now ends before its newest link, the history was rolled back, for example by restoring a backup.
  - An event the earlier bundle had may since have been erased, but only by an erasure with a receipt. That is lawful and is listed as a note. An event turned into a tombstone without a receipt was hidden, not erased, and is reported.
  - An event that was erased in the earlier bundle and is present again is reported too.

  You can also pass a head you noted yourself with `--known-head SEQUENCE_NO:CHAIN_HASH`.

  Timestamp tokens are stored in the same database as the events, so a restore takes the newer tokens with it. The previous bundle is what catches that.

## What a pass proves

- Nothing in the chain was edited, removed, inserted or reordered relative to the rest of it.
- Every erased event is accounted for by a tombstone and a receipt, and no receipt was changed.
- Everything up to the newest valid timestamp existed, unchanged, when the TSA signed it.
- The chain still runs through every head you kept.

What it does not prove:

- That the agent logged everything it did. The record shows what was sent to it.
- That no event was added after the newest timestamp with valid links. That becomes detectable at the next timestamp.

## Every export is recorded

Exported files leave ZizkaDB's control, so each export is recorded as a `data_exported` event in the chain of the agent whose data left. Like other control records it is chained, so it can't be removed unnoticed. It holds no exported content. The record covers the evidence bundle, the event export (`GET /v1/events/export`) and the export of one person's records. The person is named only by the SHA-256 of their `subject_id`, so the record doesn't keep their identifier after their events are erased. An auditor can list them with `GET /v1/events?agent=<agent>&event_type=data_exported`, or find them in the bundle.

## Erased data and the bundle

An erasure removes the event's content from the database. The bundle carries only its tombstone, which holds no content. Bundles exported before an erasure still contain the content. Treat them like any other copy of personal data, or export with `include_content=false`.
