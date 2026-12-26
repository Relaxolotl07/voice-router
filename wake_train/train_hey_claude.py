"""Train the "hey claude" wake word end to end, unattended. Resumable: every stage skips work already on disk.

    python train_hey_claude.py            full run (started overnight 2026-09-29 by a one-shot scheduled task)
    python train_hey_claude.py --smoke    tiny sizes, stand-in features, separate folder; proves the pipeline runs

Recipe: openWakeWord's automatic_model_training notebook (Piper LibriTTS-R synthetic speech, MIT room impulses,
AudioSet background, ACAV100M precomputed negatives, openwakeword/train.py), adapted for Windows (compat.py,
generate_samples.py) with Hugging Face downloads going through WSL (download.sh).
Big data lives in C:\\Users\\Its4a\\wake-train (outside the autocommitted store). Output:
  voice-router/models/hey_claude.onnx     if the model passes the check below; voice_router.py picks it up by itself
  voice-router/models/hey_claude.candidate.onnx  if it trained but failed the check (the launcher stays on hey jarvis)
  voice-router/wake_train/REPORT.md       what ran, the numbers, the verdict
  C:\\Users\\Its4a\\wake-train\\DONE.json      done marker (status "installed", "candidate" or "failed")
"""
import datetime, json, shutil, subprocess, sys, time, traceback
from pathlib import Path

import yaml

HERE = Path(__file__).parent.resolve()
MODELS = HERE.parent / "models"
WORK = Path(r"C:\Users\Its4a\wake-train")
DATA = WORK / "data"
PY = sys.executable
SMOKE = "--smoke" in sys.argv
RUN = WORK / ("smoke" if SMOKE else "run")
LOG = RUN / "train.log"
ACAV = DATA / "openwakeword_features_ACAV100M_2000_hrs_16bit.npy"
VALID = DATA / "validation_set_features.npy"
SIZES = {ACAV: 17280000128, VALID: 184836608}
NEGATIVES = ["hey cloud", "hey clyde", "hey claudia", "hey clod", "hey claw", "hey clown", "hey god", "hey lord",
             "hey clive", "hey glad", "okay cloud", "hey google", "hey siri", "alexa", "hey jarvis", "play clawed",
             "a claude model", "ask claude", "claude code", "hey, call it"]
# rendered with the Windows voices and fed through the finished model; the model is installed only if it passes
CHECK_POS = ["hey claude", "hey claude, how is the sweep going", "hey claude what time is it"]
CHECK_NEG = ["hey cloud", "hey clyde", "I asked claude about it yesterday", "hey jarvis", "hey google",
             "so the steering vector changes the residual stream", "can you pass me the salt", "okay, clawed back"]


def log(msg):
    line = f"{datetime.datetime.now():%H:%M:%S} {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def status(**kw):
    p = RUN / "status.json"
    s = json.loads(p.read_text()) if p.exists() else {}
    s.update(kw, updated=datetime.datetime.now().isoformat(timespec="seconds"))
    p.write_text(json.dumps(s, indent=1))


def run(cmd, cwd=None, timeout=None, env=None):
    log("$ " + " ".join(map(str, cmd)))
    import os
    with open(LOG, "a", encoding="utf-8") as fh:
        r = subprocess.run(list(map(str, cmd)), cwd=cwd, stdout=fh, stderr=subprocess.STDOUT, timeout=timeout,
                           env={**os.environ, "PYTHONIOENCODING": "utf-8", **(env or {})},
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if r.returncode:
        raise RuntimeError(f"exit {r.returncode}: {cmd[1:3]}")


def downloads():
    script = "/mnt/c" + str(HERE / "download.sh").replace("\\", "/")[2:]
    for attempt in range(1, 4):
        ok = all(p.exists() and p.stat().st_size == n for p, n in SIZES.items()) \
             and len(list((DATA / "audioset_parquet").glob("*.parquet"))) >= 2 and len(list((DATA / "mit_rirs").glob("*.wav"))) >= 270
        if ok:
            return
        log(f"downloads incomplete, attempt {attempt}")
        subprocess.run(["wsl.exe", "-d", "Ubuntu", "--", "bash", "-c", f"sed -i 's/\\r$//' {script}; bash {script}"],
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                       stdout=open(LOG, "a", encoding="utf-8"), stderr=subprocess.STDOUT, timeout=4 * 3600)
    raise RuntimeError("downloads still incomplete after 3 attempts")


def config():
    if SMOKE:  # a small slice of the validation features stands in for the 17 GB negatives file
        import numpy as np
        small = RUN / "smoke_features.npy"
        if not small.exists():
            np.save(small, np.load(VALID, mmap_mode="r")[:20000].astype(np.float16))
    cfg = {
        "model_name": "hey_claude", "target_phrase": ["hey claude"], "custom_negative_phrases": list(NEGATIVES),
        "n_samples": 300 if SMOKE else 20000, "n_samples_val": 100 if SMOKE else 2000,
        "tts_batch_size": 50, "augmentation_batch_size": 16,
        "piper_sample_generator_path": str(HERE), "output_dir": str(RUN / "out"),
        "rir_paths": [str(DATA / "mit_rirs")], "background_paths": [str(DATA / "audioset_16k")],
        "background_paths_duplication_rate": [1],
        "false_positive_validation_data_path": str(VALID), "augmentation_rounds": 1,
        "feature_data_files": {"ACAV100M_sample": str(RUN / "smoke_features.npy" if SMOKE else ACAV)},
        "batch_n_per_class": {"ACAV100M_sample": 1024, "adversarial_negative": 50, "positive": 50},
        "model_type": "dnn", "layer_size": 32, "steps": 400 if SMOKE else 50000,
        "max_negative_weight": 1500, "target_false_positives_per_hour": 0.2,
    }
    p = RUN / "hey_claude.yaml"
    p.write_text(yaml.dump(cfg))
    return p


def fix_rates():
    """Clips the generator wrote at 22.05 kHz (including any from a run that died mid-stage) -> 16 kHz."""
    from generate_samples import fix_rate
    out = RUN / "out" / "hey_claude"
    for d in out.iterdir() if out.exists() else []:
        if d.is_dir() and (n := fix_rate(d)):
            log(f"resampled {n} clips to 16 kHz in {d.name}")


def stage_done(name, cfg) -> bool:
    out = RUN / "out" / "hey_claude"
    if name == "generate":
        want = {"positive_train": cfg["n_samples"], "negative_train": cfg["n_samples"],
                "positive_test": cfg["n_samples_val"], "negative_test": cfg["n_samples_val"]}
        have = {k: len(list((out / k).glob("*.wav"))) if (out / k).exists() else 0 for k in want}
        log(f"clips {have}")
        return all(have[k] >= 0.95 * want[k] for k in want)
    if name == "augment":
        return (RUN / "augment.ok").exists() and all(
            (out / f"{s}_features_{t}.npy").exists() for s in ("positive", "negative") for t in ("train", "test"))
    if name == "train":
        return (RUN / "out" / "hey_claude.onnx").exists()
    return True


def check(model_path):
    """Windows voices saying the phrases, each with silence around it, through the trained model."""
    sys.path.insert(0, str(HERE.parent))
    import wave
    import numpy as np
    from wake import Wake
    voices = subprocess.run(["powershell", "-NoProfile", "-Command",
                             "Add-Type -AssemblyName System.Speech; (New-Object System.Speech.Synthesis.SpeechSynthesizer)"
                             ".GetInstalledVoices() | % { $_.VoiceInfo.Name }"], capture_output=True, text=True,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.split("\n")
    voices = [v.strip() for v in voices if v.strip()]
    d = RUN / "check"
    d.mkdir(exist_ok=True)
    w = Wake(str(model_path))
    rows = []
    for voice in voices:
        for text in CHECK_POS + CHECK_NEG:
            wav = d / f"{voice.split()[1] if ' ' in voice else voice}_{abs(hash(text)) % 10**8}.wav"
            ps = ("Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                  f"$s.SelectVoice('{voice}'); "
                  "$f = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono); "
                  f"$s.SetOutputToWaveFile('{wav}', $f); $s.Speak('{text}'); $s.Dispose()")
            subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            pcm = b"\0" * 16000 + wave.open(str(wav)).readframes(10 ** 7) + b"\0" * 32000
            w.reset(); w.last_fire = 0.0
            fired, peak = False, 0.0
            for i in range(0, len(pcm), 2560):
                fired |= w.feed(pcm[i:i + 2560]); peak = max(peak, w.last_score)
            rows.append({"voice": voice, "text": text, "want": text in CHECK_POS, "fired": fired, "peak": round(float(peak), 3)})
    pos = [r for r in rows if r["want"]]
    neg = [r for r in rows if not r["want"]]
    hit = sum(r["fired"] for r in pos) / max(1, len(pos))
    false = sum(r["fired"] for r in neg)
    return rows, hit, false


def report(verdict, rows=None, hit=None, false=None, err=None, t0=None):
    lines = [f"# hey claude wake word: {verdict}", "",
             f"{'smoke run' if SMOKE else 'full run'}, finished {datetime.datetime.now():%Y-%m-%d %H:%M}"
             + (f", {(time.time() - t0) / 3600:.1f} h" if t0 else ""), "",
             f"log {LOG}", f"config {RUN / 'hey_claude.yaml'}", ""]
    if err:
        lines += ["Error:", "", "```", err[-3000:], "```", ""]
    if rows:
        lines += [f"Windows-voice check: fired on {hit:.0%} of wake phrases, {false} false fires on {sum(not r['want'] for r in rows)} other phrases.", "",
                  "| voice | text | wanted | fired | peak |", "|---|---|---|---|---|"]
        lines += [f"| {r['voice']} | {r['text']} | {'yes' if r['want'] else 'no'} | {'yes' if r['fired'] else 'no'} | {r['peak']} |" for r in rows]
        lines += ["", "Training's own validation numbers (recall, false positives per hour on ~11 h of speech and noise) are in the log's last lines."]
    (HERE / ("REPORT-smoke.md" if SMOKE else "REPORT.md")).write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    RUN.mkdir(parents=True, exist_ok=True)
    (RUN / "status.json").unlink(missing_ok=True)
    if sys.platform == "win32":  # keep the PC awake while this runs (ES_CONTINUOUS | ES_SYSTEM_REQUIRED); released at exit
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)
    t0 = time.time()
    log(f"start ({'smoke' if SMOKE else 'full'})")
    try:
        for name, fn in [("downloads", downloads), ("prep", None), ("config", None), ("generate", "--generate_clips"),
                         ("augment", "--augment_clips"), ("train", "--train_model")]:
            status(stage=name)
            log(f"== {name}")
            if name == "downloads":
                if not SMOKE:
                    downloads()
            elif name == "prep":
                import prep
                n = prep.audioset(80 if SMOKE else None)
                log(f"background clips {n}")
            elif name == "config":
                cfg = config()
            else:
                # judged by its outputs, not its exit code: after heavy Piper generation on the GPU the process has
                # died at teardown with 0xC0000409 (smoke run 2026-09-29) with every clip written; train.py resumes
                # from what exists, so a re-run finishes a stage that really was cut short
                for attempt in range(1, 4):
                    if name == "generate":
                        fix_rates()
                    if stage_done(name, yaml.safe_load(cfg.read_text())):
                        break
                    if name == "augment":  # a partial feature file makes train.py skip augmentation; clear it
                        for f in (RUN / "out" / "hey_claude").glob("*_features_*.npy"):
                            f.unlink()
                    try:
                        run([PY, HERE / "run_train.py", "--training_config", cfg, fn], cwd=RUN, timeout=10 * 3600,
                            env={"VR_OK_MARKER": str(RUN / f"{name}.ok")})
                    except RuntimeError as e:
                        log(f"{name} attempt {attempt}: {e}")
                    if name == "generate":
                        fix_rates()
                    if stage_done(name, yaml.safe_load(cfg.read_text())):
                        break
                else:
                    raise RuntimeError(f"stage {name} incomplete after 3 attempts")
        onnx = RUN / "out" / "hey_claude.onnx"
        if not onnx.exists():
            raise RuntimeError(f"training finished but {onnx} is missing")
        status(stage="check")
        rows, hit, false = check(onnx)
        passed = hit >= 0.5 and false == 0
        MODELS.mkdir(exist_ok=True)
        if SMOKE:
            verdict = f"smoke ok (check {'passed' if passed else 'failed'}, as expected at this size)"
        elif passed:
            shutil.copy(onnx, MODELS / "hey_claude.onnx")
            verdict = "installed"
        else:
            shutil.copy(onnx, MODELS / "hey_claude.candidate.onnx")
            verdict = "candidate"
        log(f"check: hit {hit:.0%}, false fires {false} -> {verdict}")
        report(verdict, rows, hit, false, t0=t0)
        status(stage="done", verdict=verdict)
        if not SMOKE:
            (WORK / "DONE.json").write_text(json.dumps({"status": verdict.split()[0], "hit": hit, "false_fires": false,
                                                        "finished": datetime.datetime.now().isoformat(timespec="seconds")}))
    except Exception:
        err = traceback.format_exc()
        log("FAILED\n" + err)
        report("failed", err=err, t0=t0)
        status(stage="failed", error=err[-500:])
        if not SMOKE:
            (WORK / "DONE.json").write_text(json.dumps({"status": "failed", "error": err[-500:]}))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
