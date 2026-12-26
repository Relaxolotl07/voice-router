"""Make openWakeWord's 2023-era training stack run on this machine's torch 2.11 / torchaudio 2.11 (Windows).

torchaudio 2.9+ dropped set_audio_backend and moved load() onto torchcodec; speechbrain 0.5 (which openwakeword's
data.py uses for read_audio and reverberate) calls both. Import this before anything else; load() reads with soundfile.
"""
import soundfile as sf
import torch
import torchaudio

if not hasattr(torchaudio, "set_audio_backend"):
    torchaudio.set_audio_backend = lambda *a, **k: None
if not hasattr(torchaudio, "get_audio_backend"):
    torchaudio.get_audio_backend = lambda: "soundfile"


def _load(path, frame_offset=0, num_frames=-1, normalize=True, channels_first=True, format=None, **_):
    data, sr = sf.read(str(path), start=frame_offset, frames=num_frames, dtype="float32", always_2d=True)
    t = torch.from_numpy(data.T.copy() if channels_first else data.copy())
    return t, sr


class _Info:
    def __init__(self, path):
        i = sf.info(str(path))
        self.sample_rate, self.num_frames, self.num_channels = i.samplerate, i.frames, i.channels


torchaudio.load = _load
torchaudio.info = lambda path, *a, **k: _Info(path)

# train.py asks openWakeWord's feature extractor for device="gpu" (onnxruntime CUDA) whenever torch sees a GPU, and
# then passes ncpu=1. onnxruntime here is CPU-only, so that would be one thread; use CPU with most cores instead.
import os  # noqa: E402

import onnxruntime  # noqa: E402
import openwakeword.utils as _u  # noqa: E402

if "CUDAExecutionProvider" not in onnxruntime.get_available_providers():
    _init = _u.AudioFeatures.__init__

    def _cpu_init(self, *a, **k):
        k["device"], k["ncpu"] = "cpu", max(1, (os.cpu_count() or 4) - 4)
        _init(self, *a, **k)

    _u.AudioFeatures.__init__ = _cpu_init

# openwakeword.data.trim_mmap deletes the feature file while compute_features_from_generator still holds it open as a
# memmap (fine on Linux, WinError 32 on Windows). Write the trimmed copy now; swap it in from finish(), which
# run_train.py calls once train.py has returned and the memmaps are gone.
import gc  # noqa: E402

import numpy as np  # noqa: E402
import openwakeword.data as _d  # noqa: E402
from numpy.lib.format import open_memmap  # noqa: E402

_pending = []


def _trim_mmap(mmap_path):
    src = np.load(mmap_path, mmap_mode="r")
    i = -1
    while -i <= src.shape[0] and np.all(src[i] == 0):
        i -= 1
    n = src.shape[0] + i + 1
    tmp = str(mmap_path)[:-4] + ".trimmed.npy"
    dst = open_memmap(tmp, mode="w+", dtype=np.float32, shape=(n,) + src.shape[1:])
    for j in range(0, n, 1024):
        dst[j:min(j + 1024, n)] = src[j:min(j + 1024, n)]
    dst.flush()
    del dst, src
    _pending.append((tmp, str(mmap_path)))


_d.trim_mmap = _trim_mmap


# train.py hands a generator-backed IterableDataset to DataLoader(num_workers=n_cpus); Windows spawns workers and the
# generator can't be pickled. Run it in-process, with a thread prefetching batches so disk reads overlap the GPU.
import queue as _queue  # noqa: E402
import threading as _threading  # noqa: E402

import torch.utils.data as _tud  # noqa: E402


class _InProcessLoader(_tud.DataLoader):
    def __init__(self, dataset, *a, num_workers=0, prefetch_factor=None, persistent_workers=False, **k):
        super().__init__(dataset, *a, num_workers=0, **k)
        self._prefetch = 16 if isinstance(dataset, _tud.IterableDataset) else 0

    def __iter__(self):
        it = super().__iter__()
        if not self._prefetch:
            return it
        q, done = _queue.Queue(self._prefetch), object()

        def fill():
            try:
                for b in it:
                    q.put(b)
            finally:
                q.put(done)

        _threading.Thread(target=fill, daemon=True).start()

        def drain():
            while (b := q.get()) is not done:
                yield b
        return drain()


_tud.DataLoader = _InProcessLoader
torch.utils.data.DataLoader = _InProcessLoader


# torch 2.9+ exports ONNX with the dynamo exporter by default (needs onnxscript, emits a newer opset); openWakeWord's
# export_model was written for the TorchScript exporter at opset 13, which the runtime's model loader expects.
import torch.onnx as _tonnx  # noqa: E402

_export = _tonnx.export


def _legacy_export(*a, **k):
    k.setdefault("dynamo", False)
    return _export(*a, **k)


_tonnx.export = _legacy_export


def finish():
    gc.collect()
    for tmp, path in _pending:
        os.replace(tmp, path)
    _pending.clear()
