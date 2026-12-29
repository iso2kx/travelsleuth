#!/usr/bin/env python
"""hotel_reviews.py - deal-breakers from guest reviews, and photos that guests posted.

    python hotel_reviews.py "Palace Station" "Las Vegas"                    # deal-breakers
    python hotel_reviews.py "Palace Station" "Las Vegas" --guest-photos     # + guest photos (Trip.com)
    python hotel_reviews.py ... [--reviews 150] [--json]
    python hotel_reviews.py --selftest

Finding the hotel: the tool first looks the name up on Trip.com. A Trip.com hotel counts only when
it has every distinctive word of your query and no other distinctive words (generic words such as
"hotel", "casino", "spa", "centro" and amenity phrases such as "theme park" do not count). When
several hotels pass and none has exactly your words, it refuses and lists them: use the full name
("ibis Lisboa" is ambiguous; "ibis Lisboa Centro Liberdade" is not). It then searches Wego with the
same rule ("Circus Circus Manor Motor Lodge" is NOT "Circus Circus Hotel, Casino & Theme Park").
When both sites give map points, they must be less than 1 km apart. A match that had no position
check is labelled "name only, position not checked" (this includes Trip.com fallback reviews and
guest photos when Wego did not confirm the position). Read the matched names it prints.

Deal-breakers, source 1 - Wego (no browser, no key): the newest N reviews (default 150) from Wego's
public endpoint (`hotels_search_reviews`; the reviews come from booking.com and other sites). Each
review keeps what the guest liked and disliked as separate text, so a problem counts only when it is
in the "disliked" part.

Deal-breakers, source 2 - Trip.com, used only when Wego has no matching hotel or no reviews for it:
the newest 100 reviews of any rating, plus the newest 100 negative reviews. Trip.com reviews are one
block of text with no liked/disliked parts, so ONLY REVIEWS RATED 6/10 OR LOWER ARE COUNTED.
Percentages use the newest 100 reviews; low-rated reviews older than those are shown as "+N older".

Per problem (noise, smoke, bugs, dirt and smell, air conditioning, shower and water, staff, fees,
safety, lifts, building work, wifi) it shows how many reviews mention it, the newest date and one
short quote. A problem is REPEATED when at least 3 reviews and at least 5% of the reviews read
mention it. The counts are keyword matches. Read the quotes before you drop a hotel. With 0 reviews
it says "cannot judge"; with fewer than 20 it says "none found in only N reviews", not "none found".

Guest photos (--guest-photos): photos that guests attached to their Trip.com reviews, newest first,
with the guest's rating and date. They are real guest photos, not always the room (a view, a
breakfast, a pool...).

Limits: Wego allows about 10 searches a minute; this tool waits 6 s between Wego calls (up to 7
calls per hotel: search, up to 2 map checks, up to 4 review pages). Trip.com's robots.txt does not
allow automated access to /restapi/soa2/, which this uses (1-4 calls per hotel, 2 s apart). Results
are cached on disk for 24 h (~/.cache/travelsleuth/reviews/, or $FTP_REVIEWS_CACHE; --no-cache
skips it), so a repeat run makes no calls. Use it only for your own trips, a few hotels at a time,
and never in a fast loop over many hotels.
"""
import argparse
import hashlib
import json
import math
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import fold as _fold, run_cli  # noqa: E402
from settings import user_path  # noqa: E402
import transport  # noqa: E402

UA = {"User-Agent": "travelsleuth/1.0", "content-type": "application/json", "accept": "application/json"}
TRIP = "https://www.trip.com/restapi/soa2"
TRIP_IMG = "https://ak-d.tripcdn.com/images"
WEGO_GAP = 6.0       # seconds between Wego calls (about 10 a minute)
TRIP_GAP = 2.0       # seconds between Trip.com calls
TRIP_PAGE = 100      # Trip.com returns at most 100 reviews per call (tested 2026-12-18)
TRIP_LOW = 6         # Trip.com: only reviews rated <= this count as complaints
MAX_KM = 1.0         # Wego and Trip.com map points must be this close
CACHE_TTL = 24 * 3600  # check() results are reused for this long
CACHE_VER = 6        # bump when the shape or the matching rules of check() change
NAME_ONLY = "name only, position not checked"
FEW_REVIEWS = 20     # below this, "none found" is not a clean bill

# problem -> regex on the "disliked" text of a review
DEALBREAKERS = {
    "noise": r"\bnois[ey]|\bloud\b|thin walls?|can hear|could hear|slamming|\bmusic\b|\bparty\b(?!\s+of\b)",
    "smoke": r"\bsmok(?:e|ed|ing|y)\b(?!\s*(?:alarm|detector))|cigar|cigarette|\bweed\b|marijuana",
    "bugs": r"bed ?bugs?|cockroach|\broach(es)?\b|\bants\b|insects?|\bbugs?\b|\bmice\b|\brats?\b|fleas|bites?\b",
    "dirt or smell": r"dirty|filthy|\bstain(?:s|ed)?\b|\bmou?ld|\bsmell(?:s|ed|ing)?\b(?!\s+(?:nice|good|great|clean|fresh|lovely))|odou?r|musty|\bhairs? (in|on)\b|not clean|unclean",
    "air conditioning": r"\bair ?con|\ba/c\b|\bac\b|aircon|too hot|very hot|stuffy|\bheating\b|freezing",
    "shower or water": r"shower|hot water|water pressure|\bdrain|\bleak|toilet",
    "staff": r"\brude\b|unfriendly|unhelpful|unprofessional|\bimpolite\b",
    "fees": r"resort fee|hidden (fee|charge)|\bdeposit\b|extra charge|overcharg|charged (me|us|twice)|\bfees?\b",
    "safety": r"unsafe|not safe|homeless|\bdrugs?\b|sketchy|dangerous|stolen|theft|\bcrime\b",
    "lifts": r"\belevators?\b|\blifts? (were|was|is|are|broken|out)",
    "building work": r"construction|renovat|drilling|jackhammer|building work",
    "wifi": r"wi-?fi|internet",
}
_NOTHING = re.compile(r"^\W*(nothing|none|n/?a|no complaints?|all good|-+)\W*$", re.I)
# Negation only where "no X" means the problem is absent. Not for water/a-c/lifts/wifi, where
# "no hot water" / "no wifi" / "no lift" IS the complaint.
_NEGATABLE = {"noise", "smoke", "bugs", "dirt or smell", "staff", "fees", "safety", "building work"}
# Immediate negation only ('not noisy', 'no sign of bugs'); a negation in an earlier clause does not count.
_NEG_BEFORE = re.compile(
    r"(?:\b(?:no|not|never|without|zero|non|free\s+(?:of|from))\b[\s-]*(?:[a-z][a-z-]*\s+){0,2}"
    r"|\b\w+n['\u2019]t\s+(?:[a-z][a-z-]*\s+){0,2})$", re.I)
_SMOKE_FREE = re.compile(r"^[- ]?free\b", re.I)


def _match_ok(text, start, end):
    """The match is a real hit unless negated ('not noisy', 'non-smoking', \"didn't smell\",
    'smoke-free')."""
    prefix = text[max(0, start - 32):start]
    if _NEG_BEFORE.search(prefix):
        return False
    return not _SMOKE_FREE.match(text[end:end + 8])


def _first_hit(text, rx, negatable):
    """First non-negated match of rx in text, or None."""
    if not text or _NOTHING.match(text):
        return None
    for m in rx.finditer(text):
        if not negatable or _match_ok(text, m.start(), m.end()):
            return m
    return None


# ---------------------------------------------------------------- matching names

_STOP = {"hotel", "hotels", "the", "and", "by", "inn", "suites", "&", "-", "of", "de", "da", "do", "la", "le",
         "el", "resort", "a", "an", "at"}
# words a site may add or drop without it being a different hotel
_GENERIC = {"casino", "spa", "boutique", "collection", "rooms", "apartments", "apartment", "guesthouse",
            "hostel", "center", "centre", "centro", "city", "downtown", "s", "en", "y", "e", "und", "et",
            "aparthotel"}
# amenity phrases a site may add or drop ("Circus Circus Hotel, Casino & Theme Park")
_AMENITY = re.compile(r"\b(theme|water|amusement) ?park\b|\bconference (center|centre)\b|\bgolf (club|course)\b"
                      r"|\bbeach club\b|\bconvention (center|centre)\b")


# other spellings of a city name; a hotel name in that city may use any of them
_CITY_ALIASES = [
    {"lisbon", "lisboa"}, {"rome", "roma"}, {"milan", "milano"}, {"florence", "firenze"},
    {"naples", "napoli"}, {"venice", "venezia"}, {"turin", "torino"}, {"genoa", "genova"},
    {"munich", "munchen", "muenchen"}, {"cologne", "koln", "koeln"}, {"vienna", "wien"},
    {"prague", "praha"}, {"copenhagen", "kobenhavn"}, {"brussels", "bruxelles", "brussel"},
    {"athens", "athina"}, {"seville", "sevilla"}, {"warsaw", "warszawa"}, {"geneva", "geneve", "genf"},
    {"porto", "oporto"}, {"marseille", "marseilles"}, {"bucharest", "bucuresti"}, {"krakow", "cracow"},
    {"saigon", "hcmc"}, {"beijing", "peking"}, {"hague", "haag"}, {"antwerp", "antwerpen"},
]


def _city_words(city):
    cw = set(re.findall(r"\w+", _fold(city)))
    for group in _CITY_ALIASES:
        if cw & group:
            cw |= group
    return cw


def _words(s, city=""):
    cw = _city_words(city)
    s = re.sub(r"['\u2019\u2018`\u00b4]s\b", "s", _fold(s))      # "King's Inn" = "Kings Inn"
    s = _AMENITY.sub(" ", s)
    return {w for w in re.findall(r"\w+", s) if w not in _STOP and w not in cw}


def _distinct(s, city=""):
    """The words that tell one hotel from another: no stop, city or generic words."""
    return _words(s, city) - _GENERIC


def same_hotel(a, b, city=""):
    """True when two hotel names share most of their distinctive words. City words do not count.
    Loose: kept for callers that only group names. Matching uses name_score / parse_trip_keywords."""
    ta, tb = _words(a, city), _words(b, city)
    if not ta or not tb:
        return (a or "").strip().lower() == (b or "").strip().lower()
    return len(ta & tb) / min(len(ta), len(tb)) >= 0.6


def name_score(query, cand, city="", canon=None):
    """How well a candidate name fits, 0 = reject. The candidate must have every distinctive word of
    the query, and no distinctive word that is in neither the query nor the canonical (Trip.com) name.
    1.0 = exactly the same distinctive words."""
    q = _distinct(query, city)
    ref = q | (_distinct(canon, city) if canon else set())
    c = _distinct(cand, city)
    if not q or not c:
        return 1.0 if _fold(query).strip() == _fold(cand).strip() else 0.0
    if q - c:
        return 0.0                                    # a query word is missing: maybe a sibling hotel
    if c - ref:
        return 0.0                                    # extra words: a different hotel
    return round(0.5 + 0.5 * len(c & ref) / len(ref), 3)


def km(a, b):
    """Distance in km between (lat, lng) points."""
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 6371.0 * 2 * math.asin(min(1.0, math.sqrt(h)))


def _slack(p):
    """Wego sometimes rounds map points to 2 decimals (up to ~0.8 km off): allow for it, but only
    when both numbers are rounded (one round number alone is chance)."""
    return 0.8 if all(abs(v * 100 - round(v * 100)) < 1e-6 for v in p) else 0.0


# ---------------------------------------------------------------- Wego reviews

_wego_client = None


def _wego():
    global _wego_client
    if _wego_client is None:
        from hotels import WEGO_URL
        from _mcp import McpClient
        _wego_client = McpClient(WEGO_URL, min_gap=WEGO_GAP, timeout=90)
    return _wego_client


def pick_wego(results, name, city, canon=None):
    """Wego search results -> candidates [(score, id, name)] best first; wrong names removed."""
    out = []
    for i, x in enumerate((results or [])[:8]):
        if x.get("type") not in (None, "hotel") or x.get("id") is None:
            continue
        s = name_score(name, x.get("name"), city, canon)
        if s > 0:
            out.append((s, -i, int(x["id"]), x.get("name")))
    out.sort(reverse=True)
    return [(s, hid, n) for s, _, hid, n in out]


def wego_find(name, city, canon=None, where=None, call=None, in_city=None):
    """Hotel name + city -> (wego id, wego name, note). (None, None, why) when no Wego hotel passes the
    name rule, or when it is more than 1 km from the Trip.com map point `where` (lat, lng). The note
    is NAME_ONLY when no position check ran (no Trip.com point, or Wego has no map point). Without
    `where`, in_city(point) (see _in_city) still refuses a hotel in another city."""
    call = call or _wego().call
    r = call("places_find_location", {"query": f"{canon or name} {city}".strip(), "types": ["hotel"]})
    cands = pick_wego(r.get("results"), name, city, canon)
    if not cands:
        seen = ", ".join(f"'{x.get('name') or '?'}'" for x in (r.get("results") or [])[:4])
        return None, None, f"no Wego hotel with this name (Wego offered: {seen or 'nothing'})"
    # exact = the same words (generic ones too) as the query or the Trip.com name
    refs = [_words(name, city)] + ([_words(canon, city)] if canon else [])
    exact = [c for c in cands if _words(c[2], city) in refs]
    if len({c[1] for c in cands}) > 1 and not exact:
        return None, None, "ambiguous name, Wego has " + ", ".join(f"'{c[2]}'" for c in cands[:4])
    cands = exact or cands
    far = []
    for s, hid, wname in cands[:2]:
        if not where and not in_city:
            return hid, wname, f"{NAME_ONLY} (no Trip.com map point)"
        loc = (call("hotels_get_details", {"hotelId": hid}).get("location") or {})
        if loc.get("lat") is None or loc.get("lng") is None:
            return hid, wname, f"{NAME_ONLY} (Wego has no map point)"
        p = (float(loc["lat"]), float(loc["lng"]))
        if not where:
            if in_city(p) is False:
                far.append(f"'{wname}' is not in {city}")
                continue
            return hid, wname, f"{NAME_ONLY} (no Trip.com map point)"
        d = km(p, where)
        if d <= MAX_KM + _slack(p):
            return hid, wname, f"name match, {d:.2f} km from the Trip.com point"
        far.append(f"'{wname}' is {d:.1f} km")
    return None, None, f"Wego: {' and '.join(far)}" + (" from the Trip.com hotel: not the same" if where else "")


def wego_reviews(hotel_id, n=150, call=None):
    """Newest n reviews (50 per call): [{rating, date, pros, cons, title, guest, site}], newest first.
    Wego's paging is not stable (measured 2026-12-18: page 1 said hasMore=false with 49 reviews, page 2
    had 50 others, page 3 repeated page 1), so it pages until a page adds nothing new, at most
    n/50 + 1 calls, and drops repeats."""
    call = call or _wego().call
    out, seen = [], set()
    for page in range(1, (n + 49) // 50 + 2):
        r = call("hotels_search_reviews", {"hotelId": int(hotel_id), "page": page, "sort": "posted_at_desc",
                                           "pageSize": 50})
        new = 0
        for x in r.get("results") or []:
            rv = {"rating": x.get("rating"), "date": (x.get("postedAt") or "")[:10],
                  "pros": " ".join(x.get("pros") or []), "cons": " ".join(x.get("cons") or []),
                  "title": x.get("title") or "", "guest": x.get("guestType"), "site": x.get("providerCode")}
            key = (x.get("postedAt"), rv["title"], rv["rating"], rv["pros"][:80], rv["cons"][:80])
            if key not in seen:
                seen.add(key)
                out.append(rv)
                new += 1
        if not new or len(out) >= n:
            break
    out.sort(key=lambda r: r["date"], reverse=True)
    return out[:n]


def _quote(text, rx, negatable=False, width=160):
    """The sentence of `text` that matches, shortened to `width` characters around the match.
    Negated mentions are skipped so the quote shows the actual complaint."""
    for s in re.split(r"(?<=[.!?])\s+|\n+", text):
        m = _first_hit(s, rx, negatable)
        if m:
            s = s.strip()
            if len(s) <= width:
                return s
            a = max(0, min(m.start() - width // 3, len(s) - width + 2))
            cut = s[a:a + width - 2].strip()
            return ("…" if a else "") + cut + ("…" if a + width - 2 < len(s) else "")
    return text[:width]


def dealbreakers(reviews, older=None):
    """reviews -> {"read", "first", "last", "problems": [{problem, count, pct, newest, quote, repeated}]}.
    A review counts once per problem, and only for text in its 'cons' part. `older`: extra low-rated
    reviews older than `reviews`; they add an "older" count but do not change count or pct.
    Negated mentions ('not noisy', 'no bugs') do not count for the problems where absence is good."""
    read = len(reviews)
    probs = []
    for name, pat in DEALBREAKERS.items():
        rx = re.compile(pat, re.I)
        negatable = name in _NEGATABLE
        hit = lambda r: _first_hit(r["cons"], rx, negatable) is not None
        hits = [r for r in reviews if hit(r)]
        old = [r for r in older or [] if hit(r)]
        if not hits and not old:
            continue
        top = sorted(hits or old, key=lambda r: r["date"], reverse=True)[0]
        pct = round(100 * len(hits) / read, 1) if read else 0.0
        p = {"problem": name, "count": len(hits), "pct": pct, "newest": top["date"],
             "rating": top["rating"], "quote": _quote(top["cons"], rx, negatable),
             "repeated": len(hits) >= 3 and pct >= 5}
        if old:
            p.update(older=len(old), oldest=min(r["date"] for r in old))
        probs.append(p)
    probs.sort(key=lambda p: (-p["repeated"], -p["count"], -p.get("older", 0)))
    dates = sorted(r["date"] for r in reviews if r["date"])
    return {"read": read, "first": dates[0] if dates else None, "last": dates[-1] if dates else None,
            "problems": probs}


# ---------------------------------------------------------------- Trip.com


def _trip_post(path, body, timeout=20):
    return transport.request_json(
        f"{TRIP}/{path}", method="POST", data=json.dumps(body).encode(),
        source="tripcom",
        policy=transport.HttpPolicy(retries=1, timeout=timeout, headers=UA, min_gap=TRIP_GAP))


_HEAD = {"platform": "PC", "cver": "0", "bu": "IBU", "group": "trip", "locale": "en-US", "region": "US",
         "currency": "USD", "isSSR": False}


def _trip_point(c):
    for co in c.get("coordinateItemList") or []:
        try:
            la, lo = float(co.get("latitude")), float(co.get("longitude"))
        except (TypeError, ValueError):
            continue
        if co.get("coordinateType") in ("NORMAL", "GOOGLE") and (la, lo) != (-1.0, -1.0):
            return (la, lo)
    return None


def _in_city(city):
    """-> f(point): True or False, None when the city's position is not known. OpenStreetMap is asked once."""
    area = []

    def f(pt):
        import geo
        if not city or not pt:
            return None
        if not area:
            try:
                area.append(geo.city_area(city))
            except geo.GeoUnavailable:
                area.append(None)
        return geo.in_city(area[0], *pt) if area[0] else None
    return f


def _names_city(sub, city):
    """Whether Trip.com's address line names the city (its first part: "Lisbon" of "Lisbon, Portugal")."""
    want = set(re.findall(r"\w+", _fold(city.split(",")[0])))
    have = set(re.findall(r"\w+", sub))
    return want <= have or bool((_city_words(city.split(",")[0]) - want) & have)


def trip_match(j, name, city, in_city=None):
    """getHotelKeywords answer -> {"hit": (id, name, point) or None, "why": text when no hit}.
    A Trip.com hotel passes only when it has every distinctive word of the query and its other words
    are generic (hotel, casino, spa, centro...). When several pass, only one whose words are exactly the
    query's words may win; otherwise it refuses (two 'Circus Circus ...' hotels: the name is ambiguous).
    A hotel in another city never passes. in_city(point) decides (see _in_city); when it does not know, the
    city in Trip.com's address line decides."""
    ks = ((j.get("data") or {}).get("mainKeywordList") or {}).get("keywords") or []
    q, qd = _words(name, city), _distinct(name, city)
    passing, offered, longer, elsewhere = [], [], [], []
    for i, k in enumerate(ks[:10]):
        c = (k.get("keyword") or {}).get("keywordContentInfo") or {}
        if c.get("tripType") != "H" or c.get("keywordId") is None:
            continue
        kw = c.get("keyword") or ""
        offered.append(kw)
        t, td = _words(kw, city), _distinct(kw, city)
        if not qd or not td:
            ok = _fold(kw).strip() == _fold(name).strip()
        else:
            ok = qd <= td and not (td - qd)              # all query words, extras only generic words
            if qd < td:
                longer.append(kw)
        if not ok:
            continue
        sub = _fold(" ".join(str(d.get("value") or "") for d in c.get("displayTexts") or []))
        pt = _trip_point(c)
        here = in_city(pt) if in_city else None
        if here is None and city and sub.strip():
            here = _names_city(sub, city)
        if here is False:
            elsewhere.append(f"'{kw}' ({', '.join(str(d.get('value')) for d in c['displayTexts'] if d.get('value'))})"
                             if sub.strip() else f"'{kw}'")
            continue
        passing.append({"exact": t == q, "in_city": bool(here), "i": i, "id": int(c["keywordId"]), "name": kw, "pt": pt})
    if not passing and elsewhere:
        return {"hit": None, "ambiguous": False,
                "why": f"Trip.com has this name only outside {city}: " + ", ".join(elsewhere[:3])}
    if not passing:
        if longer:
            amb = len(longer) > 1
            return {"hit": None, "ambiguous": amb,
                    "why": ("ambiguous name: " if amb else "") + "no Trip.com hotel with exactly this name; it has "
                           + ", ".join(f"'{n}'" for n in longer[:4]) + ": use the hotel's full name"}
        seen = ", ".join(f"'{o}'" for o in offered[:4])
        return {"hit": None, "ambiguous": False,
                "why": f"no Trip.com hotel with this name (Trip.com offered: {seen or 'no hotels'})"}
    if len(passing) > 1:
        exact = [p for p in passing if p["exact"]]
        if not exact:
            return {"hit": None, "ambiguous": True, "why": "ambiguous name, Trip.com has " + ", ".join(
                f"'{p['name']}'" for p in passing[:4]) + ": use the hotel's full name"}
        passing = exact
    best = sorted(passing, key=lambda p: (not p["exact"], not p["in_city"], p["i"]))[0]
    return {"hit": (best["id"], best["name"], best["pt"]), "ambiguous": False, "why": None}


def parse_trip_keywords(j, name, city):
    """getHotelKeywords answer -> (id, name, (lat, lng) or None) of the one matching hotel, or Nones."""
    return trip_match(j, name, city)["hit"] or (None, None, None)


def _answered(j):
    """The reply, when it holds data. A refusal has none: it must not read as "no hotel with this name" or
    "no reviews", and check() must not keep it for 24 h."""
    if not isinstance(j, dict) or not isinstance(j.get("data"), dict):
        raise RuntimeError("Trip.com did not answer the question (a block or a site change)")
    return j


def _trip_keywords(name, city):
    return _answered(_trip_post("34951/getHotelKeywords", {"queryInfo": {"keyword": f"{name} {city}".strip(),
                                                                         "actionType": "destination"}, "head": _HEAD}))


def tripcom_find(name, city):
    """Hotel name + city -> (Trip.com hotel id, Trip.com name, (lat, lng) or None)."""
    return trip_match(_trip_keywords(name, city), name, city, _in_city(city))["hit"] or (None, None, None)


def _comments(trip_id, stat, size=TRIP_PAGE):
    """Newest Trip.com reviews. stat: '1' all, '2' positive, '3' negative, '6' with photos."""
    body = {"hotelId": int(trip_id),
            "commentFilterOptions": {"pageIndex": 1, "pageSize": min(size, TRIP_PAGE), "repeatComment": 1,
                                     "commonStatisticList": [stat], "orderBy": 1},  # 1 = most recent
            "sceneTypes": ["CommentList"],
            "sceneParams": {"checkIn": "", "checkOut": "", "adult": 1, "child": 0, "childrenAgeList": [],
                            "roomQuantity": 1, "location": {"geo": {"cityID": 0}}, "extra": {},
                            "filterInfoList": []},
            "head": _HEAD}
    return _answered(_trip_post("34308/getHotelCommentInfo", body))["data"]


def _comment_list(data):
    return [c for g in data.get("groupList") or [] for c in g.get("commentList") or []]


def _rating(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def trip_review(c):
    """Trip.com comment -> review dict. The whole text counts as 'cons' only when rated <= TRIP_LOW."""
    text = re.sub(r"\s+", " ", c.get("translatedContent") or c.get("content") or "").strip()
    rt = _rating(c.get("rating"))
    return {"id": c.get("id"), "rating": rt, "date": (c.get("createDate") or "")[:10], "pros": "",
            "cons": text if rt is not None and rt <= TRIP_LOW else "", "title": "",
            "guest": c.get("travelTypeText"), "site": "trip.com"}


def tripcom_dealbreakers(newest, negative):
    """Two getHotelCommentInfo answers (newest all, newest negative) -> dealbreakers() result."""
    revs = [trip_review(c) for c in _comment_list(newest)]
    ids = {r["id"] for r in revs}
    first = min((r["date"] for r in revs if r["date"]), default="9999")
    older = [r for r in map(trip_review, _comment_list(negative))
             if r["id"] not in ids and r["cons"] and r["date"] and r["date"] < first]
    return dealbreakers(revs, older)


def _photo_url(path, w=600, h=400):
    """'/0230i324x90acy965A959.jpg' -> a resized CDN URL."""
    m = re.match(r"^/?([0-9A-Za-z]+)\.(jpg|jpeg|png|webp)$", path or "")
    return f"{TRIP_IMG}/{m.group(1)}_R_{w}_{h}_R5_D.jpg" if m else None


def parse_guest_photos(data, n=3):
    """getHotelCommentInfo 'data' -> newest reviews with photos: [{url, rating, date, text, more}]."""
    cl = [c for c in _comment_list(data) if c.get("imageList")]
    cl.sort(key=lambda c: c.get("createDate") or "", reverse=True)
    out = []
    for c in cl:
        urls = [u for u in map(_photo_url, c["imageList"]) if u]
        if not urls:
            continue
        out.append({"url": urls[0], "more_urls": urls[1:4], "rating": _rating(c.get("rating")),
                    "date": (c.get("createDate") or "")[:10],
                    "text": re.sub(r"\s+", " ", c.get("translatedContent") or c.get("content") or "")[:200],
                    "more": len(c["imageList"]) - 1})
        if len(out) >= n:
            break
    return out


def guest_photos(trip_id, n=3):
    """Newest guest photos for a Trip.com hotel id (one photo per review)."""
    return parse_guest_photos(_comments(trip_id, "6", 20), n)


# ---------------------------------------------------------------- one hotel, both checks

def _sites(reviews):
    cnt = {}
    for r in reviews:
        cnt[r.get("site") or "?"] = cnt.get(r.get("site") or "?", 0) + 1
    return ", ".join(f"{k} {v}" for k, v in sorted(cnt.items(), key=lambda kv: -kv[1])[:4])


def _cache_dir():
    return os.environ.get("FTP_REVIEWS_CACHE") or user_path("cache", "reviews")


def _cache_path(name, city, n_reviews, photos, reviews):
    """One file per (hotel, city, flags). The file name is a short slug plus a hash: no path parts,
    no characters Windows refuses, whatever the hotel name holds."""
    key = json.dumps([CACHE_VER, _fold(name).strip(), _fold(city).strip(), int(n_reviews), bool(photos),
                      bool(reviews)], ensure_ascii=True)
    slug = re.sub(r"[^a-z0-9]+", "-", _fold(f"{name} {city}"))[:60].strip("-") or "hotel"
    return os.path.join(_cache_dir(), f"{slug}_{hashlib.sha1(key.encode()).hexdigest()[:12]}.json")


def _cache_get(path, now=None):
    try:
        with open(path, encoding="utf-8") as f:
            c = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(c, dict) or c.get("ver") != CACHE_VER or not isinstance(c.get("result"), dict):
        return None
    if (now or time.time()) - float(c.get("ts") or 0) > CACHE_TTL:
        return None
    return c["result"]


def _cache_put(path, result, now=None):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"ver": CACHE_VER, "ts": now or time.time(), "result": result}, f, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError:
        pass                                          # a cache that cannot be written is not an error


def check(name, city, *, n_reviews=150, photos=False, reviews=True, cache=True, now=None):
    """Deal-breakers (Wego, else Trip.com) and, with photos=True, Trip.com guest photos for one hotel.
    Up to 7 Wego calls and 1-4 Trip.com calls; a result without network errors is cached on disk for
    24 h (cache=False skips the cache). Errors are returned as text, never raised."""
    path = _cache_path(name, city, n_reviews, photos, reviews) if cache else None
    if path:
        hit = _cache_get(path, now)
        if hit is not None:
            return dict(hit, cached=True)
    out, transient = _check(name, city, n_reviews=n_reviews, photos=photos, reviews=reviews)
    if path and not transient:
        _cache_put(path, out, now)
    return out


def _check(name, city, *, n_reviews=150, photos=False, reviews=True, trip_kw=None, wcall=None, tcomments=None):
    """check() without the cache -> (result, True when a network error happened). trip_kw, wcall and
    tcomments replace the network calls in tests."""
    in_city = None if trip_kw else _in_city(city)
    trip_kw = trip_kw or _trip_keywords
    tcomments = tcomments or _comments
    out = {"name": name, "city": city}
    transient = False
    tid = tname = where = None
    try:
        m = trip_match(trip_kw(name, city), name, city, in_city)
        if m["hit"]:
            tid, tname, where = m["hit"]
            out.update(tripcom_id=tid, tripcom_name=tname, tripcom_match=NAME_ONLY)
        else:
            out["tripcom_error"] = m["why"]
            if m["ambiguous"]:
                # several Trip.com hotels fit and none exactly: refuse rather than guess
                if reviews:
                    out["reviews_error"] = m["why"]
                if photos:
                    out["photos_error"] = m["why"]
                return out, transient
    except Exception as e:
        out["tripcom_error"] = f"{type(e).__name__}: {e}"[:200]
        transient = True
    newest = None
    if reviews:
        try:
            wid, wname, note = wego_find(name, city, canon=tname, where=where, call=wcall, in_city=in_city)
            if wid:
                revs = wego_reviews(wid, n_reviews, call=wcall)
                out.update(wego_id=wid, wego_name=wname, match=note)
                if note.startswith("name match,") and tid:
                    out["tripcom_match"] = "name match, same place as Wego's hotel"
                if revs:
                    out.update(source="wego", source_label=f"Wego ({_sites(revs)})", **dealbreakers(revs))
                else:
                    out["wego_error"] = "Wego has no reviews for this hotel"
            else:
                out["wego_error"] = note
        except Exception as e:
            out["wego_error"] = f"{type(e).__name__}: {e}"[:200]
            transient = True
        if "read" not in out:
            if tid:
                try:
                    newest = tcomments(tid, "1")
                    negative = tcomments(tid, "3")
                    t = tripcom_dealbreakers(newest, negative)
                    if t["read"]:
                        out.update(source="tripcom", source_label=f"Trip.com (only reviews rated {TRIP_LOW}/10 or "
                                                                  f"lower are counted)", **t)
                except Exception as e:
                    out["reviews_error"] = f"Trip.com reviews: {type(e).__name__}: {e}"[:200]
                    transient = True
            if "read" not in out and "reviews_error" not in out:
                out["reviews_error"] = (f"{out.get('wego_error') or 'not on Wego'}; "
                                        f"{out.get('tripcom_error') or 'no Trip.com reviews'}")
    if photos:
        if not tid:
            out["photos_error"] = out.get("tripcom_error") or "not found on Trip.com under this name"
        else:
            try:
                g = parse_guest_photos(newest) if newest else []
                out["guest_photos"] = g if len(g) >= 3 else parse_guest_photos(tcomments(tid, "6", 20))
            except Exception as e:
                out["photos_error"] = f"{type(e).__name__}: {e}"[:200]
                transient = True
    return out, transient


def _rt(v):
    return f"{v:g}" if isinstance(v, (int, float)) else v


def lines(d, indent="      "):
    """Text lines for one hotel's result (used by hotel_compare.py too)."""
    L = []
    names = []
    if d.get("tripcom_name"):
        names.append(f"Trip.com '{d['tripcom_name']}' ({d['tripcom_id']}, {d.get('tripcom_match') or NAME_ONLY})")
    if d.get("wego_name"):
        names.append(f"Wego '{d['wego_name']}' ({d['wego_id']}, {d.get('match')})")
    if names:
        L.append(f"{indent}matched: " + "; ".join(names) + (" [cached]" if d.get("cached") else ""))
    if d.get("tripcom_error") and d.get("source") == "wego":
        L.append(f"{indent}Trip.com: {d['tripcom_error']}")
    if d.get("wego_error") and d.get("source") == "tripcom":
        L.append(f"{indent}Wego: {d['wego_error']}")
    if d.get("reviews_error"):
        L.append(f"{indent}reviews: {d['reviews_error']}")
    elif "read" in d:
        span = f", {d['first']} to {d['last']}" if d.get("first") else ""
        L.append(f"{indent}reviews read: {d['read']} newest{span}, from {d['source_label']}")
        if not d["read"]:
            L.append(f"{indent}deal-breakers: no reviews: cannot judge")
        elif not d["problems"]:
            L.append(f"{indent}deal-breakers: none found" + (f" in only {d['read']} reviews (too few to clear "
                                                              f"the hotel)" if d["read"] < FEW_REVIEWS else ""))
        else:
            L.append(f"{indent}deal-breakers" + (f" (only {d['read']} reviews read)" if d["read"] < FEW_REVIEWS
                                                 else "") + ":")
            for p in d["problems"][:5]:
                mark = "⚠ REPEATED " if p["repeated"] else "  "
                old = f", +{p['older']} older back to {p['oldest']}" if p.get("older") else ""
                L.append(f"{indent}  {mark}{p['problem']}: {p['count']} ({p['pct']}%){old}, newest {p['newest']}"
                         f" ({_rt(p['rating'])}/10): \"{p['quote']}\"")
    if d.get("photos_error"):
        L.append(f"{indent}guest photos: {d['photos_error']}")
    elif "guest_photos" in d and not d["guest_photos"]:
        L.append(f"{indent}guest photos: none on Trip.com")
    elif d.get("guest_photos"):
        L.append(f"{indent}guest photos of Trip.com '{d.get('tripcom_name')}' "
                 f"({d.get('tripcom_match') or NAME_ONLY}); real guest photos, not always the room:")
    for g in d.get("guest_photos") or []:
        L.append(f"{indent}guest photo {g['date']} ({_rt(g['rating'])}/10)"
                 f"{' +' + str(g['more']) + ' more' if g['more'] else ''}: {g['url']}  \"{g['text'][:110]}\"")
    return L


def main(argv=None):
    ap = argparse.ArgumentParser(description="Deal-breakers from guest reviews (Wego, else Trip.com) and guest "
                                             "photos (Trip.com; real guest photos, not always the room).")
    ap.add_argument("hotel"); ap.add_argument("city")
    ap.add_argument("--reviews", type=int, default=150, help="newest Wego reviews to read (default 150)")
    ap.add_argument("--guest-photos", action="store_true",
                    help="add guest photos from Trip.com reviews (real guest photos, not always the room)")
    ap.add_argument("--no-cache", action="store_true", help="ignore the 24 h result cache")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    d = check(a.hotel, a.city, n_reviews=a.reviews, photos=a.guest_photos, cache=not a.no_cache)
    if a.json:
        print(json.dumps(d, ensure_ascii=False, indent=1))
        return 0 if "read" in d else 2
    print(f"{d.get('tripcom_name') or d.get('wego_name') or a.hotel}, {a.city}")
    print("\n".join(lines(d, indent="  ")))
    if d.get("source") == "tripcom":
        print(f"Trip.com reviews have no liked/disliked parts: only reviews rated {TRIP_LOW}/10 or lower are counted.")
    print("Counts are keyword matches in what guests disliked. Read the quotes before you drop a hotel.")
    return 0 if "read" in d else 2


def _selftest():
    revs = [
        {"rating": 4, "date": "2026-11-30", "pros": "", "title": "",
         "cons": "Can hear slamming doors all night. Room smelled of smoke.", "guest": "couple", "site": "x"},
        {"rating": 6, "date": "2026-10-02", "pros": "Quiet room, no noise", "title": "",
         "cons": "Walls are thin, very loud neighbours", "guest": "solo", "site": "x"},
        {"rating": 5, "date": "2026-09-01", "pros": "", "title": "", "cons": "Too noisy at night", "guest": "", "site": "x"},
        {"rating": 9, "date": "2026-08-01", "pros": "Great", "title": "", "cons": "Nothing", "guest": "", "site": "x"},
    ] + [{"rating": 9, "date": "2026-07-01", "pros": "Good", "title": "", "cons": "", "guest": "", "site": "x"}] * 16
    d = dealbreakers(revs)
    p = {x["problem"]: x for x in d["problems"]}
    assert d["read"] == 20 and set(p) == {"noise", "smoke", "dirt or smell"}, p  # "no noise" in pros is not counted
    assert p["noise"]["count"] == 3 and p["noise"]["repeated"], p["noise"]  # 3 of 20 = 15%
    assert p["noise"]["newest"] == "2026-11-30" and "slamming" in p["noise"]["quote"]
    assert p["smoke"]["count"] == 1 and not p["smoke"]["repeated"]
    assert d["problems"][0]["problem"] == "noise"                          # repeated problems first
    assert same_hotel("Palace Station", "Palace Station Hotel & Casino", "Las Vegas")
    assert not same_hotel("Palace Station", "Palette Las Vegas", "Las Vegas")

    # strict Wego matching: the motor lodge is a different hotel, even though it is listed first
    canon = "Circus Circus Hotel, Casino & Theme Park"
    wego = [{"id": 991957, "name": "Circus Circus Manor Motor Lodge", "type": "hotel"},
            {"id": 143485, "name": "Circus Circus Hotel, Casino & Theme Park", "type": "hotel"},
            {"id": 3127394, "name": "Hotel Glass Las Vegas", "type": "hotel"}]
    assert [c[1] for c in pick_wego(wego, "Circus Circus", "Las Vegas", canon)] == [143485]
    # no canon: "theme park" is an amenity phrase and "casino" generic; the motor lodge still fails
    assert [c[1] for c in pick_wego(wego, "Circus Circus", "Las Vegas")] == [143485]
    assert name_score("Palace Station", "Palace Station Hotel and Casino", "Las Vegas") > 0
    assert name_score("Smy Lisboa", "Hotel Lisboa", "Lisbon") == 0
    assert name_score("Smy Lisboa", "Likelisboa", "Lisbon", "SMY Lisboa") == 0
    assert name_score("Smy Lisboa", "SMY Lisboa", "Lisbon") == 1.0
    # F2: a shorter sibling name (a query word missing) is rejected, even with a canon that whitelists
    assert name_score("ibis Lisboa Centro Liberdade", "ibis Lisboa", "Lisbon") == 0
    assert name_score("Grand Plaza Tower", "Grand Plaza", "X", canon="Grand Plaza Tower") == 0
    assert name_score("Hôtel Élysées Opéra", "Hotel Elysees Opera", "Paris") == 1.0    # accents folded
    assert pick_wego([{"id": None, "name": "Smy Lisboa", "type": "poi"}], "Smy Lisboa", "Lisbon") == []
    assert 0.03 < km((36.136657, -115.162854), (36.136443, -115.162455)) < 0.05
    assert km((36.14, -115.16), (36.0723, -115.2250)) > 5 and _slack((36.14, -115.16)) == 0.8
    assert _slack((36.136443, -115.162455)) == 0.0
    assert _slack((36.14, -115.162455)) == 0.0                          # F2: one round number is chance

    # Trip.com keyword answer: pick the hotel (tripType H), with its map point
    kw = {"data": {"mainKeywordList": {"keywords": [
        {"keyword": {"keywordContentInfo": {"keywordId": 1, "keyword": "Las Vegas Circus Center", "tripType": "LM"}}},
        {"keyword": {"keywordContentInfo": {"keywordId": 715921, "keyword": canon, "tripType": "H",
                                            "displayTexts": [{"key": "SUB_TITLE", "value": "Las Vegas, Nevada"}],
                                            "coordinateItemList": [
                                                {"coordinateType": "BAIDU", "latitude": "-1", "longitude": "-1"},
                                                {"coordinateType": "NORMAL", "latitude": "36.136657",
                                                 "longitude": "-115.162854"}]}}}]}}}
    assert parse_trip_keywords(kw, "Circus Circus", "Las Vegas") == (715921, canon, (36.136657, -115.162854))
    assert parse_trip_keywords({}, "x", "y") == (None, None, None)

    # F2: strict Trip.com matching
    def H(kid, name, sub="Lisbon, Lisbon District, Portugal", pt=None):
        c = {"keywordId": kid, "keyword": name, "tripType": "H", "displayTexts": [{"value": sub}]}
        if pt:
            c["coordinateItemList"] = [{"coordinateType": "NORMAL", "latitude": str(pt[0]), "longitude": str(pt[1])}]
        return {"keyword": {"keywordContentInfo": c}}

    def KW(*hs):
        return {"data": {"mainKeywordList": {"keywords": list(hs)}}}
    ibis = KW(H(3327939, "Ibis Lisboa Alfragide", "Amadora"), H(3064300, "Ibis Lisboa Centro Liberdade"),
              H(2116339, "Ibis Lisboa Jose Malhoa"), H(3121755, "Hotel Ibis Lisboa Sintra", "Sintra"))
    m = trip_match(ibis, "ibis Lisboa", "Lisbon")
    assert m["hit"] is None and m["ambiguous"] and "Ibis Lisboa Alfragide" in m["why"], m     # refuses
    assert parse_trip_keywords(ibis, "ibis Lisboa Liberdade", "Lisbon")[0] == 3064300  # "centro" is generic
    # the right hotel missing from Trip.com's list: a sibling is NOT taken (old rule took Saldanha)
    assert parse_trip_keywords(KW(H(9, "ibis Lisboa Saldanha")), "ibis Lisboa Liberdade", "Lisbon") == \
        (None, None, None)
    # one-word query, hotel and motor lodge both listed: only the one with no extra distinctive words
    cc = KW(H(991957, "Circus Circus Manor Motor Lodge", "Las Vegas, Nevada"),
            H(715921, canon, "Las Vegas, Nevada", pt=(36.136657, -115.162854)))
    assert parse_trip_keywords(cc, "Circus Circus", "Las Vegas")[0] == 715921
    # two hotels pass, none exact -> refuse; one exact -> that one
    two = KW(H(1, "Palace Station Hotel & Casino", "Las Vegas"), H(2, "Palace Station Spa", "Las Vegas"))
    assert trip_match(two, "Palace Station", "Las Vegas")["ambiguous"]
    two_x = KW(H(1, "Palace Station Spa", "Las Vegas"), H(2, "Palace Station", "Las Vegas"))
    assert parse_trip_keywords(two_x, "Palace Station", "Las Vegas")[0] == 2
    assert parse_trip_keywords(KW(H(78295892, "Smy Lisboa")), "Smy Lisboa", "Lisbon")[0] == 78295892

    # F2: wego_find labels, ambiguity, and the error names the candidate whose distance it reports
    def fake_wego(results, locs):
        def call(tool, a):
            if tool == "places_find_location":
                return {"results": results}
            if tool == "hotels_get_details":
                return {"location": locs.get(a["hotelId"]) or {}}
            return {"results": []}
        return call
    lodge_first = [{"id": 991957, "name": "Circus Circus Manor Motor Lodge", "type": "hotel"},
                   {"id": 143485, "name": canon, "type": "hotel"}]
    pt = (36.136657, -115.162854)
    r = wego_find("Circus Circus", "Las Vegas", canon, pt,
                  call=fake_wego(lodge_first, {143485: {"lat": 36.136443, "lng": -115.162455}}))
    assert r[0] == 143485 and r[2].startswith("name match,"), r
    r = wego_find("Circus Circus", "Las Vegas", canon, None, call=fake_wego(lodge_first, {}))
    assert r[0] == 143485 and r[2].startswith(NAME_ONLY), r                  # no Trip.com point
    r = wego_find("Circus Circus", "Las Vegas", canon, pt, call=fake_wego(lodge_first, {}))
    assert r[0] == 143485 and r[2].startswith(NAME_ONLY), r                  # Wego has no point
    far2 = [{"id": 1, "name": "Palace Station Hotel", "type": "hotel"},
            {"id": 2, "name": "Palace Station Hotel & Casino", "type": "hotel"}]
    r = wego_find("Palace Station", "Las Vegas", "Palace Station Hotel & Casino", pt,
                  call=fake_wego(far2, {1: {"lat": 36.2, "lng": -115.162854}, 2: {"lat": 36.3, "lng": -115.162854}}))
    assert r[0] is None and "'Palace Station Hotel & Casino' is 18.2 km" in r[2], r   # names the right one
    assert "'Palace Station Hotel' is 7.0 km" in r[2], r
    amb = [{"id": 5, "name": "Ibis Lisboa Alfragide", "type": "hotel"},
           {"id": 6, "name": "Ibis Lisboa Centro Liberdade", "type": "hotel"}]
    r = wego_find("ibis Liberdade Alfragide", "Lisbon", None, None, call=fake_wego(amb, {}))
    assert r[0] is None, r
    r = wego_find("ibis", "Lisbon", None, None, call=fake_wego(
        amb + [{"id": 7, "name": "Ibis Spa", "type": "hotel"}, {"id": 8, "name": "Ibis Casino", "type": "hotel"}], {}))
    assert r[0] is None and r[2].startswith("ambiguous name, Wego has 'Ibis Spa'"), r

    # F2 + F6 through _check() with fake network: labels, zero Wego reviews fall through to Trip.com
    tnewest = {"groupList": [{"commentList": [
        {"id": i, "rating": 9, "createDate": "2026-11-01 10:00:00", "content": "fine", "imageList": ["/p%d.jpg" % i]}
        for i in range(5)]}]}
    tcalls = []

    def tcom(tid, stat, size=TRIP_PAGE):
        tcalls.append(stat)
        return tnewest if stat in ("1", "6") else {}
    kwf = lambda n, c: cc                                                   # noqa: E731
    zero = fake_wego(lodge_first, {143485: {"lat": 36.136443, "lng": -115.162455}})
    out, tr = _check("Circus Circus", "Las Vegas", photos=True, trip_kw=kwf, wcall=zero, tcomments=tcom)
    assert not tr and out["source"] == "tripcom" and out["read"] == 5 and out["wego_id"] == 143485, out
    assert out["wego_error"] == "Wego has no reviews for this hotel" and tcalls == ["1", "3"], (out, tcalls)
    assert out["tripcom_match"].startswith("name match, same place"), out
    L = lines(out)
    assert any("Wego: Wego has no reviews" in l for l in L), L
    assert any("none found in only 5 reviews" in l for l in L), L                 # F6: < 20 reviews
    assert any("real guest photos, not always the room" in l and canon in l for l in L), L
    # no Trip.com point -> both labelled name only, also the guest photos
    out, _ = _check("Smy Lisboa", "Lisbon", photos=True, trip_kw=lambda n, c: KW(H(78295892, "Smy Lisboa")),
                    wcall=fake_wego([], {}), tcomments=tcom)
    L = lines(out)
    assert out["tripcom_match"] == NAME_ONLY and out["source"] == "tripcom", out
    assert any("(78295892, name only, position not checked)" in l for l in L), L
    assert any(l.strip().startswith("guest photos of Trip.com 'Smy Lisboa' (name only, position not checked)")
               for l in L), L
    # ambiguous Trip.com name: refuses, no Wego or review calls at all
    tcalls.clear()
    out, _ = _check("ibis Lisboa", "Lisbon", photos=True, trip_kw=lambda n, c: ibis,
                    wcall=lambda *a: 1 / 0, tcomments=tcom)
    assert "ambiguous" in out["reviews_error"] and "ambiguous" in out["photos_error"] and not tcalls, out
    # F6: zero reviews read -> cannot judge
    L = lines({"source": "wego", "source_label": "Wego ()", "read": 0, "first": None, "last": None, "problems": []})
    assert any("no reviews: cannot judge" in l for l in L) and not any("none found" in l for l in L), L
    L = lines({"source": "wego", "source_label": "W", "read": 150, "first": "a", "last": "b", "problems": []})
    assert any(l.strip() == "deal-breakers: none found" for l in L), L

    # F14: disk cache, 24 h, keyed by name+city+flags, safe file names
    import tempfile
    old_env = os.environ.get("FTP_REVIEWS_CACHE")
    os.environ["FTP_REVIEWS_CACHE"] = tempfile.mkdtemp()
    G = globals()
    real_check, ran = G["_check"], []
    try:
        p1 = _cache_path('../..\\evil:"name"*?<>|', "Las Vegas", 150, False, True)
        base = os.path.basename(p1)
        assert os.path.dirname(p1) == os.environ["FTP_REVIEWS_CACHE"] and re.fullmatch(r"[a-z0-9-]+_[0-9a-f]{12}\.json",
                                                                                       base), p1
        assert _cache_path("X", "Y", 150, True, True) != _cache_path("X", "Y", 150, False, True)
        assert _cache_path("X", "Y", 150, False, True) != _cache_path("X", "Z", 150, False, True)

        def fake_check(name, city, **kw):
            ran.append(name)
            return {"name": name, "read": 30, "problems": []}, name == "flaky"
        G["_check"] = fake_check
        t0 = 1_800_000_000
        a = check("Palace Station", "Las Vegas", now=t0)
        b = check("Palace Station", "Las Vegas", now=t0 + 3600)
        assert ran == ["Palace Station"] and b["cached"] and not a.get("cached"), (ran, b)
        check("Palace Station", "Las Vegas", now=t0 + CACHE_TTL + 1)                # expired -> runs again
        check("Palace Station", "Las Vegas", photos=True, now=t0)                    # other flags -> runs
        check("Palace Station", "Las Vegas", cache=False, now=t0)                    # no cache -> runs
        check("flaky", "Las Vegas", now=t0); check("flaky", "Las Vegas", now=t0)     # network error: not cached
        assert ran == ["Palace Station"] * 4 + ["flaky", "flaky"], ran
    finally:
        G["_check"] = real_check
        if old_env is None:
            os.environ.pop("FTP_REVIEWS_CACHE", None)
        else:
            os.environ["FTP_REVIEWS_CACHE"] = old_env

    # Trip.com fallback: only reviews rated <= 6 count; older negatives add an "older" count only
    newest = {"groupList": [{"commentList": [
        {"id": 1, "rating": "4", "createDate": "2026-12-01 10:00:00", "content": "Room was dirty. Loud music."},
        {"id": 2, "rating": 9, "createDate": "2026-11-01 10:00:00", "content": "Not noisy at all, no smell"},
        {"id": 3, "rating": 5.5, "createDate": "2026-10-01 10:00:00", "content": "x",
         "translatedContent": "Very noisy at night"},
        {"id": 4, "rating": 2, "createDate": "2026-09-01 10:00:00", "content": "Thin walls, could hear everything"},
    ] + [{"id": 10 + i, "rating": 8, "createDate": "2026-08-01 10:00:00", "content": "ok"} for i in range(16)]}]}
    negative = {"groupList": [{"commentList": [
        {"id": 1, "rating": 4, "createDate": "2026-12-01 10:00:00", "content": "Room was dirty. Loud music."},
        {"id": 90, "rating": 3, "createDate": "2025-01-05 10:00:00", "content": "Noise from the bar"}]}]}
    t = tripcom_dealbreakers(newest, negative)
    p = {x["problem"]: x for x in t["problems"]}
    assert t["read"] == 20 and p["noise"]["count"] == 3 and p["noise"]["repeated"], p
    assert p["noise"]["older"] == 1 and p["noise"]["oldest"] == "2025-01-05"
    assert p["dirt or smell"]["count"] == 1                                 # the 9/10 "no smell" is not counted
    assert "noisy" in trip_review(newest["groupList"][0]["commentList"][2])["cons"]  # translated text used
    tl = lines({"tripcom_name": "X", "tripcom_id": 5, "source": "tripcom", "wego_error": "no Wego hotel",
                "source_label": "Trip.com (only reviews rated 6/10 or lower are counted)", **t})
    assert any("reviews read: 20 newest" in l and "Trip.com (only reviews rated 6/10" in l for l in tl), tl
    assert any("+1 older back to 2025-01-05" in l for l in tl), tl
    assert _sites([{"site": "booking"}, {"site": "booking"}, {"site": "agoda"}]) == "booking 2, agoda 1"
    long = "Can hear slamming doors all night " + "and more words " * 12 + "despite a non-smoking room"
    q = _quote(long, re.compile(DEALBREAKERS["smoke"], re.I))
    assert "smoking" in q and q.startswith("…") and len(q) <= 160, q

    # Wego paging: page 1 says hasMore=false but page 2 has more; page 3 repeats page 1 -> stop
    mk = lambda i, day: {"postedAt": f"2026-{day}T00:00:00Z", "title": f"t{i}", "rating": 8, "cons": f"c{i}"}
    pages = {1: [mk(i, "12-01") for i in range(3)], 2: [mk(i, "09-01") for i in range(3, 6)],
             3: [mk(i, "12-01") for i in range(3)]}
    calls = []
    fake = lambda tool, a: calls.append(a["page"]) or {"results": pages.get(a["page"], []),
                                                       "metadata": {"hasMore": a["page"] == 2}}
    wr = wego_reviews(1, 150, call=fake)
    assert len(wr) == 6 and calls == [1, 2, 3] and wr[0]["date"] == "2026-12-01", (calls, wr)

    assert _photo_url("/0230i324x90acy965A959.jpg") == f"{TRIP_IMG}/0230i324x90acy965A959_R_600_400_R5_D.jpg"
    assert _photo_url("../etc/passwd") is None
    data = {"groupList": [{"commentList": [
        {"imageList": ["/a1.jpg"], "rating": 4, "createDate": "2025-04-02 02:27:14", "content": "old"},
        {"imageList": [], "rating": 9, "createDate": "2026-12-01 00:00:00", "content": "no photo"},
        {"imageList": ["/b2.jpg", "/b3.jpg"], "rating": 8, "createDate": "2026-10-10 10:00:00",
         "content": "x", "translatedContent": "new  one"}]}]}
    g = parse_guest_photos(data)
    assert [x["date"] for x in g] == ["2026-10-10", "2025-04-02"] and g[0]["more"] == 1 and g[0]["text"] == "new one", g
    assert g[0]["more_urls"] == [f"{TRIP_IMG}/b3_R_600_400_R5_D.jpg"] and g[1]["more_urls"] == [], g
    wl = lines({**d, "source": "wego", "source_label": "Wego (booking 20)", "wego_name": "W", "wego_id": 1,
                "match": "name match", "guest_photos": g})
    assert any("REPEATED noise" in l for l in wl) and any("from Wego (booking 20)" in l for l in wl), wl
    assert any("guest photo 2026-10-10 (8/10) +1 more" in l for l in wl), wl
    print("ALL TESTS PASSED")


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        _selftest()
    else:
        raise SystemExit(run_cli(main))
