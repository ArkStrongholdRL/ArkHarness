"""Store observe-mode ticks for offline use: one JSON line per tick, frames as JPEG files beside it.

The log knows nothing about the harness: it writes what the "observed" events carry. Each observed
match gets its own directory under the session's start time.
"""
import base64
import json
import time


class ObservationLog:
    def __init__(self, log_dir):
        self.root = log_dir / time.strftime("%Y%m%d-%H%M%S")

    def on_event(self, event):
        data = event.data()
        if event.kind == "manual_board":
            directory = self.root / "others" / f"game{event.game:02d}"
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / str(data["stamp"])
            frame = data.pop("frame")
            if frame:
                path.with_suffix(".png").write_bytes(base64.b64decode(frame))
            data["frame"] = path.with_suffix(".png").name
            temp = path.with_suffix(".tmp")
            temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            temp.replace(path.with_suffix(".json"))
            return
        directory = self.root / f"game{event.game:02d}"
        frame = data.pop("frame", None)
        if frame is not None:
            (directory / "frames").mkdir(parents=True, exist_ok=True)
            name = f"frames/{time.time_ns()}-{data.get('scene')}-r{event.round}.jpg"
            (directory / name).write_bytes(base64.b64decode(frame))
            data["frame"] = name
        directory.mkdir(parents=True, exist_ok=True)
        with open(directory / "observations.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"round": event.round, **data}, ensure_ascii=False) + "\n")

    def close(self):
        pass
