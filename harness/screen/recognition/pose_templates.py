"""Optional same-crop verification of uncertain field and hand names."""

from collections import defaultdict
from functools import lru_cache
from zipfile import BadZipFile

import numpy as np
from PIL import Image, ImageFilter

from ...paths import ROOT, template_index

LOCAL_INDEX = ROOT / ".local" / "pose-templates.npz"
INDEX = template_index(LOCAL_INDEX)
# 3 px cells over the head and shoulders of a foot-aligned 160 x 140 render.
HEIGHT, WIDTH = 15, 18
LOWER = 24
MIN_AREA = HEIGHT * WIDTH / 4


def visible_mask(alpha):
    # The tier badge often covers one corner. The next row can hide the shoulders.
    mask = np.clip((alpha.astype(np.float32) - 114) / 141, 0, 1)
    mask[..., 4:9, :4] *= .1
    mask[..., -2:, :] *= .38
    return mask


def interpolation(coords, size):
    axis = np.arange(size, dtype=np.float32)
    return np.maximum(0, 1 - np.abs(coords.clip(0, size - 1)[..., None] - axis))


@lru_cache(maxsize=4)
def projection(hand, offset=0):
    # The model has already corrected the camera scale. Search residual offsets
    # around the foot in its 54 x 96 input, independently along each axis.
    scales = (.685, .72, .75, .78, .815) if hand else (.49, .515, .535, .55, .57, .595)
    scale = np.array(scales, np.float32)[:, None, None]
    radius = 3 if hand else 4
    dx = np.arange(-radius, radius + 1, dtype=np.float32)[:, None] * 1.5
    dy = np.arange(-2, 3, dtype=np.float32)[:, None] * 1.5
    x = 26.5 + dx + (3 * np.arange(WIDTH, dtype=np.float32) - 25.5) * scale
    y = 80.5 + dy + (3 * np.arange(HEIGHT, dtype=np.float32) - 79.5 + offset) * scale
    return interpolation(x, 54).reshape(len(scale), -1, 54), interpolation(y, 96).reshape(-1, 96), len(dy)


def samples(crop, hand, offset=0):
    blurred = Image.fromarray(crop).filter(ImageFilter.GaussianBlur(2.3))
    color = crop - .8 * np.asarray(blurred, np.float32)
    x, y, shifts = projection(hand, offset)
    # Separable bilinear sampling shares rows across all horizontal offsets.
    rows = (y @ color.reshape(96, -1)).reshape(len(x), -1, 54, 3)
    grid = x @ rows.transpose(0, 2, 1, 3).reshape(len(x), 54, -1)
    grid = grid.reshape(len(x), -1, WIDTH, shifts, HEIGHT, 3)
    return np.ascontiguousarray(grid.transpose(0, 3, 1, 4, 2, 5)).reshape(-1, HEIGHT * WIDTH, 3)


class PoseTemplates:
    def __init__(self, labels, images, masks, identity, occupancy, model, offsets):
        self.identity, self.occupancy = identity, occupancy
        self.vocabulary = model.vocab[1:]
        self.protected = set(model.summons).union(model.substitutes)
        mask = visible_mask(masks)
        self.offsets = offsets
        self.indices = defaultdict(list)
        # A few opaque pixels on a small sprite match too many backgrounds.
        for i, name in enumerate(labels):
            if mask[i].sum() >= MIN_AREA:
                self.indices[name].append(i)
        self.mask = mask
        weight = np.maximum(1, 3 * mask.sum((1, 2)))
        rgb = images.astype(np.float32)
        mean = (mask * rgb.sum(3)).sum((1, 2)) / weight
        rgb -= mean[:, None, None, None]
        norm = np.sqrt((mask * (rgb ** 2).sum(3)).sum((1, 2)))
        self.vectors = rgb * mask[..., None] / np.maximum(1, norm)[:, None, None, None]

    def _correlations(self, crop, ids, hand, offset):
        def mirrored(block):
            selected = block[ids]
            return np.concatenate((selected, selected[:, :, ::-1])).reshape(2 * len(ids), -1)

        patch = samples(crop, hand, offset)
        # Weighted, zero-mean normalized correlation over the opaque part of each pose.
        mask = mirrored(self.mask)
        r, g, b = patch.transpose(2, 0, 1)
        total = (r + g + b) @ mask.T
        energy = (r * r + g * g + b * b) @ mask.T - total ** 2 / np.maximum(1, 3 * mask.sum(1))
        dot = patch.reshape(len(patch), -1) @ mirrored(self.vectors).T
        return (dot / np.sqrt(np.maximum(1, energy))).max(0).reshape(2, -1).max(0)

    def scores(self, crop, names, hand):
        ids = np.array([i for name in names for i in self.indices[name]])
        # A short sprite has its head lower. Use exactly one calibrated window
        # per pose instead of giving some names two attempts at the same crop.
        lower = self.offsets[ids] == LOWER
        if lower.any():
            best = np.empty(len(ids), dtype=np.float32)
            best[lower] = self._correlations(crop, ids[lower], hand, LOWER)
            if not lower.all():
                best[~lower] = self._correlations(crop, ids[~lower], hand, 0)
        else:
            best = self._correlations(crop, ids, hand, 0)
        # Compare distinct names, never two costumes or orientations of the same operator.
        offsets = np.cumsum([0] + [len(self.indices[name]) for name in names[:-1]])
        return np.maximum.reduceat(best, offsets)

    def __call__(self, row, crop, probabilities):
        top = row.get("top")
        if (not top or top[0][0] in self.protected or row.get("confidence", 1) >= self.identity
                or 1 - row["p_empty"] < self.occupancy
                or row.get("summon") or row.get("owner_missing") or row.get("substitute")):
            return
        shortlist = [self.vocabulary[i] for i in np.argsort(-probabilities)[:5]]
        names = [name for name in shortlist if name in self.indices]
        if len(names) < 2 or names[0] != top[0][0] or crop.shape != (96, 54, 3):
            return
        hand = "slot" in row
        values = self.scores(crop, names, hand)
        # A board sprite can lean during an attack. Require stronger evidence
        # for a rotated crop or a name beyond the model's reported top three.
        rotated = not hand and .42 <= values.max() < .66
        if rotated:
            image = Image.fromarray(crop)
            for angle in (12, -12):
                aligned = image.rotate(angle, Image.Resampling.BILINEAR, center=(27, 46))
                values = np.maximum(values, self.scores(np.asarray(aligned), names, hand))
        first, second = np.argsort(-values)[:2]
        score = float(values[first])
        gap = score - float(values[second])
        rank = shortlist.index(names[first]) + 1
        minimum, margin = (.70, .16) if rotated or rank > 3 else (.66, .14)
        if (score < minimum or gap < margin or names[first] in self.protected
                or row.get("operator") not in (None, names[first])):
            return
        # Correlation is not a probability. Admit only at the ordinary name
        # threshold, retaining the raw model distribution and stricter checks.
        row["templateIdentity"] = dict(similarity=round(score, 4), margin=round(gap, 4), modelRank=rank,
                                       modelConfidence=row["confidence"], modelOperator=row.get("operator"))
        row.update(operator=names[first], confidence=self.identity)


def load_poses(model, identity, occupancy):
    if not INDEX.is_file():
        return None
    try:
        with np.load(INDEX, allow_pickle=False) as index:
            version = index["version"].item()
            if version not in (1, 2):
                return None
            labels, images, masks = index["labels"], index["images"], index["masks"]
            shape = (len(labels), HEIGHT, WIDTH)
            offsets = index["offsets"] if version == 2 else np.zeros(len(labels), np.uint8)
            if (offsets.shape != labels.shape or offsets.dtype != np.uint8
                    or not np.isin(offsets, (0, LOWER)).all()):
                return None
            if (labels.ndim != 1 or labels.dtype.kind != "U" or images.dtype != np.int16
                    or images.shape != (*shape, 3) or masks.dtype != np.uint8 or masks.shape != shape):
                return None
    except (OSError, EOFError, BadZipFile, KeyError, ValueError, IndexError, TypeError):
        return None
    # A substitute or summon can be a useful competing template, never a result.
    keep = np.isin(labels, model.vocab[1:])
    if len(set(labels[keep])) < 2:
        return None
    return PoseTemplates(labels[keep].tolist(), images[keep], masks[keep], identity, occupancy, model, offsets[keep])
