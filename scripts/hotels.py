#!/usr/bin/env python
"""hotels.py - keyless hotel sources (Wego, Skiplagged, Trivago), one row shape.

Every function returns rows shaped:
    {"source", "name", "total", "per_night", "tax_note", "stars", "score", "reviews",
     "lat", "lon", "area", "type", "refundable", "breakfast", "seller", "book_url", "id"}
"total" is the WHOLE stay for the whole party in the requested currency.

What each source's price means (measured 2026-12-11, Tokyo 3 nights, 2 adults):
  wego        per night for all rooms, tax INCLUDED (taxInclusive=true), x nights = total.
  trivago     price per stay from the cheapest advertiser (Trivago's own number).
  skiplagged  list price is per night EXCLUDING tax; its own room detail showed
              one Tokyo capsule hotel at US$118 list vs US$142.49 with tax (+21%). List rows are
              therefore marked tax_note="excl. tax" and sk_hotel_rooms() gives the real total.
No source here requires a key, an account or a browser.
"""
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import (InputError, cache_get, cache_set, check_dates, check_party,  # noqa: E402
                     normalize_currency, parse_amount as _num)
from _mcp import McpClient, McpError, read_again  # noqa: E402

WEGO_URL = "https://mcp.wego.com/public-app/v1/mcp"
TRIVAGO_URL = "https://mcp.trivago.com/mcp"
_clients = {}


# Las Vegas, Dec 2026: Wego showed USD 93 "incl. tax" for Circus Circus. Trip.com asked USD 95 online for the same
# stay and USD 153 more at the hotel.
FEE_NOTE = ("Fees that you pay at the hotel (for example a resort fee) can be missing from Wego, Skiplagged and Trivago "
            "prices. hotel_verify.py shows them for Agoda and Trip.com.")


def _client(url, gap=1.0):
    if url not in _clients:
        _clients[url] = McpClient(url, min_gap=gap, timeout=90)
    return _clients[url]


def nights_between(ci, co):
    """Nights of a stay. Raises InputError for a bad, past or reversed date pair (a check-out before the
    check-in used to be priced as one night)."""
    return check_dates(ci, co, hotel=True)


def ages_for(children, children_ages):
    """The first `children` ages. Hotels price a child by age, so a missing age is an input error."""
    ages = list(children_ages or [])[:children or 0]
    if len(ages) < (children or 0):
        raise InputError(f"hotels need the age of every child: got {len(ages)} age(s) for {children} "
                         "child(ren) (--ages 5,9, or children_ages in settings.py)")
    return ages


# ---------------------------------------------------------------- Wego
def wego_city_code(query):
    r = _client(WEGO_URL).call("places_find_location", {"query": query, "types": ["city"]})
    res = r.get("results") or []
    if not res:
        raise McpError(f"wego: no city found for {query!r}")
    return res[0].get("cityCode") or res[0].get("code"), res[0].get("name")


def wego_hotels(city, ci, co, *, adults=2, children=0, children_ages=(), rooms=1, currency="USD",
                country="US", min_review=None, min_stars=None, max_price_night=None, pages=4,
                property_types=None, near=None, radius_km=10, cache_ttl=3600):
    """City (or near=(lat, lon)) search, cheapest first. Up to 100 x pages hotels."""
    c = _client(WEGO_URL)
    n = nights_between(ci, co)
    check_party(adults, children, rooms)
    key = ("wego_hotels", str(city).lower(), ci, co, adults, children, tuple(children_ages or ()), rooms,
           currency, country, min_review, min_stars, max_price_night, pages,
           tuple(property_types or ()), near, radius_km)
    hit = cache_get(key, ttl=cache_ttl)
    if hit is not None:
        return hit
    each, extra = divmod(adults, rooms)  # 5 adults in 3 rooms = 2 + 2 + 1
    room_list = [{"adultsCount": each + (i < extra), "childrenCount": 0} for i in range(rooms)]
    if children:
        room_list[0].update(childrenCount=children, childrenAges=ages_for(children, children_ages))
    args = {"checkIn": ci, "checkOut": co, "rooms": room_list, "currencyCode": currency, "siteCode": country}
    if near:
        args["geoSearch"] = {"latitude": near[0], "longitude": near[1], "radius": max(10, radius_km)}
    else:
        code = city if re.fullmatch(r"[A-Z]{3}", city or "") else wego_city_code(city)[0]
        args["citySearch"] = {"cityCode": code}
        _clients["last_wego_city"] = code
    sc = c.call("hotels_search", args)
    sid = sc.get("searchId") or (sc.get("search") or {}).get("id")
    filters = {}
    if min_review:
        filters["reviewScore"] = {"min": float(min_review)}
    if min_stars:
        filters["starRating"] = {"min": int(min_stars)}
    if max_price_night:
        filters["priceRange"] = {"max": float(max_price_night) * rooms}
    if property_types:
        filters["propertyTypes"] = list(property_types)
    base = {"searchId": sid, "currencyCode": currency, "sorting": "price_asc",
            "pagination": {"page": 1, "perPage": 100}}
    if filters:
        base["filters"] = filters
    reads = 0
    while sc.get("status") != "complete" and reads < 4:
        time.sleep(max(5, sc.get("pollAgainInSeconds") or 5))
        sc = read_again(c, "hotels_search", base)
        reads += 1
    complete = sc.get("status") == "complete"
    if reads == 0:  # search finished instantly: still need a sorted, filtered read
        sc = read_again(c, "hotels_search", base)
    hotels = list(sc.get("hotels") or [])
    for pg in range(2, pages + 1):
        if not (sc.get("pagination") or {}).get("hasMore"):
            break
        sc = read_again(c, "hotels_search", {**base, "pagination": {"page": pg, "perPage": 100}})
        hotels += sc.get("hotels") or []
    out = []
    for h in hotels:
        pr = h.get("price") or {}
        pn = pr.get("amountPerNight")
        if not pn:
            continue
        rv = h.get("review") or {}
        amen = {a.get("name") for a in h.get("rateAmenities") or []}
        out.append({"source": "wego", "name": h.get("name"), "total": float(pn) * n, "per_night": float(pn),
                    "tax_note": "incl. tax" if pr.get("taxInclusive") else "excl. tax",
                    "stars": h.get("star"), "score": rv.get("score"), "reviews": rv.get("count"),
                    "lat": h.get("latitude"), "lon": h.get("longitude"), "area": h.get("districtName"),
                    "type": h.get("propertyType"), "refundable": "Free Cancellation" in amen or None,
                    "breakfast": "Breakfast Included" in amen or None, "seller": None,
                    "book_url": None,  # real per-room links come from wego_rooms(); see best_hotels --confirm
                    "id": h.get("id"), "search_id": sid, "km_centre": h.get("distanceToCityCentre")})
    if not complete:
        if not out:
            raise RuntimeError("Wego did not finish the search in time and has no matching hotel yet: run it again")
        for r in out:
            r["partial"] = True
    elif out:
        cache_set(key, out)  # never cache an empty answer: it may be a fault
    return out


def wego_search_link(city_code, ci, co, *, adults=2, children=0, children_ages=(), currency="USD", country="US"):
    """Non-expiring wego.com city search link (Wego's own tool)."""
    args = {"cityCode": city_code, "checkIn": ci, "checkOut": co, "adults": adults, "siteCode": country,
            "currency": currency}
    if children:
        args.update(children=children, childrenAges=list(children_ages)[:children])
    return _client(WEGO_URL).call("hotels_get_search_link", args).get("searchUrl")


# 'shared' means a shared ROOM, not a private room with a shared bathroom/toilet/kitchen
SHARED_ROOM = re.compile(
    r"(?i)\b(dorm|dormitory|bed in|bunk|capsule|pod|"
    r"shared(?!\s+(?:bathroom|bath|toilet|wc|shower|facilit|kitchen))|mixed)\b|"
    r"\b(male|female)[- ]only\b")


def room_kind(name):
    """'shared' (dorm bed, capsule, pod) or 'private'. Name-based: say so when you quote it."""
    return "shared" if SHARED_ROOM.search(name or "") else "private"


def wego_rooms(hotel_id, search_id, *, currency="USD", nights=1):
    """Room types and per-provider rates for one Wego hotel (per night, all rooms)."""
    r = _client(WEGO_URL).call("hotels_get_rooms", {"hotelId": int(hotel_id), "searchId": search_id,
                                                    "currencyCode": currency, "perPage": 10})
    out = []
    for rt in r.get("roomTypes") or []:
        for rate in rt.get("rates") or []:
            pn = (rate.get("price") or {}).get("perNight")
            if pn:
                out.append({"room": rt.get("name"), "provider": rate.get("provider"), "per_night": pn,
                            "total": pn * nights, "refundable": (rate.get("cancellation") or {}).get("refundable"),
                            "meals": rate.get("meals"), "book_url": rate.get("bookingUrl")})
    return sorted(out, key=lambda x: x["total"])


# ---------------------------------------------------------- Skiplagged
def _sk_tool(*need):
    """Skiplagged tool names are looked up by their parameters, so a rename cannot break us."""
    import skiplagged as sk
    if "tools" not in _clients:
        m = sk._post({"jsonrpc": "2.0", "id": 9, "method": "tools/list"})
        _clients["tools"] = {t["name"]: set(t["inputSchema"].get("properties", {})) for t in m["result"]["tools"]}
    for name, props in _clients["tools"].items():
        if set(need) <= props:
            return name
    raise McpError(f"skiplagged: no tool with params {need}")


def sk_hotels(city, ci, co, *, adults=2, children=0, rooms=1, currency="USD", limit=100, cache_ttl=3600):
    import skiplagged as sk
    n = nights_between(ci, co)
    check_party(adults, children, rooms)
    key = ("sk_hotels", str(city).lower(), ci, co, adults, children, rooms, currency, limit)
    hit = cache_get(key, ttl=cache_ttl)
    if hit is not None:
        return hit
    sc = sk._call(_sk_tool("city", "checkin", "checkout"), {
        "city": city, "checkin": ci, "checkout": co, "limit": min(limit, 100), "sort": "price",
        "currency": currency, "numRooms": rooms, "numAdults": adults, "numChildren": children})
    out = []
    for h in sc.get("results") or []:
        pr = h.get("price") or {}
        if pr.get("amount") is None:
            continue
        hid = str(h.get("id", "")).split("_")[-1]
        out.append({"source": "skiplagged", "name": h.get("name"), "total": float(pr["amount"]) * n,
                    "per_night": float(pr["amount"]), "tax_note": "excl. tax",
                    "stars": (h.get("rating") or {}).get("stars"), "score": None, "reviews": None,
                    "lat": None, "lon": None, "area": h.get("location"), "type": None, "refundable": None,
                    "breakfast": None, "seller": None, "book_url": h.get("deepLink"),
                    "id": int(hid) if hid.isdigit() else None,
                    "approx_fx": bool((sc.get("pricing") or {}).get("approximate"))})
    if out:
        cache_set(key, out)
    return out


def sk_hotel_rooms(hotel_id, ci, co, *, adults=2, children=0, rooms=1, currency="USD"):
    """Live rooms for one hotel WITH taxes. Totals are USD from Skiplagged (converted if asked).
    Raises McpError when Skiplagged sends no exchange rate: USD amounts are never labelled as another currency."""
    import skiplagged as sk
    d = sk._call(_sk_tool("hotelId", "checkin", "checkout"), {
        "hotelId": int(hotel_id), "checkin": ci, "checkout": co, "currency": currency,
        "numRooms": rooms, "numAdults": adults, "numChildren": children, "live": True})
    rate = 1.0 if currency.upper() == "USD" else (d.get("pricing") or {}).get("rate")
    if not rate:
        raise McpError(f"skiplagged: no USD to {currency.upper()} rate in the answer, so its room prices were not used")
    out = []
    for r in d.get("rooms") or []:
        t = r.get("totalPriceInDollars")
        if t:
            out.append({"room": r.get("title"), "total": round(t * rate, 2), "total_usd": t,
                        "tax": round((r.get("taxesAndFeesInDollars") or 0) * rate, 2),
                        "refundable": r.get("refundable"), "free_cancel": r.get("freeCancellation"),
                        "sleeps": r.get("occupancyLimit"), "book_url": r.get("bookingLink")})
    return {"name": d.get("hotelName"), "score": d.get("reviewRating"), "reviews": d.get("reviewCount"),
            "stars": d.get("starRating"), "lat": (d.get("location") or {}).get("lat"),
            "lon": (d.get("location") or {}).get("lng"), "rooms": sorted(out, key=lambda x: x["total"])}


# ------------------------------------------------------------- Trivago
def _tv_call(tool, args):
    c = _client(TRIVAGO_URL)
    return c.call(tool, args)


def trivago_list(sc):
    """The hotel list in a Trivago answer: "accommodations" can be a list or a JSON string."""
    hotels = sc.get("output") if isinstance(sc, dict) and "output" in sc else sc
    if isinstance(hotels, dict):
        hotels = hotels.get("accommodations") or hotels.get("results") or []
    if isinstance(hotels, str):
        try:
            hotels = json.loads(hotels)
        except ValueError:
            raise McpError("trivago: unexpected answer shape") from None
    return [h for h in hotels or [] if isinstance(h, dict)]


def trivago_best_deals(hotels, currency):
    """[(hotel, its cheapest deal, stay price)], only deals priced in `currency`. Raises McpError when
    Trivago answered in another currency only: those numbers cannot be compared or relabelled."""
    out, other = [], set()
    currency = normalize_currency(currency)
    for h in hotels:
        deals = []
        for d in h.get("deals") or []:
            p = _num(d.get("price_per_stay"), currency)
            cur = str(d.get("currency") or currency).upper()
            if p and cur == currency:
                deals.append((p, d))
            elif p:
                other.add(cur)
        if deals:
            p, d = min(deals, key=lambda x: x[0])
            out.append((h, d, p))
    if other and not out:
        raise McpError(f"trivago priced in {'/'.join(sorted(other))}, asked {currency}")
    return out


def trivago_hotels(city, ci, co, *, adults=2, children=0, children_ages=(), rooms=1, currency="USD",
                   country="US", near=None, cache_ttl=3600):
    args = {"arrival": ci, "departure": co, "adults": adults, "rooms": rooms, "currency": currency,
            "country": country}
    n = nights_between(ci, co)
    check_party(adults, children, rooms)
    if children:
        args.update(children=children, children_ages=",".join(map(str, ages_for(children, children_ages))))
    key = ("trivago_hotels", str(city).lower(), ci, co, adults, children, tuple(children_ages or ()),
           rooms, currency, country, near)
    hit = cache_get(key, ttl=cache_ttl)
    if hit is not None:
        return hit
    if near:
        sc = _tv_call("trivago-accommodation-radius-search", {**args, "latitude": near[0], "longitude": near[1]})
    else:
        sc = _tv_call("trivago-accommodation-search", {**args, "query": city})
    out = []
    for h, best, total in trivago_best_deals(trivago_list(sc), currency):
        out.append({"source": "trivago", "name": h.get("accommodation_name"), "total": total,
                    "per_night": round(total / n, 2), "tax_note": "as advertised",
                    "stars": h.get("hotel_rating"), "score": _num(h.get("review_rating")),
                    "reviews": int(_num(h.get("review_count")) or 0) or None,
                    "lat": h.get("latitude"), "lon": h.get("longitude"), "area": h.get("distance"),
                    "type": None, "refundable": None, "breakfast": None, "seller": best.get("advertiser"),
                    "book_url": best.get("deal_url"), "id": None})
    if out:
        cache_set(key, out)
    return out
