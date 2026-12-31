#!/usr/bin/env python
"""Google Flights PUBLIC RESULTS PAGE reader (GET /travel/flights?tfs=...).

A second, independent transport next to fli's GetShoppingResults RPC:
  * price_insight(): Google's "Prices are currently low/typical/high" verdict,
    typical range, lowest price and ~60-day price history (data[5] of ds:1).
  * search_page(): one-way and return itineraries parsed with fli's own row parser -
    read by flight_prices.fares() before the RPC (scans: first; single searches: after
    the browser, gf_browser.py) since 28 Dec 2026, because the RPC now
    fails most requests that do not carry the signature of Google's own page.
  * search_multi(): multi-city trips, in a real browser (gf_browser.py).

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
from _common import (GOOGLE_NO_CONSENT, fix_path, cache_get, cache_set, normalize_currency, pause, throttle, airports,  # noqa: E402
                     check_dates, run_cli, _BASE_GAP_S)
fix_path()
from provider_api import ProviderError  # noqa: E402

BASE = "https://www.google.com/travel/flights"
_CABIN = {"economy": 1, "premium": 2, "business": 3, "first": 4}
_STOPS = {None: None, "any": None, "nonstop": 0, "0": 0, "1": 1, "2": 2}
# Confirmed against the rendered heading: 1 low, 2/3/4 typical, 5 high (viajante).
_LEVEL = {1: "low", 2: "typical", 3: "typical", 4: "typical", 5: "high"}
_HEADING = re.compile(r"Prices are currently\s*(?:<[^>]+>\s*)*(low|typical|high)\b")
_DS1 = re.compile(r"AF_initDataCallback\(\{key: 'ds:1'.*?data:(.*?), sideChannel", re.S)


class PageError(ProviderError):
    """The page loaded but did not carry readable results (markup drift / block)."""

    def __init__(self, message, *, retryable=True, source="google_page"):
        super().__init__(source, message, retryable=retryable)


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


_ALLIANCE = {"oneworld": "ONEWORLD", "skyteam": "SKYTEAM", "star": "STAR_ALLIANCE"}


def _split(v):
    return [x.strip() for x in (v or "").split(",") if x.strip()]


def _leg_filters(f):
    """Filters that Google reads from each leg. Same keys as flight_prices.build_filters()."""
    f = f or {}
    out = b"".join(_ld(6, _ALLIANCE[a.lower()].encode()) for a in _split(f.get("alliance")))
    out += b"".join(_ld(6, a.upper().encode()) for a in _split(f.get("airlines")))
    out += b"".join(_ld(7, a.upper().encode()) for a in _split(f.get("exclude_airlines")))
    out += b"".join(_ld(15, a.upper().encode()) for a in _split(f.get("via")))
    if f.get("min_layover_h"):
        out += _vi(17, int(f["min_layover_h"] * 60))
    if f.get("max_layover_h"):
        out += _vi(18, int(f["max_layover_h"] * 60))
    if f.get("less_emissions"):
        out += _ld(19, b"\x01")
    return out


def passes(flight, f, first_leg=True):
    """Filters that the page ignores or that it has no field for, checked on the row itself. The time window
    is for the first leg only, as in the main endpoint. In a test on 28 Dec 2026 the page still listed BA
    after 'exclude BA', so that filter is always checked here."""
    f = f or {}
    if not flight.legs:
        return False
    if {_iata(x.airline) for x in flight.legs} & {a.upper() for a in _split(f.get("exclude_airlines"))}:
        return False
    if f.get("price_cap") and (flight.price is None or flight.price > f["price_cap"]):
        return False
    if first_leg:
        for when, name in ((flight.legs[0].departure_datetime, "depart"), (flight.legs[-1].arrival_datetime, "arrive")):
            hour = when.hour + when.minute / 60
            after, before = f.get(name + "_after"), f.get(name + "_before")
            if (after is not None and hour < after) or (before is not None and hour > before):
                return False
    return True


def _leg(date, dep, arr, max_stops, selected=None, filters=None):
    out = _ld(2, date.encode()) + _leg_filters(filters)
    if max_stops is not None:
        out += _vi(5, max_stops)
    if selected is not None:
        out += _selected_legs(selected)
    for c in airports(dep):
        out += _ld(13, _vi(1, 1) + _ld(2, c.encode()))
    for c in airports(arr):
        out += _ld(14, _vi(1, 1) + _ld(2, c.encode()))
    return out


def _token(legs, trip, *, adults=1, children=0, cabin="economy", filters=None):
    f = filters or {}
    out = _vi(1, 28) + _vi(2, 2) + legs
    out += b"".join(_vi(8, 1) for _ in range(int(adults))) + b"".join(_vi(8, 2) for _ in range(int(children)))
    out += _vi(9, _CABIN.get(cabin, 1))
    if f.get("carry_on") or f.get("bags"):
        out += _ld(13, _vi(2, int(bool(f.get("carry_on")))) + _vi(3, int(f.get("bags") or 0)))
    out += _vi(14, 1) + _vi(19, trip)
    if f.get("exclude_basic_economy"):
        out += _vi(25, 1)
    return base64.urlsafe_b64encode(out).decode().rstrip("=")


def multi_url(legs, chosen=(), *, currency=None, **kw):
    """Results page of a multi-city trip: legs = [(dep, arr, date), ...]; chosen = the flights picked so far."""
    segs = b"".join(_ld(3, _leg(d, a, b, None, chosen[i] if i < len(chosen) else None))
                    for i, (a, b, d) in enumerate(legs))
    return BASE + "?" + urllib.parse.urlencode({"tfs": _token(segs, 3, **kw), "hl": "en", "curr": _cur(currency)})


def encode_tfs(dep, arr, date, ret=None, *, adults=1, children=0, cabin="economy",
               stops=None, selected=None, filters=None):
    """Build the public results-page `tfs` token (fli 0.11 page transport layout)."""
    ms = _STOPS.get(stops, None)
    if stops in ("nonstop", "0", 0):
        ms = 0
    elif stops in ("1", 1):
        ms = 1
    elif stops in ("2", 2):
        ms = 2
    legs = _ld(3, _leg(date, dep, arr, ms, selected, filters))
    if ret:
        legs += _ld(3, _leg(ret, arr, dep, ms, None, filters))
    return _token(legs, 1 if ret else 2, adults=adults, children=children, cabin=cabin, filters=filters)


def page_url(dep, arr, date, ret=None, *, currency=None, **kw):
    currency = _cur(currency)
    q = {"tfs": encode_tfs(dep, arr, date, ret, **kw), "hl": "en", "curr": currency}
    return BASE + "?" + urllib.parse.urlencode(q)


# ---- fetch + parse -----------------------------------------------------------
_BOT_CHECK = "Verifying your request"
_session = [None]
_session_lock = threading.Lock()
_refused_until = [time.time() + pause("google_flights")]  # also a refusal that an earlier run got
_REFUSED_WAIT_S = 600


def stop_asking():
    """Google refused a request: this run and later runs do not ask again for 10 minutes."""
    _refused_until[0] = time.time() + _REFUSED_WAIT_S
    pause("google_flights", _REFUSED_WAIT_S)


def _http():
    """One session (connection and cookies) kept from page to page, as in a browser. Google decides about
    the bot check per session, and the decision sticks. Tests on 28 Dec 2026: with a new session for each
    page, 6 of 48 pages got the check; one good session got 0 of 48; one checked session got 48 of 48.
    So _fetch() keeps a good session and drops a checked one."""
    from curl_cffi import requests
    with _session_lock:
        if _session[0] is None:
            _session[0] = requests.Session(impersonate="chrome")
            _session[0].cookies.set(*GOOGLE_NO_CONSENT, domain=".google.com")
        return _session[0]


def _fetch(url):
    if time.time() < _refused_until[0]:  # a scan of many routes must not keep asking
        raise Refused("Google refused an earlier request; not asked again for 10 minutes")
    throttle(_BASE_GAP_S)  # not the adaptive gap: RPC faults widen that one, and this page is not the RPC
    s = _http()
    r = s.get(url, timeout=30)
    if r.status_code in (403, 429) or "/sorry/" in str(r.url):
        stop_asking()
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
              cabin="economy", stops=None, selected=None, attempts=3, filters=None, browser=False):
    """{'url','insight','flights':[FlightResult],'seen','bad'} - one page, uncached.
    browser=True: open the page in a real browser (slower; finds flights on thin routes too)."""
    currency = normalize_currency(currency)
    url = page_url(dep, arr, date, ret, currency=currency, adults=adults,
                   children=children, cabin=cabin, stops=stops, selected=selected, filters=filters)
    if browser:
        import gf_browser
        flights = gf_browser.read(url, attempts=min(attempts, 2))
        return {"url": url, "insight": None, "flights": flights, "seen": len(flights), "bad": 0}
    html, data = _fetch_ds1(url, attempts)
    flights, seen, bad = _rows(data)
    return {"url": url, "insight": parse_insight(html, data, currency),
            "flights": flights, "seen": seen, "bad": bad}


def _is_return(ob, rb, ret):
    """Google can ignore the chosen outbound flight and list outbound flights again. Those are not return flights."""
    return bool(rb.legs) and rb.legs[0].departure_datetime.date().isoformat() == ret \
        and rb.legs[0].departure_airport != ob.legs[0].departure_airport


def search_page(dep, arr, date, ret=None, *, currency=None, adults=1, children=0,
                cabin="economy", stops=None, max_hours=None, top_n=5, cheapest_only=False, stats=None,
                filters=None, browser=False):
    """Page transport for one-way or round-trip.

    One-way returns FlightResult rows. Round-trip returns (outbound, return) pairs. On the first page an
    outbound's price is the cheapest total WITH it; on the page for a chosen outbound, a return flight's
    price is the total for that exact pair. So the pair's price is always the return row's price.

    Reads 1 page + 1 for each of the `top_n` cheapest outbound flights. `cheapest_only` stops as soon as no
    later outbound can be cheaper (usually after 1). `stats` (a dict) receives listed / outbounds / checked / failed.
    Raises PageError when nothing could be proven; never returns a guess.
    """
    currency = normalize_currency(currency)
    kw = dict(currency=currency, adults=adults, children=children, cabin=cabin, stops=stops,
              filters=filters, browser=browser)
    cap = _STOPS.get(stops)

    def fits(f, first_leg=True):
        return (f.price is not None and passes(f, filters, first_leg) and (cap is None or f.stops <= cap)
                and (max_hours is None or f.duration <= max_hours * 60))

    first = read_page(dep, arr, date, ret, **kw)["flights"]
    if stats is not None:
        stats["listed"] = len(first)
    if ret is None:
        return list(filter(fits, first))
    outs = sorted(filter(fits, first), key=lambda f: f.price)
    if not outs:
        raise PageError("the results page lists no outbound flight that fits")
    pairs, err, attempts, checked, failed = [], None, 3, 0, 0

    def returns(ob):
        """The plain page is faster and enough when it lists return flights with a price; if not, use the browser."""
        for b in ((False, True) if browser else (False,)):
            try:
                back = read_page(dep, arr, date, ret, selected=ob, attempts=attempts, **{**kw, "browser": b})["flights"]
            except Refused:
                raise
            except PageError:
                if b == browser:
                    raise
                continue
            if b == browser or any(rb.price is not None and _is_return(ob, rb, ret) for rb in back):
                return back
    todo = outs[:max(1, int(top_n))]
    for i, ob in enumerate(todo):
        if cheapest_only and pairs and min(rb.price for _, rb in pairs) <= ob.price:
            break
        try:
            back = returns(ob)
            if back and not any(_is_return(ob, rb, ret) for rb in back):
                raise PageError("Google ignored the chosen outbound flight")
            if back and not any(rb.price is not None and _is_return(ob, rb, ret) for rb in back):
                raise PageError("Google listed the return flights without a price")
        except Refused as e:  # Google said stop: the outbounds left over are not checked
            err, failed = e, failed + len(todo) - i
            break
        except Exception as e:
            err, failed, attempts = e, failed + 1, 1  # do not hammer a page that is blocking us
            continue
        if not back:  # Google priced a return trip with this flight, so there is at least one
            err, failed = PageError("Google sent an empty return list for a flight that has a return price"), failed + 1
            continue
        checked += 1
        pairs += [(ob.model_copy(update={"price": rb.price, "currency": rb.currency or ob.currency}), rb)
                  for rb in back if fits(rb, False) and _is_return(ob, rb, ret)]
    if stats is not None:
        stats.update(outbounds=len(outs), checked=checked, failed=failed)
    if not pairs:
        raise err or PageError(f"no return flight fits the {checked} cheapest outbound flights checked")
    return sorted(pairs, key=lambda p: p[1].price)


def search_multi(legs, *, currency=None, adults=1, children=0, cabin="economy", top_n=5, stats=None):
    """Multi-city trips as tuples of FlightResult, cheapest first. Needs a browser: the plain page has no rows.

    A flight's price on each page is the cheapest total WITH it, so the price on the last leg's page is the
    total for the whole trip. After each leg, the `top_n` cheapest choices are followed:
    1 + top_n x (legs - 1) pages. Raises PageError when nothing could be proven.
    """
    import gf_browser
    currency = normalize_currency(currency)
    kw = dict(currency=currency, adults=adults, children=children, cabin=cabin)
    trips, failed, err = [()], 0, None
    for n, (dep, _, date) in enumerate(legs):
        grown, starts = [], set(airports(dep))
        for i, chosen in enumerate(trips):
            try:
                rows = gf_browser.read(multi_url(legs, chosen, **kw))
                right = [f for f in rows if f.price is not None and f.legs
                         and _iata(f.legs[0].departure_airport) in starts
                         and f.legs[0].departure_datetime.date().isoformat() == date]
                if rows and not right:
                    raise PageError("Google ignored the chosen flights")
                if n and not rows:  # Google priced a trip with these flights, so there is a next leg
                    raise PageError("Google sent an empty list for the next leg")
            except Refused as e:
                err, failed = e, failed + len(trips) - i
                break
            except PageError as e:
                err, failed = e, failed + 1
                continue
            grown += [(*chosen, f) for f in right]
        if not grown:
            raise err or PageError(f"Google lists no flight for leg {n + 1}")
        grown.sort(key=lambda t: t[-1].price)
        trips = grown if n == len(legs) - 1 else grown[:max(1, int(top_n))]
    if stats is not None:
        stats.update(followed=top_n, failed=failed)
    return [tuple(f.model_copy(update={"price": t[-1].price}) for f in t) for t in trips]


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
