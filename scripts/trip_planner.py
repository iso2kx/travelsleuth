#!/usr/bin/env python
"""trip_planner.py — one command to price a whole multi-stop trip: flights + hotels.

Give it a home airport and an ordered list of stops (city + check-in/out dates +
that city's airport). It chains the flights between consecutive stops (home -> stop1
-> stop2 -> ... -> home) and prices each stop's hotel, then prints a per-leg
breakdown plus a grand total. Uses the cached fares()/best_hotels() under the hood,
so re-runs while you tweak the plan are instant.

CLI (each stop = CITY:AIRPORT:CHECKIN:CHECKOUT):
    python trip_planner.py FRA \
        Lisbon:LIS:2027-04-14:2027-04-17 \
        Porto:OPO:2027-04-17:2027-04-20 \
        --currency EUR

Flights: FRA->LIS (Apr14), LIS->OPO (Apr17), OPO->FRA (Apr20 = last checkout).
Hotels: one per stop for its date span.

Notes:
- Hotel prices are the lowest list prices of Wego, Skiplagged and Trivago for the stay
  (best_hotels.py, about a minute per stop), a price with tax before one without. They are
  ballparks: fees that you pay at the hotel can be missing, and the lowest price can be a dorm bed
  (the output says so). For the stops you'll actually book, re-check with hotel_verify.py.
- Flight legs are one-way cheapest each; --max-hours caps absurd routings.
- Flights and hotels are totals for your party (--adults/--children/--cabin, else settings.py). Hotels
  also use the children's ages (--ages or settings children_ages) and --rooms.
- When a leg or a hotel has no price, the total is marked INCOMPLETE, names what is missing, and the
  exit code is 2.
"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import (fix_path, normalize_currency, fx_note, airports, check_dates, InputError,  # noqa: E402
                     SearchBackendError, require, run_cli)
fix_path()
require("fli")

import best_hotels as BH  # noqa: E402
from flight_prices import fares  # noqa: E402
from hotels import FEE_NOTE  # noqa: E402


def hotel_run(city, ci, co, *, limit=3, children_ages=(), **kw):
    """-> (nights, lowest price of the stay, the `limit` cheapest hotels). Raises RuntimeError without a price."""
    r = BH.best_hotels(city, ci, co, children=len(children_ages), children_ages=children_ages, confirm=1, **kw)
    failed = {s: v["error"] for s, v in r["sources"].items() if not v["ok"]}
    if not r["rows"]:
        raise RuntimeError("; ".join(f"{s}: {e}" for s, e in failed.items()) or "no hotel passes the filters in your settings")
    rows = [{**m, "price": m["best"], "sources_failed": sorted(failed)} for m in BH.with_tax_first(r["rows"])[:limit]]
    return r["nights"], rows[0]["price"], rows


def _hm(minutes):
    if minutes is None:
        return "?"
    h, m = divmod(int(minutes), 60)
    return f"{h}h{m:02d}m"


def plan(home, stops, currency=None, max_hours=None, cache_ttl=3600, verify_hotels=False,
         port=None, rooms=1, children_ages=None, **party):
    """home = IATA str; stops = [(city, airport, checkin, checkout), ...]; party = adults, children, cabin
    for the flights. Returns dict with flight legs, hotel stays, and totals. "missing" names every leg or
    hotel without a price; "grand_total" is None unless "missing" is empty."""
    airports(home)
    for k, (city, apt, ci, co) in enumerate(stops):
        airports(apt)
        check_dates(ci, co, hotel=True)
        if k and ci < stops[k - 1][3]:
            raise InputError(f"{city}: check-in {ci} is before the check-out of the stop before it ({stops[k - 1][3]})")
    import settings as S
    currency = normalize_currency(S.cur(currency))
    flights, late = [], []
    # build the airport+date chain: home -> each stop airport on its checkin -> home on last checkout
    seq = [home] + [s[1] for s in stops] + [home]
    dates = [stops[0][2]] + [s[2] for s in stops[1:]] + [stops[-1][3]]
    for i in range(len(seq) - 1):
        dep, arr, d = seq[i], seq[i + 1], dates[i]
        err = None
        try:
            rows = fares(dep, arr, d, currency=currency, max_hours=max_hours, cache_ttl=cache_ttl, **party)
        except SearchBackendError as e:  # one leg that fails must not lose the rest of the plan
            rows, err = [], str(e)[:200]
        best = rows[0] if rows else None
        if best and best.get("plus_days") and i < len(stops):
            # the hotel is booked from the departure day, so the first night(s) would be paid but not used
            late.append(f"the flight {dep}→{arr} on {d} lands {best['plus_days']} day(s) later, at {best['arrive']}: "
                        f"move the check-in in {stops[i][0]} ({d}) or choose another flight")
        flights.append({"dep": dep, "arr": arr, "date": d, "best": best, "error": err})

    hotels = []
    child_ages = tuple(children_ages or ())
    if (party.get("children") or 0) and len(child_ages) < party["children"]:
        raise InputError(f"hotel pricing needs an age for every child: got {len(child_ages)} "
                         f"for {party['children']} (set children_ages in settings.py or pass --ages)")
    for city, apt, ci, co in stops:
        err, nights = None, check_dates(ci, co, hotel=True)
        source = "hotel_verify" if verify_hotels else "best_hotels"
        try:
            if verify_hotels:
                import hotel_verify as HV
                ver = HV.verify(city, ci, co, currency=currency, adults=party.get("adults") or 1,
                                rooms=rooms, children=party.get("children") or 0,
                                children_ages=child_ages[:party.get("children") or 0], port=port,
                                cache_ttl=cache_ttl)
                rows = ver.get("hotels") or []
                lowest = min((HV._payable(r) for r in rows), default=None)
            else:
                nights, lowest, rows = hotel_run(city, ci, co, currency=currency, limit=3,
                                                cache_ttl=cache_ttl, adults=party.get("adults") or 1, rooms=rooms,
                                                children_ages=child_ages[:party.get("children") or 0])
        except (RuntimeError, ValueError) as e:
            lowest, rows, err = None, [], str(e)[:200]
        hotels.append({"city": city, "checkin": ci, "checkout": co, "nights": nights,
                       "lowest": lowest, "picks": rows, "error": err, "source": source})

    flight_total = sum(f["best"]["price"] for f in flights if f["best"])
    hotel_total = sum(h["lowest"] for h in hotels if h["lowest"])
    missing = ([f"flight {f['dep']}→{f['arr']} {f['date']}" for f in flights if not f["best"]]
               + [f"hotel in {h['city']}" for h in hotels if not h["lowest"]])
    return {"home": home, "currency": currency, "flights": flights, "hotels": hotels, "party": party,
            "flight_total": flight_total, "hotel_total": hotel_total, "missing": missing,
            "priced_so_far": flight_total + hotel_total, "hotels_verified": bool(verify_hotels),
            "adults_applied_to_hotels": True, "warnings": late,
            "grand_total": None if missing else flight_total + hotel_total}


def _main(argv):
    import argparse
    ap = argparse.ArgumentParser(description="Price a whole multi-stop trip: flights + hotels.")
    ap.add_argument("home", help="home airport IATA, e.g. FRA")
    ap.add_argument("stops", nargs="+", help="each stop as CITY:AIRPORT:CHECKIN:CHECKOUT")
    ap.add_argument("--currency", default=None, help="default: your settings.py currency")
    ap.add_argument("--max-hours", type=int, default=None)
    ap.add_argument("--adults", type=int, default=None, help="for the flights; default: your settings")
    ap.add_argument("--children", type=int, default=None, help="for the flights; default: your settings")
    ap.add_argument("--cabin", default=None, choices=["economy", "premium", "business", "first"], help="default: your settings")
    ap.add_argument("--no-cache", action="store_true")
    ap.add_argument("--verify-hotels", action="store_true",
                    help="live room check per stop with hotel_verify.py (needs a browser; ask before use)")
    ap.add_argument("--port", type=int, default=None, help="browser debugging port for --verify-hotels")
    ap.add_argument("--rooms", type=int, default=None, help="hotel rooms; default: your settings")
    ap.add_argument("--ages", help="children's ages, comma-separated (hotel occupancy)")
    ap.add_argument("--json", action="store_true", help="machine-readable output on stdout")
    import settings as S
    a = S.fill_party(ap.parse_args(argv))
    cur = normalize_currency(S.cur(a.currency))
    stops = []
    for s in a.stops:
        parts = s.split(":")
        if len(parts) != 4:
            raise InputError(f"bad stop {s!r}: expected CITY:AIRPORT:CHECKIN:CHECKOUT")
        stops.append(tuple(parts))
    ages = S._coerce("children_ages", a.ages) if a.ages else S.get("children_ages")
    res = plan(a.home, stops, currency=cur, max_hours=a.max_hours,
               cache_ttl=0 if a.no_cache else 3600, adults=a.adults, children=a.children, cabin=a.cabin,
               verify_hotels=a.verify_hotels, port=a.port, rooms=a.rooms or S.get("rooms"), children_ages=ages)
    if a.json:
        import json
        print(json.dumps(res, ensure_ascii=False, default=str))
        return 2 if res["missing"] else 0

    who = f"{a.adults} adult(s)" + (f" + {a.children} child(ren)" if a.children else "")
    print(f"\n=== TRIP PLAN from {a.home}  ({cur}; flights for {who}, {a.cabin}) ===")
    print(fx_note(cur))

    print("\n✈️  FLIGHTS")
    for f in res["flights"]:
        b = f["best"]
        if not b:
            print(f"  {f['dep']}→{f['arr']} {f['date']}:  NOT PRICED: {f['error'] or 'Google lists no fare'}")
            continue
        arr = b["arrive"] + (f"+{b['plus_days']}" if b.get("plus_days") else "")
        print(f"  {f['dep']}→{f['arr']} {f['date']}:  {cur} {int(b['price']):>5}  "
              f"{b['stops']}stop {_hm(b['dur_min'])}  {b['depart']}→{arr}  {b['airlines']}")
    print(f"  flights subtotal: {cur} {int(res['flight_total'])}")

    for w in res["warnings"]:
        print(f"  ⚠️ {w}")

    print("\n🏨 HOTELS (live rooms via hotel_verify.py)" if a.verify_hotels else
          "\n🏨 HOTELS (lowest list price of Wego, Skiplagged and Trivago — verify before booking)")
    for h in res["hotels"]:
        if not h["lowest"]:
            print(f"  {h['city']} {h['checkin']}→{h['checkout']} ({h['nights']}nt):  NOT PRICED: {h['error'] or 'no result, retry'}")
            continue
        per = h["lowest"] / h["nights"]
        pick = h["picks"][0] if h["picks"] else {}
        notes = (["SHARED ROOM (dorm/capsule)"] if pick.get("room_kind") == "shared" else []) + (
            ["TAX NOT INCLUDED"] if pick.get("tax_known") is False else []) + (
            [f"no answer from {', '.join(pick['sources_failed'])}"] if pick.get("sources_failed") else [])
        top = pick.get("name", "")[:34] + (f"  [{'; '.join(notes)}]" if notes else "")
        print(f"  {h['city']:<8} {h['checkin']}→{h['checkout']} ({h['nights']}nt):  "
              f"{cur} {int(h['lowest']):>4} ({int(per)}/nt)  e.g. {top}")
    print(f"  hotels subtotal: {cur} {int(res['hotel_total'])}")

    parts = f"(flights {int(res['flight_total'])} + hotels {int(res['hotel_total'])})"
    if res["missing"]:
        print(f"\n⚠️ TOTAL INCOMPLETE: {cur} {int(res['priced_so_far'])} so far {parts}. "
              f"NOT included: {', '.join(res['missing'])}")
    else:
        print(f"\n💰 GRAND TOTAL: {cur} {int(res['grand_total'])}  {parts}")
    if a.verify_hotels:
        print("   ✓ hotel prices were checked live at the booking sites; re-check the room terms before paying.")
    else:
        print("   ⚠️ hotels are ballpark 'from' rates; re-verify the ones you'll book with "
              "hotel_verify.py (live rooms).\n   " + FEE_NOTE)
    return 2 if res["missing"] else 0


if __name__ == "__main__":
    raise SystemExit(run_cli(_main))
