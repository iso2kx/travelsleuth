#!/usr/bin/env python
"""Price a multi-city itinerary from live Google Flights quotes.

Default mode (auto) first tries Google's native multi-city RPC (one ticket for all legs).
Google's RPC is BotGuard-gated and often fails, so auto falls back to pricing each leg on the
public results page (stable) and summing the separate tickets. Use --mode separate to skip the
RPC, or --mode one-ticket to require a single ticket and fail if Google will not price it.

CLI:
    python multicity_prices.py JFK:LHR:2027-03-10 LHR:CDG:2027-03-14 CDG:JFK:2027-03-20 --currency USD
    # only leg-1 flights departing 16:00 or later:
    python multicity_prices.py JFK:LHR:2027-03-10 CDG:JFK:2027-03-20 --leg1-from-hour 16
    python multicity_prices.py ... --mode separate

Each positional arg is one leg as DEP:ARR:YYYY-MM-DD.

"""
import itertools
import os
import sys
import time

# PYTHONPATH defence: see fix_path() in _common.py.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from settings import cur as _cur  # noqa: E402
from _common import (fix_path, airline_name, airports, check_dates, install_fli_error_detection,  # noqa: E402
                     InputError, SearchBackendError, SearchUnavailable, backoff, run_cli, throttle)

fix_path()

from fli.models import (  # noqa: E402
    FlightSearchFilters, FlightSegment, Airport, PassengerInfo,
    SeatType, TripType, MaxStops, SortBy,
)
from fli.search import SearchFlights  # noqa: E402

install_fli_error_detection()  # Google's HTTP-200 error answer raises instead of reading as "no flights"

_CABIN = {"economy": SeatType.ECONOMY, "premium": SeatType.PREMIUM_ECONOMY,
          "business": SeatType.BUSINESS, "first": SeatType.FIRST}
SEPARATE_WARNING = (
    "SEPARATE TICKETS: each leg is booked separately; a missed connection is not protected by "
    "the other airline, bags may need re-checking, and fare/change rules apply per ticket.")


def _apts(spec):
    out = []
    for c in airports(spec):
        if not hasattr(Airport, c):
            raise InputError(f"unknown airport code: {c}")
        out.append([getattr(Airport, c), 0])
    return out


def multicity(legs, currency=None, retries=6, adults=1, children=0, cabin="economy"):
    """legs = [(dep, arr, 'YYYY-MM-DD'), ...] -> raw fli result list (tuples per itinerary), or None when
    Google answered with no itinerary. Raises SearchBackendError when the search did not complete."""
    currency = _cur(currency)
    for (_, _, d0), (_, _, d1) in zip(legs, legs[1:]):
        check_dates(d0, d1)
    check_dates(legs[0][2])
    segs = [FlightSegment(departure_airport=_apts(d), arrival_airport=_apts(a), travel_date=dt) for d, a, dt in legs]
    flt = FlightSearchFilters(
        trip_type=TripType.MULTI_CITY,
        passenger_info=PassengerInfo(adults=adults, children=children),
        flight_segments=segs,
        stops=MaxStops.ANY,
        seat_type=_CABIN.get(cabin, SeatType.ECONOMY),
        sort_by=SortBy.CHEAPEST,
        show_all_results=True,
    )
    err = None
    for i in range(retries):
        throttle()  # same process-wide pacing as flight_prices: rapid Google hits return empty
        try:
            res = SearchFlights().search(flt, currency=currency)
            if res:
                return res
            err = None
        except SearchBackendError as e:
            err = e
        except Exception as e:
            err = SearchUnavailable(e)
        if err:
            print("  retry:", str(err)[:100], file=sys.stderr)
            if not getattr(err, "retryable", True):
                break  # a request error will fail identically on every retry
        if i < retries - 1:
            backoff(i)  # jittered exponential instead of a fixed 5 s sleep
    if err:
        raise err
    return None


def itineraries(legs, currency=None, **party):
    """Return [(total_price, [FlightResult per leg]), ...] sorted cheapest-first.

    KEY: each result item is a tuple of FlightResult (one per leg); the itinerary
    TOTAL price is reported on each leg's .price field (same value) — read it from
    the first leg. Filter out price-less entries.
    """
    currency = _cur(currency)
    res = multicity(legs, currency=currency, **party)
    if not res:
        return []
    out = []
    for item in res:
        lrs = list(item)
        prices = [lr.price for lr in lrs if lr.price is not None]
        if not prices:
            continue
        out.append((prices[0], lrs))
    out.sort(key=lambda x: x[0])
    return out


def _hm(minutes):
    if minutes is None:
        return "?"
    h, m = divmod(int(minutes), 60)
    return f"{h}h{m:02d}m"


def _row_json(r, dep, arr, date):
    """Compact JSON form of one flight_prices row for a separate-ticket leg."""
    return {
        "from": dep, "to": arr, "date": date, "price": r.get("price"),
        "airlines": r.get("airlines"), "stops": r.get("stops"),
        "dur_min": r.get("dur_min"), "depart": r.get("depart"), "arrive": r.get("arrive"),
        "plus_days": r.get("plus_days"),
        "flight_numbers": r.get("flight_numbers") or [],
        "self_transfer": bool(r.get("self_transfer")),
        "book_url": r.get("book_url"), "flight_url": r.get("flight_url"),
    }


def separate_itineraries(legs, currency=None, *, adults=1, children=0, cabin="economy",
                         per_leg=3, top=6):
    """Price each leg independently on the public results page and sum the cheapest options.

    Returns [(total, [leg_dict, ...]), ...]. This is explicitly NOT one-ticket pricing; callers
    must show the separate-ticket warning. Raises SearchBackendError if a leg could not be priced;
    returns [] only when Google answered every leg with no flights.
    """
    from flight_prices import fares
    per_leg_rows = []
    for dep, arr, date in legs:
        rows = fares(dep, arr, date, currency=currency, adults=adults, children=children, cabin=cabin)
        if not rows:
            return []
        per_leg_rows.append(rows[:max(1, int(per_leg))])
    combos = []
    for combo in itertools.product(*per_leg_rows):
        total = round(sum(float(r["price"]) for r in combo), 2)
        legs_out = [_row_json(r, dep, arr, date)
                    for r, (dep, arr, date) in zip(combo, legs)]
        combos.append((total, legs_out))
    combos.sort(key=lambda x: x[0])
    seen, out = set(), []
    for total, parts in combos:
        key = tuple(tuple(p.get("flight_numbers") or []) for p in parts)
        if key in seen:
            continue
        seen.add(key)
        out.append((total, parts))
        if len(out) >= top:
            break
    return out


def _leg_str(fr):
    if not fr.legs:
        return "?"
    a = "/".join(sorted({airline_name(l.airline) for l in fr.legs}))
    d0 = fr.legs[0].departure_datetime
    d1 = fr.legs[-1].arrival_datetime
    dep = d0.strftime("%b%d %H:%M")
    arr = d1.strftime("%b%d %H:%M")
    plus = (d1.date() - d0.date()).days
    arr += f"(+{plus})" if plus else ""
    return f"{a} | {dep}->{arr} | {fr.stops}stop {_hm(fr.duration)}"


def _leg_detail(fr):
    """Multi-line detail for one leg: times, flight numbers, layovers, amenities."""
    if not fr.legs:
        return ["?"]
    a = "/".join(sorted({airline_name(l.airline) for l in fr.legs}))
    d0 = fr.legs[0].departure_datetime
    d1 = fr.legs[-1].arrival_datetime
    plus = (d1.date() - d0.date()).days
    arr = d1.strftime("%H:%M") + (f" (+{plus}d)" if plus else "")
    fnums = " ".join(f"{l.airline.name}{l.flight_number}" for l in fr.legs)
    lines = [f"{a} · {fr.stops}stop · {_hm(fr.duration)} · "
             f"{d0.strftime('%b%d %H:%M')} → {arr}  [{fnums}]"]
    lays = getattr(fr, "layovers", None) or []
    if lays:
        segs = []
        for L in lays:
            tag = getattr(L, "city", "") or (L.airport.name if hasattr(L.airport, "name") else str(L.airport))
            extra = []
            if getattr(L, "overnight", False): extra.append("overnight")
            if getattr(L, "change_of_airport", False): extra.append("CHANGE airport")
            segs.append(f"{tag} {_hm(L.duration)}" + (f" ⚠️{','.join(extra)}" if extra else ""))
        lines.append("layover: " + " · ".join(segs))
    if getattr(fr, "self_transfer", False):
        lines.append("⚠️ SELF-TRANSFER (separate tickets, no protected connection)")
    main = max(fr.legs, key=lambda l: l.duration)
    extras = []
    if getattr(main, "aircraft", None): extras.append(main.aircraft)
    lr = getattr(main, "legroom_short", None) or getattr(main, "legroom", None)
    if lr: extras.append(f"legroom {lr}")
    am = getattr(main, "amenities", None)
    if am is not None and getattr(am, "wifi", None) is not None:
        extras.append("wifi" if am.wifi else "no wifi")
    co2 = getattr(fr, "co2_emissions_g", None)
    if co2:
        extras.append(f"{round(co2/1000)}kg CO₂" + (f" ({fr.emissions_tag})" if getattr(fr, "emissions_tag", None) else ""))
    if extras:
        lines.append(" · ".join(extras))
    return lines


def _leg_json(fr):
    legs = fr.legs or []
    return {
        "airlines": "/".join(sorted({airline_name(l.airline) for l in legs})) if legs else "?",
        "stops": fr.stops, "dur_min": fr.duration,
        "depart": legs[0].departure_datetime.isoformat() if legs else None,
        "arrive": legs[-1].arrival_datetime.isoformat() if legs else None,
        "flight_numbers": [f"{l.airline.name.lstrip('_')}{l.flight_number}" for l in legs],
        "self_transfer": bool(getattr(fr, "self_transfer", False)),
    }


BROWSER_ROW_JS = r"""
(() => {
  const seen = new Set(), out = [];
  const leaf = [...document.querySelectorAll('*')].filter(
    e => e.children.length === 0 && e.textContent.trim() === 'entire trip');
  for (const e of leaf) {
    let p = e;
    for (let i = 0; i < 12 && p; i++, p = p.parentElement) {
      if (!p.querySelector) continue;
      const txt = (p.innerText || '').replace(/\s+/g, ' ').trim();
      if (!txt.includes('entire trip')) continue;
      let label = null;
      for (const x of p.querySelectorAll('[role="text"][aria-label]')) {
        const a = x.getAttribute('aria-label') || '';
        if (/^\s*[\d,.]+\s+[A-Za-z]/.test(a) && !/\bof\b/i.test(a) && !/emission|carbon/i.test(a)) {
          label = a; break;
        }
      }
      if (!label) continue;
      if (seen.has(txt)) break;
      seen.add(txt);
      out.push({label, text: txt});
      break;
    }
  }
  return JSON.stringify(out.slice(0, 40));
})()
"""


def browser_itineraries(legs, currency=None, *, adults=1, children=0, cabin="economy",
                        top=6, port=None):
    """Select the cheapest option on each leg of Google's rendered multi-city page.

    The page exposes whole-trip totals on its first-leg rows and advances to the next leg when a
    row is selected. Returns [(total, [leg_dict, ...]), ...] (currently the cheapest complete path).
    """
    import json
    import browser
    import hotel_verify as HV
    from gf_page import multi_page_url

    base, _how, _ver, _note = browser.find()
    port = browser.port_of(base) if port is None else port
    url = multi_page_url(legs, currency=currency, adults=adults, children=children, cabin=cabin)
    tab, sock, cdp = HV._attach(port, fresh=True)
    try:
        cdp("Page.enable", {})
        cdp("Page.navigate", {"url": url})
        ready = HV._wait_for(
            lambda: bool(HV._ev(cdp, "document.body && document.body.innerText.includes('entire trip')")),
            20, 0.4)
        if not ready:
            raise SearchUnavailable(RuntimeError("multi-city page returned no readable results"))
        chosen = []
        for _i in range(len(legs)):
            pick = HV._wait_for(
                lambda: HV._ev(cdp, BROWSER_PICK_JS), 10, 0.4)
            if not pick:
                break
            try:
                row = json.loads(pick)
            except ValueError:
                break
            if row.get("error"):
                break
            chosen.append(row)
            if len(chosen) >= len(legs):
                break
            HV._wait_for(
                lambda: bool(HV._ev(cdp, "document.body && document.body.innerText.includes('entire trip')")),
                10, 0.4)
            time.sleep(0.4)
    finally:
        sock.close()
        HV._close_tab(tab["id"], port)
    if not chosen:
        return []
    total = float(chosen[-1].get("price") or chosen[0].get("price") or 0)
    legs_out = []
    for i, (dep, arr, date) in enumerate(legs):
        txt = chosen[i].get("text") if i < len(chosen) else None
        legs_out.append({"from": dep, "to": arr, "date": date, "summary": txt})
    return [(total, legs_out)]


BROWSER_PICK_JS = r"""
(() => {
  const items = [], seen = new Set();
  const leaf = [...document.querySelectorAll('*')].filter(
    e => e.children.length === 0 && e.textContent.trim() === 'entire trip');
  for (const e of leaf) {
    let p = e;
    for (let i = 0; i < 12 && p; i++, p = p.parentElement) {
      if (!p.querySelector) continue;
      const txt = (p.innerText || '').replace(/\s+/g, ' ').trim();
      if (!txt.includes('entire trip')) continue;
      let label = null;
      for (const x of p.querySelectorAll('[role="text"][aria-label]')) {
        const a = x.getAttribute('aria-label') || '';
        if (/^\s*[\d,.]+\s+[A-Za-z]/.test(a) && !/of/i.test(a) && !/emission|carbon/i.test(a)) {
          label = a; break;
        }
      }
      if (!label) continue;
      if (seen.has(txt)) break;
      seen.add(txt);
      const m = label.match(/^\s*([\d,.]+)/);
      if (!m) break;
      items.push({price: parseFloat(m[1].replace(/,/g, '')), text: txt, p});
      break;
    }
  }
  if (!items.length) return JSON.stringify({error: 'no rows'});
  items.sort((a, b) => a.price - b.price);
  const x = items[0];
  const b = x.p.querySelector('[role="button"]') || x.p;
  b.click();
  return JSON.stringify({price: x.price, text: x.text});
})()
"""


def _row_str(r):
    arr = str(r.get("arrive") or "?")
    if r.get("plus_days"):
        arr += f"(+{r['plus_days']})"
    return (f"{r.get('airlines') or '?'} | {r.get('depart') or '?'}->{arr} | "
            f"{r.get('stops')}stop {_hm(r.get('dur_min'))}")


def _main(argv):
    import argparse
    ap = argparse.ArgumentParser(description="Price a multi-city itinerary via Google Flights.")
    ap.add_argument("legs", nargs="+", help="each leg as DEP:ARR:YYYY-MM-DD")
    ap.add_argument("--mode", choices=("auto", "one-ticket", "separate"), default="auto",
                    help="auto: try one ticket, fall back to per-leg public page; "
                         "one-ticket: require one PNR; separate: price each leg independently")
    ap.add_argument("--currency", default=None, help="default: your settings (settings.py)")
    ap.add_argument("--adults", type=int, default=None, help="default: your settings")
    ap.add_argument("--children", type=int, default=None, help="default: your settings")
    ap.add_argument("--cabin", default=None, choices=list(_CABIN), help="default: your settings")
    ap.add_argument("--top", type=int, default=6)
    ap.add_argument("--leg1-from-hour", type=int, default=None,
                    help="only show itineraries whose leg-1 departs at/after this local hour")
    ap.add_argument("--detail", action="store_true",
                    help="show times, layovers, co2, legroom, wifi per leg")
    ap.add_argument("--json", action="store_true", help="machine-readable output on stdout")
    a = __import__("settings").fill_party(ap.parse_args(argv))
    a.currency = _cur(a.currency)
    legs = []
    for s in a.legs:
        parts = s.split(":")
        if len(parts) != 3:
            raise InputError(f"bad leg {s!r}: expected DEP:ARR:YYYY-MM-DD")
        legs.append((parts[0].strip().upper(), parts[1].strip().upper(), parts[2].strip()))
    ticket_mode = "one_ticket"
    ticket_source = None
    native_error = None
    browser_error = None
    its = []
    if a.mode in ("auto", "one-ticket"):
        try:
            kw = {"retries": 1} if a.mode == "auto" else {}
            its = itineraries(legs, currency=a.currency, adults=a.adults,
                              children=a.children, cabin=a.cabin, **kw)
            if its:
                ticket_source = "native_rpc"
        except (SearchBackendError, SearchUnavailable) as e:
            native_error = e
    if not its and a.mode in ("auto", "one-ticket"):
        try:
            its = browser_itineraries(legs, currency=a.currency, adults=a.adults,
                                      children=a.children, cabin=a.cabin, top=a.top)
            if its:
                ticket_source = "browser_page"
        except Exception as e:
            browser_error = e
        if not its and a.mode == "one-ticket":
            raise (native_error or browser_error or SearchUnavailable(RuntimeError(
                "multi-city page returned no results")))
    if a.mode in ("auto", "separate") and not its:
        ticket_mode = "separate_tickets"
        ticket_source = "separate_legs"
        its = separate_itineraries(legs, currency=a.currency, adults=a.adults,
                                   children=a.children, cabin=a.cabin, top=a.top)
        if not its and native_error is not None:
            raise native_error

    def _payload(rows):
        return {"legs": [" -> ".join(x) for x in legs], "currency": a.currency,
                "adults": a.adults, "children": a.children, "cabin": a.cabin,
                "mode": ticket_mode, "source": ticket_source,
                "warning": SEPARATE_WARNING if ticket_mode == "separate_tickets" else None,
                "one_ticket_error": str(native_error)[:200] if native_error else None,
                "browser_error": str(browser_error)[:200] if browser_error else None,
                "itineraries": [{"total": t,
                                 "legs": ([_leg_json(lr) for lr in lrs]
                                          if ticket_source == "native_rpc" else lrs)}
                                for t, lrs in rows[:a.top]]}

    if not its:
        if a.json:
            import json
            print(json.dumps(_payload([]), ensure_ascii=False))
        else:
            print("No fares (thin route or rate-limited; retry).")
        return 1
    if a.leg1_from_hour is not None:
        def _dep_hour(lr):
            if isinstance(lr, dict):
                try:
                    return int(str(lr.get("depart") or "0").split(":")[0])
                except ValueError:
                    return None
            return lr.legs[0].departure_datetime.hour if lr.legs else None
        its = [(t, lrs) for t, lrs in its
               if _dep_hour(lrs[0]) is not None and _dep_hour(lrs[0]) >= a.leg1_from_hour]
        if not its:
            if a.json:
                import json
                print(json.dumps(_payload([]), ensure_ascii=False))
            else:
                print(f"No itineraries with leg-1 dep >= {a.leg1_from_hour}:00")
            return 1
    if a.json:
        import json
        print(json.dumps(_payload(its), ensure_ascii=False))
        return 0
    label = " + ".join(f"{d}->{ar} {dt}" for d, ar, dt in legs)
    who = f"{a.adults} adult(s)" + (f" + {a.children} child(ren)" if a.children else "")
    print(f"MULTI-CITY {label}  ({a.currency}, {who}, {a.cabin})\n")
    if ticket_mode == "separate_tickets":
        print(SEPARATE_WARNING + "\n")
    elif ticket_source == "browser_page":
        print("Google's rendered multi-city page shows the whole-trip total; the first-leg "
              "option is shown below (open the page to see every leg).\n")
    for total, lrs in its[:a.top]:
        print(f"{a.currency} {int(total)} TOTAL")
        for i, lr in enumerate(lrs, 1):
            if ticket_source == "separate_legs":
                print(f"    leg{i}: {_row_str(lr)}")
            elif ticket_source == "browser_page":
                if i == 1:
                    print(f"    leg{i}: {lr.get('summary') or '?'}")
                else:
                    print(f"    leg{i}: {lr.get('from')}->{lr.get('to')} {lr.get('date')} "
                          "(choose on Google)")
            elif a.detail:
                dl = _leg_detail(lr)
                print(f"    leg{i}: {dl[0]}")
                for extra in dl[1:]:
                    print(f"          {extra}")
            else:
                print(f"    leg{i}: {_leg_str(lr)}")
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(run_cli(_main))
