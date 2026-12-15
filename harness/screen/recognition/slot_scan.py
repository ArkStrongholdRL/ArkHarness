"""Recognize clear slots by comparing the settled preparation frame with empty-slot crops."""

from functools import lru_cache

import numpy as np
from PIL import Image

from ..capture import OCR_RESOURCE


PATCHES = {"hand": (-24, -86, 24, 38), "rack": (-22, -22, 22, 22)}


@lru_cache(maxsize=len(PATCHES))
def empty_references(area: str) -> np.ndarray | None:
    path = OCR_RESOURCE / "image" / "prep-slots" / f"{area}.png"
    if not path.is_file():
        return None
    with Image.open(path) as image:
        return np.asarray(image.convert("RGB"))[:, :, ::-1].astype(np.int16)


def empty_slots(image, area, centers, indices=None):
    references = empty_references(area)
    if references is None:
        return []
    x0, y0, x1, y1 = PATCHES[area]
    height, width = y1 - y0, x1 - x0
    if references.shape[0] != height * len(centers) or references.shape[1] % width:
        return []
    # Each atlas column is one reference view. Rows are ordered by screen slot.
    patches = references.reshape(len(centers), height, -1, width, 3).transpose(0, 2, 1, 3, 4)
    empty = []
    for slot in range(len(centers)) if indices is None else indices:
        x, y = centers[slot]
        crop = image[y + y0:y + y1, x + x0:x + x1]
        if crop.shape != (height, width, 3):
            continue
        # Match the actual background pixels. Texture-only correlation can accept a small item over a large tile.
        diff = np.abs(crop - patches[slot]).max(axis=3)
        if np.any((diff.mean(axis=(1, 2)) <= 3) & ((diff > 16).mean(axis=(1, 2)) <= 0.035)):
            empty.append(slot)
    return empty


def empty_slot_row(slot):
    return {"screenSlot": slot, "status": "empty", "name": None, "id": None, "baseId": None, "candidateIds": []}
