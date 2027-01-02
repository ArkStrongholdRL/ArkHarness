"""Optional, local shop artwork index. Ambiguous artwork never supplies a card ID."""

from dataclasses import dataclass
from functools import lru_cache
from typing import NamedTuple
from zipfile import BadZipFile

import numpy as np

from ...paths import ROOT, template_index
from .item_icons import ItemIcons
from .shop_titles import load_names


LOCAL_INDEX = ROOT / ".local" / "shop-templates.npz"
INDEX = template_index(LOCAL_INDEX)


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


@lru_cache(maxsize=1)
def portrait_filter():
    # Three passes of [1, 2, 1] with edge replication on a 15-sample axis.
    axis = np.pad(np.eye(15, dtype=np.float32), ((1, 1), (0, 0)), mode="edge")
    step = (axis[:-2] + 2 * axis[1:-1] + axis[2:]) * .25
    return step @ step @ step


def portrait_features(patches):
    # Suppress the card's lighting gradient but keep local facial detail.
    colors = patches.astype(np.float32).reshape(-1, 15, 15, 3).transpose(0, 3, 1, 2)
    smooth = portrait_filter()
    detail = colors - .65 * (smooth @ colors @ smooth.T)
    return normalize(detail.transpose(0, 2, 3, 1).reshape(len(colors), -1, 3))


def portrait_edges(patches):
    """Opposite diagonal gradients retain fine facial features under a gold flash."""
    c = patches.astype(np.float32).reshape(-1, 15, 15, 3)
    diff = np.stack((c[:, 1:, 1:] - c[:, :-1, :-1], c[:, 1:, :-1] - c[:, :-1, 1:]), axis=1)
    flat = diff.reshape(len(c), -1)
    return flat / np.maximum(1, np.linalg.norm(flat, axis=1, keepdims=True))


def portrait_upper(vectors):
    # A rising gold band often wipes out the colors and lower third first.
    grey = vectors.reshape(-1, 15, 15, 3)[:, :10].mean(axis=3).reshape(len(vectors), -1)
    return grey / np.maximum(1e-6, np.linalg.norm(grey, axis=1, keepdims=True))


@lru_cache(maxsize=2)
def portrait_grid(rising):
    y, x = np.rint(GEOMETRY["chess"].grid() * .88).astype(int)
    dy, dx = np.mgrid[-3:(32 if rising else 2), -5:6].reshape(2, -1, 1)
    return y + dy, x + dx


@lru_cache(maxsize=1)
def card_artwork():
    """An old or incomplete extension must not disable the original mobile or rack templates."""
    if "item" not in load_artwork():
        return None, None
    icons = portraits = None
    try:
        with np.load(INDEX, allow_pickle=False) as data:
            if "item_cards" in data:
                icons = ItemIcons(load_artwork()["item"].labels, data["item_cards"])
            if "portrait_cards" in data:
                labels, patches = data["portrait_ids"], data["portrait_cards"]
                if (labels.ndim == 1 and labels.dtype.kind == "U" and len(set(labels)) >= 2
                        and patches.shape == (len(labels), 225, 3) and patches.dtype == np.uint8):
                    colors = portrait_features(patches)
                    portraits = labels, colors, portrait_edges(patches), portrait_upper(colors)
    except (OSError, ValueError, KeyError, TypeError, IndexError, BadZipFile, EOFError):
        pass
    return icons, portraits


@dataclass(frozen=True)
class Candidate:
    key: str
    similarity: float
    margin: float
    accepted: bool
    feature: str | None = None


class ShopTemplates:
    """Resolve artwork only within the active catalog. Backups still need tier and bond evidence."""

    def __init__(self, catalog):
        self.artwork = load_artwork()
        self.item_icons, self.portraits = card_artwork()
        self.titles = load_names(INDEX)
        self.operators = {}
        self.keys = {}
        for kind, field in (("chess", "charId"), ("item", "iconId")):
            for key, row in catalog[kind].items():
                if label := row.get(field):
                    index = kind, label
                    self.keys[index] = key if index not in self.keys else None
                if self.titles and (name := row.get("name")):
                    # An item with the same title also rules out an operator match.
                    unique = kind == "chess" and name not in self.operators
                    self.operators[name] = (key, row.get("charId")) if unique else None

    def operator_card(self, image, roi, position, stand_ins, stand_in_faces, *, reward=False, offset=0):
        if artwork := self.portrait(image, roi, reward, stand_ins, stand_in_faces):
            return artwork
        if self.titles and (hit := self.titles.match(image, position["center"][0], offset)):
            name, score, gap = hit
            if found := self.operators.get(name):
                key, label = found
                if (label and self.keys.get(("chess", label)) == key
                        and key not in stand_ins and label not in stand_in_faces):
                    return Candidate(key, score, gap, True, "title")
        return None

    def item_card(self, image, roi, reward):
        if not self.item_icons or image.shape != (720, 1280, 3):
            return None
        left, top, w, h = roi
        # Icon center relative to the calibrated classifier crop. The reward
        # portrait offset moves the crop, not the center of the equipment art.
        layout = {(97, 94): (34, 57, 7, .824), (108, 104): (38, 59, 8, .928)}.get((w, h))
        if not layout or left < 0 or top < 0 or left + w > 1280 or top + h > 720:
            return None
        x, y, offset, scale = layout
        match = self.item_icons.match(image, left + x, top + y - (offset if reward else 0), scale)
        if match:
            label, score, gap, feature = match
            if key := self.keys.get(("item", label)):
                return Candidate(key, score, gap, True, feature)
        return None

    def portrait(self, image, roi, reward, stand_ins, stand_in_faces):
        if self.portraits is None or image.shape != (720, 1280, 3):
            return None
        left, top, w, h = roi
        if (w, h) != (97, 94) or left < 0 or top < 0 or left + w > 1280 or top + h > 720:
            return None
        labels, vectors, gradients, upper = self.portraits
        cy, cx = top + 62 - (7 if reward else 0), left + 62
        y, x = portrait_grid(False)
        patches = image[cy + y, cx + x]
        features = portrait_features(patches)
        scores = features @ vectors.T
        # Only free offers can be entering from below. Keep competitors at
        # the settled position in the same comparison.
        if reward and scores.max() < .55:
            y, x = portrait_grid(True)
            if cy + y.max() < image.shape[0]:
                patches = image[cy + y, cx + x]
                features = portrait_features(patches)
                scores = features @ vectors.T
        shift, i = np.unravel_index(scores.argmax(), scores.shape)
        label, score = str(labels[i]), float(scores[shift, i])
        other = labels != label
        gap = score - float(scores[:, other].max())
        key = self.keys.get(("chess", label))
        if not key or key in stand_ins or label in stand_in_faces:
            return None
        if score >= .75 and gap >= .12:
            return Candidate(key, score, gap, True, "portrait")
        if score >= .55 and gap >= .11:
            fine = portrait_edges(patches) @ gradients.T
            value = float(fine[shift, i])
            margin = value - float(fine[:, other].max())
            if value >= .58 and margin >= .11:
                return Candidate(key, value, margin, True, "portrait_edges")
        if reward and score >= .45 and gap >= .10:
            detail = portrait_upper(features) @ upper.T
            value = float(detail[shift, i])
            margin = value - float(detail[:, other].max())
            if value >= .65 and margin >= .12:
                return Candidate(key, value, margin, True, "portrait_upper")
        return None

    def identify(self, image, roi, kind, stand_ins):
        candidate = None
        art = self.artwork.get(kind)
        if art and (match := art.match(image, roi)):
            label, score, gap = match
            key = self.keys.get((kind, label))
            if key and key not in stand_ins and score >= .55 and gap >= .04:
                spec = GEOMETRY[kind]
                candidate = Candidate(key, score, gap, score >= spec.minimum and gap >= spec.margin)
        if kind == "item" and not (candidate and candidate.accepted):
            return self.item_card(image, roi, False) or candidate
        return candidate
