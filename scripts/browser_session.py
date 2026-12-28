"""Shared browser/CDP session wrapper for browser-backed sources."""
from __future__ import annotations

import time

import browser
import hotel_verify as HV


class BrowserSession:
    """Open one tab in the shared Chrome instance; callers only use navigate/eval."""

    def __init__(self, port: int | None = None, *, fresh: bool = True):
        base, how, ver, note = browser.find()
        self.port = port or browser.port_of(base)
        self.how, self.version, self.note = how, ver, note
        self.tab, self.sock, self.cdp = HV._attach(self.port, fresh=fresh)

    def navigate(self, url: str, wait: float = 0.0) -> None:
        self.cdp("Page.enable", {})
        self.cdp("Page.navigate", {"url": url})
        if wait:
            time.sleep(wait)

    def eval(self, expr: str, await_promise: bool = False):
        return HV._ev(self.cdp, expr, await_promise)

    def wait_for(self, expr: str, timeout: float = 20.0, interval: float = 0.3):
        return HV._wait_for(lambda: bool(self.eval(expr)), timeout, interval)

    def close(self) -> None:
        try:
            self.sock.close()
        finally:
            HV._close_tab(self.tab["id"], self.port)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False
