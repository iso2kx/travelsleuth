#!/usr/bin/env python
"""fare_watch.py - record one fresh fare check per run, safely (for crons).

Rules (adapted 2026-12-11 from the fare-watch skill in
github.com/mtnrabi/travel-agent-skills, by FlightPowers):
  1. Never use a cached fare: every run asks Google live (cache_ttl=0).
  2. Never record a degraded check as a data point. Only status "ok" rows go
     into the history. "fault" (Google error), "partial" (some of the flights could
     not be read) and "empty" (no rows, not verified) are reported, not saved.
  3. Alert on the recorded history only, so one bad check cannot fake a drop. A "new low" compares
     only checks in the same currency, for the same party, with the same filters and from the same
     Google list ("source": "browser", the plain "page", or the old endpoint "rpc"), because their prices can differ.

History: one JSON line per ok check in
  ~/.local/share/travelsleuth/fare_watch/<DEP>-<ARR>-<DATE>[-<RET>].jsonl  (or --file)
  (a folder under the old name is still used when only it exists: settings.user_path)

CLI:
    python fare_watch.py JFK LHR 2027-03-10 --currency USD --below 280
    python fare_watch.py JFK LHR 2027-03-10 2027-03-17 --nonstop
Prints ONE status line; exit 0 = ok, 3 = alert (below target or new low),
2 = fault/partial/empty (not recorded; retry next tick, do not alert).
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from settings import cur as _cur, user_path  # noqa: E402
from _common import (fix_path, normalize_currency, SearchBackendError, InputError, airports,  # noqa: E402
                     check_dates, require, run_cli)

fix_path()
require("fli")

from flight_prices import fares  # noqa: E402

STATE_DIR = os.environ.get("FTP_STATE_DIR") or user_path("state", "fare_watch")


def check(dep, arr, date, ret=None, *, currency=None, stops=None, max_hours=None, adults=1, children=0,
          cabin="economy"):
    """Return {"status": ok|partial|empty|fault, "price", "flights", "rows", "error"}."""
    currency = _cur(currency)
    try:
        rows = fares(dep, arr, date, ret=ret, currency=currency, stops=stops,
                     max_hours=max_hours, cache_ttl=0, adults=adults, children=children, cabin=cabin,
                     page_cheapest_only=True)
    except InputError:
        raise  # a typo is not a fault to retry on every tick
    except SearchBackendError as e:
        return {"status": "fault", "error": str(e)[:200]}
    except Exception as e:
        return {"status": "fault", "error": f"{type(e).__name__}: {e}"[:200]}
    if not rows:
        return {"status": "empty", "error": "no rows (not verified empty; run scan_legs.py)"}
    top = rows[0]
    fl = (top.get("flight_numbers") or (top.get("outbound") or {}).get("flight_numbers") or [])
    status = "partial" if top.get("incomplete") else "ok"
    return {"status": status, "source": "browser" if top.get("browser") else top.get("source") or "rpc", "price": float(top["price"]), "flights": fl, "rows": len(rows),
            "link": top.get("flight_url") or top.get("book_url")}


def history(path):
    """Rows of the JSONL file; damaged lines and rows without a numeric price are skipped."""
    out = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and type(row.get("price")) in (int, float):
                    out.append(row)
    except OSError:
        pass
    return out


def _main(argv):
    import argparse
    ap = argparse.ArgumentParser(description="One safe fare check; records only clean results.")
    ap.add_argument("dep"); ap.add_argument("arr"); ap.add_argument("date")
    ap.add_argument("ret", nargs="?", default=None)
    ap.add_argument("--currency", default=None, help="default: your settings (settings.py)")
    ap.add_argument("--nonstop", action="store_true"); ap.add_argument("--max-hours", type=int)
    ap.add_argument("--below", type=float, help="alert when the fare is at or below this")
    ap.add_argument("--adults", type=int, default=None, help="default: your settings")
    ap.add_argument("--children", type=int, default=None, help="default: your settings")
    ap.add_argument("--cabin", default=None, choices=["economy", "premium", "business", "first"], help="default: your settings")
    ap.add_argument("--file", help="history file (default under ~/.local/share/travelsleuth/fare_watch/)")
    ap.add_argument("--json", action="store_true", help="machine-readable output on stdout")
    a = __import__("settings").fill_party(ap.parse_args(argv))
    cur = normalize_currency(a.currency)
    check_dates(a.date, a.ret)
    airports(a.dep), airports(a.arr)
    # What this check searched for, beyond the route. Rows written before 2026-12-25 have no "search"
    # field: they were always 1 adult in economy.
    search = "/".join([f"{a.adults}ad"] + ([f"{a.children}ch"] if a.children else []) + [a.cabin]
                      + (["nonstop"] if a.nonstop else []) + ([f"max{a.max_hours}h"] if a.max_hours else []))
    name = "-".join(x for x in (a.dep.upper(), a.arr.upper(), a.date, a.ret) if x) + ".jsonl"
    path = a.file or os.path.join(STATE_DIR, name)
    r = check(a.dep, a.arr, a.date, a.ret, currency=cur,
              stops="nonstop" if a.nonstop else None, max_hours=a.max_hours,
              adults=a.adults, children=a.children, cabin=a.cabin)
    label = f"{a.dep.upper()}->{a.arr.upper()} {a.date}" + (f" / {a.ret}" if a.ret else "")
    if r["status"] != "ok":
        detail = r.get("error") or f"cheapest {cur} {r.get('price', 0):.0f} but some flights could not be read"
        msg = f"FARE WATCH {label}: {r['status'].upper()} - not recorded ({detail})"
        if a.json:
            print(json.dumps({"route": f"{a.dep.upper()}->{a.arr.upper()}", "date": a.date, "ret": a.ret,
                              "currency": cur, "status": r["status"], "error": detail,
                              "recorded": False, "message": msg}, ensure_ascii=False))
        else:
            print(msg)
        return 2
    source = r.get("source") or "rpc"
    alike = [h for h in history(path) if h.get("currency", cur) == cur
             and h.get("search", "1ad/economy") == search]
    past = [h for h in alike if h.get("source", "rpc") == source]  # older rows have no "source": all were rpc
    prev_low = min((h["price"] for h in past), default=None)
    unwritten = ""
    try:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "price": r["price"], "currency": cur,
                                "search": search, "flights": r["flights"], "rows": r["rows"],
                                "source": source}) + "\n")
    except OSError as e:  # a full disk must not hide an alert
        unwritten = f" (HISTORY NOT WRITTEN: {type(e).__name__}: {e})"
    alert = []
    if a.below is not None and r["price"] <= a.below:
        alert.append(f"at/below target {a.below:.0f}")
    if prev_low is not None and r["price"] < prev_low:
        alert.append(f"new low (was {prev_low:.0f})")
    trend = "" if prev_low is None else f", low so far {min(prev_low, r['price']):.0f} over {len(past) + 1} checks"
    if alike and not past:
        trend = f", first check from this Google list ({len(alike)} older checks used another one and are not compared)"
    who = "" if search == "1ad/economy" else f" [{search}]"
    msg = (f"FARE WATCH {label}: {cur} {r['price']:.0f}{who} {'/'.join(r['flights'])}{trend}"
           + (f" - ALERT: {'; '.join(alert)}" if alert else "")
           + (f" | {r['link']}" if r.get("link") else "") + unwritten)
    if a.json:
        print(json.dumps({"route": f"{a.dep.upper()}->{a.arr.upper()}", "date": a.date, "ret": a.ret,
                          "currency": cur, "status": "ok", "price": r["price"], "flights": r["flights"],
                          "rows": r["rows"], "search": search, "prev_low": prev_low, "alerts": alert,
                          "alert": bool(alert), "trend": trend, "link": r.get("link"),
                          "recorded": not unwritten, "write_error": unwritten or None, "message": msg},
                         ensure_ascii=False))
    else:
        print(msg)
    return 3 if alert else 2 if unwritten else 0


if __name__ == "__main__":
    raise SystemExit(run_cli(_main))
