"""Diagnostic mode: keep the screen behind refusals and loops, which recover or never stop the run."""

from base64 import b64decode
from collections import Counter
import json
from time import time_ns

import numpy as np
from PIL import Image

REPEATS = 3  # the same command this often in a row is going nowhere
PER_REASON = 5  # frames kept per game


class FailureFrames:
    def __init__(self, log_dir):
        self.log_dir = log_dir
        self.last = None
        self.streak = 0
        self.saved = Counter()

    def on_event(self, event):
        data = event.data()
        row = data["row"]
        reason = self.reason(event, row)
        if reason is None or self.saved[event.game, reason] >= PER_REASON:
            return
        self.saved[event.game, reason] += 1
        folder = self.log_dir / f"game{event.game:02d}" / "failures"
        folder.mkdir(parents=True, exist_ok=True)
        stem = f"r{event.round}-{reason}-{time_ns()}"
        bgr = np.frombuffer(b64decode(data["bgr"]), np.uint8).reshape(data["shape"])
        Image.fromarray(bgr[:, :, ::-1]).save(folder / f"{stem}.png", compress_level=1)
        (folder / f"{stem}.json").write_text(json.dumps(row, ensure_ascii=False), encoding="utf-8")

    def reason(self, event, row):
        result = row.get("result")
        if not isinstance(result, dict):
            return None
        receipt = result.get("receipt", result)
        if not isinstance(receipt, dict):
            return None
        if receipt.get("submitted") is False:
            return f"refused-{receipt.get('reason', 'unknown')}"
        command = row.get("command") or row.get("action")
        if command == {"name": "refresh"} and receipt.get("price") == 0:
            self.last = None  # free refreshes repeat by design and leave the balance alone
            return None
        if command is None and "receipt" not in result:
            return None
        # Reads between two submissions carry no command. Any other command breaks the streak, and
        # a paid action that took effect changes the balance.
        key = json.dumps([event.game, event.round, row.get("decision"), command, receipt.get("id"),
                          receipt.get("slot"), receipt.get("fundsBefore"), receipt.get("before")], ensure_ascii=False, sort_keys=True)
        self.streak = self.streak + 1 if key == self.last else 1
        self.last = key
        return "repeat" if self.streak == REPEATS else None

    def close(self):
        pass
