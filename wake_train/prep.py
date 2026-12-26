"""AudioSet parquet shards -> 16 kHz mono 16-bit WAVs (background noise for augmentation). Idempotent."""
import io
import sys
from math import gcd
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq
import soundfile as sf
from scipy.io import wavfile
from scipy.signal import resample_poly

DATA = Path(r"C:\Users\Its4a\wake-train\data")


def to16k(x: np.ndarray, sr: int) -> np.ndarray:
    if x.ndim > 1:
        x = x.mean(axis=1)
    if sr != 16000:
        g = gcd(sr, 16000)
        x = resample_poly(x, 16000 // g, sr // g)
    return (np.clip(x, -1, 1) * 32767).astype(np.int16)


def audioset(limit=None):
    out = DATA / "audioset_16k"
    out.mkdir(exist_ok=True)
    n = bad = 0
    for p in sorted((DATA / "audioset_parquet").glob("*.parquet")):
        f = pq.ParquetFile(p)
        for rg in range(f.num_row_groups):
            for row in f.read_row_group(rg, columns=["video_id", "audio"]).to_pylist():
                dst = out / f"{row['video_id']}.wav"
                if dst.exists():
                    n += 1
                    continue
                try:
                    x, sr = sf.read(io.BytesIO(row["audio"]["bytes"]), dtype="float32")
                    wavfile.write(dst, 16000, to16k(x, sr))
                    n += 1
                except Exception:
                    bad += 1
                if limit and n >= limit:
                    return n, bad
    return n, bad


def rirs_ok():
    rs = list((DATA / "mit_rirs").glob("*.wav"))
    srs = {sf.info(str(r)).samplerate for r in rs[:20]}
    return len(rs), srs


if __name__ == "__main__":
    lim = int(sys.argv[1]) if len(sys.argv) > 1 else None
    print("audioset clips", audioset(lim), "rirs", rirs_ok(), flush=True)
