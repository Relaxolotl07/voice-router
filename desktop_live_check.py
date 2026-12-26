"""The live check of computer use, for when the screen is unlocked: it opens its own small test window, sends one
batch into it through the running server's /act (focus, click, type with an accented letter and an emoji, a
shortcut, a click on a button), reads back what the window received, then closes it and puts the cursor and the
previous foreground window back. Nothing outside its own window is clicked or typed into.

    python desktop_live_check.py [--port 8790]
"""
import argparse, ctypes, json, sys, threading, time, tkinter as tk, urllib.request

import desktop

ap = argparse.ArgumentParser()
ap.add_argument("--port", type=int, default=8790)
args = ap.parse_args()
if desktop.locked():
    sys.exit("the screen is locked: unlock it first")
before_cursor, before_fg = desktop.cursor(), ctypes.windll.user32.GetForegroundWindow()
root = tk.Tk()
root.title("vr computer-use check")
root.geometry("420x160+300+300")
root.attributes("-topmost", True)
entry = tk.Entry(root, font=("Segoe UI", 14))
entry.pack(fill="x", padx=12, pady=12)
clicks = []
tk.Button(root, text="press me", command=lambda: clicks.append(time.time())).pack()
result = {}


def post(path, body=None):
    req = urllib.request.Request(f"http://127.0.0.1:{args.port}{path}", data=json.dumps(body).encode() if body else None)
    return urllib.request.urlopen(req, timeout=30).read().decode()


def drive():
    time.sleep(0.8)
    # look first, as the router does: the server records this screenshot's geometry, and the clicks map through it
    shot = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{args.port}/screen?json", timeout=30).read())
    sc, left, top = shot["geometry"]["scale"], shot["geometry"]["left"], shot["geometry"]["top"]
    img = lambda x, y: [round((x - left) / sc), round((y - top) / sc)]
    ex, ey = entry.winfo_rootx() + 60, entry.winfo_rooty() + 12
    bx, by = root.nametowidget(root.winfo_children()[1]).winfo_rootx() + 30, root.winfo_children()[1].winfo_rooty() + 10
    t = time.perf_counter()
    out = post("/act?json", {"actions": [{"focus": "vr computer-use check"}, {"click": img(ex, ey)}, {"type": "héllo 👋 wörld"},
                                         {"key": "ctrl+a"}, {"type": "replaced ✓"}, {"click": img(bx, by)}, {"wait": 150}]})
    result.update(json.loads(out), http_ms=round((time.perf_counter() - t) * 1000))
    root.after(0, root.quit)


threading.Thread(target=drive, daemon=True).start()
root.mainloop()
text, n = entry.get(), len(clicks)
root.destroy()
desktop._set_cursor(*before_cursor)
ctypes.windll.user32.SetForegroundWindow(before_fg)
ok = text == "replaced ✓" and n == 1 and result.get("done") == result.get("of")
print(json.dumps({"ok": ok, "entry": text, "button_clicks": n, "batch": {k: result.get(k) for k in ("done", "of", "stopped", "ms", "http_ms")}},
                 ensure_ascii=False))
sys.exit(0 if ok else 1)
