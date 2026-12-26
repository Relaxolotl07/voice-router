"""Probe what a long-lived `claude -p` stream-json process does on this machine (voice-router design checks).

    python probe_claude.py latency     warm Opus (router cwd) and Haiku first-token times, 3 turns each
    python probe_claude.py interrupt   control_request interrupt mid-reply: does it stop, what comes back
    python probe_claude.py background  a background Bash started in turn 1: does it survive, does a turn arrive unasked
"""
import json, os, queue, subprocess, sys, tempfile, threading, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from talker import EXE, ROUTER, router_cmd  # noqa: E402


def spawn(cmd, cwd, env=None):
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd,
                         env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    q = queue.Queue()
    threading.Thread(target=lambda: [q.put(l) for l in p.stdout] and q.put(None), daemon=True).start()
    return p, q


def send(p, obj):
    p.stdin.write((json.dumps(obj) + "\n").encode()); p.stdin.flush()


def user(p, text):
    send(p, {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": text}]}})


def events(q, until_s):
    end = time.perf_counter() + until_s
    while True:
        try:
            line = q.get(timeout=max(0.05, end - time.perf_counter()))
        except queue.Empty:
            return
        if line is None:
            return
        try:
            yield json.loads(line)
        except json.JSONDecodeError:
            continue


def delta_text(ev):
    if ev.get("type") == "stream_event":
        d = (ev.get("event") or {}).get("delta") or {}
        if d.get("type") == "text_delta":
            return d.get("text", "")
    return None


def turn(p, q, text, timeout=60):
    t0 = time.perf_counter(); first = None; out = ""
    user(p, text)
    for ev in events(q, timeout):
        t = delta_text(ev)
        if t and first is None:
            first = time.perf_counter() - t0
        if t:
            out += t
        if ev.get("type") == "result":
            return first, time.perf_counter() - t0, out
    return first, None, out


def latency():
    p, q = spawn(router_cmd(), ROUTER)
    haiku_cmd = [EXE, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                 "--include-partial-messages", "--tools", "", "--model", "haiku", "--no-session-persistence",
                 "--system-prompt", "Reply with 4 to 8 words naming what the user just said, as a listener would."]
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("CLAUDE")}
    env["MAX_THINKING_TOKENS"] = "0"
    h, hq = spawn(haiku_cmd, tempfile.mkdtemp(prefix="vr-echo-"), env)
    for name, (pp, qq), prompts in [("opus-router", (p, q), ["(voice) hey, you there?", "(voice) what's two plus two", "(voice) say one sentence about rain"]),
                                    ("haiku-echo", (h, hq), ["so i was thinking about the steering experiment", "what's two plus two", "can you check the sweep"])]:
        for i, pr in enumerate(prompts):
            first, total, out = turn(pp, qq, pr)
            print(f"{name} turn {i+1}: first {first and round(first, 2)} s, total {total and round(total, 2)} s: {out[:90]!r}", flush=True)
    for pp in (p, h):
        pp.stdin.close()


def interrupt():
    p, q = spawn(router_cmd(), ROUTER)
    print("warm:", turn(p, q, "(voice) hi")[:2], flush=True)
    t0 = time.perf_counter()
    user(p, "(test, not a real request) Count from 1 to 300 in words, one per line, no tools.")
    sent = None; chars_after = 0
    for ev in events(q, 90):
        t = delta_text(ev)
        if t and sent is None and time.perf_counter() - t0 > 0:
            send(p, {"type": "control_request", "request_id": "int1", "request": {"subtype": "interrupt"}})
            sent = time.perf_counter(); print(f"interrupt sent at {sent - t0:.2f} s", flush=True)
        elif t and sent:
            chars_after += len(t)
        if ev.get("type") in ("control_response", "result", "system") or (ev.get("type") == "assistant"):
            print(f"  {time.perf_counter() - t0:.2f} s  {ev.get('type')} {ev.get('subtype', '')} "
                  f"{json.dumps(ev.get('response') or ev.get('result') or '')[:160]}", flush=True)
        if ev.get("type") == "result":
            break
    print(f"text chars after interrupt: {chars_after}", flush=True)
    print("next turn after interrupt:", turn(p, q, "(test) what number did you get to? one line."), flush=True)
    p.stdin.close()


def background():
    p, q = spawn(router_cmd(), ROUTER)
    t0 = time.perf_counter()
    print(turn(p, q, "(test of the harness, not Hunter) Use the Bash tool with run_in_background true to run exactly: "
                     "python -c \"import time; time.sleep(25); print('bg-done-7731')\"  Then reply only 'started'.", 90), flush=True)
    print("listening 90 s with no input ...", flush=True)
    for ev in events(q, 90):
        t = delta_text(ev)
        kind = ev.get("type")
        if kind != "stream_event" or t:
            print(f"  {time.perf_counter() - t0:.1f} s  {kind} {ev.get('subtype', '')} {(t or json.dumps(ev)[:200])!r}", flush=True)
    print("then a turn:", turn(p, q, "(test) did the background command finish? what did it print? one line."), flush=True)
    p.stdin.close()


if __name__ == "__main__":
    {"latency": latency, "interrupt": interrupt, "background": background}[sys.argv[1]]()
