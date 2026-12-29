#!/usr/bin/env python
"""discover.py — "where can I cheaply fly from X?" multi-destination scan.

Free, local multi-destination scan. Given ONE origin and
a date (one-way or round-trip), it prices a whole BASKET of candidate destinations
through the same `fli` engine as flight_prices.py and ranks them cheapest-first.
No API key, no token, no per-call fee. Built on the hardened fares() so the many
queries it fires self-pace (throttle + jittered backoff) instead of tripping
Google's rate limiter.

Use it for open-ended trip ideation:
    "I have a long weekend and EUR 400 — where can I go from Frankfurt?"

CLI:
    # scan a curated region preset, cheapest-first, under a budget
    python discover.py LHR 2027-07-15 --region europe --max-price 400 --currency GBP
    # round-trip (return date) — usually what you want for a getaway
    python discover.py LHR 2027-07-15 --return 2027-07-22 --region europe --max-price 600
    # your own destination list (IATA codes), nonstop only, sane trip length
    python discover.py LHR 2027-08-01 --dests BCN,LIS,FCO,ATH,CDG --nonstop --max-hours 5
    # combine presets, cap results, machine-readable
    python discover.py FRA 2027-07-15 --region asia,europe --top 15 --json

Library:
    from discover import discover
    rows = discover("LHR", "2027-07-15", dests=["BCN","LIS","ATH"], currency="GBP")
    # -> [{"dest","city","price","stops","dur_min","airlines","nonstop",...}, ...]
"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import (fix_path, normalize_currency, fx_note, airports, check_dates, InputError,  # noqa: E402
                     SearchBackendError, require, run_cli)

fix_path()
require("fli")

from flight_prices import fares, _hm  # noqa: E402  (reuses hardened engine)


# ---- curated destination presets (city -> IATA) ----------------------------
# Hand-picked popular leisure/hub airports per region. Unknown-to-fli codes are
# skipped at runtime, so it's safe to list generously. Override/extend with --dests.
REGIONS = {
    "asia": {
        "Bangkok": "BKK", "Bali": "DPS", "Kuala Lumpur": "KUL", "Jakarta": "CGK",
        "Ho Chi Minh": "SGN", "Hanoi": "HAN", "Phuket": "HKT", "Manila": "MNL",
        "Hong Kong": "HKG", "Taipei": "TPE", "Tokyo": "NRT", "Osaka": "KIX",
        "Seoul": "ICN", "Phnom Penh": "PNH", "Siem Reap": "REP", "Colombo": "CMB",
        "Cebu": "CEB", "Da Nang": "DAD", "Chiang Mai": "CNX", "Penang": "PEN",
    },
    "europe": {
        "London": "LHR", "Paris": "CDG", "Barcelona": "BCN", "Madrid": "MAD",
        "Rome": "FCO", "Milan": "MXP", "Amsterdam": "AMS", "Lisbon": "LIS",
        "Athens": "ATH", "Vienna": "VIE", "Prague": "PRG", "Berlin": "BER",
        "Zurich": "ZRH", "Copenhagen": "CPH", "Dublin": "DUB", "Istanbul": "IST",
        "Budapest": "BUD", "Munich": "MUC", "Frankfurt": "FRA", "Stockholm": "ARN",
    },
    "mideast": {
        "Dubai": "DXB", "Abu Dhabi": "AUH", "Doha": "DOH", "Istanbul": "IST",
        "Tel Aviv": "TLV", "Amman": "AMM", "Muscat": "MCT", "Riyadh": "RUH",
    },
    "namerica": {
        "New York": "JFK", "Los Angeles": "LAX", "San Francisco": "SFO",
        "Chicago": "ORD", "Miami": "MIA", "Toronto": "YYZ", "Vancouver": "YVR",
        "Seattle": "SEA", "Boston": "BOS", "Washington": "IAD", "Honolulu": "HNL",
        "Las Vegas": "LAS", "Mexico City": "MEX", "Cancun": "CUN",
    },
    "oceania": {
        "Sydney": "SYD", "Melbourne": "MEL", "Brisbane": "BNE", "Perth": "PER",
        "Auckland": "AKL", "Gold Coast": "OOL", "Adelaide": "ADL",
        "Christchurch": "CHC", "Nadi": "NAN",
    },
    "anz": {  # alias kept short for the common AU/NZ ask
        "Sydney": "SYD", "Melbourne": "MEL", "Brisbane": "BNE", "Perth": "PER",
        "Auckland": "AKL",
    },
}

# reverse lookup: IATA -> nicest city label we know, for pretty output
_CITY_BY_CODE = {}
for _grp in REGIONS.values():
    for _city, _code in _grp.items():
        _CITY_BY_CODE.setdefault(_code, _city)


def _resolve_dests(regions=None, dests=None):
    """Build an ordered {code: city} map from region presets and/or an explicit
    code list. De-dupes; explicit --dests win their label. Empty -> ValueError."""
    out = {}
    for r in (regions or []):
        r = r.strip().lower()
        grp = REGIONS.get(r)
        if not grp:
            raise ValueError(f"Unknown region '{r}'. Known: {', '.join(sorted(REGIONS))}")
        for city, code in grp.items():
            out.setdefault(code, city)
    for code in (dests or []):
        code = code.strip().upper()
        if code:
            out.setdefault(code, _CITY_BY_CODE.get(code, code))
    if not out:
        raise ValueError("No destinations: pass --region and/or --dests.")
    return out


def _prefilter_codes(origin, date, ret, currency, adults, codes, n):
    """One Skiplagged anywhere call -> the N cheapest of `codes` it prices, plus the dropped ones.
    Best-effort: on any error it returns the full list unchanged."""
    try:
        from skiplagged import sk_anywhere
        r = sk_anywhere(origin, date, ret, currency=currency, adults=adults)
        rank = {x.get("dest"): x.get("price") for x in r.get("rows") or [] if x.get("dest")}
    except Exception:
        return codes, []
    known = sorted((c for c in codes if c in rank), key=lambda c: rank[c])
    if not known:
        return codes, []
    keep = known[:max(1, int(n))]
    return keep, [c for c in codes if c not in keep]


def discover(origin, date, *, ret=None, regions=None, dests=None, currency=None,
             max_price=None, max_hours=None, nonstop=False, cabin="economy",
             adults=1, children=0, skip=None, cache_ttl=3600, on_progress=None, workers=None,
             prefilter=None):
    """Price each candidate destination from `origin` and return cheapest-first.

    Returns a list of dicts (one per destination that had a fare):
        dest, city, price, stops, dur_min, airlines, nonstop, depart, arrive,
        plus_days, book_url  (+ 'outbound'/'return' when ret is set)
    Destinations with no fare (thin route/over max_hours) are omitted. Destinations that could not be
    checked (Google fault, no network, unknown code) are listed in discover.failed as {code: reason}.
    `skip` is an iterable of codes to exclude (e.g. the origin itself, nearby dupes).
    `on_progress(i, total, code, result_or_none)` is called after each lookup.
    """
    currency = normalize_currency(currency)
    check_dates(date, ret)
    airports(origin)
    discover.failed = {}
    targets = _resolve_dests(regions, dests)
    skip = {s.strip().upper() for s in (skip or [])} | {origin.strip().upper()}
    codes = [c for c in targets if c not in skip]
    stops = "nonstop" if nonstop else None
    discover.prefiltered = []
    if prefilter:
        codes, discover.prefiltered = _prefilter_codes(origin, date, ret, currency, adults, codes, prefilter)

    results = []
    total = len(codes)

    def one(code):
        try:
            return code, fares(origin, code, date, ret=ret, currency=currency,
                               max_hours=max_hours, cabin=cabin, adults=adults,
                               children=children, stops=stops, cache_ttl=cache_ttl,
                               page_cheapest_only=True, quick=True), None
        except (SearchBackendError, InputError) as e:
            return code, [], str(e)[:160]

    if workers is None:
        try:
            workers = int(os.environ.get("FTP_DISCOVER_WORKERS") or 3)
        except ValueError:
            workers = 3
    workers = max(1, min(int(workers), total or 1))
    if workers > 1 and total > 1:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=workers) as ex:
            priced = list(ex.map(one, codes))  # keeps input order; the shared throttle paces requests
    else:
        priced = [one(c) for c in codes]

    for i, (code, rows, err) in enumerate(priced, 1):
        row = None
        if err is not None:
            discover.failed[code] = err
        if rows:
            best = rows[0]
            if ret:
                ob = best.get("outbound") or {}
                row = {
                    "dest": code, "city": targets[code], "price": best["price"],
                    "dur_min": best.get("dur_min"),
                    "stops": ob.get("stops"), "airlines": ob.get("airlines", "?"),
                    "nonstop": ob.get("stops") == 0,
                    "depart": ob.get("depart", ""), "arrive": ob.get("arrive", ""),
                    "plus_days": ob.get("plus_days", 0),
                    "outbound": ob, "return": best.get("return"),
                    "book_url": best.get("book_url"),
                }
            else:
                row = {
                    "dest": code, "city": targets[code], "price": best["price"],
                    "stops": best.get("stops"), "dur_min": best.get("dur_min"),
                    "airlines": best.get("airlines", "?"),
                    "nonstop": best.get("stops") == 0,
                    "depart": best.get("depart", ""), "arrive": best.get("arrive", ""),
                    "plus_days": best.get("plus_days", 0),
                    "book_url": best.get("book_url"),
                }
            row["partial"] = best.get("source") == "page" and not best.get("browser")
            if max_price is not None and row["price"] > max_price:
                row = None
        if on_progress:
            on_progress(i, total, code, row)
        if row:
            results.append(row)

    results.sort(key=lambda x: x["price"])
    return results


def _main(argv):
    import argparse
    import json
    ap = argparse.ArgumentParser(
        description="Discover the cheapest destinations from an origin (free, via fli).")
    ap.add_argument("origin", help="origin IATA, e.g. FRA")
    ap.add_argument("date", help="outbound date YYYY-MM-DD")
    ap.add_argument("--return", dest="ret", default=None, metavar="YYYY-MM-DD",
                    help="return date -> price round-trips (recommended for getaways)")
    ap.add_argument("--region", default=None,
                    help="comma list of presets: " + ",".join(sorted(REGIONS)))
    ap.add_argument("--dests", default=None,
                    help="comma list of destination IATA codes (adds to / instead of --region)")
    ap.add_argument("--max-price", type=float, default=None, help="hide fares above this")
    ap.add_argument("--max-hours", type=int, default=None, help="cap itinerary duration")
    ap.add_argument("--nonstop", action="store_true")
    ap.add_argument("--cabin", default=None,
                    choices=["economy", "premium", "business", "first"], help="default: your settings")
    ap.add_argument("--adults", type=int, default=None, help="default: your settings")
    ap.add_argument("--children", type=int, default=None, help="default: your settings")
    ap.add_argument("--skip", default=None, help="comma list of codes to exclude")
    ap.add_argument("--prefilter", type=int, default=None, metavar="N",
                    help="one Skiplagged anywhere call keeps only the N cheapest candidates (faster; "
                         "may skip a destination Skiplagged does not list)")
    ap.add_argument("--top", type=int, default=20, help="max rows to show")
    ap.add_argument("--currency", default=None, help="default: your settings (settings.py)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-cache", action="store_true")
    ap.add_argument("--quiet", action="store_true", help="suppress live progress to stderr")
    a = __import__("settings").fill_party(ap.parse_args(argv))

    cur = normalize_currency(a.currency)
    regions = a.region.split(",") if a.region else None
    dests = a.dests.split(",") if a.dests else None
    skip = a.skip.split(",") if a.skip else None

    try:
        targets = _resolve_dests(regions, dests)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    skipped = {s.strip().upper() for s in skip or []} | {a.origin.strip().upper()}
    n = len([c for c in targets if c.upper() not in skipped])

    def progress(i, total, code, row):
        if a.quiet or a.json:
            return
        tag = f"{cur} {int(row['price'])}" if row else "NOT CHECKED" if code in discover.failed else "—"
        print(f"  [{i:>2}/{total}] {code:<4} {tag}", file=sys.stderr, flush=True)

    if not (a.quiet or a.json):
        rt = f" / back {a.ret}" if a.ret else ""
        print(f"Scanning {n} destinations from {a.origin}  (out {a.date}{rt}, {cur})…",
              file=sys.stderr, flush=True)

    rows = discover(
        a.origin, a.date, ret=a.ret, regions=regions, dests=dests, currency=cur,
        max_price=a.max_price, max_hours=a.max_hours, nonstop=a.nonstop,
        cabin=a.cabin, adults=a.adults, children=a.children, skip=skip,
        cache_ttl=0 if a.no_cache else 3600, on_progress=progress, prefilter=a.prefilter,
    )

    failed = discover.failed
    if a.json:
        print(json.dumps({
            "failed": failed, "origin": a.origin, "date": a.date, "ret": a.ret, "currency": cur,
            "scanned": n, "found": len(rows), "prefiltered": discover.prefiltered,
            "results": rows[:a.top],
        }, ensure_ascii=False))
        return 0 if rows else 2 if failed else 1

    if discover.prefiltered:
        print(f"ℹ️ --prefilter skipped {len(discover.prefiltered)} candidate(s) "
              f"({', '.join(discover.prefiltered)}); run without --prefilter for a full scan")
    if failed:
        print(f"\n⚠️ {len(failed)} of {n} destinations could NOT be checked (not the same as no flights): "
              f"{', '.join(failed)}. First error: {next(iter(failed.values()))}")
    if not rows and failed:
        return 2
    if not rows:
        print("\nNo fares found (raise --max-price, widen --max-hours, or try "
              "other dates).")
        return 1

    rt = f"  (round-trip, back {a.ret})" if a.ret else "  (one-way)"
    print(f"\nCheapest from {a.origin}{rt} — {len(rows)} of {n} scanned, {cur}")
    print(f"{'#':>2} {'PRICE':>9}  {'DEST':<4} {'STOP':>4} {'DURATION':>8}  {'CITY':<14} AIRLINE")
    for i, r in enumerate(rows[:a.top], 1):
        ns = "NS" if r["nonstop"] else f"{r['stops']}"
        print(f"{i:>2} {cur+' '+str(int(r['price'])):>9}  {r['dest']:<4} {ns:>4} "
              f"{_hm(r['dur_min']):>8}  {r['city'][:14]:<14} {r['airlines']}")
    if any(r["partial"] for r in rows):
        print("ℹ️ Read from Google's thin results page, which lists fewer flights: a cheaper fare may be missing")
    print(f"\n{fx_note(cur)}  Booking links per dest via flight_prices --detail / the row's book_url.")
    print(f"top pick: {rows[0]['city']} ({rows[0]['dest']}) {cur} {int(rows[0]['price'])}  {rows[0]['book_url']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(run_cli(_main))
