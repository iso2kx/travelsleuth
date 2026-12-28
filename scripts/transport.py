"""Central HTTP policy: pacing, cache and bounded retries for source clients."""
from __future__ import annotations

import json
import urllib.request
from dataclasses import dataclass
from typing import Any

from _common import backoff, cache_get, cache_set, throttle
from provider_api import ProviderError

UA = "travelsleuth/2.1 (https://github.com/iso2kx/travelsleuth)"


@dataclass
class HttpPolicy:
    retries: int = 2
    timeout: int = 30
    cache_ttl: int = 0
    headers: dict[str, str] | None = None


def request_bytes(url: str, *, policy: HttpPolicy | None = None, method: str = "GET",
                  data: bytes | None = None, headers: dict[str, str] | None = None,
                  source: str = "http") -> bytes:
    """Raw response body; used for images and other binary payloads."""
    p = policy or HttpPolicy()
    h = {"User-Agent": UA, **(p.headers or {}), **(headers or {})}
    last = None
    for i in range(max(1, p.retries + 1)):
        throttle()
        try:
            req = urllib.request.Request(url, data=data, headers=h, method=method)
            with urllib.request.urlopen(req, timeout=p.timeout) as r:
                return r.read()
        except Exception as e:  # caller gets the last fault; no fake empty answer
            last = e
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
