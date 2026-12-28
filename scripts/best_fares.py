#!/usr/bin/env python
"""best_fares.py - one flight search across Google (fli) and Wego, merged by flight number.

DEFAULT = AIRLINE-DIRECT FARES ONLY. Google Flights, plus the fares that Wego finds on the
airlines' own websites (Wego also finds airline-sold connections that Google does not list,
often as separate tickets: those get a SELF-TRANSFER warning). Travel agencies are hidden:
in a test on 12 Dec 2026, three of four "cheapest" fares came from agencies, one of which
has many reports of raising the price after payment. A fare from the airline is a price the
traveller can trust and change or refund with the airline.

--agencies (or settings direct_only=no) adds agency fares: Kiwi.com, Skiplagged, and agencies
on Wego, each row labelled (sellers.py). Kiwi is still used without --agencies for
information only: --bags (bag fee per flight) and --flex (cheapest nearby day).

Google faults are handled: if Google errors or falls back to its thin results
page, the other sources still answer and the output says so (never "no fares").

CLI (one-way or return; all prices are TOTALS for the whole party):
    python best_fares.py JFK LHR 2027-03-10
    python best_fares.py JFK LHR 2027-03-10 2027-03-17 --adults 2 --children 1
    python best_fares.py FRA BKK 2027-04-14 --cabin business --max-stops 1 --sort duration
    python best_fares.py LHR BCN 2027-04-14 --bags 1          # + Kiwi bag fee per flight
    python best_fares.py JFK LHR 2027-03-10 --no-self-transfer --airlines BA,VS
    python best_fares.py JFK LHR 2027-03-10 --agencies       # also travel agencies (labelled)
    python best_fares.py JFK LHR 2027-03-10 --depart-after 8 --depart-before 20 --json
Defaults (currency, country, party, cabin, bags, airline-direct, sources) come from settings.py:
    python settings.py init      # once; or FTP_CURRENCY=EUR FTP_COUNTRY=DE for one run
Library:
    from best_fares import best_fares
    r = best_fares("JFK", "LHR", "2027-03-10", currency="USD")   # {"rows": [...], "sources": {...}}
"""
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import settings as S  # noqa: E402
from _common import fix_path, SearchBackendError, airports, check_dates, check_party, run_cli  # noqa: E402

fix_path()

from _mcp import flight_key  # noqa: E402
from sellers import badge, first_party, legend  # noqa: E402

SELF_TRANSFER_WARNING = ("SELF-TRANSFER = separate tickets: a missed connection is NOT protected, and the "
                         "traveller re-checks bags and may pass immigration at the hub.")
SEP = "|"  # separates outbound from return flight numbers in a key


def _google(dep, arr, date, ret, o):
    from flight_prices import fares
    rows = fares(dep, arr, date, ret=ret, currency=o["currency"], cache_ttl=o["cache_ttl"],
                 adults=o["adults"], children=o["children"], cabin=o["cabin"])
    out = []
    for r in rows:
        ob = r.get("outbound") or r
        rb = r.get("return")
        key = tuple(flight_key(x) for x in ob["flight_numbers"])
        if rb:
            key += (SEP,) + tuple(flight_key(x) for x in rb["flight_numbers"])
        out.append({"key": key, "total": float(r["price"]),
                    "stops": max(ob["stops"], rb["stops"] if rb else 0), "depart": ob["depart"],
                    "arrive": ob["arrive"], "plus_days": ob["plus_days"], "dur_min": r["dur_min"],
                    "to": ob.get("arrival_code"), "airline": ob["airlines"],
                    "self_transfer": bool(ob.get("self_transfer") or (rb or {}).get("self_transfer")),
                    "book_url": r.get("flight_url") or r["book_url"], "page": r.get("source") == "page",
                    "page_note": r.get("page_note"), "direct": True})
    return out


def _skiplagged(dep, arr, date, ret, o):
    from skiplagged import sk_flights
    r = sk_flights(dep, arr, date, ret, currency=o["currency"], limit=100, hidden=False,
                   adults=o["adults"], children=o["children"], fare_class=o["cabin"])
    out = []
    for x in r["rows"]:
        trip = (x.get("id") or "").split("trip=")[-1]
        dirs = [tuple(flight_key(s) for s in d.split("-") if s) for d in trip.split(",")]
        key = dirs[0] + ((SEP,) + dirs[1] if len(dirs) > 1 else ())
        if ret and len(dirs) == 1:
            key += (SEP, "?")  # priceBasis "from": airline round trip, return picked on Skiplagged; never merge
        rt = x.get("return") or {}
        al = x.get("airlines")
        out.append({"key": key, "total": float(x["price"]),
                    "stops": max(x["stops"] or 0, rt.get("stops") or 0), "depart": x["depart"],
                    "arrive": x["arrive"], "plus_days": x["plus_days"], "dur_min": None, "to": x["to"],
                    "airline": "/".join(al) if isinstance(al, list) else al,
                    "self_transfer": x["kind"] == "interline", "book_url": x["book_url"],
                    "direct": None})
    return out


def _wego(dep, arr, date, ret, o):
    from wego import wego_flights
    r = wego_flights(dep, arr, date, ret, currency=o["currency"], site=o["site"], adults=o["adults"],
                     children=o["children"], cabin=o["cabin"], direct_only=o["direct_only"],
                     budget_s=o.get("wego_budget"), cache_ttl=o["cache_ttl"])
    o["_wego_partial"] = bool(r.get("partial"))
    return [{**x, "self_transfer": None, "direct": first_party(x["seller_info"])} for x in r["rows"]]


def norm_key(key):
    """Collapse a repeated flight number (one flight with a stop: Google lists 'TR867 TR867', Kiwi 'TR867')."""
    out = []
    for k in key:
        if not (out and k == out[-1] and k not in (SEP, "?")):
            out.append(k)
    return tuple(out)


def _kiwi(dep, arr, date, ret, o):
    from kiwi import kiwi_flights
    kw = dict(currency=o["currency"], adults=o["adults"], children=o["children"], cabin=o["cabin"])
    # no bags here: keeps prices comparable; bag_fees() adds the fee
    # Both searches are independent: run them together (McpClient paces the starts, and the two
    # round-trips overlap instead of adding up).
    def protected():
        # Kiwi rows carry no self-transfer flag. A second search with self-transfer OFF tells us which
        # itineraries are protected (one ticket / airline-protected); anything only in the first is
        # separate tickets.
        try:
            return kiwi_flights(dep, arr, date, ret, self_transfer=False, **kw)
        except Exception:
            return None

    with ThreadPoolExecutor(max_workers=2) as ex:
        f_prot = ex.submit(protected)
        rows = kiwi_flights(dep, arr, date, ret, **kw)
        prot_rows = f_prot.result()
    protected = {r["key"] for r in prot_rows or []}
    # The protected search returns only 15 rows (cheapest first). A row missing from it is separate
    # tickets only if it costs no more than the dearest protected row returned; dearer rows may simply
    # have been cut off, so they stay "unknown" (None).
    ceiling = max((r["price"] for r in prot_rows), default=None) if prot_rows else None
    out = []
    for x in rows:
        dirs = " ".join(x["key"]).split(SEP)
        multi = any(len({k[:2] for k in d.split()}) > 1 for d in dirs)
        if prot_rows is None:
            st = None
        elif x["key"] in protected:
            st = False
        else:
            st = True if ceiling is None or x["price"] <= ceiling else None
        out.append({**x, "self_transfer": st, "kiwi_multi": multi and st is None, "direct": False})
    return out


def _keep(r, arr, o):
    """Post-filters every source shares (Google/Skiplagged/Wego each filter differently server-side)."""
    if r.get("to") and r["to"].upper() not in airports(arr):
        return False  # landed elsewhere (hidden-city remnant or other airport)
    if r.get("ground") and not o.get("ground"):
        return False  # bus/train sold as a "flight" by Wego (e.g. Flixbus); --ground keeps them
    if o["max_stops"] is not None and (r.get("stops") or 0) > o["max_stops"]:
        return False
    if o["max_hours"] and r.get("dur_min") and r["dur_min"] > o["max_hours"] * 60:
        return False
    if o["no_self_transfer"] and r.get("self_transfer"):
        return False
    if o["direct_only"] and r.get("direct") is not True:
        return False  # agency, or a seller we cannot name (Skiplagged): not airline-direct
    if o["airlines"]:
        codes = [k[:2] for k in r["key"] if k not in (SEP, "?")]
        if not all(c in o["airlines"] for c in codes):
            return False
    if o["depart_after"] is not None or o["depart_before"] is not None:
        h = _depart_hour(r.get("depart"))
        if h is None:
            return True  # time unknown: cannot filter it out
        if o["depart_after"] is not None and h < o["depart_after"]:
            return False
        if o["depart_before"] is not None and h >= o["depart_before"]:
            return False
    return True


def _depart_hour(value):
    """Hour 0-23 from '08:30' or an ISO datetime ('2027-03-10T08:30:00'); None when unreadable.
    Slicing the first two characters of an ISO string read the YEAR (20) as the hour."""
    import re as _re
    m = _re.search(r"(?:^|[T\s])([01]?\d|2[0-3]):[0-5]\d", str(value or ""))
    return int(m.group(1)) if m else None


def best_fares(dep, arr, date, ret=None, *, currency=None, site=None, adults=None, children=None,
               cabin=None, wego=None, skiplagged=None, bags=None, cache_ttl=3600, max_hours=None,
               max_stops=None, no_self_transfer=None, direct_only=None, airlines=None,
               depart_after=None, depart_before=None, sort="price", ground=False, kiwi=None, wego_budget=None):
    """Any argument left as None takes the user's setting (settings.py)."""
    st = S.load()
    currency = S.cur(currency)
    adults = st["adults"] if adults is None else adults
    children = st["children"] if children is None else children
    check_dates(date, ret)
    check_party(adults, children)
    airports(dep), airports(arr)  # malformed codes fail here, once, not once per source
    cabin = cabin or st["cabin"]
    bags = st["checked_bags"] if bags is None else bags
    max_stops = st["max_stops"] if max_stops is None else max_stops
    no_self_transfer = st["no_self_transfer"] if no_self_transfer is None else no_self_transfer
    direct_only = st["direct_only"] if direct_only is None else direct_only
    wego = S.source_on("wego") if wego is None else wego
    skiplagged = S.source_on("skiplagged") if skiplagged is None else skiplagged
    o = dict(currency=currency, site=(site or st["country"]).upper(), adults=adults,
             children=children, cabin=cabin, cache_ttl=cache_ttl, direct_only=direct_only,
             max_stops=max_stops, max_hours=max_hours, no_self_transfer=no_self_transfer,
             airlines=[a.strip().upper() for a in airlines.split(",")] if isinstance(airlines, str) else airlines,
             depart_after=depart_after, depart_before=depart_before, ground=ground, wego_budget=wego_budget or None)
    o["bags"] = bags
    pax = adults + children
    jobs = {"google": _google}
    if kiwi is None:
        kiwi = S.source_on("kiwi")
    if kiwi and not direct_only:  # Kiwi.com and Skiplagged sell as agencies: only with --agencies
        jobs["kiwi"] = _kiwi
    if skiplagged and not direct_only:
        jobs["skiplagged"] = _skiplagged
    if wego:
        jobs["wego"] = _wego
    status, results = {}, {}
    with ThreadPoolExecutor(max_workers=len(jobs) + 2) as ex:
        def _timed(fn, *args, **kw):
            t0 = time.time()
            return fn(*args, **kw), round(time.time() - t0, 1)
        futs = {name: (ex.submit(_timed, f, dep, arr, date, ret, o), None) for name, f in jobs.items()}
        kfut = None
        if bags:
            from kiwi import bag_fees
            kfut = ex.submit(_timed, bag_fees, dep, arr, date, ret, bags=bags, currency=currency, adults=adults,
                             children=children, cabin=cabin)
        for name, (fut, t0) in futs.items():
            try:
                results[name], secs = fut.result(timeout=240)
                note = "ok"
                if name == "google" and any(r.get("page") for r in results[name]):
                    note = "partial: Google RPC faulted, read its thin results page"
                    if results[name][0].get("page_note"):
                        note += "; " + results[name][0]["page_note"]
                if name == "wego" and o.get("_wego_partial"):
                    note = "wego partial: stopped before Wego finished (budget or results stable), cheaper sellers may be missing"
                hidden = sum(not r.get("direct") for r in results[name]) if name == "wego" and direct_only else 0
                if hidden:
                    note = ("" if note == "ok" else note + "; ") + \
                        f"{hidden} travel-agency fares hidden (--agencies shows them)"
                status[name] = {"ok": True, "rows": len(results[name]), "note": note,
                                "secs": secs}
            except SearchBackendError as e:
                status[name] = {"ok": False, "fault": True, "error": str(e)[:200]}
            except ModuleNotFoundError as e:
                status[name] = {"ok": False, "error": f"{e}: run  pip install -r requirements.txt"[:200]}
            except Exception as e:  # one source down must not sink the answer
                status[name] = {"ok": False, "error": f"{type(e).__name__}: {e}"[:200]}
        fees = {}
        if kfut is not None:
            try:
                fees, secs = kfut.result(timeout=240)
                status["kiwi_bags"] = {"ok": True, "flights": len(fees), "secs": secs, "note": "bag fees"}
            except Exception as e:
                status["kiwi_bags"] = {"ok": False, "error": f"{type(e).__name__}: {e}"[:200]}

    merged = {}
    for src in ("google", "kiwi", "skiplagged", "wego"):  # Google first: its details win on ties
        for r in results.get(src, []):
            if not _keep(r, arr, o):
                continue
            r = {**r, "key": norm_key(r["key"])}
            m = merged.setdefault(r["key"], {"key": r["key"], "prices": {}, "links": {}, **{
                k: r.get(k) for k in ("stops", "depart", "arrive", "plus_days", "dur_min", "airline", "from", "ground")}})
            if m.get("dur_min") is None and r.get("dur_min"):
                m["dur_min"] = r["dur_min"]
            if src not in m["prices"] or r["total"] < m["prices"][src]:
                m["prices"][src] = r["total"]
                m["links"][src] = r.get("book_url")
                if src == "wego":
                    m["wego_seller"] = r["seller_info"]
            if r.get("self_transfer"):
                m["self_transfer"] = True
            if src == "kiwi":
                m["kiwi_multi"] = r.get("kiwi_multi")
    # Skiplagged names only the outbound of a return trip ("| ?"). If exactly ONE fully named
    # itinerary (Google/Kiwi/Wego) shares that outbound, show it beside the Skiplagged price as a
    # pointer -- never merge: the Skiplagged return flight may differ.
    for k, m in list(merged.items()):
        if k[-1:] == ("?",):
            ob = k[:k.index(SEP)]
            twins = [kk for kk in merged if kk[-1:] != ("?",) and SEP in kk and kk[:kk.index(SEP)] == ob]
            m["return_candidates"] = len(twins)
            if len(twins) == 1:
                m["likely_return"] = " ".join(twins[0][len(ob) + 1:])
    fees_n = {norm_key(k): v for k, v in fees.items()}
    rows = []
    for m in merged.values():
        src, price = min(m["prices"].items(), key=lambda kv: kv[1])
        safe = [(p, s) for s, p in m["prices"].items()
                if s == "google" or (s == "wego" and first_party(m["wego_seller"]))]
        directions = [d for d in " ".join(k for k in m["key"] if k != "?").split(SEP)]
        multi = any(len({k[:2] for k in d.split()}) > 1 for d in directions)
        m.update(best=price, best_source=src, per_person=round(price / pax, 2), google=m["prices"].get("google"),
                 direct_best=min(safe) if safe else None,
                 self_transfer=bool(m.get("self_transfer")),
                 maybe_self_transfer=not m.get("self_transfer") and multi and "google" not in m["prices"])
        if src == "kiwi" and m.get("kiwi_multi"):
            m["maybe_self_transfer"] = True
        if fees_n.get(m["key"]):
            m["bag_fee"] = fees_n[m["key"]]["fee"]
        if no_self_transfer and (m["self_transfer"] or m["maybe_self_transfer"]):
            continue  # "protected itineraries only" also excludes the ones that are probably separate tickets
        rows.append(m)
    if sort == "duration":
        rows.sort(key=lambda m: (m["dur_min"] or 10 ** 6, m["best"]))
    else:
        rows.sort(key=lambda m: m["best"])
    direct_rows = [m for m in rows if m["direct_best"]]
    cheapest_direct = min(direct_rows, key=lambda m: m["direct_best"][0]) if direct_rows else None
    return {"route": f"{dep}->{arr}", "date": date, "ret": ret, "currency": currency, "pax": pax,
            "adults": adults, "children": children, "cabin": cabin, "rows": rows, "sources": status,
            "bags": bags, "cheapest_direct": cheapest_direct, "direct_only": bool(direct_only)}


def cheapest_days(dep, arr, date, ret=None, *, flex=3, currency=None, adults=1, children=0, cabin=None):
    """Cheapest departure days within +/- flex, from TWO cheap calls in parallel:
    Kiwi (one search across the window, whole party, exact) and Skiplagged's calendar
    (1 adult, one-way only). A return trip keeps the trip length.
    Returns [(date, ret_date, price, source), ...] cheapest first, one row per day."""
    from datetime import date as _d, timedelta
    from kiwi import kiwi_flights
    currency = S.cur(currency)
    check_dates(date, ret)
    flex = abs(flex)
    d0 = _d.fromisoformat(date)
    days = {(d0 + timedelta(days=i)).isoformat() for i in range(-flex, flex + 1)}
    nights = (_d.fromisoformat(ret) - d0).days if ret else None
    out = {}

    def kiwi_days():
        # Kiwi's nights_in_dst window is inclusive of the arrival day: asking for 7 returns 8-day
        # pairs, so pass one less to keep the requested trip length.
        rows = kiwi_flights(dep, arr, date, None, currency=currency, adults=adults, children=children, cabin=cabin,
                            flex=min(flex, 10), nights=max(0, nights - 1) if nights is not None else None)
        res = []
        for r in rows:
            if ret and r["ret_date"] and (_d.fromisoformat(r["ret_date"]) - _d.fromisoformat(r["date"])).days != nights:
                continue
            res.append((r["date"], r["ret_date"], r["price"], "kiwi"))
        return res

    def sk_days():
        if ret or children or adults != 1:
            return []  # the calendar is one-way, one adult: not comparable to a party total
        from skiplagged import sk_calendar
        return [(d, None, p, "skiplagged") for d, _, p in sk_calendar(dep, arr, date, currency=currency)["points"]]

    errors = []
    with ThreadPoolExecutor(max_workers=2) as ex:
        for name, fut in (("kiwi", ex.submit(kiwi_days)), ("skiplagged", ex.submit(sk_days))):
            try:
                for d, rd, p, src in fut.result(timeout=120):
                    if d in days and (d not in out or p < out[d][2]):
                        out[d] = (d, rd, p, src)
            except Exception as e:
                errors.append(f"{name}: {type(e).__name__}: {str(e)[:100]}")
    cheapest_days.errors = errors
    # ties: the asked-for date first, then the nearest day
    return sorted(out.values(), key=lambda x: (x[2], abs((_d.fromisoformat(x[0]) - d0).days)))


def _main(argv):
    import argparse
    ap = argparse.ArgumentParser(description="Airline-direct fares from Google + Wego, merged by flight "
                                             "(--agencies adds Kiwi, Skiplagged and agencies on Wego).")
    ap.add_argument("dep"); ap.add_argument("arr"); ap.add_argument("date")
    ap.add_argument("ret", nargs="?", default=None, help="return date (round trip)")
    ap.add_argument("--currency", default=None, help="default: your settings")
    ap.add_argument("--site", "--country", dest="site", default=None, help="your own country (market); default: settings")
    ap.add_argument("--adults", type=int, default=None); ap.add_argument("--children", type=int, default=None)
    ap.add_argument("--cabin", default=None, choices=["economy", "premium", "business", "first"])
    ap.add_argument("--max-stops", type=int, default=None); ap.add_argument("--max-hours", type=int, default=None)
    ap.add_argument("--airlines", default=None, help="only these carriers on every flight, e.g. SQ,TR")
    ap.add_argument("--depart-after", type=int, default=None, help="outbound hour 0-23")
    ap.add_argument("--depart-before", type=int, default=None, help="outbound hour 1-24")
    ap.add_argument("--no-self-transfer", action="store_true", default=None, help="protected (single-ticket) itineraries only")
    ap.add_argument("--direct-only", "--trusted-only", dest="direct_only", action="store_true", default=None,
                    help="airline-direct fares only (the default)")
    ap.add_argument("--agencies", action="store_true",
                    help="also show travel-agency fares (Kiwi.com, Skiplagged, agencies on Wego), labelled")
    ap.add_argument("--sort", default="price", choices=["price", "duration"])
    ap.add_argument("--no-wego", action="store_true", help="skip Wego (~25 s faster)")
    ap.add_argument("--wego-budget", type=float, default=0, help="quick mode: use Wego's partial results after N s (default 0 = wait for the full search; 20 s measured 18 Dec 2026: ~25 s faster but missed fares up to 11 cheaper)")
    ap.add_argument("--ground", action="store_true", help="keep bus/train options Wego mixes in")
    ap.add_argument("--no-skiplagged", action="store_true")
    ap.add_argument("--flex", type=int, default=0, help="find the cheapest day within +/- N days, then search it")
    ap.add_argument("--no-kiwi", action="store_true", help="skip Kiwi (exact child prices, named return legs)")
    ap.add_argument("--bags", type=int, default=None, help="checked bags per adult: adds Kiwi's fee (one-way or return)")
    ap.add_argument("--no-cache", action="store_true", help="fresh Google fare (always use for watches)")
    ap.add_argument("--top", type=int, default=12); ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.depart_after is not None and not 0 <= a.depart_after <= 23:
        ap.error(f"--depart-after must be an hour 0-23, got {a.depart_after}")
    if a.depart_before is not None and not 1 <= a.depart_before <= 24:
        ap.error(f"--depart-before must be an hour 1-24, got {a.depart_before}")
    if a.depart_after is not None and a.depart_before is not None and a.depart_after >= a.depart_before:
        ap.error("--depart-after must be earlier than --depart-before")
    if a.max_hours is not None and a.max_hours <= 0:
        ap.error(f"--max-hours must be more than 0, got {a.max_hours}")
    if a.top < 1:
        ap.error(f"--top must be 1 or more, got {a.top}")
    flex_days = None
    if a.flex:
        say = (lambda *x: print(*x, file=sys.stderr)) if a.json else print  # stdout stays valid JSON
        st = S.load()
        ad = st["adults"] if a.adults is None else a.adults
        ch = st["children"] if a.children is None else a.children
        cal = cheapest_days(a.dep, a.arr, a.date, a.ret, flex=a.flex, currency=a.currency, adults=ad, children=ch,
                            cabin=a.cabin)
        flex_days = [{"date": d, "ret": rd, "price": p, "source": src} for d, rd, p, src in cal]
        if not cal:
            say("Flex scan found no prices; searching the given date only. "
                  + "; ".join(getattr(cheapest_days, "errors", [])))
        else:
            cur = S.cur(a.currency)
            say(f"Cheapest days within +/-{a.flex} of {a.date} (indicative: Kiwi whole-party prices, "
                  f"Skiplagged 1-adult calendar; {cur}):")
            for d, rd, p, src in cal[:7]:
                say(f"  {d}{' -> ' + rd if rd else ''}  {p:>8.0f}  {src}" + ("   <- searching this day" if (d, rd) == cal[0][:2] else ""))
            a.date, a.ret = cal[0][0], cal[0][1] or a.ret
            say()
    r = best_fares(a.dep, a.arr, a.date, a.ret, currency=a.currency, site=a.site, adults=a.adults,
                   children=a.children, cabin=a.cabin, wego=False if a.no_wego else None, skiplagged=False if a.no_skiplagged else None,
                   bags=a.bags, cache_ttl=0 if a.no_cache else 3600, max_hours=a.max_hours,
                   max_stops=a.max_stops, no_self_transfer=a.no_self_transfer,
                   direct_only=False if a.agencies else a.direct_only,
                   airlines=a.airlines, depart_after=a.depart_after, depart_before=a.depart_before, sort=a.sort,
                   ground=a.ground, kiwi=False if a.no_kiwi else None, wego_budget=a.wego_budget)
    failed = [n for n, s in r["sources"].items() if not s["ok"] and n != "kiwi_bags"]
    code = 0 if r["rows"] else 2 if failed else 1  # 2: nothing found, but the search was not complete
    if a.json:
        extra = {"flex_days": flex_days} if flex_days is not None else {}
        print(json.dumps({**r, **extra, "rows": r["rows"][:a.top]}, ensure_ascii=False, default=list)); return code
    cur, pax = r["currency"], r["pax"]
    party = f"{r['adults']} adult{'s' if r['adults'] > 1 else ''}" + (f" + {r['children']} child" if r["children"] else "")
    print(f"{r['route']} {a.date}{' / ' + a.ret if a.ret else ' one-way'}  ({cur} total for {party}, {r['cabin']}, "
          f"sorted by {a.sort})")
    for name, s in r["sources"].items():
        if s["ok"]:
            print(f"  {name:10} ok   {s.get('rows', s.get('flights'))} rows  {s.get('secs', '')}s  "
                  f"{'' if s.get('note') == 'ok' else s.get('note', '')}")
        else:
            print(f"  {name:10} {'FAULT' if s.get('fault') else 'FAIL '} {s['error'][:110]}")
    if not r["rows"]:
        print((f"No rows, and {', '.join(failed)} failed: the search is not complete. " if failed else
               "No rows from any source after filters. ")
              + "This is NOT proof the route is empty: relax the filters or re-run later."); return code
    w = max(18, min(40, max(len(" ".join(m["key"])) for m in r["rows"][:a.top])))
    cols = [s for s in ("google", "kiwi", "skiplagged", "wego") if s in r["sources"]]
    head = {"google": "GOOGLE", "kiwi": "KIWI", "skiplagged": "SKIP", "wego": "WEGO"}
    print(f"\n{'#':>2} {'BEST':>7} {'FROM':10} " + " ".join(f"{head[s]:>7}" for s in cols)
          + f"  {'FLIGHTS':{w}} {'TIMES':14} STOP  NOTE")
    for i, m in enumerate(r["rows"][:a.top], 1):
        p = m["prices"]
        f = lambda s: f"{p[s]:>7.0f}" if s in p else f"{'-':>7}"
        times = f"{m['depart']}-{m['arrive']}" + (f"+{m['plus_days']}" if m.get("plus_days") else "")
        note = []
        if m["self_transfer"]:
            note.append("SELF-TRANSFER")
        elif m["maybe_self_transfer"]:
            note.append("SELF-TRANSFER?")
        if m.get("from") and m["from"].upper() not in a.dep.upper().split(","):
            note.append(f"FROM {m['from']}")
        if m.get("ground"):
            note.append("BUS/TRAIN")
        if m["best_source"] == "wego":
            note.append(badge(m["wego_seller"]))
        elif m["best_source"] == "kiwi":
            note.append("Kiwi.com (agency)")
        if "bag_fee" in m:
            note.append(f"+{m['bag_fee']:.0f} bags")
        if m["best_source"] == "wego" and r["children"]:
            note.append("child total est.")
        if m.get("likely_return"):
            note.append(f"return likely {m['likely_return']}")
        print(f"{i:>2} {m['best']:>7.0f} {m['best_source']:10} " + " ".join(f(s) for s in cols) + "  " +
              f"{' '.join(m['key']):{w}} {times:14} {m['stops'] if m['stops'] is not None else '?':>4}  {', '.join(note)}")
    top, safe = r["rows"][0], r["cheapest_direct"]
    print(f"\ncheapest: {cur} {top['best']:.0f}" + (f" ({cur} {top['per_person']:.0f} pp)" if pax > 1 else "")
          + f" via {top['best_source']}: {top['links'].get(top['best_source'])}")
    if safe and (safe is not top or safe["direct_best"][1] != top["best_source"]):
        p, s = safe["direct_best"]
        who = "Google booking page (pick the airline there)" if s == "google" else badge(safe["wego_seller"])
        print(f"cheapest airline-direct: {cur} {p:.0f} (+{p - top['best']:.0f}) "
              f"{' '.join(safe['key'])} via {who}: {safe['links'][s]}")
    if any(m["self_transfer"] or m["maybe_self_transfer"] for m in r["rows"][:a.top]):
        print("⚠️ " + SELF_TRANSFER_WARNING + " '?' = inferred (several carriers, not on Google). "
              "--no-self-transfer hides them.")
    if r["direct_only"]:
        print("Airline-direct fares only: Google's price (pick the airline on its booking page) and the "
              "airlines' own sites on Wego. --agencies adds travel agencies.")
    elif any(m["best_source"] in ("wego", "kiwi", "skiplagged") for m in r["rows"][:a.top]):
        print("ℹ️ " + legend())
    if any(m["best_source"] == "wego" for m in r["rows"][:a.top]):
        print("ℹ️ Wego rows carry no baggage data: check the bag allowance on the airline's site.")
    if a.bags and not r["sources"].get("kiwi_bags", {}).get("ok"):
        print("⚠️ Bag fees unavailable (Kiwi failed): prices EXCLUDE checked bags.")
    elif a.bags:
        print("Bag fee = Kiwi's price with bags minus without, for the whole party and both directions; "
              "blank = Kiwi does not sell that flight.")
    if r["children"] and any(m["best_source"] == "wego" for m in r["rows"][:a.top]):
        print("ℹ️ 'child total est.' = Wego quotes one per-person price; Google and Kiwi totals price children exactly.")
    if any("?" in m["key"] for m in r["rows"][:a.top]):
        print("ℹ️ '| ?' = Skiplagged 'from' price: the airline's own round trip starting at this price; you pick "
              "the return flight on the Skiplagged page. 'return likely X' = the only fully named itinerary "
              "with that outbound in this search.")
    return 0


if __name__ == "__main__":
    raise SystemExit(run_cli(_main))
