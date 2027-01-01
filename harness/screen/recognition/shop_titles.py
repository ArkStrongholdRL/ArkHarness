"""Optional, local name strips for PC shop cards with obscured artwork."""
from functools import lru_cache
from zipfile import BadZipFile

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

HEIGHT = 14


def render_titles(path, names):
    font = ImageFont.truetype(str(path), 64)
    try:
        axes = font.get_variation_axes()
    except (OSError, AttributeError):
        axes = []
    if len(axes) == 1 and axes[0]["minimum"] <= 600 <= axes[0]["maximum"]:
        font.set_variation_by_axes([600])
    mid = sum(font.getbbox("田")[1:4:2]) / 2
    labels, tiles = [], []
    for name in sorted(set(names)):
        width = round(font.getlength(name))
        if not 1 <= width <= 7 * 64:
            continue
        tile = Image.new("L", (width + 24, 64))
        ImageDraw.Draw(tile).text((0, 32 - mid), name, font=font, fill=255)
        small = tile.resize((round(tile.width * HEIGHT / 64), HEIGHT), Image.Resampling.BILINEAR)
        tiles.append(np.asarray(small.filter(ImageFilter.GaussianBlur(.5))))
        labels.append(name)
    if len(labels) < 2:
        raise ValueError("Need at least two shop names")
    return dict(name_labels=labels, name_widths=[a.shape[1] for a in tiles], name_tiles=np.hstack(tiles))


class NameStrips:
    def __init__(self, names, widths, tiles, region):
        if (names.ndim != 1 or names.dtype.kind != "U" or len(set(names)) != len(names) or len(names) < 2
                or widths.shape != names.shape or widths.dtype.kind not in "iu"
                or np.any((widths < 5) | (widths > 104)) or tiles.dtype != np.uint8
                or tiles.shape != (HEIGHT, int(widths.sum()))):
            raise ValueError("Invalid shop name index")
        self.names = names.tolist()
        self.widths = widths.astype(np.intp)
        self.width = int(widths.max())
        self.region = region
        vectors = np.zeros((len(names), HEIGHT, self.width), np.float32)
        for i, sample in enumerate(np.split(tiles, np.cumsum(self.widths)[:-1], axis=1)):
            sample = sample.astype(np.float32)
            sample -= sample.mean()
            vectors[i, :, :sample.shape[1]] = sample / max(1, np.linalg.norm(sample))
        self.vectors = vectors.reshape(len(names), -1)

    def match(self, image, center, offset):
        left, top, dx, dy = self.region
        x, y = center + left, top + offset
        if (image.shape != (720, 1280, 3) or x < 0 or x + self.width + dx > 1280
                or y < 0 or y + HEIGHT > 720):
            return None
        region = image[y:y+HEIGHT+dy, x:x+self.width+dx]
        gray = region.astype(np.float32) @ np.array([.114, .587, .299], np.float32)
        crops = np.lib.stride_tricks.sliding_window_view(gray, (HEIGHT, self.width))
        patches = crops.copy().reshape(-1, HEIGHT, self.width)
        # The templates have zero-mean ink and zero padding. Normalize over
        # each actual name width in one pass, for either text polarity.
        patches -= patches.mean((1, 2), keepdims=True)
        sums = np.cumsum(patches.sum(1), 1)
        squares = np.cumsum((patches ** 2).sum(1), 1)
        sizes = HEIGHT * np.arange(1, self.width + 1, dtype=np.float32)
        norm = np.sqrt(np.maximum(1, squares - sums ** 2 / sizes))
        dot = patches.reshape(len(patches), -1) @ self.vectors.T
        scores = (np.abs(dot) / norm[:, self.widths - 1]).max(0)
        i, j = np.argsort(-scores)[:2]
        name = self.names[i]
        score, gap = float(scores[i]), float(scores[i] - scores[j])
        if score >= (.86 if len(name) == 1 else .78) and gap >= .10:
            return name, score, gap
        return None


@lru_cache(maxsize=1)
def load_names(index):
    if not index.is_file():
        return None
    try:
        with np.load(index, allow_pickle=False) as data:
            if data["version"].item() != 1 or "name_tiles" not in data:
                return None
            from ..device.hud import load_slots
            if region := load_slots().get("shopControls", {}).get("names"):
                return NameStrips(data["name_labels"], data["name_widths"], data["name_tiles"], region)
    except (OSError, EOFError, BadZipFile, KeyError, ValueError, IndexError, TypeError):
        return None
    return None
