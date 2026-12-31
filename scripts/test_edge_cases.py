#!/usr/bin/env python
"""Offline edge-case tests: wrong input, network faults, odd prices, look-alike names, broken files.

No network, no browser. Run: python3 test_edge_cases.py   -> must end with ALL TESTS PASSED
Each test covers one way in which a script gave a wrong answer without saying so, or crashed.
"""
import contextlib
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from datetime import date, timedelta

TMP = tempfile.mkdtemp()
os.environ["FTP_SETTINGS"] = os.path.join(TMP, "settings.json")
os.environ["FTP_NO_SETUP"] = "1"
os.environ["FTP_MIN_GAP_S"] = "0"
os.environ["FTP_FLIGHT_BROWSER"] = "off"
for _k in ("FTP_CURRENCY", "FTP_COUNTRY", "FTP_SITE", "FTP_ADULTS", "FTP_CHILDREN", "FTP_CDP_URL"):
    os.environ.pop(_k, None)
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _common  # noqa: E402

_common.CACHE_DIR = os.path.join(TMP, "cache")
IN, OUT = (date.today() + timedelta(days=90)).isoformat(), (date.today() + timedelta(days=93)).isoformat()
PAST = (date.today() - timedelta(days=30)).isoformat()


@contextlib.contextmanager
def patched(obj, **attrs):
    old = {k: getattr(obj, k) for k in attrs}
    for k, v in attrs.items():
        setattr(obj, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            setattr(obj, k, v)


def raises(kind, fn, *a, **k):
    try:
        r = fn(*a, **k)
    except kind as e:
        return str(e)
    raise AssertionError(f"expected {kind.__name__}, got {r!r}")


def run_main(main, argv):
    """-> (exit code, stdout, stderr)"""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue(), err.getvalue()


def settings_file(text, encoding="utf-8"):
    import settings as S
    S._cache.clear()
    p = S.path()
    if text is None:
        if os.path.exists(p):
            os.remove(p)
    else:
        with open(p, "w", encoding=encoding) as f:
            f.write(text)
    return S


def _offline(*a, **k):
    raise OSError("offline")


# ---------------------------------------------------------------- input
def test_dates_party_airports():
    E = _common.InputError
    assert _common.check_dates(IN, OUT) == 3 and _common.check_dates(IN) is None
    assert _common.check_dates(IN, IN) == 0  # out and back on one day is a valid flight search
    for a, b, hotel in ((PAST, None, False), (OUT, IN, False), (OUT, IN, True), (IN, IN, True), (IN, None, True),
                        ("2027-02-30", None, False), ("2027-3-1", None, False), ("tomorrow", None, False)):
        raises(E, _common.check_dates, a, b, hotel=hotel)
    for args in ((0,), (-1,), (2, -1), (1, 0, 3), (2, 0, 0)):
        raises(E, _common.check_party, *args)
    _common.check_party(2, 1, 2)
    assert _common.airports("lhr, LGW") == ["LHR", "LGW"] and _common.airports("TYO") == ["NRT", "HND"]
    for bad in ("", "LONDON", "L1R", None):
        raises(E, _common.airports, bad)


def test_city_codes_reach_google_and_the_merge():
    import best_fares as B
    import flight_prices as F
    codes = [a[0].name for a in F._airports("LON")]
    assert "LHR" in codes and "LGW" in codes, codes
    for c, spec in _common.METRO.items():  # every airport in the table must exist for Google
        F._airports(spec)
    row = {"to": "LGW", "stops": 0, "key": ("BA1",), "dur_min": 60, "depart": "10:00", "arrive": "11:00", "plus_days": 0}
    o = {k: None for k in ("max_stops", "no_self_transfer", "direct_only", "airlines", "depart_after", "depart_before",
                           "arrive_before", "max_hours")}
    assert B._keep(row, "LON", o) and B._keep(row, "LHR, LGW", o) and not B._keep(row, "LHR", o)


def test_bad_cli_input_is_one_line():
    """A typo prints one clear line and exits 2: no traceback, no network call."""
    env = {**os.environ, "HTTPS_PROXY": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9"}
    cases = [["flight_prices.py", "JFK", "ZZZ", IN], ["best_fares.py", "JFK", "LHR", PAST],
             ["best_fares.py", "JFK", "LHR", IN, "--currency", "EURO"], ["best_fares.py", "JFK", "LHR", IN, "--adults", "0"],
             ["best_hotels.py", "Lisbon", OUT, IN], ["best_hotels.py", "Lisbon", IN, OUT, "--near", "35.68"],
             ["best_hotels.py", "Lisbon", IN, OUT, "--sources", "weggo"], ["scan_legs.py", "JFK-LHR"],
             ["multicity_prices.py", "JFK:LHR"], ["hotel_fares.py", "Lisbon", IN, OUT, "--merchant"],
             ["hotel_fares.py", "Lisbon", IN, OUT, "EUR"], ["trip_planner.py", "FRA", f"Lisbon:LIS:{OUT}:{IN}"],
             ["hotel_verify.py", "Lisbon", IN, OUT, "--rooms", "3", "--adults", "2"],
             ["hotel_compare.py", "Lisbon", OUT, IN], ["split_tickets.py", "JFK", "LHR", PAST],
             ["settings.py", "set", "currency", "EURO"],
             ["hotel_verify.py", "Lisbon", IN, OUT, "--stars", "0"],
             ["hotel_verify.py", "Lisbon", IN, OUT, "--min-score", "11"],
             ["best_fares.py", "JFK", "LHR", IN, "--depart-after", "25"],
             ["best_fares.py", "JFK", "LHR", IN, "--depart-after", "20", "--depart-before", "8"],
             ["best_hotels.py", "Lisbon", IN, OUT, "--min-review", "11"],
             ["hotel_compare.py", "Lisbon", IN, OUT, "--min-review", "-1"],
             ["flight_prices.py", "JFK", "LHR", IN, "--max-hours", "0"],
             ["hotel_fares.py", "Lisbon", IN, OUT, "--children=1"]]
    procs = [(c, subprocess.Popen([sys.executable, "-B", *c], cwd=HERE, env=env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                  errors="replace")) for c in cases]
    bad = []
    for c, p in procs:
        out, err = p.communicate(timeout=100)
        if p.returncode != 2 or "Traceback" in err or "error:" not in err:
            bad.append((c, p.returncode, err[-300:]))
    assert not bad, bad


def test_piped_output_in_a_legacy_code_page():
    """Windows with Python < 3.15 pipes in cp1252: the arrows and signs that the scripts print must not crash."""
    code = "import _common; print('\\u26a0\\ufe0f \\u2192 \\U0001f4b0 \\u4e0a\\u6d77')"
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONIOENCODING", "PYTHONUTF8")}
    env["PYTHONUTF8"] = "0"
    p = subprocess.run([sys.executable, "-B", "-c", code], cwd=HERE, env=env, capture_output=True, timeout=60)
    assert p.returncode == 0 and "→" in p.stdout.decode("utf-8"), p.stderr[-300:]
    env["PYTHONIOENCODING"] = "ascii"  # an explicit choice is kept; unprintable characters become "?"
    p = subprocess.run([sys.executable, "-B", "-c", code], cwd=HERE, env=env, capture_output=True, timeout=60)
    assert p.returncode == 0 and b"?" in p.stdout, p.stderr[-300:]


# ---------------------------------------------------------------- prices
def test_one_price_parser():
    import hotel_compare as C
    import hotel_verify as V
    import hotels as H
    cases = {"1.033 €": 1033, "1.033,50 €": 1033.5, "1 033 €": 1033, "1\u202f033 €": 1033, "1'033": 1033,
             "CHF 1\u2019033.50": 1033.5, "US$1,033.50": 1033.5, "0.500": 0.5, "1,23,456": 123456, "12,5": 12.5,
             "1.234.567": 1234567, "$607.": 607, "": None, None: None, ",": None, "n/a": None}
    for parse in (_common.parse_amount, H._num, C._num, V._money):
        for s, want in cases.items():
            assert parse(s) == want, (parse.__module__, s, parse(s), want)
    assert _common.parse_amount("KWD 12.345", "KWD") == 12.345 and _common.parse_amount("12.345", "EUR") == 12345
    # a space separates numbers unless it groups proper 3-digit thousands
    assert _common.parse_amount("GREAT DEAL 42 38% less than usual") == 42
    assert _common.parse_amount("US$ 42 38") == 42 and _common.parse_amount("2 345 kr") == 2345
    assert _common.parse_amount("0,500", "EUR") == 0.5 and _common.parse_amount("1,033", "EUR") == 1033


def test_hotel_verify_reads_page_text():
    import hotel_verify as V
    tot = lambda p, cur="EUR", **k: [r["total"] for r in V._normalise([{"name": "X", "price": p, **k}], "booking", "Lisbon", 1, cur)]
    assert tot("€ 1.234") == [1234] and tot("US$8", "USD") == [8] and tot("€ 231.50") == [232] and tot("") == []
    assert tot("1.234") == [1234] and tot(248.39) == [248] and tot(None) == []  # page text, a number from an API, nothing
    assert V._score("1,072 reviews") is None and V._score("3 reviews") is None
    assert V._score("Scored 8,4 | 8,4 | 172 reviews") == 8.4 and V._score("10 | 5 reviews") == 10
    assert V._review_count("8.4 | 1,072 reviews") == 1072
    assert V._score("1.2K reviews") is None and V._score("Scored 8.4 | 1.2K reviews") == 8.4
    assert V._review_count("1.2K reviews") == 1200 and V._review_count("12K reviews") == 12000
    assert V._km("2.5 km from centre") == 2.5 and V._km("800 m from centre") == 0.8 and V._km("0.5 miles from downtown") == 0.8
    assert V._km("1,2 km") == 1.2 and V._km("1,200 m") == 1.2 and V._km("") is None
    assert V._km("1,200 km from centre") == 1200.0  # thousands, not 1.2 km
    assert V._km("1 200 km") == 1200.0 and V._km("1\u202f200 km") == 1200.0
    for u in ("2-Bedroom Apartment", "3-Bed Apartment", "Two-Bedroom Villa"):
        assert V._room_type(u) == "private", u
    for u in ("8-Bed Mixed Dormitory", "Bed in 6-Bed Room", "6-Bed Female Room"):
        assert V._room_type(u) == "dorm", u


def test_google_hotels_currencies():
    import re
    import hotel_fares as G
    for text, want in (("PLN 1,345", 1345), ("CZK2,100", 2100), ("HUF 45,000", 45000), ("SAR 310", 310), ("€95.", 95),
                       ("€1.033,50", 1033.5), ("$1,234.50", 1234.5)):
        m = re.search(G._CUR_RE, text)
        assert m and G._price(m.group(1)) == want, text


def test_google_hotels_total_is_the_whole_stay():
    """Google puts the price per night first. Card and seller texts copied from live pages, 2026-12-25."""
    import hotel_fares as G
    for text, nights, want in (("DEAL €59 €176 total 3 nights with taxes + fees €59 21% less than usual", 3, 176),
                               ("GREAT DEAL €42 38% less than usual", 3, 126), ("€53 €53 €159 Visit site", 3, 159),
                               ("GREAT DEAL €84 31% less than usual", 1, 84), ("CZK\xa01,432 CZK\xa04,297 total 3 nights", 3, 4297),
                               ("€84 usually €120", 3, 252), ("sold out", 3, None),
                               ("NOMAD 24 Suites €90", 3, 270), ("ASPEN 2 $300", 2, 600)):
        assert G.stay_total(text, nights) == want, (text, G.stay_total(text, nights))
    card = "<div class=uaTTDe><h2 class=BgYkof>{}</h2><a href='/travel/x'></a><b>GREAT DEAL</b><i>{}</i><u>38% less than usual</u></div>"
    rows = G.parse_cards(card.format("Casa Azul", "€42") + card.format("Pod", "€1") + card.format("Room $9", "€42"), 3, "EUR")
    assert [(r["name"], r["price"]) for r in rows] == [("Casa Azul", 126), ("Room $9", 126)], rows  # not 4238; €1 a night is junk

    class Client:
        def get(self, url, timeout=0):
            return type("R", (), {"text": "<div><span>€53</span><span>€53</span><span>€159</span>"
                                          "<button aria-label='Visit site for Trip.com'></button></div>"})
    assert G.fetch_offers("/travel/x", client=Client(), nights=3)["offers"] == [{"merchant": "Trip.com", "price": 159}]


# ---------------------------------------------------------------- settings
def test_settings_file_faults():
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        assert settings_file('{"currency": "EUR"}', "utf-8-sig").load()["currency"] == "EUR"  # saved by Notepad
        assert err.getvalue() == ""
        for text in ('{"currency": "EUR",}', '["EUR"]'):  # broken: say so, never overwrite it
            S = settings_file(text)
            assert S.load()["currency"] == "USD" and "WARNING" in err.getvalue()
            raises(_common.InputError, S._main, ["set", "country", "DE"])
            assert open(S.path(), encoding="utf-8").read() == text
            err.truncate(0)
        s = settings_file('{"currency": 5, "adults": -3, "country": "DE", "sources": {"wego": false}}').load()
        assert (s["currency"], s["adults"], s["country"], s["sources"]["wego"]) == ("USD", 1, "DE", False), s
        assert "currency" in err.getvalue() and "adults" in err.getvalue()
        os.environ["FTP_CURRENCY"] = ""  # empty = not set
        try:
            assert settings_file('{"currency": "EUR"}').load()["currency"] == "EUR"
        finally:
            del os.environ["FTP_CURRENCY"]
    S = settings_file(None)
    for k, v in (("direct_only", "ture"), ("sources.weggo", "no"), ("adults", "0"), ("min_review", "nan"), ("currency", "EURO")):
        raises(ValueError, S._main, ["set", k, v])
    raises(ValueError, S.cur, "EURO")  # never price in another currency without a word
    settings_file(None)


# ---------------------------------------------------------------- flights
def test_agency_is_never_an_airline():
    from sellers import first_party, seller_info
    names = ["Thai AirAsia", "Air France", "Singapore Airlines", "Bangkok Airways", "China Eastern", "Kiwi Airlines", "flydubai"]
    for code in ("12go.asia", "air.com", "flights.asia", "singapore.travel", "kiwi.com", "china.com", "fly.com", "bangkok.com"):
        assert not first_party(seller_info(code, airline_names=names)), code
    for code, name in (("lufthansa.com", "Lufthansa"), ("worldwide.easyjet.com", "easyJet"), ("norwegian.com", "Norwegian Air Shuttle"),
                       ("bangkokair.com", "Bangkok Airways"), ("ita-airways.com", "ITA Airways"), ("batikair.com.my", "Batik Air Malaysia"),
                       ("flydubai.com", "flydubai"), ("airasia.com-qz", "Thai AirAsia"), ("airasia.com-ak", "Indonesia AirAsia"),
                       ("vietjetair.com-th", "Thai Vietjet Air")):
        assert first_party(seller_info(code, airline_names=[name])), code
    assert seller_info("trip.com-sg")["name"] == "Trip.com"  # one market of a listed agency


def test_offline_is_not_an_empty_route():
    import fare_watch as W
    import flight_prices as F
    import gf_page
    import scan_legs as L

    class Dead:
        def search(self, *a, **k):
            raise OSError("offline")
    err = _common.SearchBackendError
    with patched(F, SearchFlights=Dead, backoff=lambda *a, **k: None, throttle=lambda *a, **k: None), \
            patched(gf_page, read_page=_offline):
        assert "NOT an empty route" in raises(err, F.fares, "JFK", "LHR", IN, cache_ttl=0)
        raises(err, F.fares_flex, "JFK", "LHR", IN, flex=1, cache_ttl=0)
        assert W.check("JFK", "LHR", IN)["status"] == "fault"
        code, out, _ = run_main(L._main, [f"[('JFK','LHR','{IN}')]"])
        assert code == 2 and "EMPTY" not in out.split("\n")[0] and "UNKNOWN" in out, out

    class Empty:
        def search(self, *a, **k):
            return None
    with patched(F, SearchFlights=Empty, backoff=lambda *a, **k: None, throttle=lambda *a, **k: None), \
            patched(gf_page, read_page=lambda *a, **k: {"flights": []}):
        assert F.fares("JFK", "LHR", IN, cache_ttl=0) == []  # Google answered: really empty


def test_flex_keeps_the_good_days():
    import flight_prices as F

    def fares(dep, arr, d, **k):
        if d == IN:
            raise _common.SearchBackendError(13, 94)
        return [{"price": 100.0}]
    with patched(F, fares=fares):
        assert len(F.fares_flex("JFK", "LHR", IN, flex=1)) == 2 and F.fares_flex.failed == [IN]


def _row(key, total, **kw):
    return {"key": tuple(key), "total": total, "stops": len(key) - 1, "depart": "10:00", "arrive": "18:00", "plus_days": 0,
            "dur_min": 480, "to": "LHR", "airline": "X", "self_transfer": False, "book_url": "u", **kw}


def test_no_self_transfer_hides_the_probable_ones():
    import best_fares as B
    air = {"kind": "airline", "code": "ba.com"}
    rows = [_row(["BA1", "QR2"], 100.0, seller_info=air, direct=True), _row(["BA3"], 300.0, seller_info=air, direct=True)]
    with patched(B, _google=lambda *a: [], _wego=lambda *a: rows):
        assert B.best_fares("JFK", "LHR", IN, currency="USD")["rows"][0]["maybe_self_transfer"]
        r = B.best_fares("JFK", "LHR", IN, currency="USD", no_self_transfer=True)
        assert [m["key"] for m in r["rows"]] == [("BA3",)], r["rows"]


def test_json_output_is_only_json():
    import best_fares as B
    import hotel_fares as G
    with patched(B, _google=lambda *a: [_row(["BA3"], 300.0, direct=True)], _wego=lambda *a: [],
                 cheapest_days=lambda *a, **k: [(IN, None, 300.0, "google")]):
        code, out, _ = run_main(B._main, ["JFK", "LHR", IN, "--flex", "1", "--json"])
        d = json.loads(out)
        assert code == 0 and d["flex_days"][0]["price"] == 300.0 and len(d["rows"]) == 1
    with patched(G, run=lambda *a, **k: (3, None, [])):
        code, out, err = run_main(G.main, ["Lisbon", IN, OUT, "--json", "--save=" + os.path.join(TMP, "s.jsonl")])
        assert code == 0 and json.loads(out)["hotels"] == [] and "snapshot" in err


def test_fare_watch_compares_like_with_like():
    import fare_watch as W
    os.makedirs(os.path.join(TMP, "w"), exist_ok=True)
    old = os.getcwd()
    os.chdir(os.path.join(TMP, "w"))
    try:
        def go(price, *flags):
            with patched(W, fares=lambda *a, **k: [{"price": price, "flight_numbers": ["BA1"], "source": "rpc"}]):
                return run_main(W._main, ["JFK", "LHR", IN, "--file", "h.jsonl", *flags])[0]  # a bare file name
        assert go(280.0, "--currency", "USD") == 0
        assert go(250.0, "--currency", "EUR") == 0          # another currency: no "new low"
        assert go(200.0, "--currency", "USD", "--adults", "2") == 0  # another party
        assert go(270.0, "--currency", "USD", "--nonstop") == 0      # another filter
        with open("h.jsonl", "a", encoding="utf-8") as f:
            f.write('{"ts": "x"}\n[1]\n{broken\n')          # damaged lines are skipped
        assert go(260.0, "--currency", "USD") == 3          # a real new low
    finally:
        os.chdir(old)


def test_sources_wrap_network_faults():
    import _mcp
    import skiplagged as K
    import urllib.request
    with patched(urllib.request, urlopen=_offline):
        raises(_mcp.McpError, _mcp.McpClient("https://x.invalid/mcp").call, "t", {})
        raises(K.SkiplaggedError, K._post, {})
    raises(_mcp.McpError, _mcp.parse_rpc, "<html>502</html>", "x")
    body = 'data: {"method": "notifications/progress"}\n\ndata: {"id": 1, "result": {"a": 1}}\n'
    assert _mcp.parse_rpc(body, "x")["result"] == {"a": 1}  # a progress message comes first


def test_discover_names_what_it_could_not_check():
    import discover as D

    def fares(o, c, *a, **k):
        if c == "CDG":
            raise _common.SearchBackendError(13, 94)
        return [{"price": 100.0, "airlines": "X", "stops": 0, "dur_min": 60, "depart": "10:00", "arrive": "11:00"}]
    with patched(D, fares=fares):
        rows = D.discover("JFK", IN, dests=["LHR", "CDG"])
    assert len(rows) == 1 and list(D.discover.failed) == ["CDG"], (rows, D.discover.failed)


def test_discover_prefilter():
    import discover as D
    import skiplagged as SK
    called = []

    def fares(o, c, *a, **k):
        called.append(c)
        return [{"price": 100.0, "airlines": "X", "stops": 0, "dur_min": 60, "depart": "10:00",
                 "arrive": "11:00"}]

    def anywhere(origin, date, ret=None, **kw):
        return {"rows": [{"dest": "CDG", "price": 50}, {"dest": "LHR", "price": 80},
                         {"dest": "ZZZ", "price": 10}]}
    with patched(D, fares=fares):
        with patched(SK, sk_anywhere=anywhere):
            rows = D.discover("JFK", IN, dests=["LHR", "CDG", "FRA"], prefilter=1, workers=1)
    assert called == ["CDG"], called
    assert rows and rows[0]["dest"] == "CDG"
    assert D.discover.prefiltered == ["LHR", "FRA"], D.discover.prefiltered


def test_trip_total_is_never_silently_short():
    import trip_planner as T

    def fares(dep, arr, d, **k):
        assert k["adults"] == 2
        if dep == "LIS":
            raise _common.SearchBackendError(13, 94)
        return [{"price": 100.0, "stops": 0, "dur_min": 60, "depart": "10:00", "arrive": "11:00", "airlines": "X"}]
    with patched(T, fares=fares, hotel_run=lambda *a, **k: (3, 300.0, [{"name": "H"}])):
        r = T.plan("FRA", [("Lisbon", "LIS", IN, OUT)], currency="EUR", adults=2)
        assert r["grand_total"] is None and r["priced_so_far"] == 400 and r["missing"] == [f"flight LIS→FRA {OUT}"], r
        code, out, _ = run_main(T._main, ["FRA", f"Lisbon:LIS:{IN}:{OUT}", "--adults", "2", "--currency", "EUR"])
        assert code == 2 and "INCOMPLETE" in out and "GRAND TOTAL" not in out, out


def test_trip_planner_verify_hotels():
    import trip_planner as T
    import hotel_verify as HV

    def fares(*a, **k):
        return [{"price": 100.0, "stops": 0, "dur_min": 60, "depart": "10:00", "arrive": "11:00",
                 "airlines": "X"}]
    calls, seen = [], {}

    def verify(city, ci, co, **kw):
        calls.append(city)
        seen.update(kw)
        return {"hotels": [{"name": "A", "total": 150, "per_night": 50},
                           {"name": "B", "total": 120, "per_night": 40,
                            "taxes_excluded": True, "taxes_extra": 24}]}
    with patched(T, fares=fares):
        with patched(HV, verify=verify):
            r = T.plan("FRA", [("Lisbon", "LIS", IN, OUT)], currency="EUR", adults=2,
                       verify_hotels=True, rooms=1)
    assert calls == ["Lisbon"] and seen["adults"] == 2 and seen["rooms"] == 1 and seen["currency"] == "EUR"
    assert r["hotels"][0]["source"] == "hotel_verify" and r["hotel_total"] == 144.0, r
    assert r["grand_total"] == 344.0, r  # 2 flights x 100 + cheaper all-in hotel (120 + 24 tax)
    assert r["hotels_verified"] is True and r["adults_applied_to_hotels"] is True
    seen_hotel = {}

    def hotel_run(*a, **k):
        seen_hotel.update(k)
        return 3, 300.0, [{"name": "H"}]
    with patched(T, fares=fares, hotel_run=hotel_run):
        r3 = T.plan("FRA", [("Lisbon", "LIS", IN, OUT)], currency="EUR", adults=2)
    assert r3["hotels_verified"] is False and r3["adults_applied_to_hotels"] is True
    assert seen_hotel.get("adults") == 2

    def boom(*a, **k):
        raise RuntimeError("no browser")
    with patched(T, fares=fares):
        with patched(HV, verify=boom):
            r2 = T.plan("FRA", [("Lisbon", "LIS", IN, OUT)], currency="EUR", verify_hotels=True)
    assert r2["grand_total"] is None and "hotel in Lisbon" in r2["missing"], r2


# ---------------------------------------------------------------- hotels
def test_party_split_over_rooms():
    import hotels as H
    sent = {}

    class C:
        def call(self, tool, args):
            sent.setdefault("rooms", args.get("rooms"))
            return {"status": "complete", "searchId": "s", "hotels": []}
    with patched(H, _client=lambda *a, **k: C()):
        H.wego_hotels("LIS", IN, OUT, adults=5, rooms=3)
        assert [r["adultsCount"] for r in sent["rooms"]] == [2, 2, 1], sent
        raises(_common.InputError, H.wego_hotels, "LIS", IN, OUT, adults=1, rooms=3)
        raises(_common.InputError, H.trivago_hotels, "Lisbon", IN, OUT, children=2, children_ages=[5])
    raises(_common.InputError, H.nights_between, OUT, IN)


def test_currencies_are_never_relabelled():
    import hotel_compare as C
    import hotels as H
    import skiplagged as K
    from _mcp import McpError
    with patched(H, _sk_tool=lambda *a: "t"), \
            patched(K, _call=lambda *a, **k: {"rooms": [{"title": "R", "totalPriceInDollars": 100}], "pricing": {}}):
        raises(McpError, H.sk_hotel_rooms, 1, IN, OUT, currency="EUR")  # no rate: 100 USD is not 100 EUR
        assert H.sk_hotel_rooms(1, IN, OUT, currency="USD")["rooms"][0]["total"] == 100
    usd = [{"accommodation_name": "A", "deals": [{"price_per_stay": "$300", "currency": "USD"}]}]
    both = [{"accommodation_name": "A", "deals": [{"price_per_stay": "$90", "currency": "USD"},
                                                  {"price_per_stay": "280€", "currency": "EUR"}]}]
    raises(McpError, C.parse_trivago, usd, "EUR")
    assert C.parse_trivago(both, "EUR")[0]["stay"] == 280
    text = {"accommodations": json.dumps(both)}  # Trivago sends the list as a JSON string, too
    with patched(H, _tv_call=lambda *a: text):
        for cur in ("EUR", "eur"):
            assert H.trivago_hotels("Lisbon", IN, OUT, currency=cur)[0]["total"] == 280


def test_best_hotels_filters_after_the_live_check():
    import best_hotels as B
    import hotels as H
    row = {"source": "skiplagged", "name": "Casa Azul", "total": 270.0, "per_night": 90.0, "tax_note": "excl. tax", "id": 7,
           "lat": None, "lon": None, "score": None, "book_url": "u"}
    with patched(H, sk_hotels=lambda *a, **k: [dict(row)],
                 sk_hotel_rooms=lambda *a, **k: {"score": 9.0, "reviews": 5, "rooms": [
                     {"room": "Double Room", "total": 330.0, "sleeps": 2, "refundable": True, "book_url": "b"}]}):
        r = B.best_hotels("Lisbon", IN, OUT, adults=2, currency="EUR", max_night=100, sources=["skiplagged"])
        assert r["rows"] == [] and r["confirmed"] == 0, r["rows"]  # 90 before tax is 110 with tax
        r = B.best_hotels("Lisbon", IN, OUT, adults=2, currency="EUR", max_night=120, sources=["skiplagged"])
        assert r["rows"][0]["best"] == 330.0
    with patched(H, sk_hotels=_offline):
        code, out, _ = run_main(B._main, ["Lisbon", IN, OUT, "--sources", "skiplagged"])
        assert code == 2 and "does NOT mean" in out, out
    assert B.same_hotel({"name": "Hôtel Le Méridien Étoile"}, {"name": "Hotel Le Meridien Etoile"})
    assert B.same_hotel({"name": "上海和平饭店"}, {"name": "上海和平饭店"})


def test_same_hotel_across_sites():
    import hotel_verify as V
    key = V._norm_name
    for a, b, c in (("Holiday Inn Lisbon", "Holiday Inn Express Lisbon", "Lisbon"), ("Hilton London", "Hilton London Airport", "London"),
                    ("Star Hotel", "Star Hostel", "Lisbon"), ("和平饭店", "锦江饭店", "上海")):
        assert key(a, c) != key(b, c), (a, b)
    assert key("Hôtel Méridien", "Paris") == key("Hotel Meridien", "Paris")
    assert key("Lisbon Airport Star Inn", "Lisbon") == key("Star Inn Lisbon Airport", "Lisbon")

    def row(m, total, **k):
        return V._normalise([{"name": "Casa Azul", "price": str(total), **k}], m, "Lisbon", 1, "EUR")[0]
    g = V._group_offers([row("booking", 100), row("booking", 110), row("agoda", 150)])[0]
    assert g["beats_next_by"] == 50  # the next SITE, not the next room of the same site
    g = V._group_offers([row("booking", 100, taxes="+ € 24 taxes and charges"), row("agoda", 120)])[0]
    assert g["merchant"] == "agoda" and g["beats_next_by"] == 4
    far = [row("agoda", 100, _lat=38.71, _lon=-9.14), row("tripcom", 120, _lat=38.76, _lon=-9.10)]
    assert len(V._group_offers(far)) == 2  # one name, 6 km apart


def test_verify_filters_every_site():
    """--stars and --free-cancel hold on every site; a hostel is caught by its property type."""
    import hotel_verify as V

    def rows(m, *hs):
        return V._normalise([{"name": n, "price": "100", "star": s, "cancel": c, "_property_type": t} for n, s, c, t in hs],
                            m, "Lisbon", 3, "EUR")
    data = {"booking": rows("booking", ("B4", "4", True, None), ("B?", "", True, None)),
            "agoda": rows("agoda", ("A2", "2", True, None), ("A4", "4", False, None), ("A?", "", True, "Hostel"))}

    class Resp:
        def read(self):
            return b'{"Browser": "Chrome"}'

    def names(**k):
        with patched(V, _scrape_merchant=lambda m, *a, **kw: (data[m], None, ""), _port=lambda p: 1), \
                patched(V.urllib.request, urlopen=lambda *a, **kw: Resp()):
            return {h["name"] for h in V.verify("Lisbon", IN, OUT, "EUR", adults=2, cache_ttl=0,
                                                merchants=("booking", "agoda"), **k)["hotels"]}
    assert names() == {"B4", "B?", "A2", "A4", "A?"}
    assert names(stars=[4]) == {"B4", "B?", "A4"}  # Booking filters by class itself
    assert names(free_cancel=True) == {"B4", "B?", "A2", "A?"}
    assert "A?" not in names(private_only=True)
    raises(_common.InputError, V._build_nflt, amenities=["wfi"])


def _scrape_page(site, title="", text="", cards=(), host=None):
    """_scrape_merchant's (rows, error) when the site's results page shows this."""
    import browser_session
    import hotel_verify as V
    host = host or f"www.{site}.com"

    def cdp(method, params=None):
        js = (params or {}).get("expression", "")
        value = (json.dumps(list(cards)) if js == V.MERCHANTS[site]["scrape"] else
                 json.dumps([host, title, text]) if "document.title" in js else
                 json.dumps({"n": len(cards), "h": "/s", "d": host, "y": 1}) if "location.pathname" in js else 0)
        return {"result": {"result": {"value": value}}}

    class Session:
        def __init__(self, *a, **k):
            self.cdp = cdp

        def navigate(self, url):
            pass
        on_new_document = navigate

        def close(self, **k):
            pass
    spec = {**V.MERCHANTS[site], "max_wait": 0, "settle": 0, "scrolls": ()}
    with patched(browser_session, BrowserSession=Session), patched(V, MERCHANTS={site: spec}, _wait_for=lambda f, *a, **k: f(),
                                                                   _wait_origin_ready=lambda *a: None, _tripcom_city_id=lambda *a: (None, None)):
        rows, err, _ = V._scrape_merchant(site, "Lisbon", IN, OUT, "EUR", 2, 1, 0, "", 3, 1, False)
    return rows, err


def test_blocked_site_is_not_an_empty_city():
    card = {"name": "Hotel A", "price": "€ 300", "score": "8.1", "href": "https://www.booking.com/hotel/a"}
    rows, err = _scrape_page("booking", cards=[card])
    assert [r["total"] for r in rows] == [300] and err is None, (rows, err)
    assert _scrape_page("booking", text="Lisbon: 0 properties found") == ([], None)  # the site says so itself
    for page, want in (({"title": "Just a moment..."}, "human check"),
                       ({"text": "Verify you are human"}, "human check"),
                       ({"text": ""}, "does not say that there are none"),
                       ({"text": "Lisbon: 310 properties found"}, "does not say that there are none"),
                       ({"text": "Lisbon", "cards": [{**card, "price": ""}]}, "1 hotels, but none with a price")):
        rows, err = _scrape_page("booking", **page)
        assert rows == [] and want in (err or ""), (page, err)


def test_tripcom_puzzle_page_is_named():
    rows, err = _scrape_page("tripcom", host="verify.trip.com", title="Trip.com-Verification")
    assert rows == [] and "human check" in err and "city id" not in err, err
    rows, err = _scrape_page("tripcom", title="Hotels", text="x" * 2000)
    assert "could not resolve Trip.com city id" in err, err


def test_verify_exit_code_and_party():
    """2 = a site failed and nothing was found, 1 = really nothing, 0 = found. The saved party is used."""
    import hotel_verify as V
    import settings as S
    seen = {}

    class Resp:
        def read(self):
            return b'{"Browser": "Chrome"}'

    def run(err, prices, *args):
        def scrape(m, city, ci, co, cur, adults, rooms, children, *a, **k):
            seen.update(adults=adults, rooms=rooms, children=children, ages=k["children_ages"])
            return V._normalise([{"name": "A", "price": p} for p in prices], m, "Lisbon", 3, "EUR"), err, ""
        with patched(V, _scrape_merchant=scrape, _port=lambda p: 1), \
                patched(V.urllib.request, urlopen=lambda *a, **k: Resp()):
            return run_main(V.main, ["Lisbon", IN, OUT, "--currency", "EUR", "--no-cache", *args])
    for args in ((), ("--json",)):
        assert run("blocked", [], *args)[0] == 2 and run(None, [], *args)[0] == 1 and run(None, ["90"], *args)[0] == 0
    out = run("blocked", [])[1]
    assert "no site answered" in out and "does not mean that there are none" in out, out
    saved = {**S.load(quiet=True), "adults": 3, "rooms": 2, "children": 2, "children_ages": [5, 9]}
    with patched(S, load=lambda *a, **k: saved):
        run(None, ["90"])
        assert seen == {"adults": 3, "rooms": 2, "children": 2, "ages": (5, 9)}, seen
        assert "not verified" in run(None, ["90"], "--merchants", "booking,tripcom")[1]
        run(None, ["90"], "--children", "1", "--ages", "7", "--rooms", "1")
        assert seen["ages"] == (7,) and seen["rooms"] == 1, seen
    raises(_common.InputError, V.verify, "Lisbon", IN, OUT, "EUR", children=1)  # no age: no guess


def test_child_ages_reach_the_sites():
    import re
    import hotel_verify as V
    assert "&group_children=2&age=5&age=9&" in V._booking_url("Lisbon", IN, OUT, "EUR", 2, 1, 2, "", children_ages=(5, 9))
    assert "&childages=5,9&" in V._agoda_url("Lisbon", IN, OUT, "EUR", 2, 1, 2, "", city_id=1, children_ages=(5, 9))
    sent = []
    V._agoda_graphql_rows("Lisbon", IN, OUT, "EUR", 2, 1, 2, 1, 1, 3, children_ages=(5, 9),
                          cdp=lambda m, p=None: sent.append(p["expression"]) or {})
    body = json.loads(json.loads(re.search(r"body:(\".*\")\}\);if", sent[0]).group(1)))["variables"]
    assert body["CitySearchRequest"]["searchRequest"]["searchCriteria"]["childAges"] == [5, 9]
    assert body["PricingSummaryRequest"]["pricing"]["occupancy"]["childAges"] == [5, 9]
    link = V._dated_url({"merchant": "booking", "url": "https://b/h"}, {"checkin": IN, "checkout": OUT, "currency": "EUR"}, 2, 1, 2, (5, 9))
    assert "age=5&age=9" in link, link


def test_cleanup_leaves_the_users_own_tabs():
    import browser as B
    import hotel_verify as V
    tabs = [{"id": i, "type": "page", "url": u} for i, u in enumerate((
        "https://www.booking.com/searchresults.html?ss=Rome", "about:blank#ftp-hotel-verify", "https://example.com"))]

    def closed(ours):
        shut = []

        def urlopen(url, timeout=0):
            url = getattr(url, "full_url", url)
            if "/close/" in url:
                shut.append(int(url.rsplit("/", 1)[1]))
            return io.BytesIO(json.dumps(tabs).encode())
        with patched(V, _port=lambda p: 1), patched(B, is_ours=lambda p: ours), patched(V.urllib.request, urlopen=urlopen):
            V.cleanup_tabs(1)
        return shut
    assert closed(False) == [1] and closed(True) == [0, 1], (closed(False), closed(True))


def test_checkin_window():
    import hotel_verify as V
    for window, land, want in (("Until 22:00", "23:30", "LOCKOUT"), ("Until 22:00", "18:00", "OK"), ("From 00:00 to 24:00", "02:00", "OK"),
                               ("From 00:00 to 23:59", "23:30", "OK"), ("From 15:00", "23:30", "OK"), ("From 15:00 to 00:00", "23:30", "LOCKOUT"),
                               ("From 14:00 to 22:00", "20:00", "OK"), ("", "20:00", "?"), ("Until 02:00", "23:30", "OK"),
                               ("Check-in until 01:00", "20:00", "OK"), ("Until 02:00", "01:30", "LOCKOUT"), ("Until 00:00", "20:00", "OK")):
        assert V._lockout(window, land) == want, (window, land, V._lockout(window, land))


def test_geocoder():
    import hotel_verify as V
    assert V._geocode("38.7139, -9.1394") == (38.7139, -9.1394)
    err = io.StringIO()
    with _osm(None), contextlib.redirect_stderr(err):
        assert V._geocode("Rossio, Lisbon") is None
    assert "did not complete" in err.getvalue(), err.getvalue()
    with _osm({"Rossio, Lisbon": [("Rossio", 38.7, -9.1)]}):
        assert V._geocode("Rossio, Lisbon") == (38.7, -9.1)


def test_place_search_cache():
    """An answer is remembered, also an empty one; a network error is not."""
    import geo
    kept = {}
    with _osm(None) as web, patched(geo, cache_get=lambda k, ttl=0: kept.get(k), cache_set=kept.__setitem__):
        raises(geo.GeoUnavailable, geo.nominatim, "Rossio")
        assert not kept
        web.places = {"Rossio": [("Rossio", 38.7, -9.1)]}
        assert geo.nominatim("Rossio")[0]["lat"] == 38.7 and geo.nominatim("Atlantis") == []
        web.places = None
        assert geo.nominatim("Rossio")[0]["lat"] == 38.7 and geo.nominatim("Atlantis") == []


class _Osm:
    """Fake OpenStreetMap place search: {query: [(name, lat, lon), ...]}; places=None = no network."""
    def __init__(self, places):
        self.places, self.asked = places, []

    def __call__(self, req, timeout=0):
        import urllib.parse
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(req.full_url).query)["q"][0]
        self.asked.append(q)
        if self.places is None:
            raise OSError("no network")
        return io.BytesIO(json.dumps([{"name": n, "lat": str(a), "lon": str(b), "display_name": n}
                                      for n, a, b in self.places.get(q, [])]).encode())


@contextlib.contextmanager
def _osm(places):
    import geo
    web = _Osm(places)
    with patched(geo.urllib.request, urlopen=web), patched(geo.time, sleep=lambda s: None), \
            patched(geo, cache_get=lambda *a, **k: None, cache_set=lambda *a, **k: None):
        yield web


_SG, _NY = ("Singapore", 1.35, 103.82), ("Times Square", 40.758, -73.985)


def test_place_lookup_stays_in_the_city():
    import geo
    with _osm({"Singapore": [_SG], "Times Square": [_NY]}):
        assert geo.resolve("Singapore", "Times Square") is None  # New York is not an answer
    local = ("Times Square Cafe", 1.30, 103.85)
    with _osm({"Singapore": [_SG], "Times Square": [_NY, local]}):
        assert geo.resolve("Singapore", "Times Square")["name"] == local[0]  # the bare name may find it in the city
    with _osm({"Orchard, Singapore": [("Orchard", 1.304, 103.832)], "Singapore": [_SG]}):
        assert geo.resolve("Singapore", "Orchard")["lat"] == 1.304
    with _osm({"Times Square": [_NY]}):  # the city is unknown: the bare name proves nothing
        assert geo.resolve("Nowhere", "Times Square") is None


def test_failed_place_lookup_is_not_not_found():
    import area_search as A
    import geo
    with _osm(None):
        raises(geo.GeoUnavailable, geo.resolve, "Singapore", "Orchard")

    def no_poi(*a):
        raise SystemExit("no area POI")
    for places, want in ((None, "did not complete"), ({"Singapore": [_SG]}, "lists no 'Orchard' in Singapore")):
        with _osm(places), patched(A.HV, _port=lambda p: 1), patched(A.TV, resolve_poi=no_poi, PORT=None):
            try:
                A.resolve_place("Singapore", "Orchard")
                raise AssertionError("must raise")
            except RuntimeError as e:
                assert want in str(e) and "--near" in str(e), e


def test_tripcom_place_stays_in_the_city():
    import tripcom_value as T

    def hit(name, lat, lon):
        return {"keyword": {"keywordContentInfo": {"tripType": "LM", "keywordId": 7, "keyword": name, "coordinateItemList": [
            {"coordinateType": "NORMAL", "latitude": lat, "longitude": lon}]}}}

    def run(places, *answers):
        left = [json.dumps({"data": {"mainKeywordList": {"keywords": a}}}) for a in answers]
        with _osm(places), patched(T, _tab=lambda: ({"id": "1"}, lambda *a: None), _close=lambda t: None,
                                   _ev=lambda cdp, js: left.pop(0)):
            return T.resolve_poi("Times Square", "Singapore")
    ny, sg = hit(*_NY), hit("Times Square SG", 1.30, 103.85)
    raises(SystemExit, run, {"Singapore": [_SG]}, [ny], [ny])
    assert run({"Singapore": [_SG]}, [ny], [ny, sg])[3] == "Times Square SG"
    assert run(None, [sg])[3] == "Times Square SG"  # OpenStreetMap is down: the answer for "place, city" is still used


def _frame(data, first):
    return bytes([first, 126]) + len(data).to_bytes(2, "big") + data


def test_browser_socket():
    import hotel_verify as V

    def answer(*chunks):
        a, b = socket.socketpair()
        a.settimeout(5)

        def feed():
            with contextlib.suppress(OSError):  # the reader can finish and close first
                for c in chunks:
                    b.sendall(c)
                    time.sleep(0.02)
                b.shutdown(socket.SHUT_WR)
        threading.Thread(target=feed, daemon=True).start()
        try:
            return V._mk(a)("X")
        finally:
            a.close()
            b.close()
    msg = json.dumps({"id": 1, "result": "x" * 300}).encode()
    whole = _frame(msg, 0x81)
    assert answer(whole[:1], whole[1:3], whole[3:50], whole[50:])["result"] == "x" * 300      # split anywhere
    assert answer(_frame(msg[:90], 0x01), b"\x89\x00", _frame(msg[90:], 0x80))["id"] == 1      # fragments, ping between
    raises(ConnectionError, answer, whole[:40])                                              # the tab died


def test_browser_address():
    import browser as B
    with patched(B, _version=lambda *a, **k: {"Browser": "x"}):
        for url, want in (("9222", 9222), ("http://localhost:9333/", 9333)):
            os.environ["FTP_CDP_URL"] = url
            assert B.port(quiet=True) == want
        for url in ("http://other-pc:9222", "localhost"):
            os.environ["FTP_CDP_URL"] = url
            raises(B.NoBrowser, B.port, quiet=True)
        del os.environ["FTP_CDP_URL"]

    def hang(cmd, **k):
        raise subprocess.TimeoutExpired(cmd, 1)
    with patched(B.shutil, which=lambda n: "agent-browser"), patched(B.subprocess, run=hang):
        assert B._agent_browser() is None  # find() goes on to the next browser


def test_google_hotels_retries_and_never_caches_nothing():
    import hotel_fares as G
    calls = []

    def empty(*a):
        calls.append(1)
        return "<html></html>"  # fetch() returns the page HTML
    with patched(G, fetch=empty, backoff=lambda *a: None, throttle=lambda *a, **k: None) if hasattr(G, "backoff") else \
            patched(_common, backoff=lambda *a: None):
        for _ in range(2):
            raises(RuntimeError, G.run, "Lisbon", IN, OUT, currency="EUR", tries=1)
        assert len(calls) == 2, "an empty page must be asked again, not served from the cache"
        with patched(G, fetch=_offline):
            raises(RuntimeError, G.run, "Porto", IN, OUT, currency="EUR", tries=2)
            r = G.run_flex("Porto", IN, OUT, span=1, currency="EUR", tries=1)
            assert len(r) == 3 and all(s["error"] and s["lowest"] is None for s in r)


class _GoogleHotels:
    """Fake Google: answers in turn; each new client is counted. An answer is (status, location, body)."""
    def __init__(self, *answers):
        self.answers, self.asked, self.clients = list(answers), [], 0

    def Client(self, impersonate=None, follow_redirects=True):
        assert follow_redirects is False, "the redirect goes to a page that robots.txt disallows"
        self.clients += 1
        return self

    def set_cookies(self, url, cookies):
        assert (url, cookies) == ('https://www.google.com', {'SOCS': 'CAE='})

    def get(self, url, **k):
        self.asked.append(url)
        status, to, body = self.answers.pop(0)
        return type("R", (), {"status_code": status, "headers": {"Location": to} if to else {}, "text": body,
                              "content": body.encode()})()


@contextlib.contextmanager
def _google_hotels(*answers):
    import hotel_fares as G
    import transport
    web = _GoogleHotels(*answers)
    old = sys.modules.get("primp")
    sys.modules["primp"] = web
    transport.new_primp_client()
    _common.cache_clear()
    try:
        with patched(G, backoff=lambda *a: None, throttle=lambda *a, **k: None):
            yield web
    finally:
        sys.modules.pop("primp") if old is None else sys.modules.__setitem__("primp", old)
        transport.new_primp_client()
        _common.cache_clear()


_GH_PAGE = (200, "", "<div class='uaTTDe'><h2>Hotel A</h2><a href='/travel/hotels/entity/1'></a><b>€100 €300 total 3 nights</b></div>")
_GH_OTHER = (302, "https://www.google.com/travel/search?q=lisbon", "")


def test_google_hotels_other_page_is_asked_again():
    import hotel_fares as G
    with _google_hotels(_GH_OTHER, _GH_OTHER, _GH_PAGE) as web:
        assert G.run("Lisbon", IN, OUT, currency="EUR")[1] == 300
        assert len(web.asked) == 3 and web.clients == 3, (web.asked, web.clients)  # one session keeps its page
        assert all("/travel/hotels/lisbon" in u for u in web.asked), web.asked
    with _google_hotels(_GH_OTHER, _GH_OTHER) as web:
        e = raises(RuntimeError, G.run, "Lisbon", IN, OUT, currency="EUR", tries=2)
        assert "other results page" in e and "best_hotels.py" in e, e


def test_google_hotels_refusal_stops():
    import hotel_fares as G
    for no in ((429, "", ""), (403, "", ""), (302, "https://www.google.com/sorry/index?continue=x", "")):
        with _google_hotels(no, _GH_PAGE) as web:
            e = raises(RuntimeError, G.run, "Lisbon", IN, OUT, currency="EUR")
            assert "refused" in e and "best_hotels.py" in e, e
            raises(RuntimeError, G.run, "Porto", IN, OUT, currency="EUR")  # also another search, for 10 minutes
            assert G.fetch_offers("/travel/hotels/entity/1", client=web)["status"] == "error"
            assert len(web.asked) == 1, web.asked
    with _google_hotels((429, "", ""), _GH_PAGE) as web:  # a refusal of a seller page counts too
        assert G.fetch_offers("/travel/hotels/entity/1", client=web, retries=3)["status"] == "error"
        raises(RuntimeError, G.run, "Lisbon", IN, OUT, currency="EUR")
        assert len(web.asked) == 1, web.asked


def test_area_google_uses_positions_from_the_page():
    import area_search as A
    row = {"name": "Hotel A", "price": 300, "rating": 4.2, "url": "https://www.google.com/travel/hotels/entity/1"}
    opened = []
    common = dict(currency="EUR", adults=1, children=0, children_ages=(), rooms=1, km=2, limit=30, port=None, pages=1)

    def entity(url):
        opened.append(url)
        return 'x data:[[null,"Hotel B",[[38.71,-9.14],["addr"]]'
    with patched(A.HF, run=lambda *a, **k: (3, 300, [{**row, "lat": 38.71, "lon": -9.14}, {**row, "name": "Hotel B"}]),
                 entity_page=entity):
        rows, err = A._source_google("Lisbon", "Baixa", IN, OUT, {"lat": 38.71, "lon": -9.14}, **common)
    assert err is None and [r["name"] for r in rows] == ["Hotel A", "Hotel B"] and len(opened) == 1, (rows, opened)


def _merged(name, best, source="wego", tax=True, **k):
    """One best_hotels row."""
    return {"name": name, "best": best, "best_source": source, "tax_known": tax, "prices": {source: best},
            "links": {source: "https://x/" + source}, "notes": {}, "score": 8.0, **k}


def _merged_answer(*rows, **sources):
    return {"rows": list(rows), "nights": 3, "currency": "EUR", "sources": sources or {"wego": {"ok": True, "rows": len(rows)}}}


def test_area_search_leaves_google_out_unless_asked():
    import area_search as A
    asked = []

    def source(name):
        return lambda *a, **k: (asked.append(name), ([A._offer(name, "H", 100, 0.1, 8.0, "u")], None))[1]
    poi = {"name": "Baixa", "lat": 38.71, "lon": -9.14}
    with patched(A, _FNS={s: source(s) for s in A.SOURCES}, resolve_place=lambda *a, **k: poi):
        with patched(A.HV, _port=lambda p: 1):
            A.search("Lisbon", "Baixa", IN, OUT, currency="EUR")
            assert sorted(asked) == ["agoda", "booking", "tripcom", "wego"], asked
            asked.clear()
            code, out, _ = run_main(A._main, ["Lisbon", "Baixa", IN, OUT, "--sources", "google", "--currency", "EUR"])
            assert asked == ["google"] and code == 0 and "resort fee" not in out, out
            code, out, _ = run_main(A._main, ["Lisbon", "Baixa", IN, OUT, "--sources", "wego", "--currency", "EUR"])
            assert "resort fee" in out, out


def test_trip_planner_hotels_come_from_best_hotels():
    import best_hotels as BH
    import hotel_fares as G
    import trip_planner as T
    seen = {}

    def answer(*rows, **sources):
        def best_hotels(*a, **k):
            seen.update(k)
            return _merged_answer(*rows, **sources)
        return best_hotels

    def no_google(*a, **k):
        raise AssertionError("trip_planner asked Google Hotels")
    fares = lambda *a, **k: [{"price": 100.0, "stops": 0, "dur_min": 60, "depart": "10:00", "arrive": "11:00", "airlines": "X"}]
    argv = ["FRA", f"Lisbon:LIS:{IN}:{OUT}", "--currency", "EUR", "--adults", "2", "--rooms", "2", "--no-cache"]
    with patched(T, fares=fares), patched(G, run=no_google):
        # a price without tax is not the lowest price of the stay; a dorm bed is named as one
        rows = (_merged("No Tax Inn", 90.0, "skiplagged", tax=False), _merged("Dorm", 120.0, room_kind="shared"), _merged("B", 200.0))
        with patched(BH, best_hotels=answer(*rows, wego={"ok": True, "rows": 3}, trivago={"ok": False, "error": "offline"})):
            code, out, _ = run_main(T._main, argv)
            assert code == 0 and "GRAND TOTAL: EUR 320" in out and "SHARED ROOM" in out, out
            assert "resort fee" in out and "trivago" in out, out
            assert (seen["adults"], seen["rooms"], seen["cache_ttl"]) == (2, 2, 0), seen
            r = T.plan("FRA", [("Lisbon", "LIS", IN, OUT)], currency="EUR", adults=2)
            assert r["hotels"][0]["source"] == "best_hotels" and r["hotels"][0]["picks"][0]["price"] == 120.0, r
        with patched(BH, best_hotels=answer(wego={"ok": False, "error": "offline"})):
            code, out, _ = run_main(T._main, argv)
            assert code == 2 and "TOTAL INCOMPLETE" in out and "offline" in out, out


def test_best_hotels_warns_about_fees_paid_at_the_hotel():
    import best_hotels as BH
    row = _merged("H", 100.0, reviews=5)
    r = {**_merged_answer(row, wego={"ok": True, "rows": 1, "secs": 1}), "city": "X", "checkin": IN, "checkout": OUT,
         "adults": 1, "children": 0, "rooms": 1, "confirmed": 0}
    with patched(BH, best_hotels=lambda *a, **k: r):
        code, out, _ = run_main(BH._main, ["X", IN, OUT])
    assert code == 0 and "resort fee" in out, out


def test_fli_base64_warning_is_hidden():
    """Python 3.15 warns when fli decodes Google's currency token; the user can do nothing about it."""
    import warnings
    from fli.core import currency
    with warnings.catch_warnings(record=True) as seen:
        currency._decode_token("ab+/ab+/")
    assert not seen, [str(w.message) for w in seen]


def test_names_in_other_scripts():
    import hotel_compare as C
    import hotel_watch as W
    long = "東京ステーションホテル丸の内駅前別館プレミアムスイートレジデンス新館アネックス"
    s = C._short(long * 2, 40)
    assert len(s) == 40 and s.startswith("東京") and C._short("Hotel  A", 40) == "Hotel A"
    assert W.pick_hotel("Hotel Sao Jose", ["Hotel São José", "Hotel Porto"]) == 0
    code, out, err = 0, "", ""
    try:
        code, out, err = run_main(W._main, ["Hotel X", "Lisbon", IN, OUT, "--paid", "nan", "--currency", "EUR", "--adults", "2"])
    except SystemExit as e:
        code = e.code
    assert code == 2 and "FAULT" not in out, (code, out)  # refused before any check: it could never alert


def test_nights_when_the_clocks_change():
    """Three nights over the weekend that loses an hour are three nights (it was 71 h // 24 = 2)."""
    y = date.today().year + 1
    sunday = [d for d in (date(y, 3, k) for k in range(1, 15)) if d.weekday() == 6][1]  # US rule: 2nd Sunday
    code = ("import hotel_verify as V, tripcom_value as T\n"
            "T.resolve_poi = lambda k, city=None: ('1', 0.0, 0.0, 'P')\n"
            "V._tripcom_scrape = lambda *a, **k: (print('NIGHTS', a[7]), ([], None, ''))[1]\n"
            f"T.area('Boston', 'x', '{sunday - timedelta(days=1)}', '{sunday + timedelta(days=2)}', 5, 1)")
    p = subprocess.run([sys.executable, "-B", "-c", code], cwd=HERE, env={**os.environ, "TZ": "EST5EDT"},
                       capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert "NIGHTS 3" in p.stdout, (p.stdout, p.stderr[-300:])


def test_exit_code_says_if_the_search_was_complete():
    """0 = found, 1 = complete and nothing found, 2 = not complete. The same with and without --json."""
    import best_fares as B
    import best_hotels as BH
    import discover as D
    import flight_prices as F
    import kiwi
    from _mcp import McpError

    def dead(*a, **k):
        raise McpError("offline")
    err = _common.SearchBackendError(13, 94)

    def fault(*a, **k):
        raise err
    ok, bad = {"ok": True, "rows": 0, "secs": 1}, {"ok": False, "error": "offline"}
    hotels = lambda **src: lambda *a, **k: {"city": "X", "checkin": IN, "checkout": OUT, "nights": 3, "adults": 1, "children": 0,
                                            "rooms": 1, "rows": [], "currency": "USD", "sources": src}
    for js in ([], ["--json"]):
        def check(main, argv, want):
            code, out, _ = run_main(main, argv + js)
            assert code == want, (main.__module__, js, code, want, out)
            if js and out.strip():
                json.loads(out)
        flight = ["JFK", "LHR", IN]
        for google, wego, want in ((dead, dead, 2), (lambda *a: [], dead, 2), (lambda *a: [], lambda *a: [], 1),
                                   (lambda *a: [_row(["BA3"], 300.0, direct=True)], dead, 0)):
            with patched(B, _google=google, _wego=wego):
                check(B._main, flight + ["--no-cache"], want)
        for src, want in (({"wego": bad, "trivago": bad}, 2), ({"wego": bad, "trivago": ok}, 2), ({"wego": ok}, 1)):
            with patched(BH, best_hotels=hotels(**src)):
                check(BH._main, ["X", IN, OUT], want)
        for fares, want in ((fault, 2), (lambda *a, **k: [], 1)):
            with patched(D, fares=fares):
                check(D._main, ["LHR", IN, "--dests", "BCN"], want)
            with patched(F, fares=fares, _fallback_print=lambda *a: None):
                check(F._main, flight, want)
        with patched(kiwi, kiwi_flights=dead):
            check(kiwi._main, flight, 2)


def test_cache_leaves_no_temp_files():
    def locked(*a):
        raise PermissionError("another run has the file open")
    with patched(_common.os, replace=locked):
        _common.cache_set(("locked",), 1)
    assert not [f for f in os.listdir(_common.CACHE_DIR) if f.endswith(".tmp")]


def test_unified_cli():
    import importlib
    import travelsleuth as CLI
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = CLI._main(["--help"])
    out = buf.getvalue()
    assert code == 0 and "flights" in out and "hotel-verify" in out and "trip" in out, out
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = CLI._main(["cache", "path"])
    assert code == 0 and buf.getvalue().strip() == _common.CACHE_DIR
    for c in ("hotel-fares", "settings"):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = CLI._main([c, "--help"])
        assert code == 0 and len(buf.getvalue().strip()) > 50, c
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        code = CLI._main(["nope"])
    assert code == 2 and "unknown command" in err.getvalue()
    for _, cmds in CLI.GROUPS:
        for cmd, mod_name, attr, _ in cmds:
            mod = importlib.import_module(mod_name)
            assert callable(getattr(mod, attr)), (cmd, mod_name, attr)


def test_cache_tool():
    import cache as CT
    _common.cache_set(("cachetool", 1), {"x": [1, 2, 3]})
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = CT._main(["list", "--json", "--limit", "50"])
    entries = json.loads(buf.getvalue())["entries"]
    assert code == 0 and any(e["key"] == ["cachetool", 1] for e in entries), entries
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = CT._main(["stats", "--json"])
    st = json.loads(buf.getvalue())
    assert code == 0 and st["entries"] >= 1 and st["bytes"] > 0
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = CT._main(["clear", "--older-than", "999999", "--json"])
    assert code == 0 and json.loads(buf.getvalue())["removed"] == 0
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = CT._main(["clear", "--json"])
    assert code == 0 and json.loads(buf.getvalue())["removed"] >= 1


def test_cache_survives_damage():
    _common.cache_set(("k",), [1])
    assert _common.cache_get(("k",)) == [1]
    p = _common._key_path(("k",))
    for text in ("[]", "{", '{"ts": "x", "val": 1}', '{"ts": 9999999999, "val": 1}'):
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)
        assert _common.cache_get(("k",)) is None, text


def test_depart_hour_and_empty_grid():
    import best_fares as B
    import hotel_compare as C
    assert B._depart_hour("08:30") == 8 and B._depart_hour("2027-03-10T19:25:00") == 19
    assert B._depart_hour("bad") is None and B._depart_hour(None) is None
    o = {k: None for k in ("max_stops", "no_self_transfer", "direct_only", "airlines", "depart_before",
                           "max_hours", "ground")}
    o.update(direct_only=False, depart_after=8, depart_before=20)
    row = {"to": "LHR", "stops": 0, "key": ("BA1",), "dur_min": 60}
    assert B._keep({**row, "depart": "2027-03-10T19:25:00"}, "LHR", o) is True
    assert B._keep({**row, "depart": "2027-03-10T05:00:00"}, "LHR", o) is False
    raises(_common.InputError, C.grid, [], os.path.join(tempfile.gettempdir(), "x.jpg"))


def test_hotel_source_cache():
    import hotels as H
    calls = []

    def tv(tool, args):
        calls.append(tool)
        return {"accommodations": [{"accommodation_name": "Cacheville Inn",
                                    "review_rating": "8.1",
                                    "deals": [{"price_per_stay": "300 EUR", "currency": "EUR",
                                               "advertiser": "A", "deal_url": "u"}]}]}
    with patched(H, _tv_call=tv):
        r1 = H.trivago_hotels("Cacheville", IN, OUT, currency="EUR", cache_ttl=3600)
        r2 = H.trivago_hotels("Cacheville", IN, OUT, currency="EUR", cache_ttl=3600)
        assert len(r1) == 1 and r1 == r2 and len(calls) == 1, calls
        H.trivago_hotels("Cacheville", IN, OUT, currency="EUR", cache_ttl=0)
        assert len(calls) == 2


def test_watch_json_outputs():
    import fare_watch as FW
    import hotel_watch as HW
    d = tempfile.mkdtemp()
    with patched(FW, check=lambda *a, **k: {"status": "ok", "price": 250.0, "flights": ["BA112"],
                                            "rows": 3, "link": "u"}):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = FW._main(["JFK", "LHR", IN, "--currency", "USD", "--below", "300", "--json",
                             "--file", os.path.join(d, "f.jsonl")])
        j = json.loads(buf.getvalue())
        assert code == 3 and j["status"] == "ok" and j["alert"] is True and j["recorded"] is True
        assert j["price"] == 250.0 and j["alerts"] == ["at/below target 300"]
    with patched(FW, check=lambda *a, **k: {"status": "fault", "error": "boom"}):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = FW._main(["JFK", "LHR", IN, "--currency", "USD", "--json",
                             "--file", os.path.join(d, "f2.jsonl")])
        j = json.loads(buf.getvalue())
        assert code == 2 and j["status"] == "fault" and j["recorded"] is False
    with patched(HW, check=lambda *a, **k: {"status": "ok", "price": 300.0, "source": "trivago",
                                            "seller": "Trivago", "hotel": "Hotel X", "link": "u"}):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = HW._main(["Hotel X", "Town", IN, OUT, "--paid", "400", "--currency", "USD",
                             "--adults", "1", "--json", "--file", os.path.join(d, "h.jsonl")])
        j = json.loads(buf.getvalue())
        assert code == 3 and j["status"] == "ok" and j["alert"] is True and j["price"] == 300.0
        assert j["recorded"] is True and "ALERT" in j["message"]


def test_live_fx_with_cache_and_fallback():
    import urllib.request
    _common.cache_clear()

    class R:
        def read(self):
            return json.dumps({"rates": {"USD": 1, "EUR": 0.5, "GBP": 0.8}}).encode()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    with patched(urllib.request, urlopen=lambda *a, **k: R()):
        rate, src, ts = _common.fx_rate("EUR", fetch=True)
    assert abs(rate - 2.0) < 1e-9 and src == "live" and ts
    assert "live" in _common.fx_note("EUR")
    rate2, src2, _ = _common.fx_rate("EUR")  # served from cache, no network
    assert src2 == "live" and abs(rate2 - 2.0) < 1e-9
    _common.cache_clear()
    with patched(urllib.request, urlopen=lambda *a, **k: (_ for _ in ()).throw(OSError("offline"))):
        rate3, src3, ts3 = _common.fx_rate("EUR", fetch=True)
    assert abs(rate3 - 1.08) < 1e-9 and src3 == "approx" and ts3 is None
    assert "approx" in _common.fx_note("EUR")
    _common.cache_clear()


def test_google_hotels_adults_encoded():
    import base64
    import hotel_fares as G
    marker = G._ld(1, G._vint(1, 3))
    child_marker = G._ld(1, G._vint(1, 2) + G._vint(2, 5))
    for n in (1, 2, 3, 4):
        ts = G.build_ts("Lisbon", IN, OUT, "EUR", adults=n)
        b = base64.urlsafe_b64decode(ts + "=" * (-len(ts) % 4))
        assert b.count(marker) == n, (n, b.count(marker))
    ts = G.build_ts("Lisbon", IN, OUT, "EUR", adults=2, children_ages=(5,))
    b = base64.urlsafe_b64decode(ts + "=" * (-len(ts) % 4))
    assert b.count(marker) == 2 and b.count(child_marker) == 1
    # field 2.2 marks a customised party (0 only for the default 2 adults)
    one_adult = base64.urlsafe_b64decode(G.build_ts("Lisbon", IN, OUT, "EUR", adults=1)
                                         + "=" * (-len(G.build_ts("Lisbon", IN, OUT, "EUR", adults=1)) % 4))
    assert G._ld(2, marker + G._vint(2, 1)) in one_adult
    two_adults = base64.urlsafe_b64decode(G.build_ts("Lisbon", IN, OUT, "EUR", adults=2)
                                          + "=" * (-len(G.build_ts("Lisbon", IN, OUT, "EUR", adults=2)) % 4))
    assert G._ld(2, marker + marker + G._vint(2, 0)) in two_adults
    raises(_common.InputError, G.build_ts, "Lisbon", IN, OUT, "EUR", children_ages=(18,))
    calls = []

    page = ("<div class='uaTTDe'><h2 class='BgYkof'>Hotel A</h2><a href='/travel/x'></a>"
            "<b>€100 €300 total 3 nights</b></div>")

    def fetch(params, location):
        calls.append(params["ts"])
        return page
    _common.cache_clear()
    with patched(G, fetch=fetch, throttle=lambda *a, **k: None, backoff=lambda *a, **k: None):
        a = G.run("AdultTestCity", IN, OUT, currency="EUR", adults=1, tries=1, cache_ttl=3600)
        b = G.run("AdultTestCity", IN, OUT, currency="EUR", adults=4, tries=1, cache_ttl=3600)
        c = G.run("AdultTestCity", IN, OUT, currency="EUR", adults=4, children_ages=(5,),
                  tries=1, cache_ttl=3600)
    assert len(calls) == 3 and calls[0] != calls[1] and calls[1] != calls[2]
    assert a[1] == b[1] == c[1] == 300.0


def test_hotel_fares_verify_occupancy():
    import hotel_fares as G
    import hotel_verify as HV
    fake = {"hotels": [{"name": "Hotel A", "total": 300, "per_night": 100, "merchant": "booking",
                        "score": 8.5, "room_type": "private", "url": "u", "offers": []}],
            "merchants": ["booking", "agoda"]}

    def verify(location, ci, co, **kw):
        assert kw["adults"] == 2 and kw["currency"] == "EUR", kw
        return fake
    with patched(HV, verify=verify):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = G.main(["Lisbon", IN, OUT, "2", "3", "EUR", "--verify", "--json"])
        d = json.loads(buf.getvalue())
    assert code == 0 and d["mode"] == "verify" and d["adults_applied"] is True
    assert d["children_applied"] is True and d["hotels"][0]["total"] == 300


def test_rate_limit_caches():
    import hotel_compare as C
    import hotelist
    calls = []

    def fake_hotelist(tool, args):
        calls.append(args)
        return {"name": "Cache Hotel", "ai_rating": 8.5, "rating_breakdown": {"cleanliness": 9},
                "pros": ["ok"], "cons": [], "url": "u"}
    rows = [{"name": "Cache Hotel"}]
    with patched(hotelist, call=fake_hotelist):
        C.add_hotelist(rows, "HotelistCacheCity")
        C.add_hotelist([{"name": "Cache Hotel"}], "HotelistCacheCity")
    assert len(calls) == 1 and rows[0]["hotelist"]["ai_rating"] == 8.5

    import wego as W
    trip = {"tripId": "id:A~17~0215~0935-B~4U~1200", "pricePerPerson": 100,
            "legs": [{"stopsCount": 0, "departureTime": "10:00", "arrivalTime": "12:00",
                      "durationMinutes": 120, "airlineName": "X", "arrivalAirportCode": "BBB",
                      "departureAirportCode": "AAA", "airlineCode": "BA"}],
            "handoffUrl": "https://x/?integration_code=ba.com"}
    resp = {"search": {"id": "s"}, "status": "complete", "trips": [trip],
            "metadata": {"totalCandidates": 1}, "filterOptions": {"bookingSites": [], "airlines": []}}

    class Fake:
        n = 0

        def call(self, tool, args):
            Fake.n += 1
            return resp
    with patched(W, _c=lambda: Fake()):
        r1 = W.wego_flights("AAA", "BBB", IN, currency="USD", cache_ttl=3600)
        r2 = W.wego_flights("AAA", "BBB", IN, currency="USD", cache_ttl=3600)
    assert Fake.n == 1 and r1["rows"] == r2["rows"] and len(r1["rows"]) == 1


def test_dealbreakers_negation():
    import hotel_reviews as R
    revs = [{"cons": "Very quiet, not noisy at all. No bugs and no hidden fees.",
             "date": "2026-01-01", "rating": 8},
            {"cons": "No hot water and no wifi. Not clean room.", "date": "2026-01-02", "rating": 5}]
    p = {x["problem"]: x for x in R.dealbreakers(revs)["problems"]}
    assert "noise" not in p and "bugs" not in p and "fees" not in p, p
    assert p["shower or water"]["count"] == 1 and p["wifi"]["count"] == 1
    assert p["dirt or smell"]["count"] == 1 and "not clean" in p["dirt or smell"]["quote"].lower()
    clean = [{"cons": "Non-smoking room and a smoke-free property. It didn't smell and wasn't noisy.",
              "date": "2026-01-03", "rating": 9}]
    assert R.dealbreakers(clean)["problems"] == []
    words = [{"cons": "We were a party of 2; the smoke alarm worked and the room smelled nice. "
                       "Stainless steel kettle.",
              "date": "2026-01-04", "rating": 9}]
    assert R.dealbreakers(words)["problems"] == [], R.dealbreakers(words)


def test_hotel_watch_verify_source():
    import hotel_watch as HW
    import hotel_verify as HV
    fake = {"hotels": [{"name": "Hotel X", "total": 350, "per_night": 117, "merchant": "agoda",
                        "offers": [{"merchant": "agoda"}], "url": "u"}]}
    with patched(HV, verify=lambda *a, **k: fake):
        q = HW.verify_quote("Hotel X", "Town", IN, OUT, adults=1, rooms=1, currency="USD",
                            merchants=("agoda",))
    assert q["status"] == "ok" and q["price"] == 350 and q["source"] == "verify" and q["seller"] == "agoda"
    with patched(HW, trivago_quote=lambda *a, **k: {"status": "ok", "price": 390, "seller": "T",
                                                   "hotel": "Hotel X", "source": "trivago", "link": "u"}):
        with patched(HV, verify=lambda *a, **k: fake):
            best = HW.check("Hotel X", "Town", IN, OUT, adults=1, rooms=1, currency="USD",
                            country="US", use_verify=True)
    assert best["source"] == "verify" and best["price"] == 350, best


def test_extra_json_outputs():
    import trip_planner as T
    import scan_legs as SL

    def fares(*a, **k):
        return [{"price": 100.0, "stops": 0, "dur_min": 60, "depart": "10:00", "arrive": "11:00",
                 "airlines": "X"}]
    with patched(T, fares=fares, hotel_run=lambda *a, **k: (3, 300.0, [{"name": "H"}])):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = T._main(["FRA", f"Lisbon:LIS:{IN}:{OUT}", "--currency", "EUR", "--json"])
        d = json.loads(buf.getvalue())
        assert code == 0 and d["grand_total"] == 500.0 and len(d["flights"]) == 2
    with patched(SL, fares=lambda *a, **k: [{"price": 123.0, "stops": 0, "dur_min": 60,
                                              "airlines": "X"}]):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = SL._main([f"[('JFK','LHR','{IN}')]", "--json"])
        d = json.loads(buf.getvalue())
        assert code == 0 and d["summary"]["priced"] == 1 and d["legs"][0]["price"] == 123.0


def test_adaptive_throttle():
    from _common import _BASE_GAP_S, pacer
    p = pacer("test_bucket")
    p.gap, p.last = _BASE_GAP_S, float("-inf")
    p.fault()
    g1 = p.gap
    assert g1 > _BASE_GAP_S, (g1, _BASE_GAP_S)
    p.fault()
    assert p.gap > g1
    for _ in range(400):
        p.ok()
    assert p.gap == _BASE_GAP_S, p.gap
    # an explicit min_gap still wins over the adaptive gap
    assert _common.throttle.__defaults__ == (None, None)
    _common.throttle(0, name="test_bucket")
    # separate buckets do not share their gap
    other = pacer("test_bucket_2")
    assert other.gap == _BASE_GAP_S


def test_tripcom_area_global_fallback():
    """Trip.com's POI filter is China-only; an empty result must fall back to a city search + km filter."""
    import tripcom_value as T
    import hotel_verify as HV
    poi = (38.7105, -9.1421)
    near = {"name": "Near", "total": 100, "lat": poi[0] + 0.001, "lon": poi[1], "room_type": "private",
            "url": "https://www.trip.com/hotels/detail/?hotelId=1&x=1", "score": 8.1, "review_count": 50,
            "room_name": "Private room"}
    far = {**near, "name": "Far", "total": 50, "lat": poi[0] + 0.06, "url": "https://www.trip.com/hotels/detail/?hotelId=2&x=1"}
    calls = {"n": 0}

    def scrape(*a, **k):
        calls["n"] += 1
        return ([], None, "u") if calls["n"] < 3 else ([near, far], None, "u")

    with patched(T, resolve_poi=lambda k, city=None: ("1", poi[0], poi[1], "Baixa-Chiado")), \
            patched(HV, _tripcom_scrape=scrape), patched(T, PORT=None):
        res = T.area_rows("Lisbon", "Baixa-Chiado", IN, OUT, max_pages=1, max_km=2)
    assert res["fallback"] is True and calls["n"] == 3, (res, calls)
    assert [r["name"] for r in res["rows"]] == ["Near"] and res["rows"][0]["km"] < 1, res["rows"]
    assert T.filter_near([near, far], *poi, max_km=2)[0]["name"] == "Near"


def test_area_search_combines_sources():
    """area_search merges source rows, filters by km and keeps per-source failures visible."""
    import area_search as A
    old = dict(A._FNS)
    try:
        def good(src):
            def fn(city, keyword, ci, co, poi, **k):
                return [A._offer(src, f"{src} hotel", 100, 0.4, 8.5, "https://x")], None
            return fn

        def bad(city, keyword, ci, co, poi, **k):
            return [], "boom"

        A._FNS.update({"google": good("google"), "wego": good("wego"), "booking": bad})
        with patched(A, resolve_place=lambda *a, **k: {"name": "Baixa", "lat": 38.71, "lon": -9.14}), \
                patched(A.HV, _port=lambda p: p or 1234):
            r = A.search("Lisbon", "Baixa", IN, OUT, near=(38.71, -9.14), sources="google,wego,booking", km=2)
            assert set(r["sources"]) == {"google", "wego", "booking"}
            assert r["sources"]["google"]["count"] == 1 and r["sources"]["google"]["rows"][0]["km"] < 1
            assert r["sources"]["booking"]["ok"] is False and r["sources"]["booking"]["error"] == "boom"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = A._main(["Lisbon", "Baixa", IN, OUT, "--near", "38.71,-9.14", "--sources", "wego", "--json"])
        d = json.loads(buf.getvalue())
        assert code == 0 and d["sources"]["wego"]["count"] == 1, d
    finally:
        A._FNS.clear()
        A._FNS.update(old)
    html = 'x data:[[null,"The Central House Lisbon Baixa",[[38.7130977,-9.136829],["addr"]]'
    assert A._google_coords_from_html(html, "The Central House Lisbon Baixa") == (38.7130977, -9.136829)
    assert A._google_coords_from_html("<html></html>", "X") is None


def test_gf_page_round_trip_token():
    """Public page transport builds round-trip tfs tokens (two segments, trip type 1) and keeps
    one-way type 2; the newer encoder also carries passenger fields correctly."""
    import base64
    import gf_page as GP

    def fields(raw):
        i, out = 0, []
        while i < len(raw):
            tag = 0; shift = 0
            while True:
                b = raw[i]; i += 1
                tag |= (b & 0x7f) << shift
                if not b & 0x80:
                    break
                shift += 7
            f, w = tag >> 3, tag & 7
            if w == 0:
                v = 0; shift = 0
                while True:
                    b = raw[i]; i += 1
                    v |= (b & 0x7f) << shift
                    if not b & 0x80:
                        break
                    shift += 7
                out.append((f, v, b""))
            elif w == 2:
                ln = 0; shift = 0
                while True:
                    b = raw[i]; i += 1
                    ln |= (b & 0x7f) << shift
                    if not b & 0x80:
                        break
                    shift += 7
                out.append((f, None, raw[i:i + ln])); i += ln
        return out

    raw = base64.urlsafe_b64decode(GP.encode_tfs("JFK", "LHR", IN, OUT, adults=2, children=1) + "==")
    fs = fields(raw)
    assert sum(1 for f, _, _ in fs if f == 3) == 2 and [v for f, v, _ in fs if f == 19] == [1]
    assert [v for f, v, _ in fs if f == 8] == [1, 1, 2]
    one = fields(base64.urlsafe_b64decode(GP.encode_tfs("JFK", "LHR", IN) + "=="))
    assert sum(1 for f, _, _ in one if f == 3) == 1 and [v for f, v, _ in one if f == 19] == [2]


def _flight(code, num, dep, arr, day, price, stops=0):
    from datetime import datetime
    from fli.models import Airline, Airport, FlightLeg, FlightResult
    t = datetime.fromisoformat(day + "T08:00:00")
    leg = FlightLeg(airline=getattr(Airline, code), flight_number=num, departure_airport=getattr(Airport, dep),
                    arrival_airport=getattr(Airport, arr), departure_datetime=t,
                    arrival_datetime=t + timedelta(hours=5), duration=300)
    return FlightResult(legs=[leg], price=price, duration=300, stops=stops)


def _rt_fares(outs=None, backs=None, rpc=None, **kw):
    """fares() for a return trip. `rpc`: pairs from the main endpoint; None = it faults and the page is read.
    `backs`: outbound flight number -> its return page (rows or an exception). Returns (rows or error, asked)."""
    import flight_prices as F
    import gf_page as GP
    asked = []

    class Rpc:
        def search(self, *a, **k):
            if rpc is None:
                raise _common.SearchBackendError(13, 94)
            return rpc

    def page(dep, arr, day, ret=None, *, selected=None, **k):
        if selected is None:
            return {"flights": list(outs)}
        num = selected.legs[0].flight_number
        asked.append(num)
        if isinstance(backs[num], Exception):
            raise backs[num]
        return {"flights": list(backs[num])}
    with patched(F, SearchFlights=Rpc, backoff=lambda *a, **k: 0, throttle=lambda *a, **k: None), \
            patched(GP, read_page=page):
        try:
            return F.fares("JFK", "LAS", IN, ret=OUT, currency="USD", cache_ttl=0, **kw), asked
        except _common.SearchBackendError as e:
            return e, asked


def _pairs(rows):
    assert not isinstance(rows, Exception), rows
    return [(r["outbound"]["flight_numbers"][0], r["return"]["flight_numbers"][0], r["price"]) for r in rows]


def test_return_price_belongs_to_the_pair():
    ob = _flight("B6", "411", "JFK", "LAS", IN, 257.0)
    cheap, dear, unknown = (_flight("B6", n, "LAS", "JFK", OUT, p) for n, p in (("348", 257.0), ("448", 572.0), ("9", None)))
    want = [("B6411", "B6348", 257.0), ("B6411", "B6448", 572.0)]
    rows, _ = _rt_fares(rpc=[(ob, dear), (ob, cheap), (ob, unknown)])  # no price for a pair: never the outbound's
    assert _pairs(rows) == want and rows[0]["source"] == "rpc" and "page_note" not in rows[0], rows
    rows, _ = _rt_fares([ob], {"411": [dear, cheap, unknown]})
    assert _pairs(rows) == want and rows[0]["source"] == "page" and "1 of 1" in rows[0]["page_note"], rows


def test_return_page_filters():
    outs = [_flight("AA", "28", "JFK", "LAS", IN, 200.0, stops=1), _flight("B6", "411", "JFK", "LAS", IN, 257.0)]
    backs = {"411": [_flight("B6", "348", "LAS", "JFK", OUT, 257.0), _flight("B6", "2", "LAS", "JFK", OUT, 240.0, stops=1)],
             "28": [_flight("AA", "556", "LAS", "JFK", OUT, 200.0)]}
    rows, asked = _rt_fares(outs, backs, stops="nonstop")
    assert _pairs(rows) == [("B6411", "B6348", 257.0)] and asked == ["411"], (rows, asked)
    rows, _ = _rt_fares(outs, backs, max_hours=10)
    assert len(_pairs(rows)) == 3
    for kw in ({"max_hours": 9}, {"max_hours": 4}):  # nothing fits on a thin page: unknown, not "no flights"
        assert isinstance(_rt_fares(outs, backs, **kw)[0], _common.SearchBackendError)


def test_return_page_never_guesses():
    import gf_page as GP
    outs = [_flight("B6", "411", "JFK", "LAS", IN, 257.0), _flight("AA", "28", "JFK", "LAS", IN, 260.0)]
    good = [_flight("AA", "556", "LAS", "JFK", OUT, 352.0)]
    rows, _ = _rt_fares(outs, {"411": GP.BotCheck("bot check"), "28": good})
    assert _pairs(rows) == [("AA28", "AA556", 352.0)] and "1 could not be read" in rows[0]["page_note"], rows
    rows, _ = _rt_fares(outs, {"411": outs, "28": good})  # Google ignored the choice and listed outbounds again
    assert _pairs(rows) == [("AA28", "AA556", 352.0)], rows
    for o, b in (([], {}), (outs, {"411": outs, "28": outs}), (outs, {"411": [], "28": []})):
        assert isinstance(_rt_fares(o, b)[0], _common.SearchBackendError)
    e, asked = _rt_fares(outs, {"411": GP.Refused("refused"), "28": good})
    assert isinstance(e, _common.SearchBackendError) and "refused" in str(e) and asked == ["411"], (e, asked)


def test_cheapest_only_reads_fewer_pages():
    import fare_watch as W
    import flight_prices as F
    outs = [_flight("B6", str(n), "JFK", "LAS", IN, 250.0 + n) for n in range(1, 8)]
    backs = {str(n): [_flight("AA", str(n), "LAS", "JFK", OUT, 250.0 + n)] for n in range(1, 8)}
    rows, asked = _rt_fares(outs, backs)
    assert len(rows) == 5 and len(asked) == 5 and "5 of 7" in rows[0]["page_note"]
    rows, asked = _rt_fares(outs, backs, page_cheapest_only=True)
    assert rows[0]["price"] == 251.0 and asked == ["1"], asked
    backs["1"] = [_flight("AA", "1", "LAS", "JFK", OUT, 400.0)]  # the cheapest outbound has no cheap return left
    rows, asked = _rt_fares(outs, backs, page_cheapest_only=True)
    assert rows[0]["price"] == 252.0 and asked == ["1", "2"], asked
    with patched(W, fares=lambda *a, **k: rows if k["page_cheapest_only"] else None):
        assert W.check("JFK", "LAS", IN, OUT)["status"] == "ok"
    with patched(W, fares=lambda *a, **k: [{**rows[0], "incomplete": True}]):
        assert W.check("JFK", "LAS", IN, OUT)["status"] == "partial"  # unread flights must not look complete
    seen = []
    with patched(F, fares=lambda *a, **k: seen.append(k["page_cheapest_only"]) or rows):
        F.fares_flex("JFK", "LAS", IN, flex=1, ret=OUT)
    assert seen == [True] * 3


def test_page_session_and_bot_check():
    import curl_cffi.requests as R
    import gf_page as GP
    good = "AF_initDataCallback({key: 'ds:1', hash: '1', data:[1], sideChannel: {}});"
    check = "<title>Verifying...</title> Verifying your request... Please wait while we verify your session."
    made, naps = [], []

    class Clock:
        sleep = staticmethod(naps.append)
        time = staticmethod(lambda: 1000.0)

    def web(*answers):
        answers = list(answers)

        class Session:
            def __init__(self, **k):
                made.append(self)
                self.cookies = R.Cookies()

            def get(self, url, **k):
                assert self.cookies.get("SOCS", domain=".google.com") == "CAE="  # no cookie question in Europe
                code, text, where = answers.pop(0)
                return type("Reply", (), {"status_code": code, "text": text, "url": where})
        Session.left = answers
        return Session
    ok, bot = (200, good, "u"), (200, check, "u")
    with patched(GP, _session=[None], _refused_until=[0.0], time=Clock, throttle=lambda *a: None):
        with patched(R, Session=web(ok, bot, ok, bot, bot, bot)):
            assert GP._fetch_ds1("u")[1] == [1] and GP._fetch_ds1("u")[1] == [1]
            assert len(made) == 2 and naps == [2]  # a good session is kept; a checked one is replaced after a pause
            raises(GP.BotCheck, GP._fetch_ds1, "u")  # gives up after 3 tries
    for refused in ((429, "", "u"), (200, "x", "https://www.google.com/sorry/index")):
        S = web(refused, ok)
        with patched(GP, _session=[None], _refused_until=[0.0], time=Clock, throttle=lambda *a: None), \
                patched(R, Session=S):
            raises(GP.Refused, GP._fetch_ds1, "u")
            raises(GP.Refused, GP._fetch_ds1, "another route")
            assert len(S.left) == 1  # Google said no: not asked again, not even for the next route


def test_scans_mark_thin_results():
    import discover as D
    import flight_prices as F
    ob = _flight("B6", "411", "JFK", "LAS", IN, 257.0)
    thin, _ = _rt_fares([ob], {"411": [_flight("B6", "348", "LAS", "JFK", OUT, 257.0)]})
    full = [{**thin[0], "source": "rpc"}]
    for rows, partial in ((thin, True), (full, False)):
        with patched(D, fares=lambda *a, **k: rows):
            got = D.discover("JFK", IN, ret=OUT, dests=["LAS"], currency="USD")
            assert [r["partial"] for r in got] == [partial], got
            _, text, _ = run_main(D._main, ["JFK", IN, "--return", OUT, "--dests", "LAS", "--currency", "USD", "--quiet"])
            assert ("thin results page" in text) is partial, text
        with patched(F, fares=lambda *a, **k: rows):
            args = ["JFK", "LAS", IN, OUT, "--flex", "1", "--currency", "USD"]
            _, text, _ = run_main(F._main, args)
            assert ("thin results page" in text) is partial, text
            _, text, _ = run_main(F._main, args + ["--json"])
            assert len(json.loads(text)["partial_days"]) == (3 if partial else 0), text


def test_tfs_names_the_chosen_outbound():
    import base64
    import gf_page as GP
    ob = _flight("B6", "411", "JFK", "LAS", IN, 257.0)
    plain, chosen = (base64.urlsafe_b64decode(GP.encode_tfs("JFK", "LAS", IN, OUT, selected=s) + "==") for s in (None, ob))
    assert b"411" in chosen and b"411" not in plain


def test_order_page_browser_old_endpoint():
    import flight_prices as F
    import gf_page as GP
    a, b = _flight("B6", "411", "JFK", "LAS", IN, 129.0), _flight("AA", "28", "JFK", "LAS", IN, 150.0)

    def run(plain, browser=None, rpc=None, switch="on", **kw):
        asked = []

        def page(*x, browser=False, **k):
            asked.append("browser" if browser else "plain")
            got = now[browser]
            if isinstance(got, Exception):
                raise got
            return {"flights": got}
        now = {False: plain, True: browser}

        class Rpc:
            def search(self, *x, **k):
                asked.append("rpc")
                if rpc is None:
                    raise _common.SearchBackendError(13, 94)
                return rpc
        os.environ["FTP_FLIGHT_BROWSER"] = switch
        try:
            with patched(F, SearchFlights=Rpc, backoff=lambda *x: 0, throttle=lambda *x: None, _RPC_FAULT_AT=[0.0]), \
                    patched(GP, read_page=page):
                return F.fares("JFK", "LAS", IN, currency="USD", cache_ttl=0, retries=2, **kw), asked
        except _common.SearchBackendError as e:
            return e, asked
        finally:
            os.environ["FTP_FLIGHT_BROWSER"] = "off"
    many = [a] + [_flight("DL", str(n), "JFK", "LAS", IN, 200.0 + n) for n in range(1, 5)]
    # one search: the browser's list first, because the plain page can miss the cheapest flights
    rows, asked = run([b], many)
    assert len(rows) == 5 and rows[0]["source"] == "page" and rows[0]["browser"] and asked == ["browser", "rpc"], (rows, asked)
    rows, asked = run(many, GP.PageError("no browser here"), page_cheapest_only=True)
    assert asked == ["browser", "plain"] and "no browser here" in rows[0]["page_note"], (rows, asked)
    assert "incomplete" not in rows[0] and "browser" not in rows[0], rows
    # a scan (quick): the plain page only, when it lists enough flights
    assert run(many, page_cheapest_only=True, quick=True)[1] == ["plain"]
    # a very short list can be a page sent too early: look in the browser, and keep the short list if that fails
    rows, asked = run([b], [a, b], page_cheapest_only=True, quick=True)
    assert rows[0]["price"] == 129.0 and asked == ["plain", "browser"] and "incomplete" not in rows[0], (rows, asked)
    for err in (GP.PageError("no browser here"), GP.Refused("refused here")):
        rows, _ = run([b], err, page_cheapest_only=True, quick=True)
        assert rows[0]["price"] == 150.0 and rows[0]["incomplete"] and "here" in rows[0]["page_note"], rows
    rows, asked = run([b], switch="off", page_cheapest_only=True)
    assert rows[0]["price"] == 150.0 and asked == ["plain"] and "incomplete" not in rows[0], (rows, asked)
    rows, asked = run(many, rpc_first=True, quick=True)  # --rpc: keep asking the old endpoint, and keep the page's rows if it fails
    assert rows[0]["price"] == 129.0 and asked == ["plain", "rpc", "rpc"], (rows, asked)
    rows, asked = run([], [a], quick=True)
    assert rows[0]["price"] == 129.0 and "browser" in rows[0]["page_note"] and asked[:2] == ["plain", "browser"], asked
    assert run([], [])[0] == []  # the browser waited for Google's full answer: really empty
    for err in (run([], switch="off")[0], run(GP.PageError("x"), GP.PageError("no browser here"))[0]):
        assert isinstance(err, _common.SearchBackendError), err
    assert "no browser here" in str(err)
    rows, _ = run([a], rpc=[_flight("B6", "411", "JFK", "LAS", IN, 199.0), b])  # both answer: the page's price wins
    assert [(r["price"], r["source"]) for r in rows] == [(129.0, "rpc"), (150.0, "rpc")], rows
    err, asked = run(many, GP.Refused("refused"))
    assert isinstance(err, _common.SearchBackendError) and asked == ["browser"], (err, asked)  # no other way in


def test_return_lists_plain_first_then_browser():
    import gf_page as GP
    ob, rb = _flight("B6", "411", "JFK", "LAS", IN, 257.0), _flight("B6", "348", "LAS", "JFK", OUT, 257.0)
    for plain, want in (([rb], [True, False]), ([], [True, False, True]), (GP.PageError("x"), [True, False, True])):
        asked = []

        def page(*a, selected=None, browser=False, **k):
            asked.append(browser)
            got = [ob] if selected is None else [rb] if browser else plain
            if isinstance(got, Exception):
                raise got
            return {"flights": got}
        with patched(GP, read_page=page):
            pairs = GP.search_page("JFK", "LAS", IN, OUT, currency="USD", browser=True)
        assert [p[1].price for p in pairs] == [257.0] and asked == want, (pairs, asked)


def test_return_list_without_prices_is_not_a_good_read():
    """28 Dec 2026: SIN-CDG showed 668, and the 609 trip was lost without a warning."""
    import gf_page as GP
    cheap, dear = _flight("B6", "411", "JFK", "LAS", IN, 257.0), _flight("AA", "28", "JFK", "LAS", IN, 352.0)
    unpriced, priced = _flight("B6", "348", "LAS", "JFK", OUT, None), _flight("B6", "348", "LAS", "JFK", OUT, 257.0)
    other = _flight("AA", "556", "LAS", "JFK", OUT, 352.0)
    for in_browser, want, failed in ((priced, [257.0, 352.0], 0), (unpriced, [352.0], 1)):
        def page(*a, selected=None, browser=False, **k):
            if selected is None:
                return {"flights": [cheap, dear]}
            if selected.legs[0].flight_number == "28":
                return {"flights": [other]}
            return {"flights": [in_browser if browser else unpriced]}
        stats = {}
        with patched(GP, read_page=page):
            pairs = GP.search_page("JFK", "LAS", IN, OUT, currency="USD", browser=True, stats=stats)
        assert [p[1].price for p in pairs] == want and stats["failed"] == failed, (pairs, stats)


def test_empty_answers_are_not_trusted():
    import gf_browser as GB
    import gf_page as GP
    ob, rb = _flight("B6", "411", "JFK", "LAS", IN, 257.0), _flight("AA", "556", "LAS", "JFK", OUT, 352.0)

    def answers(*lists):
        left = list(lists)
        return left, lambda texts: left.pop(0)
    quiet = dict(_load=lambda *a: [], throttle=lambda *a: None, _no_browser=[0.0, ""],
                 time=type("Clock", (), {"sleep": staticmethod(lambda s: None), "time": staticmethod(lambda: 1000.0)}))
    for lists, want, unused in (([[], [ob]], [ob], 0), ([[], []], [], 0), ([[ob], []], [ob], 1)):
        left, decode = answers(*lists)
        with patched(GP, _refused_until=[0.0]), patched(GB, flights_of=decode, **quiet):
            assert GB.read("u") == want and len(left) == unused, lists
    # Google priced a return trip with this flight, so an empty return list is a failed read, not "no returns"
    outs = [ob, _flight("AA", "28", "JFK", "LAS", IN, 260.0)]
    rows, _ = _rt_fares(outs, {"411": [], "28": [rb]})
    assert _pairs(rows) == [("AA28", "AA556", 352.0)] and rows[0]["incomplete"], rows
    assert "1 could not be read" in rows[0]["page_note"], rows
    # the same for the next leg of a multi-city trip
    one = [_flight("B6", "7", "JFK", "LHR", IN, 632.0), _flight("AA", "100", "JFK", "LHR", IN, 774.0)]
    two, stats = [_flight("AF", "6", "CDG", "JFK", OUT, 774.0)], {}
    left = [one, [], two]
    with patched(GB, read=lambda url: left.pop(0)):
        got = GP.search_multi([("JFK", "LHR", IN), ("CDG", "JFK", OUT)], currency="USD", stats=stats)
    assert len(got) == 1 and stats["failed"] == 1, (got, stats)


def test_slow_answer_is_read_when_the_list_is_complete():
    """Google can send the whole list in 3 s and close the connection after 45 s (28 Dec 2026)."""
    import browser as B
    import gf_browser as GB
    import gf_page as GP
    import hotel_verify as V

    def run(*states):  # (requests, still open, text, ms since the last part); the last one stays
        now, left, cur = [0.0], list(states), [None]

        def ev(cdp, js):
            if js == GB._TEXTS:
                return json.dumps([cur[0][2]] if cur[0][2] else [])
            cur[0] = left.pop(0) if len(left) > 1 else left[0]
            n, still_open, text, quiet = cur[0]
            return json.dumps(["https://www.google.com/travel/flights", "t", n, still_open, len(text), quiet])
        clock = type("Clock", (), {"time": staticmethod(lambda: now[0]),
                                   "sleep": staticmethod(lambda s: now.__setitem__(0, now[0] + s))})
        sock = type("Sock", (), {"close": lambda self: None})()
        with patched(B, port=lambda **k: 5), patched(GB, flights_of=lambda texts: [t for t in texts if "F" in t]), \
                patched(V, _attach=lambda *a, **k: ({"id": "1"}, sock, lambda *a: {}), _close_tab=lambda *a: None, _ev=ev, time=clock):
            return GB._load("u", 30), now[0]
    texts, took = run((1, 1, "F", 100), (1, 1, "F", 9000))
    assert texts == ["F"] and took < 2, (texts, took)  # complete, but never closed
    assert run((1, 1, "F", 100), (1, 1, "FF", 100), (1, 0, "FFF", 0))[0] == ["FFF"]  # parts still come: wait
    assert run((1, 1, "x", 9000), (1, 1, "x", 9500), (1, 0, "xF", 0))[0] == ["xF"]  # quiet, but no flights yet: wait
    assert run((1, 1, "F", 100))[0] == ["F"]  # time is up: use the flights that came
    assert run((1, 0, "x", 0))[0] == ["x"]  # finished without flights: read() decides
    for state, want in (((0, 0, "", 0), "made no search"), ((1, 1, "", 9000), "did not finish"), ((1, 1, "x", 9000), "did not finish")):
        try:
            run(state)
            raise AssertionError("an unfinished answer must not read as 'no flights'")
        except GP.PageError as e:
            assert want in str(e), e


def test_only_our_own_browser_window_is_hidden():
    import tempfile
    import browser as B
    hid, up = [], {"Browser": "x"}
    proc = type("Proc", (), {"pid": 77, "terminate": lambda self: None})()
    with tempfile.TemporaryDirectory() as tmp, patched(B, _hide_icon=lambda pid, wait=0: hid.append(pid), _version=lambda *a, **k: up), \
            patched(B.subprocess, Popen=lambda *a, **k: proc), patched(B, _profile=lambda: tmp), \
            patched(B.sys, platform="win32"):
        assert B._launch("chrome")[0] and hid == [77], hid
        assert B._launch("chrome")[0] and hid == [77], hid  # found again: hidden already

    def answers(*urls):
        left = list(urls)

        def run(cmd, **k):
            url = left.pop(0) if "cdp-url" in cmd else ""
            return subprocess.CompletedProcess(cmd, 0 if url else 1, url, "")
        return run
    ws = "ws://127.0.0.1:5/devtools/browser/x"
    for urls, want in ((("", ws), [88]), ((ws,), [])):  # started now, or open since an earlier call
        hid.clear()
        with patched(B, _hide_icon=lambda pid, wait=0: hid.append(pid), _browser_pid=lambda base: 88), \
                patched(B.shutil, which=lambda n: "agent-browser"), patched(B.subprocess, run=answers(*urls)):
            assert B._agent_browser() == "http://127.0.0.1:5" and hid == want, (urls, hid)
    hid.clear()
    with patched(B, _hide_icon=lambda pid, wait=0: hid.append(pid), _from_setting=lambda: "9222", _version=lambda *a, **k: up):
        assert B.find()[1] == "your setting" and hid == []
    assert B._hide_icon(None) is False


def test_agent_browser_window_is_hidden_while_it_opens():
    import threading
    import browser as B
    ours, other, old, user = (1, 10), (2, 20), (3, 10), (4, 40)  # (window, process)
    listed, hid, seen = [old], [], threading.Event()

    def hide(windows):
        hid.extend(windows)
        seen.set()

    def run(cmd, **k):
        if "open" in cmd:  # the command returns only seconds after the window has appeared
            listed.extend([other, user, ours])
            assert seen.wait(5), "not hidden while agent-browser was still opening"
            return subprocess.CompletedProcess(cmd, 0, "", "")
        url = "ws://127.0.0.1:5/devtools/browser/x" if hid else ""
        return subprocess.CompletedProcess(cmd, 0 if url else 1, url, "")
    with patched(B, _icon_windows=lambda: list(listed), _take_off_taskbar=hide, _browser_pid=lambda base: None,
                 _off_screen=lambda h: h != other[0], _exe_of=lambda p: "chrome" if p == 40 else "x/.agent-browser/chrome"), \
            patched(B.sys, platform="win32"), patched(B.shutil, which=lambda n: "agent-browser"), patched(B.subprocess, run=run):
        assert B._agent_browser() == "http://127.0.0.1:5"
    assert hid == [ours[0]], hid  # not a window from before, on the screen, or of another browser


def test_off_screen_window_on_a_scaled_display():
    """Windows divides positions by the display scale for a program that is not scale-aware."""
    import browser as B

    def at(left, top, iconic=False):
        class User32:
            def IsIconic(self, h):
                return iconic

            def GetWindowRect(self, h, ref):
                ref._obj.left, ref._obj.top = left, top
                return 1
        with patched(B, _user32=User32):
            return B._off_screen(1)
    for pos in (-32000, -26214, -21845, -16384, -10922, -8192):  # 100% to 400%
        assert at(pos, pos), pos
    assert not at(44, 86) and not at(-3840, 0) and not at(-3840, -2160)  # on a screen, also a second one
    assert not at(-32000, -32000, iconic=True)  # minimized


def test_only_our_own_browser_is_closed():
    import browser as B
    v = {"Browser": "x"}
    for how, ours in (("started chrome.exe (empty profile, off-screen)", True), ("agent-browser", True),
                      ("your setting", False), ("browser already on port 9222", False)):
        later = []
        with patched(B, find=lambda **k: ("http://127.0.0.1:5", how, v, None), _close_later=lambda base, how: later.append(how)):
            assert B.port(quiet=True) == 5
        assert later == ([how] if ours else []), (how, later)


def test_browser_stays_open_until_its_last_user_ends():
    import tempfile
    import browser as B
    base, did = "http://127.0.0.1:5", []
    hold = ("import sys; sys.path.insert(0, sys.argv[1]); import browser as B; B._users_dir = lambda: sys.argv[2]; "
            "B._join(sys.argv[3]); print('in', flush=True); sys.stdin.read()")
    with tempfile.TemporaryDirectory() as tmp, patched(B, _users_dir=lambda: tmp, _mine={}, _shut=lambda b, how: did.append(b)):
        def other():
            p = subprocess.Popen([sys.executable, "-B", "-c", hold, os.path.dirname(os.path.abspath(B.__file__)), tmp, base],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
            assert p.stdout.readline().strip() == "in"
            return p
        p = other()
        try:
            B._join(base)
            B._join(base)  # once per script, however often it asks for the browser
            B._leave(base, "agent-browser")
            assert did == [], "closed while another script still uses it"
            B._join(base)
        finally:
            p.kill()  # a killed script does not count as a user
            p.communicate()
        B._leave(base, "agent-browser")
        assert did == [base], did
        B._join(base)
        B._join("http://127.0.0.1:6")  # a user of another browser does not matter
        B._leave(base, "agent-browser")
        assert did == [base, base], did
        B._leave("http://127.0.0.1:6", "agent-browser")


def test_closed_port_is_seen_without_a_request():
    import socket
    import browser as B
    asked = []

    def urlopen(url, **k):
        asked.append(url)
        raise OSError("no answer")
    with patched(B.urllib.request, urlopen=urlopen), socket.create_server(("127.0.0.1", 0)) as s:
        port = s.getsockname()[1]
        for url in (f"http://127.0.0.1:{port}", f"http://localhost:{port}", "http://other-pc:9222", "http://localhost"):
            B._version(url)  # not only this computer: port_of() then says what is wrong with the address
            assert asked and asked.pop().startswith(url), url
        s.close()
        assert B._version(f"http://127.0.0.1:{port}") is None and asked == []


def test_close_now_leaves_every_browser_once():
    import browser as B
    left = []

    def leave(base, how):
        left.append(base)
        if len(left) == 1:
            raise OSError("this one did not close")
    with patched(B, _closing={}, _join=lambda b: None, _end_with_us=lambda b: None, _leave=leave), \
            patched(B.atexit, register=lambda f, *a: None):
        for base in ("a", "b", "a"):
            B._close_later(base, "agent-browser")
        raises(OSError, B.close_now)
        B.close_now()  # the end of the script: the other one still closes
        B.close_now()
        assert sorted(left) == ["a", "b"], left
        B._close_later("a", "agent-browser")  # used again after it was closed
        B.close_now()
        assert left.count("a") == 2, left


def test_browser_that_does_not_answer_fails_fast():
    import browser as B
    import gf_browser as GB
    import gf_page as GP
    calls = []
    with patched(B, _from_setting=lambda: "", _installed_chrome=lambda: "chrome", _launch=lambda e: (None, "no answer"),
                 _agent_browser=lambda: calls.append("agent-browser")):
        raises(B.NoBrowser, B.find, installed_first=True)
    assert calls == []  # installed Chrome is there but does not work: do not wait for the next one

    def port(**k):
        calls.append("port")
        raise B.NoBrowser("no answer")
    with patched(B, port=port), patched(GB, _no_browser=[0.0, ""], throttle=lambda *a: None):
        for _ in range(2):
            raises(GP.PageError, GB.read, "u")
    assert calls == ["port"]  # remembered: the next page of this search does not wait again


def test_watch_keeps_browser_and_page_prices_apart():
    import fare_watch as W
    row = {"price": 250.0, "flight_numbers": ["BA112"], "source": "page"}
    for extra, want in (({}, "page"), ({"browser": True}, "browser")):
        with patched(W, fares=lambda *a, **k: [{**row, **extra}]):
            assert W.check("JFK", "LHR", IN)["source"] == want


def test_filters_and_children_reach_the_page():
    import base64
    import gf_page as GP

    def token(**k):
        return base64.urlsafe_b64decode(GP.encode_tfs("JFK", "LHR", IN, **k) + "==")
    for f, want in (({"alliance": "star"}, b"STAR_ALLIANCE"), ({"airlines": "vs"}, b"VS"), ({"via": "DUB"}, b"DUB"),
                    ({"bags": 1}, b"\x6a\x04\x10\x00\x18\x01"), ({"carry_on": True}, b"\x6a\x04\x10\x01\x18\x00"),
                    ({"exclude_basic_economy": True}, b"\xc8\x01\x01"), ({"max_layover_h": 2}, b"\x90\x01\x78")):
        assert want in token(filters=f) and want not in token(), f
    assert token(children=2).count(b"\x40\x02") == 2
    ba, vs = _flight("BA", "112", "JFK", "LHR", IN, 388.0), _flight("VS", "4", "JFK", "LHR", IN, 300.0)  # 08:00 -> 13:00
    seen = []
    with patched(GP, read_page=lambda *a, **k: seen.append(k) or {"flights": [ba, vs]}):
        for f, want in (({"exclude_airlines": "BA"}, ["4"]), ({"price_cap": 350}, ["4"]), ({"depart_after": 9}, []),
                        ({"depart_after": 8, "arrive_before": 13}, ["112", "4"]), ({"arrive_before": 12}, [])):
            got = GP.search_page("JFK", "LHR", IN, filters=f, children=1, currency="USD")
            assert [x.legs[0].flight_number for x in got] == want, (f, got)
    assert all(k["children"] == 1 and k["filters"] for k in seen)
    assert GP.passes(vs, {"depart_after": 9}, first_leg=False)  # the time window is for the outbound flight


def test_multicity_total_is_the_last_legs():
    import gf_browser as GB
    import gf_page as GP
    import multicity_prices as M
    legs = [("JFK", "LHR", IN), ("CDG", "JFK", OUT)]
    one = [_flight("B6", "7", "JFK", "LHR", IN, 632.0), _flight("AA", "100", "JFK", "LHR", IN, 774.0)]
    two = [_flight("AA", "43", "CDG", "JFK", OUT, 901.0), _flight("AF", "6", "CDG", "JFK", OUT, 632.0)]

    class Rpc:
        def search(self, *a, **k):
            return [(one[0], two[0])]

    def run(*answers):
        answers = list(answers)

        def read(url):
            got = answers.pop(0)
            if isinstance(got, Exception):
                raise got
            return got
        with patched(GB, read=read), patched(M, SearchFlights=Rpc, throttle=lambda: None):
            return [(t, [x.legs[0].flight_number for x in f]) for t, f in M.itineraries(legs, currency="USD")]
    os.environ["FTP_FLIGHT_BROWSER"] = "on"
    try:
        got = run(one, two, GP.PageError("x"))
        assert got == [(632.0, ["7", "6"]), (901.0, ["7", "43"])] and "1 could not be read" in M.multicity.note, got
        assert run(one, one, two)[0] == (632.0, ["100", "6"])  # leg-1 flights listed again are not leg-2 flights
        assert run(GP.PageError("no browser")) == [(901.0, ["7", "43"])]  # old endpoint: also the last leg's price
        raises(_common.SearchBackendError, run, GP.Refused("refused"))
    finally:
        os.environ["FTP_FLIGHT_BROWSER"] = "off"


def test_multicity_falls_back_to_separate_tickets():
    """When the gated one-ticket RPC fails, auto mode still returns live-quote-based separate legs."""
    import multicity_prices as M

    def boom(*a, **k):
        raise M.SearchBackendError(13, 300)

    def sep(legs, **k):
        return [(336.0, [
            {"from": "JFK", "to": "LHR", "date": IN, "price": 200.0, "airlines": "BA",
             "stops": 0, "dur_min": 420, "depart": "10:00", "arrive": "22:00"},
            {"from": "LHR", "to": "CDG", "date": OUT, "price": 136.0, "airlines": "AF",
             "stops": 0, "dur_min": 80, "depart": "09:00", "arrive": "11:20"},
        ])]

    with patched(M, itineraries=boom, separate_itineraries=sep):
        code, out, err = run_main(M._main, [f"JFK:LHR:{IN}", f"LHR:CDG:{OUT}",
                                            "--mode", "auto", "--json"])
    assert code == 0, (code, out, err)
    d = json.loads(out)
    assert d["mode"] == "separate_tickets" and d["warning"]
    assert d["itineraries"][0]["total"] == 336.0 and len(d["itineraries"][0]["legs"]) == 2
    assert "gRPC 13" in d["one_ticket_error"]


def _bare(code, *mods):
    """Run code in a Python where these packages are missing."""
    block = ("import sys, importlib.util as u\n"
             f"gone = {mods!r}\n"
             "class No:\n"
             "    def find_spec(self, name, path=None, target=None):\n"
             "        if name.split('.')[0] in gone: raise ModuleNotFoundError(f'No module named {name!r}', name=name)\n"
             "sys.meta_path.insert(0, No())\n"
             "real = u.find_spec\n"
             "u.find_spec = lambda n, *a: None if n in gone else real(n, *a)\n")
    return subprocess.run([sys.executable, "-B", "-c", block + code], cwd=HERE, capture_output=True, text=True,
                          encoding="utf-8", timeout=60, env={**os.environ, "PYTHONIOENCODING": "utf-8"})


def test_missing_packages_give_one_line():
    """Without the packages, every script says what to install and exits 2, also for --help."""
    from concurrent.futures import ThreadPoolExecutor

    def one(name):
        return name, _bare(f"import runpy; sys.argv = ['{name}.py', '--help']; sys.path.insert(0, '.')\n"
                           f"runpy.run_path('{name}.py', run_name='__main__')", "fli")
    names = ("flight_prices", "split_tickets", "multicity_prices", "discover", "fare_watch", "scan_legs", "trip_planner")
    with ThreadPoolExecutor(4) as ex:
        for name, p in ex.map(one, names):
            assert p.returncode == 2 and "pip install -r requirements.txt" in p.stderr, (name, p.returncode, p.stderr[-300:])
            assert "Traceback" not in p.stderr, (name, p.stderr[-300:])
    p = _bare("sys.path.insert(0, '.')\nimport travelsleuth as t\nsys.exit(t._main(['fares', '--help']))", "fli")
    assert p.returncode == 2 and p.stderr.count("pip install") == 1 and "Traceback" not in p.stderr, p.stderr

    def needs():
        raise ModuleNotFoundError("No module named 'PIL'")
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        assert _common.run_cli(lambda argv: needs(), []) == 2
    assert "pip install -r requirements.txt" in err.getvalue()


def test_page_failure_and_empty_endpoint_is_unknown():
    """The page could not be read and the old endpoint gave an empty list: that is not 'no flights'."""
    import flight_prices as F

    class Empty:
        def search(self, *a, **k):
            return []
    for note, unknown in (("browser: no display; HTTP 500", True), ("HTTP 500; no flights listed", True), ("no flights listed", False)):
        with patched(F, _read_page=lambda *a, **k: (None, note, False), SearchFlights=Empty, backoff=lambda *a: None, throttle=lambda *a: None):
            if unknown:
                e = raises(_common.SearchUnavailable, F.fares, "JFK", "LHR", IN, cache_ttl=0)
                assert note[:8] in str(e), e
                assert run_main(F._main, ["JFK", "LHR", IN, "--no-cache", "--json"])[0] == 2
            else:
                assert F.fares("JFK", "LHR", IN, cache_ttl=0) == []


def test_old_cache_files_are_deleted():
    with tempfile.TemporaryDirectory() as tmp, patched(_common, CACHE_DIR=tmp):
        for name, days in (("old.json", 40), ("new.json", 2), ("other.txt", 40)):
            p = os.path.join(tmp, name)
            open(p, "w").close()
            os.utime(p, (time.time() - days * 86400,) * 2)
        _common._drop_old_files.cache_clear()
        _common.cache_set("k", 1)
        assert sorted(n for n in os.listdir(tmp) if n[:3] in ("old", "new", "oth")) == ["new.json", "other.txt"]


def _ticket(dep, arr, t0, t1, price, no):
    from datetime import datetime
    d = (datetime.fromisoformat(t1).date() - datetime.fromisoformat(t0).date()).days
    return {"price": price, "airlines": "X", "depart": t0[11:16], "arrive": t1[11:16], "plus_days": d, "stops": 0, "dur_min": 60,
            "flight_numbers": [no], "book_url": "u", "dep_iso": t0, "arr_iso": t1, "departure_code": dep, "arrival_code": arr,
            "layovers": []}


def test_split_ticket_second_leg_on_the_landing_day():
    import split_tickets as T
    d1 = (date.fromisoformat(IN) + timedelta(days=1)).isoformat()
    asked = []

    def fares(dep, arr, day, **k):
        asked.append((dep, arr, day))
        if dep == "JFK" and "LGW" in arr:  # lands the next morning at Gatwick
            return [_ticket("JFK", "LGW", f"{IN}T20:00", f"{d1}T08:00", 200, "A1")]
        if arr == "ATH" and "LGW" in dep and day == d1:
            return [_ticket("LHR", "ATH", f"{d1}T13:00", f"{d1}T18:00", 10, "B0"),
                    _ticket("LGW", "ATH", f"{d1}T14:00", f"{d1}T19:00", 60, "B1")]
        return []
    with patched(T, fares=fares):
        r = T.split_hub("JFK", "ATH", IN, currency="USD", via="LON", hub_source="google")
        assert [(x["total"], x["hub"]) for x in r["itineraries"]] == [(260, "LGW")], r  # not B0: it leaves from Heathrow
        assert len(asked) == 3, asked  # packaged, to the hub, from the hub on the landing day only
        assert run_main(T._main, ["JFK", "ATH", IN, "--via", "LON", "--currency", "USD", "--json"])[0] == 0
        assert run_main(T._main, ["JFK", "ROM", IN, "--via", "LON", "--currency", "USD", "--json"])[0] == 1

    def down(*a, **k):
        raise _common.SearchUnavailable(OSError("offline"))
    with patched(T, fares=down):
        assert run_main(T._main, ["JFK", "ATH", IN, "--via", "LON", "--currency", "USD"])[0] == 2
        assert run_main(T._main, ["JFK", "ATH", IN, OUT, "--currency", "USD"])[0] == 2


def test_mixed_return_leaves_after_landing():
    import split_tickets as T

    def fares(dep, arr, day, ret=None, **k):
        if ret:
            return []
        if dep == "LHR":
            return [_ticket("LHR", "CDG", f"{IN}T09:00", f"{IN}T11:00", 50, "O")]
        return [_ticket("CDG", "LHR", f"{IN}T{h}:00", f"{IN}T{h}:59", p, f"R{h}") for h, p in (("08", 20), ("12", 25), ("15", 40))]
    with patched(T, fares=fares):
        r = T.split_mixed("LHR", "CDG", IN, IN, currency="EUR")
    assert [c["total"] for c in r["itineraries"]] == [90], r["itineraries"]


def test_separate_tickets_fit_together():
    import flight_prices as F
    import multicity_prices as M
    late = [_ticket("JFK", "LHR", f"{IN}T{h:02}:00", f"{IN}T{h + 2:02}:00", 100 + h, f"A{h}") for h in (6, 7, 8, 18)]
    back = [_ticket("LHR", "CDG", f"{IN}T09:00", f"{IN}T10:00", 10, "B9"), _ticket("LHR", "CDG", f"{IN}T22:00", f"{IN}T23:00", 90, "B22")]
    with patched(F, fares=lambda dep, arr, day, **k: late if dep == "JFK" else back):
        legs = [("JFK", "LHR", IN), ("LHR", "CDG", IN)]
        got = M.separate_itineraries(legs, "USD")
        assert got and all(l[1]["flight_numbers"] == ["B22"] for _, l in got), got  # B9 leaves before A6 can connect
        got = M.separate_itineraries(legs, "USD", first_from_hour=17)  # the fourth cheapest: it was cut before the filter
        assert got == [] or got[0][1][0]["flight_numbers"] == ["A18"], got
        got = M.separate_itineraries([("JFK", "LHR", IN), ("LHR", "CDG", IN)], "USD", first_from_hour=8, per_leg=1)
        assert got[0][1][0]["flight_numbers"] == ["A8"], got
        assert M.separate_itineraries([("JFK", "LHR", IN), ("ORY", "CDG", IN)], "USD")[0][1][1]["flight_numbers"] == ["B9"]
        raises(_common.InputError, M.separate_itineraries, [("JFK", "LHR", OUT), ("LHR", "CDG", IN)], "USD")


def test_scan_and_skiplagged_price_the_saved_party():
    import scan_legs as L
    import settings as S
    import skiplagged as K
    seen = {}
    saved = {**S.load(quiet=True), "adults": 2, "children": 1, "cabin": "business"}

    def sk(*a, **k):
        seen["sk"] = k["fare_class"]
        raise K.SkiplaggedError("stop")
    with patched(S, load=lambda *a, **k: saved), patched(L, fares=lambda *a, **k: seen.update(k) or []), patched(K, sk_flights=sk):
        run_main(L._main, [f"[('JFK','LHR','{IN}')]", "--json"])
        run_main(K._main, ["flights", "JFK", "LHR", IN])
    assert (seen["adults"], seen["children"], seen["cabin"], seen["sk"]) == (2, 1, "business", "business"), seen


def test_wego_says_when_it_is_not_finished_or_only_agencies_sell():
    import wego as G
    row = {"key": ("BA1",), "price": 100.0, "total": 200.0, "depart": "09:00", "arrive": "10:00", "plus_days": 0, "stops": 0,
           "seller_info": {"code": "x"}}

    def run(rows, **k):
        r = {"rows": rows, "status": "s", "total": 1, "partial": False, "direct_only": True, "agency_only": 0, "sellers": [], **k}
        with patched(G, wego_flights=lambda *a, **kw: r, badge=lambda s: "B"):
            return run_main(G._main, ["JFK", "LHR", IN, "--adults", "2", "--children", "0"])
    code, out, _ = run([row])
    assert code == 0 and " 200 " in out and "total for 2 adult(s)" in out, out
    code, out, _ = run([], partial=True)
    assert code == 2 and "NOT an empty route" in out, out
    code, out, _ = run([], agency_only=7)
    assert code == 1 and "7 travel-agency fares" in out, out


def test_trip_plan_warns_when_the_flight_lands_after_check_in():
    import trip_planner as P
    nxt = (date.fromisoformat(IN) + timedelta(days=1)).isoformat()
    with patched(P, fares=lambda dep, arr, d, **k: [_ticket(dep, arr, f"{d}T18:30", f"{nxt}T08:50" if arr == "LIS" else f"{d}T20:00", 100, "A")],
                 hotel_run=lambda *a, **k: (3, 300, [{"name": "H"}])):
        r = P.plan("JFK", [("Lisbon", "LIS", IN, OUT)], currency="EUR", adults=1, children=0, cabin="economy")
        assert len(r["warnings"]) == 1 and "08:50" in r["warnings"][0] and "Lisbon" in r["warnings"][0], r["warnings"]
        assert "move the check-in" in run_main(P._main, ["JFK", f"Lisbon:LIS:{IN}:{OUT}", "--currency", "EUR", "--adults", "1", "--children", "0"])[1]


def test_explore_does_not_start_itself_for_ever():
    import explore as E
    with patched(E, _has_explore=lambda: False, NEW_PY=sys.executable), \
            patched(E.subprocess, call=lambda *a, **k: k["env"][E._CHILD] and 7):
        assert run_main(E._main, ["JFK", IN])[0] == 7
        os.environ[E._CHILD] = "1"
        try:
            code, out, _ = run_main(E._main, ["JFK", IN])
        finally:
            del os.environ[E._CHILD]
        assert code == 2 and "flights==0.11.1" in out, (code, out)


def test_browser_help_starts_no_browser():
    p = subprocess.run([sys.executable, "browser.py", "--help"], cwd=HERE, capture_output=True, text=True, encoding="utf-8",
                       timeout=30, env={**os.environ, "PYTHONIOENCODING": "utf-8", "FTP_CDP_URL": "1"})
    assert p.returncode == 0 and "--selftest" in p.stdout + "--selftest" and len(p.stdout) > 200, (p.returncode, p.stdout, p.stderr)


def test_names_of_another_kind_need_the_same_building():
    import hotel_verify as V

    def row(m, name, **k):
        return V._normalise([{"name": name, "price": "100", **k}], m, "Porto", 1, "EUR")[0]
    pos = {"_lat": 41.15, "_lon": -8.61}
    near = {"_lat": 41.1520, "_lon": -8.61}  # 220 m away
    n = lambda *rows: len(V._group_offers(list(rows)))  # noqa: E731
    assert n(row("agoda", "Central Suites", **pos), row("tripcom", "Central House", **near), row("booking", "Hotel Central")) == 3
    assert n(row("agoda", "Central Suites", **pos), row("tripcom", "Hotel Central", **pos)) == 1  # the same building
    assert n(row("booking", "Lisbon Star Inn"), row("agoda", "Star Inn Lisbon")) == 1  # one kind: the name is enough
    assert n(row("booking", "Vista Apartments"), row("agoda", "Vista Apartment")) == 1


def test_a_google_fault_also_says_why_the_page_failed():
    from unittest import mock
    import best_fares as B
    import flight_prices as fp
    from _common import SearchBackendError

    class Old:
        def search(self, *a, **k):
            raise SearchBackendError(13, 326)
    why = "browser: Chrome did not start; HTTP 429"
    with mock.patch.object(fp, "_read_page", lambda *a, **k: (None, why, False)), \
            mock.patch.object(fp, "SearchFlights", Old), mock.patch.object(fp, "throttle", lambda *a, **k: None), \
            mock.patch.object(fp, "backoff", lambda *a, **k: 0), mock.patch.object(fp, "cache_get", lambda *a, **k: None):
        r = B.best_fares("JFK", "LHR", "2027-03-10", currency="USD", wego=False, direct_only=True)
    s = r["sources"]["google"]
    assert not s["ok"] and s["fault"], s
    assert "gRPC 13" in s["error"] and why in s["error"], s["error"]


def test_reviews_never_come_from_another_city():
    import hotel_reviews as R

    def kw(name, sub="", pt=None):
        c = {"keywordId": 1, "keyword": name, "tripType": "H", "displayTexts": [{"value": sub}]}
        if pt:
            c["coordinateItemList"] = [{"coordinateType": "NORMAL", "latitude": pt[0], "longitude": pt[1]}]
        return {"data": {"mainKeywordList": {"keywords": [{"keyword": {"keywordContentInfo": c}}]}}}
    m = R.trip_match(kw("Central Hotel", "Madrid, Spain"), "Central Hotel", "Porto")
    assert m["hit"] is None and "Madrid, Spain" in m["why"] and not m["ambiguous"], m
    assert R.trip_match(kw("Central Hotel", "Firenze, Italy"), "Central Hotel", "Florence, Italy")["hit"]
    assert R.trip_match(kw("Central Hotel"), "Central Hotel", "Porto")["hit"]  # no address, no position: not known
    porto = lambda p: abs(p[0] - 41.15) + abs(p[1] + 8.61) < 1  # noqa: E731
    assert R.trip_match(kw("Central Hotel", "Vila Nova de Gaia", (41.13, -8.61)), "Central Hotel", "Porto", porto)["hit"]
    assert not R.trip_match(kw("Central Hotel", "Porto Alegre", (-30.0, -51.2)), "Central Hotel", "Porto", porto)["hit"]

    def wego(tool, a):
        return ({"results": [{"id": 5, "name": "Central Hotel", "type": "hotel"}]} if tool == "places_find_location"
                else {"location": {"lat": 40.4, "lng": -3.7}})
    hid, _, why = R.wego_find("Central Hotel", "Porto", call=wego, in_city=porto)
    assert hid is None and "not in Porto" in why, why
    assert R.wego_find("Central Hotel", "Porto", call=wego)[0] == 5
    for a, b in (("Art's Hotel", "Arts Hotel"), ("King\u2019s Inn", "Kings Inn"), ("King's Inn", "KING'S INN")):
        assert R.name_score(a, b, "Lisbon") == 1.0, (a, b)
    assert R._words("L'Hermitage") == R._words("L Hermitage")


def test_tripcom_refusal_is_not_kept_as_an_answer():
    import hotel_reviews as R
    with tempfile.TemporaryDirectory() as tmp, patched(R, _trip_post=lambda *a, **k: {"ResponseStatus": {"Ack": "Failure"}},
                                                       wego_find=lambda *a, **k: (None, None, "no Wego hotel with this name")):
        os.environ["FTP_REVIEWS_CACHE"] = tmp
        try:
            d = R.check("Hotel X", "Lisbon")
        finally:
            del os.environ["FTP_REVIEWS_CACHE"]
        assert "did not answer" in d["tripcom_error"] and os.listdir(tmp) == [], (d, os.listdir(tmp))


def test_watch_names_and_kinds_of_price():
    import hotel_watch as W
    assert W.extra_words("Hyatt", "Park Hyatt Tokyo", "Tokyo") == {"park"}
    assert not W.extra_words("Circus Circus", "Circus Circus Hotel, Casino & Theme Park", "Las Vegas")
    past = [{"price": 300, "source": "wego", "seller": "Hotels.com (Double)"}, {"price": 250, "source": "wego", "seller": W._SEARCH_PRICE}]
    assert W.evaluate(240, 400, 1000, past, "wego", "EUR", "refundable room") == (["new low (was 300)"], 300)
    assert W.evaluate(255, 400, 1000, past, "wego", "EUR", "any room") == ([], 250)
    with tempfile.TemporaryDirectory() as tmp:
        for price, want in ((300.2, "paid EUR 300, no change"), (280, "-20"), (320, "+20")):
            q = {"status": "ok", "price": price, "seller": "S", "link": None, "hotel": "Hotel X", "source": "trivago"}
            with patched(W, check=lambda *a, **k: q):
                out = run_main(W._main, ["Hotel X", "Lisbon", IN, OUT, "--paid", "300", "--currency", "EUR", "--adults", "2",
                                         "--min-drop", "500", "--file", os.path.join(tmp, "h.jsonl")])[1]
            assert want in out, out


def test_google_hotel_price_in_another_currency():
    import hotel_fares as H
    card = '<div class="uaTTDe"><h2 class="BgYkof">Hotel A</h2><span>{0}59</span><span>{0}176 total</span><span>3 nights</span></div>'
    for sign, cur, good in (("$", "EUR", False), ("$", "USD", True), ("$", "AUD", True), ("€", "EUR", True), ("€", "USD", False),
                            ("SGD ", "SGD", True), ("SGD ", "EUR", False), ("¥", "USD", False), ("RM ", "MYR", True)):
        if good:
            assert H.parse_cards(card.format(sign), 3, cur)[0]["price"] == 176, (sign, cur)
        else:
            assert "not in " + cur in str(raises(RuntimeError, H.parse_cards, card.format(sign), 3, cur))


def test_hotel_scan_that_failed_is_not_exit_0():
    import hotel_fares as H

    def boom(*a, **k):
        raise RuntimeError("no answer")
    for extra in ("--flex=1", "--cities=Lisbon,Porto"):
        for js in ([], ["--json"]):
            with patched(H, run=boom):
                assert run_main(H.main, ["Lisbon", IN, OUT, extra, *js])[0] == 2, extra
            with patched(H, run=lambda *a, **k: (3, 90.0, [])):
                assert run_main(H.main, ["Lisbon", IN, OUT, extra, *js])[0] == 0, extra

    def no_primp(*a, **k):
        raise ModuleNotFoundError("No module named 'primp'")
    with patched(H, fetch=no_primp, throttle=lambda *a: None, backoff=lambda *a: None):
        raises(ModuleNotFoundError, H.run, "Lisbon", IN, OUT, cache_ttl=0)


def test_area_search_party_and_no_trip_com_for_wego():
    import area_search as A
    import geo
    import hotel_verify as V
    import tripcom_value as T
    seen, asked = {}, []
    here = {"lat": 38.71, "lon": -9.14, "name": "P"}

    def scrape(city, ci, co, cur, adults, rooms, children, nights, port, **k):
        asked.append(1)
        seen.update(adults=adults, rooms=rooms, children=children, **k)
        return [], None, ""
    party = dict(adults=4, children=2, children_ages=[5, 9], rooms=2)
    with patched(V, _tripcom_scrape=scrape, _port=lambda p: 1), patched(T, PORT=None, CUR=None):
        A.search("Lisbon", "P", IN, OUT, near=(38.71, -9.14), sources="tripcom", currency="EUR", **party)
        assert {k: seen[k] for k in party} == party and seen["private_only"] is False and seen["min_score"] is None, seen
        T.area_rows("Lisbon", "P", IN, OUT, poi=here)  # the script on its own keeps its defaults
        assert (seen["adults"], seen["private_only"], seen["min_score"]) == (1, True, 8), seen
    del asked[:]
    block = f"verify.trip.com {V._ASKS_HUMAN}, which"
    with patched(V, _tripcom_scrape=lambda *a, **k: asked.append(1) or ([], block, "")), patched(T, PORT=None, CUR=None):
        r = T.area_rows("Lisbon", "P", IN, OUT, poi={**here, "id": "77"})
        assert r["err"] == block and len(asked) == 1, asked  # after a human check it does not ask again

    def never(*a, **k):
        raise AssertionError("a search of Wego only must not start a browser or ask Trip.com")
    with patched(geo, resolve=lambda *a: None), patched(V, _port=never), patched(T, resolve_poi=never):
        assert "--near" in str(raises(RuntimeError, A.search, "Lisbon", "Zzyzx", IN, OUT, sources="wego", adults=2, children=0))


def test_tripcom_value_reports_the_puzzle_and_exit_codes():
    import geo
    import tripcom_value as T
    page = json.dumps(["verify.trip.com", "Trip.com-Verification", ""])
    with patched(T, _tab=lambda: ({"id": 1}, lambda *a: {"result": {"result": {"value": page}}}), _close=lambda t: None,
                 _ev=lambda cdp, js: {}, PORT=1, CUR="EUR", time=type("C", (), {"sleep": staticmethod(lambda s: None)})), \
            patched(T.hv, _wait_origin_ready=lambda *a: True), patched(geo, city_area=lambda c: None):
        assert "human check" in str(raises(RuntimeError, T.resolve_poi, "Chiado", "Lisbon"))
        assert "human check" in str(raises(RuntimeError, T.inspect, "1", IN, OUT, False))
    row = {"total": 9, "name": "A", "url": ""}
    for rows, err, want in (([row], None, 0), ([], "blocked", 2), ([], None, 1)):
        with patched(T, PORT=None, CUR=None, area=lambda *a, **k: (rows, err)), patched(T.hv, _port=lambda p: 1):
            assert run_main(T.main, ["area", "Lisbon", "Chiado", IN, OUT])[0] == want, (rows, err)


def test_hotelist_fault_is_exit_2():
    import hotelist as L

    def reply(**result):
        return patched(L.transport, request_json=lambda *a, **k: result)
    with reply(error="rate limit"):
        assert run_main(lambda a: _common.run_cli(L.main, a), ["cities"])[0] == 2
    with reply(result={"isError": True, "content": [{"text": "Too many requests"}]}):
        assert run_main(lambda a: _common.run_cli(L.main, a), ["cities"])[0] == 2
    with reply(result={"isError": True, "content": [{"text": "Hotel not found"}]}):
        assert "not found" in str(raises(SystemExit, L.main, ["hotel", "x"]))


def test_website_text_cannot_steer_the_terminal():
    import hotel_verify as V
    evil = "Nice\x1b[2J\u202eevil\x9b hotel\nline"
    assert _common.clean({"a": [evil, 1, None]}) == {"a": ["Nice[2Jevil hotel\nline", 1, None]}
    assert _common.clean("Hôtel 東京 €5\tx") == "Hôtel 東京 €5\tx"
    assert "\x1b" not in V._normalise([{"name": evil, "price": "9"}], "booking", "Lisbon", 1, "EUR")[0]["name"]
    import transport
    with patched(transport, request_text=lambda *a, **k: '{"n": "a\\u001b[31mb"}'):
        assert transport.request_json("https://x.test") == {"n": "a[31mb"}


def test_unfinished_wego_hotel_search_is_labelled_and_not_kept():
    import area_search as A
    import best_hotels as B
    import hotels as H
    hotel = {"id": 1, "name": "Inn", "price": {"amountPerNight": 50}, "latitude": 38.71, "longitude": -9.14}
    asked = []

    def run(status, found, fn):
        class Wego:
            def call(self, tool, args):
                asked.append(tool)
                return {"searchId": "s", "status": status, "hotels": found}
        with patched(H, _client=lambda *a: Wego()), patched(H.time, sleep=lambda s: None):
            return fn()

    def best(*extra):
        return run_main(B._main, ["LIS", IN, OUT, "--sources", "wego", "--confirm", "0", "--currency", "USD", *extra])
    for _ in range(2):  # the second run asks again: an unfinished answer is not kept
        del asked[:]
        code, text, _ = run("running", [hotel], best)
        assert code == 0 and "partial: stopped before" in text and asked.count("hotels_search") == 5, (text, asked)
    code, text, _ = run("running", [], best)
    assert code == 2 and "did not finish" in text and "NOT mean" in text, text
    area = run("running", [hotel], lambda: A.search("LIS", "P", IN, OUT, near=(38.71, -9.14), sources="wego", currency="USD"))
    assert "partial" in area["sources"]["wego"]["error"] and area["sources"]["wego"]["count"] == 1, area
    code, text, _ = run("complete", [hotel], best)
    assert code == 0 and "partial" not in text, text


def test_area_search_asks_wego_beside_the_others():
    import area_search as A
    import hotel_verify as V
    both = threading.Barrier(2)

    def source(*a, **k):
        both.wait(10)  # passes only when the two sources run at the same time
        return [], None
    with patched(V, _port=lambda p: 1), patched(A, _FNS={**A._FNS, "wego": source, "agoda": source}):
        for order in ("agoda,wego", "wego,agoda"):
            r = A.search("Lisbon", "P", IN, OUT, near=(38.71, -9.14), sources=order, currency="USD")["sources"]
            assert list(r) == order.split(",") and all(v["ok"] for v in r.values()), r


def test_google_is_not_asked_again_after_it_said_stop():
    import flight_prices as F
    import gf_page as GP
    asked = []

    class Refuses:
        def search(self, *a, **k):
            asked.append("rpc")
            e = RuntimeError("HTTP 429")
            e.status_code = 429
            raise e
    left = "import gf_page, flight_prices, _common, sys; _common.CACHE_DIR = sys.argv[1]; print(_common.pause('google_flights'))"
    with tempfile.TemporaryDirectory() as tmp, patched(_common, CACHE_DIR=tmp), patched(GP, _refused_until=[0.0]), \
            patched(F, SearchFlights=Refuses, backoff=lambda *x: 0, throttle=lambda *x: None, _RPC_FAULT_AT=[0.0]):
        raises(_common.SearchUnavailable, F.fares, "JFK", "LAS", IN, currency="USD", use_page=False, cache_ttl=0)
        assert asked == ["rpc"], asked
        assert GP._refused_until[0] > time.time() + 500
        raises(GP.Refused, GP._fetch, "u")
        p = subprocess.run([sys.executable, "-c", left, tmp], cwd=HERE, capture_output=True, text=True)
        assert float(p.stdout) > 500, p  # a later run knows it too
        with patched(_common, time=type("T", (), {"time": staticmethod(lambda: time.time() + 700)})):
            assert _common.pause("google_flights") == 0


def test_google_down_is_asked_once_not_again_in_the_fallback():
    import best_fares as B
    import flight_prices as F
    asked = []

    def down(*a, **k):
        asked.append("google")
        raise _common.SearchBackendError(13, 94)
    with patched(F, fares=down), patched(B, _google=down, _kiwi=lambda *a: [], _skiplagged=lambda *a: [], _wego=lambda *a: []):
        code, text, _ = run_main(F._main, ["JFK", "LAS", IN, "--currency", "USD"])
    assert code == 2 and "Falling back" in text and asked == ["google"], (text, asked)


def test_fli_does_not_repeat_a_request_itself():
    from fli.search import client as C
    _common.install_fli_error_detection()
    tries = []

    class Session:
        def post(self, *a, **k):
            tries.append(k["timeout"])
            raise OSError("no answer")
    c = C.Client()
    with patched(c, _session=lambda: Session()):
        raises(C.SearchClientError, c.post, "https://x.test")
    assert len(tries) == 1 and tries[0] <= 30, tries


def test_browser_that_hands_over_and_ends_is_named_early():
    import browser as B
    now = [1000.0]

    class Clock:
        time = staticmethod(lambda: now[0])
        sleep = staticmethod(lambda s: now.__setitem__(0, now[0] + s))
    for code, waits, says in ((0, 16, "already uses the tool's profile"), (None, 46, "did not answer")):
        proc = type("P", (), {"pid": 1, "poll": lambda self: code, "terminate": lambda self: None})
        with tempfile.TemporaryDirectory() as tmp, patched(B, time=Clock, _profile=lambda: tmp, _version=lambda *a, **k: None,
                                                          _hide_icon=lambda *a, **k: None), \
                patched(B.subprocess, Popen=lambda *a, **k: proc()), patched(B.sys, platform="win32"):
            t0 = now[0]
            base, why = B._launch("chrome")
        assert base is None and says in why and waits - 2 < now[0] - t0 <= waits, (why, now[0] - t0)


def test_lost_answer_does_not_end_a_running_wego_search():
    import hotels as H
    import wego as G
    from _mcp import McpError
    lost, no = McpError("unreachable", lost=True), McpError("HTTP 429 rate limit")
    trip = {"trips": [], "status": "complete", "search": {"id": "s"}, "searchId": "s", "hotels": []}
    start = {**trip, "status": "running"}

    def run(fn, *answers):
        left = list(answers)

        class Wego:
            def call(self, tool, args):
                a = left.pop(0)
                if isinstance(a, Exception):
                    raise a
                return a
        clock = type("C", (), {"sleep": staticmethod(lambda s: None), "time": staticmethod(time.time)})
        import _mcp
        with patched(H, _client=lambda *a: Wego(), time=clock), patched(G, _c=lambda: Wego(), time=clock), \
                patched(_mcp, time=clock):
            return fn(), left
    fly = lambda: G.wego_flights("JFK", "LHR", IN, currency="USD", cache_ttl=0)  # noqa: E731
    stay = lambda: H.wego_hotels("LIS", IN, OUT, cache_ttl=0)  # noqa: E731
    for fn in (fly, stay):
        assert run(fn, start, lost, trip)[1] == []
        assert "429" in str(raises(McpError, run, fn, start, no, trip))  # refused: not asked again
        assert "unreachable" in str(raises(McpError, run, fn, start, lost, lost, trip))
        assert "unreachable" in str(raises(McpError, run, fn, lost, trip))  # a new search is not started twice


def test_verify_asks_only_the_failed_site_again():
    import hotel_verify as V
    asked, down = [], ["agoda"]

    def scrape(m, *a, **k):
        asked.append(m)
        if m in down:
            return [], "blocked", ""
        return V._normalise([{"name": f"{m} {i}", "price": str(100 + i)} for i in range(3)], m, "Lisbon", 3, "EUR"), None, "u"

    class Resp:
        def read(self):
            return b'{"Browser": "Chrome"}'

    def run(**k):
        del asked[:]
        with patched(V, _scrape_merchant=scrape, _port=lambda p: 1), patched(V.urllib.request, urlopen=lambda *a, **kw: Resp()):
            r = V.verify("Lisbon", IN, OUT, "EUR", adults=2, merchants=("booking", "agoda"), **k)
        return sorted(asked), r
    with tempfile.TemporaryDirectory() as tmp, patched(_common, CACHE_DIR=tmp):
        first, a = run()
        assert first == ["agoda", "booking"] and a["count"] == 3 and "agoda" in a["merchant_errors"], a
        assert run(cache_ttl=0)[0] == ["agoda", "booking"]  # asked for live prices
        assert run(max_km=5)[0] == ["agoda", "booking"]  # another search
        del down[:]
        again, b = run()
        assert again == ["agoda"] and b["count"] == 6 and "merchant_errors" not in b, (again, b)
        assert run()[0] == []  # complete now: the whole answer is kept
    down.append("agoda")
    with tempfile.TemporaryDirectory() as tmp, patched(_common, CACHE_DIR=tmp):
        real = time.time
        for later, want in ((0, ["agoda", "booking"]), (600, ["agoda"]), (1200, ["agoda", "booking"])):
            with patched(_common.time, time=lambda: real() + later):  # reuse does not renew the 15 minutes
                assert run()[0] == want, later


def test_tripcom_hotel_page_waits_for_the_rooms_not_for_the_clock():
    import tripcom_value as T
    now = [0.0]

    class Clock:
        time = staticmethod(lambda: now[0])
        sleep = staticmethod(lambda s: now.__setitem__(0, now[0] + s))
    room = "Choose your room\nDeluxe Double Room\nTotal price: USD 105\nReserve\nGuest Reviews\n"
    took = {}
    for late in (1, 20, 999):
        now[0] = 0.0
        page = lambda cdp, js: ((room if now[0] >= late else "Loading") if "innerText" in js else "x")  # noqa: E731
        with patched(T, _tab=lambda: ({"id": 1}, lambda *a: {}), _close=lambda t: None, _ev=page, PORT=1, CUR="USD", time=Clock), \
                patched(T.hv, time=Clock, _blocked=lambda cdp: None):
            took[late] = (len(T.inspect("1", IN, OUT, False)["rooms"]), now[0])
    assert took[1][0] == 1 and took[1][1] < 11 and took[20][0] == 1 and took[999][0] == 0 and took[999][1] < 26, took


def main():
    tests = [v for k, v in globals().items() if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"ok   {t.__name__}")
        except Exception:
            failed += 1
            print(f"FAIL {t.__name__}")
            traceback.print_exc()
    if failed:
        print(f"{failed} TEST(S) FAILED")
        return 1
    print("ALL TESTS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
