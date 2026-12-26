"""voice-router: talk to the router out loud.

    python voice_router.py                 start: server, tray icon, and the page in its own window (or bring the window
                                           forward if it is already running)
    python voice_router.py --tray          the login start: the same, with the window minimized
    python voice_router.py startup on|off  start hidden at every login, or stop doing that (shell.py)
    python voice_router.py --resume-last   continue the previous voice session instead of a fresh one
    python voice_router.py bench           warm echo / talker / speech-output latency, no mic needed
    python voice_router.py report          latency table from every logged session
    python voice_router.py --selftest      offline checks (speech filter + turn logic on a fake talker)

The page does the audio (mic with the browser's echo cancellation, playback, a local energy VAD that ducks the voice
the moment you start talking). This process holds the router session (talker.py), the Haiku echo lane, and the two
Deepgram sockets: Flux for speech to text with turn detection, Aura-2 for speech out. DEEPGRAM_API_KEY unset means
typing only, with the browser's own voice reading replies.
"""
from __future__ import annotations

import argparse, asyncio, ctypes, datetime, json, os, re, statistics, struct, sys, threading, time, uuid
from ctypes import wintypes
from pathlib import Path
from urllib.parse import urlencode

from aiohttp import ClientSession, WSMsgType, web

from collections import deque

from speech import SpeechFilter, discord_partial, for_discord, is_backchannel, is_mute, is_silent, is_stop, is_yes, join_turn, unfinished, wants_sleep, words
from talker import ROUTER, Echo, Proc, router_cmd, text_delta, tool_uses, transcript_of
from wake import strip_wake
from reload import RESTART, Reloader, apply_settings, ensure_settings, read_settings, save_setting
from listen import KeyWatcher, Voice, label as ptt_label
from limits import Limits, sentence as limit_sentence

HERE = Path(__file__).parent.resolve()
PAGE = HERE / "page"
LOGDIR = ROUTER / "log" / "voice"
LIVE = ROUTER / "log" / "live"
PREFS = LOGDIR / "prefs-pending.md"
STT_URL = "wss://api.deepgram.com/v2/listen"
TTS_URL = "wss://api.deepgram.com/v1/speak"
TTS_RATE = 24000
PORT = 8790  # 8765 belongs to chrome_receiver.py; a fixed port keeps the app window's origin (and its saved settings) stable
TARGETS = {"echo_ms": 500, "first_ms": 1500, "duck_ms": 150}
PREROLL_FRAMES = 15  # 1.2 s of 80 ms frames sent to speech-to-text when the wake word fires
TEXT_HOW = "text on Discord"  # a turn he typed in #general (or #todo) of his own server (discord_voice.py's text link)
DCHANNELS = ("general", "todo")  # the channels the bridge brings his text from; replies go back where he typed


def deepgram_key() -> str | None:
    k = os.environ.get("DEEPGRAM_API_KEY")
    if not k and sys.platform == "win32":  # set with setx after this terminal opened
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as h:
                k = winreg.QueryValueEx(h, "DEEPGRAM_API_KEY")[0]
        except OSError:
            k = None
    return k or None


def chime_wav() -> Path:
    """Two soft sine notes (E5 then B5), written once; played by Windows when the page isn't open."""
    p = LOGDIR / "chime.wav"
    if not p.exists():
        import wave
        import numpy as np
        sr, out = 24000, []
        for hz, dur in ((659.3, 0.18), (987.8, 0.32)):
            t = np.arange(int(sr * dur)) / sr
            env = np.minimum(1, t / 0.012) * np.exp(-t * 7)
            out.append(0.18 * env * np.sin(2 * np.pi * hz * t))
        pcm = (np.concatenate(out) * 32767).astype(np.int16)
        LOGDIR.mkdir(parents=True, exist_ok=True)
        with wave.open(str(p), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr); w.writeframes(pcm.tobytes())
    return p


def keyterms() -> list[str]:
    f = HERE / "keyterms.txt"
    return [l.strip() for l in f.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")] if f.exists() else []


class Log:
    def __init__(self, sid: str, reuse: str | None = None):
        now = datetime.datetime.now()
        self.t0 = time.time()
        if reuse and Path(reuse).exists():  # a live reload continues the same log (and its one pointer row)
            self.md = Path(reuse)
            self.jsonl = self.md.with_suffix(".jsonl")
            self.reused = True
            return
        self.reused = False
        d = LOGDIR / now.strftime("%Y-%m-%d")
        d.mkdir(parents=True, exist_ok=True)
        stem = now.strftime("%H%M%S") + "-voice"
        self.jsonl, self.md = d / f"{stem}.jsonl", d / f"{stem}.md"
        self.md.write_text(f"# voice session {now:%Y-%m-%d %H:%M}\n\nsid {sid}\nraw transcript {transcript_of(sid)}\n\n", encoding="utf-8")

    def ev(self, kind: str, **kw):
        row = {"t": round(time.time() - self.t0, 3), "kind": kind, **kw}
        with open(self.jsonl, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    def line(self, who: str, text: str):
        with open(self.md, "a", encoding="utf-8") as fh:
            fh.write(f"**{who}** {datetime.datetime.now():%H:%M:%S}\n\n{text.strip()}\n\n")


class Harness:
    """Turn logic. Everything runs on the asyncio loop; talker and echo events arrive through call_soon_threadsafe."""

    def __init__(self, args, talker_factory=None, echo=None, key=None, log=None, wake=None):
        self.args = args
        self.key = key
        self.sid = args.sid or str(uuid.uuid4())
        self.log = log or Log(self.sid)
        self.talker_factory = talker_factory
        self.talker: Proc | None = None
        self.echo = echo
        self.boot = uuid.uuid4().hex[:8]  # this process: reply and sentence ids restart at 1 with each new one
        self.page = None            # the active page websocket (see pick_page)
        self.pages: list = []       # every connected page, oldest first
        self.page_kinds: dict = {}  # id(ws) -> "discord" for the Discord bridge
        self.muted = False
        self.wake = wake            # None: always open (--no-wake)
        self.awake = wake is None
        self.ring: deque = deque(maxlen=PREROLL_FRAMES)
        self.last_activity = time.monotonic()
        # talker state
        self.pending = 0            # user turns sent without a result yet
        self.reply_open = False
        self.reply_id = 0
        self.reply_text = ""
        self.reply_spoken = True    # False for an unasked turn that arrived while he was talking
        self.cutting = False        # drop the rest of the interrupted turn
        self.filter = SpeechFilter()
        self.t_sent = None
        self.first_delta_logged = False
        self.slow_start = False     # the router opened this turn by thinking or calling a tool, not by talking
        # audio state
        self.playing = False        # the page has audio queued or playing
        self.chunk_seq = 0
        self.last_talker_chunk = -1
        self.heard = ""
        self.heard_evt = asyncio.Event()
        self.tts = None
        self.tts_queue: list[int] = []
        self.tts_drop = False
        self.tts_sent_at: dict[int, float] = {}
        self.stt = None
        self.stt_connecting = False
        self.stt_retry_at = 0.0
        self.stt_backlog: list[bytes] = []
        # his turn
        self.in_turn = False
        self.held = ""              # his words so far when Flux ended the turn on "um, and": waiting for the rest
        self.hold_task = None
        self.continuing = False     # he went on before the reply said anything: the next message is one thought with the last
        self.cut_this_turn = False
        self.echo_future = None
        self.t_eot = None
        self.turn_spoke = False     # a talker chunk has been sent since his last turn ended
        self.session: ClientSession | None = None
        self.events: asyncio.Queue = asyncio.Queue()
        # talking while it works (Hunter, 2026-09-29): once a turn has called a tool, his words don't interrupt it; they
        # go in as a message the router process takes in at the next tool boundary (or as the next turn)
        self.working = False        # the running turn has called a tool
        self.soft_cut = False       # this turn of his stopped the voice but not the work
        self.mute_msg = False       # don't speak the rest of the assistant message he talked over
        self.queued_mid = 0         # his messages sent mid-work: absorbed into the running turn, or a turn of their own
        self.last_init = 0.0        # when the router process last started a turn (system init)
        self.jobs = None            # jobs.Jobs: landed dispatches get announced even across a restart
        self.announcing = False     # the next reply is the harness's announcement of a landed job
        # push-to-talk and the voice-activity gate (listen.py)
        self.vad = None             # listen.Voice; None streams the whole open window, as before
        self.ptt_held = False
        self.ptt_tail_until = 0.0
        self.ptt_task = None
        self.voice_until = 0.0      # the voice detector heard speech: stream until then
        self.streaming = False
        self.last_streamed = 0.0
        self.stream_s = 0.0         # seconds of audio sent to Deepgram this run
        self.last_update = ""       # Deepgram's latest words this turn (push-to-talk falls back to them on release)
        self.ducker = None          # audiowatch.Ducker: other apps quieter while he talks
        self.perm = None            # the permission question waiting for his yes or no
        self.perms: list = []       # every open question, oldest first (parallel tool calls can ask at once)
        self.ptt_toggled = False    # talking because the toggle key was tapped (not held)
        self.toggle_timer = None
        self.auto_want = False      # other apps are playing sound (audiowatch.py)
        self.auto_ptt_on = False    # ...and push-to-talk is on because of it
        self.auto_hold = False      # he switched by hand while it played: leave it until the sound stops
        self.auto_who: list = []
        self.dtext = None           # the Discord bridge's text link (/dtext): his #general messages in, replies out
        self.dposts: dict = {}      # POST /discord messages waiting for the bridge to say Discord took them: id -> future
        self.dpost_n = 0
        self.dpost_wait_s = 10.0
        self.origins: deque = deque()  # how each turn still waiting for its result came in, oldest first (beside pending)
        self.post_mid = False       # a Discord text arrived mid-work: post what comes back until the router settles
        # replies streamed into #general as they are written (Hunter, 2026-10-13; see dstream)
        self.dstreams = False       # the bridge on the text link said it can edit a message as the reply grows
        self.dlive = False          # the open reply goes into #general
        self.dseg = 0               # which Discord message of this reply is growing (a new one after each tool call)
        self.dseg_at = 0            # where in reply_text that message starts
        self.dsent = ""             # what the bridge was last given for it
        self.dposted = False        # something of this reply has reached #general
        self.dchan = "general"      # the channel his latest Discord text came from (#todo since 2026-10-26)
        self.dreply_chan = "general"  # where the open reply goes: his channel for an answer, #general otherwise
        self.limits = Limits()      # usage limits from the router's stream (limits.py)
        self.limit_msg = None       # the page message for the current limit, replayed to a page that connects later
        # live reload (reload.py)
        self.tts_stale = False      # speed or voice changed: reconnect speech output at the next sentence boundary
        self.stt_stale = False      # turn timing or keyterms changed: reconnect speech input between turns
        self.bg_tasks = 0           # background jobs running inside the router process (route.py dispatches)
        # ... of which the ones an interrupt kills: background Agents (local_agent) die with the turn, background Bash
        # (local_bash, route.py) does not (probe_bgkill.py, CLI 2.1.332; a RunPod subagent died this way 2026-12-02)
        self.bg_fragile = 0
        self.expect_exit = False    # the router process is being restarted on purpose
        self.quit_evt: asyncio.Event | None = None
        self.exit_code = 0
        self.presence = None        # presence.Watcher: nudges while he games (started in serve)

    # ---------- plumbing ----------
    @property
    def remote(self) -> bool:
        """The active page is the Discord bridge: no wake word or push-to-talk key there, just speech gating."""
        return self.page is not None and self.page_kinds.get(id(self.page)) == "discord"

    async def pick_page(self):
        live = [p for p in self.pages if not p.closed]
        discord_pages = [p for p in live if self.page_kinds.get(id(p)) == "discord"]
        new = (discord_pages or live or [None])[-1]
        if new is self.page:
            if new is not None and self.page_kinds.get(id(new)) == "discord" and not getattr(self, "_logged_discord", False):
                self._logged_discord = True  # it said what it is after connecting: record the switch now
                self.log.ev("page", active="discord", pages=len(live))
            return
        self._logged_discord = False
        self.page, self.playing = new, False
        kind = self.page_kinds.get(id(new), "window") if new is not None else "none"
        self.log.ev("page", active=kind, pages=len(live))
        if kind == "discord":
            self.voice_until = time.monotonic() + self.args.vad_hangover_s
            for p in live:
                if p is not new:
                    try:
                        await p.send_json({"type": "note", "text": "on Discord now: the call has the mic and the voice"})
                    except Exception:
                        pass

    async def to_page(self, obj):
        if self.page is not None and not self.page.closed:
            try:
                await self.page.send_json(obj)
            except Exception:
                pass

    async def to_page_bytes(self, b: bytes):
        if self.page is not None and not self.page.closed:
            try:
                await self.page.send_bytes(b)
            except Exception:
                pass

    def start_talker(self, resume=False):
        loop = asyncio.get_running_loop()
        on = lambda ev: loop.call_soon_threadsafe(self.events.put_nowait, ev)
        resume = resume and transcript_of(self.sid).exists()  # a session that never took a turn has nothing to resume
        self.talker = self.talker_factory(self.sid, resume, on)
        self.log.ev("talker_start", sid=self.sid, resume=resume)

    @property
    def generating(self):
        return self.pending > 0 or self.reply_open or self.queued_mid > 0

    # ---------- live reload (reload.py decides when; these do it) ----------
    def idle(self, ignore_jobs=False) -> bool:
        return not (self.playing or self.generating or self.in_turn or self.held or self.cutting or self.ptt_held) \
            and (ignore_jobs or self.bg_tasks == 0)  # never reload while he's talking (a reload lost a duck's restore)

    async def note(self, text):
        self.log.ev("note", text=text)
        await self.to_page({"type": "note", "text": text})

    async def reset_tts(self):
        ws, self.tts = self.tts, None
        self.tts_queue.clear(); self.tts_sent_at.clear()
        self.tts_stale = False
        if ws is not None and not ws.closed:
            await ws.close()

    async def reset_stt(self):
        ws, self.stt = self.stt, None
        self.stt_stale = False
        if ws is not None and not ws.closed:
            try:
                await ws.send_json({"type": "CloseStream"})
                await ws.close()
            except Exception:
                pass

    async def restart_talker(self):
        """New prompt or model: the same session in a fresh router process."""
        self.expect_exit = True
        old = self.talker
        await asyncio.get_running_loop().run_in_executor(None, old.close)
        self.start_talker(resume=True)

    async def restart_process(self):
        """New code: hand the state to the next process and exit; the supervisor starts it on the same session."""
        (LOGDIR / "restart.json").write_text(json.dumps({"t": time.time(), "awake": self.awake, "muted": self.muted}),
                                             encoding="utf-8")
        self.exit_code = RESTART
        if self.quit_evt is not None:
            self.quit_evt.set()

    # ---------- talker events ----------
    async def talker_loop(self):
        while True:
            ev = await self.events.get()
            try:
                await self.on_talker(ev)
            except Exception as e:  # never let one bad event stop the loop
                self.log.ev("harness_error", where="on_talker", error=repr(e))

    async def on_talker(self, ev):
        typ = ev.get("type")
        if typ == "control_request" and (ev.get("request") or {}).get("subtype") == "can_use_tool":
            await self.ask_permission(ev)  # the router wants to run something that needs his OK
            return
        for what, info in self.limits.on_event(ev):  # out of usage, or near it: say so (it once went silent, 2026-09-30)
            await self.on_limit(what, info)
        if typ == "rate_limit_event" and getattr(self, "tray", None):
            self.tray.set_usage(self.limits.tooltip())
        if self.jobs is not None:
            self.jobs.on_event(ev)  # route.py dispatches and task notifications, for jobs.py
        if typ == "system" and ev.get("subtype") == "background_tasks_changed":
            tasks = ev.get("tasks") or []
            self.bg_tasks = len(tasks)
            self.bg_fragile = sum(1 for t in tasks if t.get("task_type") != "local_bash")  # what an interrupt would kill
        if typ == "system" and ev.get("subtype") == "init":
            self.last_init = time.monotonic()
        if typ == "stream_event" and (ev.get("event") or {}).get("type") == "message_start" and self.mute_msg:
            self.mute_msg = False  # a new assistant message (after a tool result): it may answer him, so speak it
            self.filter = SpeechFilter()
        if typ == "stream_event" and (ev.get("event") or {}).get("type") == "message_start" and self.dlive and not self.cutting:
            await self.dstream(final=True)  # what it says after a tool call is a new message in Discord, not an edit far up
        if typ in ("exit", "result"):
            self.working = False
        elif tool_uses(ev) or ((ev.get("event") or {}).get("content_block") or {}).get("type") == "tool_use":
            self.working = True
        if typ == "exit":
            self.queued_mid, self.mute_msg = 0, False
            for p in self.perms:  # questions from a process that's gone can't be answered
                if p.get("timer"):
                    p["timer"].cancel()
                await self.to_page({"type": "permission_done", "id": p["id"], "allow": False})
            self.perms.clear()
            self.perm = None
        if typ == "exit" and self.expect_exit:  # restart_talker closed it; the new one is already up
            self.expect_exit = False
            self.pending, self.reply_open, self.cutting, self.bg_tasks, self.bg_fragile = 0, False, False, 0, 0
            self.dlive = False
            self.origins.clear()
            self.log.ev("talker_exit", code=ev.get("code"), planned=True)
            return
        if typ == "exit":
            self.log.ev("talker_exit", code=ev.get("code"), stderr=ev.get("stderr"))
            await self.to_page({"type": "error", "text": f"router process ended ({ev.get('code')}); restarting on the same session"})
            self.pending, self.reply_open, self.cutting, self.bg_tasks, self.bg_fragile = 0, False, False, 0, 0  # its tasks died with it
            await self.dstream(final=True, as_shown=True)  # what he has read so far stays; the bridge stops waiting for more
            if TEXT_HOW in self.origins or self.post_mid:  # he typed in Discord and would otherwise hear nothing back
                await self.to_dtext("The router process stopped mid-answer and is restarting. Send that again in a moment.", self.dchan)
            self.origins.clear()
            self.post_mid = self.dlive = False
            await asyncio.sleep(1)
            self.start_talker(resume=True)
            return
        t = text_delta(ev)
        tools = tool_uses(ev)
        block = ((ev.get("event") or {}).get("content_block") or {}).get("type") if ev.get("type") == "stream_event" else None
        if block in ("thinking", "redacted_thinking", "tool_use") and not self.first_delta_logged:
            self.slow_start = True
        if (t or tools) and self.cutting:
            return
        if (t or tools) and not self.reply_open:
            await self.open_reply()
        if t:
            if not self.first_delta_logged and self.t_sent is not None:
                self.first_delta_logged = True
                self.log.ev("talker_first_token", ms=round((time.perf_counter() - self.t_sent) * 1000))
            self.reply_text += t
            await self.to_page({"type": "delta", "reply": self.reply_id, "text": t})
            await self.dstream()
            for s in self.filter.feed(t):
                await self.speak(s)
        for name, hint in tools:
            await self.to_page({"type": "tool", "reply": self.reply_id, "name": name, "hint": hint})
            self.log.ev("tool", name=name, hint=hint)
        if typ == "result":
            origin = None
            if self.pending > 0:
                self.pending -= 1
                origin = self.origins.popleft() if self.origins else None
            elif self.queued_mid > 0:  # the turn of a message he sent mid-work
                self.queued_mid -= 1
            if self.queued_mid and self.pending == 0:
                asyncio.create_task(self.settle_queued(time.monotonic()))
            self.mute_msg = False
            was_cut = self.cutting
            if self.cutting:
                self.cutting = False
                self.log.ev("reply_cut_closed", reply=self.reply_id, subtype=ev.get("subtype"))
            else:
                for s in self.filter.flush():
                    await self.speak(s)
            if is_silent(self.reply_text):
                self.log.ev("chose_silence", reply=self.reply_id)
            sleep_after = wants_sleep(self.reply_text) and not was_cut  # the router's own "stop listening": started below
            typed_there = (origin == TEXT_HOW or self.post_mid) and not was_cut  # he typed it in Discord: the answer goes back there
            if self.dlive:  # it has been appearing there as it was written: the rest of it, and the bridge is told it's whole
                await self.dstream(final=True, as_shown=was_cut)
            elif typed_there and for_discord(self.reply_text):  # his Discord text landed mid-reply: all of it, in one piece
                self.dposted = await self.to_dtext(for_discord(self.reply_text), self.dchan) or self.dposted
            if typed_there and not self.dposted and ev.get("is_error") and self.limits.hit is None:
                await self.to_dtext("Something went wrong on my side and nothing came back. Try again.", self.dchan)
            self.dlive = self.dposted = False
            if self.pending == 0 and self.queued_mid == 0:
                self.post_mid = False
            if self.reply_open or self.reply_text:
                self.log.line("router", self.reply_text or "(no text)")
                self.log.ev("reply_done", reply=self.reply_id, subtype=ev.get("subtype"), chars=len(self.reply_text),
                            cost=ev.get("total_cost_usd"), ms=ev.get("duration_ms"))
            await self.to_page({"type": "done", "reply": self.reply_id, "cost": ev.get("total_cost_usd"), "subtype": ev.get("subtype")})
            self.reply_open, self.reply_text, self.filter = False, "", SpeechFilter()
            if sleep_after and getattr(self.args, "auto_sleep", True):
                asyncio.create_task(self.sleep_when_done(self.reply_id))  # it gives way if anything else is still going
            elif sleep_after:
                self.log.ev("sleep_asked", reply=self.reply_id, ignored="auto_sleep is off")

    async def on_limit(self, what, info):
        """limits.py says: "hit" (the router refuses every turn until the reset), "near", or "clear". Said once, kept
        on the page and in the tray; on Discord it is said into the call and posted in the channel's chat."""
        self.log.ev("limit", what=what, **({"window": info.get("kind"), "resets": info.get("resets"), "used": info.get("used")}
                                           if info else {}))
        tray = getattr(self, "tray", None)
        if what == "clear":
            self.limit_msg = None
            if tray:
                tray.set_alert(None)
            await self.to_page({"type": "limit", "state": "clear"})
            return
        text = limit_sentence(what, info)
        msg = {"type": "limit", "state": what, "text": text, "kind": info["kind"], "resets_at": info.get("resets_at"),
               "resets": info.get("resets")}
        if what == "hit":
            self.limit_msg = msg
            if info.get("resets_at"):  # past the reset the next turn works: clear it then even if he says nothing
                asyncio.get_running_loop().call_later(max(0.0, info["resets_at"] - time.time()) + 5,
                                                      lambda: asyncio.ensure_future(self.limit_expired()))
        if tray:
            tray.set_alert(what, f"out of {info['kind']} usage until {info['resets']}" if what == "hit"
                           else f"{info['kind']} limit nearly used")
        await self.to_page(msg)
        await self.speak(text, reply="notice")
        if what == "hit" and (self.post_mid or (self.origins and self.origins[0] == TEXT_HOW)):
            await self.to_dtext("⛔ " + text, self.dchan)  # the refused turn was typed in Discord: say why nothing came back

    # ---------- text in Discord (discord_voice.py's text link) ----------
    @staticmethod
    def dwhere(channel) -> dict:
        """The channel field of a message to the bridge: none for #general, so an older bridge reads it unchanged."""
        return {"channel": channel} if channel and channel != "general" else {}

    async def to_dtext(self, text: str, channel: str = "general") -> bool:
        """Post into his #general (or #todo). False if the bridge's text link isn't connected."""
        ws = self.dtext
        if ws is None or ws.closed:
            self.log.ev("discord_text", posted=False, chars=len(text))
            return False
        try:
            await ws.send_json({"type": "post", "text": text, **self.dwhere(channel)})
            self.log.ev("discord_text", posted=True, chars=len(text))
            return True
        except Exception as e:
            self.log.ev("discord_text", posted=False, error=repr(e))
            return False

    def discord_live(self, unasked: bool) -> bool:
        """Does the reply now opening go into #general? Always when it answers what he typed there. With
        discord_mirror "away" (the default) also what the router says unasked (a job landed) and what it says while he
        is on the Discord call, so the same words reach him wherever he is; "all" adds replies to the desktop mic and
        page; "typed" is only answers to his Discord text."""
        mode = getattr(self.args, "discord_mirror", "away")
        if mode == "all" or (not unasked and (self.post_mid or (bool(self.origins) and self.origins[0] == TEXT_HOW))):
            return True
        return mode == "away" and (unasked or self.remote)

    async def dstream(self, final=False, as_shown=False):
        """The open reply into #general as it is written (Hunter, 2026-10-13: "messages here on discord stream and its
        just like the voice verison ... the same things as what you would otherwise speak"). Each time another sentence
        or block is finished the bridge gets the message so far and edits it to match (discord_voice.TextLink.pump);
        the words are the reply's own, the ones the voice speaks, with [[screen]] blocks as labelled code blocks.
        final: this message is whole (the turn ended, or a tool call came and the next words start a new message).
        as_shown: he cut it off or the process died, so it ends where he last saw it. A bridge that can't edit gets
        each message once, when it is whole."""
        if not self.dlive:
            return
        seg = self.reply_text[self.dseg_at:]
        out = self.dsent if as_shown else for_discord(seg) if final else discord_partial(seg)
        ws = self.dtext
        if (out != self.dsent or (final and out)) and ws is not None and not ws.closed:
            try:
                if self.dstreams:
                    await ws.send_json({"type": "stream", "key": f"{self.boot}-{self.reply_id}-{self.dseg}", "text": out,
                                        "done": final, **self.dwhere(self.dreply_chan)})
                elif final:
                    await ws.send_json({"type": "post", "text": out, **self.dwhere(self.dreply_chan)})
                if self.dstreams or final:
                    self.dsent, self.dposted = out, True
            except Exception as e:
                self.log.ev("discord_text", posted=False, error=repr(e))
        if final:
            if out:
                self.log.ev("discord_text", posted=self.dsent == out, chars=len(out), stream=self.dstreams, part=self.dseg)
            self.dseg, self.dseg_at, self.dsent = self.dseg + 1, len(self.reply_text), ""

    async def post_discord(self, text: str) -> tuple[bool, str]:
        """A message into his #general on the router's own initiative (POST /discord; Hunter, 2026-10-11: "message me
        everything cool u find on discord"), from any turn, with no message from him first. Returns (did it go, what
        happened in plain words): it waits for the bridge to say Discord accepted it, and says so when it didn't."""
        ws = self.dtext
        if ws is None or ws.closed:
            self.log.ev("discord_post", ok=False, why="link down", chars=len(text))
            return False, "NOT SENT: the Discord text link is down (the bridge isn't connected to this server). Nothing was posted."
        self.dpost_n += 1
        n, fut = self.dpost_n, asyncio.get_running_loop().create_future()
        self.dposts[n] = fut
        try:
            await ws.send_json({"type": "post", "text": text, "id": n})
            r = await asyncio.wait_for(fut, self.dpost_wait_s)
        except asyncio.TimeoutError:
            self.log.ev("discord_post", ok=False, why="no confirmation", chars=len(text))
            return False, (f"UNCONFIRMED: handed to the Discord bridge, but it didn't confirm within {self.dpost_wait_s:g} s. "
                           "It may or may not be in #general.")
        except Exception as e:
            self.log.ev("discord_post", ok=False, why=repr(e), chars=len(text))
            return False, f"NOT SENT: the Discord text link broke while sending ({type(e).__name__}). Nothing was posted."
        finally:
            self.dposts.pop(n, None)
        if r.get("ok"):
            self.log.ev("discord_post", ok=True, chars=len(text), parts=r.get("parts"))
            return True, f"posted to #general ({len(text)} characters, {r.get('parts', 1)} message(s))"
        self.log.ev("discord_post", ok=False, why=str(r.get("error"))[:200], chars=len(text))
        return False, f"NOT SENT: Discord refused it ({str(r.get('error'))[:200]}). Nothing was posted."

    async def discord_text(self, text: str, channel: str = "general"):
        """A message he typed in #general (Hunter, 2026-10-10: "take an input from text in Discord"): a turn like a
        typed one, labelled (text on Discord); the answer is posted back there. From #todo (Hunter, 2026-10-26: "Why
        cant todo claudius be the same as u?") it is labelled (text on Discord, #todo) and answered in #todo. The
        bridge has already checked it is him (Discord user id) and one of those channels."""
        self.dchan = channel if channel in DCHANNELS else "general"
        await self.his_turn(text, TEXT_HOW)

    async def limit_expired(self):
        if self.limits.expired():
            self.limits.hit = None
            await self.on_limit("clear", None)

    async def announce_job(self, j):
        """jobs.py: a dispatch landed whose notification never reached this router process (it was restarted)."""
        what = "paused with a question for him" if j.get("paused") else "failed" if j.get("error") else "landed"
        self.announcing = True
        self.pending += 1
        self.origins.append("job")
        self.talker.user(f"(harness) A job you dispatched before your process was restarted has {what}, and its "
                         f"notification never reached you: {j['domain']} · {j['thread']}, log {j['path']}. "
                         "Tell him now, the way you would for any landed job.")

    async def settle_queued(self, t_result):
        """A message he sent mid-work is either absorbed into that turn (no event says so) or runs as the next turn,
        which starts within about a second of the result. No new turn by then: it was absorbed."""
        await asyncio.sleep(2.5)
        if self.last_init < t_result and self.pending == 0 and not self.reply_open:
            self.log.ev("queued_absorbed", n=self.queued_mid)
            self.queued_mid = 0
            self.post_mid = False  # its answer was in the reply that just went out

    async def open_reply(self):
        self.reply_id += 1
        self.reply_open, self.reply_text, self.filter = True, "", SpeechFilter()
        unasked = (self.pending == 0 and self.queued_mid == 0) or self.announcing  # a harness announcement counts too
        self.announcing = False
        self.reply_spoken = not (unasked and (self.in_turn or self.held))  # an unasked turn (a job landed) waits for no one: screen only if he is mid-sentence
        if not unasked and not self.remote and (self.post_mid or (self.origins and self.origins[0] == TEXT_HOW)):
            self.reply_spoken = False  # typed in Discord and he isn't in the call: text back, not the desktop speakers
        self.dlive, self.dseg, self.dseg_at, self.dsent, self.dposted = self.discord_live(unasked), 0, 0, "", False
        answers_text = not unasked and (self.post_mid or (bool(self.origins) and self.origins[0] == TEXT_HOW))
        self.dreply_chan = self.dchan if answers_text else "general"  # a job landing or the call goes to #general
        if unasked:
            self.log.ev("unasked_reply", reply=self.reply_id, spoken=self.reply_spoken)
            await self.chime()  # so it catches him while he's on something else
            await self.open_convo("job")  # a job landed: he can answer without the wake word
        await self.to_page({"type": "reply_start", "reply": self.reply_id, "unasked": unasked, "spoken": self.reply_spoken})

    # ---------- speech out ----------
    async def speak(self, text, reply=None):
        is_echo = reply in ("echo", "notice")  # side lines (the "heard you" echo, a harness notice), not a reply
        if (not is_echo and (not self.reply_spoken or self.mute_msg)) or is_silent(text):
            return
        self.last_activity = time.monotonic()
        self.chunk_seq += 1
        cid = self.chunk_seq
        if not is_echo:
            self.last_talker_chunk = cid
            self.turn_spoke = True
        await self.to_page({"type": "chunk", "id": cid, "reply": reply or self.reply_id, "text": text, "browser": not self.key})
        self.log.ev("chunk", id=cid, reply=reply or self.reply_id, text=text)
        if self.key:
            await self.tts_send(cid, text)

    async def tts_connect(self):
        q = urlencode({"model": self.args.voice, "encoding": "linear16", "sample_rate": TTS_RATE, "speed": self.args.speed})
        self.tts = await self.session.ws_connect(f"{TTS_URL}?{q}", headers={"Authorization": f"Token {self.key}"}, heartbeat=20)
        asyncio.create_task(self.tts_reader(self.tts))
        self.log.ev("tts_connected", speed=self.args.speed, voice=self.args.voice)

    async def tts_send(self, cid, text):
        if self.tts_stale and not self.tts_queue:  # new speed or voice, and nothing of the old one still in flight
            await self.reset_tts()
        for attempt in range(2):
            try:
                if self.tts is None or self.tts.closed:
                    await self.tts_connect()
                self.tts_queue.append(cid)
                self.tts_sent_at[cid] = time.perf_counter()
                await self.tts.send_json({"type": "Speak", "text": text})
                await self.tts.send_json({"type": "Flush"})
                return
            except Exception as e:
                self.log.ev("tts_error", error=repr(e))
                if cid in self.tts_queue:
                    self.tts_queue.remove(cid)
                self.tts = None
        await self.to_page({"type": "error", "text": "speech output failed twice; see the log"})

    async def tts_reader(self, ws):
        async for msg in ws:
            if msg.type == WSMsgType.BINARY:
                if self.tts_drop or not self.tts_queue:
                    continue
                cid = self.tts_queue[0]
                t = self.tts_sent_at.pop(cid, None)
                if t is not None:
                    self.log.ev("tts_first_audio", id=cid, ms=round((time.perf_counter() - t) * 1000))
                await self.to_page_bytes(struct.pack("<I", cid) + msg.data)
            elif msg.type == WSMsgType.TEXT:
                j = json.loads(msg.data)
                kind = j.get("type")
                if kind == "Cleared":
                    self.tts_drop = False
                elif kind == "Flushed" and not self.tts_drop and self.tts_queue:
                    await self.to_page({"type": "chunk_end", "id": self.tts_queue.pop(0)})
                elif kind in ("Warning", "Error"):
                    self.log.ev("tts_" + kind.lower(), msg=j)
            elif msg.type in (WSMsgType.CLOSED, WSMsgType.ERROR):
                break
        if self.tts is ws:
            self.tts = None
        self.log.ev("tts_closed", code=ws.close_code)

    # ---------- speech in ----------
    @property
    def ptt_mode(self):
        """Push-to-talk in effect: the saved setting, or other apps playing sound (audiowatch.py)."""
        return getattr(self.args, "listen", "hands-free") == "push-to-talk" or self.auto_ptt_on

    # ---------- push-to-talk while other apps play sound (audiowatch.py) ----------
    def set_auto_want(self, on: bool, who: list):
        """From the watcher thread (via call_soon_threadsafe): other sound started or stopped."""
        self.auto_want, self.auto_who = on, list(who)
        self.log.ev("other_audio", on=on, who=who)

    async def auto_loop(self):
        while True:
            await asyncio.sleep(0.5)
            try:
                await self.auto_tick()
            except Exception as e:
                self.log.ev("harness_error", where="auto_ptt", error=repr(e))

    async def auto_tick(self):
        if not self.auto_want:
            self.auto_hold = False  # the other sound stopped: a manual override ends with it
        want = self.auto_want and not self.auto_hold and getattr(self.args, "auto_ptt", True)
        if want == self.auto_ptt_on or self.in_turn or self.held or self.ptt_held:
            return  # never switch under him mid-sentence
        before = self.ptt_mode
        self.auto_ptt_on = want
        if self.ptt_mode == before:
            return  # he already chose push-to-talk himself: nothing changes for him
        await self.set_listen(auto=True)
        # shown, not said (Hunter, 2026-09-29: "a visual indicator, but not a spoken indicator"): the page's state
        # follows the mode message set_listen sent. Back to hands-free means open: he can just talk, no wake word
        # (the switch said "listening hands-free" and then wanted "hey jarvis", 2026-09-29)
        if not want:
            await self.open_convo("auto")

    async def request_listen(self, target: str):
        """Shift+Pause, the tray, the page: switch what is in effect now."""
        if target == self.args.listen:
            if self.ptt_mode != (target == "push-to-talk"):  # only the automatic switch differs: override it
                self.auto_hold, self.auto_ptt_on = True, False
                await self.set_listen()
        else:
            save_setting("listen", target)  # settings.json applies it within a second (reload.py -> set_listen)

    async def mic(self, data: bytes):
        """Every 80 ms mic frame. What reaches Deepgram (billed per streamed second): in push-to-talk, only while the
        key is held (plus a short tail); in hands-free, nothing until the wake word, then only while the voice detector
        hears speech, for vad_hangover_s after it, and while Deepgram is mid-turn (it needs the silence to end it)."""
        remote = self.remote  # the Discord call: joining it is the wake word; the desktop's mute and key don't apply
        if (self.muted and not remote) or not self.key:
            return
        now = time.monotonic()
        if self.ptt_held or now < self.ptt_tail_until:
            send = True
        elif self.ptt_mode and not remote:
            send = False
        elif not self.awake and not remote:  # hands-free, asleep: only the local wake detector hears this
            self.ring.append(data)
            if self.wake.feed(data):
                await self.open_convo("wake")
            return
        else:
            if self.vad is None or self.vad.prob(data) >= self.args.vad_threshold:
                self.voice_until = now + self.args.vad_hangover_s
            send = now < self.voice_until or self.in_turn or bool(self.held)
        if not send:
            self.ring.append(data)  # the preroll for when speech starts
            self.streaming = False
            if self.stt is not None and not self.stt.closed and now - self.last_streamed > 8:
                await self.reset_stt()  # an idle socket: close it cleanly; speech reopens it (with the preroll)
            return
        frames = [data]
        if not self.streaming:  # opening: the last half second first, so the first syllable isn't lost
            frames = list(self.ring)[-6:] + frames
            self.ring.clear()
            self.streaming = True
        self.last_streamed = now
        self.stream_s += 0.08 * len(frames)
        for f in frames:
            await self.stt_frame(f)

    async def stt_frame(self, data: bytes):
        if self.stt is None or self.stt.closed:
            if time.monotonic() < self.stt_retry_at:  # the last connect failed; don't hammer
                return
            self.stt_backlog.append(data)
            if not self.stt_connecting:
                self.stt_connecting = True
                asyncio.create_task(self.stt_connect())
            return
        try:
            await self.stt.send_bytes(data)
        except Exception:
            self.stt = None

    # ---------- wake word: open until a lull (claudius's LULL_GAP) ----------
    # ---------- push-to-talk (listen.py polls the key) ----------
    # ---------- permission questions (--permission-prompt-tool stdio: the CLI asks, the harness asks him) ----------
    async def ask_permission(self, ev):
        req = ev.get("request") or {}
        inp = req.get("input") or {}
        what = str(inp.get("command") or inp.get("file_path") or inp.get("url") or json.dumps(inp))[:400]
        self.perms.append({"id": ev["request_id"], "tool": req.get("tool_name", "?"), "what": what,
                           "desc": str(req.get("description") or "")[:160], "input": inp})
        if len(self.perms) == 1:
            await self.put_question()

    async def put_question(self):
        p = self.perms[0]
        self.perm = p
        self.log.ev("permission_ask", tool=p["tool"], what=p["what"][:200])
        await self.to_page({"type": "permission", "id": p["id"], "tool": p["tool"], "what": p["what"], "desc": p["desc"]})
        line = f"I need your OK to {p['desc'][0].lower() + p['desc'][1:] if p['desc'] else 'run a ' + p['tool'] + ' command'}. Yes or no?"
        await self.speak(line.replace("..", "."), reply="notice")
        if self.dlive or self.post_mid or (self.origins and self.origins[0] == TEXT_HOW):  # he's reading in Discord: ask him there too
            await self.to_dtext(f"{line.replace('..', '.')}\n```\n{p['what'][:1500]}\n```",
                                self.dreply_chan if self.dlive else self.dchan)
        p["timer"] = asyncio.create_task(self.permission_timeout(p["id"]))

    async def permission_timeout(self, pid, limit_s: float = 300.0):
        await asyncio.sleep(limit_s)
        if self.perm is not None and self.perm["id"] == pid:
            await self.answer_permission(False, "No answer from him within five minutes; not run.", "timeout")

    async def answer_permission(self, allow: bool, message: str = "", how: str = "voice"):
        p = self.perms.pop(0) if self.perms else None
        self.perm = None
        if p is None:
            return
        if p.get("timer"):
            p["timer"].cancel()
        resp = ({"behavior": "allow", "updatedInput": p["input"]} if allow
                else {"behavior": "deny", "message": message or "He said no."})
        self.talker.send({"type": "control_response", "response": {"subtype": "success", "request_id": p["id"], "response": resp}})
        self.log.ev("permission_answer", allow=allow, how=how, tool=p["tool"])
        await self.to_page({"type": "permission_done", "id": p["id"], "allow": allow})
        if self.perms:
            await self.put_question()

    async def talk_tap(self):
        """The toggle key (listen.TapKey: the Copilot key): tap to start talking, tap again to end the turn now."""
        if self.muted:
            await self.note("muted: Pause/Break first")
            return
        if self.ptt_held and self.ptt_toggled:
            self.ptt_toggled = False
            if self.toggle_timer is not None:
                self.toggle_timer.cancel()
            await self.to_page({"type": "cue", "on": False})
            await self.ptt(False, finish=True)
        elif not self.ptt_held:
            self.ptt_toggled = True
            await self.to_page({"type": "cue", "on": True})
            await self.ptt(True)
            self.toggle_timer = asyncio.create_task(self.toggle_timeout())

    async def end_toggle(self, why: str):
        """The tapped turn is over (Deepgram heard him finish): stop listening like a second tap would, without the
        release's silence push (the turn already ended)."""
        if not (self.ptt_held and self.ptt_toggled):
            return
        self.ptt_toggled = self.ptt_held = False
        if self.toggle_timer is not None:
            self.toggle_timer.cancel()
            self.toggle_timer = None
        self.ptt_tail_until = time.monotonic() + 0.3
        self.log.ev("ptt", down=False, why=why)
        await self.to_page({"type": "cue", "on": False})
        await self.to_page({"type": "ptt", "on": False})
        if self.ducker is not None:
            self.ducker.restore()

    async def toggle_timeout(self, limit_s: float = 120.0):
        """He tapped to talk and never tapped again: end the turn anyway."""
        await asyncio.sleep(limit_s)
        if self.ptt_held and self.ptt_toggled:
            self.log.ev("toggle_timeout")
            self.toggle_timer = None
            await self.talk_tap()

    def key_label(self) -> str:
        """The key named on the page: the hold key, or with hold off the modifier tap key (Right Ctrl)."""
        from listen import talk_keys, vk
        if vk(self.args.ptt_key):
            return ptt_label(self.args.ptt_key)
        mods = talk_keys(getattr(self.args, "talk_key", ""))[1]
        return ptt_label(mods[0]) if mods else "Copilot"

    def talk_hint(self) -> str:
        """How to talk in push-to-talk, in words: "tap Copilot or Right Ctrl", "hold Right Ctrl", or both."""
        from listen import talk_keys, vk
        hook, mods = talk_keys(getattr(self.args, "talk_key", ""))
        taps = ["Copilot" if n == "copilot" else ptt_label(n) for n in hook + mods]
        parts = [f"tap {' or '.join(taps)}"] if taps else []
        if vk(self.args.ptt_key):
            parts.append(f"hold {ptt_label(self.args.ptt_key)}")
        return " or ".join(parts) or "tap the orb"

    async def ptt(self, down: bool, finish: bool = False):
        if self.muted or not self.key:
            return
        self.log.ev("ptt", down=down)
        if down:
            self.ptt_held = True
            if self.ptt_task is not None:
                self.ptt_task.cancel()
                self.ptt_task = None
            if self.playing or self.generating:  # holding the key takes the floor
                await self.cut("ptt")
            if not self.ptt_mode:
                await self.open_convo("key")
            await self.to_page({"type": "ptt", "on": True})
            if self.ducker is not None and getattr(self.args, "duck", True) and not self.remote:
                self.ducker.duck()  # the rest of the computer quieter while he talks (its own thread)
        else:
            self.ptt_held = False
            self.ptt_tail_until = time.monotonic() + 0.3  # the last syllable
            await self.to_page({"type": "ptt", "on": False})
            if self.ducker is not None:
                self.ducker.restore()
            if self.ptt_mode or finish:  # a toggle tap ends the turn in hands-free too
                self.ptt_task = asyncio.create_task(self.ptt_finish())

    async def ptt_finish(self):
        """Release means done: don't wait for real silence. A second of silence tells Deepgram the turn ended; if it
        still hasn't said so, take the last words it sent."""
        await asyncio.sleep(0.35)
        if self.stt is not None and not self.stt.closed:
            for _ in range(12):
                await self.stt.send_bytes(b"\0" * 2560)
        t = time.monotonic()
        while self.in_turn and time.monotonic() - t < 2.0:
            await asyncio.sleep(0.05)
        if self.in_turn and self.last_update:
            text, self.last_update, self.in_turn = self.last_update, "", False
            self.log.ev("ptt_finalized", text=text)
            await self.reset_stt()  # drop Deepgram's half-open turn so it can't arrive twice
            self.held = ""
            await self.his_turn(text, "voice")
        elif self.held and not self.in_turn:  # he paused while holding, then let go without saying more
            text, self.held = self.held, ""
            await self.his_turn(text, "voice")
        self.ptt_task = None

    async def set_listen(self, auto: bool = False):
        """The mode in effect changed: settings.json "listen" (Shift+Pause, the tray, the page, the router editing it),
        or the automatic switch for other sound (auto=True)."""
        if not auto and self.auto_ptt_on:  # a manual choice wins until the other sound stops
            self.auto_ptt_on, self.auto_hold = False, True
        self.log.ev("listen", mode=self.args.listen, effective="push-to-talk" if self.ptt_mode else "hands-free", auto=auto)
        await self.reset_stt()
        self.in_turn = False
        if self.ptt_mode:
            self.awake = False
            self.ring.clear()
        elif not auto:
            await self.open_convo("mode")  # he switched to hands-free: he's probably about to talk
        await self.to_page({"type": "mode", "listen": "push-to-talk" if self.ptt_mode else "hands-free",
                            "key": self.key_label(), "auto": self.auto_ptt_on, "hint": self.talk_hint()})
        self.tray_status(f"push to talk: hold {ptt_label(self.args.ptt_key)}" if self.ptt_mode else "listening")

    async def chime(self):
        """A job landed: a soft chime, from the page if it's open, else from Windows (the window may be closed)."""
        if self.page is not None and not self.page.closed:
            await self.to_page({"type": "chime"})
        elif sys.platform == "win32":
            try:
                import winsound
                winsound.PlaySound(str(chime_wav()), winsound.SND_FILENAME | winsound.SND_ASYNC)
            except Exception:
                pass

    async def open_convo(self, source):
        if self.awake:
            return
        if source == "wake" and self.presence is not None:
            self.presence.contact("woke it")  # no nudge for the next 20 minutes
        self.awake, self.last_activity = True, time.monotonic()
        self.voice_until = time.monotonic() + self.args.vad_hangover_s
        self.stt_backlog = list(self.ring)[-PREROLL_FRAMES:] if source == "wake" else []  # the words right after the wake word
        if source == "wake":
            self.ring.clear()
            self.streaming = True
        self.log.ev("wake", state="open", source=source)
        self.tray_status("listening")
        await self.to_page({"type": "wake", "state": "open", "source": source})

    async def sleep(self, source):
        if self.wake is None or not self.awake:
            return
        self.awake = False
        self.ring.clear()
        self.wake.reset()
        ws, self.stt = self.stt, None
        if ws is not None and not ws.closed:
            try:
                await ws.send_json({"type": "CloseStream"})
                await ws.close()
            except Exception:
                pass
        self.log.ev("wake", state="asleep", source=source)
        self.tray_status("waiting for the wake word")
        await self.to_page({"type": "wake", "state": "asleep", "source": source})

    async def sleep_when_done(self, reply_id, limit_s: float = 60.0):
        """The router ended its reply with [[sleep]] (Hunter, 2026-12-17: "it'd be nice if ... you could, like, know
        when to stop listening automatically"): once that reply has played and the mic has been quiet for
        sleep_grace_s, back to waiting for the wake word, as if he'd said "stop listening". Anything from him first (he
        starts talking, a new turn, another reply) keeps it listening; so does sound that never stops (limit_s)."""
        self.log.ev("sleep_asked", reply=reply_id)
        grace = getattr(self.args, "sleep_grace_s", 1.5)
        end, quiet_since = time.monotonic() + limit_s, None
        while time.monotonic() < end:
            if self.in_turn or self.held or self.generating or self.reply_id != reply_id:
                self.log.ev("sleep_cancelled", reply=reply_id, why="he went on" if self.in_turn or self.held else "a new turn")
                return
            now = time.monotonic()
            if self.playing or self.tts_queue or now < self.voice_until:  # still talking, or the mic still hears voice
                quiet_since = None
            elif quiet_since is None:
                quiet_since = now
            elif now - quiet_since >= grace:
                await self.sleep("router")
                return
            await asyncio.sleep(0.1)
        self.log.ev("sleep_cancelled", reply=reply_id, why="never quiet")

    async def check_lull(self):
        if (self.wake is not None and self.awake and not (self.playing or self.generating or self.in_turn)
                and time.monotonic() - self.last_activity > self.args.lull_s):
            await self.sleep("lull")

    async def lull_loop(self):
        while True:
            await asyncio.sleep(5)
            await self.check_lull()

    async def stt_connect(self):
        try:
            params = [("model", "flux-general-en"), ("encoding", "linear16"), ("sample_rate", "16000"),
                      ("eot_threshold", self.args.eot), ("eager_eot_threshold", self.args.eager_eot),
                      ("eot_timeout_ms", self.args.eot_timeout_ms)] + [("keyterm", k) for k in keyterms()]
            ws = await self.session.ws_connect(f"{STT_URL}?{urlencode(params)}", headers={"Authorization": f"Token {self.key}"}, heartbeat=20)
            for b in self.stt_backlog[-50:]:  # at most 4 s of what was said while connecting
                await ws.send_bytes(b)
            self.stt_backlog = []
            self.stt = ws
            self.log.ev("stt_connected")
            asyncio.create_task(self.stt_reader(ws))
        except Exception as e:
            self.log.ev("stt_error", error=repr(e))
            await self.to_page({"type": "error", "text": f"speech-to-text connect failed ({getattr(e, 'status', '') or e!r}); retrying in 5 s"})
            self.stt_backlog = []
            self.stt_retry_at = time.monotonic() + 5
        finally:
            self.stt_connecting = False

    async def stt_reader(self, ws):
        async for msg in ws:
            if msg.type == WSMsgType.TEXT:
                j = json.loads(msg.data)
                if j.get("type") == "TurnInfo":
                    try:
                        await self.on_turn(j.get("event"), (j.get("transcript") or "").strip())
                    except Exception as e:
                        self.log.ev("harness_error", where="on_turn", error=repr(e))
                elif j.get("type") == "Error":
                    self.log.ev("stt_fatal", msg=j)
                    await self.to_page({"type": "error", "text": f"speech-to-text: {j.get('description')}"})
            elif msg.type in (WSMsgType.CLOSED, WSMsgType.ERROR):
                break
        if self.stt is ws:
            self.stt = None
            self.in_turn = False  # a turn Deepgram never ended can't hold the gate open
        self.log.ev("stt_closed", code=ws.close_code, streamed_s=round(self.stream_s, 1))

    async def on_turn(self, event, text):
        self.last_activity = time.monotonic()
        now = strip_wake(text)
        text = join_turn(self.held, now)  # all of his turn, across a held pause
        await self.to_page({"type": "hear", "event": event, "text": text})
        if event != "Update":
            self.log.ev("turn", event=event, text=now)
        if event == "StartOfTurn" or (event == "Update" and words(now)):  # Flux sends the first words as an Update, then StartOfTurn
            if event == "StartOfTurn":
                self.echo_future = None
            self.in_turn = True
            if self.hold_task is not None:  # he went on after "um, and": the rest joins the held words
                self.hold_task.cancel()
                self.hold_task = None
        if event == "Update":
            self.last_update = text
            if (self.playing or self.generating) and words(now) and not is_backchannel(now) and not is_mute(now):
                await self.cut("update", now)
        elif event == "EagerEndOfTurn":
            if self.echo and not self.echo.busy and not is_backchannel(text) and not unfinished(text):
                self.echo_future = asyncio.get_running_loop().run_in_executor(None, self.echo.ask, text)
        elif event == "TurnResumed":
            self.echo_future = None
        elif event == "EndOfTurn":
            self.in_turn = False
            if text and self.ptt_toggled and getattr(self.args, "toggle_autoend", True):
                # a tapped turn ends itself when he's done (Hunter, 2026-09-29: "auto complete instead of me having to
                # toggle it off"); after "um, and" it waits hold_s for the rest, still listening; a second tap ends it now
                if unfinished(text):
                    self.held = text
                    if self.hold_task is not None:
                        self.hold_task.cancel()
                    self.hold_task = asyncio.create_task(self.release_held())
                    self.log.ev("held", text=text, toggle=True)
                    await self.to_page({"type": "hear", "event": "Held", "text": text})
                else:
                    self.held = ""
                    await self.end_toggle("end of turn")
                    await self.his_turn(text, "voice")
            elif text and self.ptt_held:  # a pause while he still holds the key: keep it, the release ends the turn
                self.held = text
                self.log.ev("held", text=text, ptt=True)
                await self.to_page({"type": "hear", "event": "Held", "text": text})
            elif text and unfinished(text) and not self.ptt_mode:  # Flux ends the turn about a second after "um, and"; he usually hasn't
                self.held = text
                self.hold_task = asyncio.create_task(self.release_held())
                self.log.ev("held", text=text)
                await self.to_page({"type": "hear", "event": "Held", "text": text})
            elif text:
                self.held = ""
                await self.his_turn(text, "voice")
            else:  # nothing to send: this turn's cut state ends here
                self.cut_this_turn = self.continuing = False

    async def release_held(self):
        """He trailed off and didn't go on: answer what he said."""
        await asyncio.sleep(self.args.hold_s)
        text, self.held, self.hold_task = self.held, "", None
        self.log.ev("hold_released", text=text)
        await self.end_toggle("trailed off")  # a tapped turn that stopped at "um, and" ends here too
        await self.his_turn(text, "voice")

    async def his_turn(self, text, how):
        self.t_eot = time.perf_counter()
        self.last_activity = time.monotonic()
        if self.presence is not None:
            self.presence.contact("spoke")  # said or typed: no nudge for the next 20 minutes
        if self.perm is not None:  # he's answering the permission question, not talking to the router
            self.cut_this_turn = self.continuing = self.soft_cut = False
            if how == "voice" and getattr(self.args, "ack", True):
                await self.to_page({"type": "ack"})
            self.log.line(f"Hunter ({how}, answering a permission question)", text)
            await self.to_page({"type": "you", "text": text, "how": how, "cont": False})
            if is_yes(text):
                await self.answer_permission(True, how=how)
            else:  # a no, or anything else: his words go back as the reason, so the router can explain or ask again
                await self.answer_permission(False, f"He answered: {text}", how=how)
            return
        if how == "voice" and is_mute(text):
            self.cut_this_turn = self.continuing = False
            if self.wake is not None:
                await self.sleep("voice")  # back to waiting for the wake word
            else:
                await self.set_mute(True, "voice")
            return
        busy = self.playing or self.generating
        was_cut = self.cut_this_turn and how == "voice"
        if how == "voice" and busy and is_backchannel(text) and not was_cut:
            self.log.ev("backchannel_ignored", text=text)
            return
        if busy and not was_cut:
            self.cut_this_turn = False
            await self.cut("end_of_turn" if how == "voice" else "typed", text)
        elif was_cut and self.soft_cut and is_stop(text):  # a soft cut on his first words, and the whole turn says stop
            self.cut_this_turn = False
            await self.cut("stop", text)
        voice = how == "voice"
        on_call = voice and self.remote  # Discord: he wants the spoken "heard you" line there, not the tick
        if voice and not on_call and getattr(self.args, "ack", True):
            await self.to_page({"type": "ack"})  # heard you: at once, before any thinking or tool call
        tag = f"{how}, #todo" if how == TEXT_HOW and self.dchan == "todo" else how  # the label the router reads
        if self.soft_cut and self.cut_this_turn and self.generating:  # it keeps working; this reaches it at the next tool boundary
            self.cut_this_turn = self.continuing = self.soft_cut = False
            self.last_update = ""
            self.log.line(f"Hunter ({tag}, while it worked)", text)
            self.log.ev("his_turn", how=how, text=text, prefix=f"({tag}, while you were working)", queued=True)
            await self.to_page({"type": "you", "text": text, "how": how, "cont": False})
            self.queued_mid += 1
            self.post_mid = self.post_mid or how == TEXT_HOW
            self.talker.user(f"({tag}, while you were working) {text}")
            return
        self.soft_cut = False
        cont = self.continuing and how == "voice"
        if how == "voice" and self.remote:
            how = tag = "voice on Discord"  # he may be away from the desk: the screen doesn't reach him
        prefix = f"({tag})"
        if cont:  # he paused mid-thought and went on before hearing anything: one thought, not a cut-in
            prefix = f"({tag}, continued)"
        elif busy or was_cut:
            try:
                await asyncio.wait_for(self.heard_evt.wait(), 0.3)
            except asyncio.TimeoutError:
                pass
            heard = self.heard.strip()
            prefix = f'({tag}, cut in after: "{heard[-160:]}")' if heard else f"({tag}, cut in before you said anything)"
        self.cut_this_turn = self.continuing = False
        self.last_update = ""
        self.log.line(f"Hunter ({tag})", text)
        self.log.ev("his_turn", how=how, text=text, prefix=prefix)
        await self.to_page({"type": "you", "text": text, "how": how, "cont": cont})
        self.pending += 1
        self.origins.append(how)
        self.t_sent, self.first_delta_logged, self.turn_spoke, self.slow_start = time.perf_counter(), False, False, False
        self.talker.user(f"{prefix} {text}")
        if voice and self.echo and not cont and getattr(self.args, "echo", True):  # (how may read "voice on Discord" by now)
            asyncio.create_task(self.play_echo(text, on_call))
        elif on_call and getattr(self.args, "ack", True):
            await self.to_page({"type": "ack"})

    async def play_echo(self, text, always=False):
        """The quick "heard you" line. On the desktop it waits for the router to start thinking or calling a tool (the
        tick already said "got it"). On the Discord call (always) it is the receipt: spoken at once, before the answer;
        if it can't be (late, or the echo lane judged it not addressed to it), the tick plays instead."""
        fut = self.echo_future
        self.echo_future = None
        t0 = self.t_eot

        async def fallback(why):
            self.log.ev("echo_skipped", why=why)
            if always and not self.turn_spoke and self.t_eot == t0 and getattr(self.args, "ack", True):
                await self.to_page({"type": "ack"})

        if fut is None:
            if self.echo.busy:
                return await fallback("echo lane busy")
            fut = asyncio.get_running_loop().run_in_executor(None, self.echo.ask, text)
        try:
            phrase = await asyncio.wait_for(fut, self.args.echo_late_s)
        except (asyncio.TimeoutError, Exception):
            return await fallback("late")
        self.log.ev("echo_ready", ms=round((time.perf_counter() - t0) * 1000), text=phrase)
        if always:
            if not phrase or is_silent(phrase):
                return await fallback("not addressed to it")
            if not self.turn_spoke and self.t_eot == t0 and not self.cutting and not self.in_turn:
                await self.speak(phrase, reply="echo")
            else:
                self.log.ev("echo_skipped", why="answer already speaking" if self.turn_spoke else "superseded")
            return
        # the echo is "let me think": it plays once the router starts thinking or calling a tool (or says nothing for
        # echo_gate_s); when the router starts by talking, the answer would only wait behind it (about 1.3 s live)
        while (time.perf_counter() - t0 < self.args.echo_gate_s and not self.first_delta_logged and not self.slow_start
               and self.t_eot == t0):
            await asyncio.sleep(0.03)
        if phrase and is_silent(phrase):
            self.log.ev("echo_skipped", why="not addressed to it")
        elif self.first_delta_logged and not self.slow_start and self.t_eot == t0 and not self.turn_spoke:
            self.log.ev("echo_skipped", why="answer already coming")
        elif phrase and not self.turn_spoke and self.t_eot == t0 and not self.cutting and not self.in_turn:
            await self.speak(phrase, reply="echo")
        else:
            self.log.ev("echo_skipped", why="talker already speaking" if self.turn_spoke else "he is talking" if self.in_turn else "superseded")

    async def cut(self, why, text=""):
        if self.cut_this_turn:
            return
        self.cut_this_turn = True
        # mid-work (the turn has called a tool) and not an explicit "stop": silence the voice, leave the work running.
        # Also, "stop" included, whenever a background Agent runs: the CLI's interrupt stops those along with the turn
        # and offers no way to spare them (Hunter, 2026-12-02: "make sure the underlying problem gets fixed"), so the
        # rest of the reply is silenced instead and his words reach the router as (voice, while you were working)
        self.soft_cut = (self.working and not is_stop(text)) or self.bg_fragile > 0
        if self.soft_cut:
            self.continuing = False
            self.mute_msg = True
            self.heard, self.heard_evt = "", asyncio.Event()  # the page answers "stop" with what it had played
            await self.to_page({"type": "stop", "reply": self.reply_id})
            if self.key and self.tts is not None and not self.tts.closed:
                self.tts_drop = True
                self.tts_queue.clear()
                try:
                    await self.tts.send_json({"type": "Clear"})
                except Exception:
                    pass
            self.log.ev("cut", why=why, soft=True, playing=self.playing, **({"spared": self.bg_fragile} if self.bg_fragile else {}))
            return
        self.continuing = why != "typed" and self.pending > 0 and not self.turn_spoke  # nothing of the answer was spoken yet
        self.heard, self.heard_evt = "", asyncio.Event()
        await self.to_page({"type": "stop", "reply": self.reply_id})
        if self.key and self.tts is not None and not self.tts.closed:
            self.tts_drop = True
            self.tts_queue.clear()
            try:
                await self.tts.send_json({"type": "Clear"})
            except Exception:
                pass
        if self.generating:
            self.cutting = True
            self.talker.interrupt()
        self.log.ev("cut", why=why, generating=self.cutting, playing=self.playing, continued=self.continuing)

    async def set_mute(self, on, source):
        self.muted = on
        self.log.ev("mute", on=on, source=source)
        self.tray_status("muted" if on else "listening" if self.awake else "waiting for the wake word")
        await self.to_page({"type": "mute", "on": on, "source": source})

    def tray_status(self, text):
        if getattr(self, "tray", None) and self.page is not None:
            self.tray.status(text)

    # ---------- page ----------
    async def on_page(self, j):
        kind = j.get("type")
        if kind == "text" and j.get("text", "").strip():
            await self.his_turn(j["text"].strip(), "typed")
        elif kind == "mute":
            await self.set_mute(not self.muted if j.get("on") is None else bool(j["on"]), "page")
        elif kind == "heard":
            self.heard = j.get("text") or ""
            self.heard_evt.set()
        elif kind == "playing":
            self.playing = bool(j.get("on"))
        elif kind == "wake" and self.key and not self.muted:  # a tap on the orb while it rests: same as the wake word
            await self.open_convo("tap")
        elif kind == "voice" and j.get("voice") and j["voice"] != self.args.voice:  # the page's voice picker
            self.args.voice = j["voice"]
            self.tts_stale = True  # the next sentence after the current one connects with the new voice
            save_setting("voice", self.args.voice)  # so it survives restarts, and the file shows it
            self.log.ev("voice", voice=self.args.voice)
        elif kind == "permission" and self.perm is not None and j.get("id") == self.perm["id"]:  # a click on Allow/Deny
            await self.answer_permission(bool(j.get("allow")), "He clicked Deny.", how="click")
        elif kind == "setting" and j.get("key") == "listen" and j.get("value") in ("hands-free", "push-to-talk"):
            await self.request_listen(j["value"])
        elif kind == "metric":
            self.log.ev("metric", **{k: v for k, v in j.items() if k != "type"})


# ---------- server ----------
def toggle_listen(h):
    """Hands-free <-> push-to-talk, from what is in effect now (the automatic switch included). Call on the loop."""
    asyncio.ensure_future(h.request_listen("hands-free" if h.ptt_mode else "push-to-talk"))


def hotkey(loop, harness):
    """Pause/Break toggles the mic, Shift+Pause toggles hands-free/push-to-talk, from anywhere (RegisterHotKey; the
    message loop lives on this thread)."""
    user32 = ctypes.windll.user32
    if not user32.RegisterHotKey(None, 1, 0x4000, 0x13):  # MOD_NOREPEAT, VK_PAUSE
        harness.log.ev("hotkey_unavailable")
        return
    if not user32.RegisterHotKey(None, 2, 0x4000 | 0x0004, 0x13):  # MOD_NOREPEAT | MOD_SHIFT, VK_PAUSE
        harness.log.ev("hotkey_unavailable", key="shift+pause")
    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
        if msg.message == 0x0312 and msg.wParam == 2:
            loop.call_soon_threadsafe(toggle_listen, harness)
        elif msg.message == 0x0312:
            loop.call_soon_threadsafe(lambda: asyncio.ensure_future(harness.set_mute(not harness.muted, "key")))


async def watch_files(h: Harness):
    """Live job files and the pending-preferences list, pushed to the page when they change."""
    h.jobs_state = None  # reset by each new page so it gets the current list at once
    while True:
        items = []
        cutoff = time.time() - 12 * 3600
        for f in sorted(LIVE.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)[:8] if LIVE.exists() else []:
            st = f.stat()
            if st.st_mtime < cutoff:
                continue
            text = f.read_text(encoding="utf-8", errors="replace")
            items.append({"name": f.stem, "path": str(f), "age_s": round(time.time() - st.st_mtime), "tail": text[-1800:]})
        prefs = PREFS.read_text(encoding="utf-8") if PREFS.exists() else ""
        state = json.dumps([[i["name"], i["tail"]] for i in items] + [prefs])
        if state != h.jobs_state:
            h.jobs_state = state
            await h.to_page({"type": "jobs", "items": items, "prefs": prefs})
        await asyncio.sleep(2)


DISCORD_PY = Path(r"C:\Users\Its4a\voice-discord\.venv\Scripts\python.exe")
DISCORD_PYW = DISCORD_PY.with_name("pythonw.exe")
NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW: console tools (taskkill) started from the windowless server stay invisible
DISCORD_PID = LOGDIR / "discord.pid"


def _alive(pid: int) -> bool:
    """Is this pid a running process from the Discord venv's python? (a pid can be reused)"""
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    try:
        code = wintypes.DWORD()
        if not k32.GetExitCodeProcess(h, ctypes.byref(code)) or code.value != 259:  # STILL_ACTIVE
            return False
        buf, n = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
        k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n))
        return "voice-discord" in buf.value.lower()
    finally:
        k32.CloseHandle(h)


async def keep_discord(h, port: int):
    """The Discord voice bridge (discord_voice.py, in its own venv) runs detached beside the server and outlives its
    reloads: each server adopts the running one (discord.pid), starts it if it isn't running, and restarts it when its
    file changes. A real quit stops it. Skipped when the venv or claudius's token isn't there."""
    import subprocess
    script, token = HERE / "discord_voice.py", HERE.parent / "phone-bridge" / ".discord-token"
    if sys.platform != "win32" or not (DISCORD_PYW.exists() and script.exists() and token.exists()):
        return
    backoff, fails = 5.0, 0
    while True:
        try:
            st = json.loads(DISCORD_PID.read_text()) if DISCORD_PID.exists() else {}
        except ValueError:
            st = {}
        pid, mtime = st.get("pid"), script.stat().st_mtime_ns
        if time.time() - mtime / 1e9 < 6:
            # the bridge file was written a moment ago and may be mid-edit (several edits in a row): start or swap the
            # bridge only once it has been still for a few seconds. A swap in the middle of a three-part edit started a
            # bridge without its server filter, and it joined the wrong server's call (2026-10-02, 17:01)
            await asyncio.sleep(3)
            continue
        running = bool(pid) and _alive(pid)
        stale = st.get("mtime") != mtime or not st.get("windowless")  # new bridge code, or an old windowed start
        if running and stale and h.remote:
            pass  # he's in the call right now: swap the bridge once he has left, never mid-call
        elif running and stale:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=NO_WINDOW)
            h.log.ev("discord_bridge", action="restart for new code")
            running = False
        if not running:
            if fails:
                await asyncio.sleep(min(backoff * 2 ** (fails - 1), 300))
            # pythonw, never python: the venv's python.exe is a launcher whose console-less child would open a console
            # window of its own (Hunter saw one pop up, 2026-09-29)
            p = subprocess.Popen([str(DISCORD_PYW), str(script), "--port", str(port)], cwd=str(HERE),
                                 creationflags=0x00000200 | NO_WINDOW, close_fds=True,  # CREATE_NEW_PROCESS_GROUP
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            DISCORD_PID.write_text(json.dumps({"pid": p.pid, "mtime": mtime, "t": time.time(), "windowless": True}))
            h.log.ev("discord_bridge", action="started", pid=p.pid)
            await asyncio.sleep(20)
            fails = 0 if _alive(p.pid) else fails + 1
        await asyncio.sleep(3)


def stop_discord():
    try:
        pid = json.loads(DISCORD_PID.read_text()).get("pid")
    except (OSError, ValueError):
        return
    if pid and _alive(pid):
        import subprocess
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=NO_WINDOW)
    DISCORD_PID.unlink(missing_ok=True)


def dtext_route(h):
    """GET /dtext: the Discord bridge's text link. His #general messages come in as turns, replies go back as posts.
    Its own socket, never a page: a page takes the mic and the voice, and this must not move them off the desktop
    window or the call. Only from this machine; the bridge is what checks the message is his."""
    async def handler(request):
        if request.remote not in ("127.0.0.1", "::1"):
            return web.Response(status=403, text="local only\n")
        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)
        old, h.dtext, h.dstreams = h.dtext, ws, False
        if old is not None and not old.closed:
            await old.close()
        h.log.ev("discord_text", link="up")
        try:
            await ws.send_json({"type": "hello", "channels": list(DCHANNELS)})  # the bridge forwards #todo only after this
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    j = json.loads(msg.data)
                except ValueError:
                    continue
                if isinstance(j, dict) and j.get("type") == "posted":  # the bridge's word on a POST /discord message
                    fut = h.dposts.get(j.get("id"))
                    if fut is not None and not fut.done():
                        fut.set_result(j)
                    continue
                if isinstance(j, dict) and j.get("type") == "hello":  # a bridge that edits a message as the reply grows
                    if h.dtext is ws:
                        h.dstreams = bool(j.get("stream"))
                    continue
                text = str(j.get("text") or "").strip() if isinstance(j, dict) else ""
                if text and j.get("type") == "text":
                    asyncio.create_task(h.discord_text(text[:8000], str(j.get("channel") or "general")))
        finally:
            if h.dtext is ws:
                h.dtext, h.dstreams = None, False
                h.log.ev("discord_text", link="down")
        return ws
    return handler


def discord_post_route(h):
    """POST /discord: the router posts into his #general by itself, from any turn. The body is the message (plain text,
    or JSON {"text": ...}); the answer is one line saying whether it went. Only from this machine. Nothing here lets
    anyone talk to the router: it only sends.

        curl -s http://127.0.0.1:8790/discord --data-binary @- <<'EOF'
        The sweep landed: steering beats resampling on 7 of 9 seeds.
        EOF
    """
    async def handler(request):
        if request.remote not in ("127.0.0.1", "::1"):
            return web.Response(status=403, text="local only\n")
        raw = (await request.read()).decode("utf-8", "replace")
        text = raw
        try:
            j = json.loads(raw)
            if isinstance(j, dict) and isinstance(j.get("text"), str):
                text = j["text"]
        except ValueError:
            pass
        text = text.strip()
        if not text:
            return web.Response(status=400, text="NOT SENT: no message. Send the text as the request body.\n")
        if len(text) > 20000:
            return web.Response(status=413, text=f"NOT SENT: {len(text)} characters is too long (20000 at most). Nothing was posted.\n")
        ok, what = await h.post_discord(text)
        return web.Response(status=200 if ok else 503 if "link is down" in what else 502, text=what + "\n")
    return handler


def own_pages_only(port):
    """Lets in this server's own page and programs on this PC, and refuses every other web page (2026-12-24): a site
    open in his browser could otherwise type to the router as him (/ws, /dtext) or use the mouse and keyboard (/act).
    A browser says which page is asking in Origin, which a page can't fake; curl, Python and the Discord bridge send
    none. Requests a browser sends without one (a frame, a picture) are told by Sec-Fetch-Site. The Host check stops a
    site whose name is pointed at 127.0.0.1."""
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    pages = {f"http://{h}" for h in hosts}

    @web.middleware
    async def check(request, handler):
        origin = request.headers.get("Origin")
        if origin is not None:
            ok = origin in pages
        else:
            ok = request.headers.get("Sec-Fetch-Site") not in ("cross-site", "same-site")
        if not ok or request.host not in hosts:
            return web.Response(status=403, text="only this PC's own page and programs\n")
        return await handler(request)
    return check


def wake_phrase(args) -> str:
    return re.sub(r"_v\d.*$", "", Path(args.wake_model).stem).replace("_", " ")


def real_talker(args):
    def make(sid, resume, on):
        return Proc(router_cmd(args.model, args.effort, sid, resume), str(ROUTER), on).start()
    return make


async def serve(args) -> int:
    ensure_settings(args)
    apply_settings(args, read_settings())  # settings.json wins over the flag defaults, and stays live (reload.py)
    key = deepgram_key()
    wake = None
    if not args.no_wake:
        try:
            from wake import Wake
            wake = Wake(args.wake_model, args.wake_threshold)
        except Exception as e:  # no openwakeword: always open, as before
            print(f"  wake word unavailable ({e!r}); the mic is always open", flush=True)
    last_log = None
    if args.restarted and (LOGDIR / "last.json").exists():
        last_log = json.loads((LOGDIR / "last.json").read_text(encoding="utf-8")).get("log")
    h = Harness(args, real_talker(args), None, key, log=Log(args.sid or "", reuse=last_log) if last_log else None, wake=wake)
    state = LOGDIR / "restart.json"
    if args.restarted and state.exists():  # carry over what a reload would otherwise reset
        st = json.loads(state.read_text(encoding="utf-8"))
        if time.time() - st.get("t", 0) < 300:
            h.muted = bool(st.get("muted"))
            if st.get("awake") and wake is not None:
                h.awake = True
        state.unlink(missing_ok=True)
    if h.log.reused:
        h.log.line("harness", "reloaded (new code); same session")
    h.log.ev("start", restarted=bool(args.restarted), speed=args.speed, voice=args.voice)
    h.quit_evt = asyncio.Event()
    h.session = ClientSession()
    h.start_talker(resume=args.resume_last)
    loop = asyncio.get_running_loop()
    h.echo = await loop.run_in_executor(None, Echo)
    try:
        h.vad = Voice()  # gates the open mic: Deepgram only hears speech
    except Exception as e:
        print(f"  voice detector unavailable ({e!r}); the open mic streams in full", flush=True)
    KeyWatcher(lambda: args.ptt_key, lambda down: loop.call_soon_threadsafe(lambda: asyncio.ensure_future(h.ptt(down))))
    try:  # the toggle key (the Copilot key): a low-level keyboard hook, which also keeps Windows from reacting to it
        from listen import ModTap, TapKey, talk_keys
        tap = lambda: loop.call_soon_threadsafe(lambda: asyncio.ensure_future(h.talk_tap()))
        TapKey(lambda: getattr(args, "talk_key", "copilot"), tap)                    # Copilot: a hook, swallowed
        ModTap(lambda: talk_keys(getattr(args, "talk_key", ""))[1], tap)             # Right Ctrl: a clean tap only
    except Exception as e:
        print(f"  toggle key unavailable ({e!r})", flush=True)
    try:  # push-to-talk while other apps play sound; the rest of the computer quieter while he talks
        if not (getattr(args, "auto_ptt", True) or getattr(args, "duck", True)):
            raise RuntimeError("auto_ptt and duck both off at start: no audio COM at all (it crashed 2026-09-29)")
        from audiowatch import Ducker, Watch
        watch = Watch(lambda on, who: loop.call_soon_threadsafe(h.set_auto_want, on, who),
                      enabled=lambda: getattr(args, "auto_ptt", True))  # off: no audio COM from the watcher at all
        h.ducker = Ducker(watch, LOGDIR / "ducked.json")
        asyncio.create_task(h.auto_loop())
    except Exception as e:
        print(f"  other-audio watch unavailable ({e!r})", flush=True)
    reloader = Reloader(h, ROUTER, LOGDIR)
    asyncio.create_task(h.talker_loop())
    asyncio.create_task(watch_files(h))
    asyncio.create_task(h.lull_loop())
    asyncio.create_task(reloader.loop())
    from jobs import Jobs
    h.jobs = Jobs(h.announce_job, h.log)
    asyncio.create_task(h.jobs.loop(lambda: h.idle(ignore_jobs=True)))
    if not args.no_discord:
        asyncio.create_task(keep_discord(h, args.port))
    threading.Thread(target=hotkey, args=(loop, h), daemon=True).start()
    (LOGDIR / "last.json").write_text(json.dumps({"sid": h.sid, "log": str(h.log.md)}), encoding="utf-8")
    if not args.no_pointer and not h.log.reused:
        with open(ROUTER / ".memory" / "MEMORY.md", "a", encoding="utf-8") as fh:
            fh.write(f"- [voice · voice-router session · {datetime.datetime.now():%Y-%m-%d %H:%M}]({h.log.md})"
                     f" — raw transcript {transcript_of(h.sid)}\n")

    url = f"http://127.0.0.1:{args.port}/"
    quit_evt = h.quit_evt
    tray = None
    if not args.no_browser:
        try:
            import shell
            tray = shell.Tray(on_open=lambda: shell.open_window(url),
                              on_mute=lambda: loop.call_soon_threadsafe(lambda: asyncio.ensure_future(h.set_mute(not h.muted, "tray"))),
                              on_quit=lambda: loop.call_soon_threadsafe(quit_evt.set),
                              is_muted=lambda: h.muted,
                              on_ptt=lambda: loop.call_soon_threadsafe(toggle_listen, h),
                              is_ptt=lambda: h.ptt_mode)
        except Exception as e:  # no pystray: no tray icon, everything else as before
            print(f"  tray icon unavailable ({e!r})", flush=True)
    h.tray = tray

    async def ws_handler(request):
        """Every page (the desktop window, the Discord bridge) connects here. One is active: the Discord bridge while
        he's in the call, else the latest window. Only the active page feeds the mic and gets the audio."""
        ws = web.WebSocketResponse(max_msg_size=8 * 1024 * 1024)
        await ws.prepare(request)
        h.pages.append(ws)
        await h.pick_page()
        if tray and h.page is ws:
            tray.status("listening" if h.awake else "waiting for the wake word")
        await ws.send_json({"type": "hello", "boot": h.boot, "key": bool(key), "muted": h.muted, "sid": h.sid, "log": str(h.log.md),
                            "voice": args.voice, "targets": TARGETS, "wake": h.awake and "open" or "asleep",
                            "phrase": wake_phrase(args) if wake else None, "page": reloader.page_version(),
                            "listen": "push-to-talk" if h.ptt_mode else "hands-free", "auto": h.auto_ptt_on,
                            "ptt_key": h.key_label(), "hint": h.talk_hint()})
        if h.limit_msg:  # still out of usage: a page that connects now shows it too (no second spoken line)
            await ws.send_json({**h.limit_msg, "replay": True})
        h.jobs_state = None
        try:
            async for msg in ws:
                if msg.type == WSMsgType.BINARY:
                    if ws is h.page:
                        await h.mic(msg.data)
                elif msg.type == WSMsgType.TEXT:
                    j = json.loads(msg.data)
                    if j.get("type") == "client":  # the Discord bridge says what it is
                        h.page_kinds[id(ws)] = str(j.get("kind", ""))
                        await h.pick_page()
                        continue
                    if j.get("type") == "text":  # a typed cut-in waits for the page's "heard", which arrives on this same socket
                        asyncio.create_task(h.on_page(j))
                        continue
                    if ws is not h.page and j.get("type") in ("playing", "heard", "metric"):
                        continue  # audio state from a page that isn't playing anything
                    try:
                        await h.on_page(j)
                    except Exception as e:
                        h.log.ev("harness_error", where="on_page", error=repr(e))
        finally:
            if ws in h.pages:
                h.pages.remove(ws)
            h.page_kinds.pop(id(ws), None)
            was = h.page is ws
            await h.pick_page()
            if was and h.page is None and tray:  # the page is the ears: with the window closed nothing is heard
                tray.status("window closed, not listening (Open to listen)")
        return ws

    app = web.Application(middlewares=[own_pages_only(args.port)])
    app.router.add_get("/", lambda r: web.FileResponse(PAGE / "index.html", headers={"Cache-Control": "no-cache"}))
    app.router.add_get("/ws", ws_handler)

    app.router.add_get("/dtext", dtext_route(h))
    app.router.add_post("/discord", discord_post_route(h))
    app.router.add_get("/ping", lambda r: web.json_response({"app": "voice-router", "sid": h.sid}))

    async def screen_shot(request):
        """What's on his screen: the path of a downscaled JPEG of every monitor (or ?monitor=N, ?full=1), ~0.2 s.
        desktop.screenshot wakes a sleeping display first; a locked session answers "screen is locked" and nothing
        is captured."""
        import desktop
        q = request.query
        try:
            r = await loop.run_in_executor(None, desktop.screenshot, q.get("monitor"), q.get("full") in ("1", "true"))
        except Exception as e:
            return web.Response(text=f"screen capture failed: {e!r}\n", status=500)
        if r.get("locked"):
            h.log.ev("screen", locked=True)
            return web.Response(text=r["text"] + "\n") if "json" not in q else web.json_response(r)
        h.log.ev("screen", **{k: r[k] for k in ("size", "ms")})
        return web.Response(text=r["path"] + "\n") if "json" not in q else web.json_response(r)

    app.router.add_get("/screen", screen_shot)

    async def cam_shot(request):
        """His newest phone photo (the bridge's /cam page saves it): the path, then its age; ?json for both as JSON."""
        import screen
        r = screen.newest_cam()
        if r is None:
            return web.Response(text="no phone photo yet: he opens http://<your-tailscale-ip>:8377/cam on his phone\n", status=404)
        h.log.ev("cam", age_s=r["age_s"])
        return web.json_response(r) if "json" in request.query else web.Response(text=f"{r['path']}\nage {r['age_s']} s\n")

    app.router.add_get("/cam", cam_shot)
    act_lock = asyncio.Lock()

    async def act(request):
        """Computer use, batched (desktop.py): a list of actions, then one screenshot; one batch at a time."""
        import desktop
        try:
            body = await request.json()
            actions = list(body.get("actions") or [])
        except Exception:
            return web.Response(text='body must be JSON: {"actions": [{"click": [x, y]}, {"type": "..."}, ...]}\n', status=400)
        space, full = body.get("space"), bool(body.get("full"))
        async with act_lock:
            r = await loop.run_in_executor(None, lambda: desktop.run(actions, space, full, body.get("shot", True) is not False,
                                                                     int(body.get("settle_ms", 250))))
        h.log.ev("act", n=len(actions), done=r["done"], stopped=r["stopped"], ms=r["ms"], space=space or "all")
        if "moved the mouse" in r["stopped"]:
            await h.note("stopped using the computer: you moved the mouse")
        return web.json_response(r) if "json" in request.query else web.Response(text=desktop.summary(r, space) + "\n")

    app.router.add_post("/act", act)

    from concurrent.futures import ThreadPoolExecutor

    def uia_thread_init():
        import uiautomation as auto
        auto.InitializeUIAutomationInCurrentThread()  # once, never uninitialized while the server runs

    # UI Automation on one thread for the life of the server. The library keeps one IUIAutomation object for the whole
    # process, made on the first thread that asks; a per-request initialize/uninitialize (as before) tears COM down
    # under it, and a later use or Release of it touches freed memory
    uia_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="uia", initializer=uia_thread_init)

    try:  # unsolicited nudges while he games (presence.py): the foreground window every 30 s, read on the UIA thread
        import presence
        h.presence = presence.Watcher(h, lambda cfg: loop.run_in_executor(uia_pool, presence.sample, cfg))
        if not args.restarted:
            h.presence.contact("started it")
        asyncio.create_task(h.presence.loop())
    except Exception as e:
        print(f"  presence watcher unavailable ({e!r})", flush=True)

    async def elements_ep(request):
        """The window's controls as an indexed table (foreground window, or ?window=part of a title); {"click": "#N"}
        in /act then clicks control N exactly."""
        import desktop, uia

        def read():
            w = uia.window(request.query.get("window"))
            if w is None:
                return None, []
            return w.Name, uia.read(w)
        name, els = await loop.run_in_executor(uia_pool, read)
        if name is None:
            return web.Response(text="no such window\n", status=404)
        desktop.ELEMENTS.clear()
        desktop.ELEMENTS.update({e["i"]: e for e in els})
        return web.Response(text=f"{name}: {len(els)} controls\n{uia.table(els)}\n")

    app.router.add_get("/elements", elements_ep)

    async def fast(request):
        """The Jev fast lane (fastlane.py): a goal (+ strings it may type), driven step by step without screenshots."""
        import desktop, fastlane
        try:
            body = await request.json()
            goal = str(body["goal"])
        except Exception:
            return web.Response(text='body must be JSON: {"goal": "...", "strings": {"name": "text"}, "window": "..."}\n', status=400)
        strings = {str(k): str(v) for k, v in (body.get("strings") or {}).items()}
        async with act_lock:
            r = await loop.run_in_executor(uia_pool, lambda: fastlane.run(
                goal, strings, body.get("window"), int(body.get("max_steps", 8))))
            if r["stopped"] == desktop.LOCKED:
                return web.json_response(r) if "json" in request.query else web.Response(text=desktop.LOCKED + "\n")
            shot = await loop.run_in_executor(None, desktop.screenshot)
        r["screenshot"] = shot.get("path", "")
        h.log.ev("fast", goal=goal[:120], strings=sorted(strings), n=r["n"], stopped=r["stopped"], ms=r["ms"],
                 jev_ms=r["jev_ms"], cost_usd=r["cost_usd"])  # the strings' values stay out of the log
        if "moved the mouse" in r["stopped"]:
            await h.note("stopped using the computer: you moved the mouse")
        return web.json_response(r) if "json" in request.query else web.Response(text=fastlane.summary(r) + "\n")

    app.router.add_post("/fast", fast)
    app.router.add_static("/static", PAGE)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", args.port).start()
    print(f"voice-router on {url}\n  session {h.sid}\n  log     {h.log.md}\n  speech  "
          + ("Deepgram (Flux in, Aura-2 out)" if key else "NO DEEPGRAM_API_KEY: typing only, browser voice")
          + (f"\n  wake    say \"{wake_phrase(args)}\"; open until {args.lull_s:g} s of quiet" if wake else "\n  wake    off: always open")
          + "\n  Pause/Break mutes the mic. Quit from the tray icon, or Ctrl-C here.", flush=True)
    if not args.no_browser and not args.restarted:  # after a reload the window is still open and reconnects by itself
        import shell  # always a direct browser launch: nothing goes through the Windows shell (his DisallowRun blocks Edge there)
        shell.open_window(url, minimized=args.tray)
    try:
        await quit_evt.wait()
    finally:
        h.expect_exit = True  # no auto-restart of the router process while shutting down
        if h.ducker is not None:  # never leave his apps turned down
            try:
                h.ducker.restore().result(timeout=3)
            except Exception:
                pass
        if h.exit_code != RESTART and not args.no_discord:  # a real quit; a reload keeps the Discord call up
            stop_discord()
        if tray:
            tray.stop()
            if h.exit_code != RESTART:
                shell.close_window()
        if h.page is not None and not h.page.closed:  # else runner.cleanup waits on the open page socket for minutes
            await h.page.close()
        h.talker.close()
        h.echo.proc.close()
        await h.session.close()
        try:
            await asyncio.wait_for(runner.cleanup(), 5)
        except asyncio.TimeoutError:
            pass
    return h.exit_code


# ---------- bench / report ----------
def bench(args):
    import queue as _q
    rows = []
    echo = Echo()
    for text in ["so i was thinking about the steering experiment and whether rollback helps",
                 "can you check how the sweep is going", "wait what did the log say about the pain axis"]:
        t = time.perf_counter(); out = echo.ask(text, timeout=5)
        rows.append(("echo phrase ready (Haiku, warm)", (time.perf_counter() - t) * 1000, out))
    echo.proc.close()
    q = _q.Queue()
    p = Proc(router_cmd(args.model, args.effort) + ["--no-session-persistence"], str(ROUTER), q.put).start()
    for text in ["(voice) hey, quick one: you there?", "(voice) what's seven times eight", "(voice) say one sentence about rain"]:
        t = time.perf_counter(); first = None; out = ""
        p.user(text)
        while True:
            ev = q.get(timeout=60)
            d = text_delta(ev)
            if d and first is None:
                first = (time.perf_counter() - t) * 1000
            out += d or ""
            if ev.get("type") in ("result", "exit"):
                break
        rows.append(("router first token (Opus 5.5, warm)", first or -1, out[:70]))
    p.close()
    key = deepgram_key()
    if key:
        async def tts():
            async with ClientSession() as s:
                q2 = urlencode({"model": args.voice, "encoding": "linear16", "sample_rate": TTS_RATE})
                async with s.ws_connect(f"{TTS_URL}?{q2}", headers={"Authorization": f"Token {key}"}) as ws:
                    for text in ["Okay, the steering sweep.", "Four.", "Rain is the sky giving the ground a long drink."]:
                        t = time.perf_counter()
                        await ws.send_json({"type": "Speak", "text": text}); await ws.send_json({"type": "Flush"})
                        first = None
                        async for m in ws:
                            if m.type == WSMsgType.BINARY and first is None:
                                first = (time.perf_counter() - t) * 1000
                            if m.type == WSMsgType.TEXT and json.loads(m.data).get("type") == "Flushed":
                                break
                        rows.append(("speech out first audio (Aura-2)", first or -1, text))
        asyncio.run(tts())
    else:
        rows.append(("speech out first audio (Aura-2)", -1, "not measured: DEEPGRAM_API_KEY unset"))
    print("| stage | ms | text |\n|---|---|---|")
    for name, ms, text in rows:
        print(f"| {name} | {ms:.0f} | {str(text)[:70]} |")


def report():
    vals: dict[str, list[float]] = {}
    for f in sorted(LOGDIR.glob("*/*.jsonl")):
        for line in f.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            if r["kind"] == "metric":
                for k, v in r.items():
                    if k.endswith("_ms") and isinstance(v, (int, float)):
                        vals.setdefault(k, []).append(v)
            elif r["kind"] in ("talker_first_token", "echo_ready", "tts_first_audio") and "ms" in r:
                vals.setdefault(r["kind"] + "_ms", []).append(r["ms"])
    if not vals:
        print("no measurements logged yet")
        return
    print("| measure | n | median ms | p90 ms | target | misses |\n|---|---|---|---|---|---|")
    for k in sorted(vals):
        v = sorted(vals[k]); p90 = v[min(len(v) - 1, int(0.9 * len(v)))]
        tgt = TARGETS.get(k)
        miss = f"{sum(x > tgt for x in v)} of {len(v)}" if tgt else ""
        print(f"| {k} | {len(v)} | {statistics.median(v):.0f} | {p90:.0f} | {tgt or ''} | {miss} |")


# ---------- selftest ----------
class FakeTalker:
    """Scripted stand-in for the router process: every user message gets a reply streamed in small pieces."""

    def __init__(self, on, reply="First sentence here. Second sentence here. Third one.\n[[screen]]\npath/x.md\n[[/screen]]"):
        self.on, self.reply, self.sent, self.interrupts = on, reply, [], 0
        self.task = None
        self.delay = 0.0            # seconds before the first word
        self.think = False          # open the turn with a thinking block, as Opus does when it thinks first

    def user(self, text):
        self.sent.append(text)
        self.task = asyncio.get_running_loop().create_task(self._stream())

    def send(self, obj):  # control messages (permission answers)
        self.__dict__.setdefault("controls", []).append(obj)

    async def _stream(self):
        try:
            if self.think:
                self.on({"type": "stream_event", "event": {"type": "content_block_start", "content_block": {"type": "thinking"}}})
            await asyncio.sleep(self.delay)
            for i in range(0, len(self.reply), 6):
                await asyncio.sleep(0.03)
                self.on({"type": "stream_event", "event": {"delta": {"type": "text_delta", "text": self.reply[i:i + 6]}}})
            self.on({"type": "result", "subtype": "success"})
        except asyncio.CancelledError:
            self.on({"type": "result", "subtype": "error_during_execution"})

    def unasked(self, text):
        async def go():
            for i in range(0, len(text), 6):
                await asyncio.sleep(0.005)
                self.on({"type": "stream_event", "event": {"delta": {"type": "text_delta", "text": text[i:i + 6]}}})
            self.on({"type": "result", "subtype": "success"})
        asyncio.get_running_loop().create_task(go())

    def interrupt(self):
        self.interrupts += 1
        if self.task and not self.task.done():
            self.task.cancel()

    def close(self):
        pass


class FakePage:
    def __init__(self):
        self.msgs = []
        self.closed = False

    async def send_json(self, o):
        self.msgs.append(o)

    async def send_bytes(self, b):
        pass

    def chunks(self):
        return [m["text"] for m in self.msgs if m["type"] == "chunk"]


class FakeLog:
    md = Path("fake.md")

    def ev(self, kind, **kw):
        self.rows = getattr(self, "rows", []) + [(kind, kw)]

    def line(self, who, text):
        pass


async def _selftest_turns() -> int:
    ns = argparse.Namespace(sid="test", voice="x", speed=1.0, echo_late_s=1.2, echo_gate_s=0.3, eot=0.7, eager_eot=0.5,
                            eot_timeout_ms=5000, hold_s=0.3, listen="hands-free", ptt_key="rctrl", vad_threshold=0.5,
                            vad_hangover_s=1.5)
    fakes = []

    def make(sid, resume, on):
        fakes.append(FakeTalker(on)); return fakes[-1]

    h = Harness(ns, make, None, key=None, log=FakeLog())
    h.page = FakePage()
    h.start_talker()
    loop_task = asyncio.create_task(h.talker_loop())
    ok = 0

    async def settle(s=1.0):
        await asyncio.sleep(s)

    # 1. a typed turn streams, speaks sentence by sentence, never speaks the screen block
    await h.his_turn("hello", "typed"); await settle()
    assert fakes[0].sent == ["(typed) hello"], fakes[0].sent
    assert h.page.chunks() == ["First sentence here.", "Second sentence here.", "Third one."], h.page.chunks()
    assert h.pending == 0 and not h.reply_open
    ok += 1
    # 2. a cut-in mid-reply: interrupt sent, rest dropped, heard text reaches the next message
    h.page.msgs.clear()
    await h.his_turn("tell me more", "typed")
    for _ in range(50):  # until the first sentence has gone out: a cut-in, not him going on
        if h.turn_spoke:
            break
        await asyncio.sleep(0.01)
    h.playing = True
    asyncio.get_running_loop().call_later(0.05, lambda: asyncio.ensure_future(h.on_page({"type": "heard", "text": "First sentence"})))
    await h.on_turn("Update", "wait")  # Flux's real order: the first words arrive as an Update, then StartOfTurn
    assert fakes[0].interrupts == 1 and h.cutting
    await h.on_page({"type": "playing", "on": False})  # the page stops the audio and says so
    await h.on_turn("StartOfTurn", "wait no")
    await h.on_turn("EndOfTurn", "wait no, the other one")
    await settle()
    assert fakes[0].sent[-1] == '(voice, cut in after: "First sentence") wait no, the other one', fakes[0].sent[-1]
    assert any(m["type"] == "stop" for m in h.page.msgs)
    assert not h.cutting and h.pending == 0
    ok += 1
    # 3. a backchannel while it talks is ignored; a backchannel when idle is a turn
    h.playing = True; n = len(fakes[0].sent)
    await h.on_turn("StartOfTurn", ""); await h.on_turn("Update", "yeah"); await h.on_turn("EndOfTurn", "yeah")
    assert len(fakes[0].sent) == n and fakes[0].interrupts == 1
    h.playing = False
    await h.on_turn("StartOfTurn", ""); await h.on_turn("EndOfTurn", "yeah"); await settle()
    assert fakes[0].sent[-1] == "(voice) yeah"
    ok += 1
    # 4. an unasked reply (a job landed) is spoken when he is quiet, screen-only while he is mid-sentence
    h.page.msgs.clear()
    fakes[0].unasked("The sweep finished. Want the gist?"); await settle()
    assert h.page.chunks() == ["The sweep finished.", "Want the gist?"], h.page.chunks()
    h.page.msgs.clear(); h.in_turn = True
    fakes[0].unasked("Another job landed."); await settle()
    assert h.page.chunks() == [] and any(m["type"] == "delta" for m in h.page.msgs)
    h.in_turn = False
    ok += 1
    # 5. spoken mute (no wake engine: it mutes)
    await h.on_turn("StartOfTurn", ""); await h.on_turn("EndOfTurn", "stop listening")
    assert h.muted and fakes[0].sent[-1] == "(voice) yeah"
    ok += 1
    h.muted = False
    # 6. Flux ends his turn on "um, and" (what it does after a 1.5 s pause): nothing goes out until he goes on, then one message
    n = len(fakes[0].sent)
    await h.on_turn("StartOfTurn", ""); await h.on_turn("EndOfTurn", "So I was thinking about the rollback experiment, um, and")
    await asyncio.sleep(ns.hold_s / 2)
    assert len(fakes[0].sent) == n and h.held
    await h.on_turn("StartOfTurn", "Whether"); await asyncio.sleep(ns.hold_s)
    await h.on_turn("EndOfTurn", "Whether steering against the probe changes what it does."); await settle()
    assert fakes[0].sent[n:] == ["(voice) So I was thinking about the rollback experiment, um, and whether steering against the probe changes what it does."], fakes[0].sent[n:]
    # ... and if he doesn't go on, what he said goes out after the hold
    await h.on_turn("StartOfTurn", ""); await h.on_turn("EndOfTurn", "Okay. So")
    await asyncio.sleep(ns.hold_s + 0.1)
    assert fakes[0].sent[-1] == "(voice) Okay. So" and not h.held
    await settle()
    ok += 1
    # 7. the turn ends on a full sentence and goes out; he goes on before hearing anything: interrupt, and the rest is "continued"
    fakes[0].reply = "The rollback idea works best when you go back far enough that the plan has not formed yet and then steer."
    n, ints = len(fakes[0].sent), fakes[0].interrupts
    h.page.msgs.clear()
    await h.on_turn("StartOfTurn", ""); await h.on_turn("EndOfTurn", "So I was thinking about the rollback experiment.")
    await asyncio.sleep(0.05)
    await h.on_turn("Update", "um"); await h.on_turn("StartOfTurn", "um, and")
    assert fakes[0].interrupts == ints  # a filler alone doesn't stop it
    await h.on_turn("Update", "um, and whether")
    assert fakes[0].interrupts == ints + 1 and h.continuing
    await h.on_turn("EndOfTurn", "Um, and whether steering changes what it does."); await settle()
    assert fakes[0].sent[n:] == ["(voice) So I was thinking about the rollback experiment.",
                                 "(voice, continued) Um, and whether steering changes what it does."], fakes[0].sent[n:]
    assert h.page.chunks() == [fakes[0].reply], h.page.chunks()  # the dropped first answer was never spoken
    ok += 1
    # 8. the echo is "let me think": spoken while the router is slow to start, dropped when the answer is already
    #    coming, not once he is talking again, never on "um, and"
    class FakeEcho:
        busy = False

        def __init__(self):
            self.asked = []

        def ask(self, text, timeout=3.0):
            self.asked.append(text); time.sleep(0.2); return "Mm, the sweep."

    def echoes():
        return [m["text"] for m in h.page.msgs if m["type"] == "chunk" and m["reply"] == "echo"]

    h.echo = FakeEcho(); h.page.msgs.clear(); fakes[0].delay, fakes[0].think, ns.echo_gate_s = 1.0, True, 5.0
    await h.on_turn("StartOfTurn", ""); await h.on_turn("EagerEndOfTurn", "How's the sweep going?")
    await h.on_turn("EndOfTurn", "How's the sweep going?"); await asyncio.sleep(0.5)
    assert echoes() == ["Mm, the sweep."]  # it thinks first: the echo goes out as soon as it's ready, not at the gate
    await settle(1.6)
    assert h.pending == 0
    fakes[0].delay, fakes[0].think, ns.echo_gate_s = 0.6, False, 0.3
    h.page.msgs.clear()
    await h.on_turn("StartOfTurn", ""); await h.on_turn("EagerEndOfTurn", "And the other sweep?")
    await h.on_turn("EndOfTurn", "And the other sweep?")
    await h.on_turn("StartOfTurn", "")  # he goes on before the echo is ready
    await asyncio.sleep(0.4)
    assert echoes() == [] and ("echo_skipped", {"why": "he is talking"}) in h.log.rows
    await h.on_turn("EndOfTurn", "Also, um, and"); await h.on_turn("StartOfTurn", "")
    await h.on_turn("EagerEndOfTurn", "Also, um, and the pain axis one, and")
    assert h.echo.asked[-1] == "And the other sweep?"  # no echo asked for words that stop on "and"
    await h.on_turn("EndOfTurn", "the pain axis one."); await settle(1.6)
    fakes[0].delay = 0.0; h.page.msgs.clear()  # a quick answer: the echo would only make it wait
    await h.on_turn("StartOfTurn", ""); await h.on_turn("EndOfTurn", "What's seven times eight?"); await settle()
    assert echoes() == [] and ("echo_skipped", {"why": "answer already coming"}) in h.log.rows
    h.echo = None
    ok += 1
    loop_task.cancel()

    # 6-9. wake word: asleep sends nothing out, the word opens with pre-roll, a lull closes, SILENT is never spoken
    class FakeWake:
        def feed(self, pcm):
            return b"W" in pcm

        def reset(self):
            pass

    fakes.clear()
    ns.lull_s = 0.3
    h = Harness(ns, make, None, key="k", log=FakeLog(), wake=FakeWake())
    h.page = FakePage()
    sent_stt = []

    async def fake_connect():
        sent_stt.extend(h.stt_backlog); h.stt_backlog = []; h.stt_connecting = False

    async def no_tts(cid, text):
        pass

    h.stt_connect, h.tts_send = fake_connect, no_tts
    h.start_talker()
    loop_task = asyncio.create_task(h.talker_loop())
    for i in range(20):
        await h.mic(bytes([i]) * 4)
    assert not h.awake and sent_stt == [] and h.stt_backlog == []
    ok += 1
    await h.mic(b"W" * 4)  # the wake word
    assert h.awake
    await h.mic(b"after")
    await asyncio.sleep(0.05)
    assert sent_stt[-2:] == [b"W" * 4, b"after"] and len(sent_stt) == PREROLL_FRAMES + 1, len(sent_stt)
    await h.on_turn("StartOfTurn", ""); await h.on_turn("EndOfTurn", "Hey Jarvis, what's up?"); await settle()
    assert fakes[0].sent[-1] == "(voice) what's up?", fakes[0].sent
    ok += 1
    h.playing = False
    await asyncio.sleep(0.4); await h.check_lull()
    assert not h.awake and any(m.get("type") == "wake" and m["state"] == "asleep" for m in h.page.msgs)
    ok += 1
    h.page.msgs.clear()
    fakes[0].reply = "SILENT"
    await h.mic(b"W" * 4); await h.on_turn("StartOfTurn", ""); await h.on_turn("EndOfTurn", "no I told her tuesday")
    await settle()
    assert h.page.chunks() == [] and any(r[0] == "chose_silence" for r in h.log.rows)
    fakes[0].reply = "Done."
    await h.sleep("test")
    fakes[0].unasked("The sweep finished.")
    await settle()
    assert h.awake and h.page.chunks() == ["The sweep finished."]  # a landed job opens the conversation
    assert any(m.get("type") == "chime" for m in h.page.msgs)  # and chimes, to catch him on something else
    ok += 1
    # 9b. the router's own "stop listening" (2026-12-17): a reply ending in [[sleep]] is spoken without it, then once
    #     it has played and the mic is quiet the harness waits for the wake word again; if he starts talking in that
    #     moment it stays open; auto_sleep false ignores the marker; SILENT with it is silent and still sleeps
    ns.sleep_grace_s, ns.vad_hangover_s = 0.2, 0.2
    await settle(0.3)

    async def closing(reply, then=None):
        fakes[0].reply = reply
        h.page.msgs.clear()
        if not h.awake:
            await h.mic(b"W" * 4)
        assert h.awake
        await h.on_turn("StartOfTurn", ""); await h.on_turn("EndOfTurn", "okay, thanks, that's all")
        for _ in range(100):
            if not h.generating:
                break
            await asyncio.sleep(0.05)
        if then:
            await then()
        await settle(0.8)
    await closing("Anytime. [[sleep]]")
    assert not h.awake and h.page.chunks() == ["Anytime."], (h.awake, h.page.chunks())
    assert any(m.get("type") == "wake" and m["state"] == "asleep" and m["source"] == "router" for m in h.page.msgs)

    async def he_goes_on():
        await h.on_turn("StartOfTurn", "oh and")
    await closing("Anytime. [[sleep]]", he_goes_on)
    assert h.awake and ("sleep_cancelled", {"reply": h.reply_id, "why": "he went on"}) in h.log.rows, h.log.rows[-4:]
    h.in_turn = False
    ns.auto_sleep = False
    await closing("Anytime. [[sleep]]")
    assert h.awake and ("sleep_asked", {"reply": h.reply_id, "ignored": "auto_sleep is off"}) in h.log.rows
    del ns.auto_sleep
    await closing("SILENT [[sleep]]")
    assert not h.awake and h.page.chunks() == [] and any(r[0] == "chose_silence" for r in h.log.rows)
    ns.vad_hangover_s = 1.5
    fakes[0].reply = "Done."
    ok += 1
    loop_task.cancel()

    # 10-12. what reaches Deepgram: the voice detector gates the open mic; push-to-talk streams only while held
    class FakeVAD:
        def prob(self, pcm):
            return 0.9 if pcm.startswith(b"S") else 0.02

    fakes.clear()
    ns.vad_hangover_s = 0.25
    h = Harness(ns, make, None, key="k", log=FakeLog(), wake=None)  # no wake engine: open, gated by the detector
    h.page, h.vad = FakePage(), FakeVAD()
    sent_stt.clear()

    async def fake_connect2():
        sent_stt.extend(h.stt_backlog); h.stt_backlog = []; h.stt_connecting = False

    h.stt_connect, h.tts_send = fake_connect2, no_tts
    h.start_talker()
    loop_task = asyncio.create_task(h.talker_loop())
    for i in range(10):
        await h.mic(b"q" + bytes([i]))  # room tone: nothing leaves the PC
    assert sent_stt == [], sent_stt
    await h.mic(b"S1")                  # speech: the half second before it goes first, then the speech
    await asyncio.sleep(0.05)
    assert sent_stt == [b"q" + bytes([i]) for i in range(4, 10)] + [b"S1"], sent_stt
    await asyncio.sleep(0.3)            # past the hangover, and Deepgram isn't mid-turn
    n = len(sent_stt)
    await h.mic(b"q-after")
    assert len(sent_stt) == n and h.stream_s > 0
    ok += 1
    ns.listen = "push-to-talk"
    await h.mic(b"S-not-held")          # push-to-talk: speech without the key goes nowhere
    assert len(sent_stt) == n
    h.playing = True
    await h.ptt(True)                   # the key takes the floor
    assert any(m.get("type") == "stop" for m in h.page.msgs)
    h.playing = False
    await h.mic(b"held-1")
    await asyncio.sleep(0.05)
    assert sent_stt[-1] == b"held-1"
    await h.on_turn("Update", "first part"); await h.on_turn("EndOfTurn", "first part")  # a pause while held: kept
    await h.on_turn("Update", "and the rest")
    await h.ptt(False)                  # release: Deepgram never ends the turn here, so its last words are the turn
    await asyncio.sleep(2.8)
    assert fakes[0].sent[-1] == "(voice, cut in before you said anything) first part and the rest", fakes[0].sent
    ok += 1
    await h.mic(b"S-after-release")     # after the tail, nothing streams
    await asyncio.sleep(0.4)
    await h.mic(b"S-after-release-2")
    assert sent_stt[-1] != b"S-after-release-2"
    ns.listen = "hands-free"
    ok += 1
    loop_task.cancel()

    # 13-15. talking while it works: no interrupt, his words reach it at the next tool boundary; "stop" still stops
    class WorkTalker:
        """Calls a tool, works 0.6 s, then a new assistant message; messages sent mid-work are absorbed (as measured)."""

        def __init__(self, on):
            self.on, self.sent, self.interrupts, self.task, self.absorbed = on, [], 0, None, []

        def user(self, text):
            self.sent.append(text)
            if self.task and not self.task.done():
                self.absorbed.append(text)
                return
            self.task = asyncio.get_running_loop().create_task(self._work())

        async def _work(self):
            try:
                self.on({"type": "system", "subtype": "init"})
                self.on({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": "work"}}]}})
                await asyncio.sleep(0.6)
                self.on({"type": "stream_event", "event": {"type": "message_start"}})
                for piece in ("Done", ". It ", "worked."):
                    await asyncio.sleep(0.02)
                    self.on({"type": "stream_event", "event": {"delta": {"type": "text_delta", "text": piece}}})
                self.on({"type": "result", "subtype": "success"})
            except asyncio.CancelledError:
                self.on({"type": "result", "subtype": "error_during_execution"})

        def interrupt(self):
            self.interrupts += 1
            if self.task and not self.task.done():
                self.task.cancel()

        def close(self):
            pass

    works = []

    def make_work(sid, resume, on):
        works.append(WorkTalker(on)); return works[-1]

    h = Harness(ns, make_work, None, key=None, log=FakeLog(), wake=None)
    h.page = FakePage()
    h.start_talker()
    loop_task = asyncio.create_task(h.talker_loop())
    await h.his_turn("yes, go ahead", "voice")
    assert any(m.get("type") == "ack" for m in h.page.msgs)  # the tick, before anything else happens
    await asyncio.sleep(0.2)
    assert h.working
    h.playing = True
    await h.on_turn("Update", "also check the log"); await h.on_turn("EndOfTurn", "also check the log")
    h.playing = False
    assert works[0].interrupts == 0 and works[0].absorbed == ["(voice, while you were working) also check the log"], works[0].sent
    await asyncio.sleep(1.0)
    assert "Done." in h.page.chunks() and "It worked." in h.page.chunks(), h.page.chunks()  # the next message is spoken
    ok += 1
    await asyncio.sleep(2.8)  # no turn of its own followed: the mid-work message counts as absorbed
    assert h.queued_mid == 0 and not h.generating and h.idle()
    ok += 1
    await h.his_turn("run it again", "voice")
    await asyncio.sleep(0.2)
    h.playing = True
    await h.on_turn("Update", "stop"); await asyncio.sleep(0.1)
    assert works[0].interrupts == 1, works[0].interrupts  # an explicit stop still stops the work
    await h.on_turn("EndOfTurn", "stop, wrong file")
    h.playing = False
    await asyncio.sleep(0.3)
    # interrupted, and his words go in as a normal turn ("continued": nothing of the answer had been spoken yet)
    assert works[0].sent[-1].startswith(("(voice, cut in", "(voice, continued)")) and works[0].sent[-1].endswith("stop, wrong file"), works[0].sent
    assert "while you were working" not in works[0].sent[-1]
    ok += 1
    loop_task.cancel()

    # 16-17. on the Discord call the spoken "heard you" line is the receipt (no tick; the tick only when there's no
    #        line); a landed job from a previous router process is announced like any landed job
    fakes.clear()
    h = Harness(ns, make, None, key=None, log=FakeLog(), wake=None)
    call = FakePage()
    h.pages, h.page = [call], call
    h.page_kinds[id(call)] = "discord"
    h.start_talker()
    loop_task = asyncio.create_task(h.talker_loop())

    class LineEcho(FakeEcho):
        def __init__(self, phrase):
            super().__init__()
            self.phrase = phrase

        def ask(self, text, timeout=3.0):
            time.sleep(0.1); return self.phrase

    said_echo = lambda: [m["text"] for m in call.msgs if m["type"] == "chunk" and m["reply"] == "echo"]
    h.echo, fakes[0].delay = LineEcho("Oh, the sweep."), 1.0
    await h.his_turn("how's the sweep going", "voice"); await asyncio.sleep(0.6)
    assert said_echo() == ["Oh, the sweep."] and not any(m["type"] == "ack" for m in call.msgs), call.msgs
    assert fakes[0].sent[-1].startswith("(voice on Discord)"), fakes[0].sent
    await asyncio.sleep(1.8)
    call.msgs.clear(); h.echo = LineEcho("SILENT")
    await h.his_turn("okay cool", "voice"); await asyncio.sleep(0.6)
    assert said_echo() == [] and any(m["type"] == "ack" for m in call.msgs), call.msgs
    await asyncio.sleep(1.8)
    ok += 1
    call.msgs.clear()
    await h.announce_job({"domain": "coding", "thread": "voice-router", "path": "x.md"}); await asyncio.sleep(1.5)
    assert fakes[0].sent[-1].startswith("(harness) A job you dispatched") and any(m["type"] == "chime" for m in call.msgs)
    assert call.chunks()[:1] == ["First sentence here."]  # spoken, like any landed job
    ok += 1
    loop_task.cancel()

    # 18-19. push-to-talk while other apps play sound: shown on the page, never said; never mid-sentence; back to
    #        hands-free opens the conversation (no wake word); a manual switch wins until the sound stops; nothing
    #        changes when he already chose push-to-talk; off when auto_ptt is false
    fakes.clear()
    ns.listen = "hands-free"
    h = Harness(ns, make, None, key=None, log=FakeLog(), wake=FakeWake())
    h.page = FakePage()
    h.start_talker()
    loop_task = asyncio.create_task(h.talker_loop())
    notices = lambda: [m["text"] for m in h.page.msgs if m["type"] == "chunk" and m["reply"] == "notice"]
    h.in_turn = True
    h.set_auto_want(True, ["Spotify.exe"]); await h.auto_tick()
    assert not h.ptt_mode  # he's mid-sentence: wait
    h.in_turn = False
    await h.auto_tick()
    assert h.ptt_mode and h.auto_ptt_on and not notices(), h.page.msgs
    assert any(m["type"] == "mode" and m["listen"] == "push-to-talk" and m["auto"] for m in h.page.msgs)  # shown
    await h.request_listen("hands-free")  # Shift+Pause while the music plays: hands-free anyway
    await h.auto_tick()
    assert not h.ptt_mode and h.auto_hold
    h.set_auto_want(False, []); await h.auto_tick()
    assert not h.auto_hold and not h.ptt_mode
    h.set_auto_want(True, ["Spotify.exe"]); await h.auto_tick()
    assert h.ptt_mode  # new sound, new automatic switch
    h.awake = False
    h.set_auto_want(False, []); await h.auto_tick()
    assert not h.ptt_mode and not notices() and h.awake  # open: he can talk without the wake word
    ok += 1
    h.page.msgs.clear()
    ns.listen = "push-to-talk"  # he chose push-to-talk himself: music changes nothing he hears
    h.set_auto_want(True, ["chrome.exe"]); await h.auto_tick()
    assert h.ptt_mode and not notices()
    h.set_auto_want(False, []); await h.auto_tick()
    assert h.ptt_mode and not notices()
    ns.listen, ns.auto_ptt = "hands-free", False
    h.set_auto_want(True, ["chrome.exe"]); await h.auto_tick()
    assert not h.ptt_mode  # switched off in settings.json
    del ns.auto_ptt
    ok += 1
    loop_task.cancel()

    # 20. the toggle key (Copilot): tap starts (rising cue), tap ends the turn at once, even in hands-free; a forgotten
    #     second tap times out; muted, a tap only says so
    fakes.clear()
    h = Harness(ns, make, None, key="k", log=FakeLog(), wake=None)
    h.page = FakePage()

    async def no_stt():
        h.stt_backlog = []; h.stt_connecting = False

    h.stt_connect, h.tts_send = no_stt, no_tts
    h.start_talker()
    loop_task = asyncio.create_task(h.talker_loop())
    cues = lambda: [m["on"] for m in h.page.msgs if m["type"] == "cue"]
    await h.talk_tap()
    assert h.ptt_held and h.ptt_toggled and cues() == [True]
    await h.on_turn("Update", "what's the weather")
    await h.talk_tap()
    assert not h.ptt_held and cues() == [True, False]
    await asyncio.sleep(2.8)  # the finish: silence pushed, then Deepgram's last words if it never ended the turn
    assert fakes[0].sent[-1] == "(voice) what's the weather", fakes[0].sent
    await asyncio.sleep(1.2)
    await h.talk_tap()
    h.toggle_timer.cancel()
    await h.toggle_timeout(0.05)  # he never tapped again
    assert not h.ptt_held and cues()[-1] is False
    h.muted, n = True, len(h.page.msgs)
    await h.talk_tap()
    assert not h.ptt_held and h.page.msgs[-1]["type"] == "note"
    h.muted = False
    # a tapped turn ends itself at Deepgram's end of turn; after "um, and" it waits for the rest, still listening
    await asyncio.sleep(2.5)
    await h.talk_tap()
    await h.on_turn("Update", "so the plan is"); await h.on_turn("EndOfTurn", "so the plan is, um, and")
    assert h.ptt_held and h.held  # trailed off: still on
    await h.on_turn("Update", "and then ship it"); await h.on_turn("EndOfTurn", "so the plan is, um, and then ship it")
    assert not h.ptt_held and not h.ptt_toggled and cues()[-1] is False  # ended by itself, no second tap
    await asyncio.sleep(0.3)
    assert fakes[0].sent[-1].endswith("so the plan is, um, and then ship it"), fakes[0].sent[-1]
    ok += 1

    # 21. permission questions: on the page and asked out loud; "yeah, do it" allows; anything else denies with his
    #     words; two at once are asked one after the other; a click works; the other apps duck while he talks
    fakes[0].controls = []
    ask = lambda rid, cmd: {"type": "control_request", "request_id": rid, "request": {
        "subtype": "can_use_tool", "tool_name": "PowerShell", "input": {"command": cmd}, "description": "Delete the Razer leftovers"}}
    h.page.msgs.clear()
    await h.on_talker(ask("r1", "Remove-Item -Recurse C:\\Razer"))
    await h.on_talker(ask("r2", "Remove-Item -Recurse C:\\Windows\\Installer\\Razer"))
    assert [m["id"] for m in h.page.msgs if m["type"] == "permission"] == ["r1"]  # one at a time
    assert any(m["type"] == "chunk" and m["reply"] == "notice" and "Yes or no" in m["text"] for m in h.page.msgs)
    n_sent = len(fakes[0].sent)
    await h.his_turn("yeah, do it", "voice")
    c = fakes[0].controls[-1]["response"]
    assert c["request_id"] == "r1" and c["response"]["behavior"] == "allow" and len(fakes[0].sent) == n_sent  # not a message
    assert [m["id"] for m in h.page.msgs if m["type"] == "permission"] == ["r1", "r2"]  # the next one is asked
    await h.his_turn("wait, what's in that folder?", "voice")
    c = fakes[0].controls[-1]["response"]
    assert c["request_id"] == "r2" and c["response"]["behavior"] == "deny" and "what's in that folder" in c["response"]["message"]
    await h.on_talker(ask("r3", "git push"))
    await h.on_page({"type": "permission", "id": "r3", "allow": True})
    assert fakes[0].controls[-1]["response"]["response"]["behavior"] == "allow" and h.perm is None
    assert all(is_yes(t) for t in ("yes", "Yeah.", "sure, go ahead", "okay do it")) and \
        not any(is_yes(t) for t in ("no", "yes but not that one", "wait", "what is it deleting"))

    class FakeDucker:
        def __init__(self):
            self.calls = []

        def duck(self):
            self.calls.append("duck")

        def restore(self):
            self.calls.append("restore")
    h.ducker = FakeDucker()
    await h.talk_tap(); await h.talk_tap()
    assert h.ducker.calls == ["duck", "restore"], h.ducker.calls
    ok += 1
    # 25. out of usage (2026-09-30: every turn came back empty, nothing said): one spoken line, the page banner and the
    #     tray alert; more refused turns add nothing; a working turn clears it. Usage percentages reach the tray.
    class FakeTray:
        def __init__(self):
            self.alerts, self.usage = [], ""

        def set_alert(self, level=None, text=""):
            self.alerts.append((level, text))

        def set_usage(self, u):
            self.usage = u
    h = Harness(ns, make, None, key=None, log=FakeLog(), wake=None)
    h.page, h.tray = FakePage(), FakeTray()
    rl = lambda status, used: {"type": "rate_limit_event", "rate_limit_info": {
        "status": status, "resetsAt": int(time.time()) + 3600, "rateLimitType": "five_hour",
        "unifiedWindows": {"five_hour": {"utilization": used, "resetsAt": int(time.time()) + 3600}}}}
    refused = {"type": "result", "subtype": "success", "is_error": True, "result": "You've hit your session limit · resets 5:50am"}
    await h.on_talker(rl("allowed", 0.5)); await h.on_talker({"type": "result", "subtype": "success", "is_error": False})
    assert not [m for m in h.page.msgs if m["type"] == "limit"] and h.tray.usage == "session 50%", (h.page.msgs, h.tray.usage)
    for _ in range(3):
        await h.on_talker(rl("rejected", 1.0)); await h.on_talker(refused)
    lim = [m for m in h.page.msgs if m["type"] == "limit"]
    said = [m["text"] for m in h.page.msgs if m["type"] == "chunk" and m["reply"] == "notice"]
    assert len(lim) == 1 and lim[0]["state"] == "hit" and lim[0]["kind"] == "session" and lim[0]["resets"], lim
    assert len(said) == 1 and said[0].startswith("We're out of session usage until"), said
    assert h.tray.alerts[-1][0] == "hit" and h.limit_msg is lim[0]
    await h.on_talker(rl("allowed", 0.0)); await h.on_talker({"type": "result", "subtype": "success", "is_error": False})
    assert [m for m in h.page.msgs if m["type"] == "limit"][-1] == {"type": "limit", "state": "clear"}
    assert h.tray.alerts[-1] == (None, "") and h.limit_msg is None
    ok += 1
    # 26. text in Discord (2026-10-10): a message from #general is a turn labelled (text on Discord); its answer is
    #     posted back there, screen block as a code block; it isn't spoken on the desktop when he isn't in the call and
    #     is spoken when he is; a voice turn's answer is not posted; a question that needs his OK is asked there too
    #     and a typed yes answers it; out of usage is said there; with the link down nothing breaks
    class FakeLink:
        closed = False

        def __init__(self):
            self.posts = []

        async def send_json(self, o):
            self.posts.append(o["text"])
    loop_task.cancel()
    fakes.clear()
    h = Harness(ns, make, None, key=None, log=FakeLog(), wake=None)
    h.page, h.dtext = FakePage(), FakeLink()
    h.start_talker()
    loop_task = asyncio.create_task(h.talker_loop())
    await h.discord_text("what's the status"); await settle(1.5)
    assert fakes[0].sent == ["(text on Discord) what's the status"], fakes[0].sent
    assert h.dtext.posts == ["First sentence here. Second sentence here. Third one.\n-# on screen\n```\npath/x.md\n```"], h.dtext.posts
    assert h.page.chunks() == [] and not h.origins and h.pending == 0  # shown on the page, not said into an empty room
    await h.his_turn("and by voice", "voice"); await settle(1.5)
    assert len(h.dtext.posts) == 1 and h.page.chunks()[:1] == ["First sentence here."]  # a spoken turn stays spoken
    call = FakePage()
    h.pages, h.page = [call], call
    h.page_kinds[id(call)] = "discord"
    await h.discord_text("again, I'm in the call now"); await settle(1.5)
    assert len(h.dtext.posts) == 2 and call.chunks()[:1] == ["First sentence here."]  # in the call: said as well
    h.pending += 1; h.origins.append(TEXT_HOW)  # a typed turn in flight wants to run something that needs his OK
    await h.on_talker({"type": "control_request", "request_id": "p1", "request": {
        "subtype": "can_use_tool", "tool_name": "Bash", "input": {"command": "git push"}, "description": "Push to origin"}})
    assert "Yes or no?" in h.dtext.posts[-1] and "git push" in h.dtext.posts[-1], h.dtext.posts[-1]
    await h.discord_text("yes")
    assert fakes[0].controls[-1]["response"]["response"]["behavior"] == "allow" and h.perm is None
    n = len(h.dtext.posts)
    await h.on_talker(rl("rejected", 1.0)); await h.on_talker(refused)  # that typed turn comes back refused: out of usage
    assert len(h.dtext.posts) == n + 1 and h.dtext.posts[-1].startswith("⛔ We're out of session usage"), h.dtext.posts[n:]
    assert not h.origins and h.pending == 0
    h.dtext = None
    assert await h.to_dtext("nobody there") is False
    await h.discord_text("link is down"); await settle(1.5)  # still answered (on the page); nothing raised
    assert fakes[0].sent[-1] == "(text on Discord) link is down"
    ok += 1
    # 27. the /dtext endpoint over a real local websocket, as the bridge uses it: a text message becomes a turn and its
    #     answer comes back as a post; junk is ignored; it is never counted as a page; a second link replaces the first
    from aiohttp.test_utils import TestClient, TestServer
    app = web.Application()
    app.router.add_get("/dtext", dtext_route(h))
    h.pages, h.page = [], FakePage()
    async with TestClient(TestServer(app)) as tc:
        link = await tc.ws_connect("/dtext")
        assert await asyncio.wait_for(link.receive_json(), 5) == {"type": "hello", "channels": ["general", "todo"]}
        await asyncio.sleep(0.1)
        assert h.dtext is not None and h.pages == []  # a text link is not a page: the mic and the voice stay put
        await link.send_str("not json"); await link.send_json(["a list"]); await link.send_json({"type": "text", "text": "  "})
        await link.send_json({"type": "text", "text": "over the wire"})
        got = await asyncio.wait_for(link.receive_json(), 5)
        assert got == {"type": "post", "text": "First sentence here. Second sentence here. Third one.\n-# on screen\n```\npath/x.md\n```"}, got
        assert fakes[0].sent[-1] == "(text on Discord) over the wire"
        link2 = await tc.ws_connect("/dtext")
        await asyncio.sleep(0.2)
        assert link.closed or (await link.receive()).type in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED)
        await link2.close(); await asyncio.sleep(0.2)
        assert h.dtext is None
    ok += 1
    # 28. POST /discord (2026-10-11): the router posts into #general by itself, with no turn from him. It says "posted"
    #     only when the bridge confirms Discord took it; link down, a refusal, no confirmation and an empty body each
    #     come back as a line that says it did not go; no router turn is started by it
    app = web.Application()
    app.router.add_get("/dtext", dtext_route(h))
    app.router.add_post("/discord", discord_post_route(h))
    h.dpost_wait_s = 0.4
    n_sent = len(fakes[0].sent)
    async with TestClient(TestServer(app)) as tc:
        r = await tc.post("/discord", data="nobody is listening")
        assert r.status == 503 and (await r.text()).startswith("NOT SENT: the Discord text link is down"), await r.text()
        bridge = await tc.ws_connect("/dtext")
        await asyncio.sleep(0.1)
        mode, seen = ["ok"], []

        async def fake_bridge():
            async for m in bridge:
                j = json.loads(m.data)
                if j["type"] == "hello":
                    continue
                seen.append(j)
                if mode[0] == "ok":
                    await bridge.send_json({"type": "posted", "id": j["id"], "ok": True, "parts": 2})
                elif mode[0] == "refuse":
                    await bridge.send_json({"type": "posted", "id": j["id"], "ok": False, "error": "Forbidden 50013"})
        bt = asyncio.create_task(fake_bridge())
        r = await tc.post("/discord", data="The sweep landed.\nSteering wins on 7 of 9 seeds.".encode())
        assert r.status == 200 and (await r.text()).startswith("posted to #general (48 characters, 2 message(s))"), await r.text()
        assert seen[-1]["type"] == "post" and seen[-1]["text"] == "The sweep landed.\nSteering wins on 7 of 9 seeds."
        r = await tc.post("/discord", json={"text": "as json"})
        assert r.status == 200 and seen[-1]["text"] == "as json"
        mode[0] = "refuse"
        r = await tc.post("/discord", data="x")
        assert r.status == 502 and (await r.text()).startswith("NOT SENT: Discord refused it (Forbidden 50013)"), await r.text()
        mode[0] = "silent"  # an old bridge that doesn't confirm
        r = await tc.post("/discord", data="x")
        assert r.status == 502 and (await r.text()).startswith("UNCONFIRMED"), await r.text()
        r = await tc.post("/discord", data="   ")
        assert r.status == 400 and (await r.text()).startswith("NOT SENT: no message")
        r = await tc.post("/discord", data="y" * 20001)
        assert r.status == 413 and "Nothing was posted" in await r.text()
        assert not h.dposts and len(fakes[0].sent) == n_sent  # nothing left waiting; posting is not a turn
        bt.cancel()
    ok += 1
    # 29. replies stream into #general (2026-10-13: "messages here on discord stream ... the same things as what you
    #     would otherwise speak"): a bridge that says it can edit gets the message so far at each finished sentence and
    #     closed screen block, under one key, then the whole of it marked done; words after a tool call are a new
    #     message; a reply he cuts off ends where he last read; unasked replies (a job landed) and replies on the call
    #     go there too, a desktop voice reply and SILENT do not; discord_mirror widens or narrows that
    class StreamLink(FakeLink):
        async def send_json(self, o):
            self.posts.append(o)

    def texts(key=None):
        out = []
        for m in h.dtext.posts:
            if m["type"] == "stream" and key in (None, m["key"]) and m["text"] not in out[-1:]:
                out.append(m["text"])
        return out
    whole = "First sentence here. Second sentence here. Third one.\n-# on screen\n```\npath/x.md\n```"
    app = web.Application()
    app.router.add_get("/dtext", dtext_route(h))
    async with TestClient(TestServer(app)) as tc:
        bridge = await tc.ws_connect("/dtext")
        await asyncio.sleep(0.1)
        assert not h.dstreams  # a bridge that hasn't said so gets whole messages, as in 26 and 27
        await bridge.send_json({"type": "hello", "stream": True}); await asyncio.sleep(0.1)
        assert h.dstreams and len(fakes[0].sent) == n_sent
        await bridge.close(); await asyncio.sleep(0.2)
        assert h.dtext is None and not h.dstreams
    h.pages, h.page, h.dtext, h.dstreams = [], FakePage(), StreamLink(), True
    await h.discord_text("stream it"); await settle(1.5)
    assert texts() == ["First sentence here.", "First sentence here. Second sentence here.", whole[:whole.index("\n")], whole], texts()
    assert len({m["key"] for m in h.dtext.posts}) == 1 and [m["done"] for m in h.dtext.posts].count(True) == 1 \
        and h.dtext.posts[-1] == {"type": "stream", "key": h.dtext.posts[0]["key"], "text": whole, "done": True}, h.dtext.posts
    assert h.page.chunks() == [] and not h.dlive
    h.dtext.posts.clear()  # a tool call between two things it says: two messages
    delta = lambda t: {"type": "stream_event", "event": {"delta": {"type": "text_delta", "text": t}}}
    h.pending += 1; h.origins.append(TEXT_HOW)
    await h.on_talker(delta("On it. ")); await h.on_talker(delta("Checking the lo"))
    await h.on_talker({"type": "stream_event", "event": {"type": "message_start"}})
    await h.on_talker(delta("Seven of nine seeds. Want the tab")); await h.on_talker({"type": "result", "subtype": "success"})
    keys = list(dict.fromkeys(m["key"] for m in h.dtext.posts))
    assert len(keys) == 2 and texts(keys[0]) == ["On it.", "On it. Checking the lo"] \
        and texts(keys[1]) == ["Seven of nine seeds.", "Seven of nine seeds. Want the tab"], h.dtext.posts
    assert [m["done"] for m in h.dtext.posts if m["key"] == keys[0]][-1] and h.dtext.posts[-1]["done"]
    h.dtext.posts.clear()  # he types again while it answers: the first message stops where he read it, the next streams
    await h.discord_text("go on")
    for _ in range(100):
        if h.dtext.posts:
            break
        await asyncio.sleep(0.01)
    await h.discord_text("no, the other one"); await settle(1.5)
    keys = list(dict.fromkeys(m["key"] for m in h.dtext.posts))
    assert len(keys) == 2 and texts(keys[0]) == ["First sentence here."] and texts(keys[1])[-1] == whole, h.dtext.posts
    assert [m for m in h.dtext.posts if m["key"] == keys[0]][-1]["done"] and h.pending == 0 and not h.origins
    h.dtext.posts.clear()  # a job lands with him away: its spoken reply is there too; SILENT is nothing
    fakes[0].unasked("The sweep finished. Want the gist?"); await settle(0.6)
    assert texts() == ["The sweep finished.", "The sweep finished. Want the gist?"] and h.dtext.posts[-1]["done"], h.dtext.posts
    assert h.page.chunks()[-2:] == ["The sweep finished.", "Want the gist?"]  # and said, as before
    h.dtext.posts.clear()
    fakes[0].unasked("SILENT"); await settle(0.4)
    await h.his_turn("and at the desk", "voice"); await settle(1.5)
    assert h.dtext.posts == [], h.dtext.posts  # a reply to the desktop mic stays on the desktop
    call = FakePage()
    h.pages, h.page = [call], call
    h.page_kinds[id(call)] = "discord"
    await h.his_turn("and from the call", "voice"); await settle(1.5)
    assert texts()[-1] == whole and call.chunks()[:1] == ["First sentence here."]  # on the call: heard, and the screen block reaches him
    h.pages, h.page = [], FakePage()
    h.dtext.posts.clear(); ns.discord_mirror = "typed"
    fakes[0].unasked("Another job landed."); await settle(0.4)
    assert h.dtext.posts == []
    ns.discord_mirror = "all"
    await h.his_turn("everything", "typed"); await settle(1.5)
    assert texts()[-1] == whole
    del ns.discord_mirror
    h.dtext.posts.clear()  # a question that needs his OK, on an unasked turn he is reading there: asked there too
    await h.on_talker(delta("Pushing it now. "))
    await h.on_talker({"type": "control_request", "request_id": "p9", "request": {
        "subtype": "can_use_tool", "tool_name": "Bash", "input": {"command": "git push"}, "description": "Push to origin"}})
    assert h.dtext.posts[-1]["type"] == "post" and "Yes or no?" in h.dtext.posts[-1]["text"], h.dtext.posts
    await h.discord_text("yes"); await h.on_talker({"type": "result", "subtype": "success"})
    assert h.perm is None and not h.dlive
    ok += 1
    # 30. #todo (2026-10-26: "Why cant todo claudius be the same as u?"): his text there is a turn labelled
    #     (text on Discord, #todo) and its answer streams back into #todo; a question that needs his OK is asked there
    #     and a yes typed there answers it; a job landing afterwards still goes to #general; #general text answers there
    h.dtext.posts.clear()
    await h.discord_text("add: call the dentist", "todo"); await settle(1.5)
    assert fakes[0].sent[-1] == "(text on Discord, #todo) add: call the dentist", fakes[0].sent[-1]
    assert texts()[-1] == whole and all(m.get("channel") == "todo" for m in h.dtext.posts), h.dtext.posts
    h.dtext.posts.clear()
    h.pending += 1; h.origins.append(TEXT_HOW)
    await h.on_talker(delta("Adding it. "))
    await h.on_talker({"type": "control_request", "request_id": "p10", "request": {
        "subtype": "can_use_tool", "tool_name": "Bash", "input": {"command": "git push"}, "description": "Push"}})
    assert h.dtext.posts[-1]["type"] == "post" and h.dtext.posts[-1].get("channel") == "todo", h.dtext.posts[-1]
    await h.discord_text("yes", "todo"); await h.on_talker({"type": "result", "subtype": "success"})
    assert h.perm is None and fakes[0].controls[-1]["response"]["response"]["behavior"] == "allow"
    h.dtext.posts.clear()
    fakes[0].unasked("A job landed."); await settle(0.4)
    assert h.dtext.posts and all("channel" not in m for m in h.dtext.posts), h.dtext.posts
    h.dtext.posts.clear()
    await h.discord_text("and in general", "general"); await settle(1.5)
    assert fakes[0].sent[-1] == "(text on Discord) and in general" and all("channel" not in m for m in h.dtext.posts)
    await h.discord_text("junk channel", "nope"); await settle(1.5)
    assert h.dchan == "general" and fakes[0].sent[-1] == "(text on Discord) junk channel"
    ok += 1
    # 31. a cut-in while a background Agent runs (2026-12-02: one driving a rented GPU died with the cut-in's
    #     interrupt): the voice stops, no interrupt goes out, "wait wait" included, and his words reach the router as
    #     (voice, while you were working); a background Bash alone doesn't hold it back (an interrupt spares it), and
    #     with the Agent gone a cut-in interrupts as before
    bgev = lambda *kinds: {"type": "system", "subtype": "background_tasks_changed",
                           "tasks": [{"task_id": f"t{i}", "task_type": k} for i, k in enumerate(kinds)]}
    h.pages, h.page, h.dtext = [], FakePage(), None
    fakes[0].reply = "One more sentence here. " * 15

    async def cut_in(first, rest):
        await h.his_turn("tell me a long thing", "typed")
        for _ in range(200):
            if h.turn_spoke:
                break
            await asyncio.sleep(0.01)
        h.playing = True
        await h.on_turn("Update", first)
        await h.on_page({"type": "playing", "on": False})
        await h.on_turn("EndOfTurn", rest)
        await settle(2.5)
    await h.on_talker(bgev("local_agent", "local_bash"))
    assert h.bg_tasks == 2 and h.bg_fragile == 1
    n_int = fakes[0].interrupts
    await cut_in("wait wait", "wait wait, quick question")
    assert fakes[0].interrupts == n_int, "an interrupt went out with a background Agent running"
    assert fakes[0].sent[-1] == "(voice, while you were working) wait wait, quick question", fakes[0].sent[-1]
    assert ("cut", {"why": "update", "soft": True, "playing": True, "spared": 1}) in h.log.rows, h.log.rows[-8:]
    await settle(1.5)
    assert h.pending == 0 and h.queued_mid == 0 and not h.cutting, (h.pending, h.queued_mid)
    await h.on_talker(bgev("local_bash"))  # the Agent finished; a dispatch still runs
    assert h.bg_tasks == 1 and h.bg_fragile == 0
    await cut_in("hang on", "hang on, the other one")
    assert fakes[0].interrupts == n_int + 1 and fakes[0].sent[-1].startswith("(voice, cut in"), fakes[0].sent[-1]
    await h.on_talker(bgev())
    await settle(1.5)
    ok += 1
    # 32. other web pages are refused (2026-12-24, own_pages_only): a page of another site, a sandboxed frame, a frame or
    #     picture sent without an Origin, another local port and a name pointed at 127.0.0.1 get 403 on the socket and on
    #     the routes, and no turn starts; the window's own page, curl and the Discord bridge get through
    from aiohttp import WSServerHandshakeError
    acts = []

    async def fake_act(request):
        acts.append(await request.text())
        return web.Response(text="ok")
    app = web.Application(middlewares=[own_pages_only(8790)])
    app.router.add_get("/dtext", dtext_route(h))
    app.router.add_get("/screen", fake_act)
    app.router.add_post("/act", fake_act)
    here = {"Host": "127.0.0.1:8790"}
    n_sent = len(fakes[0].sent)
    async with TestClient(TestServer(app)) as tc:
        for bad in ({"Origin": "https://evil.example"}, {"Origin": "null"}, {"Origin": "http://127.0.0.1:8809"},
                    {"Origin": "https://evil.example", "Sec-Fetch-Site": "same-origin"},
                    {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"},
                    {"Host": "evil.example:8790"}, {"Host": "evil.example:8790", "Origin": "http://evil.example:8790"}):
            assert (await tc.post("/act", data="{}", headers={**here, **bad})).status == 403, bad
            assert (await tc.get("/screen", headers={**here, **bad})).status == 403, bad
            try:
                await tc.ws_connect("/dtext", headers={**here, **bad})
            except WSServerHandshakeError as e:
                assert e.status == 403, (bad, e.status)
            else:
                raise AssertionError(f"the socket opened for {bad}")
        assert not acts and h.dtext is None and len(fakes[0].sent) == n_sent
        for good in ({}, {"Origin": "http://127.0.0.1:8790"}, {"Origin": "http://127.0.0.1:8790", "Sec-Fetch-Site": "cross-site"},
                     {"Sec-Fetch-Site": "none"}, {"Host": "localhost:8790", "Origin": "http://localhost:8790"}):
            assert (await tc.post("/act", data="{}", headers={**here, **good})).status == 200, good
            assert (await tc.get("/screen", headers={**here, **good})).status == 200, good
            link = await tc.ws_connect("/dtext", headers={**here, **good})
            assert (await asyncio.wait_for(link.receive_json(), 5))["type"] == "hello", good
            await link.close(); await asyncio.sleep(0.1)
    ok += 1
    loop_task.cancel()
    print(f"turn selftest: {ok} of {ok} passed")
    return 0


def supervise(argv: list[str]) -> int:
    """Keep the server running across live reloads (exit RESTART) and crashes, on the same router session.

    The server runs as a child (VR_CHILD=1). Exit 0 is a real quit (tray Quit, Ctrl-C). RESTART means new code passed
    its selftest: start again at once with --resume-last --restarted. Anything else is a crash: start again after
    2 s; after 3 crashes within a minute of starting, wait until a code file changes (the fix), then try again."""
    import subprocess
    from reload import CODE, mtimes
    base = [sys.executable, str(HERE / "voice_router.py")] + argv
    extra: list[str] = []
    quick = 0
    while True:
        t0 = time.time()
        p = subprocess.Popen(base + extra, cwd=str(HERE), env={**os.environ, "VR_CHILD": "1"})
        try:
            rc = p.wait()
        except KeyboardInterrupt:
            try:
                p.wait(15)
            except Exception:
                p.kill()
            return 0
        if rc == 0:
            return 0
        extra = ["--resume-last", "--restarted"]
        if rc == RESTART:
            print(f"{datetime.datetime.now():%H:%M:%S} reloading with the new code", flush=True)
            quick = 0
            continue
        quick = quick + 1 if time.time() - t0 < 60 else 1
        print(f"{datetime.datetime.now():%H:%M:%S} server exited {rc}; restarting", flush=True)
        if quick >= 3:
            print("  3 quick crashes: waiting for a code change before trying again", flush=True)
            seen = mtimes([HERE / f for f in CODE])
            while mtimes([HERE / f for f in CODE]) == seen:
                time.sleep(2)
            quick = 0
        time.sleep(2)


def running(port) -> bool:
    """Another voice-router already answers on this port."""
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/ping", timeout=0.6) as r:
            return json.loads(r.read()).get("app") == "voice-router"
    except Exception:
        return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", nargs="?", default="serve", choices=["serve", "bench", "report", "startup"])
    ap.add_argument("state", nargs="?", choices=["on", "off"], help="for startup: on or off")
    ap.add_argument("--tray", action="store_true", help="the login start: window minimized (see startup)")
    ap.add_argument("--model", default="opus")
    ap.add_argument("--effort", default="low", help="router effort; low keeps back-and-forth fast (it still thinks when a question needs it)")
    ap.add_argument("--voice", default="aura-2-thalia-en", help="Aura-2 voice model")
    ap.add_argument("--speed", type=float, default=1.35)
    ap.add_argument("--eot", default=0.7, type=float, help="Flux end-of-turn confidence")
    ap.add_argument("--eager-eot", default=0.5, type=float, help="Flux eager end-of-turn (starts the echo early)")
    ap.add_argument("--eot-timeout-ms", default=5000, type=int)
    ap.add_argument("--echo-late-s", default=1.2, type=float, help="an echo phrase later than this after your turn is dropped")
    ap.add_argument("--echo-gate-s", default=1.5, type=float,
                    help="the echo plays when the router starts thinking or calling a tool, or has said nothing by then")
    ap.add_argument("--hold-s", default=2.0, type=float, help="after a turn that ends on 'um, and', wait this long for the rest")
    ap.add_argument("--wake-model", default=None,
                    help="openWakeWord model name or .onnx path; default models/hey_claude.onnx when the overnight "
                         "training has installed it, else the stock hey_jarvis")
    ap.add_argument("--wake-threshold", type=float, default=0.5)
    ap.add_argument("--listen", default="hands-free", choices=["hands-free", "push-to-talk"],
                    help="hands-free: wake word, then open until a lull; push-to-talk: only while the key is held (Shift+Pause switches)")
    ap.add_argument("--ptt-key", default="rctrl", help="push-to-talk key: rctrl, ralt, capslock, mouse4, f13, ... or a virtual-key code")
    ap.add_argument("--talk-key", default="copilot", help="tap to start talking, tap again to end the turn (copilot = the Copilot key; off)")
    ap.add_argument("--vad-threshold", type=float, default=0.5, help="speech probability that opens the stream to Deepgram")
    ap.add_argument("--no-ack", dest="ack", action="store_false", help="no tick when his turn is received (settings.json: ack)")
    ap.add_argument("--vad-hangover-s", type=float, default=1.5, help="keep streaming this long after the last speech")
    ap.add_argument("--lull-s", type=float, default=240, help="quiet seconds before it goes back to waiting for the wake word")
    ap.add_argument("--no-wake", action="store_true", help="mic always open, no wake word")
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--resume-last", action="store_true")
    ap.add_argument("--restarted", action="store_true", help="(set by the supervisor) a live reload: keep the window, log and state")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--no-discord", action="store_true", help="don't run the Discord voice bridge (test instances)")
    ap.add_argument("--no-pointer", action="store_true", help="no pointer row in the router's memory (harness tests)")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()
    args.sid = None
    if args.wake_model is None:
        trained = HERE / "models" / "hey_claude.onnx"
        args.wake_model = str(trained) if trained.exists() else "hey_jarvis"
    if sys.stdout is None:  # pythonw (the login start): no console, so print and tracebacks go to a file
        LOGDIR.mkdir(parents=True, exist_ok=True)
        sys.stdout = sys.stderr = open(LOGDIR / "server.log", "a", encoding="utf-8", buffering=1)
        print(f"\n--- {datetime.datetime.now():%Y-%m-%d %H:%M:%S} {' '.join(sys.argv)}")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if args.cmd == "startup":
        import shell
        print(shell.startup(args.state != "off"))
        return
    if args.cmd == "serve" and not args.selftest and running(args.port):  # one instance: bring its window forward instead
        if not args.tray and not args.no_browser:
            import shell
            shell.open_window(f"http://127.0.0.1:{args.port}/")
        print(f"voice-router is already running on port {args.port}; window brought forward")
        return
    if args.selftest:
        import reload
        import speech
        import jobs
        import desktop_test
        import fastlane_test
        import audiowatch
        import tapkey_test
        import limits
        import screen
        import presence
        sys.exit(speech.selftest() or asyncio.run(_selftest_turns()) or reload.selftest() or jobs.selftest()
                 or desktop_test.selftest() or fastlane_test.selftest() or audiowatch.selftest() or tapkey_test.offline()
                 or limits.selftest() or screen.selftest() or presence.selftest())
    if args.cmd == "bench":
        return bench(args)
    if args.cmd == "report":
        return report()
    if args.cmd == "serve" and not os.environ.get("VR_CHILD"):
        sys.exit(supervise(sys.argv[1:]))
    if args.resume_last:
        last = json.loads((LOGDIR / "last.json").read_text(encoding="utf-8"))
        args.sid = last["sid"]
    code = 0
    try:
        code = asyncio.run(serve(args))
    except KeyboardInterrupt:
        pass
    sys.exit(code)


if __name__ == "__main__":
    main()
