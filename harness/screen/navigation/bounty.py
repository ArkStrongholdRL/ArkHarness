"""Resolve an on-screen bounty by its enemy portrait. The card name only separates cards that share an enemy."""

from collections import defaultdict
from difflib import SequenceMatcher
import re
from unicodedata import normalize

from maa.define import TemplateMatchResult

from ..native import Frame


SLOTS = ("Left", "Center", "Right")
MULTI_SLOTS = 6
# Elite variants look much like the base enemy. The right portrait leads by about 0.05 on PC and 0.07 on ADB.
MIN_PORTRAIT_LEAD = 0.02
MIN_NAME_LEAD = 0.05
# Text detection cuts off the top and bottom of the stylized title.
NAME_PADDING = 7


def text_key(text: str) -> str:
    return re.sub(r"[\s·・•∙.:]+", "", normalize("NFKC", text))


def leader(scores: dict, lead: float):
    """The best-scoring key, or None when the runner-up is too close to tell them apart."""
    ranked = sorted(scores, key=scores.get, reverse=True)
    if not ranked or len(ranked) > 1 and scores[ranked[0]] - scores[ranked[1]] < lead:
        return None
    return ranked[0]


class BountyCatalog:
    def __init__(self, cards: list[dict]):
        self.cards = defaultdict(list)
        self.by_title = defaultdict(set)
        for card in cards:
            self.cards[card["enemyKey"]].append(card)
            self.by_title[text_key(card["name"])].add(card["enemyKey"])

    def enemy(self, frame: Frame, node: str, title: str = "") -> str | None:
        folder = frame.data(node)["recognition"]["param"]["template"][0]
        # A unique title narrows the portrait lookup on timed joint turns.
        matches = self.by_title.get(title)
        if matches and len(matches) == 1:
            key = next(iter(matches))
            if frame.hit(node, template=f"{folder}/{key}.png"):
                return key
        scores = {}
        for key in self.cards:
            result = frame.node(node, template=f"{folder}/{key}.png")
            if result is not None and result.hit and isinstance(result.best_result, TemplateMatchResult):
                scores[key] = result.best_result.score
        return leader(scores, MIN_PORTRAIT_LEAD)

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

    def offer(self, frame: Frame, slot: int) -> tuple[dict, tuple] | None:
        multi = frame.hit("Bounty.MultiTurn")
        if not multi and slot >= len(SLOTS):
            return None
        title = f"Bounty.MultiName{slot}" if multi else f"Bounty.Name{SLOTS[slot]}"
        portrait = f"Bounty.MultiPortrait{slot}" if multi else f"Bounty.Portrait{SLOTS[slot]}"
        # The click target stays on the title even when its text was not found.
        name, box = self.name(frame, title) or ("", tuple(frame.roi(title)))
        enemy = self.enemy(frame, portrait, name if multi else "")
        if enemy is None:
            return None
        candidates = {card["effectId"]: card for card in self.cards[enemy]}
        best = leader({key: SequenceMatcher(None, name, text_key(card["name"])).ratio()
                       for key, card in candidates.items()}, MIN_NAME_LEAD)
        return (candidates[best], box) if best else None
