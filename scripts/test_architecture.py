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


def test_best_fares_dispatches_through_the_registry():
    import best_fares as BF
    assert BF.PROVIDERS is FP.REGISTRY


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        t()
        print("ok", t.__name__)
    print("ALL TESTS PASSED")
