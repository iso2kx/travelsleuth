"""Trip.com value checks: area-scoped hotel search + per-hotel room/review/photo inspection.

Why: cheapest-first city lists in big Chinese cities are all suburbs, and the list card hides the
things that decide value for a traveller (window, m2, complaint themes, real room photos).

  # 1. hotels near a POI (metro station / street), cheapest first, 8+ private rooms
  python scripts/tripcom_value.py area "Wuhan, Hubei, China" "Jianghan Road" 2027-04-14 2027-04-17 --top 30
  # 2. inspect finalists: cheapest rooms' specs, subscores, complaint summary, recent reviews, photo grid
  python scripts/tripcom_value.py inspect 2027-10-21 2027-10-24 <hotelId> <hotelId> --photos
  python scripts/tripcom_value.py selftest
Needs a browser the script can drive (browser.py finds or starts one; --port N to choose).
Searches are for 1 adult, 1 room, private rooms, guest score 8+ (Trip.com list filters).
Photo grids -> ~/.cache/travelsleuth/hotelimgs/grid_<hotelId>.jpg (FTP_PHOTO_DIR to change) ;
view them before recommending. Needs ffmpeg on PATH (or FFMPEG=/path/to/ffmpeg).
"""
import argparse, json, os, re, shutil, subprocess, sys, time, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import hotel_verify as hv  # noqa: E402
from _common import InputError, check_dates, clean, parse_amount, run_cli  # noqa: E402
from settings import user_path  # noqa: E402
import transport  # noqa: E402

PORT = None  # set in main(): --port, else browser.py
OUT = os.environ.get("FTP_PHOTO_DIR") or user_path("cache", "hotelimgs")
FF = os.environ.get("FFMPEG") or "ffmpeg"
CUR = None  # set in main(): --currency, else your settings.py currency
W, H, COLS, MAXIMG = 450, 300, 4, 16          # 450x300 cells: 400x267 broke ffmpeg pad on 3:2 photos

from geo import km  # noqa: E402

# ---------- CDP helpers ----------
def _tab():
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}/json/new?about:blank", method="PUT")
    tab = json.load(urllib.request.urlopen(req, timeout=8))
    s = hv._ws(tab, PORT); s.settimeout(60)
    return tab, hv._mk(s)


def _close(tab):
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/close/{tab['id']}", timeout=5)
    except Exception:
        pass


def _ev(cdp, expr):
    r = cdp("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True})["result"]
    return r.get("result", {}).get("value")


# ---------- area search ----------
def filter_near(rows, lat, lon, max_km=None):
    """Rows with coordinates, each tagged with km from (lat, lon); drop rows without coords or outside max_km."""
    out = []
    for r in rows:
        if r.get("lat") is None or r.get("lon") is None:
            continue
        d = km((r["lat"], r["lon"]), (lat, lon))
        if max_km is not None and d > float(max_km):
            continue
        out.append({**r, "km": round(d, 2)})
    return out


def resolve_poi(keyword, city=None):
    """keyword -> (poiId, lat, lon, name) via Trip.com's own suggest API (prefers a metro-station hit).

    Passing city makes ambiguous names resolve in that city ("Opera House" + Sydney -> Sydney
    Opera House, not Ho Chi Minh City's Opera House Metro Station). A hit outside the city is dropped."""
    import geo
    queries, area = [f"{keyword}, {city}", keyword] if city else [keyword], None
    if city:
        try:
            area = geo.city_area(city)
        except geo.GeoUnavailable as e:
            print(f"⚠️ {e}: check that the place found is in {city}", file=sys.stderr)
        if area is None:
            queries = queries[:1]  # without the city's position, the bare name can be anywhere
    tab, cdp = _tab()
    hits = []
    try:
        cdp("Page.enable", {})
        cdp("Page.navigate", {"url": f"https://www.trip.com/hotels/?locale={hv._locale()}&curr={CUR}"})
        hv._wait_origin_ready(cdp, "trip.com", 7)
        for q in queries:
            body = {"queryInfo": {"keyword": q, "actionType": "destination"},
                    "head": {"platform": "PC", "cver": "0", "bu": "IBU", "group": "trip", "locale": "en-XX", "currency": "USD", "isSSR": False}}
            js = ("(async()=>{const r=await fetch('/restapi/soa2/34951/getHotelKeywords',{method:'POST',credentials:'include',"
                  "headers:{'content-type':'application/json'},body:" + json.dumps(json.dumps(body)) + "});return JSON.stringify(await r.json())})()")
            raw = _ev(cdp, js)
            if not isinstance(raw, str):  # the puzzle page is not the JSON that the tool asked for
                raise RuntimeError(hv._blocked(cdp) or "Trip.com's place search gave no answer that the tool can read")
            ks = (((json.loads(raw).get("data") or {}).get("mainKeywordList") or {}).get("keywords")) or []
            for k in ks:
                c = (k.get("keyword") or {}).get("keywordContentInfo") or {}
                g = next((x for x in c.get("coordinateItemList") or [] if x.get("coordinateType") == "NORMAL"), {})
                if not g.get("latitude") or c.get("tripType") == "H":       # H = a hotel, not an area
                    continue
                lat, lon = float(g["latitude"]), float(g["longitude"])
                if area is None or geo.in_city(area, lat, lon):
                    hits.append((c.get("tripType"), str(c.get("keywordId")), lat, lon, c.get("keyword")))
            if hits:
                break
    finally:
        _close(tab)
    if not hits:
        # Trip.com's suggest service is city/POI biased; fall back to OSM/Nominatim for a
        # coordinate-only area. area_rows then uses the city list with a km radius because
        # there is no Trip.com POI id to filter on.
        p = geo.resolve(city, keyword)
        if p:
            return "", float(p["lat"]), float(p["lon"]), p["name"] or keyword
        raise SystemExit(f"no area POI for {keyword!r}{f' in {city}' if city else ''}: try the metro-station name")
    if re.search(r"(?i)station|metro|subway|underground|train|ferry|bus|airport", keyword):
        hits.sort(key=lambda h: h[0] != "MT")                     # station first when asked for one
    else:
        hits.sort(key=lambda h: (h[0] == "MT", h[0] not in ("LM", "Z", "N")))  # area/landmark first
    return hits[0][1:]


def area_rows(city, keyword, ci, co, max_pages=10, max_km=2.0, poi=None, adults=1, rooms=1, children=0,
              children_ages=(), private_only=True, min_score=8):
    """Hotels near a POI, with a country-independent fallback.

    Trip.com's own POI filter (`50~<id>*50*<lat|lon|name|id|2>`) returns hotels in China but
    returns nothing for cities outside it. When that happens, search the city normally and keep
    the hotels within max_km of the resolved point. Returns a dict; prints nothing.

    poi may be an already-resolved {"id", "lat", "lon", "name"} dict (area_search supplies one
    when the caller gave --near); without an id the server POI filter is skipped."""
    if poi and poi.get("lat") is not None and poi.get("lon") is not None:
        pid = str(poi.get("id") or "")
        lat, lon, name = poi["lat"], poi["lon"], poi.get("name") or keyword
    else:
        pid, lat, lon, name = resolve_poi(keyword, city)
    nights = check_dates(ci, co, hotel=True)  # calendar days: seconds // 86400 lost a night when clocks go forward
    rows, err, url = [], None, ""
    def clean(rs):
        # Trip.com's 'private' list filter still lets dorm beds through (a hostel quad dorm, Oct 2026)
        rs = [r for r in rs if r.get("lat") and not (private_only and (r.get("room_type") == "dorm"
              or hv.DORM.search((r.get("room_name") or "") + " " + (r.get("unit") or ""))))]
        return filter_near(rs, lat, lon, max_km)

    def try_scrape(extra_filter):
        orig = hv._tripcom_list_filters
        if extra_filter:
            hv._tripcom_list_filters = lambda *a, **k: orig(*a, **k) + extra_filter
        try:
            return hv._tripcom_scrape(city, ci, co, CUR, adults, rooms, children, nights, PORT, children_ages=children_ages,
                                      private_only=private_only, min_score=min_score, max_pages=max_pages)
        finally:
            hv._tripcom_list_filters = orig

    fallback = False
    if pid:
        # Chinese/legacy POI scope.
        val = urllib.parse.quote(f"{lat}|{lon}|{name}|{pid}|2")
        rows, err, url = try_scrape(f",50~{pid}*50*{val}")
        rows = clean(rows)
    if pid and not rows and not hv.is_block(err):
        # International zone/landmark scope captured from Trip.com's own UI (Times Square, NYC):
        # 50~8~<id>*8*<id>~lat~lon~1. Works for zones/landmarks, not every station.
        rows, err, url = try_scrape(f",50~8~{pid}*8*{pid}~{lat}~{lon}~1")
        rows = clean(rows)
    if not rows and not hv.is_block(err):  # after a human check, do not ask Trip.com again
        fallback = True
        rows, err, url = try_scrape(None)
        rows = clean(rows)
    return {"poi": {"id": pid, "lat": lat, "lon": lon, "name": name}, "rows": rows,
            "err": err, "url": url, "fallback": fallback}


def area(city, keyword, ci, co, top, max_pages, max_km=2.0):
    res = area_rows(city, keyword, ci, co, max_pages=max_pages, max_km=max_km)
    p = res["poi"]
    rows, err = res["rows"], res["err"]
    if res["fallback"]:
        print(f"POI filter has no results here; searched the city and kept hotels within {max_km:g} km of {p['name']}")
    print(f"POI {p['name']} ({p['id']}) {p['lat']},{p['lon']} | {len(rows)} rows | err={err}")
    for r in sorted(rows, key=lambda r: r["total"])[:top]:
        hid = r["url"].split("hotelId=")[1].split("&")[0] if "hotelId=" in (r.get("url") or "") else "?"
        print(f"{CUR} {r['total']:>5} | {r.get('score')}/{r.get('review_count') or 0:>5} | cln {(r.get('subscores') or {}).get('Cleanliness')}"
              f" | {r.get('km', 0):4.1f}km | cxl {'Y' if r.get('free_cancellation') else 'n'}"
              f" | id {hid} | {r['name'][:48]} | {(r.get('room_name') or r.get('unit') or '')[:32]}")
    return rows, err


# ---------- inspect ----------
def parse_page(t):
    """Page innerText -> dict. Pure function (selftested)."""
    a = t.find("Choose your room")
    b = t.find("Guest Reviews", max(a, 0))                         # an earlier 'Reviews' link exists: search AFTER rooms
    rooms = []
    for blk in re.split(r"\nReserve\n", t[a:b] if a >= 0 and b > a else ""):
        tot = re.search(r"Total price: [^\d\n]{1,6}(\d[\d.,]*)", blk)      # "USD 105", "US$105.40"
        if not tot:
            continue
        L = [l.strip() for l in blk.splitlines() if l.strip()]
        name = next((l for l in L if re.search(r"(?i)room|suite|studio|apartment|single|double|twin|queen|king", l)
                     and len(l) > 8 and not re.match(r"(?i)^\d+ (single|double|queen|king|futon|twin)", l)
                     and not re.search(r"(?i)rooms with windows|choose your room|room details|room only|room package|1 room ×", l)), None)
        if not name:                                                # repeat rate row of the room above (e.g. +eSIM package)
            continue
        win = ("NO WINDOW" if re.search(r"(?i)no windows?\b|windowless", blk) else
               "window->hallway" if re.search(r"(?i)face hallway|facing the corridor", blk) else
               "SOME rooms windowed" if re.search(r"(?i)some rooms have windows", blk) else
               "window" if re.search(r"(?i)has window|window\(s\)|view\b|french window", blk) else "window ?")
        size = re.search(r"([\d–-]+) ft²", blk)
        m2 = None
        if size:
            nums = [int(x) for x in re.findall(r"\d+", size.group(1))]
            m2 = "-".join(str(round(n * 0.0929)) for n in nums) + " m2"
        bed = next((l for l in L if re.match(r"(?i)^\d+ (single|double|queen|king|futon|twin)", l)), "")
        rooms.append({"total": round(parse_amount(tot.group(1), CUR) or 0), "name": name[:80], "window": win, "m2": m2, "bed": bed,
                      "floor": (re.search(r"Floor: ([^\n]+)", blk) or [None, ""])[1],
                      "smoking": "smoking" if re.search(r"\nSmoking Permitted", blk) else "",
                      "shared_bath": bool(re.search(r"(?i)shared bath", blk)),
                      "free_cxl": "Free Cancellation" in blk})
    r = t[b:b + 8000] if b > 0 else ""
    sub = dict(re.findall(r"\n(Cleanliness|Amenities|Location|Service)\n([\d.]+)", r))
    total = re.search(r"([\d,]+) verified reviews", r)
    sugg = re.search(r"Guest Suggestion \((\d+)\)\n(.+)", r)
    summ = re.search(r"Powered by AI\n(.+?)\n(.+?)\n", r)
    revs = re.findall(r"\n(\d+\.\d)\n(?:[^\n]*\n){0,4}?([^\n]{40,700})\nOriginal Text[^\n]*\nPosted ([A-Za-z]+ \d+, \d{4})", r)
    n_total = int(total.group(1).replace(",", "")) if total else 0
    n_comp = int(sugg.group(1)) if sugg else 0
    return {"rooms": rooms, "sub": sub, "reviews_total": n_total,
            "complaints": n_comp, "complaint_pct": round(100 * n_comp / n_total, 1) if n_total else None,
            "complaint_text": sugg.group(2)[:300] if sugg else "",
            "ai_summary": " / ".join(summ.groups()) if summ else "",
            "recent": [(s, p, x[:220]) for s, x, p in revs[:5]],
            "opened": (re.search(r"Opened: (\d{4})", t) or [None, None])[1],
            "renovated": (re.search(r"Renovated: (\d{4})", t) or [None, None])[1],
            "metro": re.search(r"Subway station: ([^\n]+)\n\(([^)]+)\)", t).groups() if re.search(r"Subway station: ([^\n]+)\n\(([^)]+)\)", t) else None,
            "local_name": (re.search(r"Local hotel name: ([^\n]+)", t) or [None, None])[1],
            # which guests the property accepts (Property Policies -> Guests Accepted); some China properties
            # accept only mainland / HK / Macau / Taiwan guests
            "guests": ("ALL countries" if re.search(r"(?i)guests from all countries", t) else
                       "MAINLAND/HK-MO-TW ONLY" if re.search(r"(?i)only (accepts|accept|welcomes?)[^\n]{0,40}mainland|mainland chinese citizens", t)
                       else "unknown")}


def _album_bases(cdp):
    _ev(cdp, r"""(()=>{const e=[...document.querySelectorAll('*')].find(x=>x.children.length<3&&/See All \d+ Photos|All photos/i.test(x.innerText||''));if(e)e.click()})()""")
    time.sleep(4)
    _ev(cdp, r"""(()=>{const e=[...document.querySelectorAll('[role=tab],li,button,span,div')].find(x=>x.children.length<2&&/^(Rooms?|Guest ?rooms?)\s*\(?\d*\)?$/i.test((x.innerText||'').trim()));if(e)e.click()})()""")
    time.sleep(3)
    for _ in range(8):
        _ev(cdp, "document.querySelectorAll('*').forEach(e=>{if(e.scrollHeight>e.clientHeight+50&&getComputedStyle(e).overflowY.match(/auto|scroll/))e.scrollTop+=1500})")
        time.sleep(0.7)
    imgs = _ev(cdp, r"[...new Set([...document.querySelectorAll('img')].map(i=>i.currentSrc||i.src))].filter(s=>/tripcdn.com\/images\//.test(s))") or []
    bases = []
    for u in imgs:
        m = re.match(r"(https://[^/]+/images/[0-9a-zA-Z]+?)(_[RWC]_\d+_\d+.*)?\.(jpg|png|webp)$", u)
        if m and m.group(1) not in bases and not re.search(r"_(W|R)_(40|58|80)_", u):
            bases.append(m.group(1))
    return bases


def photo_grid(hid, bases):
    if not str(hid).isdigit():
        raise SystemExit(f"hotel id must be digits, got {hid!r}")
    os.makedirs(OUT, exist_ok=True)
    files = []
    for i, b in enumerate(bases[:MAXIMG]):
        f = os.path.join(OUT, f"{hid}_{i}.jpg")
        try:
            raw = transport.request_bytes(
                b + "_R_600_400_R5_D.jpg", source="tripcom_image",
                policy=transport.HttpPolicy(retries=0, timeout=15, min_gap=0, headers={
                    "User-Agent": "Mozilla/5.0", "Referer": "https://www.trip.com/"}))
            open(f, "wb").write(raw); files.append(f)
        except Exception:
            pass
    n = len(files)
    if n < 2:
        return None
    inp = sum([["-i", f] for f in files], [])
    fc = "".join(f"[{i}:v]scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:-1:-1,setsar=1,format=yuvj420p,"
                 f"drawtext=text='{i + 1}':x=8:y=8:fontsize=28:fontcolor=yellow:box=1:boxcolor=black@0.6[v{i}];" for i in range(n))
    fc += "".join(f"[v{i}]" for i in range(n)) + "xstack=inputs=%d:layout=%s:fill=black" % (n, "|".join(f"{(i % COLS) * W}_{(i // COLS) * H}" for i in range(n)))
    out = os.path.join(OUT, f"grid_{hid}.jpg")
    r = subprocess.run([FF, "-y", "-loglevel", "error", *inp, "-filter_complex", fc, "-frames:v", "1", "-update", "1", out], capture_output=True, text=True)
    return out if r.returncode == 0 else None


def inspect(hid, ci, co, photos):
    tab, cdp = _tab()
    try:
        cdp("Page.enable", {})
        cdp("Page.navigate", {"url": f"https://www.trip.com/hotels/detail/?hotelId={hid}&checkIn={ci}&checkOut={co}&adult=1&crn=1&curr={CUR}&locale={hv._locale()}"})
        hv._wait_for(lambda: "Choose your room" in (_ev(cdp, "document.body.innerText") or "") or hv._blocked(cdp), 9)
        for y in range(0, 12000, 1500):
            _ev(cdp, f"window.scrollTo(0,{y})"); time.sleep(0.8)
        time.sleep(2)
        blocked = hv._blocked(cdp)
        if blocked:
            raise RuntimeError(blocked)

        def read():
            nonlocal text
            text = clean(_ev(cdp, "document.body.innerText") or "")
            return parse_page(text)["rooms"]
        text = ""
        hv._wait_for(read, 7)  # the rooms can come late; a hotel that is full never lists any
        title = (_ev(cdp, "document.title") or "").split(" - ")[0]
        d = parse_page(text)
        d["grid"] = photo_grid(hid, _album_bases(cdp)) if photos else None
    finally:
        _close(tab)
    d["title"], d["url"] = title, f"https://www.trip.com/hotels/detail/?hotelId={hid}&checkIn={ci}&checkOut={co}&adult=1&crn=1&curr={CUR}"
    return d


def show(d):
    print(f"\n#### {d['title']}  ({d.get('local_name') or ''})\n  {d['url']}")
    if not d["rooms"]:
        print("  NO ROOMS READ: sold out for these dates, or the page did not load. Open the link to check.")
    for r in d["rooms"][:3]:
        print(f"  ROOM {CUR} {r['total']} | {r['name'][:60]} | {r['window']} | {r['m2']} | {r['bed']} | floor {r['floor']} {r['smoking']}"
              f"{' | SHARED BATH' if r['shared_bath'] else ''} | {'free cxl' if r['free_cxl'] else 'NON-REFUNDABLE'}")
    print(f"  SUBSCORES {d['sub']} | opened {d['opened']} reno {d['renovated']} | metro {d['metro']} | guests: {d['guests']}")
    print(f"  COMPLAINTS {d['complaints']}/{d['reviews_total']} ({d['complaint_pct']}%): {d['complaint_text']}")
    print(f"  AI: {d['ai_summary'][:260]}")
    for s, p, x in d["recent"]:
        print(f"  REV {s} ({p}) {x}")
    if d.get("grid"):
        print(f"  PHOTOS {d['grid']}")


def selftest():
    t = ("x\nChoose your room\nFree cancellation\nRooms with windows\n4\nLowest price with free cancellation\n"
         "Budget Queen Room (Smart Control)\n1 double bed\nNo windows\nSome non-smoking rooms\n129–161 ft²\nFloor: 5\n"
         "Private bathroom\nFree Cancellation before 8:00 PM, Oct 21\nUSD 33\nTotal price: USD 105\n1 room × 3 nights\nReserve\n"
         "Free cancellation\nRoom package\neSIM\nTotal price: USD 107\n1 room × 3 nights incl. taxes & fees\nReserve\n"
         "Cozy Queen Room\n1 queen bed\nCourtyard view\nSmoking Permitted\n452 ft²\nFloor: 3-15\nTotal price: USD 130\nReserve\n"
         "Guest Reviews\n9.3\n/10\n2,198 verified reviews\nCleanliness\n9.3\nLocation\n9.2\nPowered by AI\nNo negatives.\nNear metro.\n"
         "Guest Suggestion (67)\nSome customers suggest noise.\nWhat guests say\nGuest User\n10.0\nChina\nSolo traveler\n"
         "The room was clean and tidy and the subway is right outside the door.\nOriginal TextTranslation provided by AI\nPosted September 29, 2026\n")
    d = parse_page(t)
    assert [r["total"] for r in d["rooms"]] == [105, 130], d["rooms"]          # package repeat row dropped
    assert d["rooms"][0]["window"] == "NO WINDOW" and d["rooms"][0]["m2"] == "12-15 m2"
    assert d["rooms"][1]["window"] == "window" and d["rooms"][1]["smoking"] == "smoking"
    assert d["sub"] == {"Cleanliness": "9.3", "Location": "9.2"} and d["reviews_total"] == 2198
    assert d["complaints"] == 67 and d["complaint_pct"] == 3.0
    assert d["recent"] and d["recent"][0][1] == "September 29, 2026"
    assert d["guests"] == "unknown"
    assert parse_page(t + "\nGuests Accepted\nGuests from all countries/regions are welcome at this property\n")["guests"] == "ALL countries"
    print("selftest ok")


def main(argv):
    global CUR, PORT
    ap = argparse.ArgumentParser()
    sp = ap.add_subparsers(dest="cmd", required=True)
    a = sp.add_parser("area"); a.add_argument("city"); a.add_argument("keyword"); a.add_argument("checkin"); a.add_argument("checkout")
    a.add_argument("--top", type=int, default=30); a.add_argument("--pages", type=int, default=10); a.add_argument("--json")
    a.add_argument("--km", type=float, default=2.0, help="radius for the city fallback when Trip.com has no POI filter (default 2)")
    i = sp.add_parser("inspect"); i.add_argument("checkin"); i.add_argument("checkout"); i.add_argument("ids", nargs="+")
    i.add_argument("--photos", action="store_true"); i.add_argument("--json")
    sp.add_parser("selftest")
    for p in (a, i):
        p.add_argument("--currency", default=None, help="default: your settings.py currency")
        p.add_argument("--port", type=int, default=None, help="browser debugging port (default: browser.py)")
    x = ap.parse_args(argv)
    if x.cmd != "selftest":
        check_dates(x.checkin, x.checkout, hotel=True)
        for hid in getattr(x, "ids", []):
            if not hid.isdigit():
                raise InputError(f"hotel id must be digits (the hotelId= part of a Trip.com link), got {hid!r}")
        if getattr(x, "photos", False) and not shutil.which(FF):
            raise InputError(f"--photos needs ffmpeg, and {FF!r} was not found: install it or set FFMPEG")
        import settings as _S
        if x.cmd == "area" and x.km <= 0:
            raise InputError(f"--km must be greater than 0, got {x.km}")
        CUR = _S.cur(x.currency)
        PORT = hv._port(x.port)
    if x.cmd == "selftest":
        selftest()
    elif x.cmd == "area":
        rows, err = area(x.city, x.keyword, x.checkin, x.checkout, x.top, x.pages, max_km=x.km)
        if x.json:
            json.dump(rows, open(x.json, "w", encoding="utf-8"), ensure_ascii=False)
        return 0 if rows else 2 if err else 1
    else:
        res = []
        for hid in x.ids:
            d = inspect(hid, x.checkin, x.checkout, x.photos); show(d); res.append(d)
        if x.json:
            json.dump(res, open(x.json, "w", encoding="utf-8"), ensure_ascii=False)
        return 0 if any(d["rooms"] for d in res) else 2  # no rooms read: sold out, or the page did not load


if __name__ == "__main__":
    raise SystemExit(run_cli(main))
