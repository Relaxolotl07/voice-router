"""Run openWakeWord's own train.py (the installed package's copy) with the Windows compat shim loaded first.

    python run_train.py --training_config cfg.yaml --generate_clips | --augment_clips | --train_model

When train.py returns without an exception, the deferred feature-file swaps run (compat.finish) and, if
VR_OK_MARKER is set, that file is written: the stage is complete even if the process then dies at native teardown.
"""
import os
import runpy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import compat  # noqa: E402
import openwakeword  # noqa: E402

train = Path(openwakeword.__file__).parent / "train.py"
sys.argv = [str(train)] + sys.argv[1:]
runpy.run_path(str(train), run_name="__main__")
compat.finish()
if os.environ.get("VR_OK_MARKER"):
    Path(os.environ["VR_OK_MARKER"]).write_text("train.py returned cleanly\n")
