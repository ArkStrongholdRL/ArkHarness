"""Field-model training samples from observe mode, each bound to the frame its label was made on.

A sample is one cell of one frame: the model's read of it (prediction) and, once the player corrects it,
the truth plus the fields the player confirmed. Fields not confirmed stay model predictions.

- Opening a chip's menu pins the frame the player was looking at (the previous tick, which the overlay
  showed); the edits that follow update that sample only. A pinned or labelled sample keeps its frame.
- Unlabelled samples are hard examples waiting for review ("pending"): one per occupant, camera view
  and position. Until written, each keeps the hardest read seen; once written, its frame is fixed.
- The occupant comes from the observer's episodes, so a new piece in the same cell is a new sample.

Observe ticks and frozen assist boards share this format. Written when preparation ends, on a new round
and on close: gameNN/samples/<id>.json and gameNN/samples/<sha256>.png.
"""
import base64
import hashlib
import json

from PIL import Image

SCHEMA = 1


class RoundSamples:
    def __init__(self, root, thresholds):
        self.root = root
        self.limits = thresholds
        self.samples = {}  # id -> sample, with its image under "_image"
        self.index = {}    # (kind, stamp, source, position, episode, view) -> id
        self.pins = {}     # (kind, stamp, source, position) -> id of the sample the open menu edits
        self.last = None   # The previous capture: (context, view, image, reads, episodes)
        self.written = set()  # Frames already published
        self.dirty = set()

    def capture(self, publish, context, view, image, reads, episodes, annotations):
        """One observed frame. reads maps (source, position) to the raw row; annotations are this tick's edits."""
        if image is None:
            return
        previous = self.last if self.last and self.last[0] == context else (context, view, image, reads, episodes)
        for source, position, kind, value in annotations:
            self.annotate(previous, source, tuple(position), kind, value)
        if context.get("round") is not None and self.last and self.last[0].get("round") != context.get("round"):
            self.flush(publish)
        for key, row in reads.items():
            weak = self.weak(key[0], row)
            if weak and episodes.get(key) is not None:
                self.hard(context, view, image, key, row, episodes[key], weak)
        self.last = context, view, image, reads, episodes

    def weak(self, source, row):
        if not row.get("occupied", True):
            # A dropped tile is a sample only when the model was unsure it is empty.
            return ["occupancy"] if row.get("p_empty", 1) < self.limits["occupancy"] else []
        weak = []
        if row.get("confidence", 0) < self.limits["identity"]:
            weak.append("identity")
        if source == "field" and row.get("dir_confidence", 0) < self.limits["direction"]:
            weak.append("direction")
        if 1 - row.get("p_empty", 0) < self.limits["occupancy"]:
            weak.append("occupancy")
        return weak

    @staticmethod
    def hardness(row):
        """Lower is harder: the least certain of identity, occupancy and facing."""
        return min(row.get("confidence", 1), 1 - row.get("p_empty", 0), row.get("dir_confidence", 1))

    def key(self, context, source, position, episode, view):
        return context.get("kind"), context.get("stamp"), source, tuple(position), episode, view

    def create(self, context, view, image, source, position, row, episode, weak=()):
        uid = (f"{context.get('kind')}-r{context.get('round') or 0:02d}-{source}-"
               f"{'_'.join(map(str, position))}-e{episode}-{view}")
        if context.get("stamp"):
            uid += f"-{context['stamp']}"
        sample = {"schemaVersion": SCHEMA, "id": uid, "kind": context.get("kind"), "game": context.get("game"),
                  "round": context.get("round"), "stage": context.get("stage"), "view": view, "source": source,
                  "position": list(position), "episode": episode, "weak": sorted(weak), "prediction": row,
                  "truth": {}, "annotation": None, "status": "pending", "_image": image}
        self.samples[uid] = sample
        self.index[self.key(context, source, position, episode, view)] = uid
        self.dirty.add(uid)
        return sample

    def hard(self, context, view, image, key, row, episode, weak):
        source, position = key
        uid = self.index.get(self.key(context, source, position, episode, view))
        if uid is None:
            self.create(context, view, image, source, position, row, episode, weak)
            return
        sample = self.samples[uid]
        sample["weak"] = sorted({*sample["weak"], *weak})
        movable = sample["status"] == "pending" and sample.get("frame") is None and not sample.get("pinned")
        if movable and self.hardness(row) < self.hardness(sample["prediction"]):
            sample.update(prediction=row, _image=image, round=context.get("round"))
            self.dirty.add(uid)

    def annotate(self, previous, source, position, kind, value):
        """Bind an edit to the frame the player saw: the sample of that occupant in that frame's view."""
        context, view, image, reads, episodes = previous
        pin = (context.get("kind"), context.get("stamp"), source, position)
        if kind == "open" or pin not in self.pins:
            row = reads.get((source, position))
            episode = episodes.get((source, position))
            if row is None or episode is None:
                return
            uid = self.index.get(self.key(context, source, position, episode, view))
            sample = self.samples[uid] if uid else self.create(context, view, image, source, position, row, episode)
            if sample.get("frame") is None and not sample.get("pinned"):
                # Not yet written: move it to the frame the player is looking at.
                sample.update(prediction=row, _image=image, round=context.get("round"))
            sample["pinned"] = True
            self.pins[pin] = sample["id"]
            self.dirty.add(sample["id"])
            if kind == "open":
                return
        sample = self.samples[self.pins[pin]]
        truth = dict(sample["truth"])
        confirmed = set((sample["annotation"] or {}).get("confirmed", ()))
        if kind == "undo":
            truth, confirmed = {}, set()
        elif kind == "empty":
            truth, confirmed = {"occupied": False}, {"occupied"}
        else:
            if truth.get("occupied") is False:
                truth, confirmed = {}, set()
            truth.update({"occupied": True, kind: value})
            confirmed |= {"occupied", kind}
        sample["truth"] = truth
        sample["annotation"] = {"source": "player", "confirmed": sorted(confirmed)} if confirmed else None
        sample["status"] = "annotated" if confirmed else "pending"
        self.dirty.add(sample["id"])

    def flush(self, publish):
        """Publish the samples changed since the last flush. Their frames are fixed from now on."""
        if not self.dirty:
            return
        frames, records = {}, {}
        for uid in sorted(self.dirty):
            sample = self.samples[uid]
            if sample.get("frame") is None:
                pixels = sample["_image"][:, :, ::-1].tobytes()
                sha = hashlib.sha256(pixels).hexdigest()
                sample["frame"] = f"{sha}.png"
                if sha not in self.written and sha not in frames:
                    frames[sha] = {"size": list(sample["_image"].shape[1::-1]),
                                   "rgb": base64.b64encode(pixels).decode()}
            game = sample["game"] or 0
            records.setdefault(game, []).append({k: v for k, v in sample.items() if not k.startswith("_")
                                                 and k != "pinned"})
        self.written |= set(frames)
        self.dirty.clear()
        for game, samples in records.items():
            publish("samples", match=game, samples=samples,
                    frames={sha: data for sha, data in frames.items()
                            if any(s["frame"] == f"{sha}.png" for s in samples)})

    def on_event(self, event):
        """Disk I/O and PNG compression run on the subscriber thread."""
        data = event.data()
        directory = self.root / f"game{data['match']:02d}" / "samples"
        directory.mkdir(parents=True, exist_ok=True)
        for sha, pixels in data["frames"].items():
            path = directory / f"{sha}.png"
            if not path.exists():
                image = Image.frombytes("RGB", tuple(pixels["size"]), base64.b64decode(pixels["rgb"]))
                temp = path.with_suffix(".tmp")
                image.save(temp, "PNG", compress_level=2)
                temp.replace(path)
        for sample in data["samples"]:
            path = directory / f"{sample['id']}.json"
            temp = path.with_suffix(".tmp")
            temp.write_text(json.dumps(sample, ensure_ascii=False, indent=2), encoding="utf-8")
            temp.replace(path)

    def close(self):
        self.samples.clear()
