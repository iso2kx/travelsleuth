#!/usr/bin/env python
"""Offline fixture regression tests for the site parsers.

Each fixture below is a realistic snippet of a live answer (Google Hotels cards,
Booking/Agoda/Trip.com row shapes, Trivago deals, Wego trip ids, MCP SSE framing,
Trip.com flight SSE, guest photos). They run with no network, so selector or
payload drift is caught here before it reaches a live search.

Run:  python3 test_parser_fixtures.py
"""
import os
import sys
import traceback

os.environ.setdefault("FTP_NO_SETUP", "1")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import _mcp  # noqa: E402
import hotel_fares as G  # noqa: E402
import hotel_reviews as R  # noqa: E402
import hotel_verify as V  # noqa: E402
import hotels as H  # noqa: E402
import tripcom_flights as TF  # noqa: E402
import wego as W  # noqa: E402


def test_google_hotels_cards_fixture():
    card = ("<div class='uaTTDe'><h2 class='BgYkof'>{name}</h2>"
            "<a href='/travel/hotels/entity/1'></a>"
            "<div><span class='KFi5wf lA0BZ'>{rating}</span></div>"
            "<b>{price}</b><u>{extra}</u></div>")
    html = (card.format(name="Casa Azul", rating="8.6", price="€53 €159", extra="total 3 nights with taxes")
            + card.format(name="Pod Lisbon", rating="7.9", price="€1", extra="38% less than usual")
            + card.format(name="Hotel Copyright", rating="9.0", price="€90", extra="total 3 nights"))
    rows = G.parse_cards(html, 3, "EUR")
    assert [(r["name"], r["price"], r["rating"]) for r in rows] == [("Casa Azul", 159, 8.6)], rows
    assert rows[0]["url"] == "https://www.google.com/travel/hotels/entity/1"
    assert G.stay_total("€42 38% less than usual", 3, "EUR") == 126
    assert G.stay_total("€1.033,50 €3.100,50 total 3 nights", 3, "EUR") == 3100.5


def test_google_hotels_plain_page_fixture():
    """Google sends one of two pages for the same address. The plain one has another heading class and only
    nightly prices (seen on 28 Dec 2026); it used to read as "no priced hotel"."""
    plain = ("<div class='uaTTDe'><a href='/travel/hotels/entity/2'></a><h2 class='Cx32Ud zHGix'>Treasure Island</h2>"
             "<span class='KFi5wf lA0BZ'>4.2</span> (64.4K) · 4-star hotel <span>$124</span> 18% less than usual</div>")
    full = ("<div class='uaTTDe'><h2 class='BgYkof'>Treasure Island</h2><b>$124</b> "
            "<b>$371 total 3 nights with taxes + fees</b></div>")
    a, b = G.parse_cards(plain, 3, "USD"), G.parse_cards(full, 3, "USD")
    assert [(r["name"], r["price"], r["rating"], r["estimated"]) for r in a] == [("Treasure Island", 372, 4.2, True)], a
    assert a[0]["url"] == "https://www.google.com/travel/hotels/entity/2"
    assert [(r["price"], r["estimated"]) for r in b] == [(371, False)], b
    assert "nightly price x 3" in G._fmt_hotel(a[0], 3, "USD", False, False)[0]
    assert "nightly price" not in G._fmt_hotel(b[0], 3, "USD", False, False)[0]


def test_google_hotels_page_data_fixture():
    """The plain page's own data holds the stay total and the position of each hotel (saved pages, 28 Dec 2026)."""
    import json

    def item(name, total, nights=3, cur="USD"):
        price = [None, ["$124", None, 123.755, None, 124], None, None, [], None, None, [],
                 [[2027, 4, 14], [2027, 4, 17], nights, 1], [total]]
        return [None, {"179305178": [None, name, [[36.12, -115.17], []], None, None, None,
                                     [None, [[175, 0], None, None, cur], price]]}]

    def page(*items):
        names = dict.fromkeys(i[1]["179305178"][1] for i in items)
        cards = "".join(f"<div class='uaTTDe'><h2 class='Cx32Ud'>{n}</h2><b>$124</b></div>" for n in names)
        data = json.dumps([None] * 8 + [[[None, {"185611426": []}], *items]])
        return cards + "<script>AF_initDataCallback({key: 'ds:0', hash: '1', data:" + data + ", sideChannel: {}});</script>"

    def read(*items):
        return [(r["price"], r["estimated"], r["lat"], r["lon"]) for r in G.parse_cards(page(*items), 3, "USD")]
    assert read(item("Treasure Island", "$371")) == [(371, False, 36.12, -115.17)]
    for wrong in (item("A", "$248", nights=2), item("A", "$371", cur="EUR"), item("A", "$9,999"), item("A", None)):
        assert read(wrong) == [(372, True, 36.12, -115.17)], wrong  # not this stay: nightly price x 3
    assert read(item("A", "$371"), item("A", "$390")) == [(372, True, None, None)]  # two hotels with one name
    broken = page(item("A", "$371")).replace("data:[", "data:[[")
    assert [(r["price"], r["estimated"]) for r in G.parse_cards(broken, 3, "USD")] == [(372, True)]


def test_booking_agoda_tripcom_rows_fixture():
    raw = {
        "name": "Secret Patio Lisbon", "price": "€ 231.50", "score": "Scored 8.7 | 8.7 | Very Good | 1.2K reviews",
        "dist": "1,2 km from centre", "unit": "Deluxe Double Room | 1 double bed",
        "addr": "Baixa, Lisbon, Portugal", "config": "", "taxes": "+ € 24 taxes and charges",
        "star": "4", "beach": "", "left": "Only 2 left at this price",
        "cancel": True, "prepay": True, "newbadge": False,
        "href": "https://www.booking.com/hotel/pt/secret-patio.html",
    }
    row = V._normalise([raw], "booking", "Lisbon", 3, "EUR")[0]
    assert row["total"] == 232 and row["per_night"] == 77
    assert row["score"] == 8.7 and row["review_count"] == 1200 and row["trusted"] is True
    assert row["km_from_centre"] == 1.2 and row["star_class"] == 4
    assert row["taxes_excluded"] is True and row["taxes_extra"] == 24
    assert row["room_type"] == "private" and row["room_name"] == "Deluxe Double Room"
    assert row["neighborhood"] == "Baixa"
    # Agoda GraphQL-shaped row (numbers, coords, derived fee)
    agoda = {"name": "Secret Patio Lisbon", "price": 131.0, "score": "8.8 | 640 reviews",
             "href": "https://www.agoda.com/x", "_lat": 38.71, "_lon": -9.14,
             "_hotel_fees": 27.0, "_fees_basis": "derived"}
    a = V._normalise([agoda], "agoda", "Lisbon", 3, "EUR")[0]
    assert a["total"] == 131 and a["fees_basis"] == "derived" and a["hotel_fees"] == 27.0
    # Trip.com all-in row (fees due at the hotel)
    trip = {"hotelInfo": {"summary": {"hotelId": 2027}, "nameInfo": {"name": "Secret Patio Lisbon"},
                          "commentInfo": {"commentScore": 8.9, "commenterNumber": 300},
                          "positionInfo": {"positionDescs": ["1.5 km from City Center", "Baixa"],
                                           "mapCoordinate": [{"gcoordType": "WGS84", "latitude": 38.71,
                                                              "longitude": -9.14}]},
                          "hotelStar": {"star": 4, "starType": 0}},
            "roomInfo": [{"summary": {"physicsName": "Double Room"},
                          "priceInfo": {"price": 100, "priceExplanation": "Total price: US$160"},
                          "priceInfoLayer": {"total": {"content": "€160.00"},
                                             "payAtHotel": {"total": {"content": "€24.00"},
                                                            "items": [{"title": "City tax"}]},
                                             "payInfo": {"total": {"content": "€136.00"}}}}]}
    t = V._normalise(V._tripcom_rows([trip], 3, "EUR"), "tripcom", "Lisbon", 3, "EUR")[0]
    assert t["total"] == 160 and t["due_at_hotel"] == 24.0 and t["fee_items"] == ["City tax"]
    assert t["fees_basis"] == "itemised" and t["star_class"] == 4
    assert t["lat"] == 38.71 and t["lon"] == -9.14
    # same-name grouping merges the three sites; coordinate split keeps branches apart
    grouped = V._group_offers(V._normalise([raw], "booking", "Lisbon", 3, "EUR")
                              + [dict(a, lat=38.71, lon=-9.14)] + [dict(t, lat=38.704, lon=-9.14)])
    assert len(grouped) == 2, grouped  # ~0.67 km apart -> two properties


def test_trivago_and_room_kind_fixture():
    deals = [{"accommodation_name": "Smy Lisboa", "hotel_rating": "4", "review_rating": "8.3",
              "review_count": "4,321", "distance": "2.7 km to centre", "main_image": "i.jpg",
              "deals": [{"advertiser": "A", "price_per_stay": "300€", "currency": "EUR", "deal_url": "u1"},
                        {"advertiser": "B", "price_per_stay": "280€", "currency": "EUR", "deal_url": "u2"}]}]
    best = H.trivago_best_deals(deals, "EUR")
    assert len(best) == 1 and best[0][2] == 280 and best[0][1]["advertiser"] == "B"
    try:
        H.trivago_best_deals([{"accommodation_name": "X", "deals": [
            {"price_per_stay": "100€", "currency": "EUR"}]}], "USD")
        raise AssertionError("mixed currency must raise")
    except Exception as e:
        assert type(e).__name__ == "McpError", e
    assert H.room_kind("Double Room with Shared Bathroom") == "private"
    assert H.room_kind("Bed in 6-Bed Mixed Dormitory Room") == "shared"


def test_wego_ids_and_sellers_fixture():
    keys = W._keys("id:A~17~0215~0935-B~4U~1200-C~3K~0610=ID~D~1")
    assert keys[0] == ("A", "B", "C") and len(keys) == 2, keys
    assert _mcp.flight_key("TR 0608") == "TR608" and _mcp.flight_key("tr608") == "TR608"
    assert V._score("Scored 8.4 | 8.4 | Very Good | 172 reviews") == 8.4
    assert V._score("8.4 | 1.2K reviews") == 8.4 and V._review_count("1.2K reviews") == 1200
    assert V._km("1,200 km") == 1200 and V._km("1,200 m") == 1.2


def test_mcp_sse_and_tripcom_sse_fixture():
    body = ("event: message\ndata: {\"jsonrpc\":\"2.0\",\"method\":\"notifications/progress\"}\n\n"
            "event: message\ndata: {\"jsonrpc\":\"2.0\",\"id\":7,\"result\":{\"structuredContent\":{\"ok\":1}}}\n")
    assert _mcp.parse_rpc(body, "x")["result"]["structuredContent"] == {"ok": 1}
    seg = lambda no, a, b, t0, t1: {"departDateTime": t0, "arriveDateTime": t1,  # noqa: E731
                                    "departPoint": {"airportCode": a}, "arrivePoint": {"airportCode": b},
                                    "flightInfo": {"flightNo": no, "airlineCode": no[:2]}}
    d = {"airlineList": [{"code": "TP", "name": "TAP Air Portugal"}],
         "itineraryList": [{"journeyList": [{"duration": 130, "transSectionList": [
             seg("TP1350", "LIS", "LHR", "2027-04-17 07:05:00", "2027-04-17 09:50:00")]}],
             "policies": [{"price": {"totalPrice": 257}, "seatCount": 3,
                           "tagList": [{"key": "FREE_CHECKED_BAGGAGE",
                                        "extendInfo": [{"extendKey": "bagFormat",
                                                        "extendValue": "Checked baggage: 20 kg"}]}]}]}]}
    rows = TF.parse(d)
    assert rows[0]["price"] == 257 and rows[0]["checked_bag"] == "20 kg" and rows[0]["stops"] == 0


def test_guest_photos_and_dealbreakers_fixture():
    data = {"groupList": [{"commentList": [
        {"createDate": "2026-12-15", "rating": 5, "content": "Very old and not clean room, noisy.",
         "imageList": ["/pic1.jpg", "/pic2.jpg"]},
        {"createDate": "2026-12-14", "rating": 9, "content": "Lovely staff"},
    ]}]}
    photos = R.parse_guest_photos(data)
    assert len(photos) == 1 and photos[0]["url"].endswith("pic1_R_600_400_R5_D.jpg")
    assert photos[0]["more_urls"][0].endswith("pic2_R_600_400_R5_D.jpg")
    revs = [{"cons": "Very old and not clean room, noisy.", "date": "2026-12-15", "rating": 5},
            {"cons": "", "date": "2026-12-14", "rating": 9}]
    probs = {p["problem"]: p for p in R.dealbreakers(revs)["problems"]}
    assert probs["dirt or smell"]["count"] == 1 and probs["noise"]["count"] == 1
    assert probs["dirt or smell"]["quote"].startswith("Very old")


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
