#!/usr/bin/env python
"""hotel_watch.py - watch a hotel you already booked (free cancellation) for a price drop.

Why: if the price falls before your cancel-by date, you can rebook cheaper.
You do that by hand. This script never books, never cancels, never logs in.

Rules (same as fare_watch.py):
  1. One live check per run. No cache.
  2. Only clean checks ("ok") go into the history file.
     "notfound" (hotel not found, or the name is ambiguous) and "fault" (source error)
     are printed but NOT recorded. Retry on the next cron tick. Do not alert on them.
  3. The hotel name must match strictly. If two hotels fit, it refuses ("notfound").
     A single result with extra distinctive words ("Circus Circus Manor Motor Lodge" for
     "Circus Circus") is refused on the first run (exit 2): rerun with the full name, or pass
     --accept-name once. The matched name is stored in the history file; a later run that
     matches a different name is "notfound" and is not priced.

Price sources (no key, no browser):
  Trivago MCP (default): the cheapest seller for your whole stay.
  Wego MCP (only with --wego): the cheapest free-cancellation room if there is one,
  else Wego's tax-inclusive nightly price x nights. Wego name search is weak, so it
  needs one unambiguous match. If it is not, pass --wego-id.
  Wego is only asked for --rooms 1: its "per night, all rooms" price is not verified for
  several rooms. A search that is still incomplete after polling is a "fault".
  Wego often shows a much lower price than Trivago for the same hotel. That can be
  a different room or a rate without fees. Use --wego only if you will compare by hand.
  Booking/Agoda/Trip.com (only with --verify): live room prices via hotel_verify.py.
  This needs a browser and the booking sites' terms restrict automated access, so ask
  the user before using it and never run --verify from a scheduled job. Its price is
  the all-in payable total (taxes listed on top are included).

HONESTY - read before you rebook:
  The price here may come from a different seller or a different room than your booking.
  It may leave out fees you pay at the hotel (resort fees, city tax).
  It is not proof you can rebook at this price. Open the link, and check the same room
  and cancellation terms before you rebook. Only then cancel the old booking.

Alert (exit 3) when the price is at least --min-drop below what you paid
(default: the larger of 10 and 3% of --paid), or it is a new low in the history
AND still below what you paid; a new low must beat the old low by at least 1. A new low above
your price is shown but is not an alert. The "new low" test only compares checks from the same
source and currency. --currency is required: --paid is in that currency, and the status line
says "paid EUR 300".
Adults and rooms only. Children are not supported.

History: one JSON line per ok check in
  ~/.local/share/travelsleuth/hotel_watch/<hotel>-<city>-<in>-<out>.jsonl
  (a folder under the old name is still used when only it exists: settings.user_path)
  (env FTP_STATE_DIR changes the folder; --file sets the exact file)

CLI:
    python hotel_watch.py "Circus Circus" "Las Vegas" 2027-04-14 2027-04-17 --paid 400 --currency USD
    python hotel_watch.py "Smy Lisboa" Lisbon 2027-04-14 2027-04-17 --paid 300 --currency EUR --adults 2 --cancel-by 2027-04-10
    python hotel_watch.py --selftest
Prints ONE status line. Exit 0 = ok, 3 = alert, 2 = not found / fault / deadline passed /
unexpected error (not recorded). A history file write error is printed but does not hide an alert.

Run it once by hand first: a typo or an ambiguous name exits 2 on every run, and cron stays silent.
Cron example (check every 6 hours; prints, so mails, only when the exit code is 3):
    0 */6 * * * cd /path/to/scripts && out=$(python hotel_watch.py "Smy Lisboa" Lisbon 2027-04-14 2027-04-17 --paid 300 --currency EUR --adults 2 --cancel-by 2027-04-10); rc=$?; [ $rc -eq 3 ] && echo "$out"
Stop the cron after your cancel-by date. The script exits 2 by itself once it has passed.
"""
import json
import math
import os
import re
import sys
import time
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import fold  # noqa: E402
from settings import user_path  # noqa: E402

STATE_DIR = os.environ.get("FTP_STATE_DIR") or user_path("state", "hotel_watch")

ADVICE = "check the same room and cancellation terms before you rebook"
_STOP = {"hotel", "hotels", "the", "and", "by", "of", "de", "da", "do", "la", "le", "el", "&", "-"}


# ------------------------------------------------------------ name matching
def _tokens(name, city=""):
    """Distinctive lower-case words of a hotel name. City words and filler words do not count."""
    stop = _STOP | set(re.findall(r"\w+", fold(city)))
    toks = {w for w in re.findall(r"\w+", fold(name)) if w not in stop}
    return toks or set(re.findall(r"\w+", fold(name)))


# Words that may be extra in the matched name without making it a different hotel.
_GENERIC = {"resort", "spa", "suites", "suite", "inn", "casino", "apartments",
            "apartment", "residences", "conference", "convention", "center", "centre"}


_THEME_PARK = re.compile(r"\b(theme|water|amusement) ?park\b")  # "park" alone is a name: Park Hyatt, Park Inn


def extra_words(query, matched, city=""):
    """Distinctive words of `matched` that are not in `query` and not generic hotel words.
    Empty = same hotel. 'Manor Motor Lodge' counts as extra; 'Hotel, Casino & Theme Park' does not."""
    return _tokens(_THEME_PARK.sub(" ", fold(matched)), city) - _tokens(query, city) - _GENERIC


def pick_hotel(query, names, city=""):
    """Index of the ONE name that is the hotel in `query`, else None.
    A name fits when it contains every distinctive word of the query. If several fit,
    only an exact word-set match wins. Otherwise it is ambiguous: return None."""
    q = _tokens(query, city)
    if not q:
        return None
    fits = [i for i, n in enumerate(names) if q <= _tokens(n, city)]
    if len(fits) == 1:
        return fits[0]
    exact = [i for i in fits if _tokens(names[i], city) == q]
    return exact[0] if len(exact) == 1 else None


def _num(s, currency=None):
    """'1,033.50' / '286€' / '€1.033,50' -> float, else None."""
    from _common import parse_amount
    return parse_amount(s, currency)


# ------------------------------------------------------------ price sources
def trivago_quote(name, city, ci, co, *, adults, rooms, currency, country):
    """Return a quote dict {status, price, seller, link, hotel, source} or {status, error}."""
    from hotels import _tv_call
    try:
        r = _tv_call("trivago-accommodation-search", {
            "query": f"{name} {city}".strip(), "arrival": ci, "departure": co, "adults": adults,
            "rooms": rooms, "currency": currency, "country": country})
    except Exception as e:  # network, rate limit, schema
        return {"status": "fault", "error": f"trivago: {type(e).__name__}: {e}"[:200]}
    acc = r.get("accommodations") if isinstance(r, dict) else None
    if isinstance(acc, str):
        try:
            acc = json.loads(acc)
        except ValueError:
            acc = None
    if not isinstance(acc, list):
        return {"status": "fault", "error": "trivago: unexpected answer shape"}
    acc = [h if isinstance(h, dict) else {} for h in acc]
    names = [str(h.get("accommodation_name") or "") for h in acc]
    i = pick_hotel(name, names, city)
    if i is None:
        seen = ", ".join(names[:4]) or "no results"
        return {"status": "notfound", "error": f"trivago: no single match for {name!r} ({seen})"[:200]}
    deals = [d for d in acc[i].get("deals") or [] if isinstance(d, dict) and _num(d.get("price_per_stay"), currency)]
    if not deals:
        return {"status": "notfound", "error": f"trivago: {names[i]} has no price for these dates"}
    best = min(deals, key=lambda d: _num(d["price_per_stay"], currency))
    got = str(best.get("currency") or currency).upper()
    if got != currency:
        return {"status": "fault", "error": f"trivago priced in {got}, asked {currency}"}
    return {"status": "ok", "price": _num(best["price_per_stay"], currency), "seller": best.get("advertiser"),
            "link": best.get("deal_url"), "hotel": names[i], "source": "trivago"}


_SEARCH_PRICE = "Wego search price"  # the cheapest room, often non-refundable


def _terms(row):
    """Which kind of price a row of the history holds: only prices of one kind can be compared."""
    return row.get("terms") or ("any room" if row.get("seller") == _SEARCH_PRICE else
                                "refundable room" if row.get("source") == "wego" else None)


def wego_quote(name, city, ci, co, *, adults, rooms, currency, country, hotel_id=None):
    """Wego single-hotel search. Needs a strict, unambiguous name match (or hotel_id)."""
    from hotels import _client, WEGO_URL, wego_rooms, nights_between
    if rooms > 1:  # Wego's price is documented as covering all rooms together; that is not verified
        return {"status": "notfound", "error": "wego: skipped, multi-room price not verified (use --rooms 1)"}
    try:
        c = _client(WEGO_URL)
        if hotel_id is None:
            res = c.call("places_find_location", {"query": f"{name} {city}".strip(),
                                                  "types": ["hotel"]}).get("results") or []
            names = [x.get("name") or "" for x in res]
            i = pick_hotel(name, names, city)
            if i is None:
                return {"status": "notfound",
                        "error": f"wego: no single match for {name!r} ({', '.join(names[:4]) or 'no results'}); try --wego-id"[:220]}
            hotel_id = res[i]["id"]
        per_room = max(1, adults // rooms)
        room_list = [{"adultsCount": per_room, "childrenCount": 0} for _ in range(rooms)]
        room_list[0]["adultsCount"] += adults - per_room * rooms
        sc = c.call("hotels_search", {"checkIn": ci, "checkOut": co, "rooms": room_list,
                                      "currencyCode": currency, "siteCode": country,
                                      "hotelSearch": {"hotelId": int(hotel_id)}})
        sid = sc.get("searchId")
        def done(x):
            return x.get("status") == "complete" and x.get("hotels") is not None and x.get("hotelCount") is not None

        for _ in range(4):
            if done(sc):
                break
            time.sleep(max(5, sc.get("pollAgainInSeconds") or 5))
            sc = c.call("hotels_search", {"searchId": sid, "currencyCode": currency})
        if not done(sc):
            return {"status": "fault", "error": "wego: search not complete after polling"}
        hs = [h for h in sc.get("hotels") or [] if str(h.get("id")) == str(hotel_id)]
        if not hs:
            return {"status": "notfound", "error": f"wego: hotel {hotel_id} has no price for these dates"}
        h = hs[0]
        n = nights_between(ci, co)
        pn = (h.get("price") or {}).get("amountPerNight")
        if not pn:
            return {"status": "notfound", "error": f"wego: {h.get('name')} has no price"}
        q = {"status": "ok", "price": float(pn) * n, "seller": _SEARCH_PRICE, "link": None,
             "hotel": h.get("name"), "source": "wego"}
        try:  # prefer a real free-cancellation room, with seller and link
            rr = [x for x in wego_rooms(hotel_id, sid, currency=currency, nights=n) if x.get("refundable")]
            if rr:
                b = min(rr, key=lambda x: float(x["total"]))
                q.update(price=float(b["total"]), seller=f"{b['provider']} ({b['room']})",
                         link=b.get("book_url"))
        except Exception:
            pass  # keep the search price
        q["terms"] = "refundable room" if q["seller"] != _SEARCH_PRICE else "any room"
        return q
    except Exception as e:
        return {"status": "fault", "error": f"wego: {type(e).__name__}: {e}"[:200]}


def _wordset(name):
    return frozenset(re.findall(r"\w+", fold(name)))


def vet_name(q, name, city, known, accept_name):
    """Never price a different hotel. `known` = {source: hotel name recorded in the history file}.
    Later runs: the matched name must equal the recorded one. First run: the match may not have
    extra distinctive words (Manor Motor Lodge) unless --accept-name."""
    if q.get("status") != "ok":
        return q
    got = q.get("hotel") or ""
    rec = (known or {}).get(q.get("source"))
    if rec is not None:
        if _wordset(got) != _wordset(rec):
            return {"status": "notfound", "error": f"{q.get('source')}: matched '{got}' but the history "
                    f"file has '{rec}': not priced"}
        return q
    if extra_words(name, got, city) and not accept_name:
        return {"status": "notfound", "error": f"{q.get('source')}: matched '{got}': rerun with the "
                "full name (or --accept-name)"}
    return q


def verify_quote(name, city, ci, co, *, adults, rooms, currency, merchants=("booking",), port=None):
    """Live room prices via hotel_verify.py (browser). Matched by exact name; uses the all-in
    payable price so taxes listed on top count. Never for scheduled jobs."""
    import hotel_verify as HV
    try:
        res = HV.verify(city, ci, co, currency=currency, adults=adults, rooms=rooms,
                        merchants=tuple(merchants), port=port)
    except Exception as e:
        return {"status": "fault", "source": "verify",
                "error": f"hotel_verify: {type(e).__name__}: {e}"[:200]}
    rows = res.get("hotels") or []
    i = pick_hotel(name, [r.get("name") or "" for r in rows], city)
    if i is None:
        seen = ", ".join((r.get("name") or "?") for r in rows[:4]) or "no results"
        return {"status": "notfound", "source": "verify",
                "error": f"hotel_verify: no single match for {name!r} ({seen})"[:200]}
    r = rows[i]
    price = HV._payable(r)
    if not price or price <= 0:
        return {"status": "notfound", "source": "verify",
                "error": f"hotel_verify: {r['name']} has no price"}
    seller = (r.get("offers") or [{}])[0].get("merchant") or r.get("merchant")
    return {"status": "ok", "price": round(float(price), 2), "seller": seller,
            "link": r.get("url"), "hotel": r.get("name"), "source": "verify"}


def check(name, city, ci, co, *, adults, rooms, currency, country, use_wego=False, wego_id=None,
          known=None, accept_name=False, use_verify=False, verify_merchants=("booking",), port=None):
    """Live check, no cache. Returns the cheapest ok quote, else the most useful failure.
    {"status": ok|notfound|fault, "price", "seller", "link", "hotel", "source", "error"}"""
    quotes = [trivago_quote(name, city, ci, co, adults=adults, rooms=rooms, currency=currency,
                            country=country)]
    if use_wego:
        quotes.append(wego_quote(name, city, ci, co, adults=adults, rooms=rooms, currency=currency,
                                 country=country, hotel_id=wego_id))
    if use_verify:
        quotes.append(verify_quote(name, city, ci, co, adults=adults, rooms=rooms, currency=currency,
                                   merchants=verify_merchants, port=port))
    quotes = [vet_name(q, name, city, known, accept_name) for q in quotes]
    ok = [q for q in quotes if q["status"] == "ok" and q.get("price") and q["price"] > 0]
    if ok:
        best = min(ok, key=lambda q: q["price"])
        bad = [q["error"] for q in quotes if q["status"] != "ok" and q.get("error")]
        if bad:
            best = {**best, "note": "; ".join(bad)[:160]}
        return best
    for want in ("fault", "notfound"):  # a fault is worth retrying, so it wins over notfound
        for q in quotes:
            if q["status"] == want:
                return {**q, "error": "; ".join(x["error"] for x in quotes if x.get("error"))[:240]}
    return {"status": "fault", "error": "no usable price"}


# ------------------------------------------------------------ history
def history(path):
    """Rows from the JSONL file. Bad lines and rows without a numeric price are skipped."""
    out = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and isinstance(row.get("price"), (int, float)) \
                        and not isinstance(row.get("price"), bool):
                    out.append(row)
    except OSError:
        pass
    return out


def comparable(past, source, currency, terms=None):
    """The earlier prices from the same source, in the same currency, for the same kind of room."""
    return [h["price"] for h in past if h.get("source") == source and h.get("currency", currency) == currency
            and _terms(h) == terms]


def evaluate(price, paid, min_drop, past, source, currency, terms=None):
    """-> (alerts list, previous low from comparable() or None)."""
    same = comparable(past, source, currency, terms)
    prev_low = min(same) if same else None
    alerts = []
    if price <= paid - min_drop:
        alerts.append(f"{paid - price:.0f} ({(paid - price) / paid * 100:.0f}%) below what you paid")
    if prev_low is not None and prev_low - price >= 1 and price < paid:
        alerts.append(f"new low (was {prev_low:.0f})")
    return alerts, prev_low


def _default_file(name, city, ci, co, adults, rooms):
    slug = re.sub(r"[^a-z0-9]+", "-", f"{name}-{city}".lower()).strip("-")[:60]
    return os.path.join(STATE_DIR, f"{slug}-{ci}-{co}-{adults}a{rooms}r.jsonl")


# ------------------------------------------------------------ CLI
def _record(path, row):
    """Append one JSON line (dir 0700, file 0600; Windows ignores most of that). -> error text or None."""
    try:
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, mode=0o700, exist_ok=True)
        fd = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
        return None
    except OSError as e:
        return f"{type(e).__name__}: {e}"[:150]


def _main(argv):
    """Never let an unexpected error exit 1 with a traceback: print FAULT and exit 2."""
    try:
        return _run(argv)
    except Exception as e:  # SystemExit (argparse errors, --help) passes through
        msg = f"HOTEL WATCH FAULT - not recorded ({type(e).__name__}: {e})"[:300]
        if "--json" in (argv or []):
            print(json.dumps({"status": "fault", "error": msg}, ensure_ascii=False))
        else:
            print(msg)
        return 2


def _run(argv):
    import argparse
    ap = argparse.ArgumentParser(description="One safe hotel price check; records only clean results.")
    ap.add_argument("name", nargs="?"); ap.add_argument("city", nargs="?")
    ap.add_argument("checkin", nargs="?"); ap.add_argument("checkout", nargs="?")
    ap.add_argument("--paid", type=float, help="the whole-stay price you paid")
    ap.add_argument("--currency", default=None, help="REQUIRED: the currency of --paid, e.g. EUR")
    ap.add_argument("--accept-name", action="store_true",
                    help="first run only: accept a match that has extra distinctive words")
    ap.add_argument("--adults", type=int, default=None); ap.add_argument("--rooms", type=int, default=1)
    ap.add_argument("--cancel-by", help="YYYY-MM-DD, last day of free cancellation")
    ap.add_argument("--min-drop", type=float, default=None, help="default: max(10, 3%% of --paid)")
    ap.add_argument("--wego", action="store_true", help="also ask Wego (often a different room or rate)")
    ap.add_argument("--wego-id", type=int, help="Wego hotel id, when name search is ambiguous")
    ap.add_argument("--verify", action="store_true",
                    help="also check live rooms on Booking/Agoda/Trip.com via hotel_verify.py "
                         "(needs a browser; ask before use; never run from a scheduled job)")
    ap.add_argument("--verify-merchants", default="booking,agoda,tripcom",
                    help="comma list for --verify (default: booking,agoda,tripcom)")
    ap.add_argument("--port", type=int, default=None, help="browser debugging port for --verify")
    ap.add_argument("--file", help="history file (default under the state folder)")
    ap.add_argument("--json", action="store_true", help="machine-readable output on stdout")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args(argv)
    if a.selftest:
        return _selftest()
    if not (a.name and a.city and a.checkin and a.checkout and a.paid):
        ap.error("need: name city checkin checkout --paid N --currency XXX")
    if not (a.currency and len(a.currency.strip()) == 3 and a.currency.strip().isalpha()):
        ap.error("--currency is required (3 letters, the currency of --paid, e.g. EUR)")
    try:
        ci, co = date.fromisoformat(a.checkin), date.fromisoformat(a.checkout)
        cb = date.fromisoformat(a.cancel_by) if a.cancel_by else None
    except ValueError:
        ap.error("dates must be YYYY-MM-DD")
    if co <= ci or not (math.isfinite(a.paid) and a.paid > 0) or a.rooms < 1:
        ap.error("checkout must be after checkin; --paid and --rooms must be positive")
    if a.min_drop is not None and not (math.isfinite(a.min_drop) and a.min_drop >= 0):
        ap.error("--min-drop must be 0 or more")
    label = f"HOTEL WATCH {a.name}, {a.city} {a.checkin}..{a.checkout}"
    today = date.today()
    note = ""
    if cb is not None:
        left = (cb - today).days
        if left < 0:
            msg = f"{label}: cancellation deadline passed ({a.cancel_by}) - not checked"
            if a.json:
                print(json.dumps({"watch": label, "status": "not_checked", "recorded": False,
                                  "reason": "cancel_deadline_passed", "message": msg}, ensure_ascii=False))
            else:
                print(msg)
            return 2
        if left <= 2:
            note = f" [CANCEL-BY {a.cancel_by}: {'today' if left == 0 else f'{left} day(s) left'}]"
    if ci <= today:
        msg = f"{label}: check-in is today or past - not checked"
        if a.json:
            print(json.dumps({"watch": label, "status": "not_checked", "recorded": False,
                              "reason": "checkin_past", "message": msg}, ensure_ascii=False))
        else:
            print(msg)
        return 2
    import settings
    from _common import normalize_currency
    settings.fill_party(a)  # fills adults from settings when not given
    cur = normalize_currency(a.currency)
    if a.adults is None or a.adults < a.rooms:
        ap.error("--adults must be at least --rooms (one adult per room)")
    country = (settings.get("country") or "US").upper()
    min_drop = a.min_drop if a.min_drop is not None else max(10.0, 0.03 * a.paid)
    path = a.file or _default_file(a.name, a.city, a.checkin, a.checkout, a.adults, a.rooms)
    past = history(path)
    known = {}  # source -> hotel name first recorded for this watch
    for h in past:
        if h.get("source") and isinstance(h.get("hotel"), str) and h["hotel"] and h["source"] not in known:
            known[h["source"]] = h["hotel"]
    vm = tuple(x.strip().lower() for x in a.verify_merchants.split(",") if x.strip())
    r = check(a.name, a.city, a.checkin, a.checkout, adults=a.adults, rooms=a.rooms, currency=cur,
              country=country, use_wego=a.wego, wego_id=a.wego_id, known=known, accept_name=a.accept_name,
              use_verify=a.verify, verify_merchants=vm, port=a.port)
    if r["status"] != "ok":
        msg = f"{label}: {r['status'].upper()} - not recorded ({r.get('error')}){note}"
        if a.json:
            print(json.dumps({"watch": label, "status": r["status"], "recorded": False,
                              "error": r.get("error"), "note": note.strip(), "message": msg},
                             ensure_ascii=False))
        else:
            print(msg)
        return 2
    alerts, prev_low = evaluate(r["price"], a.paid, min_drop, past, r["source"], cur, _terms(r))
    same = comparable(past, r["source"], cur, _terms(r)) + [r["price"]]
    trend = f", low so far {min(same):.0f} over {len(same)} checks" if len(same) > 1 else ""
    diff = round(r["price"] - a.paid)
    line = (f"{label}: {cur} {r['price']:.0f} for {a.adults} adult(s), {a.rooms} room(s) via {r.get('seller') or r['source']}"
            f" [{r['source']}, {r.get('hotel')}] (paid {cur} {a.paid:.0f}, {f'{diff:+d}' if diff else 'no change'}){trend}{note}")
    if alerts:
        line += f" - ALERT: {'; '.join(alerts)}. May be another seller or room, and may leave out hotel fees: {ADVICE}."
    if r.get("note"):
        line += f" (other source: {r['note']})"
    if r.get("link"):
        line += f" | {r['link']}"
    err = _record(path, {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "price": r["price"], "currency": cur,
                         "source": r["source"], "seller": r.get("seller"), "hotel": r.get("hotel"),
                         "terms": _terms(r), "paid": a.paid})
    if err:
        line += f" (HISTORY NOT WRITTEN: {err})"
    if a.json:
        print(json.dumps({"watch": label, "status": "ok", "recorded": err is None,
                          "write_error": err, "currency": cur, "price": r["price"], "paid": a.paid,
                          "adults": a.adults, "rooms": a.rooms, "source": r["source"],
                          "seller": r.get("seller"), "hotel": r.get("hotel"), "prev_low": prev_low,
                          "alerts": alerts, "alert": bool(alerts), "trend": trend,
                          "note": note.strip(), "link": r.get("link"), "message": line},
                         ensure_ascii=False))
    else:
        print(line)
    if alerts:
        return 3
    return 2 if err else 0


# ------------------------------------------------------------ offline selftest
def _selftest():
    import contextlib
    import io
    import tempfile
    from datetime import timedelta
    global trivago_quote, wego_quote
    saved = (trivago_quote, wego_quote)
    tmp_root = None  # system temp dir (honours TMPDIR)
    fails = []

    def ok(cond, what):
        if not cond:
            fails.append(what)
            print("FAIL:", what)

    ci = (date.today() + timedelta(days=60)).isoformat()
    co = (date.today() + timedelta(days=63)).isoformat()
    state = {"q": None}

    def fake(*_a, **_k):
        return dict(state["q"])

    trivago_quote = fake
    wego_quote = fake

    def run(extra, path):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = _main(["Hotel X", "Town", ci, co, "--paid", "400", "--currency", "USD", "--adults", "2",
                          "--file", path] + extra)
        return code, buf.getvalue()

    try:
        with tempfile.TemporaryDirectory(dir=tmp_root) as d:
            p = os.path.join(d, "h.jsonl")
            q = lambda price, **k: {"status": "ok", "price": price, "seller": "S", "link": "http://l",
                                    "hotel": "Hotel X", "source": "trivago", **k}
            # 1. alert threshold: default min drop = max(10, 3% of 400) = 12
            state["q"] = q(390)
            code, out = run([], p)
            ok(code == 0 and "ALERT" not in out, "390 vs paid 400 (drop 10 < 12) must not alert")
            state["q"] = q(388)
            code, out = run([], os.path.join(d, "t2.jsonl"))
            ok(code == 3 and "ALERT" in out and ADVICE in out, "388 (drop 12) must alert with advice")
            state["q"] = q(380)
            code, out = run(["--min-drop", "30"], os.path.join(d, "t3.jsonl"))
            ok(code == 0, "drop 20 < --min-drop 30 must not alert")
            state["q"] = q(500)
            code, out = run([], os.path.join(d, "t4.jsonl"))
            ok(code == 0 and "+100" in out, "price above paid: no alert")
            # 2. new low vs history (history so far in p: 390). 395 is not a new low; 389 is, still < paid.
            state["q"] = q(395)
            code, out = run(["--min-drop", "50"], p)
            ok(code == 0 and "low so far 390" in out, "395 not a new low")
            state["q"] = q(389)
            code, out = run(["--min-drop", "50"], p)
            ok(code == 3 and "new low (was 390)" in out, "389 is a new low -> alert")
            # new low above paid is not an alert
            p2 = os.path.join(d, "above.jsonl")
            state["q"] = q(600); run([], p2)
            state["q"] = q(550)
            code, out = run([], p2)
            ok(code == 0, "new low still above paid must not alert")
            # new low of a different source is not compared
            p3 = os.path.join(d, "src.jsonl")
            state["q"] = q(380, source="wego"); run(["--min-drop", "50"], p3)
            state["q"] = q(390)
            code, out = run(["--min-drop", "50"], p3)
            ok(code == 0, "trivago 390 must not be compared with a wego 380 row")
            # 3. deadline passed: no check, no record
            p4 = os.path.join(d, "dead.jsonl")
            state["q"] = q(100)
            code, out = run(["--cancel-by", (date.today() - timedelta(days=1)).isoformat()], p4)
            ok(code == 2 and "cancellation deadline passed" in out and not os.path.exists(p4),
               "deadline passed -> exit 2, nothing recorded")
            code, out = run(["--cancel-by", (date.today() + timedelta(days=1)).isoformat()], p4)
            ok("1 day(s) left" in out, "deadline within 2 days is mentioned")
            # 4. notfound / fault are not recorded
            for st in ("notfound", "fault"):
                p5 = os.path.join(d, f"{st}.jsonl")
                state["q"] = {"status": st, "error": "boom"}
                code, out = run([], p5)
                ok(code == 2 and st.upper() in out and not os.path.exists(p5), f"{st} -> exit 2, not recorded")
            # 5. history parse ignores bad lines
            p6 = os.path.join(d, "bad.jsonl")
            with open(p6, "w", encoding="utf-8") as f:
                f.write('{"price": 300, "source": "trivago", "currency": "USD"}\nnot json\n\n[1,2]\n'
                        '{"price": "x"}\n{"price": true}\n{"price": 310.5}\n')
            ok([h["price"] for h in history(p6)] == [300, 310.5], "history keeps only valid numeric rows")
            ok(history(os.path.join(d, "missing.jsonl")) == [], "missing file -> empty history")
            # name matching
            ok(pick_hotel("Circus Circus", ["Circus Circus Manor Motor Lodge",
                                            "Circus Circus Hotel, Casino & Theme Park"], "Las Vegas") is None,
               "two fits is ambiguous")
            ok(pick_hotel("Circus Circus", ["Circus Circus Hotel, Casino & Theme Park"], "Las Vegas") == 0,
               "single fit matches")
            ok(pick_hotel("Smy Lisboa", ["SMY Lisboa"], "Lisbon") == 0, "case-insensitive match")
            ok(pick_hotel("Smy Lisboa", ["Hotel Lisboa", "Flats Lisboa"], "Lisbon") is None, "different hotel refused")
            ok(pick_hotel("Hilton Lisbon", ["Hilton Lisbon Airport", "Hilton Lisbon"], "Lisbon") == 1,
               "exact word-set wins over a longer name")
            # F3: a single superset result must not be priced as the hotel
            ok(extra_words("Circus Circus", "Circus Circus Manor Motor Lodge", "Las Vegas") == {"manor", "motor", "lodge"},
               "Manor Motor Lodge has distinctive extra words")
            ok(not extra_words("Circus Circus", "Circus Circus Hotel, Casino & Theme Park", "Las Vegas"),
               "Hotel, Casino & Theme Park has only generic extra words")

            def run2(name, extra, path):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    code = _main([name, "Las Vegas", ci, co, "--paid", "400", "--currency", "USD",
                                  "--adults", "2", "--file", path] + extra)
                return code, buf.getvalue()

            lodge = q(300, hotel="Circus Circus Manor Motor Lodge")
            real = q(300, hotel="Circus Circus Hotel, Casino & Theme Park")
            pc = os.path.join(d, "cc.jsonl")
            state["q"] = lodge
            code, out = run2("Circus Circus", [], pc)
            ok(code == 2 and "rerun with the full name (or --accept-name)" in out and "Manor Motor Lodge" in out
               and not os.path.exists(pc), "single superset (Motor Lodge) is not priced or recorded")
            state["q"] = real
            code, out = run2("Circus Circus", [], pc)
            ok(code == 3 and "ALERT" in out and len(history(pc)) == 1, "real Circus Circus Hotel is priced")
            state["q"] = lodge  # later run: a different name than the history
            code, out = run2("Circus Circus", ["--accept-name"], pc)
            ok(code == 2 and "NOTFOUND" in out and len(history(pc)) == 1,
               "later run with a different matched name is notfound, even with --accept-name")
            state["q"] = real
            code, out = run2("Circus Circus", [], pc)
            ok(code == 0 or code == 3, "same name again is priced")
            ok(len(history(pc)) == 2 and "paid USD 400" in out, "second row recorded; status line says 'paid USD 400'")
            pa = os.path.join(d, "acc.jsonl")
            state["q"] = lodge
            code, out = run2("Circus Circus", ["--accept-name"], pa)
            ok(code == 3 and len(history(pa)) == 1, "--accept-name prices the first run")
            # F8: currency required; trend and new-low ignore other currencies
            for bad in ([], ["--currency", "EU"]):
                buf = io.StringIO()
                try:
                    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                        _main(["Hotel X", "Town", ci, co, "--paid", "400", "--adults", "2"] + bad)
                    ok(False, "missing/invalid --currency must be refused")
                except SystemExit as e:
                    ok(e.code == 2, "missing/invalid --currency exits 2")
            past = [{"price": 100, "source": "trivago", "currency": "EUR"}, {"price": 350, "source": "trivago", "currency": "USD"}]
            al, low = evaluate(340, 400, 50, past, "trivago", "USD")
            ok(low == 350 and any("new low" in x for x in al), "EUR rows are ignored for new low")
            pcur = os.path.join(d, "cur.jsonl")
            with open(pcur, "w", encoding="utf-8") as f:
                f.write('{"price": 100, "source": "trivago", "currency": "EUR"}\n')
            state["q"] = q(390)
            code, out = run(["--min-drop", "50"], pcur)
            ok(code == 0 and "low so far" not in out, "trend ignores rows in another currency")
            # F11: new low needs a drop of at least 1; bad args; faults; history write errors
            al, _ = evaluate(389.5, 400, 50, [{"price": 390, "source": "trivago", "currency": "USD"}], "trivago", "USD")
            ok(not al, "new low by 0.50 is not an alert")
            al, _ = evaluate(389, 400, 50, [{"price": 390, "source": "trivago", "currency": "USD"}], "trivago", "USD")
            ok(len(al) == 1, "new low by 1 is an alert")
            for bad in (["--min-drop", "-5"], ["--rooms", "3"]):
                try:
                    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                        run(bad, os.path.join(d, "bad_args.jsonl"))
                    ok(False, f"{bad} must be refused")
                except SystemExit as e:
                    ok(e.code == 2, f"{bad} exits 2")
            state["q"] = {"status": "ok", "price": 300, "hotel": "Hotel X", "source": "trivago", "currency": 5}
            saved_check = check
            globals()["check"] = lambda *a_, **k_: (_ for _ in ()).throw(ValueError("boom"))
            try:
                code, out = run([], os.path.join(d, "fault.jsonl"))
            finally:
                globals()["check"] = saved_check
            ok(code == 2 and "FAULT" in out and "boom" in out, "unexpected error -> FAULT, exit 2")
            state["q"] = q(300)
            blocker = os.path.join(d, "blocker")
            with open(blocker, "w") as f:
                f.write("x")
            code, out = run([], os.path.join(blocker, "sub", "h.jsonl"))
            ok(code == 3 and "ALERT" in out and "HISTORY NOT WRITTEN" in out, "history write error does not hide an alert")
            state["q"] = q(399)
            code, out = run([], os.path.join(blocker, "sub", "h.jsonl"))
            ok(code == 2 and "HISTORY NOT WRITTEN" in out, "history write error without alert -> exit 2")
            pm = os.path.join(d, "sub", "perm.jsonl")
            ok(_record(pm, {"price": 1}) is None and history(pm) == [{"price": 1}], "_record appends")
            if os.name == "posix":
                ok(oct(os.stat(pm).st_mode & 0o777) == "0o600" and oct(os.stat(os.path.dirname(pm)).st_mode & 0o777) == "0o700",
                   "state dir 0700, history file 0600")
            # F12: Wego with a fake client (no network, no sleeping)
            import types
            fake_hotels = types.ModuleType("hotels")
            script = {"search": [], "rooms": []}

            class FakeClient:
                def call(self, tool, args):
                    if tool == "places_find_location":
                        return {"results": [{"id": 7, "name": "Hotel X"}]}
                    return script["search"].pop(0) if script["search"] else script["last"]

            fake_hotels._client = lambda url: FakeClient()
            fake_hotels.WEGO_URL = "x"
            fake_hotels.nights_between = lambda a_, b_: 3
            fake_hotels.wego_rooms = lambda *a_, **k_: script["rooms"]
            real_hotels, real_sleep = sys.modules.get("hotels"), time.sleep
            sys.modules["hotels"] = fake_hotels
            time.sleep = lambda s_: None
            try:
                wq = saved[1]
                kw = dict(adults=2, rooms=1, currency="USD", country="US")
                pending = {"status": "searching", "searchId": "s", "hotels": [], "hotelCount": None}
                script["search"], script["last"] = [], pending
                r_ = wq("Hotel X", "Town", ci, co, **kw)
                ok(r_["status"] == "fault" and "not complete" in r_["error"], "incomplete Wego search -> fault")
                done_ = {"status": "complete", "searchId": "s", "hotelCount": 1,
                         "hotels": [{"id": 7, "name": "Hotel X", "price": {"amountPerNight": 100}}]}
                script["search"], script["last"] = [], done_
                script["rooms"] = [{"refundable": False, "total": 10, "provider": "P0", "room": "R0"},
                                   {"refundable": True, "total": 330, "provider": "P1", "room": "R1"},
                                   {"refundable": True, "total": 290, "provider": "P2", "room": "R2"}]
                r_ = wq("Hotel X", "Town", ci, co, **kw)
                ok(r_["status"] == "ok" and r_["price"] == 290 and "P2" in r_["seller"],
                   "Wego picks the cheapest refundable room by total")
                r_ = wq("Hotel X", "Town", ci, co, adults=4, rooms=2, currency="USD", country="US")
                ok(r_["status"] == "notfound" and "multi-room" in r_["error"], "Wego refuses multi-room")
            finally:
                time.sleep = real_sleep
                if real_hotels is not None:
                    sys.modules["hotels"] = real_hotels
                else:
                    sys.modules.pop("hotels", None)
    finally:
        trivago_quote, wego_quote = saved
    if fails:
        print(f"{len(fails)} TEST(S) FAILED")
        return 1
    print("ALL TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
