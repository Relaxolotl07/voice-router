"""The two claude -p processes the harness keeps warm.

Talker: the router itself (cwd hunter-agents/router, so its CLAUDE.md, settings and route.py are the typed router's),
Opus, stream-json in and out with partial messages, plus voice_prompt.md appended. One long-lived process per launch.
Echo: Haiku, no tools, no thinking, a temp cwd; turns the transcript into a short "heard you" line (a reaction plus
two or three words) that plays while the router thinks.

Both read stdout on a thread and hand parsed events to a callback; the server bridges that into asyncio.
"""
from __future__ import annotations

import json, os, queue, shutil, subprocess, sys, tempfile, threading, time, uuid
from pathlib import Path

HERE = Path(__file__).parent.resolve()
ROUTER = Path(r"C:\Users\Its4a\Downloads\hunter-agents\router")
EXE = os.environ.get("CLAUDE_EXE", r"C:\Users\Its4a\AppData\Roaming\npm\node_modules\@anthropic-ai\claude-code\bin\claude.exe")
if not Path(EXE).exists():
    EXE = shutil.which("claude") or "claude"

sys.path.insert(0, str(ROUTER))
from route import DOMAINS, PROJECTS, project_key  # noqa: E402  (the deny list the coding domain runs under)

ECHO_SYSTEM = ("You are the ears of a voice assistant. The user just finished speaking; you get the transcript. "
               "Reply with only a spoken acknowledgment that names what you heard, the way a friend reacts before "
               "answering: a reaction word (Ooh, Ah, Oh, Okay, Right, Ha, Yeah), then two or three words of the topic. "
               "\"Ooh, rollback steering.\" \"Right, the 5080.\" \"Okay, the training.\" \"Ha, gut call.\" \"Oh, "
               "local or cloud.\" It plays while the real answer is being written, so keep it that short (the answer "
               "waits for it) and skip drawn-out hums like Hmm or Mm. Vary the reaction word; no praise like \"good "
               "question\". Never answer the question. No quotes, no emoji. Almost everything is for the assistant, "
               "including questions, musings and things said to no one in particular. Reply with exactly SILENT only "
               "when it is clearly said to another person: it names or calls someone (\"babe\", \"mom\"), or it is "
               "one side of a phone call.")


def router_cmd(model="opus", effort="low", sid=None, resume=False):
    prompt = (HERE / "voice_prompt.md").read_text(encoding="utf-8")
    cmd = [EXE, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
           "--include-partial-messages", "--model", model, "--effort", effort,
           "--permission-mode", "acceptEdits", "--strict-mcp-config",
           "--allowedTools", "Bash,PowerShell,WebSearch,WebFetch,Read,Write,Edit,Glob,Grep",
           "--disallowedTools", "AskUserQuestion",
           # the risky ones (history-changing git, recursive deletes) ask him instead of failing silently: the question
           # comes to the harness (--permission-prompt-tool stdio), which puts it on his page and asks out loud
           # (Hunter, 2026-09-29: "How do I say yes?")
           "--settings", json.dumps({"permissions": {"ask": DOMAINS["coding"]["deny"]}}),
           "--permission-prompt-tool", "stdio",
           "--append-system-prompt", prompt,
           "--add-dir", str(HERE)]  # its own settings.json, prompt and code: edits there apply live (reload.py)
    if sid:
        cmd += ["--resume", sid] if resume else ["--session-id", sid]
    return cmd


def echo_cmd():
    return [EXE, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
            "--include-partial-messages", "--tools", "", "--model", "haiku", "--no-session-persistence",
            "--strict-mcp-config", "--system-prompt", ECHO_SYSTEM]


class Proc:
    """One stream-json claude process. on_event(ev) is called on the reader thread for every stdout line."""

    def __init__(self, cmd, cwd, on_event, env=None):
        self.cmd, self.cwd, self.on_event, self.env = cmd, cwd, on_event, env
        self.p = None
        self.lock = threading.Lock()

    def start(self):
        self.p = subprocess.Popen(self.cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  cwd=self.cwd, env=self.env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        p = self.p

        def read():
            for line in p.stdout:
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                self.on_event(ev)
            err = p.stderr.read().decode("utf-8", "replace")[-400:]
            self.on_event({"type": "exit", "code": p.wait(), "stderr": err})

        threading.Thread(target=read, daemon=True).start()
        return self

    @property
    def alive(self):
        return self.p is not None and self.p.poll() is None

    def send(self, obj):
        with self.lock:
            self.p.stdin.write((json.dumps(obj) + "\n").encode("utf-8"))
            self.p.stdin.flush()

    def user(self, text):
        self.send({"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": text}]}})

    def interrupt(self):
        self.send({"type": "control_request", "request_id": f"int-{uuid.uuid4().hex[:8]}", "request": {"subtype": "interrupt"}})

    def close(self):
        if self.p and self.p.poll() is None:
            try:
                self.p.stdin.close(); self.p.wait(timeout=5)
            except Exception:
                self.p.kill()


def text_delta(ev):
    """The text of a partial-message text delta, else None."""
    if ev.get("type") == "stream_event":
        d = (ev.get("event") or {}).get("delta") or {}
        if d.get("type") == "text_delta":
            return d.get("text", "")
    return None


def tool_uses(ev):
    """(name, hint) for each tool_use block in a full assistant message."""
    out = []
    if ev.get("type") == "assistant":
        for b in (ev.get("message") or {}).get("content") or []:
            if b.get("type") == "tool_use":
                inp = b.get("input") or {}
                hint = inp.get("command") or inp.get("file_path") or inp.get("pattern") or inp.get("query") or ""
                out.append((b.get("name"), str(hint)[:160]))
    return out


class Echo:
    """Warm Haiku; ask(text) returns the phrase or None if busy / too slow. One turn in flight."""

    def __init__(self):
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("CLAUDE")}
        env["MAX_THINKING_TOKENS"] = "0"
        self.q: queue.Queue = queue.Queue()
        self.busy = False
        self.proc = Proc(echo_cmd(), tempfile.mkdtemp(prefix="vr-echo-"), self.q.put, env).start()
        self.turns = 0

    def ask(self, text, timeout=3.0):
        if self.busy:
            return None
        if not self.proc.alive or self.turns >= 60:
            self.proc.close()
            self.q = queue.Queue()
            self.proc = Proc(echo_cmd(), self.proc.cwd, self.q.put, self.proc.env).start()
            self.turns = 0
        self.busy = True
        self.proc.user(text)
        out, end = "", time.perf_counter() + timeout
        while True:
            try:
                ev = self.q.get(timeout=max(0.05, end - time.perf_counter()))
            except queue.Empty:
                threading.Thread(target=self._drain, daemon=True).start()  # stays busy until the late result lands
                return None
            t = text_delta(ev)
            if t:
                out += t
            if ev.get("type") in ("result", "exit"):
                self.turns += 1
                self.busy = False
                return out.strip() or None

    def _drain(self):
        while True:
            try:
                ev = self.q.get(timeout=30)
            except queue.Empty:
                break
            if ev.get("type") in ("result", "exit"):
                break
        self.busy = False


def transcript_of(sid):
    return PROJECTS / project_key(ROUTER) / f"{sid}.jsonl"
