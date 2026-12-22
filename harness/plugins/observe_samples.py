"""Field-model training samples from observe mode, each bound to the frame its label was made on.

A sample is one cell of one frame: the model's read of it (prediction) and, once the player corrects it,
the truth plus the fields the player confirmed. Fields not confirmed stay model predictions.

- Every chip names the frame and occupant (episode) it shows. Opening its menu pins that frame's sample;
  every edit from that menu carries the same reference, so it lands on that frame whatever is on screen
  by then. A pinned or labelled sample keeps its frame.
- Unlabelled samples are hard examples waiting for review ("pending"): one per game, map, round,
  occupant, camera view and position. Until written, each keeps its hardest read; then its frame is fixed.
- Facing: truth.screenDir is the arrow the player clicked, in the screen space the model reads;
  truth.boardDir is the same facing on the player's own board (mirrored on the right-hand leader board).
  The prediction keeps the row's board "dir" and adds its screenDir.

Observe ticks and frozen assist boards share this format. Written when preparation ends, on a new round
and on close: gameNN/samples/<id>.json and gameNN/samples/<sha256>.png. A written frame is released
from memory; the sample keeps only its file name.
"""
import base64
import hashlib
import json
from collections import OrderedDict

from PIL import Image

SCHEMA = 1
RECENT = 8  # Frames kept for edits still in flight from the overlay (one per tick).


def mirror(facing, mirrored):
    return {"LEFT": "RIGHT", "RIGHT": "LEFT"}.get(facing, facing) if mirrored else facing


class RoundSamples:
    def __init__(self, root, thresholds):
        self.root = root
        self.limits = thresholds
        self.samples = {}  # id -> sample; its image sits under "_image" until written
        self.index = {}    # sample key -> id
        self.pins = {}     # (frame, source, position) -> id of the sample its menu edits
        self.recent = OrderedDict()  # frame -> (context, view, image, reads, episodes)
        self.written = set()  # Frames already published
        self.dirty = set()
        self.round = None

    def capture(self, publish, context, view, image, reads, episodes, annotations, frame=None):
        """One observed frame. reads maps (source, position) to the raw row; annotations are edits made since."""
        if image is None:
            return
        frame = frame if frame is not None else len(self.recent)
        self.recent[frame] = context, view, image, reads, episodes
        while len(self.recent) > RECENT:
            self.recent.popitem(last=False)
        for source, position, kind, value, ref in annotations:
            self.annotate(source, tuple(position), kind, value, ref)
        current = context.get("kind"), context.get("game"), context.get("round")
        if self.round is not None and current != self.round:
            self.flush(publish)
        self.round = current
        for key, row in reads.items():
            weak = self.weak(key[0], row)
            if weak and episodes.get(key) is not None:
                self.hard(context, view, image, key, row, episodes[key], weak)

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

    @staticmethod
    def key(context, source, position, episode, view):
        return (context.get("kind"), context.get("stamp"), context.get("game"), context.get("stage"),
                context.get("round"), source, tuple(position), episode, view)

    @staticmethod
    def prediction(context, row):
        if "dir" in row:
            return dict(row, screenDir=mirror(row["dir"], context.get("mirrored")))
        return dict(row)

    def create(self, context, view, image, source, position, row, episode, weak=()):
        stage = (context.get("stage") or "unknown").rsplit("_", 1)[-1]
        uid = (f"{context.get('kind')}-g{context.get('game') or 0:02d}-{stage}-r{context.get('round') or 0:02d}-"
               f"{source}-{'_'.join(map(str, position))}-e{episode}-{view}")
        if context.get("stamp"):
            uid += f"-{context['stamp']}"
        sample = {"schemaVersion": SCHEMA, "id": uid, "kind": context.get("kind"), "game": context.get("game"),
                  "round": context.get("round"), "stage": context.get("stage"), "view": view,
                  "mirrored": bool(context.get("mirrored")), "source": source, "position": list(position),
                  "episode": episode, "weak": sorted(weak), "prediction": self.prediction(context, row),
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
        movable = sample["status"] == "pending" and "_image" in sample and not sample.get("pinned")
        if movable and self.hardness(row) < self.hardness(sample["prediction"]):
            sample.update(prediction=self.prediction(context, row), _image=image)
            self.dirty.add(uid)

    def annotate(self, source, position, kind, value, ref):
        """Bind an edit to the frame and occupant its chip showed. An edit whose frame is gone is dropped."""
        if not ref:
            return
        frame, episode = ref
        pin = frame, source, position
        if pin not in self.pins:
            snapshot = self.recent.get(frame)
            if snapshot is None:
                return
            context, view, image, reads, episodes = snapshot
            row = reads.get((source, position))
            if row is None or episode is None or episodes.get((source, position)) != episode:
                return
            uid = self.index.get(self.key(context, source, position, episode, view))
            sample = self.samples[uid] if uid else self.create(context, view, image, source, position, row, episode)
            if "_image" in sample and not sample.get("pinned"):
                # Not yet written: move it to the frame the player is looking at.
                sample.update(prediction=self.prediction(context, row), _image=image)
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
            truth["occupied"] = True
            if kind == "dir":
                truth.update(screenDir=value, boardDir=mirror(value, sample["mirrored"]))
            else:
                truth[kind] = value
            confirmed |= {"occupied", kind}
        sample["truth"] = truth
        sample["annotation"] = {"source": "player", "confirmed": sorted(confirmed)} if confirmed else None
        sample["status"] = "annotated" if confirmed else "pending"
        self.dirty.add(sample["id"])

    def flush(self, publish):
        """Publish the samples changed since the last flush; their frames are fixed and released."""
        if not self.dirty:
            return
        frames, records = {}, {}
        for uid in sorted(self.dirty):
            sample = self.samples[uid]
            image = sample.pop("_image", None)
            if image is not None:
                pixels = image[:, :, ::-1].tobytes()
                sha = hashlib.sha256(pixels).hexdigest()
                sample["frame"] = f"{sha}.png"
                if sha not in self.written and sha not in frames:
                    frames[sha] = {"size": list(image.shape[1::-1]), "rgb": base64.b64encode(pixels).decode()}
            records.setdefault(sample["game"] or 0, []).append(
                {k: v for k, v in sample.items() if not k.startswith("_") and k != "pinned"})
        self.written |= set(frames)
        self.dirty.clear()
        for game, samples in records.items():
            names = {s["frame"] for s in samples}
            publish("samples", match=game, samples=samples,
                    frames={sha: data for sha, data in frames.items() if f"{sha}.png" in names})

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
        self.recent.clear()
