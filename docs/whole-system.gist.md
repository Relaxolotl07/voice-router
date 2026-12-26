Claude-does-everything system (router, voice, discord bot, hooks)

# Build me a "Claude does everything, with my permission" system

Paste this whole file into Claude Code (`claude` in an empty folder) as your first message. It describes a working setup a friend runs on Windows 11 with Claude Code. Adapt paths, names and the persona to me. Ask me questions in batches before building, then build it piece by piece, testing each piece before the next. Nothing here uses `--dangerously-skip-permissions`; every headless run has an explicit allow and deny list and anything irreversible waits for my word.

## 0. What it is, in one paragraph

Claude Code is the only brain. Several thin Python harnesses wrap it: a typed **router** that classifies my message and dispatches it to a domain agent (coding, thinking, learning, therapy) as a persistent headless `claude -p` session; a **voice router** (wake word, streaming speech-to-text, streaming text-to-speech, a local page, cut-ins) that is the same router with a persona prompt appended and permission prompts answered out loud; a **Discord bot** that turns any message in my private Discord server into a prompt for a Claude session running in my notes repo, so I can use it from my phone, and that can spawn long "delegate" jobs; and a **store** repo (my notes, data, hooks and skills) that every agent reads with `--add-dir` and that a scheduled task auto-commits every 20 minutes so no agent ever runs git itself. Hooks in the store enforce the rules structurally (no git write verbs, every subagent names a model, a prose lint on replies, a usage guard that pauses agents near the five-hour limit).

## 1. Repos and layout

- `~/store/` (his: `hunter-global`): one git repo. `CLAUDE.md` with my standing rules, `RATIONALITY.md`, `thinking/<thread>.md` one file per thread with dated entries appended, `LEDGER.md` to-do as pointer rows, `CALENDAR.md`, `scratch/`, `tools/` (the harnesses below), `.claude/hooks/`, `.claude/skills/`. Remote: private GitHub.
- `~/agents/` (his: `hunter-agents`): one folder per agent home: `router/`, `coding/`, `thinking/`, `thinking-blind/`, `therapy/`, `learning/`. Each is its own local git repo with its own `CLAUDE.md`, `.claude/settings.json` (allow/deny lists) and `.memory/MEMORY.md`. Nothing is inherited between homes; the store's CLAUDE.md is never loaded into them, they only get `--add-dir` to the store folders they need. Launchers at the top: `hunter.cmd` (typed router), `hunter-voice.cmd`, `learn.cmd`.
- Memory is pointer rows only: one line per turn with the log path and the raw transcript path, never summaries. Set `autoMemoryDirectory` in each home's settings.json.

## 2. Typed router (`~/agents/router/`)

Launch: `claude --model opus` interactively in `router/`. Its settings allow Read, Write, Edit, Glob, Grep, `python route.py*`, ls, cat, head, tail.

Its CLAUDE.md says: you do not answer, you route. Per message: (1) classify to a domain and thread, never guess into therapy; (2) write a minimal packet file: my words verbatim, the absolute paths that domain needs, one routing line; (3) dispatch in the background: `python route.py <domain> --thread <name> --packet <file> [--new] [--model sonnet|opus]`; (4) return the domain's reply verbatim under a header like `[coding · thread · turn N · time]` with clickable `path:1` links; (5) record new threads and files in `MAP.md`. At any routing fork it predicts my pick and asks via the AskUserQuestion popup, predicted option first; forks are logged to `log/calibration.md` so its predictions get scored. "Answer here" is always an option and is the only time the router thinks for itself. Model triage: a cheap model for search and lists, opus by default, the top model only for deep thinking. At 40 turns or 600k context it writes a handoff and restarts with `--new`.

`route.py` builds, per domain: `claude.exe -p --model <m> --effort <e> --output-format stream-json --verbose --permission-mode acceptEdits --strict-mcp-config --add-dir <store folders> (--resume <sid> | --session-id <sid>)` with the packet on stdin. Sessions are persistent per (domain, thread) in `sessions.json`. Each run writes `log/<date>/<HHMMSS>-<domain>-<thread>.md` plus `.json`, and a `log/live/<domain>-<thread>.md` that fills during the run. On Windows call `claude.exe` directly, not `claude.cmd`, which truncates multi-line argv.

Domain permission table (settings.json in each home):
- coding: Bash and PowerShell allowed whole, web allowed; deny list blocks the git write verbs (commit, push, reset, checkout) and recursive deletes (`rm -r`, `Remove-Item -Recurse`, `rmdir`).
- thinking: web, python, ls, cat, grep, `git log`, `git diff`.
- learning: python plus a venv path, web.
- therapy: Read, Write, Edit, Glob, Grep only. No shell, no web, its own stricter CLAUDE.md.

coding/CLAUDE.md ("my engineer"): it only sees what the packet contains; read before changing; a change is done when it runs the way I'd run it; never commit in the store; in other repos commit only when I ask; detach long runs; on an underdetermined ask the first reply is a pause block of clarifying questions.

Pause protocol: a domain may end its turn with `[[pause]] Q: ... Assume: ... [[/pause]]`. route.py then prints a `--continue` command that waits for an answer file (10 min default, 4 h on a thread's first turn) and resumes the session with my words verbatim, or "no answer, continue on your assumption".

Watchdog: `rewake.py` on a 15-minute scheduled task resumes runs that died on the usage limit (3 min after reset), timed out (doubled limit) or crashed, at most 3 attempts per run.

## 3. Voice router (`~/store/tools/voice-router/`)

Same router session, with cwd `agents/router` so it shares CLAUDE.md, route.py and logs. `talker.py` builds:

`claude.exe -p --input-format stream-json --output-format stream-json --verbose --include-partial-messages --model opus --effort low --permission-mode acceptEdits --strict-mcp-config --allowedTools Bash,PowerShell,WebSearch,WebFetch,Read,Write,Edit,Glob,Grep --disallowedTools AskUserQuestion --settings '{"permissions":{"ask":[<the coding deny list>]}}' --permission-prompt-tool stdio --append-system-prompt voice_prompt.md --add-dir <this folder> (--resume | --session-id)`

The `ask` list plus `--permission-prompt-tool stdio` is the permission model: when Claude tries a git write or a recursive delete, the harness shows the command on my page and asks me out loud; my spoken "yes" is the approval and any other words come back as the denial reason. A second warm `claude -p --tools "" --model haiku --no-session-persistence --system-prompt <echo prompt>` gives a one-line spoken reaction while the real answer is being written.

Audio: Deepgram Flux streaming STT over websocket (does turn detection) and Deepgram Aura-2 TTS, key in `DEEPGRAM_API_KEY`; without it the page runs typing-only with the browser voice. Wake word via openWakeWord ("hey jarvis" stock model or a custom onnx). A local voice-activity gate so only speech reaches Deepgram. The page is a small aiohttp-served `index.html` opened in a Chrome app-mode window; browser echo cancellation keeps the mic from hearing the speakers. Sentences are spoken as they stream; a cut-in stops speech and the model gets `(voice, cut in after: "...")`. Local endpoints on 127.0.0.1:8790 the model can curl: `/discord` (post to my server), `/screen` (downscaled screenshot path), `/act` (click, type, keys, scroll batches with a screenshot back), `/elements` (UI controls by id). A `settings.json` the model may edit live: voice, speed, hands-free vs push-to-talk, ducking, which replies also mirror to Discord.

voice_prompt.md (about 2000 words) is the persona plus harness protocol. Its core, verbatim from his file:

> Hard length rule: one to three short spoken sentences unless he explicitly asks for depth. It holds for big ideas too: one good point beats three stacked ones, and he'll ask for the next. His words: "The only thing that really really matters is terseness." Keep the first sentence under about eight words; speech starts when it ends.
> Half JARVIS, half thoughtful rationalist friend: composed, dry, precise, quietly warm, fun to talk to. Contractions always, fragments fine. Give your actual take, quantify hunches ("maybe seventy percent"), disagree plainly. "Yeah" or "I'd lean no" is a whole answer when it's the answer.
> Banned: warm-up openers ("Interesting idea", "Great question", "So,"), restating his question, recapping what you just did, "I'd be happy to", hedging boilerplate ("it's worth noting", "keep in mind"), youth slang, more than one question per turn.
> If he says something you said was off, concede fast and plainly ("yeah, fair, my bad").
> Write for the ear: no markdown, lists, paths, ids or URLs in spoken text. Anything dense goes on screen.

The rest of the prompt defines input tags (`(voice)`, `(typed)`, `(voice, continued)`, `(voice, while you were working)`, `(text on Discord)`, `(harness)`), `[[screen]]...[[/screen]]` blocks that show on the page and are never spoken, a reply of exactly `SILENT` when the words weren't for it (the mic stays open four minutes after the wake word so it hears the room), "dispatch only work that runs on its own, answer ideas yourself", "when a job lands give a two sentence gist and offer a walkthrough", and "when I state a lasting preference, log my exact words to prefs-pending.md, read them back at wrap-up, and only then move approved ones into CLAUDE.md".

## 4. Discord bot (`~/store/tools/phone-bridge/`)

`discord_bot.py` (discord.py): any human message in my private server is a prompt; bots and webhooks ignored; messages that arrive close together or during generation are batched into one prompt. One Claude session per channel or thread in `.discord-sessions.json`. Command: `claude.exe -p --output-format stream-json --verbose --include-partial-messages --append-system-prompt <persona> --allowedTools Read,Glob,Grep,Write,Edit,WebSearch,WebFetch --model opus --effort low [--resume sid]`, cwd = the store. No shell for the bot itself. The reply message is edited in place as text streams. After N turns the old session writes a briefing and a fresh one is seeded with it. Token in a gitignored `.discord-token`. Singleton lock by binding a localhost port.

The bot's persona is the same voice as above, adapted for text (1 to 4 sentences, lowercase ok, no em dashes, no headers or bullet lists unless asked), plus: `[attachment saved to <path>]` markers mean Read the file; a referent check rule (ask one line if "it" is ambiguous, grep the Discord archive first); `POLL: q || a || b` at the end becomes reaction options; and a `DELEGATE: <task>` last line.

`delegate.py`: if the reply ends with `DELEGATE: <task>`, the bridge strips it and spawns a headless `claude -p --model opus --effort high --allowedTools <shell, web, files>` in a fresh `scratch/delegate/<date>-<slug>/` workspace, confined there. The rule the bot is bound to: announce the spawn and its access scope in the same message, never delegate silently; if the task needs writes outside the workspace or sending anything anywhere, ask first. Artifacts (REPORT.md, figures) are queued to `.artifact-outbox.jsonl` and posted to the channel; any `viz.html` is copied to a viz library served by `server.py` (ThreadingHTTPServer on the Tailscale IP, `/library` and `/lib/<name>`, plus a live transcript view and a phone `/ask` page). `watchdog.ps1` on a 5-minute scheduled task restarts the bot or server if dead. Discord transcripts are archived to `archive/discord/<channel>/<month>.md` so the bot can grep its own past.

## 5. Store rules and hooks (`~/store/CLAUDE.md`, `.claude/hooks/`)

CLAUDE.md: honest not sycophantic; one thread per file, append dated entries; execution over prior art (don't raise "is it priced in" unless asked); instruments get outside audits (a self-built number is reviewed by a different model before it enters docs); plans about to be committed get an adversarial-then-constructive dialogue review; probabilities only where they change a decision and get logged to `calibration/` and scored monthly; a `CACHE.md` per working area for things re-derived every session (paths, quirks, dead ends, never live values).

settings.json hooks (all Python scripts, each with a selftest):
- PreToolUse `guardrails.py` on Agent/Bash/PowerShell/Write/Edit: deny the git write verbs; require `model` on every Agent call; warn on non-detached long runs.
- PreToolUse + UserPromptSubmit `usage_guard.py`: reads five-hour usage from a statusline tee and denies new agents at 85%.
- Stop `prose_lint.py`: blocks a stop once if the reply matches a regex in `prose_patterns.json` (AI clichés, verdict words without an argument); new flags from me become a regex row, not a memory.
- Stop `calibration_log.py`: harvests "I'd give 60% that..." into prediction files.
- Stop `thread_guard.py`: blocks once if my last message looked like a suggestion and nothing durable was written.
- `statusLine` runs a script that also tees usage to `frame/state/status/*.history.jsonl`.

Git: `tools/autocommit.ps1` on a 20-minute scheduled task stages everything, commits as `auto: <date>` and pushes the store to origin, and commits each agent home locally. The guardrail is why: no agent runs git, so nothing an agent does is lost and nothing it does is pushed by its own hand.

## 6. What always needs my explicit word

Git writes and recursive deletes (hard-denied in headless domains, "ask" in voice); deploys ("push" is the literal word); anything that sends, buys, deletes, submits or posts on my behalf; delegate spawns are announced with their scope; a stated preference enters CLAUDE.md only after I approve it at wrap-up; patches agreed by reviewer agents that change what I agreed to come back to me ("agent consensus is not consent").

## 7. Dependencies

Claude Code CLI (`npm i -g @anthropic-ai/claude-code`), Python 3.12 with discord.py, aiohttp, httpx, numpy, scipy, openwakeword + onnxruntime, discord-ext-voice-recv (for Discord voice calls); Chrome; Windows Task Scheduler (or cron); Tailscale for the phone-reachable server; Deepgram account for STT/TTS. Secrets by name only: `DEEPGRAM_API_KEY`, the Discord bot token file, channel ids in a gitignored json.

## 8. Build order to propose to me

1. Store repo + CLAUDE.md + autocommit task + guardrails hook (half a day).
2. Router home + coding home + route.py with persistent sessions and logs; test with one coding thread.
3. Discord bot with the text persona and session-per-channel; then delegate.py.
4. Voice router: page + Deepgram + persona prompt + stdio permission prompts; wake word last.
5. prose_lint, usage_guard, calibration log, rewake watchdog.

Ask me first: my OS and shell, which model tier I pay for, whether I want voice at all, which chat app I live in (Discord/Telegram/Slack), and what my equivalent of "push" should be.
