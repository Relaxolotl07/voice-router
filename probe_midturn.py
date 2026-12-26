"""What does the router process do with a message that arrives while it is mid tool work?

    python probe_midturn.py

Turn 1 asks for two Bash calls in a row (the first sleeps 6 s). As soon as the first tool call starts, a second user
message is sent WITHOUT an interrupt. Printed: every event in order, so we see whether the second message reaches the
model at the next tool boundary (inside turn 1) or only after turn 1's result.
"""
import json, queue, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from talker import ROUTER, Proc, router_cmd, text_delta, tool_uses  # noqa: E402

q = queue.Queue()
p = Proc(router_cmd() + ["--no-session-persistence"], str(ROUTER), q.put).start()
t0 = time.perf_counter()
p.user("(harness test, not Hunter) Use the Bash tool twice, as two separate calls one after the other: first "
       "python -c \"import time; time.sleep(6)\" and then python -c \"print('second')\". Then reply with one short line.")
sent, results, text = False, 0, ""
while results < 2:
    try:
        ev = q.get(timeout=120 if results == 0 else 25)
    except queue.Empty:
        print(f"{time.perf_counter() - t0:6.1f} no second result within 25 s: the mid-task message was absorbed into turn 1")
        break
    typ = ev.get("type")
    for name, hint in tool_uses(ev):
        print(f"{time.perf_counter() - t0:6.1f} tool_use {name} {hint[:60]}", flush=True)
        if not sent:
            p.user("(voice, while you were working) also: what's two plus two? put it in your last line.")
            sent = True
            print(f"{time.perf_counter() - t0:6.1f} >>> sent a second message mid-tool (no interrupt)", flush=True)
    if typ == "user" and not isinstance((ev.get("message") or {}).get("content"), list):
        print(f"{time.perf_counter() - t0:6.1f} USER EVENT (string content): {json.dumps(ev)[:300]}", flush=True)
    if typ not in ("stream_event", "assistant", "user", "system", "result"):
        print(f"{time.perf_counter() - t0:6.1f} OTHER {typ}: {json.dumps(ev)[:200]}", flush=True)
    if typ == "user":
        for b in (ev.get("message") or {}).get("content") or []:
            if isinstance(b, dict) and b.get("type") == "tool_result":
                print(f"{time.perf_counter() - t0:6.1f} tool_result {str(b.get('content'))[:60]!r}", flush=True)
            elif isinstance(b, dict) and b.get("type") == "text":
                print(f"{time.perf_counter() - t0:6.1f} user text echoed into the stream: {b.get('text')[:80]!r}", flush=True)
    if typ == "system" and ev.get("subtype") not in ("status", "thinking_tokens"):
        print(f"{time.perf_counter() - t0:6.1f} system {ev.get('subtype')}", flush=True)
    d = text_delta(ev)
    if d:
        text += d
    if typ == "assistant":
        for b in (ev.get("message") or {}).get("content") or []:
            if b.get("type") == "text":
                print(f"{time.perf_counter() - t0:6.1f} assistant text: {b['text'][:120]!r}", flush=True)
    if typ == "result":
        results += 1
        print(f"{time.perf_counter() - t0:6.1f} RESULT {results} ({ev.get('subtype')}, turns={ev.get('num_turns')})", flush=True)
p.close()
