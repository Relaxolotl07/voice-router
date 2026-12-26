"""Presence: when to speak up unasked (Hunter, 2026-09-29: "if I'm just, like, playing games when I should be, like,
doing things, then maybe you can, like, send me a nudge ... only certain times. Like, not always because, like, some
breaks are good").

Every 30 s it reads the foreground window's title and process (desktop.py's user32 handles; uia.py's page title for a
browser whose window title never names the page, like Arc), sorts it into work, games, media or other with the
patterns in presence.json, and decides whether a nudge is worth it. No screenshots, nothing installed, nothing
recorded but one line per sample in log/voice/presence.jsonl, which says why it did or did not speak.

A nudge (all of these, checked in this order; the first that fails is the row's "why"):
    the kill file log/voice/no-nudge does not exist
    inside "hours" (default 10:00 to 22:00)
    the foreground is games or media now, and has been for "streak_min" (45) minutes with no work window in between
        (an "other" stretch of "other_break_min" or more, or a gap in sampling, also starts the count over)
    not within "quiet_after_contact_min" (20) of him waking the router, starting it, or saying or typing anything to it
    no call: no app in "call_apps" holds the microphone (Discord in a voice channel, Zoom, Teams), no window titled
        like "call_titles" is in front, and the Discord bridge isn't the router's page
    fewer than "max_per_day" (2) today, and "gap_min" (90) since the last one
    the router is idle and has a page to speak through
Then the soft chime and one short line through the router's speak path, naming one concrete next thing: his own
"next" list in presence.json first, then LEDGER.md's open rows that wait on him, then the backlog's next ready item.

    python presence.py now                      one sample: what is in front and how it is classed
    python presence.py watch --minutes 2        the real watcher, log-only (never speaks); rows marked src "cli"
    python presence.py test                     the offline test (a fake window feed)
"""
from __future__ import annotations

import argparse, asyncio, ctypes, datetime, fnmatch, json, re, sys, tempfile, time
from pathlib import Path

HERE = Path(__file__).parent.resolve()
ROUTER = Path(r"C:\Users\Its4a\Downloads\hunter-agents\router")
LOGDIR = ROUTER / "log" / "voice"
CONFIG = HERE / "presence.json"
LOG = LOGDIR / "presence.jsonl"
STATE = LOGDIR / "presence-state.json"
KILL = LOGDIR / "no-nudge"
LEDGER = Path(r"C:\Users\Its4a\Downloads\hunter-global\LEDGER.md")
BACKLOG = ROUTER / "backlog.md"
TODO = Path(r"C:\Users\Its4a\Downloads\hunter-global\thinking\todo.md")  # his own list; #todo in Discord mirrors it
PLAY = ("games", "media")
CLASSES = ("work", "games", "media")

DEFAULTS = {
    "hours": ["10:00", "22:00"],
    "sample_s": 30,
    "streak_min": 45,
    "quiet_after_contact_min": 20,
    "max_per_day": 2,
    "gap_min": 90,
    "other_break_min": 15,
    "away_idle_min": 10,
    "speak": True,
    "browsers": [],
    "read_page_title": [],
    "classes": {c: {"process": [], "title": []} for c in CLASSES},
    "call_apps": [],
    "call_titles": [],
    "next": [],
}


# ---------- config and classing ----------
def load_config(path: Path = CONFIG) -> dict:
    """presence.json over the defaults; read each tick, so an edit applies at the next sample. A broken file keeps
    the defaults (which class nothing, so nothing is said) and says so in the row."""
    cfg = json.loads(json.dumps(DEFAULTS))
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return cfg
    except (OSError, ValueError) as e:
        cfg["error"] = f"presence.json unreadable: {e}"
        return cfg
    for k, v in raw.items():
        if k.startswith("_"):
            continue
        if k == "classes" and isinstance(v, dict):
            for c, pats in v.items():
                cfg["classes"][c] = {"process": list(pats.get("process", [])), "title": list(pats.get("title", []))}
        else:
            cfg[k] = v
    return cfg


def _proc_match(name: str, pats) -> bool:
    n = (name or "").lower()
    return any(fnmatch.fnmatchcase(n, p.lower()) for p in pats)


def _title_match(title: str, pats) -> bool:
    t = (title or "").lower()
    return any(p.lower() in t for p in pats)


def classify(cfg: dict, proc: str, title: str) -> str:
    """work, games, media or other. A known app decides by its process ("youtube_dl.py - Visual Studio Code" is
    work); a browser decides by its page title; anything else by title if a title pattern fits."""
    cl = cfg["classes"]
    if not _proc_match(proc, cfg.get("browsers", [])):
        for c in CLASSES:
            if _proc_match(proc, cl.get(c, {}).get("process", [])):
                return c
    for c in CLASSES:
        if _title_match(title, cl.get(c, {}).get("title", [])):
            return c
    return "other"


def _minutes(hhmm: str) -> int:
    h, m = str(hhmm).split(":")
    return int(h) * 60 + int(m)


def in_hours(cfg: dict, now: float) -> bool:
    d = datetime.datetime.fromtimestamp(now)
    m = d.hour * 60 + d.minute
    a, b = (_minutes(x) for x in cfg["hours"])
    if a == b:
        return True  # the same start and end: all day
    return a <= m < b if a < b else (m >= a or m < b)  # 22:00-02:00 wraps past midnight


# ---------- the rules ----------
class Rules:
    """The decision, as plain state in and a row out; time is passed in (the test feeds a fake clock)."""

    def __init__(self, state: dict | None = None):
        self.state = {"streak_start": None, "other_since": None, "last_t": None, "nudges": [], "contact_t": None,
                      "contact_kind": None, "named": {}, **(state or {})}

    def contact(self, now: float, kind: str):
        self.state["contact_t"], self.state["contact_kind"] = now, kind

    def track(self, cfg: dict, now: float, cls: str):
        """The games-or-media run: work ends it; so does a long "other" stretch (he left, or moved on) or a hole in the
        samples (the watcher was off, the machine slept)."""
        s = self.state
        hole = max(3 * float(cfg["sample_s"]), 180.0)
        if s["last_t"] is not None and now - s["last_t"] > hole:
            s["streak_start"] = s["other_since"] = None
        s["last_t"] = now
        if cls in PLAY:
            s["other_since"] = None
            if s["streak_start"] is None:
                s["streak_start"] = now
        elif cls == "work":
            s["streak_start"] = s["other_since"] = None
        else:
            if s["other_since"] is None:
                s["other_since"] = now
            if now - s["other_since"] >= float(cfg["other_break_min"]) * 60:
                s["streak_start"] = None

    def step(self, cfg: dict, now: float, sample: dict, ctx: dict) -> dict:
        """sample: proc, title, idle_s, locked. ctx: kill (bool), call (str, empty for none), busy (bool), can_speak
        (bool). Returns the row to log; row["nudge"] is True when it should speak (and that is recorded as sent)."""
        s = self.state
        if sample.get("locked"):
            cls = "away"
        elif float(sample.get("idle_s") or 0) >= float(cfg["away_idle_min"]) * 60:
            cls = "away"
        else:
            cls = classify(cfg, sample.get("proc", ""), sample.get("title", ""))
        self.track(cfg, now, cls)
        streak = (now - s["streak_start"]) / 60 if s["streak_start"] is not None else 0.0
        day = datetime.datetime.fromtimestamp(now).date()
        s["nudges"] = [t for t in s["nudges"] if now - t < 2 * 86400]
        today = [t for t in s["nudges"] if datetime.datetime.fromtimestamp(t).date() == day]
        row = {"ts": datetime.datetime.fromtimestamp(now).isoformat(timespec="seconds"), "cls": cls,
               "proc": sample.get("proc", ""), "title": (sample.get("title") or "")[:80],
               "streak_min": round(streak, 1), "nudge": False}
        why = ""
        if cfg.get("error"):
            why = cfg["error"]
        elif ctx.get("kill"):
            why = "off: the no-nudge file exists"
        elif not in_hours(cfg, now):
            why = f"outside hours {cfg['hours'][0]}-{cfg['hours'][1]}"
        elif cls not in PLAY:
            why = f"not games or media ({cls})"
        elif streak < float(cfg["streak_min"]):
            why = f"streak {streak:.0f} of {cfg['streak_min']} min"
        elif s["contact_t"] is not None and now - s["contact_t"] < float(cfg["quiet_after_contact_min"]) * 60:
            why = f"quiet: {s['contact_kind'] or 'contact'} {(now - s['contact_t']) / 60:.0f} min ago"
        elif ctx.get("call"):
            why = f"in a call ({ctx['call']})"
        elif len(today) >= int(cfg["max_per_day"]):
            why = f"daily cap {cfg['max_per_day']} reached"
        elif s["nudges"] and now - max(s["nudges"]) < float(cfg["gap_min"]) * 60:
            why = f"last nudge {(now - max(s['nudges'])) / 60:.0f} min ago (gap {cfg['gap_min']})"
        elif ctx.get("busy"):
            why = "router busy (talking or working)"
        elif not ctx.get("can_speak", True):
            why = "no page to speak through"
        else:
            why = f"{streak:.0f} min of {cls} in a row"
            row["nudge"] = True
            s["nudges"].append(now)
        row["why"] = why
        return row


# ---------- what to name ----------
WAITS_ON_HIM = re.compile(r"(?i)\b(awaiting hunter|hunter (decides|picks|to )|waiting for (a |his )|his (phone )?check|"
                          r"send-or-drop|hunter's (pick|call|yes))")
NOT_THESE = re.compile(r"(?i)health|therap|scalp|hair|dentist|doctor|medic|prescription|appointment")  # personal care
#                                                                                       isn't a nudge's business


def _short(text: str, n: int = 70) -> str:
    text = re.sub(r"\s*\([^)]*\)", "", text).replace("**", "").replace("`", "").strip(" .·—-")
    text = re.sub(r"^(OPEN|NEXT|BUILT|WAITING):\s*", "", text)
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0]


def todo_items(path: Path = TODO) -> list[str]:
    """The open items of his own todo list (thinking/todo.md, the file #todo mirrors): top-level list lines under a
    heading that starts with "open" (every top-level item if there is no such heading), minus checked, struck-through
    and personal-care ones. Sub-bullets are details, not items."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    out, on = [], not re.search(r"(?im)^#+\s*open", text)
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("#"):
            on = bool(re.match(r"#+\s*open", s, re.I))
            continue
        if not on or line[:1] in (" ", "\t") or "~~" in s:
            continue
        m = re.match(r"^(?:[-*+]|\d+[.)])\s+(?:\[([ xX])\]\s+)?(.+)$", s)
        if m and (m.group(1) or " ") == " " and not NOT_THESE.search(s):
            out.append(m.group(2))
    return out


def candidates(cfg: dict, ledger: Path = LEDGER, backlog: Path = BACKLOG, todo: Path = TODO) -> list[tuple[str, str]]:
    """(key, words to say), best first: his "next" list, his todo list, LEDGER.md open rows that wait on him, the next
    ready backlog item. Keys start with the source ("next:", "todo:", "ledger:", "backlog:")."""
    out = [(f"next:{t}", _short(str(t), 90)) for t in cfg.get("next", []) if str(t).strip()]
    out += [(f"todo:{_short(t, 50)}", _short(t, 90)) for t in todo_items(todo)]
    try:
        for line in Path(ledger).read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.startswith("- [ ]") or not WAITS_ON_HIM.search(line) or NOT_THESE.search(line):
                continue
            body = line[5:].split("→")[0]
            hook = re.search(r"\*\*(.+?)\*\*", body)
            if hook:
                what = hook.group(1)
            else:
                parts = [p.strip() for p in body.split("·")]
                what = parts[-1].split("—")[0] if parts else body
            out.append((f"ledger:{_short(what, 50)}", _short(what)))
    except OSError:
        pass
    try:
        ready = False
        for line in Path(backlog).read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("## "):
                ready = line.strip() == "## ready"
                continue
            if ready and line.startswith("- ") and "|" in line:
                item = line[2:].split("|")[0].strip()
                out.append((f"backlog:{item}", f"the queued {item.replace('-', ' ')} job"))
                break
    except OSError:
        pass
    return out


LINES = ("When you're up for it, {thing} is waiting on you.",       # a thing (a ledger row, a queued job)
         "No rush. One thing that's ready for you: {thing}.",
         "Whenever this one wraps up, {thing} is there to pick up.")
LIST_LINES = ("When you're up for it, one from your list: {thing}.",  # his own words, often "call ..." / "finish ..."
              "No rush. Next on your list: {thing}.",
              "Whenever this one wraps up, your list has: {thing}.")


def nudge_line(cfg: dict, state: dict, now: float, **paths) -> str:
    """One short, friendly line. It names from the best source that has anything (his "next" list, then his todo
    list, then LEDGER.md, then the backlog), and within it the least recently named item, so it rotates through his
    own list and only falls back when that list is empty."""
    named = state.setdefault("named", {})
    cands = candidates(cfg, **paths)
    if not cands:
        return "Good stopping point coming up? Pick one small thing to start."
    src = cands[0][0].split(":", 1)[0]
    pool = [kv for kv in cands if kv[0].split(":", 1)[0] == src]
    key, thing = min(pool, key=lambda kv: named.get(kv[0], 0.0))  # min is stable: ties go to the earlier item
    named[key] = now
    if len(named) > 50:
        for k in sorted(named, key=named.get)[:-50]:
            named.pop(k)
    lines = LIST_LINES if src in ("next", "todo") else LINES
    return lines[len(state.get("nudges", [])) % len(lines)].format(thing=thing)


# ---------- reading the machine ----------
class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]


def idle_seconds() -> float:
    li = _LASTINPUTINFO(ctypes.sizeof(_LASTINPUTINFO), 0)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(li)):
        return 0.0
    return ((ctypes.windll.kernel32.GetTickCount() - li.dwTime) & 0xFFFFFFFF) / 1000.0


def page_title(hwnd) -> str:
    """The first document's name in the window (a browser's page title) by one UI Automation query; '' if none. For
    browsers whose window title never changes (Arc's is always "Arc"). Call on the UI Automation thread."""
    import uiautomation as auto
    import uia
    from uiautomation.uiautomation import _AutomationClient
    a = _AutomationClient.instance().IUIAutomation
    win = auto.ControlFromHandle(hwnd)
    if win is None:
        return ""
    cond = a.CreatePropertyCondition(uia.P_TYPE, uia.TYPE_ID["DocumentControl"])
    el = win.Element.FindFirst(4, cond)  # TreeScope_Descendants
    return uia.clean(el.CurrentName or "") if el else ""


def sample(cfg: dict | None = None) -> dict:
    """The foreground window now: process, title, seconds since the last keyboard or mouse input, locked or not."""
    import desktop
    import psutil
    cfg = cfg or load_config()
    out = {"proc": "", "title": "", "idle_s": round(idle_seconds()), "locked": bool(desktop.session_locked())}
    hwnd = desktop.user32.GetForegroundWindow()
    if not hwnd:
        return out
    n = desktop.user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    desktop.user32.GetWindowTextW(hwnd, buf, n + 1)
    out["title"] = buf.value
    try:
        out["proc"] = psutil.Process(desktop._pid(hwnd)).name()
    except Exception:
        pass
    if _proc_match(out["proc"], cfg.get("read_page_title", [])):
        try:
            t = page_title(hwnd)
            if t:
                out["title"] = f"{t} - {out['title']}"
        except Exception:
            pass
    return out


MIC = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"


def mic_users() -> list[str]:
    """Apps holding the microphone right now (Windows' own record: LastUsedTimeStop is 0 while in use). Desktop apps
    by exe name, Store apps by package name."""
    import winreg
    out = []

    def scan(path, name_of):
        try:
            k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, path)
        except OSError:
            return
        with k:
            i = 0
            while True:
                try:
                    sub = winreg.EnumKey(k, i)
                except OSError:
                    break
                i += 1
                if sub == "NonPackaged":
                    continue
                try:
                    with winreg.OpenKey(k, sub) as s:
                        start = winreg.QueryValueEx(s, "LastUsedTimeStart")[0]
                        stop = winreg.QueryValueEx(s, "LastUsedTimeStop")[0]
                except OSError:
                    continue
                if start and not stop:
                    out.append(name_of(sub))

    scan(MIC, lambda s: s)
    scan(MIC + r"\NonPackaged", lambda s: s.split("#")[-1])
    return out


def call_now(cfg: dict, sample_: dict, remote: bool = False) -> str:
    """Why this counts as a call, or '' for none."""
    if remote:
        return "the Discord bridge is the router's page"
    if _title_match(sample_.get("title", ""), cfg.get("call_titles", [])):
        return f"call window: {sample_['title'][:40]}"
    try:
        for app in mic_users():
            if _proc_match(app, cfg.get("call_apps", [])):
                return f"{app} has the mic"
    except Exception:
        pass
    return ""


# ---------- the watcher ----------
def _load_state(path: Path) -> dict:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


class Watcher:
    """The live loop. h is the voice router's Harness (None for the log-only command line run); read() returns an
    awaitable sample (the router runs it on its UI Automation thread)."""

    def __init__(self, h=None, read=None, cfg_path=CONFIG, log_path=LOG, state_path=STATE, kill_path=KILL,
                 src="router", log_only=False, save_state=True):
        self.h, self.read = h, read
        self.cfg_path, self.log_path, self.state_path, self.kill_path = Path(cfg_path), Path(log_path), Path(state_path), Path(kill_path)
        self.src, self.log_only, self.save_state = src, log_only, save_state
        self.rules = Rules(_load_state(self.state_path))  # nudge counts and his last contact survive a reload

    def _save(self):
        if self.save_state:
            try:
                self.state_path.write_text(json.dumps(self.rules.state), encoding="utf-8")
            except OSError:
                pass

    def contact(self, kind: str):
        """He woke the router, started it, or said or typed something to it: the quiet window starts now."""
        self.rules.contact(time.time(), kind)
        self._save()

    def ctx(self, cfg, smp) -> dict:
        h = self.h
        busy = bool(h is not None and not h.idle(ignore_jobs=True))
        can_speak = h is None or (h.page is not None and not h.page.closed)
        return {"kill": self.kill_path.exists(), "call": call_now(cfg, smp, remote=bool(h is not None and h.remote)),
                "busy": busy, "can_speak": can_speak}

    async def tick(self) -> dict:
        cfg = load_config(self.cfg_path)
        smp = await self.read(cfg)
        now = time.time()
        row = self.rules.step(cfg, now, smp, self.ctx(cfg, smp))
        row["src"] = self.src
        if row["nudge"]:
            text = nudge_line(cfg, self.rules.state, now)
            row["say"] = text
            spoken = not self.log_only and bool(cfg.get("speak", True)) and self.h is not None
            row["spoken"] = spoken
            if spoken:
                self.h.log.ev("nudge", text=text, why=row["why"])
                await self.h.chime()
                await self.h.speak(text, reply="notice")
        self._save()
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.log_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        return row

    async def loop(self, ticks: int | None = None):
        n = 0
        while ticks is None or n < ticks:
            n += 1
            try:
                await self.tick()
            except Exception as e:  # one bad sample never stops the loop
                if self.h is not None:
                    self.h.log.ev("harness_error", where="presence", error=repr(e))
            if ticks is None or n < ticks:
                await asyncio.sleep(float(load_config(self.cfg_path).get("sample_s", 30)))


# ---------- the offline test: a fake window feed ----------
def selftest() -> int:
    cfg = load_config(CONFIG)
    assert not cfg.get("error"), cfg.get("error")
    game = {"proc": "VALORANT-Win64-Shipping.exe", "title": "VALORANT", "idle_s": 1}
    work = {"proc": "WindowsTerminal.exe", "title": "claude", "idle_s": 1}
    quiet = {"kill": False, "call": "", "busy": False, "can_speak": True}
    t0 = datetime.datetime(2026, 12, 14, 14, 0).timestamp()  # a Monday, 14:00 local

    def run(rules, start, minutes, smp=game, ctx=quiet, every=30):
        rows = []
        for k in range(int(minutes * 60 / every) + 1):
            rows.append(rules.step(cfg, start + k * every, smp, ctx))
        return rows

    # classing from the seeded presence.json
    assert classify(cfg, "VALORANT-Win64-Shipping.exe", "VALORANT") == "games"
    assert classify(cfg, "Discovery.exe", "THE FINALS") == "games"
    assert classify(cfg, "Code.exe", "youtube_dl.py - Visual Studio Code") == "work"
    assert classify(cfg, "chrome.exe", "Lofi beats - YouTube - Google Chrome") == "media"
    assert classify(cfg, "chrome.exe", "Dashboard - Canvas - Google Chrome") == "work"
    assert classify(cfg, "Arc.exe", "Project | Overleaf - Arc") == "work"
    assert classify(cfg, "chrome.exe", "voice · claude") == "other"
    assert classify(cfg, "Discord.exe", "#general - Discord") == "other"

    # 1. thirty minutes of a game: nothing
    r = Rules()
    rows = run(r, t0, 30)
    assert not any(x["nudge"] for x in rows), "a 30-minute game stretch nudged"
    # 2. on to 45: one nudge, at 45; on to 60: still one (the 90-minute gap)
    rows += run(r, t0 + 30 * 60 + 30, 30)
    hits = [x for x in rows if x["nudge"]]
    assert len(hits) == 1 and hits[0]["ts"].endswith("14:45:00"), hits
    # 3. the same stretch outside hours: nothing
    r = Rules()
    late = datetime.datetime(2026, 12, 14, 22, 0).timestamp()
    assert not any(x["nudge"] for x in run(r, late, 60)), "nudged outside hours"
    assert run(Rules(), late, 1)[-1]["why"].startswith("outside hours")
    # 4. the daily cap: a whole day of games gives two, 90 minutes apart, then none
    r = Rules()
    day = datetime.datetime(2026, 12, 14, 10, 0).timestamp()
    rows = run(r, day, 12 * 60 - 1)
    hits = [x for x in rows if x["nudge"]]
    assert [x["ts"][-8:] for x in hits] == ["10:45:00", "12:15:00"], [x["ts"] for x in hits]
    assert any(x["why"] == "daily cap 2 reached" for x in rows)
    #    and with two already sent today, a fresh 45 minutes says nothing
    r = Rules({"nudges": [day + 60, day + 2 * 3600]})
    assert not any(x["nudge"] for x in run(r, t0 + 2 * 3600, 60))
    # 5. the kill file: nothing
    r = Rules()
    rows = run(r, t0, 60, ctx={**quiet, "kill": True})
    assert not any(x["nudge"] for x in rows) and rows[-1]["why"].startswith("off")
    # 6. a work window at 40 minutes starts the count over: nothing at 45, one at 40 + 1 + 45
    r = Rules()
    rows = run(r, t0, 40) + [r.step(cfg, t0 + 40 * 60 + 30, work, quiet)] + run(r, t0 + 41 * 60, 46)
    hits = [x for x in rows if x["nudge"]]
    assert len(hits) == 1 and hits[0]["ts"].endswith("15:26:00"), [x["ts"] for x in hits]
    # 7. he spoke to it 10 minutes before the 45 mark: quiet until 20 minutes after
    r = Rules()
    r.contact(t0 + 35 * 60, "spoke")
    hits = [x for x in run(r, t0, 60) if x["nudge"]]
    assert len(hits) == 1 and hits[0]["ts"].endswith("14:55:00"), [x["ts"] for x in hits]
    # 8. a call, or a busy router: nothing
    assert not any(x["nudge"] for x in run(Rules(), t0, 60, ctx={**quiet, "call": "Discord.exe has the mic"}))
    assert not any(x["nudge"] for x in run(Rules(), t0, 60, ctx={**quiet, "busy": True}))
    # 9. away (no input for 10 min) for 15 minutes ends the run; a short "other" (a Discord glance) doesn't
    r = Rules()
    afk = {**game, "idle_s": 900}
    rows = run(r, t0, 20) + run(r, t0 + 20 * 60 + 30, 16, smp=afk) + run(r, t0 + 37 * 60, 30)
    assert not any(x["nudge"] for x in rows), "an AFK stretch counted as play"
    r = Rules()
    rows = run(r, t0, 20) + run(r, t0 + 20 * 60 + 30, 2, smp={"proc": "Discord.exe", "title": "Discord"}) + run(r, t0 + 23 * 60, 30)
    assert sum(x["nudge"] for x in rows) == 1
    # 10. a hole in the samples (the watcher was off) starts the count over
    r = Rules()
    rows = run(r, t0, 30) + run(r, t0 + 40 * 60, 20)
    assert not any(x["nudge"] for x in rows)
    # 11. what it says: the best source that has anything (next, then his todo list, then the ledger's rows that wait
    #     on him, then the backlog), rotating inside it; personal care and done items never
    with tempfile.TemporaryDirectory() as d:
        led, back, todo = Path(d) / "LEDGER.md", Path(d) / "backlog.md", Path(d) / "todo.md"
        led.write_text("## Open\n- [ ] live · 2026-09-02 · **Frame (terminal)** — NEXT: his phone check (P50) → x.md\n"
                       "- [ ] 2026-08-01 · Scalp check: awaiting Hunter → health-and-wellness/scalp.md\n"
                       "- [ ] 2026-07-21 · Elevator niche closeout — send-or-drop the TDLR Gmail draft → e.md\n", encoding="utf-8")
        back.write_text("## ready\n- weekly-forecast-sunday | coding/x | opus | - | task\n", encoding="utf-8")
        todo.write_text("# todo\nclaudius keeps this.\n\n## open\n- [ ] finish the CS 342 problem set (due Fri)\n"
                        "  - start with question 3\n- call the dentist\n- [x] email the TA\n- ~~old thing~~\n"
                        "1. read the **attention** paper\n\n## done\n- ship the voice router\n", encoding="utf-8")
        assert todo_items(todo) == ["finish the CS 342 problem set (due Fri)", "read the **attention** paper"], todo_items(todo)
        missing = Path(d) / "none.md"
        say = lambda cfg, st, k, t=todo: nudge_line(cfg, st, t0 + k, ledger=led, backlog=back, todo=t)
        st = {"nudges": []}
        said = [say({"next": ["the essay outline"]}, st, k) for k in range(2)]
        assert all("your list" in s and "essay outline" in s for s in said), said  # "next" wins while it has anything
        st = {"nudges": []}
        said = [say({}, st, k) for k in range(3)]
        assert "CS 342 problem set" in said[0] and "due Fri" not in said[0] and "attention paper" in said[1], said
        assert "CS 342" in said[2] and not any(re.search(r"(?i)dentist|TA|ship", s) for s in said), said
        st = {"nudges": []}
        said = [say({}, st, k, missing) for k in range(3)]  # no todo file: the ledger rows, rotating
        assert "Frame" in said[0] and "Elevator" in said[1] and "Frame" in said[2], said
        assert not any("scalp" in s.lower() for s in said), said
        empty = Path(d) / "empty-ledger.md"
        empty.write_text("", encoding="utf-8")
        assert "weekly forecast sunday" in nudge_line({}, {"nudges": []}, t0, ledger=empty, backlog=back, todo=missing)
        said = [say({}, {"nudges": [0] * k}, k) for k in range(3)]
        assert all(len(s) < 140 and not re.search(r"(?i)should|stop playing|again\?|why aren't", s) for s in said), said
    # 12. the watcher end to end on a fake feed: log-only writes rows and never touches a harness
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        c = json.loads(CONFIG.read_text(encoding="utf-8"))
        c["hours"] = ["00:00", "00:00"]  # all day, so the test passes at any hour
        (d / "presence.json").write_text(json.dumps(c), encoding="utf-8")
        w = Watcher(read=lambda c: _done(game), cfg_path=d / "presence.json", log_path=d / "p.jsonl",
                    state_path=d / "s.json", kill_path=d / "no-nudge", src="test", log_only=True)
        w.rules.state.update(streak_start=time.time() - 50 * 60, last_t=time.time() - 30)
        w.ctx = lambda cfg, smp: {**quiet, "kill": w.kill_path.exists()}
        row = asyncio.run(w.tick())
        assert row["nudge"] and row["spoken"] is False and row["say"] and row["src"] == "test", row
        (d / "no-nudge").write_text("", encoding="utf-8")
        w.rules.state["nudges"] = []
        row = asyncio.run(w.tick())
        assert not row["nudge"] and row["why"].startswith("off"), row
        assert len((d / "p.jsonl").read_text(encoding="utf-8").splitlines()) == 2
        assert json.loads((d / "s.json").read_text(encoding="utf-8"))["last_t"] is not None
    print("presence selftest: ok")
    return 0


async def _done(x):
    return x


# ---------- command line ----------
def _cli_read():
    """Samples on this thread, with UI Automation set up once for it (the router uses its own UIA thread)."""
    import uiautomation as auto
    auto.InitializeUIAutomationInCurrentThread()

    async def read(cfg):
        return sample(cfg)
    return read


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="presence watcher: when to nudge (log-only from here)")
    ap.add_argument("cmd", choices=["now", "watch", "test"])
    ap.add_argument("--minutes", type=float, default=2.0)
    ap.add_argument("--sample-s", type=float, default=None, help="override sample_s for this run")
    a = ap.parse_args(argv)
    if a.cmd == "test":
        return selftest()
    if a.cmd == "now":
        cfg = load_config()
        _cli_read()
        s = sample(cfg)
        print(json.dumps({**s, "cls": classify(cfg, s["proc"], s["title"]), "call": call_now(cfg, s),
                          "mic": mic_users(), "kill": KILL.exists()}, ensure_ascii=False))
        return 0
    # watch: the real sampler and rules, log-only, on a copy of the router's state (its counts are left alone)
    w = Watcher(read=_cli_read(), src="cli", log_only=True, save_state=False)
    every = a.sample_s or float(load_config().get("sample_s", 30))
    ticks = int(a.minutes * 60 // every) + 1

    async def go():
        for k in range(ticks):
            row = await w.tick()
            print(json.dumps(row, ensure_ascii=False), flush=True)
            if k < ticks - 1:
                await asyncio.sleep(every)
    asyncio.run(go())
    return 0


if __name__ == "__main__":
    sys.exit(main())
