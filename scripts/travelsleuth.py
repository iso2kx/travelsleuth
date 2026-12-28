#!/usr/bin/env python
"""travelsleuth.py - one command for every tool in this repository.

    python3 scripts/travelsleuth.py flights JFK LHR 2027-03-10
    python3 scripts/travelsleuth.py hotel-verify "Lisbon, Portugal" 2027-04-14 2027-04-17
    python3 scripts/travelsleuth.py doctor
    python3 scripts/travelsleuth.py --help

Every subcommand takes the same arguments as its script under scripts/. Use
`travelsleuth.py <command> --help` for its options.
"""
import importlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import run_cli  # noqa: E402

# (command, module, function, summary)
GROUPS = [
    ("Flights", [
        ("flights", "best_fares", "_main", "airline fares from Google + Wego, merged"),
        ("fares", "flight_prices", "_main", "Google Flights only"),
        ("wego", "wego", "_main", "Wego only"),
        ("kiwi", "kiwi", "_main", "Kiwi.com, with baggage"),
        ("skiplagged", "skiplagged", "_main", "Skiplagged flights, calendar or anywhere"),
        ("split-tickets", "split_tickets", "_main", "separate tickets via hubs vs one ticket"),
        ("multicity", "multicity_prices", "_main", "multi-city (one ticket or separate legs)"),
        ("discover", "discover", "_main", "cheap destinations from one airport"),
        ("explore", "explore", "_main", "fast destination scan (fli 0.11 venv)"),
        ("scan-legs", "scan_legs", "_main", "empty route vs Google fault"),
        ("fare-watch", "fare_watch", "_main", "watch a fare; alert on target/new low"),
        ("tripcom-flights", "tripcom_flights", "main", "checked-bag allowance per fare"),
    ]),
    ("Hotels", [
        ("hotels", "best_hotels", "_main", "Wego + Skiplagged + Trivago, merged"),
        ("hotel-verify", "hotel_verify", "main", "same hotel live on Booking/Agoda/Trip.com"),
        ("hotel-compare", "hotel_compare", "main", "photos, prices and scores in one image"),
        ("hotel-reviews", "hotel_reviews", "main", "deal-breakers and guest photos"),
        ("hotel-watch", "hotel_watch", "_main", "watch a booked hotel; alert on a drop"),
        ("hotel-fares", "hotel_fares", "main", "Google Hotels estimates"),
        ("area", "area_search", "_main", "hotels near a place across all hotel sources"),
        ("hotelist", "hotelist", "main", "Hotelist quality shortlist"),
        ("tripcom-value", "tripcom_value", "main", "area search and room inspection on Trip.com"),
    ]),
    ("Trips and setup", [
        ("trip", "trip_planner", "_main", "flights + hotels for a multi-stop trip"),
        ("settings", "settings", "_main", "show or change your saved settings"),
        ("doctor", "doctor", "_main", "check Python, packages, browser and settings"),
        ("cache", "cache", "_main", "inspect or clear the response cache"),
    ]),
]

_BY_NAME = {cmd: (mod, attr) for _, cmds in GROUPS for cmd, mod, attr, _ in cmds}


def _help_text():
    lines = ["travelsleuth - hotels and flights from the command line", "",
             "usage: python3 scripts/travelsleuth.py <command> [args...]", ""]
    for title, cmds in GROUPS:
        lines.append(f"{title}:")
        width = max(len(c) for c, _, _, _ in cmds)
        for cmd, _, _, summary in cmds:
            lines.append(f"  {cmd:<{width}}  {summary}")
        lines.append("")
    lines.append("Run `travelsleuth.py <command> --help` for a command's options.")
    return "\n".join(lines)


def _main(argv):
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(_help_text())
        return 0
    cmd, rest = argv[0], list(argv[1:])
    if cmd not in _BY_NAME:
        print(f"error: unknown command {cmd!r}. Run with --help for the list.", file=sys.stderr)
        return 2
    mod_name, attr = _BY_NAME[cmd]
    try:
        mod = importlib.import_module(mod_name)
    except ImportError as e:
        print(f"error: {cmd} needs a package that is not installed ({e}). "
              "Run: python3 -m pip install -r requirements.txt", file=sys.stderr)
        return 2
    return run_cli(getattr(mod, attr), rest)


if __name__ == "__main__":
    raise SystemExit(run_cli(_main))
