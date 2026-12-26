#!/usr/bin/env python
"""Kiwi.com fares WITH BAGGAGE via Kiwi's PUBLIC MCP server (keyless, no account).

Why Kiwi: it prices checked bags INTO each fare (Google often ignores bags on
low-cost routes), it prices children exactly (not as an adult estimate), it
names BOTH directions of a return trip, and it searches a date range in one call.
Tested 2026-12-11: low-cost bag fees about US$44-58 on a short-haul route; a return
search for 2 adults + 1 child with 3 bags took 3.7 s; a +/-3 day window 5.2 s.

Limits: 15 itineraries per search (cheapest first). Prices are often 5-12% above
Google for the same flight. Kiwi also sells self-transfer combos (its own
"Kiwi.com Guarantee"); self_transfer=False drops them.

CLI:
    python kiwi.py LHR BCN 2027-04-14 --bags 1                     # bag fee per flight
    python kiwi.py JFK LHR 2027-03-10 2027-03-17 --adults 2 --children 1 --bags 1
    python kiwi.py JFK LHR 2027-03-10 --flex 3                     # cheapest day within +/-3
    python kiwi.py LHR BCN 2027-04-14 --json
Library:
    from kiwi import kiwi_flights, bag_fees
"""
import json
import sys

sys.path.insert(0, __import__("os").path.dirname(__import__("os").path.abspath(__file__)))
from settings import cur as _cur  # noqa: E402
from _common import airports, check_dates, check_party, run_cli  # noqa: E402
from _mcp import McpClient, McpError, flight_key  # noqa: E402

URL = "https://mcp.kiwi.com"
CABIN = {"economy": "M", "premium": "W", "premium_economy": "W", "business": "C", "first": "F"}
SEP = "|"
_client = [None]


def _c():
    if _client[0] is None:
        _client[0] = McpClient(URL, min_gap=2.0, timeout=120)
    return _client[0]


def _seg_key(s):
    n = str(s.get("flightNumber", ""))
    carrier = str(s.get("carrier", ""))
    return flight_key(n if n.upper().startswith(carrier.upper()) else carrier + n)


def _dmy(iso):
    y, m, d = iso.split("-")
    return f"{d}/{m}/{y}"


def kiwi_flights(dep, arr, date, ret=None, *, currency=None, bags=0, hand_bags=None, adults=1, children=0,
                 cabin=None, self_transfer=True, max_stops=None, flex=0, ret_flex=0, nights=None):
    """Cheapest-first rows. `bags` = checked bags per traveller (0-2), priced INTO each fare
    for every adult AND child. Prices are totals for the whole party."""
    currency = _cur(currency)
    check_dates(date, ret)
    check_party(adults, children)
    airports(dep), airports(arr)
    args = {"flyFrom": dep.upper(), "flyTo": arr.upper(), "departureDate": _dmy(date),
            "currency": currency, "sort": "price", "adults": adults, "children": children,
            "allow_self_transfer": bool(self_transfer)}
    if nights is not None and flex:
        # date window with a FIXED trip length: depart in [date-flex, date+flex], stay exactly `nights`
        from datetime import date as _d, timedelta
        d0 = _d.fromisoformat(date)
        args["departureDate"] = _dmy((d0 - timedelta(days=flex)).isoformat())
        args["departureDateTo"] = _dmy((d0 + timedelta(days=flex)).isoformat())
        args["nights_in_dst_from"] = args["nights_in_dst_to"] = int(nights)
        ret = ret_flex = flex = None
    if ret:
        args["returnDate"] = _dmy(ret)
    if flex:
        args["departureDateFlexDays"] = int(flex)
    if ret and ret_flex:
        args["returnDateFlexDays"] = int(ret_flex)
    if cabin and CABIN.get(cabin) and cabin != "economy":
        args["cabinClass"] = CABIN[cabin]
    if bags:
        args["adults_hold_bags"] = [int(bags)] * adults
        if children:
            args["children_hold_bags"] = [int(bags)] * children
    if hand_bags is not None:
        args["adults_hand_bags"] = [int(hand_bags)] * adults
        if children:
            args["children_hand_bags"] = [int(hand_bags)] * children
    if max_stops is not None:
        args["max_sector_stopovers"] = int(max_stops)
    sc = _c().call("search-flight", args)
    if sc.get("error"):
        raise McpError(f"kiwi: {sc['error']}")
    rows = []
    for it in sc.get("itineraries") or []:
        if it.get("price") is None:
            continue
        ob = it.get("outbound") or {}
        ib = it.get("inbound") or {}
        segs, rsegs = ob.get("segments") or [], ib.get("segments") or []
        key = tuple(_seg_key(s) for s in segs)
        if rsegs:
            key += (SEP,) + tuple(_seg_key(s) for s in rsegs)
        rows.append({"key": key, "price": round(float(it["price"]), 2), "total": round(float(it["price"]), 2),
                     "currency": currency, "baggage": it.get("baggage") or {},
                     "stops": max(ob.get("stops") or 0, ib.get("stops") or 0),
                     "date": (ob.get("departureTime") or "")[:10],
                     "ret_date": (ib.get("departureTime") or "")[:10] or None,
                     "depart": (ob.get("departureTime") or "")[11:16],
                     "arrive": (ob.get("arrivalTime") or "")[11:16],
                     "plus_days": _plus(ob.get("departureTime"), ob.get("arrivalTime")),
                     "dur_min": round((it.get("totalDurationSeconds") or 0) / 60) or None,
                     "from": (ob.get("route") or [None])[0], "to": (ob.get("route") or [None])[-1],
                     "airline": "/".join(dict.fromkeys(s.get("carrierName") or s.get("carrier") for s in segs)),
                     "bags_included": int(bags or 0), "book_url": it.get("bookingUrl")})
    rows.sort(key=lambda r: r["price"])
    return rows


def _plus(a, b):
    try:
        from datetime import date
        return (date.fromisoformat(b[:10]) - date.fromisoformat(a[:10])).days
    except (TypeError, ValueError):
        return 0


def bag_fees(dep, arr, date, ret=None, *, bags=1, currency=None, adults=1, children=0, cabin=None):
    """{key: {"base", "with_bags", "fee", "baggage"}} for flights Kiwi returns in BOTH searches.
    Works for one-way and return trips; the fee covers every traveller and both directions."""
    currency = _cur(currency)
    kw = dict(currency=currency, adults=adults, children=children, cabin=cabin)
    from concurrent.futures import ThreadPoolExecutor
    # The two searches are independent: run them concurrently (the shared client paces the starts).
    with ThreadPoolExecutor(max_workers=2) as ex:
        f_base = ex.submit(kiwi_flights, dep, arr, date, ret, **kw)
        f_bags = ex.submit(kiwi_flights, dep, arr, date, ret, bags=bags, **kw)
        base_rows, bag_rows = f_base.result(), f_bags.result()
    base = {}
    for r in base_rows:
        base.setdefault(r["key"], r)
    out = {}
    for r in bag_rows:
        b = base.get(r["key"])
        if b and r["key"] not in out:
            out[r["key"]] = {"base": b["price"], "with_bags": r["price"],
                             "fee": round(r["price"] - b["price"], 2), "baggage": r["baggage"],
                             "airline": r["airline"], "book_url": r["book_url"]}
    return out


def _main(argv):
    import argparse
    ap = argparse.ArgumentParser(description="Kiwi fares with baggage (public MCP, keyless).")
    ap.add_argument("dep"); ap.add_argument("arr"); ap.add_argument("date")
    ap.add_argument("ret", nargs="?", default=None, help="return date (round trip)")
    ap.add_argument("--bags", type=int, default=0, help="checked bags per traveller; shows the fee per flight")
    ap.add_argument("--currency", default=None, help="default: your settings (settings.py)")
    ap.add_argument("--adults", type=int, default=None, help="default: your settings"); ap.add_argument("--children", type=int, default=None)
    ap.add_argument("--cabin", default=None, choices=["economy", "premium", "business", "first"])
    ap.add_argument("--flex", type=int, default=0, help="search +/- N days around the date (max 10)")
    ap.add_argument("--no-self-transfer", action="store_true")
    ap.add_argument("--top", type=int, default=15); ap.add_argument("--json", action="store_true")
    a = __import__("settings").fill_party(ap.parse_args(argv))
    a.currency = _cur(a.currency)
    pax = f"{a.adults} adult(s)" + (f" + {a.children} child(ren)" if a.children else "")
    try:
        if a.bags and not a.flex:
            fees = bag_fees(a.dep, a.arr, a.date, a.ret, bags=a.bags, currency=a.currency, adults=a.adults,
                            children=a.children, cabin=a.cabin)
            if a.json:
                print(json.dumps({" ".join(k): v for k, v in fees.items()}, ensure_ascii=False)); return 0
            print(f"{a.dep}->{a.arr} {a.date}{' / ' + a.ret if a.ret else ''}  Kiwi, {pax}, "
                  f"{a.bags} checked bag(s) each ({a.currency}, whole party)")
            for k, v in sorted(fees.items(), key=lambda kv: kv[1]["with_bags"])[:a.top]:
                print(f"  {' '.join(k):32} {v['base']:>7.0f} -> {v['with_bags']:>7.0f}  bag fee {v['fee']:>5.0f}  {v['airline']}")
            print("Fee = Kiwi's price with bags minus its price without. Add it to the Google fare "
                  "when booking with the airline; airline-site fees can differ a little.")
            return 0
        rows = kiwi_flights(a.dep, a.arr, a.date, a.ret, currency=a.currency, adults=a.adults, children=a.children,
                            cabin=a.cabin, bags=a.bags, self_transfer=not a.no_self_transfer, flex=a.flex,
                            ret_flex=a.flex if a.ret else 0)
    except McpError as e:
        print(f"KIWI ERROR: {e}", file=sys.stderr if a.json else sys.stdout); return 2
    if a.json:
        print(json.dumps(rows[:a.top], ensure_ascii=False, default=list)); return 0
    print(f"{a.dep}->{a.arr}  Kiwi, {pax}, {a.currency} for the whole party"
          + (f", {a.bags} checked bag(s) each INCLUDED" if a.bags else ""))
    for i, r in enumerate(rows[:a.top], 1):
        b = r["baggage"]
        when = r["date"] + (f"/{r['ret_date']}" if r["ret_date"] else "")
        print(f"{i:>2} {r['price']:>7.0f}  {when:21} {' '.join(r['key']):32} {r['depart']}-{r['arrive']}  "
              f"{r['stops']} stop  bags: {b.get('checkedBag', '?')} checked  {r['airline']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(run_cli(_main))
