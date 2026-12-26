"""Offline checks for desktop.py: nothing touches the real mouse or keyboard (every input call is replaced).

    python desktop_test.py
"""
import sys

import desktop
import screen

MONS = [(0, 0, 2560, 1440), (-1080, -95, 0, 1825)]  # his layout: the portrait monitor sits left of the main one


def selftest() -> int:
    sent, moves, pos = [], [], [0, 0]
    real = (desktop._send, desktop._set_cursor, desktop.cursor, desktop.locked, screen.capture, screen.monitors,
            desktop.session_locked, desktop.wake_display)
    desktop._send = lambda *inputs: sent.append(len(inputs))
    desktop._set_cursor = lambda x, y: (moves.append((x, y)), pos.__setitem__(0, x), pos.__setitem__(1, y))
    desktop.cursor = lambda: tuple(pos)
    desktop.locked = lambda: False
    desktop.session_locked = lambda: False
    desktop.wake_display = lambda: False
    screen.monitors = lambda: list(MONS)
    shots = []

    def fake_capture(monitor=None, full=False, mark=None):
        g = {"left": -1080, "top": -95, "scale": 3640 / 1600, "monitors": [list(m) for m in MONS], "consistent": True}
        if monitor not in (None, "", "all"):
            l, t, r, _ = MONS[int(monitor) - 1]
            g.update(left=l, top=t, scale=1.0 if full or r - l <= 1600 else (r - l) / 1600)
        screen.LAST[screen._key(monitor, full)] = g
        shots.append(mark)
        return {"path": "x.jpg", "size": [1600, 844]}

    screen.capture = fake_capture
    ok = 0
    try:
        screen.LAST.clear()
        # 1. no screenshot seen yet: clicks are refused (typing alone would still run)
        r = desktop.run([{"click": [10, 10]}])
        assert r["done"] == 0 and "look first" in r["stopped"] and not moves, r
        ok += 1
        # 2. clicks map from the image he saw to the real desktop, including the monitor left of the main one
        screen.capture()
        r = desktop.run([{"click": [475, 42]}, {"type": "hé👋\n"}, {"key": "ctrl+shift+t"}, {"scroll": [800, 400, -3]}])
        assert r["done"] == 4 and not r["stopped"], r
        assert moves[0] == (round(-1080 + 475 * 2.275), round(-95 + 42 * 2.275)), moves  # the main monitor's top-left area
        assert moves[1] == (round(-1080 + 800 * 2.275), round(-95 + 400 * 2.275))
        assert shots[-1] == (800, 400)  # the ring goes where the last pointer action was
        screen.capture("2")
        moves.clear()
        r = desktop.run([{"click": [540, 960]}], space="2")
        assert moves == [(-1080 + 540, -95 + 960)], moves  # monitor 2 is 1080 wide: no scaling
        ok += 1
        # 3. a person moves the mouse mid-batch: it stops before the next action
        screen.capture()
        real_sleep = desktop.time.sleep

        def he_grabs_it(s):  # during the wait, he moves the mouse 300 px
            if s >= 0.05:
                pos[0] += 300
        moves.clear()
        desktop.time.sleep = he_grabs_it
        try:
            r = desktop.run([{"click": [100, 100]}, {"wait": 50}, {"click": [200, 200]}], shot=False)
        finally:
            desktop.time.sleep = real_sleep
        assert r["done"] == 2 and "moved the mouse" in r["stopped"] and len(moves) == 1, r
        ok += 1
        # 4. the layout changed since the screenshot: refused; a locked screen: refused
        screen.monitors = lambda: [MONS[0]]
        r = desktop.run([{"click": [100, 100]}])
        assert r["done"] == 0 and "layout changed" in r["stopped"], r
        screen.monitors = lambda: list(MONS)
        desktop.locked = lambda: True
        n = len(sent)
        r = desktop.run([{"type": "1234"}])
        assert r["done"] == 0 and "locked" in r["stopped"] and len(sent) == n, r
        ok += 1
        # 5. bad input fails that action, cleanly
        desktop.locked = lambda: False
        r = desktop.run([{"key": "ctrl+nosuchkey"}])
        assert r["done"] == 0 and "failed" in r["stopped"], r
        ok += 1
        # 6. the order: lock check, then wake, then input, then the screenshot; screenshot() the same without input
        calls = []
        desktop.session_locked = lambda: calls.append("locked?") or False
        desktop.wake_display = lambda: calls.append("wake") or False
        desktop._send = lambda *inputs: calls.append("input")
        screen.capture()
        cap = screen.capture
        screen.capture = lambda *a, **k: (calls.append("shot"), cap(*a, **k))[1]
        r = desktop.run([{"type": "a"}])
        assert r["done"] == 1 and calls == ["locked?", "wake", "input", "shot"], calls  # one SendInput: key down + up
        calls.clear()
        r = desktop.screenshot("2")
        assert r["path"] == "x.jpg" and calls == ["locked?", "wake", "shot"], (calls, r)
        ok += 1
        # 7. a locked session: one line, "screen is locked", and nothing else: no wake, no input, no screenshot
        desktop.session_locked = lambda: calls.append("locked?") or True
        calls.clear()
        moves.clear()
        r = desktop.run([{"click": [100, 100]}, {"type": "hi"}, {"key": "enter"}])
        assert r["done"] == 0 and r["stopped"] == desktop.LOCKED and "screenshot" not in r, r
        assert desktop.summary(r) == "screen is locked" and calls == ["locked?"] and not moves, (calls, desktop.summary(r))
        calls.clear()
        r = desktop.screenshot()
        assert r == {"locked": True, "text": "screen is locked"} and calls == ["locked?"], (calls, r)
        ok += 1
        # 8. wake_display itself, with the Windows calls faked: a one-shot display request (no ES_CONTINUOUS, so no
        #    standing power request), then a zero-distance move with no button flags; it waits only after a long idle
        desktop.wake_display = real[7]
        win, waits, real_k, real_u, real_idle = [], [], desktop.kernel32, desktop.user32, desktop._idle_s

        class K:
            def SetThreadExecutionState(self, f):
                win.append(("exec", f))

        class U:
            def mouse_event(self, *a):
                win.append(("mouse", a))
        now = [0.0]
        stand_in = [(0, 0, 1920, 1080)]  # what Windows showed while his monitors were asleep (2026-12-17)
        desktop.kernel32, desktop.user32 = K(), U()
        desktop.time.sleep = lambda s: (waits.append(s), now.__setitem__(0, now[0] + s))
        real_clock, real_lit = desktop._clock, desktop._lit
        desktop._clock = lambda: now[0]
        try:
            # (idle s, layout per poll, lit per poll, expected polls): awake: no wait; asleep: the black stand-in for
            # 3 polls, then his two monitors, lit once settled; never settles: gives up at WAKE_MAX_S
            for idle, layouts, lits, polls in ((5, [], [], 0),
                                               (600, [stand_in] * 3 + [MONS] * 9, [False] * 2 + [True] * 9, 5),
                                               (600, [stand_in] * 99, [False] * 99, 20)):
                win.clear(), waits.clear()
                now[0] = 0.0
                it_l, it_b = iter(layouts), iter(lits)
                screen.monitors, desktop._lit = lambda: list(next(it_l)), lambda: next(it_b)
                desktop._idle_s = lambda: idle
                assert desktop.wake_display() is (polls > 0), idle
                assert win == [("exec", 0x2), ("mouse", (0x1, 0, 0, 0, 0))], win
                assert len(waits) == polls, (idle, waits)
            assert desktop.WAKE_MAX_S / desktop.WAKE_POLL_S == 20
        finally:
            desktop.kernel32, desktop.user32, desktop._idle_s, desktop.time.sleep = real_k, real_u, real_idle, real_sleep
            desktop._clock, desktop._lit, screen.monitors = real_clock, real_lit, (lambda: list(MONS))
        ok += 1
    finally:
        (desktop._send, desktop._set_cursor, desktop.cursor, desktop.locked, screen.capture, screen.monitors,
         desktop.session_locked, desktop.wake_display) = real
    print(f"desktop selftest: {ok} of {ok} passed")
    return 0


if __name__ == "__main__":
    sys.exit(selftest())
