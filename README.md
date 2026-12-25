# travelsleuth

Compare the same hotel across booking sites with the real total, fees included. Let an AI agent
judge hotels from their photos, guest photos and the problems that guests report. Watch a booked
hotel for a price drop. Flights come from the airlines' own fares. No API key and no account.

It is a skill for AI agents (a `SKILL.md` file plus Python scripts). The scripts also work as
normal command-line tools.
It installs as the `free-travel-pricing` skill.

## What it does

### 1. The same hotel on Booking.com, Agoda and Trip.com

`hotel_verify.py` opens each site in a browser, reads the live room prices for your dates, and
matches the same property across the sites. One line per hotel, with the other sites below it
(`↳`). Filters for private rooms (`--private`), guest score (`--min-score`), stars (`--stars`),
distance (`--max-km`) and free cancellation (`--free-cancel`) apply to every site.
`--amenities` applies to Booking.com only.

- **Fees made visible.** Trip.com lists each fee, such as a resort fee or a city tax, and the part
  that you pay at the hotel. The tool adds it to the Trip.com price. Agoda includes fees in its
  price, and the tool estimates the fee from Agoda's own numbers (`≈`, `est.`). Booking.com says
  "includes taxes and fees" but does not itemise them. `💵` marks a fee.
- **Same room or not.** Each `↳` line says `same room`, `room may differ` or `room not named`, so
  you do not compare a small room on one site with a large room on another.

![The same hotel on Booking.com, Agoda and Trip.com](assets/hotel-sites.png)

In this run, Secret Patio Lisbon cost EUR 131 on Agoda and EUR 160 on Trip.com, and EasyHotel
Lisbon cost EUR 231 on Trip.com and EUR 242 on Agoda. Trip.com's EUR 231 is EUR 207 paid online
plus a EUR 24 city tax paid at the hotel. Part of the Secret Patio gap can be city tax that the
two sites count differently: Agoda's estimated fee for it was EUR 27, Trip.com's city tax EUR 24.
The tool needs a browser (see
[Optional: browser tools](#optional-browser-tools)) and has a terms-of-use warning.

Fees matter most where hotels charge resort fees. In Las Vegas (same dates, 18 Dec 2026), Trip.com
asked USD 95 online for Circus Circus and USD 153 more at the hotel. Agoda's USD 234 included the
same USD 153 fee.

Correction: before 18 Dec 2026 the tool showed Trip.com prices without the fees paid at the
hotel (this README showed EUR 135 and EUR 207 above), and Agoda prices ignored `--adults` and
`--rooms`. Update to get the fixed version.

Correction: before 25 Dec 2026 `hotel_fares.py` and `trip_planner.py` printed Google's price per
night as the total for the stay, so a 3-night hotel looked three times cheaper than it was. Update
to get the fixed version. Old `--save` snapshots contain the wrong totals.

`best_hotels.py` does a similar merge without a browser, from Wego, Skiplagged and Trivago, with
whole-stay prices including tax.

### 2. Hotel photos, guest photos and deal-breakers for an AI agent

`hotel_compare.py` makes one image with a numbered photo, the price and the review score of each
hotel. With `--hotelist` it adds review ratings (cleanliness, newness, ambiance, amenities) and the
good and bad points that guests mention. An agent with vision opens the image and removes hotels
that look dated, dark or run-down before it recommends one. No browser is needed.

- `--guest-photos` adds up to 3 photos that guests attached to their reviews, under each hotel's
  own photo. Hotel photos usually show the best room. Guest photos are real photos by guests, but
  not always of a room.
- `--dealbreakers` reads each hotel's newest reviews and counts the problems that guests report:
  noise, smoke, bugs, dirt or smell, air conditioning, shower and water, staff, fees, safety,
  lifts, building work and wifi. `hotel_reviews.py` does the same for one hotel.

![Four Lisbon hotels: the hotel's photo, the guest-photo strip (blurred in this README), price and score](assets/compare-guest.png)

The guest photos are blurred in this README because they belong to the guests. The tool shows them
sharp.

![Six Lisbon hotels in one image: photo, price and review score](assets/compare.png)

The text output for the same search, for the agent to read:

```text
 1. EUR    279 stay  review 8.3 (4,321)  Smy Lisboa  |  2.7 km to Saint George's Castle
      Hotelist: cleanliness 9.2, newness 8.6, ambiance 8.8, amenities 8.2
      + 😊 Very nice and clean hotel | 🛏️ Super nice beds and pillows | 🧹 Daily fresh towels and tidy rooms
      - 🔊 Extremely loud outside noise
```

Deal-breakers for one hotel (real run, 18 Dec 2026, shortened):

```text
$ python scripts/hotel_reviews.py "Circus Circus" "Las Vegas"
  reviews read: 69 newest, 2025-09-26 to 2026-12-15, from Wego (booking.com 49, expedia.com 20)
  deal-breakers:
    ⚠ REPEATED dirt or smell: 12 (17.4%), newest 2026-12-15 (5/10): "... very old and not clean room."
    ⚠ REPEATED shower or water: 4 (5.8%), newest 2026-12-15 (5/10): "Leak in ceiling, no refrigerator, old room, resort fees"
      air conditioning: 3 (4.3%), newest 2026-12-15 (5/10): "AC is below the window, haven't seen that for long time."
```

A problem is `REPEATED` when at least 3 reviews and at least 5% of the reviews read mention it.
The counts are keyword matches in what guests disliked, so read the quotes before you drop a hotel.

### 3. Watch a booked hotel for a price drop

If your booking has free cancellation, a lower price later can save money. `hotel_watch.py`
checks the price of one hotel once per run, keeps a history, and alerts when the price falls
below what you paid. Run it from a scheduled job (cron) once or twice a day. It never books or
cancels.

```text
$ python scripts/hotel_watch.py "Smy Lisboa" Lisbon 2027-04-14 2027-04-17 --paid 300 --currency EUR --adults 2
HOTEL WATCH Smy Lisboa, Lisbon 2027-04-14..2027-04-17: EUR 238 for 2 adult(s), 1 room(s) via Hotel Site
[trivago, Smy Lisboa] (paid 300, -62) - ALERT: 62 (21%) below what you paid. May be another seller or
room, and may leave out hotel fees: check the same room and cancellation terms before you rebook.
```

Exit code 0 = no alert, 3 = alert, 2 = check failed or hotel not found (nothing is recorded).
`--currency` is required, so the price and what you paid are in the same currency. If the only
match has extra words in its name (for example "Circus Circus Manor Motor Lodge" for "Circus
Circus"), the watch stops and asks for the full name, or `--accept-name`. After the first check it
only prices the hotel name that it recorded.

### 4. Flights: airline fares only

`best_fares.py` asks Google Flights and Wego at the same time and merges the results by flight
number. By default it shows only fares that the airline sells itself.

![Airline-direct fares from Google Flights and Wego](assets/flights.png)

Why airline fares only: in a test on 12 Dec 2026, the cheapest result on three of four routes
came from a travel agency. One of these agencies has many public reports of a higher price after
payment. A fare from the airline is a price that you can trust, and you change or refund it with
the airline. `--agencies` adds agency fares (Kiwi.com, Skiplagged and agencies on Wego), each
labelled.

Other flight features:

- Return trips, children, cabin class, stops, airlines and time-of-day filters.
- `SELF-TRANSFER` warnings for connections on separate tickets.
- Bus and train trips that Wego lists as flights are removed (`--ground` keeps them).
- `--bags 1` adds the checked-bag fee per flight, and `--flex 3` finds the cheapest day within
  3 days. Both use Kiwi.com for information only.
- Split tickets through a hub (`split_tickets.py`), multi-city trips, and a fare watch.

## Install

Requires Python 3.10 or later (tested on 3.10, 3.11, 3.12, 3.13 and 3.14, on Windows 11 and
Ubuntu 26.04).

Use a virtual environment. Some Linux systems block `pip install` into the system Python, and
some ship without `pip` or `venv`.

```bash
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

With [uv](https://docs.astral.sh/uv/) instead:

```bash
uv venv .venv && uv pip install --python .venv -r requirements.txt
```

If `python3 -m venv` fails on Debian or Ubuntu, install the `python3-venv` package, or use uv.

Do not upgrade `flights` past 0.9.0. See [Known limits](#known-limits).

### Optional: `explore.py`

`explore.py` needs `flights` 0.11, so it runs from its own environment:

```bash
uv venv --python 3.13 ~/.venvs/fli-0.11
uv pip install --python ~/.venvs/fli-0.11 flights==0.11.1
```

The script finds `~/.venvs/fli-0.11` by itself. To use another path, set `FLI_NEW_PY` to that
environment's Python. Without it, `explore.py` says so and `discover.py` does the same job, more
slowly.

### Optional: browser tools

`hotel_verify.py` and `tripcom_value.py` read hotel pages in a real browser. They do not log in.
`hotel_reviews.py` and `hotel_compare.py --dealbreakers/--guest-photos` do not need a browser.
`hotel_verify.py` opens the three sites at the same time, in up to 6 tabs. A search takes about
65 to 75 seconds (Las Vegas and Lisbon, 18 Dec 2026). Results with a missing or near-empty site
are not cached, so the next run tries again.
`scripts/browser.py` finds a browser in this order:

1. The address in `FTP_CDP_URL`, for example `9222`.
2. [agent-browser](https://github.com/vercel-labs/agent-browser), if it is installed. The tool
   opens its own session in a window that is off the screen.
3. A browser that already listens on port 9222, 9223 or 9229. This can be a browser that you
   started, with your own profile and logins. The tools open, use and close their own tabs in it.
4. An installed Chrome, Chromium or Microsoft Edge. The tool starts it with its own profile in a
   window that is off the screen. It does not use your normal profile. The tool keeps this
   profile in the temp folder and leaves the browser open for the next run.

To see which browser the tool will use:

```bash
python3 scripts/browser.py
```

Use a browser with a window. Do not use headless mode. In a test on 16 Dec 2026, Booking.com
sent a page with no hotels to headless Chrome, and no error. The tool prints a warning when the
browser is headless.

Set `FTP_CDP_URL=off` to stop steps 3 and 4.

**Warning: terms of use.** The terms of Booking.com and Agoda do not allow automated access,
including AI assistants that use a browser, for commercial or personal use. The `robots.txt` file
of Trip.com does not allow the search pages and the API that `tripcom_value.py`,
`tripcom_flights.py` and `hotel_reviews.py` use (`hotel_reviews.py` makes 1 to 4 Trip.com requests
for each hotel). If you use these tools, the risk is yours. Use them only for your own
trips, at a low rate. Do not run them from a scheduled job.

`tripcom_value.py --photos` also needs [ffmpeg](https://ffmpeg.org/) on your `PATH`, or set
`FFMPEG` to its full path.

## Set your preferences

Prices use your currency and your home market. Set them once:

```bash
python3 scripts/settings.py init                # short questionnaire
python3 scripts/settings.py set currency EUR    # or set one value
python3 scripts/settings.py show                # see each value and its origin
```

The settings file is `~/.config/free-travel-pricing/settings.json`. To use a different file,
set `FTP_SETTINGS`.

The tool uses the first value it finds in this order:

1. a command-line flag, for example `--currency GBP`
2. an environment variable, for example `FTP_CURRENCY=GBP`
3. the settings file
4. the built-in default (USD, US, 1 adult, economy, airline fares only)

The questionnaire runs only in an interactive terminal. An AI agent or a scheduled job does not
see a prompt. It uses the defaults and prints one notice line. To stop the notice, save a
settings file or set `FTP_NO_SETUP=1`.

| Key | Meaning |
|---|---|
| `currency` | ISO 4217 code for all prices |
| `country` | Your own country (ISO 3166 alpha-2). It selects the market and booking sites. |
| `home_airport` | Optional IATA code |
| `adults`, `children`, `children_ages`, `rooms` | Your usual party |
| `cabin` | economy, premium, business or first |
| `direct_only` | `yes` (default): airline fares only. `no`: also travel agencies. |
| `max_stops`, `no_self_transfer`, `checked_bags` | Flight preferences |
| `min_review`, `min_stars`, `private_rooms` | Hotel preferences |
| `sources.<name>` | Turn a source on or off, for example `set sources.wego no` |

## Use

```bash
# The same hotel on Booking.com, Agoda and Trip.com (needs a browser)
python3 scripts/hotel_verify.py "Lisbon, Portugal" 2027-04-14 2027-04-17 --adults 2 --private --min-score 8

# Hotel photos, prices and review ratings in one image (no browser)
python3 scripts/hotel_compare.py Lisbon 2027-04-14 2027-04-17 --adults 2 --min-review 8 --hotelist

# The same, plus guest photos and deal-breakers (about 40 s for each hotel; at most 6 hotels
# unless you add --force; results are cached for 24 hours)
python3 scripts/hotel_compare.py Lisbon 2027-04-14 2027-04-17 --adults 2 --top 4 --dealbreakers --guest-photos

# Deal-breakers and guest photos for one hotel
python3 scripts/hotel_reviews.py "Circus Circus" "Las Vegas" --guest-photos

# Watch a booked hotel (cron-safe; exit 3 = alert)
python3 scripts/hotel_watch.py "Smy Lisboa" Lisbon 2027-04-14 2027-04-17 --paid 300 --currency EUR --adults 2 --cancel-by 2027-04-10

# Hotels from Wego, Skiplagged and Trivago, whole-stay totals, 3 cheapest checked room by room
python3 scripts/best_hotels.py Paris 2027-05-01 2027-05-04 --adults 2 --confirm 3

# Review ratings with good and bad points (Hotelist)
python3 scripts/hotelist.py search Lisbon --max-usd 150

# Flights, airline fares only
python3 scripts/best_fares.py JFK LHR 2027-03-10

# Return trip, 2 adults and 1 child; add travel agencies
python3 scripts/best_fares.py JFK LHR 2027-03-10 2027-03-17 --adults 2 --children 1 --agencies

# Cheapest day within 3 days of the date; checked-bag fee per flight
python3 scripts/best_fares.py JFK LHR 2027-03-10 --flex 3 --bags 1

# Checked-bag allowance for each fare (Trip.com)
python3 scripts/tripcom_flights.py LIS LHR 2027-04-17 --top 10

# Flight and hotel total for a whole trip (Google Flights and Google Hotels)
python3 scripts/trip_planner.py FRA Lisbon:LIS:2027-04-14:2027-04-17
```

Use `--help` on any script to see all options. Most scripts accept `--json` for machine-readable
output: then stdout holds the JSON only, and messages go to stderr.

City codes such as `LON`, `NYC`, `PAR` or `TYO` search all airports of the city.

Exit code 2 means that the input was wrong or that a search did not complete, not that there are no
flights or hotels. (`fare_watch.py` and `hotel_watch.py` also return 2 when they find no price.)
When `trip_planner.py` cannot price a flight or a hotel, it prints `TOTAL INCOMPLETE` with the
missing parts, and exits with 2.

## What the flags mean

| Flag | Meaning |
|---|---|
| `@booking`, `@agoda`, `@tripcom` | The site with the lowest price for this hotel. |
| `↳ agoda EUR 150` | The same hotel on another site, with that site's price. |
| `PRIV`, `DORM`, `?` | Private room, dorm bed, or room type not given by the site. |
| `⚠fewRev` | Fewer than 20 reviews. |
| `💵 EUR 24 of it due at the hotel` | The price includes this fee, and you pay it at the hotel. |
| `💵 incl. EUR 27 hotel fees` | The price includes this fee (resort fee or city tax). The site does not say when you pay it. |
| `same room` / `room may differ` / `room not named` | On a `↳` line: whether the other site sells the same room. |
| `⚠ REPEATED` | In deal-breakers: at least 3 reviews and 5% of the reviews read report this problem. |
| `SELF-TRANSFER` | Separate tickets. A missed connection is not protected. You collect and re-check bags. |
| `SELF-TRANSFER?` | Probably separate tickets (several airlines, not listed by Google). |
| `FROM HHN` | The flight leaves from a different airport than the one you asked for. |
| `(airline)` | The airline sells this fare on its own website. |
| `(agency)` | Only with `--agencies`. A travel agency sells this fare. Changes and refunds go through the agency. Read recent reviews of the agency before you buy. |
| `+tax` | Skiplagged hotel list price before tax. Use `--confirm` to get the price with tax. |
| `✓` | Hotel rooms were checked live, with tax. |

`scripts/sellers.json` lists airline websites. Any other seller counts as an agency and is hidden
by default. If an airline's own site is hidden, add its domain to `airline_direct`.

## Known limits

- **Prices change quickly.** A price is correct only at the time of the search. Check the price
  on the booking page before you pay.
- **Hotel matching uses the property name.** Two sites can name the same hotel differently. Then
  the tool shows two lines, and the `↳` comparison is missing for that hotel. A hotel on one
  site only is not cross-checked, and the output says so. Words that tell two hotels apart, such as
  "Express", "Airport" or "Hostel", must match.
- **`hotel_compare.py` shows one photo for each hotel.** The hotel or the site selects the photo.
  It is usually the best room, not the cheapest room. Use the photo to reject a hotel, not to
  prove that a room is good. Hotelist allows 50 hotel lookups per day.
- **Fees.** Trip.com lists each fee and when you pay it. Agoda includes fees in its price, and the
  tool calculates the fee from Agoda's own numbers. In Las Vegas this matched Trip.com's resort fee
  to the cent on 13 of 16 hotels. In Lisbon the Agoda figure is less exact. Booking.com says
  "includes taxes and fees" with no breakdown.
- **Same-room labels use room names.** Agoda's search list names no room, so its offers show
  `room not named`. Open the booking page to compare rooms.
- **Deal-breaker counts are keyword matches.** They can count a word in the wrong sense (for
  example "toiletries" under shower and water). Reviews come from Wego (Booking.com and Expedia
  reviews). When Wego does not have the hotel, they come from Trip.com, and then only reviews rated
  6/10 or lower count. Wego returns about 40 to 140 reviews for each hotel.
- **Reviews are matched to a hotel by name and map position.** When the name is ambiguous (for
  example "ibis Lisboa", which has four hotels), the tool shows no reviews and asks for the full
  name. When it could check the name only, it says `name only, position not
  checked`. Check that label before you trust the reviews.
- **`hotel_watch.py` uses Trivago's cheapest price.** It can come from a different seller or room
  than your booking, and Trivago does not say if it includes fees paid at the hotel. Check the same
  room and the cancellation terms before you cancel and rebook.
- **The `--private` filter of `hotel_verify.py` uses the hotel name** when a site does not give a
  room type. A hostel that does not use a word such as "hostel" in its name can stay in the list.
- **Airline fares only means fewer results.** Kiwi.com and Skiplagged sell as agencies, so they
  are not searched by default. Wego finds the airlines' own fares, including connections on
  separate tickets, which get a `SELF-TRANSFER` warning.
- **Google Flights has no public API.** The `fli` library reads an internal Google endpoint.
  Google can change or block it at any time. When Google fails, the other sources still answer
  and the output says so.
- **`fli` is fixed at version 0.9.0.** Version 0.11 returns fewer results (for example 17 rows
  instead of 166 on one long-haul route) and cannot do multi-city searches. Only `explore.py`
  uses 0.11, from a separate environment (see [Install](#install)). The tool prints a warning
  when another version is installed.
- **Some `fli` airline names are out of date** (Lufthansa is listed as "Lufthansa Cargo"). The
  tool corrects the ones it knows; airline codes are always correct.
- **Wego prices one figure per person.** Totals with children are estimates. Google prices
  children exactly.
- **A full flight search takes about 40 seconds**, because Wego collects prices from many
  sellers. Google alone takes a few seconds. Use `--no-wego` for a fast search, or
  `--wego-budget 20` to use the Wego prices that arrived within 20 seconds. Those rows are marked
  `wego partial`. In a test, a 20-second budget missed fares that were up to 11 cheaper, so the
  default is the full search.
- **Wego allows about 10 new searches per minute and 500 per day** (per user or IP address).
  Do not run one search per date or per airport in a loop.
- **The airline list is small** (39 airline websites). The tool also matches a seller's domain to
  the airline names in the same search. An airline site that is missed is hidden as an agency,
  which is the safe direction. Contributions are welcome.
- **Google Hotels has no public API.** `hotel_fares.py` and `trip_planner.py` read the Google
  Hotels results page. Google can change or block it. Google Hotels does not apply the number of
  adults: the prices are for its standard occupancy, and the output says so.
- **`tripcom_value.py area` works best in Chinese cities.** It finds hotels near a metro
  station. In a test on 16 Dec 2026 it returned 16 hotels for Wuhan and none for Lisbon.
- **Terms of use.** Each source has its own terms. You are responsible for how you use this
  tool. Keep the request rate low and do not resell the data. The browser tools have a
  [separate warning](#optional-browser-tools).

## Tests

The tests run offline. They do not call any live source.

```bash
cd scripts
python3 test_edge_cases.py
python3 test_best_fares.py
python3 test_settings_hotels.py
python3 test_gflink.py
python3 test_error_envelope.py
python3 test_hotel_fees.py
python3 browser.py --selftest
python3 hotel_compare.py --selftest
python3 hotel_reviews.py --selftest
python3 hotel_watch.py --selftest
python3 tripcom_value.py selftest
python3 tripcom_flights.py selftest
```

## License

MIT. See `LICENSE`.
