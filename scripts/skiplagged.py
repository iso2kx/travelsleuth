#!/usr/bin/env python
"""Skiplagged fares via its PUBLIC MCP endpoint (https://mcp.skiplagged.com/mcp).

No key, no account. Idea borrowed from viajante (MIT). Adds what Google Flights
cannot show:
  * HIDDEN-CITY fares  ("skiplagging": you book A->B->C and leave at B)
  * VIRTUAL-INTERLINE self-transfer combos across unrelated carriers
  * a flex calendar of the cheapest day (+/- ~30 days) in one call

CLI:
    python skiplagged.py flights LAX JFK 2027-01-12 --currency USD
    python skiplagged.py flights JFK ORD 2027-01-12 --hidden-only
    python skiplagged.py flights LAX JFK 2027-01-12 2027-01-19   # round-trip
    python skiplagged.py calendar LAX JFK 2027-01-12 --currency USD
    python skiplagged.py calendar LAX JFK 2027-01-12 2027-01-19  # depart fixed, return varies
    python skiplagged.py anywhere LHR 2027-01-12 --currency GBP    # cheapest destinations, 1 call
    add --json for machine-readable output

Library:
    from skiplagged import sk_flights, sk_calendar
    rows = sk_flights("JFK", "ORD", "2027-01-12")   # cheapest-first dicts

!! Non-USD prices are SKIPLAGGED'S OWN USD CONVERSION (approximate). Each row
   keeps usd = the real quoted amount. Hidden-city rules: see HIDDEN_CITY_RULES.
"""
import json
import sys

sys.path.insert(0, __import__("os").path.dirname(__import__("os").path.abspath(__file__)))
from settings import cur as _cur  # noqa: E402
from _common import airports, check_dates, check_party, run_cli  # noqa: E402
from _mcp import McpError, parse_rpc  # noqa: E402
import transport  # noqa: E402
from provider_api import ProviderError  # noqa: E402

URL = "https://mcp.skiplagged.com/mcp"
_PROTO = "2025-03-26"
_TIMEOUT = 30
_MIN_GAP = 1.0  # Skiplagged publishes no quota; a burst got HTTP 429 (viajante note)

HIDDEN_CITY_RULES = (
    "HIDDEN-CITY: carry-on only (checked bags go to the final city); one-way only "
    "(the airline cancels the rest of the PNR when you skip a leg); no frequent-flyer "
    "number; airline may reroute on IRROPS. It breaks airline T&Cs - your risk."
)
INTERLINE_RULES = ("VIRTUAL-INTERLINE: separate tickets - a missed connection is NOT "
                   "protected; re-check bags and immigration at the hub.")


class SkiplaggedError(ProviderError):
    """Skiplagged refused or could not answer; a source fault, not an empty result."""

    def __init__(self, message, *, retryable=True):
        super().__init__("skiplagged", message, retryable=retryable)


def _post(payload):
    try:
        body = transport.request_text(
            URL, method="POST", data=json.dumps(payload).encode(), source="skiplagged",
            # a 429 must not be retried in a loop, so no transport retries here
            policy=transport.HttpPolicy(retries=0, timeout=_TIMEOUT, min_gap=_MIN_GAP, headers={
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json", "MCP-Protocol-Version": _PROTO,
                "User-Agent": "travelsleuth/2.1.0"}))
    except ProviderError as e:
        if e.status == 429:
            raise SkiplaggedError("Skiplagged HTTP 429 rate limit - wait, don't retry in a loop") from None
        if e.status:
            raise SkiplaggedError(f"Skiplagged HTTP {e.status}", retryable=e.retryable) from None
        raise SkiplaggedError(f"Skiplagged unreachable ({e.message})") from None
    # Streamable-HTTP answers as SSE ("data: {...}") or as plain JSON.
    try:
        return parse_rpc(body, "Skiplagged")
    except McpError as e:
        raise SkiplaggedError(str(e)) from None


def _call(tool, args):
    # Server is stateless (no Mcp-Session-Id is issued); tools/call works directly.
    msg = _post({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                 "params": {"name": tool, "arguments": args}})
    if "error" in msg:
        raise SkiplaggedError(f"{tool}: {msg['error']}")
    res = msg.get("result") or {}
    if res.get("isError"):
        txt = (res.get("content") or [{}])[0].get("text", "")
        raise SkiplaggedError(f"{tool}: {txt[:300]}")
    sc = res.get("structuredContent")
    if sc is None:
        raise SkiplaggedError(f"{tool}: no structuredContent (shape changed?)")
    return sc


def _kind(attrs):
    a = set(attrs or [])
    if "hidden-city" in a:
        return "hidden-city"
    if "virtual-interline" in a:
        return "interline"
    return "standard"


def _hhmm(iso):
    return iso[11:16] if iso and len(iso) >= 16 else "?"


def _leg(card):
    dep, arr = card.get("departure") or {}, card.get("arrival") or {}
    return {"airlines": card.get("airlines"), "from": dep.get("airport"),
            "to": arr.get("airport"), "dep_iso": dep.get("dateTime"),
            "arr_iso": arr.get("dateTime"), "depart": _hhmm(dep.get("dateTime")),
            "arrive": _hhmm(arr.get("dateTime")),
            "plus_days": _plus_days(dep.get("dateTime"), arr.get("dateTime")),
            "duration": card.get("duration"), "stops": card.get("layovers"),
            "kind": _kind(card.get("attributes"))}


def _plus_days(d, a):
    """Calendar days between local departure and local arrival dates."""
    from datetime import date as _d
    try:
        return (_d.fromisoformat(a[:10]) - _d.fromisoformat(d[:10])).days
    except Exception:
        return 0


def sk_flights(dep, arr, date, ret=None, *, currency=None, adults=1, limit=100,
               max_stops=None, hidden=True, interline=True, standard=True, children=0,
               fare_class=None):
    """Cheapest-first list of dicts. kind in {'hidden-city','interline','standard'}.
    Prices are the TOTAL for all travellers. fare_class: economy|premium|business|first."""
    currency = _cur(currency)
    args = {"origin": dep.upper(), "destination": arr.upper(), "departureDate": date,
            "limit": min(limit, 100), "sort": "price", "currency": currency.upper(),
            "adults": adults, "includeHiddenCity": hidden,
            "includeVirtualInterlining": interline, "includeStandard": standard}
    if children:
        args["children"] = int(children)
    if fare_class and fare_class != "economy":
        args["fareClass"] = {"premium_economy": "premium"}.get(fare_class, fare_class)
    if ret:
        args["returnDate"] = ret
    if max_stops is not None:
        # The server takes "none" | "one" | "many" (an int was rejected on 2026-12-09).
        max_stops = {"0": "none", "1": "one", "2": "many"}.get(str(max_stops), max_stops)
        if not isinstance(max_stops, str):
            max_stops = {0: "none", 1: "one"}.get(int(max_stops), "many")
        args["maxStops"] = max_stops
    sc = _call("sk_flights_search", args)
    pricing = sc.get("pricing") or {}
    rows = []
    for c in sc.get("flights") or []:
        p = c.get("price") or {}
        if p.get("amount") is None:
            continue
        row = {"price": p["amount"], "currency": p.get("currency"), "usd": p.get("usdAmount"),
               "approx_fx": bool(pricing.get("approximate")), **_leg(c),
               "book_url": c.get("deepLink"), "id": c.get("id"),
               # return search: "from" = starting price of the airline's own round trip (return flight
               # picked on Skiplagged); "separate_tickets" = both directions named, two tickets
               "basis": c.get("priceBasis")}
        if c.get("returnFlight"):
            row["return"] = _leg(c["returnFlight"])
            if row["return"]["kind"] != "standard" and row["kind"] == "standard":
                row["kind"] = row["return"]["kind"]
        rows.append(row)
    rows.sort(key=lambda r: r["price"])
    return {"rows": rows, "search_url": sc.get("searchUrl"), "pricing": pricing,
            "total": (sc.get("pagination") or {}).get("totalAvailable")}


def sk_legs(deeplink):
    """Flight legs [(flight, from, dep_iso, to, arr_iso), ...] decoded from a Skiplagged deepLink."""
    import re
    import urllib.parse
    m = re.search(r'"legs":(\[\[.*?\]\])', urllib.parse.unquote(deeplink or ""))
    try:
        return [tuple(x[:5]) for x in json.loads(m.group(1))] if m else []
    except ValueError:
        return []


def sk_hubs(dep, arr, date, *, currency=None, limit=40):
    """Connection airports used by Skiplagged's cheapest non-hidden itineraries, cheapest first.
    Feeds split_tickets.py: Google only suggests hubs its own packaged fares use, so it never
    tries a hub like BKI or KIX that only a low-cost self-transfer passes through."""
    currency = _cur(currency)
    r = sk_flights(dep, arr, date, currency=currency, limit=limit, hidden=False)
    hubs = []
    for row in r["rows"]:
        for leg in sk_legs(row.get("book_url"))[:-1]:
            h = leg[3]
            if h not in hubs and h not in (dep.upper(), arr.upper()):
                hubs.append(h)
    return hubs


def sk_calendar(dep, arr, date, ret=None, *, currency=None, adults=1, min_nights=1):
    """[(depart, return|None, price), ...] cheapest first.

    No ret: ONE-WAY cheapest fare per departure day (~+/-30 days).
    With ret: DEPARTURE STAYS FIXED and the RETURN DATE varies (verified 2026-11-05;
    Skiplagged's own tool text claims "fixed trip length" - that is wrong). Same-day
    returns appear; rows under min_nights are dropped.
    """
    currency = _cur(currency)
    tool = "sk_flex_return_calendar" if ret else "sk_flex_departure_calendar"
    args = {"origin": dep.upper(), "destination": arr.upper(), "departureDate": date,
            "sort": "price", "currency": currency.upper(), "adults": adults}
    if ret:
        args["returnDate"] = ret
    sc = _call(tool, args)
    pts = (sc.get("chart") or {}).get("points") or []
    from datetime import date as _d
    out = []
    for p in pts:
        if p.get("price") is None:
            continue
        d, r = p.get("departure"), p.get("return")
        if r and min_nights and (_d.fromisoformat(r) - _d.fromisoformat(d)).days < min_nights:
            continue
        out.append((d, r, p["price"]))
    out.sort(key=lambda x: x[2])
    return {"points": out, "search_url": sc.get("searchUrl"),
            "currency": (sc.get("chart") or {}).get("currency")}


def sk_anywhere(origin, date, ret=None, *, currency=None, adults=1):
    """Cheapest destinations from origin in ONE call (vs discover.py's 8-20 Google queries).
    [{'dest','city','region','price','usd','kind','book_url'}] cheapest first."""
    currency = _cur(currency)
    args = {"from": origin.upper(), "depart": date, "currency": currency.upper(), "adults": adults}
    if ret:
        args["return"] = ret
    sc = _call("sk_destinations_anywhere", args)
    out = []
    for c in sc.get("results") or []:
        p, d = c.get("price") or {}, c.get("destination") or {}
        if p.get("amount") is None:
            continue
        out.append({"dest": d.get("airport"), "city": d.get("city"), "region": d.get("region"),
                    "price": p["amount"], "currency": p.get("currency"), "usd": p.get("usdAmount"),
                    "kind": (c.get("flightType") or "").lower(), "book_url": c.get("deepLink")})
    out.sort(key=lambda r: r["price"])
    return {"rows": out, "pricing": sc.get("pricing") or {}, "search_url": sc.get("searchUrl")}


_TAG = {"hidden-city": "🫥HIDDEN", "interline": "🔀SELF-XFER", "standard": ""}


def _text(v):
    """Skiplagged fields can be a list or missing."""
    return "/".join(map(str, v)) if isinstance(v, list) else str(v if v is not None else "?")


def _main(argv):
    import argparse
    ap = argparse.ArgumentParser(description="Skiplagged fares (hidden-city, interline, flex).")
    ap.add_argument("mode", choices=["flights", "calendar", "anywhere"])
    ap.add_argument("dep"); ap.add_argument("arr", help="destination (anywhere mode: the DATE)")
    ap.add_argument("date", nargs="?", default=None)
    ap.add_argument("ret", nargs="?", default=None)
    ap.add_argument("--max-price", type=float, default=None)
    ap.add_argument("--currency", default=None, help="default: your settings (settings.py)")
    ap.add_argument("--adults", type=int, default=None, help="default: your settings")
    ap.add_argument("--children", type=int, default=None, help="default: your settings (flights mode only)")
    ap.add_argument("--cabin", default=None, choices=["economy", "premium", "business", "first"],
                    help="default: your settings (flights mode only; the other modes show economy)")
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--max-stops", default=None, choices=["0", "1", "2", "none", "one", "many"],
                    help="0/none = nonstop, 1/one = up to 1 stop, 2/many = any")
    ap.add_argument("--hidden-only", action="store_true")
    ap.add_argument("--no-hidden", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = __import__("settings").fill_party(ap.parse_args(argv))
    a.currency = _cur(a.currency)
    if a.mode == "anywhere":  # anywhere ORIGIN DATE [RET]
        a.ret, a.date, a.arr = a.date, a.arr, None
    elif not a.date:
        ap.error("DATE is required")
    check_dates(a.date, a.ret)
    check_party(a.adults, a.children)
    for spec in (a.dep, a.arr):
        if spec is not None:
            airports(spec)
    if a.mode != "flights" and a.cabin != "economy":
        print(f"⚠️ {a.mode} mode shows economy fares, not {a.cabin}", file=sys.stderr)
    try:
        if a.mode == "anywhere":
            r = sk_anywhere(a.dep, a.date, a.ret, currency=a.currency, adults=a.adults)
            rows = [x for x in r["rows"] if a.max_price is None or x["price"] <= a.max_price]
            if a.json:
                print(json.dumps({**r, "rows": rows[:a.top]}, ensure_ascii=False)); return 0
            fx = " (approx FX from USD)" if r["pricing"].get("approximate") else ""
            print(f"Skiplagged anywhere from {a.dep} on {a.date}{' / ' + a.ret if a.ret else ''}"
                  f" - {len(rows)} destinations, cheapest first{fx}")
            for i, x in enumerate(rows[:a.top], 1):
                tag = "" if x["kind"] in ("", "standard") else f"  [{x['kind']}]"
                print(f"{i:>2} {x['currency']} {x['price']:>7,.0f}  {x['dest']}  {x['city']}, "
                      f"{x['region']}{tag}")
                print(f"     book: {x['book_url']}")
            print("Then price the shortlist on Google: flight_prices.py / discover.py --dests ...")
            return 0
        if a.mode == "calendar":
            r = sk_calendar(a.dep, a.arr, a.date, a.ret, currency=a.currency, adults=a.adults)
            if a.json:
                print(json.dumps(r, ensure_ascii=False)); return 0
            what = ("round-trip, DEPARTURE FIXED, return date varies" if a.ret
                    else "one-way, cheapest per departure day")
            print(f"Skiplagged flex calendar {a.dep}->{a.arr} - {what} "
                  f"({r['currency']}, approx FX; cheapest first)")
            for d, rt, p in r["points"][:a.top]:
                print(f"  {d}{'  ->  ' + rt if rt else ''}   {r['currency']} {p:,.0f}")
            print(f"open: {r['search_url']}")
            return 0
        r = sk_flights(a.dep, a.arr, a.date, a.ret, currency=a.currency, adults=a.adults, children=a.children,
                       fare_class=a.cabin, max_stops=a.max_stops, hidden=not a.no_hidden,
                       standard=not a.hidden_only, interline=not a.hidden_only)
    except SkiplaggedError as e:
        print(f"SKIPLAGGED ERROR: {e}", file=sys.stderr if a.json else sys.stdout); return 2
    rows = r["rows"]
    if a.hidden_only:
        rows = [x for x in rows if x["kind"] == "hidden-city"]
    if a.json:
        print(json.dumps({**r, "rows": rows[:a.top]}, ensure_ascii=False)); return 0
    if not rows:
        print("Skiplagged returned no priced rows for that filter."); return 1
    p = r["pricing"]
    fx = (f"  [approx: Skiplagged converts from USD at {p.get('rate')}]"
          if p.get("approximate") else "")
    print(f"Skiplagged {a.dep}->{a.arr} {a.date}{' / ' + a.ret if a.ret else ''}  "
          f"({len(rows)} rows of {r['total']}){fx}")
    for i, x in enumerate(rows[:a.top], 1):
        arr = x["arrive"] + (f"+{x['plus_days']}" if x["plus_days"] else "")
        print(f"{i:>2} {x['currency']} {x['price']:>8,.0f}  {x['stops']}st {_text(x['duration']):>8} "
              f"{x['depart']}->{arr:<8} {_text(x['airlines'])[:34]:<34} {_TAG[x['kind']]}")
        print(f"     book: {x['book_url']}")
    kinds = {x["kind"] for x in rows[:a.top]}
    if "hidden-city" in kinds:
        print("\n⚠️ " + HIDDEN_CITY_RULES)
    if "interline" in kinds:
        print("⚠️ " + INTERLINE_RULES)
    return 0


if __name__ == "__main__":
    raise SystemExit(run_cli(_main))
