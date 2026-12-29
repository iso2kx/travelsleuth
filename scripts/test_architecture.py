#!/usr/bin/env python
"""Offline checks for the shared provider/transport architecture."""
import contextlib
import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from domain import FlightRow, HotelRow  # noqa: E402
from provider_api import ProviderError, SearchEnvelope, run_provider  # noqa: E402
from source_policy import enabled, needs_browser, terms_note  # noqa: E402
import flight_providers as FP  # noqa: E402
from flight_providers import REGISTRY, _FlightProvider, get_provider  # noqa: E402
from provider_api import Provider  # noqa: E402


@contextlib.contextmanager
def _patched(obj, **attrs):
    old = {k: getattr(obj, k) for k in attrs}
    for k, v in attrs.items():
        setattr(obj, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            setattr(obj, k, v)


def _error(fn, *a, **k):
    try:
        fn(*a, **k)
    except Exception as e:
        return e
    raise AssertionError("expected an error")


def test_envelope_and_provider_faults():
    e = SearchEnvelope(query={"q": "x"})
    e.add("one", [{"price": 1}])
    e.add("two", error="boom")
    assert e.rows == [{"price": 1}]
    assert e.sources["one"].ok and not e.sources["two"].ok
    assert not e.failed()

    e2 = run_provider("bad", lambda: (_ for _ in ()).throw(ProviderError("bad", "down")))
    assert e2.failed() and "down" in e2.warnings[0]
    assert e2.rows == []


def test_domain_rows():
    f = FlightRow("google", 100.0, currency="USD", stops=1, flight_numbers=["AA1"]).as_dict()
    assert f["source"] == "google" and f["flight_numbers"] == ["AA1"]
    h = HotelRow("tripcom", "Hotel", 50.0, km=0.4).as_dict()
    assert h["name"] == "Hotel" and h["km"] == 0.4


def test_source_policy():
    assert needs_browser("booking") and not needs_browser("google")
    assert terms_note("tripcom")
    old = os.environ.get("FTP_SOURCE_GOOGLE")
    os.environ["FTP_SOURCE_GOOGLE"] = "off"
    try:
        assert not enabled("google")
    finally:
        if old is None:
            os.environ.pop("FTP_SOURCE_GOOGLE", None)
        else:
            os.environ["FTP_SOURCE_GOOGLE"] = old


def test_flight_registry_is_a_provider_contract():
    for name in ("google", "skiplagged", "wego", "kiwi"):
        p = REGISTRY[name]
        assert isinstance(p, Provider), name
        assert p.name == name and "flights" in p.capabilities
        assert callable(p.search)
    assert "multicity" in REGISTRY["google"].capabilities
    assert "self_transfer" in REGISTRY["kiwi"].capabilities


def test_provider_wraps_adapter_faults_in_a_typed_error():
    class Boom(_FlightProvider):
        name = "boom"

        def _fn(self, *a):
            raise ValueError("socket gone")

    b = Boom()
    b._fn = lambda *a: (_ for _ in ()).throw(ValueError("socket gone"))
    try:
        b.search("JFK", "LHR", "2027-03-10")
    except ProviderError as e:
        assert e.source == "boom" and "socket gone" in str(e) and e.retryable
    else:
        raise AssertionError("adapter fault must not read as an empty result")
    try:
        get_provider("nope")
    except ProviderError as e:
        assert not e.retryable
    else:
        raise AssertionError("unknown source must raise")


def test_provider_search_records_rows_in_the_envelope():
    class Stub(_FlightProvider):
        name = "stub"

    s = Stub()
    s._fn = lambda dep, arr, date, ret, o: [{"key": ("AA1",), "total": 100.0}]
    env = run_provider("stub", s.search, "JFK", "LHR", "2027-03-10", None, {})
    assert env.sources["stub"].ok and env.sources["stub"].count == 1
    assert env.rows[0]["total"] == 100.0


def test_library_maps_rows_and_source_faults_to_models():
    import library as L
    row = {"key": ("AA1", "|", "AA2"), "best": 500.0, "best_source": "google", "stops": 1,
           "depart": "08:00", "arrive": "20:00", "dur_min": 720, "airline": "AA",
           "links": {"google": "https://x"}, "prices": {"google": 500.0}, "direct_best": (480.0, "google")}
    f = L._flight_model(row, "USD")
    assert f.source == "google" and f.price == 500.0 and f.flight_numbers == ["AA1", "AA2"]
    assert f.book_url == "https://x" and f.direct
    h = L._hotel_model({"name": "Hotel X", "price": 90.0, "rating": 4.2, "km": 0.5,
                        "url": "u"}, "USD")
    assert h.name == "Hotel X" and h.score == 4.2 and h.km == 0.5
    s = L._source_status({"google": {"ok": True, "rows": 3, "note": "ok"},
                                    "wego": {"ok": False, "error": "down"},
                                    "kiwi": {"ok": True, "rows": 1, "note": "partial: x"}})
    assert s["google"].ok and s["google"].count == 3 and not s["wego"].ok
    assert s["wego"].error == "down" and s["kiwi"].partial


def test_source_policy_gates_settings_source_on():
    import settings as S
    old = os.environ.get("FTP_SOURCE_WEGO")
    os.environ["FTP_SOURCE_WEGO"] = "off"
    try:
        assert not S.source_on("wego")
        os.environ["FTP_SOURCE_WEGO"] = "on"
        assert S.source_on("wego")
    finally:
        if old is None:
            os.environ.pop("FTP_SOURCE_WEGO", None)
        else:
            os.environ["FTP_SOURCE_WEGO"] = old


def test_hotel_sources_use_the_provider_contract():
    import hotel_providers as HP
    from domain import HotelRow

    def good(city, keyword, ci, co, poi, **k):
        return ([{"source": "agoda", "name": "A", "price": 100.0, "km": 0.4,
                  "score": 8.5, "url": "u"}], None)

    def bad(city, keyword, ci, co, poi, **k):
        return [], "boom"

    rows = HP.source_provider("agoda", good).search("Lisbon", "Baixa", "2027-05-01", "2027-05-03")
    assert len(rows) == 1 and isinstance(rows[0], HotelRow) and rows[0].name == "A"
    assert rows[0].price == 100.0 and rows[0].km == 0.4 and rows[0].score == 8.5
    try:
        HP.source_provider("booking", bad).search("Lisbon", "Baixa", "2027-05-01", "2027-05-03")
    except ProviderError as e:
        assert e.source == "booking" and e.message == "boom"
    else:
        raise AssertionError("a source fault must not read as an empty area")


def test_transport_impersonating_backends():
    import sys
    import types
    import transport

    class Resp:
        status_code = 200
        content = b"ok"
        text = "ok"

    seen = []
    fake_cc = types.SimpleNamespace(
        request=lambda *a, **k: (seen.append(("curl_cffi", k)) or Resp()))
    cc_pkg = types.ModuleType("curl_cffi")
    cc_pkg.requests = fake_cc

    class FakePrimpClient:
        def __init__(self, impersonate=None):
            seen.append(("primp", {"impersonate": impersonate}))

        def set_cookies(self, url, cookies):
            assert (url, cookies) == ('https://www.google.com', {'SOCS': 'CAE='})

        def get(self, url, **k):
            seen.append(("primp.get", k))
            return Resp()

    primp_mod = types.ModuleType("primp")
    primp_mod.Client = FakePrimpClient
    old = (sys.modules.get("curl_cffi"), sys.modules.get("primp"))
    sys.modules["curl_cffi"], sys.modules["primp"] = cc_pkg, primp_mod
    transport._PRIMP_LOCAL.__dict__.clear()
    try:
        out = transport.request_bytes(
            "https://x.test/", policy=transport.HttpPolicy(retries=0, backend="curl_cffi",
                                                          impersonate="chrome"))
        assert out == b"ok" and seen[0][0] == "curl_cffi"
        assert seen[0][1]["impersonate"] == "chrome"
        out2 = transport.request_bytes(
            "https://x.test/", policy=transport.HttpPolicy(retries=0, backend="primp",
                                                          impersonate="chrome"))
        assert out2 == b"ok" and seen[-1][0] == "primp.get"
    finally:
        for name, mod in zip(("curl_cffi", "primp"), old):
            if mod is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = mod
        transport._PRIMP_LOCAL.__dict__.clear()


def test_impersonating_sources_go_through_the_transport():
    import transport
    import hotel_fares
    import tripcom_flights
    seen = []
    old = transport.request_text
    transport.request_text = lambda url, **kw: (seen.append(kw["policy"]) or "<html></html>")
    try:
        try:
            tripcom_flights.fares("SIN", "BKK", "2027-03-10", currency="USD")
        except RuntimeError:
            pass  # the fake page carries no fares
        hotel_fares.fetch({"ts": "x", "hl": "en"}, "Lisbon")
        assert seen[0].backend == "curl_cffi" and seen[0].impersonate == "chrome"
        assert seen[1].backend == "primp" and seen[1].params
    finally:
        transport.request_text = old


def test_browser_session_owns_the_tab_and_socket():
    import browser_session as BS
    import hotel_verify as HV
    sent, closed = [], []

    class Sock:
        def close(self):
            closed.append("sock")

    def fake_attach(port, fresh=False):
        return ({"id": "T"}, Sock(),
                lambda m, p=None: sent.append((m, p or {})) or {"result": {}})

    old = (HV._attach, HV._close_tab, HV._ev)
    HV._attach = fake_attach
    HV._close_tab = lambda tab_id, port: closed.append(("tab", tab_id))
    HV._ev = lambda cdp, expr, aw=False: "value"
    try:
        with BS.BrowserSession(1234, fresh=True) as s:
            s.navigate("https://example.test/")
            assert s.eval("1+1") == "value"
        assert ("Page.enable", {}) in sent
        assert ("Page.navigate", {"url": "https://example.test/"}) in sent
        assert closed == ["sock", ("tab", "T")]
        # keep_tab leaves the tab open for the next merchant
        closed.clear()
        s2 = BS.BrowserSession(1234, fresh=True)
        s2.close(keep_tab=True)
        assert closed == ["sock"]
    finally:
        HV._attach, HV._close_tab, HV._ev = old


def test_transport_cache_and_error_taxonomy():
    import transport
    import _common
    calls = []
    old_fetch, old_throttle = transport._fetch_once, transport.throttle
    transport._fetch_once = lambda *a, **k: (calls.append(1) or b"payload")
    transport.throttle = lambda *a, **k: None
    try:
        p = transport.HttpPolicy(cache_ttl=60, retries=0)
        a = transport.request_text("https://x.test/c", cache_key=("arch_cache_test",), policy=p)
        b = transport.request_text("https://x.test/c", cache_key=("arch_cache_test",), policy=p)
        assert a == b == "payload" and len(calls) == 1, "a cached source must not be fetched twice"
    finally:
        transport._fetch_once, transport.throttle = old_fetch, old_throttle
        _common.cache_clear()

    # every source fault is catchable as one type
    import browser
    import gf_page
    import skiplagged
    for exc in (_common.SearchBackendError(13), _common.SearchUnavailable(OSError("x")),
                browser.NoBrowser("nope"), gf_page.PageError("drift"),
                skiplagged.SkiplaggedError("down")):
        assert isinstance(exc, ProviderError), type(exc).__name__
        assert exc.source and isinstance(exc.retryable, bool)


def test_pacing_is_one_shared_pacer_per_host():
    import _common
    import transport
    from _mcp import McpClient
    assert transport.pace_key("https://www.google.com/travel/flights") == "default"
    assert transport.pace_key("https://mcp.skiplagged.com/mcp") == "mcp.skiplagged.com"
    c = McpClient("https://mcp.trivago.com/mcp", min_gap=0.5)
    assert c._pace == "mcp.trivago.com"
    # the MCP client and the transport share one bucket per host
    assert _common.pacer(c._pace) is _common.pacer("mcp.trivago.com")
    assert _common.pacer("mcp.trivago.com") is not _common.pacer("default")


def test_a_refusal_is_sent_once():
    """403 and 429 mean stop. Only a network fault or a server error is worth another try."""
    import urllib.error
    import transport
    for code, sent, later in ((429, 1, True), (403, 1, False), (404, 1, False), (503, 3, True), (None, 3, True)):
        n = []

        def fetch(url, *a):
            n.append(1)
            raise urllib.error.HTTPError(url, code, "x", {}, io.BytesIO()) if code else OSError("no network")
        with _patched(transport, _fetch_once=fetch, backoff=lambda *a: None, throttle=lambda *a, **k: None):
            e = _error(transport.request_text, "https://x.test/")
        assert isinstance(e, ProviderError), repr(e)
        assert (len(n), e.retryable, e.status) == (sent, later, code), (code, len(n), e.retryable, e.status)

    class Client:  # the impersonating backends report the status in their own way
        def get(self, url, **k):
            n.append(1)
            return type("R", (), {"status_code": 429, "content": b"", "text": ""})()
    n = []
    with _patched(transport, primp_client=lambda *a: Client(), backoff=lambda *a: None, throttle=lambda *a, **k: None):
        e = _error(transport.request_text, "https://x.test/", policy=transport.HttpPolicy(backend="primp"))
    assert len(n) == 1 and e.status == 429, (len(n), e)


def test_missing_package_and_wrong_input_are_not_source_faults():
    import best_fares as BF
    import transport
    from _common import InputError, SearchBackendError

    def boom(e):
        def fn(*a, **k):
            raise e
        return fn
    missing = ModuleNotFoundError("No module named 'fli'")
    with _patched(transport, _fetch_once=boom(missing), backoff=lambda *a: None, throttle=lambda *a, **k: None):
        assert _error(transport.request_text, "https://x.test/") is missing
    g = FP.REGISTRY["google"]
    for e in (missing, InputError("departure date is in the past"), SearchBackendError(13)):
        with _patched(g, _fn=boom(e)):
            assert _error(g.search, "JFK", "LHR", "2027-03-10") is e, e  # the type and message stay as they are
    only_google = dict(kiwi=False, skiplagged=False, wego=False, bags=0, currency="USD")
    with _patched(g, _fn=boom(missing)):
        s = BF.best_fares("JFK", "LHR", "2027-03-10", **only_google)["sources"]["google"]
    assert not s["ok"] and "pip install -r requirements.txt" in s["error"], s
    with _patched(g, _fn=boom(SearchBackendError(3))):
        s = BF.best_fares("JFK", "LHR", "2027-03-10", **only_google)["sources"]["google"]
    assert s["fault"] is True and s["error"].startswith("Google returned gRPC 3"), s


def test_an_incomplete_area_answer_keeps_its_hotels():
    import area_search as A
    row = A._offer("agoda", "Hotel A", 100, 0.4, 8.5, "https://x")
    old = A._FNS["agoda"]
    A._FNS["agoda"] = lambda *a, **k: ([row], "page 2 failed")
    try:
        rows, err = A._run_source("agoda", "Lisbon", "Baixa", "2027-05-01", "2027-05-03", None, currency="EUR")
    finally:
        A._FNS["agoda"] = old
    assert err == "page 2 failed" and [r["name"] for r in rows] == ["Hotel A"], (rows, err)
    assert rows[0]["currency"] == "EUR" and rows[0]["score"] == 8.5
    env = run_provider("agoda", lambda: (_ for _ in ()).throw(ProviderError("agoda", "page 2 failed", rows=[row])))
    assert env.rows == [row] and env.sources["agoda"].partial and not env.sources["agoda"].ok
    assert env.warnings == ["agoda: page 2 failed"]


def test_library_shows_failed_sources_and_scores():
    import area_search as A
    import best_hotels as BH
    import library as L
    stay = ("2027-05-01", "2027-05-03")
    answer = {"currency": "USD", "sources": {
        "agoda": {"ok": True, "error": None, "count": 1, "rows": [A._offer("agoda", "Hotel A", 100, 0.4, 8.5, "https://x")]},
        "booking": {"ok": False, "error": "blocked", "count": 0, "rows": []}}}
    with _patched(A, search=lambda *a, **k: answer):
        s = L.search_area("Lisbon", "Baixa", *stay)["sources"]
    assert s["agoda"]["ok"] and s["agoda"]["rows"][0]["score"] == 8.5, s
    assert s["booking"]["ok"] is False and s["booking"]["error"] == "blocked", s

    def merged(rows):
        return {"currency": "EUR", "nights": 2, "rows": rows, "sources": {
            "wego": {"ok": False, "error": "HTTP 503"}, "trivago": {"ok": True, "rows": len(rows)}}}
    with _patched(BH, best_hotels=lambda *a, **k: merged([])):
        r = L.search_hotels("Lisbon", *stay, currency="EUR")
    assert r["rows"] == [] and r["low"] is None and r["sources"]["wego"]["ok"] is False, r
    assert "HTTP 503" in r["warnings"][0] and r["currency"] == "EUR", r
    row = {"name": "A", "best": 90.0, "best_source": "trivago", "tax_known": False, "score": 8.1, "links": {"trivago": "u"}}
    with _patched(BH, best_hotels=lambda *a, **k: merged([row, {**row, "name": "B", "best": 100.0, "tax_known": True}])):
        r = L.search_hotels("Lisbon", *stay, currency="EUR", limit=1)
    assert r["low"] == 100.0 and r["found"] == 2 and len(r["rows"]) == 1, r
    assert (r["rows"][0]["source"], r["rows"][0]["url"], r["rows"][0]["score"]) == ("trivago", "u", 8.1), r
    assert any("resort fee" in w for w in r["warnings"]), r


def test_each_request_is_paced_once():
    import _common
    import hotel_compare
    import hotel_fares
    import hotel_reviews
    import hotelist
    import skiplagged
    import transport
    waits = []

    class Rec:
        def __init__(self, name):
            self.name = name

        def wait(self, min_gap=None):
            waits.append((self.name, min_gap))

        def ok(self):
            pass
        fault = ok
    cases = (
        (lambda: skiplagged._post({}), [("mcp.skiplagged.com", skiplagged._MIN_GAP)]),
        (lambda: hotel_reviews._trip_post("x", {}), [("www.trip.com", hotel_reviews.TRIP_GAP)]),
        (lambda: hotel_fares.fetch({"ts": "x"}, "Lisbon"), []),   # run() paces it
        (lambda: hotel_compare._fetch_image("https://img.test/1.jpg"), []),  # photos load in parallel
        (lambda: hotelist.call("get_hotel", {}), []),
    )
    with _patched(_common, pacer=lambda name=None: Rec(name)), _patched(transport, _fetch_once=lambda *a: b"{}"):
        for call, want in cases:
            waits.clear()
            with contextlib.suppress(Exception, SystemExit):  # the fake answer is not a real one
                call()
            assert waits == want, (waits, want)


def test_session_without_a_port_uses_the_browser_that_gets_closed():
    import browser_session as BS
    import hotel_verify as HV
    with _patched(BS.browser, port=lambda *a, **k: 4321), \
            _patched(HV, _attach=lambda port, fresh=False: ({"id": "T"}, None, None)):
        assert BS.BrowserSession().port == 4321


def test_best_fares_dispatches_through_the_registry():
    import best_fares as BF
    assert BF.PROVIDERS is FP.REGISTRY


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        t()
        print("ok", t.__name__)
    print("ALL TESTS PASSED")
