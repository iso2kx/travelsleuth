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
    """area_search row -> repo-owned HotelRow."""
    return HotelRow(source=row.get("source"), name=row.get("name", ""),
                    price=row.get("price"),
                    currency=currency, km=row.get("km"),
                    score=row.get("score") if row.get("score") is not None else row.get("rating"),
                    url=row.get("url"), raw=dict(row))


def _source_status(sources):
    """The per-source status dict -> SourceStatus, faults included."""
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
    env.sources = _source_status(res.get("sources"))
    env.rows = [_flight_model(r, currency).as_dict() for r in res.get("rows", [])]
    env.warnings = [f"{k}: {v.error}" for k, v in env.sources.items() if v.error]
    out = env.as_dict()
    out.update({k: res.get(k) for k in ("route", "pax", "cabin", "cheapest_direct", "bags")})
    return out


def search_hotels(city: str, checkin: str, checkout: str, *, limit: int = 20, **kwargs):
    """One hotel search across Wego, Skiplagged and Trivago (best_hotels.py takes the same options).
    `rows`: the first `limit` of the `found` hotels, as HotelRow dicts; `low`: the lowest price of the
    stay, a price with tax before one without."""
    from best_hotels import best_hotels, with_tax_first
    from hotels import FEE_NOTE
    res = best_hotels(city, checkin, checkout, **kwargs)
    currency, found = res["currency"], res["rows"]
    env = SearchEnvelope(query={"city": city, "checkin": checkin, "checkout": checkout},
                         currency=currency)
    env.sources = _source_status(res["sources"])
    env.rows = [HotelRow(source=m["best_source"], name=m["name"], price=m["best"], currency=currency,
                         km=m.get("km_near"), score=m.get("score"),
                         url=(m.get("links") or {}).get(m["best_source"]), raw=dict(m)).as_dict() for m in found[:limit]]
    env.warnings = [f"{k}: {v.error}" for k, v in env.sources.items() if v.error] + ([FEE_NOTE] if found else [])
    return {"place": city, "nights": res["nights"], "found": len(found),
            "low": with_tax_first(found)[0]["best"] if found else None, **env.as_dict()}


def search_area(city: str, keyword: str, checkin: str, checkout: str, **kwargs):
    """Area search across the merchant sources. Each source keeps its ok, error and count, so a
    failed source does not look like an area without hotels; its rows are HotelRow dicts."""
    from area_search import search as _area_search
    res = _area_search(city, keyword, checkin, checkout, **kwargs)
    model = {k: {**v, "rows": [_hotel_model(r, res.get("currency")).as_dict() for r in v.get("rows", [])]}
             for k, v in (res.get("sources") or {}).items()}
    return {**res, "sources": model}
