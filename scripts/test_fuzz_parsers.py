#!/usr/bin/env python
"""Deterministic fuzz/property tests for the pure parsers and matchers (offline, no network).

Run:  python3 test_fuzz_parsers.py
"""
import os
import random
import sys
import traceback

os.environ.setdefault("FTP_NO_SETUP", "1")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common  # noqa: E402
import best_hotels as BH  # noqa: E402
import hotel_reviews as R  # noqa: E402
import hotel_verify as V  # noqa: E402

rng = random.Random(20261226)


def _us(n):
    return f"{n:,}"


def _eu(n):
    return f"{n:,}".replace(",", ".")


def _ch(n):
    return f"{n:,}".replace(",", "'")


def _sp(n):
    return f"{n:,}".replace(",", " ")


def test_parse_amount_formats_roundtrip():
    for _ in range(400):
        n = rng.randint(0, 99_999_999)
        for text in (_us(n), _eu(n), _ch(n), _sp(n), f"€{_us(n)}", f"{_eu(n)} €", f"US${_us(n)}"):
            got = _common.parse_amount(text)
            assert got == float(n), (text, got, n)
    for _ in range(400):
        n = rng.randint(0, 99_999)
        d = rng.randint(0, 99)
        for text in (f"{_us(n)}.{d:02d}", f"{_eu(n)},{d:02d}", f"€{_eu(n)},{d:02d}"):
            want = float(f"{n}.{d:02d}")
            got = _common.parse_amount(text)
            assert abs(got - want) < 1e-6, (text, got, want)


def test_parse_amount_first_number_wins_and_never_raises():
    for _ in range(300):
        a, b = rng.randint(0, 999), rng.randint(0, 99)
        txt = f"DEAL {a} {b}% less than usual"
        assert _common.parse_amount(txt) == float(a), txt
    alphabet = "0123456789.,' \u00a0\u202f€$£-+/abc%"
    for _ in range(1000):
        s = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 25)))
        v = _common.parse_amount(s)
        assert v is None or isinstance(v, float), (s, v)


def test_km_formats_roundtrip():
    for _ in range(300):
        km = rng.randint(0, 999)
        for text in (f"{km} km from centre", f"{_eu(km)} km from centre", f"{_sp(km)} km from centre",
                     f"{km * 1000} m from centre"):
            want = round(km if "km" in text and "m from" not in text else km * 1000 * 0.001, 2)
            got = V._km(text)
            assert abs(got - want) < 0.011, (text, got, want)
    for bad in ("", "near the beach", "?", "1 23 km"):
        assert V._km(bad) is None or isinstance(V._km(bad), float)


def test_dates_and_lockout_properties():
    from datetime import date, timedelta
    base = date.today() + timedelta(days=60)
    for _ in range(200):
        a = base + timedelta(days=rng.randint(360, 900))
        n = rng.randint(1, 30)
        b = a + timedelta(days=n)
        assert _common.check_dates(a.isoformat(), b.isoformat(), hotel=True) == n
        assert _common.check_dates(a.isoformat(), a.isoformat()) == 0
    for _ in range(300):
        h1, h2 = rng.randint(0, 23), rng.randint(0, 23)
        w = f"From {h1:02d}:00 to {h2:02d}:00"
        arrive = f"{rng.randint(0, 23):02d}:{rng.choice(['00', '15', '30', '45'])}"
        assert V._lockout(w, arrive) in ("OK", "LOCKOUT", "?")


def test_name_matching_properties():
    words = ["Lisbon", "Hotel", "Smy", "Baixa", "Palace", "Inn", "Airport", "Hostel", "Chiado"]
    for _ in range(100):
        ws = rng.sample(words, rng.randint(2, 5))
        a = {"name": " ".join(ws)}
        b = {"name": " ".join(reversed(ws))}  # word order must not matter
        assert BH.same_hotel(a, b, frozenset({"lisbon"})) or len(BH._toks(a["name"]) - {"lisbon"}) <= 1
    for _ in range(100):
        a = {"name": f"Hotel {rng.randint(0, 50)} Alpha"}
        b = {"name": f"Hotel {rng.randint(51, 100)} Beta"}
        assert not BH.same_hotel(a, b, frozenset())
        assert _common.fold(a["name"]) == _common.fold(a["name"]).lower()


def test_hotel_review_name_score_queries():
    cites = [("Circus Circus", "Circus Circus Hotel, Casino & Theme Park"),
             ("Smy Lisboa", "SMY Lisboa Hotel")]
    for q, c in cites:
        s = R.name_score(q, c, "Lisbon")
        assert 0 < s <= 1.0, (q, c, s)
    assert R.name_score("ibis Lisboa", "ibis Lisboa Centro Liberdade", "Lisbon") == 0.0  # extra word
    assert R.name_score("Smy Lisboa", "Moov Hotel Lisboa", "Lisbon") == 0.0


def main():
    tests = [v for k, v in globals().items() if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"ok   {t.__name__}")
        except Exception:
            failed += 1
            print(f"FAIL {t.__name__}")
            traceback.print_exc()
    if failed:
        print(f"{failed} TEST(S) FAILED")
        return 1
    print("ALL TESTS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
