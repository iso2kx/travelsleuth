"""Offline tests for hotel_verify's fee (all-in total) and same-room helpers.

No network, no browser. Run:  py -3.13 -B test_hotel_fees.py
Prints ALL TESTS PASSED and exits 0, or exits 1 on the first failure.
"""
import contextlib
import io
import json
import os
import sys
import traceback

os.environ.setdefault("FTP_NO_SETUP", "1")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hotel_verify as hv  # noqa: E402


@contextlib.contextmanager
def _patched(obj, **attrs):
    """Temporarily replace attributes on a module/object."""
    old = {k: getattr(obj, k) for k in attrs}
    for k, v in attrs.items():
        setattr(obj, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            setattr(obj, k, v)


def _layer(total=None, prepay=None, at_hotel=None):
    """Trip.com roomInfo[0].priceInfoLayer, same shape as the live payload."""
    lay = {"titleInfo": {"title": "Price Details"}}
    if prepay is not None:
        lay["payInfo"] = {"total": {"title": "Prepay Online", "content": prepay}}
    if at_hotel is not None:
        items, due = at_hotel
        lay["payAtHotel"] = {"items": [{"title": t, "content": c} for t, c in items],
                             "total": {"title": "Extra Charges (Due at Hotel)", "content": due}}
    if total is not None:
        lay["total"] = {"content": total}
    return lay


def test_money():
    m = hv._money
    assert m("$248.39") == 248.39 and m("$1,234.79") == 1234.79 and m("EUR 1,234") == 1234.0
    assert m("€24.00") == 24.0 and m("$607.") == 607.0
    # a lone comma / dot is not a number (the old regex matched "," and float("") raised)
    assert m(",") is None and m("€.") is None and m("") is None and m(None) is None and m("n/a") is None
    # decimal-comma forms are read right when they are unambiguous
    assert m("248,39 €") == 248.39 and m("1.234,56 €") == 1234.56 and m("1.234.567") == 1234567.0
    # Trip.com is always asked for an English locale, so "," there is a thousands separator
    assert hv._locale().startswith("en-"), hv._locale()
    for cc in ("PT", "DE", "FR", "GB", "SG", "US"):
        assert hv._locale(cc).startswith("en-"), (cc, hv._locale(cc))


def test_trip_fees():
    # Circus Circus, Las Vegas 2027-04-14..17 (live, 18 Dec 2026)
    room = {"priceInfoLayer": _layer("$248.39", "$95.33", ([("Resort fee", "$153.06")], "$153.06"))}
    assert hv._trip_fees(room) == (248.39, 153.06, ["Resort fee"]), hv._trip_fees(room)
    # two fee items, thousands separator
    room = {"priceInfoLayer": _layer("$1,234.79", "$1,122.95",
                                     ([("Other taxes", "$12.87"), ("Resort fee", "$98.97")], "$111.84"))}
    assert hv._trip_fees(room) == (1234.79, 111.84, ["Other taxes", "Resort fee"]), hv._trip_fees(room)
    # no payAtHotel: everything is prepaid; the layer has no "total" at all, only payInfo
    room = {"priceInfoLayer": _layer(prepay="$285.32")}
    assert hv._trip_fees(room) == (285.32, None, []), hv._trip_fees(room)
    # payAtHotel present but no layer total: total = prepay + due
    room = {"priceInfoLayer": _layer(prepay="€135.56", at_hotel=([("Other taxes", "€24.00")], "€24.00"))}
    tot, due, items = hv._trip_fees(room)
    assert abs(tot - 159.56) < 1e-9 and due == 24.0 and items == ["Other taxes"], (tot, due, items)
    # nothing at all
    assert hv._trip_fees({}) == (None, None, []), hv._trip_fees({})
    # a malformed amount does not raise
    assert hv._trip_fees({"priceInfoLayer": _layer(total=",")}) == (None, None, [])


def _agoda_room(book_incl, base_all_incl, book_excl=None):
    lo = {"basePrice": {"exclusive": book_excl, "allInclusive": base_all_incl}}
    return {"pricing": [{"currency": "USD", "price": {
        "perBook": {"exclusive": {"display": book_excl}, "inclusive": {"display": book_incl}},
        "perRoomPerNight": {"exclusive": {"display": 23.77, "loyaltyOfferSummary": lo},
                            "inclusive": {"display": 77.97, "loyaltyOfferSummary": lo}}}}]}


def test_agoda_fees():
    # Circus Circus (live): 233.92 all-in, 80.86 room+taxes -> 153.06 resort fee
    assert hv._agoda_fees(_agoda_room(233.92, 80.86, 71.32)) == 153.06
    # Lisbon (live): easyHotel 237.48 vs 231.48 -> 6.00 city tax
    assert hv._agoda_fees(_agoda_room(237.48, 231.48, 220.0)) == 6.0
    # no fee: Four Queens 254.30 == 254.30
    assert hv._agoda_fees(_agoda_room(254.30, 254.30, 225.05)) is None
    # a gap of 1 or less is rounding noise, not a fee
    assert hv._agoda_fees(_agoda_room(100.50, 100.00)) is None
    # missing fields
    assert hv._agoda_fees({}) is None
    assert hv._agoda_fees({"pricing": [{"price": {"perBook": {"inclusive": {"display": 99.0}}}}]}) is None
    # _agoda_fee_parts tells "no fee" (computable) from "cannot tell"
    assert hv._agoda_fee_parts(_agoda_room(254.30, 254.30)) == (None, True)
    assert hv._agoda_fee_parts({}) == (None, False)
    assert hv._agoda_fee_parts(_agoda_room(233.92, 80.86)) == (153.06, True)


def _agoda_prop(name, room):
    return {"content": {"informationSummary": {"displayName": name, "geoInfo": {"latitude": 38.71, "longitude": -9.14}},
                        "reviews": {"cumulative": {"score": 8.6, "reviewCount": 900}}},
            "pricing": {"offers": [{"roomOffers": [{"room": room}]}]}}


def test_agoda_rows_fees_basis():
    """Agoda GraphQL rows: fees_basis 'derived' only when the total is perBook.inclusive and the fee is
    computable; any fallback total is 'unknown' and carries no fee figure."""
    fallback = {"pricing": [{"price": {"perRoomPerNight": {"inclusive": {"display": 80.0}}}}]}
    payload = {"data": {"citySearch": {"properties": [
        _agoda_prop("Fee Hotel", _agoda_room(160.0, 133.0, 120.0)),
        _agoda_prop("No Fee Hotel", _agoda_room(150.0, 150.0, 130.0)),
        _agoda_prop("Nightly Only Hotel", fallback)]}}}

    def fake_cdp(method, params=None):
        return {"result": {"result": {"value": json.dumps(payload)}}}
    rows, err = hv._agoda_graphql_rows("Lisbon, Portugal", "2027-04-14", "2027-04-17", "EUR", 2, 1, 0,
                                       None, 2075, 3, cdp=fake_cdp)
    assert err is None, err
    by = {r["name"]: r for r in rows}
    assert by["Fee Hotel"]["_fees_basis"] == "derived" and by["Fee Hotel"]["_hotel_fees"] == 27.0
    assert by["No Fee Hotel"]["_fees_basis"] == "derived" and by["No Fee Hotel"]["_hotel_fees"] is None
    assert by["Nightly Only Hotel"]["_fees_basis"] == "unknown" and by["Nightly Only Hotel"]["_hotel_fees"] is None
    assert by["Nightly Only Hotel"]["price"] == 240
    n = {r["name"]: r for r in hv._normalise(rows, "agoda", "Lisbon, Portugal", 3, "EUR")}
    assert n["Fee Hotel"]["fees_basis"] == "derived" and n["Fee Hotel"]["hotel_fees"] == 27.0
    assert n["Nightly Only Hotel"]["fees_basis"] == "unknown"


def test_room_match():
    rm = lambda a, b: hv.room_match({"room_name": a}, {"room_name": b})  # noqa: E731
    assert rm("Premier Room- Bed Type Assigned At Check In",
              "Premier Room-Bed Type Assigned At Check-in") == "same room"
    assert rm("Premier Room with 2 Queen Beds", "Premier King Room") == "room may differ"
    assert rm("Double Room", "Double Room with Balcony") == "room may differ"
    assert rm("Deluxe King Room", "Deluxe Room with 1 King Bed") == "same room"
    assert rm("Run Of House Room", "Run of House Room") == "same room"
    assert rm("", "Deluxe King Room") == "room not named"
    assert rm("Deluxe King Room", "") == "room not named"
    assert hv.room_match({}, {"room_name": "Deluxe King Room"}) == "room not named"
    # "Fully accessible" must not read as a full bed
    assert rm("Fully Accessible King Room", "King Room Fully Accessible") == "same room"
    # plural bed names: "2 Queens" is two queen beds
    assert rm("Deluxe 2 Queens Non-Smoking", "Deluxe Room 2 Queen Beds") == "same room"
    # the separate bed line counts (Booking: name "Room Type Assigned on Arrival" + "1 king bed")
    assert hv.room_match({"room_name": "Standard Room", "bed_config": "2 queen beds"},
                         {"room_name": "Standard Room", "bed_config": "1 king bed"}) == "room may differ"
    # F4: bedroom counts and smoking are not stop words
    assert rm("One-Bedroom Apartment", "Two-Bedroom Apartment") == "room may differ"
    assert rm("1 Bedroom Apartment", "2 Bedroom Apartment") == "room may differ"
    assert rm("One-Bedroom Apartment", "1-Bedroom Apartment") == "same room"
    assert rm("Deluxe King Room Smoking", "Deluxe King Room Non-Smoking") == "room may differ"
    assert rm("Deluxe King Room Non-Smoking", "Deluxe King Room Nonsmoking") == "same room"
    assert rm("Deluxe King Room Non-Smoking", "Deluxe King Room") == "same room"   # one side silent
    # generic tier words are dropped: 'Standard Twin' and 'Twin Room' are the same room
    assert rm("Standard Twin", "Twin Room") == "same room"
    assert rm("Classic Double Room", "Double Room") == "same room"
    assert rm("Standard Double", "Standard Twin") == "room may differ"        # beds still decide
    assert rm("Private Double Room", "Double Room") == "same room"
    assert rm("En-Suite Double Room", "Double Room") == "same room"


def test_tripcom_rows_all_in():
    hotel = {
        "hotelInfo": {"summary": {"hotelId": 2027},
                      "nameInfo": {"name": "Circus Circus Hotel, Casino & Theme Park"},
                      "commentInfo": {"commentScore": "8.1", "commenterNumber": "1,234 reviews"},
                      "positionInfo": {"positionDescs": ["The Strip"]}},
        "roomInfo": [{
            "summary": {"physicsName": "Run Of House"},
            "priceInfo": {"price": 32, "priceExplanation": "Total price: $248\n1 room × 3 nights incl. taxes & fees"},
            "priceInfoLayer": _layer("$248.39", "$95.33", ([("Resort fee", "$153.06")], "$153.06")),
        }],
    }
    raw = hv._tripcom_rows([hotel], 3, "USD")
    assert len(raw) == 1, raw
    r = raw[0]
    assert r["price"] == 248.39, r["price"]          # all-in, not the 95.33 prepay part
    assert r["_due_at_hotel"] == 153.06 and r["_fee_items"] == ["Resort fee"]
    assert r["_room_name"] == "Run Of House" and r["_fees_basis"] == "itemised"
    rows = hv._normalise(raw, "tripcom", "Las Vegas, Nevada", 3, "USD")
    assert len(rows) == 1, rows
    n = rows[0]
    assert n["total"] == 248 and n["per_night"] == 83, (n["total"], n["per_night"])
    assert n["due_at_hotel"] == 153.06 and n["fee_items"] == ["Resort fee"] and n["room_name"] == "Run Of House"
    assert n["fees_basis"] == "itemised"
    # cents are rounded, not truncated (248.61 -> 249)
    raw[0]["price"] = 248.61
    assert hv._normalise(raw, "tripcom", "Las Vegas, Nevada", 3, "USD")[0]["total"] == 249
    # a room with only payInfo (no fees due at the hotel) keeps the prepaid total
    hotel["roomInfo"][0]["priceInfoLayer"] = _layer(prepay="$206.00")
    r = hv._tripcom_rows([hotel], 3, "USD")[0]
    assert r["price"] == 206 and r["_due_at_hotel"] is None and r["_fees_basis"] == "itemised", r
    # no layer at all: falls back to the "Total price" text, and the fee basis is unknown
    del hotel["roomInfo"][0]["priceInfoLayer"]
    r = hv._tripcom_rows([hotel], 3, "USD")[0]
    assert r["price"] == 248 and r["_fees_basis"] == "unknown", r
    hotel["roomInfo"][0]["priceInfo"]["priceExplanation"] = "Total price: US$1,607.50\n1 room × 3 nights"
    assert hv._tripcom_rows([hotel], 3, "USD")[0]["price"] == 1607.5


# ---- grouping, room_match wiring and the 💵 printout (Lisbon-like rows) ----

CITY = "Lisbon, Portugal"


def _rows():
    """Agoda cheapest (no room name, estimated fee), Trip.com itemised, Booking with a room name."""
    agoda = {"name": "Secret Patio Hotel", "price": "131.00", "score": "8.8 | 640 reviews",
             "href": "https://www.agoda.com/secret-patio", "_hotel_fees": 27.0, "_fees_basis": "derived",
             "_lat": 38.71, "_lon": -9.14}
    trip = {"name": "Secret Patio Hotel", "price": "160.00", "score": "8.9 | 300 reviews", "unit": "Double Room",
            "href": "https://www.trip.com/hotels/detail/?hotelId=1", "_room_name": "Double Room",
            "_due_at_hotel": 24.0, "_fee_items": ["City tax"], "_fees_basis": "itemised"}
    book = {"name": "Secret Patio Hotel", "price": "€ 175", "score": "8.7 | 512 reviews",
            "unit": "Double Room | 1 double bed", "taxes": "Includes taxes and fees",
            "href": "https://www.booking.com/hotel/pt/secret-patio.html"}
    book_taxed = {"name": "Casa Azul", "price": "€ 150", "score": "8.5 | 210 reviews",
                  "unit": "Twin Room | 2 twin beds", "taxes": "+ € 24 taxes and charges",
                  "href": "https://www.booking.com/hotel/pt/casa-azul.html"}
    out = []
    out += hv._normalise([agoda], "agoda", CITY, 3, "EUR")
    out += hv._normalise([trip], "tripcom", CITY, 3, "EUR")
    out += hv._normalise([book, book_taxed], "booking", CITY, 3, "EUR")
    return out


def test_group_offers_room_match_vs():
    rows = _rows()
    by_m = {(r["merchant"], r["name"]): r for r in rows}
    assert by_m[("booking", "Secret Patio Hotel")]["fees_basis"] == "unknown"
    assert not by_m[("booking", "Secret Patio Hotel")].get("taxes_excluded")
    assert by_m[("booking", "Casa Azul")]["taxes_excluded"] and by_m[("booking", "Casa Azul")]["taxes_extra"] == 24.0
    hotels = hv._group_offers(rows)
    assert [h["name"] for h in hotels] == ["Secret Patio Hotel", "Casa Azul"], [h["name"] for h in hotels]
    sp = hotels[0]
    assert sp["merchant"] == "agoda" and sp["total"] == 131 and sp["cross_verified"]
    assert sp["match_basis"] == "name only"  # only Agoda carried coordinates
    assert sp["beats_next_by"] == 29 and sp["price_spread"] == 44
    offs = {o["merchant"]: o for o in sp["offers"]}
    assert [o["merchant"] for o in sp["offers"]] == ["agoda", "tripcom", "booking"]
    # headline offer: nothing to compare with
    assert offs["agoda"]["room_match"] is None and offs["agoda"]["room_match_vs"] is None
    assert offs["agoda"]["fees_basis"] == "derived" and offs["agoda"]["hotel_fees"] == 27.0
    # Agoda names no room, so Trip.com (the first that does) is the reference: it is compared with
    # the headline (room not named), and Booking is compared with Trip.com, NOT with Agoda
    assert offs["tripcom"]["room_match"] == "room not named" and offs["tripcom"]["room_match_vs"] == "agoda"
    assert offs["booking"]["room_match"] == "same room" and offs["booking"]["room_match_vs"] == "tripcom"
    assert offs["tripcom"]["fees_basis"] == "itemised" and offs["tripcom"]["due_at_hotel"] == 24.0
    assert offs["booking"]["fees_basis"] == "unknown"
    assert hotels[1]["offers"][0]["taxes_excluded"] is True
    # when the headline names its room, everything is compared with the headline
    trip_cheap = [dict(r, total=120) if r["merchant"] == "tripcom" else r for r in rows]
    sp2 = hv._group_offers(trip_cheap)[0]
    assert sp2["merchant"] == "tripcom"
    assert {o["merchant"]: o["room_match_vs"] for o in sp2["offers"]} == {
        "tripcom": None, "agoda": "tripcom", "booking": "tripcom"}


def test_fee_and_room_rendering():
    hotels = hv._group_offers(_rows())
    sp = hotels[0]
    offs = {o["merchant"]: o for o in sp["offers"]}
    # Agoda's fee is an estimate, labelled as such
    assert hv._fee_note(sp, "EUR") == "💵 incl. ≈EUR 27 fees (est.)", hv._fee_note(sp, "EUR")
    assert hv._fee_note(offs["agoda"], "EUR", short=True) == "💵incl. ≈27 fees (est.)"
    # Trip.com's is itemised
    assert hv._fee_note(offs["tripcom"], "EUR") == "💵 EUR 24 of it due at the hotel (City tax)"
    # Booking: no per-row noise; the legend explains it. Taxes added on top are said
    assert hv._fee_note(offs["booking"], "EUR") == ""
    assert hv._fee_note(hotels[1], "EUR") == "+EUR 24 taxes not in price"
    # an Agoda/Trip.com fallback total says it has no breakdown
    assert hv._fee_note({"merchant": "agoda", "fees_basis": "unknown"}, "EUR") == "fees?"
    line = hv._offer_line(offs["booking"], "EUR", sp["merchant"])
    assert "same room as tripcom: Double Room" in line, line
    line = hv._offer_line(offs["tripcom"], "EUR", sp["merchant"])
    assert "💵24 at hotel" in line and "| room not named: Double Room" in line, line
    # an offer cached by an older version has no room_match key: no KeyError
    assert hv._room_label({"merchant": "booking"}, "agoda") == "room not checked"
    assert "room not checked" in hv._offer_line({"merchant": "booking", "total": 1, "per_night": 1,
                                                  "room_type": "?"}, "EUR", "agoda")


def _fake_result():
    hotels = hv._group_offers(_rows())
    return {"city": CITY, "checkin": "2027-04-14", "checkout": "2027-04-17", "nights": 3, "currency": "EUR",
            "count": len(hotels), "hotels": hotels, "merchants": ["booking", "agoda", "tripcom"],
            "per_merchant": {"agoda": {"count": 1, "cheapest": 131}, "tripcom": {"count": 1, "cheapest": 160},
                             "booking": {"count": 2, "cheapest": 150}}}


def test_main_printout():
    """main() end to end with verify() stubbed: the 💵 flags, ↳ lines and legend as printed."""
    buf = io.StringIO()
    with _patched(hv, verify=lambda *a, **k: _fake_result()), contextlib.redirect_stdout(buf):
        assert hv.main([CITY, "2027-04-14", "2027-04-17", "--adults", "2"]) == 0
    out = buf.getvalue()
    assert "💵 incl. ≈EUR 27 fees (est.)" in out, out
    assert "↳ tripcom    EUR 160" in out and "💵24 at hotel | room not named: Double Room" in out, out
    assert "↳ booking    EUR 175" in out and "| same room as tripcom: Double Room" in out, out
    assert "+EUR 24 taxes not in price" in out, out
    assert "ALL-IN" not in out
    assert ("totals as each site states them; Trip.com itemises fees, Agoda fees are estimated, "
            "Booking.com does not itemise; city tax may be counted differently") in out, out
    # --json exposes fees_basis per row and per offer
    buf = io.StringIO()
    with _patched(hv, verify=lambda *a, **k: _fake_result()), contextlib.redirect_stdout(buf):
        hv.main([CITY, "2027-04-14", "2027-04-17", "--adults", "2", "--json"])
    j = json.loads(buf.getvalue())
    assert j["hotels"][0]["fees_basis"] == "derived"
    assert [o["fees_basis"] for o in j["hotels"][0]["offers"]] == ["derived", "itemised", "unknown"]


def test_verify_offline():
    """verify() with the scrapers stubbed: schema in the cache key, grouping, and a failing check-in
    step leaves the hotel 'unchecked' (F7) instead of looking clean."""
    rows = _rows()
    keys = []

    def fake_scrape(m, *a, **k):
        return [r for r in rows if r["merchant"] == m], None, f"https://{m}.example/"

    def boom(url, cdp):
        raise RuntimeError("page failed")

    class _Resp:
        def read(self):
            return b'{"Browser": "Chrome"}'
    class _Sock:
        def close(self):
            pass
    with _patched(hv, _scrape_merchant=fake_scrape, _checkin_info=boom, _port=lambda p: 1,
                  _attach=lambda *a, **k: ({"id": "t"}, _Sock(), lambda *a: {}),
                  _close_tab=lambda *a: None), \
         _patched(hv.urllib.request, urlopen=lambda *a, **k: _Resp()), \
         _patched(hv, cache_get=lambda key, ttl=0: keys.append(key), cache_set=lambda *a: None):
        res = hv.verify(CITY, "2027-04-14", "2027-04-17", "EUR", adults=2, merchants=("all",),
                        arrive="20:00", cache_ttl=60)
    assert keys and keys[0][1] == hv._RESULT_SCHEMA, keys
    sp = res["hotels"][0]
    assert sp["name"] == "Secret Patio Hotel" and sp["merchant"] == "agoda"
    assert {o["merchant"]: o["room_match_vs"] for o in sp["offers"]} == {
        "agoda": None, "tripcom": "agoda", "booking": "tripcom"}
    # the check-in read raised for the Booking-listed hotels: they say so, they do not look clean
    for h in res["hotels"]:
        assert h["lockout"] == "unchecked" and h["checkin_note"] == "check failed", h


def test_agoda_error_keeps_cause():
    def no_tab(*a, **k):
        raise RuntimeError("no browser tab")
    hv._AGODA_CITY_CACHE.pop(CITY.lower(), None)
    with _patched(hv, _attach=no_tab):
        rows, err, url = hv._scrape_merchant("agoda", CITY, "2027-04-14", "2027-04-17", "EUR", 2, 1, 0,
                                             "", 3, 1, False)
    assert rows == [] and "RuntimeError: no browser tab" in err and "city-id" in err, err


def test_per_hotel_logs():
    seen = []

    def fn(h, get_cdp):
        seen.append(h["name"])
        if h["name"] == "B":
            raise ValueError("bad")
    msgs = []
    with _patched(hv, _dbg=msgs.append):
        hv._per_hotel([{"name": "A"}, {"name": "B"}, {"name": "C"}], fn, port=1, workers=1)
    assert seen == ["A", "B", "C"] and len(msgs) == 1 and "'B'" in msgs[0] and "ValueError" in msgs[0], msgs


def test_same_name_far_apart_stays_separate():
    def row(merchant, lat, lon, price):
        return {"name": "Ibis Lisboa", "price": price, "score": "8.0 | 100 reviews",
                "unit": "Double Room", "href": "u", "_lat": lat, "_lon": lon}
    # ~0.5 km apart with identical names: two different hotels
    a = hv._normalise([row("agoda", 38.7100, -9.1400, "100")], "agoda", CITY, 1, "EUR")
    b = hv._normalise([row("tripcom", 38.7145, -9.1400, "110")], "tripcom", CITY, 1, "EUR")
    assert len(hv._group_offers(a + b)) == 2, hv._group_offers(a + b)
    # ~150 m apart: the same property, merged
    c = hv._normalise([row("tripcom", 38.7113, -9.1400, "110")], "tripcom", CITY, 1, "EUR")
    merged = hv._group_offers(a + c)
    assert len(merged) == 1 and merged[0]["match_basis"] == "name+coords"


def test_attach_polls_without_blind_sleep():
    tab = {"id": "T", "webSocketDebuggerUrl": "ws://127.0.0.1/devtools/page/T"}
    calls = {"json": 0}

    class R:
        def read(self):
            return json.dumps([tab]).encode()

    def urlopen(url, timeout=0):
        calls["json"] += 1
        return R()

    class Sock:
        def close(self):
            pass

    sent = []
    with _patched(hv, _open_or_reuse_tab=lambda port, fresh=False: (tab, False)):
        with _patched(hv.urllib.request, urlopen=urlopen):
            with _patched(hv, _ws=lambda t, p: Sock(), _mk=lambda s: lambda m, p=None: sent.append(m)):
                t, s, cdp = hv._attach(port=1)
    assert t == tab and calls["json"] == 1 and not sent


def main():
    tests = [test_money, test_trip_fees, test_agoda_fees, test_agoda_rows_fees_basis, test_room_match,
             test_tripcom_rows_all_in, test_group_offers_room_match_vs, test_fee_and_room_rendering,
             test_main_printout, test_verify_offline, test_agoda_error_keeps_cause, test_per_hotel_logs,
             test_same_name_far_apart_stays_separate, test_attach_polls_without_blind_sleep]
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
