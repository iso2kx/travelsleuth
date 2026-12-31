#!/usr/bin/env python
"""area_search.py — hotels near a landmark or station across Booking, Agoda, Wego and Trip.com.

    python scripts/area_search.py "Lisbon, Portugal" "Baixa-Chiado" 2027-04-14 2027-04-17
    python scripts/area_search.py "Wuhan, Hubei, China" "Jianghan Road" 2027-04-14 2027-04-17 --km 2 --sources tripcom,wego

Each source is searched for the stay and filtered to hotels within --km of the resolved place
(default 2 km). Booking.com, Agoda and Trip.com need a browser (browser.py finds one); Wego does
not. Google Hotels is asked only with --sources google: it often refuses requests or answers with a
page that this tool does not read. Booking search cards do not expose coordinates, so those are read from
each property page (cached for 30 days). Prices are whole-stay totals as each source quotes them:
check the room type, bed and cancellation terms before booking.
"""
import argparse
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hotel_fares as HF  # noqa: E402
import hotel_verify as HV  # noqa: E402
import hotels as H  # noqa: E402
import settings as S  # noqa: E402
import tripcom_value as TV  # noqa: E402
from _common import InputError, check_dates, check_party, run_cli  # noqa: E402
import hotel_providers  # noqa: E402
from provider_api import ProviderError  # noqa: E402

SOURCES = ("booking", "agoda", "wego", "tripcom", "google")
DEFAULT_SOURCES = tuple(s for s in SOURCES if s != "google")
_BROWSER_SOURCES = {"booking", "agoda", "tripcom"}


def _offer(source, name, price, dist_km, score, url, **extra):
    return {"source": source, "name": name, "price": round(float(price), 2) if price is not None else None,
            "km": round(float(dist_km), 2), "score": score, "url": url or "", **extra}


def _near(source, rows, lat, lon, km):
    """Normalise source rows, keep the ones within km of (lat, lon)."""
    out = []
    for r in rows:
        rlat, rlon = r.get("lat"), r.get("lon")
        if rlat is None or rlon is None:
            continue
        d = TV.km((rlat, rlon), (lat, lon))
        if d > float(km):
            continue
        price = r.get("total", r.get("price"))
        if price is None:
            continue
        out.append(_offer(source, r.get("name") or "", price, d, r.get("score"),
                          r.get("url") or r.get("book_url") or r.get("href"),
                          room=(r.get("room_name") or r.get("unit") or "")))
    out.sort(key=lambda x: x["price"])
    return out


def resolve_place(city, keyword, near=None, port=None, currency="USD", tripcom=True):
    """Keyword/city (or an explicit lat,lon) -> {name, lat, lon}.

    OpenStreetMap Nominatim is canonical (cached, rate-limited); Trip.com's keyword service is
    the fallback for places OSM cannot find. tripcom=False: the caller does not search Trip.com, so do not
    ask it (and start a browser) for the place either.
    """
    if near is not None:
        return {"name": keyword, "lat": float(near[0]), "lon": float(near[1]), "source": "coords"}
    import geo
    try:
        p, why = geo.resolve(city, keyword), f"OpenStreetMap lists no {keyword!r} in {city}"
    except geo.GeoUnavailable as e:
        p, why = None, str(e)
    if p:
        return p
    if not tripcom:
        raise RuntimeError(f"{why}. Check the spelling, or give the position with --near LAT,LON")
    TV.CUR = currency
    try:
        TV.PORT = HV._port(port)
        _pid, lat, lon, name = TV.resolve_poi(keyword, city)
    except (SystemExit, RuntimeError, OSError) as e:
        raise RuntimeError(f"{why}. Trip.com's place search gave no answer either ({str(e).splitlines()[0][:120]}). "
                           "Check the spelling, or give the position with --near LAT,LON") from None
    return {"name": name, "lat": float(lat), "lon": float(lon), "source": "tripcom"}


# ---------- source adapters (each returns rows, error) ----------
def _google_coords_from_html(html, name):
    """Google Hotels entity page -> (lat, lon) from the AF_initDataCallback next to the hotel name."""
    esc = re.escape(json.dumps(name)[1:-1])
    m = re.search(r'data:\[\[null,"' + esc + r'",\[\[\s*(-?\d+\.\d+)\s*,\s*(-?\d+\.\d+)', html or "")
    return (float(m.group(1)), float(m.group(2))) if m else None


def _source_google(city, keyword, ci, co, poi, *, currency, adults, children, children_ages, rooms, km, limit, port, pages):
    try:
        _n, _low, rows = HF.run(city, ci, co, adults=adults, limit=limit, currency=currency, tries=2,
                                children_ages=children_ages)
    except Exception as e:
        return [], f"{type(e).__name__}: {e}"

    def one(r):
        if r.get("lat") is not None:
            return r["lat"], r["lon"]  # from the results page: no extra request
        u = r.get("url")
        if not u:
            return None
        try:
            t = HF.entity_page(u)
        except Exception:
            return None
        return _google_coords_from_html(t, r["name"])

    with ThreadPoolExecutor(max_workers=4) as ex:
        coords = list(ex.map(one, rows))
    out = []
    for r, c in zip(rows, coords):
        if not c:
            continue
        d = TV.km(c, (poi["lat"], poi["lon"]))
        if d <= km:
            out.append(_offer("google", r["name"], r["price"], d, r.get("rating"), r.get("url")))
    out.sort(key=lambda x: x["price"])
    return out, None


def _source_wego(city, keyword, ci, co, poi, *, currency, adults, children, children_ages, rooms, km, limit, port, pages):
    try:
        rows = H.wego_hotels(city, ci, co, adults=adults, children=children, children_ages=children_ages,
                             rooms=rooms, currency=currency, near=(poi["lat"], poi["lon"]),
                             radius_km=max(10.0, km), pages=1)
    except Exception as e:
        return [], f"{type(e).__name__}: {e}"
    err = "partial: stopped before the search finished, hotels may be missing" if any(r.get("partial") for r in rows) else None
    return _near("wego", rows, poi["lat"], poi["lon"], km), err


def _source_agoda(city, keyword, ci, co, poi, *, currency, adults, children, children_ages, rooms, km, limit, port, pages):
    try:
        nights = check_dates(ci, co, hotel=True)
        rows, err, _url = HV._scrape_merchant("agoda", city, ci, co, currency, adults, rooms, children, "",
                                              nights, port, False, children_ages=children_ages)
    except Exception as e:
        return [], f"{type(e).__name__}: {e}"
    return _near("agoda", rows, poi["lat"], poi["lon"], km), err


def _source_booking(city, keyword, ci, co, poi, *, currency, adults, children, children_ages, rooms, km, limit, port, pages):
    try:
        nights = check_dates(ci, co, hotel=True)
        rows, err, _url = HV._scrape_merchant("booking", city, ci, co, currency, adults, rooms, children, "",
                                              nights, port, False, children_ages=children_ages)
        # Booking search cards have no coordinates; read them from the property pages.
        cand = [r for r in rows if r.get("url")][:max(12, int(limit))]

        def add_coords(h, get_cdp):
            c = HV._hotel_coords(h["url"], get_cdp())
            if c:
                h["lat"], h["lon"] = c
        HV._per_hotel(cand, add_coords, port, workers=3)
    except Exception as e:
        return [], f"{type(e).__name__}: {e}"
    return _near("booking", rows, poi["lat"], poi["lon"], km), err


def _source_tripcom(city, keyword, ci, co, poi, *, currency, adults, children, children_ages, rooms, km, limit, port, pages):
    try:
        TV.CUR = currency
        TV.PORT = port
        res = TV.area_rows(city, keyword, ci, co, max_pages=pages, max_km=km, poi=poi, adults=adults, rooms=rooms,
                           children=children, children_ages=children_ages, private_only=False, min_score=None)
    except Exception as e:
        return [], f"{type(e).__name__}: {e}"
    out = []
    for r in res["rows"]:
        out.append(_offer("tripcom", r.get("name") or "", r.get("total"), r.get("km", 0), r.get("score"),
                          r.get("url") or r.get("href"), room=(r.get("room_name") or r.get("unit") or "")))
    out = [x for x in out if x["price"] is not None and x["km"] <= km]
    out.sort(key=lambda x: x["price"])
    return out, res.get("err")


_FNS = {"google": _source_google, "wego": _source_wego, "agoda": _source_agoda,
        "booking": _source_booking, "tripcom": _source_tripcom}


def _run_source(src, *args, **kw):
    """Dispatch one source through the Provider contract; -> (row dicts, error or None).
    An incomplete answer gives both: the hotels found, and the error."""
    prov = hotel_providers.source_provider(src, _FNS[src])
    try:
        rows = prov.search(*args, **kw)
    except ProviderError as e:
        return [r.as_dict() for r in e.rows], e.message
    return [r.as_dict() for r in rows], None


def search(city, keyword, ci, co, *, near=None, sources=None, km=2.0, top=10, port=None, currency=None,
           adults=None, children=None, children_ages=None, rooms=None, pages=5, limit=30):
    check_dates(ci, co, hotel=True)
    st = S.load()
    currency = S.cur(currency)
    adults = st["adults"] if adults is None else adults
    children = st["children"] if children is None else children
    children_ages = children_ages if children_ages is not None else st["children_ages"]
    rooms = st["rooms"] if rooms is None else rooms
    check_party(adults, children, rooms)
    children_ages = H.ages_for(children, children_ages)
    if isinstance(sources, str):
        sources = sources.split(",")
    srcs = [s.strip().lower() for s in (sources or DEFAULT_SOURCES)]
    bad = [s for s in srcs if s not in SOURCES]
    if bad or not srcs:
        raise InputError(f"unknown source {bad[0]!r}: use {', '.join(SOURCES)}" if bad else
                         "no sources requested")
    if km <= 0:
        raise InputError(f"km must be greater than 0, got {km}")
    if top < 1:
        raise InputError(f"top must be 1 or more, got {top}")
    if any(s in _BROWSER_SOURCES for s in srcs):
        port = HV._port(port)
    poi = resolve_place(city, keyword, near=near, port=port, currency=currency, tripcom="tripcom" in srcs)
    if any(s in _BROWSER_SOURCES for s in srcs) and port is None:
        port = HV._port(None)

    def one(src):
        try:
            return _run_source(src, city, keyword, ci, co, poi, currency=currency, adults=adults,
                               children=children, children_ages=children_ages, rooms=rooms, km=km,
                               limit=limit, port=port, pages=pages)
        except Exception as e:
            return [], f"{type(e).__name__}: {e}"
    with ThreadPoolExecutor(max_workers=1) as ex:  # Wego needs about a minute and no browser: it goes beside the others
        wego = ex.submit(one, "wego") if "wego" in srcs else None
        answers = {src: one(src) for src in srcs if src != "wego"}
        if wego:
            answers["wego"] = wego.result()
    results = {}
    for src in srcs:
        rows, err = answers[src]
        results[src] = {"ok": err is None, "error": err, "count": len(rows), "rows": rows[:top]}
    return {"city": city, "keyword": keyword, "checkin": ci, "checkout": co, "km": km,
            "currency": currency, "poi": poi, "sources": results,
            "fee_note": H.FEE_NOTE if "wego" in results else None}


def _main(argv):
    ap = argparse.ArgumentParser(description="Hotels near a place across Booking, Agoda, Wego and Trip.com.")
    ap.add_argument("city"); ap.add_argument("keyword"); ap.add_argument("checkin"); ap.add_argument("checkout")
    ap.add_argument("--near", help="lat,lon of the place (skips geocoding)")
    ap.add_argument("--km", type=float, default=2.0, help="radius in km (default 2)")
    ap.add_argument("--sources", help="comma list: booking,agoda,wego,tripcom (the default), google")
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--pages", type=int, default=5, help="Trip.com pages when its POI filter has no results")
    ap.add_argument("--limit", type=int, default=30, help="candidates read per source (Google / Booking coords)")
    ap.add_argument("--adults", type=int); ap.add_argument("--children", type=int)
    ap.add_argument("--ages", help="children's ages, comma-separated")
    ap.add_argument("--rooms", type=int)
    ap.add_argument("--currency"); ap.add_argument("--port", type=int)
    ap.add_argument("--json", action="store_true")
    argv = list(argv)
    for i in range(len(argv) - 1):
        if argv[i] == "--near" and argv[i + 1].startswith("-"):
            argv[i:i + 2] = [f"--near={argv[i + 1]}"]
            break
    a = ap.parse_args(argv)
    near = None
    if a.near:
        try:
            lat, lon = (float(x) for x in a.near.split(","))
            if abs(lat) > 90 or abs(lon) > 180:
                raise ValueError
            near = (lat, lon)
        except ValueError:
            raise InputError(f"--near must be LAT,LON, got {a.near!r}")
    if a.km <= 0:
        raise InputError(f"--km must be greater than 0, got {a.km}")
    ages = S._coerce("children_ages", a.ages) if a.ages else None
    r = search(a.city, a.keyword, a.checkin, a.checkout, near=near, sources=a.sources.split(",") if a.sources else None,
               km=a.km, top=a.top, port=a.port, currency=a.currency, adults=a.adults, children=a.children,
               children_ages=ages, rooms=a.rooms, pages=a.pages, limit=a.limit)
    total = sum(v["count"] for v in r["sources"].values())
    failed = [s for s, v in r["sources"].items() if not v["ok"]]
    code = 0 if total else (2 if failed else 1)
    if a.json:
        print(json.dumps(r, ensure_ascii=False, default=str)); return code
    p = r["poi"]
    print(f"{p['name']} ({p['lat']:.4f}, {p['lon']:.4f}) within {a.km:g} km — {r['city']} "
          f"{r['checkin']} to {r['checkout']}, {r['currency']}")
    if p.get("attribution"):
        print(f"place data {p['attribution']}")
    for src in r["sources"]:
        v = r["sources"][src]
        print(f"\n{src}: {v['count']} hotel(s)" + (f" — {v['error']}" if v["error"] else ""))
        for x in v["rows"]:
            sc = f"{x['score']:.1f}" if isinstance(x.get("score"), (int, float)) else "-"
            print(f"  {r['currency']} {x['price']:>7.0f}  {x['km']:4.1f} km  {sc:>4}  {x['name'][:52]}")
    if r["sources"].get("wego", {}).get("count"):
        print("\n" + H.FEE_NOTE)
    if not total and failed:
        print("\nNo hotels returned, and at least one source failed: this does not mean there are none.")
    return code


if __name__ == "__main__":
    raise SystemExit(run_cli(_main))
