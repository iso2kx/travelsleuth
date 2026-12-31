"""Tiny client for keyless public MCP servers over Streamable HTTP (Wego, Kiwi).

Stdlib only. One McpClient per server; it does initialize once, keeps the
Mcp-Session-Id if the server issues one, and paces calls (min_gap seconds).
Skiplagged has its own client in skiplagged.py (stateless server, older code).
"""
import http.client
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import clean, throttle  # noqa: E402
from provider_api import ProviderError  # noqa: E402

PROTO = "2025-03-26"
UA = "travelsleuth/2.1.0"


class McpError(ProviderError):
    """The server refused the call (HTTP error, JSON-RPC error or isError).

    A ProviderError, so callers can treat an MCP source like any other provider fault."""

    def __init__(self, message, *, source="mcp", retryable=True, lost=False):
        super().__init__(source, message, retryable=retryable)
        self.lost = lost  # no answer came back (network or HTTP 5xx), so the call was not refused


def read_again(client, tool, args):
    """One read of a search that already runs on the server. A lost answer is asked for once more, because it
    would throw the whole search away; a refusal (HTTP 429, for example) is not."""
    try:
        return client.call(tool, args)
    except McpError as e:
        if not e.lost:
            raise
        time.sleep(3)
        return client.call(tool, args)


def parse_rpc(body, who):
    """JSON-RPC reply from a Streamable-HTTP body: plain JSON, or SSE "data:" lines, where progress
    notifications can come before the message that holds the result. Raises McpError on non-JSON (an
    HTML error page, for example); an empty body gives {}."""
    chunks = [l[5:] for l in body.splitlines() if l.startswith("data:")] or ([body] if body.strip() else [])
    msgs = []
    for c in chunks:
        try:
            m = json.loads(c)
        except ValueError:
            continue
        if isinstance(m, dict):
            msgs.append(m)
    if chunks and not msgs:
        raise McpError(f"{who} did not answer with JSON: {body.strip()[:80]!r}")
    return next((m for m in msgs if "result" in m or "error" in m), msgs[0] if msgs else {})


class McpClient:
    def __init__(self, url, *, min_gap=1.0, timeout=90):
        self.url, self.min_gap, self.timeout = url, min_gap, timeout
        self.sid, self._id, self._ready = None, 0, False
        # Pacing comes from the shared pacer (one bucket per host), not a per-client lock.
        self._pace = urllib.parse.urlparse(url).netloc.lower() or "default"
        self._id_lock = threading.Lock()   # request ids are unique even with parallel callers
        self._init_lock = threading.Lock() # initialize once, not once per thread

    def _post(self, payload, timeout=None):
        throttle(min_gap=self.min_gap, name=self._pace)
        h = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json",
             "MCP-Protocol-Version": PROTO, "User-Agent": UA}
        if self.sid:
            h["Mcp-Session-Id"] = self.sid
        req = urllib.request.Request(self.url, data=json.dumps(payload).encode(), headers=h, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as r:
                body = r.read().decode("utf-8", "replace")
                self.sid = r.headers.get("Mcp-Session-Id") or self.sid
        except urllib.error.HTTPError as e:
            if e.code == 429:
                raise McpError(f"{self.url} HTTP 429 rate limit (wait; do not loop)")
            raise McpError(f"{self.url} HTTP {e.code}", lost=e.code >= 500)
        except (OSError, http.client.HTTPException) as e:  # offline, DNS, timeout, connection reset
            raise McpError(f"{self.url} unreachable ({getattr(e, 'reason', None) or e or type(e).__name__})",
                           lost=True) from None
        return parse_rpc(body, self.url)

    def _init(self):
        if self._ready:
            return
        with self._init_lock:
            if self._ready:
                return
            self._post({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {
                "protocolVersion": PROTO, "capabilities": {},
                "clientInfo": {"name": "travelsleuth", "version": "2.1.0"}}})
            if self.sid:
                try:
                    self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
                except (McpError, ValueError):
                    pass
            self._ready = True

    def call(self, tool, args, timeout=None):
        """Return the tool's structured result (dict). Raises McpError."""
        self._init()
        with self._id_lock:
            self._id += 1
            rid = self._id
        msg = self._post({"jsonrpc": "2.0", "id": rid, "method": "tools/call",
                          "params": {"name": tool, "arguments": args}}, timeout)
        if "error" in msg:
            raise McpError(f"{tool}: {str(msg['error'])[:300]}")
        res = msg.get("result") or {}
        if res.get("isError"):
            raise McpError(f"{tool}: {str(res.get('content'))[:300]}")
        sc = res.get("structuredContent")
        if sc is not None:
            return clean(sc)
        for c in res.get("content") or []:
            try:
                return clean(json.loads(c.get("text", "")))
            except ValueError:
                continue
        raise McpError(f"{tool}: no structured result (shape changed?)")


def flight_key(code):
    """'TR 0608' / 'tr608' -> 'TR608' so the same flight matches across sources."""
    import re
    m = re.match(r"\s*([A-Z0-9]{2})\s*0*(\d+)", str(code).upper())
    return f"{m.group(1)}{m.group(2)}" if m else str(code).upper().strip()
