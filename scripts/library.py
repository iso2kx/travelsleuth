"""Stable importable API for agents; the CLI scripts remain thin wrappers."""
from __future__ import annotations

from domain import FlightRow, HotelRow
from provider_api import SearchEnvelope, SourceStatus

_MODULE = {"summary": __doc__}


def _flight_model(row, currency):
    """best_fares merged row -> repo-owned FlightRow."""
    src = row.get("best_source")
    numbers = [k for k in row.get("key", ()) if k not in ("|", "?")]
    return FlightRow(
        source=src, price=row.get("best"), currency=currency, airlines=row.get("airline"),
        stops=row.get("stops"), depart=row.get("depart"), arrive=row.get("arrive"),
        dur_min=row.get("dur_min"), flight_numbers=list(numbers),
        book_url=(row.get("links") or {}).get(src),
        direct=bool(row.get("direct_best")), self_transfer=bool(row.get("self_transfer")),
        raw={"key": row.get("key"), "prices": row.get("prices")})


def _hotel_model(row, currency):
    """hotel_fares row -> repo-owned HotelRow."""
    return HotelRow(source=row.get("source") or "google_hotels", name=row.get("name", ""),
                    price=row.get("price"),
                    currency=currency, km=row.get("km"),
                    score=row.get("score") if row.get("score") is not None else row.get("rating"),
                    url=row.get("url"), raw=dict(row))


def _sources_from_best_fares(sources):
    """best_fares' per-source status dict -> SourceStatus, faults included."""
    out = {}
    for name, st in (sources or {}).items():
        st = st or {}
        note = st.get("note") or ""
        out[name] = SourceStatus(name=name, ok=bool(st.get("ok")), count=int(st.get("rows") or 0),
                                 error=st.get("error"),
                                 partial=getattr(st, "get", lambda *_: None)("partial") is True
                                 or note.startswith("partial") or note.startswith("wego partial"))
    return out


def search_flights(dep: str, arr: str, date: str, ret: str | None = None, **kwargs):
    """One flight search across every enabled provider; rows are FlightRow dicts."""
    from best_fares import best_fares
    res = best_fares(dep, arr, date, ret, **kwargs)
    currency = res.get("currency")
    env = SearchEnvelope(query={"dep": dep, "arr": arr, "date": date, "return": ret},
                         currency=currency)
    env.sources = _sources_from_best_fares(res.get("sources"))
    env.rows = [_flight_model(r, currency).as_dict() for r in res.get("rows", [])]
    env.warnings = [f"{k}: {v.error}" for k, v in env.sources.items() if v.error]
    out = env.as_dict()
    out.update({k: res.get(k) for k in ("route", "pax", "cabin", "cheapest_direct", "bags")})
    return out


def search_hotels(city: str, checkin: str, checkout: str, **kwargs):
    """One Google Hotels search; rows are HotelRow dicts."""
    from hotel_providers import GoogleHotels
    from provider_api import ProviderError
    from settings import cur
    currency = kwargs["currency"] = cur(kwargs.get("currency"))
    env = SearchEnvelope(query={"city": city, "checkin": checkin, "checkout": checkout},
                         currency=currency)
    try:
        res = GoogleHotels().search(city, checkin, checkout, **kwargs)
    except ProviderError as e:
        env.add("google_hotels", error=e.message)
        return {"place": city, **env.as_dict()}
    rows = [r.as_dict() for r in res["rows"]]
    env.add("google_hotels", rows, partial=not rows)
    return {"place": city, "nights": res["nights"], "low": res["low"], **env.as_dict()}


def search_area(city: str, keyword: str, checkin: str, checkout: str, **kwargs):
    """Area search across the merchant sources. Each source keeps its ok, error and count, so a
    failed source does not look like an area without hotels; its rows are HotelRow dicts."""
    from area_search import search as _area_search
    res = _area_search(city, keyword, checkin, checkout, **kwargs)
    model = {k: {**v, "rows": [_hotel_model(r, res.get("currency")).as_dict() for r in v.get("rows", [])]}
             for k, v in (res.get("sources") or {}).items()}
    return {**res, "sources": model}
