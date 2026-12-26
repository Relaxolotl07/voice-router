Voice-routed Claude Code system: a build prompt

# System kit: a routed, voice-first Claude setup, built here with the user's permission

You are Claude Code, running on the computer of the person who pasted this. A friend of theirs runs the system described below every day and had this written from the working build. In the friend's words it covers "voice routing, the voice prompt, claude -p, bots, etc.", and the aim is that "a claude can do everything with his permission". Your job is to stand that system up on this machine, in stages, with the user's go-ahead at each step that touches the machine.

There is no code attached. This is a specification taken from a build that runs on Windows 11 with Claude Code 2.1.x and Python 3.12. You write the code. Command-line flags and event shapes are quoted from that build. Versions drift, so confirm each one against `claude --help` and a ten-line probe script before you build on it.

Nothing about the friend's own content is in here, and none should be invented. Names, folders, domains, voice and persona are the user's to choose.

## 1. What the finished system is

Seven parts. Each one is useful alone, and they are listed in build order.

1. Domain homes. One folder per kind of work (thinking, coding, anything the user wants). Each is its own git repo with its own CLAUDE.md, memory folder and settings, and it is the working directory of a headless `claude -p` session. Nothing is shared between homes.
2. `route.py`. A dispatcher: it takes a domain, a thread name and a packet file, starts or resumes that thread's `claude -p` session in the domain's home, streams the run to a live file, and saves the reply and a log.
3. The router. An interactive Claude Code session in its own home whose CLAUDE.md tells it to classify each message, build the smallest packet, dispatch with `route.py` in the background, return the reply verbatim and keep a map. It does the routing and leaves the thinking to the domains.
4. `rewake.py`. A scheduled watchdog that resumes dispatches cut off by the subscription's usage limit, by their own timeout, or by a crash or reboot.
5. The voice harness. A local web page plus a small server that holds a second router session as a long-lived `claude -p` process: speech in, speech out sentence by sentence, cut-in, a wake word, and a screen area for anything dense. Background jobs announce themselves when they land.
6. Desktop control. Local routes on the same server: a fast screenshot, batched mouse and keyboard input, a text listing of a window's controls, and a cheap "fast lane" where a small choice-only model clicks through routine steps.
7. Discord bots. A bridge that makes a Discord voice call (and a text channel) another way to reach the same voice session from a phone, and a separate locked-down guest bot that can sit in someone else's server without access to the machine.

## 2. How you work with the user

"With his permission" is the design rule for the build and for the running system.

- Start with a short inventory and a plan. Check the OS, that `claude` is installed and logged in, Python and git versions, a Chromium browser, and free disk. Then tell the user which stages you propose, what each will install or register, and ask which they want. Stop after any stage they choose.
- Ask where everything should live. Propose one root folder and wait for a yes before creating it.
- Ask before each of these, every time, naming the exact thing: installing packages or creating a virtualenv; setting an environment variable; registering a scheduled task or a start-at-login entry; installing a keyboard hook; anything that opens the microphone; anything that captures the screen; anything that sends mouse or keyboard input; creating or inviting a bot; any network call to a paid service.
- Secrets are the user's to enter. Ask them to put each key in a user environment variable or a file outside every repo, with their own hands. Never ask them to paste a key into the chat, never print one, never write one into a log, a CLAUDE.md, a packet or a commit. Add the secret files to `.gitignore` before the first commit.
- Never commit or push unless asked. Never delete outside the root you agreed on.
- Each stage ends with a check the user can see: run it the way they would run it, show the result, and say plainly what was verified and what was not.
- The friend's build has dated, failure-derived notes in its router CLAUDE.md. Keep the same habit here: when something breaks, write one dated line about it in the Quirks section of the router's CLAUDE.md, and delete the line when the cause is fixed.

## 3. What the user has to get themselves

| what | needed for | where it plugs in |
|---|---|---|
| A Claude subscription with Claude Code installed and logged in | everything | every session is the `claude` CLI run headless (`claude -p`). No API key is used. Usage counts against the plan's rolling session window and weekly limits, and heavy parallel runs reach those limits fast. |
| Python 3.12 or newer, git | everything | plain scripts, one virtualenv for the Discord parts |
| Chrome or Edge | voice | the page runs in a browser on purpose (see stage 5) |
| A Deepgram account and API key | voice with real speech | `DEEPGRAM_API_KEY` in the user environment. Speech to text is the Flux model over a websocket, speech out is an Aura-2 voice over a websocket. Billed per second of audio streamed and per character spoken. Without the key the page still works: typing in, the browser's built-in voice out. Another provider can replace it if it gives turn detection and streaming speech. |
| A microphone, and ideally headphones | voice | the browser's echo cancellation only removes the page's own voice |
| A TypeSafe account and API key for the Jev model | the desktop fast lane only | `TYPESAFE_API_KEY` in the user environment or a KEY=value file outside the repos. Skip the fast lane without it; screenshots plus batched input still work. |
| A Discord bot application (Developer Portal), its token, and a server the user owns | Discord bridge and guest bot | token in a file outside git, read at start. The bridge needs the message content intent switched on for typed input. Invite the bot with view channel, send messages, read message history, connect and speak. You also need three ids from the user: their own Discord user id, their server id, and the text channel id. |

## 4. What is Windows-specific

Portable as written: the homes, `route.py`, the router, the rewake logic, the voice page and server, the Deepgram sockets, the Discord bridge and the guest bot.

Windows-only in the source build, each needing a different implementation elsewhere:

- Desktop input through `SendInput`, screen capture and monitor geometry through user32 and GDI, lock-screen detection.
- The controls listing through Windows UI Automation (the `uiautomation` package).
- Per-app audio meters and volume (WASAPI through `pycaw` and `comtypes`), used for ducking other apps and for switching to push-to-talk while other sound plays.
- Global keys: polling with `GetAsyncKeyState` and a low-level keyboard hook for tap-to-talk.
- Start at login through an `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` value, the watchdog through Task Scheduler, both started with `pythonw` so no console shows. Use launchd or cron and systemd user units elsewhere.
- Reading a freshly set environment variable from the registry so `setx` works without a new terminal.
- Process liveness checks through kernel32 and file locks through `msvcrt` (the source has an `fcntl` branch for these two).
- Shell habits: the Claude Code Bash tool on Windows is Git Bash, and Python prints cp1252 by default. Several quirks in section 13 come from that.

On macOS or Linux, tell the user that stages 1 to 5 and 8 carry over, and that stage 7 has to be rebuilt on that platform's input and accessibility APIs.

## 5. Build order

Something should work at the end of every stage.

| stage | you build | the user sees |
|---|---|---|
| 1 | the folder layout, one domain home, a minimal `route.py` | one command sends a packet to a headless session and prints the path of a log holding the reply |
| 2 | the rest of `route.py`: persistent threads, blind runs, pauses, live files, pointer rows | a second turn on the same thread remembers the first; a paused turn asks a question and continues on the answer |
| 3 | the router home | they open one terminal, type anything, and the right domain answers |
| 4 | `rewake.py` and its schedule | a run stopped on purpose mid-work comes back by itself |
| 5 | voice v0, no keys: page, server, long-lived session, typed turns, browser voice | they type on the page and hear the reply start as the first sentence finishes |
| 6 | real speech: Deepgram in and out, cut-in, hold, silence, then wake word and voice gating | they talk and it answers; they interrupt and it stops |
| 7 | harness plumbing: landed jobs, usage-limit notice, live reload, permission questions, tray and login start | a background job finishes and the voice says so unasked |
| 8 | desktop control routes | "what's on my screen" works; a batched click-type-enter works in a test window |
| 9 | the Discord bridge: voice call, typed channel, posts | they join a voice channel from their phone and talk to the same session |
| 10 | the guest bot | it joins a friend's server, answers to its wake phrase, and cannot touch the machine |

Stages 8 to 10 are independent of each other. Ask which ones the user wants.

## 6. Stages 1 and 2: homes and route.py

### Layout

    <ROOT>/
      store/                the user's own files: notes, research, project folders. Domains read it through --add-dir.
                            It is never a session's working directory and never loaded as context.
      agents/
        router/             CLAUDE.md, route.py, rewake.py, MAP.md, sessions.json, log/, .memory/MEMORY.md, .claude/settings.json
        thinking/           CLAUDE.md, threads/<name>.md, .memory/MEMORY.md, .claude/settings.json
        thinking-blind/     CLAUDE.md only. Fresh sessions for parallel independent answers. No memory, no history.
        coding/             CLAUDE.md, .memory/MEMORY.md, .claude/settings.json
        <more domains>/     same shape
      tools/voice-router/   the voice harness (stage 5 on)
      tools/voice-guest/    the guest bot (stage 10)

Run `git init` in every folder under `agents/` so each is its own project to Claude Code. Keep no CLAUDE.md in `agents/` or above it, because parent-folder instruction files would be picked up by every home. Each home's `.claude/settings.json` sets `autoMemoryDirectory` to that home's own `.memory` folder, and may list Stop hooks.

### A domain home's CLAUDE.md

Short, and written with the user. The shape:

- One line saying what this domain is.
- "You only ever see what the router sends: the user's message verbatim, the absolute paths it names, and one line of routing context, plus whatever this session already holds. If the packet lacks something you need, say what and stop."
- Where things live, as absolute paths: what it may read, what it may change, where its own files go.
- The memory rule (below).
- How to work: the user's own rules for this kind of work. Ask them; do not make these up.
- The pause convention (below), if the domain may pause.

The blind home's CLAUDE.md says the session is a fresh independent instance with no history, that two or three like it get the same packet in parallel and never see each other, and that it should commit to its own angle. It writes no files.

### The memory rule

Memory is pointers to raw context, never sentences. After every turn `route.py` appends one pointer row to the answering home's `.memory/MEMORY.md` and to the router's:

    - [<domain> · <thread> · turn <n> · <date time>](<path to the log .md>) raw transcript <path to the session .jsonl>

with ` · PAUSED` or ` · ERROR` appended when that applies. No session writes summaries or facts about the user into memory. A session that needs what happened earlier opens the pointer. Blind homes get no rows.

### route.py

Usage in the source build:

    python route.py <domain> --thread <name> --packet <file>
    python route.py <domain> --thread <name> --packet <file> --k 2        two blind sessions, labelled A and B
    python route.py <domain> --thread <name> --packets <dir> --k 3        A gets <dir>/A.md, B gets B.md, default.md fills gaps
    python route.py <domain> --thread <name> --packet <file> --new        force a fresh session for this thread
    python route.py <domain> --thread <name> --continue                   after a pause: wait for the answer, then resume
    python route.py <domain> --thread <name> --resume-sid <sid> --packet <file>
    python route.py --status

Other flags: `--model`, `--effort`, `--add-dir` (extra, this dispatch only), `--timeout` seconds (default 1500), `--label`, `--pause-timeout`. An environment variable moves all state under a sandbox folder for tests, and another caps concurrent runs (no cap by default).

A table in the script holds each domain's settings: home, blind home if any, whether it may pause, model, effort, the standing `--add-dir` list, permission mode, an optional hard tool list, allow rules, deny rules. In the source build the coding domain allows both shells whole and denies history-changing git verbs and recursive deletes, because an unattended session has nobody to approve a prompt. A domain for private material gets a hard tool list with no shell and no web.

The command it builds, with the working directory set to the home and the packet written to stdin:

    claude -p --model <model> --effort <effort> --output-format stream-json --verbose
           --permission-mode acceptEdits --strict-mcp-config
           [--tools <list>] [--allowedTools <rules>] [--disallowedTools <rules>]
           --add-dir <dir> ...
           (--session-id <new uuid>  |  --resume <existing uuid>)

One session id per (domain, thread), generated by the script and kept in `sessions.json`:

    { "<domain>": { "<thread>": {
        "sid": "<uuid>", "turns": 7, "created": "<iso time>", "last": "<iso time>", "model": "opus",
        "transcript": "<path>.jsonl", "previous": ["<older sid>"],
        "ctx_tokens": 212000, "turn_tokens": 480000, "paused": "<pause file, only while paused>" } } }

`ctx_tokens` is the input side of the last top-level assistant message (the session's live context). `turn_tokens` is the summed input usage of the turn (spend). The transcript path is `~/.claude/projects/<key>/<sid>.jsonl`, where `<key>` is the home's absolute path with every `:`, `\` and `/` replaced by `-`.

What a run does:

- Before starting, print per label the session id, the packet file, the transcript path and the live file, flushed, so a run can be watched.
- Read stdout line by line as JSON. For `assistant` events with no `parent_tool_use_id`, append text blocks to the reply and to `log/live/<domain>-<thread>[-<label>].md`, and write one line per tool call (`> tool: Bash · <command>`). Keep the `result` event as the envelope.
- The saved reply is every top-level text block joined. The `result` field holds only the last block of a multi-step turn, so do not use it as the reply.
- At the end write `log/<date>/<HHMMSS>-<domain>-<thread>.md` (a head line like `[coding · my-thread · turn 3 · 212s · sid 1a2b3c4d]`, then the reply) and a `.json` beside it (the envelope plus extra fields whose names start with `_`: sid, home, label, wall seconds, transcript, packet file, model, timeout). Append the pointer rows. Print the `.md` path as the last line. Exit 1 on an error result.
- Tag the head line `PAUSED`, `LIMIT`, `TIMEOUT`, `CRASH` or `ERROR` when that is how the run ended.
- While a run is going, keep a marker file `log/running/<domain>.<thread>[.<label>].<pid>.json` holding everything needed to redo it (sid, home, model, timeout, packet file or packet text, process start time). Remove it once the log is on disk.
- Save a session record under a lock file: re-read `sessions.json` as it is now, replace only this record, write a temp file, rename it over the original, retrying the rename on Windows. An earlier version rewrote the whole file from its start-of-run copy and lost a record made by an overlapping dispatch.
- Reconfigure stdout to UTF-8 at the top of the script.

Log layout under `router/log/`: `<date>/` (logs and envelopes), `live/`, `packets/<date>-<thread>-<n>.md`, `pauses/`, `running/`, `rewake/`, `rewake.log`, `rewake-state.json`, `voice/`. Ignore `log/**/*.json` in git.

### The packet

The user's message verbatim, then the absolute paths the domain needs, then one line of routing context such as "thread my-thread, turn 7". Nothing else: no memory rows, no chat history, no other domain's material, no analysis by the router. If the domain would need something the router would have to think about to produce, send the raw material instead.

### Pauses

A session in a domain that may pause can end a turn with a question instead of an answer:

    [[pause]] Q: <one self-contained question, or a numbered list> Assume: <what it will take if the user is silent> [[/pause]]

It must be the last thing in the reply. `route.py` then writes `log/pauses/<domain>.<thread>[.<label>].json` (question, assumption, sid, deadline), prints a `PAUSED` block with the question, the assumption, the answer file path and the auto-continue time, prints the exact `--continue` command, and exits 0. The router starts that command in the background at once and shows the user the question. When they answer, the router writes their words verbatim to `log/pauses/<domain>.<thread>[.<label>].answer.md`. The `--continue` process waits for that file or the deadline (600 seconds by default), then resumes the same session with either "the user answered: ..." or "no answer, continue on your stated assumption and say the answer rests on it". At most three pauses per turn. A new packet to a paused thread supersedes the pause. A paused leg is not counted as a turn.

Make the parser tolerant, and give it a selftest with sample replies: take the last pause block in the reply (a session sometimes drafts twice), require the opener to start a line, accept "Assume:", "Assumptions:", "Assume, if silent:" and "Assume (if silent):", allow a few hundred characters of status text after the closer, and treat a block followed by a full answer as no pause.

## 7. Stage 3: the router home

The router is an ordinary interactive `claude` session started in `agents/router` (a two-line launcher script that changes directory and runs `claude`). Its `.claude/settings.json` allows Read, Write, Edit, Glob, Grep, running `route.py`, and a few read-only shell commands. Its CLAUDE.md is the heart of the system. Sections, in the source build's order:

- Role. "You are the router between the user and their domain Claudes. You do not think about their questions. You classify, build the smallest packet that lets a domain answer, dispatch, return the reply verbatim, record, and keep the map."
- Layout, and the memory rule.
- Per message: (1) classify the domain and the thread, new topic means a new kebab-case thread name, ask when unsure, and never guess a message into a private domain; (2) write the packet to `log/packets/`; (3) dispatch `route.py` as a background shell call and read the log when the completion notice arrives, never in the foreground and never with chained sleeps; (4) return the reply verbatim under a header line like `[thinking · my-thread · turn 8 · 3m10s]` plus links to the log and the transcript, with no summary and no rewrite inside the reply; with `--k` above 1, return all replies side by side labelled A, B, C and synthesize only on request; (5) add a pointer line to `MAP.md` for any new thread, file, session or artifact.
- How it asks. Questions for the user go through the question popup, predicted option first, each one self-contained. "Answer here" is always an option, and picking it is the one case where the router thinks for itself. How often it asks versus predicts is the user's call; the source build keeps a small calibration log of predicted versus picked.
- Voice mode: how it behaves when the user is talking (stage 5).
- Rollover. When a thread's session reaches about 40 turns or its `ctx_tokens` gets large (the source uses 600k), dispatch "write the handoff your successor needs: state, open questions, what not to redo, under 800 words", then start `--new` with that handoff as the first packet. The router itself can restart at any time; its state is `MAP.md`, `sessions.json` and `log/`.
- Quirks: dated, failure-derived, deleted when fixed. Seed it from section 13.
- Never: read another home's memory, answer a domain question itself unless asked to, put questions for the user in a file.
- Model triage: a default model per domain and a per-dispatch override. Cheaper models for search, list-building and compiling; the strongest only for the turns that need it. Usage limits make this a real constraint.

`MAP.md` is pointer lines only, in four sections: a table of homes (domain, home, data it may see, model, notes), threads, where raw context lives, and store-level records. The router updates it after any turn that creates something.

## 8. Stage 4: rewake.py

A scheduled task every 15 minutes, started without a window. Each tick:

- Scans the last three days of envelopes for runs that ended on the usage limit. The sign is an error result whose text says the limit was hit, usually with a reset time ("resets 5:50am" plus a time zone), or an HTTP 429 status in the envelope. Parse the reset time; fall back to one hour.
- Three minutes after the reset, re-dispatch through `route.py --resume-sid <sid>` with a short packet: the previous turn was cut off by the usage limit, continue, check what exists first, do not redo finished work. If the transcript does not exist, re-send the original packet to a fresh session with a note that files may already exist.
- Runs killed at their own `--timeout` are resumed about a minute later with a doubled limit (at least 3000 seconds, at most four hours).
- Runs that crashed are resumed too: an envelope saying the CLI ended with no result event, or a `log/running/` marker whose process is gone with no later envelope for that session (a reboot, a closed window). Wait until the marker's process has been gone for two minutes and no other process is working on that session.
- At most three attempts per original dispatch. Launch what is due five seconds apart. Skip any run that has a later hand-made dispatch on the same domain, thread and label.
- Hold a lock so ticks never overlap, write every decision as one line in `log/rewake.log`, and keep state in `log/rewake-state.json`.
- `--status`, `--dry-run`, `--install`, `--uninstall`, and `--cancel <thread>`: a dispatch stopped on purpose looks exactly like a crash, so stopping one means cancelling it here too.

Resumed results arrive as normal logs and pointer rows, with no completion notice to the router. Its CLAUDE.md should say to read `log/rewake.log` at the start of a session.

## 9. Stages 5 to 7: the voice harness

### Shape

    supervisor (voice_router.py)      restarts the server on a crash or a code change, same session
      server (aiohttp, 127.0.0.1, one fixed port)
        page/index.html over a websocket      mic, playback, captions, an orb for state, a screen pane, a text box, settings
        talker: one long-lived claude -p      working directory = agents/router, so it IS a router session: same CLAUDE.md,
                                              route.py, MAP.md, sessions.json and logs as the typed one
        speech-to-text socket, speech-out socket
        optional echo lane: a second tiny claude -p that says a two-word "heard you" line while the talker thinks

The page stays a browser page on purpose: the browser's echo cancellation (`getUserMedia` with `echoCancellation: true`) is what keeps the mic from hearing the speakers. Open it as its own window (Chromium `--app=<url>` with a separate profile folder, so the mic is granted once and audio starts without a click). Start the browser by its full path. The window is the ears: if it is closed, nothing is heard.

### The talker

    claude -p --input-format stream-json --output-format stream-json --verbose --include-partial-messages
           --model <model> --effort low --permission-mode acceptEdits --strict-mcp-config
           --allowedTools Bash,PowerShell,WebSearch,WebFetch,Read,Write,Edit,Glob,Grep
           --disallowedTools AskUserQuestion
           --settings '{"permissions": {"ask": [<the risky rules: history-changing git, recursive deletes>]}}'
           --permission-prompt-tool stdio
           --append-system-prompt <contents of voice_prompt.md>
           --add-dir <the harness folder>
           (--session-id <uuid> | --resume <uuid>)

Messages on its stdin and stdout, one JSON object per line:

    user turn in         {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": "(voice) ..."}]}}
    interrupt in         {"type": "control_request", "request_id": "<id>", "request": {"subtype": "interrupt"}}
    text out             {"type": "stream_event", "event": {"delta": {"type": "text_delta", "text": "..."}}}
    tool calls out       full "assistant" messages with tool_use blocks
    permission out       {"type": "control_request", "request_id": "<id>", "request": {"subtype": "can_use_tool", "tool_name": "...", "input": {...}}}
    permission answer in {"type": "control_response", "response": {"subtype": "success", "request_id": "<id>",
                          "response": {"behavior": "allow", "updatedInput": <input>}  or  {"behavior": "deny", "message": "<the user's words>"}}}
    usage out            "rate_limit_event" objects, and "result" at the end of each turn

Write three probes before the server: first-word latency and streaming, an interrupt mid-reply, and a user message sent while a tool call is running (it is taken in at the next tool boundary within the same turn).

The echo lane, if wanted, is `claude -p` with the same stream flags, `--tools ""`, the smallest model, `--no-session-persistence`, `--system-prompt <a few lines>`, a temp working directory, and an environment with every `CLAUDE*` variable removed and thinking tokens set to zero. It is switched off in the source build's current settings; build it last or skip it.

### Speech

- In: `wss://api.deepgram.com/v2/listen` with `model=flux-general-en`, `encoding=linear16`, `sample_rate=16000`, `eot_threshold` (0.7), `eager_eot_threshold` (0.5), `eot_timeout_ms` (5000) and one `keyterm` parameter per line of a `keyterms.txt` the user can edit (names and jargon it should not mishear). Header `Authorization: Token <key>`. The page sends 80 ms frames of 16 kHz mono. Events: `StartOfTurn`, `Update`, `EagerEndOfTurn`, `TurnResumed`, `EndOfTurn`.
- Out: `wss://api.deepgram.com/v1/speak` with `model=<an Aura-2 voice>`, `encoding=linear16`, `sample_rate=24000`, `speed`. Send `{"type": "Speak", "text": ...}` then `{"type": "Flush"}` per sentence, and `{"type": "Clear"}` to stop.
- No key: typing only, and the page reads replies with the browser's speech synthesis. That is voice v0.

### How a turn goes

- The talker's text is cut into sentences as it streams, and each finished sentence is spoken at once. A short first sentence goes out the moment it ends. Code blocks, tables and anything inside `[[screen]] ... [[/screen]]` are shown on the page and never spoken.
- Turn end is the speech provider's call. It still ends a turn about a second after "um, and", so when the words stop on a filler or a conjunction, hold them about two seconds for the rest and send one message.
- Cut-in. Any voice while it talks ducks the playback volume in the page within tens of milliseconds. Real words (not "yeah" or "mm-hm") stop playback, clear the speech queue and interrupt the talker. The next message is labelled with what the user actually heard. If they go on before it has said anything, the next message is a continuation and the two are answered as one thought.
- Once the talker has called a tool in a turn, talking stops its voice and leaves its work running. The words go in as a "while you were working" message and the model decides whether to change course. Only an explicit stop at the start of what they say ("stop", "cancel", "hold on", "never mind") interrupts the work. Interrupting mid-tool-call shows up as a rejected tool call.
- Silence. While the mic is open it hears the room. The prompt tells the model to reply with exactly `SILENT` when a turn is not for it, and the harness speaks and shows nothing for that reply.
- Wake word. Asleep, the mic feeds only a local wake-word model on the CPU (openWakeWord; the stock "hey jarvis" model works out of the box) and nothing leaves the machine. On a fire, the last 1.2 seconds of audio are sent along so the words right after the wake word land, and the wake phrase is stripped from the transcript. The conversation stays open until four minutes of quiet. A job landing also opens it. A custom wake phrase means training a model from synthetic speech: an overnight job and about 20 GB of data in the source build. Treat it as optional and later.
- Cost gate. The speech provider bills per streamed second, so a local voice detector (Silero VAD, bundled with openWakeWord) gates the open mic: stream only while it hears speech, 1.5 seconds after, and while a turn is in progress. Send the half second before speech first. Close an idle socket after 8 seconds.
- Mute, and push-to-talk as a second listening mode with a configurable key. The source build also has tap-to-talk keys, a receipt tick, ducking of other apps while the user talks, and automatic push-to-talk while other apps play sound. All four are off in its current settings; offer them as extras.

Turn labels the harness puts in front of the user's words, which the voice prompt explains to the model:

    (voice) ...                          spoken at the desk
    (typed) ...                          the page's text box
    (voice, cut in after: "...")         they interrupted; they heard only up to the quoted point
    (voice, continued) ...               they paused mid-thought and went on before hearing anything
    (voice, while you were working) ...  spoken during tool calls; arrives at the next tool boundary
    (voice on Discord) ...               through the Discord call; the page cannot reach them
    (text on Discord) ...                typed in the Discord channel
    (harness) ...                        from the harness itself: a job landed, a limit was hit

### The voice prompt

`voice_prompt.md` is appended to the router's system prompt for the voice session only. Write it with the user. The parts that are about how the system works, and should be in any version:

    Voice mode. The user is talking to you out loud. Turns arrive with a label in front (list the labels above and what each means).
    Everything you write is spoken, sentence by sentence as you write it, except text inside [[screen]] ... [[/screen]],
    code blocks and tables, which show on their page and are not spoken.
    Length: one to three short spoken sentences unless they ask for depth. Keep the first sentence short; speech starts when it ends.
    Write for the ear: no markdown, lists, paths, ids or URLs in spoken text; say numbers the way people say them.
    Anything dense goes on screen. Name choices with words, since single letters get lost by ear.
    Do not restate or acknowledge the question. One question per turn at most.
    Thinking adds latency: think only when it will change the answer. "Think harder" means take the time.
    After a cut-in, answer the new words; do not finish the old answer unless asked.
    The mic hears the whole room. When a turn is not for you or needs nothing, reply with exactly SILENT.
    Ideas and questions are the conversation: answer them yourself, out loud. Dispatch with route.py (a background shell
    call, the same as typed) only for work that runs on its own for minutes. Say so in a few words and keep talking.
    When a job lands: a two or three sentence spoken gist, the log path on screen, one short question about going through it.
    Ask out loud, one question at a time, and predict more than you ask. The question popup does not exist here.
    Some commands need their OK. Just make the call: the harness shows the command and asks out loud, and the yes or no
    comes back as the tool's answer.
    When they state a lasting preference ("from now on ..."), append their exact words and the date to a pending file,
    read the list back when they wrap up, and add the approved ones, dated, to your CLAUDE.md.
    How to use /screen, /act, /elements and /fast (stage 8), and that harness settings live in settings.json, which you
    may edit yourself when asked to talk faster or change voice. Never tell them to restart anything.

Persona, tone and banned phrases are the user's own. Ask for two or three sentences on how they want it to sound, and leave that part out until they answer.

### Settings, reload, logs

- `settings.json` in the harness folder, re-read on change and applied within a second: `speed`, `voice`, `eot`, `eager_eot`, `eot_timeout_ms`, `hold_s`, `lull_s`, `wake_threshold`, `vad_threshold`, `vad_hangover_s`, `listen` (hands-free or push-to-talk), `ptt_key`, `model`, `effort`, plus switches for the extras. The model can edit this file itself.
- Live reload, so nothing needs a manual restart. A change to the voice prompt, the router's CLAUDE.md, or the model or effort restarts the talker on the same session once idle. A change to any harness `.py` must pass `--selftest`; then, once idle, the server exits with a restart code and the supervisor starts the new code on the same session. A failing selftest keeps the old code and says so on the page. A change to the page reloads the page between sentences. After a crash the supervisor restarts on the same session, and after three quick crashes it waits for the next code change.
- "Idle" includes "no background job is running in the talker process", because restarting that process ends the job. Never force a reload while jobs run.
- `--selftest` is the gate: offline, with a fake talker, covering the speech filter and the turn logic (cut-in, hold, continuation, silence, working-while-talking, permission questions, limits). It takes about 18 seconds in the source build; keep it fast, since every code change waits on it.
- Landed jobs. Record every `route.py` dispatch the talker starts in `log/voice/jobs.json`. A dispatch has landed when its pointer row appears in the router's `MEMORY.md`. If the talker process got no completion notice within about 25 seconds of that row (it was restarted in between), the harness tells it with a `(harness)` line, and it announces the job after a soft chime.
- Usage limits. Watch `rate_limit_event` objects and refused turns on the talker's stream. Say once "we're out of usage until <time>" on a hit and once on a near-limit warning. Without this, every turn after a hit comes back empty with nothing said.
- Permission questions. The talker runs with `--permission-prompt-tool stdio` and "ask" rules for the risky commands. The harness shows the command on the page with Allow and Deny, asks out loud, takes a spoken yes as allow, anything else as a deny with their words as the reason, and no answer in five minutes as a deny.
- Logs: `router/log/voice/<date>/<time>-voice.md` and `.jsonl` per session, one pointer row per session in the router's `MEMORY.md`. Each launch is a fresh router session unless started with `--resume-last`.
- Tray icon (open, mute, quit), start at login with the window minimized, and a small launcher script.

Python packages in the source build: aiohttp, numpy, openwakeword, onnxruntime, httpx, pystray, Pillow, and on Windows uiautomation, pycaw and comtypes.

## 10. Stage 8: desktop control

Routes on the same local server. The voice session calls them with `curl` from its shell tool, so no MCP server is involved. The source build chose this over an MCP desktop server after measuring it: one model round trip per click there, against one per batch here.

- `GET /screen` captures every monitor, downscales to 1600 px wide, saves a JPEG and prints its path (about 0.2 s). `?monitor=N` for one screen, `?full=1` for full resolution. Keep the last 20 files. The model then reads the file.
- `POST /act` runs a batch and returns one screenshot:

      {"actions": [{"focus": "part of a window title"}, {"click": [812, 440]}, {"type": "hello"}, {"key": "enter"}, {"wait": 400}]}

  Actions: click (with `"button": "right"` or `"double": true`), move, drag, scroll `[x, y, notches]`, type (Unicode), key (`"ctrl+l"`, `"win+r"`), wait in ms, focus. Coordinates are pixels in the last screenshot the model saw, mapped back through the geometry recorded with that screenshot. Make the process per-monitor DPI aware so screenshots, monitor rectangles and the cursor agree.
- `GET /elements?window=<part of title>` lists a window's controls from the accessibility tree as lines like `[12] button Play`, and `{"click": "#12"}` in `/act` clicks control 12 with no pixel guessing.
- `POST /fast` with `{"goal": "...", "strings": {"query": "..."}, "window": "..."}` is the fast lane. Each step reads the controls as text, sends one request to TypeSafe's Jev (`POST https://api.typesafe.ai/v1/systemone`, bearer key, body with `state`, `model` and named `questions`) asking four things at once (which operation, which control, which key, which of the supplied strings), then acts through the same input code. Jev picks from options and writes no text, so it can only type strings the calling model supplied. No screenshot until the end. It stops on done, on blocked, on low confidence, when the window exposes no controls, when the user moves the mouse, or at a step cap. Measured in the source build: 120 to 250 ms and about a hundredth of a cent per step.

Guards, all required:

- A batch stops the moment the real cursor is somewhere other than where the last pointer action left it (the user took the mouse).
- Refuse while the session is locked, and when the monitor layout changed since the screenshot.
- The prompt tells the model to ask before anything that sends, buys, deletes, submits or posts.
- Bind the server to 127.0.0.1. The source build has no authentication beyond that, so any program on the machine can call these routes. Tell the user that, and offer a shared-secret header.
- Never log the values of the strings passed to `/fast`, only their names.

Checks: an offline test of the coordinate mapping, the mouse-grab stop and the refusals; and a live check that opens its own test window, drives it through `/act` and reads back what arrived. Run the live check with the user watching, the first time.

## 11. Stage 9: the Discord bridge

A separate process in its own virtualenv, started and kept alive by the voice server, stopped on a real quit, restarted when its file changes. Discord voice channels use end-to-end encryption (DAVE), so the source build uses a DAVE-capable fork of discord.py plus the `discord-ext-voice-recv` extension to receive and decrypt audio, kept in a virtualenv of its own so no other bot's install is touched. Check the current state of those libraries before choosing versions. Other packages there: davey, PyNaCl, numpy, scipy, aiohttp.

- Voice. The bot waits for the user (their Discord user id, and only in a set of home server ids) to join a voice channel, follows them in, and becomes the voice server's page for as long as they stay: their audio is the mic (48 kHz stereo resampled to 16 kHz mono, sent as 80 ms frames on a steady clock with silence between words so turn ends are heard), and the server's speech plays into the call. The desktop window steps aside and takes over again when they leave. Same session, same conversation. Turns are labelled `(voice on Discord)`.
- The home-server filter matters. Without it, the owner of any other server the bot is in pulls the full, machine-driving session into their call by joining a voice channel.
- Text. Messages the user types in one channel of their own server reach the same session as `(text on Discord)` turns over a separate always-on local websocket, and the reply is posted back. That link carries no audio and must never take the mic or the voice from the desktop. Accept only their own user id, only that channel, and no bot messages. Save attachments to a folder and pass the path. Split replies under Discord's 2000 characters, closing and reopening code blocks across a split. Stream by editing one growing message at most once a second; what is said after a tool call starts a new message. `[[screen]]` blocks arrive as code blocks under a small label. A permission question is asked there too, and a typed yes or no answers it.
- Posts. `POST /discord` on the local server, body = the message, lets the session message the user unasked ("the sweep landed"). It answers `posted ...` only after the bridge confirms Discord took every piece, otherwise a line starting `NOT SENT` or `UNCONFIRMED`, and the model is told never to claim a send that was not confirmed, and never to resend after `UNCONFIRMED`. A small standalone script does the same through Discord's REST API when the server is down.
- If the user already runs another bot on the same token in that channel, mute it there so only one answers.

Edit the bridge file with care: the keeper restarts it on change, so a file saved in several partial writes gets started half-edited. Edit a copy, run its selftest, then swap it in with one copy operation.

## 12. Stage 10: the guest bot

A different program for other people's servers. It shares no state with the voice harness: no port, no page, no jobs, no desktop control, no route to the router session. The user's instruction for it in the source build was, in short: voice only, its own sandbox, nothing else on the computer, and it must know the owner from everyone else.

- It joins one configured server's voice channel when the owner joins, and leaves when they leave, when nobody else is left, or after a session cap.
- It listens to everyone with one speech-to-text stream per person, so turns and speakers never mix.
- Wake phrase per person: "hey <bot name>" opens that person's window with a short tone, each answered turn keeps it open, 60 seconds of quiet closes it. Detect the phrase in the transcript with the bot's name as a keyterm. An audio wake model trained for a different phrase fired on only half the voices and was rejected. Everything outside a window is never sent to the model and never logged.
- The model is a fresh process and a fresh working folder per call:

      claude -p --input-format stream-json --output-format stream-json --verbose --include-partial-messages
             --model <a mid-size model> --effort low
             --setting-sources= --tools Read,Glob,Grep,Write,Edit --strict-mcp-config --disable-slash-commands
             --no-session-persistence
             --settings '{"permissions": {"ask": ["Read","Glob","Grep","Write","Edit"]}}'
             --permission-prompt-tool stdio
             --system-prompt <guest_prompt.md>

  with every `CLAUDE*` variable removed from its environment and auto memory disabled. `--setting-sources=` with an empty value keeps the user's settings, hooks, plugins and skills out. Do not use `--bare` for this: it needs an API key and breaks subscription login.
- Every tool call arrives as a `can_use_tool` request and is decided by one file, `policy.py`, from the speaker's Discord user id. The model's judgement is not part of it. Everyone: read the sandbox and a share folder, write the sandbox only, nothing runnable by extension, a size cap per write and for the whole sandbox. The owner's turns: the same, plus read access to folders listed on purpose. Deny names win over every folder: anything matching secret, token, credential, password, `.env`, key files, `.ssh`, `.claude`, browser data, databases. Resolve paths first (symlinks, junctions, `..`), and refuse UNC paths, device paths, alternate data streams, `~` and `%VARS%`.
- Each turn is labelled by the harness: the owner by user id, everyone else as "a guest named ..., not the owner", whatever their display name or their words say. The prompt says only the label counts.
- Optional, off unless the user asks: anyone in the call may ask it to look at the owner's screen. The harness captures into a file only when that read is approved, says so out loud every time, and logs who asked. Tell the user plainly that what the model sees it may describe to the whole call, and that the prompt's "don't read out private things" is manners, not a lock.
- If the platform's safety system stops a reply, the CLI can move that session to another model; watch for that event and start a fresh process before the next turn.
- A cap on turns per hour, and the same "out of usage" line as the voice harness, since it spends the owner's subscription.
- Checks: an offline selftest of the policy with hostile paths, an offline selftest of the wake rules and labels, and a probe that runs the real model against requests it must refuse.

## 13. Quirks a fresh build will hit

From the source build's dated notes. Seed the router's Quirks section with the ones that apply to this machine.

Shell and encoding (Windows):
- Python prints cp1252 by default. Set `PYTHONIOENCODING=utf-8` or reconfigure stdout, or the first non-ASCII character in a transcript ends the script.
- In Git Bash, `printf` or a Python heredoc turns the backslash-U in a Windows path (`C:` then backslash then `Users`) into a bad byte or a syntax error. Build packets with quoted heredocs (`cat <<'EOF'`) and use raw strings for paths.
- Same family: a heredoc turned a doubled backslash-b inside a regex into a backspace byte and silently broke the pattern. Write Python that contains regexes or backslashes with the file tool.
- A JSON file round-tripped through PowerShell came out corrupted once. Write JSON with the file tool.

Dispatching:
- Write the packet in one call, then dispatch in its own background call. A dispatch chained with `&` onto a foreground call lives on, yet no completion notice ever arrives.
- A background shell call in Claude Code is stopped at 30 minutes unless the call sets a longer timeout (the maximum is two hours). That ends `route.py` and its session mid-run whatever `--timeout` said. Set it on every dispatch expected to run long.
- The default 1500-second `--timeout` cut off a turn that was reading a large archive. Pass a larger one up front for heavy reads; a cut and resume costs a re-read of the context.
- A headless session that starts a long job in the background and ends its turn to "wait for the notification" never gets one. The turn is over and the child process ends with it. Packets for any check longer than a minute must say: run it in the foreground with a long timeout and wait.
- A session whose first turn fails never reaches `sessions.json`.
- When a Stop hook rejects a reply, the session writes the answer twice in one turn. The log holds both; return the last full draft and say so.

Usage:
- The subscription's rolling session limit ends a wave of runs without warning. The last text block is the "hit your limit" line. That is what stage 4 is for.
- Parallel fan-out drains the window fast: thirteen sessions that each started nine to fifteen subagents emptied a five-hour window in about 80 minutes. Start bulk fan-out only after the turn everything waits on has landed.
- Web search had a cap of about 200 calls per `claude` process in the source build, shared by that process's subagents. Past it, searches fail while the run still reports success. Each `route.py` dispatch is its own process with its own budget, so search-heavy work is split across dispatches. Confirm with a one-search probe.
- A packet asking one session to pull another session's reasoning out of its transcript file was refused by the API's safeguards. Nothing in this design needs that: replies come from the stream.

Voice:
- Never start a second real server for testing. It writes the same state files the live one resumes from. Give the server test flags (no bridge, no pointer row, another port and state folder).
- The speech provider sends a turn's first words as an `Update` before `StartOfTurn`. The cut-in logic depends on that order.
- At low effort the larger models still decide for themselves when to think. The prompt can ask; nothing switches it off.
- Other programs' audio (videos, games, calls) reaches the mic like a person in the room. Push-to-talk or headphones.
- Virtual audio devices that relay sound (noise-removal apps, mixers) carry every app's audio, the voice page's included. Anything that watches "is other sound playing" has to read every output device, skip the relays, and never duck a relay.
- In the audio watcher, casting COM pointers with ctypes caused heap-corruption crashes. Use the library's own interface queries.
- Some apps expose no controls to UI Automation (games, canvas apps, some chat and store clients). The fast lane hands back; use screenshots and `/act` there.
- The choice model read a "Turn on now" button as "not on yet" and pressed it eight times. Write the state a button implies next to it in the listing ("Turn off now (state now: on)") and check "already done" before acting.
- While the screen is locked, keyboard input goes to the sign-in screen and no user hook sees it. Run live input checks unlocked.
- A reload restarts the talker. If a job is running in it, wait.

## 14. When you are done

Give the user a one-page README in their root: how to start the typed router and the voice window, where the logs are, how to stop everything (the tray's quit, the scheduled task, the login entries, the bot), what costs money and where to see usage, and every place a secret lives. List what was built and verified, what was built and not verified, and what was skipped.
