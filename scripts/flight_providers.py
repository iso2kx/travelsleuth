#!/usr/bin/env python
"""Flight source adapters: one function per provider, same output shape.

Each adapter returns rows with: key, total, stops, depart, arrive, plus_days, dur_min, to,
airline, self_transfer, book_url and direct. The merge/rank layer lives in best_fares.py.
"""
import os
import sys
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _mcp import flight_key  # noqa: E402
from sellers import first_party  # noqa: E402

SEP = "|"  # separates outbound from return flight numbers in a key


def google(dep, arr, date, ret, o):
    from flight_prices import fares
    rows = fares(dep, arr, date, ret=ret, currency=o["currency"], cache_ttl=o["cache_ttl"],
                 adults=o["adults"], children=o["children"], cabin=o["cabin"])
    out = []
    for r in rows:
        ob = r.get("outbound") or r
        rb = r.get("return")
        key = tuple(flight_key(x) for x in ob["flight_numbers"])
        if rb:
            key += (SEP,) + tuple(flight_key(x) for x in rb["flight_numbers"])
        out.append({"key": key, "total": float(r["price"]),
                    "stops": max(ob["stops"], rb["stops"] if rb else 0), "depart": ob["depart"],
                    "arrive": ob["arrive"], "plus_days": ob["plus_days"], "dur_min": r["dur_min"],
                    "to": ob.get("arrival_code"), "airline": ob["airlines"],
                    "self_transfer": bool(ob.get("self_transfer") or (rb or {}).get("self_transfer")),
                    "book_url": r.get("flight_url") or r["book_url"], "page": r.get("source") == "page",
                    "page_note": r.get("page_note"), "browser": r.get("browser"),
                    "incomplete": r.get("incomplete"), "direct": True})
    return out


def skiplagged(dep, arr, date, ret, o):
    from skiplagged import sk_flights
    r = sk_flights(dep, arr, date, ret, currency=o["currency"], limit=100, hidden=False,
                   adults=o["adults"], children=o["children"], fare_class=o["cabin"])
    out = []
    for x in r["rows"]:
        trip = (x.get("id") or "").split("trip=")[-1]
        dirs = [tuple(flight_key(s) for s in d.split("-") if s) for d in trip.split(",")]
        key = dirs[0] + ((SEP,) + dirs[1] if len(dirs) > 1 else ())
        if ret and len(dirs) == 1:
            key += (SEP, "?")  # priceBasis "from": airline round trip, return picked on Skiplagged; never merge
        rt = x.get("return") or {}
        al = x.get("airlines")
        out.append({"key": key, "total": float(x["price"]),
                    "stops": max(x["stops"] or 0, rt.get("stops") or 0), "depart": x["depart"],
                    "arrive": x["arrive"], "plus_days": x["plus_days"], "dur_min": None, "to": x["to"],
                    "airline": "/".join(al) if isinstance(al, list) else al,
                    "self_transfer": x["kind"] == "interline", "book_url": x["book_url"],
                    "direct": None})
    return out


def wego(dep, arr, date, ret, o):
    from wego import wego_flights
    r = wego_flights(dep, arr, date, ret, currency=o["currency"], site=o["site"], adults=o["adults"],
                     children=o["children"], cabin=o["cabin"], direct_only=o["direct_only"],
                     budget_s=o.get("wego_budget"), cache_ttl=o["cache_ttl"])
    o["_wego_partial"] = bool(r.get("partial"))
    return [{**x, "self_transfer": None, "direct": first_party(x["seller_info"])} for x in r["rows"]]


def kiwi(dep, arr, date, ret, o):
    from kiwi import kiwi_flights
    kw = dict(currency=o["currency"], adults=o["adults"], children=o["children"], cabin=o["cabin"])

    def protected():
        # Kiwi rows carry no self-transfer flag; a second search with self-transfer OFF identifies
        # protected itineraries. Anything only in the first search is separate tickets.
        try:
            return kiwi_flights(dep, arr, date, ret, self_transfer=False, **kw)
        except Exception:
            return None

    with ThreadPoolExecutor(max_workers=2) as ex:
        f_prot = ex.submit(protected)
        rows = kiwi_flights(dep, arr, date, ret, **kw)
        prot_rows = f_prot.result()
    protected = {r["key"] for r in prot_rows or []}
    ceiling = max((r["price"] for r in prot_rows), default=None) if prot_rows else None
    out = []
    for x in rows:
        dirs = " ".join(x["key"]).split(SEP)
        multi = any(len({k[:2] for k in d.split()}) > 1 for d in dirs)
        if prot_rows is None:
            st = None
        elif x["key"] in protected:
            st = False
        else:
            st = True if ceiling is None or x["price"] <= ceiling else None
        out.append({**x, "self_transfer": st, "kiwi_multi": multi and st is None, "direct": False})
    return out


PROVIDERS = {"google": google, "skiplagged": skiplagged, "wego": wego, "kiwi": kiwi}


# ---- typed provider contract -------------------------------------------------
# `PROVIDERS` (above) is the historical name -> function map the CLI used. The
# classes below are the contract layer: same adapters, but with declared
# capabilities and typed errors, so a source that is down can never be mistaken
# for a source that answered with no flights.

from _common import SearchBackendError  # noqa: E402
from provider_api import Provider, ProviderError  # noqa: E402


class _FlightProvider(Provider):
    """Adapter behind `Provider.search()`. Subclasses set `name` and `_fn`."""

    capabilities = frozenset({"flights"})
    _fn = None

    def search(self, dep, arr, date, ret=None, o=None):
        o = o if o is not None else {}
        try:
            return self._fn(dep, arr, date, ret, o)
        except SearchBackendError as e:
            # gRPC envelope behind HTTP 200: retryable per the status code.
            raise ProviderError(self.name, str(e), retryable=bool(e.retryable)) from e
        except ProviderError:
            raise
        except FileNotFoundError as e:  # e.g. missing browser/CDP for a page path
            raise ProviderError(self.name, str(e), retryable=False) from e
        except Exception as e:
            raise ProviderError(self.name, f"{type(e).__name__}: {e}", retryable=True) from e


class GoogleProvider(_FlightProvider):
    name = "google"
    capabilities = frozenset({"flights", "one_way", "return", "multicity", "page_transport"})
    _fn = staticmethod(google)


class SkiplaggedProvider(_FlightProvider):
    name = "skiplagged"
    capabilities = frozenset({"flights", "one_way", "return", "agencies"})
    _fn = staticmethod(skiplagged)


class WegoProvider(_FlightProvider):
    name = "wego"
    capabilities = frozenset({"flights", "one_way", "return", "ota_sellers"})
    _fn = staticmethod(wego)


class KiwiProvider(_FlightProvider):
    name = "kiwi"
    capabilities = frozenset({"flights", "one_way", "return", "agencies", "self_transfer"})
    _fn = staticmethod(kiwi)


REGISTRY = {"google": GoogleProvider(), "skiplagged": SkiplaggedProvider(),
            "wego": WegoProvider(), "kiwi": KiwiProvider()}


def get_provider(name):
    """Return the Provider instance for `name`, or raise a typed error."""
    try:
        return REGISTRY[name]
    except KeyError:
        raise ProviderError(name, "unknown source", retryable=False) from None
