"""Offline checks for fastlane.py: fake window, fake Jev answers, fake input. Nothing touches the desktop or the API.

    python fastlane_test.py
"""
import sys

import fastlane

ELS = [{"i": 1, "role": "button", "name": "Back", "value": "", "center": [10, 10], "enabled": True, "act": True},
       {"i": 2, "role": "textbox", "name": "Search", "value": "", "center": [200, 40], "enabled": True, "act": True},
       {"i": 3, "role": "listitem", "name": "Playlists", "value": "", "center": [60, 120], "enabled": True, "act": True},
       {"i": 4, "role": "text", "name": "Apple Music", "value": "", "center": [300, 5], "enabled": True, "act": False}]


class Win:
    Name = "Apple Music"


def answers(op, op_c=0.9, target="2", t_c=0.9, key="enter", text="query", done=None, done_c=0.9):
    done = done or ("yes" if op == "DONE" else "no")
    a = {"op": {"choice": op, "confidence": op_c}, "target": {"choice": target, "confidence": t_c},
         "key": {"choice": key, "confidence": 0.9}, "text": {"choice": text, "confidence": 0.9},
         "done": {"choice": done, "confidence": done_c}}
    return {"answers": a, "ms": 150, "usage": {"input_tokens": 2400}}


def script(*plan):
    it, seen = iter(plan), []

    def ask(state, qs):
        seen.append((state, qs))
        return next(it)
    return ask, seen


def selftest() -> int:
    ok, did = 0, []
    act = lambda actions: (did.append(actions), {"stopped": ""})[1]
    kw = dict(read=lambda w: ELS, find=lambda t: Win(), act=act, settle_s=0)
    # 1. search: type the given string into the box, press Enter, then done; the table and strings reach Jev
    ask, seen = script(answers("TYPE"), answers("KEY", key="enter"), answers("DONE"))
    r = fastlane.run("search for Frank Ocean", {"query": "Frank Ocean"}, ask=ask, **kw)
    assert r["stopped"] == "done" and r["n"] == 3, r
    assert did[0] == [{"click": [200, 40]}, {"wait": 150}, {"key": "ctrl+a backspace"}, {"type": "Frank Ocean"}], did
    assert did[1] == [{"key": "enter"}], did
    state, qs = seen[0]
    assert "[2] textbox Search" in state["controls"] and state["text_available_to_type"] == {"query": "Frank Ocean"}
    assert set(qs["target"]["criteria"]) == {"1", "2", "3"}  # only enabled, actionable controls are targets
    assert abs(r["cost_usd"] - 3 * 2400 * 0.042 / 1e6) < 1e-6  # reported to six decimals
    ok += 1
    # 2. unsure: no input at all
    did.clear()
    ask, _ = script(answers("CLICK", op_c=0.3))
    r = fastlane.run("do something vague", ask=ask, **kw)
    assert r["stopped"].startswith("unsure what") and not did, r
    ask, _ = script(answers("CLICK", target="3", t_c=0.1))
    r = fastlane.run("open playlists", ask=ask, **kw)
    assert r["stopped"].startswith("unsure which") and not did, r
    ok += 1
    # 3. nothing readable (a game): hand back without asking Jev
    ask, seen = script()
    r = fastlane.run("click play", ask=ask, **{**kw, "read": lambda w: [ELS[3]]})
    assert "no readable controls" in r["stopped"] and not seen, r
    ok += 1
    # 4. he grabs the mouse: the loop stops there; typing with no strings given is refused
    ask, _ = script(answers("CLICK", target="3"), answers("DONE"))
    r = fastlane.run("open playlists", ask=ask, **{**kw, "act": lambda a: {"stopped": "he moved the mouse, so I stopped"}})
    assert r["stopped"].startswith("he moved") and r["n"] == 1, r
    did.clear()
    ask, _ = script(answers("TYPE"))
    r = fastlane.run("search", ask=ask, **kw)
    assert "no text was given" in r["stopped"] and not did, r
    ok += 1
    # 5. blocked, and max_steps
    ask, _ = script(answers("BLOCKED"))
    assert fastlane.run("email my mom", ask=ask, **kw)["stopped"] == "blocked"
    ask, _ = script(answers("CLICK", target="1"), answers("CLICK", target="3"), answers("CLICK", target="1"))
    r = fastlane.run("wander", ask=ask, max_steps=3, **kw)
    assert r["stopped"] == "max_steps" and r["n"] == 3, r
    ok += 1
    # 6. the goal check: already so on screen -> stop before any input, whatever the op says (night light, 2026-09-30)
    did.clear()
    ask, seen = script(answers("CLICK", target="1", done="yes", done_c=0.8))
    r = fastlane.run("turn night light off", ask=ask, **kw)
    assert r["stopped"].startswith("done") and not did, r
    assert "state now" in seen[0][1]["done"]["instructions"]  # the state hint reaches Jev
    ask, _ = script(answers("CLICK", target="1", done="yes", done_c=0.5), answers("DONE"))
    r = fastlane.run("turn night light off", ask=ask, **kw)  # not sure enough it's done: acts
    assert len(did) == 1 and r["stopped"] == "done", (did, r)
    ask, _ = script(answers("DONE", done="no", done_c=0.9))  # the two disagree: hand back, don't claim success
    assert fastlane.run("turn night light off", ask=ask, **kw)["stopped"].startswith("unsure whether")
    assert fastlane.line({"role": "button", "name": "Turn off now", "value": ""}) == "button Turn off now (state now: on)"
    assert fastlane.line({"role": "button", "name": "Playlists", "value": ""}) == "button Playlists"  # "play" is a word, not a prefix
    ok += 1
    # 7. the same control twice in a row is refused (a toggle would flip back); a re-read in between isn't enough
    did.clear()
    ask, _ = script(answers("CLICK", target="1"), answers("CLICK", target="1"))
    r = fastlane.run("turn it on", ask=ask, **kw)
    assert "again right after" in r["stopped"] and len(did) == 1, r
    ok += 1
    # 8. the guard: a covered control is never clicked; double-click reaches the input as one double click
    did.clear()
    ask, _ = script(answers("CLICK", target="3"))
    r = fastlane.run("open playlists", ask=ask, **{**kw, "guard": lambda w, p: "another window covers that control"})
    assert "covers" in r["stopped"] and not did, r
    ask, _ = script(answers("DOUBLE_CLICK", target="3"), answers("DONE"))
    fastlane.run("play it", ask=ask, **kw)
    assert did == [[{"click": [60, 120], "double": True}]], did
    ok += 1
    print(f"fastlane selftest: {ok} of {ok} passed")
    return 0


if __name__ == "__main__":
    sys.exit(selftest())
