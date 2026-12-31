#!/usr/bin/env python
"""best_hotels.py - one hotel search across Wego, Skiplagged and Trivago, merged by property.

No browser, no account, no key: all three are public endpoints. Each hotel shows
every source's price for the same stay, so you see who is cheapest. Prices are
the WHOLE stay for the whole party.

Taxes: Wego and Trivago quote tax-included totals. Skiplagged's list price
EXCLUDES tax (+21% on one Tokyo hotel, 2026-12-11), so its column says
"+tax". --confirm N checks the rooms of the N cheapest hotels, from any
source that has a room list (Wego, Skiplagged), and replaces the estimate with the real total WITH tax.

CLI:
    python best_hotels.py Tokyo 2027-05-10 2027-05-13
    python best_hotels.py Paris 2027-05-01 2027-05-04 --adults 2 --children 1 --ages 9 --rooms 1
    python best_hotels.py Tokyo 2027-05-10 2027-05-13 --min-review 8 --min-stars 3 --max-night 200
    python best_hotels.py Tokyo 2027-05-10 2027-05-13 --near 35.6812,139.7671 --sort distance
    python best_hotels.py Tokyo 2027-05-10 2027-05-13 --confirm 3 --json
Defaults (currency, country, party, review floor) come from settings.py.
"""
import json
import math
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hotels as H  # noqa: E402
import settings as S  # noqa: E402
from _common import InputError, check_party, fold, run_cli  # noqa: E402

SOURCES = ("wego", "skiplagged", "trivago")

_STOP = {"hotel", "hotels", "hostel", "the", "by", "and", "resort", "suites", "suite", "residence", "inn",
         "guesthouse", "guest", "house", "a", "at", "of", "sha", "plus", "extra", "hostels", "apartment",
         "apartments", "apart", "capsule", "ryokan", "stay", "rooms"}


def _toks(s):
    # accents folded ("Hôtel Méridien" = "Hotel Meridien"); \w keeps names in other scripts
    return {w for w in re.sub(r"[\W_]", " ", fold(s)).split()
            if w not in _STOP and (len(w) > 1 or not w.isascii())}


def _km(a, b):
    if None in (a[0], a[1], b[0], b[1]):
        return None
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def _same_tokens(A, B, a, b):
    """same_hotel over precomputed token sets (city words already removed)."""
    if not A or not B:
        return False
    if min(len(A), len(B)) == 1 and A != B:
        return False  # a one-word name ("Ikebukuro") must match exactly, or every hotel in the district merges
    if len(A & B) / min(len(A), len(B)) < 0.75:
        return False
    d = _km((a.get("lat"), a.get("lon")), (b.get("lat"), b.get("lon")))
    return d is None or d < 0.4


def same_hotel(a, b, city_words=frozenset()):
    """Name tokens overlap >= 75% (city words ignored); if both have coordinates they must be < 400 m apart."""
    return _same_tokens(_toks(a["name"]) - city_words, _toks(b["name"]) - city_words, a, b)


def merge(rows_by_source, city=""):
    cw = frozenset(_toks(city))
    groups = []
    for src in ("wego", "trivago", "skiplagged"):  # wego first: it has coordinates, scores and types
        for r in rows_by_source.get(src, []):
            rt = _toks(r["name"]) - cw           # tokenise each row once, not once per group compared
            g = next((g for g in groups if _same_tokens(g["toks"], rt, g["rep"], r)), None)
            if g is None:
                g = {"rep": dict(r), "toks": rt, "prices": {}, "links": {}, "notes": {}, "ids": {}}
                groups.append(g)
            rep = g["rep"]
            for k in ("lat", "lon", "score", "reviews", "stars", "type", "area", "km_centre"):
                if rep.get(k) is None and r.get(k) is not None:
                    rep[k] = r[k]
            if src not in g["prices"] or r["total"] < g["prices"][src]:
                g["prices"][src] = r["total"]
                g["links"][src] = r.get("book_url")
                g["notes"][src] = r.get("tax_note")
                g["ids"][src] = r.get("id")
                if src == "trivago":
                    g["seller"] = r.get("seller")
                if src == "wego":
                    g["search_id"] = r.get("search_id")
                    g["refundable"], g["breakfast"] = r.get("refundable"), r.get("breakfast")
    out = []
    for g in groups:
        taxed = {s: p for s, p in g["prices"].items() if g["notes"].get(s) != "excl. tax"}
        pool = taxed or g["prices"]
        src, best = min(pool.items(), key=lambda kv: kv[1])
        rep = g.pop("rep")
        g.pop("toks", None)  # internal: never part of the returned row
        out.append({**{k: rep.get(k) for k in ("name", "lat", "lon", "score", "reviews", "stars", "type", "area",
                                               "km_centre")}, **g, "best": best, "best_source": src,
                    "tax_known": bool(taxed)})
    return out


def with_tax_first(rows):
    """Rows by price, those whose price includes tax before those whose price does not."""
    return sorted(rows, key=lambda m: (not m["tax_known"], m["best"]))


def best_hotels(city, ci, co, *, adults=None, children=None, children_ages=None, rooms=None, currency=None,
                country=None, min_review=None, min_stars=None, max_night=None, near=None, sort="price",
                confirm=3, sources=None, property_types=None, private=None, cache_ttl=3600):
    st = S.load()
    adults = st["adults"] if adults is None else adults
    children = st["children"] if children is None else children
    children_ages = children_ages if children_ages is not None else st["children_ages"]
    rooms = st["rooms"] if rooms is None else rooms
    currency = S.cur(currency)
    country = S._coerce("country", country) if country else st["country"]
    min_review = st["min_review"] if min_review is None else min_review
    min_stars = st["min_stars"] if min_stars is None else min_stars
    private = st["private_rooms"] if private is None else private
    sources = [s.strip().lower() for s in sources] if sources else [s for s in SOURCES if S.source_on(s)]
    bad = [s for s in sources if s not in SOURCES]
    if bad or not sources:
        raise InputError(f"unknown source {bad[0]!r}: use {', '.join(SOURCES)}" if bad else
                         "every hotel source is turned off (settings.py set sources.wego yes)")
    n = H.nights_between(ci, co)
    check_party(adults, children, rooms)  # wrong input fails here, once, not as "FAIL" for every source
    H.ages_for(children, children_ages)
    jobs = {
        "wego": lambda: H.wego_hotels(city, ci, co, adults=adults, children=children, children_ages=children_ages,
                                      rooms=rooms, currency=currency, country=country, min_review=min_review,
                                      min_stars=min_stars, max_price_night=max_night, near=near,
                                      property_types=property_types, cache_ttl=cache_ttl),
        "skiplagged": lambda: H.sk_hotels(city, ci, co, adults=adults, children=children, rooms=rooms,
                                          currency=currency, cache_ttl=cache_ttl),
        "trivago": lambda: H.trivago_hotels(city, ci, co, adults=adults, children=children,
                                            children_ages=children_ages, rooms=rooms, currency=currency,
                                            country=country, near=near, cache_ttl=cache_ttl),
    }
    status, results = {}, {}
    with ThreadPoolExecutor(max_workers=3) as ex:
        def timed(fn):  # seconds for THIS source (reading results in order would show the slowest for all)
            t0 = time.time()
            out = fn()
            return out, round(time.time() - t0, 1)
        futs = {s: ex.submit(timed, jobs[s]) for s in sources}
        for s, f in futs.items():
            try:
                results[s], secs = f.result()
                status[s] = {"ok": True, "rows": len(results[s]), "secs": secs}
                if any(r.get("partial") for r in results[s]):
                    status[s]["note"] = "partial: stopped before the search finished, cheaper hotels may be missing"
            except Exception as e:
                status[s] = {"ok": False, "error": f"{type(e).__name__}: {e}"[:200]}
    rows = merge(results, city)

    def keep(m):
        if min_review and m["score"] is not None and m["score"] < min_review:
            return False
        if min_review and m["score"] is None:
            return False  # unknown score cannot pass a review floor
        if min_stars and (m["stars"] or 0) < min_stars:
            return False
        if max_night and m["best"] / n > max_night:
            return False
        if private and (H.room_kind(m["name"]) == "shared" or
                        re.search(r"(?i)hostel|backpack|capsule", m.get("type") or "")):
            return False
        return True
    rows = [m for m in rows if keep(m)]
    if near:
        for m in rows:
            m["km_near"] = _km(near, (m["lat"], m["lon"]))
    rows.sort(key=lambda m: m["best"])

    # Confirm the N cheapest: real rooms, real links, tax included, shared vs private.
    #   Wego: room list per provider (tax-inclusive) + direct booking links.
    #   Skiplagged: live room totals WITH tax replace the tax-excluded list estimate.
    confirmed = 0
    pool = rows[:max(confirm * 6, 24)] if private else rows[:max(confirm * 3, confirm)]
    for m in pool:
        if confirmed >= confirm:
            break
        done = False
        wid = m["ids"].get("wego")
        if wid and m.get("search_id"):
            try:
                rr = H.wego_rooms(wid, m["search_id"], currency=currency, nights=n)
            except Exception as e:
                rr, m["confirm_error"] = [], str(e)[:120]
            if rr:
                done = True
                priv = [x for x in rr if H.room_kind(x["room"]) == "private"]
                m["rooms_seen"] = [{"room": x["room"], "total": x["total"], "provider": x["provider"],
                                    "kind": H.room_kind(x["room"])} for x in rr[:6]]
                m["cheapest_private"] = priv[0]["total"] if priv else None
                if private:
                    rr = priv
                    if not rr:
                        m["drop"] = True  # only shared rooms on sale
                        continue
                r0 = rr[0]
                m["room"], m["room_kind"] = r0["room"], H.room_kind(r0["room"])
                m["links"]["wego"] = r0["book_url"]
                m["prices"]["wego"] = r0["total"]
                m["refundable"] = r0["refundable"] if m.get("refundable") is None else m["refundable"]
        sid = m["ids"].get("skiplagged")
        if sid:
            try:
                d = H.sk_hotel_rooms(sid, ci, co, adults=adults, children=children, rooms=rooms, currency=currency)
            except Exception as e:
                d, m["confirm_error"] = {"rooms": []}, str(e)[:120]
            ok_rooms = [r for r in d["rooms"] if (r["sleeps"] or adults) >= -(-adults // rooms)]
            if private:
                ok_rooms = [r for r in ok_rooms if H.room_kind(r["room"]) == "private"]
                if d["rooms"] and not ok_rooms and not done:
                    m["drop"] = True
                    continue
            if ok_rooms:
                done = True
                r0 = ok_rooms[0]
                m["prices"]["skiplagged"], m["notes"]["skiplagged"] = r0["total"], "incl. tax (live)"
                m["links"]["skiplagged"] = r0["book_url"] or m["links"]["skiplagged"]
                m.setdefault("room", r0["room"])
                m.setdefault("room_kind", H.room_kind(r0["room"]))
                if m.get("refundable") is None:
                    m["refundable"] = r0["refundable"]
                if m["score"] is None:
                    m["score"], m["reviews"] = d["score"], d["reviews"]
        if done:
            confirmed += 1
            m["confirmed"] = True
            taxed = {s: p for s, p in m["prices"].items() if m["notes"].get(s) != "excl. tax"}
            src, best = min((taxed or m["prices"]).items(), key=lambda kv: kv[1])
            m.update(best=best, best_source=src, tax_known=bool(taxed))
    # the live check can raise a price (tax added) or fill in a score: filter again on the real values
    rows = [m for m in rows if not m.get("drop") and keep(m)]
    confirmed = sum(1 for m in rows if m.get("confirmed"))
    if private:  # private rooms confirmed by room list go first; unchecked rows keep their list price
        rows.sort(key=lambda m: m["best"])
    if sort == "score":
        rows.sort(key=lambda m: (-(m["score"] or 0), m["best"]))
    elif sort == "distance":
        key = "km_near" if near else "km_centre"
        rows.sort(key=lambda m: (m.get(key) if m.get(key) is not None else 1e9, m["best"]))
    elif sort == "value":  # price per review point above 6
        rows.sort(key=lambda m: m["best"] / max(0.5, (m["score"] or 6) - 6))
    else:
        rows.sort(key=lambda m: m["best"])
    link = None
    if "wego" in results and H._clients.get("last_wego_city"):
        try:
            link = H.wego_search_link(H._clients["last_wego_city"], ci, co, adults=adults, children=children,
                                      children_ages=children_ages, currency=currency, country=country)
        except Exception:
            link = None
    return {"city": city, "checkin": ci, "checkout": co, "nights": n, "currency": currency, "country": country,
            "adults": adults, "children": children, "rooms": rooms, "rows": rows, "sources": status,
            "confirmed": confirmed, "wego_search_link": link, "fee_note": H.FEE_NOTE}


def _main(argv):
    import argparse
    ap = argparse.ArgumentParser(description="Wego + Skiplagged + Trivago hotels, merged by property.")
    ap.add_argument("city"); ap.add_argument("checkin"); ap.add_argument("checkout")
    ap.add_argument("--currency"); ap.add_argument("--country", help="your own country (market)")
    ap.add_argument("--adults", type=int); ap.add_argument("--children", type=int)
    ap.add_argument("--ages", help="children's ages, comma-separated")
    ap.add_argument("--rooms", type=int)
    ap.add_argument("--min-review", type=float); ap.add_argument("--min-stars", type=int)
    ap.add_argument("--max-night", type=float, help="max price per night (all rooms)")
    ap.add_argument("--type", help="property types, comma-separated (Wego), e.g. Hotel,Apartment")
    ap.add_argument("--near", help="lat,lon to search around (e.g. a station)")
    ap.add_argument("--private", action="store_true", default=None, help="skip dorm beds, capsules and pods")
    ap.add_argument("--sort", default="price", choices=["price", "score", "value", "distance"])
    ap.add_argument("--confirm", type=int, default=3, help="check the rooms of the N cheapest hotels live, with tax (Wego and Skiplagged; 0 = off)")
    ap.add_argument("--sources", help="comma list: wego,skiplagged,trivago")
    ap.add_argument("--top", type=int, default=15); ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.min_review is not None and not 0 <= a.min_review <= 10:
        ap.error(f"--min-review must be between 0 and 10, got {a.min_review}")
    if a.min_stars is not None and not 0 <= a.min_stars <= 5:
        ap.error(f"--min-stars must be between 0 and 5, got {a.min_stars}")
    if a.max_night is not None and a.max_night < 0:
        ap.error(f"--max-night must be 0 or more, got {a.max_night}")
    if a.top < 1:
        ap.error(f"--top must be 1 or more, got {a.top}")
    if a.confirm < 0:
        ap.error(f"--confirm must be 0 or more, got {a.confirm}")
    near = None
    if a.near:
        try:
            lat, lon = (float(x) for x in a.near.split(","))
            near = (lat, lon) if abs(lat) <= 90 and abs(lon) <= 180 else None
        except ValueError:
            pass
        if near is None:
            raise InputError(f"--near must be LAT,LON (e.g. 35.6812,139.7671), got {a.near!r}")
    r = best_hotels(a.city, a.checkin, a.checkout, adults=a.adults, children=a.children,
                    children_ages=S._coerce("children_ages", a.ages) if a.ages else None, rooms=a.rooms,
                    currency=a.currency, country=a.country, min_review=a.min_review, min_stars=a.min_stars,
                    max_night=a.max_night, near=near, sort=a.sort, confirm=a.confirm,
                    sources=a.sources.split(",") if a.sources else None, private=a.private,
                    property_types=a.type.split(",") if a.type else None)
    failed = [s for s, v in r["sources"].items() if not v["ok"]]
    code = 0 if r["rows"] else 2 if failed else 1  # 2: nothing found, but the search was not complete
    if a.json:
        print(json.dumps({**r, "rows": r["rows"][:a.top]}, ensure_ascii=False, default=str)); return code
    cur, n = r["currency"], r["nights"]
    party = f"{r['adults']} adult{'s' if r['adults'] > 1 else ''}" + (f" + {r['children']} child" if r["children"] else "")
    print(f"{r['city']} {r['checkin']} -> {r['checkout']} ({n} night{'s' if n > 1 else ''}, {party}, "
          f"{r['rooms']} room{'s' if r['rooms'] > 1 else ''}; {cur} for the whole stay, sorted by {a.sort})")
    for s, v in r["sources"].items():
        print(f"  {s:10} " + (f"ok   {v['rows']} hotels  {v['secs']}s  {v.get('note', '')}".rstrip() if v["ok"] else f"FAIL {v['error'][:110]}"))
    if not r["rows"] and failed:
        print(("Every source" if len(failed) == len(r["sources"]) else ", ".join(failed)) + " failed: this does "
              "NOT mean that there are no hotels. Run it again later."); return code
    if not r["rows"]:
        print("No hotels from any source after filters. Relax the filters or re-run later."); return code
    print(f"\n{'#':>2} {'BEST':>7} {'/NIGHT':>7} {'FROM':10} {'WEGO':>7} {'TRIVAGO':>8} {'SKIP':>9}  {'SCORE':>9}  HOTEL")
    for i, m in enumerate(r["rows"][:a.top], 1):
        p = m["prices"]
        sk = "-" if "skiplagged" not in p else (f"{p['skiplagged']:.0f}" + ("+tax" if m["notes"]["skiplagged"] == "excl. tax" else ""))
        sc = f"{m['score']:.1f}" + (f" ({m['reviews']})" if m.get("reviews") else "") if m["score"] else "-"
        extra = []
        if m.get("type") and m["type"] != "Hotel":
            extra.append(m["type"])
        if m.get("km_near") is not None:
            extra.append(f"{m['km_near']:.1f} km")
        elif m.get("km_centre") is not None:
            extra.append(f"{m['km_centre']:.1f} km to centre")
        if m.get("refundable"):
            extra.append("free cancel")
        if m.get("breakfast"):
            extra.append("breakfast")
        if m.get("room_kind") == "shared":
            cp = m.get("cheapest_private")
            extra.append("SHARED ROOM (dorm/capsule)" + (f"; private from {cp:.0f}" if cp else ""))
        if m["best_source"] == "trivago" and m.get("seller"):
            extra.append(f"via {m['seller']}")
        if not m["tax_known"]:
            extra.append("TAX NOT INCLUDED")
        mark = "✓" if m.get("confirmed") else " "
        f = lambda s, w: f"{p[s]:>{w}.0f}" if s in p else f"{'-':>{w}}"
        print(f"{i:>2}{mark}{m['best']:>7.0f} {m['best'] / n:>7.0f} {m['best_source']:10} {f('wego', 7)} {f('trivago', 8)} "
              f"{sk:>9}  {sc:>9}  {m['name'][:38]}" + (f"  [{', '.join(extra)}]" if extra else ""))
    top = r["rows"][0]
    link = top["links"].get(top["best_source"]) or r.get("wego_search_link")
    print(f"\nbook #1 ({top['best_source']}): {link}")
    if r.get("wego_search_link"):
        print(f"all Wego results: {r['wego_search_link']}")
    print(f"✓ = rooms checked live (top {r['confirmed']}; --confirm N). Prices are metasearch quotes: the room can "
          "sell out. Check the room type, bed and cancellation rules on the booking page before paying.")
    print(H.FEE_NOTE)
    if any("skiplagged" in m["prices"] and m["notes"]["skiplagged"] == "excl. tax" for m in r["rows"][:a.top]):
        print("'+tax' = Skiplagged list price before tax (about +10-25%); --confirm N gets the total with tax for the N cheapest hotels.")
    return 0


if __name__ == "__main__":
    raise SystemExit(run_cli(_main))
