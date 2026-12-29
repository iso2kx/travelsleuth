#!/usr/bin/env python
"""Split-ticket search: build itineraries from SEPARATELY priced one-way tickets.

Two modes (algorithm borrowed from viajante/split.py, MIT):
  hub  (one-way query)  : origin->HUB on ticket 1 + HUB->destination on ticket 2
                           (self-transfer). Hubs = the connection airports of Skiplagged's
                           cheapest self-transfer fares, interleaved with the layover airports
                           Google's own packaged itineraries use (--hub-source), and/or --via.
                           Skiplagged hubs also try the next-day second leg and allow 1 stop
                           after the hub. Every price shown is still a live Google quote.
  mixed (round-trip)    : cheapest outbound one-way + cheapest return one-way,
                           compared with the packaged round-trip.

Every part is a real live quote (flight_prices.fares). Nothing is estimated.
Connection gap = hub-local departure - hub-local arrival (same airport, so no
timezone maths). Pairs below --min-connection hours are rejected, never shown.

CLI:
    python split_tickets.py LHR BKK 2027-01-12 --currency GBP
    python split_tickets.py JFK BKK 2027-01-12 --via LHR,DXB,IST --overnight
    python split_tickets.py LHR BKK 2027-01-12 2027-01-19 --currency GBP   # mixed one-ways
Flags: --hubs N (auto hubs, default 3, max 5) · --min-connection H (default 3.0)
       --max-connection H (default 24; longer = a stopover, 0 = no cap)
       --leg-stops nonstop|1 (default nonstop) · --overnight (also try hub->dest on the day after landing)
       --top N · --json
Cost: 2 searches per hub (up to 4 when flights land a day later or with --overnight) + 1 packaged baseline. More than 3 hubs
takes over a minute: each live call is throttled to ~3.5 s.
"""
import json
import sys
from collections import Counter
from datetime import datetime, timedelta

sys.path.insert(0, __import__("os").path.dirname(__import__("os").path.abspath(__file__)))
from settings import cur as _cur  # noqa: E402
from _common import normalize_currency, SearchBackendError, InputError, airports, check_dates, require, run_cli  # noqa: E402
require("fli")
from flight_prices import fares, _hm  # noqa: E402

SELF_TRANSFER_WARNING = (
    "SEPARATE TICKETS: a missed connection is NOT protected or rebooked by either airline; "
    "collect + re-check bags at the hub; you may need to clear immigration/transit visa "
    "rules at the hub; LCC bag fees apply per ticket.")
MIXED_WARNING = ("Two separate one-way tickets: changing or cancelling one does not change "
                 "the other; check bags/fare rules on each.")
MAX_HUBS = 5
LEG_TOP = 10


def layover_hubs(rows, origin, dest):
    seen = Counter()
    for r in rows:
        seen.update({L["airport"] for L in r.get("layovers") or []} - {origin, dest})
    return [c for c, _ in sorted(seen.items(), key=lambda kv: (-kv[1], kv[0]))]


def _dt(iso):
    return datetime.fromisoformat(iso) if iso else None


def _safe_fares(*a, **kw):
    try:
        return fares(*a, **kw), None
    except SearchBackendError as e:
        return [], f"BACKEND_FAULT ({e.name})"


def _codes(spec):
    return airports(spec)


def _leg_fares(*a, **kw):
    """_safe_fares for a hub leg: a hub that Google does not know is skipped, not fatal."""
    try:
        return _safe_fares(*a, quick=True, **kw)  # many hubs: the fast list
    except InputError as e:
        return [], str(e)


def _part(role, r, dep, arr, date):
    return {"role": role, "from": dep, "to": arr, "date": date, "price": r["price"],
            "airlines": r["airlines"], "depart": r["depart"], "arrive": r["arrive"],
            "plus_days": r["plus_days"], "stops": r["stops"], "dur_min": r["dur_min"],
            "flight_numbers": r.get("flight_numbers"), "book_url": r["book_url"]}


def split_hub(dep, arr, date, *, currency=None, via=None, hubs=3, min_conn_h=3.0,
              leg_stops="nonstop", overnight=False, top=8, max_hours=None, max_conn_h=24.0,
              hub_source="both", party=None):
    """`party`: {"adults", "children", "cabin"} for every ticket; prices are totals for the party."""
    currency = _cur(currency)
    party = party or {}
    base, base_err = _safe_fares(dep, arr, date, currency=currency, max_hours=max_hours, **party)
    dep_set, arr_set = set(_codes(dep)), set(_codes(arr))
    baseline = base[0] if base else None
    if via:
        # a city code (LON) is one hub with several airports; both flights must use the same airport
        cands, src = [",".join(a for a in airports(c) if a not in dep_set | arr_set)
                      for c in via.split(",") if c.strip()], "user"
        cands = [c for i, c in enumerate(cands) if c and c not in cands[:i]]
    else:
        # Google's packaged layovers miss low-cost-only hubs (BKI, KIX on 2026-12-11), so
        # interleave the hubs of Skiplagged's cheapest self-transfer itineraries.
        g = layover_hubs(base, dep, arr) if hub_source in ("google", "both") else []
        s = []
        if hub_source in ("skiplagged", "both"):
            try:
                from skiplagged import sk_hubs
                s = sk_hubs(dep, arr, date, currency=currency)
            except Exception as e:  # Skiplagged down: fall back to Google's hubs
                print(f"(skiplagged hubs unavailable: {e})", file=sys.stderr)
        cands, src = [], "+".join(x for x, l in (("skiplagged", s), ("packaged_layovers", g)) if l) or "none"
        for pair in zip(s + [None] * len(g), g + [None] * len(s)):
            for h in pair:
                if h and h not in cands:
                    cands.append(h)
    cands = [c for c in cands if c not in dep_set | arr_set]
    sk_set = set(s) if not via else set()  # self-transfer hubs often connect after midnight: try day+1 too
    n = min(len(cands), MAX_HUBS, len(cands) if via else max(1, hubs))
    tried, skipped, legs_err, found = [], cands[n:], {}, []
    rejected = Counter()
    min_conn = int(min_conn_h * 60)
    d0 = datetime.strptime(date, "%Y-%m-%d")
    for hub in cands[:n]:
        tried.append(hub)
        first, e1 = _leg_fares(dep, hub, date, currency=currency, stops=leg_stops, **party)
        if e1:
            legs_err[f"{dep}-{hub}"] = e1
        if not first:
            rejected["no_first_leg"] += 1
            continue
        # The second ticket is for the day on which the first flight lands (a long flight lands a day later),
        # and with overnight for the day after that too.
        lands = {t.date() for t in (_dt(a.get("arr_iso")) for a in first[:LEG_TOP * 2]) if t} or {d0.date()}
        if overnight or hub in sk_set:
            lands |= {d + timedelta(days=1) for d in lands}
        days = [d.isoformat() for d in sorted(lands)[:3]]
        seconds = []
        for d in days:
            # A Skiplagged hub can sit before a connecting ticket (KUL then MCT to LHR), so allow 1 stop after it.
            s2 = "1" if (hub in sk_set and leg_stops == "nonstop") else leg_stops
            rows, e2 = _leg_fares(hub, arr, d, currency=currency, stops=s2, **party)
            if e2:
                legs_err[f"{hub}-{arr} {d}"] = e2
            seconds += [(d, r) for r in rows[:LEG_TOP * 2]]
        for a in first[:LEG_TOP * 2]:
            at = a.get("arrival_code")
            if at not in hub.split(","):
                rejected["airport_mismatch"] += 1
                continue
            t_arr = _dt(a.get("arr_iso"))
            for d, b in seconds:
                if b.get("departure_code") != at:
                    rejected["airport_mismatch"] += 1
                    continue
                t_dep = _dt(b.get("dep_iso"))
                if t_arr is None or t_dep is None:
                    rejected["timing_unproven"] += 1
                    continue
                gap = int((t_dep - t_arr).total_seconds() // 60)
                if gap < min_conn:
                    rejected["connection_too_short"] += 1
                    continue
                if max_conn_h and gap > max_conn_h * 60:
                    rejected["connection_too_long"] += 1
                    continue
                if not (overnight or hub in sk_set) and t_dep.date() != t_arr.date() and gap > 12 * 60:
                    rejected["overnight_not_allowed"] += 1
                    continue
                total = round(a["price"] + b["price"], 2)
                trip_min = int((_dt(b["arr_iso"]) - _dt(a["dep_iso"])).total_seconds() // 60) \
                    if b.get("arr_iso") and a.get("dep_iso") else None  # local clocks: approx
                found.append({"kind": "hub", "hub": at, "total": total,
                              "connection_min": gap,
                              "overnight_at_hub": t_dep.date() != t_arr.date(),
                              "parts": [_part("first_leg", a, dep, at, date),
                                        _part("second_leg", b, at, arr, d)],
                              "approx_elapsed_local_min": trip_min})
    # keep the best pairing per (hub, first flight) so one cheap leg doesn't flood the list
    best = {}
    for f in sorted(found, key=lambda x: (x["total"], x["connection_min"])):
        k = (f["hub"], tuple(f["parts"][0]["flight_numbers"] or []))
        best.setdefault(k, f)
    ranked = sorted(best.values(), key=lambda x: (x["total"], x["connection_min"]))[:top]
    for f in ranked:
        if baseline:
            f["savings_vs_packaged"] = round(baseline["price"] - f["total"], 2)
    return {"mode": "hub", "query": [dep, arr, date], "currency": currency, "party": party,
            "packaged": _part("packaged", baseline, dep, arr, date) if baseline else None,
            "packaged_error": base_err, "hubs_source": src, "hubs_tried": tried,
            "hubs_skipped": skipped, "leg_errors": legs_err, "rejected": dict(rejected),
            "itineraries": ranked, "warning": SELF_TRANSFER_WARNING}


def _can_turn_round(a, b, min_conn_h):
    """The return flight b leaves at least min_conn_h hours after the outbound flight a has landed."""
    land, leave = _dt(a.get("arr_iso")), _dt(b.get("dep_iso"))
    return land is None or leave is None or leave - land >= timedelta(hours=min_conn_h)


def split_mixed(dep, arr, date, ret, *, currency=None, top=5, max_hours=None, party=None, min_conn_h=3.0):
    currency = _cur(currency)
    party = party or {}
    pkg, pe = _safe_fares(dep, arr, date, ret=ret, currency=currency, max_hours=max_hours, **party)
    out, oe = _safe_fares(dep, arr, date, currency=currency, max_hours=max_hours, **party)
    back, be = _safe_fares(arr, dep, ret, currency=currency, max_hours=max_hours, **party)
    combos = []
    for a in out[:LEG_TOP]:
        for b in [b for b in back if _can_turn_round(a, b, min_conn_h)][:LEG_TOP]:
            combos.append({"kind": "mixed_one_ways", "total": round(a["price"] + b["price"], 2),
                           "parts": [_part("outbound", a, dep, arr, date),
                                     _part("return", b, arr, dep, ret)]})
    combos.sort(key=lambda x: x["total"])
    seen, ranked = set(), []
    for c in combos:  # dedupe identical price pairs (same carrier, different clock)
        k = (c["total"], c["parts"][0]["airlines"], c["parts"][1]["airlines"])
        if k not in seen:
            seen.add(k); ranked.append(c)
    ranked = ranked[:top]
    base = pkg[0]["price"] if pkg else None
    for c in ranked:
        if base is not None:
            c["savings_vs_packaged"] = round(base - c["total"], 2)
    return {"mode": "mixed_one_ways", "query": [dep, arr, date, ret], "currency": currency, "party": party,
            "packaged_total": base, "packaged_url": pkg[0]["book_url"] if pkg else None,
            "errors": {k: v for k, v in (("packaged", pe), ("outbound", oe), ("return", be)) if v},
            "itineraries": ranked, "warning": MIXED_WARNING}


def _fmt_part(p, cur):
    arr = p["arrive"] + (f"+{p['plus_days']}" if p["plus_days"] else "")
    return (f"{p['from']}->{p['to']} {p['date']}  {cur} {p['price']:,.0f}  "
            f"{p['depart']}->{arr}  {p['airlines']}  {p['stops']}st {_hm(p['dur_min'])}  "
            f"[{' '.join(p.get('flight_numbers') or [])}]")


def _print(res):
    cur = res["currency"]
    p = res.get("party") or {}
    print(f"All prices are totals for {p.get('adults', 1)} adult(s)"
          + (f" + {p['children']} child(ren)" if p.get("children") else "") + f", {p.get('cabin', 'economy')}")
    if res["mode"] == "hub":
        dep, arr, date = res["query"]
        pk = res["packaged"]
        print(f"SPLIT-TICKET {dep}->{arr} {date}  hubs tried: {', '.join(res['hubs_tried']) or '-'}"
              f"  ({res['hubs_source']})")
        print("Packaged cheapest: " + (f"{cur} {pk['price']:,.0f} {pk['airlines']} "
              f"{pk['stops']}st {_hm(pk['dur_min'])}" if pk else f"n/a {res['packaged_error'] or ''}"))
        if res["leg_errors"]:
            print(f"⚠️ leg faults (NOT empty routes - re-run later): {res['leg_errors']}")
        if not res["itineraries"]:
            print(f"No valid split combos. rejected={res['rejected']}"); return
        for i, f in enumerate(res["itineraries"], 1):
            sv = f.get("savings_vs_packaged")
            tag = "" if sv is None else (f"  💰 saves {cur} {sv:,.0f}" if sv >= 0.5
                                         else "  (= packaged price)" if sv > -0.5
                                         else f"  (costs {cur} {-sv:,.0f} MORE than packaged)")
            ov = " 🌙overnight at hub" if f["overnight_at_hub"] else ""
            print(f"\n{i}. {cur} {f['total']:,.0f} via {f['hub']}  · connection "
                  f"{_hm(f['connection_min'])}{ov}{tag}")
            for p in f["parts"]:
                print("   " + _fmt_part(p, cur))
                print("      book: " + p["book_url"])
        print(f"\nrejected: {res['rejected']}")
    else:
        dep, arr, date, ret = res["query"]
        b = res["packaged_total"]
        print(f"MIXED ONE-WAYS {dep}<->{arr} {date}/{ret}  packaged RT: "
              + (f"{cur} {b:,.0f}" if b is not None else "n/a"))
        if res["errors"]:
            print(f"⚠️ faults (NOT empty): {res['errors']}")
        if not res["itineraries"]:
            print("No pair of one-way tickets found for these dates.")
        for i, c in enumerate(res["itineraries"], 1):
            sv = c.get("savings_vs_packaged")
            tag = "" if sv is None else (f"  💰 saves {cur} {sv:,.0f}" if sv >= 0.5
                                         else "  (= packaged price)" if sv > -0.5
                                         else f"  (+{cur} {-sv:,.0f} vs packaged)")
            print(f"\n{i}. {cur} {c['total']:,.0f}{tag}")
            for p in c["parts"]:
                print("   " + _fmt_part(p, cur))
                print("      book: " + p["book_url"])
    print("\n⚠️ " + res["warning"])


def _main(argv):
    import argparse
    ap = argparse.ArgumentParser(description="Split-ticket search (hub self-transfer / mixed one-ways)")
    ap.add_argument("dep"); ap.add_argument("arr"); ap.add_argument("date")
    ap.add_argument("ret", nargs="?", default=None)
    ap.add_argument("--currency", default=None, help="default: your settings (settings.py)")
    ap.add_argument("--via", default=None, help="comma list of hubs to try, e.g. BKK,KUL")
    ap.add_argument("--hubs", type=int, default=3)
    ap.add_argument("--min-connection", type=float, default=3.0)
    ap.add_argument("--max-connection", type=float, default=24.0, help="hours; 0 = no cap")
    ap.add_argument("--leg-stops", default="nonstop", choices=["nonstop", "1"])
    ap.add_argument("--overnight", action="store_true")
    ap.add_argument("--max-hours", type=int, default=None)
    ap.add_argument("--adults", type=int, default=None, help="default: your settings")
    ap.add_argument("--children", type=int, default=None, help="default: your settings")
    ap.add_argument("--cabin", default=None, choices=["economy", "premium", "business", "first"], help="default: your settings")
    ap.add_argument("--top", type=int, default=6)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--hub-source", default="both", choices=["both", "google", "skiplagged"],
                    help="where auto hubs come from (default both: Skiplagged's self-transfer hubs interleaved with Google's layovers)")
    a = __import__("settings").fill_party(ap.parse_args(argv))
    cur = normalize_currency(a.currency)
    check_dates(a.date, a.ret)
    dep, arr = ",".join(airports(a.dep)), ",".join(airports(a.arr))
    party = {"adults": a.adults, "children": a.children, "cabin": a.cabin}
    if a.ret:
        res = split_mixed(dep, arr, a.date, a.ret, currency=cur, top=a.top, max_hours=a.max_hours, party=party,
                          min_conn_h=a.min_connection)
    else:
        res = split_hub(dep, arr, a.date, currency=cur, via=a.via, hubs=min(a.hubs, MAX_HUBS),
                        min_conn_h=a.min_connection, leg_stops=a.leg_stops,
                        overnight=a.overnight, top=a.top, max_hours=a.max_hours,
                        max_conn_h=a.max_connection, hub_source=a.hub_source, party=party)
    if a.json:
        print(json.dumps(res, ensure_ascii=False, default=str))
    else:
        _print(res)
    if res["itineraries"]:
        return 0
    return 2 if res.get("leg_errors") or res.get("errors") else 1


if __name__ == "__main__":
    raise SystemExit(run_cli(_main))
