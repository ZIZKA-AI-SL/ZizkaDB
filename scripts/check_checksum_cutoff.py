#!/usr/bin/env python3
"""List events written before the checksum-v2 cutoff was recorded but numbered above it.

A read-only diagnostic for #307. The cutoff says which rows may still carry the
payload-only v1 checksum. A previous-image write that had taken its sequence
number before ``init_db()`` recorded the cutoff and committed after it sits
above the cutoff with a v1 checksum, so ``GET /v1/events/verify`` reports it as
``mismatch`` for the life of the database. Those rows are the only ones this
prints; a row above the cutoff with a v2 checksum is listed as ``valid``.

    python scripts/check_checksum_cutoff.py [--database-url postgresql://...]

One query, no writes. Exit code 0: nothing the cutoff should have covered;
2: rows it should have covered (see #307); 1: unusable input.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core"))

import asyncpg  # noqa: E402

from services.checksum import (  # noqa: E402
    fetch_legacy_cutoff,
    find_legacy_above_cutoff,
)


async def report(dsn: str) -> int:
    conn = await asyncpg.connect(dsn)
    try:
        cutoff = await fetch_legacy_cutoff(conn)
        rows = await find_legacy_above_cutoff(conn)
    finally:
        await conn.close()

    affected = [row for row in rows if row["status"] == "legacy_above_cutoff"]
    print(f"legacy_until_seq = {cutoff}")
    print(f"rows above the cutoff written before it was recorded: {len(rows)}")
    for row in rows:
        print(
            f"  {row['status']:<20} agent={row['agent_id']} "
            f"sequence_no={row['sequence_no']} event_id={row['event_id']}"
        )
    if affected:
        print(
            f"\n{len(affected)} row(s) carry the payload-only v1 checksum above the "
            "cutoff, so /v1/events/verify reports them as mismatch. They are the "
            "#307 upgrade artifact; raising the cutoff is an operator decision, "
            "not something this script does."
        )
        return 2
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--database-url",
        default=os.environ.get("DATABASE_URL"),
        help="Postgres DSN to read (default: $DATABASE_URL)",
    )
    args = parser.parse_args(argv)
    if not args.database_url:
        parser.error("--database-url or DATABASE_URL is required")
    return asyncio.run(report(args.database_url))


if __name__ == "__main__":
    sys.exit(main())
