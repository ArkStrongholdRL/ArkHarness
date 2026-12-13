"""Offline smoke checks run from both staging and a relocated extraction."""
import subprocess
from pathlib import Path
import sys
import numpy as np
from harness.catalog import NEWSIM_CATALOG, NEWSIM_DATA_DIR, NEWSIM_VERSION, load
from harness.config import settings
from harness.decision import checkpoint_backend
from harness.screen.capture import session
from harness.screen.native import OfflineController
from harness.sidecar import Sidecar

root = Path.cwd()
assert Path(sys.executable).parent == root / "runtime"
paths = settings("paths")
gd = load(NEWSIM_CATALOG)
for ckpt in sorted(paths.models.glob("*/*.pt")):
    backend = checkpoint_backend(ckpt)
    backend.configure(gd)
    backend.check_width()
    sc = Sidecar(str(paths.newsim_engine), version=NEWSIM_VERSION, **backend.engine_options)
    try:
        assert sc.request("capabilities", {})["version"] == NEWSIM_VERSION
        backend.bind_engine(sc)
        print("OK", backend.probe_info(), flush=True)
    finally:
        sc.close()
        backend.close()
assert len(list(paths.models.glob("*/*.pt"))) == 2
subprocess.run(["node", "--input-type=module", "-e",
                "import {actionsFor} from './engines/hyouv-strong-v070/simulator/js/candidates.mjs'"], check=True)
controller = OfflineController(np.zeros((720, 1280, 3), dtype=np.uint8))
controller.set_screenshot_use_raw_size(True)
controller.post_connection().wait()
screen = session(controller=controller, catalog=paths.newsim_engine / NEWSIM_DATA_DIR, log_dir=root / "logs/verify")
assert screen.reader.shop_portrait_ids
print("OK MaaFramework + OCR + portraits", len(screen.reader.shop_portrait_ids), flush=True)
