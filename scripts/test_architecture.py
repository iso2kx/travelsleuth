#!/usr/bin/env python
"""Offline checks for the shared provider/transport architecture."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from domain import FlightRow, HotelRow  # noqa: E402
from provider_api import ProviderError, SearchEnvelope, run_provider  # noqa: E402
from source_policy import enabled, needs_browser, terms_note  # noqa: E402
import flight_providers as FP  # noqa: E402
from flight_providers import REGISTRY, _FlightProvider, get_provider  # noqa: E402
from provider_api import Provider  # noqa: E402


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
    s = L._sources_from_best_fares({"google": {"ok": True, "rows": 3, "note": "ok"},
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
    assert HP.GoogleHotels().capabilities >= {"hotels", "dated_prices"}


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


def test_best_fares_dispatches_through_the_registry():
    import best_fares as BF
    assert BF.PROVIDERS is FP.REGISTRY


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        t()
        print("ok", t.__name__)
    print("ALL TESTS PASSED")
