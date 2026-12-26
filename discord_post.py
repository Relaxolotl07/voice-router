"""Post a message into Hunter's #general from the command line, whether or not the voice server can (Hunter,
2026-10-11: "message me everything cool u find on discord", with five jobs running overnight: the server's own route,
POST /discord, only arrives with a reload, and a reload waits for every running job to finish).

It tries the server's route first (one sender, one log). If the server doesn't have the route yet, isn't running, or
says its text link is down, it posts directly through Discord's API as the same bot, split the same way. It only
sends: nothing here lets anyone talk to the router. The last line it prints says plainly whether the message went.

    <venv python> discord_post.py <<'EOF'            the message on stdin
    The sweep landed. Steering beats resampling on seven of nine seeds.
    EOF
    <venv python> discord_post.py --file note.md     or from a file
    <venv python> discord_post.py --selftest

<venv python> is C:\\Users\\Its4a\\voice-discord\\.venv\\Scripts\\python.exe (discord_voice.py's channel id, token file
and message splitting are imported from there).
"""
from __future__ import annotations

import argparse, json, sys, time, urllib.error, urllib.request
from pathlib import Path

HERE = Path(__file__).parent.resolve()
sys.path.insert(0, str(HERE))
from discord_voice import TEXT_CHANNEL, TOKEN_FILE, split_message  # noqa: E402

ROUTE = "http://127.0.0.1:8790/discord"
API = f"https://discord.com/api/v10/channels/{TEXT_CHANNEL}/messages"
MAX = 20000


def http(url: str, body: bytes, headers: dict, timeout: float) -> tuple[int, str]:
    """(status, body text); status 0 with the reason when nothing answered."""
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:
        return 0, f"{type(e).__name__}: {e}"


def via_server(text: str, post=http) -> tuple[str, str]:
    """("sent" | "failed" | "fallback", the line to print). fallback: the server couldn't have sent it, so sending it
    directly can't post it twice. An UNCONFIRMED answer is not a fallback: the message may already be there."""
    status, body = post(ROUTE, text.encode("utf-8"), {"Content-Type": "text/plain; charset=utf-8"}, 20)
    line = body.strip().splitlines()[-1] if body.strip() else ""
    if status == 200:
        return "sent", line
    if status in (0, 404, 405) or (status == 503 and "link is down" in body):
        return "fallback", line or f"http {status}"
    return "failed", line or f"NOT SENT: the voice server answered http {status}."


def direct(text: str, token: str, post=http, sleep=time.sleep) -> tuple[bool, str]:
    """Through Discord's API as the bot, piece by piece, waiting once if Discord says slow down."""
    headers = {"Authorization": f"Bot {token}", "Content-Type": "application/json",
               "User-Agent": "DiscordBot (https://github.com/Rapptz/discord.py, 2.4) voice-router discord_post"}
    parts = split_message(text)
    for n, part in enumerate(parts):
        for attempt in range(2):
            status, body = post(API, json.dumps({"content": part}).encode("utf-8"), headers, 20)
            if status == 429 and attempt == 0:
                try:
                    sleep(min(float(json.loads(body).get("retry_after", 2)) + 0.2, 30))
                except ValueError:
                    sleep(2)
                continue
            break
        if status not in (200, 201):
            went = f" after {n} of {len(parts)} part(s) went" if n else ""
            return False, f"NOT SENT: Discord answered http {status}{went} ({body[:160].strip()})."
    return True, f"posted to #general ({len(text)} characters, {len(parts)} message(s), sent directly)"


def send(text: str, post=http, token=None, sleep=time.sleep) -> tuple[bool, str]:
    text = text.strip()
    if not text:
        return False, "NOT SENT: no message. Give the text on stdin or with --file."
    if len(text) > MAX:
        return False, f"NOT SENT: {len(text)} characters is too long ({MAX} at most). Nothing was posted."
    how, line = via_server(text, post)
    if how == "sent":
        return True, line
    if how == "failed":
        return False, line
    return direct(text, token if token is not None else TOKEN_FILE.read_text().strip(), post, sleep)


def selftest() -> int:
    ok, calls = 0, []

    def fake(answers):
        it = iter(answers)

        def post(url, body, headers, timeout):
            calls.append((url, body, headers))
            return next(it)
        return post
    # 1. the server has the route and the link is up: its answer is the answer; Discord's API is not touched
    calls.clear()
    assert send("hi", fake([(200, "posted to #general (2 characters, 1 message(s))\n")]), "T") == (True, "posted to #general (2 characters, 1 message(s))")
    assert [c[0] for c in calls] == [ROUTE] and calls[0][1] == b"hi"
    ok += 1
    # 2. no route yet (404), no server (nothing answers), or its text link is down: straight to Discord, as the bot
    for first in ((404, "404: Not Found"), (0, "ConnectionRefusedError"), (503, "NOT SENT: the Discord text link is down (...)\n")):
        calls.clear()
        went, line = send("found a thing", fake([first, (200, "{}")]), "T")
        assert went and line == "posted to #general (13 characters, 1 message(s), sent directly)", line
        assert calls[1][0] == API and json.loads(calls[1][1]) == {"content": "found a thing"} and calls[1][2]["Authorization"] == "Bot T"
    ok += 1
    # 3. the server took it but couldn't confirm, or Discord refused it there: not sent again (it may already be there)
    for body in ("UNCONFIRMED: handed to the Discord bridge, but it didn't confirm within 10 s.\n", "NOT SENT: Discord refused it (Forbidden).\n"):
        calls.clear()
        went, line = send("x", fake([(502, body)]), "T")
        assert not went and line == body.strip() and len(calls) == 1
    ok += 1
    # 4. direct: long text goes as several messages; a "slow down" is waited out once; a refusal says how far it got
    calls.clear()
    slept = []
    long = "\n".join(f"row {i} " + "x" * 70 for i in range(60))
    went, line = send(long, fake([(404, "")] + [(429, '{"retry_after": 0.5}'), (200, "{}")] + [(200, "{}")] * 5), "T", slept.append)
    assert went and "sent directly" in line and slept == [0.7] and all(len(json.loads(c[1])["content"]) <= 1990 for c in calls[1:]), (line, slept)
    assert send("x", fake([(404, ""), (403, '{"message": "Missing Permissions"}')]), "T")[1].startswith("NOT SENT: Discord answered http 403")
    assert send(long, fake([(404, ""), (200, "{}"), (500, "oops")]), "T")[1].startswith("NOT SENT: Discord answered http 500 after 1 of")
    ok += 1
    # 5. nothing to send, or too much
    assert send("  \n ", fake([]), "T")[1].startswith("NOT SENT: no message") and send("y" * (MAX + 1), fake([]), "T")[1].startswith("NOT SENT:")
    ok += 1
    print(f"discord_post selftest: {ok} of {ok} passed")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", help="read the message from this file instead of stdin")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()
    if args.selftest:
        return selftest()
    text = Path(args.file).read_text(encoding="utf-8") if args.file else sys.stdin.buffer.read().decode("utf-8", "replace")
    went, line = send(text)
    print(line)
    return 0 if went else 1


if __name__ == "__main__":
    sys.exit(main())
