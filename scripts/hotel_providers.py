"""Hotel sources behind the shared Provider contract.

The area-search sources (Booking, Agoda, Wego, Trip.com and, when asked for, Google)
all answer with the same repo-owned `HotelRow`, and a source that fails raises `ProviderError` instead of returning an empty list that reads as
"no hotels here".
"""
from __future__ import annotations

from domain import HotelRow
from provider_api import Provider, ProviderError


class AreaSource(Provider):
    """One area-search source (function bound from area_search._FNS)."""

    capabilities = frozenset({"hotels", "area"})

    def __init__(self, name, fn):
        self.name = name
        self._fn = fn

    def search(self, city, keyword, ci, co, poi=None, **opts):
        """-> list[HotelRow]; raises ProviderError when the source reports a fault. The hotels it
        found before the fault are in the error's `rows`."""
        rows, err = self._fn(city, keyword, ci, co, poi, **opts)
        rows = [_row(self.name, r, opts.get("currency")) for r in rows or []]
        if err:
            raise ProviderError(self.name, str(err), rows=rows)
        return rows


def _row(source, r, currency=None):
    """Area/hotel source dict -> HotelRow, keeping the original keys in `raw`."""
    return HotelRow(source=r.get("source") or source, name=r.get("name", ""),
                    price=r.get("price"), currency=r.get("currency") or currency,
                    score=r.get("score") if r.get("score") is not None else r.get("rating"),
                    km=r.get("km"), url=r.get("url"), raw=dict(r))


def source_provider(name, fn):
    """Wrap `fn` in an AreaSource (a no-op when it already is a Provider)."""
    if isinstance(fn, Provider):
        return fn
    return AreaSource(name, fn)
