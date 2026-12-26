"""Wake word, on CPU, nothing leaves the PC. One engine behind one class, so it can be swapped (Porcupine) later.

    python wake.py --check     render phrases with Windows SAPI, feed them through, print which fire

Engine: openWakeWord (onnx). Stock model "hey_jarvis" until a custom "hey claude" model is trained
(openWakeWord's synthetic-speech training recipe); pass its .onnx path as --wake-model then.
Input: 16 kHz mono int16, any chunk size; the model steps on 80 ms (1280 samples).
"""
from __future__ import annotations

import re, sys, time
from pathlib import Path

import numpy as np

# what the transcript may start with when the wake word is still in the audio sent to speech-to-text
WAKE_PREFIX = re.compile(r"^\s*(?:hey|hi|okay|ok)[,\s]+(?:claude|clyde|cloud|jarvis|jervis)\b[\s,.!?]*", re.I)


def strip_wake(text: str) -> str:
    return WAKE_PREFIX.sub("", text, count=1)


class Wake:
    def __init__(self, model="hey_jarvis", threshold=0.5, refractory_s=2.0):
        from openwakeword.model import Model
        from openwakeword.utils import download_models
        if not Path(model).exists():
            download_models(model_names=[model])
        self.m = Model(wakeword_models=[model], inference_framework="onnx")
        self.threshold, self.refractory_s = threshold, refractory_s
        self.buf = np.zeros(0, dtype=np.int16)
        self.last_fire = 0.0
        self.last_score = 0.0

    def feed(self, pcm: bytes) -> bool:
        """True once when the wake word is heard."""
        self.buf = np.concatenate([self.buf, np.frombuffer(pcm, dtype=np.int16)])
        fired = False
        while len(self.buf) >= 1280:
            frame, self.buf = self.buf[:1280], self.buf[1280:]
            scores = self.m.predict(frame)
            self.last_score = max(scores.values())
            now = time.monotonic()
            if self.last_score >= self.threshold and now - self.last_fire > self.refractory_s:
                self.last_fire, fired = now, True
        return fired

    def reset(self):
        self.m.reset()
        self.buf = np.zeros(0, dtype=np.int16)


def sapi_wav(text: str, path: Path):
    """16 kHz mono 16-bit WAV of text in the default Windows voice."""
    import subprocess
    ps = ("Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
          "$f = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono); "
          f"$s.SetOutputToWaveFile('{path}', $f); $s.Speak('{text}'); $s.Dispose()")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))  # tests and checks never flash a window


def check() -> int:
    import tempfile, wave
    d = Path(tempfile.mkdtemp(prefix="vr-wake-"))
    cases = [("hey jarvis", True), ("hey jarvis, how is the sweep going", True),
             ("so I was thinking about the steering experiment", False), ("hey claude", False),
             ("can you pass me the salt", False)]
    w = Wake()
    ok, t_total, frames = 0, 0.0, 0
    for text, want in cases:
        p = d / (re.sub(r"\W+", "_", text) + ".wav")
        sapi_wav(text, p)
        with wave.open(str(p)) as f:
            pcm = f.readframes(f.getnframes())
        pcm = b"\0" * 16000 + pcm + b"\0" * 32000  # half a second before, a second after
        w.reset(); w.last_fire = 0.0
        fired, peak = False, 0.0
        for i in range(0, len(pcm), 2560):
            t = time.perf_counter()
            fired |= w.feed(pcm[i:i + 2560])
            t_total += time.perf_counter() - t; frames += 1
            peak = max(peak, w.last_score)
        mark = "ok  " if fired == want else "MISS"
        ok += fired == want
        print(f"{mark} {text!r:48} fired={fired} peak={peak:.2f}")
    print(f"wake check: {ok} of {len(cases)} as expected; {1000 * t_total / frames:.2f} ms CPU per 80 ms frame")
    print("strip_wake:", repr(strip_wake("Hey Jarvis, how's the sweep?")), repr(strip_wake("hey claude what's up")))
    return 0 if ok == len(cases) else 1


if __name__ == "__main__":
    sys.exit(check() if "--check" in sys.argv else 0)
