"""MCP tools over UTF-8, LF-delimited JSON-RPC. Never write diagnostics to the wire."""
from __future__ import annotations

import json
import sys
import traceback
from collections.abc import Callable
from typing import BinaryIO

from .catalog import TOOLS, list_tools
from .contract import API_VERSION, AgentError

MAX_LINE = 512 * 1024
MAX_REPLY = 512 * 1024
MAX_ID = 4096  # encoded JSON bytes, including quotes
MODERN = "2026-07-28"
LEGACY = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
NS = "io.modelcontextprotocol/"
INFO = {"name": "sionnartstudio", "version": API_VERSION + ".0"}
CAPS = {"tools": {"listChanged": False}}
# Only static discovery data is cacheable. Tool calls can contain private models.
CATALOG_CACHE = {"ttlMs": 60_000, "cacheScope": "public"}
INSTRUCTIONS = (
    "Call studio_capabilities first. Work only in this isolated local workspace. "
    "Read the complete model before edits. Validate the latest revision, then start CSI with its validationId "
    "and a stable requestKey. Poll the job until succeeded before reading the exact runId. "
    "A v5 export contains inputs only. Review the matching archived run in the same workspace."
)
ToolCall = Callable[[str, dict], dict]


def _reject(_):
    raise ValueError("invalid JSON")


def _unique(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            _reject(k)
        result[k] = v
    return result


def _json(value) -> str:
    # ASCII escapes also keep U+2028/U+2029 and any invalid surrogate out of frame boundaries.
    return json.dumps(value, allow_nan=False, ensure_ascii=True, separators=(",", ":"))


def _error(ident, code: int, message: str, data=None) -> dict:
    error = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": ident, "error": error}


def _tool(value: dict, failed: bool) -> dict:
    return {"content": [{"type": "text", "text": _json(value)}], "structuredContent": value, "isError": failed}


def _client_info(value) -> bool:
    return isinstance(value, dict) and all(
        isinstance(value.get(field), str) and value[field].strip() for field in ("name", "version")
    )


class Endpoint:
    def __init__(self, call: ToolCall):
        self.call = call
        self.initialized = False
        self.ready = False

    def process(self, line: bytes) -> dict | None:
        try:
            msg = json.loads(line.decode("utf-8"), parse_constant=_reject, object_pairs_hook=_unique)
            # Reject unpaired surrogates and floats that overflowed while decoding.
            json.dumps(msg, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (ValueError, UnicodeError, RecursionError):
            return _error(None, -32700, "Parse error")
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            return _error(None, -32600, "Invalid request")
        method, params = msg["method"], msg.get("params", {})
        if "id" not in msg:
            if self.initialized and method == "notifications/initialized" and isinstance(params, dict):
                self.ready = True
            # In particular, do not execute tool calls disguised as notifications.
            return None
        ident = msg["id"]
        if type(ident) not in (str, int):
            return _error(None, -32600, "Expected a string or integer request ID")
        # Reject before any side effect. Never shorten or silently change a request ID.
        if len(_json(ident)) > MAX_ID:
            return _error(None, -32600, "Request ID exceeds 4096 encoded bytes")
        if not isinstance(params, dict) or not isinstance(params.get("_meta", {}), dict):
            return _error(ident, -32602, "Expected an object for params and _meta")
        meta = params.get("_meta", {})
        modern = NS + "protocolVersion" in meta
        if not modern and any(NS + field in meta for field in ("clientInfo", "clientCapabilities")):
            return _error(ident, -32602, "Incomplete per-request protocol metadata")
        if modern:
            if meta[NS + "protocolVersion"] != MODERN:
                return _error(ident, -32022, "Unsupported protocol version",
                              {"supported": [MODERN, *LEGACY], "requested": str(meta[NS + "protocolVersion"])[:80]})
            info = meta.get(NS + "clientInfo")
            if not (_client_info(info) and isinstance(meta.get(NS + "clientCapabilities"), dict)):
                return _error(ident, -32602, "Per-request clientInfo and clientCapabilities required")

        def ok(result):
            if modern:
                result = {"resultType": "complete", **result}
            return {"jsonrpc": "2.0", "id": ident, "result": result}

        if method == "ping":
            return ok({})
        if method == "server/discover" and modern:
            return ok({"supportedVersions": [MODERN, *LEGACY], "capabilities": CAPS, **CATALOG_CACHE,
                       "instructions": INSTRUCTIONS, "_meta": {NS + "serverInfo": INFO}})
        if method == "initialize" and not modern:
            version = params.get("protocolVersion")
            if self.initialized:
                return _error(ident, -32600, "Already initialized")
            if (not isinstance(version, str) or not version.strip() or not isinstance(params.get("capabilities"), dict)
                    or not _client_info(params.get("clientInfo"))):
                return _error(ident, -32602, "protocolVersion, clientInfo and capabilities required")
            self.initialized = True
            return ok({"protocolVersion": version if version in LEGACY else LEGACY[0],
                       "capabilities": CAPS, "serverInfo": INFO,
                       "instructions": INSTRUCTIONS})
        if method not in ("tools/list", "tools/call"):
            return _error(ident, -32601, "Method not found")
        if not modern and not self.ready:
            return _error(ident, -32002, "Initialize and send notifications/initialized before using tools")
        if method == "tools/list":
            if params.get("cursor") is not None:
                return _error(ident, -32602, "No additional tool pages")
            return ok({"tools": list_tools(), **(CATALOG_CACHE if modern else {})})
        name, args = params.get("name"), params.get("arguments", {})
        if not isinstance(name, str) or name not in TOOLS or not isinstance(args, dict):
            return _error(ident, -32602, "Expected a known tool name and an arguments object")
        try:
            return ok(_tool(self.call(name, args), False))
        except AgentError as exc:
            return ok(_tool({"error": exc.as_dict()}, True))
        except Exception:
            traceback.print_exc(file=sys.stderr)
            return _error(ident, -32603, "Studio internal error. Check server stderr and query before retrying.")


def serve(call: ToolCall, reader: BinaryIO, writer: BinaryIO):
    endpoint = Endpoint(call)
    while line := reader.readline(MAX_LINE + 1):
        if len(line) > MAX_LINE:
            while line and not line.endswith(b"\n"):
                line = reader.readline(MAX_LINE + 1)
            reply = _error(None, -32600, "Request frame exceeds 512 KiB")
        else:
            reply = endpoint.process(line)
        if reply is not None:
            frame = (_json(reply) + "\n").encode("ascii")
            if len(frame) > MAX_REPLY:
                fallback = _error(reply["id"], -32603,
                                  "Response exceeds 512 KiB. Reduce page size or query the original request key.")
                frame = (_json(fallback) + "\n").encode("ascii")
            writer.write(frame)
            writer.flush()
