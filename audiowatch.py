"""Push-to-talk turns itself on while other apps play sound (Hunter, 2026-09-29: "whenever I turn on music or
there's some noise playing from some other place").

A thread reads every Windows audio session's peak meter (pycaw) four times a second. Sessions that don't count: the
voice page's own Chrome (its profile is hunter-voice), this server (the chime), and System Sounds. When another app
has been making sound for ON_AFTER_S, the harness switches to push-to-talk; after OFF_AFTER_S of quiet (longer than
the gap between songs) it switches back. The saved "listen" setting isn't touched, and a manual switch wins until the
other sound stops.

    python audiowatch.py        print what counts as other sound right now, for 10 s
"""
from __future__ import annotations

import os, threading, time

THRESHOLD = 0.01    # peak level (0..1) that counts as sound
ON_AFTER_S = 1.5    # other sound this long -> push-to-talk
OFF_AFTER_S = 4.0   # quiet this long -> back to hands-free (Hunter, 2026-09-29: "like, four seconds?")
GAP_S = 0.6         # a dip shorter than this doesn't reset "sound for ON_AFTER_S" (speech in a video pauses)
PLAYING_S = 60.0    # an app that made sound this recently and still holds its stream open is still playing (a quiet
                    # passage in a song is not the end of the music: a lyric got through that way, 2026-09-29)
# Apps that re-play everyone else's sound: counting them would count the voice page too (NVIDIA Broadcast re-plays the
# whole mix of his default device, "Speakers (NVIDIA Broadcast)", onto the real speakers: the router's own voice
# switched push-to-talk on, 2026-09-29). The apps feeding them are seen on the virtual device itself.
RELAYS = {"nvidia broadcast.exe", "nvidia rtx voice.exe", "voicemeeter.exe", "voicemeeterpro.exe", "voicemeeter8.exe",
          "voicemeeter8x64.exe", "audiorelay.exe", "soundswitch.exe", "audiodg.exe"}
_tls = threading.local()


def _com():
    if not getattr(_tls, "com", False):  # COM, once per calling thread
        import comtypes
        comtypes.CoInitialize()
        _tls.com = True


def session_managers() -> list[tuple[str, object]]:
    """(device name, IAudioSessionManager2) for every active output device, refreshed every 30 s: he has six, and
    apps don't all play to the default one."""
    _com()
    now = time.monotonic()
    if getattr(_tls, "mgrs", None) is None or now - _tls.mgrs_t > 30:
        from pycaw.constants import DEVICE_STATE, EDataFlow
        from pycaw.pycaw import AudioUtilities
        mgrs = []
        for d in AudioUtilities.GetAllDevices(data_flow=EDataFlow.eRender.value, device_state=DEVICE_STATE.ACTIVE.value):
            try:
                # pycaw's own property: Activate, then QueryInterface, which AddRefs. Not ctypes.cast: a cast makes a
                # second Python pointer to the same COM object without an AddRef, both Release when collected, and the
                # double Release corrupted the heap every ~30 s refresh (0xC0000374 / 0xC0000005 crashes, 2026-09-29)
                mgrs.append((d.FriendlyName, d.AudioSessionManager, d))
            except Exception:
                continue
        _tls.mgrs, _tls.mgrs_t = mgrs, now
    return _tls.mgrs


def sessions(skip):
    """(key, control, pid, device) for every session on every output device, minus skip(pid)."""
    from pycaw.pycaw import IAudioSessionControl2
    for dev, mgr, _keep in session_managers():
        try:
            en = mgr.GetSessionEnumerator()
            n = en.GetCount()
        except Exception:
            _tls.mgrs = None  # a device went away: rebuild next time
            continue
        for i in range(n):
            try:
                ctl = en.GetSession(i)
                c2 = ctl.QueryInterface(IAudioSessionControl2)
                pid = c2.GetProcessId()
                if skip(pid):
                    continue
                yield f"{dev}|{c2.GetSessionInstanceIdentifier()}", ctl, pid, dev
            except Exception:
                continue


class Hysteresis:
    """Loud/quiet samples in, a steady on/off out."""

    def __init__(self, on_after=ON_AFTER_S, off_after=OFF_AFTER_S, gap=GAP_S):
        self.on_after, self.off_after, self.gap = on_after, off_after, gap
        self.on = False
        self.loud_since = self.last_loud = None

    def update(self, loud: bool, now: float, playing: bool = False) -> bool:
        """playing: an app that was loud lately still has its stream open (music in a quiet passage): don't switch off."""
        if loud:
            if self.loud_since is None or (self.last_loud is not None and now - self.last_loud > self.gap):
                self.loud_since = now
            self.last_loud = now
            if not self.on and now - self.loud_since >= self.on_after:
                self.on = True
        elif self.on and not playing and self.last_loud is not None and now - self.last_loud >= self.off_after:
            self.on = False
            self.loud_since = None
        return self.on


class Watch:
    """The polling thread. on_change(on: bool, who: list[str]) is called from this thread on each flip."""

    def __init__(self, on_change, interval=0.25, own_pids=(), enabled=lambda: True):
        self.on_change, self.interval, self.enabled = on_change, interval, enabled
        self.own = {os.getpid(), os.getppid(), *own_pids}
        self.excluded: dict[int, bool] = {}
        self.h = Hysteresis()
        self.who: list[str] = []
        self.stop = threading.Event()
        threading.Thread(target=self.run, daemon=True, name="audiowatch").start()

    def skip(self, pid: int) -> bool:
        """Not other sound: System Sounds, this server, the voice page's own Chrome, and relays (RELAYS)."""
        if pid == 0 or pid in self.own:
            return True
        if pid not in self.excluded:
            try:
                import psutil
                p = psutil.Process(pid)
                self.excluded[pid] = "hunter-voice" in " ".join(p.cmdline()).lower() or p.name().lower() in RELAYS
            except Exception:
                self.excluded[pid] = False
        return self.excluded[pid]

    def sample(self) -> list[str]:
        """Apps making sound right now, on any output device. Also updates self.playing: an app that was loud within
        PLAYING_S and still has an active stream."""
        from pycaw.pycaw import IAudioMeterInformation
        now, out, playing = time.monotonic(), [], False
        seen = self.__dict__.setdefault("last_loud", {})
        for key, ctl, pid, dev in sessions(self.skip):
            try:
                if ctl.GetState() != 1:  # AudioSessionStateActive
                    continue
                if ctl.QueryInterface(IAudioMeterInformation).GetPeakValue() > THRESHOLD:
                    out.append(self.name(pid))
                    seen[key] = now
                elif now - seen.get(key, -1e9) < PLAYING_S:
                    playing = True
            except Exception:
                continue
        self.playing = playing or bool(out)
        return out

    def name(self, pid: int) -> str:
        try:
            import psutil
            return psutil.Process(pid).name()
        except Exception:
            return f"pid {pid}"

    def run(self):
        while not self.stop.is_set():
            if not self.enabled():  # auto_ptt off: no audio COM at all, and drop what this thread holds
                _tls.mgrs = None
                self.playing, loud = False, []
            else:
                try:
                    loud = self.sample()
                except Exception:
                    loud = []
            if loud:
                self.who = sorted(set(loud))
            was = self.h.on
            if self.h.update(bool(loud), time.monotonic(), getattr(self, "playing", False)) != was:
                try:
                    self.on_change(self.h.on, self.who)
                except Exception:
                    pass
            self.stop.wait(self.interval)


class Ducker:
    """Other apps quieter while he talks (the toggle key or push-to-talk: Hunter, 2026-09-29, "lowers the volume on
    the rest of my computer while I talk"), each app's own volume put back after. Per app (session volume, not the
    master), and not the voice page, this server or System Sounds (the same exclusions as Watch). An app whose volume
    he changed while ducked keeps his new setting. Runs on its own thread: the audio COM objects stay on the thread
    that made them."""

    LEVEL = 0.25  # ducked volume, as a fraction of what it was

    def __init__(self, watch: "Watch", state_file=None):
        from concurrent.futures import ThreadPoolExecutor
        self.watch, self.state_file = watch, state_file
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ducker")
        self.saved: dict[str, tuple] = {}  # session id -> (volume interface, original, ducked, app)
        if state_file is not None:
            self.pool.submit(self._recover)

    def _write(self):
        """What is ducked right now, on disk: if this process dies mid-sentence, the next one puts it back."""
        if self.state_file is None:
            return
        import json
        self.state_file.write_text(json.dumps({sid: [o, n] for sid, (_, o, n, _) in self.saved.items()}))

    def _recover(self):
        import json
        try:
            left = json.loads(self.state_file.read_text())
        except (OSError, ValueError):
            return
        if not left:  # nothing was left ducked: don't touch audio COM at all
            return
        for sid, vol, app in self._sessions():
            if sid in left:
                orig, new = left[sid]
                try:
                    if abs(vol.GetMasterVolume() - new) < 0.01:
                        vol.SetMasterVolume(orig, None)
                except Exception:
                    pass
        self.state_file.unlink(missing_ok=True)

    def duck(self):
        return self.pool.submit(self._duck)

    def restore(self):
        return self.pool.submit(self._restore)

    def _sessions(self):
        """Every app's session on every output device, minus the voice page, this server, System Sounds and relays
        (ducking NVIDIA Broadcast would duck the router's own voice with everything else)."""
        from pycaw.pycaw import ISimpleAudioVolume
        for key, ctl, pid, dev in sessions(self.watch.skip):
            try:
                yield key, ctl.QueryInterface(ISimpleAudioVolume), self.watch.name(pid)
            except Exception:
                continue

    def _duck(self) -> list[str]:
        ducked = []
        for sid, vol, app in self._sessions():
            if sid in self.saved:
                continue
            try:
                v = vol.GetMasterVolume()
                if v <= 0.001:
                    continue
                new = v * self.LEVEL
                vol.SetMasterVolume(new, None)
                self.saved[sid] = (vol, v, new, app)
                ducked.append(app)
            except Exception:
                continue
        self._write()
        return ducked

    def _restore(self) -> list[str]:
        back = []
        for sid, (vol, orig, new, app) in list(self.saved.items()):
            try:
                if abs(vol.GetMasterVolume() - new) < 0.01:  # still where we put it: he didn't change it meanwhile
                    vol.SetMasterVolume(orig, None)
                    back.append(app)
            except Exception:
                pass  # the app closed
            self.saved.pop(sid, None)
        self._write()
        return back


def selftest() -> int:
    h, ok = Hysteresis(on_after=1.5, off_after=8, gap=0.6), 0
    t = 0.0
    for _ in range(4):          # a click or a notification (1 s): no switch
        assert not h.update(True, t); t += 0.25
    t += 3
    h.update(False, t)
    assert not h.on
    ok += 1
    for _ in range(8):          # music (2 s): push-to-talk
        h.update(True, t); t += 0.25
    assert h.on
    ok += 1
    t += 3                      # a 3 s gap between songs: still on
    h.update(False, t)
    assert h.on
    for _ in range(4):
        h.update(True, t); t += 0.25
    t += 8.5                    # 8.5 s of quiet: back off
    assert not h.update(False, t)
    ok += 1
    for i in range(10):         # speech with short pauses (0.5 s dips) still adds up to "sound"
        h.update(i % 3 != 2, t); t += 0.25
    assert h.on
    ok += 1
    t += 12                     # a quiet passage in a song: the player's stream is still open, so still on
    assert h.update(False, t, playing=True)
    t += 0.25
    assert not h.update(False, t, playing=False)  # paused (stream closed) and quiet long enough: off
    ok += 1
    print(f"audiowatch selftest: {ok} of {ok} passed")
    return 0


if __name__ == "__main__":
    import sys
    if "--selftest" in sys.argv:
        sys.exit(selftest())
    w = Watch(lambda on, who: print(f"{'PUSH-TO-TALK' if on else 'hands-free'} ({', '.join(who)})", flush=True))
    for _ in range(40):
        print(w.sample(), flush=True)
        time.sleep(0.25)
