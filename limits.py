"""Usage limits (Hunter, 2026-09-30: "we need an indicator for when we run out of session limits"): the subscription
ran out mid-conversation and every turn after that came back empty, with nothing said or shown.

The router's claude process reports two things on its stream (claude 2.1.286, checked on this machine):
- a rate_limit_event with each request: status allowed / allowed_warning / rejected, resetsAt (epoch seconds),
  rateLimitType (five_hour is the session window, seven_day the weekly one), and unifiedWindows with each window's
  utilization (0..1). allowed_warning is the CLI's own "near the limit" (session: 90% used before 72% of the window).
- a refused turn: a result with is_error and the text "You've hit your session limit · resets 5:50am".
Overage is off on his account (overageStatus rejected, out of credits), so a hit means nothing runs until the reset.

Limits.on_event(ev) takes every event and returns what to tell him, only at a result (so a heads-up never talks
over a reply): ("hit", info) once per window, ("near", info) once per window, ("clear", None) when a turn works again.

    python limits.py --selftest
"""
from __future__ import annotations

import re, sys, time

KIND = {"five_hour": "session", "seven_day": "weekly", "seven_day_opus": "weekly Opus", "seven_day_sonnet": "weekly Sonnet",
        "seven_day_overage_included": "weekly", "overage": "extra usage"}
NEAR = {"five_hour": 0.85, "seven_day": 0.90}  # our own heads-up thresholds, besides the CLI's allowed_warning
HIT_TEXT = re.compile(r"You.ve hit your (?P<what>[\w ]+?) limit(?: \S (?P<when>resets [^·\n]+))?", re.I)


def clock(epoch: float | None, now: float | None = None) -> str:
    """'5:50 AM', or 'Thursday 5 PM' when it isn't today."""
    if not epoch:
        return ""
    t, today = time.localtime(epoch), time.localtime(now or time.time())
    h = t.tm_hour % 12 or 12
    s = f"{h}:{t.tm_min:02d}" if t.tm_min else f"{h}"
    s += " AM" if t.tm_hour < 12 else " PM"
    return s if t.tm_yday == today.tm_yday and t.tm_year == today.tm_year else time.strftime("%A ", t) + s


def sentence(what: str, info: dict) -> str:
    """The one line said out loud (and shown)."""
    when = f" until {info['resets']}" if info.get("resets") else ""
    if what == "hit":
        return f"We're out of {info['kind']} usage{when}. I can't answer until then."
    pct = f"{round(info['used'] * 100)} percent" if info.get("used") else "nearly all"
    reset = f", resets {info['resets']}" if info.get("resets") else ""
    return f"Heads up: {pct} of the {info['kind']} limit is used{reset}."


class Limits:
    def __init__(self, now=time.time):
        self.now = now
        self.hit: dict | None = None      # while refused: {"kind", "resets_at", "resets", "type"}
        self.warned: set = set()          # (window type, resets_at) already given a heads-up
        self.usage: dict = {}             # window type -> (utilization, resets_at), for the tray tooltip
        self.pending: dict | None = None  # the last rate_limit_info, acted on at the turn's result

    def _info(self, typ, resets_at, used=None, resets=None) -> dict:
        return {"type": typ, "kind": KIND.get(typ, "usage"), "resets_at": resets_at,
                "resets": resets or clock(resets_at, self.now()), "used": used}

    def on_event(self, ev: dict) -> list[tuple[str, dict | None]]:
        typ = ev.get("type")
        if typ == "rate_limit_event":
            info = ev.get("rate_limit_info") or {}
            for k, w in (info.get("unifiedWindows") or {}).items():
                if isinstance(w, dict) and "utilization" in w:
                    self.usage[k] = (w["utilization"], w.get("resetsAt"))
            self.pending = info
            return []
        if typ != "result":
            return []
        out, info, self.pending = [], self.pending or {}, None
        text = ev.get("result") if isinstance(ev.get("result"), str) else ""
        m = HIT_TEXT.search(text or "") if ev.get("is_error") or info.get("status") == "rejected" else None
        if m or info.get("status") == "rejected":
            rtype = info.get("rateLimitType") or {"session": "five_hour", "weekly": "seven_day"}.get(
                (m.group("what") if m else "").lower().strip(), "five_hour")
            when = m.group("when")[len("resets "):].strip() if m and m.group("when") else None
            hit = self._info(rtype, info.get("resetsAt"), resets=None if info.get("resetsAt") else when)
            if self.hit is None or (self.hit["type"], self.hit["resets_at"], self.hit["resets"]) != (hit["type"], hit["resets_at"], hit["resets"]):
                self.hit = hit
                out.append(("hit", hit))
            return out
        if ev.get("is_error"):
            return out  # some other failure: not ours to explain
        if self.hit is not None:
            self.hit = None
            out.append(("clear", None))
        near = None
        if info.get("status") == "allowed_warning" and info.get("rateLimitType"):
            t = info["rateLimitType"]
            near = self._info(t, info.get("resetsAt"), info.get("utilization") or self.usage.get(t, (None,))[0])
        else:
            for t, limit in NEAR.items():
                used, resets_at = self.usage.get(t, (0, None))
                if used is not None and used >= limit:
                    near = self._info(t, resets_at, used)
                    break
        if near is not None and (near["type"], near["resets_at"]) not in self.warned:
            self.warned.add((near["type"], near["resets_at"]))
            out.append(("near", near))
        return out

    def expired(self) -> bool:
        """The hit's reset time has passed (then the next turn should work)."""
        return self.hit is not None and bool(self.hit.get("resets_at")) and self.now() >= self.hit["resets_at"]

    def tooltip(self) -> str:
        """'session 2% · week 29%' for the tray."""
        names = {"five_hour": "session", "seven_day": "week"}
        return " · ".join(f"{names[k]} {round(u * 100)}%" for k, (u, _) in self.usage.items() if k in names and u is not None)


def selftest() -> int:
    ok, clockt = 0, [1790830000.0]
    L = Limits(now=lambda: clockt[0])
    ev = lambda status, util=0.02, typ="five_hour", resets=1790836200: {"type": "rate_limit_event", "rate_limit_info": {
        "status": status, "resetsAt": resets, "rateLimitType": typ,
        "unifiedWindows": {"five_hour": {"utilization": util, "resetsAt": resets}, "seven_day": {"utilization": 0.29, "resetsAt": 1791151200}}}}
    good = {"type": "result", "subtype": "success", "is_error": False, "result": "ok"}
    # 1. normal use: nothing to say; the tooltip carries usage (the real event from this machine, 2026-09-30)
    assert L.on_event(ev("allowed")) == [] and L.on_event(good) == []
    assert L.tooltip() == "session 2% · week 29%", L.tooltip()
    ok += 1
    # 2. the refused turn: one "hit", with the reset time; further refused turns say nothing more
    bad = {"type": "result", "subtype": "success", "is_error": True, "result": "You've hit your session limit · resets 5:50am"}
    L.on_event(ev("rejected", 1.0))
    (what, info), = L.on_event(bad)
    assert what == "hit" and info["kind"] == "session" and info["resets_at"] == 1790836200, info
    assert sentence("hit", info).startswith("We're out of session usage until "), sentence("hit", info)
    assert L.on_event(ev("rejected", 1.0)) == [] and L.on_event(bad) == []
    ok += 1
    # 3. text only (no event before it): the reset time comes from the text, as he'd read it
    L2 = Limits()
    (what, info), = L2.on_event({"type": "result", "is_error": True, "result": "You’ve hit your weekly limit · resets Thursday 5pm"})
    assert info["kind"] == "weekly" and info["resets"] == "Thursday 5pm", info
    assert L2.on_event({"type": "result", "is_error": True, "result": "API Error: 500"}) == []  # other errors: not a limit
    ok += 1
    # 4. it works again: one "clear"; the reset time passing is "expired"
    assert L.on_event(ev("allowed", 0.0, resets=1790854200)) == [] and L.on_event(good) == [("clear", None)]
    L.on_event(ev("rejected", 1.0)); L.on_event(bad)
    clockt[0] = 1790836201
    assert L.expired()
    ok += 1
    # 5. near: the CLI's warning, or our own threshold; once per window, and only at the result (not mid-reply)
    L3 = Limits()
    assert L3.on_event(ev("allowed_warning", 0.91)) == []
    (what, info), = L3.on_event(good)
    assert what == "near" and info["used"] == 0.91 and sentence("near", info).startswith("Heads up: 91 percent of the session limit"), info
    L3.on_event(ev("allowed_warning", 0.93)); assert L3.on_event(good) == []
    L4 = Limits()
    L4.on_event(ev("allowed", 0.86)); assert [w for w, _ in L4.on_event(good)] == ["near"]
    ok += 1
    # 6. clock: same day is just the time; another day names it
    base = time.mktime((2026, 9, 30, 3, 0, 0, 0, 0, -1))
    assert clock(time.mktime((2026, 9, 30, 5, 50, 0, 0, 0, -1)), base) == "5:50 AM"
    assert clock(time.mktime((2026, 10, 1, 17, 0, 0, 0, 0, -1)), base) == "Thursday 5 PM"
    ok += 1
    print(f"limits selftest: {ok} of {ok} passed")
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(selftest())
