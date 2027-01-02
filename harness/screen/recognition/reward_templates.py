"""Optional local templates for operator rewards. All evidence belongs to one frame."""

from dataclasses import dataclass
from functools import lru_cache
from zipfile import BadZipFile

import numpy as np
from PIL import Image, ImageFilter

from ...paths import ROOT, template_index


LOCAL_INDEX = ROOT / ".local" / "reward-templates.npz"
INDEX = template_index(LOCAL_INDEX)
CARD_SIZE = (58, 74)
ART_HEIGHT = 46  # Include the largest shifted crop but not the name strip below it.
SHIFTS = ((0, 0), (-1, 0), (1, 0), (0, -1), (0, 1), (-2, 0), (2, 0), (-3, 0), (3, 0))
FACE_SHIFTS = tuple((x, y) for x in (-1, 0, 1) for y in (-1, 0, 1))
PATCHES = {"observed": (20, 14, 29, 30), "portrait": (30, 22, 20, 18)}
MARKERS = ("zero_cost", "empty", "max_level", *(f"tier_{level}" for level in range(1, 7)))


def unit(samples):
    flat = samples.reshape(len(samples), -1)
    return flat / np.maximum(1e-6, np.linalg.norm(flat, axis=1, keepdims=True))


def patch(card, kind, dx=0, dy=0):
    x, y, w, h = PATCHES[kind]
    return card[y + dy:y + dy + h, x + dx:x + dx + w]


@lru_cache(maxsize=2)
def area_weights(length):
    # Area sampling preserves the small strokes in the 12x12 appearance descriptor.
    edges = np.linspace(0, length, 13)
    start = np.arange(length)
    overlap = np.minimum(edges[1:, None], start + 1) - np.maximum(edges[:-1, None], start)
    return (np.maximum(0, overlap) * (12 / length)).astype(np.float32)


def features(samples, kind):
    pixels = samples.astype(np.float32)
    if kind == "portrait":
        return unit(pixels - pixels.mean((1, 2), keepdims=True))
    n, h, w, _ = pixels.shape
    small = (area_weights(h) @ pixels.reshape(n, h, -1)).reshape(n, 12, w, 3)
    small = np.rint(area_weights(w) @ small)
    color = small - small.mean((1, 2), keepdims=True)
    grey = color[..., 0] * .15 + color[..., 1] * .60 + color[..., 2] * .25
    dx = grey[:, :, 2:] - grey[:, :, :-2]
    dy = grey[:, 2:] - grey[:, :-2]
    edges = np.hstack((dx.reshape(n, -1), dy.reshape(n, -1)))
    return unit(np.hstack((.83 * unit(color), .49 * unit(edges), .26 * unit(color - grey[..., None]))))


@dataclass(frozen=True)
class Match:
    label: str
    template: str
    similarity: float
    margin: float

    @property
    def accepted(self):
        return self.similarity >= .84 and self.margin >= .085


@dataclass(frozen=True, eq=False)
class Bank:
    kind: str
    labels: np.ndarray
    vectors: np.ndarray

    def match(self, card):
        shifts = FACE_SHIFTS if self.kind == "portrait" else SHIFTS
        samples = np.stack([patch(card, self.kind, x, y) for x, y in shifts])
        scores = (features(samples, self.kind) @ self.vectors.T).max(axis=0)
        index = int(scores.argmax())
        label = self.labels[index]
        # Multiple skins of the same operator must not compete for the margin.
        score = float(scores[index])
        gap = score - float(scores[self.labels != label].max())
        return Match(str(label), self.kind, score, gap)


def title_banks(data, height):
    if "titles" not in data or not height:
        return []
    tiles, widths, labels = data["titles"], data["widths"], data["title_labels"]
    if (tiles.dtype != np.uint8 or widths.dtype.kind not in "iu" or widths.ndim != 1
            or labels.dtype.kind != "U" or labels.shape != widths.shape
            or np.any((widths < 32) | (widths > 480)) or tiles.shape != (64, int(widths.sum()))):
        raise ValueError("Invalid name templates")
    groups = {}
    for label, tile in zip(labels, np.split(tiles, np.cumsum(widths)[:-1], axis=1)):
        w = round(tile.shape[1] * height / 64)
        image = Image.fromarray(tile).resize((w, height), Image.Resampling.BILINEAR)
        grey = np.asarray(image.filter(ImageFilter.GaussianBlur(.58)), np.float32)
        groups.setdefault(w, []).append((label, grey[:, ::2] - grey[:, ::2].mean()))
    result = []
    for width, group in groups.items():
        names, samples = zip(*group)
        result.append((width, np.array(names), unit(np.stack(samples))))
    return result


def match_title(banks, image, position, height, offset):
    x, y, w, _ = position["nameROI"]
    y += offset
    if x < 4 or y < 3 or y + height > image.shape[0]:
        return None
    area = image[y - 3:y + height + 10, x - 4:x + w + 4]
    grey = area.astype(np.float32) @ np.array([.15, .60, .25], np.float32)
    candidates = {}
    for width, names, vectors in banks:
        if width > grey.shape[1]:
            continue
        windows = np.lib.stride_tricks.sliding_window_view(grey, (height, width))[:, :19, :, ::2]
        samples = windows.reshape(-1, height * windows.shape[-1])
        # Both white-on-dark and dark-on-light themes are common.
        scores = np.abs(unit(samples - samples.mean(axis=1, keepdims=True)) @ vectors.T).max(axis=0)
        for label, score in zip(names, scores):
            candidates[label] = max(candidates.get(label, 0.), float(score))
    if len(candidates) < 2:
        return None
    label = max(candidates, key=candidates.get)
    best = candidates.pop(label)
    return Match(str(label), "title", best, best - max(candidates.values()))


@lru_cache(maxsize=2)
def load_index(height=None):
    banks, controls = [], {}
    disabled = (), {}, ()
    if not INDEX.is_file():
        return disabled
    try:
        with np.load(INDEX, allow_pickle=False) as data:
            if data["version"].item() != 1:
                return disabled
            for kind, (_, _, w, h) in PATCHES.items():
                if kind not in data:
                    continue
                labels, samples = data[kind + "_labels"], data[kind]
                if (labels.ndim != 1 or labels.dtype.kind != "U" or len(set(labels)) < 2
                        or samples.dtype != np.uint8 or samples.shape != (len(labels), h, w, 3)):
                    return disabled
                banks.append(Bank(kind, labels, features(samples, kind)))
            for key in MARKERS:
                if key in data:
                    pixels = data[key]
                    if (pixels.ndim != 2 or pixels.dtype != np.uint8
                            or min(pixels.shape) < 4 or max(pixels.shape) > 128):
                        return disabled
                    controls[key] = pixels
            titles = title_banks(data, height)
    except (OSError, ValueError, KeyError, TypeError, IndexError, BadZipFile, EOFError):
        return disabled
    return tuple(banks), controls, titles


class Marker:
    """A small local search around one calibrated UI element."""

    def __init__(self, pixels, roi):
        self.roi = roi
        _, _, w, h = roi
        samples = np.asarray(Image.fromarray(pixels).resize((w, h), Image.Resampling.BILINEAR), np.float32)
        self.step = 2 if min(w, h) >= 32 else 1
        samples = samples[::self.step, ::self.step]
        self.vector = unit((samples - samples.mean())[None]).reshape(samples.shape)

    def find(self, image, cx=0, *, offset=0, travel=0):
        x, y, w, h = self.roi
        x += cx
        y += offset
        radius = 5
        if x < radius or y < radius or x + w + radius > 1280 or y + h + radius > 720:
            return 0., 0
        crop = image[y - radius:y + h + radius + travel, x - radius:x + w + radius]
        grey = crop.astype(np.float32) @ np.array([.114, .587, .299], np.float32)
        views = np.lib.stride_tricks.sliding_window_view(grey, (h, w))[:, :, ::self.step, ::self.step]
        dot = np.einsum("ijxy,xy->ij", views, self.vector)
        total = np.einsum("ijxy->ij", views)
        squares = np.einsum("ijxy,ijxy->ij", views, views)
        scores = dot / np.sqrt(np.maximum(1., squares - total ** 2 / self.vector.size))
        best = int(scores.argmax())
        return float(scores.flat[best]), best // scores.shape[1] - radius


class RewardTemplates:
    def __init__(self, shop):
        self.roi = shop.get("rewardCardROI")
        self.height = shop.get("rewardNameHeight")
        self.banks, controls, self.titles = load_index(self.height)
        self.markers = {key: Marker(controls[key], roi) for key, roi in shop.get("rewardMarkers", {}).items()
                        if key in controls}
        self.layout = max(shop.get("layouts", {}).values(), key=len, default=[])
        self.travel = shop.get("rewardTravel", 0)

    def marker(self, frame, key, position=None, offset=0):
        if key not in self.markers or frame.image.shape != (720, 1280, 3):
            return 0., 0
        cx = position["center"][0] if position else 0
        scores = vars(frame).setdefault("reward_marker_scores", {})
        if (key, cx, offset) not in scores:
            travel = self.travel if key == "zero_cost" else 0
            scores[key, cx, offset] = self.markers[key].find(frame.image, cx, offset=offset, travel=travel)
        return scores[key, cx, offset]

    def empty(self, frame, position):
        offset = getattr(frame, "reward_offset", 0)
        return self.marker(frame, "empty", position, offset)[0] >= .85

    def match(self, frame, position):
        cache = vars(frame).setdefault("reward_matches", {})
        cx = position["center"][0]
        offset = getattr(frame, "reward_offset", 0)
        if (cx, offset) not in cache:
            cache[cx, offset] = self.identify(frame.image, position, offset)
        return cache[cx, offset]

    def operator_row(self, frame, positions):
        return any(hit and hit.accepted and hit.label.startswith("char_")
                   for hit in (self.match(frame, p) for p in positions[-3:]))

    def visible(self, frame):
        if not self.banks or not self.roi or len(self.layout) < 4 or "zero_cost" not in self.markers:
            return False
        if not hasattr(frame, "reward_visible"):
            frame.reward_visible = self._detect(frame)
        return frame.reward_visible

    def _detect(self, frame):
        # Only supplement an unreadable freeze button. A price, artwork or blank slot alone
        # also occurs in ordinary shops. Require independent anchors in this frame.
        last = self.layout[-3:]
        badges = [self.marker(frame, "zero_cost", p) for p in last]
        shifts = [dy for score, dy in badges if score >= .85]
        if not shifts or max(shifts) - min(shifts) > 3:
            return False
        # A rising row moves as one. Never carry its offset to another screenshot.
        frame.reward_offset = round(sum(shifts) / len(shifts)) if min(shifts) > 2 else 0
        if len(shifts) >= 2:
            return (any(self.empty(frame, p) for p in reversed(self.layout[:-3]))
                    and self.operator_row(frame, last))
        return (badges[-1][0] >= .85 and all(self.empty(frame, p) for p in last[:2])
                and self.operator_row(frame, last[-1:]))

    def level(self, frame):
        if not self.visible(frame):
            return None
        ranks = sorted((self.marker(frame, f"tier_{i}")[0], i) for i in range(1, 7))
        score, level = ranks[-1]
        if score < .85 or score - ranks[-2][0] < .06:
            return None
        if level == 6 and self.marker(frame, "max_level")[0] < .85:
            return None
        return level

    def identify(self, image, position, offset=0):
        if not self.banks or not self.roi or image.shape != (720, 1280, 3):
            return None
        left, top, w, h = self.roi
        left += position["center"][0]
        top += offset
        bottom = h * ART_HEIGHT / CARD_SIZE[1]
        if left < 0 or top < 0 or left + w > 1280 or top + bottom > 720:
            return None
        # Preserve BGR channel order throughout, including the local index.
        crop = image[top:top + h, left:left + w]
        card = np.asarray(Image.fromarray(crop).resize(
            (CARD_SIZE[0], ART_HEIGHT), Image.Resampling.BILINEAR, (0, 0, w, bottom)))
        for bank in self.banks:
            match = bank.match(card)
            if match.accepted:
                return match
        if self.titles:
            title = match_title(self.titles, image, position, self.height, offset)
            if title and title.accepted:
                return title
        return match
