"""Match equipment cards against locally supplied transparent artwork."""

from functools import lru_cache

import numpy as np


GRID = np.mgrid[-48:49:4, -48:49:4].reshape(2, -1)
BACKGROUNDS = (185, 40)


def sample_icon(bgra):
    """Sample premultiplied color and alpha before compositing on light and dark cards."""
    h, w = bgra.shape[:2]
    center = np.array([(h - 1) / 2, (w - 1) / 2])[:, None]
    y, x = np.rint(GRID / .625 + center).astype(int) + 4
    y, x = y.clip(2, h + 5), x.clip(2, w + 5)
    pixels = np.pad(bgra, ((4, 4), (4, 4), (0, 0))).astype(np.float32)
    pixels[:, :, 3] /= 255
    pixels[:, :, :3] *= pixels[:, :, 3:]
    # Low pass the original art at the sample points to tolerate video resampling.
    blurred = sum(pixels[y + dy, x + dx] * wy * wx
                  for dy, wy in ((-2, 1), (0, 2), (2, 1))
                  for dx, wx in ((-2, 1), (0, 2), (2, 1))) / 16
    matte = np.asarray(BACKGROUNDS, np.float32)[:, None, None]
    return np.rint(blurred[:, :3] + matte * (1 - blurred[:, 3:])).clip(0, 255).astype(np.uint8)


def normalize(values):
    vectors = values.reshape(len(values), -1).astype(np.float32)
    vectors -= vectors.mean(1, keepdims=True)
    return vectors / np.maximum(1, np.linalg.norm(vectors, axis=1, keepdims=True))


def chroma(pixels):
    rgb = pixels.astype(np.float32)
    return normalize(rgb - rgb.mean(2, keepdims=True))


def edges(pixels):
    gray = pixels.mean(2, dtype=np.float32).reshape(-1, 25, 25)
    laplacian = gray[:, 1:-1, 1:-1] - .25 * (gray[:, :-2, 1:-1] + gray[:, 2:, 1:-1]
                                           + gray[:, 1:-1, :-2] + gray[:, 1:-1, 2:])
    return normalize(laplacian)


@lru_cache(maxsize=4)
def offsets(scale):
    # Floating equipment can sit below the center of the artwork box.
    y, x = np.rint(GRID * scale).astype(np.intp)
    dx, dy = np.meshgrid(np.arange(-6, 7, 2), (-3, -1, 1, 3, 8, 11))
    return y + dy.reshape(-1, 1), x + dx.reshape(-1, 1)


class ItemIcons:
    def __init__(self, labels, samples):
        if (len(labels) < 2 or len(set(labels)) != len(labels) or samples.dtype != np.uint8
                or samples.shape != (len(labels), len(BACKGROUNDS), GRID.shape[1], 3)):
            raise ValueError("Invalid equipment artwork index")
        self.labels = tuple(labels)
        pixels = samples.reshape(len(labels) * len(BACKGROUNDS), -1, 3)
        self.vectors = normalize(pixels)
        self.checks = ((chroma, chroma(pixels)), (edges, edges(pixels)))

    def match(self, image, cx, cy, scale):
        y, x = offsets(scale)
        height, width = image.shape[:2]
        if cx + x.min() < 0 or cx + x.max() >= width or cy + y.min() < 0 or cy + y.max() >= height:
            return None
        pixels = image[cy + y, cx + x]
        scores = (normalize(pixels) @ self.vectors.T).reshape(len(y), len(self.labels), -1)
        # Keep all icons as competitors, even ones absent from the current shop.
        best = scores.max((0, 2))
        first, second = np.argsort(-best)[:2]
        score, gap = float(best[first]), float(best[first] - best[second])
        if score >= .65 and gap >= .10:
            return self.labels[first], score, gap, "art"
        if score < .35 or gap < .04:
            return None
        # Similar variants can differ only in color. A glow can wash out
        # the background but leave sharp edges. Require the same icon at the
        # original displacement and matte to beat every competing alignment.
        index = scores[:, first].argmax()
        shift, matte = divmod(int(index), len(BACKGROUNDS))
        for feature, vectors in self.checks:
            check = (feature(pixels) @ vectors.T).reshape(scores.shape)
            similarity = float(check[shift, first, matte])
            check[:, first] = -1
            margin = similarity - float(check.max())
            if similarity >= .80 and margin >= .08:
                return self.labels[first], similarity, margin, feature.__name__
        return None
