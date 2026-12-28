"""Hotel sources behind the shared Provider contract.

The five area-search sources (Booking, Agoda, Google, Wego, Trip.com) and the classic
Google Hotels price search all answer with the same repo-owned `HotelRow`, and a source
that fails raises `ProviderError` instead of returning an empty list that reads as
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
        """-> list[HotelRow]; raises ProviderError when the source reports a fault."""
        rows, err = self._fn(city, keyword, ci, co, poi, **opts)
        if err:
            raise ProviderError(self.name, str(err), retryable=True)
        return [_row(self.name, r) for r in rows or []]


class GoogleHotels(Provider):
    """Google Hotels dated price search (hotel_fares.run)."""

    name = "google_hotels"
    capabilities = frozenset({"hotels", "dated_prices"})

    def search(self, city, checkin, checkout, **opts):
        from hotel_fares import run
        nights, low, rows = run(city, checkin, checkout, **opts)
        return {"nights": nights, "low": low, "rows": [_row(self.name, r) for r in rows]}


def _row(source, r):
    """Area/hotel source dict -> HotelRow, keeping the original keys in `raw`."""
    return HotelRow(source=r.get("source") or source, name=r.get("name", ""),
                    price=r.get("price"), currency=r.get("currency"), score=r.get("score"),
                    km=r.get("km"), url=r.get("url"), raw=dict(r))


def source_provider(name, fn):
    """Wrap `fn` in an AreaSource (a no-op when it already is a Provider)."""
    if isinstance(fn, Provider):
        return fn
    return AreaSource(name, fn)
