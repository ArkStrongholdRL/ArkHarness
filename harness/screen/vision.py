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


def rack_rows(reader, image, *, field="normal"):
    from .equipment_read import RACK_OFFSETS, equipment_recognizer

    if image is None:
        return []
    model = equipment_recognizer()
    if model is None:
        return []
    centers = reader.slots["equipment"]["centersByView"]["shopExpanded"]
    if dx := RACK_OFFSETS[field]:
        centers = [(x + dx, y) for x, y in centers]
    return model.recognize(image[:, :, ::-1], centers=centers)


def rack_conflicts(reader, image, rack, *, unexpected=.005, field="normal", require_complete=False):
    """Detect occupancy contradictions only. Equipment icons do not distinguish golden variants."""
    rows = rack_rows(reader, image, field=field)
    if require_complete:
        from ..core.actions import TEMP
        if sorted(r["slot"] for r in rows) != list(range(TEMP)) or any(rack[TEMP:]):
            return None
    return [r["slot"] for r in rows if (r["p_empty"] >= .995 if rack[r["slot"]] else r["p_empty"] <= unexpected)]


def stable_hand_gold(track, piece, predicted):
    if not piece or piece.kind != "chess" or not track.gd.is_golden(piece.id):
        return False
    base = track.gd.base_id_of(piece.id)
    return predicted == base and not any(
        other and other is not piece and other.kind == "chess" and track.gd.base_id_of(other.id) == base
        for other in (*track.hand, *track.board.values()))


def round_hand_slots(reader, image, track):
    """Cover both ends of a displaced card without revisiting unrelated slots."""
    from .board.field import confident_operator, field_identity
    from .hand import bench_rows

    rows = bench_rows(reader, image, "shopExpanded")
    if sorted(r["slot"] for r in rows) != list(range(len(track.hand))):
        return None
    slots = []
    for row in rows:
        slot = row["slot"]
        piece = track.hand[slot]
        if row.get("fusedFrames") or row.get("p_empty") is None:
            return None
        if piece is None and row["p_empty"] >= .5:
            continue
        if piece and confident_operator(row):
            identity = field_identity(reader, row)
            if identity and (piece.id == identity["id"] or stable_hand_gold(track, piece, identity["id"])):
                continue
        slots.append(slot)
    return sorted(slots) or None


def roster_conflicts(reader, observation, track, areas, *, skip_hand_slots=(), round_start=False,
                     field="normal", hand_probes: set[int] | None = None, unchecked=None):
    """Compare the paid shop's existing prep frame with provisional holdings.

    A random grant also needs the expected formation in place.
    Remove only positively confirmed vacancies from the caller's hand probes.
    When supplied, unchecked collects areas needing the normal holdings read.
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
        if (empty <= .05 and confident_operator(row) and row.get("tier") and type(row.get("gold")) is bool
                and row.get("tier_confidence", 1 if "slot" in row else 0) >= .95):
            identity = field_identity(reader, row)
            if identity and identity["id"] != piece.id:
                same = track.gd.base_id_of(identity["id"]) == track.gd.base_id_of(piece.id)
                if round_start and "slot" in row and same:
                    # No round transition demotes an operator. A second copy
                    # of the same base could have swapped into this slot.
                    return not stable_hand_gold(track, piece, identity["id"])
                return row["confidence"] >= .95
        return False

    if unchecked is not None:
        unchecked.update(areas)
    state, image = getattr(reader, "preparation_frame", (None, None))
    if state is not observation or image is None:
        return set(areas) if skip_hand_slots else set()
    conflicts = set()
    cached = getattr(reader, "field_frame", None)
    same_frame = (cached is not None and cached[0][1] == "shopExpanded"
                  and cached[0][0] == observation["match"].get("stageId") and np.array_equal(cached[1], image))
    if unchecked is not None:
        # Use the camera geometry selected by the reader on this exact frame.
        if same_frame:
            field = cached[0][2]
        elif observation["match"]["round"] in (track.gd.boss_round, track.gd.hidden_round):
            return conflicts
        if field not in ("normal", "bossLeft", "bossRight"):
            return conflicts
        if "temp" in areas:
            suspect = rack_conflicts(reader, image, track.temp, field=field, require_complete=True)
            if suspect is not None:
                unchecked.discard("temp")
                if suspect:
                    conflicts.add("temp")
    if "board" in areas and same_frame and cached[0][2] == field:
        if unchecked is not None:
            visible = {f"{r['row']},{r['col']}" for r in cached[2]
                       if not r.get("fusedFrames") and r.get("p_empty") is not None}
            if visible and visible.issuperset(track.board) and len(visible) == len(cached[2]):
                unchecked.discard("board")
        expected = set(track.board) if skip_hand_slots else set()
        # A sprite can extend into the tile immediately above it. Require
        # evidence of the lower occupant as well as a matching HUD count.
        overlap = set()
        if round_start and observation["self"].get("deployCount") == track.deployed_chess_count():
            overlap = {(r["row"] + 1, r["col"]) for r in cached[2]
                       if f"{r['row']},{r['col']}" in track.board and not r.get("fusedFrames")
                       and r.get("p_empty") is not None and r["p_empty"] <= 1 - FIELD_CONFIDENCE}
        for row in cached[2]:
            key = f"{row['row']},{row['col']}"
            piece = track.board.get(key)
            if not piece and not row.get("operator") and (row["row"], row["col"]) in overlap:
                continue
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
            # A swap or a failed turn can preserve the total deployment count.
            if (round_start and piece and piece.kind == "chess" and piece.dir and row.get("dir")
                    and row["dir"] != piece.dir and not row.get("fusedFrames")
                    and (row.get("dir_confidence") or 0) >= .95 and confident_operator(row, .95)):
                conflicts.add("board")
            if contradicts(row, piece):
                conflicts.add("board")
        if expected:
            conflicts.add("board")
    elif "board" in areas and skip_hand_slots and track.board:
        conflicts.add("board")
    if "hand" in areas:
        rows = bench_rows(reader, image, "shopExpanded", field=field)
        if unchecked is not None:
            visible = {r["slot"] for r in rows if not r.get("fusedFrames") and r.get("p_empty") is not None}
            if visible == set(range(len(track.hand))):
                unchecked.discard("hand")
        for row in rows:
            slot = row["slot"]
            if hand_probes and slot in hand_probes:
                if not row.get("fusedFrames") and (row.get("p_empty") or 0) >= FIELD_CONFIDENCE:
                    hand_probes.remove(slot)
                continue
            if slot not in skip_hand_slots and contradicts(row, track.hand[slot]):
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
