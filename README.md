<div align="center">

<img src="assets/hero.png" alt="travelsleuth: fares sold by the airline, hotel photos and reviews that an AI agent can read" width="900">

[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white)](#quick-start)
[![API key: not needed](https://img.shields.io/badge/API%20key-not%20needed-2ea44f)](#quick-start)
[![tests](https://github.com/iso2kx/travelsleuth/actions/workflows/tests.yml/badge.svg)](https://github.com/iso2kx/travelsleuth/actions/workflows/tests.yml)

**Flights sold by the airline. Hotel photos and reviews that an AI agent can read.
Price alerts for what you booked. No API key, no account.**

[Quick start](#quick-start) ·
[How it works](#how-it-works) ·
[Hotels](#hotels) ·
[Flights](#flights) ·
[AI agents](#use-with-an-ai-agent) ·
[Scripts](#scripts) ·
[Settings](#settings) ·
[Known limits](#known-limits)

</div>

> [!NOTE]
> travelsleuth is an unofficial, free, open-source tool for personal trips. It is not connected with or
> approved by Google, Booking.com, Agoda, Trip.com or the other sites. It reads websites, not official
> APIs, so a site change or a block can break a search at any time. It is not for commercial use of
> those sites' data. Check the price on the seller's site before you pay. For details, read
> [Browser tools and terms](#browser-tools-and-terms).

## Quick start

You need Python 3.10 or later.

```bash
git clone https://github.com/iso2kx/travelsleuth
cd travelsleuth
python3 -m venv .venv              # Windows: python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python scripts/doctor.py          # checks Python, packages, browser, ffmpeg, settings
```

The commands on this page use `python`, which works on every system while the environment is active.
Outside an environment, use `python3` on macOS and Linux.

Run one hotel search and one flight search. The hotel search needs no browser. The flight search uses a browser if it finds one:

```bash
# Up to eight Lisbon hotels in one image, with prices, scores and Hotelist ratings
python scripts/hotel_compare.py Lisbon 2027-04-14 2027-04-17 --adults 2 --min-review 8 --hotelist

# Airline-direct fares from Google Flights and Wego, merged by flight number
python scripts/best_fares.py JFK LHR 2027-03-10
```

Every tool is also available through one command:

```bash
python scripts/travelsleuth.py --help
python scripts/travelsleuth.py flights JFK LHR 2027-03-10
python scripts/travelsleuth.py hotel-verify "Lisbon, Portugal" 2027-04-14 2027-04-17
```

Save your currency, country and usual party once: `python scripts/settings.py init`.

<details>
<summary><b>Install options: uv, Debian/Ubuntu, and <code>explore.py</code></b></summary>

<br>

With [uv](https://docs.astral.sh/uv/):

```bash
uv venv .venv && uv pip install --python .venv -r requirements.txt
```

Then activate `.venv` as shown above.

If `python3 -m venv` fails on Debian or Ubuntu, install the `python3-venv` package or use uv.
Do not upgrade `flights` past 0.9.0 (see [Known limits](#known-limits)).

`explore.py` finds cheap destinations in one request, and needs `flights` 0.11 in its own environment:

```bash
uv venv --python 3.13 ~/.venvs/fli-0.11
uv pip install --python ~/.venvs/fli-0.11 flights==0.11.1
```

The script finds `~/.venvs/fli-0.11` by itself; set `FLI_NEW_PY` to use another environment.
Without it, `discover.py` does the same job more slowly.

</details>

## How it works

<img src="assets/flow.png" alt="TravelSleuth reads flights, hotels and reviews from public sites, normalises and matches them, and outputs tables, images, JSON and watch alerts" width="880">

TravelSleuth reads public price pages from flights, hotel and review sites, normalises them into one
shape, matches hotels and flights across sources, and labels what it cannot verify. It runs on your
machine and never books or cancels anything.

## What you can do

| Workflow | Command | What you get |
|---|---|---|
| **Airline fares** | `best_fares.py` | Google Flights and Wego merged by flight number; agency fares hidden by default. |
| **Photos for AI agents** | `hotel_compare.py` | One image with each hotel's photo, price and score, plus guest photos if you want them. |
| **Deal-breakers** | `hotel_reviews.py` | Noise, smoke, dirt and 9 other problems counted in recent reviews, with quotes. |
| **One hotel, three sites** | `hotel_verify.py` | Live room prices from Booking.com, Agoda and Trip.com with fees, for the hotels that more than one site lists. |
| **Near a landmark** | `area_search.py` | Hotels near a station or street across Booking, Agoda, Wego and Trip.com. Google Hotels on request. |
| **Price-drop watch** | `hotel_watch.py`, `fare_watch.py` | An alert when a booked hotel or tracked fare gets cheaper. |
| **Trip planning** | `trip_planner.py` | Flights and hotels added up for a trip with several stops. |

## Hotels

### Compare the same hotel on three sites

`hotel_verify.py` opens Booking.com, Agoda and Trip.com in a browser and reads live room prices for
your dates. Each hotel gets one line, with other sites below it (`↳`).

The sites often list different hotels for the same search, so many hotels show one price only.
Trip.com can ask for a human check. The tool does not try to pass it: it says so, and shows the other
two sites. If a site blocks the search and no site gives a hotel, the exit code is `2`.

```bash
python scripts/hotel_verify.py "Lisbon, Portugal" 2027-04-14 2027-04-17 --adults 2 --private --min-score 8
```

<img src="assets/hotel-sites.png" alt="hotel_verify.py output: Lisbon hotels with prices from Booking.com, Agoda and Trip.com" width="880">

**Fees.** Each site shows fees in its own way:

| Site | What the tool shows |
|---|---|
| Trip.com | Each fee, and the part paid at the hotel. The total includes it. |
| Agoda | A total with fees; the fee part is estimated from Agoda's numbers (`≈`). |
| Booking.com | A total without a fee breakdown. If taxes come on top, the output says so. |

Fees matter most where hotels charge resort fees. For the same dates in Las Vegas, Trip.com asked
USD 95 online for Circus Circus and USD 153 more at the hotel.

**Filters** apply to every site: `--private`, `--min-score`, `--stars`, `--max-km`, `--free-cancel`.
`--amenities` applies to Booking.com only. To compare prices without a browser, use
`best_hotels.py`, which merges Wego, Skiplagged and Trivago. Prices from these three sources can
leave out fees that you pay at the hotel.

**Children.** Give their ages with `--ages 5,9`, or save them in the settings. Trip.com may not use
the ages, and the output says so. Check its price on the booking page.

> [!IMPORTANT]
> `hotel_verify.py` needs a browser, and the booking sites' terms restrict automated access.
> Read [Browser tools and terms](#browser-tools-and-terms) before you use it.

### Check photos, reviews and deal-breakers

`hotel_compare.py` builds one image with a numbered photo, price and review score for each hotel.
Add `--dealbreakers` for problems guests mention, `--hotelist` for cleanliness/newness/ambiance
ratings, or `--guest-photos` for up to 3 photos per hotel from guest reviews.

```bash
python scripts/hotel_compare.py Lisbon 2027-04-14 2027-04-17 --adults 2 --top 4 --min-review 8 --hotelist
```

<img src="assets/compare.png" alt="Four Lisbon hotels in one image, each with a drawing in place of the photo, a price and a review score" width="880">

The names, prices and scores in this picture are from a real run. Drawings replace the hotels' photos
here; the tool shows the photos.

For one hotel, `hotel_reviews.py` counts deal-breakers and shows quotes. A problem is `REPEATED` when
at least 3 reviews and at least 5% of reviews mention it. The tool looks for words, so it can count a
sentence such as "no noise at all" by mistake. Read the quotes before you reject a hotel. Example from
a real run:

```text
⚠ REPEATED dirt or smell: 12 (17.4%), newest 2026-12-15: "... very old and not clean room."
⚠ REPEATED shower or water: 4 (5.8%), newest 2026-12-15: "Leak in ceiling, no refrigerator..."
```

### Search near a landmark or station

`area_search.py` resolves a station, street or landmark and keeps hotels within a radius across
Booking.com, Agoda, Wego and Trip.com. It asks Google Hotels only when `--sources` includes
`google`, for example `--sources google,wego`.

```bash
python scripts/area_search.py "Lisbon, Portugal" "Baixa-Chiado" 2027-04-14 2027-04-17 --km 2
```

Use `--sources wego` for a fast browser-free answer, or `--near LAT,LON` to skip geocoding.
Booking, Agoda and Trip.com need a browser; Google and Wego do not. For Trip.com alone,
`python scripts/tripcom_value.py area "Lisbon, Portugal" "Baixa-Chiado" 2027-04-14 2027-04-17`
adds private-room filters and room-level inspection.

`area_search.py` accepts a place only if it is in the city that you name: within 100 km of the city
centre, or inside the city's OpenStreetMap boundary box. It never uses a place with the same name in
another city. The output prints the name and position of the place. Check them, because a small
business can have the same name as a landmark. If the place search does not complete, the tool says so.
That does not mean that the place does not exist. `--near LAT,LON` skips the place search.

### Watch a booked hotel for a price drop

If your booking has free cancellation, a lower price later can save you money. `hotel_watch.py`
checks one hotel, keeps a history, and alerts when the price falls below what you paid. Run it from a
scheduled job once or twice a day; it never books or cancels.

```text
$ python scripts/hotel_watch.py "Smy Lisboa" Lisbon 2027-04-14 2027-04-17 --paid 300 --currency EUR --adults 2
HOTEL WATCH Smy Lisboa, Lisbon 2027-04-14..2027-04-17: EUR 238 for 2 adult(s), 1 room(s) via Hotel Site
```

If the only match has extra words in the name, the watch stops and asks for the full name or
`--accept-name`. Add `--verify` for live rooms on Booking/Agoda/Trip.com through `hotel_verify.py`
(needs a browser; do not run the live sites from a scheduled job).

## Flights

`best_fares.py` searches Google Flights and Wego together and merges results by flight number. By
default it shows only fares sold by the airline itself. Source adapters live in
`scripts/flight_providers.py`. Flight searches can open a browser by
themselves (see [Browser tools and terms](#browser-tools-and-terms)).

```bash
python scripts/best_fares.py JFK LHR 2027-03-10
```

<img src="assets/flights.png" alt="best_fares.py output: airline fares from JFK to LHR from Google Flights and Wego" width="880">

**Why airline fares only?** In a test on 12 Dec 2026, a travel agency had the cheapest result on
three of four routes. With an airline fare, you change or refund the ticket with the airline. Add
`--agencies` to see agency fares too, each with a label.

| To do this | Use |
|---|---|
| Search a return trip | Add the return date after the departure date (`JFK LHR 2027-03-10 2027-03-20`) |
| Set travellers | `--adults 2 --children 1` |
| Cheapest day within 3 days | `--flex 3` |
| Checked-bag fee for each flight | `--bags 1` |
| Hide separate-ticket connections | `--no-self-transfer` |
| Fast answer without Wego | `--no-wego` |

City codes such as `LON`, `NYC`, `PAR` or `TYO` search all airports of the city. They also work in
`split_tickets.py --via LON`, which makes 2 to 4 searches for each hub.

## Use with an AI agent

This repository is an [Agent Skill](https://agentskills.io). [`SKILL.md`](SKILL.md) tells the agent
which tool to run, how to read the output and what to tell you.

With the `skills` installer ([vercel-labs/skills](https://github.com/vercel-labs/skills), needs
Node.js), works with Claude Code, Codex, Cursor, OpenCode and others:

```bash
npx skills add iso2kx/travelsleuth
```

Or clone into your agent's skills folder. For Claude Code:

```bash
git clone https://github.com/iso2kx/travelsleuth ~/.claude/skills/travelsleuth
pip install -r ~/.claude/skills/travelsleuth/requirements.txt
```

The installer copies files only. `SKILL.md` tells your agent to install the packages before the first
run, or run `pip install -r requirements.txt` in the skill folder yourself.

Then ask, for example:

> *Find a hotel in Lisbon for 14 to 17 April, 2 adults, guest score 8 or more. Compare the sites,
> check the photos and tell me what guests complain about.*

**Machine-readable output.** Most scripts accept `--json` (JSON only on stdout, messages on stderr).

| Exit code | Meaning |
|--:|---|
| `0` | Search completed. For a watch: no alert. |
| `1` | Search completed and found nothing (some scripts return `0` with an empty list instead). |
| `2` | Bad input, or a source failed and nothing was found. It does not mean there are no flights or hotels. |
| `3` | `hotel_watch.py` and `fare_watch.py`: alert. |

The two watch scripts also return `2` when they find no price. When `trip_planner.py` cannot price a
flight or hotel, it prints `TOTAL INCOMPLETE` with the missing parts and returns `2`.

## Scripts

Use `--help` on any script for all options.

| Script | Use it to |
|---|---|
| **Hotels** | |
| `hotel_verify.py` | Compare the same hotel on Booking.com, Agoda and Trip.com (browser) |
| `hotel_compare.py` | Put hotel photos, prices and scores in one image |
| `hotel_reviews.py` | Read deal-breakers and guest photos for one hotel |
| `hotel_watch.py` | Watch a booked hotel for a price drop |
| `best_hotels.py` | Merge prices from Wego, Skiplagged and Trivago |
| `hotel_fares.py` | Optional quick estimate from Google Hotels |
| `area_search.py` | Hotels near a station or landmark across Booking, Agoda, Wego and Trip.com (Google on request) |
| `hotelist.py` | Find hotels by quality rating |
| `tripcom_value.py` | Search near a metro station and inspect rooms on Trip.com (browser) |
| **Flights and trips** | |
| `best_fares.py` | Search one route on several sources (start here) |
| `trip_planner.py` | Add up flights and hotels for a trip with several stops |
| `split_tickets.py` | Price separate tickets through a hub |
| `multicity_prices.py` | Price a multi-city trip; one ticket if Google allows it (browser), else separate live-quoted legs |
| `discover.py`, `explore.py` | Find cheap destinations from one airport |
| `fare_watch.py` | Record a fare and alert on a target price or new low |
| `scan_legs.py` | Tell a route with no flights from a failed search |
| `tripcom_flights.py` | Checked-bag allowance of each fare |
| `flight_prices.py`, `wego.py`, `kiwi.py`, `skiplagged.py` | Search one source only |
| `gf_browser.py` | Read Google's flight page in a real browser |
| **Utilities** | |
| `settings.py` | Save currency, country and party preferences |
| `cache.py` | Inspect or clear the on-disk response cache |
| `doctor.py` | Check Python, packages, fli version, ffmpeg, browser and settings |
| `browser.py` | Show which browser the hotel browser tools will use |
| `travelsleuth.py` | Run any tool by subcommand (`travelsleuth.py --help`) |

<details>
<summary><b>More example commands</b></summary>

<br>

```bash
# Hotels from Wego, Skiplagged and Trivago; rooms of the 3 cheapest hotels checked live, with tax
python scripts/best_hotels.py Paris 2027-05-01 2027-05-04 --adults 2 --confirm 3

# Hotels by quality rating
python scripts/hotelist.py search Lisbon --max-usd 150

# Flights and hotel for a whole trip, with live room checks
python scripts/trip_planner.py FRA Lisbon:LIS:2027-04-14:2027-04-17 --verify-hotels

# Multi-city: tries one ticket, then falls back to separate live-quoted legs
python scripts/multicity_prices.py JFK:LHR:2027-03-10 CDG:JFK:2027-03-20

# Cheap destinations in Europe (or --prefilter 12 for a faster shortlist)
python scripts/discover.py LHR 2027-07-15 --return 2027-07-22 --region europe --max-price 600

# Alert when a fare falls below 280
python scripts/fare_watch.py JFK LHR 2027-03-10 --currency USD --below 280

# Checked-bag allowance of each fare
python scripts/tripcom_flights.py LIS LHR 2027-04-17 --top 10
```

</details>

<details>
<summary><b>What the output labels mean</b></summary>

<br>

| Label | Meaning |
|---|---|
| `@booking`, `@agoda`, `@tripcom` | Site with the lowest price for this hotel. |
| `↳ agoda EUR 150` | The same hotel on another site, with that site's price. |
| `same room`, `room may differ`, `room not named` | Whether the other site sells the same room. |
| `PRIV`, `DORM`, `?` | Private room, dorm bed, or room type not given. |
| `💵 EUR 24 of it due at the hotel` | The price includes this fee, paid at the hotel. |
| `💵 incl. ≈EUR 27 fees (est.)` | Estimated fee included in an Agoda total. |
| `+taxes not in price` | Booking.com adds taxes on top. |
| `+tax` | Skiplagged's list price before tax. `--confirm N` checks only the N cheapest hotels with tax. |
| `✓` | Rooms were checked live, with tax. |
| `⚠fewRev` | Fewer than 20 reviews. |
| `⚠ REPEATED` | At least 3 reviews and 5% of reviews report this problem. |
| `name only, position not checked` | Reviews matched by name, not map position. |
| `(airline)` / `(agency)` | Sold by the airline directly, or by an agency (`--agencies` only). |
| `SELF-TRANSFER` / `SELF-TRANSFER?` | Separate tickets (probably): no protection for missed connections. |
| `FROM HHN` | Leaves from a different airport than requested. |
| `wego partial` | Wego had not finished, so a cheaper fare can be missing. |

</details>

## Settings

Save your currency, country and usual party once:

```bash
python scripts/settings.py init                # answer a few questions
python scripts/settings.py set currency EUR    # or set one value
python scripts/settings.py show                # see each value and its origin
```

The tool uses the first value it finds:

1. a command-line option, for example `--currency GBP`
2. an environment variable, for example `FTP_CURRENCY=GBP`
3. the settings file `~/.config/travelsleuth/settings.json`, or the path in `FTP_SETTINGS`
4. defaults: USD, US, 1 adult, economy, airline fares only

Currency notes use a static USD anchor by default. Set `FTP_LIVE_FX=1` to fetch live rates
(open.er-api.com, cached 12 h, falling back to the static anchor if offline).

`fare_watch.py`, `multicity_prices.py`, `split_tickets.py`, `scan_legs.py`, `wego.py` and
`skiplagged.py flights` use your party and cabin too. Their prices are totals for the party.
`hotel_verify.py` uses your adults, children, ages and rooms. AI agents
and scheduled jobs never see the questions; they use defaults and print one notice. Save a settings
file or set `FTP_NO_SETUP=1` to stop the notice.

<details>
<summary><b>All settings and seller overrides</b></summary>

<br>

| Key | Meaning |
|---|---|
| `currency` | Currency code for all prices, for example `EUR` |
| `country` | Your country, for example `DE` (selects market and booking sites) |
| `home_airport` | Usual airport code (optional) |
| `adults`, `children`, `children_ages`, `rooms` | Usual party |
| `cabin` | `economy`, `premium`, `business` or `first` |
| `direct_only` | `yes` (default): airline fares only. `no`: also agencies |
| `max_stops`, `no_self_transfer`, `checked_bags` | Flight preferences |
| `min_review`, `min_stars`, `private_rooms` | Hotel preferences |
| `sources.<name>` | Turn a source on or off, for example `set sources.wego no` |

`scripts/sellers.json` lists airlines' websites. Any other seller counts as an agency. If an airline's
site is missed, add its domain to `airline_direct`, or set
`FTP_AIRLINE_DIRECT=lufthansa.com,ana.co.jp` for one run. `FTP_AGENCIES=site.com=Name` marks a site
as an agency without editing the file.

`FTP_FLIGHT_BROWSER` and `FTP_CDP_URL` control the browser for flights (see
[Browser tools and terms](#browser-tools-and-terms)).

`FTP_GEOCODER_URL` sets another Nominatim server for place search. Give the full search address, for
example `https://example.org/search`.

</details>

## Cache

Responses are cached in `~/.cache/travelsleuth/responses`, so repeat runs are fast and gentle on rate
limits. Files older than 31 days are deleted. Inspect with `cache.py stats` or `cache.py list`, and clear with
`cache.py clear` (`--older-than SECONDS` for aged entries only).

## Browser tools and terms

`hotel_verify.py` and `tripcom_value.py` use a browser, as do the opt-in live paths
(`hotel_fares.py --verify`, `trip_planner.py --verify-hotels`, `hotel_watch.py --verify`). None log in.

The tool closes the browser that it started when the last script that uses it ends. On Mac and
Linux, a script that you force to stop can leave the browser open until the next run ends. The tool
never closes a browser that you opened. During a search, a browser icon can appear on the taskbar.

> [!WARNING]
> **Terms of use.** Booking.com and Agoda do not allow automated access, including AI assistants
> that use a browser, for commercial or personal use. Trip.com's `robots.txt` disallows its search
> pages and the API used by `tripcom_value.py`, `tripcom_flights.py` and `hotel_reviews.py`. If you
> use these tools, the risk is yours. Use them only for your own trips, at a low rate, and never
> from a scheduled job.

For hotels, the tool finds a browser in this order: `FTP_CDP_URL` → [agent-browser](https://github.com/vercel-labs/agent-browser)
if installed → a browser listening on port 9222/9223/9229 → installed Chrome, Chromium or Edge. Run
`python scripts/browser.py` to see which it will use. A `hotel_verify.py` search takes about 65–75
seconds. Do not use headless mode: on 16 Dec 2026 Booking.com sent headless Chrome a page with no
hotels and no error; the tool prints a warning when the browser is headless. `tripcom_value.py
--photos` also needs [ffmpeg](https://ffmpeg.org/) on `PATH` or in `FFMPEG`.

**Flights.** Some flight searches open a browser by themselves. `multicity_prices.py` uses the browser
first, because the plain page has no multi-city rows. `explore.py` and `tripcom_flights.py` do not use
these Google searches.

Single searches also open Google's results page in the browser first: `best_fares.py`,
`flight_prices.py`, `fare_watch.py`, `trip_planner.py` and the whole-trip search of `split_tickets.py`.
In a test of 18 searches, the plain page missed the cheapest fare that the browser found in 7. For one
Singapore to Paris return, the plain page showed USD 668 and the browser showed USD 619. If the browser
does not work, these searches read the plain page. The output then says that the browser check failed
and that a cheaper fare may be missing.

Scans make many searches, so they read the plain page first: `discover.py`, `scan_legs.py`,
`flight_prices.py --flex` and the hub legs of `split_tickets.py`. They open the browser only when the
plain page lists fewer than 5 flights. They can miss a cheaper fare. To check the best result, run a
single search on it.

The browser opens in an off-screen window, with the tool's own profile
(`~/.cache/travelsleuth/browser`). It does not log in.
Google's own page makes the search request. The tool only reads the answer.

In Europe, Google asks about cookies before it shows a page. The tool answers "Reject all" in advance.
This was not tested from a European address.

For flights, the tool finds a browser in this order: `FTP_CDP_URL` → installed Chrome, Chromium or
Edge → agent-browser → a browser on port 9222/9223/9229. In a test, Google's flight page showed fares
in 16 of 16 loads in installed Chrome and 5 of 16 loads in agent-browser.

To stop the tool from opening a browser for flights, set `FTP_FLIGHT_BROWSER=off`. Do this for a
scheduled job on a computer without a desktop. The tool then reads the plain page only, then Google's
old internal endpoint. This is faster, and it can miss cheaper fares.

Google's terms do not allow automated access that goes against its `robots.txt`. On 28 Dec 2026,
`robots.txt` did not disallow the results page that the tool reads (`/travel/flights?...`). It did
disallow the booking pages (`/travel/flights/booking`). The tool prints booking links for you to open.
It does not open them.

## Known limits

- **Prices change quickly.** Check the price on the booking page before you pay.
- **Sources can change or block access at any time.** When one fails, the output says so.
- **Each source has its own terms.** You are responsible for how you use this tool; keep the rate low
  and do not resell the data.
- **Hotels are matched by name and map position.** Sites can name the same hotel differently; then
  the tool shows two lines and no comparison. Words that tell hotels apart ("Express", "Airport",
  "Hostel") must match. A hotel on one site only is not cross-checked.
- **Agoda's fee is an estimate.** In Las Vegas it matched Trip.com's resort fee to the cent on 13 of
  16 hotels; in Lisbon it was less exact, and sites can count city tax differently.
- **Agoda's search list names no room** (`room not named`). Open the booking page to compare rooms.
- **`--private` uses the hotel name** when a site gives no room type; a hostel without "hostel" in
  its name can stay in the list.
- **Google Hotels has no public API.** `hotel_fares.py` reads its results page, for up to 12 hotels
  per search. Google often sends a different results page. Google's `robots.txt` disallows that page,
  so the tool does not read it. The tool then asks again with a new session, up to 4 tries. If Google
  refuses a request, the tool stops at once. It does not ask Google Hotels again for 10 minutes. Exit
  code 2 means that the answer is unknown. It does not mean that there are no hotels. Adults and
  children's ages are encoded in the `ts=` parameter. The tool does not send rooms to Google. Add
  `--verify` for room-level details and fees.
- **`trip_planner.py` hotel prices are estimates.** They come from `best_hotels.py` (Wego, Skiplagged
  and Trivago) and use your adults, children's ages (`--ages`) and `--rooms`. The tool takes the
  lowest list price for the stay. It prefers a price that includes tax. This takes about a minute per
  stop. The tool checks the room type live for about one of the cheapest hotels per stop. The output
  says `SHARED ROOM (dorm/capsule)` only when that check finds a shared room. Thus the lowest price
  can be a dorm bed without this label. To filter out dorm beds and capsules, run
  `python scripts/settings.py set private_rooms yes`. The output can also say `TAX NOT INCLUDED` or
  `no answer from <source>`. Fees that you pay at the hotel (for example a resort fee) can be missing.
  `hotel_verify.py` shows them for Agoda and Trip.com.
- **Area search reads a capped candidate list.** Booking checks property-page coordinates for the
  first `--limit` search cards. Google Hotels gives up to 12 hotels per search. Its results page
  usually gives their positions. Trip.com uses its own POI/zone filter and falls back to filtering the
  cheapest `--pages` city results when that filter returns nothing. A hotel deeper in a source's list
  can be missed.
- **Hotel photos usually show the best room,** not the cheapest. Use them to reject a hotel, not to
  prove a room is good.
- **Guest photos and deal-breakers take about 40 seconds per hotel.** `hotel_compare.py` checks at
  most 6 hotels unless `--force`, and keeps results for 24 hours.
- **Reviews come from Wego** (about 40–140 per hotel), or Trip.com when Wego lacks the hotel (only
  reviews rated 6/10 or lower). When a name is ambiguous, the tool shows no reviews and asks for the
  full name.
- **`hotel_watch.py` uses Trivago's cheapest price** (or Wego with `--wego`, or live sites with
  `--verify`). It can be a different seller or room and can leave out fees paid at the hotel.
- **Hotelist allows 50 lookups per day;** `hotel_compare.py` caches each lookup for 7 days.
- **Airline fares only means fewer results.** Kiwi.com and Skiplagged sell as agencies; add
  `--agencies` to see them.
- **Google Flights has no public API.** The tool reads Google's results page, so it can return fewer
  flights than the website shows.
- **Google's old internal endpoint often fails.** The tool reaches it through `fli` (`flights` 0.9.0).
  When the page has answered, the tool asks it once for extra flights. Searches that need only the
  cheapest fare (`fare_watch.py`, `discover.py`, `--flex`) do not ask it then. When the page and the
  browser both fail, the tool asks it up to 4 times. `flight_prices.py --rpc` also asks it up to 4
  times, which is slower.
- **Some Google searches check only the 5 cheapest choices.** For a return trip, the tool reads return
  flights for the 5 cheapest outbound flights on the page. The output says how many it checked. The
  price is the total for that exact pair of flights. For a multi-city trip on one ticket, the tool
  follows only the 5 cheapest choices after each leg, and the output says so.
- **`multicity_prices.py` can return separate tickets.** The default mode (`auto`) looks for one ticket
  in the browser, then asks the old endpoint. Then it adds up separate tickets and prints a warning.
  `--mode one-ticket` accepts only one ticket. `--mode separate` skips the one-ticket search. With
  `FTP_FLIGHT_BROWSER=off`, the tool can still give separate-ticket prices.
- **Google can refuse a request.** That run then does not ask the page again for 10 minutes.
- **Chrome can fail to start correctly.** That run then does not try the browser again for 10 minutes.
- **Google's list can change from one load to the next.** In a test, 1 of 6 loads of the same Singapore
  to Seoul search did not list the cheapest fare (USD 325) and showed USD 358. One search does not prove
  the lowest fare. A `fare_watch.py` price can go up and down for this reason.
- **`fare_watch.py` compares a price only with earlier prices from the same source.** The three sources
  are the browser, the plain page and the old endpoint. `partial` means that the tool could not read
  some flights. It does not record those checks.
- **Wego totals with children are estimates;** Google prices children exactly.
- **A `best_fares.py` search with Wego took 35 to 59 s** because Wego collects prices from many sellers.
  `--wego-budget 20` uses prices within 20 seconds (in a test it missed fares up to 11 cheaper).
- **Search times differ.** On 28 Dec 2026, 52 live searches ran on one Windows computer. A
  one-way search took 12 to 29 s and a return search took 19 to 40 s. A multi-city search on one ticket
  took 19 to 45 s. A slow answer from Google can make a search take longer than these times.
- **Wego allows about 10 new searches per minute and 500 per day.** Complete searches are cached for
  1 h (`wego.py --no-cache` bypasses this). The airline list has about 95 sites; an airline it misses
  is hidden as an agency — add its domain or set `FTP_AIRLINE_DIRECT` for one run.

## Tests

The tests run offline and do not call any live source.

```bash
cd scripts
python test_edge_cases.py
python test_best_fares.py
python test_settings_hotels.py
python test_gflink.py
python test_error_envelope.py
python test_hotel_fees.py
python test_hotel_city.py
python test_parser_fixtures.py
python test_fuzz_parsers.py
python test_architecture.py
```

Script self-tests: `gf_browser.py --selftest`, `browser.py --selftest`, `hotel_compare.py --selftest`, `hotel_reviews.py
--selftest`, `hotel_watch.py --selftest`, `tripcom_value.py selftest`, `tripcom_flights.py selftest`,
`doctor.py --selftest`.

GitHub Actions runs these on Linux and Windows with Python 3.10 and 3.13. A separate weekly workflow
(`live-canary.yml`, also runnable on demand) does one gentle live hotel search to flag site
markup drift. It does not check flights, because Google's page runs no search on GitHub's machines.

## Credits

- Place search and walking distances use OpenStreetMap data:
  [© OpenStreetMap contributors](https://www.openstreetmap.org/copyright), licence ODbL.
- Place search uses the public Nominatim server. Its
  [usage policy](https://operations.osmfoundation.org/policies/nominatim/) allows at most 1 request per
  second and no bulk use. The tool keeps places for 30 days and empty answers for 1 day.
- `scripts/airlines.json` comes from
  [OpenTravelData](https://github.com/opentraveldata/opentraveldata), licence
  [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Changes: the file keeps only active
  airlines with a two-character code, and `scripts/airlines_fixups.json` corrects a few names.
  `scripts/update_airlines.py` refreshes the file.

## License

[MIT](LICENSE)
