"""Live changes without a manual restart (Hunter, 2026-09-29: "make it work for all real time restarts").

    settings.json      speed, voice, turn timing, ...: applied within a second (speech output switches at the next
                       sentence boundary, speech input reconnects between turns)
    voice_prompt.md, router CLAUDE.md, model/effort in settings.json
                       the router process restarts on the same session (--resume) once it is idle
    *.py here          the new code must pass `voice_router.py --selftest`; then, once idle, this process exits with
                       RESTART and the supervisor (voice_router.main) starts it again on the same session. A failing
                       selftest keeps the old code running and says so on the page.
    page/index.html    the page reloads itself (after any speech in progress)
    keyterms.txt       speech input reconnects with the new list

"Idle" means: not speaking, not generating, he isn't mid-sentence, and no background job (a route.py dispatch) is
running in the router process, since restarting that process would kill the job. Touching log/voice/restart-now
skips the background-job condition. Crash restarts are the supervisor's too (see voice_router.supervise).
"""
from __future__ import annotations

import asyncio, json, os, sys, time
from pathlib import Path

HERE = Path(__file__).parent.resolve()
SETTINGS = HERE / "settings.json"
RESTART = 75  # exit code: "start me again on the same session"
QUIET_S = 4.0  # a code change is tested once no code file has changed for this long
LIVE = {"speed": float, "voice": str, "eot": float, "eager_eot": float, "eot_timeout_ms": int, "echo_late_s": float,
        "echo_gate_s": float, "hold_s": float, "lull_s": float, "wake_threshold": float,
        "listen": str, "ptt_key": str, "talk_key": str, "vad_threshold": float, "vad_hangover_s": float,
        "discord_mirror": lambda v: v if v in ("typed", "away", "all") else "away",  # which replies also go into #general
        "auto_sleep": lambda v: v if isinstance(v, bool) else str(v).strip().lower() in ("1", "true", "yes", "on"),  # [[sleep]]
        "sleep_grace_s": float,
        "echo": lambda v: v if isinstance(v, bool) else str(v).strip().lower() in ("1", "true", "yes", "on"),
        "ack": lambda v: v if isinstance(v, bool) else str(v).strip().lower() in ("1", "true", "yes", "on"),
        "auto_ptt": lambda v: v if isinstance(v, bool) else str(v).strip().lower() in ("1", "true", "yes", "on"),
        "duck": lambda v: v if isinstance(v, bool) else str(v).strip().lower() in ("1", "true", "yes", "on"),
        "toggle_autoend": lambda v: v if isinstance(v, bool) else str(v).strip().lower() in ("1", "true", "yes", "on")}
TALKER = {"model": str, "effort": str}
CODE = ["voice_router.py", "talker.py", "speech.py", "wake.py", "shell.py", "reload.py", "listen.py", "screen.py", "jobs.py", "desktop.py", "uia.py", "jev.py", "fastlane.py", "audiowatch.py", "limits.py"]


def read_settings() -> dict:
    try:
        raw = json.loads(SETTINGS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out = {}
    for k, v in raw.items():
        typ = LIVE.get(k) or TALKER.get(k)
        if typ is None or k.startswith("_"):
            continue
        try:
            out[k] = typ(v)
        except (TypeError, ValueError):
            pass
    return out


def apply_settings(args, s: dict) -> dict:
    """Set args from settings; returns {key: (old, new)} for what changed."""
    changed = {}
    for k, v in s.items():
        old = getattr(args, k, None)
        if old != v:
            setattr(args, k, v)
            changed[k] = (old, v)
    return changed


def save_setting(key: str, value):
    try:
        raw = json.loads(SETTINGS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    raw[key] = value
    tmp = SETTINGS.with_suffix(".tmp")
    tmp.write_text(json.dumps(raw, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, SETTINGS)


def ensure_settings(args):
    """First run: write the current values so the file shows what can be changed."""
    if not SETTINGS.exists():
        raw = {"_note": "Edit and save: applies within a second, no restart. model/effort restart the router process on the same session when idle."}
        raw.update({k: getattr(args, k) for k in list(LIVE) + list(TALKER) if getattr(args, k, None) is not None})
        SETTINGS.write_text(json.dumps(raw, indent=1) + "\n", encoding="utf-8")


def mtimes(paths) -> dict:
    out = {}
    for p in paths:
        try:
            out[str(p)] = p.stat().st_mtime_ns
        except OSError:
            out[str(p)] = None
    return out


class Reloader:
    def __init__(self, h, router_dir: Path, log_dir: Path, selftest=None):
        self.h = h
        self.force_file = log_dir / "restart-now"
        self.groups = {
            "settings": [SETTINGS],
            "keyterms": [HERE / "keyterms.txt"],
            "talker": [HERE / "voice_prompt.md", router_dir / "CLAUDE.md"],
            "page": [HERE / "page" / "index.html"],
            "code": [HERE / f for f in CODE],
        }
        self.seen = {g: mtimes(ps) for g, ps in self.groups.items()}
        self.pending_talker = self.pending_code = False
        self.testing = self.failing = False
        self.code_edited = 0.0  # when a code file last changed (0: nothing waiting to be tested)
        self.selftest = selftest or self._selftest
        self.last_wait_note = 0.0

    def page_version(self) -> str:
        return str(self.seen["page"].get(str(self.groups["page"][0])))

    def changed(self, group) -> bool:
        now = mtimes(self.groups[group])
        if now != self.seen[group]:
            self.seen[group] = now
            return True
        return False

    async def loop(self):
        while True:
            await asyncio.sleep(1)
            try:
                await self.tick()
            except Exception as e:
                self.h.log.ev("harness_error", where="reload", error=repr(e))

    async def tick(self):
        h = self.h
        if h.quit_evt is not None and h.quit_evt.is_set():  # shutting down (a reload is under way): do nothing more
            return
        if self.changed("settings"):
            ch = apply_settings(h.args, read_settings())
            if ch:
                h.log.ev("settings", changed={k: list(v) for k, v in ch.items()})
                if {"speed", "voice"} & ch.keys():
                    h.tts_stale = True
                if {"eot", "eager_eot", "eot_timeout_ms"} & ch.keys():
                    h.stt_stale = True
                if "wake_threshold" in ch and h.wake is not None:
                    h.wake.threshold = h.args.wake_threshold
                if TALKER.keys() & ch.keys():
                    self.pending_talker = True
                if "listen" in ch and hasattr(h, "set_listen"):
                    await h.set_listen()
                await h.note(", ".join(f"{k} {a} → {b}" for k, (a, b) in ch.items()))
        if self.changed("keyterms"):
            h.stt_stale = True
        if self.changed("talker"):
            self.pending_talker = True
        if self.changed("page"):
            await h.to_page({"type": "reload", "page": self.page_version()})
        if self.changed("code"):
            self.code_edited = time.monotonic()
        # test once the edits pause (an editor saves many times in a row), and say a failure once per failing streak,
        # not after every save of a change that is still being written
        if self.code_edited and time.monotonic() - self.code_edited >= QUIET_S and not self.testing:
            self.code_edited = 0.0
            self.testing = True
            ok, out = await self.selftest()
            self.testing = False
            h.log.ev("code_change", selftest_ok=ok, out=out[-600:])
            if ok:
                self.pending_code = True
                if self.failing:
                    await h.note("the code change passes its selftest now; it applies once idle")
                self.failing = False
            else:
                self.pending_code = False
                if not self.failing:
                    await h.note("a code change fails its selftest; the previous code keeps running")
                self.failing = True
        if h.stt_stale and not h.in_turn:
            await h.reset_stt()
        force = self.force_file.exists()
        if (self.pending_code or force) and h.idle(ignore_jobs=force):
            if force:
                self.force_file.unlink(missing_ok=True)
            h.log.ev("reload", what="process", forced=force)
            await h.restart_process()
        elif self.pending_talker and h.idle():
            self.pending_talker = False
            h.log.ev("reload", what="router process")
            await h.restart_talker()
        elif (self.pending_code or self.pending_talker) and h.bg_tasks and time.monotonic() - self.last_wait_note > 600:
            self.last_wait_note = time.monotonic()
            n = h.bg_tasks
            await h.note(f"update ready; applies when {'the running job finishes' if n == 1 else f'the {n} running jobs finish'}")

    async def _selftest(self):
        p = await asyncio.create_subprocess_exec(
            sys.executable.replace("pythonw.exe", "python.exe"), str(HERE / "voice_router.py"), "--selftest",
            cwd=str(HERE), env={**os.environ, "VR_CHILD": "1", "PYTHONIOENCODING": "utf-8"},
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            creationflags=getattr(__import__("subprocess"), "CREATE_NO_WINDOW", 0))
        try:
            out, _ = await asyncio.wait_for(p.communicate(), 180)
        except asyncio.TimeoutError:
            p.kill()
            return False, "selftest timed out"
        return p.returncode == 0, out.decode("utf-8", "replace")


def selftest() -> int:
    """Settings parsing and the reload decisions, on a fake harness."""
    import argparse, tempfile
    global SETTINGS, QUIET_S
    ok = 0
    real, real_quiet = SETTINGS, QUIET_S
    SETTINGS = Path(tempfile.mkdtemp()) / "settings.json"
    QUIET_S = 0.0
    try:
        args = argparse.Namespace(speed=1.35, voice="aura-2-thalia-en", eot=0.7, eager_eot=0.5, eot_timeout_ms=5000,
                                  echo_late_s=1.2, echo_gate_s=1.5, hold_s=2.0, lull_s=240.0, wake_threshold=0.5,
                                  model="opus", effort="low")
        ensure_settings(args)
        assert read_settings()["speed"] == 1.35
        save_setting("speed", "1.5")          # a string from a hand edit still parses
        save_setting("bogus", 3)
        assert apply_settings(args, read_settings()) == {"speed": (1.35, 1.5)} and args.speed == 1.5
        ok += 1

        class H:
            def __init__(self):
                self.args, self.log, self.wake = args, type("L", (), {"ev": lambda *a, **k: None})(), None
                self.tts_stale = self.stt_stale = self.in_turn = False
                self.notes, self.did, self.bg_tasks, self.busy, self.quit_evt = [], [], 0, False, None

            async def note(self, t): self.notes.append(t)
            async def to_page(self, o): self.did.append(o["type"])
            async def reset_stt(self): self.stt_stale = False; self.did.append("stt")
            def idle(self, ignore_jobs=False): return not self.busy and (ignore_jobs or not self.bg_tasks)
            async def restart_process(self): self.did.append("process")
            async def restart_talker(self): self.did.append("talker")

        async def go():
            h = H()
            results = iter([(True, "ok"), (False, "boom")])

            async def fake_test():
                return next(results)
            r = Reloader(h, Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp()), selftest=fake_test)
            time.sleep(0.02); save_setting("speed", 1.6); save_setting("eot", 0.8)
            await r.tick()
            assert h.tts_stale and "stt" in h.did and args.speed == 1.6 and "speed 1.5 → 1.6" in h.notes[-1], (h.did, h.notes)
            # a code change while a job runs waits; when the job ends it restarts
            h.bg_tasks = 1
            r.seen["code"] = {}
            await r.tick()
            assert r.pending_code and "process" not in h.did
            h.bg_tasks = 0
            await r.tick()
            assert "process" in h.did
            # a failing selftest keeps the old code
            r.pending_code = False; r.seen["code"] = {}; h.did.clear()
            await r.tick()
            assert not r.pending_code and "process" not in h.did and "fails its selftest" in h.notes[-1]
            n_notes = len(h.notes)  # a second failing save in the same streak says nothing new
            results = iter([(False, "boom again")])
            r.seen["code"] = {}
            await r.tick()
            assert len(h.notes) == n_notes and r.failing
            # a prompt change restarts only the router process, and only when idle
            h.busy = True; r.seen["talker"] = {}
            await r.tick()
            assert "talker" not in h.did
            h.busy = False
            await r.tick()
            assert "talker" in h.did
        asyncio.run(go())
        ok += 1
    finally:
        SETTINGS, QUIET_S = real, real_quiet
    print(f"reload selftest: {ok} of {ok} passed")
    return 0


if __name__ == "__main__":
    sys.exit(selftest())
