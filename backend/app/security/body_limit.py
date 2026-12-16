"""A cap on every request body, in every environment (audit of 15 Dec).

In production Caddy refuses bodies over 30 MB; the API itself had no cap, so on a developer stack (or
any deployment without the proxy) one request could make the server read a body of any size. This
ASGI middleware refuses a larger body with 413 before the route reads it: from its Content-Length
when it has one, and by counting as it arrives when it does not (chunked).

Limits: an upload (POST /api/v1/projects/{id}/files) may carry up to twice MAX_UPLOAD_MB plus 1 MB of
multipart framing, so the upload route's own, clearer messages about MAX_UPLOAD_MB still answer every
upload near the limit; every other request is capped at MAX_JSON_BODY (a fix, the largest JSON body,
is at most 200,000 characters).
"""

from __future__ import annotations

import json
import re
from typing import Any

MB = 1_048_576
#: Every request but an upload. Room for a 200,000-character fix written entirely in \\uXXXX escapes.
MAX_JSON_BODY = 4 * MB
_UPLOAD = re.compile(r"^/api/v1/projects/[^/]+/files/?$")


def limit_for(method: str, path: str) -> int:
    from app.config import settings

    if method == "POST" and _UPLOAD.match(path):
        return 2 * settings.MAX_UPLOAD_MB * MB + MB
    return MAX_JSON_BODY


class _TooLarge(Exception):
    pass


class BodyLimit:
    """Refuse a request body over limit_for(method, path) with 413, before or while it is read."""

    def __init__(self, app: Any):
        self.app = app

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = limit_for(scope.get("method", "GET"), scope.get("path", ""))
        length = dict(scope.get("headers") or []).get(b"content-length")
        if length is not None:
            try:
                declared = int(length)
            except ValueError:
                declared = -1
            if declared > limit:
                await _refuse(send, limit)
                return
        received = 0
        too_large = started = False

        async def counted_receive() -> dict:
            nonlocal received, too_large
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    too_large = True
                    raise _TooLarge             # stops the read; the route may turn it into its own error
            return message

        async def tracked_send(message: dict) -> None:
            nonlocal started
            if too_large:                       # whatever the route answers to a refused body, it is a 413
                if message["type"] == "http.response.start" and not started:
                    started = True
                    await _refuse(send, limit)
                return
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, counted_receive, tracked_send)
        except _TooLarge:
            if not started:
                await _refuse(send, limit)


async def _refuse(send: Any, limit: int) -> None:
    body = json.dumps({"detail": f"The request is larger than {limit // MB} MB. Nothing was saved."}).encode()
    await send({"type": "http.response.start", "status": 413,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})
