"""Refuse URLs that contain a NUL character with a 400.

Postgres text cannot hold NUL, so a ``%00`` in an id or filter would otherwise
fail inside the query: a 500, or a dropped connection on a streamed export.
NULs in JSON bodies are handled where the body is stored.
"""

from __future__ import annotations

from starlette.responses import JSONResponse


class UrlCheckMiddleware:
    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and (
            "\x00" in scope["path"] or b"%00" in scope.get("query_string", b"")
        ):
            response = JSONResponse({"detail": "The URL contains a NUL character."}, status_code=400)
            return await response(scope, receive, send)
        await self.app(scope, receive, send)
