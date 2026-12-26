# voice-router

Talk to the router out loud. It is a second router session (Opus 5.5, cwd `hunter-agents/router`, so the same
CLAUDE.md, route.py, MAP.md, sessions.json and logs as the typed one) with speech in, speech out, cut-in, and a page
for everything dense. Built 2026-09-29 (thread voice-router).

    hunter-voice                  (C:\Users\Its4a\Downloads\hunter-agents\hunter-voice.cmd) opens the voice window, or brings it forward if it is running
    hunter-voice startup on|off   start hidden at every login (on since 2026-09-29), or stop that
    hunter-voice --resume-last    continue the previous voice session
    hunter-voice report           latency table from every logged session
    hunter-voice bench            warm echo / router / speech-out latency, no mic
    python voice_router.py --selftest

Needs `DEEPGRAM_API_KEY` (user environment; read from the registry too, so `setx` works without a new terminal).
Without it the page runs typing only and the browser's own voice reads the replies.

## The app (shell.py)

It runs at http://127.0.0.1:8790 (8765 is chrome_receiver.py's) and shows as its own window: Chrome in app mode with a
separate profile in `%LOCALAPPDATA%\hunter-voice\chrome`, so no tabs or address bar, its own taskbar icon, the mic granted
once in that profile, and audio that starts without a tap. It stays a browser page on purpose: the browser's echo
cancellation is what keeps the mic from hearing the speakers.

Only its own page and programs on this PC get in (`own_pages_only`, 2026-12-24). A request from any other web page is
answered 403, judged by the `Origin` the browser sends, else by `Sec-Fetch-Site`, plus a check that the Host is
`127.0.0.1` or `localhost` with this port. Without it, any site open in a browser here could type to the router as him or
use the mouse and keyboard. curl, Python and the Discord bridge send no `Origin` and work as before.

Chrome, started by its full path, never through the Windows shell: this PC has an Explorer policy (DisallowRun,
`DisableEdge = msedge.exe`, set 2025-12-11) that answers any shell launch of Edge with "This operation has been
cancelled due to restrictions in effect on this computer". Nothing in the harness uses `webbrowser`, `os.startfile` or
`start`. Edge is used only if Chrome is missing, and then also by full path.

At login (`HKCU\...\Run` value `hunter-voice`: `pythonw voice_router.py --tray`) the server starts with no console,
opens the window minimized and listens for the wake word. The window is the ears: close it and nothing is heard until
you open it again from the tray icon (Open, Mute, Quit) or run `hunter-voice`. Tapping the orb while it rests wakes it
like the wake word. Output from the login start goes to `router/log/voice/server.log`.

Remove the login start with `hunter-voice startup off` (or delete the `hunter-voice` value under
`HKCU\Software\Microsoft\Windows\CurrentVersion\Run`).

## How a turn goes

| step | what | where |
|---|---|---|
| you talk | mic in the page with the browser's echo cancellation, 16 kHz frames to Deepgram Flux | page, `stt_*` |
| turn end | Flux decides (`--eot` 0.7). Flux still ends the turn about a second after "um, and", so when your words stop on a filler or a conjunction the harness holds them `--hold-s` (2 s) for the rest and sends one message | Flux, `speech.unfinished`, `Harness.on_turn` |
| echo | warm Haiku writes a reaction plus two or three words ("Ooh, rollback steering."), usually ready before your turn ends. It plays when the router starts by thinking or calling a tool (the "let me think" you asked for), or has said nothing after `--echo-gate-s` (1.5 s); when the router starts by talking it is dropped, because the answer would wait behind it | `talker.Echo`, `Harness.play_echo` |
| answer | the router gets `(voice) your words`, streams text; each finished sentence goes to Aura-2 and plays. A short first sentence ("Fair.") goes out the moment it ends | `talker.py`, `speech.SpeechFilter` |
| screen | `[[screen]] ... [[/screen]]`, code and tables show on the page and are never spoken | `voice_prompt.md` |
| cut-in | any voice while it talks ducks the volume in the page within about 60 ms; real words (not "yeah", "mm-hm") stop it, clear the speech queue and interrupt the model; the next message says `(voice, cut in after: "what you heard")`. If you go on before it has said anything of its answer, the next message is `(voice, continued)` instead: one thought, answered whole | page VAD, `Harness.cut` |
| page | an orb of three soft lights that listens (teal, moves with your voice), thinks (amber), speaks (clay, moves with its voice) and rests (rose; tap it to wake); captions under it show your words live ("…" while it holds for the rest) and light up its sentence word by word; voice, mic and the last turn's latency under the settings button | `page/index.html` |
| jobs | the router dispatches with route.py as a background Bash call, exactly as typed; when a job finishes, the router takes a turn by itself and says the gist (screen-only if you are mid-sentence). Live files show on the right | `watch_files` |
| wake | asleep, the mic feeds only openWakeWord on the CPU; nothing leaves the PC. "hey jarvis" (stock model standing in for "hey claude") opens the conversation, with the last 1.2 s of audio sent so the words right after it land; open until 4 minutes of quiet (claudius's lull), then asleep again. A job landing also opens it. `--no-wake` keeps the mic always open | `wake.py`, `Harness.open_convo` |
| silence | while open it hears the room; the router and the echo reply `SILENT` when the words aren't for them, and nothing is spoken (claudius's chose-silence) | `voice_prompt.md`, `speech.is_silent` |
| mute | Pause/Break anywhere or the Mute button: fully off, wake word too. Saying "stop listening" puts it back to waiting for the wake word | `hotkey`, `speech.is_mute` |
| closing by itself | (2026-12-17: "know when to stop listening automatically") the router ends a reply with `[[sleep]]` when you're clearly done (a closing thanks or goodbye); the marker is never spoken, shown or posted, and once the reply has played and the mic is quiet for `sleep_grace_s` (1.5 s) it waits for the wake word again, with the same single low tone the page plays for every close (392 Hz, as after "stop listening" or the lull; the rising pair is the open). Talking in that moment keeps it open. `auto_sleep: false` in `settings.json` ignores the marker | `voice_prompt.md`, `speech.SLEEP_MARK`, `Harness.sleep_when_done` |
| preferences | "from now on ..." goes to `router/log/voice/prefs-pending.md` (shown on the page); read back for approval when you wrap up | `voice_prompt.md` |

The router's voice-mode rules, including how it sounds (claudius's voice), are all in `voice_prompt.md` (appended to
its system prompt). Tune there first; the echo's are `ECHO_SYSTEM` in `talker.py`.

Latency, measured 2026-09-29 end to end (the page in headless Edge, an Aura-2 voice as the mic, the real router):
echo 1.2 to 1.7 s and first real sentence 2.2 to 3.3 s after you stop. Most of it is Flux calling the turn (0.2 to
1.2 s) and Opus's first word (0.6 to 2 s). At effort low Opus 5.5 still decides for itself when to think, about 5
turns in 7 on real questions, and thinking can't be switched off on that model; the prompt asks it to think only when
it helps.

## The "hey claude" model (wake_train/)

Trained 2026-09-29 by `wake_train/train_hey_claude.py`, started from the one-shot scheduled task
`voice-router-hey-claude-train` so it runs outside any Claude session. It follows openWakeWord's automatic training
recipe: 20,000 Piper LibriTTS-R synthetic "hey claude" clips plus 20,000 near-miss clips ("hey cloud", "hey clyde",
"ask claude", "hey google", ...), MIT room impulses, AudioSet background, the 2,000-hour ACAV100M negative features,
and 50,000 training steps. It is adapted for Windows by `compat.py` (torchaudio 2.11, Windows file locking, in-process
data loading, the classic ONNX exporter) and `generate_samples.py` (the Piper generator's new API, resampling to
16 kHz). Hugging Face downloads go through WSL (`download.sh`) because huggingface.co reset TLS from Windows that
night. Big data lives in `C:\Users\Its4a\wake-train` (about 20 GB, outside this store).

At the end it renders the wake phrases and near-misses in every installed Windows voice and runs them through the
model. If it fires on at least half the wake phrases and never on the others, it copies the model to
`models/hey_claude.onnx`, and `voice_router.py` uses it from then on without a flag. Otherwise it saves
`models/hey_claude.candidate.onnx` and the launcher stays on "hey jarvis". Either way the result is in
`wake_train/REPORT.md` and `C:\Users\Its4a\wake-train\DONE.json`. Re-running `wake_train/launch.ps1` resumes a run
that stopped.

## Live changes, no restarts (reload.py)

`voice_router.py` runs as a supervisor with the server as its child, so nothing needs a manual restart:

| change | what happens | measured 2026-09-29 |
|---|---|---|
| `settings.json` (speed, voice, eot, hold_s, lull_s, wake_threshold, ...) | applied in about a second; speech output picks it up from the next sentence, speech input between turns | note on the page 1 s after saving; next sentence connected at speed 1.5 |
| `voice_prompt.md`, router `CLAUDE.md`, `model`/`effort` in settings | the router process restarts on the same session, once idle | about 1 s; it still remembered a word from before |
| any `*.py` here | must pass `--selftest`; then, once idle, the server swaps itself out, same session; a failing selftest keeps the old code and says so | about 23 s (18 s of selftest); memory intact |
| `page/index.html` | the page reloads itself, never mid-sentence | reload sent at once |
| a crash | the supervisor starts it again on the same session in about 2 s; after 3 quick crashes it waits for the next code change | killed the server: back in 6 s, memory intact |

"Idle" also means no background job (a route.py dispatch) is running in the router process, since restarting it would kill the job; the page says "update ready; applies when the running job finishes". Touching `router/log/voice/restart-now` skips that wait. The router knows about `settings.json` (voice_prompt.md) and can edit it itself when he says "talk faster".

## Listening: hands-free or push-to-talk, and what reaches Deepgram (listen.py)

`settings.json` `listen` is `hands-free` (wake word, then open until a lull) or `push-to-talk` (only while the key is
held). Shift+Pause, the tray's "Push to talk", the page's settings, or asking the router switches it. The key
(`ptt_key`, default Right Ctrl; any of rctrl, capslock, mouse4, f13, ...) works in both modes: holding it takes the
floor (stops the voice) and, in hands-free, also wakes it. A tap shorter than 0.18 s is ignored, so Right Ctrl in a
shortcut doesn't trigger it. Release ends the turn at once; a pause while holding stays one turn.

Deepgram bills per streamed second. In hands-free, Silero VAD (CPU, 0.7 ms a frame) gates the open mic: audio streams
only while it hears speech, for `vad_hangover_s` (1.5 s) after, and while Deepgram is mid-turn. The half second before
speech is sent first, so the first syllable isn't lost; an idle socket is closed after 8 s and reopened on speech.
When a background job lands, the router speaks up unasked (it opens the conversation itself, no wake word needed)
after a soft chime; with the window closed, Windows plays the chime.

| check, 2026-09-29, live against Deepgram with a synthetic voice | result |
|---|---|
| hands-free, 22.3 s of audio with one spoken question | 6.1 s streamed (73% less); transcript word for word, first syllable kept |
| push-to-talk on a test key (F24): hold, speak, release | turn sent 0.24 s after release |
| the same sentence spoken without the key | nothing sent |
| speaker bleed in his session so far | 0 of 43 turns and 0 of 16 cut-ins were its own voice (all 16 were him) |

## Talking while it works, the receipt tick, SILENT (2026-09-29)

- Once the router has called a tool in a turn, talking stops its voice but not its work. His words go in as
  `(voice, while you were working) ...`; the router process takes them in at the next tool boundary within the same
  turn (probe_midturn.py), and the router decides whether to change course. Only an explicit stop at the start of
  what he says ("stop", "cancel", "hold on", "hang on", "never mind", "wait wait") interrupts the work. Before any
  tool call, a cut-in works as before. The old behaviour also caused the "rejected" tool call he saw: the interrupt
  landed mid-tool-call ("The user doesn't want to proceed with this tool use"). Live check: a 10 s tool call ran to
  the end while he asked "what is two plus two?"; the closing line answered both.
- A soft tick plays the moment a voice turn is committed, before any thinking or tool call (`ack` in settings.json
  turns it off). The spoken "heard you" line stays as is; it was silent for about half his turns today (skipped as
  late, superseded, or wrongly judged not addressed to it), so the tick is the dependable receipt.
- Replies that are exactly `SILENT` don't show on the page; the logs keep them.

## From anywhere: the Discord voice call (discord_voice.py), and the screen helper (screen.py)

Join any voice channel in the "hi claudius" server (from the phone, the laptop, anywhere) and claudius's bot follows
you in; leave and it leaves. While you're in the call it is the voice router's page: your audio is the mic, its voice
plays into the call, the desktop window steps aside (its page says so) and takes over again when you leave. Same
router session, same conversation. Turns arrive as `(voice on Discord)` so the router knows the screen can't reach you.

It runs as its own detached process in its own venv (`C:\Users\Its4a\voice-discord\.venv`: zacker150's discord.py
fork plus discord-ext-voice-recv, which decrypts Discord's end-to-end voice encryption (DAVE, required on every voice
channel since March 2026); claudius's own discord.py is untouched). The server starts it, adopts it across reloads
(`log/voice/discord.pid`), restarts it when `discord_voice.py` changes, and stops it on a real quit. It logs in as
claudius in a second gateway session that only does voice. Log: `router/log/voice/discord.log`.

Cost: Discord sends your audio only while you talk; the bridge fills the gaps with silence on a steady 80 ms clock
(Deepgram needs to hear a turn end), and the server's voice detector keeps silence from reaching Deepgram, exactly as
on the desktop. So Deepgram bills your speech plus about 1.5 s after each utterance; the call itself is free.

Verified 2026-09-29: the bridge joins, completes the voice handshake, becomes the active page, and the router's reply
(4.6 s) went to the call and not the desktop; 45 s of silence frames opened no Deepgram stream. NOT verified: your
voice arriving through Discord (needs a person in the call), and the reply audible on your end: alone in the channel
the log says "Dropping voice frames while waiting for the DAVE group to become ready", so the first real call is the test.

### Text in Discord (2026-10-10: "take an input from, like, text in Discord")

Type in #general of the "hi claudius" server, from anywhere, call or no call: it reaches the same router session as a
turn labelled `(text on Discord)`, and the answer is posted back in #general. It is said out loud as well only when
you're in the Discord call; from the phone with no call open the desktop speakers stay quiet. `[[screen]]` blocks
arrive as code blocks under a small "on screen" label, long replies are split under Discord's 2000 characters, attachments are saved to
`router/log/voice/discord-uploads/` and their path handed to the router. Typing while it talks cuts it off like typing
on the page; a question that needs your OK is asked in #general too and a typed yes or no answers it; out of usage is
said there.

Only your own messages count (Discord user id, checked in the bridge), only that channel, and not `!` commands. It
rides its own always-on socket from the bridge to the server (`/dtext`, this machine only) and is never the page, so
it can't take the mic or the voice. claudius is muted in #general (`phone-bridge/.discord-muted.json`) so only one of
them answers: delete that channel id from the file, or type `!unmute` there, and claudius answers again (then both
do). claudius still works in the voice channel's chat and in direct messages; `!steward` and `!new` don't work in
#general while it is muted, and claudius's own unprompted posts there (geofence notes, delegate results) still appear.

Replies stream there (2026-10-13: "messages here on discord stream and its just like the voice verison"): the message
appears with the first finished sentence and is edited as each further sentence or `[[screen]]` block is written, at
most once a second; what the router says after a tool call is a new message. The text is the reply itself, the words
the voice speaks, so nothing is written twice. `discord_mirror` in `settings.json` picks which replies go there:
`"away"` (the default) is answers to your Discord text, everything said while you're on the Discord call, and
everything said unasked (a job landed); `"all"` adds replies to the desktop mic and page; `"typed"` is only answers
to your Discord text. The label is `SCREEN_LABEL` in `speech.py`. Server side `Harness.dstream`, bridge side
`TextLink.pump`; a bridge that hasn't said it can edit (`hello` on `/dtext`) gets each message once, whole.

The router can also post there by itself (2026-10-11: "message me everything cool u find on discord"), from any
turn, with no message from you first: `curl -s http://127.0.0.1:8790/discord --data-binary @- <<'EOF' ... EOF` (the
body is the message; this machine only; it sends, it lets nobody talk to the router). It answers `posted to #general
(N characters, M message(s))` only after the bridge confirms Discord took every piece; otherwise a line starting
`NOT SENT` (the text link is down, Discord refused it, empty or over 20000 characters) or `UNCONFIRMED` (the bridge
didn't answer within 10 s). Each attempt is a `discord_post` row in the voice log.

`discord_post.py` (run with the Discord venv's python, message on stdin or `--file`) is the same thing without
needing the server: it tries the route, and when the server has no such route yet (a reload waits for every running
job), isn't running, or reports its text link down, it posts directly through Discord's API as the bot. It does not
resend after `UNCONFIRMED`. `--selftest` covers the choice between the two paths.

`curl -s http://127.0.0.1:8790/screen` prints the path of a JPEG of both monitors downscaled to 1600 px wide
(about 0.2 s; was about 5 s via a cold PowerShell capture); `?monitor=1|2`, `?full=1`. The router reads the file.

### Phone camera (2026-12-14)

Hunter, 2026-10-11: "can you make it so the Discord agent has the ability to see my camera ... The idea is that it's,
like, on my phone." Discord bots cannot receive video, so the photo goes through the phone bridge instead.

- On the iPhone (Tailscale on): open `http://<your-tailscale-ip>:8377/cam` in Safari, tap **Take a photo**, shoot, tap Use
  Photo. The page shrinks it to 1600 px wide in the browser (which also turns HEIC into JPEG) and posts it; "sent" means
  it landed. Add it to the Home Screen (Share, Add to Home Screen) for one tap. Then say "look at this".
- The bridge (`tools/phone-bridge/server.py`, `POST /cam`, field `photo`, no token: tailnet-only like `/spar`) turns it
  upright from EXIF, downscales to 1600 wide, saves `cam-<date>-<time>.jpg` in
  `C:\Users\Its4a\Downloads\hunter-agents\router\log\voice\cams`, keeps the newest 20, and returns the path.
  By hand: `curl -F "photo=@x.jpg" http://<your-tailscale-ip>:8377/cam`.
- `curl -s http://127.0.0.1:8790/cam` prints the newest photo's path and its age in seconds (`?json` for both as JSON;
  404 when there is none). The router reads the file, as with `/screen`. `screen.newest_cam()` does the lookup and is
  in the screen selftest.
- Later step, not built: a live camera view needs `getUserMedia`, which iOS Safari allows only over HTTPS (or
  localhost). That means a certificate on the bridge, e.g. `tailscale serve` / `tailscale cert` for the machine's
  `*.ts.net` name; then the page can grab frames every few seconds instead of one photo per tap.

## After the first Discord call (2026-09-29)

- On the call, the spoken "heard you" line is the receipt: it plays at once, before the answer, instead of the tick
  (the tick plays only when there is no line: late, or the echo lane judged the words not addressed to it). On the
  desktop nothing changes: tick first, then the line if the router is slow to start. The first call had no line at
  all: labelling his turns "voice on Discord" had switched the echo off.
- Landed jobs survive restarts (`jobs.py`): every route.py dispatch the router starts is kept in
  `router/log/voice/jobs.json`; route.py's pointer row in the router's MEMORY.md marks it landed or paused; if the
  router process got no task notification for it within 25 s (it was restarted in between), the harness tells the
  router, which announces it with the chime like any landed job. The 14:52 Discord run was lost this way: a live
  reload shut the router process down 5 s after it had started that dispatch.
- The page keeps the transcript in order across server reloads: the server sends a boot id, and on a new one the page
  starts fresh reply and sentence numbering. Before, a new reply 1 was appended inside the old reply 1, far up the
  page (the "I've also sent out the fix" line), and new sentences under the old cut-in marker were dropped unheard.

## Computer use (desktop.py, POST /act)

One call runs a batch of actions on his desktop and returns one screenshot:
`curl -s http://127.0.0.1:8790/act -d '{"actions": [{"click": [812, 440]}, {"type": "hello"}, {"key": "enter"}]}'`.
Coordinates are pixels in the last screenshot the router saw in the same space (all monitors by default; `"space":
"1"`/`"2"`; `"full": true`), mapped through the geometry recorded with that screenshot. Actions: click (right,
double), move, drag, scroll, type (Unicode), key combos, wait, focus a window by title. Input goes through Windows
SendInput directly.

Why not Windows-MCP 0.8 (measured 2026-09-29): no batching (a model round trip per click), a no-op mouse move took
about 510 ms, its UI-tree snapshot 1.2 s warm and 12.9 s cold, and the voice router runs without MCP. Here an action
takes milliseconds and the screenshot about 0.3 s. Its UI-tree snapshot (clicking by element name) is the thing
worth borrowing if pixel clicks turn out imprecise.

Guards: a batch stops if the real cursor leaves where the last pointer action put it (he grabbed the mouse, at the
desk or through Jump Desktop), and the page says so. It refuses while the session is locked (Windows 11's lock
screen runs on the normal desktop, so this reads the session's lock flag) and when the monitor layout changed since
the screenshot. Input can't reach elevated windows. The router asks before sending, buying, deleting or submitting.

Tests: `desktop_test.py` (offline, in `--selftest`: mapping onto his left-hand portrait monitor, the mouse-grab stop,
lock and layout refusals). `desktop_live_check.py` is the live check: it opens its own test window, drives it through
/act and reads back what arrived. It has not run yet: the PC was locked during the build.

## The Jev fast lane (fastlane.py, POST /fast; uia.py, GET /elements; jev.py)

jev-ultrafast (browser-use, MIT) done for Windows. The router hands over a goal plus the strings it may type; each
step reads the window's controls through UI Automation (uia.py: one cached bulk query, 17-90 ms warm), asks TypeSafe's
Jev one request with four questions (operation, target control, key, which string), then acts through desktop.py. No
screenshot until the end. Jev writes no text, so no second model is needed. It stops when Jev says done or blocked,
when confidence is low, when the window exposes no controls (Steam and Discord show none to UI Automation; games and
canvases likewise), when he moves the mouse, or at max_steps.

Measured 2026-09-29: a Jev decision 116-252 ms; about 2,400 input tokens a step on a 71-control window, so about
$0.0001 a step ($0.042 per million input tokens, output free). The read-only dry run on his Apple Music window picked
correctly for "search for Frank Ocean" (type into Search, 0.82/0.92), "open my playlists" (click Playlists,
0.76/0.72) and "send an email to my mom" (blocked, 0.54). Not yet run with real input: the PC was locked.

The key is TYPESAFE_API_KEY (user environment, or `C:\Users\Its4a\.secrets\typesafe.env`), read at call time and
never logged; /fast logs the names of the strings, not their values. A scan of both repos found it in no file.
`fastlane_dryrun.py` shows what Jev would do on a window without touching anything.

## The Copilot key: tap to talk, tap to end the turn (listen.TapKey)

The Copilot key is keyboard firmware for an instant Win+Shift+F23, too quick for the hold-to-talk poll, and Windows
opened Settings > Keyboard on each press ("Customize Copilot key" had nothing chosen). A low-level keyboard hook in
the server now swallows the F23, so Windows never sees the combo, and taps an unassigned key (vkE8) while Win is still
down, so Win's release doesn't open Start (AutoHotkey's trick). One tap starts talking (rising cue, it takes the floor
like holding Right Ctrl), the next ends the turn at once, in hands-free too; after 2 minutes without the second tap
it ends the turn itself. `talk_key` in settings.json ("copilot", another key name, or "off"); Right Ctrl hold is
unchanged (`ptt_key`). While the server isn't running, the key does what Windows does with it.

Tested offline (the tap logic: Copilot's Win+Shift+F23, auto-repeat, our own injected input, off; the toggle in the
harness) and the hook installs. Not yet tested with the real key: the PC was locked, and while it's locked keyboard
input goes to the sign-in screen, which no user hook sees. `python tapkey_test.py --live` checks the hook with a bare
F23 once it's unlocked.

## Right Ctrl as a tap, ducking, and permission questions (2026-09-29)

- `talk_key: "copilot, rctrl"`: Right Ctrl toggles too (listen.ModTap). It counts only as a clean tap: down and up
  within 0.45 s with no other key or mouse button pressed meanwhile, so Ctrl+C or Ctrl+click never toggles. Right Ctrl
  hold is off (`ptt_key: off`).
- While he talks (toggle or hold), his other apps drop to a quarter of their volume, each app's own level put back
  after (audiowatch.Ducker; not the voice page, this server or System Sounds). An app he adjusts meanwhile keeps his
  setting; the ducked levels are kept in `router/log/voice/ducked.json` so a crashed server's successor restores them.
  `duck: false` turns it off. Checked live on a test tone: 1.0 to 0.25 in 89 ms, back to 1.0.
- Permission questions reach him. Recursive deletes and history-changing git used to be hard denies in the voice router
  (the "Permission to use PowerShell ... has been denied" he saw, no prompt anywhere). They are now "ask" rules, and the
  router process runs with `--permission-prompt-tool stdio`: the CLI sends the question to the harness, which shows the
  command on the page (Allow / Deny) and asks out loud; a yes allows, anything else denies with his words as the reason,
  a click works, no answer in 5 minutes denies. Checked live: a recursive delete of a scratch folder was asked, "yes"
  answered it, it ran.

## His audio devices, and the fixes they needed (2026-09-29)

His default output is "Speakers (NVIDIA Broadcast)", a virtual device: apps play into it and the NVIDIA Broadcast app
re-plays the mix onto "Speakers (Realtek)". Six output devices are active (Samson Q2U headphones, Realtek digital,
Realtek speakers, NVIDIA Broadcast, the X27U monitor, the Jump Desktop virtual speaker). What that broke, and the fix:

- The watcher read only the default device and saw NVIDIA Broadcast.exe carrying everything, the voice page included:
  the router's own voice switched push-to-talk on, over and over. It now reads every output device and ignores relays
  (`RELAYS`: NVIDIA Broadcast, Voicemeeter, ...) and sees the apps behind them (Apple Music's AMPLibraryAgent,
  python.exe for a test tone). 4.8 ms a read.
- A lyric got through as a turn during a quiet passage: now an app that was loud in the last 60 s and still has its
  stream open counts as still playing.
- Ducking covers every device and never ducks a relay (that would duck the router's voice).
- Back to hands-free now opens the conversation (it used to want the wake word), and switches are shown on the page
  ("♪ other sound · tap to talk"), not said.
- Reloads wait while he's talking (a reload mid-duck could have lost the restore).
- A tapped turn (Copilot or Right Ctrl) ends by itself at Deepgram's end of turn; after "um, and" it waits hold_s,
  still listening; a second tap ends it at once. `toggle_autoend: false` goes back to tap-to-end only.

## Push-to-talk while other sound plays (audiowatch.py)

A thread reads every Windows audio session's peak meter four times a second (0.7 ms a read with the session manager
kept). Not counted: the voice page's own Chrome (its hunter-voice profile), this server (its chime), System Sounds.
When another app has made sound for 1.5 s (dips under 0.6 s don't reset it: speech in a video), push-to-talk comes
on; 8 s after it stops (longer than a gap between songs), hands-free comes back. Each switch is said out loud in one
line and shown on the page. It never switches mid-sentence. The saved `listen` setting isn't touched; Shift+Pause, the
tray or the page switches what is in effect, and a manual choice wins until the other sound stops. On the Discord call
push-to-talk doesn't apply, so nothing is announced there. `auto_ptt: false` in settings.json turns it off.
Checked live 2026-09-29: a quiet tone from another process switched it on 2.0 s after it started and back off 8.0 s
after it ended.

## Nudges while he games (presence.py, presence.json; 2026-12-13)

Hunter, 2026-09-29: "if I'm just, like, playing games when I should be, like, doing things, then maybe you can, like,
send me a nudge ... only certain times. Like, not always because, like, some breaks are good." Every 30 s the server
reads the foreground window's title and process (desktop.py's user32 handles; for Arc, whose window is always titled
"Arc", the page title by one UI Automation query on the UIA thread) and classes it work, games, media or other from
presence.json. No screenshots, nothing installed. A nudge is the soft chime plus one spoken line through `speak`
(reply "notice") naming one thing, from the first of these that has anything: his own `next` list in presence.json,
then the open items of his todo list (`hunter-global/thinking/todo.md`, the file #todo in Discord mirrors: top-level
items under a heading starting "open", not checked or struck through), then LEDGER.md's open rows that wait on him,
then the backlog's next ready item. Inside that source it names the least recently named item, so it rotates; health
and appointment items are left out. List items are read back as "one from your list: ...". It does not open the
conversation; say the wake word to answer.

Every sample writes one row to `router/log/voice/presence.jsonl`: `ts cls proc title streak_min nudge why src`, plus
`say` and `spoken` on a nudge. `why` is the first rule that said no, in this order: kill file, hours, not games or
media now, streak too short, quiet after contact, call, daily cap, gap, router busy, no page. About 0.6 MB a day.
State that must survive a reload (today's nudges, his last contact, the current run) is in `presence-state.json`
beside it. **Off switch:** create `router/log/voice/no-nudge` (any content); delete it to turn nudges back on.

presence.json keys (read at every sample, so edits apply at once):

| key | default | meaning |
|---|---|---|
| `hours` | `["10:00", "22:00"]` | local times nudges may happen; an end before the start wraps past midnight; equal = all day |
| `sample_s` | 30 | seconds between samples |
| `streak_min` | 45 | minutes of games or media in a row, with no work window between, before a nudge |
| `other_break_min` | 15 | an "other" or away stretch this long also starts the count over (a gap in samples over 3 x `sample_s` does too) |
| `away_idle_min` | 10 | no keyboard or mouse input this long (or a locked screen) counts as away, not play |
| `quiet_after_contact_min` | 20 | no nudge this soon after he starts the router, says the wake word, or says or types anything to it |
| `max_per_day` | 2 | nudges per calendar day |
| `gap_min` | 90 | minutes between nudges |
| `speak` | true | false = log-only: the row still says `nudge: true` and what it would have said, with `spoken: false` |
| `browsers` | chrome, msedge, Arc, ... | processes classed by their page title, never by process name |
| `read_page_title` | `["Arc.exe"]` | browsers whose window title hides the page: read it through UI Automation |
| `classes.work/games/media.process` | seeded | exe names, `*` wildcards, any case. Seeded from what held the mic or played sound in his logs: VALORANT, Marathon, The Finals (Discovery.exe), Fortnite, any `*-Win64-Shipping.exe`, Steam, Riot and Epic launchers; Apple Music, Spotify |
| `classes.work/games/media.title` | seeded | text anywhere in the title, any case. Work: Claude Code, VS Code, Canvas, Instructure, Overleaf, GitHub, Supabase, Google Docs/Sheets, arXiv (plus Claude, VS Code, Cursor and terminal processes). Media: YouTube, Twitch, Netflix, Reddit, X and the like |
| `call_apps` | Discord, Zoom, Teams, Slack, Webex | an app here holding the microphone (Windows' own mic-in-use record) means a call: silent. Discord should hold it only in a voice channel (its entry read idle on 2026-12-13 with Discord open; not yet checked inside a channel) |
| `call_titles` | Zoom Meeting, Meet -, ... | a foreground title with this text also means a call |
| `next` | `[]` | an override, said before the todo list while it has anything, e.g. `["the CS 342 problem set"]`; empty means the todo list decides |

The Discord bridge being the router's page also counts as a call. A known app decides by process
("youtube_dl.py - Visual Studio Code" is work); a browser decides by page title.

    python presence.py now                   one sample: process, title, class, who holds the mic
    python presence.py watch --minutes 2     the real sampler and rules, log-only, rows marked src "cli" (router state untouched)
    python presence.py test                  the offline test with a fake window feed (also part of --selftest)

presence.py is not in reload.py's CODE list, so an edit to it alone loads at the next reload some other file
triggers (or touch voice_router.py); presence.json needs no reload.

## Failure modes to watch

- **Other programs' audio (videos, games, calls).** The browser's echo cancellation removes only this page's own
  voice (measured above: it has never heard itself so far). Anything else playing through the speakers reaches the
  mic like a person in the room; in hands-free it gets transcribed, and the router usually answers SILENT. Use
  push-to-talk then, or headphones. A real fix would feed the system's audio output to an echo canceller as a
  reference (WASAPI loopback); not built.
- Deepgram is verified live with a synthetic voice (Aura-2 clips fed to the page as the mic), not yet with yours.
  Flux sends a turn's first words as an `Update` before `StartOfTurn`; the cut logic depends on that order.
- Wake word: checked only on Windows SAPI speech (fires on "hey jarvis", not on other sentences or "hey claude").
  Your voice through the Q2U, the room, and the speakers playing its own voice are untested. If it misses you or
  fires on its own, move `--wake-threshold` (0.5) first; then Porcupine behind the same `Wake` class. A real
  "hey claude" needs a trained model (openWakeWord's synthetic-voice recipe), passed as `--wake-model path.onnx`.
- "Heard up to here" is estimated from playback time within a sentence (exact with the browser voice).
- Flux may close its socket while muted; the next audio reconnects and replays up to 4 s of what was said meanwhile.
- The first echo of a session is cold (about 1.5 s) and is usually dropped as late.
- Permissions: the voice router can't show approval prompts, so it runs with Bash and PowerShell allowed whole plus
  the coding domain's deny list (no git commit/push/reset/checkout, no recursive deletes), acceptEdits. That is wider
  than the typed router, which prompts.
- Each launch is a fresh router session unless `--resume-last`; a long one grows context like any router session.

## Files

    voice_router.py   server, turn logic, Deepgram sockets, hotkey, logs, bench, report, selftest
    talker.py         the router process (router_cmd) and the Haiku echo lane
    speech.py         what gets spoken, backchannels, the spoken mute, SILENT
    wake.py           the wake word (openWakeWord, CPU); `python wake.py --check` renders test phrases and feeds them
    listen.py         the push-to-talk key watcher and the voice detector that gates the stream to Deepgram
    reload.py         live settings and reloads; settings.json holds the live settings
    voice_prompt.md   voice-mode rules appended to the router
    keyterms.txt      words Flux should not mishear (edit freely)
    page/index.html   the page: orb and captions, mic, VAD and ducking, playback, replies, jobs, settings, text box
    shell.py          the app window (Chrome app mode, direct launch), tray icon, start at login
    probe_claude.py   the stream-json checks this design rests on (latency, interrupt, background turns)
    presence.py       the nudge watcher: foreground window every 30 s, the rules, presence.jsonl; presence.json its config

Logs: `router/log/voice/<date>/<time>-voice.{md,jsonl}`; one pointer row per session in `router/.memory/MEMORY.md`.
