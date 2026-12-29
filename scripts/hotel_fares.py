#!/usr/bin/env python
"""hotel_fares.py — free Google Hotels pricing with REAL date-dependent rates.

Usage:
  python hotel_fares.py LOCATION CHECKIN CHECKOUT [ADULTS] [LIMIT] [CURRENCY]
  python hotel_fares.py Lisbon 2027-04-14 2027-04-17 1 8 EUR

Prints cheapest-first hotels with TOTAL and per-night price for the EXACT dates.

============================================================================
THE DATE FIX (Jul 2026) — why this file builds its own `ts=` param
============================================================================
The upstream `fast-hotels` library sends a legacy `ths=` parameter that encodes
dates as ISO strings (`2027-04-14`). Google's current Hotels endpoint IGNORES
that for pricing and silently returns a generic "tonight, 1 night" rate — so
every date returned identical prices and sold-out/over-anchor weeks looked cheap.

Reverse-engineered the live site (captured a real dated search): Google now uses
a `ts=` parameter whose dates are STRUCTURED integers, not strings:
    location { city: "Lisbon" }               # field 3>1>1>2>7
    check_in  { year:2027, month:4, day:14 }  # field 3>2>2>1  {1,2,3}
    check_out { year:2027, month:4, day:17 }  # field 3>2>2>2  {1,2,3}
    nights: 3                                  # field 3>2>2>3
    currency { "EUR" }                         # field 5>1>7
We rebuild that protobuf by hand below (verified byte-identical to Google's own
`ts=`), and it returns TRUE date-dependent prices. The geo place_id is optional
— city name alone works.

NOTE: This is still a "from / cheapest advertised" rate and does NOT guarantee a
bookable room. For availability + room TYPE (dorm vs private), use hotel_verify.py
(live Booking.com). hotel_fares.py is the fast dated-ballpark; verify before quoting.

MERCHANT ATTRIBUTION (--merchants, added Aug 2026)
============================================================================
Google Hotels is an AGGREGATOR: the list card shows one anonymous "from" price
with NO indication of which booking site is quoting it. That gap caused a real
error — a scan once quoted USD 6-7/nt floors that were dismissed as "Google
fiction" because nobody could see the source. With --merchants we can now
see they were real prices from budget OTAs, just not the tier being compared.

Pass --merchants to resolve the per-site breakdown (Trip.com / Agoda /
Booking.com / Expedia / the hotel's own site). Costs ONE extra HTTP request per
hotel returned, so keep LIMIT small when using it. Without the flag, behaviour
and output are byte-identical to before.

    python hotel_fares.py Lisbon 2027-04-14 2027-04-17 1 4 EUR --merchants

MODES & FLAGS
============================================================================
  --merchants        resolve which OTA quotes each price (parallel, retried)
  --verify           live room check via hotel_verify.py (browser; applies adults; sites' terms apply)
  --children=N       children to price (also give --ages=5,9: one age per child)
  --workers=N        merchant fetch concurrency (default 6; ~2x faster than 1)
  --flex[=N]         scan check-in +/-N days, same trip length, cheapest first
  --cities=A,B,C     price several cities in one process (shares page cache)
  --save[=path]      append timestamped JSONL snapshot for drift tracking
  --json             machine-readable output
  --links            print entity URLs
  --no-cache         bypass the on-disk cache

The page fetch is our own fetch() (TLS certificates verified, your market via gl=).

ADULTS ARE ENCODED (reversed 26 Dec 2026 by capturing Google's own UI URL)
============================================================================
The occupancy lives in `ts` field 2: one nested `1 { 1: 3 }` message per adult,
followed by `2: 0`. Captured in the browser: 1 adult had 1 marker, the default 2
had 2, and 3/4 adults had 3/4. Live check (Lisbon, 3 nights, EUR, same request):
cheapest whole-stay prices were ~64 (1 adult), ~130-143 (2 adults) and ~259
(4 adults), so the markers really change room pricing. A child is the same marker with {1: 2, 2: age}
(verified age 12 in a captured URL). Field 2's second value is 0 for the default
2 adults and 1 once the party is customised; rooms are not mapped (the Google
Hotels UI has no rooms selector).

`adults` now reaches the request, is part of the cache key, and --json reports
"adults_applied": true. For room-level details and fees use --verify (live room
check via hotel_verify.py, needs a browser).
"""
import sys, os, re, time, base64, json, threading
from datetime import date, datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import (InputError, backoff, cache_get, cache_set, check_dates, clean, normalize_currency,  # noqa: E402
                     pace_fault, pace_ok, parse_amount, run_cli, throttle)
import transport  # noqa: E402
from provider_api import ProviderError  # noqa: E402


# ---- ts= protobuf builder (Google Hotels current schema) --------------------
def _varint(n):
    out = b""
    while True:
        b = n & 0x7F
        n >>= 7
        out += bytes([b | (0x80 if n else 0)])
        if not n:
            break
    return out

def _tag(field, wt): return _varint((field << 3) | wt)
def _ld(field, payload): return _tag(field, 2) + _varint(len(payload)) + payload
def _vint(field, n): return _tag(field, 0) + _varint(n)
def _ymd(field, y, m, d): return _ld(field, _vint(1, y) + _vint(2, m) + _vint(3, d))

def build_ts(location, checkin, checkout, currency="USD", place_id="", adults=2, children_ages=()):
    """Build Google Hotels `ts=` param with structured-int dates and real occupancy. Byte-verified
    against a captured search: field 2.1 has one marker per adult ({1: 3}) and one per child
    ({1: 2, 2: age}). place_id is optional (city name suffices)."""
    y1, m1, d1 = map(int, checkin.split("-"))
    y2, m2, d2 = map(int, checkout.split("-"))
    nights = max(1, (date(y2, m2, d2) - date(y1, m1, d1)).days)
    markers = b"".join(_ld(1, _vint(1, 3)) for _ in range(max(1, int(adults))))
    kid_ages = tuple(int(a) for a in (children_ages or ()))
    for age in kid_ages:
        if not 0 <= age <= 17:
            raise InputError(f"child age must be 0-17, got {age}")
        markers += _ld(1, _vint(1, 2) + _vint(2, age))  # child: {1: 2, 2: age}
    # Field 2.2 is 0 for Google's default 2 adults and 1 once the party is customised (UI capture).
    custom = not (int(adults) == 2 and not kid_ages)
    f2 = markers + _vint(2, 1 if custom else 0)
    loc_fields = (_ld(6, place_id.encode()) if place_id else b"") + _ld(7, location.encode())
    loc = _ld(2, loc_fields) + _ld(3, b"")
    dates = _ld(2, _ld(2, _ymd(1, y1, m1, d1) + _ymd(2, y2, m2, d2) + _vint(3, nights)) + _ld(6, _vint(1, 1)))
    f3 = _ld(1, loc) + dates
    f5 = _ld(1, _ld(7, currency.encode()) + _ld(12, _vint(1, 1))) + _ld(3, b"")
    msg = _vint(1, 1) + _ld(2, f2) + _ld(3, f3) + _ld(5, f5)
    return base64.urlsafe_b64encode(msg).decode().rstrip("=")


# ---- fetch + parse ----------------------------------------------------------
JUNK = ("copyright", "spdx-license", "closure library", "license-identifier")

# primp impersonation target: must be a value primp actually ships. "chrome" = primp's
# newest Chrome (a pinned version like "chrome_131" silently fell back to 'random' in primp 1.3).
_IMPERSONATE = "chrome"

# One primp client per thread: creating one per request paid a fresh TLS/HTTP setup on every call.
# primp clients are not documented thread-safe, so a thread-local keeps parallel workers isolated.
_http_local = threading.local()


def _http_client():
    """The thread's primp client. It does not follow redirects: see _check()."""
    return transport.primp_client(_IMPERSONATE, False)


_REFUSED_KEY, _REFUSED_WAIT_S = ("google_hotels_refused",), 600
_ELSEWHERE = "best_hotels.py prices hotels without Google"


class Refused(ProviderError):
    """Google refused a request (HTTP 403/429 or its "unusual traffic" page). Not asked again for 10 minutes."""

    def __init__(self, message):
        super().__init__("google_hotels", message, status=429)


class OtherPage(ProviderError):
    """Google redirected to /travel/search. Its robots.txt disallows that page, so it is not read. Google picks
    the page per session: on 28 Dec 2026 about half of the new sessions were redirected."""

    def __init__(self):
        super().__init__("google_hotels", "Google sent its other results page, which this tool does not read")


def _not_refused_lately():
    at = cache_get(_REFUSED_KEY, ttl=_REFUSED_WAIT_S)  # kept on disk: a new run must not ask again either
    if at:
        left = max(1, round((_REFUSED_WAIT_S - (time.time() - at)) / 60))
        raise Refused(f"Google Hotels refused a request; not asked again for {left} more min. {_ELSEWHERE}")


def _check(status, location=""):
    """Raise Refused or OtherPage for an answer that is not the page asked for."""
    if status in (403, 429) or "/sorry/" in location:
        cache_set(_REFUSED_KEY, time.time())
        raise Refused(f"Google Hotels refused the request; not asked again for 10 min. {_ELSEWHERE}")
    if "/travel/search" in location:
        raise OtherPage()
    if status >= 300:
        raise RuntimeError(f"Google Hotels returned HTTP {status}" + (f" to {location[:60]}" if location else ""))


def entity_page(url, client=None, timeout=20):
    """HTML of one hotel's own Google page."""
    _not_refused_lately()
    r = (client or _http_client()).get(url, timeout=timeout)
    _check(getattr(r, "status_code", 200), transport.location_of(r))
    return r.text

# ONE currency-aware price regex, shared by the card parser AND the merchant
# scraper. These were previously two divergent copies and the card one lacked
# CNY — so a Google response rendered in CNY parsed ZERO prices and every card
# was silently skipped. Never fork this again.
# A code inside a word is part of a name, not a currency: "NOMAD 24 Suites" is not MAD 24.
_CUR_RE = (r"(?:[€£$¥₹₩฿₫₱₪₺]|(?<![A-Za-z])(?:USD|EUR|GBP|SGD|CHF|SEK|NOK|DKK|AUD|CAD|JPY|INR|CNY|"
           r"KRW|THB|MYR|IDR|VND|PHP|TWD|HKD|NZD|ZAR|AED|PLN|CZK|HUF|TRY|RON|BGN|ISK|RSD|UAH|GEL|"
           r"KZT|ILS|SAR|QAR|KWD|BHD|OMR|JOD|EGP|MAD|TND|KES|NGN|MOP|PKR|LKR|BDT|NPR|BRL|MXN|ARS|CLP|"
           r"COP|PEN|UYU|CRC|DOP|RM|Rp)\s?)\s*([0-9][0-9,.]*)")


# What a price sign can mean. "$" is left open: Google writes a local dollar as "$" too.
_SIGN = {"€": {"EUR"}, "£": {"GBP", "EGP"}, "₹": {"INR"}, "₩": {"KRW"}, "฿": {"THB"}, "₫": {"VND"}, "₱": {"PHP"}, "₪": {"ILS"},
         "₺": {"TRY"}, "¥": {"JPY", "CNY"}, "RM": {"MYR"}, "RP": {"IDR"}}
_NOT_DOLLAR = {c for s in _SIGN.values() for c in s} | {"CHF", "SEK", "NOK", "DKK", "PLN", "CZK", "HUF", "RON", "AED", "SAR", "ZAR"}


def other_currency(text, currency):
    """The sign or code of the first price in `text` when it cannot be `currency`, else None."""
    m = re.search(_CUR_RE, text)
    if not m:
        return None
    sign = text[m.start():m.start(1)].strip().upper()
    if sign == "$":
        return sign if currency in _NOT_DOLLAR else None
    return sign if currency not in _SIGN.get(sign, {sign}) else None


def _price(text, currency=None):
    """Digits matched by _CUR_RE -> float via the one shared parser (handles '1,345', '1.333,50',
    three-decimal currencies). The page is requested in English, but formats vary by currency."""
    return parse_amount(text, currency)

# Absolute price floors are currency-blind: a legitimate USD 7/nt budget room on
# a 1-night query totals 9 and used to be dropped by a flat `price < 10`. These
# are per-NIGHT floors, and only junk below them is discarded.
_MIN_PER_NIGHT = {
    "JPY": 500, "KRW": 5000, "IDR": 30000, "VND": 50000, "INR": 150,
    "THB": 100, "PHP": 100, "TWD": 60, "CNY": 15, "ZAR": 40, "HKD": 15,
}
_MIN_PER_NIGHT_DEFAULT = 2  # USD/EUR/GBP/SGD/AUD/CAD/CHF... tier



def stay_total(text, nights, currency=None):
    """The WHOLE-STAY price in the text of a hotel card or a seller row, or None.

    Google leads with the price per NIGHT and shows the stay total after it, or not at all (three
    layouts seen on 2026-12-25 for the same 3-night search): "€59 €176 total 3 nights with taxes + fees",
    "€53 €53 €159 Visit site", and only "€42 38% less than usual". Until then the first number was
    printed as the total, so a 3-night stay looked three times cheaper than it was.
    Without a stay total in the text the result is nightly x nights (Google rounds the nightly price).
    """
    m = re.search(_CUR_RE + r"\s*total\b", text)
    if m:
        return _price(m.group(1), currency)
    vals = [v for v in (_price(x, currency) for x in re.findall(_CUR_RE, text)) if v]
    if not vals:
        return None
    stay = vals[0] * nights
    return next((v for v in vals[1:] if nights > 1 and 0.9 * stay <= v <= 1.6 * stay), stay)


_DATA = re.compile(r"AF_initDataCallback\(\{key: 'ds:0'.*?data:(.*?), sideChannel", re.S)


def _page_data(html, nights, currency):
    """{hotel name: {"total", "lat", "lon"}} from the data inside the plain results page. The total is None
    unless it is for this number of nights in this currency. A name that two hotels share is left out."""
    m = _DATA.search(html)
    try:
        items = json.loads(m.group(1))[8] if m else []
    except (ValueError, IndexError, TypeError):
        return {}
    out, twice = {}, set()
    for it in items if isinstance(items, list) else []:
        try:
            for b in it[1].values():
                name, (lat, lon) = b[1].strip(), b[2][0][:2]
                twice.update({name} & set(out))
                fact = out[name] = {"total": None, "lat": float(lat), "lon": float(lon)}
                if b[6][1][3] == currency and b[6][2][8][2] == nights:
                    found = re.search(_CUR_RE, b[6][2][9][0])
                    fact["total"] = _price(found.group(1), currency) if found else None
        except (LookupError, TypeError, ValueError, AttributeError):
            continue  # not a hotel, or a hotel without a price
    return {k: v for k, v in out.items() if k not in twice}


def parse_cards(html, nights, currency):
    """Google Hotels results page -> rows; "price" is the total for the whole stay. "estimated": neither the
    card nor the page's data gives a total, so the price is the (rounded) nightly price x nights. The plain page
    has another heading class than the other one, and its cards show only nightly prices."""
    from selectolax.lexbor import LexborHTMLParser
    data = _page_data(html, nights, currency)
    floor = _MIN_PER_NIGHT.get(currency, _MIN_PER_NIGHT_DEFAULT) * nights
    rows, wrong = [], None
    for c in LexborHTMLParser(html).css("div.uaTTDe"):
        nm = c.css_first("h2.BgYkof") or c.css_first("h2")
        nm = clean(nm.text(strip=True)) if nm else None
        if not nm or any(j in nm.lower() for j in JUNK):
            continue
        # the separator matters: without it "€42" + "38% less than usual" reads as €4238
        txt = c.text(separator=" ", strip=True)
        nmatch = re.search(r"(\d+)\s*night", txt)  # sanity: is the card for our night count?
        priced = txt.replace(nm, " ", 1)  # without the name: it can hold "PEN 2" or "$1"
        other = other_currency(priced, currency)
        if other:  # never label a dollar price as euros
            wrong = other
            continue
        price = stay_total(priced, nights, currency)
        if price is None or price < floor:  # currency-aware floor per night, NOT a flat `< 10`
            continue
        rating = None
        rel = c.css_first("span.KFi5wf.lA0BZ")
        if rel:
            try:
                rating = float(rel.text(strip=True))
            except ValueError:
                pass
        url = None
        a = c.css_first("a[href]")
        if a:
            href = a.attributes.get("href")
            if href and href.startswith("/travel/"):
                url = "https://www.google.com" + href
            elif href and href.startswith("http"):
                url = href
        fact = data.get(nm) or {}
        estimated = nights > 1 and not re.search(_CUR_RE + r"\s*total\b", txt)
        if estimated and fact.get("total") and 0.9 * price <= fact["total"] <= 1.6 * price:
            price, estimated = fact["total"], False
        rows.append({"name": nm, "price": price, "rating": rating, "estimated": estimated,
                     "lat": fact.get("lat"), "lon": fact.get("lon"),
                     "nights_on_card": int(nmatch.group(1)) if nmatch else None,
                     "url": url, "merchant": None, "offers": None,
                     "merchant_status": "not_requested"})
    if wrong and not rows:
        raise RuntimeError(f"Google Hotels answered with prices in {wrong}, not in {currency}: not used")
    return rows


def fetch_offers(entity_href, client=None, timeout=20, retries=1, _page_cache=None, nights=1):
    """Return {"status": ..., "offers": [{merchant, price}]} for one hotel's
    Google Hotels entity page. "price" is the total for `nights` nights.

    WHY: the results-list card shows only a single anonymous "from" price with no
    indication of WHICH booking site is quoting it. The per-merchant breakdown
    (Trip.com / Agoda / Booking.com / the hotel's own site ...) lives one fetch
    deeper, on the entity page.

    TWO EXTRACTION PATHS (Aug 2026) — a single selector is NOT enough:
      A. STABLE: <button aria-label="Visit site for <Merchant>">. Human-readable,
         survives Google's CSS churn. The price is NOT on this node — walk up to
         ~6 ancestors until a currency match appears (empirically 2 levels).
      B. LEGACY: <div data-id="j2tiVc_<Merchant>">. `j2tiVc` is an OBFUSCATED,
         VOLATILE class: present on some entity pages, entirely absent on
         others. Kept as a fallback only.
    Anchoring on B alone silently returned zero merchants for whole cities.

    ⚠️ ENTITY URLs ARE SESSION-SCOPED. Each results fetch mints a fresh
    `?...&ts=` token; the same hotel yields a different URL every run. A URL from
    an earlier fetch often loads a page with NO offer block. Always pass a href
    captured in the SAME run — never a cached/persisted one.

    RETRIES: extraction is FLAKY, not deterministic. Measured Aug 2026: the same
    6 entity URLs returned 4/6 "ok" on one pass and 6/6 on the next two, with
    the SAME client. Ruled out as causes: URL time-decay (identical result at
    0/5/15/30/60s after the search) and rate-limiting (rapid-fire and 2s-paced
    both scored 6/6). It is simply transient, so `no_offers` is retried once by
    default — without it those misses silently became "no merchant".

    STATUS values (never raise into the caller):
      "ok"        offers found
      "no_offers" page fetched+parsed, no merchant block (after retries)
      "no_url"    caller passed nothing
      "error"     fetch/parse blew up
    """
    from selectolax.lexbor import LexborHTMLParser as _P
    if not entity_href:
        return {"status": "no_url", "offers": []}
    url = ("https://www.google.com" + entity_href
           if entity_href.startswith("/travel/") else entity_href)
    if "gl=" not in url:  # sellers for the user's own market, as in fetch()
        try:
            import settings as S
            url += ("&" if "?" in url else "?") + "gl=" + (S.get("country") or "US").lower()
        except Exception:
            pass

    # In-run page cache: a multi-city sweep can hit the same 2.3MB entity page
    # more than once. Keyed by URL, so session-scoped tokens stay correct.
    if _page_cache is not None and url in _page_cache:
        return _page_cache[url]

    result = {"status": "error", "offers": []}
    for attempt in range(max(1, int(retries) + 1)):
        try:
            doc = _P(entity_page(url, client, timeout))
        except Refused:
            result = {"status": "error", "offers": []}
            break
        except Exception:
            result = {"status": "error", "offers": []}
            if attempt < retries:
                time.sleep(1.0 + attempt)
            continue


        found = {}

        def _add(merchant, price):
            merchant = (merchant or "").strip().replace("_", " ")
            if not merchant or len(merchant) > 40:
                return
            if merchant not in found or (found[merchant] is None and price is not None):
                found[merchant] = price

        def _price_near(node, max_up=6):
            cur, depth = node, 0
            while cur is not None and depth < max_up:
                cur = cur.parent
                depth += 1
                if cur is None:
                    break
                total = stay_total(cur.text(separator=" ", strip=True), nights)
                if total is not None:
                    return total
            return None

        # A. stable aria-label path
        for nd in doc.css("[aria-label]"):
            label = nd.attributes.get("aria-label", "")
            if label.startswith("Visit site for"):
                _add(label.replace("Visit site for", ""), _price_near(nd))

        # B. legacy obfuscated data-id path
        for nd in doc.css("div[data-id]"):
            did = nd.attributes.get("data-id", "")
            if did.startswith("j2tiVc_"):
                _add(did.split("_", 1)[1], stay_total(nd.text(separator=" ", strip=True), nights))

        offers = [{"merchant": k, "price": v} for k, v in found.items() if v is not None]
        offers.sort(key=lambda o: o["price"])
        if offers:
            result = {"status": "ok", "offers": offers}
            break
        result = {"status": "no_offers", "offers": []}
        if attempt < retries:
            time.sleep(1.0 + attempt)  # transient; see RETRIES note above

    if _page_cache is not None:
        _page_cache[url] = result
    return result




def fetch(params, location):
    """GET Google Hotels' results page for a city (TLS certificates verified).

    Adds gl=<your country> so the sellers and prices are for
    your own market (settings.py "country"), not the server's guess."""
    try:
        import settings as S
        params = {"gl": (S.get("country") or "US").lower(), **params}
    except Exception:
        pass
    if not location:
        raise InputError("No location provided for hotel search.")
    _not_refused_lately()
    slug = location.strip().replace(" ", "+").lower()
    # Google Hotels fingerprints TLS: this one source needs Chrome impersonation.
    # min_gap=0: run() paces and retries, so a second wait here would only double the gap.
    try:
        return transport.request_text(
            f"https://www.google.com/travel/hotels/{slug}", source="google_hotels",
            policy=transport.HttpPolicy(retries=0, timeout=30, backend="primp",
                                        impersonate=_IMPERSONATE, params=params, min_gap=0,
                                        follow_redirects=False))
    except ProviderError as e:
        if e.status:
            _check(e.status, getattr(e.__cause__, "location", ""))
        raise RuntimeError(f"Google Hotels fetch failed: {e.message}") from None


def run(location, checkin, checkout, adults=1, limit=8, currency="USD", tries=4, cache_ttl=3600,
        merchants=False, max_workers=6, merchant_retries=1, _page_cache=None, children_ages=()):
    """-> (nights, lowest total, rows). Raises RuntimeError when neither a priced hotel nor a clean
    answer could be read on any try (offline, or an empty results page), and Refused at once when Google
    refuses. An empty
    page used to read as 'no hotels here'; it is indistinguishable from a block or consent wall.
    A city with hotels but none priced is reported as this RuntimeError too: we do not quote that
    silence as a price or as proof that nothing exists."""
    currency = normalize_currency(currency, default="USD")
    nights = check_dates(checkin, checkout, hotel=True)

    # Cache key must include `merchants` AND `limit`: enrichment only touches
    # rows[:limit], so a limit=2 run would otherwise satisfy a later limit=8 read
    # and hand back rows 3-8 permanently un-enriched with no way to tell.
    # "stay-total": results cached before 2026-12-25 hold nightly prices labelled as totals.
    kid_ages = tuple(int(a) for a in (children_ages or ()))
    if any(not 0 <= a <= 17 for a in kid_ages):
        raise InputError(f"child ages must be between 0 and 17, got {list(kid_ages)!r}")
    key = ("hotel_fares", "stay-total-occ-v3", location, checkin, checkout, currency,
           bool(merchants), int(limit), max(1, int(adults)), kid_ages)
    hit = cache_get(key, ttl=cache_ttl)
    if hit is not None:
        return nights, (hit[0]["price"] if hit else None), hit[:int(limit)]

    ts = build_ts(location, checkin, checkout, currency, adults=adults, children_ages=kid_ages)
    rows = []
    for attempt in range(tries):
        throttle()  # process-wide pacing; Google returns empty on rapid-fire
        try:
            res = fetch({"ts": ts, "hl": "en", "curr": currency}, location)
        except (InputError, Refused, ModuleNotFoundError):  # asking again does not help
            raise
        except OtherPage as e:  # not a fault: a new session can get the page that this tool reads
            transport.new_primp_client()
            if attempt + 1 < tries:
                backoff(attempt)
                continue
            raise RuntimeError(f"{e.message}, on {tries} tries; run again later. {_ELSEWHERE}") from None
        except Exception as e:  # no network, timeout, server error: back off and retry
            pace_fault()
            if attempt + 1 < tries:
                backoff(attempt)
                continue
            raise RuntimeError(f"{e} on {tries} tries; wait a minute and run again") from None
        rows = parse_cards(res, nights, currency)
        if rows:
            pace_ok()
            break
        pace_fault()  # empty page: slow the shared pacing instead of hammering
        if attempt + 1 < tries:
            backoff(attempt)  # jittered exponential; desyncs concurrent workers
    if not rows:
        # Every try came back with a page nobody could price. That is UNKNOWN, not "no hotels":
        # Google serves a consent wall / thin page under load and the same request works moments later.
        raise RuntimeError(f"Google Hotels returned no priced hotel for {location!r} on {tries} tries; "
                           f"retry later. This is NOT proof that no hotel exists.")

    rows.sort(key=lambda h: h["price"])

    # Opt-in: resolve WHICH booking site quotes each price.
    # Entity URLs are session-scoped, so these MUST be consumed in the same run
    # that produced them — hence enriching here rather than lazily on read.
    # PARALLEL: measured 2.3x faster than serial (6 fetches 3.8s -> 1.6s).
    if merchants and rows:
        from concurrent.futures import ThreadPoolExecutor
        targets = rows[:int(limit)]
        page_cache = {} if _page_cache is None else _page_cache

        def _enrich(h):
            # thread-local client: reused across hotels this worker handles, isolated per thread
            return h, fetch_offers(h.get("url"), client=_http_client(), retries=merchant_retries,
                                   _page_cache=page_cache, nights=nights)

        workers = max(1, min(int(max_workers), len(targets)))
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for h, result in ex.map(_enrich, targets):
                h["merchant_status"] = result["status"]
                if result["offers"]:
                    h["offers"] = result["offers"]
                    h["merchant"] = result["offers"][0]["merchant"]
                    best = result["offers"][0]["price"]
                    # The card's headline "from" price and the cheapest named
                    # offer are DIFFERENT numbers and often disagree. Surface it
                    # rather than letting the user assume the headline is best.
                    h["best_offer_price"] = best
                    h["beats_headline"] = round(h["price"] - best, 2) if best < h["price"] else 0

    if rows:  # an empty page is usually transient ("try re-running"): never serve it again from the cache
        cache_set(key, rows)
    lowest = rows[0]["price"] if rows else None
    return nights, lowest, rows[:int(limit)]


def run_flex(location, checkin, checkout, span=2, **kw):
    """Scan check-in dates from -span..+span days, keeping the SAME trip length.

    Hotel rates swing hard on weekends, so a 2-day shift often beats any amount
    of hotel-hopping. Returns [{"checkin","checkout","nights","lowest","hotels"}]
    sorted cheapest-first. Reuses run()'s cache, so re-scans are nearly free.
    """
    from datetime import timedelta
    trip = check_dates(checkin, checkout, hotel=True)
    d1 = date.fromisoformat(checkin)
    out = []
    for off in range(-int(span), int(span) + 1):
        ci = d1 + timedelta(days=off)
        co = ci + timedelta(days=trip)
        if ci < date.today():
            continue  # never quote a check-in in the past
        err = None
        try:
            n, lowest, hotels = run(location, ci.isoformat(), co.isoformat(), **kw)
        except RuntimeError as e:  # one bad day must not throw away the others
            n, lowest, hotels, err = trip, None, [], str(e)[:200]
        out.append({"checkin": ci.isoformat(), "checkout": co.isoformat(),
                    "nights": n, "lowest": lowest, "hotels": hotels,
                    "offset_days": off, "error": err})
    out.sort(key=lambda r: (r["lowest"] is None, r["lowest"]))
    return out


def run_cities(cities, checkin, checkout, **kw):
    """Price several cities in ONE invocation, sharing the entity-page cache.

    Trips are multi-stop; running N separate processes pays N cold starts and
    throws away the shared cache. Returns [{"city", "nights", "lowest",
    "hotels", "error"}] in the order given.
    """
    page_cache = {}
    results = []
    for city in cities:
        city = city.strip()
        if not city:
            continue
        try:
            n, lowest, hotels = run(city, checkin, checkout, _page_cache=page_cache, **kw)
            results.append({"city": city, "nights": n, "lowest": lowest,
                            "hotels": hotels, "error": None})
        except Exception as e:  # one bad city must not kill the sweep
            results.append({"city": city, "nights": None, "lowest": None,
                            "hotels": [], "error": f"{type(e).__name__}: {e}"})
    return results


def save_snapshot(payload, path=None):
    """Append a timestamped snapshot to a JSONL file for drift tracking.

    Markdown planning notes go stale silently; this gives an append-only record
    so "USD 14/nt in July" can be compared against today instead of trusted.
    Returns the path written.
    """
    import json as _json
    if path is None:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from settings import user_path
        d = user_path("cache")
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, "hotel-fares-snapshots.jsonl")
    rec = dict(payload)
    rec["snapshot_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(_json.dumps(rec, ensure_ascii=False, default=str) + "\n")
    except OSError as e:
        return f"(snapshot failed: {e})"
    return path


def _fmt_hotel(h, nights, currency, show_merchants, show_links):
    """Render one hotel row (+ its offer lines). Shared by all output modes."""
    lines = []
    per = h["price"] / nights
    rating = f"{h['rating']}" if h["rating"] else "-"
    warn = "" if (h["nights_on_card"] in (None, nights)) else f"  ⚠️card={h['nights_on_card']}nt"
    if h.get("merchant"):
        via = f" | via {h['merchant']}"
    elif show_merchants:
        via = f" | ⚠️ merchant {h.get('merchant_status', 'unknown')}"
    else:
        via = ""
    if h.get("estimated"):
        warn += f"  (nightly price x {nights})"
    # flag when a named offer undercuts the headline "from" price
    beat = ""
    if h.get("beats_headline"):
        beat = f"  💰 best offer {currency}{h['best_offer_price']:.0f} (-{h['beats_headline']:.0f})"
    lines.append(f"  TOTAL {currency}{h['price']:<8.0f} ({per:>5.0f}/nt) | rating {rating:<4} | "
                 f"{h['name'][:44]}{via}{warn}{beat}")
    for o in (h.get("offers") or [])[1:]:
        lines.append(f"        {'':>14}{currency}{o['price']:<8.0f} via {o['merchant']}")
    if show_links and h.get("url"):
        lines.append(f"        {h['url']}")
    return lines


def main(argv):
    if argv and argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    if len(argv) < 3:
        print(__doc__)
        return 1
    location, checkin, checkout = argv[0], argv[1], argv[2]
    # optional positional: adults, limit, currency
    # flags: --links --merchants --json --no-cache --flex[=N] --cities=A,B --save[=path] --workers=N --currency=XXX
    pos = [x for x in argv[3:] if not x.startswith("-")]
    flags = [x for x in argv[3:] if x.startswith("-")]
    known = ("--links", "--merchants", "--json", "--no-cache", "--flex", "--cities", "--save",
             "--workers", "--currency", "--verify", "--children", "--ages")
    for fl in flags:  # a typo such as --merchant used to be ignored without a word
        if fl.split("=", 1)[0] not in known:
            raise InputError(f"unknown option {fl!r}. Options: {' '.join(known)} (values as --flex=3)")

    def _int(raw, what, lo):
        try:
            v = int(raw)
        except ValueError:
            v = None
        if v is None or v < lo:
            raise InputError(f"{what} must be a whole number from {lo}, got {raw!r} "
                             "(order: LOCATION CHECKIN CHECKOUT [ADULTS] [LIMIT] [CURRENCY])")
        return v

    def _flag_val(name, default=None):
        for f in flags:
            if f == name:
                return default
            if f.startswith(name + "="):
                return f.split("=", 1)[1]
        return None

    adults = _int(pos[0], "ADULTS", 1) if len(pos) > 0 else 1
    limit = _int(pos[1], "LIMIT", 1) if len(pos) > 1 else 8
    import settings as S
    if "--currency" in flags:
        raise InputError("write the currency as --currency=EUR")
    currency = S.cur(_flag_val("--currency") or (pos[2] if len(pos) > 2 else None))
    check_dates(checkin, checkout, hotel=True)
    show_links = "--links" in flags
    show_merchants = "--merchants" in flags
    as_json = "--json" in flags
    note = sys.stderr if as_json else sys.stdout  # with --json, stdout holds the JSON document only
    cache_ttl = 0 if "--no-cache" in flags else 3600
    workers = _int(_flag_val("--workers") or 6, "--workers", 1)
    try:
        children = int(_flag_val("--children") or 0)
    except ValueError:
        raise InputError(f"--children must be a whole number, got {_flag_val('--children')!r}") from None
    if children < 0:
        raise InputError(f"--children must be 0 or more, got {children}")
    try:
        ages = [int(x) for x in (_flag_val("--ages") or "").split(",") if x.strip()]
    except ValueError:
        raise InputError("--ages must be ages separated by commas, e.g. --ages=5,9") from None
    if len(ages) != children:
        raise InputError(f"--ages needs one age per child (got {len(ages)} for {children}); e.g. --children=1 --ages=5")
    if any(not 0 <= a <= 17 for a in ages):
        raise InputError(f"--ages must be between 0 and 17, got {ages}")

    has_flex = any(f == "--flex" or f.startswith("--flex=") for f in flags)
    flex_span = _int(_flag_val("--flex", "2") or 2, "--flex", 0) if has_flex else 0
    cities_raw = _flag_val("--cities")
    has_save = any(f == "--save" or f.startswith("--save=") for f in flags)
    save_path = _flag_val("--save", "") or None

    # ---- live room check (browser via hotel_verify.py): applies adults/rooms for real ----
    if "--verify" in flags:
        if cities_raw or has_flex:
            raise InputError("--verify works for one city; leave out --flex and --cities")
        import hotel_verify as HV
        res = HV.verify(location, checkin, checkout, currency=currency, adults=adults, children=children,
                        children_ages=ages)
        failed = res.get("merchant_errors") or {}
        hotels = res.get("hotels") or []
        rows = [{"name": h["name"], "total": h["total"], "per_night": h["per_night"],
                 "merchant": h.get("merchant"), "score": h.get("score"),
                 "room_type": h.get("room_type"), "url": h.get("url"),
                 "offers": h.get("offers") or []} for h in hotels[:limit]]
        payload = {"mode": "verify", "location": location, "checkin": checkin, "checkout": checkout,
                   "currency": currency, "adults_requested": int(adults), "adults_applied": True,
                   "children_requested": children, "children_ages": ages, "children_applied": True,
                   "merchants": res.get("merchants"), "merchant_errors": failed, "hotels": rows}
        code = 0 if rows else (2 if failed else 1)
        if has_save:
            print(f"[snapshot] {save_snapshot(payload, save_path)}", file=note)
        if as_json:
            import json
            print(json.dumps(payload, ensure_ascii=False))
            return code
        print(f"=== {location}  {checkin} -> {checkout}  ({currency}, live room check, "
              f"{adults} adult(s)) ===")
        for m, e in failed.items():
            print(f"  ⚠️ {m} FAILED: {e}")
        for h in rows:
            print(f"  {currency} {h['total']:<7.0f} ({h['per_night']:>5.0f}/nt) | {h['merchant']:<10} | "
                  f"{h['name'][:44]} | {h['room_type']}")
            if show_links and h["url"]:
                print(f"        {h['url']}")
        return code

    common = dict(adults=adults, limit=limit, currency=currency, children_ages=ages,
                  cache_ttl=cache_ttl, merchants=show_merchants, max_workers=workers)

    def _code(found):
        """0 = a price, 2 = no price and a search failed, 1 = no price."""
        return 0 if any(r["lowest"] for r in found) else 2 if any(r["error"] for r in found) else 1

    # ---- multi-city sweep ----------------------------------------------------
    if cities_raw:
        cities = [c for c in cities_raw.split(",") if c.strip()]
        results = run_cities(cities, checkin, checkout, **common)
        payload = {"mode": "cities", "checkin": checkin, "checkout": checkout,
                   "currency": currency, "adults_requested": int(adults),
                   "adults_applied": True, "children_requested": children, "children_ages": ages,
                   "children_applied": True, "results": results}
        if has_save:
            print(f"[snapshot] {save_snapshot(payload, save_path)}", file=note)
        if as_json:
            import json
            print(json.dumps(payload, indent=2, ensure_ascii=False))
            return _code(results)
        for r in results:
            if r["error"]:
                print(f"=== {r['city']}: ERROR {r['error']}")
                continue
            print(f"=== {r['city']}  {checkin} -> {checkout}  "
                  f"({r['nights']} nights, {currency})  lowest: {r['lowest']}")
            for h in r["hotels"]:
                for line in _fmt_hotel(h, r["nights"], currency, show_merchants, show_links):
                    print(line)
        return _code(results)

    # ---- flexible dates ------------------------------------------------------
    if has_flex:
        scans = run_flex(location, checkin, checkout, span=flex_span, **common)
        payload = {"mode": "flex", "location": location, "span_days": flex_span,
                   "currency": currency, "adults_requested": int(adults),
                   "adults_applied": True, "children_requested": children, "children_ages": ages,
                   "children_applied": True, "scans": scans}
        if has_save:
            print(f"[snapshot] {save_snapshot(payload, save_path)}", file=note)
        if as_json:
            import json
            print(json.dumps(payload, indent=2, ensure_ascii=False))
            return _code(scans)
        print(f"=== {location}  flexible +/-{flex_span}d  ({currency}) — cheapest first ===")
        for s in scans:
            tag = "  <-- original" if s["offset_days"] == 0 else ""
            print(f"  {s['checkin']} -> {s['checkout']}  ({s['nights']}nt)  "
                  + (f"lowest {currency}{s['lowest']:.0f}" if s["lowest"] else
                     f"NOT PRICED: {s['error'] or 'no result, retry'}") + tag)
        best = scans[0] if scans else None
        if best and best["lowest"] and best["offset_days"] != 0:
            print(f"\nBest window {best['checkin']} -> {best['checkout']}:")
            for h in best["hotels"]:
                for line in _fmt_hotel(h, best["nights"], currency, show_merchants, show_links):
                    print(line)
        return _code(scans)

    # ---- single city ---------------------------------------------------------
    nights, lowest, hotels = run(location, checkin, checkout, **common)
    payload = {"mode": "single", "location": location, "checkin": checkin,
               "checkout": checkout, "nights": nights, "currency": currency,
               "lowest": lowest, "adults_requested": int(adults),
               "adults_applied": True, "children_requested": children, "children_ages": ages,
               "children_applied": True, "merchants_requested": show_merchants,
               "hotels": hotels}
    if has_save:
        print(f"[snapshot] {save_snapshot(payload, save_path)}", file=note)
    if as_json:
        import json
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    print(f"=== {location}  {checkin} -> {checkout}  ({nights} nights, {currency}) ===")
    print(f"lowest total: {lowest}")
    if not hotels:
        print("  (no results — try re-running; Google Hotels returns thin results transiently)")
    for h in hotels:
        for line in _fmt_hotel(h, nights, currency, show_merchants, show_links):
            print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(run_cli(main))
