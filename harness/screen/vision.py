"""One observation of a supplied frame. No device access, retries or actions."""

from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

from .native import Frame
from .recognition.shop_memory import PaidShop

if TYPE_CHECKING:
    from .read import Reader


@dataclass
class Observation:
    route: str
    state: dict | None = None
    shop_evidence: dict | None = None
    roster: dict | None = None


def shop_reward_phase(frame: Frame) -> bool | None:
    """Classify the freeze button on an already verified expanded shop."""
    if frame.hit("Shop.FreezeDisabledColor"):
        return True
    if frame.hit("Shop.FreezeEnabledColor"):
        return False
    return None


def rack_roster(reader: "Reader", frame: Frame) -> dict:
    """Raw model evidence only. Never replace tracked identities with predictions."""
    from .board.field import recognizer
    from .equipment_read import equipment_recognizer

    field = recognizer()
    equipment = equipment_recognizer()
    rgb = frame.image[:, :, ::-1]
    view = "shopExpanded"
    centers = reader.slots["equipment"]["centersByView"][view]
    return {
        "board": getattr(frame, "field_rows", None),
        "hand": field.recognize_bench(rgb, view=view, include_empty=True) if field else None,
        "equipment": equipment.recognize(rgb, centers=centers) if equipment else None,
    }


def roster_conflicts(reader, observation, track, areas, *, skip_hand_slot=None):
    """Compare the paid shop's existing prep frame with provisional holdings.

    Only positive contradictions invalidate a region. A model abstention is
    not evidence that an operator left the formation.
    """
    from .board.field import confident_operator, field_identity
    from .hand import bench_rows

    def contradicts(row, piece):
        if row.get("fusedFrames") or piece and piece.kind == "token":
            return False
        empty = row.get("p_empty")
        if empty is None:
            return False
        if piece is None:
            return empty <= .05
        if empty >= .95:
            return True
        # The bench model reports a tier and gold flag without a separate tier score.
        if (empty <= .05 and confident_operator(row, .95) and row.get("tier") and type(row.get("gold")) is bool
                and row.get("tier_confidence", 1 if "slot" in row else 0) >= .95):
            identity = field_identity(reader, row)
            return identity is not None and identity["id"] != piece.id
        return False

    state, image = getattr(reader, "preparation_frame", (None, None))
    if state is not observation or image is None:
        return set()
    conflicts = set()
    cached = getattr(reader, "field_frame", None)
    if ("board" in areas and cached is not None and cached[0][1:3] == ("shopExpanded", "normal")
            and cached[0][0] == observation["match"].get("stageId") and np.array_equal(cached[1], image)):
        if any(contradicts(row, track.board.get(f"{row['row']},{row['col']}")) for row in cached[2]):
            conflicts.add("board")
    if "hand" in areas:
        rows = bench_rows(reader, image, "shopExpanded")
        if any(contradicts(row, track.hand[row["slot"]]) for row in rows if row["slot"] != skip_hand_slot):
            conflicts.add("hand")
    return conflicts


def recognize(reader: "Reader", frame: Frame, *, shop_update: tuple[dict, dict] | None = None,
              paid_shop: PaidShop | None = None, wait_for_phase: bool = True,
              reward: bool = False, include_roster: bool = False) -> Observation:
    """Run full, refresh or reward recognition on one frame, with shared fallback."""
    if frame.image.shape != (720, 1280, 3):
        raise ValueError(f"Expected a 1280×720 BGR screenshot, got {frame.image.shape}")
    if reward and not shop_update:
        raise ValueError("Reward recognition requires the previous state and mode")
    if shop_update and paid_shop:
        raise ValueError("A refreshed or reward row cannot reuse the previous paid shop")
    if paid_shop:
        if wait_for_phase and shop_reward_phase(frame) is None:
            return Observation("wait_phase")
        frame.paid_shop = paid_shop

    state = None
    route = "full"
    if shop_update:
        state = reader.read_shop_update(frame, *shop_update, allow_reward=reward)
        if getattr(frame, "shop_in_motion", False):
            return Observation("motion")
        if reward:
            if state is None:
                return Observation("wait_reward")
            route = "reward"
        else:
            route = "refresh" if state else "fallback"
    if state is None:
        state = reader.read(frame)
        if getattr(frame, "shop_in_motion", False):
            return Observation("motion")
    evidence = getattr(frame, "shop_evidence", None)
    roster = None
    if include_roster and evidence is not None and frame.scene() == "preparation":
        roster = rack_roster(reader, frame)
    return Observation(route, state, evidence, roster)
