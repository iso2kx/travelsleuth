"""Who sells this fare: the airline itself (first party), or a travel agency?

Wego (metasearch) rows are often sold by an online travel agency, not the airline.
seller_info() labels each seller:
  kind:  airline - the airline's own website (first party)
         agency  - any other seller, Wego's own checkout included
  known: True when sellers.json has the seller (so a display name is known)
A domain that is not in sellers.json counts as an agency, unless its name matches
an airline in the same search (lufthansa.com + "Lufthansa").

Flight searches show airline-direct fares only, by default. --agencies adds agency
fares, labelled. This tool stores no ratings. With an agency, changes, refunds and
missed connections go through the agency, and some agencies change the price after
payment: read recent reviews of an agency before you buy.
Add an airline's site to "airline_direct" in sellers.json when it shows as an agency.
"""
import json
import os
import re

_DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sellers.json")
_cache = {}


def _table():
    if "t" not in _cache:
        try:
            with open(_DATA, encoding="utf-8") as f:
                t = json.load(f)
        except (OSError, ValueError):
            t = {"airline_direct": [], "agencies": {}}
        t.setdefault("airline_direct", [])
        t.setdefault("agencies", {})
        # Per-run overrides: FTP_AIRLINE_DIRECT=lufthansa.com,ana.co.jp and
        # FTP_AGENCIES=someota.com=Some OTA join the table without editing sellers.json.
        direct = t["airline_direct"]
        for d in (os.environ.get("FTP_AIRLINE_DIRECT") or "").split(","):
            d = d.strip().lower()
            if d and d not in direct:
                direct.append(d)
        for item in (os.environ.get("FTP_AGENCIES") or "").split(","):
            item = item.strip()
            if not item:
                continue
            code, _, name = item.partition("=")
            code = code.strip().lower()
            if code:
                t["agencies"].setdefault(code, {"name": name.strip() or code})
        _cache["t"] = t
    return _cache["t"]


def _norm(code):
    c = (code or "").lower().strip()
    c = re.sub(r"^(www\.|english\.|m\.)", "", c)
    # country or language subdomain (sg.edreams.com, de.trip.com): strip only when a domain remains
    c2 = re.sub(r"^[a-z]{2}\.", "", c)
    c = c2 if "." in c2 else c
    # Wego's code for one market of a site: "airasia.com-qz", "vietjetair.com-th"
    return re.sub(r"(\.[a-z]{2,})-[a-z0-9]{2,3}$", r"\1", c)


# Words that are part of many airline names but identify none: "flights.asia" is not AirAsia, "air.com" is
# not Air France, "china.com" is not China Eastern.
_VAGUE = {"air", "airline", "airlines", "airways", "fly", "flight", "flights", "jet", "sky", "travel", "tickets",
          "asia", "america", "american", "africa", "europe", "china", "japan", "india", "thai", "thailand", "vietnam",
          "singapore", "malaysia", "philippine", "philippines", "hong", "hongkong", "royal", "bangkok", "dubai"}


def _stem(domain):
    """The registered name in a domain: 'worldwide.easyjet.com' -> 'easyjet', 'batikair.com.my' -> 'batikair'."""
    labels = domain.split(".")[:-1]
    if len(labels) > 1 and labels[-1] in ("com", "co", "net", "org"):
        labels = labels[:-1]
    return re.sub(r"[^a-z0-9]", "", labels[-1]) if labels else ""


def _names_airline(domain, airline_names):
    """Does the domain spell the start of an airline's name, at least its whole first word?
    'bangkokair.com' + 'Bangkok Airways' yes; '12go.asia' + 'Thai AirAsia' no."""
    stem = _stem(domain)
    stems = {stem, re.sub(r"^fly", "", stem)}
    for a in airline_names:
        words = re.findall(r"[a-z0-9]+", (a or "").lower())
        for s in stems:
            if len(s) >= 3 and s not in _VAGUE and words and len(s) >= len(words[0]) and "".join(words).startswith(s):
                return True
    return False


def seller_info(code, name=None, airline_names=()):
    """Classify one seller code (Wego `integration_code`, e.g. 'waya.travel')."""
    t = _table()
    raw = (code or "").lower()
    c = _norm(code)
    out = {"code": code or "?", "name": name or code or "?", "kind": "agency", "known": False}
    if not raw or raw == "?":
        return out
    if raw.endswith(".wego.com") or raw == "wego.com":
        out.update(name="Wego checkout", known=True)
        return out
    direct = t.get("airline_direct", [])
    if raw in direct or c in direct:
        out.update(kind="airline", known=True)
        return out
    agencies = t.get("agencies", {})
    s = agencies.get(c) or agencies.get(raw)
    if s is None:
        for v in agencies.values():  # alias match (gotogate.sg -> gotogate.com)
            if c in v.get("aliases", []) or raw in v.get("aliases", []):
                s = v
                break
    if s is not None:
        out.update(name=s.get("name", out["name"]), known=True)
        if s.get("note"):
            out["note"] = s["note"]
    elif _names_airline(c, airline_names):  # only after the agency list: a listed agency is never an airline
        out["kind"] = "airline"
    return out


def first_party(info):
    """True only when the airline itself sells the fare."""
    return info["kind"] == "airline"


def badge(info):
    """Short text for a table cell: 'ana.co.jp (airline)', 'eDreams (agency)'."""
    if info["kind"] == "airline":
        return f"{info['code']} (airline)"
    if info["code"] in ("?", ""):
        return "agency (not named)"
    return f"{info['name'] if info.get('known') else info['code']} (agency)"


def legend():
    return ("agency = sold by a travel agency, not the airline (Kiwi.com, Skiplagged and Wego's own "
            "checkout count as agencies). Changes and refunds go through the agency, and some agencies "
            "change the price after payment: read recent reviews before you buy. Without --agencies, "
            "only airline-direct fares are shown.")
