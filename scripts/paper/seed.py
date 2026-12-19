"""Seed one agent with N chained events (sessions of 10, parent links, subject ids)."""
import asyncio, sys, time
from zizkadb import ZizkaDB

async def main(n: int, host: str):
    db = ZizkaDB(api_key="zizkadb_dev_local", host=host)
    t0 = time.perf_counter(); done = 0
    while done < n:
        batch = []
        for i in range(min(500, n - done)):
            k = done + i
            batch.append({"agent": "support-bot", "event": ["user_message", "tool_call", "tool_result", "llm_response", "decision"][k % 5],
                          "data": {"step": k, "text": f"step {k}"}, "session_id": f"s{k // 10}",
                          "metadata": {"subject_id": f"cust-{k % 100}"},
                          **({"parent_index": i - 1} if i and k % 10 else {})})
        r = await db.log_batch(batch); assert r["failed"] == 0, r; done += r["written"]
    print(f"seeded {done} events in {time.perf_counter()-t0:.1f}s")

asyncio.run(main(int(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else "http://127.0.0.1:8200"))
