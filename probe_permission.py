"""Does claude -p (stream-json) hand permission questions to its host? An "ask" rule on a harmless command, the
stdio permission prompt tool, and a turn that runs that command: print the control messages, then answer allow
(first run) and deny with a message (second run).

    python probe_permission.py
"""
import json, queue, sys, tempfile, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from talker import EXE, Proc, text_delta  # noqa: E402

settings = {"permissions": {"ask": ["Bash(echo permission-probe*)"]}}
cmd = [EXE, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose", "--model", "haiku",
       "--no-session-persistence", "--strict-mcp-config", "--permission-mode", "acceptEdits",
       "--allowedTools", "Bash", "--settings", json.dumps(settings), "--permission-prompt-tool", "stdio"]
q = queue.Queue()
p = Proc(cmd, tempfile.mkdtemp(prefix="vr-perm-"), q.put).start()
for answer in ("allow", "deny"):
    t0 = time.perf_counter()
    p.user("Run exactly this with the Bash tool: echo permission-probe-" + answer + "  then say in five words what happened.")
    text = ""
    while True:
        ev = q.get(timeout=90)
        typ = ev.get("type")
        if typ == "control_request":
            req = ev.get("request") or {}
            print(f"{time.perf_counter() - t0:5.1f} control_request: {json.dumps(req)[:300]}", flush=True)
            if req.get("subtype") == "can_use_tool":
                resp = ({"behavior": "allow", "updatedInput": req.get("input") or {}} if answer == "allow"
                        else {"behavior": "deny", "message": "He said no: not now."})
                p.send({"type": "control_response", "response": {"subtype": "success", "request_id": ev["request_id"], "response": resp}})
        elif typ == "user":
            for b in (ev.get("message") or {}).get("content") or []:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    print(f"{time.perf_counter() - t0:5.1f} tool_result: {str(b.get('content'))[:120]!r}", flush=True)
        d = text_delta(ev)
        if typ == "assistant":
            for b in (ev.get("message") or {}).get("content") or []:
                if b.get("type") == "text":
                    text += b["text"]
        if typ in ("result", "exit"):
            print(f"{time.perf_counter() - t0:5.1f} {typ}: {text.strip()[:120]!r}", flush=True)
            break
p.close()
