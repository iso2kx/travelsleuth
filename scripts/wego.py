#!/usr/bin/env python
"""Wego flight fares via Wego's PUBLIC MCP server (keyless, no account).

Wego is a metasearch: each row is the cheapest seller (airline or online
travel agency) for one itinerary, with a handoff link to that seller. It often
lists agency fares 3-11% below Google and self-transfer combos Google never
shows (tested 2026-12-11). Rows carry NO baggage data, and the cheapest seller
is often a travel agency, not the airline: every row says which (sellers.py),
and direct_only=True re-reads the same search limited to the airlines' own
sites (a re-read is not a new search, so it uses no create quota).

Prices: Wego gives a PER-PERSON price. Rows carry price (per person) and
total (x travellers; approximate when children travel).

Quota (agents.wego.com/api/rate-limits, read 2026-12-11): createFlightSearch
10/min, 100/h, 500/day. One wego_flights() call = 1 create + up to 7 reads.
A search takes ~30 s (Wego collects seller prices asynchronously).

CLI:
    python wego.py JFK LHR 2027-03-10 --currency USD [--top 10] [--json]
    python wego.py JFK LHR 2027-03-10 2027-03-17 --adults 2 --cabin business --direct-only
Library:
    from wego import wego_flights
    r = wego_flights("JFK", "LHR", "2027-03-10", currency="USD")  # {"rows": [...], ...}
"""
import json
import os
import sys
import time
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from settings import cur as _cur  # noqa: E402
from _common import airports, cache_get, cache_set, check_dates, check_party, run_cli  # noqa: E402
from _mcp import McpClient, McpError, flight_key, read_again  # noqa: E402
from sellers import seller_info, badge, first_party, legend  # noqa: E402

URL = "https://mcp.wego.com/public-app/v1/mcp"
_CABIN = {"economy": "economy", "premium": "premium_economy", "premium_economy": "premium_economy",
          "business": "business", "first": "first"}
_client = [None]


def _c():
    if _client[0] is None:
        _client[0] = McpClient(URL, min_gap=1.0, timeout=90)
    return _client[0]


def _seller_code(handoff):
    q = urllib.parse.parse_qs(urllib.parse.urlparse(handoff or "").query)
    return (q.get("integration_code") or ["?"])[0]


def _keys(trip_id):
    """'id:A~17~0215~0935-B~..=C~..' -> (('A','B'), ('C',)): one tuple per direction."""
    body = trip_id.split(":", 1)[-1]
    return tuple(tuple(flight_key(s.split("~")[0]) for s in d.split("-") if s) for d in body.split("="))


def wego_flights(dep, arr, date, ret=None, *, currency=None, site=None, adults=1, children=0,
                 cabin="economy", page_size=50, max_reads=6, direct_only=False, max_stops=None, budget_s=None,
                 cache_ttl=3600):
    """Cheapest-first rows. key = outbound flight numbers, then '|' and the return flights.
    Complete searches are cached (1 h by default; 0 bypasses) to save Wego's daily quota."""
    currency = _cur(currency)
    site = (site or __import__('settings').get('country') or 'US').upper()
    check_dates(date, ret)
    check_party(adults, children)
    airports(dep), airports(arr)
    cache_key = ("wego_flights", dep.upper(), arr.upper(), date, ret, currency.upper(), site, adults,
                 children, cabin, page_size, direct_only, max_stops)
    hit = cache_get(cache_key, ttl=cache_ttl)
    if hit is not None:
        for row in hit.get("rows") or []:  # JSON turns tuple keys into lists; restore them
            if isinstance(row.get("key"), list):
                row["key"] = tuple(row["key"])
        return hit
    c = _c()
    new = {"from": dep.upper(), "to": arr.upper(), "fromDate": date, "adultsCount": adults}
    if ret:
        new["toDate"] = ret
    if children:
        new["childrenCount"] = children
    if cabin and cabin != "economy":
        new["cabinClass"] = _CABIN.get(cabin, cabin)
    sc = c.call("flights_search", {"newSearch": new, "currencyCode": currency.upper(), "siteCode": site})
    sid = (sc.get("search") or {}).get("id")
    if not sid:
        raise McpError("wego: no search id in reply (shape changed?)")
    base = {"searchId": sid, "currencyCode": currency.upper(), "sorting": "price_asc", "pageSize": page_size}
    filters = {"stops": list(range(0, int(max_stops) + 1))} if max_stops is not None else {}
    if filters:
        base["filters"] = dict(filters)
    reads = 0
    # Honour the API's pollAgainInSeconds hint (floor 2 s, was 5 s). Stop when the API says complete,
    # when two reads in a row return the same rows (results stopped growing), or when budget_s is spent.
    t_start = time.time()
    partial = False
    prev = None
    while sc.get("status") != "complete" and reads < max_reads:
        wait = max(2.0, float(sc.get("pollAgainInSeconds") or 2))
        if budget_s is not None and time.time() - t_start + wait > budget_s:
            partial = bool(sc.get("trips"))
            if not partial:
                wait = max(0.0, budget_s - (time.time() - t_start))  # nothing yet: one last wait
            else:
                break
        time.sleep(wait)
        sc = read_again(c, "flights_search", base)
        reads += 1
        sig = (len(sc.get("trips") or []), (sc.get("metadata") or {}).get("totalCandidates"),
               (sc.get("trips") or [{}])[0].get("pricePerPerson"))
        if sig[0] and sig == prev:
            break
        prev = sig
        if budget_s is not None and time.time() - t_start >= budget_s and sc.get("status") != "complete":
            partial = bool(sc.get("trips"))
            break
    fo = sc.get("filterOptions") or {}
    options = fo.get("bookingSites") or []
    airline_names = [a.get("name") for a in fo.get("airlines") or []]
    agency_only = 0  # fares left out because no airline sells this route on Wego
    if direct_only and options:
        keep = [o["code"] for o in options if first_party(seller_info(o["code"], o.get("name"), airline_names))]
        if keep:
            base["filters"] = {**filters, "bookingSites": keep}
            sc = read_again(c, "flights_search", base)
            reads += 1
        else:  # only agencies sell this route: airline-direct is then an empty list
            agency_only, sc = len(sc.get("trips") or []), {**sc, "trips": []}
    pax = adults + children
    rows = []
    for t in sc.get("trips") or []:
        if t.get("pricePerPerson") is None:
            continue  # listed without a price: one such row must not sink the whole search
        legs = t.get("legs") or [{}]
        keys = _keys(t.get("tripId", ""))
        key = keys[0] + (("|",) + keys[1] if len(keys) > 1 else ())
        code = _seller_code(t.get("handoffUrl"))
        lg = legs[0]
        rows.append({"key": key, "price": float(t["pricePerPerson"]),
                     "total": float(t["pricePerPerson"]) * pax, "total_approx": bool(children),
                     "currency": currency.upper(), "seller": code,
                     "seller_info": seller_info(code, None, airline_names),
                     "stops": max((l.get("stopsCount") or 0) for l in legs),
                     "depart": lg.get("departureTime"), "arrive": lg.get("arrivalTime"),
                     "plus_days": lg.get("dayOffset") or 0,
                     "dur_min": sum((l.get("durationMinutes") or 0) for l in legs) or None,
                     "via": [a for l in legs for a in (l.get("stopoverAirports") or [])],
                     "airline": lg.get("airlineName"), "to": lg.get("arrivalAirportCode"),
                     "from": lg.get("departureAirportCode"),
                     # Wego mixes buses/trains (e.g. Flixbus "O01") into flight results: IATA airline
                     # codes are 2 characters, ground carriers are not.
                     "ground": any(len(l.get("airlineCode") or "XX") != 2 for l in legs),
                     "book_url": t.get("handoffUrl")})
    rows.sort(key=lambda r: r["price"])
    meta = sc.get("metadata") or {}
    out = {"rows": rows, "status": sc.get("status"), "reads": reads, "total": meta.get("totalCandidates"),
           "partial": sc.get("status") != "complete", "search_id": sid, "direct_only": bool(direct_only and options),
           "agency_only": agency_only,
           "sellers": [{"code": o["code"], "from": o.get("price"),
                        "info": seller_info(o["code"], o.get("name"), airline_names)} for o in options]}
    if out["rows"] and not out["partial"]:
        cache_set(cache_key, out)  # complete answers only; a partial answer must refresh next time
    return out


def _main(argv):
    import argparse
    ap = argparse.ArgumentParser(description="Wego flight fares (public MCP, keyless).")
    ap.add_argument("dep"); ap.add_argument("arr"); ap.add_argument("date")
    ap.add_argument("ret", nargs="?", default=None)
    ap.add_argument("--currency", default=None, help="default: your settings (settings.py)")
    ap.add_argument("--site", default=None, help="your own country (Wego market); default: settings country")
    ap.add_argument("--adults", type=int, default=None, help="default: your settings"); ap.add_argument("--children", type=int, default=None)
    ap.add_argument("--cabin", default=None, choices=["economy", "premium", "business", "first"], help="default: your settings")
    ap.add_argument("--direct-only", "--trusted-only", dest="direct_only", action="store_true",
                    help="the airlines' own sites only (the default, from settings)")
    ap.add_argument("--agencies", action="store_true", help="also travel agencies (labelled)")
    ap.add_argument("--sellers", action="store_true", help="list every seller in this search: airline or agency")
    ap.add_argument("--top", type=int, default=10); ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-cache", action="store_true", help="always ask Wego (ignore the 1 h cache)")
    a = __import__("settings").fill_party(ap.parse_args(argv))
    a.direct_only = False if a.agencies else (a.direct_only or bool(__import__("settings").get("direct_only")))
    a.currency = _cur(a.currency)
    a.site = (a.site or __import__('settings').get('country') or 'US').upper()
    try:
        r = wego_flights(a.dep, a.arr, a.date, a.ret, currency=a.currency, site=a.site, adults=a.adults,
                         children=a.children, cabin=a.cabin, direct_only=a.direct_only,
                         cache_ttl=0 if a.no_cache else 3600)
    except McpError as e:
        print(f"WEGO ERROR: {e}", file=sys.stderr if a.json else sys.stdout); return 2
    code = 0 if r["rows"] else 2 if r["partial"] else 1
    if a.json:
        print(json.dumps({**r, "rows": r["rows"][:a.top]}, ensure_ascii=False, default=list)); return code
    print(f"{a.dep}->{a.arr} {a.date}{' / ' + a.ret if a.ret else ''}  Wego ({r['status']}, {r['total']} "
          f"candidates, {a.currency}, total for {a.adults} adult(s)"
          f"{f' + {a.children} child(ren), child fare estimated' if a.children else ''}{', airline-direct only' if r['direct_only'] else ''})")
    for i, x in enumerate(r["rows"][:a.top], 1):
        print(f"{i:>2} {x['total']:>7.0f}  {'/'.join(x['key']):24} {x['depart']}-{x['arrive']}"
              f"{'+' + str(x['plus_days']) if x['plus_days'] else ''}  {x['stops']} stop  {badge(x['seller_info'])}")
    if not r["rows"]:
        print("Wego had not finished this search: run it again (this is NOT an empty route)" if r["partial"] else
              f"No airline sells this route on Wego; --agencies shows {r['agency_only']} travel-agency fares"
              if r["agency_only"] else "No fares")
    if a.sellers:
        print("\nSellers in this search (cheapest fare each, per person):")
        for s in sorted(r["sellers"], key=lambda s: s["from"] or 0):
            print(f"  {s['from'] if s['from'] is not None else '-':>7}  {badge(s['info'])}")
    print("No baggage data. " + legend())
    return code


if __name__ == "__main__":
    raise SystemExit(run_cli(_main))
