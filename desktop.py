"""Computer use on his desktop, batched (Hunter, 2026-09-29): one call runs a sequence of actions and returns one
screenshot at the end, instead of a tool call and a screenshot per click.

    curl -s http://127.0.0.1:8790/act -d '{"actions": [{"click": [812, 440]}, {"type": "hello"}, {"key": "enter"}]}'

Coordinates are pixels in the image the router last looked at: the /screen image of all monitors (the default
"space"), or of one monitor ("space": "1" / "2"), or full resolution ("full": true). The answer says what ran and
where the new screenshot is, in the same space.

Actions (one key per action):
    {"click": [x, y]}  +"button": "right"|"middle", +"double": true      {"move": [x, y]}
    {"drag": [[x1, y1], [x2, y2]]}                                        {"scroll": [x, y, notches]}  (negative: down)
    {"type": "text"}   (unicode; \\n is Enter, \\t is Tab)                {"key": "ctrl+shift+t"} / "enter" / "win+r"
    {"wait": 500}      (ms)                                               {"focus": "part of a window title"}

Why our own, not Windows-MCP (measured 2026-09-29 on this machine): no batching there (each click is its own tool
call, so a model round trip per action), a no-op mouse move took about 510 ms, the UI-tree snapshot 1.2 s warm and
12.9 s cold. Here an action takes milliseconds and the screenshot about 0.2 s.

Safety: if the real cursor moves away from where the last action left it (he grabbed the mouse, at the desk or
through Jump Desktop), the batch stops there. Input can't reach elevated (admin) windows or a locked screen.

A sleeping monitor is woken first (wake_display, at the start of every batch and every screenshot()); a locked
session is never touched: the answer is "screen is locked" and nothing runs (Hunter, 2026-12-17: "Can you not wake the
screen yourself?").
"""
from __future__ import annotations

import ctypes, time
from ctypes import wintypes

import screen

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
try:  # physical pixels everywhere, so the screenshot, the monitor rects and the cursor agree
    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
except Exception:
    pass

ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class _U(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("pad", ctypes.c_byte * 32)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


MOUSE, KEYBOARD = 0, 1
KEYUP, UNICODE, EXTENDED = 0x2, 0x4, 0x1
BUTTONS = {"left": (0x2, 0x4), "right": (0x8, 0x10), "middle": (0x20, 0x40)}
WHEEL, HWHEEL = 0x800, 0x1000
VK = {"ctrl": 0x11, "control": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B, "cmd": 0x5B, "enter": 0x0D, "return": 0x0D,
      "tab": 0x09, "esc": 0x1B, "escape": 0x1B, "space": 0x20, "backspace": 0x08, "delete": 0x2E, "del": 0x2E,
      "insert": 0x2D, "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22, "up": 0x26, "down": 0x28,
      "left": 0x25, "right": 0x27, "capslock": 0x14, "printscreen": 0x2C, "menu": 0x5D,
      **{f"f{i}": 0x6F + i for i in range(1, 25)}}
EXTENDED_VK = {0x2E, 0x2D, 0x24, 0x23, 0x21, 0x22, 0x26, 0x28, 0x25, 0x27, 0x5B, 0x5D}
MOVED_TOO_FAR = 40  # px: the cursor isn't where we left it: a person took the mouse
ELEMENTS: dict[int, dict] = {}  # the last /elements read (uia.py), by index, for {"click": "#12"}


def _send(*inputs):
    arr = (INPUT * len(inputs))(*inputs)
    user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))


def _mouse(flags, data=0):
    return INPUT(MOUSE, _U(mi=MOUSEINPUT(0, 0, data & 0xFFFFFFFF, flags, 0, 0)))


def _key(vk=0, up=False, scan=0, uni=False):
    flags = (KEYUP if up else 0) | (UNICODE if uni else 0) | (EXTENDED if vk in EXTENDED_VK else 0)
    return INPUT(KEYBOARD, _U(ki=KEYBDINPUT(vk, scan, flags, 0, 0)))


def _set_cursor(x, y):
    user32.SetCursorPos(int(x), int(y))


def cursor() -> tuple[int, int]:
    p = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


def vk_of(name: str) -> int:
    n = name.strip().lower()
    if n in VK:
        return VK[n]
    if len(n) == 1:
        r = user32.VkKeyScanW(ord(n))
        if r != -1:
            return r & 0xFF
    raise ValueError(f"unknown key {name!r}")


class Space:
    """Image pixels <-> virtual-desktop pixels for the image the router last saw in this space (/screen or /act with
    the same monitor/full settings): the geometry recorded with that screenshot. `stale` says why it can't be trusted
    (no screenshot yet, or the monitor layout changed since; displays do change, e.g. asleep behind the lock screen)."""

    def __init__(self, space=None, full=False):
        self.stale = ""
        if space == "screen":  # plain desktop pixels (fastlane.py clicks UI Automation rects, which are in these)
            self.left = self.top = 0
            self.scale = 1.0
            return
        g = screen.LAST.get(screen._key(space, full))
        if g is None:
            self.stale = "no screenshot in this space yet: look first (/screen), then act on what you saw"
        elif not g["consistent"] or [list(m) for m in screen.monitors()] != g["monitors"]:
            self.stale = "the screen layout changed since the last screenshot: look again before clicking"
        g = g or {"left": 0, "top": 0, "scale": 1.0}
        self.left, self.top, self.scale = g["left"], g["top"], g["scale"]

    def to_screen(self, x, y) -> tuple[int, int]:
        return round(self.left + x * self.scale), round(self.top + y * self.scale)

    def to_image(self, x, y) -> tuple[int, int]:
        return round((x - self.left) / self.scale), round((y - self.top) / self.scale)


def focus(title_part: str) -> str:
    """Bring the first visible top-level window whose title contains title_part to the front."""
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        n = user32.GetWindowTextLengthW(hwnd)
        if n and user32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            if title_part.lower() in buf.value.lower():
                found.append((hwnd, buf.value))
        return True

    user32.EnumWindows(each, 0)
    if not found:
        raise ValueError(f"no window titled like {title_part!r}")
    hwnd, title = found[0]
    front(hwnd)
    return title


user32.WindowFromPoint.argtypes = [wintypes.POINT]
user32.WindowFromPoint.restype = wintypes.HWND
user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetAncestor.restype = wintypes.HWND
user32.GetForegroundWindow.restype = wintypes.HWND


def _is(w, hwnd) -> bool:
    """w is hwnd, a child of it, or a popup it owns (a search flyout is its own window)."""
    return bool(w) and (w == hwnd or any(user32.GetAncestor(w, ga) == hwnd for ga in (2, 3)))  # GA_ROOT, GA_ROOTOWNER


def front(hwnd) -> bool:
    """Bring this top-level window to the front; True if it (or a popup it owns) is now the foreground window."""
    if _is(user32.GetForegroundWindow(), hwnd):
        return True  # already there: no Alt tap, which could close an open flyout
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    _send(_key(0x12), _key(0x12, up=True))  # a tap of Alt lets SetForegroundWindow through the foreground lock
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.15)
    return _is(user32.GetForegroundWindow(), hwnd)


def _pid(w) -> int:
    p = wintypes.DWORD()
    user32.GetWindowThreadProcessId(w, ctypes.byref(p))
    return p.value


def owns_point(hwnd, x, y) -> bool:
    """A click at (x, y) lands in this window, a popup it owns, or another window of the same app (Apple Music's
    modal dialogs are their own top-level windows), not in some other app lying on top of it."""
    at = user32.WindowFromPoint(wintypes.POINT(int(x), int(y)))
    return _is(at, hwnd) or (bool(at) and _pid(at) == _pid(hwnd))


def session_locked() -> bool | None:
    """The session's own lock flag (WTSQuerySessionInformation, WTSSessionInfoEx). None if it can't be read."""
    wts = ctypes.windll.wtsapi32
    buf, n = ctypes.c_void_p(), wintypes.DWORD()
    if not wts.WTSQuerySessionInformationW(None, 0xFFFFFFFF, 25, ctypes.byref(buf), ctypes.byref(n)):
        return None
    try:
        # WTSINFOEXW: DWORD Level, 4 bytes of padding (the level-1 struct holds LARGE_INTEGERs, so it starts at offset
        # 8), then ULONG SessionId, WTS_CONNECTSTATE_CLASS SessionState, LONG SessionFlags (0 = WTS_SESSIONSTATE_LOCK,
        # 1 = UNLOCK). SessionFlags is the 5th long, not the 4th: the 4th is SessionState, and WTSActive is 0, so an
        # active unlocked session read as locked (every /act refused, 2026-09-30)
        flags = ctypes.cast(buf, ctypes.POINTER(ctypes.c_long))[4]
        return flags == 0
    finally:
        wts.WTSFreeMemory(buf)


def locked() -> bool:
    """No synthetic input reaches his apps: the session is locked (Windows 11's lock screen, LockApp, runs on the
    normal desktop, so the desktop name alone misses it; 2026-09-29), or a UAC prompt holds the secure desktop."""
    if session_locked():
        return True
    h = user32.OpenInputDesktop(0, False, 0x0001)  # DESKTOP_READOBJECTS
    if not h:
        return True
    try:
        buf, n = ctypes.create_unicode_buffer(256), wintypes.DWORD()
        user32.GetUserObjectInformationW(h, 2, buf, ctypes.sizeof(buf), ctypes.byref(n))  # UOI_NAME
        return buf.value.lower() != "default"
    finally:
        user32.CloseDesktop(h)


LOCKED = "screen is locked"  # the whole answer of any action on a locked session
ES_DISPLAY_REQUIRED, MOUSEEVENTF_MOVE = 0x2, 0x1
WAKE_IDLE_S = 60  # the shortest display-off timeout Windows offers is 1 minute: idle less than this, it is still on
WAKE_POLL_S, WAKE_MAX_S = 0.5, 10.0  # after a wake: look this often, for at most this long, for a lit, settled desktop
_clock = time.monotonic


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


def _idle_s() -> float:
    """Seconds since the last keyboard or mouse input in this session (0 if it can't be read)."""
    li = LASTINPUTINFO(ctypes.sizeof(LASTINPUTINFO), 0)
    if not user32.GetLastInputInfo(ctypes.byref(li)):
        return 0.0
    return ((kernel32.GetTickCount() - li.dwTime) & 0xFFFFFFFF) / 1000


def wake_display() -> bool:
    """Wake a monitor that went to sleep; the display only. It never unlocks anything: callers check session_locked()
    first and do nothing on a locked session.

    SetThreadExecutionState(ES_DISPLAY_REQUIRED) without ES_CONTINUOUS resets the display idle timer once and leaves
    no request standing, so no power setting changes. It doesn't light a monitor that is already dark, so a relative
    mouse_event of 0,0 with no button flags follows: input wakes the monitor, and it neither moves the pointer nor
    clicks. It does count as input, so the session's idle clock (GetLastInputInfo, presence.py's away check) restarts.

    If he had been idle past WAKE_IDLE_S the display may have been off, and his monitors drop out of the layout while
    asleep: on 2026-12-17, after 4.8 h idle, Windows showed one black 1920x1080 stand-in for about 8 s after the
    nudge before both real monitors came back, and a screenshot 0.8 s in was all black. So it then waits until the
    monitor layout is the same twice in a row and the desktop is not all black, at most WAKE_MAX_S. Returns whether
    it waited."""
    asleep = _idle_s() >= WAKE_IDLE_S
    kernel32.SetThreadExecutionState(ES_DISPLAY_REQUIRED)
    user32.mouse_event(MOUSEEVENTF_MOVE, 0, 0, 0, 0)
    if asleep:
        end, prev = _clock() + WAKE_MAX_S, None
        while True:
            time.sleep(WAKE_POLL_S)
            layout = screen.monitors()
            if (layout == prev and _lit()) or _clock() >= end:
                break
            prev = layout
    return asleep


def _lit() -> bool:
    """Some pixel of the whole desktop is not black (a sleeping or not-yet-attached display captures as all black)."""
    from PIL import ImageGrab
    return ImageGrab.grab(all_screens=True).getbbox() is not None


def screenshot(monitor=None, full=False, mark=None) -> dict:
    """The router's /screen: on a locked session {"locked": True, "text": LOCKED} and nothing else; otherwise wake the
    display, then screen.capture (its dict: path, size, geometry...)."""
    if session_locked():
        return {"locked": True, "text": LOCKED}
    wake_display()
    return screen.capture(monitor, full, mark=mark)


def run(actions: list[dict], space=None, full=False, shot=True, settle_ms=250) -> dict:
    """Run the actions in order; stop early if a person moves the mouse. Then one screenshot (the same space).
    A locked session: nothing runs, no screenshot, stopped is LOCKED. Otherwise the display is woken first."""
    if session_locked():
        return {"done": 0, "of": len(actions), "stopped": LOCKED, "locked": True, "notes": [], "ms": 0, "marked": False}
    wake_display()
    sp = Space(space, full)
    t0 = time.perf_counter()
    done, stopped, last, notes = 0, "", None, []
    expect = None
    total = len(actions)
    if actions and locked():
        actions, stopped = [], "the screen is locked (or a Windows security prompt is up): he has to unlock it first"
    elif actions and sp.stale and any(isinstance(a.get(k), list) for a in actions for k in ("click", "move", "drag", "scroll")):
        actions, stopped = [], sp.stale  # pixel positions need the screenshot they came from; "#12" clicks don't
    for a in actions:
        if expect is not None:
            cx, cy = cursor()
            if abs(cx - expect[0]) > MOVED_TOO_FAR or abs(cy - expect[1]) > MOVED_TOO_FAR:
                stopped = "he moved the mouse, so I stopped"
                break
        try:
            if "click" in a or "move" in a:
                pt = a.get("click") or a.get("move")
                if isinstance(pt, str):  # "#12": control 12 of the last /elements table, its center in desktop pixels
                    e = ELEMENTS.get(int(pt.lstrip("#")))
                    if e is None:
                        raise ValueError(f"no control {pt} in the last /elements read; read again")
                    x, y = e["center"]
                else:
                    x, y = sp.to_screen(*pt)
                _set_cursor(x, y)
                last = (x, y)
                if "click" in a:
                    down, up = BUTTONS[a.get("button", "left")]
                    for i in range(2 if a.get("double") else 1):
                        if i:
                            time.sleep(0.05)
                        _send(_mouse(down), _mouse(up))
            elif "drag" in a:
                (x1, y1), (x2, y2) = [sp.to_screen(*p) for p in a["drag"]]
                _set_cursor(x1, y1)
                _send(_mouse(0x2))
                for k in range(1, 11):
                    _set_cursor(round(x1 + (x2 - x1) * k / 10), round(y1 + (y2 - y1) * k / 10))
                    time.sleep(0.015)
                _send(_mouse(0x4))
                last = (x2, y2)
            elif "scroll" in a:
                x, y, n = a["scroll"]
                x, y = sp.to_screen(x, y)
                _set_cursor(x, y)
                _send(_mouse(HWHEEL if a.get("horizontal") else WHEEL, int(n) * 120))
                last = (x, y)
            elif "type" in a:
                for i, ch in enumerate(str(a["type"])):
                    if ch == "\n":
                        _send(_key(0x0D), _key(0x0D, up=True))
                    elif ch == "\t":
                        _send(_key(0x09), _key(0x09, up=True))
                    else:  # UTF-16 code units (an emoji is two)
                        b = ch.encode("utf-16-le")
                        for u in (int.from_bytes(b[k:k + 2], "little") for k in range(0, len(b), 2)):
                            _send(_key(scan=u, uni=True), _key(scan=u, up=True, uni=True))
                    if i % 40 == 39:
                        time.sleep(0.01)  # some apps drop a flood of synthetic keys
            elif "key" in a:
                for combo in str(a["key"]).split():  # "ctrl+a delete" = two presses
                    vks = [vk_of(k) for k in combo.split("+")]
                    _send(*[_key(v) for v in vks], *[_key(v, up=True) for v in reversed(vks)])
                    time.sleep(0.02)
            elif "wait" in a:
                time.sleep(min(float(a["wait"]), 10000) / 1000)
            elif "focus" in a:
                notes.append(f"focused {focus(str(a['focus']))!r}")
                time.sleep(0.15)
            else:
                raise ValueError(f"unknown action {a}")
        except Exception as e:
            stopped = f"action {done + 1} failed: {e}"
            break
        done += 1
        if last is not None:
            expect = last  # where we left the pointer; only our own pointer actions move this, so a person moving
            #                the mouse during a wait or while we type still shows up before the next action
    out = {"done": done, "of": total, "stopped": stopped, "notes": notes, "ms": round((time.perf_counter() - t0) * 1000)}
    out["marked"] = last is not None
    if shot:
        time.sleep(settle_ms / 1000)
        mark = sp.to_image(*last) if last else None
        if space == "screen":  # the picture is the default all-monitor one; put the ring where that image shows it
            mons = screen.monitors()
            vx, vy = min(m[0] for m in mons), min(m[1] for m in mons)
            w = max(m[2] for m in mons) - vx
            sc = w / screen.MAX_W if w > screen.MAX_W and not full else 1.0
            mark = (round((last[0] - vx) / sc), round((last[1] - vy) / sc)) if last else None
            space = None
        r = screen.capture(space, full, mark=mark)
        out["screenshot"], out["size"] = r["path"], r["size"]
        sp = Space(space, full)  # the new screenshot's geometry: the next batch's coordinates live in it
    out["cursor"] = list(sp.to_image(*cursor()))
    return out


def summary(r: dict, space=None) -> str:
    if r.get("locked"):
        return LOCKED
    lines =[f"done {r['done']} of {r['of']} actions in {r['ms'] / 1000:.2f} s" + (f"; {r['stopped']}" if r["stopped"] else "")]
    lines += r["notes"]
    if r.get("screenshot"):
        lines.append(f"screenshot {r['screenshot']} ({r['size'][0]}x{r['size'][1]}, space {space or 'all'}"
                     + ("; the red ring is where the pointer went last)" if r.get("marked") else ")"))
    lines.append(f"cursor at {r['cursor'][0]},{r['cursor'][1]} in that image")
    return "\n".join(lines)
