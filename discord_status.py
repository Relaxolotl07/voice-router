"""Keep ONE status message in a side channel of Hunter's server, edited in place (Hunter, 2026-10-22, about the backlog
loop's posts: "Do u have to share all of that info in here?" then "Can u change backlog to give updates somewhere else and
just edit the same message in another channel?").

The text comes on stdin. The channel (default #backlog) is found by name in the server that holds #general, or created
next to it. The channel and message ids live in the --state file, so the same message is edited across restarts; if the
message or channel was deleted, a new one is made and the ids are replaced. It talks to Discord's REST API as the same
bot discord_post.py uses (token and #general's id from discord_voice.py). The last line it prints says what happened.

    <venv python> discord_status.py --state C:/.../pace-discord.json [--channel backlog] < status.txt
    <venv python> discord_status.py --selftest
"""
from __future__ import annotations

import argparse, json, os, sys, urllib.error, urllib.request
from pathlib import Path

HERE = Path(__file__).parent.resolve()
sys.path.insert(0, str(HERE))
from discord_voice import TEXT_CHANNEL, TOKEN_FILE  # noqa: E402

API = "https://discord.com/api/v10"
LIMIT = 2000


def http(method: str, url: str, token: str, body: dict | None = None, timeout: float = 20) -> tuple[int, dict | list | str]:
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8") if body is not None else None, method=method, headers={
        "Authorization": f"Bot {token}", "Content-Type": "application/json",
        "User-Agent": "DiscordBot (https://github.com/Rapptz/discord.py, 2.4) voice-router discord_status"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
            status = r.status
    except urllib.error.HTTPError as e:
        raw, status = e.read().decode("utf-8", "replace"), e.code
    except Exception as e:
        return 0, f"{type(e).__name__}: {e}"
    try:
        return status, json.loads(raw) if raw else {}
    except ValueError:
        return status, raw


def fit(text: str) -> str:
    text = text.strip() or "(empty)"
    return text if len(text) <= LIMIT else text[:LIMIT - 2].rstrip() + " …"


def ensure_channel(state: dict, name: str, token: str, call=http) -> tuple[str | None, str]:
    """(channel id, how) for the named text channel in #general's server; created beside #general if missing."""
    if state.get("channel"):
        s, ch = call("GET", f"{API}/channels/{state['channel']}", token)
        if s == 200:
            return state["channel"], "kept"
    s, gen = call("GET", f"{API}/channels/{TEXT_CHANNEL}", token)
    if s != 200 or not isinstance(gen, dict):
        return None, f"cannot read #general (http {s}: {str(gen)[:160]})"
    gid = gen["guild_id"]
    s, chans = call("GET", f"{API}/guilds/{gid}/channels", token)
    if s == 200 and isinstance(chans, list):
        for c in chans:
            if c.get("type") == 0 and c.get("name") == name:
                state.update(guild=gid, channel=c["id"], message=None if state.get("channel") != c["id"] else state.get("message"))
                return c["id"], "found"
    body = {"name": name, "type": 0, "topic": "Backlog loop status (pace.py): one message, edited in place."}
    if gen.get("parent_id"):
        body["parent_id"] = gen["parent_id"]
    s, c = call("POST", f"{API}/guilds/{gid}/channels", token, body)
    if s in (200, 201) and isinstance(c, dict):
        state.update(guild=gid, channel=c["id"], message=None)
        return c["id"], "created"
    # 2026-10-22: the bot has no Manage Channels in his server (403). A public thread under #general is the fallback: its
    # own place, and edits there post nothing into #general. A real #backlog made by hand is found by name above.
    why = f"http {s}: {str(c)[:120]}"
    s, act = call("GET", f"{API}/guilds/{gid}/threads/active", token)
    for t in (act.get("threads") or []) if s == 200 and isinstance(act, dict) else []:
        if t.get("name") == name and str(t.get("parent_id")) == str(TEXT_CHANNEL):
            state.update(guild=gid, channel=t["id"], message=None if state.get("channel") != t["id"] else state.get("message"))
            return t["id"], "found thread"
    s, t = call("POST", f"{API}/channels/{TEXT_CHANNEL}/threads", token, {"name": name, "type": 11, "auto_archive_duration": 10080})
    if s not in (200, 201) or not isinstance(t, dict):
        return None, f"cannot create #{name} ({why}) nor a '{name}' thread under #general (http {s}: {str(t)[:120]})"
    state.update(guild=gid, channel=t["id"], message=None)
    return t["id"], "created thread"


def update(text: str, state: dict, name: str, token: str, call=http) -> tuple[bool, str]:
    cid, how = ensure_channel(state, name, token, call)
    if cid is None:
        return False, f"NOT UPDATED: {how}"
    body = {"content": fit(text), "allowed_mentions": {"parse": []}}
    if state.get("message"):
        s, m = call("PATCH", f"{API}/channels/{cid}/messages/{state['message']}", token, body)
        if s == 400 and isinstance(m, dict) and m.get("code") == 50083:  # the thread went quiet and archived: reopen it, edit again
            call("PATCH", f"{API}/channels/{cid}", token, {"archived": False})
            s, m = call("PATCH", f"{API}/channels/{cid}/messages/{state['message']}", token, body)
        if s == 200:
            return True, f"edited message {state['message']} in #{name}"
        if s != 404:
            return False, f"NOT UPDATED: Discord answered http {s} to the edit ({str(m)[:160]})"
    s, m = call("POST", f"{API}/channels/{cid}/messages", token, body)
    if s not in (200, 201) or not isinstance(m, dict):
        return False, f"NOT UPDATED: Discord answered http {s} to the new message ({str(m)[:160]})"
    state["message"] = m["id"]
    return True, f"posted status message {m['id']} in #{name} ({how} channel)"


def ask(text: str, token: str, call=http) -> tuple[bool, str]:
    """One question to #general (Hunter, 2026-10-26: "just ask me straight up in here"); returns the message id."""
    s, m = call("POST", f"{API}/channels/{TEXT_CHANNEL}/messages", token, {"content": fit(text), "allowed_mentions": {"parse": []}})
    return (True, m["id"]) if s in (200, 201) and isinstance(m, dict) else (False, f"NOT SENT: http {s} ({str(m)[:160]})")


def replies(qid: str, token: str, call=http) -> tuple[bool, list | str]:
    """People's messages in #general after the question: [{id, content, reply_to}], oldest first; bots left out."""
    s, ms = call("GET", f"{API}/channels/{TEXT_CHANNEL}/messages?after={qid}&limit=50", token)
    if s != 200 or not isinstance(ms, list):
        return False, f"NOT READ: http {s} ({str(ms)[:160]})"
    out = [{"id": m["id"], "content": m.get("content") or "", "reply_to": (m.get("message_reference") or {}).get("message_id")}
           for m in ms if not (m.get("author") or {}).get("bot")]
    return True, sorted(out, key=lambda m: int(m["id"]))


def selftest() -> int:
    ok, calls = 0, []

    def fake(answers):
        def call(method, url, token, body=None, timeout=20):
            calls.append((method, url.replace(API, ""), body))
            for (m, frag), ans in answers.items():
                if m == method and url.endswith(frag):
                    return ans
            return 404, {}
        return call
    gen = (200, {"id": str(TEXT_CHANNEL), "guild_id": "G", "parent_id": "P"})
    # 1. first run: no #backlog yet -> created beside #general, a message posted, both ids kept
    st = {}
    went, line = update("hi", st, "backlog", "T", fake({("GET", f"/channels/{TEXT_CHANNEL}"): gen, ("GET", "/guilds/G/channels"): (200, []),
                                                       ("POST", "/guilds/G/channels"): (201, {"id": "C"}), ("POST", "/channels/C/messages"): (200, {"id": "M"})}))
    assert went and st == {"guild": "G", "channel": "C", "message": "M"} and "created" in line, (st, line)
    assert [c for c in calls if c[0] == "POST" and c[1] == "/guilds/G/channels"][0][2]["parent_id"] == "P"
    ok += 1
    # 2. later runs edit the same message; nothing new is posted
    calls.clear()
    went, line = update("x" * 2500, st, "backlog", "T", fake({("GET", "/channels/C"): (200, {"id": "C"}), ("PATCH", "/channels/C/messages/M"): (200, {"id": "M"})}))
    assert went and line == "edited message M in #backlog" and [c[0] for c in calls] == ["GET", "PATCH"]
    assert len(calls[1][2]["content"]) <= LIMIT and calls[1][2]["allowed_mentions"] == {"parse": []}
    ok += 1
    # 3. message deleted -> a new one, id replaced; channel deleted -> found again by name (an existing #backlog is reused)
    went, _ = update("y", st, "backlog", "T", fake({("GET", "/channels/C"): (200, {}), ("PATCH", "/channels/C/messages/M"): (404, {}),
                                                   ("POST", "/channels/C/messages"): (200, {"id": "M2"})}))
    assert went and st["message"] == "M2"
    st2 = {"channel": "OLD", "message": "M"}
    went, line = update("z", st2, "backlog", "T", fake({("GET", f"/channels/{TEXT_CHANNEL}"): gen, ("GET", "/guilds/G/channels"): (200, [{"id": "B", "type": 0, "name": "backlog"}]),
                                                       ("POST", "/channels/B/messages"): (200, {"id": "M3"})}))
    assert went and st2 == {"channel": "B", "message": "M3", "guild": "G"} and "found" in line, (st2, line)
    ok += 1
    # 4. no Manage Channels: a 'backlog' thread under #general instead (an active one is reused); if that fails too, nothing is posted
    no_ch = {("GET", f"/channels/{TEXT_CHANNEL}"): gen, ("GET", "/guilds/G/channels"): (200, []),
             ("POST", "/guilds/G/channels"): (403, {"message": "Missing Permissions"})}
    st4 = {}
    went, line = update("q", st4, "backlog", "T", fake({**no_ch, ("GET", "/guilds/G/threads/active"): (200, {"threads": []}),
                                                       ("POST", f"/channels/{TEXT_CHANNEL}/threads"): (201, {"id": "TH"}),
                                                       ("POST", "/channels/TH/messages"): (200, {"id": "MT"})}))
    assert went and st4 == {"guild": "G", "channel": "TH", "message": "MT"} and "created thread" in line, (st4, line)
    st5 = {}
    went, _ = update("q", st5, "backlog", "T", fake({**no_ch, ("GET", "/guilds/G/threads/active"): (200, {"threads": [
        {"id": "TH2", "name": "backlog", "parent_id": str(TEXT_CHANNEL)}]}), ("POST", "/channels/TH2/messages"): (200, {"id": "M5"})}))
    assert went and st5["channel"] == "TH2"
    went, line = update("q", {}, "backlog", "T", fake({**no_ch, ("GET", "/guilds/G/threads/active"): (200, {"threads": []}),
                                                      ("POST", f"/channels/{TEXT_CHANNEL}/threads"): (403, {"message": "Missing Permissions"})}))
    assert not went and line.startswith("NOT UPDATED: cannot create #backlog")
    ok += 1
    # 5. an archived thread is reopened and the edit retried
    calls.clear()
    seq = iter([(400, {"code": 50083}), (200, {"id": "MT"})])
    def arch(method, url, token, body=None, timeout=20):
        calls.append((method, url.replace(API, "")))
        if method == "GET":
            return 200, {"id": "TH"}
        if method == "PATCH" and url.endswith("/messages/MT"):
            return next(seq)
        return 200, {}
    went, line = update("r", {"channel": "TH", "message": "MT"}, "backlog", "T", arch)
    assert went and ("PATCH", "/channels/TH") in calls and line == "edited message MT in #backlog", (calls, line)
    ok += 1
    # 6. ask returns the question's id; replies leaves bots out and keeps what each message replies to
    assert ask("Spend ~$8 on x? yes/no", "T", fake({("POST", f"/channels/{TEXT_CHANNEL}/messages"): (200, {"id": "Q"})})) == (True, "Q")
    got = replies("Q", "T", fake({("GET", f"/channels/{TEXT_CHANNEL}/messages?after=Q&limit=50"): (200, [
        {"id": "12", "content": "yes", "author": {"bot": False}, "message_reference": {"message_id": "Q"}},
        {"id": "11", "content": "Backlog: ...", "author": {"bot": True}}, {"id": "10", "content": "S2 no", "author": {}}])}))
    assert got == (True, [{"id": "10", "content": "S2 no", "reply_to": None}, {"id": "12", "content": "yes", "reply_to": "Q"}]), got
    ok += 1
    print(f"discord_status selftest: {ok} of {ok} passed")
    return 0


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", help="json file holding the channel and message ids")
    ap.add_argument("--channel", default="backlog")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--ask", action="store_true", help="post stdin to #general as a question; print {\"id\": ...}")
    ap.add_argument("--replies", metavar="MESSAGE_ID", help="print people's #general messages after this one, as json")
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    if a.ask or a.replies:
        token = TOKEN_FILE.read_text().strip()
        went, got = ask(sys.stdin.buffer.read().decode("utf-8", "replace"), token) if a.ask else replies(a.replies, token)
        print(json.dumps({"id": got} if a.ask and went else got if went else {"error": got}))
        return 0 if went else 1
    if not a.state:
        ap.error("--state is required")
    p = Path(a.state)
    try:
        state = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        state = {}
    text = sys.stdin.buffer.read().decode("utf-8", "replace")
    went, line = update(text, state, a.channel, TOKEN_FILE.read_text().strip())
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(state), encoding="utf-8")
    os.replace(tmp, p)
    print(line)
    return 0 if went else 1


if __name__ == "__main__":
    sys.exit(main())
