"""Keep the paid row across preparation decisions, separate from reward offers."""

from dataclasses import dataclass

import numpy as np


def _portrait(image: np.ndarray, roi: list[int]) -> np.ndarray:
    # Exclude the price badge. Affordability dims the artwork without changing
    # its identity, so compare contrast rather than absolute brightness.
    x, y, w, h = roi
    crop = image[y + h // 5:y + h:2, x:x + w:2]
    pixels = crop.astype(np.float32)
    pixels -= pixels.mean(axis=(0, 1))
    return pixels / max(float(np.sqrt((pixels * pixels).sum())), 1.0)


@dataclass
class PaidShop:
    game: int
    round: int
    mode: str
    level: int
    slots: list[dict | None]
    portraits: list[np.ndarray | None]
    frozen: bool = False

    @classmethod
    def capture(cls, reader, game, state, image):
        shop = state["self"]["shop"]
        mode = state["config"].get("modeId") or reader.mode_id_hint
        rnd = state["match"].get("round")
        slots = shop.get("slots")
        if (image is None or not slots or not rnd or shop.get("rewardPhase") is not False
                or shop.get("rewardOffer") or shop.get("rewardPending") or shop.get("levelPreview")):
            return None
        positions = reader.shop_positions(reader.mode_records.get(mode, {}), shop["level"], image=image)
        if not positions or len(positions) != len(slots):
            return None
        portraits = [None] * len(slots)
        empty_prefix = True
        for pos in positions:
            i = pos["engineIndex"]
            card = slots[i]
            if card and card.get("sold"):
                continue
            # An upgrade inserts empty cells on the left. The old item
            # remains immediately after them, even at the next level.
            # Elsewhere an item in a chess cell is a suspect face match.
            if card and (card.get("kind") == pos["kind"] or empty_prefix and card.get("kind") == "item"):
                portraits[i] = _portrait(image, reader.shop_face_roi(pos))
            empty_prefix = False
        return cls(game, rnd, mode, shop["level"], [dict(s) if s else None for s in slots], portraits,
                   frozen=shop.get("frozen") is True)

    def purchased(self, receipt: dict) -> bool:
        if not receipt.get("submitted") or receipt.get("alreadyTracked") or receipt.get("bookkeeping"):
            return False
        i = receipt["slot"]
        card = self.slots[i] if 0 <= i < len(self.slots) else None
        if (not card or card.get("id") != receipt.get("id") or receipt.get("round") != self.round
                or receipt.get("shopLevel") != self.level or receipt.get("price") != card.get("price")):
            return False
        self.slots[i] = dict(kind=None, id=None, price=None, sold=True, frozen=None)
        return True

    def project(self, reader, frame, mode, rnd, level, positions):
        """Map the right-anchored visible row back to the new engine indices."""
        if rnd != self.round or mode.get("modeId") != self.mode or level not in (self.level, self.level + 1):
            return {}
        old = reader.shop_positions(mode, self.level)
        if not old or len(old) != len(self.slots) or len(old) > len(positions):
            return {}
        known = {}
        for src, dst in zip(reversed(old), reversed(positions)):
            i = src["engineIndex"]
            card = self.slots[i]
            if not card:
                continue
            if card.get("sold"):
                # A receipt predicts a sale. A live card on the next row still
                # needs identification, even if it occupies the same position.
                if dst.get("soldROI") and frame.shop_sold(dst["soldROI"]):
                    known[dst["engineIndex"]] = dict(card)
                continue
            kind, key = card.get("kind"), card.get("id")
            previous = self.portraits[i]
            if previous is None or not key or reader.offer_kinds.get(key) != kind:
                continue
            fixed = reader.fixed_shop_price(kind, key, mode)
            if fixed is not None and card.get("price") not in (None, fixed):
                continue
            # Effects can swap a random offer, e.g. on sale. Only reuse a
            # surviving identity when its artwork still agrees with the row.
            current = _portrait(frame.image, reader.shop_face_roi(dst))
            if previous.shape != current.shape or (previous * current).sum() < .90:
                continue
            known[dst["engineIndex"]] = dict(card, price=fixed, frozen=None)
        return known
