"""Small provider contract and result envelope used by all source adapters."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Iterable


class ProviderError(RuntimeError):
    """A source could not answer; this is not the same as an empty result.

    `retryable`: another try later can work. `status`: the HTTP status, when the server sent one.
    `rows`: what the source did return before it failed, so an incomplete answer is not lost."""

    def __init__(self, source: str, message: str, *, retryable: bool = True,
                 status: int | None = None, rows: Iterable[Any] = ()):
        self.source, self.retryable, self.message = source, retryable, message
        self.status, self.rows = status, list(rows)
        super().__init__(f"{source}: {message}")


@dataclass
class SourceStatus:
    name: str
    ok: bool = True
    count: int = 0
    error: str | None = None
    partial: bool = False
    cached: bool = False


@dataclass
class SearchEnvelope:
    query: dict[str, Any]
    currency: str | None = None
    rows: list[dict[str, Any]] = field(default_factory=list)
    sources: dict[str, SourceStatus] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def add(self, name: str, rows: Iterable[dict[str, Any]] = (), *, error: str | None = None,
            partial: bool = False, cached: bool = False) -> "SearchEnvelope":
        rows = list(rows)
        self.rows.extend(rows)
        self.sources[name] = SourceStatus(name=name, ok=error is None, count=len(rows),
                                          error=error, partial=partial, cached=cached)
        if error:
            self.warnings.append(f"{name}: {error}")
        return self

    def failed(self) -> bool:
        return bool(self.sources) and all(not s.ok for s in self.sources.values())

    def as_dict(self) -> dict[str, Any]:
        return {
            "query": self.query,
            "currency": self.currency,
            "rows": self.rows,
            "sources": {k: v.__dict__ for k, v in self.sources.items()},
            "warnings": self.warnings,
        }


class Provider:
    name = "provider"
    capabilities: set[str] = set()

    def search(self, *args, **kwargs) -> list[dict[str, Any]]:
        raise NotImplementedError


def run_provider(name: str, fn: Callable[..., Iterable[dict[str, Any]]], *args,
                 envelope: SearchEnvelope | None = None, **kwargs) -> SearchEnvelope:
    """Run one adapter and record its result without hiding faults."""
    if envelope is None:
        envelope = SearchEnvelope(query={})
    try:
        rows = list(fn(*args, **kwargs))
    except ProviderError as e:
        envelope.add(name, e.rows, error=e.message, partial=bool(e.rows))
    except Exception as e:  # adapters must not crash the whole merged search
        envelope.add(name, error=f"{type(e).__name__}: {e}")
    else:
        envelope.add(name, rows)
    return envelope
