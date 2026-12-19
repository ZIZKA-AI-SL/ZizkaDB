"""Performance of ZizkaDB 1.0 through the public API: write latency, concurrent
writers on one chain, verification time against chain length, and erasure.

Usage: python perf.py <host>   (an empty all-in-one container, ENV=development)
Prints one JSON line per measurement.
"""
import asyncio
import json
import statistics
import sys
import time

from zizkadb import ZizkaDB

HOST = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8200"
AG = "support-bot"


def pct(xs, p):
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(len(xs) * p))], 2)


def out(**kw):
    print(json.dumps(kw), flush=True)


async def single_writes(db, n=2000):
    lat = []
    for i in range(n):
        t0 = time.perf_counter()
        await db.log(agent=AG, event="tool_call", data={"i": i}, metadata={"subject_id": f"p-{i % 100}"})
        lat.append((time.perf_counter() - t0) * 1000)
    out(test="sequential single writes", n=n, p50_ms=pct(lat, .5), p95_ms=pct(lat, .95), p99_ms=pct(lat, .99))


async def concurrent_writes(db, writers=20, per_writer=100):
    async def w(k):
        for i in range(per_writer):
            await db.log(agent=AG, event="tool_call", data={"w": k, "i": i})
    t0 = time.perf_counter()
    await asyncio.gather(*(w(k) for k in range(writers)))
    dt = time.perf_counter() - t0
    out(test="concurrent writers on one agent chain", writers=writers, events=writers * per_writer, seconds=round(dt, 2),
        events_per_s=round(writers * per_writer / dt, 1))


async def fill(db, target):
    have = (await db.verify_chain(AG))["summary"]["events"]
    while have < target:
        n = min(500, target - have)
        batch = [{"agent": AG, "event": "tool_result", "data": {"k": have + i}, "metadata": {"subject_id": f"p-{(have + i) % 100}"}}
                 for i in range(n)]
        r = await db.log_batch(batch)
        assert r["failed"] == 0
        have += r["written"]
    return have


async def verify_scaling(db, sizes=(1_000, 10_000, 50_000, 100_000)):
    for size in sizes:
        t0 = time.perf_counter()
        have = await fill(db, size)
        fill_s = time.perf_counter() - t0
        runs = []
        for _ in range(5):
            t0 = time.perf_counter()
            r = await db.verify_chain(AG)
            runs.append(time.perf_counter() - t0)
            assert r["intact"]
        out(test="full chain verification", events=have, median_s=round(statistics.median(runs), 3),
            events_per_s=round(have / statistics.median(runs)), batch_fill_events_per_s=round((size - min(size, have)) / fill_s) if fill_s else None)
        head = r["chain_head"]
    # Incremental check from a stored anchor after 1,000 more events.
    await fill(db, have + 1000)
    runs = []
    for _ in range(5):
        t0 = time.perf_counter()
        r = await db.verify_chain(AG, after_seq=head["sequence_no"], anchor=head["chain_hash"])
        runs.append(time.perf_counter() - t0)
        assert r["intact"]
    out(test="incremental verification from an anchor", total_events=have + 1000, new_events=1000, median_s=round(statistics.median(runs), 3))


async def erasure(db):
    total = (await db.verify_chain(AG))["summary"]["events"]
    t0 = time.perf_counter()
    r = await db.erase_subject("p-7")
    dt = time.perf_counter() - t0
    t1 = time.perf_counter()
    v = await db.verify_chain(AG)
    out(test="erase one person (GDPR Art. 17)", chain_events=total, erased=r["deleted_events"], erase_s=round(dt, 3),
        verify_after_s=round(time.perf_counter() - t1, 3), intact_after=v["intact"],
        tombstones=v["summary"]["tombstones"], receipts=v["summary"]["receipts"])


async def main():
    async with ZizkaDB(api_key="zizkadb_dev_local", host=HOST, timeout=300) as db:
        await single_writes(db)
        await concurrent_writes(db)
        await verify_scaling(db)
        await erasure(db)


asyncio.run(main())
