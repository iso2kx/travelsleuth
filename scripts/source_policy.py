"""Source enablement and browser/terms policy in one place."""
from __future__ import annotations

import os

import settings as S

BROWSER_SOURCES = frozenset({"booking", "agoda", "tripcom"})
TERMS_NOTES = {
    "booking": "Booking.com terms do not allow automated access; use with user consent.",
    "agoda": "Agoda terms do not allow automated access; use with user consent.",
    "tripcom": "Trip.com robots.txt blocks some pages used by tripcom_value/tripcom_flights.",
}


def enabled(source: str) -> bool:
    env = os.environ.get(f"FTP_SOURCE_{source.upper()}")
    if env is not None:
        return env.strip().lower() not in ("0", "false", "no", "off")
    try:
        st = S.load()
        cfg = st.get("sources", {})
        return bool(cfg.get(source, True))
    except Exception:
        return True


def needs_browser(source: str) -> bool:
    return source in BROWSER_SOURCES


def terms_note(source: str) -> str | None:
    return TERMS_NOTES.get(source)
