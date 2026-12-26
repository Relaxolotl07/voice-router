"""The `generate_samples` openWakeWord's train.py imports, adapted to rhasspy/piper-sample-generator 3.x.

train.py calls generate_samples(text=..., output_dir=..., ...) with no model argument (it was written for the older
fork); this fills in the LibriTTS-R multi-speaker generator and caps speakers below the sparse tail (the generator's
README: "Setting --max-speakers to a value less than 904 is recommended").
"""
import sys
from pathlib import Path

WORK = Path(r"C:\Users\Its4a\wake-train")
sys.path.insert(0, str(WORK / "psg"))
import compat  # noqa: E402,F401  (torchaudio shims; this folder is on sys.path)
from piper_sample_generator.__main__ import generate_samples as _generate  # noqa: E402

MODEL = WORK / "psg" / "models" / "en_US-libritts_r-medium.pt"


def generate_samples(text, output_dir, **kw):
    kw.setdefault("max_speakers", 800)
    r = _generate(text=text, output_dir=output_dir, model=str(MODEL), **kw)
    fix_rate(output_dir)
    return r


def fix_rate(output_dir):
    """The LibriTTS-R generator writes 22.05 kHz; openWakeWord's augmentation requires 16 kHz (the old fork resampled)."""
    from math import gcd

    import numpy as np
    from scipy.io import wavfile
    from scipy.signal import resample_poly
    n = 0
    for p in Path(output_dir).glob("*.wav"):
        sr, x = wavfile.read(p)
        if sr == 16000:
            continue
        g = gcd(sr, 16000)
        y = resample_poly(x.astype(np.float32), 16000 // g, sr // g)
        wavfile.write(p, 16000, np.clip(y, -32768, 32767).astype(np.int16))
        n += 1
    return n
