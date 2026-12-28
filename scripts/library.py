"""Stable importable API for agents; the CLI scripts remain thin wrappers."""
from __future__ import annotations

from provider_api import SearchEnvelope


def search_flights(dep: str, arr: str, date: str, ret: str | None = None, **kwargs):
    from flight_prices import fares
    env = SearchEnvelope(query={"dep": dep, "arr": arr, "date": date, "return": ret},
                         currency=kwargs.get("currency"))
    try:
        rows = fares(dep, arr, date, ret=ret, **kwargs)
        env.add("google", rows)
    except Exception as e:
        env.add("google", error=f"{type(e).__name__}: {e}")
    return env.as_dict()


def search_area(city: str, keyword: str, checkin: str, checkout: str, **kwargs):
    from area_search import search as area_search
    return area_search(city, keyword, checkin, checkout, **kwargs)


def search_hotels(city: str, checkin: str, checkout: str, **kwargs):
    from hotel_fares import run
    name, low, rows = run(city, checkin, checkout, **kwargs)
    env = SearchEnvelope(query={"city": city, "checkin": checkin, "checkout": checkout},
                         currency=kwargs.get("currency"))
    env.add("google_hotels", rows)
    return {"place": name, "low": low, **env.as_dict()}
