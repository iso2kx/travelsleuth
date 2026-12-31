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
show for a moment at the start. That browser is closed when the last script that uses it ends. On Windows this
also holds for a script that is killed; on other systems a killed script leaves it open until the next run ends.
A browser from step 1 or 3 is never hidden or closed.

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


def _listens(base):
    """False when nothing listens on that port of this computer. Windows can need 2 s to refuse a connection to a
    closed port; an open one answers at once. Any other address gives True: port_of() explains what is wrong with it."""
    try:
        u = urllib.parse.urlsplit(base)
        if u.hostname not in ("127.0.0.1", "localhost", "::1") or not u.port:
            return True
        socket.create_connection((u.hostname, u.port), timeout=0.3).close()
        return True
    except (OSError, ValueError):
        return False


def _version(base, timeout=3):
    """GET <base>/json/version; returns the dict or None."""
    if not _listens(base):
        return None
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


def _profile():
    """The tool's own browser profile. In the user's cache folder, not in a shared temp folder: another
    user of the computer could make that folder first and put the port of a fake browser in it."""
    from settings import user_path
    return user_path("cache", "browser")


_own_ports = set()  # browsers that this run started or shares with another run of the tool


def is_ours(port):
    """Whether the browser on `port` is one that this tool started, not one that the user opened."""
    if int(port) in _own_ports:
        return True
    try:
        with open(os.path.join(_profile(), "travelsleuth-port")) as f:
            return int(f.readline().strip()) == int(port)
    except (OSError, ValueError):
        return False


def _launch(exe):
    prof = _profile()
    os.makedirs(prof, mode=0o700, exist_ok=True)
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
    end = time.time() + 45  # a busy computer can need this long for a first start
    ended = False
    while time.time() < end:
        time.sleep(0.1)
        if _version(base):
            try:
                with open(saved, "w") as f:
                    f.write(str(port))
            except OSError:
                pass  # this run still works; only the next one cannot reuse the browser
            return base, None
        if not ended and proc.poll() is not None:  # handed over to a browser that has this profile, or crashed
            ended = True
            end = min(end, time.time() + 15)  # an administrator's Chrome starts itself again: give that one time
    if ended:
        return None, ("the browser ended at once. Probably a browser without a debugging port already uses the "
                      f"tool's profile ({prof}): close it, then run again")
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


def _users_dir():
    from settings import user_path
    return user_path("cache", "browser-users")


def _try_lock(f):
    """Lock the open file without waiting. The system drops the lock when the process ends, also when it is killed."""
    try:
        if sys.platform == "win32":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


@contextlib.contextmanager
def _one_at_a_time(wait):
    """One script at a time starts or closes a browser, so none is handed a browser that is closing.
    After `wait` s, or without a folder to write in, it goes on without the lock."""
    f = None
    try:
        os.makedirs(_users_dir(), exist_ok=True)
        f = open(os.path.join(_users_dir(), "lock"), "a+")
        end = time.time() + wait
        while not _try_lock(f) and time.time() < end:
            time.sleep(0.1)
    except OSError:
        pass
    try:
        yield
    finally:
        if f:
            f.close()  # drops the lock


_mine = {}  # address -> this script's locked file: "I use this browser"


def _join(base):
    if base in _mine:
        return
    try:
        os.makedirs(_users_dir(), exist_ok=True)
        f = open(os.path.join(_users_dir(), f"{port_of(base)}-{os.getpid()}"), "a+")
        _try_lock(f)
        _mine[base] = f
    except OSError:
        pass


def _others(base):
    """True when another running script uses the browser. Files of ended scripts are removed."""
    found = False
    try:
        names = os.listdir(_users_dir())
    except OSError:
        return False
    for name in names:
        if name.startswith(f"{port_of(base)}-"):
            path = os.path.join(_users_dir(), name)
            try:
                with open(path, "a+") as f:
                    if not _try_lock(f):
                        found = True
                        continue
                os.remove(path)
            except OSError:
                pass
    return found


def _leave(base, how):
    """This script is done with the browser: close it, unless another script still uses it."""
    with _one_at_a_time(30):
        f = _mine.pop(base, None)
        if f:
            f.close()
        if not _others(base):
            _shut(base, how)


_jobs = {}


def _end_with_us(base):
    """Windows: the browser ends when no script that uses it is left, also when the scripts are killed. Each
    script holds a handle of one named job object; Windows ends the browser when the last handle is gone."""
    if sys.platform != "win32" or base in _jobs:
        return
    try:
        import ctypes
        from ctypes import wintypes as wt
        pid = _browser_pid(base)
        if not pid:
            return

        class Basic(ctypes.Structure):
            _fields_ = [("t1", ctypes.c_int64), ("t2", ctypes.c_int64), ("LimitFlags", wt.DWORD),
                        ("s1", ctypes.c_size_t), ("s2", ctypes.c_size_t), ("n", wt.DWORD),
                        ("affinity", ctypes.c_size_t), ("prio", wt.DWORD), ("sched", wt.DWORD)]

        class Extended(ctypes.Structure):
            _fields_ = [("basic", Basic), ("io", ctypes.c_uint64 * 6), ("m", ctypes.c_size_t * 4)]
        k = ctypes.WinDLL("kernel32")
        k.CreateJobObjectW.argtypes, k.CreateJobObjectW.restype = [ctypes.c_void_p, wt.LPCWSTR], wt.HANDLE
        k.SetInformationJobObject.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD]
        k.OpenProcess.argtypes, k.OpenProcess.restype = [wt.DWORD, wt.BOOL, wt.DWORD], wt.HANDLE
        k.AssignProcessToJobObject.argtypes = [wt.HANDLE, wt.HANDLE]
        k.IsProcessInJob.argtypes = [wt.HANDLE, wt.HANDLE, ctypes.POINTER(wt.BOOL)]
        k.CloseHandle.argtypes = [wt.HANDLE]
        job = k.CreateJobObjectW(None, f"Local\\travelsleuth-browser-{pid}")  # opens it when it exists
        if not job:
            return
        info = Extended()
        info.basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        k.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
        h = k.OpenProcess(0x0100 | 0x0001 | 0x1000, False, pid)  # set quota, terminate, query
        if h:
            inside = wt.BOOL()
            if not (k.IsProcessInJob(h, job, ctypes.byref(inside)) and inside.value):
                k.AssignProcessToJobObject(job, h)
            k.CloseHandle(h)
        _jobs[base] = job  # never closed by us: the end of this process closes it
    except Exception:
        pass  # the normal way to close it still works


def _send_close(base):
    import hotel_verify as hv
    hv._attach(port_of(base), fresh=True)[2]("Browser.close")


def _shut(base, how):
    """Close the tool's own browser."""
    try:
        if how == "agent-browser":
            subprocess.run([shutil.which("agent-browser"), "--session", AB_SESSION, "close"], capture_output=True, timeout=20)
        else:
            _send_close(base)
    except Exception:  # Chrome drops the connection while it closes, or it was closed already
        pass
    end = time.time() + 5
    while _version(base, timeout=1) and time.time() < end:
        time.sleep(0.2)
    time.sleep(1)  # let it release the profile: a start in this moment would be handed to the closing browser


_closing = {}  # address -> how it was started


def _close_later(base, how):
    """Count this script as a user of the tool's own browser, and leave it when the script ends."""
    _join(base)
    _end_with_us(base)
    if base not in _closing:
        _closing[base] = how
        atexit.register(close_now)


def close_now():
    """Leave the tool's own browser: at the end of the script, or before when it needs no more pages. A later
    port() call starts or joins one again."""
    while _closing:
        _leave(*_closing.popitem())


def _find_and_join(**kw):
    """find(), and the tool's own browser is closed when its last user ends."""
    with _one_at_a_time(120):  # a first start can take 90 s
        base, how, v, note = find(**kw)
        if how == "agent-browser" or how.startswith("started "):
            _own_ports.add(port_of(base))
            _close_later(base, how)
    return base, how, v, note


def port(launch=True, quiet=False, installed_first=False):
    """Port number for scripts that take --port. Prints which browser on stderr unless quiet."""
    base, how, v, note = _find_and_join(launch=launch, installed_first=installed_first)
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
    global _version, _profile
    real, started, up = (_version, subprocess.Popen, _profile), [], set()
    with tempfile.TemporaryDirectory() as tmp:
        try:
            def popen(args, **kw):
                started.append(args)
                up.add("http://127.0.0.1:" + args[1].split("=")[1])
            _version = lambda base, timeout=3: {"Browser": "x"} if base in up else None  # noqa: E731
            subprocess.Popen, _profile = popen, lambda: tmp
            os.environ.setdefault("DISPLAY", ":0")
            first = _launch("chrome")
            assert first[0] and _launch("chrome") == first and len(started) == 1, (first, len(started))
            up.clear()  # the browser was closed: start a new one
            assert _launch("chrome")[0] in up and len(started) == 2
        finally:
            _version, subprocess.Popen, _profile = real
    print("ALL TESTS PASSED")


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    if "--selftest" in sys.argv:
        _selftest()
    elif {"-h", "--help"} & set(sys.argv[1:]):
        print(__doc__)
    else:
        try:
            base, how, v, note = _find_and_join()
            print(f"{how}: {v.get('Browser')} at {base}")
            if note:
                print(f"⚠️ {note}")
        except NoBrowser as e:
            sys.exit(str(e))
