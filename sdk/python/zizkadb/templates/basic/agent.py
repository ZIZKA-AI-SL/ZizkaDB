"""Minimal ZizkaDB agent — log → link → why() with automatic lineage."""

import asyncio
import os

from dotenv import load_dotenv
from zizkadb import ZizkaDB

load_dotenv()  # .env next to this file

AGENT = os.getenv("ZIZKADB_AGENT", "my-agent")
API_KEY = os.getenv("ZIZKADB_API_KEY")
HOST = os.getenv("ZIZKADB_HOST")


async def main() -> None:
    # An explicit ZIZKADB_HOST wins (self-hosted with an API key); a key alone
    # means ZizkaDB Cloud; neither means the local dev stack.
    host = HOST or (None if API_KEY else "http://localhost:8000")
    async with ZizkaDB(api_key=API_KEY, host=host) as db:
        async with db.track(agent=AGENT):
            await db.log(
                agent=AGENT,
                event="user_message",
                data={"text": "Hello from my first agent"},
            )
            tool = await db.log(
                agent=AGENT,
                event="tool_call",
                data={"tool": "echo", "args": {"message": "hello"}},
            )
        (await db.why(tool.event_id)).print()


if __name__ == "__main__":
    asyncio.run(main())
