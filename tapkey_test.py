"""Checks for listen.TapKey.

    python tapkey_test.py          offline: the tap logic (Copilot's Win+Shift+F23, repeats, injected input, off)
    python tapkey_test.py --live   installs the real hook and injects a bare F23 (it does nothing anywhere on its own):
                                   the hook must see it, count one tap, and swallow it
"""
import sys, time

import listen


def offline() -> int:
    taps, masks = [], []
    t = listen.TapKey.__new__(listen.TapKey)  # the logic only: no thread, no hook
    t.key, t.on_tap, t.allow_injected, t.down = "copilot", lambda: taps.append(1), False, False
    mask = lambda: masks.append(1)
    ok = 0
    # the Copilot key: Win and Shift pass through, F23 is swallowed, one tap, and the mask key goes out while Win is down
    assert not t.handle(0x5B, True, False, False, mask) and not t.handle(0xA0, True, False, True, mask)
    assert t.handle(0x86, True, False, True, mask) and t.handle(0x86, False, False, True, mask)
    assert taps == [1] and masks == [1]
    ok += 1
    # auto-repeat downs don't re-toggle; the next press does
    t.handle(0x86, True, False, False, mask); t.handle(0x86, True, False, False, mask); t.handle(0x86, False, False, False, mask)
    assert taps == [1, 1] and masks == [1]
    ok += 1
    # our own injected keys pass; other keys pass; "off" disables it
    assert not t.handle(0x86, True, True, False, mask) and taps == [1, 1]
    assert not t.handle(0x41, True, False, False, mask)
    t.key = "off"
    assert not t.handle(0x86, True, False, False, mask) and taps == [1, 1]
    ok += 1
    # Right Ctrl (listen.ModTap): alone and quick is a tap; with another key (Ctrl+C), with a click, or held long, not
    m = listen.ModTap.__new__(listen.ModTap)
    RC = 0xA3

    def press(others_at=None, hold=0.12, t0=0.0):
        taps = 0
        for k, t in enumerate([t0 + i * 0.01 for i in range(int(hold / 0.01))]):
            taps += m.step(RC, True, others_at is not None and k == others_at, t)
        return taps + m.step(RC, False, False, t0 + hold)

    assert press() == 1                     # a tap
    assert press(others_at=3, t0=5) == 0    # Ctrl+C (or Ctrl+click: a mouse button reads the same way)
    assert press(hold=0.9, t0=10) == 0      # held: not a tap
    assert press(t0=20) == 1                # and a clean tap still works after those
    assert listen.talk_keys("copilot, rctrl") == (["copilot"], ["rctrl"]) and listen.talk_keys("off") == ([], [])
    ok += 1
    print(f"tapkey selftest: {ok} of {ok} passed")
    return 0


def live() -> int:
    import ctypes
    import desktop
    taps = []
    t = listen.TapKey("copilot", lambda: taps.append(time.perf_counter()), allow_injected=True)
    if not t.hooked.wait(3):
        print("hook not installed"); return 1
    t0 = time.perf_counter()
    desktop._send(desktop._key(0x86), desktop._key(0x86, up=True))  # a bare F23
    time.sleep(0.3)
    seen_by_windows = bool(ctypes.windll.user32.GetAsyncKeyState(0x86) & 0x1)  # "pressed since last call" bit
    print(f"taps seen: {len(taps)} ({(taps[0] - t0) * 1000:.1f} ms after the key)" if taps else "taps seen: 0",
          f"| reached Windows: {seen_by_windows}")
    return 0 if len(taps) == 1 and not seen_by_windows else 1


if __name__ == "__main__":
    sys.exit(live() if "--live" in sys.argv else offline())
