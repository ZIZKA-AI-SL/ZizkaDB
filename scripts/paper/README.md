# Tamper-evidence experiments

Scripts and raw results for the paper *Tamper-Evident Causal Records for LLM Agents: Reconciling Audit Logging with the Right to Erasure* (December 2026). They run against the released all-in-one image, through the public API.

| File | What it does |
|---|---|
| `seed.py` | Logs N chained events for one agent through the Python SDK |
| `attacks.py` | Applies 12 classes of change directly in Postgres (as a database writer would), verifies through `GET /v1/events/chain`, restores, repeats; then runs lawful erasures as a control |
| `perf.py` | Write latency, concurrent writers on one chain, verification time against chain length, incremental verification from an anchor, erasure of one person |
| `results-attacks.jsonl`, `results-perf.jsonl` | The results reported in the paper (ZizkaDB 1.0.0, Apple M4, Docker with 10 CPUs and 8 GB) |

## Reproduce

```bash
pip install zizkadb-sdk==1.0.0

# Tamper detection: 1,003-event chain, 200 trials per attack, seed 42
docker run -d --name zbench -e ENV=development -p 127.0.0.1:8200:8000 -v zbench_data:/data ghcr.io/zizka-ai-sl/zizkadb:1.0.0
python seed.py 1000 http://127.0.0.1:8200
docker cp attacks.py zbench:/tmp/attacks.py
docker exec -u postgres zbench /opt/venv/bin/python /tmp/attacks.py 200 42

# Performance: on a fresh container
docker rm -f zbench && docker volume rm zbench_data
docker run -d --name zbench -e ENV=development -p 127.0.0.1:8200:8000 -v zbench_data:/data ghcr.io/zizka-ai-sl/zizkadb:1.0.0
python perf.py http://127.0.0.1:8200
```

`attacks.py` changes rows directly in the database. Run it only against a throwaway container.
