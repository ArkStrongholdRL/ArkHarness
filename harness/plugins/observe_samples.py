"""Training samples from observe mode: at most one per cell per round, carrying the player's final label.

While a round's preparation lasts, each cell that read uncertain or was labelled keeps one candidate: its
latest read in the normal camera (another camera only until a normal read arrives) and the label the
player left on it. Clicking through several names keeps the last one. When preparation ends the round is
written as one JSON file beside its frames; returning to preparation in the same round rewrites that file.

Layout under the observation session: gameNN/samples/rNN.json and gameNN/samples/<sha256>.png.
"""
import base64
import hashlib
import json

from PIL import Image


class RoundSamples:
    def __init__(self, root, thresholds):
        self.root = root
        self.limits = thresholds
        self.key = None
        self.stage = None
        self.cells = {}
        self.sent = set()  # Frame hashes already published for this round.
        self.dirty = False

    def capture(self, publish, game, rnd, stage, view, image, bench, field, labels):
        """Called on every preparation tick with the raw reads and the player's current labels."""
        if image is None or rnd is None:
            return
        if (game, rnd) != self.key:
            self.flush(publish)
            self.key, self.cells, self.sent = (game, rnd), {}, set()
        self.stage = stage or self.stage
        for source, rows in (("hand", bench), ("field", field)):
            for row in rows:
                if not row.get("occupied", True):
                    continue
                position = (row["row"], row["col"]) if source == "field" else (row["slot"],)
                label = dict(labels.get(position, {}))
                weak = self.weak(source, row)
                entry = self.cells.get((source, position))
                if entry is None and not weak and not label:
                    continue
                if entry is None:
                    entry = self.cells[(source, position)] = {"weak": []}
                entry["weak"] = sorted({*entry["weak"], *weak})
                if entry.get("truth") != label:
                    entry["truth"] = label
                    self.dirty = True
                if view == "normal" or entry.get("view") in (None, view):
                    entry.update(view=view, prediction=row, image=image)
                    self.dirty = True

    def weak(self, source, row):
        weak = []
        if row.get("confidence", 0) < self.limits["identity"]:
            weak.append("identity")
        if source == "field" and row.get("dir_confidence", 0) < self.limits["direction"]:
            weak.append("direction")
        if 1 - row.get("p_empty", 0) < self.limits["occupancy"]:
            weak.append("occupancy")
        return weak

    def flush(self, publish):
        """Publish this round's samples so far. Called when preparation ends and when the round changes."""
        if not self.dirty or not self.cells:
            return
        self.dirty = False
        frames, cells = {}, []
        for (source, position), entry in sorted(self.cells.items()):
            pixels = entry["image"][:, :, ::-1].tobytes()
            frame = hashlib.sha256(pixels).hexdigest()
            if frame not in self.sent and frame not in frames:
                frames[frame] = {"size": list(entry["image"].shape[1::-1]),
                                 "rgb": base64.b64encode(pixels).decode()}
            cells.append({"source": source, "position": list(position), "view": entry["view"],
                          "frame": f"{frame}.png", "weak": entry["weak"], "prediction": entry["prediction"],
                          "truth": entry["truth"]})
        self.sent |= set(frames)
        game, rnd = self.key
        publish("samples", match=game, roundNumber=rnd, stage=self.stage, cells=cells, frames=frames)

    def on_event(self, event):
        """Disk I/O and PNG compression run on the subscriber thread."""
        data = event.data()
        directory = self.root / f"game{data['match']:02d}" / "samples"
        directory.mkdir(parents=True, exist_ok=True)
        for frame, pixels in data["frames"].items():
            path = directory / f"{frame}.png"
            if not path.exists():
                image = Image.frombytes("RGB", tuple(pixels["size"]), base64.b64decode(pixels["rgb"]))
                temp = path.with_suffix(".tmp")
                image.save(temp, "PNG", compress_level=2)
                temp.replace(path)
        record = {key: data[key] for key in ("stage", "cells")}
        record["round"] = data["roundNumber"]
        path = directory / f"r{data['roundNumber']:02d}.json"
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(path)

    def close(self):
        self.cells.clear()
