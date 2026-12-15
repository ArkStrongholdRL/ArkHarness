"""Collect uncertain reads from the original observation, independently of replay JPEGs."""
import base64
import hashlib
import json
from pathlib import Path

from PIL import Image

from .recognition_overlay import top1


class UnsureSamples:
    def __init__(self, root: Path, thresholds):
        self.root = root
        self.limits = thresholds
        self.active = {}
        self.round_key = None
        self.saved = set()
        self.deferred = {}

    def capture(self, publish, game, rnd, data, image):
        """One automatic sample per round, view and position. Never throttle player labels."""
        if data["scene"] != "preparation" or image is None:
            return
        scope = game, rnd, data["stage"]
        if self.round_key != scope[:2]:
            self.round_key = scope[:2]
            self.saved.clear()
            self.deferred.clear()
        answers = {(r["row"], r["col"]): r["dir"] for r in data["playerDirections"]}
        identities = {tuple(r["position"]): r["operator"] for r in data.get("playerIdentities", ())}
        empty = {tuple(pos) for pos in data.get("playerEmpty", ())}
        active, updates = {}, []
        frames = {}
        for source, rows in (("hand", data["benchRows"]), ("field", data["fieldRows"])):
            for row in rows:
                if not row.get("occupied", True):
                    continue
                field = source == "field"
                position = (row["row"], row["col"]) if field else (row["slot"],)
                key = scope if field else scope[:2], source, position, top1(row), row.get("gold")
                samples = active[key] = self.active.get(key, {})
                truth = {}
                if position in answers:
                    truth["dir"] = answers[position]
                if position in identities:
                    truth["operator"] = identities[position]
                if position in empty:
                    truth = {"occupied": False}
                if truth:
                    truth["source"] = "player"
                # A click may arrive after the model recovers or the shop camera changes.
                for sample in samples.values():
                    if any(sample["truth"].get(k) != v for k, v in truth.items()):
                        sample["truth"] = truth.copy() if position in empty else {**sample["truth"], **truth}
                        updates.append(sample)

                # Keep just the first suppressed frame while this occupant is present.
                # Never apply a later click to the earlier occupant's file.
                promoted = set()
                if truth:
                    for token in [t for t in self.deferred if t[0] == key]:
                        original, sample = self.deferred.pop(token)
                        promoted.add(sample["view"])
                        sample["truth"] = truth.copy()
                        frames.setdefault(id(original), (original, []))[1].append((key, samples, sample))
                weak = []
                if row.get("confidence", 0) < self.limits["identity"]:
                    weak.append("identity")
                if field and row.get("dir_confidence", 0) < self.limits["direction"]:
                    weak.append("direction")
                if 1 - row.get("p_empty", 0) < self.limits["occupancy"]:
                    weak.append("occupancy")
                view = data["view"]
                if not weak or view in promoted or any(s["view"] == view for s in samples.values()):
                    continue
                bucket = source, position, view
                sample = dict(game=game, round=rnd, stage=data["stage"], view=view, t=data["t"],
                              source=source, weak=weak, prediction=row, truth=truth)
                if bucket in self.saved and not truth:
                    self.deferred.setdefault((key, view), (image, sample))
                    continue
                self.saved.add(bucket)
                frames.setdefault(id(image), (image, []))[1].append((key, samples, sample))
        self.active = active
        self.deferred = {t: v for t, v in self.deferred.items() if t[0] in active}
        if updates:
            publish("unsure", samples=updates, frame=None)
        for original, batch in frames.values():
            pixels = original[:, :, ::-1].tobytes()
            frame = hashlib.sha256(pixels).hexdigest()
            for key, samples, sample in batch:
                # Identical pixels share one PNG, but distinct occupants must not share a correction.
                identity = json.dumps([key, sample["view"]], default=str).encode()
                uid = f"{frame}-{sample['source']}-{hashlib.sha256(identity).hexdigest()[:16]}"
                sample.update(id=uid, frame=f"{frame}.png")
                samples[uid] = sample
            publish("unsure", samples=[s for _, _, s in batch], frame=frame,
                    size=original.shape[1::-1], rgb=base64.b64encode(pixels).decode())

    def on_event(self, event):
        """Disk I/O and lossless compression run on the plugin subscriber thread."""
        data = event.data()
        self.root.mkdir(parents=True, exist_ok=True)
        if data["frame"]:
            path = self.root / (data["frame"] + ".png")
            if not path.exists():
                image = Image.frombytes("RGB", tuple(data["size"]), base64.b64decode(data["rgb"]))
                temp = path.with_suffix(".tmp")
                image.save(temp, "PNG", compress_level=2)
                temp.replace(path)
        for sample in data["samples"]:
            path = self.root / (sample["id"] + ".json")
            if path.exists():
                if not sample["truth"]:
                    continue
                saved = json.loads(path.read_text(encoding="utf-8"))
                if sample["truth"].get("occupied") is False or saved["truth"].get("occupied") is False:
                    saved["truth"] = sample["truth"]
                else:
                    saved["truth"].update(sample["truth"])
                sample = saved
            temp = path.with_suffix(".tmp")
            temp.write_text(json.dumps(sample, ensure_ascii=False, indent=2), encoding="utf-8")
            temp.replace(path)

    def close(self):
        self.active.clear()
        self.deferred.clear()
