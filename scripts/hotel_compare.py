"""Compare hotels side by side: price, ratings AND a photo of each, in one image you can look at.

No browser, no key. Sources (both public MCP endpoints, read 2026-12-16):
  - Trivago `trivago-accommodation-search`: dated price per stay, review score, one photo per hotel.
  - Hotelist (hotelist.com) `get_hotel`, optional (--hotelist): a larger photo, AI sub-ratings
    (cleanliness, newness...) and review pros/cons. Hotelist allows 50 get_hotel calls a day per IP.

    python hotel_compare.py Lisbon 2027-04-14 2027-04-17 [--adults 2] [--top 8] [--min-review 8]
                            [--max-stay 400] [--hotelist] [--dealbreakers] [--guest-photos]
                            [--out grid.jpg] [--json]
    python hotel_compare.py --selftest

Output: a numbered grid image (default ~/.cache/travelsleuth/compare/<city>_<dates>.jpg),
plus a numbered text list with the same numbers. An agent that can see images should LOOK at the
grid before it recommends a hotel: the photo catches what the numbers hide (a tired room, a dark
windowless box, a building site next door).

--dealbreakers: for each hotel, lists problems that guests complained about (noise, smoke, bugs,
dirt...) under the hotel in the text list. It uses hotel_reviews.py: the hotel is first looked up
on Trip.com (always, also for the name check), then Wego reviews are read, or Trip.com reviews rated
6/10 or lower when Wego has no matching hotel or no reviews.
--guest-photos: for each hotel, adds up to 3 recent photos that guests posted on Trip.com. They
appear in the text list and as a second strip of small photos marked "guest" under each hotel's
main photo. They are real guest photos, not always the room (a view, a breakfast...).
When the hotel that hotel_reviews.py matched has a different name from the Trivago row, the list
says so, and the grid's guest strip shows the matched name. Read it before trusting the row.
Both flags are slow on purpose: per hotel up to 7 Wego calls (6 s apart) and 1-4 Trip.com calls,
about 30-50 s, because Wego allows about 10 searches a minute and Trip.com's robots.txt does not
allow /restapi/soa2/. Results are cached for 24 h (~/.cache/travelsleuth/reviews/). With
either flag the tool refuses more than 6 hotels unless you add --force: use --top 4-6.

Limits: one main photo per hotel, picked by the hotel or the site. It is usually the best room, not
the cheapest one you would book. Use the grid to reject hotels, not to prove a room is good.
Prices are Trivago metasearch deals: re-check the price on the booking site before you pay.
"""
import argparse
import io
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import (InputError, cache_get, cache_set, check_dates, check_party, fold,  # noqa: E402
                     parse_amount as _num, run_cli)
import transport  # noqa: E402

UA = {"User-Agent": "travelsleuth/1.0"}
CELL_W, PHOTO_H, TEXT_H, COLS = 420, 280, 92, 4
GUEST_H = 118  # strip of up to 3 guest photos under the main photo (only with --guest-photos)
MAX_CHECKED = 6  # --dealbreakers / --guest-photos: more hotels than this need --force


def _short(s, n):
    """Cut to n characters. (textwrap.shorten cuts at spaces only: a long Chinese or Japanese name,
    which has none, became just "…".)"""
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[:n - 1].rstrip() + "…"


def _bigger(url):
    """Trivago image URLs carry the size: ask for a 2x version of the cell (same photo)."""
    return re.sub(r"h_\d+,q_\d+,w_\d+", f"h_{PHOTO_H * 2},q_80,w_{CELL_W * 2}", url or "")


def trivago_rows(city, arrival, departure, adults, currency, country, children=0, ages=()):
    from _mcp import McpClient
    from hotels import ages_for, trivago_list
    args = {"query": city, "arrival": arrival, "departure": departure, "adults": adults,
            "currency": currency, "country": country}
    if children:
        args.update(children=children, children_ages=",".join(map(str, ages_for(children, ages))))
    r = McpClient("https://mcp.trivago.com/mcp").call("trivago-accommodation-search", args)
    return parse_trivago(trivago_list(r), currency)


def parse_trivago(acc, currency):
    from hotels import trivago_best_deals
    out = []
    for h, best, stay in trivago_best_deals(acc, currency):
        out.append({
            "name": h.get("accommodation_name") or "?",
            "stars": h.get("hotel_rating"),
            "review": _num(h.get("review_rating")) or 0.0,
            "reviews": int(_num(h.get("review_count")) or 0),
            "where": h.get("distance") or "",
            "stay": stay,
            "night": _num(best.get("price_per_night"), currency),
            "currency": currency,
            "via": best.get("advertiser"),
            "url": best.get("deal_url"),
            "photo": _bigger(h.get("main_image")),
            "amenities": h.get("top_amenities") or "",
        })
    return out


_STOP = {"hotel", "hotels", "the", "and", "by", "inn", "suites", "&", "-", "of", "de", "da", "do", "la", "le", "el"}


def same_hotel(a, b, city=""):
    """True when two hotel names share most of their distinctive words ("Smy Lisboa" ~ "SMY Lisboa Hotel").
    Words of the city name do not count (every hotel in Lisbon may say "Lisboa")."""
    stop = _STOP | set(re.findall(r"\w+", fold(city)))
    ta = {w for w in re.findall(r"\w+", fold(a)) if w not in stop}
    tb = {w for w in re.findall(r"\w+", fold(b)) if w not in stop}
    if not ta or not tb:
        return fold(a).strip() == fold(b).strip()
    return len(ta & tb) / min(len(ta), len(tb)) >= 0.6


def add_hotelist(rows, city):
    """Best-effort: match each row to a Hotelist hotel by name; add sub-ratings, pros/cons, photo.
    The lookups are independent, so they run in parallel (up to 8 at once)."""
    import hotelist
    from concurrent.futures import ThreadPoolExecutor

    def one(r):
        key = ("hotelist_get_hotel", fold(city).strip(), fold(r["name"]).strip())
        h = cache_get(key, ttl=7 * 24 * 3600)  # Hotelist allows 50 lookups/day; cache a week
        if h is None:
            try:
                h = hotelist.call("get_hotel", {"hotel": r["name"], "city": city})
            except SystemExit:
                return r  # not on Hotelist, or the daily limit is used up
            except Exception:
                return r
            if isinstance(h, dict) and h.get("name"):
                cache_set(key, h)
        if not isinstance(h, dict) or not h.get("name"):
            return r
        if not same_hotel(r["name"], h["name"], city):
            return r  # Hotelist answered with a different hotel: never attach its ratings
        r["hotelist"] = {
            "ai_rating": h.get("ai_rating"),
            "breakdown": h.get("rating_breakdown"),
            "pros": (h.get("pros") or [])[:3],
            "cons": (h.get("cons") or [])[:3],
            "url": h.get("url"),
        }
        if h.get("photo"):
            r["photo2"] = h["photo"]
        return r

    if len(rows) < 2:
        return [one(r) for r in rows]
    with ThreadPoolExecutor(max_workers=min(8, len(rows))) as ex:
        return list(ex.map(one, rows))


def _fetch_image(url):
    from PIL import Image
    raw = transport.request_bytes(url, source="hotel_image",
                                  policy=transport.HttpPolicy(retries=0, timeout=30, min_gap=0,
                                                              headers={**UA, "User-Agent": "Mozilla/5.0"}))
    return Image.open(io.BytesIO(raw)).convert("RGB")


def _fit(img, w, h):
    """Crop-to-fill: keep the centre, no stretching."""
    from PIL import Image
    sw, sh = img.size
    scale = max(w / sw, h / sh)
    img = img.resize((max(1, int(sw * scale)), max(1, int(sh * scale))), Image.LANCZOS)
    x, y = (img.size[0] - w) // 2, (img.size[1] - h) // 2
    return img.crop((x, y, x + w, y + h))


def _font(size):
    from PIL import ImageFont
    for f in ("arial.ttf", "DejaVuSans.ttf", "Helvetica.ttc", "LiberationSans-Regular.ttf"):
        try:
            return ImageFont.truetype(f, size)
        except OSError:
            pass
    return ImageFont.load_default()


def _guest_pics(r):
    """The ordered guest-photo candidates for a row: one photo per review first, then the extra
    photos of the same reviews."""
    gp = (r.get("review_check") or {}).get("guest_photos") or []
    return [(g["url"], g) for g in gp] + [(u, g) for g in gp for u in g.get("more_urls") or []]


def _prefetch_images(rows, fetch, workers=8):
    """Download every image the grid will use in parallel (one thread pool, images only).
    Returns {url: image}; a URL that fails is absent (the caller shows its normal fallback)."""
    from concurrent.futures import ThreadPoolExecutor
    urls = []
    for r in rows:
        for u in (r.get("photo2"), r.get("photo")):
            if u:
                urls.append(u)
        urls += [u for u, _g in _guest_pics(r)[:3]]
    urls = list(dict.fromkeys(urls))
    out = {}
    if not urls:
        return out

    def one(u):
        try:
            return u, fetch(u)
        except Exception:
            return u, None

    with ThreadPoolExecutor(max_workers=min(workers, len(urls))) as ex:
        for u, img in ex.map(one, urls):
            if img is not None:
                out[u] = img
    return out


def _guest_strip(canvas, d, r, x, y, images, font):
    """Up to 3 guest photos side by side in the GUEST_H strip at (x, y), each marked 'guest'.
    One photo per review first; when fewer than 3 reviews have photos, more photos of the same
    reviews fill the empty places."""
    gap, n = 4, 3
    tw, th = (CELL_W - 6 - gap * (n - 1)) // n, GUEST_H - 6
    pics = _guest_pics(r)
    shown = 0
    for url, g in pics:
        if shown >= n:
            break
        img = images.get(url)
        if img is None:
            continue
        gx = x + 3 + shown * (tw + gap)
        canvas.paste(_fit(img, tw, th), (gx, y + 3))
        rt = g.get("rating")
        label = "guest" + (f" {rt:g}/10" if isinstance(rt, (int, float)) else "")
        if g.get("date") and d.textlength(f"{label} {g['date'][:7]}", font=font) + 8 <= tw - 6:
            label += f" {g['date'][:7]}"
        lw = int(d.textlength(label, font=font)) + 8
        d.rectangle([gx, y + 3 + th - 17, gx + lw, y + 3 + th], fill=(20, 20, 20))
        d.text((gx + 4, y + 3 + th - 16), label, fill=(255, 255, 255), font=font)
        shown += 1
    if not shown:
        d.rectangle([x + 3, y + 3, x + CELL_W - 3, y + GUEST_H - 3], fill=(240, 240, 240))
        d.text((x + 12, y + GUEST_H // 2 - 8), "no guest photos found", fill=(110, 110, 110), font=font)
    elif any(s.startswith("Trip.com") for s in matched_names(r)):
        # the photos belong to the hotel Trip.com matched, whose name differs from the row: say which
        tname = (r.get("review_check") or {}).get("tripcom_name") or "?"
        label = _short(f"guest photos of: {tname}", 60)
        lw = int(d.textlength(label, font=font)) + 8
        d.rectangle([x + 3, y + 3, x + 3 + lw, y + 20], fill=(150, 20, 20))
        d.text((x + 7, y + 4), label, fill=(255, 255, 255), font=font)


def grid(rows, out, fetch=_fetch_image):
    """Draw the numbered grid. Rows without a usable photo get a grey 'no photo' cell.
    When any row was checked for guest photos (--guest-photos), every cell gets a strip of up to
    3 guest photos under its main photo, so all cells stay the same size."""
    from PIL import Image, ImageDraw
    if not rows:
        raise InputError("no hotels to draw")
    n = len(rows)
    cols = min(COLS, n) or 1
    nrows = (n + cols - 1) // cols
    guest = any("guest_photos" in (r.get("review_check") or {}) for r in rows)
    gh = GUEST_H if guest else 0
    cell_h = PHOTO_H + gh + TEXT_H
    W, H = cols * CELL_W, nrows * cell_h
    canvas = Image.new("RGB", (W, H), (255, 255, 255))
    d = ImageDraw.Draw(canvas)
    big, small, badge, tiny = _font(17), _font(14), _font(22), _font(12)
    images = _prefetch_images(rows, fetch)  # parallel downloads; drawing below stays sequential
    for i, r in enumerate(rows):
        x, y = (i % cols) * CELL_W, (i // cols) * cell_h
        img = next((images[u] for u in (r.get("photo2"), r.get("photo")) if u and images.get(u)), None)
        if img is not None:
            canvas.paste(_fit(img, CELL_W - 6, PHOTO_H - 6), (x + 3, y + 3))
        else:
            d.rectangle([x + 3, y + 3, x + CELL_W - 3, y + PHOTO_H - 3], fill=(225, 225, 225))
            d.text((x + 20, y + PHOTO_H // 2 - 10), "no photo", fill=(90, 90, 90), font=big)
        d.rectangle([x + 3, y + 3, x + 43, y + 37], fill=(20, 20, 20))
        d.text((x + 12, y + 7), str(i + 1), fill=(255, 255, 255), font=badge)
        if guest:
            _guest_strip(canvas, d, r, x, y + PHOTO_H, images, tiny)
        ty = y + PHOTO_H + gh + 4
        name = _short(r["name"], 40)
        d.text((x + 8, ty), name, fill=(0, 0, 0), font=big)
        price = f"{r['currency']} {r['stay']:.0f} stay" + (f" ({r['night']:.0f}/night)" if r.get("night") else "")
        d.text((x + 8, ty + 24), price, fill=(0, 90, 0), font=small)
        rating = f"review {r['review']:.1f} ({r['reviews']:,})" + (f" · {r['stars']}*" if r.get("stars") else "")
        hl = r.get("hotelist") or {}
        if hl.get("ai_rating"):
            rating += f" · Hotelist {hl['ai_rating']}"
        d.text((x + 8, ty + 44), rating, fill=(40, 40, 40), font=small)
        d.text((x + 8, ty + 64), _short(r["where"], 52), fill=(90, 90, 90), font=small)
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    canvas.save(out, "JPEG", quality=85)  # plain JPEG: no EXIF/metadata written
    return out


def _norm_name(s):
    return " ".join(re.findall(r"\w+", (s or "").lower()))


def matched_names(r):
    """The names hotel_reviews matched for this row, when they differ from the row's own name:
    ["Trip.com 'X'", "Wego 'Y'"] (empty when every matched name is the row's name)."""
    rc = r.get("review_check") or {}
    out = []
    for site, key in (("Trip.com", "tripcom_name"), ("Wego", "wego_name")):
        n = rc.get(key)
        if n and _norm_name(n) != _norm_name(r.get("name")):
            out.append(f"{site} '{n}'")
    return out


def text_lines(rows):
    lines = []
    for i, r in enumerate(rows, 1):
        lines.append(f"{i:>2}. {r['currency']} {r['stay']:>6.0f} stay  review {r['review']:.1f} ({r['reviews']:,})  "
                     f"{r['name']}  |  {r['where']}  |  via {r['via']}")
        hl = r.get("hotelist") or {}
        if hl.get("breakdown"):
            lines.append("      Hotelist: " + ", ".join(f"{k} {v}" for k, v in hl["breakdown"].items()))
        if hl.get("pros"):
            lines.append("      + " + " | ".join(hl["pros"]))
        if hl.get("cons"):
            lines.append("      - " + " | ".join(hl["cons"]))
        if r.get("url"):
            lines.append(f"      deal: {r['url']}")
        if r.get("review_check"):
            import hotel_reviews
            other = matched_names(r)
            if other:
                lines.append(f"      ⚠ reviews/photos below are for {' / '.join(other)}, not exactly "
                             f"'{r['name']}': check it is the same hotel")
            lines.extend(hotel_reviews.lines(r["review_check"]))
    return lines


def add_reviews(rows, city, *, dealbreakers=True, photos=False, check=None):
    """Adds r['review_check'] = hotel_reviews.check(...) to each row: deal-breakers and/or guest photos.
    Slow on purpose (Wego and Trip.com limits), about 30-50 s per hotel unless cached for 24 h; errors
    are kept as text."""
    if check is None:
        import hotel_reviews
        check = hotel_reviews.check
    for i, r in enumerate(rows, 1):
        print(f"  reviews/photos {i}/{len(rows)}: {r['name']}", file=sys.stderr, flush=True)
        try:
            r["review_check"] = check(r["name"], city, photos=photos, reviews=dealbreakers)
        except Exception as e:
            r["review_check"] = {"reviews_error": f"{type(e).__name__}: {e}"[:200]}
    return rows


def _default_out(city, a, b):
    from settings import user_path
    base = os.environ.get("FTP_PHOTO_DIR") or user_path("cache", "compare")
    slug = re.sub(r"[^a-z0-9]+", "-", city.lower()).strip("-") or "city"
    return os.path.join(base, f"{slug}_{a}_{b}.jpg")


def main(argv=None):
    import settings as S
    ap = argparse.ArgumentParser(description="Hotel photo + price grid (Trivago, optional Hotelist). No browser, no key.")
    ap.add_argument("city"); ap.add_argument("arrival"); ap.add_argument("departure")
    ap.add_argument("--adults", type=int, default=None)
    ap.add_argument("--children", type=int, default=None, help="default: your settings")
    ap.add_argument("--ages", help="children's ages, comma-separated (default: your settings)")
    ap.add_argument("--currency", default=None)
    ap.add_argument("--top", type=int, default=8,
                    help=f"hotels to show (default 8; at most {MAX_CHECKED} with --dealbreakers/--guest-photos "
                         f"unless --force)")
    ap.add_argument("--min-review", type=float, default=0.0)
    ap.add_argument("--max-stay", type=float, default=None, help="drop hotels above this whole-stay price")
    ap.add_argument("--sort", choices=("price", "review"), default="price")
    ap.add_argument("--hotelist", action="store_true", help="add Hotelist sub-ratings, pros/cons and photo (50 lookups/day)")
    ap.add_argument("--dealbreakers", action="store_true",
                    help="list guest complaints per hotel (Trip.com lookup always, then Wego reviews, else Trip.com "
                         "reviews; up to 7 Wego + 4 Trip.com calls, ~30-50 s per hotel, cached 24 h)")
    ap.add_argument("--guest-photos", action="store_true",
                    help="add up to 3 Trip.com guest photos per hotel, in the list and the grid (real guest photos, "
                         "not always the room)")
    ap.add_argument("--force", action="store_true",
                    help=f"allow more than {MAX_CHECKED} hotels with --dealbreakers/--guest-photos")
    ap.add_argument("--out", default=None)
    ap.add_argument("--json", action="store_true")
    a = S.fill_party(ap.parse_args(argv))
    if not 0 <= a.min_review <= 10:
        ap.error(f"--min-review must be between 0 and 10, got {a.min_review}")
    if a.max_stay is not None and a.max_stay < 0:
        ap.error(f"--max-stay must be 0 or more, got {a.max_stay}")
    if a.top < 1:
        ap.error(f"--top must be 1 or more, got {a.top}")
    if a.dealbreakers or a.guest_photos:
        err = too_many(a.top, True, a.force)          # refuse before any network call
        if err:
            sys.exit(err)
    cur = S.cur(a.currency)
    country = (S.get("country") or "US").upper()
    check_dates(a.arrival, a.departure, hotel=True)
    check_party(a.adults, a.children)
    ages = S._coerce("children_ages", a.ages) if a.ages else S.get("children_ages")
    rows = trivago_rows(a.city, a.arrival, a.departure, a.adults, cur, country, a.children, ages)
    rows = [r for r in rows if r["review"] >= a.min_review and (a.max_stay is None or r["stay"] <= a.max_stay)]
    rows.sort(key=(lambda r: r["stay"]) if a.sort == "price" else (lambda r: (-r["review"], r["stay"])))
    rows = rows[:a.top]
    if not rows:
        sys.exit("no hotels matched (try a lower --min-review or a higher --max-stay)")
    if a.hotelist:
        rows = add_hotelist(rows, a.city)
    if a.dealbreakers or a.guest_photos:
        rows = add_reviews(rows, a.city, dealbreakers=a.dealbreakers, photos=a.guest_photos)
    out = grid(rows, a.out or _default_out(a.city, a.arrival, a.departure))
    if a.json:
        print(json.dumps({"grid": out, "hotels": rows}, ensure_ascii=False, indent=1))
        return
    print(f"Hotels in {a.city}, {a.arrival} -> {a.departure}, {a.adults} adult(s)"
          + (f" + {a.children} child(ren)" if a.children else "") + f", {cur} "
          f"(Trivago deals, sorted by {a.sort}; re-check the price before you pay)")
    print("\n".join(text_lines(rows)))
    print(f"\nPHOTO GRID: {out}")
    print("Look at the grid before you recommend: one photo per hotel, usually its best room.")
    from hotels import FEE_NOTE
    print(FEE_NOTE)
    if a.guest_photos:
        print("The small photos marked 'guest' were posted by guests on Trip.com: real guest photos, not always "
              "the room.")
    if a.dealbreakers or a.guest_photos:
        print("Check the matched hotel names under each row ('name only, position not checked' = matched by "
              "name alone).")
    if a.dealbreakers:
        print("Deal-breaker counts are keyword matches. Read the quotes before you drop a hotel.")


def too_many(top, checking, force):
    """Error text when --dealbreakers/--guest-photos would run on more than MAX_CHECKED hotels."""
    if checking and top > MAX_CHECKED and not force:
        return (f"--top {top} with --dealbreakers/--guest-photos is up to {top * 7} Wego and {top * 4} Trip.com "
                f"calls: use --top {MAX_CHECKED} or less, or add --force")
    return None


def _selftest():
    import tempfile
    from PIL import Image
    acc = [
        {"accommodation_name": "Hotel A", "hotel_rating": "4", "review_rating": "8.6", "review_count": "1,204",
         "distance": "0.5 km to centre", "main_image": "https://imgcy.trivago.com/c_fill,h_267,q_40,w_400/a.jpeg",
         "deals": [{"advertiser": "X", "price_per_stay": "300€", "price_per_night": "100€", "currency": "EUR", "deal_url": "u1"},
                   {"advertiser": "Y", "price_per_stay": "280€", "price_per_night": "93€", "currency": "EUR", "deal_url": "u2"}]},
        {"accommodation_name": "Hostel B", "review_rating": "7.1", "review_count": "88", "distance": "2 km",
         "main_image": "", "deals": [{"advertiser": "Z", "price_per_stay": "90€", "currency": "EUR", "deal_url": "u3"}]},
        {"accommodation_name": "No deals C", "review_rating": "9.0", "deals": []},
    ]
    rows = parse_trivago(acc, "EUR")
    assert [r["name"] for r in rows] == ["Hotel A", "Hostel B"], rows      # no-deal hotel dropped
    assert rows[0]["stay"] == 280 and rows[0]["via"] == "Y"                 # cheapest deal wins
    assert rows[0]["reviews"] == 1204 and rows[0]["review"] == 8.6
    assert "h_560,q_80,w_840" in rows[0]["photo"]                            # asks for the larger image
    fake = lambda u: Image.new("RGB", (400, 267), (120, 160, 200))
    out = os.path.join(tempfile.mkdtemp(), "g.jpg")
    grid(rows, out, fetch=fake)
    im = Image.open(out)
    assert im.size == (2 * CELL_W, PHOTO_H + TEXT_H), im.size
    assert not im.info.get("exif"), "grid must carry no EXIF"
    assert any("Hotel A" in l for l in text_lines(rows))
    assert same_hotel("Smy Lisboa", "SMY Lisboa Hotel") and same_hotel("HF Fenix Lisboa", "Hotel HF Fenix Lisboa")
    assert not same_hotel("Radisson Blu Hotel, Lisbon", "Moov Hotel Lisboa Oriente")

    # --guest-photos / --dealbreakers layout, with a fake check() and fake fetch (no network)
    def fake_check(name, city, photos=False, reviews=True):
        d = {"name": name, "city": city}
        if reviews:
            d.update(read=10, first="2026-01-01", last="2026-12-01", source="wego", problems=[],
                     source_label="Wego (booking.com 10)")
        if photos:
            d["guest_photos"] = [] if name == "Hostel B" else [
                {"url": f"g{k}", "rating": 8, "date": "2026-11-0%d" % (k + 1), "text": "nice", "more": 0}
                for k in range(4)]
        return d
    seen = []
    colours = {"g0": (200, 40, 40), "g1": (40, 200, 40), "g2": (40, 40, 200)}

    def fake2(u):
        seen.append(u)
        return Image.new("RGB", (300, 200), colours.get(u, (120, 160, 200)))
    rows2 = add_reviews([dict(r) for r in rows], "Lisbon", dealbreakers=True, photos=True, check=fake_check)
    out2 = os.path.join(tempfile.mkdtemp(), "g2.jpg")
    grid(rows2, out2, fetch=fake2)
    im2 = Image.open(out2)
    assert im2.size == (2 * CELL_W, PHOTO_H + GUEST_H + TEXT_H), im2.size
    assert not im2.info.get("exif") and im2.format == "JPEG"
    # max 3 guest photos; downloads are parallel, display order is the ordered selection below
    assert sorted(u for u in seen if u.startswith("g")) == ["g0", "g1", "g2"]
    assert [u for u, _g in _guest_pics(rows2[0])[:3]] == ["g0", "g1", "g2"]
    tw = (CELL_W - 6 - 8) // 3
    for k, c in enumerate(((200, 40, 40), (40, 200, 40), (40, 40, 200))):    # 3 thumbnails side by side
        px = im2.convert("RGB").getpixel((3 + k * (tw + 4) + tw // 2, PHOTO_H + 20))
        assert all(abs(a - b) < 40 for a, b in zip(px, c)), (k, px)
    px = im2.convert("RGB").getpixel((CELL_W + CELL_W // 2, PHOTO_H + 10))
    assert all(v > 220 for v in px), px                                       # hotel 2: light "no guest photos"
    tl = text_lines(rows2)
    assert any("reviews read: 10 newest" in l for l in tl) and any("guest photo 2026-11-01" in l for l in tl), tl
    assert any("guest photos: none on Trip.com" in l for l in tl), tl
    # without --guest-photos (no 'guest_photos' key) the old size stays, even with deal-breakers
    rows3 = add_reviews([dict(r) for r in rows], "Lisbon", dealbreakers=True, photos=False, check=fake_check)
    grid(rows3, out2, fetch=fake)
    assert Image.open(out2).size == (2 * CELL_W, PHOTO_H + TEXT_H)
    # one review with 3 photos fills all 3 places (first photo of each review comes first)
    seen.clear()
    one = [dict(rows[0], review_check={"guest_photos": [
        {"url": "g0", "more_urls": ["g1", "g2", "g9"], "rating": 9.5, "date": "2026-12-13", "text": "", "more": 3}]})]
    grid(one, out2, fetch=fake2)
    assert sorted(u for u in seen if u.startswith("g")) == ["g0", "g1", "g2"], seen
    assert [u for u, _g in _guest_pics(one[0])[:3]] == ["g0", "g1", "g2"]
    assert Image.open(out2).size == (CELL_W, PHOTO_H + GUEST_H + TEXT_H)

    # F2: the matched name is shown when it differs from the row's name (text and grid)
    row = dict(rows[0], name="Circus Circus Las Vegas", review_check={
        "tripcom_name": "Circus Circus Hotel, Casino & Theme Park", "tripcom_id": 715921,
        "tripcom_match": "name only, position not checked",
        "guest_photos": [{"url": "g0", "rating": 8, "date": "2026-11-01", "text": "", "more": 0}]})
    assert matched_names(row) == ["Trip.com 'Circus Circus Hotel, Casino & Theme Park'"]
    tl = text_lines([row])
    assert any("⚠ reviews/photos below are for Trip.com 'Circus Circus Hotel, Casino & Theme Park'" in l
               for l in tl), tl
    assert any("name only, position not checked" in l for l in tl), tl
    same = dict(rows[0], name="Palace Station Hotel & Casino",
                review_check={"tripcom_name": "Palace Station Hotel & Casino", "tripcom_id": 1})
    assert matched_names(same) == [] and not any("⚠ reviews/photos" in l for l in text_lines([same]))
    grid([row], out2, fetch=fake2)
    px = Image.open(out2).convert("RGB").getpixel((6, PHOTO_H + 12))             # red name label on the strip
    assert px[0] > 110 and px[1] < 80 and px[2] < 80, px
    grid([dict(row, name="Circus Circus Hotel, Casino & Theme Park")], out2, fetch=fake2)
    px = Image.open(out2).convert("RGB").getpixel((6, PHOTO_H + 12))             # same name: no label
    assert all(abs(a - b) < 40 for a, b in zip(px, (200, 40, 40))), px

    # F14: more than MAX_CHECKED hotels with the slow flags needs --force
    assert too_many(8, True, False) and "--force" in too_many(8, True, False)
    assert too_many(8, True, True) is None and too_many(6, True, False) is None and too_many(20, False, False) is None
    try:
        main(["Lisbon", "2027-04-14", "2027-04-17", "--dealbreakers"])           # exits before any network call
        raise AssertionError("main() should refuse --top 8 with --dealbreakers")
    except SystemExit as e:
        assert "--force" in str(e.code), e.code
    print("ALL TESTS PASSED")


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        _selftest()
    else:
        raise SystemExit(run_cli(main))
