"""The voice router from anywhere: a Discord voice channel (Hunter, 2026-09-29: "Discord works ... I can join from
anywhere"). Runs in its own venv (C:\\Users\\Its4a\\voice-discord\\.venv: the DAVE-capable discord.py fork and
discord-ext-voice-recv, zacker150), so claudius's own discord.py is untouched. The supervisor in voice_router.py
starts it and keeps it alive.

It logs in as claudius (a second gateway session that only does voice), waits for the owner of the server to join a
voice channel there, follows him in, and becomes the voice router's page for as long as he stays: his audio goes to
the server as the mic (16 kHz frames, a steady 80 ms clock with silence between his words so Deepgram hears turns
end), and the server's speech (24 kHz) plays into the channel. The server's voice detector gates what reaches
Deepgram, same as on the desktop. When he leaves, the bot leaves and the desktop window is the page again.

Text too (Hunter, 2026-10-10: "take an input from, like, text in Discord"): what he types in #general of his own
server goes to the same router session as a turn labelled (text on Discord), and the answer is posted back there.
That runs on its own always-on link to the server (TextLink, /dtext), call or no call, and is never the page: it
carries no audio and must not take the mic or the voice from the desktop window. Only his own messages (Discord
user id), only that channel; claudius is muted there (phone-bridge/.discord-muted.json) so only one of them answers.

    C:\\Users\\Its4a\\voice-discord\\.venv\\Scripts\\python.exe discord_voice.py [--port 8790]
    ...python.exe discord_voice.py --selftest      the text rules and the text link, offline
"""
from __future__ import annotations

import argparse, asyncio, collections, json, logging, sys, threading, time
from pathlib import Path

import numpy as np
from aiohttp import ClientSession, WSMsgType
from scipy.signal import firwin, lfilter

import discord
from discord.ext import voice_recv

HERE = Path(__file__).parent.resolve()
TOKEN_FILE = HERE.parent / "phone-bridge" / ".discord-token"
LOG = Path(r"C:\Users\Its4a\Downloads\hunter-agents\router\log\voice\discord.log")
FRAME_48K = 3840          # 20 ms of 48 kHz stereo int16: what Discord plays
MIC_FRAME = 1280          # 80 ms of 16 kHz mono: what the server's mic path takes
log = logging.getLogger("discord_voice")
# This bridge is the full router: it hears the owner and can drive his machine. It follows the owner of ONLY these
# servers ("hi claudius", his own). In any other server the owner is someone else (2026-10-02):
# without this filter that owner joining a voice channel pulled the bot in and made them the router's voice.
HOME_GUILDS = {100000000000000001}
HUNTER_ID = 100000000000000002           # the only person whose typed messages become router turns
TEXT_CHANNEL = 100000000000000003       # #general in "hi claudius"
TODO_CHANNEL = 100000000000000004       # #todo there (2026-10-26: the router answers it too; claudius keeps its pinned list)
CHANNELS = {"general": TEXT_CHANNEL, "todo": TODO_CHANNEL}  # the server names them; replies go back where he typed
UPLOADS = LOG.parent / "discord-uploads"  # files he attaches, for the router to Read
DISCORD_MAX = 1990                       # Discord's message cap, with a margin
STREAM_GAP = 1.0                         # seconds between edits of a growing reply (Discord allows about five writes per 5 s)


def accept_text(guild_id, channel_id, author_id, is_bot: bool, content: str) -> bool:
    """Is this message a turn for the router? His own, in #general or #todo of his own server, and not a claudius
    command (!mute, !unmute, !new, !steward). Everyone and everywhere else is ignored without a trace."""
    return (guild_id in HOME_GUILDS and channel_id in CHANNELS.values() and author_id == HUNTER_ID and not is_bot
            and not (content or "").lstrip().startswith("!"))


def split_message(text: str, limit: int = DISCORD_MAX) -> list[str]:
    """A reply as Discord messages of at most `limit` characters, cut at line ends; a code block that spans a cut is
    closed in one message and reopened in the next, so each message renders by itself."""
    lines = []
    for line in text.split("\n"):
        while len(line) > limit - 10:
            lines.append(line[:limit - 10])
            line = line[limit - 10:]
        lines.append(line)
    parts, cur, fenced = [], "", False
    for line in lines:
        if cur and len(cur) + len(line) + 1 + (4 if fenced else 0) > limit:
            parts.append(cur.rstrip("\n") + ("\n```" if fenced else ""))
            cur = "```\n" if fenced else ""
        cur += line + "\n"
        if line.strip().startswith("```"):
            fenced = not fenced
    if cur.strip() and cur.strip() != "```":
        parts.append(cur.rstrip("\n"))
    return parts


class Down3:
    """48 kHz stereo int16 -> 16 kHz mono int16, with filter state kept across chunks (no clicks at boundaries)."""

    def __init__(self):
        self.b = firwin(63, 7200, fs=48000)
        self.zi = np.zeros(len(self.b) - 1)
        self.phase = 0

    def __call__(self, pcm: bytes) -> np.ndarray:
        x = np.frombuffer(pcm, dtype=np.int16).reshape(-1, 2).mean(axis=1)
        y, self.zi = lfilter(self.b, 1.0, x, zi=self.zi)
        out = y[self.phase::3]
        self.phase = (self.phase - len(x)) % 3
        return np.clip(out, -32768, 32767).astype(np.int16)


class Up2:
    """24 kHz mono int16 -> 48 kHz stereo int16 bytes, stateful (zero-stuff, then a low-pass with carried state)."""

    def __init__(self):
        self.b = firwin(47, 11000, fs=48000) * 2
        self.zi = np.zeros(len(self.b) - 1)

    def __call__(self, pcm: bytes) -> bytes:
        x = np.frombuffer(pcm, dtype=np.int16).astype(np.float64)
        z = np.zeros(len(x) * 2)
        z[::2] = x
        y, self.zi = lfilter(self.b, 1.0, z, zi=self.zi)
        y = np.clip(y, -32768, 32767).astype(np.int16)
        return np.repeat(y, 2).tobytes()  # both channels


def tone(notes, vol=0.12) -> bytes:
    """Soft sine notes at 48 kHz stereo, like the page's beeps."""
    out = []
    for hz, dur in notes:
        t = np.arange(int(48000 * dur)) / 48000
        env = np.minimum(1, t / 0.012) * np.exp(-t * 9)
        out.append(vol * env * np.sin(2 * np.pi * hz * t))
    y = (np.concatenate(out) * 32767).astype(np.int16)
    return np.repeat(y, 2).tobytes()


class Out(discord.AudioSource):
    """What the channel hears: 20 ms frames, each tagged with the server's sentence id (for "heard up to here")."""

    def __init__(self):
        self.q: collections.deque = collections.deque()
        self.lock = threading.Lock()
        self.rest = b""
        self.rest_id = 0
        self.played: dict[int, int] = collections.defaultdict(int)   # sentence id -> frames played
        self.total: dict[int, int] = collections.defaultdict(int)    # sentence id -> frames queued
        self.idle_since = time.monotonic()

    def push(self, cid: int, pcm48: bytes):
        with self.lock:
            if cid != self.rest_id:
                self.rest = b""
            data = self.rest + pcm48
            n = len(data) // FRAME_48K * FRAME_48K
            for i in range(0, n, FRAME_48K):
                self.q.append((cid, data[i:i + FRAME_48K]))
                self.total[cid] += 1
            self.rest, self.rest_id = data[n:], cid

    def clear(self):
        with self.lock:
            self.q.clear()
            self.rest = b""

    @property
    def busy(self) -> bool:
        return bool(self.q)

    def read(self) -> bytes:  # called by discord.py's player thread every 20 ms
        with self.lock:
            if self.q:
                cid, f = self.q.popleft()
                self.played[cid] += 1
                self.idle_since = time.monotonic()
                return f
        return b"" if time.monotonic() - self.idle_since > 0.3 else b"\0" * FRAME_48K  # a short gap, or the end

    def is_opus(self) -> bool:
        return False


class Ears(voice_recv.AudioSink):
    """His audio only (the owner), decoded by voice_recv (DAVE-decrypted) as 48 kHz stereo PCM; the reader thread
    appends, the bridge's 80 ms clock takes."""

    def __init__(self, owner_id: int):
        super().__init__()
        self.owner_id = owner_id
        self.chunks: collections.deque = collections.deque()
        self.last = 0.0

    def wants_opus(self) -> bool:
        return False

    def write(self, user, data):
        if user is not None and user.id == self.owner_id and data.pcm:
            self.chunks.append(data.pcm)
            self.last = time.monotonic()

    def cleanup(self):
        pass


class Bridge:
    """One Discord voice session <-> the voice router's page websocket."""

    def __init__(self, client: discord.Client, vc, owner_id: int, url: str):
        self.client, self.vc, self.url = client, vc, url
        self.ears = Ears(owner_id)
        self.out, self.up, self.down = Out(), Up2(), Down3()
        self.ws = None
        self.texts: dict[int, str] = {}
        self.cutoff = self.max_seen = 0
        self.playing = False
        self.alive = True
        self.buf16 = np.zeros(0, dtype=np.int16)

    async def run(self):
        self.vc.listen(self.ears)
        diag = getattr(self.vc, "get_recv_diagnostics", lambda: {})()
        log.info("listening; dave: %s", {k: diag.get(k) for k in ("dave_ready", "dave_protocol_version", "dave_epoch") if k in diag})
        await asyncio.gather(self.server_loop(), self.mic_loop(), self.play_loop())

    async def server_loop(self):
        async with ClientSession() as s:
            while self.alive:
                try:
                    async with s.ws_connect(self.url, max_msg_size=8 * 2 ** 20) as ws:
                        self.ws = ws
                        await ws.send_json({"type": "client", "kind": "discord"})
                        async for m in ws:
                            if m.type == WSMsgType.BINARY:
                                self.on_audio(m.data)
                            elif m.type == WSMsgType.TEXT:
                                await self.on_message(json.loads(m.data))
                except Exception as e:
                    log.info("server socket: %r; retrying", e)
                self.ws = None
                if self.alive:
                    await asyncio.sleep(1)  # the server is reloading or restarting

    def on_audio(self, data: bytes):
        cid = int.from_bytes(data[:4], "little")
        self.max_seen = max(self.max_seen, cid)
        if cid > self.cutoff:
            self.out.push(cid, self.up(data[4:]))

    async def on_message(self, j):
        k = j.get("type")
        if k == "hello":  # a (re)started server numbers sentences from 1 again
            self.cutoff = self.max_seen = 0
            self.texts.clear()
            await self.send({"type": "wake"})  # being in the call is the wake word
        elif k == "chunk":
            self.texts[j["id"]] = j.get("text", "")
            self.max_seen = max(self.max_seen, j["id"])
        elif k == "stop":
            heard = self.heard()
            self.out.clear()
            self.cutoff = self.max_seen
            await self.send({"type": "heard", "text": heard})
        elif k == "ack":
            self.out.push(0, tone([(1318.5, 0.07)], 0.08))
        elif k == "chime":
            self.out.push(0, tone([(659.3, 0.18), (987.8, 0.32)]))
        elif k == "limit" and j.get("state") in ("hit", "near") and not j.get("replay"):
            # out of usage (or near it): the line is also said into the call; this puts it in the channel's chat
            try:
                await self.vc.channel.send(("⛔ " if j["state"] == "hit" else "⚠️ ") + j.get("text", ""))
            except Exception as e:
                log.info("couldn't post the limit notice: %r", e)

    def heard(self) -> str:
        parts = []
        for cid in sorted(i for i in self.texts if i > self.cutoff):
            played, total = self.out.played.get(cid, 0), self.out.total.get(cid, 0)
            text = self.texts[cid]
            if total and played >= total:
                parts.append(text)
                continue
            if played:
                parts.append(text[:round(len(text) * played / max(total, 1))])
            break
        return " ".join(parts).strip()

    async def send(self, obj):
        if self.ws is not None and not self.ws.closed:
            try:
                await self.ws.send_json(obj)
            except Exception:
                pass

    async def mic_loop(self):
        """A steady 80 ms clock: his words when they're there, silence between them (Discord sends nothing while he's
        quiet, and Deepgram needs to hear the silence to end his turn). A short wait bridges packet jitter."""
        next_t = time.monotonic()
        while self.alive:
            next_t += 0.08
            while self.ears.chunks:
                self.buf16 = np.concatenate([self.buf16, self.down(self.ears.chunks.popleft())])
            quiet = time.monotonic() - self.ears.last > 0.2
            if len(self.buf16) >= MIC_FRAME:
                frame, self.buf16 = self.buf16[:MIC_FRAME], self.buf16[MIC_FRAME:]
            elif quiet:
                frame = np.concatenate([self.buf16, np.zeros(MIC_FRAME - len(self.buf16), np.int16)])
                self.buf16 = np.zeros(0, dtype=np.int16)
            else:
                frame = None  # mid-speech underrun: wait a tick for the next packets
            if frame is not None and self.ws is not None and not self.ws.closed:
                try:
                    await self.ws.send_bytes(frame.tobytes())
                except Exception:
                    pass
            await asyncio.sleep(max(0.0, next_t - time.monotonic()))

    async def play_loop(self):
        while self.alive:
            if self.out.busy and self.vc.is_connected() and not self.vc.is_playing():
                self.vc.play(self.out)
            on = self.out.busy or self.vc.is_playing()
            if on != self.playing:
                self.playing = on
                if not on:
                    log.info("played into the call: %d frames so far (%.1f s)", sum(self.out.played.values()),
                             sum(self.out.played.values()) * 0.02)
                await self.send({"type": "playing", "on": on})
            await asyncio.sleep(0.05)

    async def stop(self):
        self.alive = False
        if self.ws is not None and not self.ws.closed:
            await self.ws.close()


class TextLink:
    """#general <-> the router session, as text. One socket to the server's /dtext for as long as this process runs,
    reconnecting while the server reloads; it is not a page and carries no audio.

    Replies stream (Hunter, 2026-10-13: "messages here on discord stream and its just like the voice verison"): the
    server sends the message so far each time a sentence is finished ({"type": "stream", "key", "text", "done"}), and
    one Discord message per key is posted and then edited to match, at most once every STREAM_GAP seconds."""

    def __init__(self, client, url: str):
        self.client, self.url = client, url
        self.ws = None
        self.said_down = False
        self.live: dict[str, dict] = {}   # key -> a reply still growing: what it should read, and its messages so far
        self.gap = STREAM_GAP
        self.server_channels: set = set()  # channels the server said it answers in (its hello); #general always

    @property
    def up(self) -> bool:
        return self.ws is not None and not self.ws.closed

    async def run(self):
        async with ClientSession() as s:
            while True:
                try:
                    async with s.ws_connect(self.url, heartbeat=20) as ws:
                        self.ws, self.said_down = ws, False
                        log.info("text link up")
                        await ws.send_json({"type": "hello", "stream": True})  # a server that knows how sends replies as they grow
                        async for m in ws:
                            if m.type == WSMsgType.TEXT:
                                j = json.loads(m.data)
                                where = str(j.get("channel") or "general")
                                if j.get("type") == "hello":
                                    self.server_channels = set(j.get("channels") or [])
                                elif j.get("type") == "stream" and j.get("key"):
                                    self.stream(str(j["key"]), str(j.get("text") or ""), bool(j.get("done")), where)
                                elif j.get("type") == "post" and j.get("text"):
                                    result = await self.post(str(j["text"]), where)
                                    if j.get("id") is not None:  # the router's own message (POST /discord): it waits
                                        await ws.send_json({"type": "posted", "id": j["id"], **result})  # to hear it went
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    if not self.said_down:  # once per outage, not every retry
                        log.info("text link down (%r); retrying", e)
                if self.ws is not None and not self.said_down:
                    log.info("text link down; retrying")
                self.ws, self.said_down, self.server_channels = None, True, set()
                await asyncio.sleep(3)  # the server is reloading or not running

    async def channel(self, name: str = "general"):
        cid = CHANNELS.get(name, TEXT_CHANNEL)
        return self.client.get_channel(cid) or await self.client.fetch_channel(cid)

    async def post(self, text: str, where: str = "general") -> dict:
        """{"ok": True, "parts": n} once Discord has taken every piece, else {"ok": False, "error": why}."""
        n = 0
        try:
            ch = await self.channel(where)
            for part in split_message(text):
                await ch.send(part)
                n += 1
            return {"ok": True, "parts": n}
        except Exception as e:
            log.info("couldn't post to the text channel: %r", e)
            return {"ok": False, "error": f"{type(e).__name__}: {e}"[:200] + (f" after {n} part(s) went" if n else "")}

    def stream(self, key: str, text: str, done: bool, where: str = "general"):
        """The newest text of a growing reply. Only the latest counts: what arrives between two edits is one edit."""
        st = self.live.get(key)
        if st is None:
            st = self.live[key] = {"want": text, "done": done, "msgs": [], "texts": [], "evt": asyncio.Event(), "where": where}
            asyncio.create_task(self.pump(key, st))
        st["want"], st["done"] = text, done
        st["evt"].set()

    async def pump(self, key: str, st: dict):
        try:
            while True:
                await asyncio.wait_for(st["evt"].wait(), 600)  # a server that died mid-reply never says done
                st["evt"].clear()
                want, done = st["want"], st["done"]
                try:
                    await self.show(st, want)
                except Exception as e:
                    log.info("couldn't update a streamed reply: %r", e)
                if done:
                    log.info("streamed a reply: %d characters in %d message(s)", len(want), len(st["msgs"]))
                    return
                await asyncio.sleep(self.gap)
        except asyncio.TimeoutError:
            pass
        finally:
            self.live.pop(key, None)

    async def show(self, st: dict, text: str):
        """Make the reply's Discord messages read `text`: edit the ones that changed, post what runs past the last."""
        ch = None
        for i, part in enumerate(split_message(text)):
            if i < len(st["msgs"]):
                if st["texts"][i] != part:
                    await st["msgs"][i].edit(content=part)
                    st["texts"][i] = part
            else:
                ch = ch or await self.channel(st.get("where", "general"))
                st["msgs"].append(await ch.send(part))
                st["texts"].append(part)

    async def text_of(self, msg) -> str:
        """His words, plus a marker for each attachment saved where the router can Read it (images are viewable)."""
        parts = [msg.content] if msg.content else []
        for a in msg.attachments:
            safe = "".join(c if c.isalnum() or c in "._-" else "-" for c in a.filename)[:80]
            path = UPLOADS / f"{time.strftime('%Y-%m-%d')}-{a.id}-{safe}"
            try:
                UPLOADS.mkdir(parents=True, exist_ok=True)
                await a.save(path)
                parts.append(f"[attachment saved to {path}: Read it; images are viewable]")
            except Exception as e:
                log.info("attachment save failed: %r", e)
                parts.append(f"[attachment {a.filename} failed to download]")
        return "\n".join(parts)

    async def from_him(self, msg):
        text = await self.text_of(msg)
        if not text.strip():
            return
        if not self.up:
            await msg.channel.send("The voice router isn't running right now, so that didn't reach it.")
            return
        where = "todo" if getattr(msg.channel, "id", None) == TODO_CHANNEL else "general"
        if where not in self.server_channels and where != "general":  # a server from before #todo would answer in #general
            await msg.channel.send("The voice router takes #todo once its update loads (it reloads when it's idle). "
                                   "That didn't reach it; send it again in a few minutes, or in #general.")
            return
        try:
            await self.ws.send_json({"type": "text", "text": text, **({"channel": where} if where != "general" else {})})
        except Exception as e:
            log.info("couldn't forward a text: %r", e)
            await msg.channel.send("That didn't reach the voice router. Try again in a moment.")
            return
        try:
            await msg.channel.typing()  # "claudius is typing" until the answer lands (about 10 s per trigger)
        except Exception:
            pass


def selftest() -> int:
    ok = 0
    G, C, H = 100000000000000001, TEXT_CHANNEL, HUNTER_ID
    # 1. whose text counts: his, in #general of his own server, not a claudius command; nothing else
    assert accept_text(G, C, H, False, "what's the status") and accept_text(G, C, H, False, "")  # an attachment alone
    assert accept_text(G, TODO_CHANNEL, H, False, "add milk") and not accept_text(G, TODO_CHANNEL, 100000000000000005, False, "hi")
    for g, c, a, bot, text in [(100000000000000006, C, H, False, "hi"),          # another person's server
                               (100000000000000006, 100000000000000007, H, False, "hi"),
                               (G, 100000000000000008, H, False, "hi"),          # the voice channel's chat
                               (G, C, 100000000000000005, False, "hi"),           # someone else in his channel
                               (G, C, H, True, "hi"),                             # a bot (claudius posts as one)
                               (None, C, H, False, "hi"),                         # a direct message
                               (G, C, H, False, "!unmute"), (G, C, H, False, "  !steward what happened")]:
        assert not accept_text(g, c, a, bot, text), (g, c, a, bot, text)
    ok += 1
    # 2. long replies: every piece fits, nothing is lost, and a code block cut in two renders in both pieces
    assert split_message("short") == ["short"] and split_message("") == []
    body = "Intro line.\n```\n" + "\n".join(f"row {i} " + "x" * 60 for i in range(80)) + "\n```\nDone."
    parts = split_message(body)
    assert len(parts) >= 3 and all(len(p) <= DISCORD_MAX for p in parts), [len(p) for p in parts]
    assert all(p.count("```") % 2 == 0 for p in parts), [p.count("```") for p in parts]
    assert "row 0 " in parts[0] and "row 79 " in parts[-1] and parts[-1].endswith("Done.")
    assert sum(p.count("row ") for p in parts) == 80
    assert all(len(p) <= DISCORD_MAX for p in split_message("y" * 5000)) and "".join(split_message("y" * 5000)) == "y" * 5000
    ok += 1

    # 3. the text link against a local server speaking the /dtext protocol: his message goes up, the answer is posted;
    #    with the server gone he is told so instead of silence, and the link comes back by itself
    async def link_test():
        from aiohttp import web
        got, acks, hellos = [], [], []

        async def handler(request):
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            async for m in ws:
                j = json.loads(m.data)
                if j.get("type") == "posted":
                    acks.append(j)
                    continue
                if j.get("type") == "hello":
                    hellos.append(j)
                    continue
                got.append(j)
                await ws.send_json({"type": "post", "text": "re: " + j["text"]})               # an answer: no id, no ack
                await ws.send_json({"type": "post", "text": "by itself", "id": 7})             # the router's own message
                await ws.send_json({"type": "post", "text": "to a channel that's gone", "id": 8})
                await ws.send_json({"type": "stream", "key": "k0", "text": "Streamed.", "done": True})
            return ws

        async def serve(port=0):
            app = web.Application()
            app.router.add_get("/dtext", handler)
            runner = web.AppRunner(app)
            await runner.setup()
            site = web.TCPSite(runner, "127.0.0.1", port)
            await site.start()
            return runner, site._server.sockets[0].getsockname()[1]

        class M:
            def __init__(self, t):
                self.content = t

            async def edit(self, content):
                self.content = content
                Ch.edits += 1

        class Ch:
            sent: list = []
            msgs: list = []
            edits = 0

            async def send(self, t):
                if "gone" in t:
                    raise RuntimeError("404 Unknown Channel")
                Ch.sent.append(t)
                Ch.msgs.append(M(t))
                return Ch.msgs[-1]

            async def typing(self):
                pass

        class Cl:
            def get_channel(self, cid):
                return Ch() if cid == TEXT_CHANNEL else None

        class Msg:
            content, attachments, channel = "hello from discord", [], Ch()

        runner, port = await serve()
        link = TextLink(Cl(), f"ws://127.0.0.1:{port}/dtext")
        task = asyncio.create_task(link.run())
        for _ in range(50):
            if link.up:
                break
            await asyncio.sleep(0.05)
        assert link.up
        await link.from_him(Msg())
        await asyncio.sleep(0.4)
        assert got == [{"type": "text", "text": "hello from discord"}] and hellos == [{"type": "hello", "stream": True}], (got, hellos)
        assert Ch.sent == ["re: hello from discord", "by itself", "Streamed."] and not link.live, Ch.sent  # a stream over the wire
        # the router's own messages are confirmed, one way or the other; an answer to his text is not
        assert acks == [{"type": "posted", "id": 7, "ok": True, "parts": 1},
                        {"type": "posted", "id": 8, "ok": False, "error": "RuntimeError: 404 Unknown Channel"}], acks
        # a reply that grows: one message, edited as sentences arrive; what arrives between two edits is one edit; a
        # reply past Discord's limit runs on into a second message and loses nothing
        link.gap, n = 0.15, len(Ch.msgs)
        whole = "One. Two. Three.\n-# on screen\n```\nlog/x.md\n```"
        link.stream("k1", "One.", False)
        await asyncio.sleep(0.05)
        assert [m.content for m in Ch.msgs[n:]] == ["One."]
        link.stream("k1", "One. Two.", False); link.stream("k1", "One. Two. Three.", False)
        await asyncio.sleep(0.2)
        assert [m.content for m in Ch.msgs[n:]] == ["One. Two. Three."] and Ch.edits == 1, (Ch.msgs[n:], Ch.edits)
        link.stream("k1", whole, False); link.stream("k1", whole, True)
        await asyncio.sleep(0.3)
        assert [m.content for m in Ch.msgs[n:]] == [whole] and Ch.edits == 2 and not link.live, (Ch.edits, link.live)
        body = "\n".join(f"row {i} " + "x" * 60 for i in range(40))
        link.stream("k2", body[:1500], False)
        await asyncio.sleep(0.05)
        link.stream("k2", body, True)
        await asyncio.sleep(0.3)
        tail = [m.content for m in Ch.msgs[n + 1:]]
        assert len(tail) == 2 and all(len(t) <= DISCORD_MAX for t in tail) and "\n".join(tail) == body and not link.live, tail
        await runner.cleanup()
        for _ in range(60):
            if not link.up:
                break
            await asyncio.sleep(0.05)
        assert not link.up
        await link.from_him(Msg())
        assert Ch.sent[-1].startswith("The voice router isn't running") and len(got) == 1
        runner, _ = await serve(port)
        for _ in range(120):
            if link.up:
                break
            await asyncio.sleep(0.05)
        assert link.up  # back by itself within a few seconds
        task.cancel()
        await runner.cleanup()
    asyncio.run(link_test())

    # 4. #todo (2026-10-26): his text there goes up tagged "todo" once the server has said it answers there (until
    #    then he is told to wait, and nothing goes up); replies the server marks "todo" land in #todo, others in #general
    async def todo_test():
        class TCh:
            def __init__(self, cid):
                self.id, self.sent = cid, []

            async def send(self, t):
                self.sent.append(t)
                return types.SimpleNamespace(edit=self.edit)

            async def edit(self, content):
                self.sent.append(("edit", content))

            async def typing(self):
                pass
        chans = {TEXT_CHANNEL: TCh(TEXT_CHANNEL), TODO_CHANNEL: TCh(TODO_CHANNEL)}

        class Cl:
            def get_channel(self, cid):
                return chans.get(cid)

        class WS:
            closed, out = False, []

            async def send_json(self, o):
                WS.out.append(o)
        link = TextLink(Cl(), "ws://unused")
        link.ws, link.gap = WS(), 0.01
        msg = types.SimpleNamespace(content="add: call the dentist", attachments=[], channel=chans[TODO_CHANNEL])
        await link.from_him(msg)
        assert WS.out == [] and chans[TODO_CHANNEL].sent[-1].startswith("The voice router takes #todo once"), chans[TODO_CHANNEL].sent
        link.server_channels = {"general", "todo"}
        await link.from_him(msg)
        assert WS.out == [{"type": "text", "text": "add: call the dentist", "channel": "todo"}], WS.out
        await link.from_him(types.SimpleNamespace(content="hi", attachments=[], channel=chans[TEXT_CHANNEL]))
        assert WS.out[-1] == {"type": "text", "text": "hi"}
        n_todo, n_gen = len(chans[TODO_CHANNEL].sent), len(chans[TEXT_CHANNEL].sent)
        assert (await link.post("Added.", "todo"))["ok"] and chans[TODO_CHANNEL].sent[-1] == "Added."
        link.stream("k-todo", "Adding it.", True, "todo")
        link.stream("k-gen", "A job landed.", True)
        await asyncio.sleep(0.1)
        assert chans[TODO_CHANNEL].sent[n_todo:] == ["Added.", "Adding it."] and chans[TEXT_CHANNEL].sent[n_gen:] == ["A job landed."], \
            (chans[TODO_CHANNEL].sent, chans[TEXT_CHANNEL].sent)
    import types
    asyncio.run(todo_test())
    ok += 1
    ok += 1
    print(f"discord_voice selftest: {ok} of {ok} passed")
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8790)
    ap.add_argument("--join-now", type=int, help="(testing) join this voice channel id at once, without waiting for him")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()
    if args.selftest:
        sys.exit(selftest())
    LOG.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s",
                        handlers=[logging.FileHandler(LOG, encoding="utf-8")] + ([logging.StreamHandler()] if sys.stdout else []))
    url = f"ws://127.0.0.1:{args.port}/ws"
    intents = discord.Intents.default()  # guilds + voice states
    intents.message_content = True       # ... and what he types in #general (the same intent claudius already uses)
    client = discord.Client(intents=intents)
    state = {"bridge": None, "task": None, "text": None}

    async def join(channel):
        if state["bridge"] is not None:
            if state["bridge"].vc.channel.id == channel.id:
                return
            await leave()
        vc = await channel.connect(cls=voice_recv.VoiceRecvClient, self_deaf=False)
        b = Bridge(client, vc, channel.guild.owner_id, url)
        state["bridge"], state["task"] = b, asyncio.create_task(b.run())
        log.info("joined %s", channel.name)

    async def leave():
        b, state["bridge"] = state["bridge"], None
        if b is None:
            return
        await b.stop()
        if state["task"]:
            state["task"].cancel()
        try:
            b.vc.stop_listening()
        except Exception:
            pass
        await b.vc.disconnect(force=True)
        log.info("left")

    @client.event
    async def on_ready():
        log.info("logged in as %s", client.user)
        if state["text"] is None:  # on_ready fires again after a reconnect: one link for the life of the process
            state["text"] = TextLink(client, f"ws://127.0.0.1:{args.port}/dtext")
            asyncio.create_task(state["text"].run())
        if args.join_now:
            await join(client.get_channel(args.join_now))
            return
        for g in client.guilds:
            if g.id not in HOME_GUILDS:
                continue
            owner = g.get_member(g.owner_id) or await g.fetch_member(g.owner_id)
            if owner and owner.voice and owner.voice.channel:
                await join(owner.voice.channel)

    @client.event
    async def on_voice_state_update(member, before, after):
        if member.guild.id not in HOME_GUILDS or member.id != member.guild.owner_id:
            return
        if after.channel is not None and (before.channel is None or before.channel.id != after.channel.id):
            await join(after.channel)
        elif after.channel is None and before.channel is not None:
            await leave()

    @client.event
    async def on_message(msg):
        if state["text"] is None or not accept_text(getattr(msg.guild, "id", None), msg.channel.id, msg.author.id,
                                                    bool(msg.author.bot), msg.content or ""):
            return
        try:
            await state["text"].from_him(msg)
        except Exception as e:
            log.info("text turn failed: %r", e)

    client.run(TOKEN_FILE.read_text().strip(), log_handler=None)


if __name__ == "__main__":
    main()
