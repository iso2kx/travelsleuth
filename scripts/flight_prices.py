#!/usr/bin/env python
"""Free live Google Flights pricing via the `fli` library (Google internal API).

No API key, no account, no quota. MIT. Returns ~100+ itineraries per route
including buried budget/long multi-stop routings that Google's
curated top box leaves out.

CLI:
    # one-way
    python flight_prices.py FRA LIS 2027-04-14 --top 8 --currency EUR
    # round-trip (return date as 4th positional)
    python flight_prices.py FRA LIS 2027-04-14 2027-04-21 --currency EUR
    # multi-airport (comma-separated; e.g. all London airports)
    python flight_prices.py JFK LHR,LGW,STN 2027-04-14
    # flexible dates: scan +/- N days and show the cheapest day
    python flight_prices.py FRA LIS 2027-04-14 --flex 3 --currency EUR
    # cabin / passengers / stops / sort
    python flight_prices.py FRA LIS 2027-04-14 --cabin business --adults 2 --children 1
    python flight_prices.py FRA LIS 2027-04-14 --nonstop --sort duration
    python flight_prices.py FRA LIS 2027-04-14 --detail   # times, layovers, co2, amenities
    python flight_prices.py FRA LIS 2027-04-14 --json      # machine-readable

Library:
    from flight_prices import fares, fares_flex
    rows = fares("LHR", "JFK", "2027-04-20", currency="EUR")
    best_by_day = fares_flex("LHR", "JFK", "2027-04-20", flex=3, currency="EUR")
"""
import json
import os
import sys
import time
import urllib.parse
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import (fix_path, cache_get, cache_set, normalize_currency, throttle, backoff,  # noqa: E402
                     pace_fault, pace_ok, pause, SearchBackendError, SearchUnavailable,
                     install_fli_error_detection, airline_name,
                     InputError, PY, airports, check_dates, check_party, require, run_cli)

fix_path()
require("fli")

from fli.models import (  # noqa: E402
    FlightSearchFilters, FlightSegment, Airport, PassengerInfo,
    SeatType, TripType, MaxStops, SortBy,
    Airline, Alliance, BagsFilter, EmissionsFilter, LayoverRestrictions, TimeRestrictions,
)
from fli.search import SearchFlights  # noqa: E402

# Make Google's HTTP-200 gRPC error envelope raise instead of decoding to an
# empty result (see _common.install_fli_error_detection for the full rationale).
install_fli_error_detection()


_CABIN = {"economy": SeatType.ECONOMY, "premium": SeatType.PREMIUM_ECONOMY,
          "business": SeatType.BUSINESS, "first": SeatType.FIRST}
_SORT = {"cheapest": SortBy.CHEAPEST, "best": SortBy.BEST, "duration": SortBy.DURATION,
         "departure": SortBy.DEPARTURE_TIME, "arrival": SortBy.ARRIVAL_TIME,
         "emissions": SortBy.EMISSIONS}
_STOPS = {None: MaxStops.ANY, "any": MaxStops.ANY, "nonstop": MaxStops.NON_STOP,
          "1": MaxStops.ONE_STOP_OR_FEWER, "2": MaxStops.TWO_OR_FEWER_STOPS}


def _hm(minutes):
    if minutes is None:
        return "?"
    h, m = divmod(int(minutes), 60)
    return f"{h}h{m:02d}m"


def _airports(spec):
    """'LHR', 'LHR,LGW,STN' or a city code ('LON') -> [[Airport.X,0], ...]; raises on unknown code."""
    out = []
    for code in airports(spec):
        if not hasattr(Airport, code):
            raise InputError(f"unknown airport code: {code}")
        out.append([getattr(Airport, code), 0])
    return out


_ALLIANCE = {"oneworld": Alliance.ONEWORLD, "skyteam": Alliance.SKYTEAM,
             "star": Alliance.STAR_ALLIANCE}


def _codes(spec, enum, what):
    out = []
    for c in str(spec).split(","):
        c = c.strip().upper()
        if not c:
            continue
        name = c if hasattr(enum, c) else "_" + c  # fli prefixes digit-led codes ("_7C")
        if not hasattr(enum, name):
            raise InputError(f"unknown {what} code: {c}")
        out.append(getattr(enum, name))
    return out


def build_filters(f):
    """Server-side Google filters (fli FlightSearchFilters kwargs) + per-segment
    TimeRestrictions from a plain dict. Keys (all optional):
      carry_on (bool) · bags (int checked bags) -> Google adds bag fees INTO price
      alliance 'oneworld,star' · airlines 'SQ,TR' · exclude_airlines 'MH'
      less_emissions · exclude_basic_economy (bools)
      max_layover_h / min_layover_h (float) · via 'BKK,KUL' (layover airports)
      depart_after / depart_before / arrive_after / arrive_before (int hour 0-24)
      price_cap (int, in the query currency)
    """
    if not f:
        return {}, None
    kw = {}
    if f.get("carry_on") or f.get("bags"):
        # fli 0.9.0 BUG: it emits [checked_bags, carry_on] but Google reads that slot as
        # [carry_on, checked]. Verified 2026-11-05 LAS->LAX: fli bags=1 matched the page's
        # confirmed "1 carry-on bag" prices on 5/5 flights (Frontier 24->59, UA 85->130,
        # WN/DL unchanged). So we pass them SWAPPED. carry_on is a bool in fli, so checked
        # bags cap at 1. Remove the swap once fli fixes the order (upstream PR punitarani/fli#271; re-run the LAS-LAX test).
        if int(f.get("bags") or 0) > 1:
            raise InputError("checked bags > 1 not supported (fli bool slot); use 1")
        kw["bags"] = BagsFilter(checked_bags=1 if f.get("carry_on") else 0,
                                carry_on=bool(f.get("bags")))
    if f.get("alliance"):
        bad = [a for a in f["alliance"].split(",") if a.strip().lower() not in _ALLIANCE]
        if bad:
            raise InputError(f"unknown alliance {bad[0]!r}: use {', '.join(_ALLIANCE)}")
        kw["alliances"] = [_ALLIANCE[a.strip().lower()] for a in f["alliance"].split(",")]
    if f.get("airlines"):
        kw["airlines"] = _codes(f["airlines"], Airline, "airline")
    if f.get("exclude_airlines"):
        kw["airlines_exclude"] = _codes(f["exclude_airlines"], Airline, "airline")
    if f.get("less_emissions"):
        kw["emissions"] = EmissionsFilter.LESS
    if f.get("exclude_basic_economy"):
        kw["exclude_basic_economy"] = True
    if f.get("max_layover_h") or f.get("min_layover_h") or f.get("via"):
        kw["layover_restrictions"] = LayoverRestrictions(
            airports=_codes(f["via"], Airport, "airport") if f.get("via") else None,
            min_duration=int(f["min_layover_h"] * 60) if f.get("min_layover_h") else None,
            max_duration=int(f["max_layover_h"] * 60) if f.get("max_layover_h") else None)
    if f.get("price_cap"):
        from fli.models import PriceLimit
        kw["price_limit"] = PriceLimit(max_price=int(f["price_cap"]))
    tr = None
    if any(f.get(k) is not None for k in ("depart_after", "depart_before",
                                          "arrive_after", "arrive_before")):
        for k in ("depart_after", "depart_before", "arrive_after", "arrive_before"):
            if f.get(k) is not None and not 0 <= f[k] <= 24:
                raise InputError(f"{k.replace('_', '-')} must be an hour from 0 to 24, got {f[k]}")
        tr = TimeRestrictions(earliest_departure=f.get("depart_after"),
                              latest_departure=f.get("depart_before"),
                              earliest_arrival=f.get("arrive_after"),
                              latest_arrival=f.get("arrive_before"))
    return kw, tr


def _gflights_url(dep, arr, date, ret=None):
    if ret:
        q = f"Flights from {dep} to {arr} on {date} returning {ret}"
    else:
        q = f"Flights from {dep} to {arr} on {date} oneway"
    return "https://www.google.com/travel/flights?q=" + urllib.parse.quote(q)


def _leg_summary(fr):
    """Compact dict for one FlightResult (a single direction)."""
    legs = fr.legs or []
    airlines = "/".join(sorted({airline_name(l.airline) for l in legs})) if legs else "?"
    depart = arrive = ""
    plus_days = 0
    if legs:
        d0 = legs[0].departure_datetime
        d1 = legs[-1].arrival_datetime
        depart = d0.strftime("%H:%M")
        arrive = d1.strftime("%H:%M")
        plus_days = (d1.date() - d0.date()).days
    lays = []
    for L in (getattr(fr, "layovers", None) or []):
        lays.append({"airport": L.airport.name if hasattr(L.airport, "name") else str(L.airport),
                     "city": getattr(L, "city", ""), "min": L.duration,
                     "overnight": bool(getattr(L, "overnight", False)),
                     "change": bool(getattr(L, "change_of_airport", False))})
    main = max(legs, key=lambda l: l.duration) if legs else None
    wifi = legroom = aircraft = None
    if main:
        aircraft = getattr(main, "aircraft", None)
        legroom = getattr(main, "legroom_short", None) or getattr(main, "legroom", None)
        am = getattr(main, "amenities", None)
        if am is not None:
            wifi = getattr(am, "wifi", None)
    co2 = getattr(fr, "co2_emissions_g", None)
    return {
        "stops": fr.stops, "dur_min": fr.duration, "airlines": airlines,
        "depart": depart, "arrive": arrive, "plus_days": plus_days,
        "overnight": bool(legs and any(getattr(l, "overnight", False) for l in legs)),
        "self_transfer": bool(getattr(fr, "self_transfer", False)),
        "mixed_cabin": bool(getattr(fr, "mixed_cabin", False)),
        "layovers": lays,
        "co2_kg": round(co2 / 1000) if co2 else None,
        "co2_tag": getattr(fr, "emissions_tag", None),
        "legroom": legroom, "wifi": wifi, "aircraft": aircraft,
        "flight_numbers": [f"{l.airline.name.lstrip('_')}{l.flight_number}" for l in legs],
        "arrival_code": legs[-1].arrival_airport.name if legs else None,
        "departure_code": legs[0].departure_airport.name if legs else None,
        # airport-LOCAL naive datetimes (needed to prove split-ticket connections)
        "dep_iso": legs[0].departure_datetime.isoformat() if legs else None,
        "arr_iso": legs[-1].arrival_datetime.isoformat() if legs else None,
        # (origin, local dep date, dest) per physical flight: feeds gflink per-flight links
        "leg_route": [(l.departure_airport.name.lstrip("_"), l.departure_datetime.date().isoformat(),
                       l.arrival_airport.name.lstrip("_")) for l in legs],
    }


def _flight_url(row, currency, ret_row=None, adults=1, children=0, cabin="economy"):
    """Google booking page for THIS itinerary (seller list), or None. Never raises."""
    try:
        from gflink import booking_url, legs_from_row
        out = legs_from_row(row)
        back = legs_from_row(ret_row) if ret_row else None
        if not out or (ret_row and not back):
            return None
        return booking_url(out, back, currency=currency, adults=adults, children=children, cabin=cabin)
    except Exception:
        return None


def fares(dep, arr, date, *, ret=None, currency=None, max_hours=None,
          cabin="economy", adults=1, children=0, stops=None, sort="cheapest",
          retries=2, cache_ttl=3600, use_page=True, filters=None, page_cheapest_only=False, rpc_first=False,
          quick=False):
    """Cheapest-first list of itinerary dicts.

    ret=None -> one-way; ret='YYYY-MM-DD' -> round-trip (each row gets 'outbound'
    + 'return' sub-dicts and the round-trip TOTAL as 'price'). dep/arr may be
    comma-separated for multi-airport. Results cached on disk for cache_ttl s.

    Order (since 28 Dec 2026): Google's results page in a real browser (gf_browser.py), then the plain page
    (gf_page.py), then the old internal endpoint through fli. quick=True (scans of many dates or places): the
    plain page first, and the browser only when it lists fewer than 5 flights; it can miss a cheaper fare. When the
    page has answered, the old endpoint is asked once, for extra flights. use_page=False: old endpoint only.
    Rows carry source='page' (the shorter list) or 'rpc' (the old endpoint answered too), 'page_note', and
    'incomplete' when some outbound flights could not be read.
    page_cheapest_only: the caller needs only the cheapest return fare; reads fewer pages.
    rpc_first (--rpc): ask the old endpoint up to `retries` times for its longer list, not once.

    Returns [] ONLY when Google answered and listed nothing. Raises SearchBackendError when Google
    faulted, and its subclass SearchUnavailable when the search did not complete (offline, HTTP
    error, unreadable answer): "we do not know" must never read as "no flights".
    """
    currency = normalize_currency(currency)
    check_dates(date, ret)
    check_party(adults, children)
    dep, arr = ",".join(airports(dep)), ",".join(airports(arr))
    key = ("flights6", page_cheapest_only, rpc_first, quick, dep, arr, date, ret, currency, max_hours, cabin, adults,
           children, stops, sort, tuple(sorted((filters or {}).items())))
    fkw, time_r = build_filters(filters)
    hit = cache_get(key, ttl=cache_ttl)
    if hit is not None:
        return hit

    dep_apts, arr_apts = _airports(dep), _airports(arr)
    trip = TripType.ROUND_TRIP if ret else TripType.ONE_WAY
    try:
        segs = [FlightSegment(departure_airport=dep_apts, arrival_airport=arr_apts, travel_date=date,
                              time_restrictions=time_r)]
        if ret:
            segs.append(FlightSegment(departure_airport=arr_apts, arrival_airport=dep_apts, travel_date=ret))
        flt = FlightSearchFilters(
            trip_type=trip, passenger_info=PassengerInfo(adults=adults, children=children),
            flight_segments=segs, stops=_STOPS.get(stops, MaxStops.ANY),
            seat_type=_CABIN.get(cabin, SeatType.ECONOMY),
            sort_by=_SORT.get(sort, SortBy.CHEAPEST), show_all_results=True, **fkw,
        )
    except ValueError as e:  # pydantic: same origin and destination, a date fli refuses...
        errs = e.errors() if hasattr(e, "errors") else []
        raise InputError("; ".join(x["msg"].replace("Value error, ", "") for x in errs) or str(e)) from None
    res, page_note, incomplete, backend_err = None, None, False, None
    if use_page:
        res, page_note, incomplete = _read_page(
            dep, arr, date, ret=ret, currency=currency, adults=adults, children=children, cabin=cabin, stops=stops,
            max_hours=max_hours, filters=filters, cheapest_only=page_cheapest_only, quick=quick)
    source = "page"
    if res is not None:  # the page answered: the old endpoint can only add flights, so ask it once at most
        import gf_page
        if time.time() < gf_page._refused_until[0]:  # Google said stop while the page was read
            retries = 0
        elif not rpc_first:  # --rpc keeps all the retries
            retries = 0 if page_cheapest_only or _rpc_tripped() else 1
    elif rpc_first:
        pass
    elif use_page and _rpc_tripped():
        retries = 1
    for attempt in range(retries):
        throttle()  # process-wide pacing so batch loops don't trip the limiter
        try:
            more = SearchFlights().search(flt, currency=currency)
            if more:
                res, source, backend_err = _merge(res, more), "rpc", None
                pace_ok()
                break
            if isinstance(backend_err, SearchUnavailable):
                backend_err = None  # Google has now answered, so the earlier network error is over
            pace_fault()  # empty answer: back off the shared pacing a little
        except SearchBackendError as e:
            # Google faulted behind HTTP 200. This is NOT an empty route.
            backend_err = e
            _RPC_FAULT_AT[0] = time.time()
            pause("google_old_endpoint", _TRIP_S)
            pace_fault()
            if not e.retryable:
                break  # request error: retrying will fail identically
        except Exception as e:  # HTTP failure, no network, or an answer fli cannot parse
            backend_err = SearchUnavailable(e)
            pace_fault()
            if getattr(e, "status_code", None) in (403, 429):  # Google said stop
                from gf_page import stop_asking
                stop_asking()
                break
        if attempt < retries - 1:
            backoff(attempt)  # jittered exponential so concurrent workers desync
    if not res:
        if res is None and backend_err is not None:
            # Never let a backend fault masquerade as "no flights on this route".
            if page_note:
                backend_err.message += f" Results page: {page_note}."  # best_fares.py prints the message
                backend_err.args = (f"{backend_err.source}: {backend_err.message}",)
            raise backend_err
        if res is None and page_note and page_note != _NONE_LISTED:
            # The page could not be read, and the old endpoint's empty list proves nothing: it is often empty.
            from gf_page import PageError
            raise SearchUnavailable(PageError(page_note))
        return []

    page_info = {}
    if source == "page":
        page_info = {**({"page_note": page_note} if page_note else {}), **({"incomplete": True} if incomplete else {}),
                     **({"browser": True} if (page_note or "").startswith(_IN_BROWSER) else {})}
    book = _gflights_url(dep, arr, date, ret)
    rows = []
    for item in res:
        if ret:
            # round-trip: tuple (outbound, return). The outbound's own price is the cheapest total WITH it;
            # only the return row's price is the total for this exact pair.
            lrs = list(item)
            total = lrs[-1].price
            if total is None:
                continue
            ob, rb = _leg_summary(lrs[0]), _leg_summary(lrs[1]) if len(lrs) > 1 else None
            dur = lrs[0].duration + (lrs[1].duration if len(lrs) > 1 else 0)
            if max_hours is not None and dur > max_hours * 60:
                continue
            rows.append({"price": total, "outbound": ob, "return": rb,
                         "dur_min": dur, "book_url": book, "source": source,
                         **page_info,
                         "flight_url": _flight_url(ob, currency, rb, adults, children, cabin)})
        else:
            r = item
            if r.price is None:
                continue
            if max_hours is not None and r.duration > max_hours * 60:
                continue
            row = {"price": r.price, **_leg_summary(r), "book_url": book, "source": source, **page_info}
            row["flight_url"] = _flight_url(row, currency, None, adults, children, cabin)
            rows.append(row)
    if stops is not None:
        # The page URL carries no reliable stop filter (verified): filter locally.
        cap = _STOP_CAP.get(stops)
        if cap is not None:
            rows = [x for x in rows if all(d["stops"] <= cap for d in (x.get("outbound") or x, x.get("return")) if d)]
    if source == "page" and ret and not rows:  # only part of the flights was read: that proves nothing
        raise SearchUnavailable(RuntimeError("no return trip on the results page fits the filters"))
    rows.sort(key=lambda x: x["price"])
    if (filters or {}).get("bags") and not ret:
        # Google only honours checked bags where it has fee data (LAS-LAX yes; many routes
        # in Asia no: its Bags dialog shows carry-on only). Ignored = same prices as no-bag.
        nf = {k: v for k, v in filters.items() if k != "bags"}
        base = fares(dep, arr, date, currency=currency, max_hours=max_hours, cabin=cabin,
                     adults=adults, children=children, stops=stops, sort=sort,
                     cache_ttl=cache_ttl, filters=nf or None, use_page=use_page, quick=quick)
        if [x["price"] for x in base[:15]] == [x["price"] for x in rows[:15]]:
            for x in rows:
                x["bags_ignored"] = True
    if not page_info.get("incomplete"):
        cache_set(key, rows)
    return rows


_STOP_CAP = {"nonstop": 0, "1": 1, "2": 2}
_TRIP_S = 600  # observed incidents last ~30 min; re-probe the RPC every 10 min
_RPC_FAULT_AT = [time.time() + pause("google_old_endpoint") - _TRIP_S]  # also a fault that an earlier run got


def _rpc_tripped():
    return time.time() - _RPC_FAULT_AT[0] < _TRIP_S


def _merge(page, rpc):
    """The old endpoint's list plus the page's list. For a flight in both, the page's price wins: on
    28 Dec 2026 the old endpoint asked too much for two connecting trips that the page had right."""
    def key(item):
        return tuple((x.airline.name, x.flight_number, x.departure_datetime)
                     for f in (item if isinstance(item, tuple) else (item,)) for x in f.legs)
    return list({**{key(i): i for i in rpc}, **{key(i): i for i in page or []}}.values())


_FEW = 5  # a plain page with fewer flights was often sent before Google had finished
_IN_BROWSER = "read in a browser"
_NONE_LISTED = "no flights listed"


def _read_page(dep, arr, date, ret=None, quick=False, **kw):
    """(rows, note, incomplete) from Google's results page. The browser waits for Google's full list: on 28 Dec
    2026 the plain page missed the cheapest fare on 7 of 18 searches (SIN-CDG 668, browser 619). So the
    browser is first, and the plain page is used when it fails. quick: the plain page first, and the
    browser only when that lists fewer than _FEW flights. rows None = not known, and the note says why.
    [] = the browser's answer lists nothing. FTP_FLIGHT_BROWSER=off skips the browser."""
    import gf_page as gp
    off = os.environ.get("FTP_FLIGHT_BROWSER", "").strip().lower() == "off"
    why, short, empty = [], None, False  # short: the plain page's rows, when there are few
    for browser in (False,) if off else (False, True) if quick else (True, False):
        stats = {}
        try:
            rows = gp.search_page(dep, arr, date, ret=ret, stats=stats, browser=browser, **kw)
        except gp.Refused as e:  # Google said stop: do not try the other ways in
            if short is None:
                raise SearchUnavailable(e) from None
            why.append(str(e)[:120])
            break
        except Exception as e:
            why.append(str(e)[:120] or type(e).__name__)
            continue
        if not rows:
            if browser:
                empty = True
            elif not empty:
                why.append(_NONE_LISTED)
            continue
        note = [_IN_BROWSER] if browser else []
        if "checked" in stats:
            note.append(f"return flights read for {stats['checked']} of {stats['outbounds']} outbound flights, "
                        "cheapest first")
            if stats["failed"]:
                note.append(f"{stats['failed']} could not be read, so a cheaper fare may be missing")
        failed = bool(stats.get("failed"))
        if browser:
            return rows, "; ".join(note), failed
        if stats.get("listed", 0) >= _FEW:
            if why:
                note.append(f"the browser check failed, so a cheaper fare may be missing: {why[-1]}")
            return rows, "; ".join(note) or None, failed
        short = rows, "; ".join(note) or None, failed
    if short is None:
        return [] if empty else None, "; ".join(why), False
    rows, note, incomplete = short
    if why:
        note = "; ".join(filter(None, (note, f"few flights listed, and the browser check failed: {why[-1]}")))
    return rows, note, incomplete or bool(why)


def fares_flex(dep, arr, date, *, flex=3, **kw):
    """Scan date +/- `flex` days; return [(date, cheapest_price, cheapest_row), ...]
    sorted by price. For round-trip, shifts BOTH dates together (keeps trip length). Days in the past
    are skipped. Days that Google could not answer are listed in fares_flex.failed; when no day at all
    could be answered, the last error is raised."""
    ret = kw.get("ret")
    check_dates(date, ret)
    base = datetime.strptime(date, "%Y-%m-%d")
    ret_base = datetime.strptime(ret, "%Y-%m-%d") if ret else None
    out, fares_flex.failed, err = [], [], None
    for off in range(-abs(flex), abs(flex) + 1):
        if off < 0 and (base + timedelta(days=off)).date() < datetime.now().date():
            continue
        d = (base + timedelta(days=off)).strftime("%Y-%m-%d")
        kw2 = dict(kw, page_cheapest_only=True, quick=True)
        if ret_base:
            kw2["ret"] = (ret_base + timedelta(days=off)).strftime("%Y-%m-%d")
        try:
            rows = fares(dep, arr, d, **kw2)
        except SearchBackendError as e:  # one bad day must not throw away the others
            fares_flex.failed.append(d)
            err = e
            continue
        if rows:
            out.append((d, rows[0]["price"], rows[0]))
    if err is not None and not out:
        raise err
    out.sort(key=lambda x: x[1])
    return out


def _print_oneway(rows, dep, arr, date, currency, top, detail):
    print(f"{dep}->{arr} {date}  ({len(rows)} itineraries, {currency})")
    if not detail:
        print(f"{'#':>2} {'PRICE':>9} {'STOP':>4} {'DURATION':>8} {'DEP':>5} {'ARR':>7}  AIRLINE")
        for i, r in enumerate(rows[:top], 1):
            arrs = r["arrive"] + (f"+{r['plus_days']}" if r["plus_days"] else "")
            print(f"{i:>2} {currency+' '+str(int(r['price'])):>9} {r['stops']:>4} "
                  f"{_hm(r['dur_min']):>8} {r['depart']:>5} {arrs:>7}  {r['airlines']}")
        return
    for i, r in enumerate(rows[:top], 1):
        _print_detail_block(i, r, currency)
    print(f"\nbook: {rows[0].get('flight_url') or rows[0]['book_url']}")


def _print_detail_block(i, r, currency, direction=None):
    arr = r["arrive"] + (f" (+{r['plus_days']}d)" if r["plus_days"] else "")
    label = "" if direction else f"  ·  {r['airlines']}  ·  {r['stops']} stop{'s' if r['stops']!=1 else ''}  ·  {_hm(r['dur_min'])}"
    if direction:
        print(f"   {direction}: {r['airlines']} · {r['stops']}stop · {_hm(r['dur_min'])} · "
              f"{r['depart']} → {arr}  [{' '.join(r['flight_numbers'])}]")
    else:
        print(f"\n{i}. {currency} {int(r['price'])}{label}")
        print(f"   {r['depart']} → {arr}   [{' '.join(r['flight_numbers'])}]")
    if r["layovers"]:
        segs = []
        for L in r["layovers"]:
            tag = L["city"] or L["airport"]
            extra = []
            if L["overnight"]: extra.append("overnight")
            if L["change"]:    extra.append("CHANGE airport")
            segs.append(f"{tag} {_hm(L['min'])}" + (f" ⚠️{','.join(extra)}" if extra else ""))
        print(f"      layover: {' · '.join(segs)}")
    flags = []
    if r["self_transfer"]: flags.append("⚠️ SELF-TRANSFER (separate tickets)")
    if r["overnight"]:     flags.append("overnight")
    if flags: print(f"      {' · '.join(flags)}")
    extras = []
    if r["aircraft"]: extras.append(r["aircraft"])
    if r["legroom"]:  extras.append(f"legroom {r['legroom']}")
    if r["wifi"] is not None: extras.append("wifi" if r["wifi"] else "no wifi")
    if r["co2_kg"]:   extras.append(f"{r['co2_kg']}kg CO₂" + (f" ({r['co2_tag']})" if r["co2_tag"] else ""))
    if extras: print(f"      {' · '.join(extras)}")


def _main(argv):
    import argparse
    ap = argparse.ArgumentParser(description="Free live Google Flights fares via fli.")
    ap.add_argument("dep"); ap.add_argument("arr"); ap.add_argument("date")
    ap.add_argument("ret", nargs="?", default=None, help="return date YYYY-MM-DD (round-trip)")
    ap.add_argument("--top", type=int, default=8)
    ap.add_argument("--currency", default=None, help="default: your settings (settings.py)")
    ap.add_argument("--max-hours", type=int, default=None)
    ap.add_argument("--flex", type=int, default=None, help="scan +/- N days, show cheapest day")
    ap.add_argument("--cabin", default=None, choices=list(_CABIN), help="default: your settings")
    ap.add_argument("--adults", type=int, default=None, help="default: your settings")
    ap.add_argument("--children", type=int, default=None, help="default: your settings")
    ap.add_argument("--nonstop", action="store_true")
    ap.add_argument("--sort", default="cheapest", choices=list(_SORT))
    ap.add_argument("--detail", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-cache", action="store_true")
    ap.add_argument("--insight", action="store_true",
                    help="add Google's low/typical/high price level (+1 page GET)")
    ap.add_argument("--history", action="store_true", help="with --insight: price history line")
    ap.add_argument("--rpc", action="store_true", help="ask Google's old endpoint up to 4 times for a longer list (slower; it often fails)")
    g = ap.add_argument_group("Google-side filters (fli native)")
    g.add_argument("--carry-on", action="store_true", help="price includes 1 carry-on (fees added)")
    g.add_argument("--bags", type=int, default=0, help="checked bags; Google adds fees to price")
    g.add_argument("--alliance", default=None, help="oneworld,skyteam,star")
    g.add_argument("--airlines", default=None, help="only these IATA codes, e.g. SQ,TR")
    g.add_argument("--exclude-airlines", default=None)
    g.add_argument("--via", default=None, help="layover airport(s) only, e.g. BKK,KUL")
    g.add_argument("--max-layover", type=float, default=None, help="hours")
    g.add_argument("--min-layover", type=float, default=None, help="hours")
    g.add_argument("--depart-after", type=int, default=None, help="hour 0-23")
    g.add_argument("--depart-before", type=int, default=None, help="hour 1-24")
    g.add_argument("--arrive-after", type=int, default=None)
    g.add_argument("--arrive-before", type=int, default=None)
    g.add_argument("--less-emissions", action="store_true")
    g.add_argument("--exclude-basic-economy", action="store_true")
    g.add_argument("--price-cap", type=int, default=None)
    a = __import__("settings").fill_party(ap.parse_args(argv))
    if a.max_hours is not None and a.max_hours <= 0:
        ap.error(f"--max-hours must be more than 0, got {a.max_hours}")
    if a.top < 1:
        ap.error(f"--top must be 1 or more, got {a.top}")
    if a.bags < 0:
        ap.error(f"--bags must be 0 or more, got {a.bags}")
    cur = normalize_currency(a.currency)
    stops = "nonstop" if a.nonstop else None
    common = dict(ret=a.ret, currency=cur, max_hours=a.max_hours, cabin=a.cabin,
                  adults=a.adults, children=a.children, stops=stops, sort=a.sort,
                  cache_ttl=0 if a.no_cache else 3600, rpc_first=a.rpc)
    flt = {k: v for k, v in {
        "carry_on": a.carry_on, "bags": a.bags, "alliance": a.alliance, "airlines": a.airlines,
        "exclude_airlines": a.exclude_airlines, "via": a.via, "max_layover_h": a.max_layover,
        "min_layover_h": a.min_layover, "depart_after": a.depart_after,
        "depart_before": a.depart_before, "arrive_after": a.arrive_after,
        "arrive_before": a.arrive_before, "less_emissions": a.less_emissions,
        "exclude_basic_economy": a.exclude_basic_economy, "price_cap": a.price_cap,
    }.items() if v is not None and v is not False and not (k == "bags" and v == 0)}
    if flt:
        common["filters"] = flt

    try:
        return _run(a, cur, common)
    except SearchBackendError as e:
        # Clean message, not a traceback — and never the words "no fares",
        # which would imply the route is empty when we simply don't know.
        say = sys.stderr if a.json else sys.stdout  # with --json, stdout holds JSON or nothing
        print("BACKEND FAULT: %s" % e, file=say)
        print("The search did not complete. This is NOT an empty route.", file=say)
        if not a.flex and not a.json:
            _fallback_print(a, cur)
        else:
            print("Wait a few minutes and retry.", file=say)
        return 2


def _fallback_print(a, cur):
    """Google is down: answer from Skiplagged + Wego instead, clearly labelled."""
    print("Falling back to Wego (airline-direct fares, labelled; ~30 s)...")
    try:
        from best_fares import best_fares
        from sellers import badge
        r = best_fares(a.dep, a.arr, a.date, a.ret, currency=cur, google=False, wego=True, max_hours=a.max_hours,
                       adults=a.adults, children=a.children, cabin=a.cabin,
                       max_stops=0 if a.nonstop else None)
    except Exception as e:
        print(f"Fallback failed too ({type(e).__name__}). Wait a few minutes and retry."); return
    rows = [m for m in r["rows"] if not (a.nonstop and (m["stops"] or 0) > 0)]
    if not rows:
        print("Fallback sources returned nothing either. Wait a few minutes and retry."); return
    print(f"{'#':>2} {'PRICE':>7} {'FROM':10} FLIGHTS            STOP  NOTE")
    for i, m in enumerate(rows[:a.top], 1):
        note = "SELF-TRANSFER" if m["self_transfer"] else ("SELF-TRANSFER?" if m["maybe_self_transfer"] else "")
        if m["best_source"] == "wego":
            note = (note + " " + badge(m["wego_seller"])).strip()
        print(f"{i:>2} {m['best']:>7.0f} {m['best_source']:10} {' '.join(m['key']):18} "
              f"{m['stops'] if m['stops'] is not None else '?':>4}  {note}")
    print("NOT Google prices. Re-check on Google once it recovers before quoting as the floor.")


def _run(a, cur, common):
    if a.flex:
        scan = fares_flex(a.dep, a.arr, a.date, flex=a.flex, **common)
        if not scan and not a.json:
            print("No fares (thin route or rate-limited; retry)."); return 1
        if a.json:
            print(json.dumps({"route": f"{a.dep}->{a.arr}", "flex": a.flex,
                              "by_price": [{"date": d, "price": p} for d, p, _ in scan],
                              "partial_days": [d for d, _, r in scan if r.get("source") == "page" and not r.get("browser")],
                              "failed_days": fares_flex.failed},
                             ensure_ascii=False)); return 0 if scan else 1
        print(f"{a.dep}->{a.arr} flex ±{a.flex}d around {a.date}  ({cur}, cheapest day first)")
        for d, p, r in scan:
            star = "  ⭐cheapest" if (d, p, r) == scan[0] else ""
            print(f"  {d}  {cur} {int(p):>6}  ({_hm(r['dur_min'])}, "
                  f"{(r.get('outbound') or r).get('airlines', '')}){star}")
        if any(r.get("source") == "page" and not r.get("browser") for _, _, r in scan):
            print("ℹ️ Read from Google's thin results page, which lists fewer flights: a cheaper fare may be missing")
        if fares_flex.failed:
            print(f"⚠️ no answer from Google for {', '.join(fares_flex.failed)}: a cheaper day may be missing")
        return 0

    rows = fares(a.dep, a.arr, a.date, **common)
    if not rows and not a.json:
        print("No fares (thin route or rate-limited; retry)."); return 1
    ins = None
    if a.insight and rows:
        try:
            from gf_page import price_insight, insight_line, history_line
            ins = price_insight(a.dep, a.arr, a.date, a.ret, currency=cur, adults=a.adults,
                                children=a.children, cabin=a.cabin, cache_ttl=0 if a.no_cache else 3600)
        except Exception as e:  # never let the insight sink the fares
            ins = {"error": f"{type(e).__name__}: {e}"[:120]}

    if a.json:
        out = {"route": f"{a.dep}->{a.arr}", "date": a.date, "ret": a.ret,
               "currency": cur, "count": len(rows), "itineraries": rows[:a.top]}
        if a.insight:
            out["price_insight"] = ins
        print(json.dumps(out, ensure_ascii=False)); return 0 if rows else 1

    if rows[0].get("bags_ignored"):
        print("⚠️ BAGS IGNORED: Google has no checked-bag data on this route - prices EXCLUDE the bag. "
              f"Bag fee per flight: {PY} scripts/kiwi.py {a.dep} {a.arr} {a.date} --bags 1 --currency {cur}")
    if rows[0].get("source") == "page":
        plain = "" if rows[0].get("browser") else ", which lists fewer flights"
        print(f"ℹ️ Read from Google's {'plain ' if plain else ''}results page{plain}. For more sources: "
              f"{PY} scripts/best_fares.py {a.dep} {a.arr} {a.date}{' ' + a.ret if a.ret else ''} --currency {cur}")
        if rows[0].get("page_note"):
            print(f"ℹ️ {rows[0]['page_note']}")
    if a.insight:
        print(insight_line(ins))
        if a.history and ins and "error" not in ins:
            print(history_line(ins))

    if a.ret:
        print(f"{a.dep}<->{a.arr}  out {a.date} / back {a.ret}  ({len(rows)} round-trips, {cur})")
        for i, r in enumerate(rows[:a.top], 1):
            print(f"\n{i}. {cur} {int(r['price'])} TOTAL (round-trip)")
            _print_detail_block(i, r["outbound"], cur, direction="out ")
            if r["return"]:
                _print_detail_block(i, r["return"], cur, direction="back")
        print(f"\nbook: {rows[0].get('flight_url') or rows[0]['book_url']}")
        return 0

    _print_oneway(rows, a.dep, a.arr, a.date, cur, a.top, a.detail)
    return 0


if __name__ == "__main__":
    raise SystemExit(run_cli(_main))
