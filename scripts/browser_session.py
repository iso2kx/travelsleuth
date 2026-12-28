"""Shared browser/CDP session: one tab, one websocket, one place that owns them."""
from __future__ import annotations

import time

import browser
import hotel_verify as HV


class BrowserSession:
    """Open one tab in the shared Chrome instance; callers use navigate/eval/send."""

    def __init__(self, port: int | None = None, *, fresh: bool = True):
        if port:
            self.port, self.how, self.version, self.note = port, "given", None, None
        else:
            base, how, ver, note = browser.find()
            self.port, self.how, self.version, self.note = browser.port_of(base), how, ver, note
        self.tab, self.sock, self.cdp = HV._attach(self.port, fresh=fresh)
        self.id = self.tab.get("id")
        self.fresh = fresh

    # -- raw CDP ------------------------------------------------------------
    def send(self, method: str, params: dict | None = None):
        """Send one CDP command and return its reply."""
        return self.cdp(method, params or {})

    # -- page helpers -------------------------------------------------------
    def navigate(self, url: str, wait: float = 0.0) -> None:
        self.send("Page.enable")
        self.send("Page.navigate", {"url": url})
        if wait:
            time.sleep(wait)

    def on_new_document(self, source: str) -> None:
        """Install a script that runs before any document in this tab loads."""
        self.send("Page.enable")
        self.send("Page.addScriptToEvaluateOnNewDocument", {"source": source})

    def eval(self, expr: str, await_promise: bool = False):
        return HV._ev(self.cdp, expr, await_promise)

    def wait_for(self, expr: str, timeout: float = 20.0, interval: float = 0.3):
        return HV._wait_for(lambda: bool(self.eval(expr)), timeout, interval)

    def close(self, *, keep_tab: bool = False) -> None:
        try:
            self.sock.close()
        finally:
            if not keep_tab:
                HV._close_tab(self.id, self.port)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False
