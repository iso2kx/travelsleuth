#!/usr/bin/env python
"""Refresh scripts/airlines.json from OpenTravelData's maintained airline table.

OpenTravelData (https://github.com/opentraveldata/opentraveldata) is an open, regularly
updated source containing airline codes, names and validity dates. We keep only active
entries and apply a small reviewed fixups file for recent renames/mergers that upstream
has not caught up with yet.

    python3 update_airlines.py
    python3 update_airlines.py --input /tmp/optd_airlines.csv
"""
import argparse
import csv
import io
import json
import os
import sys
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import transport  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
URL = ("https://raw.githubusercontent.com/opentraveldata/opentraveldata/"
       "master/opentraveldata/optd_airlines.csv")
OUT = os.path.join(HERE, "airlines.json")
FIXUPS = os.path.join(HERE, "airlines_fixups.json")


def _fixups():
    try:
        with open(FIXUPS, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def build(rows):
    today = date.today().isoformat()
    best = {}
    for row in csv.DictReader(io.StringIO(rows), delimiter="^"):
        code = (row.get("2char_code") or "").strip().upper()
        name = (row.get("name") or "").strip()
        if not code or not name:
            continue
        valid_to = (row.get("validity_to") or "").strip()
        valid_from = (row.get("validity_from") or "").strip()
        if valid_to and valid_to < today:
            continue
        typ = (row.get("type") or "").strip().upper()
        key = (1 if typ == "P" else 0, valid_from)
        old = best.get(code)
        if old is None or key > old[0]:
            best[code] = (key, name)
    return {code: name for code, (_, name) in sorted(best.items())}


def main(argv=None):
    ap = argparse.ArgumentParser(description="Refresh airline code -> display-name data.")
    ap.add_argument("--input", help="existing OpenTravelData CSV instead of downloading")
    ap.add_argument("--output", default=OUT)
    a = ap.parse_args(argv)
    if a.input:
        with open(a.input, encoding="utf-8", errors="replace") as f:
            data = f.read()
    else:
        print("fetching OpenTravelData ...", file=sys.stderr)
        data = transport.request_text(
            URL, source="opentraveldata", cache_key=("opentraveldata_csv",),
            policy=transport.HttpPolicy(retries=2, timeout=60, cache_ttl=12 * 3600))
    mapping = build(data)
    mapping.update({k.upper(): v for k, v in _fixups().items()})
    with open(a.output, "w", encoding="utf-8") as f:
        json.dump(mapping, f, ensure_ascii=False, indent=0, sort_keys=True)
        f.write("\n")
    print(f"wrote {len(mapping)} airline codes to {a.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
