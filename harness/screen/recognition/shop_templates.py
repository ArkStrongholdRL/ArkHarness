"""Optional, local shop artwork index. Ambiguous artwork never supplies a card ID."""

from dataclasses import dataclass
from functools import lru_cache
from typing import NamedTuple
from zipfile import BadZipFile

import numpy as np

from ...paths import ROOT


INDEX = ROOT / ".local" / "shop-templates.npz"


class Geometry(NamedTuple):
    x: int
    y: int
    radius: int
    scale: float
    dx: tuple[int, ...]
    dy: tuple[int, ...]
    minimum: float
    margin: float

    def grid(self):
        r = self.radius
        return np.mgrid[-r:r + 1:4, -r:r + 1:4].reshape(2, -1)


# Offsets relative to the mobile classifier crop. The item is centred in
# the card and the portrait sits to the right of the bond labels.
GEOMETRY = {
    "chess": Geometry(70, 66, 28, .625, tuple(range(-6, 2)), (-2, -1, 0, 1), .60, .08),
    "item": Geometry(38, 59, 44, .58, tuple(range(-6, 7)), (-1, 0, 1), .65, .10),
}


def normalize(samples):
    vectors = samples.astype(np.float32)
    vectors -= vectors.mean(axis=1, keepdims=True)
    vectors = vectors.reshape(len(samples), -1)
    return vectors / np.maximum(1., np.linalg.norm(vectors, axis=1, keepdims=True))


@dataclass(frozen=True, eq=False)
class Artwork:
    labels: tuple[str, ...]
    vectors: np.ndarray
    y: np.ndarray
    x: np.ndarray
    samples: np.ndarray

    def match(self, image, roi):
        left, top, w, h = roi
        if (w, h) != (108, 104) or image.shape != (720, 1280, 3):
            return None
        if left < 0 or top < 0 or left + w > 1280 or top + h > 720:
            return None
        crops = image[top + self.y, left + self.x]
        scores = (normalize(crops) @ self.vectors.T).max(axis=0)
        i = int(scores.argmax())
        best = float(scores[i])
        scores[i] = -1
        gap = best - float(scores.max())
        return self.labels[i], best, gap


@lru_cache(maxsize=1)
def load_artwork():
    if not INDEX.is_file():
        return {}
    result = {}
    try:
        with np.load(INDEX, allow_pickle=False) as data:
            if data["version"].item() != 1:
                return {}
            for kind, geometry in GEOMETRY.items():
                names = data[kind + "_labels"]
                if names.ndim != 1 or names.dtype.kind != "U":
                    return {}
                labels = tuple(names.tolist())
                vectors = data[kind]
                y, x = geometry.grid()
                if (len(set(labels)) != len(labels) or len(labels) < 2 or vectors.dtype != np.uint8
                        or vectors.shape != (len(labels), len(x), 3)):
                    return {}
                sx, sy = np.meshgrid(geometry.dx, geometry.dy)
                result[kind] = Artwork(labels, normalize(vectors), geometry.y + y + sy.reshape(-1, 1),
                                       geometry.x + x + sx.reshape(-1, 1), vectors)
    except (OSError, ValueError, KeyError, TypeError, IndexError, BadZipFile, EOFError):
        return {}
    return result


@dataclass(frozen=True)
class Candidate:
    key: str
    similarity: float
    margin: float
    accepted: bool


class ShopTemplates:
    """Resolve artwork only within the active catalog. Backups still need tier and bond evidence."""

    def __init__(self, catalog):
        self.artwork = load_artwork()
        self.keys = {}
        for kind, field in (("chess", "charId"), ("item", "iconId")):
            for key, row in catalog[kind].items():
                if label := row.get(field):
                    index = kind, label
                    self.keys[index] = key if index not in self.keys else None

    def identify(self, image, roi, kind, stand_ins):
        art = self.artwork.get(kind)
        if art and (match := art.match(image, roi)):
            label, score, gap = match
            key = self.keys.get((kind, label))
            if key and key not in stand_ins and score >= .55 and gap >= .04:
                spec = GEOMETRY[kind]
                return Candidate(key, score, gap, score >= spec.minimum and gap >= spec.margin)
        return None
