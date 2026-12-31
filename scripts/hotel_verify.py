#!/usr/bin/env python
"""hotel_verify.py — REAL dated hotel prices + availability, live on Booking.com, Agoda and Trip.com (browser).

Unlike hotel_fares.py (Google Hotels), this returns prices for your EXACT dates,
confirms the room actually appears for that span, and classifies room TYPE
(dorm bed vs private room) — the three things Google Hotels list cards cannot do.

WHY THIS EXISTS
  Google Hotels overview cards always quote a "tonight, 1 night"
  rate and ignore the date params entirely (verified: the ths protobuf carries
  the dates correctly, but the overview endpoint returns today's 1-night price).
  They also never check availability, so sold-out hotels still show a price.
  Booking.com's search URL honors checkin/checkout, so it is the truth source.

REQUIREMENTS
  A Chromium browser the script can drive (Chrome DevTools Protocol). browser.py finds one: your
  FTP_CDP_URL / "browser" setting, agent-browser, a browser on a common debugging port, or an
  installed Chrome/Edge started off-screen with an EMPTY profile. No account or login is used.
  Use a WINDOWED browser: Booking.com sends headless Chrome a page with no hotels (tested 2026-12-16).

USAGE
  python hotel_verify.py CITY CHECKIN CHECKOUT [--currency EUR] [--private] [--port N]
  python hotel_verify.py "Lisbon, Portugal" 2027-04-14 2027-04-17 --currency EUR
  python hotel_verify.py "Lisbon, Portugal" 2027-04-14 2027-04-17 --private   # private/entire-place only

OUTPUT
  JSON: cheapest-first list with total, per-night, room TYPE (dorm/private),
  review score, distance-from-centre, and the direct /hotel/ property URL.
"""
import json, urllib.request, socket, base64, os, struct, time, urllib.parse, re, sys, argparse, uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import (InputError, cache_get, cache_set, clean, check_dates, check_party, fold,  # noqa: E402
                     normalize_currency, parse_amount, run_cli)
import transport  # noqa: E402

# "8-Bed Female Room" is a dorm; "2-Bedroom Apartment" and "3-Bed Apartment" are not
DORM = re.compile(r"bed in|dormitory|\bdorm\b|\bbunk\b|mixed dorm|capsule|\bpod\b|"
                  r"\d+-bed\b(?!\s+(?:apartment|flat|house|home|villa|condo|suite|studio|chalet|bungalow|townhouse|"
                  r"cottage|cabin|loft|penthouse|duplex))", re.I)
PRIV = re.compile(r"private|double|twin|single|studio|apartment|suite|triple|family|deluxe|"
                  r"standard|\broom\b|\bking\b|\bqueen\b|superior|villa|cabin|loft|"
                  r"entire (?:place|home|unit)", re.I)


def _ws(page, port):
    # take the path from "/devtools/": the /json/new reply can carry "ws://localhost/devtools/page/<id>"
    # with NO port (Chrome 157, 18 Dec 2026), and splitting on the port then raised IndexError
    path = "/devtools/" + page["webSocketDebuggerUrl"].split("/devtools/", 1)[1]
    s = socket.create_connection(("127.0.0.1", port), timeout=20)
    k = base64.b64encode(os.urandom(16)).decode()
    s.sendall((f"GET {path} HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\n"
               f"Connection: Upgrade\r\nSec-WebSocket-Key: {k}\r\n"
               f"Sec-WebSocket-Version: 13\r\n\r\n").encode())
    head = b""
    while not head.endswith(b"\r\n\r\n"):  # byte by byte: never swallow the start of the first frame
        c = s.recv(1)
        if not c:
            break
        head += c
    if b" 101 " not in head.split(b"\r\n", 1)[0]:
        s.close()
        raise ConnectionError(f"the browser refused the connection: {head[:80]!r}")
    return s


# A single reusable tab id, tagged so we can find/reuse/clean it across calls
# instead of leaking a fresh tab on every verify().
_REUSE_URL_TAG = "about:blank#ftp-hotel-verify"


def _close_tab(tab_id, port):
    """Close a CDP tab by id (best-effort)."""
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/json/close/{tab_id}", method="GET")
        req.add_header("Host", "localhost")
        urllib.request.urlopen(req, timeout=5).read()
    except Exception:
        pass


def _open_or_reuse_tab(port, fresh=False):
    """Return (tab_dict, created_bool). Reuse our tagged scratch tab if it's still
    open; otherwise open a fresh one tagged so the next call reuses it. This stops
    the tab-leak where every call spawned a new tab that never got closed."""
    if fresh:       # concurrent merchants: each gets its own tab, never the shared one
        _tag = _REUSE_URL_TAG + "-par"
    else:
        _tag = _REUSE_URL_TAG
        try:
            targets = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=5))
            for t in targets:
                if t.get("type") == "page" and t.get("url", "").endswith("#ftp-hotel-verify"):
                    return t, False
        except Exception:
            pass
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/json/new?{urllib.parse.quote(_tag, safe='#:/?=')}",
        method="PUT")
    req.add_header("Host", "localhost")
    tab = json.load(urllib.request.urlopen(req, timeout=8))
    # NOTE: never call Target.activateTarget / Page.bringToFront here. Verification
    # is background work -- stealing focus interrupts whatever the user is doing.
    # browser.py starts its own browser off-screen for the same reason.
    return tab, True


def _mk(s):
    st = {"id": 0}
    def send(p):
        d = p.encode(); h = bytearray([0x81]); n = len(d); m = os.urandom(4)
        if n < 126: h.append(0x80 | n)
        elif n < 65536: h.append(0x80 | 126); h += struct.pack(">H", n)
        else: h.append(0x80 | 127); h += struct.pack(">Q", n)
        h += m; s.sendall(bytes(h) + bytes(b ^ m[i % 4] for i, b in enumerate(d)))
    def exactly(n):
        """recv() can return less than asked, and b"" for ever once the tab is gone."""
        buf = bytearray()
        while len(buf) < n:
            part = s.recv(n - len(buf))
            if not part:
                raise ConnectionError("the browser tab closed the connection")
            buf += part
        return bytes(buf)
    def recv():
        msg = b""
        while True:
            b0, b1 = exactly(2); ln = b1 & 0x7F
            if ln == 126: ln = struct.unpack(">H", exactly(2))[0]
            elif ln == 127: ln = struct.unpack(">Q", exactly(8))[0]
            data = exactly(ln)
            if b0 & 0x0F == 8:
                raise ConnectionError("the browser tab closed the connection")
            if b0 & 0x0F in (9, 10):  # ping / pong
                continue
            msg += data
            if b0 & 0x80:  # last fragment
                return json.loads(msg.decode())
    def cdp(m, p=None):
        st["id"] += 1
        send(json.dumps({"id": st["id"], "method": m, "params": p or {}}))
        while True:
            x = recv()
            if x.get("id") == st["id"]:
                return x
    return cdp


def _attach(port, fresh=False):
    """Open (or reuse) a tab and connect a CDP session to it: (tab, socket, cdp). Each call returns
    its own websocket and request-id counter, so sessions are safe to use from separate threads."""
    tab, _c = _open_or_reuse_tab(port, fresh=fresh)
    if not fresh:
        # the tab's target can take a moment to show in /json; poll for it instead of a blind 1 s sleep
        end = time.time() + 2.0
        while True:
            try:
                tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=5))
                found = next((t for t in tabs if t["id"] == tab["id"]), None)
                if found:
                    tab = found
                    break
            except Exception:
                pass
            if time.time() >= end:
                break
            time.sleep(0.05)
    s = _ws(tab, port)
    cdp = _mk(s)
    if fresh:
        # Parallel tabs are background tabs: Chrome throttles them, and lazy-loaded hotel cards
        # stop arriving on scroll (Las Vegas, 18 Dec 2026: Booking 19 hotels in parallel vs 36
        # alone). Tell each tab it is focused and active. This does not steal the user's focus.
        for m, prm in (("Emulation.setFocusEmulationEnabled", {"enabled": True}),
                       ("Page.setWebLifecycleState", {"state": "active"})):
            try:
                cdp(m, prm)
            except Exception:
                pass
    return tab, s, cdp


def _per_hotel(items, fn, port, workers=3):
    """Run fn(item, get_cdp) for each item over up to `workers` threads, each with its own lazily
    opened tab + websocket (opened only if fn calls get_cdp(), closed when its share is done)."""
    items = list(items)
    if not items:
        return

    def work(chunk):
        box = {}

        def get_cdp():
            if "cdp" not in box:
                from browser_session import BrowserSession
                box["sess"] = BrowserSession(port, fresh=True)
                box["cdp"] = box["sess"].cdp
            return box["cdp"]
        try:
            for it in chunk:
                try:
                    fn(it, get_cdp)
                except Exception as e:      # one hotel failing must not drop the others
                    who = it.get("name") if isinstance(it, dict) else it
                    _dbg(f"{getattr(fn, '__name__', 'per-hotel step')} failed for {who!r}: "
                         f"{type(e).__name__}: {e}")
        finally:
            if box.get("sess"):
                box["sess"].close()
    n = max(1, min(workers, len(items)))
    chunks = [items[i::n] for i in range(n)]
    if n == 1:
        work(chunks[0]); return
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=n) as ex:
        list(ex.map(work, chunks))


def _ev(cdp, expr, await_promise=False):
    """Runtime.evaluate returning the value (None when the page is mid-navigation or errors)."""
    p = {"expression": expr, "returnByValue": True}
    if await_promise:
        p["awaitPromise"] = True
    try:
        return cdp("Runtime.evaluate", p).get("result", {}).get("result", {}).get("value")
    except Exception:
        return None


_CHALLENGE = re.compile(r"verif(?:y|ication)|captcha|robot|unusual traffic|access denied|just a moment|security check", re.I)
_NO_RESULTS = re.compile(r"\b(?:0|no)\s+(?:exact\s+|available\s+)?(?:properties|hotels|results|matches|stays)\b"
                         r"|could(?:n['\u2019]t| not) find any", re.I)


_ASKS_HUMAN = "asks for a human check"


def is_block(err):
    """Whether a site's error is its human check: the caller must not ask the site again then."""
    return _ASKS_HUMAN in (err or "")


def _page(cdp):
    """(host, title, text) of the page that the tab shows; empty strings when it cannot be read."""
    v = _ev(cdp, "JSON.stringify([location.hostname,document.title,(document.body||{}).innerText||''])")
    try:
        host, title, text = json.loads(v)
        return str(host), str(title), str(text)
    except (TypeError, ValueError):
        return "", "", ""


def _blocked(cdp):
    """A message when the site shows its human check in place of the page, else None. The tool never
    answers such a check."""
    host, title, text = _page(cdp)
    if host.startswith("verify.") or _CHALLENGE.search(title) or (len(text) < 1500 and _CHALLENGE.search(text)):
        return (f"{host or 'the site'} {_ASKS_HUMAN}, which this tool does not answer. "
                "Open the site in your own browser, or try again later")
    return None


def _empty_reason(cdp, cards):
    """Why a loaded results page gave no hotels: an error message, or None when the site itself says
    that it has none. `cards`: how many hotels the page did list."""
    why = _blocked(cdp)
    if why or (not cards and _NO_RESULTS.search(_page(cdp)[2])):
        return why
    if cards:
        return f"the page lists {cards} hotels, but none with a price that the tool can read"
    return "the page shows no hotels and does not say that there are none (a block, a slow page or a site change)"


def _wait_for(fn, timeout, interval=0.3):
    """Call fn() now, then every `interval` s until it returns truthy or `timeout` s pass. Returns the last value."""
    end = time.time() + timeout
    while True:
        v = fn()
        if v or time.time() >= end:
            return v
        time.sleep(interval)


def _wait_origin_ready(cdp, host, timeout):
    """Wait until the tab shows a page on `host` whose DOM has loaded (cookies/state a same-origin
    fetch needs). Replaces fixed 7-9 s sleeps after navigating to a site's home page."""
    js = ("(()=>location.hostname.indexOf(%s)>=0 && (document.readyState==='complete' || "
          "(document.readyState==='interactive' && document.cookie.length>0)))()" % json.dumps(host))
    return bool(_wait_for(lambda: _ev(cdp, js) is True, timeout))


def _wait_stable(cdp, expr, timeout, interval=0.3, need=2, min_wait=0.6):
    """Poll expr (JS returning a JSON-able signature, e.g. scrollHeight+card count) until it is
    unchanged across `need` consecutive comparisons or `timeout` s pass. Returns the last value."""
    t0 = time.time()
    prev, same = None, 0
    while True:
        v = _ev(cdp, expr)
        same = same + 1 if (v is not None and v == prev) else 0
        prev = v
        el = time.time() - t0
        if (same >= need and el >= min_wait) or el >= timeout:
            return v
        time.sleep(interval)


SCRAPE = r"""
(() => {
  const cards = Array.from(document.querySelectorAll('[data-testid="property-card"]'));
  const out = [];
  for (const c of cards) {
    const g = (id) => { const e=c.querySelector('[data-testid="'+id+'"]'); return e?(e.innerText||'').trim():''; };
    const name = g('title');
    let price = g('price-and-discounted-price');
    if(!price){const m=c.innerText.match(/(?:S\$|US\$|€|\$|£)\s?[\d.,]+/);if(m)price=m[0];}
    const score = g('review-score');
    const dist = g('distance');
    const unit = g('recommended-units').replace(/\n/g,' | ');
    const addr = g('address-link');
    const config = g('property-card-unit-configuration');
    const taxes = g('taxes-and-charges');
    // star class (big hotels expose an aria-label like "4 out of 5 stars" / "4-star hotel")
    const starEl = c.querySelector('[aria-label*="star"]');
    let star = '';
    if(starEl){ const m=(starEl.getAttribute('aria-label')||'').match(/(\d)\s*(?:out of 5 )?star/i); if(m) star=m[1]; }
    const txt = c.innerText;
    const beach = (txt.match(/[\d.]+\s*km from beach/i)||[''])[0];
    const left  = (txt.match(/(?:only\s*)?\d+\s+left at this price/i)||txt.match(/We have \d+ left/i)||[''])[0];
    const a = c.querySelector('a[href*="/hotel/"]');
    const href = a ? a.href.split('?')[0] : '';
    if(name) out.push({
      name, price,
      score: score.replace(/\n/g,' ').trim(),
      dist, unit: unit.slice(0,140),
      addr, config: config.slice(0,90), taxes, star, beach, left,
      cancel: /free cancellation/i.test(txt),
      prepay: /no prepayment/i.test(txt),
      newbadge: /New to Booking/i.test(txt),
      href,
    });
  }
  return JSON.stringify(out);
})()
"""


AGODA_SCRAPE = r"""
(() => {
  const cards = Array.from(document.querySelectorAll(
    'li.PropertyCard, [data-selenium="hotel-item"], ol.hotel-list-container > li'));
  const out = [];
  const seen = new Set();
  for (const c of cards) {
    const q = (s) => { const e = c.querySelector(s); return e ? (e.innerText||'').trim() : ''; };
    const txt = (c.innerText || '').replace(/\s+/g, ' ');
    const name = q('[data-selenium="hotel-name"]');
    if (!name || seen.has(name)) continue;
    seen.add(name);
    // price: display-price is the bare number, final-price includes the currency.
    // Never fall back to a bare regex over the card — it grabs the struck-out
    // "Original price" and silently reports a fare nobody can book.
    let price = q('[data-selenium="display-price"]')
             || q('[data-selenium="fpc-room-price"]')
             || q('[data-selenium="final-price"]');
    // review block reads "Average rating Exceptional 9.1 out of 10 with 7,849 reviews"
    const rv = q('[data-selenium="property-card-review"]')
            || q('[data-selenium="ReviewWithDemographic"]');
    const sm = rv.match(/([\d.]+)\s*out of\s*10/i);
    const rm = rv.match(/with\s*([\d,]+)\s*review/i) || txt.match(/([\d,]+)\s*reviews?/i);
    const scoreOut = (sm ? sm[1] : '') + (rm ? ' | ' + rm[1] + ' reviews' : '');
    const area = q('[data-selenium="area-city-text"]') || q('[data-selenium="area-city"]');
    // distance-to-centre is embedded in the area string: "... - 25.9 km to centre"
    const dm = area.match(/([\d.]+)\s*km to cent/i);
    const unit = q('[data-selenium="room-type-name"]')
              || q('[data-element-name="property-card-room-type"]');
    // star class comes from an aria-label like "4 stars out of 5"
    let sc_star = '';
    const starEl = c.querySelector('[data-selenium="hotel-star-rating"], [aria-label*="stars out of"]');
    if (starEl) {
      const sl = starEl.getAttribute('aria-label') || starEl.innerText || '';
      const mm = sl.match(/(\d)\s*stars? out of/i);
      if (mm) sc_star = mm[1];
    }
    const a = c.querySelector('a[href*="/hotel/"], a[href]');
    const href = a ? (a.href || '').split('?')[0] : '';
    out.push({
      name: name,
      price: price,
      score: scoreOut.trim(),
      dist: dm ? dm[1] + ' km to centre' : '',
      unit: (unit || '').slice(0, 140),
      addr: area.split(' - ')[0],
      taxes: /includes taxes|after taxes/i.test(txt) ? 'includes taxes' : '',
      star: sc_star,
      beach: '',
      left: (txt.match(/only\s*\d+\s*(?:rooms?\s*)?left/i) || [''])[0],
      cancel: /free cancellation|cancel free/i.test(txt),
      prepay: /pay at (the )?(hotel|property)|book now,? pay/i.test(txt),
      newbadge: false,
      href: href
    });
  }
  return JSON.stringify(out);
})()
"""


def _booking_url(city, checkin, checkout, currency, adults, rooms, children, nflt, children_ages=()):
    return (f"https://www.booking.com/searchresults.html?ss={urllib.parse.quote(city)}"
            f"&checkin={checkin}&checkout={checkout}&group_adults={adults}&no_rooms={rooms}"
            f"&group_children={children}{''.join(f'&age={x}' for x in children_ages)}"
            f"&selected_currency={currency}&order=price{nflt}")


_AGODA_TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "agoda_citysearch_template.json")
_AGODA_HEADERS = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "agoda_headers.json")


def _locale(country=None):
    """Trip.com locale for the user's own country (en-US, en-GB...; en-US where Trip.com has no
    English site for that country). Shared with tripcom_flights.py."""
    from tripcom_flights import trip_locale
    return trip_locale(country)


def _origin():
    try:
        import settings as _S
        return (_S.get("country") or "US").upper()
    except Exception:
        return "US"


def _port(port):
    """--port wins; else find a browser (browser.py: your setting, agent-browser, an open port,
    or an installed Chrome started off-screen with an empty profile)."""
    if port:
        return int(port)
    import browser
    return browser.port()


def _haversine_km(lat1, lon1, lat2, lon2):
    """Great-circle km. GraphQL rows carry coords but no distance string."""
    try:
        import math
        r = 6371.0
        p1, p2 = math.radians(lat1), math.radians(lat2)
        dp = math.radians(lat2 - lat1)
        dl = math.radians(lon2 - lon1)
        a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
        return 2 * r * math.asin(math.sqrt(a))
    except Exception:
        return None


def _agoda_headers():
    """Headers for POST /graphql/search.

    Agoda returns HTTP 400 for a bare content-type-only POST: the AG-* headers are
    REQUIRED, not decoration. x-gate-meta is base64 of
    "<epoch_ms>|<uuid4>|/graphql/search" and is regenerated per call -- replaying a
    captured token works today but is exactly the kind of thing that starts 400ing
    later.
    """
    try:
        with open(_AGODA_HEADERS, encoding="utf-8") as f:
            h = dict(json.load(f))
    except Exception:
        h = {"accept": "*/*", "content-type": "application/json",
             "AG-LANGUAGE-LOCALE": "en-us", "AG-PAGE-TYPE-ID": "103", "AG-CID": "-1",
             "AG-REQUEST-ATTEMPT": "1", "AG-RETRY-ATTEMPT": "0"}
    try:
        import settings as _S
        h["ag-debug-override-origin"] = (_S.get("country") or "US").upper()
    except Exception:
        h["ag-debug-override-origin"] = "US"
    gate = f"{int(time.time() * 1000)}|{uuid.uuid4()}|/graphql/search"
    h["x-gate-meta"] = base64.b64encode(gate.encode()).decode()
    h["AG-CORRELATION-ID"] = str(uuid.uuid4())
    h["AG-REQUEST-ID"] = str(uuid.uuid4())
    h["AG-ANALYTICS-SESSION-ID"] = str(uuid.uuid4())
    return h


def _agoda_graphql_rows(city, checkin, checkout, currency, adults, rooms, children,
                        port, city_id, nights, cdp=None, fresh=False, children_ages=()):
    """Query Agoda's own POST /graphql/search (operation `citySearch`) from inside a
    CDP tab, and parse the structured payload.

    Why this exists: the rendered search page does NOT expose room type or the
    tax-exclusive rate, and its data-selenium hooks drift without notice. The
    GraphQL endpoint the page itself calls returns both, plus ~3x the inventory
    (no lazy-render/scroll ceiling). Request body is a captured template with only
    the search fields re-written -- the operation is huge and full of feature flags
    we must not invent.

    Returns (rows, err). Never raises.
    """
    try:
        with open(_AGODA_TEMPLATE, encoding="utf-8") as f:
            body = json.load(f)
    except Exception as e:
        return [], f"missing/unreadable GraphQL template: {e}"

    now = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
    ci_full = f"{checkin}T00:00:00.000Z"
    co_full = f"{checkout}T00:00:00.000Z"

    v = body.get("variables", {})
    try:
        csr = v["CitySearchRequest"]
        csr["cityId"] = int(city_id)
        sc = csr["searchRequest"]["searchCriteria"]
        sc.update({"bookingDate": now, "checkInDate": ci_full,
                   "localCheckInDate": checkin, "los": nights, "rooms": rooms,
                   "adults": adults, "children": children, "childAges": list(children_ages), "currency": currency})
        ps = v["PricingSummaryRequest"]["pricing"]
        ps.update({"bookingDate": now, "checkIn": ci_full, "checkout": co_full,
                   "localCheckInDate": checkin, "localCheckoutDate": checkout,
                   "currency": currency})
        # fresh anonymous ids + the user's own country on every call. The template ships with
        # placeholders only (ipAddress 0.0.0.0; Agoda takes the real address from the connection).
        vid, sid, cc = str(uuid.uuid4()), str(uuid.uuid4()), _origin()
        csr["searchRequest"]["searchContext"].update({"userId": vid, "searchId": sid, "origin": cc, "userOrigin": cc})
        ci_ = v["PricingSummaryRequest"]["context"]["clientInfo"]
        ci_.update({"userId": vid, "searchId": sid, "origin": cc})
        occ = (v.get("ContentSummaryRequest") or {}).get("context", {}).get("occupancy")
        if isinstance(occ, dict) and "checkIn" in occ:
            occ["checkIn"] = ci_full
        if isinstance(occ, dict):
            occ.update({"numberOfAdults": adults, "numberOfChildren": children})
        # the PRICES come from this block, not from searchCriteria: left at the template's 1 adult /
        # 1 room, a --rooms 2 search returned exactly the 1-room prices (Las Vegas, 18 Dec 2026)
        pocc = ps.get("occupancy")
        if isinstance(pocc, dict):
            pocc.update({"adults": adults, "children": children, "childAges": list(children_ages), "rooms": rooms})
    except (KeyError, TypeError) as e:
        return [], f"GraphQL template shape changed, cannot re-template: {e}"

    sess = None
    own_tab = cdp is None       # a caller that already has an agoda.com tab open passes its cdp in
    try:
        if own_tab:
            from browser_session import BrowserSession
            sess = BrowserSession(port, fresh=fresh)
            cdp = sess.cdp
            sess.navigate("https://www.agoda.com/")
            _wait_origin_ready(cdp, "agoda.com", 9)     # was a blind sleep(9)
        js = ("(async()=>{try{const r=await fetch('/graphql/search',{method:'POST',"
              "headers:" + json.dumps(_agoda_headers()) + ","
              "body:" + json.dumps(json.dumps(body, separators=(",", ":"))) + "});"
              "if(!r.ok) return JSON.stringify({__err:'HTTP '+r.status});"
              "const t=await r.text(); return t;}"
              "catch(e){return JSON.stringify({__err:String(e)})}})()")
        r = cdp("Runtime.evaluate", {"expression": js, "awaitPromise": True,
                                     "returnByValue": True})
        raw = r.get("result", {}).get("result", {}).get("value") or ""
    except Exception as e:
        return [], f"CDP/GraphQL call failed: {e}"
    finally:
        if own_tab and sess:
            sess.close()

    if not raw:
        return [], "empty GraphQL response"
    try:
        j = json.loads(raw)
    except Exception as e:
        return [], f"GraphQL response not JSON: {e}"
    if isinstance(j, dict) and j.get("__err"):
        return [], f"GraphQL: {j['__err']}"
    if j.get("errors"):
        return [], f"GraphQL errors: {str(j['errors'])[:200]}"

    props = (((j.get("data") or {}).get("citySearch") or {}).get("properties")) or []
    if not props:
        return [], "GraphQL returned 0 properties (schema drift or genuinely no stock)"

    # city centre = median of returned coords; good enough for a relative distance
    # column and costs no extra request.
    _lats = sorted(x for x in ((((q.get("content") or {}).get("informationSummary") or {})
                                .get("geoInfo") or {}).get("latitude") for q in props)
                   if isinstance(x, (int, float)))
    _lons = sorted(x for x in ((((q.get("content") or {}).get("informationSummary") or {})
                                .get("geoInfo") or {}).get("longitude") for q in props)
                   if isinstance(x, (int, float)))
    centre = ((_lats[len(_lats) // 2], _lons[len(_lons) // 2])
              if _lats and _lons else None)

    rows = []
    for p in props:
        if p.get("soldOut"):
            continue
        c = p.get("content") or {}
        ii = c.get("informationSummary") or {}
        name = ii.get("displayName") or ii.get("defaultName")
        if not name:
            continue
        pricing = p.get("pricing") or {}
        offers = pricing.get("offers") or []
        room = {}
        if offers:
            ro = offers[0].get("roomOffers") or []
            if ro:
                room = ro[0].get("room") or {}
        # Agoda returns BOTH shapes on the same node:
        #   perRoomPerNight -> nightly rate
        #   perBook         -> the whole-stay total for `los` nights
        # Reading perRoomPerNight into "total" understated every multi-night quote by
        # ~N x (found in testing, Aug 2026). Prefer perBook; fall back to nightly x nights.
        excl = incl = None          # per-night
        bexcl = bincl = None        # per-stay
        for pr in (room.get("pricing") or []):
            price = (pr.get("price") or {})
            prpn = price.get("perRoomPerNight") or {}
            excl = ((prpn.get("exclusive") or {}).get("display")) or excl
            incl = ((prpn.get("inclusive") or {}).get("display")) or incl
            pb = price.get("perBook") or {}
            bexcl = ((pb.get("exclusive") or {}).get("display")) or bexcl
            bincl = ((pb.get("inclusive") or {}).get("display")) or bincl
        if incl is None and excl is None and bincl is None and bexcl is None:
            continue
        nightly = incl if incl is not None else excl
        stay = bincl if bincl is not None else bexcl
        agoda_fees, fee_known = _agoda_fee_parts(room)
        # "derived": the total is perBook.inclusive and the fee is estimated as perBook.inclusive minus
        # basePrice.allInclusive (see _agoda_fee_parts). Any fallback total (tax-exclusive stay, or
        # nightly x nights) says nothing about fees: "unknown".
        fees_basis = "derived" if (bincl is not None and fee_known) else "unknown"
        if fees_basis != "derived":
            agoda_fees = None
        if stay is None and nightly is not None:
            stay = nightly * max(1, nights)
        total = stay
        rev = ((c.get("reviews") or {}).get("cumulative")) or {}
        addr = ii.get("address") or {}
        area = ((addr.get("area") or {}).get("name")) or ((addr.get("city") or {}).get("name")) or ""
        enrich = (p.get("enrichment") or {}).get("roomInformation") or {}
        geo = ii.get("geoInfo") or {}
        hl = (c.get("highlight") or {})
        li = (c.get("localInformation") or {})
        lms = (li.get("landmarks") or {})

        # Cancellation: the PROPERTY-level flag says "some room here is refundable",
        # the ROOM-level flag is the one attached to the price we quote. 8 of 49
        # properties advertise FreeCancellation while their cheapest room is
        # NonRefundable -- quoting the property flag would be actively misleading.
        pay = (pricing.get("payment") or {})
        prop_cxl = ((pay.get("cancellation") or {}).get("cancellationType"))
        room_cxl = (((room.get("payment") or {}).get("cancellation") or {})
                    .get("cancellationType"))
        free_cxl = (room_cxl == "FreeCancellation")
        free_by = ((pay.get("cancellation") or {}).get("freeCancellationDate")) or ""

        # Real distance from Agoda, in metres. Beats the haversine-vs-median guess.
        dfc = (hl.get("cityCenter") or {}).get("distanceFromCityCenter")
        # Agoda reports distanceFromCityCenter = 0.0 for most properties (verified
        # 2026: 9 of 12 zeros in one city, incl. hotels 13 km out). Treat 0 as MISSING
        # and fall back to haversine-from-median, never print a false "0.0 km".
        if isinstance(dfc, (int, float)) and dfc > 0:
            dist_s = f"{dfc / 1000:.1f} km from centre"
        elif centre and geo.get("latitude") is not None:
            d = _haversine_km(centre[0], centre[1], geo["latitude"], geo["longitude"])
            dist_s = f"{d:.1f} km from centre" if d is not None else ""
        else:
            dist_s = ""

        # Nearest station: the single most useful field for a pre-flight stopover.
        transit = None
        for t in (lms.get("transportation") or []):
            if isinstance(t.get("distanceInM"), (int, float)):
                if transit is None or t["distanceInM"] < transit["distanceInM"]:
                    transit = t
        top_lm = None
        for t in (lms.get("topLandmark") or []):
            if isinstance(t.get("distanceInM"), (int, float)):
                if top_lm is None or t["distanceInM"] < top_lm["distanceInM"]:
                    top_lm = t

        usp = [u.get("summary") for u in (hl.get("uniqueAttributes") or [])
               if u.get("summary")]
        # NOTE: enrichment.roomInformation.facilities is a static SCHEMA list, not
        # per-property data -- all 507 properties in a 6-city run returned the identical
        # first-5 tuple incl. "Private pool". Do NOT surface it as property amenities.
        facs = []
        # highlight.favoriteFeatures IS per-property (variance-tested: 26 distinct
        # value-sets across 49 properties, and it names "Airport transfer" only for
        # hotels that actually run one).
        amen = [f.get("title") for f in
                ((hl.get("favoriteFeatures") or {}).get("features") or [])
                if f.get("title")]
        atmos = [a.get("name") for a in (ii.get("atmospheres") or []) if a.get("name")]
        # enrichment.topSellingPoint: 39 distinct / 49 -> real, per-property
        tsp = []
        for t in ((p.get("enrichment") or {}).get("topSellingPoint") or []):
            if t.get("tspType"):
                tsp.append(f"{t['tspType']}"
                           + (f" {t['value']}" if t.get("value") is not None else ""))
        snips = []
        for cr in (c.get("reviews") or {}).get("contentReview") or []:
            for sn in ((cr.get("summaries") or {}).get("snippets") or []):
                if sn.get("snippet"):
                    snips.append({"text": sn["snippet"][:200],
                                  "who": sn.get("demographicName"),
                                  "rating": sn.get("reviewRating")})
        disc = ((room.get("consolidatedAppliedDiscount") or {}).get("totalDiscount"))
        rows.append({
            "name": name,
            "price": round(total, 2),
            "score": (f"{rev.get('score')}" if rev.get("score") else "")
                     + (f" | {rev.get('reviewCount')} reviews" if rev.get("reviewCount") else ""),
            "dist": dist_s,
            # NOTE: this is a room SIZE hint, not a room-type string. Agoda's search
            # payload has no room name, so _room_type() must not treat it as evidence
            # of a private room -- a 12 sqm dorm bed would classify as PRIV.
            "unit": "",
            "_size_hint": (f"{enrich['cheapestRoomSizeSqm']:.0f} sqm"
                           if enrich.get("cheapestRoomSizeSqm") else ""),
            "addr": area,
            "_city": ", ".join(x["name"] for x in (addr.get("city"), addr.get("country")) if (x or {}).get("name")),
            "taxes": "includes taxes" if incl is not None else "",
            "star": str(int(ii["rating"])) if isinstance(ii.get("rating"), (int, float)) else "",
            "beach": "",
            "left": (f"Only {room['availableRooms']} left"
                     if isinstance(room.get("availableRooms"), int)
                     and 0 < room["availableRooms"] <= 9 else ""),
            "cancel": free_cxl,
            "prepay": bool(((pay.get("payAtHotel") or {}).get("isEligible"))),
            "newbadge": False,
            "href": ("https://www.agoda.com"
                     + ((ii.get("propertyLinks") or {}).get("propertyPage") or "")) or "",
            # ---- GraphQL-only extras, absent from the DOM path ----
            "_price_excl": excl,          # per-night, tax-exclusive
            "_price_incl": incl,          # per-night, tax-inclusive
            "_stay_excl": bexcl,          # whole-stay, tax-exclusive
            "_stay_incl": bincl,          # whole-stay, tax-inclusive
            "_hotel_fees": agoda_fees,    # ESTIMATED fees inside the inclusive price (see _agoda_fee_parts)
            "_fees_basis": fees_basis,    # "derived" | "unknown"
            "_room_sqm": enrich.get("cheapestRoomSizeSqm"),
            "_avail_rooms": room.get("availableRooms"),
            "_lat": geo.get("latitude"),
            "_lon": geo.get("longitude"),
            "_property_type": ii.get("propertyType"),
            "_cxl_room": room_cxl,
            "_cxl_property": prop_cxl,
            "_free_cxl_until": free_by[:10] if free_by else "",
            "_pay_later": bool(((pay.get("payLater") or {}).get("isEligible"))),
            "_no_credit_card": bool(((pay.get("noCreditCard") or {}).get("isEligible"))),
            "_transit_name": (transit or {}).get("landmarkName"),
            "_transit_m": (transit or {}).get("distanceInM"),
            "_landmark_name": (top_lm or {}).get("landmarkName"),
            "_landmark_m": (top_lm or {}).get("distanceInM"),
            "_near_transport": bool(hl.get("hasNearbyPublicTransportation")),
            "_airport_transfer": bool(li.get("hasAirportTransfer")),
            "_highlights": usp[:4],
            "_facilities": facs[:12],
            "_amenities": amen[:8],
            "_atmospheres": atmos[:5],
            "_selling_points": tsp[:4],
            "_review_snippets": snips[:2],
            "_discount": disc,
            "_award_year": ii.get("awardYear"),
            "_people_looking": ((c.get("propertyEngagement") or {}).get("peopleLooking")),
            "_recent_bookings": (((p.get("enrichment") or {}).get("bookingHistory") or {})
                                 .get("bookingCount") or {}).get("count"),
        })
    return rows, None


# ---------------------------------------------------------------------------
# Trip.com adapter (built + verified live, Sep 2026).
#
# How Trip.com serves the list page:
#   * /hotels/list?city=<numeric id>&checkin=&checkout=&adult=&crn=&curr=&listFilters=
#     SSR-renders the first 10 hotels into window.__NEXT_DATA__
#     (props.pageProps.initListData.hotelList). Scrolling fires POST
#     /restapi/soa2/34951/fetchHotelList for pages 2-3; after that a
#     "Show more" button (.show-all-text) must be CLICKED for each further page.
#   * Replaying fetchHotelList by hand returns an EMPTY hotelList (HTTP 200) --
#     the request is session/sign-bound. So we drive the real page and harvest
#     every fetchHotelList response through a fetch/XHR hook installed with
#     Page.addScriptToEvaluateOnNewDocument.
#   * cityName=/free text is IGNORED (a query for one city silently returned another).
#     The numeric id comes from POST /restapi/soa2/34951/getHotelKeywords,
#     which DOES replay fine from a trip.com origin.
#   * listFilters grammar: comma-joined  <type>~<value>*<type>*<value>
#       17~3*17*3        sort: lowest price incl. tax     (17|4 highest, 17|14 stars)
#       6~9*6*9          guest rating 8+   (6~10 = 9+, 6~8 = 7+)  NOTE value != score
#       23~10*23*10      free cancellation
#       25~7*25*500      500+ reviews
#       15~Range*15*<lo>|<hi>   nightly price band (currency of the request)
#       75~TAG_495*75*495 hotel · TAG_505 serviced apt · TAG_513 apartment ·
#                        TAG_519 hostel · TAG_510 homestay (OR-ed when repeated)
#       9~<districtId>*9*<districtId>   district -- ids are per city; read them from
#                        the page.
#       14~<km>*14*<km>  straight-line radius from city centre -- honoured by the SSR
#                        page ONLY; the fetchHotelList pages 2+ DROP it (verified: page-2
#                        rows 25+ km out). verify(max_km=) post-
#                        filters every merchant, so results stay correct; expect fewer rows.
#   * Prices: roomInfo[0].priceInfo.priceExplanation = "Total price: USD 607\n1 unit
#     x 8 nights incl. taxes & fees" -> that total IS the whole stay. priceInfo.price
#     is NIGHTLY. priceInfoLayer.payInfo.total.content has the exact decimal.
#     Rates at adult=1 include PER-BED dorm prices ("Room Rate Calculated Per Bed")
#     -- room type comes from roomInfo[0].summary.physicsName, never from price.
# ---------------------------------------------------------------------------
_TRIPCOM_HOOK = r"""
window.__tcl = window.__tcl || [];
(function(){
  if (window.__tclHooked) return; window.__tclHooked = true;
  const want = u => /fetchHotelList/.test(u || '');
  const of = window.fetch;
  window.fetch = async function(i, o){
    const u = (typeof i === 'string') ? i : (i && i.url);
    const r = await of.apply(this, arguments);
    if (want(u)) { try { window.__tcl.push(await r.clone().text()); } catch(e){} }
    return r;
  };
  const oo = XMLHttpRequest.prototype.open, os = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function(m, u){ this.__u = u; return oo.apply(this, arguments); };
  XMLHttpRequest.prototype.send = function(b){
    if (want(this.__u)) { const x = this; x.addEventListener('load', () => { try { window.__tcl.push(x.responseText); } catch(e){} }); }
    return os.apply(this, arguments);
  };
})();
"""

# Locate the "Show more" control that sits BELOW the last hotel card (the page has
# ~13 other "Show more" links inside the filter sidebar -- clicking those does nothing).
_TRIPCOM_MORE_JS = r"""(()=>{
  const c=[...document.querySelectorAll('.hotel-card')]; const last=c[c.length-1];
  const lb = last ? last.getBoundingClientRect().bottom + window.scrollY : 0;
  const b=[...document.querySelectorAll('button,[role=button],div,span,a')]
    .filter(e=>/^show more$/i.test((e.innerText||'').trim()))
    .map(e=>[e, e.getBoundingClientRect().top + window.scrollY]).filter(x=>x[1] > lb-5)
    .sort((a,b)=>a[1]-b[1])[0];
  if(!b) return JSON.stringify({ok:0, n:c.length});
  b[0].scrollIntoView({block:'center'}); const r=b[0].getBoundingClientRect();
  return JSON.stringify({ok:1, x:r.left+r.width/2, y:r.top+r.height/2, n:c.length});
})()"""

# ---- is it the city that the user named? ----
# Agoda writes "Las Vegas (NV), United States", Trip.com "Clark County, Nevada, United States"
_STATE_CODES = dict(x.split(":") for x in (
    "al:alabama ak:alaska az:arizona ar:arkansas ca:california co:colorado ct:connecticut de:delaware "
    "dc:district_of_columbia fl:florida ga:georgia hi:hawaii id:idaho il:illinois in:indiana ia:iowa ks:kansas "
    "ky:kentucky la:louisiana me:maine md:maryland ma:massachusetts mi:michigan mn:minnesota ms:mississippi "
    "mo:missouri mt:montana ne:nebraska nv:nevada nh:new_hampshire nj:new_jersey nm:new_mexico ny:new_york "
    "nc:north_carolina nd:north_dakota oh:ohio ok:oklahoma or:oregon pa:pennsylvania ri:rhode_island "
    "sc:south_carolina sd:south_dakota tn:tennessee tx:texas ut:utah vt:vermont va:virginia wa:washington "
    "wv:west_virginia wi:wisconsin wy:wyoming ab:alberta bc:british_columbia mb:manitoba nb:new_brunswick "
    "nl:newfoundland_and_labrador ns:nova_scotia on:ontario pe:prince_edward_island qc:quebec sk:saskatchewan"
).split())
_STATE_CODES = {k: v.replace("_", " ") for k, v in _STATE_CODES.items()}
_STATES = set(_STATE_CODES.values())
_PLACE_ALIAS = {**_STATE_CODES, "us": "united states", "usa": "united states", "uk": "united kingdom",
                "england": "united kingdom", "scotland": "united kingdom", "wales": "united kingdom",
                "uae": "united arab emirates"}


def _place_parts(text):
    """'Las Vegas (NV), USA' -> ['las vegas', 'nevada', 'united states']: the name, then state and country."""
    t = re.sub(r"\(([^)]*)\)", r", \1", fold(text)).replace(".", "")
    parts = [p for p in (re.sub(r"[\W_]+", " ", x).strip() for x in t.split(",")) if p] or [""]
    return parts[:1] + [_PLACE_ALIAS.get(p, p) for p in parts[1:]]


def _same_name(want, has):
    return f"{has} ".startswith(f"{want} ")          # "washington" = "washington dc", not "new york" = "york"


def _rank_cities(city, cands):
    """A site's city suggestions [{label, size}] -> (best first, sure). Most of the user's state/country
    words first, then the same name, then the largest. sure=False: the text has a state or country and no
    suggestion shows it, or only cities in another state do. Then _wrong_place must confirm the hotels
    ("Vancouver, CA" is Canada, not California)."""
    name, *quals = _place_parts(city)
    quals, out = set(quals), []
    for c in cands:
        has, *rest = _place_parts(c["label"])
        rest = set(rest)
        other_state = quals & _STATES and rest & _STATES and not quals & rest & _STATES
        out.append(((0 if other_state else len(quals & rest), _same_name(name, has), c["size"]), c))
    out.sort(key=lambda x: x[0], reverse=True)
    return [c for _k, c in out], bool(out) and (not quals or out[0][0][0] > 0)


def _wrong_place(city, rows, sure):
    """None when the hotels are in the city that the user named, else a message. It reads the hotels' own
    city names and positions, never the city id that was searched. Suburbs and other spellings pass on
    distance (geo.in_city). `sure` decides only when OpenStreetMap cannot."""
    name, *quals = _place_parts(city)
    labels = [r.get("city") or "" for r in rows]
    parts = [_place_parts(x) for x in labels]
    if 2 * sum(_same_name(name, p[0]) and set(quals) <= set(p[1:]) for p in parts) >= len(rows):
        return None
    import geo
    try:
        area = geo.city_area(city)
    except geo.GeoUnavailable as e:
        _dbg(str(e))
        area = None
    spots = [(r["lat"], r["lon"]) for r in rows if r.get("lat") is not None and r.get("lon") is not None]
    ok = 2 * sum(geo.in_city(area, *s) for s in spots) >= len(spots) if area and spots else sure
    if ok:
        return None
    found = max(labels, key=labels.count) or "a place that the site does not name"
    return f"the hotels found are in {found}; could not match that to {city!r} -- refusing to mislabel"


_TRIPCOM_CITY_CACHE = {}


def _tripcom_city_id(city, cdp):
    """Resolve Trip.com's numeric city id via getHotelKeywords (runs in a trip.com tab).
    Only a keyword whose tripType is CT (a city) counts, and it must be in the state or country that the
    user named: by its subtitle, else by its position. "Paris, Texas" used to become Paris, France."""
    ck = city.strip().lower()
    if ck in _TRIPCOM_CITY_CACHE:
        return _TRIPCOM_CITY_CACHE[ck]          # (cid, (lat, lon) | None)
    q = city.split(",")[0].strip()          # "Wuhan, Hubei, China" -> "Wuhan"
    quals = _place_parts(city)[1:]
    cities, sure = _rank_cities(city, _tripcom_suggest(q, cdp))
    if quals and not sure:                  # "Paris" lists only France; "Paris texas" finds the other one
        more, sure = _rank_cities(city, _tripcom_suggest(f"{q} {quals[0]}", cdp))
        cities = more if sure else cities + more
    if not sure:                            # no subtitle match ("Praha, Czechia"): the position decides
        cities = [c for c in cities if c["centre"] and not _wrong_place(
            city, [{"lat": c["centre"][0], "lon": c["centre"][1]}], False)]
    if not cities:
        return None, None
    _TRIPCOM_CITY_CACHE[ck] = cities[0]["id"], cities[0]["centre"]
    _dbg(f"tripcom city {city!r} -> {cities[0]}")
    return _TRIPCOM_CITY_CACHE[ck]


def _tripcom_suggest(q, cdp):
    """Trip.com's city suggestions for a search word: [{id, label, size, centre}], in its own order."""
    body = {"queryInfo": {"keyword": q, "actionType": "destination"},
            "head": {"platform": "PC", "cver": "0", "bu": "IBU", "group": "trip",
                     "locale": "en-XX", "currency": "USD", "isSSR": False}}
    hdr = {"content-type": "application/json", "accept": "application/json",
           "currency": "USD", "locale": "en-XX"}  # city-id lookup only: no prices read here
    js = ("(async()=>{try{const r=await fetch('/restapi/soa2/34951/getHotelKeywords',"
          "{method:'POST',credentials:'include',headers:" + json.dumps(hdr) + ",body:"
          + json.dumps(json.dumps(body)) + "});const j=await r.json();"
          "const ks=(((j.data||{}).mainKeywordList||{}).keywords)||[];"
          "return JSON.stringify(ks.map(k=>{const c=(k.keyword||{}).keywordContentInfo||{};"
          "const g=(c.coordinateItemList||[]).find(x=>x.coordinateType==='NORMAL')||{};"
          "return {id:c.keywordId,t:c.tripType,n:c.keyword,lat:+g.latitude,lon:+g.longitude,"
          "sub:((c.displayTexts||[]).find(d=>d.key==='SUB_TITLE')||{}).value}}));}"
          "catch(e){return '[]'}})()")
    try:
        r = cdp("Runtime.evaluate", {"expression": js, "awaitPromise": True, "returnByValue": True})
        cands = json.loads(r.get("result", {}).get("result", {}).get("value") or "[]")
    except Exception:
        cands = []
    return [{"id": c["id"], "label": f"{c.get('n') or ''}, {c.get('sub') or ''}", "size": 0,
             "centre": ((c["lat"], c["lon"]) if isinstance(c.get("lat"), (int, float))
                        and isinstance(c.get("lon"), (int, float)) and c["lat"] > -90 and c["lat"] != -1 else None)}
            for c in cands if c.get("t") == "CT" and c.get("id")]


def _tripcom_list_filters(private_only=False, min_score=None, free_cxl=False, max_km=None):
    f = ["17~3*17*3"]                                    # lowest price first
    if max_km:
        # server-side straight-line radius from Trip.com's city centre (14~<km>),
        # verified Sep 2026: 14~5 -> every result <=3.4 km on haversine.
        f.append(f"14~{max_km:g}*14*{max_km:g}")
    if min_score:
        # Trip.com rating buckets: value 10 = 9+, 9 = 8+, 8 = 7+, 7 = 6+
        v = {9: 10, 8: 9, 7: 8, 6: 7}.get(int(min_score))
        if v:
            f.append(f"6~{v}*6*{v}")
    if private_only:
        # hotels + serviced apartments + apartments; drops hostels/homestays
        f += ["75~TAG_495*75*495", "75~TAG_505*75*505", "75~TAG_513*75*513"]
    if free_cxl:
        f.append("23~10*23*10")
    return ",".join(f)


def _money(t, currency=None):
    """First amount in a price string -> float, or None ("$1,234.79" -> 1234.79, "," -> None)."""
    return parse_amount(t, currency)


def _trip_fees(room, currency=None):
    """Trip.com room -> (all-in whole-stay total, amount due at the hotel, fee names).

    priceInfoLayer.total   = everything (room + taxes + fees due at the hotel)
    payInfo.total          = the "Prepay Online" part only
    payAtHotel.total/items = what the hotel charges on arrival (e.g. "Resort fee")
    """
    lay = room.get("priceInfoLayer") or {}
    pay = lay.get("payInfo") or {}
    at = lay.get("payAtHotel") or {}
    due = _money((at.get("total") or {}).get("content"), currency)
    items = [i.get("title") for i in at.get("items") or [] if i.get("title")]
    total = _money((lay.get("total") or {}).get("content"), currency)
    prepay = _money((pay.get("total") or {}).get("content"), currency)
    if total is None and prepay is not None:
        total = prepay + (due or 0)
    return total, (round(due, 2) if due else None), items


def _agoda_fees(room):
    """Agoda room -> ESTIMATED hotel fees inside the inclusive price, or None (see _agoda_fee_parts)."""
    return _agoda_fee_parts(room)[0]


def _agoda_fee_parts(room):
    """Agoda room -> (estimated hotel fees inside the inclusive price or None, computable: bool).

    computable is True when both figures below exist (the fee may still be None: a gap of 1 or less
    is rounding, not a fee). The figure is a subtraction, not an itemised fee, so it is labelled an
    estimate (fees_basis "derived") everywhere it is shown.

    perBook.inclusive is the all-in stay price. loyaltyOfferSummary.basePrice.allInclusive is the room
    with taxes only. The difference is the property's own fees (resort fee). Las Vegas, 18 Dec 2026:
    Circus Circus 233.92 - 80.86 = 153.06, the same amount that Trip.com lists as the resort fee.
    basePrice sits under perRoomPerNight but is a WHOLE-BOOKING figure: basePrice.exclusive equalled
    perBook.exclusive on 99/99 Las Vegas and 100/100 Lisbon properties (Harrah's 112.75 both), so no
    x nights; with 2 rooms perBook and basePrice both double, so the fee covers every room, no x rooms.
    Cross-check 18 Dec 2026: equal to the cent to Trip.com's due-at-hotel amount for 13 of 16 Las Vegas
    hotels on both sites. Lisbon (2 adults, 3 nights): Agoda's gap was EUR 6-35 while Trip.com listed
    EUR 24 city tax due at the hotel, so in Lisbon the two sites do not count the city tax the same way.
    """
    known = False
    for pr in room.get("pricing") or []:
        price = pr.get("price") or {}
        incl = ((price.get("perBook") or {}).get("inclusive") or {}).get("display")
        base = ((((price.get("perRoomPerNight") or {}).get("inclusive") or {}).get("loyaltyOfferSummary") or {})
                .get("basePrice") or {}).get("allInclusive")
        if isinstance(incl, (int, float)) and isinstance(base, (int, float)):
            known = True
            if incl - base > 1:
                return round(incl - base, 2), True
    return None, known


# Counts and smoking are NOT stop words: "One-Bedroom" vs "Two-Bedroom" and "Smoking" vs "Non-Smoking"
# are different rooms. room_match compares them on their own (bed counts are taken out by _BEDS first).
_ROOM_STOP = {"room", "rooms", "with", "and", "the", "a", "an", "bed", "beds",
              "type", "assigned", "at", "check", "in", "on", "arrival", "view",
              # marketing tiers and bathroom arrangement that sites add or drop for the same room
              # (bed/smoking still decide; shared vs private bathroom stays distinguishable)
              "standard", "classic", "basic", "private", "ensuite"}
_NUM_WORDS = {"one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6"}
_SMOKING = re.compile(r"\b(non)?[\s-]?smoking\b", re.I)
_BEDS = re.compile(r"\b(?:(\d+|one|two)\s*)?(king|queen|double|twin|single|full|bunk)s?\b", re.I)


def _beds(name):
    out = set()
    for n, kind in _BEDS.findall(name or ""):
        n = {"one": "1", "two": "2", "": "1"}.get(n.lower(), n)
        out.add(f"{n} {kind.lower()}")
    return out


def _smoking(name):
    """'non' (Non-Smoking), 'yes' (Smoking) or None (not stated)."""
    m = _SMOKING.search(name or "")
    return None if not m else ("non" if m.group(1) else "yes")


def _room_words(name):
    """Room-name words without bed words, smoking words or stop words; one/two -> 1/2."""
    low = re.sub(r"\ben[\s-]?suite\b", "ensuite", (name or "").lower())
    t = _SMOKING.sub(" ", _BEDS.sub(" ", low))
    return {_NUM_WORDS.get(w, w) for w in re.findall(r"[a-z0-9]+", t) if w not in _ROOM_STOP}


def room_match(a, b):
    """Label how sure we are that two sites price the same room (a, b: rows or offers).

    "room not named"  either list shows no room name (Agoda's list never does)
    "room may differ" the bed types differ, or the room names share few words
    "same room"       same beds (or none stated) and most room-name words in common
    """
    na, nb = (a.get("room_name") or "").strip(), (b.get("room_name") or "").strip()
    if not na or not nb:
        return "room not named"
    # beds from the room name plus the separate bed line (Booking: "Room Type Assigned on Arrival" + "1 king bed")
    ba = _beds(f"{na} {a.get('bed_config') or ''}")
    bb = _beds(f"{nb} {b.get('bed_config') or ''}")
    if ba and bb and ba != bb:
        return "room may differ"
    # smoking only counts when both names state it ("Non-Smoking" vs "Smoking")
    sa, sb = _smoking(na), _smoking(nb)
    if sa and sb and sa != sb:
        return "room may differ"
    # bed words were compared above, so they leave the word sets ("2 Queens" == "2 Queen Beds")
    ta, tb = _room_words(na), _room_words(nb)
    da, db = {w for w in ta if w.isdigit()}, {w for w in tb if w.isdigit()}
    if da and db and da != db:              # "One-Bedroom" vs "Two-Bedroom"
        return "room may differ"
    if not ta and not tb:
        return "same room" if ba == bb else "room may differ"
    return "same room" if len(ta & tb) / max(len(ta), len(tb)) >= 0.6 else "room may differ"  # max: an extra word (balcony, suite) is a different room


def _tripcom_rows(hotels, nights, currency):
    """fetchHotelList/SSR hotel dicts -> the raw row shape _normalise() expects."""
    rows, seen = [], set()
    for h in hotels:
        hi = h.get("hotelInfo") or {}
        hid = ((hi.get("summary") or {}).get("hotelId"))
        if not hid or hid in seen:
            continue
        seen.add(hid)
        room = (h.get("roomInfo") or [{}])[0] or {}
        pi = room.get("priceInfo") or {}
        if pi.get("isHiddenPrice") or not pi.get("price"):
            continue
        # whole-stay total, ALL-IN: the layer's "Total" includes the fees due at the hotel (resort fee,
        # some city taxes). payInfo.total is only the "Prepay Online" part: in Las Vegas (18 Dec 2026)
        # it was USD 95.33 for a USD 248.39 stay, with a USD 153.06 resort fee due at the hotel.
        total, due, fee_items = _trip_fees(room, currency)
        # "itemised": the total comes from Trip.com's price breakdown (priceInfoLayer). The fallbacks
        # below (the "Total price" text, nightly x nights) say nothing about fees: "unknown".
        fees_basis = "itemised" if total is not None else "unknown"
        if total is None:
            m = re.search(r"Total price:\s*\D*(\d[\d,.]*)", pi.get("priceExplanation") or "")
            if m:
                total = _money(m.group(1), currency)
        if total is None:
            total = float(pi["price"]) * max(1, nights)
        ci = hi.get("commentInfo") or {}
        pos = hi.get("positionInfo") or {}
        wgs = next((c for c in (pos.get("mapCoordinate") or []) if c.get("gcoordType") == "WGS84"), {})
        tags = [t.get("tagTitle", "") for t in ((room.get("roomTags") or {}).get("advantageTags") or [])]
        enc = [t.get("tagTitle", "") for t in ((room.get("roomTags") or {}).get("encourageTags") or [])]
        left = next((t for t in enc if re.search(r"only \d+ .*left", t, re.I)), "")
        unit = " ".join(x for x in [(room.get("summary") or {}).get("physicsName") or "",
                                    ", ".join((room.get("bedInfo") or {}).get("contentList") or [])] if x)
        # starType 2 = Trip.com "diamond" (self-assessed/estimated, 58 of 70 rows in one test);
        # only starType 0 is an official star class. Never print diamonds as stars.
        hs = hi.get("hotelStar") or {}
        star = hs.get("star") if hs.get("starType") == 0 else None
        sub = {s.get("content"): s.get("number") for s in (ci.get("subScore") or [])}
        rows.append({
            "name": ((hi.get("nameInfo") or {}).get("name")) or "",
            "price": round(total, 2),
            "score": (f"{ci.get('commentScore')}" if ci.get("commentScore") else "")
                     + (f" | {ci.get('commenterNumber')}" if ci.get("commenterNumber") else ""),
            "dist": "",
            "unit": unit,
            # positionDescs[0] is often "6.3 km from city center" -- skip it for the area column
            "addr": ", ".join([d for d in (pos.get("positionDescs") or []) if " km from " not in d]
                              or (pos.get("zoneNames") or [])) + ",",
            "taxes": "includes taxes" if "incl. taxes" in (pi.get("priceExplanation") or "") else "",
            "star": str(int(star)) if isinstance(star, (int, float)) and star else "",
            "beach": "",
            "left": left,
            "cancel": any(re.search(r"free cancel", t, re.I) for t in tags),
            "prepay": any(re.search(r"pay at (hotel|property)", t, re.I) for t in tags),
            "newbadge": False,
            "href": (f"https://www.trip.com/hotels/detail/?hotelId={hid}"
                     f"&checkIn={{ci}}&checkOut={{co}}&adult={{ad}}&crn={{rm}}{{kids}}&curr={currency}"),
            "_lat": float(wgs["latitude"]) if wgs.get("latitude") else None,
            "_lon": float(wgs["longitude"]) if wgs.get("longitude") else None,
            "_position": pos.get("positionDesc"),
            "_category": ((hi.get("hotelCategory") or {}).get("categoryName")),
            "_subscores": sub or None,
            "_hi_china": any(t.get("tagTitle") == "Hi China!" for t in
                             ((hi.get("hotelTags") or {}).get("inboundTags") or [])),
            "_room_name": (room.get("summary") or {}).get("physicsName"),
            "_price_nightly": pi.get("price"),
            "_tags": tags[:4],
            "_due_at_hotel": due,
            "_fee_items": fee_items,
            "_fees_basis": fees_basis,    # "itemised" | "unknown"
        })
    return rows


def _tripcom_scrape(city, checkin, checkout, currency, adults, rooms, children, nights,
                    port, private_only=False, min_score=None, max_pages=8, max_km=None, fresh=False,
                    children_ages=()):
    """Drive trip.com list page in the CDP tab; returns (rows, err, url). Never raises."""
    sess = None
    url = ""
    try:
        from browser_session import BrowserSession
        sess = BrowserSession(port, fresh=fresh)
        cdp = sess.cdp
        sess.on_new_document(_TRIPCOM_HOOK)
        sess.navigate(f"https://www.trip.com/hotels/?locale={_locale()}&curr={currency}")
        _wait_origin_ready(cdp, "trip.com", 7)          # was a blind sleep(7)
        cid, centre = _tripcom_city_id(city, cdp)
        if not cid:
            return [], _blocked(cdp) or f"could not resolve Trip.com city id for {city!r}", ""
        kids = f"&children={children}" + (f"&ages={','.join(map(str, children_ages))}" if children_ages else "")
        lf = _tripcom_list_filters(private_only, min_score, max_km=max_km)
        url = (f"https://www.trip.com/hotels/list?city={cid}&checkin={checkin}&checkout={checkout}"
               f"&adult={adults}&crn={rooms}{kids}&curr={currency}&locale={_locale()}"
               f"&listFilters={lf}")
        cdp("Page.navigate", {"url": url})
        # wait for the SSR payload
        ssr = None
        deadline = time.time() + 40
        while time.time() < deadline:
            r = cdp("Runtime.evaluate", {"expression": (
                "(()=>{try{const d=window.__NEXT_DATA__.props.pageProps.initListData;"
                "return JSON.stringify({h:d.hotelList||[],c:(d.hotelListAddtionInfo||{}).hotelTotalCount,"
                "city:((((d.hotelList||[])[0]||{}).hotelInfo||{}).positionInfo||{}).cityId})}"
                "catch(e){return ''}})()"), "returnByValue": True})
            v = r.get("result", {}).get("result", {}).get("value") or ""
            if v:
                ssr = json.loads(v)
                break
            time.sleep(0.4)             # check at once, then poll (was: sleep 3 s before every check)
        if ssr is None:
            return [], _blocked(cdp) or "Trip.com list page never rendered __NEXT_DATA__ (layout change?)", url
        # The first card can be in a neighbouring city (New York city=633 returned a Newark hotel
        # first), so reject only when none of the returned hotels belongs to the requested city.
        city_ids = {str(((((h or {}).get("hotelInfo") or {}).get("positionInfo") or {}).get("cityId")))
                    for h in (ssr.get("h") or [])}
        city_ids.discard(None)
        city_ids.discard("None")
        if city_ids and str(cid) not in city_ids:
            return [], f"Trip.com returned cities {sorted(city_ids)[:4]} for requested {cid} -- refusing to mislabel", url
        # scroll pages 2-3, then click the real "Show more" for the rest
        pages = 1
        _tcl_n = lambda: json.loads(_ev(cdp, "JSON.stringify((window.__tcl||[]).length)") or "0")
        _more = lambda: json.loads(_ev(cdp, _TRIPCOM_MORE_JS) or '{"ok":0}')
        stalls = 0
        # The SSR payload exists before the page is interactive. Scrolling before the hotel cards render
        # loads nothing and shows no "Show more", so three quick stalls ended the list at page 1
        # (Lisbon, 18 Dec 2026: 9 hotels instead of 29 in 2 of 4 runs). Wait for the cards first, and
        # never treat the list as complete within the first 6 s of paging.
        _wait_for(lambda: (_ev(cdp, "document.querySelectorAll('.hotel-card').length") or 0) > 0, 15, 0.3)
        t_paging = time.time()
        for _ in range(max_pages + 2):
            if pages >= max_pages:
                break
            n0 = _tcl_n()
            cdp("Runtime.evaluate", {"expression": "window.scrollTo(0,document.body.scrollHeight)"})
            # wait (was sleep 2) until the page stops growing: the tcl page count, the rendered cards and
            # the scroll height unchanged across 3 reads. Clicking "Show more" while an auto-loaded page
            # is still in flight lost a page in testing.
            _wait_stable(cdp, "JSON.stringify([(window.__tcl||[]).length,document.querySelectorAll('.hotel-card').length,"
                              "document.body.scrollHeight])", 4.0, 0.3, need=3, min_wait=1.5)
            b = _more()
            if b.get("ok"):
                time.sleep(0.25)        # scrollIntoView moved the layout: re-measure (was sleep 0.8)
                b2 = _more()
                b = b2 if b2.get("ok") else b
                n1 = _tcl_n()
                for t in ("mousePressed", "mouseReleased"):
                    cdp("Input.dispatchMouseEvent", {"type": t, "x": b["x"], "y": b["y"],
                                                     "button": "left", "clickCount": 1})
                _wait_for(lambda: _tcl_n() > n1 or not _more().get("ok"), 2.5, 0.25)  # was sleep 2.5
            n = _tcl_n()
            pages = 1 + n
            if n == n0 and not b.get("ok"):
                stalls += 1
                if stalls >= 3 and time.time() - t_paging >= 6:  # nothing new, no button: list complete
                    break
            else:
                stalls = 0
        r = cdp("Runtime.evaluate", {"expression": "JSON.stringify(window.__tcl||[])", "returnByValue": True})
        extra = []
        for raw in json.loads(r["result"]["result"]["value"] or "[]"):
            try:
                extra += ((json.loads(raw).get("data") or {}).get("hotelList") or [])
            except Exception:
                pass
        hotels = (ssr.get("h") or []) + extra
        rows = _tripcom_rows(hotels, nights, currency)
        if not centre:                      # fall back to the median of returned coords
            la = sorted(r["_lat"] for r in rows if r.get("_lat"))
            lo = sorted(r["_lon"] for r in rows if r.get("_lon"))
            centre = (la[len(la) // 2], lo[len(lo) // 2]) if la and lo else None
        for row in rows:
            row["href"] = row["href"].format(ci=checkin, co=checkout, ad=adults, rm=rooms, kids=kids if children else "")
            if centre and row.get("_lat") is not None:
                d = _haversine_km(centre[0], centre[1], row["_lat"], row["_lon"])
                if d is not None:
                    row["dist"] = f"{d:.1f} km from centre"
        rows = _normalise(rows, "tripcom", city, nights, currency)
        err = None
        if not rows and (hotels or ssr.get("c") != 0):      # c = Trip.com's own hotel count: 0 is a real "none"
            err = _blocked(cdp) or (f"Trip.com listed {len(hotels)} hotels, but none with a price that the tool can read"
                                    if hotels else "Trip.com sent no hotels, and did not say that it has none")
        _dbg(f"tripcom: {len(hotels)} raw hotels over {pages} pages, total listed {ssr.get('c')}")
        try:
            cdp("Page.navigate", {"url": _REUSE_URL_TAG})
        except Exception:
            pass
        return rows, err, url
    except Exception as e:
        return [], f"{type(e).__name__}: {e}", url
    finally:
        if sess:
            sess.close()


_AGODA_CITY_CACHE = {}


def _agoda_city_ids(city, port, cdp=None, fresh=False):
    """Resolve Agoda's numeric city ids via their own autocomplete endpoint.

    Agoda's /search page HARD-REQUIRES a numeric ?city=<id>. A free-text
    ?text=<name> silently 302s to the homepage (this cost a debugging cycle:
    the page looked 'empty' when in fact the search never ran). The endpoint
    must be called from an agoda.com origin, so it runs inside the CDP tab.
    Returns (ids, sure), best first: see _rank_cities. Only SearchType 1 is a city. The list also has
    landmarks and hotels, each with the id and hotel count of the city it is in: "Las Vegas Casino" is in
    Budapest, and that count is larger than Las Vegas's own (29 Dec 2026: 97 hotels in Budapest).
    """
    ck = city.strip().lower()
    if ck in _AGODA_CITY_CACHE:
        return _AGODA_CITY_CACHE[ck]

    own_tab = cdp is None
    sess = None
    ids, sure = [], False
    try:
        if own_tab:
            from browser_session import BrowserSession
            sess = BrowserSession(port, fresh=fresh)
            cdp = sess.cdp
            sess.navigate("https://www.agoda.com/")
            _wait_origin_ready(cdp, "agoda.com", 9)     # was a blind sleep(9)
        js = ("(async()=>{try{const r=await fetch('/api/cronos/search/GetUnifiedSuggestResult"
              "/3/1/1/0/en-us/?searchText=" + urllib.parse.quote(city) + "&origin=" + _origin() + "',"
              "{headers:{accept:'application/json'}});const j=await r.json();"
              "return JSON.stringify((j.ViewModelList||[]).map(v=>({c:v.CityId,h:v.NoOfHotels,t:v.SearchType,r:v.ResultText})));}"
              "catch(e){return '[]'}})()")
        r = cdp("Runtime.evaluate", {"expression": js, "awaitPromise": True, "returnByValue": True})
        cands = json.loads(r.get("result", {}).get("result", {}).get("value") or "[]")
        cands, sure = _rank_cities(city, [{"id": c["c"], "size": c.get("h") or 0, "label": c.get("r") or ""}
                                          for c in cands if c.get("c") and c.get("t") == 1])
        ids = [c["id"] for c in cands]
    except Exception as e:
        _dbg(f"agoda city lookup: {type(e).__name__}: {e}")
    finally:
        if own_tab and sess:
            sess.close()
    if ids:
        _AGODA_CITY_CACHE[ck] = ids, sure
    return ids, sure


def _agoda_url(city, checkin, checkout, currency, adults, rooms, children, nflt, city_id=None, children_ages=()):
    # Agoda ignores Booking's nflt tokens; private-only is applied post-hoc by the
    # shared _room_type() classifier so the filter still holds across merchants.
    los = check_dates(checkin, checkout, hotel=True)
    base = (f"https://www.agoda.com/search?checkIn={checkin}&los={los}"
            f"&adults={adults}&rooms={rooms}&children={children}"
            f"{'&childages=' + ','.join(map(str, children_ages)) if children_ages else ''}"
            f"&currency={currency}&sort=Recommended")
    # numeric city id is MANDATORY — free text redirects to the homepage
    return base + (f"&city={city_id}" if city_id else f"&text={urllib.parse.quote(city)}")


# merchant registry: name -> url builder, scrape JS, scroll depths, settle seconds,
# ready_js (JS expr counting rendered cards — polled so we don't sleep blindly)
MERCHANTS = {
    "booking": {"url": _booking_url, "scrape": SCRAPE,
                "scrolls": (1200, 2800, 4200, 5600), "settle": 10,
                "ready_js": "document.querySelectorAll('[data-testid=\"property-card\"]').length",
                "max_wait": 40},
    "agoda":   {"url": _agoda_url,   "scrape": AGODA_SCRAPE,
                "scrolls": (1000, 2200, 3400, 4600, 5800), "settle": 14,
                "ready_js": "document.querySelectorAll('li.PropertyCard,[data-selenium=\"hotel-item\"]').length",
                "max_wait": 60},
    # Trip.com is driven by _tripcom_scrape() (SSR payload + hooked fetchHotelList
    # pages), not the generic DOM path -- see the adapter block above.
    "tripcom": {"url": None, "scrape": None, "scrolls": (), "settle": 0,
                "ready_js": None, "max_wait": 60},
}

# What --merchants all expands to. Order = display tiebreak only.
ALL_MERCHANTS = ("booking", "agoda", "tripcom")


_UNIT_KM = {"km": 1.0, "m": 0.001, "mi": 1.609, "mile": 1.609, "miles": 1.609, "ft": 0.000305, "feet": 0.000305}


def _km(t):
    """'2.5 km from centre', '800 m', '0.5 miles from downtown' (Booking uses miles for US visitors) -> km."""
    m = re.search(r"(\d(?:[\d.,'\u2019]|[\s\u00a0\u202f](?=\d{3}(?!\d)))*)\s*(km|miles?|mi|feet|ft|m)\b",
                  t or "", re.I)
    if not m:
        return None
    n, unit = m.group(1).rstrip(".,"), m.group(2).lower()
    n = re.sub(r"[\s\u00a0\u202f'\u2019]", "", n)  # '1 200 km' / '1’200 km' -> '1200'
    # metres and feet are whole numbers ("1,200 m"); in km and miles a comma is a decimal one
    # ("1,2 km") unless it groups thousands ("1,200 km") — never turn 1200 km into 1.2 km.
    if unit in ("m", "ft", "feet"):
        n = re.sub(r"[.,]", "", n)
    elif re.fullmatch(r"\d{1,3}(?:,\d{3})+", n):
        n = n.replace(",", "")
    else:
        n = n.replace(",", ".")
    return round(float(n) * _UNIT_KM[unit], 2) if n.count(".") < 2 else None


def _score(t):
    """Guest score 0-10. Must never fall through to the review COUNT — a card with
    no score but "13,266 reviews" was being reported as a 13.0 rating."""
    t = t or ""
    # take the number before the "| N reviews" tail, if any
    head = t.split("|")[0] if "|" in t else t
    # "1,072 reviews" / "1.2K reviews" alone is a count, not a 1.0 / 1.2
    head = re.sub(r"\d[\d.,]*\s*[KkMm]?\s*\+?\s+reviews?", "", head)
    m = re.search(r"(?<![\d.,])(10(?:[.,]0)?|\d(?:[.,]\d)?)(?![.,]?\d)", head)  # "8,4" on non-English pages
    return float(m.group(1).replace(",", ".")) if m else None


def _review_count(t):
    # "Scored 8.4 | 8.4 | Very Good | 172 reviews" -> 172; "1.2K reviews" -> 1200
    m = re.search(r"(\d[\d.,]*)\s*([KkMm])?\s*\+?\s+reviews?", t or "")
    if not m:
        return None
    v = parse_amount(m.group(1))
    if v is None:
        return None
    return int(round(v * {"k": 1000, "m": 1000000}.get((m.group(2) or "").lower(), 1)))


def _neighborhood(addr):
    # "Baixa, Lisbon" -> "Baixa"; "Lisbon" -> "" (no specific area)
    if not addr:
        return ""
    parts = [p.strip() for p in addr.split(",")]
    return parts[0] if len(parts) > 1 else ""


def _bed_config(unit):
    # pull "1 queen bed" / "1 bunk bed" / "2 twin beds" / "8-Bed Dormitory"
    m = re.search(r"(\d+\s*(?:bunk|twin|queen|king|single|double|sofa|full)\s*beds?)", unit or "", re.I)
    if m:
        return m.group(1)
    m = re.search(r"(\d+-Bed\s+\w*\s*Dormitory)", unit or "", re.I)
    return m.group(1) if m else ""


def _room_type(unit):
    if DORM.search(unit or ""):
        return "dorm"
    if PRIV.search(unit or ""):
        return "private"
    return "?"


# ---------------------------------------------------------------------------
# Landmark distance (#: how far is each hotel from a custom place, e.g. a
# venue). Booking SEARCH CARDS do not expose coordinates, but each
# property PAGE does. We geocode the landmark once (Nominatim), pull each
# hotel's coords off its property page (cached forever by URL — a hotel never
# moves), then route walking via OSRM. All free, no API key, same stack the
# free OpenStreetMap services.
# ---------------------------------------------------------------------------
_UA = "travelsleuth/1.0 (hotel_verify landmark distance)"


def _http_json(url, timeout=12):
    return transport.request_json(
        url, source="osm",
        # no second try: the caller has a straight-line estimate to fall back on
        policy=transport.HttpPolicy(retries=0, timeout=timeout, headers={"User-Agent": _UA}))


def _geocode(query):
    """A raw "lat,lon", or a place name via OpenStreetMap (geo.py) -> (lat, lon), else None.
    A search that did not complete prints a warning, so it does not look like an unknown place."""
    m = re.fullmatch(r"\s*(-?\d{1,2}(?:\.\d+)?)\s*,\s*(-?\d{1,3}(?:\.\d+)?)\s*", query)
    if m:
        lat, lon = float(m.group(1)), float(m.group(2))
        return (lat, lon) if abs(lat) <= 90 and abs(lon) <= 180 else None
    import geo
    try:
        rows = geo.nominatim(query)
    except geo.GeoUnavailable as e:
        print(f"⚠️  {e}: walking distances are missing, the place may still exist", file=sys.stderr)
        return None
    return (rows[0]["lat"], rows[0]["lon"]) if rows else None


def _walk_route(lat1, lon1, lat2, lon2):
    """Walking distance (m) + duration (min) via OSRM foot profile. Falls back to
    straight-line * 1.3 if OSRM is unreachable."""
    import math
    try:
        # routed-foot, NOT router.project-osrm.org: that demo server only runs the car
        # profile and silently ignores /foot/ (car routes use freeways/one-ways).
        url = (f"https://routing.openstreetmap.de/routed-foot/route/v1/foot/"
               f"{lon1},{lat1};{lon2},{lat2}?overview=false")
        r = _http_json(url, timeout=10)
        rt = r["routes"][0]
        return round(rt["distance"]), round(rt["duration"] / 60.0)
    except Exception:
        # haversine fallback, inflate ~1.3x for street routing, 80 m/min
        R = 6371000
        p1, p2 = math.radians(lat1), math.radians(lat2)
        dp = math.radians(lat2 - lat1); dl = math.radians(lon2 - lon1)
        a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
        d = R * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a)) * 1.3
        return round(d), round(d / 80.0)


_COORD_JS = r"""
(function(){
  // Booking property pages expose coords several ways; try them in order.
  var el=document.querySelector('[data-atlas-latlng]');
  if(el){var v=el.getAttribute('data-atlas-latlng'); if(/[-0-9.]+,[-0-9.]+/.test(v)) return v;}
  var html=document.documentElement.innerHTML;
  var m=html.match(/"latitude":\s*([-0-9.]+)\s*,\s*"longitude":\s*([-0-9.]+)/);
  if(m) return m[1]+","+m[2];
  m=html.match(/b_map_center_latitude\s*[=:]\s*([-0-9.]+)[\s\S]{0,60}?b_map_center_longitude\s*[=:]\s*([-0-9.]+)/);
  if(m) return m[1]+","+m[2];
  // any maps link with center/ll/lat-lon
  var a=document.querySelector('a[href*="maps.google"], a[href*="/maps"]');
  if(a){var mm=a.href.match(/([-0-9.]{4,}),([-0-9.]{4,})/); if(mm) return mm[1]+","+mm[2];}
  return "";
})()
"""


def _hotel_coords(url, cdp, cache_ttl=2592000):
    """Open a hotel's property page on the reused CDP tab and extract its
    (lat, lon). Cached 30d by URL (a hotel never moves)."""
    if not url:
        return None
    key = ("hotel_coords", url)
    hit = cache_get(key, ttl=cache_ttl)
    if hit:
        return tuple(hit)
    try:
        before = _ev(cdp, "location.href")
        cdp("Page.navigate", {"url": url})
        def _co():
            # ignore the previous page still showing while the new one commits
            if _ev(cdp, "location.href") == before or _ev(cdp, "document.readyState") == "loading":
                return None
            v = _ev(cdp, _COORD_JS)
            return v if isinstance(v, str) and "," in v else None
        val = (_wait_for(_co, 6, 0.3) or "").strip()      # poll for the coordinates (was sleep 6)
        if "," in val:
            lat, lon = [float(x) for x in val.split(",")[:2]]
            cache_set(key, [lat, lon])
            return (lat, lon)
    except Exception as e:
        _dbg(f"coordinates of {url}: {type(e).__name__}: {e}")
    return None


# Check-in window off a Booking property page. Booking's "24-hour front desk" facility tag has
# contradicted the page's own Check-in field (one US motel, Sep 2026), so the field decides.
_CHECKIN_JS = r"""(()=>{const L=document.body.innerText.split("\n").map(s=>s.trim()).filter(Boolean);
const i=L.findIndex(s=>/^Check-?in$/i.test(s));
return JSON.stringify({window:i>=0?L[i+1]:null,
 desk24:L.some(s=>/24-hour front desk|24 hour front desk|reception is available 24/i.test(s))});})()"""


def _checkin_info(url, cdp, cache_ttl=604800):
    """{'window': 'From 15:00 to 00:00', 'desk24': bool} for a Booking property page, cached 7d."""
    key = ("checkin_window", url)
    hit = cache_get(key, ttl=cache_ttl)
    if hit is not None:
        return hit or None
    info = None
    try:
        before = _ev(cdp, "location.href")
        cdp("Page.navigate", {"url": url})
        def _ci():
            if _ev(cdp, "location.href") == before or _ev(cdp, "document.readyState") == "loading":
                return None
            v = json.loads(_ev(cdp, _CHECKIN_JS) or "null")
            return v if v and v.get("window") else None
        # poll for the Check-in field for up to 6 s (was a blind sleep 6). No field by then: return None
        # (lockout "?") and cache nothing, so the next run reads the page again
        info = _wait_for(_ci, 6, 0.3)
    except Exception:
        pass
    if info and info.get("window"):
        cache_set(key, info)       # only cache a real read; a failed load retries next run
        return info
    return None


def _lockout(window, arrive):
    """'OK' | 'LOCKOUT' | '?': landing time `arrive` (HH:MM) vs a check-in window string."""
    if not window:
        return "?"
    if re.search(r"24 hours|anytime", window, re.I):
        return "OK"
    ts = []
    for h, m, ap in re.findall(r"(\d{1,2})(?::(\d{2}))?\s*([AaPp]\.?[Mm]\.?)?", window):
        if not (m or ap):
            continue
        h = int(h) % 12 + (12 if ap[:1].lower() == "p" else 0) if ap else int(h)
        ts.append(h * 60 + int(m or 0))
    if not ts:
        return "?"
    if len(ts) == 1:
        if not re.search(r"\b(until|till|before|by|to)\b", window, re.I):
            return "OK"            # "From 15:00": no stated end
        # "Until 22:00": only an end. "Until 02:00" ends after midnight, not before the day starts
        ts = [0, ts[0] + (1440 if ts[0] < 360 else 0)]
    start, end = ts[0], ts[1]
    if (end - start) % 1440 in (0, 1439):
        return "OK"                # "00:00 to 24:00", "00:00 to 23:59": all day
    if end <= start:
        end += 1440                # "15:00 to 00:00" / window runs past midnight
    hh, mm = map(int, arrive.split(":"))
    # note: flat +60 min landing->property; pass a later --arrive when the transfer is longer
    t = hh * 60 + mm + 60
    if hh < 6:
        t += 1440                  # small-hours landing = after the previous evening's window
    return "LOCKOUT" if t > end else "OK"


def _dated_url(h, res, adults, rooms, children, children_ages=()):
    """Booking property links carry no dates (scraper strips the query); add them back."""
    u = h.get("url") or ""
    if h.get("merchant") == "booking" and u and "?" not in u:
        u += "?" + urllib.parse.urlencode({
            "checkin": res["checkin"], "checkout": res["checkout"], "group_adults": adults,
            "no_rooms": rooms, "group_children": children, "age": list(children_ages),
            "selected_currency": res["currency"]}, doseq=True)
    return u


def _map_url(h, city):
    q = (f"{h['lat']},{h['lon']}" if h.get("lat") is not None and h.get("lon") is not None
         else f"{h['name']}, {city}")
    return "https://www.google.com/maps/search/?api=1&query=" + urllib.parse.quote(q)


# Booking nflt filter codes (convenience aliases -> Booking's own tokens).
# review_score: 70=7+,80=8+,90=9+ ; class=star rating ; hotelfacility/mealplan codes.
_AMENITY_NFLT = {
    "wifi": "hotelfacility=107",
    "parking": "hotelfacility=2",
    "pool": "hotelfacility=433",
    "aircon": "hotelfacility=17",
    "breakfast": "mealplan=1",
    "gym": "hotelfacility=11",
    "spa": "hotelfacility=54",
    "petfriendly": "hotelfacility=4",
    "familyrooms": "hotelfacility=28",
}


def _build_nflt(private_only=False, min_score=None, stars=None, amenities=None, extra=None):
    """Assemble Booking's nflt= filter string from convenience args.
    min_score: 7/8/9 (maps to review_score 70/80/90). stars: list of ints.
    amenities: list of aliases from _AMENITY_NFLT. extra: raw nflt tokens passthrough."""
    toks = []
    if private_only:
        toks += ["privacy_type=3", "privacy_type=4"]
    if min_score:
        toks.append(f"review_score={int(min_score) * 10}")
    if stars:
        toks += [f"class={int(s)}" for s in stars]
    if amenities:
        for a in amenities:
            tok = _AMENITY_NFLT.get(a.strip().lower())
            if not tok:
                raise InputError(f"unknown amenity {a!r}: use {', '.join(_AMENITY_NFLT)}")
            toks.append(tok)
    if extra:
        toks += [t for t in extra.split(";") if t]
    if not toks:
        return ""
    return "&nflt=" + urllib.parse.quote(";".join(toks), safe="=")


# Words that one site adds and another leaves out. NOT here, because they tell two hotels of one city
# apart: hostel, airport, express, select, premium ("Holiday Inn" / "Holiday Inn Express").
_NOISE_WORDS = {
    "hotel", "apartment", "apartments", "apart", "inn", "resort",
    "guesthouse", "guest", "house", "the", "by", "at", "of", "and",
    "international", "branch",
    "boutique", "suites", "suite", "residence", "residences", "lodge", "motel",
}


# Words that say what kind of place it is. The key above leaves them out, because sites add or drop them, but
# "Central Suites", "Central House" and "Hotel Central" can be three places in one street.
_KIND = {"apartment": "apartment", "apartments": "apartment", "apart": "apartment", "suite": "suite", "suites": "suite",
         "inn": "inn", "resort": "resort", "guesthouse": "house", "house": "house", "residence": "residence",
         "residences": "residence", "lodge": "lodge", "motel": "motel"}
_SAME_BUILDING_KM = 0.1


def _kinds(name):
    return {_KIND[w] for w in re.findall(r"\w+", fold(name)) if w in _KIND}


def _same_place(a, b):
    """Two rows with one match_key are the same hotel. When the names give another kind of place, only
    positions in the same building prove it: without them the rows stay apart."""
    if _far_apart(a, b):
        return False
    if _kinds(a["name"]) == _kinds(b["name"]):
        return True
    if None in (a.get("lat"), a.get("lon"), b.get("lat"), b.get("lon")):
        return False
    d = _haversine_km(a["lat"], a["lon"], b["lat"], b["lon"])
    return d is not None and d <= _SAME_BUILDING_KM


def _norm_name(n, city=None):
    """Normalise a property name into an order-independent token set key, so the
    same hotel matches across merchants that name it differently, e.g.
    'Lisbon Airport Star Inn' vs 'Star Inn Lisbon Airport'.
    """
    n = fold(n)                                    # "Hôtel Méridien" = "Hotel Meridien"
    n = re.sub(r"['‘`’]", "", n)
    # normalise digit-word joins: "7days" -> "7 days"
    n = re.sub(r"(\d)([a-z])", r"\1 \2", n)
    n = re.sub(r"[\W_]+", " ", n)                  # \W, not a-z: names in other scripts keep their key
    toks = [t for t in n.split() if t and t not in _NOISE_WORDS]
    if city:
        # drop the city name itself — one merchant prefixes it, the other doesn't
        ctoks = {c for c in re.sub(r"[\W_]+", " ", fold(city)).split()}
        toks = [t for t in toks if t not in ctoks] or toks
    # order-independent: sort and dedupe
    return " ".join(sorted(set(toks)))


def _dbg(msg):
    """Diagnostics to stderr only, so JSON stdout stays machine-readable."""
    if os.environ.get("HV_DEBUG"):
        sys.stderr.write(f"[hotel_verify] {msg}\n")


def _normalise(raw, merchant, city, nights, currency=None):
    """Turn merchant-shaped dicts into the canonical row schema.

    Shared by the DOM scrapers and the Agoda GraphQL adapter so both paths
    produce identical rows and downstream code stays merchant-agnostic.
    """
    out = []
    for h in clean(raw):
        p = h.get("price")
        # the API adapters send numbers; prices read from a page are text in the page's own format
        tot = p if isinstance(p, (int, float)) else parse_amount(p, currency)
        tot = round(tot) if tot else 0
        if tot < 1:
            continue
        score_txt = h.get("score", "")
        rc = _review_count(score_txt)
        row = {
            "merchant": merchant,
            "name": h["name"],
            "match_key": _norm_name(h["name"], city),
            "total": tot,
            "per_night": round(tot / nights),
            "room_type": _room_type(h.get("unit")),
            "bed_config": _bed_config(h.get("unit")),
            "unit": h.get("unit", ""),
            "score": _score(score_txt),
            "review_count": rc,
            "trusted": (rc or 0) >= 20,
            "star_class": int(h["star"]) if h.get("star") else None,
            "neighborhood": _neighborhood(h.get("addr", "")),
            "km_from_centre": _km(h.get("dist")),
            "km_from_beach": _km(h.get("beach")),
            "free_cancellation": bool(h.get("cancel")),
            "pay_at_property": bool(h.get("prepay")),
            "taxes_included": "include" in (h.get("taxes", "").lower()),
            "new_listing": bool(h.get("newbadge")),
            "rooms_left": h.get("left", "").strip(),
            "url": h.get("href", ""),
            "landmark_m": None,
            "landmark_walk_min": None,
            # how the site states fees inside `total`: "itemised" (Trip.com breakdown), "derived"
            # (Agoda, estimated by subtraction) or "unknown" (Booking.com, every DOM/fallback path).
            # Adapters override it through their "_fees_basis" key below.
            "fees_basis": "unknown",
        }
        # Booking shows either "Includes taxes and fees" or "+ EUR 24 taxes and charges" (taxes on top)
        # (only a "+" or "excl" counts, so a non-English "includes" line is never misread as taxes on top)
        tx = str(h.get("taxes") or "").lower()
        if merchant == "booking" and ("+" in tx or "excl" in tx) and "include" not in tx:
            row["taxes_excluded"] = True
            row["taxes_extra"] = _money(h["taxes"], currency)
        if merchant == "booking" and h.get("unit"):
            row["room_name"] = h["unit"].split(" | ")[0].strip()
        # pass through every merchant-specific extra (leading-underscore keys)
        for k, v in h.items():
            if k.startswith("_") and v not in (None, "", [], {}):
                row[k.lstrip("_")] = v
        out.append(row)
    return out


def _scrape_merchant(merchant, city, checkin, checkout, currency, adults, rooms,
                     children, nflt, nights, port, keep_tab, private_only=False, min_score=None,
                     max_km=None, fresh=False, children_ages=()):
    """Drive one merchant in the CDP browser and return parsed rows (never raises)."""
    spec = MERCHANTS[merchant]
    kw = {"children_ages": children_ages}
    gerr = None
    if merchant == "tripcom":
        return _tripcom_scrape(city, checkin, checkout, currency, adults, rooms, children,
                               nights, port, private_only=private_only, min_score=min_score,
                               max_km=max_km, fresh=fresh, children_ages=children_ages)
    if merchant == "agoda":
        # one agoda.com tab for both the city-id lookup and the GraphQL call (was two tabs, each
        # with its own blind 9 s home-page wait)
        ids, sure = _AGODA_CITY_CACHE.get(city.strip().lower()) or ([], False)
        cid = gr = gerr = wrong = None
        a_sess = None
        try:
            from browser_session import BrowserSession
            a_sess = BrowserSession(port, fresh=fresh)
            a_cdp = a_sess.cdp
            a_sess.navigate("https://www.agoda.com/")
            _wait_origin_ready(a_cdp, "agoda.com", 9)
            if not ids:
                ids, sure = _agoda_city_ids(city, port, a_cdp)
            # hotels in the wrong place: ask once more, for the next city when the first was a guess
            for cid in (ids[:1] * 2 if sure else (ids * 2)[:2]):
                # Preferred path: Agoda's own GraphQL endpoint. Richer (room size, tax-exclusive
                # rate, availability counts) and ~3x the inventory of the rendered page.
                # Falls back to DOM scraping if the endpoint or the template drifts.
                graw, gerr = _agoda_graphql_rows(city, checkin, checkout, currency, adults,
                                                 rooms, children, port, cid, nights, cdp=a_cdp,
                                                 children_ages=children_ages)
                if wrong and not graw:
                    break               # keep the refusal: the page fallback cannot check the city
                gr = _normalise(graw or [], merchant, city, nights, currency)
                wrong = _wrong_place(city, gr, sure)
                if not wrong:
                    break
        except Exception as e:
            gerr = f"{type(e).__name__}: {e}"
        finally:
            if a_sess:
                a_sess.close()
        if not ids:
            if gerr:        # the agoda.com tab itself failed (attach/navigate): report that error
                return [], f"Agoda failed before the city-id lookup: {gerr}", ""
            return [], ("could not resolve Agoda numeric city id for %r — their /search "
                        "redirects to the homepage without it" % city), ""
        kw["city_id"] = cid = cid or ids[0]
        if gr:
            return [] if wrong else gr, wrong, f"https://www.agoda.com/graphql/search [citySearch cityId={cid}]"
        _dbg(f"agoda graphql fell back to DOM: {gerr}")
    url = spec["url"](city, checkin, checkout, currency, adults, rooms, children, nflt, **kw)
    from browser_session import BrowserSession
    sess = BrowserSession(port, fresh=fresh)
    cdp = sess.cdp
    rows, err = [], None
    try:
        cdp("Page.navigate", {"url": url})
        # poll for cards instead of sleeping blindly; bail out early if the merchant
        # bounced us somewhere else (Agoda 302s to / when the search is malformed)
        probe = spec.get("ready_js")
        want_host = urllib.parse.urlparse(url).hostname or ""
        want_host = ".".join(want_host.split(".")[-2:])      # booking.com / agoda.com
        card_js = "JSON.stringify({n:%s,h:location.pathname,d:location.hostname,y:document.scrollingElement.scrollHeight})" % (probe or "0")
        deadline = time.time() + spec.get("max_wait", 45)
        settled = False
        prev_n = prev_y = None
        while True:                     # check at once, then every 0.4 s (was: sleep 3 s first)
            try:
                st = json.loads(_ev(cdp, card_js) or "null") or {}
            except Exception:
                st = {}
            if st and want_host in (st.get("d") or ""):     # not the previous page still showing
                if merchant == "agoda" and st.get("h") in ("/", ""):
                    err = ("redirected to homepage — search URL rejected "
                           "(city id likely stale/invalid)")
                    break
                n = st.get("n") or 0
                if n > 0 and n == prev_n and st.get("y") == prev_y:                   # cards present and no more arriving
                    settled = True
                    break
                prev_n, prev_y = n, st.get("y")
            if time.time() >= deadline:
                break
            time.sleep(0.4)
        if err:
            raise RuntimeError(err)
        if not settled and (prev_n or 0) == 0:
            # nothing rendered by max_wait: give the page its old settle window, polling for cards
            _wait_for(lambda: (json.loads(_ev(cdp, card_js) or "{}").get("n") or 0) > 0, spec["settle"], 0.4)
        sig_js = "JSON.stringify([document.scrollingElement.scrollHeight,%s])" % (probe or "0")
        for y in spec["scrolls"]:
            cdp("Runtime.evaluate", {"expression": f"window.scrollTo(0,{y})"})
            _wait_stable(cdp, sig_js, 3.0, need=3, min_wait=1.2)   # was a blind sleep(2) per scroll
        if probe:
            # Lazy-loaded cards can arrive late when three sites load at once (Las Vegas, 18 Dec 2026:
            # Booking 19 cards instead of 36 in some parallel runs). Keep scrolling to the bottom until
            # the card count stops growing twice in a row, waiting up to 4 s for each new batch.
            cnt = lambda: _ev(cdp, probe) or 0
            n_prev, flat = cnt(), 0
            for _ in range(8):
                cdp("Runtime.evaluate", {"expression": "window.scrollTo(0,document.scrollingElement.scrollHeight)"})
                _wait_for(lambda: cnt() > n_prev, 4.0, 0.3)
                n_now = cnt()
                flat = flat + 1 if n_now <= n_prev else 0
                _dbg(f"{merchant} cards after bottom scroll: {n_now}")
                if flat >= 2:
                    break
                n_prev = max(n_prev, n_now)
        r = cdp("Runtime.evaluate", {"expression": spec["scrape"], "returnByValue": True})
        raw = json.loads(r.get("result", {}).get("result", {}).get("value") or "[]")
        rows = _normalise(raw, merchant, city, nights, currency)
        if not rows:
            err = _empty_reason(cdp, len(raw))
        if merchant == "agoda" and rows:        # the page shows no city or position: only a sure id passes
            err = _wrong_place(city, rows, sure)
            rows = [] if err else rows
        if not keep_tab:
            try:
                cdp("Page.navigate", {"url": _REUSE_URL_TAG})
            except Exception:
                pass
    except Exception as e:                      # one dead merchant must not kill the run
        err = f"{type(e).__name__}: {e}"
    finally:
        sess.close(keep_tab=keep_tab)
    if err and gerr:                            # Agoda: the DOM fallback failed too; keep both reasons
        err = f"{err} (GraphQL first: {gerr})"
    return rows, err, url


def _payable(r):
    """What the stay costs: the total plus the taxes that Booking adds on top of it (when it says how much)."""
    return r["total"] + ((r.get("taxes_extra") or 0) if r.get("taxes_excluded") else 0)


_SAME_HOTEL_KM = 0.4  # same name within 400 m: one property; farther apart: two hotels


def _far_apart(a, b):
    """True when both rows have coordinates and they are more than _SAME_HOTEL_KM apart: two hotels
    that share a name (chain branches, or a city with two 'Ibis' hotels) must stay separate."""
    if None in (a.get("lat"), a.get("lon"), b.get("lat"), b.get("lon")):
        return False
    d = _haversine_km(a["lat"], a["lon"], b["lat"], b["lon"])
    return d is not None and d > _SAME_HOTEL_KM


def _group_offers(all_rows):
    """Rows from every merchant -> one hotel per normalised name, cheapest first. "Cheapest" counts the
    taxes that Booking lists on top of a price (_payable), so EUR 100 + 24 does not beat EUR 120 all-in.

    Each hotel is a copy of its cheapest row (the headline) plus "offers": the cheapest offer per
    merchant, headline first. Every later offer carries room_match and room_match_vs, the merchant
    whose room it was compared with: the headline offer, or, when the headline names no room
    (Agoda's list never does), the first offer that names one. The printout says "same room as
    <merchant>" when that merchant is not the headline, so the label is never read against a room
    the traveller is not looking at.
    """
    groups = {}
    for r in all_rows:
        same_name = groups.setdefault(r["match_key"] or r["name"].lower(), [])
        g = next((g for g in same_name if all(_same_place(r, x) for x in g)), None)
        if g is None:
            same_name.append([r])
        else:
            g.append(r)

    hotels = []
    for g in (g for same_name in groups.values() for g in same_name):
        g.sort(key=_payable)
        primary = dict(g[0])
        seen_m, g_offers = set(), []
        for o in g:  # cheapest offer per merchant: a merchant listing the property twice is one site
            if o["merchant"] not in seen_m:
                seen_m.add(o["merchant"]); g_offers.append(o)
        ref = next((o for o in g_offers if o.get("room_name")), g_offers[0])
        offers = []
        for o in g_offers:
            vs = None if o is g_offers[0] else (g_offers[0] if o is ref else ref)
            offers.append({"merchant": o["merchant"], "total": o["total"],
                           "per_night": o["per_night"], "room_type": o["room_type"],
                           "bed_config": o["bed_config"],
                           "room_name": o.get("room_name") or "",
                           "room_match": room_match(vs, o) if vs is not None else None,
                           "room_match_vs": vs["merchant"] if vs is not None else None,
                           "fees_basis": o.get("fees_basis") or "unknown",
                           "due_at_hotel": o.get("due_at_hotel"),
                           "fee_items": o.get("fee_items") or [],
                           "hotel_fees": o.get("hotel_fees"),
                           "taxes_excluded": bool(o.get("taxes_excluded")),
                           "taxes_extra": o.get("taxes_extra"),
                           "free_cancellation": o["free_cancellation"],
                           "url": o["url"]})
        primary["offers"] = offers
        primary["merchants_seen"] = sorted({o["merchant"] for o in g})
        primary["cross_verified"] = len(primary["merchants_seen"]) > 1
        with_coords = sum(1 for o in g_offers if o.get("lat") is not None and o.get("lon") is not None)
        primary["match_basis"] = ("name" if not primary["cross_verified"] else
                                  "name+coords" if with_coords == len(g_offers) else "name only")
        if len(g_offers) > 1:  # between sites: a second room on the same site is not "the next price"
            primary["price_spread"] = round(_payable(g_offers[-1]) - _payable(g_offers[0]))
            primary["beats_next_by"] = round(_payable(g_offers[1]) - _payable(g_offers[0]))
        else:
            primary["price_spread"] = 0
            primary["beats_next_by"] = None
        hotels.append(primary)
    hotels.sort(key=_payable)
    return hotels


# Bump when the result shape or meaning changes, so verify() never serves a cached result from an
# older version (3: Trip.com all-in totals, fees_basis, room_match/room_match_vs on offers;
# 4: stricter name matching, taxes on top counted in the ranking, star filter on every site;
# 5: same-name hotels farther than 400 m apart stay separate;
# 6: generic tier words (standard/classic/basic) ignored by room_match;
# 7: match_basis field and private/ensuite ignored by room_match;
# 8: hotels outside the named city are refused;
# 9: children's ages sent to the sites; an empty page counts as a fault unless the site says "none").
_RESULT_SCHEMA = 9


def verify(city, checkin, checkout, currency=None, private_only=False, port=None,
           adults=1, rooms=1, children=0, children_ages=(), min_score=None, stars=None, amenities=None,
           nflt_extra=None, cache_ttl=3600, keep_tab=False, landmark=None, landmark_top=10,
           merchants=("booking",), max_km=None, arrive=None, arrive_top=10, free_cancel=False):
    import settings as _S
    currency = normalize_currency(_S.cur(currency))
    nights = check_dates(checkin, checkout, hotel=True)
    check_party(adults, children, rooms)
    from hotels import ages_for
    children_ages = tuple(ages_for(children, children_ages))
    if min_score is not None and not 0 <= float(min_score) <= 10:
        raise InputError(f"min_score must be between 0 and 10, got {min_score!r}")
    if stars and any(int(s) < 1 or int(s) > 5 for s in stars):
        raise InputError(f"stars must be from 1 to 5, got {list(stars)!r}")
    nflt = _build_nflt(private_only, min_score, stars, amenities, nflt_extra)
    port = _port(port)

    merchants = tuple(merchants)
    if any(m.strip().lower() == "all" for m in merchants):
        merchants = ALL_MERCHANTS
    merchants = tuple(m.strip().lower() for m in merchants if m.strip().lower() in MERCHANTS)
    if not merchants:
        raise ValueError(f"no valid merchants; choose from {sorted(MERCHANTS)} or 'all'")

    key = ("hotel_verify", _RESULT_SCHEMA, city, checkin, checkout, currency, private_only, adults,
           rooms, children, children_ages, min_score, tuple(stars or ()), tuple(amenities or ()), nflt_extra,
           landmark, landmark_top, merchants, max_km, arrive, arrive_top, free_cancel)
    hit = cache_get(key, ttl=cache_ttl)
    if hit is not None:
        return hit

    # health check
    try:
        v = urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=4).read()
        if b"Browser" not in v:
            raise ConnectionError("something else listens there")
    except Exception as e:
        raise RuntimeError(f"No browser answers on port {port} ({e}). Leave out --port to let "
                           f"browser.py find or start one, or start a browser with "
                           f"--remote-debugging-port={port}.")

    all_rows, per_merchant, errors = [], {}, {}
    # Merchants run concurrently, one fresh tab (own websocket) each, when there is more than one
    # and the caller did not ask to keep the tab. A single merchant keeps the old reused-tab path.
    par = len(merchants) > 1 and not keep_tab

    reused = set()

    def _site_key(m):
        return ("hotel_verify_site", _RESULT_SCHEMA, m, city, checkin, checkout, currency, adults, rooms, children,
                children_ages, nflt, private_only, min_score, max_km)

    def _run(m):
        kept = cache_get(_site_key(m), ttl=min(cache_ttl, 900)) if par else None
        if kept:  # this site answered a few minutes ago, when another one failed
            reused.add(m)
            return tuple(kept)
        return _scrape_merchant(m, city, checkin, checkout, currency, adults,
                                rooms, children, nflt, nights, port, keep_tab,
                                private_only=private_only, min_score=min_score,
                                max_km=max_km, fresh=par, children_ages=children_ages)
    if par:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=len(merchants)) as ex:
            futs = {m: ex.submit(_run, m) for m in merchants}
            outs = {}
            for m, f in futs.items():
                try:
                    outs[m] = f.result()
                except Exception as e:          # _scrape_merchant should never raise; belt and braces
                    outs[m] = ([], f"{type(e).__name__}: {e}", "")
    else:
        outs = {m: _run(m) for m in merchants}
    raw_counts = {}
    for m in merchants:                         # merge in the requested order: display tiebreak stays stable
        rows, err, url = outs[m]
        raw_counts[m] = len(rows)
        # Booking's nflt privacy tokens are a hint too (16 Dec 2026: a "1 bunk bed" DORM row came back
        # under privacy_type=3/4), so the room-type filter runs for every merchant
        if private_only:
            # an untyped room ("?") at a hostel is usually a dorm bed: Agoda's cheapest Lisbon
            # --private row (2026-12-16) was "Lisboa Central Hostel" with room_type "?"
            rows = [r for r in rows if r["room_type"] != "dorm" and not (
                r["room_type"] == "?" and re.search(r"hostel|backpack|capsule|pod\b",
                                                     f"{r.get('name', '')} {r.get('property_type') or ''}", re.I))]
        # min-score is enforced HERE for every merchant, Booking included: Booking's nflt
        # review_score token is only a hint (16 Dec 2026 it returned 4.0- and 1.2-rated rows
        # under review_score=80). A row without a score fails a min-score filter.
        if min_score:
            rows = [r for r in rows if r["score"] is not None and r["score"] >= float(min_score)]
        # stars: Booking filters them itself (class=N), Agoda and Trip.com get no star filter in the request.
        # A row with another class never passes; a row without a class passes only on Booking, which
        # already filtered it.
        if stars:
            rows = [r for r in rows if (r["star_class"] in stars if r["star_class"] else m == "booking")]
        if free_cancel:
            rows = [r for r in rows if r["free_cancellation"]]
        # distance cap: each merchant measures from its own "centre" (Booking: its city
        # centre; Agoda: median of results; Trip.com: its keyword centre) -> approximate.
        # Rows with NO distance are kept, never silently dropped.
        if max_km is not None:
            rows = [r for r in rows if r["km_from_centre"] is None or r["km_from_centre"] <= max_km]
        per_merchant[m] = {"count": len(rows), "url": url,
                           "cheapest": min((r["total"] for r in rows), default=None)}
        if err:
            errors[m] = err
        all_rows += rows

    # ---- cross-merchant match: group by normalised name, keep cheapest as primary ----
    rows = _group_offers(all_rows)

    # --- landmark distance: geocode once, then walk-route the top-N cheapest ---
    landmark_coord = None
    if landmark:
        q = landmark if "," in landmark else f"{landmark}, {city}"      # "lat,lon" goes through as it is
        landmark_coord = _geocode(q)
        if landmark_coord:
            def _lm(h, get_cdp):
                # Agoda/Trip.com rows already carry WGS84 coords -> no page load
                hc = ((h["lat"], h["lon"]) if h.get("lat") is not None and h.get("lon") is not None
                      else _hotel_coords(h["url"], get_cdp()))
                if hc:
                    m_, mins = _walk_route(hc[0], hc[1], landmark_coord[0], landmark_coord[1])
                    h["landmark_m"] = m_
                    h["landmark_walk_min"] = mins
            _per_hotel(rows[:max(0, landmark_top)], _lm, port)

    # --- check-in window vs landing time: read off the Booking property page of the top-N ---
    if arrive:
        def _arr(h, get_cdp):
            # start as "unchecked": if anything below raises (_attach, page load), the hotel must not
            # print like one with no check-in problem
            h.update(checkin_window=None, desk24_tag=False, lockout="unchecked", checkin_note="check failed")
            burl = next((o["url"] for o in h.get("offers", [])
                         if o["merchant"] == "booking" and o["url"]), None)
            if not burl:
                h["checkin_note"] = "not on Booking"
                return
            info = _checkin_info(burl, get_cdp())
            h.pop("checkin_note", None)
            h["checkin_window"] = (info or {}).get("window")
            h["desk24_tag"] = bool((info or {}).get("desk24"))
            h["lockout"] = _lockout(h["checkin_window"], arrive)
        _per_hotel(rows[:max(0, arrive_top)], _arr, port)

    result = {"city": city, "checkin": checkin, "checkout": checkout,
              "nights": nights, "currency": currency, "count": len(rows), "hotels": rows,
              "party": {"adults": adults, "children": children, "children_ages": list(children_ages), "rooms": rooms},
              "merchants": list(merchants), "per_merchant": per_merchant}
    if children_ages and "tripcom" in merchants:
        result["party_note"] = ("Trip.com: it is not verified that this search applies the children's ages; "
                                "check the party on its page before you book")
    if errors:
        result["merchant_errors"] = errors
    if landmark:
        result["landmark"] = landmark
        result["landmark_coord"] = list(landmark_coord) if landmark_coord else None
    # Do not cache a result that may be incomplete: a merchant error, or a merchant that returned
    # nothing (or only a sliver) while another returned a full list, would otherwise be served for
    # cache_ttl. The result is still returned.
    counts = [c for c in raw_counts.values()]
    thin = (len(counts) > 1 and max(counts) >= 10 and
            any(c < max(2, max(counts) // 5) for c in counts))
    no_place = bool(landmark and not landmark_coord)
    if not errors and not thin and not no_place and min(counts or [0]) > 0:
        cache_set(key, result)
    else:
        for m, (site_rows, err, url) in outs.items():  # keep the good sites, so that a new run asks only the others
            if par and m not in reused and not err and len(site_rows) >= max(2, max(counts) // 5):
                cache_set(_site_key(m), [site_rows, err, url])
        result["not_cached"] = ("merchant error" if errors else "the landmark was not found" if no_place
                                else "a merchant returned no/very few rows")
    return result


def cleanup_tabs(port=None):
    """Close leftover scratch tabs of this tool. Returns count closed. In a browser that the tool did not
    start, only its own tagged blank tabs count: a Booking or Google tab there can be the user's."""
    try:
        port = _port(port)
        targets = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=5))
    except Exception:
        return 0
    import browser
    pats = ("#ftp-hotel-verify",) + (("booking.com/searchresults", "google.com/travel/hotels/entity")
                                     if browser.is_ours(port) else ())
    n = 0
    for t in targets:
        if t.get("type") == "page" and any(p in t.get("url", "") for p in pats):
            _close_tab(t["id"], port)
            n += 1
    return n


def _fee_note(o, cur, short=False):
    """The fee note for a row or offer, worded by how the site states its fees (fees_basis).
    "" when there is nothing to say (Booking's list gives no breakdown: the legend says so)."""
    basis = o.get("fees_basis") or "unknown"
    if o.get("due_at_hotel"):           # Trip.com's itemised breakdown: part of the total is paid there
        if short:
            return f"💵{o['due_at_hotel']:.0f} at hotel"
        return (f"💵 {cur} {o['due_at_hotel']:.0f} of it due at the hotel"
                + (f" ({', '.join(o['fee_items'])})" if o.get("fee_items") else ""))
    if basis == "derived" and o.get("hotel_fees"):      # Agoda: a subtraction, so an estimate
        return (f"💵incl. ≈{o['hotel_fees']:.0f} fees (est.)" if short
                else f"💵 incl. ≈{cur} {o['hotel_fees']:.0f} fees (est.)")
    if o.get("taxes_excluded"):
        extra = o.get("taxes_extra")
        return f"+{cur} {extra:.0f} taxes not in price" if extra and not short else "+taxes not in price"
    if basis == "unknown" and o.get("merchant") not in (None, "booking"):
        return "fees?"                  # a fallback total (Agoda DOM, Trip.com text): no breakdown
    return ""


def _room_label(o, headline):
    """room_match text for a ↳ line; names the compared site when it is not the headline offer."""
    rm = o.get("room_match") or "room not checked"     # .get: results cached by older versions
    vs = o.get("room_match_vs")
    if vs and vs != headline:
        rm = {"same room": f"same room as {vs}",
              "room may differ": f"room may differ from {vs}'s"}.get(rm, rm)
    return rm


def _offer_line(o, cur, headline):
    fee = _fee_note(o, cur, short=True)
    return (f"           ↳ {o['merchant']:<10} {cur} {o['total']:<6}"
            f" ({o['per_night']}/nt) {o['room_type']}"
            f"{' ✓cxl' if o.get('free_cancellation') else ''}{' ' + fee if fee else ''}"
            f" | {_room_label(o, headline)}" + (f": {o['room_name'][:50]}" if o.get("room_name") else ""))


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("city", nargs="?"); ap.add_argument("checkin", nargs="?")
    ap.add_argument("checkout", nargs="?")
    ap.add_argument("--currency", default=None, help="default: your settings.py currency")
    ap.add_argument("--private", action="store_true", help="private/entire-place rooms only")
    ap.add_argument("--adults", type=int, default=None)
    ap.add_argument("--rooms", type=int, default=None)
    ap.add_argument("--children", type=int, default=None)
    ap.add_argument("--ages", default=None, help="children's ages, comma-separated (default: your settings)")
    ap.add_argument("--min-score", type=float, default=None,
                    help="minimum guest review score (7, 8, or 9)")
    ap.add_argument("--stars", default=None,
                    help="comma-separated hotel star classes, e.g. 4,5")
    ap.add_argument("--free-cancel", action="store_true", help="only rooms with free cancellation")
    ap.add_argument("--amenities", default=None,
                    help="Booking.com only, comma-separated: wifi,parking,pool,aircon,breakfast,gym,spa,petfriendly,familyrooms")
    ap.add_argument("--nflt", default=None, help="raw Booking nflt tokens (semicolon-separated) passthrough")
    ap.add_argument("--landmark", default=None,
                    help="custom place (e.g. a venue or an office) to compute WALKING distance from each "
                         "hotel, e.g. --landmark \"Rossio Square\" (city is appended automatically). "
                         "Accepts a raw \"lat,lon\" too.")
    ap.add_argument("--landmark-top", type=int, default=10,
                    help="how many of the cheapest hotels to compute landmark walk-distance for "
                         "(default 10; each costs ~6s of page load)")
    ap.add_argument("--port", type=int, default=None,
                    help="browser debugging port (default: browser.py finds or starts one)")
    ap.add_argument("--merchants", default="all",
                    help="comma-separated merchants to verify against: "
                         + ",".join(sorted(MERCHANTS)) + ", or 'all' (default: all = "
                         + "+".join(ALL_MERCHANTS) + "). "
                         "Multiple merchants are cross-matched by property name so you "
                         "can compare like-for-like and see the true cheapest seller. "
                         "Use --merchants booking for the old fast single-site run.")
    ap.add_argument("--top", type=int, default=25, help="rows to print (default 25)")
    ap.add_argument("--max-km", type=float, default=None,
                    help="drop properties farther than N km from the city centre (all merchants; "
                         "rows with unknown distance are kept)")
    ap.add_argument("--arrive", default=None, metavar="HH:MM",
                    help="landing time on check-in day: reads each top property's Booking check-in "
                         "window and flags LOCKOUT when landing+60min is past it")
    ap.add_argument("--arrive-top", type=int, default=10,
                    help="how many of the cheapest properties to check for --arrive (~6s each)")
    ap.add_argument("--json", action="store_true", help="raw JSON output")
    ap.add_argument("--no-cache", action="store_true")
    ap.add_argument("--cleanup", action="store_true",
                    help="close leftover CDP scratch tabs and exit")
    import settings as _S
    a = _S.fill_party(ap.parse_args(argv))
    if a.cleanup:
        print(f"closed {cleanup_tabs(a.port)} leftover scratch tab(s)")
        return 0
    if not (a.city and a.checkin and a.checkout):
        ap.error("city, checkin, checkout are required (unless --cleanup)")

    merch = tuple(x.strip().lower() for x in a.merchants.split(",") if x.strip())
    if "all" in merch:
        merch = ALL_MERCHANTS
    bad = [m for m in merch if m not in MERCHANTS]
    if bad:
        ap.error(f"unknown merchant(s): {','.join(bad)}. choose from {sorted(MERCHANTS)}")

    if a.arrive and not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", a.arrive):
        ap.error("--arrive must be HH:MM (24h), e.g. 23:14")
    try:
        stars = [int(x) for x in a.stars.split(",")] if a.stars else None
    except ValueError:
        ap.error(f"--stars must be a list such as 4,5, got {a.stars!r}")
    if stars and any(not 1 <= s <= 5 for s in stars):
        ap.error(f"--stars must be star classes from 1 to 5, got {a.stars!r}")
    if a.min_score is not None and not 0 <= a.min_score <= 10:
        ap.error(f"--min-score must be between 0 and 10, got {a.min_score!r}")
    if a.max_km is not None and a.max_km < 0:
        ap.error(f"--max-km must be 0 or more, got {a.max_km!r}")
    if a.top < 1:
        ap.error(f"--top must be 1 or more, got {a.top!r}")
    amenities = [x for x in a.amenities.split(",")] if a.amenities else None
    ages = _S._coerce("children_ages", a.ages) if a.ages else _S.get("children_ages") or []
    res = verify(a.city, a.checkin, a.checkout, a.currency, a.private, a.port,
                 adults=a.adults, rooms=a.rooms, children=a.children, children_ages=ages,
                 min_score=a.min_score, stars=stars, amenities=amenities,
                 nflt_extra=a.nflt, cache_ttl=0 if a.no_cache else 3600,
                 landmark=a.landmark, landmark_top=a.landmark_top,
                 merchants=merch, max_km=a.max_km, arrive=a.arrive, arrive_top=a.arrive_top,
                 free_cancel=a.free_cancel)
    failed = res.get("merchant_errors") or {}
    code = 0 if res["count"] else (2 if failed else 1)
    if a.json:
        print(json.dumps(res, ensure_ascii=False)); return code
    filt = []
    if a.private: filt.append("private-only")
    if a.min_score: filt.append(f"score≥{a.min_score}")
    if stars: filt.append(f"{a.stars}★")
    if a.free_cancel: filt.append("free cancellation")
    if amenities: filt.append("+".join(amenities) + (" (Booking only)" if len(merch) > 1 else ""))
    fstr = f"  [filters: {', '.join(filt)}]" if filt else ""
    src = " + ".join(m.capitalize() for m in res.get("merchants", ["booking"]) if m not in failed) or "no site answered"
    print(f"=== {res['city']}  {res['checkin']} -> {res['checkout']}  "
          f"({res['nights']} nights, {res['currency']}) — LIVE {src}, dated+verified ==={fstr}")
    pm = res.get("per_merchant", {})
    if len(pm) > 1 or res.get("merchant_errors"):
        bits = []
        for m, info in pm.items():
            c = info.get("cheapest")
            bits.append(f"{m}: {info['count']} props" + (f", from {c}" if c else ", NO RESULTS"))
        print("   sources — " + " | ".join(bits))
    for m, e in (res.get("merchant_errors") or {}).items():
        print(f"   ⚠️  {m} FAILED: {e}")
    if a.landmark:
        lc = res.get("landmark_coord")
        loc = f" @ {lc[0]:.4f},{lc[1]:.4f}" if lc else " (could not geocode!)"
        print(f"📍 walking distance to: {a.landmark}{loc}")
        if lc:
            import geo
            print(f"   map data {geo.CREDIT}")
    if res.get("party_note"):
        print(f"⚠️ {res['party_note']}")
    print(f"{res['count']} available properties"
          + ("" if res["count"] or not failed else ": a site failed, so this does not mean that there are none") + "\n")
    for h in res["hotels"][:a.top]:
        tag = {"dorm": "DORM", "private": "PRIV", "?": "?   "}[h["room_type"]]
        sc = f"{h['score']:.1f}" if h["score"] else "-"
        rc = h["review_count"]
        rc_s = (f"{rc}" if rc else "0").rjust(4)
        km = f"{h['km_from_centre']:.1f}km" if h["km_from_centre"] is not None else "  -  "
        stars = ("★" * h["star_class"]) if h["star_class"] else ""
        # optional landmark walk column
        lm = ""
        if a.landmark:
            if h["landmark_m"] is not None:
                lm = f" | 🎯{h['landmark_m']/1000:.1f}km/{h['landmark_walk_min']}min"
            else:
                lm = " | 🎯  -  "
        # flags row: cancellation / pay-at-property / trust / scarcity
        flags = []
        if h["free_cancellation"]: flags.append("✓cxl")
        if h["pay_at_property"]:  flags.append("payProp")
        if not h["trusted"]:       flags.append("⚠fewRev")
        if h["new_listing"]:       flags.append("⚠new")
        if h["rooms_left"]:        flags.append("⏳" + h["rooms_left"].replace(" at this price", ""))
        fee = _fee_note(h, res["currency"])
        if fee:
            flags.append(fee)
        lk = h.get("lockout")
        if lk == "LOCKOUT":
            flags.append(f"🔒LOCKOUT check-in {h['checkin_window']}"
                         + (" (page also tags a 24h desk: ask the property)" if h.get("desk24_tag") else ""))
        elif lk == "OK":        flags.append(f"✓check-in {h['checkin_window']}")
        elif lk == "?":         flags.append("?check-in window unreadable")
        elif lk == "unchecked": flags.append(f"?check-in not checked ({h.get('checkin_note') or 'not on Booking'})")
        nb = h["neighborhood"] or "—"
        win = ""
        if len(res.get("merchants", [])) > 1:
            win = f" @{h['merchant']}"
            if h.get("cross_verified") and h.get("beats_next_by"):
                win += f" (−{h['beats_next_by']} vs next)"
        print(f"  {res['currency']} {h['total']:<6} ({h['per_night']:>4}/nt) | {tag} | "
              f"{sc:>4}({rc_s}) | {km:>7} | {nb[:18]:<18} | {h['name'][:30]:<30} {stars}{lm}{win}")
        if flags:
            print(f"           {h['bed_config'] or h['room_type']:<22} {' · '.join(flags)}")
        if len(h.get("offers", [])) > 1 and h.get("room_name"):
            print(f"           room: {h['room_name'][:70]}")
        print(f"           book: {_dated_url(h, res, a.adults, a.rooms, a.children, ages[:a.children])}")
        print(f"           map:  {_map_url(h, res['city'])}")
        # show every merchant's price for this property when more than one sells it
        if len(h.get("offers", [])) > 1:
            for o in h["offers"][1:]:
                print(_offer_line(o, res["currency"], h["merchant"]))
    legend = ("\nlegend: score(reviews) · ✓cxl=free cancellation · payProp=pay at property · "
              "⚠fewRev=<20 reviews · ⚠new=no track record · ⏳=rooms left\n"
              "        totals as each site states them; Trip.com itemises fees, Agoda fees are estimated, "
              "Booking.com does not itemise; city tax may be counted differently\n"
              "        💵 = fees inside the total (Trip.com: the part due at the hotel; Agoda: ≈ estimate) · "
              "fees? = no fee breakdown for this price · +taxes not in price = Booking adds taxes on top")
    if len(res.get("merchants", [])) > 1:
        legend += ("\n        @merchant=cheapest seller · ↳=same property at another merchant · "
                   "properties on 1 merchant only are NOT cross-verified\n"
                   "        ↳ room: same room = names and beds match · room may differ = check the room "
                   "before you compare prices · room not named = the site's list shows no room name\n"
                   "        (rooms are compared with the cheapest offer, or with the first site that names "
                   "its room when the cheapest does not: then the line says which, e.g. same room as tripcom)")
    if a.landmark:
        legend += " · 🎯=walking dist/time to landmark"
    print(legend)
    return code


if __name__ == "__main__":
    raise SystemExit(run_cli(main))
