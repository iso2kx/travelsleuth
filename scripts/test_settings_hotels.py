#!/usr/bin/env python
"""Offline tests: settings precedence, price parsing, hotel merge, shared-room detection. No network."""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def _fresh(env):
    """Run settings.load() in a clean child process with exactly these FTP_* vars."""
    e = {k: v for k, v in os.environ.items() if not k.startswith("FTP_")}
    e.update(env)
    code = "import json, settings; s = settings.load(); print(json.dumps({k: s[k] for k in ('currency','country','adults','cabin')} | {'src': s['_source']['currency']}))"
    p = subprocess.run([sys.executable, "-B", "-c", code], cwd=HERE, env=e, capture_output=True, text=True,
                       stdin=subprocess.DEVNULL)
    return json.loads(p.stdout), p.stderr


def test_settings_precedence():
    with tempfile.TemporaryDirectory() as d:
        f = os.path.join(d, "s.json")
        s, err = _fresh({"FTP_SETTINGS": f})
        assert s["currency"] == "USD" and s["src"] == "default", s
        assert "no settings file" in err and err.count("\n") == 1, err  # one notice, never a prompt
        json.dump({"currency": "EUR", "country": "DE", "adults": 2}, open(f, "w"))
        s, err = _fresh({"FTP_SETTINGS": f})
        assert (s["currency"], s["country"], s["adults"], s["src"]) == ("EUR", "DE", 2, "file"), s
        assert err == "", err
        s, _ = _fresh({"FTP_SETTINGS": f, "FTP_CURRENCY": "gbp"})
        assert (s["currency"], s["src"], s["country"]) == ("GBP", "env", "DE"), s
        s, _ = _fresh({"FTP_SETTINGS": f, "FTP_SITE": "jp"})  # legacy name still honoured
        assert s["country"] == "JP", s
    import settings as S
    assert S.cur("eur") == "EUR"  # a flag always wins
    print("ok test_settings_precedence")


def test_old_name_fallback():
    """After the rename, files under the old name (free-travel-pricing) keep working: the settings
    file is read from the old folder when only it exists, and so are the watch history and cache
    folders. A folder under the new name wins. FTP_* overrides still win over both. Temp HOME only."""
    def child(home, code, extra=None):
        e = {k: v for k, v in os.environ.items() if not k.startswith("FTP_")}
        e.update(HOME=home, USERPROFILE=home, FTP_NO_SETUP="1", **(extra or {}))
        p = subprocess.run([sys.executable, "-B", "-c", code], cwd=HERE, env=e, capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, timeout=60)
        assert p.returncode == 0, p.stderr[-600:]
        return p.stdout.strip(), p.stderr
    show = ("import json, settings, hotel_watch, fare_watch, hotel_reviews; s = settings.load(); "
            "print(json.dumps([settings.path(), s['currency'], hotel_watch.STATE_DIR, fare_watch.STATE_DIR, "
            "hotel_reviews._cache_dir()]))")
    with tempfile.TemporaryDirectory() as home:
        new = lambda *p: os.path.join(home, *p[:-1], "travelsleuth", p[-1])
        old = lambda *p: os.path.join(home, *p[:-1], "free-travel-pricing", p[-1])
        # 1. nothing saved yet: the new name everywhere
        out, _ = child(home, show)
        sp, c, hw, fw, rc = json.loads(out)
        assert sp == new(".config", "settings.json") and c == "USD", out
        assert hw == new(".local", "share", "hotel_watch") and fw == new(".local", "share", "fare_watch"), out
        assert rc == new(".cache", "reviews"), out
        # 2. only the old folders exist: they are used, quietly
        os.makedirs(os.path.dirname(old(".config", "settings.json")))
        json.dump({"currency": "EUR"}, open(old(".config", "settings.json"), "w"))
        os.makedirs(old(".local", "share", "hotel_watch"))
        os.makedirs(old(".cache", "reviews"))
        out, err = child(home, show)
        sp, c, hw, fw, rc = json.loads(out)
        assert sp == old(".config", "settings.json") and c == "EUR", out
        assert hw == old(".local", "share", "hotel_watch") and rc == old(".cache", "reviews"), out
        assert fw == new(".local", "share", "fare_watch"), out  # each folder on its own: no old fare_watch
        assert err == "", err
        out, _ = child(home, "import settings, sys; sys.argv[1:] = ['show']; settings._main(['show'])")
        assert "old location, still read" in out, out
        # 3. a file or folder under the new name wins
        os.makedirs(os.path.dirname(new(".config", "settings.json")))
        json.dump({"currency": "GBP"}, open(new(".config", "settings.json"), "w"))
        os.makedirs(new(".local", "share", "hotel_watch"))
        out, _ = child(home, show)
        sp, c, hw, _fw, _rc = json.loads(out)
        assert (sp, c, hw) == (new(".config", "settings.json"), "GBP", new(".local", "share", "hotel_watch")), out
        # 4. the FTP_* overrides keep their names and win over both
        f = os.path.join(home, "mine.json")
        json.dump({"currency": "JPY"}, open(f, "w"))
        out, _ = child(home, show, {"FTP_SETTINGS": f, "FTP_STATE_DIR": home, "FTP_REVIEWS_CACHE": home})
        sp, c, hw, fw, rc = json.loads(out)
        assert (sp, c, hw, fw, rc) == (f, "JPY", home, home, home), out
    print("ok test_old_name_fallback")


def test_settings_validation():
    import settings as S
    for k, v in (("currency", "EURO"), ("country", "DEU"), ("cabin", "lounge"), ("home_airport", "12")):
        try:
            S._coerce(k, v)
        except ValueError:
            continue
        raise AssertionError(f"{k}={v} accepted")
    assert S._coerce("max_stops", "any") is None and S._coerce("max_stops", "1") == 1
    assert S._coerce("children_ages", "5, 12") == [5, 12] and S._coerce("direct_only", "yes") is True
    print("ok test_settings_validation")


def test_price_parse():
    import hotels as H
    cases = {"1.033€": 1033, "925€": 925, "A$1,417": 1417, "1.033,50 €": 1033.5, "1,033.50": 1033.5,
             "12,5": 12.5, "2 345 kr": 2345, "¥12,000": 12000, "US$ 99.99": 99.99, "": None}
    for s, want in cases.items():
        assert H._num(s) == want, (s, H._num(s))
    print("ok test_price_parse")


def test_room_kind():
    import hotels as H
    for n in ("Dormitory", "Bed in 6-Bed Mixed Dormitory Room", "Capsule (Male Only)", "Female-only Pod", "Shared Room"):
        assert H.room_kind(n) == "shared", n
    for n in ("Double Room with Private Bathroom", "Standard Twin", "Deluxe King Suite", "Superior Double",
              "Double Room with Shared Bathroom", "Twin Room with Shared Toilet", "Studio with Shared Kitchen"):
        assert H.room_kind(n) == "private", n
    print("ok test_room_kind")


def test_hotel_merge():
    import best_hotels as B
    row = lambda src, name, total, lat=None, lon=None, tax="incl. tax", **k: {
        "source": src, "name": name, "total": total, "lat": lat, "lon": lon, "tax_note": tax,
        "score": k.get("score"), "reviews": None, "stars": None, "type": None, "area": None,
        "book_url": f"https://{src}/x", "id": k.get("id")}
    rs = {"wego": [row("wego", "Hotel Example Shinjuku", 600, 35.6950, 139.7020, score=8.6, id=1),
                   row("wego", "House Ikebukuro", 240, 35.73, 139.71),
                   row("wego", "Station Plaza Hotel", 1500, 35.6812, 139.7660)],
          "trivago": [row("trivago", "HOTEL EXAMPLE SHINJUKU", 580, 35.6951, 139.7021, tax="as advertised")],
          "skiplagged": [row("skiplagged", "Example Shinjuku Hotel", 450, tax="excl. tax", id=9),
                         row("skiplagged", "Hotel Ikebukuro Sample", 300, tax="excl. tax"),
                         row("skiplagged", "Station Plaza Hotel", 1400, 35.70, 139.80, tax="excl. tax")]}
    m = {}
    for g in B.merge(rs, "Tokyo"):
        m.setdefault(g["name"], []).append(g)
    g = m["Hotel Example Shinjuku"][0]
    assert set(g["prices"]) == {"wego", "trivago", "skiplagged"}, g["prices"]
    # best uses tax-included prices only; Skiplagged's 450 is before tax
    assert (g["best"], g["best_source"], g["tax_known"]) == (580, "trivago", True), g
    assert g["ids"]["skiplagged"] == 9 and g["score"] == 8.6
    # one-word name after stop words must not swallow a different hotel in the same district
    assert "skiplagged" not in m["House Ikebukuro"][0]["prices"]
    # same name, 2+ km apart = two different properties
    assert len(m["Station Plaza Hotel"]) == 2, m["Station Plaza Hotel"]
    only_sk = m["Hotel Ikebukuro Sample"][0]
    assert only_sk["tax_known"] is False and only_sk["best"] == 300
    print("ok test_hotel_merge")


def test_neutral_defaults():
    """No script hard-codes a home currency or country: defaults come from settings.py.
    Function defaults, argparse defaults and FTP_* env fallbacks for currency/country/site
    may only be None, USD or US."""
    import ast
    import settings as S
    assert S.DEFAULTS["currency"] == "USD" and S.DEFAULTS["country"] == "US", S.DEFAULTS
    ok = {None, "USD", "US", "us", ""}
    names = ("currency", "country", "site")
    bad = []
    for f in sorted(os.listdir(HERE)):
        if not f.endswith(".py") or f.startswith("test_") or f in PRIVATE:
            continue
        tree = ast.parse(open(os.path.join(HERE, f), encoding="utf-8").read())
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                a = node.args
                pos = a.posonlyargs + a.args
                pairs = list(zip(pos[len(pos) - len(a.defaults):], a.defaults))
                pairs += [(k, d) for k, d in zip(a.kwonlyargs, a.kw_defaults) if d is not None]
                for arg, d in pairs:
                    if arg.arg in names and isinstance(d, ast.Constant) and d.value not in ok:
                        bad.append(f"{f}:{d.lineno} {arg.arg}={d.value!r}")
            elif isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant):
                first, attr = node.args[0].value, getattr(node.func, "attr", "")
                if attr == "add_argument" and first in ("--currency", "--country", "--site"):
                    for kw in node.keywords:
                        if kw.arg == "default" and isinstance(kw.value, ast.Constant) and kw.value.value not in ok:
                            bad.append(f"{f}:{kw.value.lineno} {first} default={kw.value.value!r}")
                if attr == "get" and first in ("FTP_CURRENCY", "FTP_COUNTRY", "FTP_SITE") and len(node.args) > 1 \
                        and isinstance(node.args[1], ast.Constant) and node.args[1].value not in ok:
                    bad.append(f"{f}:{node.lineno} {first} fallback={node.args[1].value!r}")
    assert not bad, bad
    print("ok test_neutral_defaults")


PRIVATE = set()  # files exempt from test_neutral_defaults

def test_no_prompt_without_terminal():
    """Redirected or piped runs (cron, agents, `> NUL`) must never start the questionnaire,
    and an interrupted questionnaire must save nothing."""
    import io
    import subprocess
    import tempfile
    d = tempfile.mkdtemp()
    sp = os.path.join(d, "settings.json")
    env = {k: v for k, v in os.environ.items() if not k.startswith("FTP_") and k != "CI"}
    env.update(FTP_SETTINGS=sp, PYTHONIOENCODING="utf-8")
    code = "import settings; s = settings.load(); print(s['currency'])"
    devnull = open(os.devnull, "w")
    p = subprocess.run([sys.executable, "-B", "-c", code], cwd=HERE, env=env, stdin=subprocess.DEVNULL,
                       stdout=devnull, stderr=subprocess.PIPE, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    assert "Currency for prices" not in p.stderr and not os.path.exists(sp), p.stderr[:300]
    assert "no settings file" in p.stderr
    import settings as S
    old_in, old_path = sys.stdin, os.environ.get("FTP_SETTINGS")
    os.environ["FTP_SETTINGS"] = sp
    sys.stdin = io.StringIO("EUR\n")          # ends half-way through the questions
    try:
        try:
            S.wizard()
            raise AssertionError("wizard should abort on end of input")
        except S._Abort:
            pass
        assert not os.path.exists(sp), "a half-answered questionnaire must not be saved"
    finally:
        sys.stdin = old_in
        if old_path is None:
            os.environ.pop("FTP_SETTINGS", None)
        else:
            os.environ["FTP_SETTINGS"] = old_path
    print("ok test_no_prompt_without_terminal")


def test_single_source_party():
    """Single-source scripts take adults/children/cabin from settings when the flag is not given,
    and a flag still wins. Checks the real argparse of each script, offline."""
    import argparse
    import importlib
    import json as _json
    import tempfile as _tf
    d = _tf.mkdtemp()
    sp = os.path.join(d, "settings.json")
    _json.dump({"adults": 2, "children": 1, "cabin": "business"}, open(sp, "w"))
    old = os.environ.get("FTP_SETTINGS")
    os.environ["FTP_SETTINGS"] = sp
    import settings as S
    S._cache.clear()
    try:
        for mod in ("flight_prices", "kiwi", "wego", "skiplagged", "gf_page", "discover"):
            src = open(os.path.join(HERE, mod + ".py"), encoding="utf-8").read()
            assert "fill_party(ap.parse_args(argv))" in src, mod
            for flag in ('"--adults", type=int, default=1)', '"--children", type=int, default=0)',
                         '"--cabin", default="economy"'):
                assert flag not in src, (mod, flag)
        a = S.fill_party(argparse.Namespace(adults=None, children=None, cabin=None))
        assert (a.adults, a.children, a.cabin) == (2, 1, "business"), a
        a = S.fill_party(argparse.Namespace(adults=3, children=None))
        assert (a.adults, a.children) == (3, 1) and not hasattr(a, "cabin"), a
    finally:
        S._cache.clear()
        if old is None:
            os.environ.pop("FTP_SETTINGS", None)
        else:
            os.environ["FTP_SETTINGS"] = old
    print("ok test_single_source_party")


if __name__ == "__main__":
    for t in (test_settings_precedence, test_old_name_fallback, test_settings_validation, test_price_parse, test_room_kind,
              test_hotel_merge, test_neutral_defaults, test_no_prompt_without_terminal, test_single_source_party):
        t()
    print("ALL TESTS PASSED")
