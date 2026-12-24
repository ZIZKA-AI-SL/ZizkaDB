# zizkadb_verify

Checks a ZizkaDB evidence bundle offline: checksums, hash chain, erasure receipts, trusted timestamps, and heads you recorded earlier. It never contacts ZizkaDB, so you don't have to trust whoever runs it.

One file, Python 3.8 or newer, standard library only, plus `openssl` to check timestamp signatures.

```bash
python3 zizkadb_verify.py bundle.ndjson --ca tsa-ca.pem --tsa-cert tsa.crt --previous last-bundle.ndjson
```

How to get a bundle and what a pass proves: [docs/integrate/offline-verification.md](../docs/integrate/offline-verification.md).
