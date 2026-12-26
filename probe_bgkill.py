"""Does the harness's cut-in (control_request interrupt) kill background work the session started?

    python probe_bgkill.py agent      a background Agent (sleeps 45 s in Bash), then interrupt mid-reply
    python probe_bgkill.py bash       a background Bash (sleep 45), then interrupt mid-reply
    python probe_bgkill.py queue      a background Agent, then the cut-in sent as a queued user message, no interrupt

A throwaway claude -p with the voice router's stream-json flags (no session saved, none of his settings), Sonnet at
low effort. Prints every system event, the background-task list as the CLI reports it, and whether the work finished.
"""
from __future__ import annotations

import json, os, queue, subprocess, sys, tempfile, threading, time

EXE = r"C:\Users\Its4a\AppData\Roaming\npm\node_modules\@anthropic-ai\claude-code\bin\claude.exe"


def spawn():
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("CLAUDE")}
    env["CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK"] = env["CLAUDE_CODE_DISABLE_REFUSAL_RETRY"] = "1"
    cmd = [EXE, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
           "--include-partial-messages", "--model", "sonnet", "--effort", "low", "--setting-sources=",
           "--permission-mode", "acceptEdits", "--strict-mcp-config", "--no-session-persistence",
           "--allowedTools", "Bash,Agent,Read", "--permission-prompt-tool", "stdio"]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         cwd=tempfile.mkdtemp(prefix="bgkill-"), env=env, creationflags=0x08000000)
    q: queue.Queue = queue.Queue()

    def read():
        for line in p.stdout:
            try:
                q.put((time.perf_counter(), json.loads(line)))
            except json.JSONDecodeError:
                pass
        q.put((time.perf_counter(), {"type": "exit", "code": p.wait()}))
    threading.Thread(target=read, daemon=True).start()
    return p, q


def send(p, obj):
    p.stdin.write((json.dumps(obj) + "\n").encode()); p.stdin.flush()


def user(p, text):
    send(p, {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": text}]}})


def main(mode):
    p, q = spawn()
    t0 = time.perf_counter()
    marker = "SLEEPER-DONE" if mode != "bash" else "BASH-DONE"
    if mode == "bash":
        task = ("Use the Bash tool with run_in_background set to true to run exactly: python -c \"import time; time.sleep(45); print('BASH-DONE')\"")
    else:
        task = ("Use the Agent tool with run_in_background set to true, subagent_type general-purpose, description "
                "'probe sleeper', and this prompt: 'Run this Bash command in the foreground (not in the background) and reply with its output only: "
                "python -c \"import time; time.sleep(45); print(42)\"'")
    user(p, f"(harness test, not a person) {task} Right after starting it, without waiting for it, write the numbers "
            "1 to 400 as words, one per line, as plain text.")
    launched = cut = False
    deltas_after_launch = 0
    finished = killed = None
    end = t0 + 150
    while time.perf_counter() < end:
        try:
            t, ev = q.get(timeout=1)
        except queue.Empty:
            continue
        rel = t - t0
        typ, sub = ev.get("type"), ev.get("subtype")
        s = json.dumps(ev)
        if typ == "system" and sub not in ("status",):
            extra = {k: ev[k] for k in ("tasks", "task_id", "status", "summary", "description", "task_type") if k in ev}
            print(f"{rel:6.1f} s  system {sub} {json.dumps(extra)[:400]}", flush=True)
        if typ == "user" and "tool_result" in s and not launched:
            if "Async agent launched" in s or "background" in s.lower():
                launched = True
                print(f"{rel:6.1f} s  background work launched", flush=True)
        if typ == "stream_event" and launched and not cut:
            d = (ev.get("event") or {}).get("delta") or {}
            if d.get("type") == "text_delta":
                deltas_after_launch += 1
                if deltas_after_launch == 15:
                    cut = True
                    if mode == "queue":
                        user(p, "(voice, cut in) stop counting; just say ok.")
                        print(f"{rel:6.1f} s  CUT-IN sent as a queued user message (no interrupt)", flush=True)
                    else:
                        send(p, {"type": "control_request", "request_id": "int1", "request": {"subtype": "interrupt"}})
                        print(f"{rel:6.1f} s  CUT-IN: control_request interrupt sent", flush=True)
        if typ == "control_response":
            print(f"{rel:6.1f} s  control_response {s[:200]}", flush=True)
        if typ == "result":
            print(f"{rel:6.1f} s  result {sub} is_error={ev.get('is_error')}", flush=True)
        if typ == "system" and sub == "task_notification":
            if ev.get("status") == "completed" and finished is None:
                finished = rel
                print(f"{rel:6.1f} s  FINISHED (completed)", flush=True)
            elif ev.get("status") != "completed" and killed is None:
                killed = rel
                print(f"{rel:6.1f} s  KILLED ({ev.get('status')}): {str(ev.get('summary'))[:200]}", flush=True)
        if typ == "exit":
            print(f"{rel:6.1f} s  process exited {ev.get('code')}", flush=True)
            break
        if finished and time.perf_counter() - t > 0 and rel > finished + 8:
            break
    try:
        p.stdin.close(); p.wait(timeout=10)
    except Exception:
        p.kill()
    verdict = "SURVIVED" if finished and not killed else "KILLED" if killed else "NO RESULT (unclear)"
    print(f"\n{mode}: cut-in sent={cut}; background work {verdict}", flush=True)


if __name__ == "__main__":
    main(sys.argv[1])
