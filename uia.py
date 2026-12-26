"""The screen as text: a window's controls from Windows UI Automation, as an indexed table (the Windows version of
jev-ultrafast's page snapshot). fastlane.py hands it to Jev; the router can read it too (GET /elements).

    python uia.py ["part of a window title"]    print the table for that window (default: the foreground one)
"""
from __future__ import annotations

import ctypes, sys, time
from ctypes import wintypes

import uiautomation as auto

# what can be acted on (plus a little text for context)
ACTIONABLE = {"ButtonControl", "EditControl", "ComboBoxControl", "ListItemControl", "MenuItemControl", "TabItemControl",
              "HyperlinkControl", "CheckBoxControl", "RadioButtonControl", "TreeItemControl", "DataItemControl",
              "SplitButtonControl", "MenuBarControl", "SliderControl", "SpinnerControl", "DocumentControl"}
CONTEXT = {"TextControl", "HeaderItemControl", "TitleBarControl"}
ROLE = {"ButtonControl": "button", "EditControl": "textbox", "ComboBoxControl": "combobox", "ListItemControl": "listitem",
        "MenuItemControl": "menuitem", "TabItemControl": "tab", "HyperlinkControl": "link", "CheckBoxControl": "checkbox",
        "RadioButtonControl": "radio", "TreeItemControl": "treeitem", "DataItemControl": "row", "SplitButtonControl": "button",
        "MenuBarControl": "menubar", "SliderControl": "slider", "SpinnerControl": "spinner", "DocumentControl": "document",
        "TextControl": "text", "HeaderItemControl": "header", "TitleBarControl": "titlebar"}


def window(title_part: str | None = None):
    """The window to read: the foreground one, or the first visible top-level window whose title contains title_part."""
    if not title_part:
        return auto.ControlFromHandle(ctypes.windll.user32.GetForegroundWindow())
    part, near = title_part.lower(), None
    for w in auto.GetRootControl().GetChildren():
        try:
            name = (w.Name or "").lower()
            if part in name and not w.IsOffscreen:
                if name == part:  # "Settings" is the Settings app, not the first window with "settings" in its title
                    return w
                near = near or w
        except Exception:
            continue
    return near


TYPE_ID = {"ButtonControl": 50000, "CheckBoxControl": 50002, "ComboBoxControl": 50003, "EditControl": 50004,
           "HyperlinkControl": 50005, "ListItemControl": 50007, "MenuItemControl": 50011, "RadioButtonControl": 50013,
           "SliderControl": 50015, "SpinnerControl": 50016, "TabItemControl": 50019, "TextControl": 50020,
           "TreeItemControl": 50024, "DataItemControl": 50029, "DocumentControl": 50030, "SplitButtonControl": 50031,
           "HeaderItemControl": 50035, "TitleBarControl": 50037, "MenuBarControl": 50010}
NAME_OF = {v: k for k, v in TYPE_ID.items()}
P_TYPE, P_NAME, P_RECT, P_OFFSCREEN, P_ENABLED, P_VALUE = 30003, 30005, 30001, 30022, 30010, 30045
P_HAS_TOGGLE, P_TOGGLE = 30041, 30086  # a switch or checkbox's state goes in the table as its value: "on" / "off"
TOGGLE = {0: "off", 1: "on", 2: "mixed"}


def clean(name: str) -> str:
    """Drop icon-font glyphs (private-use code points: Segoe Fluent Icons and the like), which read as noise."""
    return "".join(ch for ch in name if not (0xE000 <= ord(ch) <= 0xF8FF or ord(ch) >= 0xF0000)).strip()


def elements_fast(win, max_items: int = 200) -> list[dict]:
    """The same table in one cross-process call: FindAllBuildCache with the properties cached, filtered by control type
    and on-screen at the provider (the walk costs a round trip per property per node)."""
    from uiautomation.uiautomation import _AutomationClient
    uia = _AutomationClient.instance().IUIAutomation
    cr = uia.CreateCacheRequest()
    for p in (P_TYPE, P_NAME, P_RECT, P_OFFSCREEN, P_ENABLED, P_VALUE, P_HAS_TOGGLE, P_TOGGLE):
        cr.AddProperty(p)
    types = [uia.CreatePropertyCondition(P_TYPE, t) for t in TYPE_ID.values()]
    any_type = types[0]
    for c in types[1:]:
        any_type = uia.CreateOrCondition(any_type, c)
    cond = uia.CreateAndCondition(any_type, uia.CreatePropertyCondition(P_OFFSCREEN, False))
    found = win.Element.FindAllBuildCache(4, cond, cr)  # TreeScope_Descendants
    wr = win.BoundingRectangle
    out = []
    for k in range(found.Length):
        if len(out) >= max_items:
            break
        e = found.GetElement(k)
        kind = NAME_OF.get(e.CachedControlType, "")
        rc = e.CachedBoundingRectangle
        l, t, r, b = rc.left, rc.top, rc.right, rc.bottom
        if r - l <= 2 or b - t <= 2 or r < wr.left or l > wr.right or b < wr.top or t > wr.bottom:
            continue
        name = clean(e.CachedName or "")
        if kind in CONTEXT and not name:
            continue
        value = ""
        if kind in ("EditControl", "ComboBoxControl"):
            try:
                value = clean(str(e.GetCachedPropertyValue(P_VALUE) or ""))
            except Exception:
                pass
        elif kind in ("ButtonControl", "CheckBoxControl"):
            try:
                if e.GetCachedPropertyValue(P_HAS_TOGGLE) is True:
                    value = TOGGLE.get(e.GetCachedPropertyValue(P_TOGGLE), "")
            except Exception:
                pass
        out.append({"i": len(out) + 1, "role": ROLE.get(kind, kind), "name": name[:80], "value": value[:80],
                    "rect": [l, t, r, b], "center": [(l + r) // 2, (t + b) // 2],
                    "enabled": bool(e.CachedIsEnabled), "act": kind in ACTIONABLE})
    return out


def read(win, max_items: int = 200) -> list[dict]:
    """The fast bulk query, or the walk if a provider refuses it."""
    try:
        return elements_fast(win, max_items)
    except Exception:
        return elements(win, max_items)


def elements(win, max_items: int = 200, budget_s: float = 1.2, max_depth: int = 40) -> list[dict]:
    """Visible controls in reading order: {i, role, name, value, rect (screen px), center, enabled}. Stops at max_items
    or the time budget (a deep web page can hold thousands of nodes)."""
    out, t0 = [], time.perf_counter()
    wr = win.BoundingRectangle
    try:
        for c, depth in auto.WalkControl(win, includeTop=False, maxDepth=max_depth):
            if len(out) >= max_items or time.perf_counter() - t0 > budget_s:
                break
            kind = c.ControlTypeName
            if kind not in ACTIONABLE and kind not in CONTEXT:
                continue
            r = c.BoundingRectangle
            if r.width() <= 2 or r.height() <= 2 or c.IsOffscreen:
                continue
            if r.right < wr.left or r.left > wr.right or r.bottom < wr.top or r.top > wr.bottom:
                continue
            name = (c.Name or "").strip()
            if kind in CONTEXT and not name:
                continue
            value = ""
            if kind in ("EditControl", "ComboBoxControl"):
                try:
                    value = c.GetValuePattern().Value or ""
                except Exception:
                    pass
            out.append({"i": len(out) + 1, "role": ROLE.get(kind, kind), "name": name[:80], "value": value[:80],
                        "rect": [r.left, r.top, r.right, r.bottom], "center": [(r.left + r.right) // 2, (r.top + r.bottom) // 2],
                        "enabled": bool(c.IsEnabled), "act": kind in ACTIONABLE})
    except Exception:
        pass  # a window closing mid-walk: return what we have
    return out


def table(els: list[dict]) -> str:
    """One line per control, jev-ultrafast style: [3] textbox  Search · current value."""
    lines = []
    for e in els:
        extra = f" · {e['value']}" if e["value"] else ""
        off = "" if e["enabled"] else " (disabled)"
        lines.append(f"[{e['i']}] {e['role']:<9} {e['name'] or '(no name)'}{extra}{off}")
    return "\n".join(lines)


if __name__ == "__main__":
    auto.SetGlobalSearchTimeout(1)
    t = time.perf_counter()
    w = window(sys.argv[1] if len(sys.argv) > 1 else None)
    if w is None:
        sys.exit("no such window")
    t1 = time.perf_counter()
    els = read(w)
    t2 = time.perf_counter()
    slow = elements(w)
    print(f"{w.Name!r}: fast {len(els)} controls in {(t2 - t1) * 1000:.0f} ms; walk {len(slow)} in {(time.perf_counter() - t2) * 1000:.0f} ms")
    print(table(els)[:3000])
