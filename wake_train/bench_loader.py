"""Time openWakeWord's training batch generator on the real 17 GB negatives file (in-process, as compat.py runs it)."""
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import compat  # noqa: E402,F401
from openwakeword.data import mmap_batch_generator  # noqa: E402

D = Path(r"C:\Users\Its4a\wake-train\data")
acav = D / "openwakeword_features_ACAV100M_2000_hrs_16bit.npy"
print("size ok:", acav.stat().st_size == 17280000128, "shape", np.load(acav, mmap_mode="r").shape, flush=True)
gen = mmap_batch_generator({"ACAV100M_sample": str(acav)}, n_per_class={"ACAV100M_sample": 1024},
                           data_transform_funcs={"ACAV100M_sample": lambda x: x})
t = time.perf_counter()
for i in range(200):
    next(gen)
    if i == 19:
        t20 = time.perf_counter() - t
dt = time.perf_counter() - t
print(f"first 20 batches {t20:.1f} s; 200 batches {dt:.1f} s = {1000 * dt / 200:.0f} ms/batch "
      f"-> 50k steps ~ {50000 * dt / 200 / 3600:.1f} h of loading alone", flush=True)
