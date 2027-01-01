"""Optional shop-skin readings. All marker comparisons are local to a single expanded frame."""
from dataclasses import dataclass
from functools import lru_cache
from zipfile import BadZipFile

import numpy as np
from PIL import Image

from .shop_templates import INDEX

CONTROLS = ("level", "freeze", "unfreeze", "max_level", "empty", "zero_cost",
            *(f"tier_{n}" for n in range(1, 7)))


def marker(pixels, roi):
    x, y, w, h = roi
    if pixels.dtype != np.uint8 or pixels.ndim != 2 or min(pixels.shape) < 4 or max(pixels.shape) > 256:
        raise ValueError("Invalid shop control")
    step = 2 if min(w, h) >= 32 else 1
    template = np.asarray(Image.fromarray(pixels).resize((w, h), Image.Resampling.BILINEAR), np.float32)
    template = template[::step, ::step]
    template = template - template.mean()
    template /= max(1, np.linalg.norm(template))

    def find(image, cx=0, travel=0, *, offset=0):
        top = y + offset
        patch = image[top-5:top+h+5+travel, cx+x-5:cx+x+w+5]
        if patch.shape[:2] != (h + 10 + travel, w + 10):
            return 0., 0
        grey = patch.astype(np.float32) @ np.array([.114, .587, .299], np.float32)
        windows = np.lib.stride_tricks.sliding_window_view(grey, (h, w))[:, :, ::step, ::step]
        dot = np.einsum("ijxy,xy->ij", windows, template)
        total = np.einsum("ijxy->ij", windows)
        energy = np.einsum("ijxy,ijxy->ij", windows, windows) - total ** 2 / template.size
        scores = dot / np.sqrt(np.maximum(1, energy))
        i = int(scores.argmax())
        return float(scores.flat[i]), i // scores.shape[1] - 5

    return find


@dataclass(frozen=True)
class Controls:
    level: int | None = None
    reward: bool | None = None
    reward_slots: int = 0
    offset: int = 0


class ShopControls:
    def __init__(self, data, geometry, layout):
        self.button = geometry["button"]
        self.headings = [marker(data["level"], box) for box in geometry["headings"]]
        self.tiers = [marker(data[f"tier_{i}"], box) for i, box in enumerate(geometry["tiers"], 1)]
        self.maximum = marker(data["max_level"], geometry["maxLevel"])
        # The cursor often covers either the snowflake or the lettering.
        # Look at the icon on a blue button and the text on a dimmed one.
        x, y, w, h = geometry["freeze"]
        freeze = data["freeze"]
        self.ice = marker(freeze[:, :freeze.shape[1] // 2], (x, y, w // 2, h))
        self.label = marker(freeze[:, -(freeze.shape[1] // 3):], (x + w - w // 3, y, w // 3, h))
        self.unfreeze = marker(data["unfreeze"], geometry["freeze"])
        self.badge = marker(data["zero_cost"], geometry["zeroCost"])
        self.empty = marker(data["empty"], geometry["empty"])
        self.travel = geometry["travel"]
        self.centers = [p["center"][0] for p in layout]

    def read(self, image):
        if image.shape != (720, 1280, 3):
            return Controls()
        ranks = sorted((match(image)[0], i) for i, match in enumerate(self.tiers, 1))
        value, level = ranks[-1]
        if value < .88 or value - ranks[-2][0] < .10:
            return Controls()
        heading = self.headings[0 if level == 1 else 1 if level <= 3 else 2]
        if heading(image)[0] < .86 or level == 6 and self.maximum(image)[0] < .85:
            return Controls()
        last = self.centers[-3:]
        badges = [self.badge(image, cx, self.travel) for cx in last]
        shifts = [dy for score, dy in badges if score >= .85]
        x, y, w, h = self.button
        b, g, r = image[y:y+h, x:x+w].astype(np.int16).transpose(2, 0, 1)
        if not shifts:
            blue = (b > 78) & (b > g + 25) & (b > r + 47)
            if ((blue.mean() >= .80 and self.ice(image)[0] >= .90)
                    or ((b > r + 32).mean() >= .80 and self.unfreeze(image)[0] >= .90)):
                return Controls(level, False)
        elif max(shifts) - min(shifts) <= 3:
            # Neither a dark button nor free offers alone prove a reward.
            colors = np.stack((b, g, r))
            disabled = (colors.max(0) < 125) & (np.ptp(colors, axis=0) < 32)
            dark = disabled.mean() >= .80 or (disabled.mean() >= .50 and self.label(image)[0] >= .90)
            # The empty labels move with the badges, not the level panel.
            offset = round(sum(shifts) / len(shifts)) if min(shifts) > 2 else 0
            prefix = self.centers[:-3]
            if dark and any(self.empty(image, cx, offset=offset)[0] >= .85 for cx in reversed(prefix)):
                if len(shifts) >= 2:
                    return Controls(level, True, 3, offset)
                if badges[-1][0] >= .85 and all(
                        self.empty(image, cx, offset=offset)[0] >= .85 for cx in last[:2]):
                    return Controls(level, True, 1, offset)
        return Controls(level)


@lru_cache(maxsize=1)
def load_controls():
    if not INDEX.is_file():
        return None
    try:
        with np.load(INDEX, allow_pickle=False) as data:
            if data["version"].item() != 1 or "ui_level" not in data:
                return None
            from ..device.hud import load_slots
            slots = load_slots()
            if geometry := slots.get("shopControls"):
                layout = max(slots["shop"]["layouts"].values(), key=len)
                return ShopControls({k: data["ui_" + k] for k in CONTROLS}, geometry, layout)
    except (OSError, EOFError, BadZipFile, KeyError, ValueError, IndexError, TypeError):
        return None
    return None


def shop_controls(frame):
    if not hasattr(frame, "local_shop_controls"):
        controls = load_controls()
        frame.local_shop_controls = controls.read(frame.image) if controls else Controls()
    return frame.local_shop_controls
