"""Landed jobs get announced even across a router restart (Hunter, 2026-09-29: the Discord run landed at 14:52 and
nobody pinged him).

The router hears that a route.py dispatch finished through its process's task notification; a process restarted in
between (a live reload, a crash) never gets it. So the harness keeps its own list: every route.py dispatch the router
starts goes into log/voice/jobs.json (it survives restarts), route.py's pointer row in the router's MEMORY.md marks
it landed (or paused with a question), and if no task notification reached the router process within GRACE_S of that
row, the harness tells the router itself, which then announces it like any landed job (chime, a spoken gist).
"""
from __future__ import annotations

import asyncio, json, re, time
from pathlib import Path

ROUTER = Path(r"C:\Users\Its4a\Downloads\hunter-agents\router")
MEMORY = ROUTER / ".memory" / "MEMORY.md"
STATE = ROUTER / "log" / "voice" / "jobs.json"
GRACE_S = 25.0
DISPATCH = re.compile(r"route\.py\s+(?P<domain>[a-z][\w-]*)\b[^\n;&|]*?--thread\s+(?P<thread>[\w.-]+)")
ROW = re.compile(r"^- \[(?P<domain>[\w-]+) · (?P<thread>[\w.-]+)(?: · (?P<label>[A-Z]))? · turn \d+ · [^\]]*\]\((?P<path>[^)]+)\)(?P<rest>.*)$")


def dispatches(ev) -> list[tuple[str, str]]:
    """(domain, thread) for each route.py dispatch in an assistant message's Bash/PowerShell tool calls."""
    out = []
    if ev.get("type") == "assistant":
        for b in (ev.get("message") or {}).get("content") or []:
            if b.get("type") == "tool_use" and b.get("name") in ("Bash", "PowerShell"):
                cmd = str((b.get("input") or {}).get("command") or "")
                out += [(m["domain"], m["thread"]) for m in DISPATCH.finditer(cmd) if "--status" not in cmd]
    return out


class Jobs:
    def __init__(self, announce, log=None, memory: Path = MEMORY, state: Path = STATE, grace_s: float = GRACE_S):
        self.announce, self.log = announce, log
        self.memory, self.state, self.grace_s = memory, state, grace_s
        s = {}
        try:
            s = json.loads(state.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        self.pending: list[dict] = s.get("pending", [])   # dispatched, not landed
        self.landed: list[dict] = s.get("landed", [])     # landed, not yet known to be announced
        self.offset: int = s.get("offset", memory.stat().st_size if memory.exists() else 0)
        self.last_notify = 0.0                             # wall time of the router process's last task notification
        self.slack_s = 5.0  # a notification this long before the row counts: rows are only seen every 3 s
        self.save()

    def save(self):
        self.state.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state.with_suffix(".tmp")
        tmp.write_text(json.dumps({"pending": self.pending, "landed": self.landed, "offset": self.offset}, indent=1),
                       encoding="utf-8")
        tmp.replace(self.state)

    def on_event(self, ev):
        if ev.get("type") == "system" and ev.get("subtype") == "task_notification":
            self.last_notify = time.time()
        found = dispatches(ev)
        for domain, thread in found:
            self.pending.append({"domain": domain, "thread": thread, "t": time.time()})
        if found:
            self.pending = self.pending[-30:]
            self.save()

    def scan(self):
        """New pointer rows since last time: a matching pending dispatch has landed."""
        if not self.memory.exists():
            return
        size = self.memory.stat().st_size
        if size < self.offset:  # rewritten: start over from here
            self.offset = size
        if size == self.offset:
            return
        with open(self.memory, "rb") as fh:
            fh.seek(self.offset)
            chunk = fh.read()
        text = chunk.decode("utf-8", "replace")
        if not text.endswith("\n"):  # a row still being written: take only whole lines
            text = text[:text.rfind("\n") + 1]
        self.offset += len(text.encode("utf-8"))
        for line in text.splitlines():
            m = ROW.match(line.strip())
            if not m:
                continue
            key = (m["domain"], m["thread"])
            hit = next((p for p in self.pending if (p["domain"], p["thread"]) == key), None)
            if hit is None:
                continue  # not a dispatch of this voice router (the typed router's, say)
            self.pending.remove(hit)
            self.landed.append({"domain": key[0], "thread": key[1], "path": m["path"], "paused": "PAUSED" in m["rest"],
                                "error": "ERROR" in m["rest"], "t": time.time()})
        self.save()

    async def tick(self, idle: bool):
        self.scan()
        now = time.time()
        for j in list(self.landed):
            if now - j["t"] < self.grace_s:
                continue
            if self.last_notify >= j["t"] - self.slack_s:  # the router process heard about it itself
                self.landed.remove(j)
                self.save()
                continue
            if not idle:
                continue  # tell him when there's a gap, not over him
            self.landed.remove(j)
            self.save()
            if self.log:
                self.log.ev("job_announce", **{k: j[k] for k in ("domain", "thread", "path")})
            await self.announce(j)

    async def loop(self, idle):
        while True:
            await asyncio.sleep(3)
            try:
                await self.tick(idle())
            except Exception as e:
                if self.log:
                    self.log.ev("harness_error", where="jobs", error=repr(e))


def selftest() -> int:
    import tempfile
    d = Path(tempfile.mkdtemp())
    mem, st = d / "MEMORY.md", d / "jobs.json"
    mem.write_text("- [thinking · old · turn 1 · 2026-09-29 10:00](x.md) — raw transcript y\n", encoding="utf-8")
    said = []

    async def announce(j):
        said.append(j)

    def dispatch_ev(cmd):
        return {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": cmd}}]}}

    def land(thread, rest=""):
        with open(mem, "a", encoding="utf-8") as fh:
            fh.write(f"- [coding · {thread} · turn 7 · 2026-09-29 14:52](C:\\log\\{thread}.md) — raw transcript z{rest}\n")

    async def go():
        j = Jobs(announce, memory=mem, state=st, grace_s=0.2)
        j.on_event(dispatch_ev("cd /c/Users/Its4a/Downloads/hunter-agents/router; python route.py coding --thread voice-router --packet p.md"))
        assert j.pending and j.pending[0]["thread"] == "voice-router"
        # the process restarts: a new Jobs picks the list up from disk; the job lands; no notification ever comes
        j2 = Jobs(announce, memory=mem, state=st, grace_s=0.2)
        j2.slack_s = 0.1
        land("voice-router")
        await j2.tick(True)
        assert not said and j2.landed  # inside the grace period
        await asyncio.sleep(0.25)
        await j2.tick(False)
        assert not said  # he's busy: wait for a gap
        await j2.tick(True)
        assert len(said) == 1 and said[0]["path"] == "C:\\log\\voice-router.md" and not j2.landed
        # a job whose notification did reach the router is not announced twice
        j2.on_event(dispatch_ev("python route.py thinking --thread fog-map --packet q.md"))
        land("fog-map")
        await j2.tick(True)
        j2.on_event({"type": "system", "subtype": "task_notification"})
        await asyncio.sleep(0.25)
        await j2.tick(True)
        assert len(said) == 1 and not j2.landed
        # a row for a dispatch this voice router didn't make (the typed router's) is ignored; a pause is flagged
        land("someone-else")
        j2.on_event(dispatch_ev("python route.py coding --thread q --continue"))
        land("q", " · PAUSED")
        await asyncio.sleep(0.25)
        await j2.tick(True); await asyncio.sleep(0.25); await j2.tick(True)
        assert len(said) == 2 and said[1]["paused"] and said[1]["thread"] == "q"

    asyncio.run(go())
    print("jobs selftest: 1 of 1 passed")
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(selftest())
