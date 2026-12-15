"""Tile preprocessing shared by the offline training tools."""

import numpy as np
from PIL import Image


def tile_crop(image: Image.Image, x: int, y: int) -> np.ndarray:
    crop = image.crop((x - 28, y - 64, x + 28, y + 16)).resize((40, 56), Image.Resampling.BILINEAR)
    return np.asarray(crop, dtype=np.uint8).transpose(2, 0, 1)
