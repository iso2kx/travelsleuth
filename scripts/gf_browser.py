#!/usr/bin/env python
"""Google Flights in a REAL browser: the fuller list, and the first source for single searches.

Google's page sends its own search request from the browser, and this module reads the answer that
the page receives. It does not build or copy Google's request signature: the page does its own work.
Needed for multi-city trips (the plain page lists no rows), and better for the rest: the plain page is
often sent before Google has found every flight. It is slower: about 3-20 s for each page.

The browser comes from browser.py (off-screen window, the tool's own profile or your own setting).

    python gf_browser.py --selftest   # offline checks of the decoder
"""
import json
import os
import re
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import GOOGLE_NO_CONSENT, fix_path, throttle, _BASE_GAP_S  # noqa: E402
fix_path()
import gf_page as gp  # noqa: E402

_no_browser = [0.0, ""]  # until when no browser is tried again, and why
_lock = threading.Lock()  # one page at a time, also when a scan uses several threads
_START = re.compile(r'\[\s*\[\s*"wrb\.fr"')
# Listens only: the page builds, signs and sends its own request.
_HOOK = r"""
(() => {
  if (window.__ts) return;
  const box = window.__ts = {reqs: []}, real = window.fetch;
  window.fetch = async function(u, o) {
    const mine = /GetShoppingResults/.test(String(u && u.url || u));
    if (!mine) return real.apply(this, arguments);
    const q = {text: '', at: performance.now(), done: false};
    box.reqs.push(q);
    try {
      const r = await real.apply(this, arguments), copy = r.clone();
      (async () => {
        try {
          const parts = copy.body.getReader(), dec = new TextDecoder();
          for (;;) {
            const {done, value} = await parts.read();
            if (done) break;
            q.text += dec.decode(value, {stream: true});
            q.at = performance.now();
          }
        } catch (e) {}
        q.done = true;
      })();
      return r;
    } catch (e) { q.done = true; throw e; }
  };
})();
"""
# [address, title, requests, requests not finished, characters received, ms since the last part]
_STATE = """JSON.stringify((() => {
  const r = window.__ts ? window.__ts.reqs : [];
  return [location.href, document.title, r.length, r.filter(q => !q.done).length,
          r.reduce((n, q) => n + q.text.length, 0), Math.round(performance.now() - Math.max(0, ...r.map(q => q.at)))];
})())"""
_TEXTS = "JSON.stringify(window.__ts ? window.__ts.reqs.map(q => q.text).filter(t => t) : [])"
# Google often sends the whole list in a few seconds and closes the connection up to 45 s later. In 29 page
# loads on 28 Dec 2026 the list never changed after 2 s without a new part.
_QUIET_MS = 4000


def decode(text):
    """(payloads, error codes) of Google's streamed answer. The stream's length headers are skipped, not
    trusted: fli 0.9.0 counts them in the wrong unit and loses the rows when a city name is not ASCII."""
    dec, i, payloads, errors = json.JSONDecoder(), 0, [], []
    while True:
        m = _START.search(text, i)
        if not m:
            return payloads, errors
        try:
            outer, i = dec.raw_decode(text, m.start())
        except ValueError:
            i = m.start() + 1
            continue
        for row in outer:
            if not (isinstance(row, list) and row and row[0] == "wrb.fr"):
                continue
            if len(row) > 2 and isinstance(row[2], str):
                payloads.append(json.loads(row[2]))
            elif len(row) > 5 and isinstance(row[5], list) and row[5]:
                errors.append(row[5][0])


def flights_of(texts):
    """FlightResult rows of one or more answers. The page gets the list in growing parts: a later part
    replaces the same flight in an earlier one."""
    best, errors, unread = {}, [], None
    for text in texts:
        payloads, errs = decode(text)
        errors += errs
        for data in payloads:
            try:
                rows = gp._rows(data)[0]
            except gp.PageError as e:
                unread = e
                continue
            for f in rows:
                best[tuple((x.airline.name, x.flight_number, x.departure_datetime) for x in f.legs)] = f
    if not best and errors:
        raise gp.PageError(f"Google answered its own page with error {errors[-1]}")
    if not best and unread:
        raise unread
    return list(best.values())


def _load(url, timeout):
    import browser
    import hotel_verify as hv
    port = browser.port(quiet=True, installed_first=True)
    tab, sock, cdp = hv._attach(port, fresh=True)
    try:
        cdp("Page.enable")
        cdp("Page.addScriptToEvaluateOnNewDocument", {"source": _HOOK})
        if browser.is_ours(port):  # never in the user's own browser: the answer there is theirs to give
            cdp("Network.setCookie", {"name": GOOGLE_NO_CONSENT[0], "value": GOOGLE_NO_CONSENT[1], "domain": ".google.com",
                                      "path": "/", "secure": True})
        cdp("Page.navigate", {"url": url})

        def state():
            s = hv._ev(cdp, _STATE)
            return json.loads(s) if s else ["", "", 0, 0, 0, 0]

        def texts():
            return json.loads(hv._ev(cdp, _TEXTS) or "[]")

        def has_flights():
            try:
                return bool(flights_of(texts()))
            except gp.PageError:
                return False
        checked = [0]

        def ready():
            href, _, n, still_open, size, quiet = state()
            if "/sorry/" in href or "//consent." in href or (n and not still_open):
                return True
            if quiet > _QUIET_MS and size != checked[0]:
                checked[0] = size
                return has_flights()
            return False
        hv._wait_for(ready, timeout, 0.4)
        href, title, n, still_open, _, _ = state()
        if "/sorry/" in href:
            gp._refused_until[0] = time.time() + gp._REFUSED_WAIT_S
            raise gp.Refused("Google refused the request in the browser; wait before you search again")
        if "//consent." in href:
            raise gp.PageError("Google shows its cookie consent page in the browser: answer it once, then search again")
        if not n:
            raise gp.PageError(f"the page in the browser made no search in {timeout} s (title: {title[:60]!r})")
        if still_open and not has_flights():
            raise gp.PageError(f"Google did not finish its answer in the browser in {timeout} s")
        return texts()
    finally:
        sock.close()
        hv._close_tab(tab["id"], port)


def read(url, attempts=2, timeout=30):
    """FlightResult rows that Google's page gets for this results-page URL. [] = Google answered with none, also
    when asked again: on 28 Dec 2026 a first answer was sometimes empty for a flight that had return flights."""
    import browser
    last = None
    with _lock:
        for i in range(max(1, attempts)):
            if time.time() < gp._refused_until[0]:
                raise gp.Refused("Google refused an earlier request; not asked again for 10 minutes")
            if time.time() < _no_browser[0]:
                raise gp.PageError(_no_browser[1])
            throttle(_BASE_GAP_S)
            try:
                rows = flights_of(_load(url, timeout))
                if rows or i + 1 >= attempts:
                    return rows
            except gp.Refused:
                raise
            except browser.NoBrowser as e:
                _no_browser[:] = [time.time() + 600, f"this search needs a browser: {str(e).splitlines()[0]}"]
                raise gp.PageError(_no_browser[1]) from None
            except gp.PageError as e:
                last = e
            except (OSError, ValueError, KeyError) as e:  # the tab closed, or the browser stopped answering
                last = gp.PageError(f"browser: {type(e).__name__}: {str(e)[:100]}")
            if i + 1 < attempts:
                time.sleep(2)
    raise last


def _selftest():
    row = json.dumps([["wrb.fr", None, json.dumps([None, "Zürich"], ensure_ascii=False)]], ensure_ascii=False)
    bad = json.dumps([["wrb.fr", None, None, None, None, [13]]])
    assert decode(f")]}}'\n\n999\n{row}\n5\n{bad}\n") == ([[None, "Zürich"]], [13])
    assert decode("no rows") == ([], [])
    try:
        flights_of([bad])
        raise AssertionError("an error answer must not read as 'no flights'")
    except gp.PageError as e:
        assert "13" in str(e)
    assert flights_of([row]) == []
    print("ALL TESTS PASSED")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest()
    else:
        print(__doc__)
