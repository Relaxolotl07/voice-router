"""What's on his screen, fast: one capture of every monitor, downscaled, saved as JPEG, path returned.

    curl -s http://127.0.0.1:8790/screen              the voice server (always on): prints the image path
    curl -s "http://127.0.0.1:8790/screen?monitor=2"  one monitor (1, 2, ...), or ?full=1 for full resolution
    python screen.py [monitor]                        the same without the server

Hunter, 2026-09-29: the router's cold PowerShell CopyFromScreen of 3640x1920 plus reading the PNG took about 5 s.
"""
from __future__ import annotations

import sys, time
from pathlib import Path

OUT = Path(r"C:\Users\Its4a\Downloads\hunter-agents\router\log\voice\screens")
CAMS = OUT.parent / "cams"  # phone photos: the bridge's /cam page (tools/phone-bridge/server.py) writes cam-*.jpg here
KEEP = 20
MAX_W = 1600


def newest_cam(folder: Path = CAMS) -> dict | None:
    """His newest phone photo (cam-*.jpg, newest by modification time): {"path", "age_s"}, or None when there is none.
    Served as GET /cam on the voice server, the way /screen serves a capture (2026-12-14)."""
    best = None
    for p in folder.glob("cam-*.jpg"):
        try:
            m = p.stat().st_mtime
        except OSError:
            continue
        if best is None or m > best[0]:
            best = (m, p)
    if best is None:
        return None
    return {"path": str(best[1]), "age_s": round(time.time() - best[0])}


def monitors() -> list[tuple[int, int, int, int]]:
    """(left, top, right, bottom) of each monitor, in virtual-desktop pixels, primary first."""
    import ctypes
    from ctypes import wintypes
    out = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
    def each(_h, _dc, rect, _):
        r = rect.contents
        out.append((r.left, r.top, r.right, r.bottom))
        return True

    ctypes.windll.user32.EnumDisplayMonitors(None, None, each, 0)
    return sorted(out, key=lambda r: (r[0] != 0 or r[1] != 0, r[0]))


def capture(monitor: str | int | None = None, full: bool = False, mark: tuple[int, int] | None = None) -> dict:
    """mark: a point in the returned image's pixels to ring in red (desktop.py: where the last click went)."""
    from PIL import ImageGrab
    t = time.perf_counter()
    mons = monitors()
    img = ImageGrab.grab(all_screens=True)
    vx, vy = min(m[0] for m in mons), min(m[1] for m in mons)
    consistent = mons == monitors() and img.size == (max(m[2] for m in mons) - vx, max(m[3] for m in mons) - vy)
    left, top = vx, vy
    if monitor not in (None, "", "all"):
        l, tp, r, b = mons[int(monitor) - 1]
        img = img.crop((l - vx, tp - vy, r - vx, b - vy))
        left, top = l, tp
    w, h = img.size
    scale = 1.0
    if not full and w > MAX_W:
        img = img.resize((MAX_W, round(h * MAX_W / w)))
        scale = w / MAX_W
    # the geometry of this very image: desktop.py maps clicks in it with this, not with whatever the layout is later
    geom = {"left": left, "top": top, "scale": scale, "monitors": [list(m) for m in mons], "consistent": consistent}
    LAST[_key(monitor, full)] = geom
    if mark is not None:
        from PIL import ImageDraw
        img = img.convert("RGB")
        x, y = mark
        d = ImageDraw.Draw(img)
        for r, wd in ((11, 3), (3, 2)):
            d.ellipse((x - r, y - r, x + r, y + r), outline=(255, 40, 40), width=wd)
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"screen-{time.strftime('%H%M%S')}-{int(time.time() * 1000) % 1000:03d}.jpg"
    img.convert("RGB").save(path, "JPEG", quality=82)
    if not path.is_file() or path.stat().st_size == 0:
        raise RuntimeError(f"screenshot was not written: {path}")
    prune(OUT, path)
    return {"path": str(path), "size": list(img.size), "source": [w, h], "monitors": len(mons), "geometry": geom,
            "ms": round((time.perf_counter() - t) * 1000)}


def prune(folder: Path, keep_file: Path, keep: int = KEEP):
    """Delete all but the newest `keep` screenshots, oldest by modification time, never keep_file. Not by name: names
    carry only the time of day, so pruning by name deleted a morning capture the moment it was written whenever the
    folder held 20 later-in-the-day ones (2026-10-01)."""
    def mtime(p):
        try:
            return p.stat().st_mtime
        except OSError:
            return 0.0
    for old in sorted((p for p in folder.glob("screen-*.jpg") if p != keep_file), key=mtime)[:-(keep - 1) or None]:
        old.unlink(missing_ok=True)


def selftest() -> int:
    import os, tempfile
    d = Path(tempfile.mkdtemp(prefix="vr-screens-"))
    now = time.time()
    for i in range(25):  # yesterday evening, names 18xxxx..23xxxx, oldest first
        p = d / f"screen-{18 + i // 5:02d}{i % 5:02d}00-000.jpg"
        p.write_bytes(b"x"); os.utime(p, (now - 86400 + i * 60,) * 2)
    new = d / "screen-153922-697.jpg"  # this morning: sorts before every one of them by name
    new.write_bytes(b"x")
    prune(d, new)
    left = sorted(p.name for p in d.glob("screen-*.jpg"))
    assert new.exists() and len(left) == KEEP, left
    assert "screen-180000-000.jpg" not in left and "screen-220400-000.jpg" in left, left  # the oldest went, the newest stayed
    for p in d.glob("*"):
        p.unlink()
    assert newest_cam(d) is None
    for i, name in enumerate(("cam-20261214-235900-000.jpg", "cam-20261215-000100-000.jpg", "cam-20261214-120000-000.jpg")):
        p = d / name
        p.write_bytes(b"x"); os.utime(p, (now - 600 + i * 60,) * 2)  # the last written is newest, whatever its name
    r = newest_cam(d)
    assert r and r["path"].endswith("cam-20261214-120000-000.jpg") and 470 <= r["age_s"] <= 490, r
    for p in d.glob("*"):
        p.unlink()
    d.rmdir()
    print("screen selftest: 2 of 2 passed")
    return 0


LAST: dict[str, dict] = {}  # space -> geometry of the latest screenshot taken in it (this process)


def _key(monitor, full) -> str:
    return f"{monitor if monitor not in (None, '', 'all') else 'all'}{':full' if full else ''}"


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(selftest())
    r = capture(sys.argv[1] if len(sys.argv) > 1 else None)
    print(r["path"])
