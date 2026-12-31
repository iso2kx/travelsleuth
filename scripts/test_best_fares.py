"""Offline tests for best_fares merging, seller flags, filters and fare_watch rules (no network).

Run: python3 scripts/test_best_fares.py   -> must end with ALL TESTS PASSED
"""
import json
import os as _os, tempfile as _tf
_os.environ["FTP_SETTINGS"] = _os.path.join(_tf.mkdtemp(), "settings.json")
_os.environ["FTP_NO_SETUP"] = "1"
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import best_fares as bf  # noqa: E402
import fare_watch as fw  # noqa: E402
from _common import SearchBackendError  # noqa: E402
from _mcp import flight_key  # noqa: E402
from sellers import seller_info, badge, first_party  # noqa: E402


def row(key, price, **kw):
    seller = kw.pop("seller", None)
    r = {"key": tuple(key), "total": price, "stops": kw.pop("stops", len([k for k in key if k != "|"]) - 1),
         "depart": kw.pop("depart", "10:00"), "arrive": "18:00", "plus_days": 0, "dur_min": kw.pop("dur", 480),
         "to": kw.pop("to", "LHR"), "airline": "X", "self_transfer": kw.pop("st", False),
         "book_url": f"https://x/{price}", **kw}
    if seller is not None:
        r["seller_info"] = seller_info(seller)
        r["direct"] = first_party(r["seller_info"])
    return r


def fake_sources(google, skip, wego, kiwi=()):
    def g(*a):
        if isinstance(google, Exception):
            raise google
        return google
    bf._google, bf._skiplagged, bf._wego = g, lambda *a: skip, lambda *a: wego
    bf._kiwi = lambda *a: [{**x, "direct": False} for x in kiwi]  # offline; Kiwi is an agency


def test_kiwi_and_return_pointer():
    """Kiwi merges with Google despite Google's repeated flight number; a Skiplagged '| ?' row gets a
    'likely return' pointer only when exactly one named itinerary shares its outbound."""
    S = bf.SEP
    g = [row(["BA112", S, "BA117", "BA117"], 2133.0)]
    k = [{**row(["BA112", S, "BA117"], 2059.0), "kiwi_multi": False}]
    sk = [row(["EI104", S, "?"], 1500.0), row(["BA112", S, "?"], 1900.0)]
    w = [row(["EI104", S, "EI160"], 1600.0, seller="kiwi.com"), row(["EI104", S, "EI162"], 1610.0, seller="kiwi.com")]
    fake_sources(g, sk, w, k)
    r = bf.best_fares("JFK", "LHR", "2027-03-10", "2027-03-17", currency="USD", adults=1, children=0, direct_only=False)
    by = {m["key"]: m for m in r["rows"]}
    m = by[("BA112", S, "BA117")]
    assert m["prices"] == {"google": 2133.0, "kiwi": 2059.0} and m["best_source"] == "kiwi", m["prices"]
    assert by[("BA112", S, "?")]["likely_return"] == "BA117"
    assert "likely_return" not in by[("EI104", S, "?")] and by[("EI104", S, "?")]["return_candidates"] == 2
    assert bf.norm_key(("BA116", "BA116", S, "BA113")) == ("BA116", S, "BA113")
    r = bf.best_fares("JFK", "LHR", "2027-03-10", "2027-03-17", currency="USD", adults=1, children=0, direct_only=True)
    assert all("kiwi" not in m["prices"] and "wego" not in m["prices"] for m in r["rows"])  # both are agencies here


def test_merge():
    fake_sources([row(["BA112"], 290.0), row(["VS4"], 600.0)],
                 [row(["BA112"], 290.0), row(["EI104", "EI158"], 261.0, st=True),
                  row(["XX1"], 50.0, to="LGW")],  # lands elsewhere: must be dropped
                 [row(["BA112"], 285.0, seller="traveloka.com"), row(["EI104", "EI158"], 258.0, seller="waya.travel")])
    r = bf.best_fares("JFK", "LHR", "2027-03-10", currency="USD", direct_only=False)
    top = r["rows"][0]
    assert top["key"] == ("EI104", "EI158") and top["best"] == 258.0 and top["best_source"] == "wego", top
    assert top["self_transfer"] and top["google"] is None
    assert top["wego_seller"]["kind"] == "agency" and top["direct_best"] is None
    tr = next(m for m in r["rows"] if m["key"] == ("BA112",))
    assert tr["best"] == 285.0 and tr["google"] == 290.0 and tr["prices"]["skiplagged"] == 290.0
    assert tr["wego_seller"]["kind"] == "agency" and not tr["self_transfer"]
    assert tr["direct_best"] == (290.0, "google")  # the agency is cheaper; Google is the direct option
    assert r["cheapest_direct"]["key"] == ("BA112",)
    assert all(m["key"] != ("XX1",) for m in r["rows"])
    assert all(s["ok"] for s in r["sources"].values())


def test_filters():
    g = [row(["BA112"], 290.0, depart="23:30"), row(["VS4"], 600.0, depart="09:00", dur=400),
         row(["AA100", "EI158"], 280.0, stops=1)]
    w = [row(["EI104", "EI158"], 258.0, seller="waya.travel", st=False),
         row(["UA14"], 500.0, seller="united.com"), row(["DL1"], 510.0, seller="edreams.com")]
    fake_sources(g, [row(["EI104", "EI158"], 261.0, st=True)], w)
    r = bf.best_fares("JFK", "LHR", "2027-03-10", direct_only=True)
    assert all(m["key"] != ("EI104", "EI158") or "wego" not in m["prices"] for m in r["rows"])
    assert ("DL1",) not in {m["key"] for m in r["rows"]}  # eDreams is an agency
    assert ("UA14",) in {m["key"] for m in r["rows"]}  # sold by the airline itself
    r = bf.best_fares("JFK", "LHR", "2027-03-10", no_self_transfer=True, direct_only=False)
    assert all(m["key"] != ("EI104", "EI158") or "skiplagged" not in m["prices"] for m in r["rows"])
    r = bf.best_fares("JFK", "LHR", "2027-03-10", max_stops=0, direct_only=False)
    assert all(m["stops"] == 0 for m in r["rows"])
    r = bf.best_fares("JFK", "LHR", "2027-03-10", airlines="VS,UA", direct_only=False)
    assert {m["key"] for m in r["rows"]} == {("VS4",), ("UA14",)}
    r = bf.best_fares("JFK", "LHR", "2027-03-10", depart_before=12, direct_only=False)
    assert ("BA112",) not in {m["key"] for m in r["rows"]}
    r = bf.best_fares("JFK", "LHR", "2027-03-10", sort="duration", direct_only=False)
    assert r["rows"][0]["key"] == ("VS4",)
    r = bf.best_fares("JFK", "LHR", "2027-03-10", adults=2, direct_only=False)
    assert r["pax"] == 2 and r["rows"][0]["per_person"] == r["rows"][0]["best"] / 2
    nh = next(m for m in r["rows"] if m["key"] == ("UA14",))
    assert nh["wego_seller"]["kind"] == "airline" and nh["direct_best"] == (500.0, "wego")


def test_default_airline_only():
    """Default = airline-direct: Kiwi and Skiplagged are not called; agency rows on Wego are dropped."""
    called = []
    fake_sources([row(["BA112"], 290.0)], [row(["EI104", "EI158"], 261.0)],
                 [row(["BA112"], 285.0, seller="traveloka.com"), row(["UA14"], 300.0, seller="united.com")],
                 [row(["VS4"], 200.0)])
    bf._kiwi = lambda *a: called.append("kiwi") or []
    bf._skiplagged = lambda *a: called.append("skiplagged") or []
    r = bf.best_fares("JFK", "LHR", "2027-03-10", currency="USD")
    assert r["direct_only"] and not called, called
    assert set(r["sources"]) == {"google", "wego"}, r["sources"]
    keys = {m["key"]: m for m in r["rows"]}
    assert keys[("BA112",)]["best"] == 290.0 and "wego" not in keys[("BA112",)]["prices"]  # agency fare dropped
    assert keys[("UA14",)]["best"] == 300.0  # the airline's own site on Wego stays
    assert ("EI104", "EI158") not in keys and ("VS4",) not in keys


def test_round_trip_keys():
    fake_sources([row(["BA112", "|", "BA117"], 520.0)], [row(["BA112", "|", "BA117"], 515.0)],
                 [row(["BA112", "|", "BA117"], 505.0, seller="trip.com")])
    r = bf.best_fares("JFK", "LHR", "2027-03-10", "2027-03-17", direct_only=False)
    m = r["rows"][0]
    assert m["key"] == ("BA112", "|", "BA117") and m["best"] == 505.0 and len(r["rows"]) == 1
    assert not m["maybe_self_transfer"]  # one carrier per direction
    assert r["cheapest_direct"]["direct_best"] == (520.0, "google")  # trip.com is an agency


def test_sellers():
    """First party vs agency only: the tool ships no third-party ratings."""
    for code in ("ana.co.jp", "flyscoot.com", "airasia.com-fd"):
        assert seller_info(code)["kind"] == "airline" and first_party(seller_info(code)), code
    assert first_party(seller_info("lufthansa.com", airline_names=["Lufthansa"]))  # name match, not in the file
    assert first_party(seller_info("worldwide.easyjet.com", airline_names=["easyJet", "Ryanair"]))  # subdomain
    assert first_party(seller_info("ita-airways.com", airline_names=["ITA Airways"]))  # hyphen in the domain
    assert not first_party(seller_info("kiwi.com", airline_names=["easyJet", "Ryanair"]))
    for code in ("gotogate.sg", "sg.edreams.com", "kiwi.com", "sg.wego.com", "never-heard.example", "?", None):
        assert seller_info(code)["kind"] == "agency" and not first_party(seller_info(code)), code
    assert seller_info("gotogate.sg")["name"] == "Gotogate" and seller_info("odigeo.com")["name"] == "eDreams"
    assert badge(seller_info("waya.travel")) == "WAYA (agency)"
    assert badge(seller_info("never-heard.example")) == "never-heard.example (agency)"
    assert badge(seller_info("ana.co.jp")) == "ana.co.jp (airline)"
    assert badge(seller_info("sg.wego.com")) == "Wego checkout (agency)"
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "sellers.json"), encoding="utf-8") as f:
        data = json.load(f)
    keys = {k for v in data["agencies"].values() for k in v}
    assert keys <= {"name", "aliases", "note"}, f"sellers.json must carry no ratings: {keys}"
    assert "trustpilot" not in json.dumps(data).lower()
    # wider official airline list + per-run env overrides
    assert first_party(seller_info("swiss.com")) and first_party(seller_info("koreanair.com"))
    import sellers as S
    try:
        os.environ["FTP_AIRLINE_DIRECT"] = "never-heard.example"
        os.environ["FTP_AGENCIES"] = "myota.example=My OTA"
        S._cache.clear()
        assert seller_info("never-heard.example")["kind"] == "airline"
        assert seller_info("myota.example")["name"] == "My OTA"
        assert seller_info("myota.example")["kind"] == "agency"
    finally:
        os.environ.pop("FTP_AIRLINE_DIRECT", None)
        os.environ.pop("FTP_AGENCIES", None)
        S._cache.clear()
    assert seller_info("never-heard.example")["kind"] == "agency"


def test_google_fault_still_answers():
    fake_sources(SearchBackendError(13, 94), [row(["BA112"], 290.0)], [row(["BA112"], 285.0, seller="kiwi.com")])
    r = bf.best_fares("JFK", "LHR", "2027-03-10", currency="USD", direct_only=False)
    assert r["sources"]["google"]["ok"] is False and r["sources"]["google"]["fault"] is True
    assert r["rows"][0]["best"] == 285.0 and r["rows"][0]["google"] is None


def test_hidden_agency_fares_and_page_note():
    fake_sources([], [], [row(["BA112"], 285.0, seller="kiwi.com"), row(["BA114"], 290.0, seller="kiwi.com")])
    r = bf.best_fares("JFK", "LHR", "2027-03-10", currency="USD", direct_only=True)
    assert r["rows"] == [] and "2 travel-agency fares hidden" in r["sources"]["wego"]["note"], r["sources"]
    r = bf.best_fares("JFK", "LHR", "2027-03-10", currency="USD", direct_only=False)
    assert "hidden" not in r["sources"]["wego"]["note"] and len(r["rows"]) == 2
    fake_sources([row(["BA112"], 290.0, page=True, page_note="1 could not be read")], [], [])
    r = bf.best_fares("JFK", "LHR", "2027-03-10", currency="USD")
    note = r["sources"]["google"]["note"]
    assert note.startswith("partial") and "1 could not be read" in note, note
    for extra, want in (({}, "read in a browser"), ({"incomplete": True}, "partial: read in a browser")):
        fake_sources([row(["BA112"], 290.0, page=True, browser=True, page_note="read in a browser", **extra)], [], [])
        note = bf.best_fares("JFK", "LHR", "2027-03-10", currency="USD")["sources"]["google"]["note"]
        assert note == want, note  # the browser has the full list


def test_browser_closes_when_google_is_done():
    import threading
    import browser
    closed, real = threading.Event(), browser.close_now
    browser.close_now = closed.set
    try:
        fake_sources([row(["BA112"], 290.0)], [], [])
        bf.best_fares("JFK", "LHR", "2027-03-10", currency="USD")
        assert not closed.wait(0.3)  # another search can follow
        bf._wego = lambda *a: [] if closed.wait(5) else 1 / 0  # Wego still works while the browser closes
        r = bf.best_fares("JFK", "LHR", "2027-03-10", currency="USD", wego=True, last_search=True)
        assert r["sources"]["wego"]["ok"], r["sources"]["wego"]
        go, slow = threading.Event(), threading.Event()
        browser.close_now = lambda: (go.wait(5), slow.set())
        bf.best_fares("JFK", "LHR", "2027-03-10", currency="USD", wego=False, last_search=True)
        assert not slow.is_set()  # the answer did not wait for the browser
        go.set()
    finally:
        browser.close_now = real


def test_flight_key():
    assert flight_key("TR 0608") == "TR608" and flight_key("tr608") == "TR608" and flight_key("5J818") == "5J818"


def test_watch_rules():
    calls = {}

    def fake_fares(*a, **k):
        calls["ttl"] = k.get("cache_ttl")
        return calls["next"]
    fw.fares = fake_fares
    calls["next"] = [{"price": 300.0, "flight_numbers": ["BA112"], "source": "rpc", "flight_url": "u"}]
    ok = fw.check("JFK", "LHR", "2027-03-10")
    assert ok["status"] == "ok" and calls["ttl"] == 0, (ok, calls)  # never cached
    calls["next"] = [{"price": 250.0, "flight_numbers": ["BA112"], "source": "page"}]
    assert fw.check("JFK", "LHR", "2027-03-10")["status"] == "ok"
    calls["next"] = [{"price": 250.0, "flight_numbers": ["BA112"], "source": "page", "incomplete": True}]
    assert fw.check("JFK", "LHR", "2027-03-10")["status"] == "partial"
    calls["next"] = []
    assert fw.check("JFK", "LHR", "2027-03-10")["status"] == "empty"

    def boom(*a, **k):
        raise SearchBackendError(13, 94)
    fw.fares = boom
    assert fw.check("JFK", "LHR", "2027-03-10")["status"] == "fault"

    # CLI: degraded checks are NOT written; ok checks are; new low alerts (exit 3)
    d = tempfile.mkdtemp()
    hist = os.path.join(d, "h.jsonl")
    fw.fares = lambda *a, **k: [{"price": 250.0, "flight_numbers": ["BA112"], "source": "page", "incomplete": True}]
    assert fw._main(["JFK", "LHR", "2027-03-10", "--file", hist]) == 2 and not os.path.exists(hist)
    fw.fares = lambda *a, **k: [{"price": 300.0, "flight_numbers": ["BA112"], "source": "rpc"}]
    assert fw._main(["JFK", "LHR", "2027-03-10", "--file", hist]) == 0
    fw.fares = lambda *a, **k: [{"price": 280.0, "flight_numbers": ["BA112"], "source": "rpc"}]
    assert fw._main(["JFK", "LHR", "2027-03-10", "--file", hist]) == 3
    lines = [json.loads(x) for x in open(hist, encoding="utf-8")]
    assert [x["price"] for x in lines] == [300.0, 280.0], lines
    # the results page is another list: its first price is recorded, but it is no "new low" against the old one
    for price, code in ((270.0, 0), (260.0, 3)):
        fw.fares = lambda *a, **k: [{"price": price, "flight_numbers": ["BA112"], "source": "page"}]
        assert fw._main(["JFK", "LHR", "2027-03-10", "--file", hist]) == code, price


def test_return_flex_kiwi_nights():
    """Return flex scan asks Kiwi for one fewer night because its nights_in_dst window includes
    the arrival day (7 requested returned 8-night pairs)."""
    import best_fares as bf
    import kiwi
    calls = {}
    orig = kiwi.kiwi_flights

    def fake(dep, arr, date, ret=None, **kw):
        calls.update(kw)
        return [{"date": "2027-03-09", "ret_date": "2027-03-16", "price": 100.0}]

    kiwi.kiwi_flights = fake
    try:
        cal = bf.cheapest_days("JFK", "LHR", "2027-03-10", "2027-03-17", flex=1, currency="USD")
    finally:
        kiwi.kiwi_flights = orig
    assert calls.get("nights") == 6 and cal and cal[0][1] == "2027-03-16", (calls, cal)


def main():
    for t in (test_kiwi_and_return_pointer, test_merge, test_filters, test_round_trip_keys, test_sellers, test_google_fault_still_answers,
              test_hidden_agency_fares_and_page_note,
              test_browser_closes_when_google_is_done, test_flight_key, test_watch_rules, test_airline_names, test_return_flex_kiwi_nights):
        t()
        print("ok", t.__name__)
    print("ALL TESTS PASSED")



def test_airline_names():
    from _common import airline_name
    from fli.models import Airline
    assert airline_name(Airline.LH) == "Lufthansa"      # fli 0.9.0 says "Lufthansa Cargo"
    assert airline_name(Airline.SQ) == "Singapore Airlines"
    assert airline_name("LH") == "Lufthansa"
    assert airline_name("LH", provided_name="Lufthansa AG") == "Lufthansa AG"
    for code, want in (("AZ", "ITA Airways"), ("TP", "TAP Air Portugal"), ("QH", "Bamboo Airways"),
                       ("JX", "STARLUX Airlines"), ("W4", "Wizz Air Malta"), ("DK", "Sunclass Airlines"),
                       ("BY", "TUI Airways"), ("KM", "KM Malta Airlines"), ("FC", "Link Airways"),
                       ("P4", "Air Peace"), ("UK", "Air India")):
        assert airline_name(code) == want, (code, airline_name(code), want)

if __name__ == "__main__":
    main()
