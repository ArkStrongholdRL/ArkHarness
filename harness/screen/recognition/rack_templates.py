"""Match the exposed part of a rack icon against a known equipment pool."""

from functools import lru_cache

import numpy as np

from .shop_templates import GEOMETRY, load_artwork


@lru_cache(maxsize=32)
def _samples(art, label):
    if label not in art.labels:
        return None
    colors = art.samples[art.labels.index(label)].astype(np.float32)
    y, x = GEOMETRY["item"].grid()
    # Ignore neutral background pixels from the shop artwork index.
    mask = np.abs(colors - 40).max(axis=1) > 20
    if mask.sum() < 40 or (mask & (y < 0)).sum() < 20:
        return None
    # The rack uses a smaller sprite than the shop. Allow for variation
    # in the art bounds and the camera's horizontal offset.
    scale, dy, dx = np.mgrid[.43:.64:.025, -7:4, -3:10].reshape(3, -1, 1)
    return (np.rint(dy + y[mask] * scale).astype(int), np.rint(dx + x[mask] * scale).astype(int),
            colors[mask], y[mask] < 0)


def rack_icon(image, center, labels):
    """Require a distinctive match even if the pool has a single member."""
    art = load_artwork().get("item")
    if not labels or not art or image.shape != (720, 1280, 3):
        return None
    x, y = center
    if not (45 <= x < 1235 and 45 <= y < 675):
        return None
    scores = {}
    contrast = {}
    for label in labels:
        sample = _samples(art, label)
        if sample is None:
            return None
        dy, dx, colors, top = sample
        pixels = image[y + dy, x + dx]
        error = np.abs(pixels - colors).mean(axis=2)
        similarity = np.maximum(0, 1 - error / 55)
        # Bench sprites can occlude the lower half. Still require some
        # support from the complete icon at the very same alignment.
        full = similarity.mean(axis=1)
        upper = similarity[:, top].mean(axis=1)
        similarity = np.maximum(full, .35 * full + .65 * upper)
        best = int(similarity.argmax())
        scores[label] = float(similarity[best])
        # A different golden item can have a similar colour halo, but
        # the glow by itself lacks the artwork's internal contrast.
        contrast[label] = pixels[best, top].std(axis=0).mean() / max(1., colors[top].std(axis=0).mean())
    best = max(scores, key=scores.get)
    score = scores.pop(best)
    if contrast[best] < .6 or score < .40 or score - max(scores.values(), default=0) < .11:
        return None
    return best


def rack_glow(image, center):
    """A warm highlight above the sprite corroborates a projected upgrade."""
    x, y = center
    b, g, r = image[y - 45:y - 14, x - 18:x + 19].transpose(2, 0, 1)
    fraction = np.mean((r >= 248) & (g > 201) & (b < 132))
    # A dim or partially covered highlight cannot confirm either variant.
    if .05 <= fraction <= .20:
        return None
    return bool(fraction > .20)
