#!/usr/bin/env python
"""explore.py - "where can I fly cheaply?" in ONE Google request (fli 0.11.1 Explore).

Returns ~60-90 priced destinations in ~5 s, versus discover.py's 8-20 throttled
searches. Prices are Google's own Explore cards: discovery only. Tested
2026-12-11 (one origin, Asia, 2027-03-10): 5 of 6 matched flight_prices.py exactly;
one card was wrong (Explore showed 56% of the live fare). So re-price any
pick with flight_prices.py before quoting it.

Needs fli >= 0.11, which lives in its own venv so the main engine stays on the
pinned 0.9.0 (README.md, Known limits). This script re-runs itself
under that venv: $FLI_NEW_PY, else ~/.venvs/fli-0.11.
Create it once:  uv venv --python 3.13 ~/.venvs/fli-0.11
                 uv pip install --python ~/.venvs/fli-0.11/bin/python flights==0.11.1
                 (Windows: ~/.venvs/fli-0.11/Scripts/python.exe)

CLI:
    python explore.py LHR 2027-03-10 --region asia --max-price 600 --currency GBP
    python explore.py JFK 2027-03-10 2027-03-17 --region europe   # round trip, fixed 7 nights
    regions: anywhere europe southern_europe asia africa north_america south_america oceania
"""
import json
import os
import subprocess
import sys

sys.path.insert(0, __import__("os").path.dirname(__import__("os").path.abspath(__file__)))
from settings import cur as _cur  # noqa: E402
from _common import InputError, airports, check_dates, run_cli  # noqa: E402

REGIONS = ("anywhere", "europe", "southern_europe", "asia", "africa", "north_america", "south_america", "oceania")

_CHILD = "FTP_EXPLORE_CHILD"  # set for the run inside the fli 0.11 environment
_VENV_PY = "Scripts/python.exe" if os.name == "nt" else "bin/python"
_CANDIDATES = ["~/.venvs/fli-0.11/" + _VENV_PY]
NEW_PY = os.path.expanduser(os.environ.get("FLI_NEW_PY") or next(
    (p for p in map(os.path.expanduser, _CANDIDATES) if os.path.exists(p)), os.path.expanduser(_CANDIDATES[0])))


def _has_explore():
    try:
        from fli.search import SearchExplore
        return bool(SearchExplore)
    except Exception:
        return False


def run(origin, date, ret=None, *, region="anywhere", currency=None, stops=None):
    currency = _cur(currency)
    from datetime import date as _d
    from fli.models import Airport, ExploreRegion, ExploreSearchFilters, MaxStops, TripType
    from fli.search import SearchExplore
    kw = dict(origin=getattr(Airport, origin.upper()), destination=getattr(ExploreRegion, region.upper()),
              departure_date=date)
    if stops == "nonstop":
        kw["stops"] = MaxStops.NON_STOP
    if ret:
        n = (_d.fromisoformat(ret) - _d.fromisoformat(date)).days
        kw.update(trip_type=TripType.ROUND_TRIP, trip_length_window=[4, 23, n, n])
    res = SearchExplore().search(ExploreSearchFilters(**kw), currency=currency.upper())
    rows = [{"airport": d.destination_airport, "city": d.name, "country": d.country, "price": d.price,
             "airline": d.airline, "stops": d.stops, "dur_min": d.duration_minutes,
             "depart": d.departure_date} for d in res.destinations if d.price is not None]
    return sorted(rows, key=lambda r: r["price"]), len(res.destinations)


def _main(argv):
    import argparse
    ap = argparse.ArgumentParser(description="Google Flights Explore: cheapest destinations, one request.")
    ap.add_argument("origin"); ap.add_argument("date"); ap.add_argument("ret", nargs="?", default=None)
    ap.add_argument("--region", default="anywhere", type=str.lower, choices=REGIONS); ap.add_argument("--currency", default=None, help="default: your settings (settings.py)")
    ap.add_argument("--max-price", type=float); ap.add_argument("--nonstop", action="store_true")
    ap.add_argument("--top", type=int, default=20); ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    a.currency = _cur(a.currency)
    check_dates(a.date, a.ret)
    if len(airports(a.origin)) != 1:
        raise InputError("explore.py takes one origin airport (e.g. LHR), not a city code or a list")
    if not _has_explore():
        if os.environ.get(_CHILD):  # this is already the other environment: do not start it again and again
            print(f"EXPLORE UNAVAILABLE: {sys.executable} has no fli 0.11. Run: uv pip install --python "
                  f"{sys.executable} flights==0.11.1", file=sys.stderr if a.json else sys.stdout)
            return 2
        if not os.path.exists(NEW_PY):
            print(f"EXPLORE UNAVAILABLE: no fli>=0.11 venv at {NEW_PY} (see this file's header). "
                  "Use discover.py instead.", file=sys.stderr if a.json else sys.stdout); return 2
        env = {**os.environ, "PYTHONPATH": "", "PYTHONIOENCODING": "utf-8", _CHILD: "1"}
        return subprocess.call([NEW_PY, os.path.abspath(__file__), *argv], env=env)
    try:
        rows, total = run(a.origin, a.date, a.ret, region=a.region, currency=a.currency,
                          stops="nonstop" if a.nonstop else None)
    except Exception as e:
        # Explore refuses ~40% of requests (error 13) in bursts; fli retries 4x first.
        print(f"EXPLORE FAULT: {type(e).__name__}: {str(e)[:200]} - retry in a minute, or use discover.py",
              file=sys.stderr if a.json else sys.stdout)
        return 2
    if a.max_price is not None:
        rows = [r for r in rows if r["price"] <= a.max_price]
    if a.json:
        print(json.dumps({"origin": a.origin, "date": a.date, "ret": a.ret, "region": a.region,
                          "currency": a.currency.upper(), "destinations": total, "rows": rows[:a.top]},
                         ensure_ascii=False)); return 0
    print(f"{a.origin.upper()} {a.date}{' / ' + a.ret if a.ret else ''} -> {a.region}  "
          f"({len(rows)} priced of {total}, {a.currency.upper()}, Google Explore cards)")
    for i, r in enumerate(rows[:a.top], 1):
        print(f"{i:>2} {r['price']:>7.0f}  {r['airport'] or '?':4} {r['city'][:28]:28} {r['airline'] or '?':3} "
              f"{r['stops'] if r['stops'] is not None else '?'} stop")
    print("Discovery prices: re-price a pick with flight_prices.py before quoting it.")
    return 0


if __name__ == "__main__":
    raise SystemExit(run_cli(_main))
