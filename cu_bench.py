"""Measure Windows-MCP (uvx windows-mcp serve) on this machine: startup, tool list, and per-call latency of the
read-only tools plus a mouse move to where the cursor already is (nothing on his screen changes).

    uv run --with mcp python cu_bench.py
"""
import asyncio, ctypes, json, time
from ctypes import wintypes

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def cursor():
    p = wintypes.POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


async def main():
    t0 = time.perf_counter()
    params = StdioServerParameters(command="uvx", args=["windows-mcp", "serve"])
    async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
        await s.initialize()
        tools = await s.list_tools()
        print(f"startup + initialize: {time.perf_counter() - t0:.1f} s; {len(tools.tools)} tools")
        names = {t.name: t for t in tools.tools}
        print("  tools:", ", ".join(sorted(names)))
        for name in ("Move", "Click", "Type", "Shortcut", "Screenshot", "Snapshot"):
            if name in names:
                print(f"  {name} args: {list((names[name].input_schema or {}).get('properties', {}).keys())}")

        async def timed(name, args, n=3):
            ms = []
            out = None
            for _ in range(n):
                t = time.perf_counter()
                out = await s.call_tool(name, args)
                ms.append((time.perf_counter() - t) * 1000)
            kinds = [c.type for c in out.content]
            size = sum(len(getattr(c, "text", "") or "") for c in out.content)
            print(f"{name:<12} {', '.join(f'{m:.0f}' for m in ms)} ms  content={kinds} text_chars={size}")

        if "Screenshot" in names:
            await timed("Screenshot", {})
        if "Snapshot" in names:
            await timed("Snapshot", {}, n=2)
        if "Move" in names:
            x, y = cursor()
            await timed("Move", {"loc": [x, y]} if "loc" in (names["Move"].input_schema or {}).get("properties", {}) else {"x": x, "y": y})
        if "Wait" in names:
            await timed("Wait", {"duration": 0} if "duration" in (names["Wait"].input_schema or {}).get("properties", {}) else {})


asyncio.run(main())

