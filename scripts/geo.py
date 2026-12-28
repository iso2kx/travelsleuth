#!/usr/bin/env python
"""Shared place resolver for hotel area searches.

Nominatim/OSM is the canonical geocoder (cached, rate-limited). Trip.com's own POI suggest
service is used only as a fallback; its returned POI id is useful as a server-side filter when
available, but a coordinate-only result is enough for a km-radius search.
"""
import os
import sys
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from _common import cache_get, cache_set  # noqa: E402
import transport  # noqa: E402
from provider_api import ProviderError  # noqa: E402

TTL = 30 * 24 * 3600
UA = "travelsleuth/2.1 (https://github.com/iso2kx/travelsleuth)"


def _coords(text):
    try:
        a, b = str(text).strip().split(",", 1)
        lat, lon = float(a), float(b)
        return (lat, lon) if -90 <= lat <= 90 and -180 <= lon <= 180 else None
    except (ValueError, TypeError):
        return None


def nominatim(query, *, limit=5):
    """Return [{name, lat, lon, display_name}] from OpenStreetMap Nominatim."""
    key = ("geo", query)
    hit = cache_get(key, ttl=TTL)
    if hit is not None:
        return hit
    url = "https://nominatim.openstreetmap.org/search?" + urllib.parse.urlencode(
        {"q": query, "format": "json", "limit": limit, "addressdetails": 1,
         "accept-language": "en"})
    try:
        raw = transport.request_json(
            url, source="nominatim",
            policy=transport.HttpPolicy(retries=1, timeout=20, headers={"User-Agent": UA}))
    except ProviderError:
        return []
    out = []
    for item in raw or []:
        try:
            out.append({"name": item.get("name") or item.get("display_name", "").split(",")[0],
                        "lat": float(item["lat"]), "lon": float(item["lon"]),
                        "display_name": item.get("display_name") or "",
                        "source": "nominatim"})
        except (KeyError, TypeError, ValueError):
            continue
    if out:
        cache_set(key, out)
    return out


def resolve(city, keyword):
    """Resolve 'keyword, city' -> {name, lat, lon, source}, or None.

    Coordinates supplied by the user pass through. Nominatim is tried with the city first,
    then the bare keyword; results are cached by query for 30 days.
    """
    coord = _coords(keyword)
    if coord:
        return {"name": keyword, "lat": coord[0], "lon": coord[1], "source": "coords"}
    queries = []
    if city:
        queries.append(f"{keyword}, {city}")
    if keyword not in queries:
        queries.append(keyword)
    for q in queries:
        rows = nominatim(q)
        if rows:
            r = rows[0]
            return {"name": r["name"] or keyword, "lat": r["lat"], "lon": r["lon"],
                    "display_name": r.get("display_name"), "source": "nominatim"}
        time.sleep(1)  # Nominatim usage policy: at most 1 request/second
    return None


def resolve_or_tripcom(city, keyword, *, tripcom_resolver=None):
    """Nominatim first; optional caller-provided Trip.com resolver as a fallback."""
    p = resolve(city, keyword)
    if p:
        return p
    if tripcom_resolver:
        return tripcom_resolver()
    return None
