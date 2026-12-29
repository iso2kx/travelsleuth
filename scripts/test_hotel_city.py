#!/usr/bin/env python
"""Offline tests: a hotel search must stay in the city that the user named.

The suggestion lists are trimmed copies of live answers (Agoda and Trip.com, 29 Dec 2026). On that day
"Las Vegas, Nevada, United States" returned 97 Agoda hotels in Budapest, because Agoda also suggests a
landmark there, "Las Vegas Casino", and its city has more hotels than Las Vegas.

Run:  python3 test_hotel_city.py
"""
import contextlib
import json
import os
import sys
import traceback
import urllib.parse

os.environ.setdefault("FTP_NO_SETUP", "1")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import browser_session  # noqa: E402
import geo  # noqa: E402
import hotel_verify as V  # noqa: E402

# (CityId, NoOfHotels, SearchType, ResultText); SearchType 1 = a city, 21 = an area, 0 = anything else
VEGAS = [(17072, 1113, 1, "Las Vegas (NV), United States"), (724103, 71, 1, "Las Vegas, Argentina"),
         (17811, 278, 1, "Las Vegas (NM), United States"), (17072, 178, 21, "North Las Vegas, United States")]
AGODA = {
    "Las Vegas, Nevada, United States": [(0, 0, 0, "Las Vegas, Nevada, United States"), *VEGAS,
                                         (10647, 2351, 0, "Las Vegas Casino")],
    "Las Vegas": [(0, 0, 0, "Las Vegas"), *VEGAS],
    "Las Vegas, NM": VEGAS,
    "Paris, Texas, United States": [(20936, 379, 1, "Paris (TX), United States"), (10647, 1773, 0, "Paris Texas"),
                                    (18007, 75, 0, "Peristeras Beach")],
    "Paris": [(15470, 14318, 1, "Paris, France"), (20936, 379, 1, "Paris (TX), United States"),
              (20935, 108, 1, "Paris (TN), United States")],
    "Firenze, Italy": [(16573, 5853, 1, "Florence, Italy"), (16573, 1, 0, "iQ Hotel Firenze, Florence, Italy")],
    "Wuhan, Hubei": [(5818, 5024, 1, "Wuhan, China"), (470704, 51, 1, "Wuhan Shi, China")],
    "München, Deutschland": [(0, 0, 0, "München, Deutschland"), (0, 0, 5, None)],
    "Las Vegas, New Mexico": VEGAS[:2],     # made up: the one in New Mexico is not in the list
    "Vancouver, CA": [(181, 900, 1, "Vancouver (BC), Canada"), (182, 90, 1, "Vancouver (WA), United States")],
    # made up: no suggestion shows the region that the text names
    "Cambridge, Atlantis": [(11437, 731, 1, "Cambridge, United Kingdom")],
    "Cordoba, Andalusia": [(701, 900, 1, "Cordoba, Argentina"), (702, 800, 1, "Cordoba, Spain")],
}
# Agoda city id -> (city, country, lat, lon) of its hotels
PLACES = {17072: ("Las Vegas (NV)", "United States", 36.13, -115.16), 10647: ("Budapest", "Hungary", 47.50, 19.05),
          17811: ("Las Vegas (NM)", "United States", 35.60, -105.22), 724103: ("Las Vegas", "Argentina", -32.9, -68.8),
          20936: ("Paris (TX)", "United States", 33.66, -95.55), 15470: ("Paris", "France", 48.86, 2.35),
          16573: ("Florence", "Italy", 43.77, 11.25), 5818: ("Wuhan", "China", 30.59, 114.30),
          11437: ("Cambridge", "United Kingdom", 52.20, 0.12), 701: ("Cordoba", "Argentina", -31.42, -64.18),
          702: ("Cordoba", "Spain", 37.88, -4.78), 181: ("Vancouver (BC)", "Canada", 49.28, -123.12)}
OSM = {"Vancouver, CA": (49.26, -123.11), "Las Vegas, New Mexico": (35.59, -105.22),
       "Las Vegas, Nevada, United States": (36.17, -115.15), "Paris, Texas, United States": (33.66, -95.56),
       "Firenze, Italy": (43.77, 11.26), "Wuhan, Hubei": (30.60, 114.30), "Cordoba, Andalusia": (37.88, -4.78),
       "Paris, Texas": (33.66, -95.56), "Praha, Czechia": (50.09, 14.42)}
# Trip.com search word -> cities in its answer
TRIP_PARIS = {"id": 192, "t": "CT", "n": "Paris", "lat": 48.86, "lon": 2.35, "sub": "Ile-de-France, France"}
TRIP_VEGAS = {"id": 26282, "t": "CT", "n": "Las Vegas", "lat": 36.17, "lon": -115.14,
              "sub": "Clark County, Nevada, United States"}
TRIP = {"paris": [TRIP_PARIS], "las vegas": [TRIP_VEGAS],
        "paris texas": [{"id": 26776, "t": "CT", "n": "Paris", "lat": 33.66, "lon": -95.56,
                         "sub": "Lamar County, Texas, United States"}],
        "las vegas new mexico": [{"id": 43964, "t": "CT", "n": "Las Vegas", "lat": 35.60, "lon": -105.22,
                                  "sub": "San Miguel County, New Mexico, United States"}],
        "cambridge": [{"id": 1194, "t": "CT", "n": "Cambridge", "lat": 52.20, "lon": 0.13,
                       "sub": "Cambridgeshire, United Kingdom"}],
        "praha": [{"id": 1288, "t": "CT", "n": "Prague", "lat": 50.08, "lon": 14.44, "sub": "Czech Republic"}]}


class Session:
    """A browser tab that answers the two suggestion calls."""

    def __init__(self, port=None, *, fresh=True):
        self.id = "t"

    def navigate(self, url, wait=0.0):
        pass

    on_new_document = navigate

    def close(self, *, keep_tab=False):
        pass

    def cdp(self, method, params=None):
        js, out = (params or {}).get("expression", ""), []
        if "GetUnifiedSuggestResult" in js:
            q = urllib.parse.unquote(js.split("searchText=")[1].split("&origin=")[0])
            out = [dict(zip("chtr", c)) for c in AGODA[q]]
        elif "getHotelKeywords" in js:
            q = js.split('keyword\\": \\"')[1].split('\\"')[0]
            out = TRIP.get(q.lower().replace(",", ""), [])
        elif "__NEXT_DATA__" in js:
            raise ConnectionError("stop: the city was accepted")    # the url tells which one
        return {"result": {"result": {"value": json.dumps(out)}}}


@contextlib.contextmanager
def _site(osm=OSM, moved=None, once=False):
    """Stub the browser, Agoda's hotel list and OpenStreetMap. `moved`: Agoda answers with this city.
    `once`: Agoda's second answer is empty."""
    asked = []

    def rows(city, ci, co, cur, ad, rm, ch, port, city_id, nights, cdp=None, fresh=False, children_ages=()):
        asked.append(city_id)
        if once and len(asked) > 1:
            return [], "empty GraphQL response"
        name, country, lat, lon = PLACES[moved or city_id]
        return [{"name": f"{name} {i}", "price": 100.0 + i, "score": "8.0 | 90 reviews", "href": "u",
                 "_city": f"{name}, {country}", "_lat": lat + i / 100, "_lon": lon} for i in range(4)], None

    def nominatim(q, *, limit=5):
        if osm is None:
            raise geo.GeoUnavailable("the OpenStreetMap place search did not complete")
        return [{"name": q, "lat": osm[q][0], "lon": osm[q][1], "box": None}] if q in osm else []
    new = [(browser_session, "BrowserSession", Session), (V, "_agoda_graphql_rows", rows),
           (V, "_wait_origin_ready", lambda *a: True), (geo, "nominatim", nominatim)]
    old = [(o, k, getattr(o, k)) for o, k, _ in new]
    V._AGODA_CITY_CACHE.clear(), V._TRIPCOM_CITY_CACHE.clear()
    try:
        for o, k, v in new:
            setattr(o, k, v)
        yield asked
    finally:
        for o, k, v in old:
            setattr(o, k, v)
        V._AGODA_CITY_CACHE.clear(), V._TRIPCOM_CITY_CACHE.clear()


def _run(site, city):
    return V._scrape_merchant(site, city, "2027-04-14", "2027-04-17", "USD", 2, 1, 0, "", 3, 1, False)


def _agoda(city, **kw):
    """(city ids searched, number of hotels, error)"""
    with _site(**kw) as asked:
        rows, err, _url = _run("agoda", city)
    return asked, len(rows), err


def test_agoda_landmark_is_not_a_city():
    assert _agoda("Las Vegas, Nevada, United States") == ([17072], 4, None)
    assert _agoda("Paris, Texas, United States") == ([20936], 4, None)


def test_agoda_state_and_plain_name():
    assert _agoda("Las Vegas, NM") == ([17811], 4, None)            # not the larger one in Nevada
    assert _agoda("Las Vegas", osm={}) == ([17072], 4, None)        # no state given: the largest
    assert _agoda("Paris", osm={}) == ([15470], 4, None)


def test_agoda_other_spellings_pass():
    assert _agoda("Firenze, Italy") == ([16573], 4, None)           # Agoda says Florence
    assert _agoda("Wuhan, Hubei") == ([5818], 4, None)              # Agoda shows no province
    assert _agoda("Vancouver, CA") == ([181], 4, None)              # CA = Canada here, not California
    assert _agoda("Firenze, Italy", osm=None) == ([16573], 4, None)  # the country matches: enough


def test_agoda_no_guess():
    asked, n, err = _agoda("Cambridge, Atlantis")
    assert n == 0 and "Cambridge, Atlantis" in err and "Cambridge, United Kingdom" in err, err
    asked, n, err = _agoda("Las Vegas, New Mexico")
    assert n == 0 and "New Mexico" in err, err
    asked, n, err = _agoda("München, Deutschland")
    assert asked == [] and n == 0 and "could not resolve" in err, err


def test_agoda_wrong_place_is_retried_then_an_error():
    assert _agoda("Cordoba, Andalusia") == ([701, 702], 4, None)    # a guess: the second try is the next city
    asked, n, err = _agoda("Las Vegas, Nevada, United States", moved=10647)
    assert asked == [17072, 17072] and n == 0 and "Budapest, Hungary" in err, (asked, n, err)
    asked, n, err = _agoda("Las Vegas, Nevada, United States", moved=10647, once=True)
    assert n == 0 and "Budapest, Hungary" in err, (asked, n, err)


def test_suburbs_and_neighbours_pass():
    def rows(*places):
        return [{"city": c, "lat": la, "lon": lo} for c, la, lo in places]
    with _site():
        near = rows(("Henderson (NV), United States", 36.04, -114.98), ("Boulder City (NV), United States", 35.98, -114.83),
                    ("Las Vegas (NV), United States", 36.13, -115.16))
        assert V._wrong_place("Las Vegas, Nevada, United States", near, True) is None
        far = rows(("Budapest, Hungary", 47.5, 19.0), ("Budapest, Hungary", 47.5, 19.1),
                   ("Las Vegas (NV), United States", 36.13, -115.16))
        assert "Budapest" in V._wrong_place("Las Vegas, Nevada, United States", far, True)
        # no position and no city on the rows (Agoda's page fallback): only a sure choice passes
        assert V._wrong_place("Las Vegas", [{"name": "x"}], True) is None
        assert V._wrong_place("Las Vegas", [{"name": "x"}], False)


def test_tripcom_state_or_country_must_match():
    for city, want in (("Paris, Texas", "city=26776&"), ("Paris, TX", "city=26776&"), ("Paris", "city=192&"),
                       ("Las Vegas, New Mexico, United States", "city=43964&"), ("Praha, Czechia", "city=1288&"),
                       ("Las Vegas, Nevada, United States", "city=26282&")):
        with _site():
            _rows, err, url = _run("tripcom", city)
        assert want in url, (city, url, err)
    with _site():
        rows, err, url = _run("tripcom", "Cambridge, Atlantis")
    assert rows == [] and url == "" and "Cambridge, Atlantis" in err, (url, err)


def main():
    failed = 0
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        try:
            t()
            print(f"ok   {t.__name__}")
        except Exception:
            failed += 1
            print(f"FAIL {t.__name__}")
            traceback.print_exc()
    print(f"{failed} of {len(tests)} TEST(S) FAILED" if failed else "ALL TESTS PASSED")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
