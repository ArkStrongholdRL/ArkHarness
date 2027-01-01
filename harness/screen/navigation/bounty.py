"""Resolve an on-screen bounty by its enemy portrait. The card name only separates cards that share an enemy."""

from collections import defaultdict
from difflib import SequenceMatcher
from functools import lru_cache
import re
from unicodedata import normalize

import numpy as np
from maa.define import TemplateMatchResult
from PIL import Image

from ...paths import STATIC
from ..native import Frame


# Elite variants look much like the base enemy. The right portrait leads by about 0.05 on PC and 0.07 on ADB.
MIN_PORTRAIT_LEAD = 0.02
MIN_NAME_LEAD = 0.05
# Text detection cuts off the top and bottom of the stylized title.
NAME_PADDING = 7


def draft_slots(frame: Frame) -> list[dict]:
    """The layout node supplies the title, portrait and optional taken marker for each visible slot."""
    layout = frame.first_hit("Draft.Layout")
    return frame.attach(layout)["slots"] if layout else []


def slot_taken(frame: Frame, slot: dict) -> bool:
    return "taken" in slot and frame.hit(slot["taken"])


def text_key(text: str) -> str:
    return re.sub(r"[\s·・•∙.:]+", "", normalize("NFKC", text))


def leader(scores: dict, lead: float):
    """The best-scoring key, or None when the runner-up is too close to tell them apart."""
    ranked = sorted(scores, key=scores.get, reverse=True)
    if not ranked or len(ranked) > 1 and scores[ranked[0]] - scores[ranked[1]] < lead:
        return None
    return ranked[0]


def normalized_samples(images):
    samples = images[..., 3::6, 3::6].astype(np.float32)
    samples = samples.reshape(-1, samples.shape[-2] * samples.shape[-1])
    samples -= samples.mean(axis=1, keepdims=True)
    return samples / np.maximum(np.linalg.norm(samples, axis=1, keepdims=True), 1)


@lru_cache(maxsize=2)
def portrait_bank(folder):
    root = STATIC / ("resource_pc" if folder.startswith("pc/") else "resource")
    images = {}
    for path in sorted((root / "image" / folder).glob("*.png")):
        with Image.open(path) as image:
            images[path.stem] = np.asarray(image.convert("L"))
    if len({im.shape for im in images.values()}) != 1:
        return None
    batch = np.stack(list(images.values()))
    return list(images), batch.shape[1:], normalized_samples(batch)


def portrait_candidates(frame, node, folder):
    """Rank templates on a coarse grid. MaaFW scores the finalists at native resolution."""
    bank = portrait_bank(folder)
    if bank is None:
        return []
    keys, shape, templates = bank
    x, y, w, h = frame.roi(node)
    crop = frame.image[y:y+h, x:x+w]
    if crop.shape[0] < shape[0] or crop.shape[1] < shape[1]:
        return []
    gray = np.asarray(Image.fromarray(crop[:, :, ::-1]).convert("L"))
    windows = np.lib.stride_tricks.sliding_window_view(gray, shape)[::2, ::2]
    patches = normalized_samples(windows)
    scores = np.einsum("ij,kj->ik", templates, patches).max(axis=1)
    return [keys[i] for i in scores.argsort()[-6:]]


class BountyCatalog:
    def __init__(self, cards: list[dict]):
        self.cards = defaultdict(list)
        for card in cards:
            self.cards[card["enemyKey"]].append(card)

    def enemy(self, frame: Frame, node: str) -> str | None:
        folder = frame.data(node)["recognition"]["param"]["template"][0]
        scores = {}
        for keys in (portrait_candidates(frame, node, folder), self.cards):
            for key in keys:
                if key not in self.cards:
                    continue
                result = frame.node(node, template=f"{folder}/{key}.png")
                if result is not None and result.hit and isinstance(result.best_result, TemplateMatchResult):
                    scores[key] = result.best_result.score
            if scores:
                return leader(scores, MIN_PORTRAIT_LEAD)
        return None

    def name(self, frame: Frame, node: str) -> tuple[str, tuple] | None:
        """The title re-read line by line on padded crops, and the box of its first line."""
        lines = []
        for x, y, width, height in sorted((tuple(row.box) for row in frame.rows(node)), key=lambda box: box[1]):
            if lines and y < lines[-1][3]:
                left, top, right, bottom = lines[-1]
                lines[-1] = [min(left, x), top, max(right, x + width), max(bottom, y + height)]
            else:
                lines.append([x, y, x + width, y + height])
        if not lines:
            return None
        text = ""
        for left, top, right, bottom in lines:
            roi = [left - NAME_PADDING, top - NAME_PADDING,
                   right - left + 2 * NAME_PADDING, bottom - top + 2 * NAME_PADDING]
            text += "".join(row.text for row in frame.rows(node, roi=roi, only_rec=True))
        left, top, right, bottom = lines[0]
        return text_key(text), (left, top, right - left, bottom - top)

    def offer(self, frame: Frame, position: dict) -> tuple[dict, tuple] | None:
        title, portrait = position["title"], position["portrait"]
        enemy = self.enemy(frame, portrait)
        if enemy is None:
            return None
        candidates = {card["effectId"]: card for card in self.cards[enemy]}
        if len(candidates) == 1:
            return next(iter(candidates.values())), tuple(frame.roi(title))
        name, box = self.name(frame, title) or ("", tuple(frame.roi(title)))
        best = leader({key: SequenceMatcher(None, name, text_key(card["name"])).ratio()
                       for key, card in candidates.items()}, MIN_NAME_LEAD)
        return (candidates[best], box) if best else None
