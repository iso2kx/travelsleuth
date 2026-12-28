"""Trip.com one-way flight fares WITH the checked-bag allowance per row (kg). No browser.

Why: Google Flights only honours a checked-bag filter where it has bag-fee data (US etc.).
On many routes, mostly in Asia, `flight_prices.py --bags 1` is silently ignored.
Trip.com's own list API takes a FreeCheckedBaggage filter and returns "Checked baggage: 20 kg"
per fare. Plain POST via curl_cffi (Chrome TLS) - no token/cookie/signature needed (2026-11-12).
Prices are for 1 adult in economy (the request and the book link do not take a party size).

  python3 scripts/tripcom_flights.py LIS LHR 2027-04-17 --currency EUR [--top 25] [--nonstop] [--no-bag-filter] [--json]
  python3 scripts/tripcom_flights.py selftest
"""
import argparse, json, os, sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import airports, check_dates, run_cli  # noqa: E402
import transport  # noqa: E402
from provider_api import ProviderError  # noqa: E402
API = "https://www.trip.com/restapi/soa2/27015/FlightListSearchSSE"


# English locales Trip.com accepts (tested 2026-12-16 on its flights API). Others (en-PT, en-DE,
# en-FR, en-JP, en-KR, en-VN) return HTTP 400, so they fall back to en-US; prices stay in the
# currency you ask for either way.
TRIP_EN = {"US", "GB", "SG", "AU", "CA", "IE", "IN", "MY", "PH", "HK", "NZ", "AE", "TH", "ID"}


def trip_locale(country=None):
    try:
        import settings as S
        cc = (country or S.get("country") or "US").upper()
    except Exception:
        cc = (country or "US").upper()
    return f"en-{cc}" if cc in TRIP_EN else "en-US"


def _loc():
    return trip_locale()


def link(dep, arr, date, cur):
    return (f"https://www.trip.com/flights/showfarefirst?dcity={dep.lower()}&acity={arr.lower()}&ddate={date}"
            f"&triptype=ow&class=y&quantity=1&locale={_loc()}&curr={cur}")


def body(dep, arr, date, cur, adults, bag):
    ext = {"source": "ONLINE", "sotpGroup": "Trip", "sotpLocale": _loc(), "sotpCurrency": cur,
           "allianceID": "0", "sid": "0", "useDistributionType": "1", "units": "METRIC"}
    return {
        "mode": 0,
        "searchCriteria": {"grade": 1, "realGrade": 1, "tripType": 1, "journeyNo": 1,
                           "passengerInfoType": {"adultCount": adults, "childCount": 0, "infantCount": 0},
                           "journeyInfoTypes": [{"journeyNo": 1, "departDate": date, "departCode": dep,
                                                 "arriveCode": arr, "departAirport": "", "arriveAirport": ""}]},
        "sortInfoType": {"direction": True, "orderBy": "Direct", "topList": []},
        "tagList": [], "flagList": ["NEED_RESET_SORT", "FullDataCache"],
        "filterType": {"filterFlagTypes": [{"flag": "FreeCheckedBaggage", "allow": True, "journeyNoList": [1]}] if bag else [],
                       "queryItemSettings": [], "studentsSelectedStatus": True},
        "abtList": [],
        "head": {"cid": "", "ctok": "", "cver": "3", "lang": "01", "sid": "8888", "syscode": "40",
                 "extension": [{"name": k, "value": v} for k, v in ext.items()],
                 "Locale": _loc(), "Language": "en", "Currency": cur, "appid": "700020"},
    }


def parse(d):
    """One FlightListSearchSSE event -> cheapest-first rows."""
    names = {a["code"]: a["name"] for a in d.get("airlineList") or []}
    rows = []
    for it in d.get("itineraryList") or []:
        segs = ((it.get("journeyList") or [{}])[0]).get("transSectionList")
        if not segs or not it.get("policies"):
            continue  # sold out while the list was built: nothing to price
        p = min(it["policies"], key=lambda p: p["price"]["totalPrice"])
        bag = next((e["extendValue"].replace("Checked baggage: ", "") for t in p.get("tagList", [])
                    if t["key"] == "FREE_CHECKED_BAGGAGE" for e in t.get("extendInfo", []) if e["extendKey"] == "bagFormat"),
                   None)
        fl = [s["flightInfo"] for s in segs]
        dep, arr = segs[0]["departDateTime"], segs[-1]["arriveDateTime"]
        rows.append({
            "price": p["price"]["totalPrice"],
            "airlines": ", ".join(dict.fromkeys(names.get(f["airlineCode"], f["airlineCode"]) for f in fl)),
            "flight_numbers": [f["flightNo"] for f in fl],
            "depart": dep, "arrive": arr,
            "plus_days": (datetime.fromisoformat(arr[:10]) - datetime.fromisoformat(dep[:10])).days,
            "dur_min": it["journeyList"][0]["duration"], "stops": len(segs) - 1,
            "via": [s["arrivePoint"]["airportCode"] for s in segs[:-1]],
            "checked_bag": bag, "seats_left": p.get("seatCount"),
        })
    rows.sort(key=lambda r: r["price"])
    return rows


def fares(dep, arr, date, currency=None, adults=1, bag=True):
    import settings as S
    currency = S.cur(currency)
    h = {"content-type": "application/json; charset=utf-8", "accept": "text/event-stream",
         "currency": currency, "locale": _loc(), "x-ctx-Currency": currency, "x-ctx-Locale": _loc(),
         "origin": "https://www.trip.com", "referer": link(dep, arr, date, currency)}
    # Trip.com fingerprints TLS: this call needs Chrome impersonation.
    try:
        text = transport.request_text(
            API, method="POST", data=json.dumps(body(dep.upper(), arr.upper(), date, currency, adults, bag)),
            headers=h, source="tripcom_flights",
            policy=transport.HttpPolicy(retries=0, timeout=60, backend="curl_cffi",
                                        impersonate="chrome"))
    except ProviderError as e:
        raise RuntimeError(f"Trip.com API error: {e.message[:300]}") from None
    ev = [json.loads(l[5:]) for l in text.splitlines() if l.startswith("data:")]
    if not ev or ev[0].get("head", {}).get("retCode") != "SUCCESS":
        raise RuntimeError(f"Trip.com API error: {text[:300]}")
    rows = {}
    for e in ev:  # later SSE events can add itineraries; keep the cheapest per flight combo
        for x in parse(e):
            k = tuple(x["flight_numbers"])
            if k not in rows or x["price"] < rows[k]["price"]:
                rows[k] = x
    return sorted(rows.values(), key=lambda r: r["price"])


def selftest():
    seg = lambda no, a, b, t0, t1: {"departDateTime": t0, "arriveDateTime": t1, "departPoint": {"airportCode": a},
                                    "arrivePoint": {"airportCode": b}, "flightInfo": {"flightNo": no, "airlineCode": no[:2]}}
    pol = lambda price, kg: {"price": {"totalPrice": price}, "seatCount": 9, "tagList": [{"key": "FREE_CHECKED_BAGGAGE",
          "extendInfo": [{"extendKey": "bagFormat", "extendValue": f"Checked baggage: {kg}"}]}]}
    d = {"airlineList": [{"code": "IB", "name": "Iberia"}, {"code": "TP", "name": "TAP Air Portugal"}],
         "itineraryList": [
             {"journeyList": [{"duration": 1245, "transSectionList": [seg("IB3109", "LIS", "MAD", "2027-04-17 06:35:00", "2027-04-17 08:55:00"),
                                                                     seg("IB3166", "MAD", "LHR", "2027-04-17 23:15:00", "2027-04-18 00:45:00")]}],
              "policies": [pol(420, "23 kg"), pol(398, "23 kg")]},
             {"journeyList": [{"duration": 300, "transSectionList": [seg("TP1350", "LIS", "LHR", "2027-04-17 07:05:00", "2027-04-17 09:50:00")]}],
              "policies": [pol(257, "20 kg")]}]}
    r = parse(d)
    assert [x["price"] for x in r] == [257, 398], r
    assert r[0]["airlines"] == "TAP Air Portugal" and r[0]["checked_bag"] == "20 kg" and r[0]["stops"] == 0 and r[0]["plus_days"] == 0
    assert r[1]["via"] == ["MAD"] and r[1]["flight_numbers"] == ["IB3109", "IB3166"] and r[1]["plus_days"] == 1
    assert trip_locale("GB") == "en-GB" and trip_locale("pt") == "en-US" and trip_locale("DE") == "en-US"
    print("selftest ok")


def main(argv):
    if argv[:1] == ["selftest"]:
        return selftest()
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("dep"); ap.add_argument("arr"); ap.add_argument("date")
    ap.add_argument("--currency", default=None); ap.add_argument("--adults", type=int, default=None)
    ap.add_argument("--top", type=int, default=25); ap.add_argument("--nonstop", action="store_true")
    ap.add_argument("--no-bag-filter", action="store_true"); ap.add_argument("--json", action="store_true")
    import settings as S
    a = S.fill_party(ap.parse_args(argv))
    cur = S.cur(a.currency)
    check_dates(a.date)
    airports(a.dep), airports(a.arr)
    rows = fares(a.dep, a.arr, a.date, cur, a.adults, bag=not a.no_bag_filter)
    if a.nonstop:
        rows = [r for r in rows if r["stops"] == 0]
    if a.json:
        print(json.dumps({"url": link(a.dep, a.arr, a.date, cur), "itineraries": rows[:a.top]}, ensure_ascii=False))
        return 0
    print(f"{a.dep}->{a.arr} {a.date}  Trip.com, {cur}, {len(rows)} rows, "
          f"{'checked bag INCLUDED in price' if not a.no_bag_filter else 'no bag filter'}")
    for i, r in enumerate(rows[:a.top], 1):
        plus = f"+{r['plus_days']}" if r["plus_days"] else ""
        via = "Direct" if not r["via"] else "via " + ",".join(r["via"])
        print(f"{i:>2} {cur} {int(r['price']):>6}  bag {r['checked_bag'] or '?':<9} {r['depart'][11:16]}->{r['arrive'][11:16]}{plus:<3} "
              f"{r['dur_min'] // 60:>2}h{r['dur_min'] % 60:02d}m  {via:<12} {'/'.join(r['flight_numbers']):<14} {r['airlines']}")
    print(f"\nbook: {link(a.dep, a.arr, a.date, cur)}  (tick Baggage -> Checked baggage)")
    return 0


if __name__ == "__main__":
    sys.exit(run_cli(main) or 0)
