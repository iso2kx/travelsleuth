#!/usr/bin/env python
"""cache.py - inspect or clear travelsleuth's on-disk response cache.

The cache stores flight/hotel/search answers so repeated runs are fast and do not
spend rate limits. Entries are plain JSON files in the temp folder.

    python3 scripts/cache.py stats [--json]
    python3 scripts/cache.py list [--json] [--limit 20]
    python3 scripts/cache.py clear [--older-than SECONDS] [--json]
    python3 scripts/cache.py path
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import CACHE_DIR, cache_entries, cache_prune, run_cli  # noqa: E402


def _ago(seconds):
    s = int(max(0, seconds))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m"
    if s < 86400:
        return f"{s // 3600}h"
    return f"{s // 86400}d"


def _size(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024.0


def _key_text(key, width=70):
    if key is None:
        return "(old entry)"
    try:
        s = json.dumps(key, ensure_ascii=False, default=str)
    except Exception:
        s = str(key)
    return s if len(s) <= width else s[:width - 1] + "…"


def _main(argv):
    ap = argparse.ArgumentParser(description="Inspect or clear travelsleuth's cache.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("stats"); s.add_argument("--json", action="store_true")
    l = sub.add_parser("list"); l.add_argument("--json", action="store_true")
    l.add_argument("--limit", type=int, default=20)
    c = sub.add_parser("clear"); c.add_argument("--older-than", type=float, default=None,
                                                metavar="SECONDS")
    c.add_argument("--json", action="store_true")
    sub.add_parser("path")
    a = ap.parse_args(argv)

    if a.cmd == "path":
        print(CACHE_DIR)
        return 0
    if a.cmd == "stats":
        es = cache_entries()
        total = sum(e["size"] for e in es)
        payload = {"dir": CACHE_DIR, "entries": len(es), "bytes": total,
                   "newest_ts": max((e["ts"] for e in es), default=None),
                   "oldest_ts": min((e["ts"] for e in es), default=None)}
        if a.json:
            print(json.dumps(payload, ensure_ascii=False))
        else:
            print(f"cache dir: {CACHE_DIR}")
            print(f"entries:   {len(es)}")
            print(f"size:      {_size(total)}")
            if es:
                print(f"newest:    {_ago(es[0]['age'])} ago")
                oldest = min(e["age"] for e in es)
                print(f"oldest:    {_ago(max(e['age'] for e in es))} ago (most recent {_ago(oldest)} ago)")
        return 0
    if a.cmd == "list":
        es = cache_entries()[:max(0, a.limit)]
        if a.json:
            print(json.dumps({"entries": [{k: e[k] for k in ("key", "age", "size", "value_type", "value_len")}
                                          for e in es]}, ensure_ascii=False, default=str))
        else:
            if not es:
                print("(cache is empty)")
            for e in es:
                print(f"{_ago(e['age']):>4}  {_size(e['size']):>9}  {_key_text(e['key'])}")
        return 0
    if a.cmd == "clear":
        if a.older_than is not None and a.older_than < 0:
            ap.error("--older-than must be 0 or more")
        n = cache_prune(a.older_than)
        if a.json:
            print(json.dumps({"removed": n, "older_than": a.older_than}, ensure_ascii=False))
        else:
            print(f"removed {n} cache entr{'y' if n == 1 else 'ies'}"
                  + (f" older than {a.older_than:g}s" if a.older_than is not None else ""))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(run_cli(_main))
