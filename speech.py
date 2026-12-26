"""Text rules between the talker and the ear: what gets spoken, what a backchannel is, what mutes.

    python speech.py --selftest
"""
from __future__ import annotations

import re

SCREEN_OPEN, SCREEN_CLOSE = "[[screen]]", "[[/screen]]"
FENCE = "```"
URL = re.compile(r"https?://[^\s<>`]+")
SCREEN_LABEL = "-# on screen"  # above each [[screen]] block in Discord: small grey text there (subtext markdown)
SENT_END = re.compile(r"[.!?]+[\"')\]]*(?=\s)|\n")
BACKCHANNEL = {"yeah", "yes", "yep", "yup", "mhm", "mhmm", "mm-hm", "mm-hmm", "mm", "mmm", "hm", "hmm", "uh-huh", "uh", "um", "right", "ok", "okay",
               "sure", "cool", "nice", "got", "it", "i", "see", "true", "totally", "wow", "oh", "ah", "huh", "gotcha"}
MUTE = re.compile(r"\b(stop|pause) listening\b", re.I)
FIRST_CLAUSE = 24  # the first sentence of a reply may be cut at the first comma past this many characters
# A short first sentence goes out when its last word ends, without waiting for the next streamed piece (about 0.5 s
# in live runs): up to 8 words ending on a letter, with no digits, paths or code that a period could be the middle of.
SHORT_FIRST = re.compile(r"[^`\d\\/\[\]]{0,60}[A-Za-z][.!?]")
# His turn ends mid-thought ("..., um, and"): Flux still calls it a turn after about a second of quiet.
HOLD_ALWAYS = {"and", "but", "or", "um", "uh", "uhm", "umm", "er", "erm", "because", "cause", "the", "an", "if", "whether"}
HOLD_BARE = HOLD_ALWAYS | {"so", "like", "then", "a", "to", "with", "for", "of", "about", "that", "my", "your", "is", "was"}  # only without a period


def words(text: str) -> list[str]:
    return re.findall(r"[a-z]+(?:-[a-z]+)*", text.lower())


def is_backchannel(text: str) -> bool:
    """A short listener noise that should not stop playback: at most 3 words, all from the backchannel set."""
    w = words(text)
    return 0 < len(w) <= 3 and all(x in BACKCHANNEL for x in w)


# The router's own "stop listening" (Hunter, 2026-12-17: "it'd be nice if ... you could, like, know when to stop
# listening automatically"): a reply that ends with this goes back to waiting for the wake word once it has played.
# Never spoken, shown or posted.
SLEEP_MARK = "[[sleep]]"


def wants_sleep(text: str) -> bool:
    return SLEEP_MARK in (text or "")


def is_silent(text: str) -> bool:
    """The model's (or the echo's) choice to say nothing, as claudius does on Discord."""
    return text.replace(SLEEP_MARK, "").strip().strip(".").upper() == "SILENT"


def is_mute(text: str) -> bool:
    return bool(MUTE.search(text)) and len(words(text)) <= 5


# While the router works (tool calls), talking doesn't interrupt it: his words reach it at the next tool boundary and it
# decides. Only these, at the start of what he says, stop the work outright (Hunter, 2026-09-29).
STOP = re.compile(r"^\W*(?:no\W+)?(?:stop|cancel|abort|hold on|hang on|never ?mind|wait\W+wait)\b", re.I)


YES = re.compile(r"^\W*(?:yes|yeah|yep|yup|sure|ok(?:ay)?|do it|go ahead|go for it|allow(?:ed)?|approved?|fine|"
                 r"please do|sounds good|of course|absolutely|definitely)\b", re.I)


def is_yes(text: str) -> bool:
    """A yes to a permission question: it starts with one, and nothing after it walks it back."""
    return bool(YES.search(text or "")) and not re.search(r"\b(but|no|don't|wait|not)\b", text, re.I)


def is_stop(text: str) -> bool:
    return bool(STOP.search(text or "")) and not is_mute(text)


def unfinished(text: str) -> bool:
    """His words stop on a filler or a conjunction ("..., um, and", "Okay. So"): wait for the rest before answering."""
    t, w = text.strip(), words(text)
    if not w or t.endswith("?"):
        return False
    return w[-1] in HOLD_ALWAYS or (w[-1] in HOLD_BARE and not re.search(r"[.!]$", t))


def join_turn(a: str, b: str) -> str:
    """Two pieces of one turn across a pause: "..., um, and" + "Whether it ..." -> "..., um, and whether it ..."."""
    a, b = a.strip(), b.strip()
    if not a or not b:
        return a or b
    if not re.search(r"[.!?]$", a) and re.match(r"[A-Z][a-z]", b) and not re.match(r"I\b|I'", b):
        b = b[0].lower() + b[1:]
    return f"{a} {b}"


def clean(s: str) -> str:
    """Markdown and machine strings out, so the voice reads prose."""
    s = re.sub(r"https?://\S+", "", s)
    s = re.sub(r"`[^`]*`", lambda m: m.group(0).strip("`") if len(m.group(0)) < 30 and "\\" not in m.group(0) and "/" not in m.group(0) else "", s)
    s = re.sub(r"\b[A-Za-z]:[\\/]\S+|(?<!\w)(?:\.{0,2}/)?(?:[\w.-]+/){2,}[\w.-]*", "", s)  # paths
    s = re.sub(r"[*_#>|`]+", " ", s)
    s = re.sub(r"^\s*[-+•]\s+", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s if re.search(r"[A-Za-z0-9]", s) else ""


class SpeechFilter:
    """Feed streamed text; get back speakable sentences as soon as each one closes.

    Skips [[screen]] blocks, fenced code and table lines. Holds back a tail that might be the start of a marker.
    The first sentence of a reply may be cut early at a comma so speech starts sooner."""

    def __init__(self):
        self.buf = ""        # raw text not yet classified
        self.say = ""        # speakable text not yet emitted
        self.mode = None     # None, "screen", "code", "table"
        self.bol = True      # buf[0] starts a line
        self.emitted = 0

    def feed(self, text: str) -> list[str]:
        self.buf = (self.buf + text).replace(SLEEP_MARK, "")  # a marker split across pieces is held back below until whole
        self._classify(final=False)
        return self._sentences(final=False)

    def flush(self) -> list[str]:
        self._classify(final=True)
        return self._sentences(final=True)

    def _classify(self, final: bool):
        while self.buf:
            if self.mode == "screen":
                i = self.buf.find(SCREEN_CLOSE)
                if i < 0:
                    self.buf = self.buf[-len(SCREEN_CLOSE):] if not final else ""
                    return
                self.buf, self.mode = self.buf[i + len(SCREEN_CLOSE):], None
            elif self.mode == "code":
                i = self.buf.find(FENCE)
                if i < 0:
                    self.buf = self.buf[-len(FENCE):] if not final else ""
                    return
                self.buf, self.mode = self.buf[i + len(FENCE):], None
            elif self.mode == "table":
                i = self.buf.find("\n")
                if i < 0:
                    if final:
                        self.buf = ""
                    return
                self.buf, self.mode = self.buf[i + 1:], None
            else:
                starts = [(self.buf.find(SCREEN_OPEN), "screen", len(SCREEN_OPEN)), (self.buf.find(FENCE), "code", len(FENCE))]
                if self.bol and re.match(r"[ \t]*\|", self.buf):
                    starts.append((0, "table", 0))
                elif t := re.search(r"\n[ \t]*\|", self.buf):
                    starts.append((t.start() + 1, "table", 0))
                starts = [s for s in starts if s[0] >= 0]
                if starts:
                    i, mode, n = min(starts)
                    self._take(i)
                    self.buf, self.mode = self.buf[n:], mode
                    self.bol = mode == "table"  # a skipped table line ends at a newline
                    continue
                if final:
                    self._take(len(self.buf))
                    return
                # hold back anything that could be the start of a marker
                hold = 0
                for mk in (SCREEN_OPEN, FENCE, SLEEP_MARK):
                    for k in range(min(len(mk) - 1, len(self.buf)), 0, -1):
                        if self.buf.endswith(mk[:k]):
                            hold = max(hold, k)
                            break
                if self.buf.endswith("\n"):
                    hold = max(hold, 1)  # a table line may follow
                self._take(len(self.buf) - hold)
                return

    def _take(self, n: int):
        """Move buf[:n] to the speakable text."""
        if n > 0:
            self.say += self.buf[:n]
            self.bol = self.buf[n - 1] == "\n"
            self.buf = self.buf[n:]

    def _sentences(self, final: bool) -> list[str]:
        out = []
        while True:
            m = SENT_END.search(self.say)
            end = m.end() if m else None
            if end is None and self.emitted == 0 and not final and SHORT_FIRST.fullmatch(self.say.strip()) and len(words(self.say)) <= 8:
                end = len(self.say)
            if end is None and self.emitted == 0:
                c = re.search(r"[,;:\u2014]\s", self.say[FIRST_CLAUSE:])
                if c:
                    end = FIRST_CLAUSE + c.start() + 1
            if end is None:
                break
            piece, self.say = self.say[:end], self.say[end:]
            s = clean(piece)
            if s:
                out.append(s)
                self.emitted += 1
        if final:
            s = clean(self.say)
            self.say = ""
            if s:
                out.append(s)
                self.emitted += 1
        return out


def for_discord(text: str) -> str:
    """A reply as a Discord message (Hunter, 2026-10-10: text in Discord as input, the answer back as text). There is
    no screen there, so each [[screen]] block becomes a code block under a small "on screen" label (Hunter,
    2026-10-13: "any 'on screen' things can you wrap in some sort of md identifier"), which sets it apart from the
    words that would be spoken; the router's SILENT is no message at all, and [[sleep]] is not shown."""
    text = text.replace(SLEEP_MARK, "")
    if is_silent(text):
        return ""

    def block(m):
        inner = m.group(1).strip("\n")
        if not inner.strip():
            return ""
        if FENCE in inner:  # already fenced: don't nest fences
            return f"{SCREEN_LABEL}\n{inner}"
        # Hunter, 2026-11-30: "change the on screen thing to be clickable links". Discord doesn't link a URL inside a
        # code block, so a line holding one leaves the block and goes out as plain text (in <> so no preview card);
        # the lines around it stay fenced. Discord only: the spoken side never sees a screen block.
        out, run = [], []

        def close():
            if any(x.strip() for x in run):
                out.append(f"{FENCE}\n" + "\n".join(run).strip("\n") + f"\n{FENCE}")
            run.clear()
        for line in inner.split("\n"):
            if URL.search(line):
                close()
                out.append(URL.sub(lambda u: f"<{u.group(0)}>", line.strip()))
            else:
                run.append(line)
        close()
        return f"{SCREEN_LABEL}\n" + "\n".join(out)
    return re.sub(r"\[\[screen\]\][ \t]*\n?(.*?)\n?[ \t]*\[\[/screen\]\]", block, text, flags=re.S).strip()


def discord_partial(text: str) -> str:
    """A reply still being written, as far as it is ready to show in Discord (Hunter, 2026-10-13: "messages here on
    discord stream"): up to its last finished sentence or closed block, the way for_discord would post it. A
    [[screen]] or code block that is still open waits until it closes, so half a block is never shown."""
    cut = len(text)
    i = text.rfind(SCREEN_OPEN)
    if i >= 0 and text.find(SCREEN_CLOSE, i) < 0:
        cut = i
    fences = [m.start() for m in re.finditer(FENCE, text[:cut])]
    if len(fences) % 2:
        cut = fences.pop()
    text = text[:cut]
    ends = [m.end() for m in SENT_END.finditer(text)][-1:]
    if fences:
        ends.append(fences[-1] + len(FENCE))
    if SCREEN_CLOSE in text:
        ends.append(text.rfind(SCREEN_CLOSE) + len(SCREEN_CLOSE))
    return for_discord(text[:max(ends, default=0)])


def _stream(text: str, step: int = 3) -> list[str]:
    f = SpeechFilter()
    out = []
    for i in range(0, len(text), step):
        out += f.feed(text[i:i + step])
    return out + f.flush()


def selftest() -> int:
    ok = 0
    cases = [
        ("Sure. The sweep is running.", ["Sure.", "The sweep is running."]),
        ("Done.\n\n[[screen]]\nlog/2026/x.md and a table\n[[/screen]]\nWant to go through it?", ["Done.", "Want to go through it?"]),
        ("Here it is:\n```python\nprint('hi')\n```\nThat prints hi.", ["Here it is:", "That prints hi."]),
        ("Numbers:\n| a | b |\n|---|---|\n| 1 | 2 |\nSo a wins.", ["Numbers:", "So a wins."]),
        ("It's in C:\\Users\\Its4a\\x.md now.", ["It's in now."]),
        ("**Bold** move, and `route.py` ran.", ["Bold move, and route.py ran."]),
        ("No closing punctuation", ["No closing punctuation"]),
        ("[[screen]]only screen[[/screen]]", []),
        ("My gut says yes, steering wins, maybe sixty percent.", ["My gut says yes, steering wins,", "maybe sixty percent."]),
    ]
    for text, want in cases:
        for step in (1, 3, 7, 1000):
            got = _stream(text, step)
            if got != want:
                print(f"FAIL step {step}: {text!r}\n  got  {got}\n  want {want}")
                return 1
        ok += 1
    long_first = "So the thing about rollback resampling, which you ran tonight, is that it works"
    got = _stream(long_first, 2)
    assert len(got) == 2 and got[0].endswith(","), got
    # a short first sentence goes out as soon as it ends; one a period could be the middle of waits for more
    assert SpeechFilter().feed("Fair.") == ["Fair."] and SpeechFilter().feed("At camp?") == ["At camp?"]
    for t in ["It costs 3.", "See `route.", "It's in C:\\x.", "Fair"]:
        assert SpeechFilter().feed(t) == [], t
    ok += 1
    for t, want in [("yeah", True), ("mm-hm", True), ("okay right", True), ("uh huh yeah ok", False), ("wait", False),
                    ("no stop", False), ("yeah but", False), ("", False)]:
        assert is_backchannel(t) == want, (t, want)
    ok += 1
    assert is_mute("stop listening") and is_mute("okay, pause listening please") and not is_mute("did it stop listening to the stream when I asked yesterday")
    ok += 1
    for t, want in [("Stop.", True), ("stop, that's the wrong file", True), ("Hold on", True), ("no, cancel that", True),
                    ("wait wait wait", True), ("never mind", True), ("Wait. Where's the file?", False),
                    ("Or not... no. Not animation speed.", False), ("can you stop the sweep after this", False),
                    ("stop listening", False)]:
        assert is_stop(t) == want, (t, want)
    ok += 1
    # what Flux actually returned at a pause (probe 2026-09-29): hold the first three, answer the rest
    for t, want in [("So I was thinking about the rollback experiment, um, and", True), ("Okay. So", True), ("Uh-huh. Right. And", True),
                    ("It's, like", True), ("I think so.", False), ("no", False), ("Keep", False), ("Thanks", False),
                    ("What's the status of the sweep?", False), ("And?", False), ("What's it like?", False), ("", False)]:
        assert unfinished(t) == want, (t, want)
    assert join_turn("So I was thinking about the rollback experiment, um, and", "Whether steering works.") == \
        "So I was thinking about the rollback experiment, um, and whether steering works."
    assert join_turn("Okay. So", "I think it works.") == "Okay. So I think it works." and join_turn("", "Hi.") == "Hi."
    ok += 1
    # a reply as a Discord message: screen blocks become code blocks, SILENT is nothing, fenced code isn't re-fenced
    assert for_discord("Done.\n\n[[screen]]\nlog/x.md\n| a | b |\n[[/screen]]\nWant to go through it?") == \
        "Done.\n\n-# on screen\n```\nlog/x.md\n| a | b |\n```\nWant to go through it?"
    assert for_discord("Here.\n[[screen]]\nhttp://100.1.2.3:8931/a.pdf\nlink stays up two hours\n[[/screen]]") == \
        "Here.\n-# on screen\n<http://100.1.2.3:8931/a.pdf>\n```\nlink stays up two hours\n```"
    assert for_discord("[[screen]]\ndoc: x.md\nblog https://a.b/c d\nend\n[[/screen]]") == \
        "-# on screen\n```\ndoc: x.md\n```\nblog <https://a.b/c> d\n```\nend\n```"
    assert for_discord("[[screen]]\nhttps://a.b/c\n[[/screen]]") == "-# on screen\n<https://a.b/c>"
    assert for_discord("SILENT") == "" and for_discord(" SILENT. ") == "" and for_discord("Yeah.") == "Yeah."
    assert for_discord("[[screen]]\n```py\nx = 1\n```\n[[/screen]]") == "-# on screen\n```py\nx = 1\n```" and for_discord("[[screen]]\n[[/screen]]") == ""
    ok += 1
    # the same reply while it is still being written: whole sentences and closed blocks only, each step a prefix of
    # the next, and the last step short of the whole reply only by its unfinished tail
    reply = "On it. The sweep landed, seven of nine.\n\n[[screen]]\nlog/x.md\n| a | b |\n[[/screen]]\nCode:\n```py\nx = 1.5\n```\nWant the rest"
    steps = []
    for i in range(1, len(reply) + 1):
        out = discord_partial(reply[:i])
        if not steps or out != steps[-1]:
            steps.append(out)
    assert steps[:3] == ["", "On it.", "On it. The sweep landed, seven of nine."], steps[:3]
    assert all(b.startswith(a) for a, b in zip(steps, steps[1:])), steps
    assert not any("[[" in x or x.count(FENCE) % 2 for x in steps), steps
    assert steps[3].endswith("-# on screen\n```\nlog/x.md\n| a | b |\n```") and steps[-1].endswith("```py\nx = 1.5\n```"), steps
    assert for_discord(reply).startswith(steps[-1]) and for_discord(reply).endswith("Want the rest")
    assert discord_partial("SILENT") == "" and discord_partial("SILENT.\n") == "" and discord_partial("It costs 3.5 dol") == ""
    ok += 1
    # [[sleep]] (2026-12-17): never spoken, shown or posted, whole or split across streamed pieces; SILENT with it is
    # still silence; the reply asks for sleep only when the marker is whole
    for text, want in [("Anytime. [[sleep]]", ["Anytime."]), ("Anytime.\n[[sleep]]", ["Anytime."]),
                       ("Sure, done. Night.[[sleep]]", ["Sure, done.", "Night."]), ("[[sleep]]", []),
                       ("Done.\n[[screen]]\nlog/x.md\n[[/screen]]\n[[sleep]]", ["Done."])]:
        for step in (1, 2, 3, 5, 1000):
            got = _stream(text, step)
            assert got == want, (text, step, got)
            assert wants_sleep(text)
    assert is_silent("SILENT [[sleep]]") and is_silent("SILENT.\n[[sleep]]") and not wants_sleep("[[sleep]")
    assert for_discord("Anytime. [[sleep]]") == "Anytime." and for_discord("SILENT [[sleep]]") == ""
    assert discord_partial("Anytime. [[sle") == "Anytime." and discord_partial("Anytime.\n[[sleep]]") == "Anytime."
    ok += 1
    print(f"speech selftest: {ok} of {ok} passed")
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(selftest() if "--selftest" in sys.argv else 0)
