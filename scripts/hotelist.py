"""Hotelist (hotelist.com, by @levelsio) — AI hotel ratings 0-10 across review sources, no pay-to-play.
Calls its public MCP endpoint over plain JSON-RPC. No auth. Limits per IP: 30/min, 400/day, 50 get_hotel/day.

  hotelist.py search <city> [--max-usd N] [--min-rating N] [--query WORDS] [--all]
  hotelist.py hotel <slug-or-url-or-name> [--city C]
  hotelist.py cities [country]

Use as a QUALITY SHORTLIST only, then price with hotel_verify.py (dated). Hotelist prices are undated
ballparks; its booking_links are undated affiliate searches (don't hand them to the user as "book" links).
search results include neighbouring cities (a search for one city can return the next city over); by default
rows whose city != the requested city are dropped. --all keeps them.
"""
import argparse, json, os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import fold, run_cli  # noqa: E402
import transport  # noqa: E402
from provider_api import ProviderError  # noqa: E402

URL = "https://hotelist.com/mcp"


def call(tool, args):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": tool, "arguments": args}}).encode()
    headers = {"Content-Type": "application/json",
               "Accept": "application/json, text/event-stream",
               # Cloudflare 403s the default "Python-urllib/x" UA; curl + named UAs pass
               "User-Agent": "travelsleuth-hotelist/1.0"}
    try:
        d = transport.request_json(
            URL, method="POST", data=body, source="hotelist",
            # no second try: Hotelist allows 50 lookups a day
            policy=transport.HttpPolicy(retries=0, timeout=40, headers=headers, min_gap=0))
    except ProviderError as e:
        raise RuntimeError(f"hotelist unreachable ({e})") from None
    except ValueError:
        raise RuntimeError("hotelist did not answer with JSON") from None
    if "error" in d or "result" not in d:
        raise RuntimeError(f"hotelist error: {d.get('error', 'no result in the answer')}")
    text = d["result"]["content"][0]["text"]
    if d["result"].get("isError"):  # e.g. 'Hotel not found' for a slug without its -<id> suffix
        if "not found" in text.lower():
            sys.exit(f"hotelist: {text}")  # exit 1: the search was complete
        raise RuntimeError(f"hotelist: {text}")
    return json.loads(text)


def same_city(row_city, wanted):
    norm = lambda s: fold(s).replace("-", " ").strip()
    return norm(row_city) == norm(wanted)


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--json", action="store_true", help="machine-readable output on stdout")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("search"); s.add_argument("city"); s.add_argument("--max-usd", type=float)
    s.add_argument("--min-rating", type=float); s.add_argument("--query"); s.add_argument("--all", action="store_true")
    h = sub.add_parser("hotel"); h.add_argument("hotel"); h.add_argument("--city")
    c = sub.add_parser("cities"); c.add_argument("country", nargs="?")
    a = p.parse_args(argv)

    if a.cmd == "search":
        args = {"city": a.city, **{k: v for k, v in (("max_price_usd", a.max_usd), ("min_rating", a.min_rating),
                                                      ("query", a.query)) if v is not None}}
        rows = call("search_hotels", args)["hotels"]
        kept = rows if a.all else [r for r in rows if same_city(r["city"], a.city)]
        if a.json:
            print(json.dumps({"city": a.city, "rows": kept, "dropped_other_cities": len(rows) - len(kept)},
                             ensure_ascii=False))
            return 0
        for r in kept:
            num = lambda k, spec: "?" if r.get(k) is None else format(r[k], spec)  # new hotels lack some values
            print(f"{num('ai_rating', '.1f'):>4}  ${num('price_per_night_usd', ''):<4} "
                  f"{num('km_from_center', '.1f'):>5} km  {r['name'][:44]:44}  {r.get('url') or ''}")
            print(f"      + {' | '.join(r.get('pros') or ['-'])}"
                  + (f"\n      - {' | '.join(r['cons'])}" if r.get("cons") else ""))
        if len(kept) < len(rows):
            print(f"({len(rows) - len(kept)} rows from other cities dropped: "
                  f"{sorted({r['city'] for r in rows if not same_city(r['city'], a.city)})}; --all to keep)")
    elif a.cmd == "hotel":
        r = call("get_hotel", {"hotel": a.hotel, **({"city": a.city} if a.city else {})})
        r.pop("booking_links", None)  # undated affiliate searches; use hotel_verify.py for book: links
        print(json.dumps(r, indent=1, ensure_ascii=False))
    else:
        cities = call("list_cities", {"country": a.country} if a.country else {})["cities"]
        if a.json:
            print(json.dumps({"cities": cities}, ensure_ascii=False))
            return 0
        for r in cities:
            print(f"{r['hotels']:5}  {r.get('avg_ai_rating') or '?':4}  {r['city']}, {r['country']}")


if __name__ == "__main__":
    assert same_city("chiang-mai", "Chiang Mai") and not same_city("Sintra", "Lisbon")
    raise SystemExit(run_cli(main))
