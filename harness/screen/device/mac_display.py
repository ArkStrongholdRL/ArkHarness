"""Translate between window pixels and ArkHarness's mobile 1280 × 720 grid."""

from dataclasses import dataclass

import numpy as np
from PIL import Image


@dataclass(frozen=True)
class Surface:
    width: int
    height: int
    top: int

    @classmethod
    def detect(cls, shape):
        height, width, channels = shape
        top = height - round(width * 9 / 16)
        if width < 960 or channels != 3 or top not in (0, 27, 28, 29):
            raise ValueError(f"Expected a 16:9 game window with an optional title bar, got {width}×{height}")
        return cls(width, height, top)

    def point(self, x, y):
        if not (0 <= x < 1280 and 0 <= y < 720):
            raise ValueError("Point outside the game")
        return (min(self.width - 1, round(x * self.width / 1280)),
                min(self.height - 1, self.top + round(y * (self.height - self.top) / 720)))

    def normalize(self, image):
        content = image[self.top:]
        if content.shape[:2] == (720, 1280):
            return np.ascontiguousarray(content)
        return np.array(Image.fromarray(content).resize((1280, 720), Image.Resampling.BILINEAR))

    def drag_point(self, origin, x, y):
        # Invert MaaFramework 6.1.0b2 GestureInput.mm's scroll multipliers.
        x0, y0 = origin
        x1, y1 = self.point(x, y)
        return x0 + round((x1 - x0) * 463 / 620), y0 + round((y1 - y0) * 232 / 292)
