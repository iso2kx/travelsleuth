"""Scan legs and DISTINGUISH a genuinely empty route from a Google backend fault.

Usage:
    python scripts/scan_legs.py "[('JFK','LHR','2027-03-10'), ('LHR','CDG','2027-03-12')]"
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from settings import cur as _cur  # noqa: E402
from _common import SearchBackendError, InputError, run_cli
from flight_prices import fares


def scan(legs, currency=None, max_hours=42):
    currency = _cur(currency)
    out = []
    for dep, arr, date in legs:
        tag = "%s->%s %s" % (dep, arr, date)
        try:
            rows = fares(dep, arr, date, currency=currency, max_hours=max_hours, cache_ttl=0)
        except SearchBackendError as e:
            # The whole point: this is NOT "no flights".
            print("%-28s FAULT %s - UNKNOWN, retry later" % (tag, str(e)[:200]), flush=True)
            out.append((tag, None, "fault"))
            continue
        except InputError:
            raise
        except Exception as e:
            print("%-28s ERROR %s" % (tag, str(e)[:70]), flush=True)
            out.append((tag, None, "error"))
            continue
        if not rows:
            print("%-28s EMPTY (verified: Google answered, no itineraries)" % tag, flush=True)
            out.append((tag, None, "empty"))
            continue
        r = rows[0]
        print("%-28s %s %.0f | %s | %dst | %dh" % (
            tag, currency, r["price"], r.get("airlines", "?"),
            r.get("stops", -1), (r.get("dur_min") or 0) // 60), flush=True)
        out.append((tag, r["price"], "ok"))
    return out


def _legs(text):
    import ast
    try:
        legs = [(str(d), str(a), str(t)) for d, a, t in ast.literal_eval(text)]
    except (ValueError, SyntaxError, TypeError):
        legs = []
    if not legs:
        raise InputError("legs must look like \"[('JFK','LHR','2027-03-10'), ('LHR','CDG','2027-03-12')]\"")
    return legs


def _main(argv):
    import argparse
    ap = argparse.ArgumentParser(description="Tell a really empty route from a Google fault, for several legs.")
    ap.add_argument("legs", help="\"[('JFK','LHR','2027-03-10'), ...]\"")
    ap.add_argument("--currency", default=None, help="default: your settings (settings.py)")
    ap.add_argument("--max-hours", type=int, default=42)
    a = ap.parse_args(argv)
    res = scan(_legs(a.legs), currency=a.currency, max_hours=a.max_hours)
    n_ok = sum(1 for _, _, s in res if s == "ok")
    n_empty = sum(1 for _, _, s in res if s == "empty")
    n_fault = sum(1 for _, _, s in res if s in ("fault", "error"))
    print("\nSUMMARY: %d priced | %d genuinely empty | %d backend faults (unknown)"
          % (n_ok, n_empty, n_fault))
    return 2 if n_fault else 0


if __name__ == "__main__":
    raise SystemExit(run_cli(_main))
