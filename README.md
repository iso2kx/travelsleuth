<div align="center">

# travelsleuth

**Compare hotels and flights from the command line, or let your AI agent do it.**

The same hotel on Booking.com, Agoda and Trip.com, with the fees that you pay at the hotel.<br>
Hotel photos and guest reviews that an agent can read. Flight fares sold by the airline.

[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white)](#quick-start)
[![API key: not needed](https://img.shields.io/badge/API%20key-not%20needed-2ea44f)](#quick-start)

[Quick start](#quick-start) ·
[AI agents](#use-with-an-ai-agent) ·
[Hotels](#hotels) ·
[Flights](#flights) ·
[Scripts](#scripts) ·
[Settings](#settings) ·
[Known limits](#known-limits)

<br>

<img src="assets/compare.png" alt="Six Lisbon hotels in one image, each with a photo, price and review score" width="880">

<sub>Six Lisbon hotels in one image, made by <code>hotel_compare.py</code>. An AI agent that can read
images uses it to remove hotels that look dated or run-down.</sub>

</div>

## Features

| Feature | What you get |
|---|---|
| **One hotel, three sites** | Live room prices for your dates from Booking.com, Agoda and Trip.com, matched by hotel. |
| **Visible fees** | Resort fees and city tax that you pay at the hotel, when the site gives them. |
| **Room check** | Each offer from another site says if it is for the same room. |
| **Photos for AI agents** | One image with each hotel's photo, price and score, and guest photos if you want them. |
| **Deal-breakers** | Noise, smoke, dirt and 9 other problems, counted in recent reviews, with quotes. |
| **Price-drop watch** | An alert when a hotel that you booked gets cheaper. |
| **Airline fares** | Google Flights and Wego, merged by flight number. Agency fares are hidden by default. |

You do not need an API key or an account.

## Quick start

You need Python 3.10 or later.

```bash
git clone https://github.com/iso2kx/travelsleuth
cd travelsleuth
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

Check the install and optional tools in one step:

```bash
python3 scripts/doctor.py
```

Try one hotel search and one flight search. They do not need a browser:

```bash
python3 scripts/hotel_compare.py Lisbon 2027-04-14 2027-04-17 --adults 2 --min-review 8 --hotelist
python3 scripts/best_fares.py JFK LHR 2027-03-10
```

Or run any tool by subcommand with the unified command:

```bash
python3 scripts/travelsleuth.py --help
python3 scripts/travelsleuth.py flights JFK LHR 2027-03-10
python3 scripts/travelsleuth.py hotel-verify "Lisbon, Portugal" 2027-04-14 2027-04-17
```

Then set your currency and country once: `python3 scripts/settings.py init`.

<details>
<summary>Install with uv, or fix a failed install on Debian and Ubuntu</summary>

<br>

With [uv](https://docs.astral.sh/uv/):

```bash
uv venv .venv && uv pip install --python .venv -r requirements.txt
```

If `python3 -m venv` fails on Debian or Ubuntu, install the `python3-venv` package, or use uv.

Do not upgrade `flights` past 0.9.0. See [Known limits](#known-limits).

</details>

<details>
<summary>Optional: set up <code>explore.py</code></summary>

<br>

`explore.py` finds cheap destinations in one request. It needs `flights` 0.11, so it runs from its
own environment:

```bash
uv venv --python 3.13 ~/.venvs/fli-0.11
uv pip install --python ~/.venvs/fli-0.11 flights==0.11.1
```

The script finds `~/.venvs/fli-0.11` by itself. To use another path, set `FLI_NEW_PY` to that
environment's Python. Without it, use `discover.py`, which does the same job more slowly.

</details>

## Use with an AI agent

This repository is an [Agent Skill](https://agentskills.io). [`SKILL.md`](SKILL.md) tells the agent
which script to run, how to read the output and what to tell you.

**With the `skills` installer** ([vercel-labs/skills](https://github.com/vercel-labs/skills), needs
Node.js). It works with Claude Code, Codex, Cursor, OpenCode and other agents:

```bash
npx skills add iso2kx/travelsleuth
```

The installer copies the files only. `SKILL.md` tells your agent to install the Python packages before
the first run. To do it yourself, run `pip install -r requirements.txt` in the new `travelsleuth`
skill folder.

**With git.** Clone into your agent's skills folder. For Claude Code:

```bash
git clone https://github.com/iso2kx/travelsleuth ~/.claude/skills/travelsleuth
pip install -r ~/.claude/skills/travelsleuth/requirements.txt
```

Then ask, for example:

> *Find a hotel in Lisbon for 14 to 17 April, 2 adults, guest score 8 or more. Compare the sites,
> check the photos and tell me what guests complain about.*

## Hotels

### Compare one hotel on three sites

`hotel_verify.py` opens Booking.com, Agoda and Trip.com in a browser and reads the live room prices
for your dates. Each hotel gets one line, with the other sites below it (`↳`).

```bash
python3 scripts/hotel_verify.py "Lisbon, Portugal" 2027-04-14 2027-04-17 --adults 2 --private --min-score 8
```

<img src="assets/hotel-sites.png" alt="Output of hotel_verify.py: Lisbon hotels with prices from Booking.com, Agoda and Trip.com" width="880">

Two hotels from this run (18 Dec 2026, 3 nights, 2 adults):

| Hotel | Agoda | Trip.com |
|---|--:|--:|
| Secret Patio Lisbon | **EUR 131** | EUR 160, of which EUR 24 at the hotel |
| EasyHotel Lisbon | EUR 242 | **EUR 231**, of which EUR 24 at the hotel |

**Fees.** Each site shows fees in its own way:

| Site | What the tool shows |
|---|---|
| Trip.com | Each fee, and the part that you pay at the hotel. The total includes it. |
| Agoda | A total with fees. The tool estimates the fee part from Agoda's numbers (`≈`). |
| Booking.com | A total with no fee breakdown. If taxes come on top, the output says so. |

Fees matter most where hotels charge resort fees. For the same dates in Las Vegas, Trip.com asked
USD 95 online for Circus Circus, and USD 153 more at the hotel.

**Filters.** These apply to every site: `--private`, `--min-score`, `--stars`, `--max-km` and
`--free-cancel`. `--amenities` applies to Booking.com only.

> [!IMPORTANT]
> `hotel_verify.py` needs a browser, and the terms of the booking sites restrict automated access.
> Read [Browser tools](#browser-tools) before you use it.

To compare prices without a browser, use `best_hotels.py`. It merges Wego, Skiplagged and Trivago.

### Check photos and reviews

`hotel_compare.py` makes one image with a numbered photo, the price and the review score of each
hotel. You can add more:

| Option | What it adds |
|---|---|
| `--hotelist` | Ratings for cleanliness, newness, ambiance and amenities, with good and bad points |
| `--guest-photos` | Up to 3 photos per hotel that guests attached to their reviews |
| `--dealbreakers` | A count of the problems that guests report, with quotes |

```bash
python3 scripts/hotel_compare.py Lisbon 2027-04-14 2027-04-17 --adults 2 --top 4 --dealbreakers --guest-photos
```

<img src="assets/compare-guest.png" alt="Four Lisbon hotels, each with the hotel's photo, a strip of guest photos, the price and the score" width="880">

<sub>The guest photos are blurred here because they belong to the guests. The tool shows them
sharp.</sub>

To check one hotel, use `hotel_reviews.py`. A problem is `REPEATED` when at least 3 reviews and at
least 5% of the reviews mention it.

<details>
<summary>Example: deal-breakers for one hotel (real run, 18 Dec 2026, shortened)</summary>

```text
$ python3 scripts/hotel_reviews.py "Circus Circus" "Las Vegas"
  reviews read: 69 newest, 2025-09-26 to 2026-12-15, from Wego (booking.com 49, expedia.com 20)
  deal-breakers:
    ⚠ REPEATED dirt or smell: 12 (17.4%), newest 2026-12-15 (5/10): "... very old and not clean room."
    ⚠ REPEATED shower or water: 4 (5.8%), newest 2026-12-15 (5/10): "Leak in ceiling, no refrigerator, old room, resort fees"
      air conditioning: 3 (4.3%), newest 2026-12-15 (5/10): "AC is below the window, haven't seen that for long time."
```

</details>

<details>
<summary>Example: text output with Hotelist ratings</summary>

```text
 1. EUR    279 stay  review 8.3 (4,321)  Smy Lisboa  |  2.7 km to Saint George's Castle
      Hotelist: cleanliness 9.2, newness 8.6, ambiance 8.8, amenities 8.2
      + 😊 Very nice and clean hotel | 🛏️ Super nice beds and pillows | 🧹 Daily fresh towels and tidy rooms
      - 🔊 Extremely loud outside noise
```

</details>

### Watch a booked hotel for a price drop

If your booking has free cancellation, a lower price later can save you money. `hotel_watch.py`
checks one hotel, keeps a history, and alerts when the price falls below what you paid. Run it from
a scheduled job once or twice a day. It never books or cancels.

```text
$ python3 scripts/hotel_watch.py "Smy Lisboa" Lisbon 2027-04-14 2027-04-17 --paid 300 --currency EUR --adults 2
HOTEL WATCH Smy Lisboa, Lisbon 2027-04-14..2027-04-17: EUR 238 for 2 adult(s), 1 room(s) via Hotel Site
[trivago, Smy Lisboa] (paid 300, -62) - ALERT: 62 (21%) below what you paid. May be another seller or
room, and may leave out hotel fees: check the same room and cancellation terms before you rebook.
```

If the only match has extra words in its name, the watch stops and asks for the full name, or for
`--accept-name`. Add `--verify` to also check live rooms on Booking/Agoda/Trip.com through
`hotel_verify.py` (needs a browser; the booking sites' terms apply, so do not run it from a
scheduled job).

## Flights

`best_fares.py` searches Google Flights and Wego at the same time and merges the results by flight
number. By default it shows only fares that the airline sells itself.

```bash
python3 scripts/best_fares.py JFK LHR 2027-03-10
```

<img src="assets/flights.png" alt="Output of best_fares.py: airline fares from JFK to LHR from Google Flights and Wego" width="880">

**Why airline fares only?** In a test on 12 Dec 2026, a travel agency had the cheapest result on
three of four routes. With an airline fare, you change or refund the ticket with the airline. To see
agency fares too, each with a label, add `--agencies`.

| To do this | Use |
|---|---|
| Search a return trip | Add the return date after the departure date |
| Set the travellers | `--adults 2 --children 1` |
| Find the cheapest day within 3 days | `--flex 3` |
| See the checked-bag fee for each flight | `--bags 1` |
| Hide connections on separate tickets | `--no-self-transfer` |
| Get a fast answer without Wego | `--no-wego` |

City codes such as `LON`, `NYC`, `PAR` or `TYO` search all airports of the city.

## Scripts

Use `--help` on a script to see its options.

**Hotels**

| Script | Use it to |
|---|---|
| `hotel_verify.py` | Compare the same hotel on Booking.com, Agoda and Trip.com (browser) |
| `hotel_compare.py` | Put hotel photos, prices and scores in one image |
| `hotel_reviews.py` | Read deal-breakers and guest photos for one hotel |
| `hotel_watch.py` | Watch a booked hotel for a price drop |
| `best_hotels.py` | Merge prices from Wego, Skiplagged and Trivago |
| `hotel_fares.py` | Get quick estimates from Google Hotels |
| `hotelist.py` | Find hotels by quality rating |
| `tripcom_value.py` | Search near a metro station and inspect rooms on Trip.com (browser) |

**Flights and trips**

| Script | Use it to |
|---|---|
| `best_fares.py` | Search one route on several sources (start here) |
| `trip_planner.py` | Add up flights and hotels for a trip with several stops |
| `split_tickets.py` | Price separate tickets through a hub |
| `multicity_prices.py` | Price a multi-city trip on one ticket |
| `discover.py`, `explore.py` | Find cheap destinations from one airport |
| `fare_watch.py` | Record a fare and alert on a target price or a new low |
| `scan_legs.py` | Tell a route with no flights from a failed search |
| `tripcom_flights.py` | See the checked-bag allowance of each fare |
| `flight_prices.py`, `wego.py`, `kiwi.py`, `skiplagged.py` | Search one source only |
| `doctor.py` | Check Python, packages, fli version, ffmpeg, browser and settings |
| `cache.py` | Inspect its on-disk response cache or clear it |
| `travelsleuth.py` | Run any tool by subcommand (`travelsleuth.py --help`) |

<details>
<summary><b>More example commands</b></summary>

<br>

```bash
# Hotels from Wego, Skiplagged and Trivago; the 3 cheapest Skiplagged hotels checked with tax
python3 scripts/best_hotels.py Paris 2027-05-01 2027-05-04 --adults 2 --confirm 3

# Hotels by quality rating
python3 scripts/hotelist.py search Lisbon --max-usd 150

# Flights and hotel for a whole trip
python3 scripts/trip_planner.py FRA Lisbon:LIS:2027-04-14:2027-04-17

# The same, with live room checks instead of Google ballparks (needs a browser)
python3 scripts/trip_planner.py FRA Lisbon:LIS:2027-04-14:2027-04-17 --verify-hotels

# One ticket with two legs
python3 scripts/multicity_prices.py JFK:LHR:2027-03-10 CDG:JFK:2027-03-20

# Cheap destinations in Europe (or --prefilter 12 for a faster shortlist)
python3 scripts/discover.py LHR 2027-07-15 --return 2027-07-22 --region europe --max-price 600

# Alert when a fare falls below 280
python3 scripts/fare_watch.py JFK LHR 2027-03-10 --currency USD --below 280

# Checked-bag allowance of each fare
python3 scripts/tripcom_flights.py LIS LHR 2027-04-17 --top 10
```

</details>

<details>
<summary><b>What the labels in the output mean</b></summary>

<br>

Hotels:

| Label | Meaning |
|---|---|
| `@booking`, `@agoda`, `@tripcom` | The site with the lowest price for this hotel. |
| `↳ agoda EUR 150` | The same hotel on another site, with that site's price. |
| `same room`, `room may differ`, `room not named` | If the other site sells the same room. |
| `PRIV`, `DORM`, `?` | Private room, dorm bed, or room type not given by the site. |
| `💵 EUR 24 of it due at the hotel` | The price includes this fee, and you pay it at the hotel. |
| `💵 incl. ≈EUR 27 fees (est.)` | The price includes this fee. The tool estimates it from Agoda's numbers. |
| `+taxes not in price` | Booking.com adds taxes on top of this price. |
| `+tax` | Skiplagged's list price before tax. `--confirm` gets the price with tax. |
| `✓` | The rooms were checked live, with tax. |
| `⚠fewRev` | Fewer than 20 reviews. |
| `⚠ REPEATED` | At least 3 reviews and 5% of the reviews report this problem. |
| `name only, position not checked` | The reviews matched the hotel by name, not by map position. |

Flights:

| Label | Meaning |
|---|---|
| `(airline)` | The airline sells this fare on its own website. |
| `(agency)` | A travel agency sells this fare and handles changes and refunds. Only with `--agencies`. |
| `SELF-TRANSFER` | Separate tickets. A missed connection is not protected, and you check your bags again. |
| `SELF-TRANSFER?` | Probably separate tickets. |
| `FROM HHN` | The flight leaves from a different airport than the one you asked for. |
| `wego partial` | Wego had not finished, so a cheaper fare can be missing. |

</details>

<details>
<summary><b>Use in your own programs: JSON and exit codes</b></summary>

<br>

Most scripts accept `--json`. Then stdout holds the JSON only, and messages go to stderr. When a
search fails, stdout can be empty.

| Exit code | Meaning |
|--:|---|
| `0` | The search completed. For a watch: no alert. |
| `1` | The search completed and found nothing. Some scripts return `0` with an empty list instead. |
| `2` | The input was wrong, or a source failed and nothing was found. It does not mean that there are no flights or hotels. |
| `3` | `hotel_watch.py` and `fare_watch.py` only: alert. |

The two watch scripts also return `2` when they find no price. When `trip_planner.py` cannot price a
flight or a hotel, it prints `TOTAL INCOMPLETE` with the missing parts and returns `2`.

</details>

## Settings

Save your currency, country and usual party once:

```bash
python3 scripts/settings.py init                # answer a few questions
python3 scripts/settings.py set currency EUR    # or set one value
python3 scripts/settings.py show                # see each value and its origin
```

The tool uses the first value that it finds:

1. a command-line option, for example `--currency GBP`
2. an environment variable, for example `FTP_CURRENCY=GBP`
3. the settings file: `~/.config/travelsleuth/settings.json`, or the path in `FTP_SETTINGS`
4. the default: USD, US, 1 adult, economy, airline fares only

Currency notes use a static USD anchor by default. Set `FTP_LIVE_FX=1` to fetch live rates
(open.er-api.com, cached 12 h, falling back to the static anchor if offline).

`fare_watch.py`, `multicity_prices.py` and `split_tickets.py` use your party and cabin too.

AI agents and scheduled jobs never see the questions. They use the defaults and print one notice. To
stop the notice, save a settings file or set `FTP_NO_SETUP=1`.

## Cache

Responses are cached on disk (in the temp folder; `python3 scripts/cache.py path`) so repeat runs
are fast and do not spend rate limits. Inspect with `python3 scripts/cache.py stats` or
`cache.py list`, and clear with `python3 scripts/cache.py clear` (`--older-than SECONDS` for aged
entries only).

<details>
<summary><b>All settings</b></summary>

<br>

| Key | Meaning |
|---|---|
| `currency` | Currency code for all prices, for example `EUR` |
| `country` | Your own country, for example `DE`. It selects the market and the booking sites. |
| `home_airport` | Your usual airport code (optional) |
| `adults`, `children`, `children_ages`, `rooms` | Your usual party |
| `cabin` | `economy`, `premium`, `business` or `first` |
| `direct_only` | `yes` (default): airline fares only. `no`: also travel agencies. |
| `max_stops`, `no_self_transfer`, `checked_bags` | Flight preferences |
| `min_review`, `min_stars`, `private_rooms` | Hotel preferences |
| `sources.<name>` | Turn a source on or off, for example `set sources.wego no` |

`scripts/sellers.json` lists the airlines' websites. Any other seller counts as an agency. If an
airline's own site is hidden, add its domain to `airline_direct`, or set
`FTP_AIRLINE_DIRECT=lufthansa.com,ana.co.jp` for one run. `FTP_AGENCIES=site.com=Name` marks a site as
an agency without editing the file.

</details>

## Browser tools

`hotel_verify.py` and `tripcom_value.py` use a browser, and so do the opt-in live paths
(`hotel_fares.py --verify`, `trip_planner.py --verify-hotels`, `hotel_watch.py --verify`).
None of them log in.

> [!WARNING]
> **Terms of use.** The terms of Booking.com and Agoda do not allow automated access, including AI
> assistants that use a browser, for commercial or personal use. The `robots.txt` file of Trip.com
> does not allow the search pages and the API that `tripcom_value.py`, `tripcom_flights.py` and
> `hotel_reviews.py` use. If you use these tools, the risk is yours. Use them only for your own trips,
> at a low rate. Do not run them from a scheduled job.

If you have Chrome, Chromium or Microsoft Edge, the tool starts it in a window that is off the
screen, with a separate profile. To see which browser it will use, run `python3 scripts/browser.py`.
A `hotel_verify.py` search takes about 65 to 75 seconds.

<details>
<summary><b>Choose the browser</b></summary>

<br>

The tool looks for a browser in this order:

1. The address in `FTP_CDP_URL`, for example `9222`.
2. [agent-browser](https://github.com/vercel-labs/agent-browser), if it is installed. It opens its
   own session in a window that is off the screen.
3. A browser that already listens on port 9222, 9223 or 9229. This can be a browser that you started,
   with your own profile and logins. The tools open, use and close their own tabs in it.
4. An installed Chrome, Chromium or Microsoft Edge. Its profile is in the temp folder, and the browser
   stays open for the next run.

Set `FTP_CDP_URL=off` to stop steps 3 and 4.

Do not use headless mode. In a test on 16 Dec 2026, Booking.com sent headless Chrome a page with no
hotels and no error. The tool prints a warning when the browser is headless.

`tripcom_value.py --photos` also needs [ffmpeg](https://ffmpeg.org/) on your `PATH`, or its full path
in `FFMPEG`.

</details>

## Known limits

- **Prices change quickly.** Check the price on the booking page before you pay.
- **The sources can change or block access at any time.** When one source fails, the output says so.
- **Each source has its own terms.** You are responsible for how you use this tool. Keep the request
  rate low and do not resell the data.

<details>
<summary><b>Hotel prices and matching</b></summary>

<br>

- **Hotels are matched by name.** Two sites can name the same hotel differently. Then the tool shows
  two lines and no comparison. Words that tell two hotels apart, such as "Express", "Airport" or
  "Hostel", must match. A hotel on one site only is not cross-checked, and the output says so.
- **Agoda's fee is an estimate.** In Las Vegas it matched Trip.com's resort fee to the cent on 13 of
  16 hotels. In Lisbon it was less exact, and the sites can count city tax differently.
- **Agoda's search list names no room,** so its offers show `room not named`. Open the booking page to
  compare rooms.
- **`--private` uses the hotel name** when a site does not give a room type. A hostel without a word
  such as "hostel" in its name can stay in the list.
- **Google Hotels has no public API.** `hotel_fares.py` and `trip_planner.py` read its results page.
  Adults and children's ages are now encoded in Google's `ts=` parameter (reversed 26 Dec 2026);
  rooms are not mapped (the UI has no rooms selector). Add `--verify` to use `hotel_verify.py` for room-level
  details and fees (needs a browser). When every try returns a page with no priced hotel
  (blocked, consent wall or load), it raises/reports an error instead of treating the silence as
  "no hotels".
- **`tripcom_value.py area` works best in Chinese cities.** In a test on 16 Dec 2026 it returned 16
  hotels for Wuhan and none for Lisbon.

</details>

<details>
<summary><b>Photos, reviews and the price watch</b></summary>

<br>

- **Hotel photos usually show the best room,** not the cheapest one. Use them to reject a hotel, not
  to prove that a room is good.
- **Guest photos and deal-breakers take about 40 seconds for each hotel.** `hotel_compare.py` checks
  at most 6 hotels, unless you add `--force`. Results are kept for 24 hours.
- **Deal-breakers are keyword matches.** Negated mentions ("not noisy", "no bugs") are ignored, but a
  word can still be counted in the wrong sense, so read the quotes.
- **Reviews come from Wego,** about 40 to 140 for each hotel. When Wego does not have the hotel, they
  come from Trip.com, and then only reviews rated 6/10 or lower count.
- **Reviews are matched by name and map position.** When a name is ambiguous, such as "ibis Lisboa",
  the tool shows no reviews and asks for the full name.
- **`hotel_watch.py` uses Trivago's cheapest price** (or Wego with `--wego`, or live sites with
  `--verify`). It can come from a different seller or room, and can leave out fees paid at the hotel.
  Compare the room and the cancellation terms before you rebook.
- **Hotelist allows 50 hotel lookups per day.** `hotel_compare.py` caches each lookup for 7 days.

</details>

<details>
<summary><b>Flights</b></summary>

<br>

- **Airline fares only means fewer results.** Kiwi.com and Skiplagged sell as agencies, so
  `best_fares.py` does not show their fares by default.
- **Google Flights has no public API.** The `fli` library reads an internal Google endpoint.
- **`flights` (the `fli` library) must stay at version 0.9.0.** Version 0.11 returns fewer results, for
  example 17 rows instead of 166 on one long-haul route, and cannot do multi-city searches. The tool
  prints a warning when another version is installed.
- **Some airline names in `fli` are out of date.** The tool corrects the ones it knows. Airline codes
  are always correct.
- **Wego totals with children are estimates.** Google prices children exactly.
- **A full search takes about 40 seconds,** because Wego collects prices from many sellers.
  `--wego-budget 20` uses the prices that arrive within 20 seconds. In a test, that missed fares that
  were up to 11 cheaper.
- **Wego allows about 10 new searches per minute and 500 per day.** Complete searches are cached for
  1 h (`wego.py --no-cache` bypasses the cache). Do not run one search per date or per airport in a loop.
- **The airline list has about 95 sites.** The tool also matches a seller's domain to the airline
  names in the search. An airline that it misses is hidden as an agency; add its domain or set
  `FTP_AIRLINE_DIRECT` for one run. Contributions are welcome.

</details>

## Tests

The tests run offline and do not call any live source. A separate weekly GitHub Actions
workflow (`live-canary.yml`, also runnable on demand) does one gentle live flight and hotel
search to flag site/markup drift.

```bash
cd scripts
python3 test_edge_cases.py
python3 test_best_fares.py
python3 test_settings_hotels.py
python3 test_gflink.py
python3 test_error_envelope.py
python3 test_hotel_fees.py
python3 test_parser_fixtures.py
python3 test_fuzz_parsers.py
```

<details>
<summary>Self-tests of single scripts</summary>

<br>

```bash
python3 browser.py --selftest
python3 hotel_compare.py --selftest
python3 hotel_reviews.py --selftest
python3 hotel_watch.py --selftest
python3 tripcom_value.py selftest
python3 tripcom_flights.py selftest
python3 doctor.py --selftest
```

</details>

## License

[MIT](LICENSE)
