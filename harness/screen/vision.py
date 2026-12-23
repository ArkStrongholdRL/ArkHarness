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


def corroborated_areas(reader, image, stage, baseline):
    """Accept whole clean regions only from complete evidence on this prep frame."""
    from .board.field import FIELD_CONFIDENCE, confident_operator, field_identity
    from .deploy import deployment_tiles
    from .hand import bench_matches

    matched = set()
    if "hand" in baseline:
        rows = bench_matches(reader, image, view="shopExpanded")
        hand = baseline["hand"]
        if (sorted(row["screenSlot"] for row in rows) == list(range(len(hand)))
                and all(row.get("id") == hand[row["screenSlot"]] for row in rows)):
            matched.add("hand")
    cached = getattr(reader, "field_frame", None)
    if ("board" not in baseline or cached is None or cached[0][:3] != (stage, "shopExpanded", "normal")
            or not np.array_equal(image, cached[1])):
        return matched
    board, rows = baseline["board"], cached[2]
    tiles = deployment_tiles(reader.stages[stage], "normal")
    # The HUD count already agrees. Require one fresh row per legal tile and
    # an exact position, variant and direction match for every occupied tile.
    if (not board.keys() <= tiles or len(rows) != len(tiles)
            or {(r["row"], r["col"]) for r in rows} != tiles
            or any(row.get("fusedFrames") for row in rows)):
        return matched
    for row in rows:
        tile = row["row"], row["col"]
        if not row.get("occupied", True):
            if tile in board:
                return matched
            continue
        # Use the corroborated identity threshold only with strong tier and
        # direction evidence, never to establish a new piece or destination.
        threshold = .7 if (row.get("tier_confidence") or 0) >= .95 else FIELD_CONFIDENCE
        if (row.get("p_empty") is None or not confident_operator(row, threshold) or not row.get("dir")
                or (row.get("dir_confidence") or 0) < FIELD_CONFIDENCE
                or not (identity := field_identity(reader, row))
                or board.get(tile) != (identity["id"], row["dir"])):
            return matched
    matched.add("board")
    return matched


def roster_conflicts(reader, observation, track, areas, *, skip_hand_slots=(), changed=None):
    """Compare the paid shop's existing prep frame with provisional holdings.

    Check the final destinations of a reward batch and any strong conflicts
    elsewhere. A random grant also needs the expected formation in place.
    """
    from .board.field import FIELD_CONFIDENCE, confident_operator, field_identity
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

    def corroborates(row, piece):
        if row.get("fusedFrames") or row.get("p_empty") is None:
            return False
        if piece is None:
            return (row.get("p_empty") or 0) >= FIELD_CONFIDENCE
        if piece.kind != "chess" or not confident_operator(row):
            return False
        identity = field_identity(reader, row)
        return bool(identity and identity["id"] == piece.id)

    missing = {area: set(keys) for area, keys in (changed or {}).items() if keys}
    state, image = getattr(reader, "preparation_frame", (None, None))
    if state is not observation or image is None:
        return set(areas) if skip_hand_slots else set(missing)
    conflicts = set()
    cached = getattr(reader, "field_frame", None)
    if ("board" in areas and cached is not None and cached[0][1:3] == ("shopExpanded", "normal")
            and cached[0][0] == observation["match"].get("stageId") and np.array_equal(cached[1], image)):
        expected = set(track.board) if skip_hand_slots else set()
        for row in cached[2]:
            key = f"{row['row']},{row['col']}"
            piece = track.board.get(key)
            if key in missing.get("board", ()) and corroborates(row, piece):
                missing["board"].discard(key)
            if skip_hand_slots:
                # The deployment count already agrees. An unlabelled sprite
                # outside the formation can be a device, never a new identity.
                if not piece and not row.get("operator"):
                    continue
                if (row.get("occupied", True) and row.get("p_empty") is not None
                        and 1 - row["p_empty"] >= FIELD_CONFIDENCE):
                    expected.discard(key)
                # An ambiguous variant can hide a previous merge. Resolve it
                # with the normal read before retaining an ordinary copy.
                if piece and piece.kind == "chess":
                    uncertain = (not track.gd.is_golden(piece.id) and row.get("operator")
                                 and (row.get("tier_confidence") or 0) < FIELD_CONFIDENCE)
                    if not piece.dir or uncertain:
                        conflicts.add("board")
            if contradicts(row, piece):
                conflicts.add("board")
        if expected:
            conflicts.add("board")
    elif skip_hand_slots and track.board:
        conflicts.add("board")
    if "hand" in areas:
        rows = bench_rows(reader, image, "shopExpanded")
        for row in rows:
            slot = row["slot"]
            if slot in missing.get("hand", ()) and corroborates(row, track.hand[slot]):
                missing["hand"].discard(slot)
            if slot not in skip_hand_slots and contradicts(row, track.hand[slot]):
                conflicts.add("hand")
    return conflicts.union(area for area, keys in missing.items() if keys)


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
