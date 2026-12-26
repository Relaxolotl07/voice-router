"""Read-only: what Jev would do first for a few goals on a real window. Nothing is clicked or typed.

    python fastlane_dryrun.py ["window title"]
"""
import sys, time

import fastlane, jev, uia

title = sys.argv[1] if len(sys.argv) > 1 else "Apple Music"
w = uia.window(title)
t = time.perf_counter()
els = uia.read(w)
print(f"{w.Name!r}: {len(els)} controls, read in {(time.perf_counter() - t) * 1000:.0f} ms")
for goal, strings in [("search Apple Music for Frank Ocean", {"query": "Frank Ocean"}),
                      ("open my playlists", {}),
                      ("send an email to my mom", {})]:
    r, act = fastlane.decide(jev.ask, goal, w.Name, els, strings, [])
    a = r["answers"]
    tgt = {str(e["i"]): e for e in act}.get(a["target"]["choice"])
    print(f"  {goal!r}: {a['op']['choice']} ({a['op']['confidence']:.2f}) -> {tgt and (tgt['role'], tgt['name'])} "
          f"({a['target']['confidence']:.2f}); {r['ms']} ms, {r['usage']['input_tokens']} tokens")
