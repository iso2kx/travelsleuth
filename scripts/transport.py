"""Central HTTP policy: pacing, cache, bounded retries and the pluggable fetch backend.

Backends (chosen per call with `HttpPolicy.backend`):
  - "urllib"    — default, no TLS fingerprint. Used by every plain JSON/HTML source.
  - "curl_cffi" — Chrome TLS/HTTP2 impersonation. Needed by the Trip.com API, which rejects a
                  Python TLS fingerprint. (Google's results page has its own session in
                  gf_page.py: it must keep cookies and stop for 10 minutes after a refusal.)
  - "primp"     — Chrome impersonation with a thread-local persistent client (connection
                  reuse). Needed by Google Hotels.
The impersonating libraries are imported lazily, so a plain source never pays for them.
"""
from __future__ import annotations

import json
import threading
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

from _common import backoff, cache_get, cache_set, pace_fault, pace_ok, throttle
from provider_api import ProviderError

UA = "travelsleuth/2.1 (https://github.com/iso2kx/travelsleuth)"


def pace_key(url: str) -> str:
    """Pacing bucket for a URL: Google shares the default bucket (so the fli loop and the
    page/hotels fetchers slow down together), every other host gets its own."""
    host = urllib.parse.urlparse(url).netloc.lower()
    if not host or "google." in host:
        return "default"
    return host

_PRIMP_LOCAL = threading.local()


@dataclass
class HttpPolicy:
    retries: int = 2
    timeout: int = 30
    cache_ttl: int = 0
    headers: dict[str, str] | None = None
    backend: str = "urllib"          # "urllib" | "curl_cffi" | "primp"
    impersonate: str | None = None   # e.g. "chrome"; ignored by the urllib backend
    params: dict[str, Any] | None = None


def primp_client(impersonate: str = "chrome"):
    """One primp client per thread (TLS/HTTP setup is expensive, clients are not thread-safe)."""
    c = getattr(_PRIMP_LOCAL, "client", None)
    if c is None or getattr(_PRIMP_LOCAL, "impersonate", None) != impersonate:
        import primp
        c = _PRIMP_LOCAL.client = primp.Client(impersonate=impersonate)
        _PRIMP_LOCAL.impersonate = impersonate
    return c


def _fetch_once(url, p, method, data, headers):
    """One attempt with the policy's backend; returns the response body as bytes."""
    if p.backend == "curl_cffi":
        from curl_cffi import requests as cc  # lazy: only the impersonating paths need it
        r = cc.request(method, url, data=data, headers=headers, params=p.params,
                       impersonate=p.impersonate or "chrome", timeout=p.timeout)
        if r.status_code >= 400:
            raise OSError(f"HTTP Error {r.status_code}")
        return r.content
    if p.backend == "primp":
        if method.upper() != "GET":
            raise ValueError("the primp backend supports GET only")
        r = primp_client(p.impersonate or "chrome").get(url, params=p.params, headers=headers,
                                                        timeout=p.timeout)
        if r.status_code >= 400:
            raise OSError(f"HTTP Error {r.status_code}")
        body = getattr(r, "content", None)
        return body if isinstance(body, (bytes, bytearray)) else r.text.encode("utf-8")
    if p.params:
        url = url + ("&" if "?" in url else "?") + urllib.parse.urlencode(p.params)
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=p.timeout) as r:
        return r.read()


def request_bytes(url: str, *, policy: HttpPolicy | None = None, method: str = "GET",
                  data: bytes | None = None, headers: dict[str, str] | None = None,
                  source: str = "http") -> bytes:
    """Raw response body; used for images and other binary payloads."""
    p = policy or HttpPolicy()
    h = {**(p.headers or {}), **(headers or {})}
    if p.backend == "urllib":
        # The impersonating backends carry Chrome's own headers; our UA would undo that.
        h = {"User-Agent": UA, **h}
    last = None
    key = pace_key(url)
    for i in range(max(1, p.retries + 1)):
        throttle(name=key)
        try:
            body = _fetch_once(url, p, method, data, h)
            pace_ok(key)
            return body
        except Exception as e:  # caller gets the last fault; no fake empty answer
            last = e
            pace_fault(key)
            if i < p.retries:
                backoff(i)
    raise ProviderError(source, f"request failed after {p.retries + 1} attempts: "
                        f"{type(last).__name__}: {last}", retryable=True) from last


def request_text(url: str, *, policy: HttpPolicy | None = None, method: str = "GET",
                 data: bytes | None = None, cache_key: tuple | None = None,
                 headers: dict[str, str] | None = None, source: str = "http") -> str:
    p = policy or HttpPolicy()
    if cache_key and p.cache_ttl:
        hit = cache_get(cache_key, ttl=p.cache_ttl)
        if hit is not None:
            return hit
    text = request_bytes(url, policy=p, method=method, data=data, headers=headers,
                         source=source).decode("utf-8", "replace")
    if cache_key and p.cache_ttl:
        cache_set(cache_key, text)
    return text


def request_json(url: str, *, policy: HttpPolicy | None = None, **kw) -> Any:
    return json.loads(request_text(url, policy=policy, **kw))
