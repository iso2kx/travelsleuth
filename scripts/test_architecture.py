#!/usr/bin/env python
"""Offline checks for the shared provider/transport architecture."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from domain import FlightRow, HotelRow  # noqa: E402
from provider_api import ProviderError, SearchEnvelope, run_provider  # noqa: E402
from source_policy import enabled, needs_browser, terms_note  # noqa: E402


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


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        t()
        print("ok", t.__name__)
    print("ALL TESTS PASSED")
