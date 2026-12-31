#!/usr/bin/env python
"""_common.py — shared helpers for the travelsleuth scripts.

Provides:
  - PYTHONPATH defence (drop foreign venv paths that shadow this interpreter's packages)
  - a tiny on-disk cache (cache_get / cache_set) keyed by an arbitrary tuple, with TTL
  - currency helpers (normalize_currency, fx_note) so multi-source output never mixes currencies
  - input checks (InputError, check_dates, check_party, airports) and run_cli(), so a typo or a
    network failure prints one clear line and exits 2 instead of a traceback
  - parse_amount(): the ONE price-text parser ("1.033,50 €", "1'033", "US$1,033.50")
"""
import warnings
import os
import sys
import json
import time
import random
import hashlib
import threading
import re
import unicodedata
import functools
from datetime import date, timedelta


# ---- output encoding --------------------------------------------------------
def utf8_stdio():
    """Make stdout/stderr able to print what the scripts print (arrows, currency signs, hotel names).

    On Windows with Python < 3.15, output that is piped or redirected uses the ANSI code page
    (cp1252), and the first "⚠️" or "→" raised UnicodeEncodeError: an AI agent, which always reads
    through a pipe, got a traceback instead of prices. PYTHONIOENCODING, when set, is respected."""
    for s in (sys.stdout, sys.stderr):
        try:
            if (s.encoding or "").lower().replace("-", "") == "utf8":
                continue
            if os.environ.get("PYTHONIOENCODING"):
                s.reconfigure(errors="replace")
            else:
                s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):  # replaced stream (tests, notebooks) or closed
            pass


utf8_stdio()


# ---- input checks -----------------------------------------------------------
class InputError(ValueError):
    """The user's input is wrong (bad date, unknown code...). run_cli() prints it without a traceback."""


def _today():
    return date.today()


def _date(s, what):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(s or "")):
        raise InputError(f"{what} must be YYYY-MM-DD, got {s!r}")
    try:
        return date.fromisoformat(s)
    except ValueError:
        raise InputError(f"{what} {s!r} is not a real calendar date") from None


def check_dates(start, end=None, *, hotel=False):
    """Validate a departure/return or a check-in/check-out pair. Raises InputError; returns nights or None.

    One day of slack on "in the past": it can still be yesterday at the place the trip starts."""
    a, b = ("check-in", "check-out") if hotel else ("departure date", "return date")
    d0 = _date(start, a)
    if d0 < _today() - timedelta(days=1):
        raise InputError(f"{a} {start} is in the past")
    if end is None and not hotel:
        return None
    d1 = _date(end, b)
    if d1 < d0 or (hotel and d1 == d0):
        raise InputError(f"{b} {end} must be after {a} {start}")
    return (d1 - d0).days


def check_party(adults, children=0, rooms=None):
    """At least 1 adult, no negative children, and an adult for every room."""
    if adults is None or adults < 1:
        raise InputError(f"adults must be 1 or more, got {adults}")
    if children is not None and children < 0:
        raise InputError(f"children must be 0 or more, got {children}")
    if rooms is not None and not 1 <= rooms <= adults:
        raise InputError(f"rooms must be between 1 and the number of adults ({adults}), got {rooms}")


# City codes that travellers type but that are not airports. Google (fli) rejects them, and "SAO" is a
# small airfield in fli's list, so they are expanded to the city's airports.
METRO = {
    "LON": "LHR,LGW,STN,LTN,LCY,SEN", "NYC": "JFK,EWR,LGA", "PAR": "CDG,ORY,BVA", "TYO": "NRT,HND",
    "OSA": "KIX,ITM,UKB", "MIL": "MXP,LIN,BGY", "ROM": "FCO,CIA", "CHI": "ORD,MDW", "WAS": "IAD,DCA,BWI",
    "SEL": "ICN,GMP", "BJS": "PEK,PKX", "STO": "ARN,BMA,NYO", "BUE": "EZE,AEP", "RIO": "GIG,SDU",
    "SAO": "GRU,CGH,VCP", "YTO": "YYZ,YTZ", "YMQ": "YUL", "JKT": "CGK,HLP", "MOW": "SVO,DME,VKO",
    "TCI": "TFN,TFS", "REK": "KEF,RKV",
}


def airports(spec):
    """'lhr, LGW' -> ['LHR', 'LGW']; 'LON' -> London's airports. Raises InputError on a malformed code."""
    out = []
    for c in str(spec or "").upper().split(","):
        c = c.strip()
        if not c:
            continue
        if not re.fullmatch(r"[A-Z]{3}", c):
            raise InputError(f"airport codes have 3 letters (e.g. LHR), got {c!r}")
        out += [x for x in METRO.get(c, c).split(",") if x not in out]
    if not out:
        raise InputError("an airport code is required (e.g. LHR)")
    return out


# What the user types to run Python: a Windows computer and a virtual environment have `python`, and only
# some of them `python3`.
PY = "python" if os.name == "nt" or sys.prefix != sys.base_prefix else "python3"
INSTALL = f"{PY} -m pip install -r requirements.txt"


def require(*modules):
    """Call before the imports of a script that cannot run without these packages: the script then stops
    with one line and exit code 2, also for --help. An importing script gets a ModuleNotFoundError."""
    import importlib.util
    missing = [m for m in modules if importlib.util.find_spec(m) is None]
    if missing:
        text = f"missing Python package: {', '.join(missing)}. Run: {INSTALL}"
        if sys._getframe(1).f_globals.get("__name__") == "__main__":
            print(f"error: {text}", file=sys.stderr)
            raise SystemExit(2)
        raise ModuleNotFoundError(text)


def run_cli(main, argv=None):
    """Run a script's main(argv). Wrong input, a network failure or a source error prints one line on
    stderr and exits 2. Anything else is a bug and keeps its traceback."""
    try:
        return main(sys.argv[1:] if argv is None else argv)
    except InputError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except ModuleNotFoundError as e:
        print(f"error: {e}" + ("" if INSTALL in str(e) else f". Run: {INSTALL}"), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:  # `script | head`: the reader left
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        except (OSError, ValueError, AttributeError):
            pass
        return 1
    except (OSError, RuntimeError) as e:  # URLError, timeouts, McpError, SkiplaggedError, NoBrowser...
        print(f"FAILED: {type(e).__name__}: {e}"[:600], file=sys.stderr)
        return 2


# In Europe, Google shows a cookie question before its pages. This cookie is the answer "Reject all" (the value is
# from NewPipe's YoutubeParsingHelper). Not tested from a European address.
GOOGLE_NO_CONSENT = ("SOCS", "CAE=")


# ---- text helpers -----------------------------------------------------------
_CONTROL = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


def clean(v):
    """Website data without control characters: in a hotel name or a review they could move the terminal's
    cursor, change what it shows, or turn text round. Works on str, list and dict."""
    if isinstance(v, str):
        return _CONTROL.sub("", v)
    if isinstance(v, list):
        return [clean(x) for x in v]
    if isinstance(v, dict):
        return {k: clean(x) for k, x in v.items()}
    return v


def fold(s):
    """Lower case without accents ('Hôtel Méridien' -> 'hotel meridien'). Cached: hotel/flight name
    matching folds the same handful of names thousands of times."""
    return _fold_cached(str(s or ""))


@functools.lru_cache(maxsize=8192)
def _fold_cached(s):
    s = unicodedata.normalize("NFKD", s)
    return "".join(ch for ch in s if not unicodedata.combining(ch)).lower()


_THREE_DECIMALS = {"KWD", "BHD", "OMR", "JOD", "TND", "LYD", "IQD"}


def parse_amount(s, currency=None):
    """Price text -> float, for '1,033', '1,033.50', European '1.033' / '1.033,50', Swiss "1'033" and
    '2 345 kr'. None when there is no number. `currency` matters only for currencies with three
    decimals: '12.345' is 12.345 in KWD and 12345 elsewhere.

    A space is only a thousands separator between proper 3-digit groups: '2 345 kr' is 2345, while
    '42 38% less than usual' is 42, never 4238 (two separate numbers in one string)."""
    m = re.search(r"\d(?:[\d.,'\u2019]|[\s\u00a0\u202f](?=\d{3}(?!\d)))*", str(s or ""))
    if not m:
        return None
    t = re.sub(r"['\u2019\s\u00a0\u202f]", "", m.group(0)).rstrip(".,")
    if "," in t and "." in t:  # the later separator is the decimal one
        t = t.replace(".", "").replace(",", ".") if t.rfind(",") > t.rfind(".") else t.replace(",", "")
    elif "," in t:
        # '12,5' and a leading-zero '0,500' are decimals; '1,033' and '1,234,567' are thousands
        t = (t.replace(",", ".") if re.fullmatch(r"(?:\d+,\d{1,2}|0+,\d{3})", t)
             else t.replace(",", ""))
    elif t.count(".") > 1 or (re.fullmatch(r"[1-9]\d{0,2}\.\d{3}", t)
                              and (currency or "").upper() not in _THREE_DECIMALS):
        t = t.replace(".", "")  # 1.033 = one thousand thirty-three
    try:
        return float(t)
    except ValueError:
        return None


# ---- rate-limit hardening ---------------------------------------------------
# Google's internal flight endpoint silently returns 0 results / price=None when
# you fire queries too fast (verified: 3/6 rapid one-offs came back empty Jun 2026).
# Two defences, both used by fares() and any batch loop (discover, hub sweep):
#   1. throttle()  — a process-wide minimum gap between live API hits, so even
#      independent calls in a tight loop self-pace without each caller sleeping.
#   2. backoff()   — jittered exponential sleep for the retry loop, so N parallel
#      workers don't retry in lockstep (thundering herd) and re-trip the limiter.

# Adaptive pacing: start at a modest gap and widen it when the source answers empty/faulted,
# relax it back towards the base once requests succeed again. FTP_MIN_GAP_S sets the base
# (and can be used to restore the old fixed 3.5 s behaviour when needed).
#
# Pacing is per bucket (`name`): the default bucket is the Google-facing gap (fli + the
# Google page/hotels fetchers), and every other host gets its own bucket keyed by hostname
# from transport.pace_key(url). One mechanism, one place to change a rate policy.
try:
    _BASE_GAP_S = max(0.0, float(os.environ.get("FTP_MIN_GAP_S") or 1.2))
except ValueError:
    _BASE_GAP_S = 1.2
_MAX_GAP_S = 8.0
_MIN_GAP_S = _BASE_GAP_S  # kept for callers that read the old constant


class Pacer:
    """One pacing bucket: a minimum gap between live hits, widened on faults."""

    def __init__(self, base):
        self.base = base
        self.gap = base
        self.last = float("-inf")   # monotonic timestamp of the last live hit
        self.lock = threading.Lock()

    def wait(self, min_gap=None):
        gap = self.gap if min_gap is None else float(min_gap)
        with self.lock:  # parallel callers queue up instead of firing together
            wait = gap - (time.monotonic() - self.last)
            if wait > 0:
                time.sleep(wait)
            self.last = time.monotonic()

    def fault(self):
        """The source answered empty/faulted: widen the gap so the next calls slow down."""
        with self.lock:
            self.gap = min(_MAX_GAP_S, max(self.gap * 1.5, _BASE_GAP_S) + 0.5)

    def ok(self):
        """The source answered with data: relax the gap back towards the base."""
        with self.lock:
            g = self.gap * 0.95
            self.gap = _BASE_GAP_S if g <= _BASE_GAP_S + 0.05 else g


_PACERS = {}
_PACERS_LOCK = threading.Lock()


def pacer(name=None):
    """The pacing bucket for `name` (None -> the default, Google-facing bucket)."""
    key = name or "default"
    with _PACERS_LOCK:
        p = _PACERS.get(key)
        if p is None:
            p = _PACERS[key] = Pacer(_BASE_GAP_S)
        return p


def throttle(min_gap=None, name=None):
    """Block until at least `min_gap` (else this bucket's adaptive gap) seconds have passed since
    the last live hit. Call immediately BEFORE a live fetch, not on cache hits. Override the
    starting gap globally via the FTP_MIN_GAP_S env var."""
    pacer(name).wait(min_gap)


def pace_fault(name=None):
    """A live request came back empty or faulted: widen that bucket's gap (cap _MAX_GAP_S)."""
    pacer(name).fault()


def pace_ok(name=None):
    """A live request answered with data: relax that bucket's gap towards the base."""
    pacer(name).ok()


def backoff(attempt, *, base=4.0, cap=30.0, jitter=0.4):
    """Sleep for a jittered exponential interval before retry `attempt` (0-indexed).
    base*2**attempt capped at `cap`, then +/- `jitter` fraction of random spread so
    concurrent workers desync. Returns the seconds slept (for logging/tests)."""
    raw = min(cap, base * (2 ** max(0, attempt)))
    delta = raw * jitter
    secs = max(0.0, raw + random.uniform(-delta, delta))
    time.sleep(secs)
    return secs


# ---- Google HTTP-200 ErrorResponse envelope detection -----------------------
# Google's GetShoppingResults sometimes answers a VALID request with HTTP 200
# whose wrb.fr row carries no data payload but a typed gRPC error:
#     [["wrb.fr",null,null,null,null,[13,null,
#       [["type.googleapis.com/travel.frontend.flights.ErrorResponse", ...]]]]]
# Because the HTTP status is 200, fli's retry never fires and its wire parser
# drops the row (row[2] isn't a str) -> search() returns None -> "No fares".
# That makes a TRANSIENT Google fault indistinguishable from a genuinely empty
# route, which silently produces WRONG travel advice ("this route has no
# flights" when it does). Upstream fix exists (punitarani/fli PR #201) but has
# been unmerged since 2026-06-15 and PyPI is still on 0.9.0, so we detect it
# ourselves by wrapping fli's wire parser. Verified against installed 0.9.0.

_ERR_MARKER = "travel.frontend.flights.ErrorResponse"

# ---- fli version pin ---------------------------------------------------------
# The engine is PINNED to fli 0.9.0 (checked 2026-12-11 against 0.11.1):
#  * 0.11 replaced the GetShoppingResults RPC with the public results page:
#    one long-haul route returned 17 rows vs 166 on 0.9.0, another 12 vs 60+, so the deep
#    buried budget fares this skill exists for are gone;
#  * 0.11 refuses multi-city outright (SearchUnsupportedError), which would
#    break multicity_prices.py;
#  * parse_first_wrb_payload (our error-envelope hook below) is no longer used.
# Explore (fli 0.11) runs from its own venv via explore.py; per-flight links
# are ported in gflink.py. Never `pip install -U flights` into this python.
FLI_PINNED = "0.9.0"


def check_fli_version():
    """Warn (stderr, once) when the installed fli is not the pinned version."""
    try:
        from importlib.metadata import version
        v = version("flights")
    except Exception:
        return None
    if v != FLI_PINNED:
        print(f"WARNING: fli {v} installed, engine pinned to {FLI_PINNED}. 0.11+ reads Google's thin "
              f"results page (fewer, dearer rows) and drops multi-city. Restore with: "
              f"{PY} -m pip install flights=={FLI_PINNED}  (README.md, Known limits)",
              file=sys.stderr)
    return v

# Canonical gRPC status codes. Transient -> worth retrying; the rest are
# request errors that will fail identically forever, so fail fast instead of
# hammering Google with a request it will always reject.
_GRPC_TRANSIENT = {1: "CANCELLED", 2: "UNKNOWN", 4: "DEADLINE_EXCEEDED",
                   8: "RESOURCE_EXHAUSTED", 10: "ABORTED", 13: "INTERNAL",
                   14: "UNAVAILABLE"}
_GRPC_NAMES = {3: "INVALID_ARGUMENT", 5: "NOT_FOUND", 7: "PERMISSION_DENIED",
               16: "UNAUTHENTICATED", **_GRPC_TRANSIENT}


from provider_api import ProviderError  # noqa: E402


class SearchBackendError(ProviderError):
    """Google returned a gRPC error envelope behind HTTP 200.

    `code` is the canonical gRPC status; `retryable` says whether backing off
    and retrying is worthwhile. Distinct from an empty result, which means the
    route genuinely has no flights.
    """

    def __init__(self, code, body_len=0):
        self.code = code
        self.name = _GRPC_NAMES.get(code, "UNKNOWN_%s" % code)
        super().__init__(
            "google",
            "Google returned gRPC %s (%s) behind HTTP 200 [%d bytes] — "
            "transient backend error, NOT an empty route."
            % (code, self.name, body_len),
            retryable=code in _GRPC_TRANSIENT)


class SearchUnavailable(SearchBackendError):
    """The search did not complete (offline, HTTP error, unreadable answer). Like its parent, it means
    "unknown", never "this route has no flights"."""

    def __init__(self, exc):
        self.code, self.name = "none", type(exc).__name__
        ProviderError.__init__(self, "google",
                               f"Google search did not complete ({type(exc).__name__}: {str(exc)[:160]}). "
                               "NOT an empty route.", retryable=True)


def _wrb_error_code(body):
    """Return the gRPC status code if `body` is an error envelope, else None.

    Google emits at least TWO shapes for the same fault (both HTTP 200):
      1. verbose - carries a typed ErrorResponse payload (documented in fli PR #201):
         [["wrb.fr",null,null,null,null,[13,null,[["...ErrorResponse",...]]]]]
      2. bare    - just the status array, no marker (observed live 2026-07-28, 94 bytes):
         [["wrb.fr",null,null,null,null,[13]],["di",43],["af.httprm",...]]
    Detection therefore keys on the STRUCTURE (a wrb.fr row whose data slot is
    null and which carries a trailing status array), not on the marker string -
    matching only the marker misses shape 2 entirely.
    """
    if isinstance(body, bytes):
        try:
            body = body.decode("utf-8", "replace")
        except Exception:
            return None
    if not isinstance(body, str) or "wrb.fr" not in body:
        return None
    # Both shapes: "wrb.fr" followed by exactly 4 nulls then [<code>...
    m = re.search(r'"wrb\.fr"\s*(?:,\s*null){4}\s*,\s*\[\s*(\d+)', body)
    if m:
        return int(m.group(1))
    if _ERR_MARKER in body:
        return -1  # marker present but code unparsed - still an error, not empty
    return None


def install_fli_error_detection():
    """Wrap fli's wire parser so the HTTP-200 error envelope raises instead of
    silently decoding to None. Idempotent; safe if fli isn't importable.
    Also turns off fli's own 3 tries of 60 s for each request: fares() decides what is asked again, and an
    HTTP 429 is not."""
    check_fli_version()
    os.environ.setdefault("FLI_TIMEOUT", "30")
    try:
        from fli.search import flights as _f
    except Exception:
        return False
    if getattr(_f, "_ftp_error_detection", False):
        return True
    _orig = _f.parse_first_wrb_payload

    def _wrapped(body):
        code = _wrb_error_code(body)
        if code is not None:
            raise SearchBackendError(code, len(body) if body else 0)
        return _orig(body)

    _f.parse_first_wrb_payload = _wrapped
    try:
        from fli.search import client as _c
        from tenacity import stop_after_attempt
        _c.Client.post.retry.stop = stop_after_attempt(1)
        _c.REQUEST_TIMEOUT = min(_c.REQUEST_TIMEOUT, float(os.environ["FLI_TIMEOUT"]))
    except (ImportError, AttributeError, ValueError):
        pass  # another fli version: its own retries stay
    _f._ftp_error_detection = True
    return True


# ---- PYTHONPATH defence (import this FIRST in every script) -----------------
# PYTHONPATH entries containing one of these markers are dropped unless they belong to the running
# interpreter. Override with FTP_FOREIGN_PATH_MARKERS=a,b (empty = drop nothing).
_FOREIGN_DEFAULT = ""  # e.g. "some-agent/venv" to drop a parent process's venv from PYTHONPATH


# Python 3.15 warns that a later version will drop "+" and "/" in URL-safe Base64. fli 0.9.0 decodes Google's
# currency token that way. The result is still correct; fli must change this before that later version.
warnings.filterwarnings("ignore", message="invalid character .* in URL-safe Base64", category=FutureWarning,
                        module=r"fli\.")


def fix_path():
    """Remove foreign venv paths that shadow the running interpreter's own
    packages — but ONLY when they don't belong to the interpreter in use.

    Why: a parent process (an agent runtime, an IDE) can export a PYTHONPATH that points at its
    own venv. Packages compiled for that venv's Python then shadow this interpreter's packages
    (e.g. "No module named 'pydantic_core._pydantic_core'"). A path is kept when it belongs to
    the running interpreter (checked via sysconfig), so running FROM that venv still works.
    """
    if not os.environ.get("PYTHONPATH"):
        return

    def _norm(p):
        return os.path.normcase(os.path.abspath(p)).replace("\\", "/")

    # Every directory that legitimately belongs to THIS interpreter.
    own = set()
    try:
        import sysconfig
        for key in ("purelib", "platlib", "scripts", "data"):
            try:
                own.add(_norm(sysconfig.get_path(key)))
            except Exception:
                pass
    except Exception:
        pass
    own.add(_norm(os.path.dirname(os.path.dirname(sys.executable))))

    markers = [m for m in os.environ.get("FTP_FOREIGN_PATH_MARKERS", _FOREIGN_DEFAULT).split(",") if m]
    if not markers:
        return
    for p in list(sys.path):
        if not any(m in p.replace("\\", "/") for m in markers):
            continue
        np = _norm(p)
        # Keep it if the running interpreter actually lives there.
        if any(np == o or np.startswith(o + "/") or o.startswith(np + "/") for o in own):
            continue
        try:
            sys.path.remove(p)
        except ValueError:
            pass


# ---- tiny on-disk cache ----------------------------------------------------
# In the user's own folder: on Linux the temp folder is shared, and another user could put false prices there.
CACHE_DIR = os.path.join(os.path.expanduser("~"), ".cache", "travelsleuth", "responses")
_KEEP_DAYS = 31  # the longest time for which a caller asks (hotel positions) is 30 days
DEFAULT_TTL = 3600  # 1 hour — fares/rates drift, but iterative planning is bursty


def _key_path(key):
    h = hashlib.sha1(json.dumps(key, sort_keys=True, default=str).encode()).hexdigest()[:20]
    return os.path.join(CACHE_DIR, h + ".json")


def cache_get(key, ttl=DEFAULT_TTL):
    """Return cached value for `key` if present and younger than `ttl` seconds, else None.
    Set ttl=0 to bypass (always miss)."""
    if ttl <= 0:
        return None
    path = _key_path(key)
    try:
        with open(path, "r", encoding="utf-8") as f:
            blob = json.load(f)
        if 0 <= time.time() - blob["ts"] <= ttl:  # a timestamp in the future: the clock was changed
            return blob["val"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


@functools.lru_cache(maxsize=1)
def _drop_old_files():
    """Once per run: delete answers that no caller can use any more, so that the folder does not only grow."""
    limit = time.time() - _KEEP_DAYS * 86400
    for e in os.scandir(CACHE_DIR):
        try:
            if e.name.endswith((".json", ".tmp")) and e.stat().st_mtime < limit:
                os.remove(e.path)
        except OSError:
            pass


def cache_set(key, val):
    """Store `val` under `key`. Best-effort; failures are silent."""
    tmp = None
    try:
        os.makedirs(CACHE_DIR, mode=0o700, exist_ok=True)
        _drop_old_files()
        path = _key_path(key)
        tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"ts": time.time(), "key": key, "val": val}, f, ensure_ascii=False, default=str)
        os.replace(tmp, path)  # two runs at once never leave a half-written file
    except OSError:  # on Windows also when another run has the file open: its value is as new as ours
        try:
            if tmp:
                os.remove(tmp)
        except OSError:
            pass


def pause(source, seconds=None):
    """A source that must not be asked for a while, kept on disk so that later runs keep to it too.
    With `seconds`: start the pause. Returns the seconds left; 0 = the source may be asked."""
    key = ("pause", source)
    if seconds is not None:
        cache_set(key, [time.time(), seconds])
        return seconds
    at = cache_get(key, ttl=86400)
    return max(0, at[0] + at[1] - time.time()) if at else 0


def cache_clear():
    """Wipe the whole cache dir. Returns count removed."""
    n = 0
    try:
        for fn in os.listdir(CACHE_DIR):
            if fn.endswith((".json", ".tmp")):
                os.remove(os.path.join(CACHE_DIR, fn))
                n += 1
    except OSError:
        pass
    return n


def cache_entries():
    """List cache files with key, timestamp, age and size; damaged files are skipped."""
    out = []
    try:
        names = os.listdir(CACHE_DIR)
    except OSError:
        return out
    now = time.time()
    for fn in names:
        if not fn.endswith(".json"):
            continue
        p = os.path.join(CACHE_DIR, fn)
        try:
            st = os.stat(p)
            with open(p, encoding="utf-8") as f:
                blob = json.load(f)
            ts = float(blob.get("ts") or 0)
            val = blob.get("val")
            out.append({"file": fn, "path": p, "ts": ts, "age": max(0.0, now - ts),
                        "size": st.st_size, "key": blob.get("key"),
                        "value_type": type(val).__name__,
                        "value_len": len(val) if isinstance(val, (list, dict)) else None})
        except (OSError, ValueError, TypeError):
            continue
    out.sort(key=lambda e: e["ts"], reverse=True)
    return out


def cache_prune(older_than=None):
    """Delete cache entries. `older_than` in seconds: only entries at least that old (None = all).
    Returns the number removed."""
    n = 0
    for e in cache_entries():
        if older_than is not None and e["age"] < float(older_than):
            continue
        try:
            os.remove(e["path"])
            n += 1
        except OSError:
            pass
    return n


# ---- currency helpers ------------------------------------------------------
# Approximate static rates (per 1 unit -> USD), only for the *note* when live FX is unavailable.
# Real prices always come back in the requested currency from each provider.
_FALLBACK_TO_USD = {
    "USD": 1.0, "EUR": 1.08, "GBP": 1.27, "SGD": 0.74,
    "AUD": 0.66, "JPY": 0.0067, "HKD": 0.13, "MYR": 0.22,
}


# Airline display names live in scripts/airlines.json (generated from OpenTravelData's
# maintained airline table by update_airlines.py). Keep the runtime table separate from code
# so new renames/mergers are a data refresh, not a source edit.
_AIRLINES = None


def _airline_table():
    global _AIRLINES
    if _AIRLINES is None:
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "airlines.json"),
                      encoding="utf-8") as f:
                _AIRLINES = json.load(f)
        except (OSError, ValueError):
            _AIRLINES = {}
    return _AIRLINES


def airline_name(airline, provided_name=None):
    """Display name for a fli Airline enum member or bare IATA code.

    A name supplied by a provider response wins when present; otherwise use the repo-owned
    airline table, then fall back to fli's own label.
    """
    if provided_name and str(provided_name).strip():
        return str(provided_name).strip()
    code = getattr(airline, "name", str(airline)).lstrip("_")
    return _airline_table().get(code) or getattr(airline, "value", code)


def normalize_currency(code, default=None):
    """Uppercase + validate a 3-letter currency code. Empty -> the default, else the user's
    settings currency (settings.py), else USD. A malformed code raises InputError: silently pricing
    '--currency EURO' in USD would be a wrong answer."""
    if not code:
        if default:
            return default
        try:
            import settings as _s
            return _s.get("currency") or "USD"
        except ImportError:
            return "USD"
    c = str(code).strip().upper()
    if not re.fullmatch(r"[A-Z]{3}", c):
        raise InputError(f"currency must be a 3-letter code (e.g. EUR), got {code!r}")
    return c


# Live FX (open.er-api.com, no key), cached for 12 h. Off by default so offline runs stay fast and
# deterministic; set FTP_LIVE_FX=1 to fetch it. Any failure falls back to the static anchors above.
_FX_URL = "https://open.er-api.com/v6/latest/USD"
_FX_KEY = ("fx_rates_v1",)


def _fx_table(fetch=False, cache_ttl=43200):
    hit = cache_get(_FX_KEY, ttl=cache_ttl)
    if isinstance(hit, dict) and isinstance(hit.get("rates"), dict) and hit["rates"]:
        return hit
    if not (fetch or os.environ.get("FTP_LIVE_FX", "").lower() in ("1", "true", "yes", "on")):
        return None
    try:
        import urllib.request
        with urllib.request.urlopen(_FX_URL, timeout=4) as r:
            data = json.loads(r.read().decode("utf-8"))
        rates = {k: 1.0 / v for k, v in (data.get("rates") or {}).items()
                 if isinstance(v, (int, float)) and v > 0}
        rates["USD"] = 1.0
        if len(rates) > 1:
            table = {"rates": rates, "ts": time.time()}
            cache_set(_FX_KEY, table)
            return table
    except Exception:
        pass
    return None


def fx_rate(currency, fetch=False):
    """(usd_per_unit, source, timestamp) for a currency. `source` is 'live' (cached fetch),
    'approx' (static fallback) or None when unknown."""
    currency = normalize_currency(currency)
    t = _fx_table(fetch=fetch)
    if t and currency in t["rates"]:
        return t["rates"][currency], "live", t.get("ts")
    r = _FALLBACK_TO_USD.get(currency)
    return (r, "approx", None) if r else (None, None, None)


def fx_note(currency):
    """One-line note naming the currency in play and a USD anchor (live when FTP_LIVE_FX is on
    and cached), so multi-source summaries never silently mix units."""
    currency = normalize_currency(currency)
    rate, src, ts = fx_rate(currency)
    if rate and currency != "USD":
        if src == "live" and ts:
            when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(ts))
            return f"All prices in {currency} (~US${rate:.2f} per {currency}, live {when})."
        return f"All prices in {currency} (~US${rate:.2f} per {currency}, approx)."
    return f"All prices in {currency}."
