#!/usr/bin/env python
"""doctor.py - check that travelsleuth can run on this machine.

Verifies the Python version, required packages, the pinned fli version, optional
ffmpeg, browser availability for the browser tools, settings, and (with
--online) basic network reachability. Does not start a browser or prompt for
settings, and never books anything.

    python3 scripts/doctor.py            # human-readable
    python3 scripts/doctor.py --json     # machine-readable
    python3 scripts/doctor.py --online   # also test HTTPS reachability
    python3 scripts/doctor.py --selftest

Exit code 0 when no required check failed (warnings are fine), 2 otherwise.
"""
import importlib
import importlib.util
import json
import os
import shutil
import socket
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import fix_path, run_cli  # noqa: E402

fix_path()

REQUIRED = [("fli", "flights"), ("curl_cffi", "curl_cffi"), ("primp", "primp"),
            ("selectolax", "selectolax"), ("PIL", "Pillow")]


def check_python():
    v = sys.version_info
    ok = tuple(v[:2]) >= (3, 10)
    return {"name": "python", "status": "ok" if ok else "fail",
            "detail": f"Python {v.major}.{v.minor}.{v.micro}",
            "fix": None if ok else "install Python 3.10 or later"}


def check_modules():
    missing = [dist for mod, dist in REQUIRED if importlib.util.find_spec(mod) is None]
    if not missing:
        return {"name": "packages", "status": "ok", "detail": "fli, curl_cffi, primp, selectolax, Pillow",
                "fix": None}
    return {"name": "packages", "status": "fail", "detail": "missing: " + ", ".join(missing),
            "fix": "python3 -m pip install -r requirements.txt"}


def check_fli():
    try:
        from importlib.metadata import version
        v = version("flights")
    except Exception:
        return {"name": "fli", "status": "fail", "detail": "flights package not installed",
                "fix": "python3 -m pip install flights==0.9.0"}
    from _common import FLI_PINNED
    if v == FLI_PINNED:
        return {"name": "fli", "status": "ok", "detail": f"flights {v}", "fix": None}
    return {"name": "fli", "status": "warn", "detail": f"flights {v} installed, pinned {FLI_PINNED}",
            "fix": f"python3 -m pip install flights=={FLI_PINNED}"}


def check_ffmpeg():
    exe = os.environ.get("FFMPEG") or shutil.which("ffmpeg")
    if exe and (os.path.exists(exe) or shutil.which(exe)):
        return {"name": "ffmpeg", "status": "ok", "detail": exe, "fix": None}
    return {"name": "ffmpeg", "status": "warn", "detail": "not found (only tripcom_value.py --photos needs it)",
            "fix": "install ffmpeg or set FFMPEG=/path/to/ffmpeg"}


def check_browser():
    """Browser availability WITHOUT launching one."""
    try:
        import browser
    except Exception as e:
        return {"name": "browser", "status": "warn", "detail": f"browser.py failed to import: {e}",
                "fix": "check the scripts folder"}
    want = browser._from_setting()
    if want and want.lower() != "off":
        base = browser._base(want)
        if browser._version(base):
            return {"name": "browser", "status": "ok", "detail": f"FTP_CDP_URL answers at {base}",
                    "fix": None}
        return {"name": "browser", "status": "warn", "detail": f"FTP_CDP_URL points at {base}, nothing answers",
                "fix": "start that browser with --remote-debugging-port, or unset FTP_CDP_URL"}
    for p in browser.COMMON_PORTS:
        if browser._version(f"http://127.0.0.1:{p}", timeout=1):
            return {"name": "browser", "status": "ok", "detail": f"browser already on port {p}",
                    "fix": None}
    if browser._installed_chrome():
        return {"name": "browser", "status": "ok",
                "detail": f"installed: {os.path.basename(browser._installed_chrome())}", "fix": None}
    if shutil.which("agent-browser"):
        return {"name": "browser", "status": "ok", "detail": "agent-browser installed", "fix": None}
    return {"name": "browser", "status": "warn",
            "detail": "no browser found (the browser tools and some flight searches need one)",
            "fix": "install Chrome/Chromium/Edge or agent-browser; best_hotels needs no browser; best_fares needs one only for some searches"}


def check_settings():
    try:
        import settings as S
        p = S.path()
        exists = os.path.exists(p)
        data = S.load(quiet=True)
        return {"name": "settings", "status": "ok" if exists else "warn",
                "detail": f"{p} ({'saved' if exists else 'not saved; using defaults'}) - "
                          f"{data.get('currency')}, {data.get('country')}",
                "fix": None if exists else "python3 scripts/settings.py init"}
    except Exception as e:
        return {"name": "settings", "status": "warn", "detail": f"settings file problem: {e}",
                "fix": "python3 scripts/settings.py show"}


def check_network(online=False):
    if not online:
        return {"name": "network", "status": "ok", "detail": "not checked (use --online)", "fix": None}
    try:
        with socket.create_connection(("www.google.com", 443), timeout=5):
            return {"name": "network", "status": "ok", "detail": "HTTPS reachable (www.google.com:443)",
                    "fix": None}
    except OSError as e:
        return {"name": "network", "status": "warn", "detail": f"no outbound HTTPS: {e}",
                "fix": "check your internet connection or proxy settings"}


def report(online=False):
    checks = [check_python(), check_modules(), check_fli(), check_ffmpeg(),
              check_browser(), check_settings(), check_network(online)]
    return {"checks": checks,
            "ok": sum(c["status"] == "ok" for c in checks),
            "warn": sum(c["status"] == "warn" for c in checks),
            "fail": sum(c["status"] == "fail" for c in checks)}


MARK = {"ok": "[ok]  ", "warn": "[warn]", "fail": "[FAIL]"}


def _main(argv):
    import argparse
    ap = argparse.ArgumentParser(description="Check that travelsleuth can run on this machine.")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--online", action="store_true", help="also test outbound HTTPS")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args(argv)
    if a.selftest:
        return _selftest()
    r = report(online=a.online)
    if a.json:
        print(json.dumps(r, ensure_ascii=False, indent=1))
    else:
        print("travelsleuth doctor")
        for c in r["checks"]:
            print(f"{MARK[c['status']]} {c['name']:9} {c['detail']}")
            if c["status"] != "ok" and c.get("fix"):
                print(f"       fix: {c['fix']}")
        print(f"\n{r['ok']} ok, {r['warn']} warning(s), {r['fail']} failed")
    return 2 if r["fail"] else 0


def _selftest():
    r = report(online=False)
    assert set(r) == {"checks", "ok", "warn", "fail"} and len(r["checks"]) == 7
    assert all(set(c) == {"name", "status", "detail", "fix"} for c in r["checks"])
    assert all(c["status"] in ("ok", "warn", "fail") for c in r["checks"])
    assert check_python()["status"] == "ok"
    missing = check_modules()
    assert missing["status"] == ("ok" if importlib.util.find_spec("primp") else "fail")
    print("doctor selftest ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(run_cli(_main))
