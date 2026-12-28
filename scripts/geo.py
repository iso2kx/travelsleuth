#!/usr/bin/env python
"""Shared place resolver for hotel area searches.

Nominatim/OSM is the canonical geocoder (cached, rate-limited). Trip.com's own POI suggest
service is used only as a fallback; its returned POI id is useful as a server-side filter when
available, but a coordinate-only result is enough for a km-radius search.
"""
import json
import math
import os
import sys
import threading
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from _common import cache_get, cache_set  # noqa: E402

TTL = 30 * 24 * 3600
UA = "travelsleuth/2.1 (https://github.com/iso2kx/travelsleuth)"
SERVER = "https://nominatim.openstreetmap.org/search"
CREDIT = "© OpenStreetMap contributors, https://www.openstreetmap.org/copyright"
CITY_KM = 100  # a place farther from the city than this is another place with the same name
_lock, _last = threading.Lock(), [0.0]


def _coords(text):
    try:
        a, b = str(text).strip().split(",", 1)
        lat, lon = float(a), float(b)
        return (lat, lon) if -90 <= lat <= 90 and -180 <= lon <= 180 else None
    except (ValueError, TypeError):
        return None


class GeoUnavailable(RuntimeError):
    """The place search did not complete. This never means that the place does not exist."""


def km(a, b):
    """Straight-line distance in km between two (lat, lon) points."""
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    dl, dp = math.radians(b[1] - a[1]), p2 - p1
    return 2 * 6371 * math.asin(math.sqrt(math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2))


def nominatim(query, *, limit=5):
    """Return [{name, lat, lon, display_name}] from OpenStreetMap Nominatim; [] = no such place.
    Raises GeoUnavailable when the search did not complete.

    Usage policy (https://operations.osmfoundation.org/policies/nominatim/): at most 1 request per second,
    results cached, credit shown. FTP_GEOCODER_URL points to another Nominatim server."""
    base = os.environ.get("FTP_GEOCODER_URL", "").strip() or SERVER
    key = ("geo", query) if base == SERVER else ("geo", base, query)
    hit = cache_get(key, ttl=24 * 3600)  # an empty answer is kept for a day, a place for 30 days
    if hit is None:
        hit = cache_get(key, ttl=TTL) or None
    if hit is not None:
        return hit
    url = base + "?" + urllib.parse.urlencode(
        {"q": query, "format": "json", "limit": limit, "addressdetails": 1,
         "accept-language": "en"})
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with _lock:
        wait = _last[0] + 1.1 - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                raw = json.loads(r.read().decode("utf-8", "replace"))
        except Exception as e:
            raise GeoUnavailable(f"the OpenStreetMap place search did not complete ({type(e).__name__}: "
                                 f"{str(e)[:100]})") from None
        finally:
            _last[0] = time.monotonic()
    out = []
    for item in raw or []:
        try:
            out.append({"name": item.get("name") or item.get("display_name", "").split(",")[0],
                        "lat": float(item["lat"]), "lon": float(item["lon"]),
                        "display_name": item.get("display_name") or "",
                        "box": [float(x) for x in item.get("boundingbox") or []] or None,
                        "source": "nominatim"})
        except (KeyError, TypeError, ValueError):
            continue
    cache_set(key, out)
    return out


def city_area(city):
    """The city's own row (with its bounding box), or None when OpenStreetMap does not know the city."""
    return (nominatim(city) or [None])[0]


def in_city(area, lat, lon):
    """Within CITY_KM of the city's centre, or inside its box (a large island or region)."""
    if km((area["lat"], area["lon"]), (lat, lon)) <= CITY_KM:
        return True
    s, n, w, e = area.get("box") or (1, 0, 1, 0)
    return s <= lat <= n and w <= lon <= e


def resolve(city, keyword):
    """Resolve 'keyword, city' -> {name, lat, lon, source}, or None when there is no such place in the city.

    Coordinates supplied by the user pass through. The bare keyword is tried second, because some
    names are only found that way, but a place outside the city is never returned: "Times Square" in
    Singapore must not become New York. Raises GeoUnavailable when the search did not complete.
    """
    coord = _coords(keyword)
    if coord:
        return {"name": keyword, "lat": coord[0], "lon": coord[1], "source": "coords"}
    area = city_area(city) if city else None
    queries = [f"{keyword}, {city}"] if city else [keyword]
    if area:
        queries.append(keyword)
    for q in queries:
        for r in nominatim(q):
            if area is None or in_city(area, r["lat"], r["lon"]):
                return {"name": r["name"] or keyword, "lat": r["lat"], "lon": r["lon"],
                        "display_name": r.get("display_name"), "source": "nominatim", "attribution": CREDIT}
    return None


def resolve_or_tripcom(city, keyword, *, tripcom_resolver=None):
    """Nominatim first; optional caller-provided Trip.com resolver as a fallback."""
    p = resolve(city, keyword)
    if p:
        return p
    if tripcom_resolver:
        return tripcom_resolver()
    return None
