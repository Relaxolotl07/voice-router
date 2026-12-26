"""The app shell: the page in its own window (Chrome app mode), a tray icon, and the start-at-login entry.

    hunter-voice startup on     start hidden at every login (HKCU Run value "hunter-voice"): server, tray icon, window minimized
    hunter-voice startup off    remove it

Why a browser window and not a native app: the browser's echo cancellation is the only thing that keeps the mic from
hearing the speakers. The window uses its own Chrome profile (%LOCALAPPDATA%\\hunter-voice\\chrome) so its flags always
apply: audio and the mic start without a tap, the mic is granted in that profile's settings (allow_mic), and it keeps
running when minimized (the page is the ears, so the window has to stay open for the wake word; closing it stops
listening until Open in the tray).

Chrome, and never through the Windows shell: this PC's Explorer policy (DisallowRun: DisableEdge = msedge.exe, set
2025-12-11) answers any shell launch of Edge with "This operation has been cancelled due to restrictions in effect on
this computer". The browser is always started by its full path. Edge is used only if Chrome is missing.
"""
from __future__ import annotations

import ctypes, os, subprocess, sys, threading, time
from ctypes import wintypes
from pathlib import Path

HERE = Path(__file__).parent.resolve()
TITLE = "voice · claude"          # the page's <title>; the window is found by it
APPDATA = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "hunter-voice"   # one browser profile per browser, below this
RUN_KEY, RUN_NAME = r"Software\Microsoft\Windows\CurrentVersion\Run", "hunter-voice"
SIZE = "560,880"
BROWSERS = [("chrome", [r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
                        r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
                        r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"]),
            ("edge", [r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
                      r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"])]

user32 = ctypes.windll.user32 if sys.platform == "win32" else None


def browser() -> tuple[str, Path] | None:
    """(full path, profile dir) of the browser for the window: Chrome, else Edge."""
    for name, paths in BROWSERS:
        for p in paths:
            p = os.path.expandvars(p)
            if Path(p).exists():
                return p, APPDATA / name
    return None


def find_window() -> int | None:
    """The app window's handle: a visible top-level window whose title ends with TITLE (the page prefixes its state)."""
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        n = user32.GetWindowTextLengthW(hwnd)
        if n and user32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            if buf.value.endswith(TITLE):
                found.append(hwnd)
        return True

    user32.EnumWindows(each, 0)
    return found[0] if found else None


def open_window(url: str, minimized: bool = False):
    """Bring the window forward, or open it (minimized at login, so it listens without getting in the way)."""
    hwnd = find_window()
    if hwnd:
        if not minimized:
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            user32.SetForegroundWindow(hwnd)
        return
    found = browser()
    if not found:
        print(f"  no Chrome or Edge for the voice window; open {url} in any browser", flush=True)
        return
    exe, profile = found
    allow_mic(url, profile)
    subprocess.Popen([exe, f"--user-data-dir={profile}", f"--app={url}", f"--window-size={SIZE}", "--no-first-run",
                      "--no-default-browser-check", "--autoplay-policy=no-user-gesture-required",
                      "--disable-background-timer-throttling", "--disable-renderer-backgrounding",
                      "--disable-backgrounding-occluded-windows"],
                     creationflags=0x00000008 | 0x00000200, close_fds=True)  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    if minimized:
        def tuck():
            for _ in range(100):
                h = find_window()
                if h:
                    user32.ShowWindow(h, 6)  # SW_MINIMIZE
                    return
                time.sleep(0.15)
        threading.Thread(target=tuck, daemon=True).start()


def allow_mic(url: str, profile: Path):
    """Grant the page the mic in the window's own profile, so it never asks (and so the login start, minimized, can
    listen). Written only while that profile isn't running; the browser rewrites the file on exit."""
    import json
    origin = url.rstrip("/")
    prefs = profile / "Default" / "Preferences"
    prefs.parent.mkdir(parents=True, exist_ok=True)
    try:
        data = json.loads(prefs.read_text(encoding="utf-8")) if prefs.exists() else {}
    except (OSError, ValueError):
        data = {}
    exc = data.setdefault("profile", {}).setdefault("content_settings", {}).setdefault("exceptions", {})
    key = f"{origin},*"
    if exc.get("media_stream_mic", {}).get(key, {}).get("setting") == 1:
        return
    exc.setdefault("media_stream_mic", {})[key] = {"last_modified": str(int((time.time() + 11644473600) * 1e6)), "setting": 1}
    prefs.write_text(json.dumps(data), encoding="utf-8")


def close_window():
    hwnd = find_window()
    if hwnd:
        user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE


ALERT_COLORS = {"hit": ((255, 150, 140), (176, 28, 36)), "near": ((255, 226, 150), (214, 140, 30))}


def icon_image(muted=False, alert=None):
    """A small glowing orb, clay (grey when muted; red when out of usage, amber near it), drawn so no image file is
    needed."""
    from PIL import Image, ImageDraw, ImageFilter
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    inner, outer = ALERT_COLORS.get(alert) or (((190, 184, 178), (92, 86, 82)) if muted else ((255, 206, 180), (196, 84, 96)))
    for i in range(28, 0, -1):
        t = i / 28
        c = tuple(int(inner[j] * (1 - t) + outer[j] * t) for j in range(3))
        d.ellipse([32 - i - 2, 32 - i - 2, 32 + i - 2, 32 + i - 2], fill=c + (255,))
    return img.filter(ImageFilter.SMOOTH_MORE)


class Tray:
    """The tray icon: Open (also a left click), Mute, Quit. Callbacks run on the tray's own thread."""

    def __init__(self, on_open, on_mute, on_quit, is_muted, on_ptt=None, is_ptt=None):
        import pystray
        self.pystray, self.is_muted = pystray, is_muted
        menu = pystray.Menu(pystray.MenuItem("Open", lambda: on_open(), default=True),
                            pystray.MenuItem("Mute", lambda: on_mute(), checked=lambda item: is_muted()),
                            pystray.MenuItem("Push to talk", lambda: on_ptt and on_ptt(),
                                             checked=lambda item: bool(is_ptt and is_ptt()), visible=on_ptt is not None),
                            pystray.Menu.SEPARATOR,
                            pystray.MenuItem("Quit", lambda: on_quit()))
        self.icon = pystray.Icon(RUN_NAME, icon_image(), TITLE, menu)
        self.text, self.alert, self.alert_text, self.usage = "", None, "", ""
        threading.Thread(target=self.icon.run, daemon=True).start()

    def status(self, text):
        self.text = text
        self._draw()

    def set_alert(self, level=None, text=""):
        """A usage-limit alert ("hit" or "near") that stays over every status until cleared (level None)."""
        self.alert, self.alert_text = level, text
        self._draw()

    def set_usage(self, usage: str):
        if usage != self.usage:
            self.usage = usage
            self._draw()

    def _draw(self):
        try:
            title = f"{TITLE}: {self.alert_text or self.text}" + (f" ({self.usage})" if self.usage else "")
            self.icon.title = title[:127]  # the Windows tooltip limit
            self.icon.icon = icon_image(self.is_muted(), self.alert)
        except Exception:
            pass

    def stop(self):
        try:
            self.icon.stop()
        except Exception:
            pass


def startup_command() -> str:
    pyw = Path(sys.executable).with_name("pythonw.exe")
    return f'"{pyw if pyw.exists() else sys.executable}" "{HERE / "voice_router.py"}" --tray'


def startup(on: bool) -> str:
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE) as k:
        if on:
            winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, startup_command())
            return f"starts at login: HKCU\\{RUN_KEY} {RUN_NAME} = {startup_command()}"
        try:
            winreg.DeleteValue(k, RUN_NAME)
            return "removed: it no longer starts at login"
        except FileNotFoundError:
            return "it wasn't set to start at login"
