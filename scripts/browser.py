"""Find a browser that the browser-based hotel scripts can drive (Chrome DevTools Protocol).

Order (the first that answers wins):
  1. FTP_CDP_URL: an address you give, "http://127.0.0.1:9222" or "9222".
  2. agent-browser (https://github.com/vercel-labs/agent-browser), if it is on PATH: the tool starts
     its own session "ftp" in a WINDOWED browser placed off-screen and asks it for the address.
  3. A browser that already listens on a common debugging port (9222, 9223, 9229). This can be a
     browser you started yourself, with your own profile and logins: the scripts open, use and close
     their own tabs in it.
  4. An installed Chrome, Chromium or Edge: started with the tool's own profile in an off-screen
     window (never your everyday profile). The profile is kept between runs, in the temp folder.

On Windows, the window of a browser from step 2 or 4 is taken off the taskbar and out of Alt-Tab; the icon can
show for a moment at the start. That browser is closed when the script ends, unless another script has a page
open in it. A browser from step 1 or 3 is never hidden or closed.

Flight searches (gf_browser.py) use step 4 before step 2. In a test on 28 Dec 2026, Google's flight page
showed fares in 16 of 16 loads in the installed Chrome, and in 5 of 16 loads in agent-browser.

Why windowed and not headless: in a test on 16 Dec 2026, Booking.com sent headless Chrome a search
page with no hotels in it (0 results, no error), and sent the same page with 15-25 hotels to a
windowed Chrome. A headless browser therefore gives a quiet wrong answer, not an error. Every probe
returns a note when it finds a headless browser, and the scripts print it.

The scripts never attach to a browser you did not point them at, except the common ports in step 3.
Set FTP_CDP_URL=off to disable step 3 and 4 (agent-browser or your own address only).

    python browser.py            # show which browser would be used, then stop
    python browser.py --selftest # offline checks
"""
import atexit
import contextlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import utf8_stdio  # noqa: E402
from provider_api import ProviderError  # noqa: E402

utf8_stdio()
COMMON_PORTS = (9222, 9223, 9229)
AB_SESSION = "ftp"
OFFSCREEN = "--window-position=-32000,-32000"


class NoBrowser(ProviderError):
    """No usable browser/CDP endpoint: a source fault, never an empty result."""

    def __init__(self, message, *, retryable=False):
        super().__init__("browser", message, retryable=retryable)


def _version(base, timeout=3):
    """GET <base>/json/version; returns the dict or None."""
    try:
        with urllib.request.urlopen(base.rstrip("/") + "/json/version", timeout=timeout) as r:
            d = json.load(r)
        return d if "Browser" in d else None
    except Exception:
        return None


def _base(addr):
    """Accept '9222', '127.0.0.1:9222', 'http://..', 'ws://host:port/devtools/browser/..'."""
    a = str(addr).strip()
    if a.isdigit():
        return f"http://127.0.0.1:{a}"
    if a.startswith(("ws://", "wss://")):
        hostport = a.split("://", 1)[1].split("/", 1)[0]
        return f"http://{hostport}"
    if "://" not in a:
        return f"http://{a}"
    return a.rstrip("/")


def port_of(base):
    """The port of a browser on THIS computer. The scripts connect to 127.0.0.1:<port>, so an address on
    another computer is refused: its port number alone would drive whatever listens on that port here."""
    u = urllib.parse.urlsplit(base)
    if u.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise NoBrowser(f"the browser address {base} is on another computer. The scripts only drive a browser on "
                        "this one: forward the port here (ssh -L 9222:127.0.0.1:9222 host) and set FTP_CDP_URL=9222")
    if not u.port:
        raise NoBrowser(f"the browser address {base} has no port (example: FTP_CDP_URL=9222)")
    return u.port


def headless_note(ver):
    ua = (ver or {}).get("User-Agent", "")
    if "HeadlessChrome" in ua:
        return ("this browser runs headless: Booking.com returned no hotels to headless Chrome in testing. "
                "Use a windowed browser (agent-browser --headed, or let the tool start Chrome).")
    return None


def _from_setting():
    return os.environ.get("FTP_CDP_URL", "").strip()


def _user32():
    """Windows' window functions, with their types set."""
    import ctypes
    from ctypes import wintypes as wt
    u = ctypes.WinDLL("user32")
    u.proc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    u.get = getattr(u, "GetWindowLongPtrW", u.GetWindowLongW)  # 32-bit Python has only the second name
    u.put = getattr(u, "SetWindowLongPtrW", u.SetWindowLongW)
    u.EnumWindows.argtypes = [u.proc, wt.LPARAM]
    u.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    u.IsWindowVisible.argtypes = u.IsIconic.argtypes = [wt.HWND]
    u.GetWindow.argtypes, u.GetWindow.restype = [wt.HWND, wt.UINT], wt.HWND
    u.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    u.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
    u.get.argtypes, u.get.restype = [wt.HWND, ctypes.c_int], ctypes.c_ssize_t
    u.put.argtypes, u.put.restype = [wt.HWND, ctypes.c_int, ctypes.c_ssize_t], ctypes.c_ssize_t
    return u


_EXSTYLE, _TOOL, _APP, _OWNER = -20, 0x80, 0x40000, 4


def _icon_windows():
    """[(window, process id)] of every window that has a taskbar icon, by Windows' own rule."""
    import ctypes
    from ctypes import wintypes as wt
    u, out = _user32(), []

    def each(h, _):
        if u.IsWindowVisible(h):
            ex = u.get(h, _EXSTYLE)
            if ex & _APP or (not u.GetWindow(h, _OWNER) and not ex & _TOOL):
                p = wt.DWORD()
                u.GetWindowThreadProcessId(h, ctypes.byref(p))
                out.append((h, p.value))
        return True
    u.EnumWindows(u.proc(each), 0)
    return out


def _take_off_taskbar(windows):
    """Mark the windows as tool windows: no taskbar icon, not in Alt-Tab. The page still counts as visible."""
    u = _user32()
    for h in windows:
        u.ShowWindow(h, 0)
        u.put(h, _EXSTYLE, (u.get(h, _EXSTYLE) | _TOOL) & ~_APP)
        u.ShowWindow(h, 8)  # show it again without taking the focus


def _off_screen(h):
    """Opened at the OFFSCREEN position. A minimized window reports that position too, so it does not count.
    On a scaled display Windows reports smaller numbers (-26214 at 125%), so the limit covers up to 400%."""
    import ctypes
    from ctypes import wintypes as wt
    u, r = _user32(), wt.RECT()
    return not u.IsIconic(h) and bool(u.GetWindowRect(h, ctypes.byref(r))) and r.left <= -8000 and r.top <= -8000


def _exe_of(pid):
    """Path of the program that process `pid` runs, or ""."""
    import ctypes
    from ctypes import wintypes as wt
    k = ctypes.WinDLL("kernel32")
    k.OpenProcess.argtypes, k.OpenProcess.restype = [wt.DWORD, wt.BOOL, wt.DWORD], wt.HANDLE
    k.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
    k.CloseHandle.argtypes = [wt.HANDLE]
    h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf, n = ctypes.create_unicode_buffer(1024), wt.DWORD(1024)
        return buf.value if k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)) else ""
    finally:
        k.CloseHandle(h)


def _hide_icon(pid, wait=0.0):
    """Windows: take the windows of process `pid` off the taskbar and out of Alt-Tab. Waits up to `wait` s for
    the first window. True when a window was changed. A failure only means that the icon stays."""
    if sys.platform != "win32" or not pid:
        return False
    try:
        end = time.time() + wait
        while True:
            found = [h for h, p in _icon_windows() if p == pid]
            if found or time.time() >= end:
                break
            time.sleep(0.05)
        _take_off_taskbar(found)
        return bool(found)
    except Exception:
        return False


@contextlib.contextmanager
def _hide_agent_browser_icon():
    """Windows: hide the window that agent-browser opens inside this block, as soon as it appears. The open
    command returns 2-3 s after that, and only then is the process id known. So the window is recognised: new,
    off the screen, and of agent-browser's own Chrome."""
    if sys.platform != "win32":
        yield
        return
    stop = threading.Event()
    try:
        before = {h for h, _ in _icon_windows()}
    except Exception:
        yield
        return

    def watch():
        try:
            while not stop.is_set():
                new = [h for h, p in _icon_windows()
                       if h not in before and _off_screen(h) and "agent-browser" in _exe_of(p).lower()]
                if new:
                    _take_off_taskbar(new)
                    return
                stop.wait(0.05)
        except Exception:
            pass  # the icon stays until _hide_icon() runs
    t = threading.Thread(target=watch, daemon=True)
    t.start()
    try:
        yield
    finally:
        stop.set()
        t.join(2)


def _browser_pid(base):
    """Process id of the browser at `base`, or None."""
    try:
        import hotel_verify as hv
        s = hv._ws(_version(base), port_of(base))
        try:
            info = hv._mk(s)("SystemInfo.getProcessInfo")["result"]["processInfo"]
        finally:
            s.close()
        return next((p["id"] for p in info if p["type"] == "browser"), None)
    except Exception:
        return None


def _agent_browser():
    exe = shutil.which("agent-browser")
    if not exe:
        return None
    def ab(*args, timeout=60):
        cmd = [exe, "--session", AB_SESSION, *args]
        try:
            return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8",
                                  errors="replace")
        except (subprocess.TimeoutExpired, OSError):  # hangs or cannot start: find() tries the next browser
            return subprocess.CompletedProcess(cmd, 1, "", "")
    r = ab("get", "cdp-url", timeout=15)
    url = (r.stdout or "").strip().splitlines()[-1:] if r.returncode == 0 else []
    if not (url and url[0].startswith("ws")):
        with _hide_agent_browser_icon():
            ab("--headed", "--args", OFFSCREEN, "open", "about:blank")
        r = ab("get", "cdp-url", timeout=15)
        url = (r.stdout or "").strip().splitlines()[-1:] if r.returncode == 0 else []
        if url and url[0].startswith("ws"):
            _hide_icon(_browser_pid(_base(url[0])), wait=2)
    if url and url[0].startswith("ws"):
        return _base(url[0])
    return None


def _installed_chrome():
    cands = []
    if sys.platform == "win32":
        for root in (os.environ.get("PROGRAMFILES", r"C:\Program Files"),
                     os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
                     os.environ.get("LOCALAPPDATA", "")):  # per-user Chrome install dir
            cands += [os.path.join(root, r"Google\Chrome\Application\chrome.exe"),
                      os.path.join(root, r"Chromium\Application\chrome.exe"),
                      os.path.join(root, r"Microsoft\Edge\Application\msedge.exe")]
    elif sys.platform == "darwin":
        cands += ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                  "/Applications/Chromium.app/Contents/MacOS/Chromium",
                  "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"]
    else:
        cands += [shutil.which(n) or "" for n in ("google-chrome", "google-chrome-stable", "chromium",
                                                   "chromium-browser", "microsoft-edge")]
    return next((c for c in cands if c and os.path.exists(c)), None)


def _free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close()
    return p


def _launch(exe):
    prof = os.path.join(tempfile.gettempdir(), "travelsleuth-browser")
    os.makedirs(prof, exist_ok=True)
    # Reuse a browser still running from a previous run: a second launch on the same profile hands off
    # to it and ignores our port. We save the port ourselves, because Chrome 159 writes its own
    # DevToolsActivePort file only when it chooses the port (seen on 28 Dec 2026).
    saved = os.path.join(prof, "travelsleuth-port")
    try:
        with open(saved) as f:
            old = f"http://127.0.0.1:{int(f.readline().strip())}"
        if _version(old, timeout=2):
            return old, None
    except (OSError, ValueError):
        pass
    port = _free_port()
    args = [exe, f"--remote-debugging-port={port}", f"--user-data-dir={prof}", OFFSCREEN,
            "--window-size=1280,900", "--no-first-run", "--no-default-browser-check", "about:blank"]
    if sys.platform.startswith("linux") and not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        return None, "no display: a windowed browser cannot start here (try xvfb-run, or agent-browser --headed)"
    kw = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if sys.platform == "win32":
        kw["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    proc = subprocess.Popen(args, **kw)
    _hide_icon(getattr(proc, "pid", None), wait=3)
    base = f"http://127.0.0.1:{port}"
    for _ in range(20):
        time.sleep(0.5)
        if _version(base):
            try:
                with open(saved, "w") as f:
                    f.write(str(port))
            except OSError:
                pass  # this run still works; only the next one cannot reuse the browser
            return base, None
    proc.terminate()  # left running, it would keep the profile busy and block the next start too
    return None, "started the browser but it did not answer on its debugging port"


def find(launch=True, installed_first=False):
    """Return (base_url, how, version_dict, note). Raises NoBrowser with setup steps.
    installed_first: try the installed Chrome, Chromium or Edge before agent-browser."""
    want = _from_setting()
    if want and want.lower() != "off":
        base = _base(want)
        v = _version(base)
        if not v:
            raise NoBrowser(f"FTP_CDP_URL / browser setting points at {base}, but nothing answers there.")
        return base, "your setting", v, headless_note(v)
    if installed_first and launch and want.lower() != "off":
        exe = _installed_chrome()
        base, err = _launch(exe) if exe else (None, None)
        if err:  # agent-browser rarely gets fares from Google, and waiting for it can take 90 s
            raise NoBrowser(err)
        v = _version(base) if base else None
        if v:
            return base, f"started {os.path.basename(exe)} (empty profile, off-screen)", v, headless_note(v)
    base = _agent_browser()
    if base:
        v = _version(base)
        if v:
            return base, "agent-browser", v, headless_note(v)
    if want.lower() != "off":
        for p in COMMON_PORTS:
            v = _version(f"http://127.0.0.1:{p}", timeout=1)
            if v:
                return f"http://127.0.0.1:{p}", f"browser already on port {p}", v, headless_note(v)
        exe = _installed_chrome() if launch else None
        if exe:
            base, err = _launch(exe)
            if base:
                v = _version(base)
                return base, f"started {os.path.basename(exe)} (empty profile, off-screen)", v, headless_note(v)
            raise NoBrowser(err)
    raise NoBrowser(
        "no browser found. This script reads hotel pages in a real browser. Do one of:\n"
        "  - install agent-browser:  npm i -g agent-browser && agent-browser install\n"
        "  - install Google Chrome, Chromium or Microsoft Edge\n"
        "  - start a browser yourself with --remote-debugging-port=9222 and set FTP_CDP_URL=9222\n"
        "The keyless hotel search (best_hotels.py) needs no browser.")


def _pages(base):
    with urllib.request.urlopen(base + "/json", timeout=3) as r:
        return [t.get("url", "") for t in json.load(r) if t.get("type") == "page"]


def _send_close(base):
    import hotel_verify as hv
    hv._attach(port_of(base), fresh=True)[2]("Browser.close")


def _close(base):
    """Close the tool's own browser, unless another script has a page open in it."""
    try:
        if any(u != "about:blank" for u in _pages(base)):
            return
        _send_close(base)
    except Exception:  # Chrome drops the connection while it closes, or it was closed already
        pass
    end = time.time() + 5
    while _version(base, timeout=1) and time.time() < end:
        time.sleep(0.2)
    time.sleep(1)  # let it release the profile: a start in this moment would be handed to the closing browser


_closing = set()


def _close_later(how):
    if how in _closing:
        return
    _closing.add(how)
    if how == "agent-browser":
        exe = shutil.which("agent-browser")
        atexit.register(lambda: subprocess.run([exe, "--session", AB_SESSION, "close"], capture_output=True, timeout=20))
    else:
        atexit.register(lambda: [_close(b) for b in _started])


_started = set()  # addresses of the browser that _launch started or found again


def port(launch=True, quiet=False, installed_first=False):
    """Port number for scripts that take --port. Prints which browser on stderr unless quiet."""
    base, how, v, note = find(launch=launch, installed_first=installed_first)
    if how == "agent-browser" or how.startswith("started "):
        if how != "agent-browser":
            _started.add(base)
        _close_later(how)
    if not quiet:
        print(f"browser: {how} ({(v or {}).get('Browser', '?')}) at {base}", file=sys.stderr)
        if note:
            print(f"⚠️ {note}", file=sys.stderr)
    return port_of(base)


def _selftest():
    assert _base("9222") == "http://127.0.0.1:9222"
    assert _base("127.0.0.1:9333") == "http://127.0.0.1:9333"
    assert _base("ws://127.0.0.1:54335/devtools/browser/abc") == "http://127.0.0.1:54335"
    assert _base("http://localhost:9222/") == "http://localhost:9222"
    assert port_of("http://127.0.0.1:54335") == 54335
    assert headless_note({"User-Agent": "Mozilla/5.0 HeadlessChrome/157.0.0.0"})
    assert headless_note({"User-Agent": "Mozilla/5.0 Chrome/157.0.0.0"}) is None
    os.environ["FTP_CDP_URL"] = "127.0.0.1:1"  # nothing listens on port 1
    try:
        find()
        raise AssertionError("a dead FTP_CDP_URL must raise")
    except NoBrowser as e:
        assert "nothing answers" in str(e)
    finally:
        del os.environ["FTP_CDP_URL"]
    # a second run must find the browser of the first run, not start it again (Chrome then ignores the new port)
    global _version
    real, started, up = (_version, subprocess.Popen, tempfile.gettempdir), [], set()
    with tempfile.TemporaryDirectory() as tmp:
        try:
            def popen(args, **kw):
                started.append(args)
                up.add("http://127.0.0.1:" + args[1].split("=")[1])
            _version = lambda base, timeout=3: {"Browser": "x"} if base in up else None  # noqa: E731
            subprocess.Popen, tempfile.gettempdir = popen, lambda: tmp
            os.environ.setdefault("DISPLAY", ":0")
            first = _launch("chrome")
            assert first[0] and _launch("chrome") == first and len(started) == 1, (first, len(started))
            up.clear()  # the browser was closed: start a new one
            assert _launch("chrome")[0] in up and len(started) == 2
        finally:
            _version, subprocess.Popen, tempfile.gettempdir = real
    print("ALL TESTS PASSED")


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    if "--selftest" in sys.argv:
        _selftest()
    else:
        try:
            base, how, v, note = find()
            print(f"{how}: {v.get('Browser')} at {base}")
            if note:
                print(f"⚠️ {note}")
        except NoBrowser as e:
            sys.exit(str(e))
