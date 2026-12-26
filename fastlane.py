"""The fast lane for computer use (Hunter, 2026-09-29: "something similar to Jev ... as long as it's cheap").

The router (Claude) hands over a short goal and any text to type; this loop does the clicking. Each step: read the
window's controls as text (uia.py, about 20-80 ms), ask Jev one request with four questions at once (which operation,
which control, which key, which of the given strings), about 120-250 ms, then act (desktop.py, milliseconds). No
screenshots on the way, one at the end for the router to check. It stops on DONE, on BLOCKED, when Jev is unsure,
when the window has no readable controls (games, canvases: the router takes over with screenshots), when he moves the
mouse, or after max_steps. Jev never writes text: it can only type one of the strings the router supplied.

This is jev-ultrafast (browser-use, MIT) done for Windows: its page snapshot becomes a UI Automation table.

    POST /fast  {"goal": "search Apple Music for Frank Ocean", "strings": {"query": "Frank Ocean"}, "window": "Apple Music"}
"""
from __future__ import annotations

import time

OPS = {
    "CLICK": "Click the target control (press a button, open a link, tab, search suggestion or menu item, tick a box). "
             "On a song or track row in a list, a click only selects it.",
    "DOUBLE_CLICK": "Double-click the target: play a song or track row in a list (the album's own Play button starts "
                    "from its first track, not this one), open a file or folder.",
    "TYPE": "Put one of the given strings into the target text box (it is clicked, cleared, then typed into).",
    "KEY": "Press a key or shortcut in the focused control (for example Enter to submit what was just typed).",
    "SCROLL_DOWN": "Scroll the target (or the window) down to reveal more.",
    "SCROLL_UP": "Scroll the target (or the window) up.",
    "DONE": "The goal is already achieved on screen; nothing more to do.",
    "BLOCKED": "The goal can't be advanced with these controls (needs something not listed, a decision for the "
               "user, text that wasn't given, or it looks wrong).",
}
KEYS = {"enter": "submit / confirm", "tab": "next field", "escape": "close / cancel", "backspace": "delete one character",
        "ctrl+a": "select all", "down": "next item", "up": "previous item", "space": "toggle / play-pause",
        "pagedown": "page down", "ctrl+l": "focus the address bar"}
# Jev read a "Turn on now" button as "night light is not off yet" and pressed it eight times (2026-09-30); with this
# line its already-done check went from "no" (0.96) to "yes" (0.79) on the same table, and stayed "no" (1.0) for the
# opposite goal
STATE_HINT = ("Read the current state from the controls: '(state now: ...)' notes and '· on' / '· off' values say "
              "what is true right now.")
DONE_AT = 0.6  # the goal check says "already done" at least this sure: stop without acting
CLICKS = ("CLICK", "DOUBLE_CLICK")
# The hint alone wasn't enough: with night light on, "turn Night light off" still came back DONE (0.78), so a button
# named for an action gets the state it implies written next to it. Verb at the start of the name -> the state now.
IMPLIES = {"turn on": "off", "turn off": "on", "switch on": "off", "switch off": "on", "enable": "disabled",
           "disable": "enabled", "connect": "not connected", "disconnect": "connected", "play": "not playing",
           "pause": "playing", "resume": "paused", "mute": "not muted", "unmute": "muted", "show": "hidden",
           "hide": "shown", "start": "not running", "stop": "running", "follow": "not following",
           "unfollow": "following", "add to library": "not in the library", "remove from library": "in the library"}


def line(e: dict) -> str:
    """One control as Jev sees it: '[29] button Turn off now (state now: on)'."""
    name = e["name"] or "(no name)"
    s = f"{e['role']} {name}" + (f" · {e['value']}" if e["value"] else "")
    if e["role"] == "button":
        low = name.lower()
        verb = next((v for v in sorted(IMPLIES, key=len, reverse=True)
                     if low == v or low.startswith(v + " ")), None)
        if verb:
            s += f" (state now: {IMPLIES[verb]})"
    return s


def decide(ask, goal, window_name, els, strings, history):
    """One Jev request: state = goal + progress + the controls; four questions answered in parallel."""
    act = [e for e in els if e["act"] and e["enabled"]][:255]
    state = {
        "goal": goal,
        "window": window_name,
        "done_so_far": history[-6:] or ["nothing yet"],
        "controls": [f"[{e['i']}] {line(e)}" for e in els],
    }
    if strings:
        state["text_available_to_type"] = strings
    qs = {
        "done": {"type": "choice", "instructions": "Is the goal already achieved in the current state? " + STATE_HINT,
                 "criteria": {"yes": "the goal is already achieved: nothing more to do",
                              "no": "something still needs doing"}},
        "op": {"type": "choice", "instructions": "What is the single next step toward the goal? " + STATE_HINT,
               "criteria": OPS},
        "target": {"type": "choice", "instructions": "Which control should the next step act on?",
                   "criteria": {str(e["i"]): line(e) for e in act} or {"0": "none"}},
        "key": {"type": "choice", "instructions": "If the next step is a key press, which key?", "criteria": KEYS},
    }
    if strings:
        qs["text"] = {"type": "choice", "instructions": "If the next step types, which of the available strings?",
                      "criteria": {k: str(v)[:200] for k, v in strings.items()}}
    return ask(state, qs), act


def top2(ans: dict) -> str:
    """The two likeliest choices, for the step record: 'CLICK .39 / KEY .31'."""
    p = sorted((ans.get("probabilities") or {}).items(), key=lambda kv: -kv[1])[:2]
    return " / ".join(f"{k} {v:.2f}" for k, v in p)


def guard_desktop(win, point) -> str:
    """Before any input: the target window in front, and the click point inside it. The first real run clicked
    Settings' 'Turn on now' coordinates eight times while Apple Music lay on top of Settings (2026-09-30)."""
    import desktop
    hwnd = getattr(win, "NativeWindowHandle", 0)
    if not hwnd:
        return ""
    if not desktop.front(hwnd):
        return f"couldn't bring {getattr(win, 'Name', 'the window')!r} to the front"
    if point and not desktop.owns_point(hwnd, *point):
        return "another window covers that control"
    return ""


def run(goal: str, strings: dict | None = None, window: str | None = None, max_steps: int = 8,
        min_conf: float = 0.5, read=None, ask=None, act=None, find=None, settle_s: float = 0.35, guard=None) -> dict:
    """Drive until DONE/BLOCKED/unsure/max_steps. read(win)->elements, ask(state, qs)->answer, act(actions)->result,
    find(title)->window, guard(win, point)->reason not to act; injectable for tests. Returns steps, the reason it
    stopped, and timings."""
    if read is None or find is None:
        import uia
        read, find = read or uia.read, find or uia.window
    if ask is None:
        import jev
        ask = jev.ask
    if act is None:
        import desktop
        held = desktop.LOCKED if desktop.session_locked() else (  # a locked session: /fast answers this one line
            "a Windows security prompt is up: he has to answer it first" if desktop.locked() else "")
        if held:
            return {"stopped": held, "steps": [], "n": 0, "ms": 0, "jev_ms": 0, "read_ms": 0, "jev_tokens": 0, "cost_usd": 0.0}
        act = lambda actions: desktop.run(actions, space="screen", shot=False)
        guard = guard or guard_desktop
    guard = guard or (lambda win, point: "")
    strings = strings or {}
    steps, history, t0 = [], [], time.perf_counter()
    stop, jev_ms, read_ms, tokens = "max_steps", 0, 0, 0
    pressed = None  # the control the last step clicked: never pressed twice in a row (a toggle would flip back)
    for n in range(max_steps):
        win = find(window)
        if win is None:
            stop = f"no window titled like {window!r}"
            break
        t = time.perf_counter()
        els = read(win)
        read_ms += (time.perf_counter() - t) * 1000
        if not any(e["act"] for e in els):
            stop = "this window has no readable controls (a game, canvas or unreadable app): look at the screen instead"
            break
        r, actionable = decide(ask, goal, getattr(win, "Name", str(win)), els, strings, history)
        jev_ms += r.get("ms", 0)
        tokens += (r.get("usage") or {}).get("input_tokens", 0)
        a = r["answers"]
        op, op_conf = a["op"]["choice"], a["op"]["confidence"]
        by_i = {str(e["i"]): e for e in actionable}
        tgt = by_i.get(a["target"]["choice"])
        step = {"op": op, "op_conf": round(op_conf, 2), "target": tgt and f"{tgt['role']} {tgt['name']}",
                "target_conf": round(a["target"]["confidence"], 2), "jev_ms": r.get("ms")}
        if a.get("done"):
            step["done_check"] = f"{a['done']['choice']} {a['done']['confidence']:.2f}"
        if a["op"].get("probabilities"):
            step["op_top"] = top2(a["op"])
        steps.append(step)
        if a.get("done", {}).get("choice") == "yes" and a["done"]["confidence"] >= DONE_AT:
            step["op"], stop = "DONE", "done"
            break
        if op == "DONE" and a.get("done") and a["done"]["choice"] != "yes":
            # the goal check has to agree: an Apple Music popup once drew DONE (.63) with the check at "no" (2026-09-30)
            stop = "unsure whether it's done (the next step says done, the goal check doesn't agree): look at the screen"
            break
        if op in ("DONE", "BLOCKED"):
            stop = op.lower()
            break
        probs = a["op"].get("probabilities") or {}
        if op in CLICKS:  # a click / double-click split on the same row is not doubt about the step (Apple Music's
            #               "Pink + White" suggestion: CLICK .54 / DOUBLE_CLICK .34 stopped the first real run)
            op_conf = max(op_conf, sum(probs.get(k, 0) for k in CLICKS))
        if op_conf < min_conf:
            stop = f"unsure what to do next ({op} at {op_conf:.2f})"
            break
        needs_target = op in (*CLICKS, "TYPE")
        if needs_target and (tgt is None or a["target"]["confidence"] < min_conf * 0.6):
            stop = f"unsure which control ({step['target']} at {step['target_conf']})"
            break
        if op == "TYPE" and not strings:
            stop = "it wants to type, but no text was given"
            break
        if op in CLICKS and pressed == (op, tgt["role"], tgt["name"]):
            stop = f"it wants to press {tgt['role']} '{tgt['name']}' again right after pressing it: stopped, so a toggle isn't flipped back"
            break
        why = guard(win, tgt["center"] if needs_target else None)
        if why:
            stop = why
            break
        cx, cy = tgt["center"] if tgt else (None, None)
        if op == "CLICK":
            actions, done = [{"click": [cx, cy]}], f"clicked {tgt['role']} '{tgt['name']}'"
        elif op == "DOUBLE_CLICK":
            actions, done = [{"click": [cx, cy], "double": True}], f"double-clicked {tgt['role']} '{tgt['name']}'"
        elif op == "TYPE":
            key = a["text"]["choice"]
            # the wait lets the box take focus: ctrl+a sent right after the click was dropped by Apple Music's search
            # box, and the query landed after the old one ("Pink + WhitePink + White Frank Ocean", 2026-09-30)
            actions = [{"click": [cx, cy]}, {"wait": 150}, {"key": "ctrl+a backspace"}, {"type": str(strings[key])}]
            done = f"typed <{key}> into {tgt['role']} '{tgt['name']}'"
        elif op == "KEY":
            actions, done = [{"key": a["key"]["choice"]}], f"pressed {a['key']['choice']}"
        else:
            box = tgt or next(e for e in els if e["act"])
            actions = [{"scroll": [*box["center"], -5 if op == "SCROLL_DOWN" else 5]}]
            done = "scrolled " + ("down" if op == "SCROLL_DOWN" else "up")
        res = act(actions)
        step["did"] = done
        if res.get("stopped"):
            stop = res["stopped"]
            break
        history.append(done)
        pressed = (op, tgt["role"], tgt["name"]) if op in CLICKS else None  # click-to-select then double-click is fine
        time.sleep(settle_s)  # let the app react before reading it again
    return {"stopped": stop, "steps": steps, "n": len(steps), "ms": round((time.perf_counter() - t0) * 1000),
            "jev_ms": round(jev_ms), "read_ms": round(read_ms), "jev_tokens": tokens,
            "cost_usd": round(tokens * 0.042 / 1e6, 6)}


def summary(r: dict) -> str:
    lines = [f"fast lane: {r['n']} step(s) in {r['ms'] / 1000:.1f} s (Jev {r['jev_ms']} ms, reading {r['read_ms']} ms, "
             f"${r['cost_usd']:.5f}); stopped: {r['stopped']}"]
    for i, s in enumerate(r["steps"], 1):
        lines.append(f"  {i}. {s['op']} ({s['op_conf']})" + (f" -> {s['target']} ({s['target_conf']})" if s["op"] in ("CLICK", "DOUBLE_CLICK", "TYPE") else "")
                     + (f": {s['did']}" if s.get("did") else "")
                     + (f"  [done? {s['done_check']}; {s.get('op_top', '')}]" if s.get("done_check") else ""))
    if r.get("screenshot"):
        lines.append(f"screenshot {r['screenshot']} (all monitors, after the last step)")
    return "\n".join(lines)
