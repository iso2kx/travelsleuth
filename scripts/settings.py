#!/usr/bin/env python
"""settings.py - one place for the traveller's preferences (currency, country, party, filters).

Every script reads its defaults from here. Order of precedence:
    command-line flag  >  environment variable (FTP_<KEY>)  >  settings file  >  built-in default

Settings file: $FTP_SETTINGS, else ~/.config/travelsleuth/settings.json
(the file under the old name, ~/.config/free-travel-pricing/, is still read when only it exists).
Every environment variable starts with FTP_ (from the old name).

First run: when no settings file exists and the script runs in an interactive
terminal, a short questionnaire runs once and saves the answers. When it is not
interactive (an AI agent, a cron job), nothing blocks: built-in defaults apply
and ONE notice line on stderr says how to set them.

CLI:
    python settings.py init                 # questionnaire (re-run any time)
    python settings.py show                 # current values and where each came from
    python settings.py set currency EUR     # change one value
    python settings.py set country DE
    python settings.py set home_airport FRA
    python settings.py reset                # delete the file (back to defaults)
"""
import json
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import PY, InputError, check_party, run_cli  # noqa: E402

DEFAULTS = {
    # money and market
    "currency": "USD",          # ISO 4217 code for every price shown
    "country": "US",            # your OWN country (ISO 3166 alpha-2): picks the market prices
                                # and booking sites (Wego siteCode, Trivago country)
    "home_airport": "",         # IATA code used when a script needs an origin and none is given
    # party
    "adults": 1,
    "children": 0,
    "children_ages": [],        # needed by hotel searches when children > 0
    "rooms": 1,
    # flight preferences
    "cabin": "economy",         # economy | premium | business | first
    "max_stops": None,          # None = any
    "no_self_transfer": False,  # True = never show separate-ticket combos
    "direct_only": True,        # True = airline-direct fares only; False adds travel agencies (--agencies)
    "checked_bags": 0,          # >0 adds the bag fee per flight (Kiwi)
    # hotel preferences
    "min_review": 0.0,          # 0-10 guest score floor
    "min_stars": 0,
    "private_rooms": False,     # True = skip dorm beds, capsules and pods
    # sources (turn off any you do not want to call)
    "sources": {"google": True, "skiplagged": True, "wego": True, "kiwi": True, "trivago": True},
}

CHOICES = {"cabin": ("economy", "premium", "business", "first")}
RANGES = {"adults": (1, 30), "children": (0, 30), "rooms": (1, 30), "max_stops": (0, 9), "checked_bags": (0, 9),
          "min_review": (0, 10), "min_stars": (0, 5)}
_YES, _NO = ("1", "true", "yes", "y", "on"), ("0", "false", "no", "n", "off")
_cache = {}

APP = "travelsleuth"
OLD_APP = "free-travel-pricing"  # the name before Dec 2026: its files and folders still work
_KIND = {"config": (".config",), "state": (".local", "share"), "cache": (".cache",)}


def user_path(kind, *parts):
    """~/.config | ~/.local/share | ~/.cache (kind = config | state | cache) / travelsleuth / parts.

    When that path does not exist but the same path under the old name does, return the old
    one, so an existing settings file, watch history or cache keeps working after the rename."""
    base = os.path.join(os.path.expanduser("~"), *_KIND[kind])
    new, old = os.path.join(base, APP, *parts), os.path.join(base, OLD_APP, *parts)
    return old if not os.path.exists(new) and os.path.exists(old) else new


def path():
    return os.environ.get("FTP_SETTINGS") or user_path("config", "settings.json")


def _load_file():
    """The settings file as a dict, or None when there is none. Raises InputError when the file exists
    but cannot be read: treating it as missing would silently drop (and then overwrite) every setting."""
    p = path()
    try:
        with open(p, encoding="utf-8-sig") as f:  # -sig: Notepad and PowerShell can add a BOM
            data = json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        raise InputError(f"cannot read the settings file {p} ({e}). Fix it, or delete it with: "
                         "settings.py reset") from None
    if not isinstance(data, dict):
        raise InputError(f"the settings file {p} must hold a JSON object {{...}}. Fix it, or delete it "
                         "with: settings.py reset")
    return data


def _coerce(key, raw):
    """A flag / env / file value -> the checked, typed setting. Raises InputError (a ValueError)."""
    try:
        v = _typed(key, raw)
    except InputError:
        raise
    except (TypeError, ValueError):
        raise InputError(f"{key}: {raw!r} is not valid") from None
    lo_hi = RANGES.get(key)
    if lo_hi and v is not None and not (math.isfinite(v) and lo_hi[0] <= v <= lo_hi[1]):
        raise InputError(f"{key} must be between {lo_hi[0]} and {lo_hi[1]}, got {raw!r}")
    if key == "children_ages" and any(not 0 <= x <= 17 for x in v):
        raise InputError(f"children_ages must be between 0 and 17, got {raw!r}")
    return v


def _typed(key, raw):
    base = DEFAULTS.get(key)
    if raw is None or raw == "":
        return base if key not in ("max_stops",) else None
    if not isinstance(raw, str):  # typed values from the JSON file
        if isinstance(base, bool):
            if not isinstance(raw, bool):
                raise InputError(f"{key} must be true or false, got {raw!r}")
            return raw
        if isinstance(raw, bool) or (key in ("currency", "country", "home_airport", "cabin")):
            raise InputError(f"{key}: {raw!r} is not valid")
        if isinstance(base, list):
            return [int(x) for x in raw]
        if isinstance(base, float):
            return float(raw)
        if int(raw) != raw:
            raise InputError(f"{key} must be a whole number, got {raw!r}")
        return int(raw)
    if isinstance(raw, str):
        r = raw.strip()
        if key in ("currency", "country", "home_airport"):
            n = {"currency": 3, "country": 2, "home_airport": 3}[key]
            if not (len(r) == n and r.isascii() and r.isalpha()):
                raise InputError(f"{key} must be {n} letters (e.g. {'EUR' if n == 3 and key == 'currency' else 'DE' if n == 2 else 'FRA'})")
            return r.upper()
        if key == "max_stops":
            return None if r.lower() in ("", "any", "none") else int(r)
        if isinstance(base, bool):
            if r.lower() not in _YES + _NO:  # a typo must not quietly mean "no"
                raise InputError(f"{key} must be yes or no, got {raw!r}")
            return r.lower() in _YES
        if isinstance(base, int):
            return int(r)
        if isinstance(base, float):
            return float(r)
        if isinstance(base, list):
            return [int(x) for x in r.replace(" ", "").split(",") if x]
        if key == "cabin" and r.lower() not in CHOICES["cabin"]:
            raise InputError(f"cabin must be one of {', '.join(CHOICES['cabin'])}")
        return r.lower() if key == "cabin" else r


class _Abort(Exception):
    """Input ended before the questionnaire finished: save nothing."""


def interactive():
    """True only for a real terminal on both stdin and stdout.

    isatty() alone is not enough on Windows: the NUL device reports True, so `script > NUL`
    (a common scheduler pattern) would start the questionnaire. Check for a real console handle.
    CI / FTP_NO_SETUP always count as non-interactive."""
    if os.environ.get("FTP_NO_SETUP") or os.environ.get("CI"):
        return False
    for stream in (sys.stdin, sys.stdout):
        try:
            if not stream or not stream.isatty():
                return False
            if os.name == "nt":
                import ctypes
                import msvcrt
                mode = ctypes.c_uint32()
                handle = msvcrt.get_osfhandle(stream.fileno())
                if not ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                    return False
        except (AttributeError, OSError, ValueError):
            return False
    return True


def load(quiet=False):
    """Merged settings dict. Runs the first-run questionnaire once if interactive."""
    if "s" in _cache:
        return _cache["s"]
    warn = False
    try:
        data = _load_file()
    except InputError as e:
        print(f"WARNING: {e}. Using defaults for this run.", file=sys.stderr)
        data = {}
    if data is None and not os.environ.get("FTP_NO_SETUP"):
        if interactive():
            try:
                data = wizard()
            except (_Abort, KeyboardInterrupt):
                print("\nsetup cancelled; nothing saved (using defaults this run)", file=sys.stderr)
                data, warn = None, not quiet
        elif not quiet:
            warn = True
    if data and "trusted_only" in data and "direct_only" not in data:  # older settings file
        data = {**data, "direct_only": data["trusted_only"]}
    s = json.loads(json.dumps(DEFAULTS))
    src = {k: "default" for k in DEFAULTS}
    for k, v in (data or {}).items():
        if k not in s:
            continue
        try:
            if k == "sources":
                if not isinstance(v, dict):
                    raise InputError(f"sources must be an object, got {v!r}")
                s[k] = {**s[k], **{n: _coerce("direct_only", on) for n, on in v.items() if n in s[k]}}
            else:
                s[k] = _coerce(k, v)
            src[k] = "file"
        except InputError as e:
            print(f"WARNING: settings file {path()}: {e}. Using the default for it.", file=sys.stderr)
    for k in DEFAULTS:
        env = os.environ.get("FTP_" + k.upper())
        if env is not None and env.strip() and not isinstance(DEFAULTS[k], dict):  # empty = not set
            try:
                s[k] = _coerce(k, env)
            except InputError as e:
                raise InputError(f"environment variable FTP_{k.upper()}: {e}") from None
            src[k] = "env"
    # FTP_SITE: older alias for FTP_COUNTRY
    if os.environ.get("FTP_SITE") and src["country"] != "env":
        s["country"], src["country"] = _coerce("country", os.environ["FTP_SITE"]), "env"
    s["_source"] = src
    if warn:
        print(f"travelsleuth: no settings file; using {s['currency']}, country {s['country']}, "
              f"{s['adults']} adult(s), {s['cabin']}. Save yours once: {PY} scripts/settings.py init "
              "(or settings.py set currency EUR).", file=sys.stderr)
    _cache["s"] = s
    return s


def get(key, default=None):
    v = load().get(key)
    return default if v is None and default is not None else v


def cur(currency=None):
    """The currency to use: the one given, else the user's setting, else USD. Always upper-case.
    A malformed code raises InputError instead of quietly pricing in another currency."""
    if (currency or "").strip():
        return _coerce("currency", currency)
    return (load(quiet=True).get("currency") or "USD").upper()


def fill_party(a):
    """Fill an argparse namespace's adults / children / rooms / cabin that were left as None from the settings,
    so every script prices the same party as best_fares.py, and check them. Returns the namespace."""
    s = None
    for key in ("adults", "children", "rooms", "cabin"):
        if hasattr(a, key) and getattr(a, key) is None:
            s = s or load()
            setattr(a, key, s.get(key, DEFAULTS[key]))
    if hasattr(a, "adults"):
        check_party(a.adults, getattr(a, "children", 0) or 0)
    return a


def source_on(name):
    """Whether a source may be queried: source_policy (env override + config)."""
    from source_policy import enabled
    return bool(enabled(name))


def save(data):
    p = path()
    os.makedirs(os.path.dirname(os.path.abspath(p)), exist_ok=True)
    clean = {k: v for k, v in data.items() if k in DEFAULTS}
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        json.dump(clean, f, indent=2)
    os.replace(p + ".tmp", p)
    _cache.pop("s", None)
    return p


def _ask(prompt, key, current):
    if current is None:
        shown = "any"
    elif isinstance(current, bool):
        shown = "yes" if current else "no"
    elif isinstance(current, list):
        shown = ",".join(map(str, current))
    else:
        shown = current
    while True:
        try:
            raw = input(f"  {prompt} [{shown}]: ").strip()
        except EOFError:
            raise _Abort() from None
        if not raw:
            return current
        try:
            return _coerce(key, raw)
        except ValueError as e:
            print(f"    {e}")


def wizard():
    """Interactive first-run setup. Returns the saved dict."""
    cur = _load_file() or {}
    s = {**json.loads(json.dumps(DEFAULTS)), **cur}
    print("travelsleuth setup (Enter keeps the value in brackets; change later with settings.py)")
    s["currency"] = _ask("Currency for prices (e.g. USD, EUR, GBP, SGD, INR)", "currency", s["currency"])
    s["country"] = _ask("Your own country code - sets the market and booking sites (e.g. US, GB, DE, SG, IN)",
                        "country", s["country"])
    s["home_airport"] = _ask("Home airport IATA code (optional, e.g. JFK, LHR)", "home_airport", s["home_airport"])
    s["adults"] = _ask("Adults who usually travel", "adults", s["adults"])
    s["children"] = _ask("Children (2-17) who usually travel", "children", s["children"])
    if s["children"]:
        s["children_ages"] = _ask("Children's ages, comma-separated (hotels need them)", "children_ages",
                                  s["children_ages"])
    s["cabin"] = _ask("Cabin: economy, premium, business or first", "cabin", s["cabin"])
    s["no_self_transfer"] = _ask("Hide separate-ticket (self-transfer) combos? yes/no", "no_self_transfer",
                                 s["no_self_transfer"])
    s["direct_only"] = _ask("Show only fares sold by the airline itself (recommended; no = add travel agencies)? yes/no",
                            "direct_only", s["direct_only"])
    s["checked_bags"] = _ask("Checked bags per adult to price in (0 = none)", "checked_bags", s["checked_bags"])
    s["min_review"] = _ask("Hotels: lowest guest score to show, 0-10", "min_review", s["min_review"])
    s["private_rooms"] = _ask("Hotels: skip dorm beds and capsules? yes/no", "private_rooms", s["private_rooms"])
    p = save(s)
    print(f"Saved to {p}")
    return s


def _main(argv):
    cmd = argv[0] if argv else "show"
    if cmd in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    if cmd == "init":
        if not interactive():
            print("init needs an interactive terminal. Use: settings.py set <key> <value>"); return 2
        try:
            wizard()
        except (_Abort, KeyboardInterrupt):
            print("\nsetup cancelled; nothing saved"); return 1
        return 0
    if cmd == "set" and len(argv) >= 3:
        key, val = argv[1], " ".join(argv[2:])
        data = _load_file() or {}
        if key.startswith("sources."):
            name = key.split(".", 1)[1]
            if name not in DEFAULTS["sources"]:
                raise InputError(f"unknown source {name!r}; sources: {', '.join(DEFAULTS['sources'])}")
            data.setdefault("sources", dict(DEFAULTS["sources"]))[name] = _coerce("no_self_transfer", val)
        elif key in DEFAULTS and key != "sources":
            data[key] = _coerce(key, val)
        else:
            print(f"unknown key {key!r}; keys: {', '.join(DEFAULTS)}"); return 2
        print(f"{key} = {data.get(key, data.get('sources'))}  ->  {save(data)}"); return 0
    if cmd == "reset":
        try:
            os.remove(path()); print(f"removed {path()}")
        except OSError:
            print("no settings file")
        return 0
    if cmd == "show":
        os.environ["FTP_NO_SETUP"] = "1"
        s = load(quiet=True)
        old = OLD_APP in path() and not os.environ.get("FTP_SETTINGS")
        print(f"settings file: {path()} ({'exists' if os.path.exists(path()) else 'not created yet'}"
              f"{'; old location, still read' if old else ''})")
        for k in DEFAULTS:
            print(f"  {k:17} = {json.dumps(s[k]):40} ({s['_source'][k]})")
        return 0
    print(__doc__); return 2


if __name__ == "__main__":
    raise SystemExit(run_cli(_main))
