"""What decides when the mic reaches Deepgram (Hunter, 2026-09-29): a push-to-talk key, and a local voice detector.

settings.json "listen": "hands-free" (wake word, then open until a lull) or "push-to-talk" (only while the key is held).
The key ("ptt_key") works in both: in hands-free it also wakes it and takes the floor. Shift+Pause, the tray or the page
switches the mode. In hands-free, audio streams to Deepgram only while Silero VAD (on the CPU, bundled with openWakeWord)
hears speech, plus a tail so Deepgram can still hear the turn end; Deepgram bills per streamed second.
"""
from __future__ import annotations

import ctypes, sys, threading, time

import numpy as np

# key names for settings.json "ptt_key"; a number is taken as a Windows virtual-key code
KEYS = {"rctrl": 0xA3, "lctrl": 0xA2, "rshift": 0xA1, "ralt": 0xA5, "capslock": 0x14, "scrolllock": 0x91,
        "insert": 0x2D, "mouse4": 0x05, "mouse5": 0x06, "`": 0xC0, **{f"f{i}": 0x6F + i for i in range(1, 25)}}
LABEL = {"rctrl": "Right Ctrl", "lctrl": "Left Ctrl", "rshift": "Right Shift", "ralt": "Right Alt", "capslock": "Caps Lock",
         "scrolllock": "Scroll Lock", "insert": "Insert", "mouse4": "mouse button 4", "mouse5": "mouse button 5"}
MIN_HOLD_S = 0.18  # a tap (Right Ctrl in a shortcut) isn't push-to-talk; the frames of the first 0.18 s come from the preroll


def vk(name) -> int | None:
    s = str(name).strip().lower()
    return int(s, 0) if s[:1].isdigit() else KEYS.get(s)


def label(name) -> str:
    s = str(name).strip().lower()
    return LABEL.get(s, s.upper() if len(s) <= 3 else s)


class KeyWatcher:
    """Polls the push-to-talk key globally (GetAsyncKeyState, every 15 ms) and calls on_change(True/False) after a hold
    of at least MIN_HOLD_S, and on release. key() is read on every poll, so a settings change applies at once."""

    def __init__(self, key, on_change):
        self.key, self.on_change = key, on_change
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        if sys.platform != "win32":
            return
        get = ctypes.windll.user32.GetAsyncKeyState
        down_since, active = None, False
        while True:
            code = vk(self.key())
            pressed = bool(code) and bool(get(code) & 0x8000)
            now = time.monotonic()
            if pressed and down_since is None:
                down_since = now
            if pressed and not active and now - down_since >= MIN_HOLD_S:
                active = True
                self.on_change(True)
            if not pressed:
                if active:
                    self.on_change(False)
                down_since, active = None, False
            time.sleep(0.015)


TOGGLE_KEYS = {"copilot": 0x86, "f23": 0x86, "f24": 0x87, "f22": 0x85, "f13": 0x7C}
MODIFIERS = {"rctrl", "lctrl", "rshift", "ralt"}  # tap keys that are real modifiers: ModTap, never swallowed


def talk_keys(setting) -> tuple[list[str], list[str]]:
    """talk_key "copilot, rctrl" -> (["copilot"] for the hook, ["rctrl"] for the modifier-tap poll)."""
    names = [s.strip().lower() for s in str(setting or "").replace(";", ",").split(",") if s.strip()]
    names = [n for n in names if n not in ("off", "none")]
    return [n for n in names if n not in MODIFIERS], [n for n in names if n in MODIFIERS]


class ModTap:
    """A modifier (Right Ctrl) tapped on its own toggles talking; inside a shortcut (Ctrl+C) or with a click (Ctrl+click)
    it doesn't: while it's down, any other key or mouse button marks the press as a shortcut, and a press longer than
    MAX_TAP_S isn't a tap either (the intent of the old 0.18 s hold rule, Hunter 2026-09-29). Polled, like KeyWatcher;
    other keys are only scanned while the modifier is down."""

    MAX_TAP_S = 0.45

    def __init__(self, names, on_tap, interval=0.01):
        self.names, self.on_tap, self.interval = names, on_tap, interval
        threading.Thread(target=self.run, daemon=True, name="modtap").start()

    def run(self):
        if sys.platform != "win32":
            return
        get = ctypes.windll.user32.GetAsyncKeyState
        self.state: dict[int, tuple[float, bool]] = {}
        while True:
            names = self.names() if callable(self.names) else self.names
            for code in [vk(n) for n in names if vk(n)]:
                down = bool(get(code) & 0x8000)
                same = {code, 0x11, 0x10, 0x12}  # its generic VK_CONTROL/SHIFT/MENU twin reads down too
                others = down and code in self.state and not self.state[code][1] and \
                    any(get(k) & 0x8000 for k in range(1, 255) if k not in same)
                if self.step(code, down, others, time.monotonic()):
                    try:
                        self.on_tap()
                    except Exception:
                        pass
            time.sleep(self.interval)

    def step(self, code: int, down: bool, others: bool, now: float) -> bool:
        """One poll of one modifier: True when a clean tap just ended. state: vk -> (down since, used in a combo)."""
        st = self.__dict__.setdefault("state", {})
        if down:
            since, used = st.get(code, (now, False))
            st[code] = (since, used or others)
            return False
        if code in st:
            since, used = st.pop(code)
            return not used and now - since <= self.MAX_TAP_S
        return False
VK_LWIN, VK_MASK = 0x5B, 0xE8  # 0xE8 is unassigned: tapped while Win is down, Win's release no longer opens Start


class TapKey:
    """A key tapped once to start talking and again to end the turn (Hunter, 2026-09-29: the Copilot key, "toggle
    mode makes better sense"). The Copilot key is firmware for an instant Win+Shift+F23, too quick to poll and grabbed
    by Windows (it opened Settings > Keyboard), so this is a low-level keyboard hook: F23 is swallowed, so Windows never
    sees the combo, and a tap of an unassigned key while Win is still down stops the Win release from opening Start
    (AutoHotkey's trick). Our own injected input (desktop.py) passes through untouched.

    on_tap() runs on the hook's thread: keep it to call_soon_threadsafe."""

    def __init__(self, key, on_tap, allow_injected=False):
        self.key, self.on_tap, self.allow_injected = key, on_tap, allow_injected
        self.down = False
        self.hooked = threading.Event()
        threading.Thread(target=self.run, daemon=True, name="tapkey").start()

    def targets(self) -> set[int]:
        hook_names, _ = talk_keys(self.key() if callable(self.key) else self.key)
        return {c for c in (TOGGLE_KEYS.get(n) or vk(n) for n in hook_names) if c}

    def handle(self, code: int, down: bool, injected: bool, win_down: bool, send_mask) -> bool:
        """True: swallow this key event. Pure logic, so it can be tested without a hook."""
        if (injected and not self.allow_injected) or code not in self.targets():
            return False
        if down:
            if not self.down:  # the first down of a press is the tap (auto-repeat downs are swallowed too)
                self.down = True
                if win_down:
                    send_mask()
                try:
                    self.on_tap()
                except Exception:
                    pass
        else:
            self.down = False
        return True

    def run(self):
        from ctypes import wintypes
        user32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
        LRESULT = ctypes.c_ssize_t

        class KBD(ctypes.Structure):
            _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD), ("flags", wintypes.DWORD),
                        ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

        PROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
        user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        user32.CallNextHookEx.restype = LRESULT
        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, PROC, wintypes.HINSTANCE, wintypes.DWORD]
        user32.SetWindowsHookExW.restype = wintypes.HHOOK
        k32.GetModuleHandleW.restype = wintypes.HMODULE

        def mask():
            import desktop  # SendInput; injected, so this hook lets it through
            desktop._send(desktop._key(VK_MASK), desktop._key(VK_MASK, up=True))

        @PROC
        def proc(n, wparam, lparam):
            if n == 0:
                kb = ctypes.cast(lparam, ctypes.POINTER(KBD)).contents
                down = wparam in (0x100, 0x104)  # WM_KEYDOWN, WM_SYSKEYDOWN
                win = bool(user32.GetAsyncKeyState(VK_LWIN) & 0x8000)
                if self.handle(kb.vkCode, down, bool(kb.flags & 0x10), win, mask):  # LLKHF_INJECTED
                    return 1
            return user32.CallNextHookEx(None, n, wparam, lparam)

        self._proc = proc  # keep the callback alive
        self.hook = user32.SetWindowsHookExW(13, proc, k32.GetModuleHandleW(None), 0)  # WH_KEYBOARD_LL
        if not self.hook:
            return
        self.hooked.set()
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:  # the hook runs inside this loop
            pass


class Voice:
    """Silero VAD on 80 ms frames of 16 kHz int16: speech probability, about 0.7 ms a frame."""

    def __init__(self):
        from openwakeword.vad import VAD
        self.v = VAD()

    def prob(self, pcm: bytes) -> float:
        x = np.frombuffer(pcm, dtype=np.int16)
        return float(self.v.predict(x, frame_size=640)) if len(x) % 640 == 0 and len(x) else 0.0
