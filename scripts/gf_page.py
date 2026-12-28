#!/usr/bin/env python
"""Google Flights PUBLIC RESULTS PAGE reader (GET /travel/flights?tfs=...).

A second, independent transport next to fli's GetShoppingResults RPC:
  * price_insight(): Google's "Prices are currently low/typical/high" verdict,
    typical range, lowest price and ~60-day price history (data[5] of ds:1).
  * search_page(): one-way and return itineraries parsed with fli's own row parser -
    used by flight_prices.fares() as an AUTOMATIC FALLBACK when the RPC keeps
    answering with the HTTP-200 gRPC fault envelope.

Why it exists (verified 2026-11-05): during a ~30 min Google incident the RPC
returned gRPC 13 on EVERY route while this page served 139 rows on a long-haul route, all
parsed by fli.parse_flight_row with 0 failures. Idea + insight slot layout
borrowed from viajante (MIT, github.com/felipebasurto/viajante).

CLI:
    python gf_page.py JFK LHR 2027-03-10 --currency USD           # insight + top rows
    python gf_page.py JFK LHR 2027-03-10 2027-03-17 --insight     # RT insight only
    python gf_page.py JFK LHR 2027-03-10 --history                # + price history
"""
import base64
import json
import re
import sys
import threading
import time
import urllib.parse
from datetime import datetime, timezone

sys.path.insert(0, __import__("os").path.dirname(__import__("os").path.abspath(__file__)))
from settings import cur as _cur  # noqa: E402
from _common import (fix_path, cache_get, cache_set, normalize_currency, throttle, airports,  # noqa: E402
                     check_dates, run_cli, _BASE_GAP_S)
fix_path()

BASE = "https://www.google.com/travel/flights"
_CABIN = {"economy": 1, "premium": 2, "business": 3, "first": 4}
_STOPS = {None: None, "any": None, "nonstop": 0, "0": 0, "1": 1, "2": 2}
# Confirmed against the rendered heading: 1 low, 2/3/4 typical, 5 high (viajante).
_LEVEL = {1: "low", 2: "typical", 3: "typical", 4: "typical", 5: "high"}
_HEADING = re.compile(r"Prices are currently\s*(?:<[^>]+>\s*)*(low|typical|high)\b")
_DS1 = re.compile(r"AF_initDataCallback\(\{key: 'ds:1'.*?data:(.*?), sideChannel", re.S)


class PageError(RuntimeError):
    """The page loaded but did not carry readable results (markup drift / block)."""


class BotCheck(PageError):
    """Google sent its "Verifying your request" page instead of results."""


class Refused(PageError):
    """Google refused the request (HTTP 403/429 or its "unusual traffic" page). Never retried."""


# ---- tfs protobuf encoder (field numbers from viajante/tfs.py, MIT) ----------
def _varint(n):
    out = bytearray()
    while True:
        b, n = n & 0x7F, n >> 7
        out.append(b | 0x80 if n else b)
        if not n:
            return bytes(out)


def _key(f, wire):
    return _varint((f << 3) | wire)


def _ld(f, payload):
    return _key(f, 2) + _varint(len(payload)) + payload


def _vi(f, v):
    return _key(f, 0) + _varint(v)


def _iata(value):
    return getattr(value, "name", str(value)).lstrip("_")


def _selected_legs(flight):
    """FlightResult legs -> protobuf field-4 pins (newer page transport)."""
    out = b""
    for leg in flight.legs:
        out += _ld(4, _ld(1, _iata(leg.departure_airport).encode())
                   + _ld(2, leg.departure_datetime.strftime("%Y-%m-%d").encode())
                   + _ld(3, _iata(leg.arrival_airport).encode())
                   + _ld(5, _iata(leg.airline).encode())
                   + _ld(6, str(leg.flight_number).encode()))
    return out


def _leg(date, dep, arr, max_stops, selected=None):
    out = _ld(2, date.encode())
    if max_stops is not None:
        out += _vi(5, max_stops)
    if selected is not None:
        out += _selected_legs(selected)
    for c in airports(dep):
        out += _ld(13, _vi(1, 1) + _ld(2, c.encode()))
    for c in airports(arr):
        out += _ld(14, _vi(1, 1) + _ld(2, c.encode()))
    return out


def encode_tfs(dep, arr, date, ret=None, *, adults=1, children=0, cabin="economy",
               stops=None, selected=None):
    """Build the public results-page `tfs` token (fli 0.11 page transport layout)."""
    ms = _STOPS.get(stops, None)
    if stops in ("nonstop", "0", 0):
        ms = 0
    elif stops in ("1", 1):
        ms = 1
    elif stops in ("2", 2):
        ms = 2
    legs = _ld(3, _leg(date, dep, arr, ms, selected))
    if ret:
        legs += _ld(3, _leg(ret, arr, dep, ms))
    payload = _vi(1, 28) + _vi(2, 2) + legs
    payload += b"".join(_vi(8, 1) for _ in range(int(adults)))
    payload += b"".join(_vi(8, 2) for _ in range(int(children)))
    payload += _vi(9, _CABIN.get(cabin, 1)) + _vi(14, 1) + _vi(19, 1 if ret else 2)
    return base64.urlsafe_b64encode(payload).decode().rstrip("=")


def page_url(dep, arr, date, ret=None, *, currency=None, **kw):
    currency = _cur(currency)
    q = {"tfs": encode_tfs(dep, arr, date, ret, **kw), "hl": "en", "curr": currency}
    return BASE + "?" + urllib.parse.urlencode(q)


# ---- fetch + parse -----------------------------------------------------------
_BOT_CHECK = "Verifying your request"
_session = [None]
_session_lock = threading.Lock()
_refused_until = [0.0]
_REFUSED_WAIT_S = 600


def _http():
    """One session (connection and cookies) kept from page to page, as in a browser. Google decides about
    the bot check per session, and the decision sticks. Tests on 28 Dec 2026: with a new session for each
    page, 6 of 48 pages got the check; one good session got 0 of 48; one checked session got 48 of 48.
    So _fetch() keeps a good session and drops a checked one."""
    from curl_cffi import requests
    with _session_lock:
        if _session[0] is None:
            _session[0] = requests.Session(impersonate="chrome")
        return _session[0]


def _fetch(url):
    if time.time() < _refused_until[0]:  # a scan of many routes must not keep asking
        raise Refused("Google refused an earlier request; not asked again for 10 minutes")
    throttle(_BASE_GAP_S)  # not the adaptive gap: RPC faults widen that one, and this page is not the RPC
    s = _http()
    r = s.get(url, timeout=30)
    if r.status_code in (403, 429) or "/sorry/" in str(r.url):
        _refused_until[0] = time.time() + _REFUSED_WAIT_S
        raise Refused(f"Google refused the request (HTTP {r.status_code}); wait before you search again")
    if r.status_code != 200:
        raise PageError(f"HTTP {r.status_code}")
    if _BOT_CHECK in r.text:
        with _session_lock:
            if _session[0] is s:  # another thread may have replaced it already
                _session[0] = None
    return r.text


def _fetch_ds1(url, attempts=3):
    """Fetch the page and return (html, ds:1 data), retrying transient empty pages and bot checks."""
    last = None
    for i in range(max(1, attempts)):
        try:
            html = _fetch(url)
            if "ErrorResponse" in html:
                raise PageError("Google returned an ErrorResponse")
            data = _ds1(html)
            return html, data
        except Refused:
            raise
        except PageError as e:
            last = e
        except Exception as e:
            last = PageError(f"{type(e).__name__}: {e}")
        if i + 1 < attempts:
            time.sleep((2, 5)[min(i, 1)])
    raise last or PageError("no ds:1 data block")


def _ds1(html):
    m = _DS1.search(html)
    if not m and _BOT_CHECK in html:
        raise BotCheck("Google showed its bot check")
    if not m:
        raise PageError("no ds:1 data block (markup drift, consent wall or block)")
    try:
        return json.loads(m.group(1))
    except ValueError as e:
        raise PageError(f"ds:1 not JSON: {e}")


def _amount(v):
    return float(v[1]) if isinstance(v, list) and len(v) > 1 and \
        isinstance(v[1], (int, float)) and not isinstance(v[1], bool) else None


def parse_insight(html, data, currency):
    """dict or None. Returned only when the heading word and data[5][0] AGREE."""
    slot = data[5] if isinstance(data, list) and len(data) > 5 else None
    if not isinstance(slot, list) or not slot or not isinstance(slot[0], int):
        return None
    level = _LEVEL.get(slot[0])
    m = _HEADING.search(html)
    if level is None or not m or m.group(1) != level:
        return {"error": "markup_drift", "code": slot[0], "heading": m.group(1) if m else None}
    lo = _amount(slot[4]) if len(slot) > 4 else None
    hi = _amount(slot[5]) if len(slot) > 5 else None
    hist = []
    if len(slot) > 10 and isinstance(slot[10], list) and slot[10] and isinstance(slot[10][0], list):
        for row in slot[10][0]:
            if isinstance(row, list) and len(row) >= 2 and isinstance(row[0], int):
                day = datetime.fromtimestamp(row[0] / 1000, timezone.utc).date().isoformat()
                hist.append((day, row[1]))
    return {"level": level, "lowest": _amount(slot[1]) if len(slot) > 1 else None,
            "typical_low": lo, "typical_high": hi, "currency": currency,
            "history": hist, "source": "google_flights_page"}


def _rows(data):
    from fli.search.flights import parse_flight_row
    raw = [it for i in (2, 3) if len(data) > i and isinstance(data[i], list) and data[i]
           for it in (data[i][0] or [])]
    out, bad = [], 0
    for r in raw:
        try:
            out.append(parse_flight_row(r))
        except Exception:
            bad += 1
    if raw and not out:
        raise PageError(f"0/{len(raw)} rows parsed (row shape changed)")
    return out, len(raw), bad


def read_page(dep, arr, date, ret=None, *, currency=None, adults=1, children=0,
              cabin="economy", stops=None, selected=None, attempts=3):
    """{'url','insight','flights':[FlightResult],'seen','bad'} - one page, uncached."""
    currency = normalize_currency(currency)
    url = page_url(dep, arr, date, ret, currency=currency, adults=adults,
                   children=children, cabin=cabin, stops=stops, selected=selected)
    html, data = _fetch_ds1(url, attempts)
    flights, seen, bad = _rows(data)
    return {"url": url, "insight": parse_insight(html, data, currency),
            "flights": flights, "seen": seen, "bad": bad}


def _is_return(ob, rb, ret):
    """Google can ignore the chosen outbound flight and list outbound flights again. Those are not return flights."""
    return bool(rb.legs) and rb.legs[0].departure_datetime.date().isoformat() == ret \
        and rb.legs[0].departure_airport != ob.legs[0].departure_airport


def search_page(dep, arr, date, ret=None, *, currency=None, adults=1, children=0,
                cabin="economy", stops=None, max_hours=None, top_n=5, cheapest_only=False, stats=None):
    """Page transport for one-way or round-trip.

    One-way returns FlightResult rows. Round-trip returns (outbound, return) pairs. On the first page an
    outbound's price is the cheapest total WITH it; on the page for a chosen outbound, a return flight's
    price is the total for that exact pair. So the pair's price is always the return row's price.

    Reads 1 page + 1 for each of the `top_n` cheapest outbound flights. `cheapest_only` stops as soon as no
    later outbound can be cheaper (usually after 1). `stats` (a dict) receives outbounds / checked / failed.
    Raises PageError when nothing could be proven; never returns a guess.
    """
    currency = normalize_currency(currency)
    kw = dict(currency=currency, adults=adults, children=children, cabin=cabin, stops=stops)
    if ret is None:
        return read_page(dep, arr, date, **kw)["flights"]
    cap = _STOPS.get(stops)

    def fits(f):
        return (f.price is not None and bool(f.legs) and (cap is None or f.stops <= cap)
                and (max_hours is None or f.duration <= max_hours * 60))

    outs = sorted(filter(fits, read_page(dep, arr, date, ret, **kw)["flights"]), key=lambda f: f.price)
    if not outs:
        raise PageError("the results page lists no outbound flight that fits")
    pairs, err, attempts, checked, failed = [], None, 3, 0, 0
    todo = outs[:max(1, int(top_n))]
    for i, ob in enumerate(todo):
        if cheapest_only and pairs and min(rb.price for _, rb in pairs) <= ob.price:
            break
        try:
            back = read_page(dep, arr, date, ret, selected=ob, attempts=attempts, **kw)["flights"]
            if back and not any(_is_return(ob, rb, ret) for rb in back):
                raise PageError("Google ignored the chosen outbound flight")
        except Refused as e:  # Google said stop: the outbounds left over are not checked
            err, failed = e, failed + len(todo) - i
            break
        except Exception as e:
            err, failed, attempts = e, failed + 1, 1  # do not hammer a page that is blocking us
            continue
        checked += 1
        pairs += [(ob.model_copy(update={"price": rb.price, "currency": rb.currency or ob.currency}), rb)
                  for rb in back if fits(rb) and _is_return(ob, rb, ret)]
    if stats is not None:
        stats.update(outbounds=len(outs), checked=checked, failed=failed)
    if not pairs:
        raise err or PageError(f"no return flight fits the {checked} cheapest outbound flights checked")
    return sorted(pairs, key=lambda p: p[1].price)


def price_insight(dep, arr, date, ret=None, *, currency=None, cache_ttl=3600, **kw):
    currency = _cur(currency)
    key = ("gf_insight", dep, arr, date, ret, currency, tuple(sorted(kw.items())))
    hit = cache_get(key, ttl=cache_ttl)
    if hit is not None:
        return hit
    kw.pop("cache_ttl", None)
    ins = read_page(dep, arr, date, ret, currency=currency, **kw)["insight"]
    if ins and "error" not in ins:
        cache_set(key, ins)
    return ins


def insight_line(ins):
    if not ins:
        return "Google price level: not shown for this search"
    if "error" in ins:
        return f"Google price level: unreadable ({ins['error']}) - not quoted"
    cur = ins["currency"]
    rng = (f"typical {cur} {ins['typical_low']:,.0f}-{ins['typical_high']:,.0f}"
           if ins.get("typical_low") is not None else "typical range n/a")
    low = f" · lowest {cur} {ins['lowest']:,.0f}" if ins.get("lowest") is not None else ""
    icon = {"low": "🟢", "typical": "🟡", "high": "🔴"}[ins["level"]]
    return f"Google price level: {icon} {ins['level'].upper()} · {rng}{low}"


def history_line(ins):
    h = (ins or {}).get("history") or []
    if not h:
        return ""
    p = [x[1] for x in h if isinstance(x[1], (int, float))]
    if not p:
        return ""
    return (f"Price history ({h[0][0]} -> {h[-1][0]}, {len(h)} days): "
            f"min {min(p):,} · max {max(p):,} · now {p[-1]:,}")


def _main(argv):
    import argparse
    ap = argparse.ArgumentParser(description="Google Flights public page: price level + rows")
    ap.add_argument("dep"); ap.add_argument("arr"); ap.add_argument("date")
    ap.add_argument("ret", nargs="?", default=None)
    ap.add_argument("--currency", default=None, help="default: your settings (settings.py)")
    ap.add_argument("--adults", type=int, default=None, help="default: your settings")
    ap.add_argument("--children", type=int, default=None, help="default: your settings")
    ap.add_argument("--cabin", default=None, choices=list(_CABIN), help="default: your settings")
    ap.add_argument("--nonstop", action="store_true")
    ap.add_argument("--top", type=int, default=8)
    ap.add_argument("--insight", action="store_true", help="price level only")
    ap.add_argument("--history", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = __import__("settings").fill_party(ap.parse_args(argv))
    cur = normalize_currency(a.currency)
    check_dates(a.date, a.ret)
    try:
        p = read_page(a.dep, a.arr, a.date, a.ret, currency=cur, adults=a.adults, children=a.children,
                      cabin=a.cabin, stops="nonstop" if a.nonstop else None)
    except PageError as e:
        print(f"PAGE ERROR: {e}"); return 2
    if a.json:
        print(json.dumps({"url": p["url"], "insight": p["insight"], "seen": p["seen"]},
                         ensure_ascii=False)); return 0
    print(insight_line(p["insight"]))
    if a.history and history_line(p["insight"]):
        print(history_line(p["insight"]))
    if not a.insight and p["flights"]:
        from flight_prices import _leg_summary, _hm
        rows = sorted((f for f in p["flights"] if f.price is not None), key=lambda f: f.price)
        print(f"{a.dep}->{a.arr} {a.date}  ({p['seen']} rows on page, {cur})")
        for i, f in enumerate(rows[:a.top], 1):
            s = _leg_summary(f)
            arr = s["arrive"] + (f"+{s['plus_days']}" if s["plus_days"] else "")
            print(f"{i:>2} {cur} {int(f.price):>6} {s['stops']:>2}st {_hm(s['dur_min']):>7} "
                  f"{s['depart']}->{arr:<8} {s['airlines']}")
    print(f"open: {p['url']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(run_cli(_main))
