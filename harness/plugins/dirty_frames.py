"""Keep the reason and frame behind each holdings reread, to explain slow preparations."""

from base64 import b64decode
import json
from time import time_ns

import numpy as np
from PIL import Image

LIMIT = 200


class DirtyFrames:
    def __init__(self, log_dir):
        self.log_dir = log_dir
        self.count = 0

    def on_event(self, event):
        if self.count >= LIMIT:
            return
        self.count += 1
        data = event.data()
        folder = self.log_dir / "holdings-dirty"
        folder.mkdir(parents=True, exist_ok=True)
        stem = f"g{event.game:02d}-r{event.round}-{time_ns()}"
        if "bgr" in data:
            bgr = np.frombuffer(b64decode(data.pop("bgr")), np.uint8).reshape(data["shape"])
            Image.fromarray(bgr[:, :, ::-1]).save(folder / f"{stem}.png")
        (folder / f"{stem}.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def close(self):
        pass
