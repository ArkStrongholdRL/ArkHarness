"""Keep frames where the ledger overruled recognition: labeled hard examples for the operator model."""

from base64 import b64decode
import json
from time import time_ns

import numpy as np
from PIL import Image

LIMIT = 200


class LedgerSamples:
    def __init__(self, log_dir):
        self.log_dir = log_dir
        self.seen = set()

    def on_event(self, event):
        data = event.data()
        keys = {(event.game, cell["slot"], cell["ledger"], cell["read"]) for cell in data["cells"]}
        if keys <= self.seen or len(self.seen) >= LIMIT:
            return
        self.seen |= keys
        folder = self.log_dir / "ledger-samples"
        folder.mkdir(parents=True, exist_ok=True)
        stem = f"g{event.game:02d}-r{event.round}-{data['area']}-{time_ns()}"
        bgr = np.frombuffer(b64decode(data["bgr"]), np.uint8).reshape(data["shape"])
        Image.fromarray(bgr[:, :, ::-1]).save(folder / f"{stem}.png")
        (folder / f"{stem}.json").write_text(
            json.dumps({"area": data["area"], "cells": data["cells"]}, ensure_ascii=False), encoding="utf-8")

    def close(self):
        pass
