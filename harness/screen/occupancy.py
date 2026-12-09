"""Read candidate board occupancy from one preparation screenshot."""

from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image


def tile_crop(image: Image.Image, x: int, y: int) -> np.ndarray:
    crop = image.crop((x - 28, y - 64, x + 28, y + 16)).resize((40, 56), Image.Resampling.BILINEAR)
    return np.asarray(crop, dtype=np.uint8).transpose(2, 0, 1)


@lru_cache(maxsize=2)
def load_occupancy_model(path: Path):
    import torch

    return torch.jit.load(str(path), map_location="cpu").eval()


def board_occupancy(image: np.ndarray, points: dict, model_path: Path) -> dict:
    if not points:
        return {}
    import torch

    rgb = Image.fromarray(np.ascontiguousarray(image[:, :, ::-1]))
    batch = torch.from_numpy(np.stack([tile_crop(rgb, x, y) for x, y in points.values()]))
    with torch.inference_mode():
        scores = load_occupancy_model(model_path)(batch).sigmoid().tolist()
    return dict(zip(points, scores, strict=True))
