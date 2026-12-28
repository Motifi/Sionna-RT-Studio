"""Dispatch intercepted Studio browser requests without starting a server socket."""
import asyncio
from urllib.parse import unquote, urlsplit


async def invoke(app, method, url, body, headers):
    parts = []
    parsed = urlsplit(url)
    sent = False

    async def send(part):
        parts.append(part)

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        await asyncio.Event().wait()

    await app({"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method,
               "scheme": "http", "path": unquote(parsed.path), "raw_path": parsed.path.encode(),
               "query_string": parsed.query.encode(), "server": (parsed.hostname, 80),
               "client": ("127.0.0.1", 1), "root_path": "",
               "headers": [(k.encode(), v.encode()) for k, v in headers.items()]}, receive, send)
    return parts[0]["status"], b"".join(p.get("body", b"") for p in parts[1:])
