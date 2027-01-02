"""Translate a preparation frame into board observations in its original view."""
import importlib.util
import json
from copy import copy
from dataclasses import dataclass, field
from functools import lru_cache

import numpy as np

from ...catalog import GAME_DATA
from ...core.board import board_tiles
from ...core.track import DetailReview
from ...paths import ASSETS, ROOT
from ..device.hud import load_slots
from ..read import clean, read_json
from ..recognition.pose_templates import load_poses
from .fusion import FieldFusion


FIELD_CONFIDENCE = 0.8
# Names are right well below the bar that occupancy, tier and facing need.
IDENTITY_CONFIDENCE = 0.6
# Camera views shared by the board and hand calibrations; the shop panel switches between them.
CAMERA_VIEWS = ("normal", "shopExpanded")


def field_view(tasker, image):
    """Use the camera in the saved frame, independent of the last shop command."""
    from maa.pipeline import JOr
    from ..session import _NestedTasks

    # A sequence callback already owns the device tasker. Queuing work on it would deadlock.
    if isinstance(tasker, _NestedTasks):
        from ..native import Frame
        return "shopExpanded" if Frame(tasker.context, image).hit("Shop.Expanded") else "normal"
    detail = tasker.post_recognition("Or", JOr(any_of=["Shop.Expanded"]), image).wait().get()
    if not detail or not detail.nodes or detail.nodes[0].recognition is None:
        raise RuntimeError("Could not resolve the field camera")
    return "shopExpanded" if detail.nodes[0].recognition.hit else "normal"


def camera_points(board, tile):
    """The tile's foot in every calibrated camera view, for displays that outlive the frame."""
    from ..deploy import tile_point
    points = {}
    for name in CAMERA_VIEWS:
        try:
            points[name] = tile_point(board, *tile, view_name=name)
        except ValueError:
            pass
    return points


def seen_name(row):
    """The unit the model names: an operator, a substitute standing in for one, or a summoned unit."""
    return row.get("operator") or row.get("substitute") or row.get("summon")


def confident_identity(row, threshold=IDENTITY_CONFIDENCE):
    """Identity confidence is conditional on the tile being occupied."""
    return (bool(seen_name(row)) and row["confidence"] >= threshold
            and 1 - row.get("p_empty", 0) >= FIELD_CONFIDENCE)


def confident_operator(row, threshold=FIELD_CONFIDENCE):
    return bool(row.get("operator")) and confident_identity(row, threshold)


def field_differences(board, rows, name_of):
    """Only report contradictions supported by the model, including explicit empty predictions."""
    expected = {(p["row"], p["col"]): p for p in board if "row" in p}
    seen = {(r["row"], r["col"]): r for r in rows}
    diffs = []
    unsure = set(expected) - seen.keys()
    for tile, row in seen.items():
        piece = expected.get(tile)
        if not row.get("occupied", True):
            if piece:
                if row["p_empty"] >= FIELD_CONFIDENCE:
                    diffs.append({"tile": list(tile), "kind": "missing"})
                else:
                    unsure.add(tile)
            continue
        if not confident_identity(row):
            unsure.add(tile)
            continue
        got = seen_name(row)
        if piece is None:
            diffs.append({"tile": list(tile), "kind": "extra", "operator": got})
            continue
        if row.get("summon"):
            if piece["id"] != row["summon_id"]:
                diffs.append({"tile": list(tile), "kind": "name", "expected": name_of(piece["id"]),
                              "got": got, "confidence": row["confidence"]})
            continue
        if piece.get("kind") == "chess":
            name = name_of(piece["id"])
            names = [n for group in row["candidates"].values() for n in group] if row.get("substitute") else [got]
            if clean(name) not in map(clean, names):
                diffs.append({"tile": list(tile), "kind": "name", "expected": name,
                              "got": got, "confidence": row["confidence"]})
                continue
        if piece.get("dir"):
            if not row.get("dir") or (row.get("dir_confidence") or 0) < FIELD_CONFIDENCE:
                unsure.add(tile)
            elif row["dir"] != piece["dir"]:
                diffs.append({"tile": list(tile), "kind": "dir", "expected": piece["dir"],
                              "got": row["dir"], "confidence": row["dir_confidence"]})
    return len(expected), sorted(unsure), diffs


def outdated_model():
    """Whether the installed weights predate summons. Such a model needs a stricter identity bar than this code uses."""
    vocabulary = ROOT / "integrations" / "field-recognition" / "field_meta.json"
    return vocabulary.is_file() and "summons" not in json.loads(vocabulary.read_text(encoding="utf8"))


def field_geometry():
    """Build the model's normal-field geometry once from the catalog and deployment calibrations."""
    from ..deploy import read_board

    calib = ASSETS / "calib"
    cameras = read_board(calib / "board.json")["views"]
    hand = load_slots()["hand"]["centersByView"]
    views = {name: {"H": cameras[name]["homography"]} for name in CAMERA_VIEWS}
    views["shopExpanded"]["handCenters"] = hand["shopExpanded"]
    centers = {f"{r},{c}": [x, y] for r, c, x, y in cameras["normal"]["groundCenters"]}
    stages = {}
    for stage_id, stage in read_json(GAME_DATA / "stages.json").items():
        code = stage_id.rsplit("_", 1)[-1]
        path = calib / f"board.{code}.json"
        if not path.is_file():
            continue
        board = read_board(path)
        if board["stageId"] != stage_id:
            raise ValueError(f"Wrong board calibration for {stage_id} at {path}")
        offsets = {}
        for name in CAMERA_VIEWS:
            corrections = board["views"][name]["heightCorrection"]
            offsets[name] = {f"{p['row']},{p['col']}": [p["dx"], p["dy"]] for p in corrections}
        tiles = sorted(tile for tile, _ in board_tiles(stage, "normal"))
        stages[code] = dict(tiles=tiles, hc=offsets["normal"], hcView={"shopExpanded": offsets["shopExpanded"]})
    return dict(views=views, handCenters=hand["normal"], groundCenters=centers, stages=stages)


@lru_cache(maxsize=1)
def recognizer():
    folder = ROOT / "integrations" / "field-recognition"
    names = ("field_infer.py", "field_model.onnx", "field_meta.json")
    source, weights, vocabulary = (folder / name for name in names)
    if not all(path.is_file() for path in (source, weights, vocabulary)):
        return None
    spec = importlib.util.spec_from_file_location("field_infer", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    model = module.FieldRecognizer(str(weights), field_geometry())
    model.identity_review = load_poses(model, IDENTITY_CONFIDENCE, FIELD_CONFIDENCE)
    return model


def token_identity(reader, row, key):
    """A summoned unit is taken from the picture only where the ledger already holds that same unit."""
    token = row.get("summon_id")
    if not token or reader.ledger_ids.get(key) != token:
        return None
    if row.get("fusedFrames") and not row.get("fusedDirectionOnly"):
        return None
    name = next((name for name, rows in reader.tokens.items() if any(token == cid for cid, _ in rows)), None)
    return name and dict(kind="token", name=name, id=token, baseId=token, candidateIds=[token],
                         confidence=row["confidence"])


def substitute_identity(reader, row, key=None):
    """A substitute stands in for several operators. The ledger's one counts first, then the only one of its tier."""
    if type(row.get("gold")) is not bool or row.get("tier_confidence", 0) < FIELD_CONFIDENCE:
        return None
    entries = {cid: name for name in map(clean, row["candidates"].get(str(row.get("tier")), ()))
               for kind, cid, data in reader.shop_names.get(name, ())
               if kind == "chess" and bool(data.get("isGolden")) == row["gold"]}
    held = reader.ledger_ids.get(key)
    # Ids differ only in the last letter between the normal and golden forms.
    choices = [cid for cid in entries if held and cid[:-2] == held[:-2]] or list(entries)
    exact = choices[0] if len(choices) == 1 else None
    return exact and dict(name=entries[exact], id=exact, candidateIds=[exact], confidence=row["confidence"])


def field_identity(reader, row, key=None):
    """Resolve visible variants, leaving unpredicted promotions to the detail panel."""
    identity = visible_identity(reader, row, key)
    held = reader.ledger_ids.get(key) if key else None
    if (identity and held and row.get("gold") and held != identity["id"]
            and held[:-2] == identity["id"][:-2]):
        return None
    return identity


def visible_identity(reader, row, key):
    if row.get("substitute"):
        return substitute_identity(reader, row, key)
    if not row.get("operator"):
        return None
    name = clean(row["operator"])
    entries = [(key, data) for kind, key, data in reader.shop_names.get(name, ()) if kind == "chess"]
    if len(entries) > 1:
        if (type(row.get("gold")) is not bool or not row.get("tier")
                or row.get("tier_confidence", 0) < FIELD_CONFIDENCE):
            return None
        entries = [(key, data) for key, data in entries
                   if data.get("tier") == row["tier"] and bool(data.get("isGolden")) == row["gold"]]
    if len(entries) != 1:
        return None
    exact, data = entries[0]
    # A stand-in shares the regular operator's sprite. Resolve the two
    # different catalog IDs by reading the displayed name in details.
    alias = clean(data.get("appellation") or "")
    if alias and any(label == alias and cid != data.get("baseId", exact)
                     for cid, label in reader.stand_ins.items()):
        return None
    if ("gold" in row and "isGolden" in data and row["gold"] != data["isGolden"]
            or "tier" in row and "tier" in data and row["tier"] != data["tier"]):
        return None
    return dict(name=name, id=exact, candidateIds=[exact], confidence=row["confidence"])


@dataclass
class ReviewHints:
    """Keep last round's candidates separate from this round's trusted IDs."""
    current: dict[str, str]
    previous: dict[str, DetailReview]
    samples: dict[str, bytes] = field(default_factory=dict)
    # Match a predicted downgrade to its base. Only saved_ids can establish continuity.
    golden_bases: dict[tuple[int, int], str] = field(default_factory=dict)


def appearance(image, point):
    """Pool the sprite above its calibrated foot, excluding the base and overhead labels."""
    if not point or image.shape[:2] != (720, 1280):
        return None
    x, y = map(round, point)
    if not (24 <= x <= 1256 and 86 <= y <= 720):
        return None
    # Keep four-pixel blocks for alignment. Compare at eight pixels to tolerate idle animation.
    patch = image[y - 86:y - 6, x - 24:x + 24]
    pooled = patch.reshape(20, 4, 12, 4, 3).mean(axis=(1, 3))
    if pooled.mean(axis=2).std() < 16:
        return None
    return pooled.astype(np.uint8).tobytes()


def appearance_matches(review, sample):
    """Compare only the predicted destination with the original detail frame."""
    ref = np.frombuffer(review.appearance, dtype=np.uint8).reshape(20, 12, 3).astype(np.int16)
    current = np.frombuffer(sample, dtype=np.uint8).reshape(20, 12, 3)
    delta = np.abs((ref - current).reshape(10, 2, 6, 2, 3).mean(axis=(1, 3)))
    if delta.mean() <= 12 and (delta > 32).mean() <= 0.08:
        return True
    if not review.relocated:
        return False
    # Board and hand feet have different offsets. Align a fixed-size central crop
    # within ±16 px vertically and ±4 px horizontally, including the opposite facing.
    for facing in (current, current[:, ::-1]):
        for dy in range(-4, 5):
            for dx in (-1, 0, 1):
                y, x = 2 - dy // 2, 1 - dx // 2
                before = ref[y:y + 16, x:x + 10]
                after = facing[y + dy:y + dy + 16, x + dx:x + dx + 10]
                delta = np.abs((before - after).reshape(8, 2, 5, 2, 3).mean(axis=(1, 3)))
                if delta.mean() <= 20 and (delta > 32).mean() <= 0.18:
                    return True
    return False


def previous_identity(reader, row, review, sample):
    if not review.name or not review.appearance or not row.get("tier") or type(row.get("gold")) is not bool:
        return None
    name = review.name
    # Stand-ins are outside the vocabulary. Require the same match-specific alias
    # and a unique variant. For regular operators also require the top prediction.
    alias = getattr(reader, "stand_in_names", {}).get(review.id)
    top = row.get("top")
    predicted = row.get("operator") or (top[0][0] if top else "")
    if (alias or clean(predicted)) != name:
        return None
    ids = [cid for kind, cid, data in reader.shop_names.get(name, ())
           if kind == "chess" and data.get("tier") == row["tier"] and bool(data.get("isGolden")) == row["gold"]]
    if ids != [review.id]:
        return None
    if review.relocated and row.get("tier_confidence", 1) < FIELD_CONFIDENCE:
        return None
    if not appearance_matches(review, sample):
        return None
    return dict(name=name, id=review.id, candidateIds=ids, source="previousReview")


def reviewed_identity(reader, row, reviewed, key, image, view, point):
    """Reuse an exact detail read only on an occupied, compatible position."""
    if not row.get("occupied", True) or 1 - row.get("p_empty", 1) < FIELD_CONFIDENCE:
        return None
    if isinstance(reviewed, ReviewHints):
        if view == "normal" and (sample := appearance(image, point)):
            reviewed.samples[key] = sample
            if previous := reviewed.previous.get(key):
                return previous_identity(reader, row, previous, sample)
        reviewed = reviewed.current
    exact = (reviewed or {}).get(key)
    if not exact:
        return None
    names = [row["operator"]] if row.get("operator") else [name for name, _ in row.get("top", ())]
    for name in names:
        for kind, cid, data in reader.shop_names.get(clean(name), ()):
            if kind != "chess" or cid != exact:
                continue
            if (("tier" in row and row["tier"] != data.get("tier"))
                    or ("gold" in row and row["gold"] != bool(data.get("isGolden")))):
                return None
            return dict(name=clean(name), id=exact, candidateIds=[exact], source="review")
    return None


def template_review(reader, row, reviewed, key, image, view, point):
    """A name template cannot decide a variant. Only reuse an agreeing detail read."""
    proof = row.get("templateIdentity")
    if (not reviewed or not proof or not row.get("operator")
            or row.get("fusedFrames", 1) > 1 or not row.get("tier") or type(row.get("gold")) is not bool
            or not FIELD_CONFIDENCE <= proof.get("variantSupport", 0) <= 1
            or not 0 <= row.get("tier_confidence", 1) < FIELD_CONFIDENCE):
        return None
    held = reader.ledger_ids.get(key)
    if not held:
        return None
    cached = reviewed_identity(reader, row, reviewed, key, image, view, point)
    if not cached or cached["id"] != held or cached["name"] != clean(row["operator"]):
        return None
    return cached


def field_rows(model, image, stage, points, params, *, view="normal", field="normal", include_empty=False,
               all_points=False):
    """Rows of the occupied tiles; include_empty also returns the empty ones with their p_empty."""
    # MaaFW supplies BGR, the model takes RGB.
    rgb = image[:, :, ::-1]
    if field == "normal" and (model.is_validated(stage) or stage in params.get("assistStages", ())):
        return model.recognize(rgb, stage, include_empty=include_empty, cells=list(points) if all_points else None,
                               view=view)
    # Leader boards and maps without model geometry use the calibrated
    # feet of every legal tile. Never mutate the shared model's geometry.
    from ..deploy import field_facing
    calibrated = copy(model)
    calibrated.gc = points
    rows = calibrated.recognize(rgb, None, include_empty=include_empty, cells=list(points))
    for row in rows:
        if "dir" in row:  # Empty tiles, returned with include_empty, have no facing.
            row["dir"] = field_facing(field, row["dir"])
    return rows


def report_field(reader, rows, stage, points, params, *, view="normal", board=None, expected=None):
    """Hook: publish the raw field read to subscribers. Nothing is decided from it."""
    if report := getattr(reader, "report_recognition", None):
        tiles = [(row, (row["row"], row["col"])) for row in rows if (row["row"], row["col"]) in points]
        report("recognition", source="field", stage=stage, expected=expected, thresholds=params, view=view,
               cells=[dict(row, point=points[tile], points=camera_points(board, tile) if board else {view: points[tile]})
                      for row, tile in tiles])


def deployment_count(rows, points, cap, summons=(), occupancy=FIELD_CONFIDENCE):
    """Count only when every non-summon position has an unambiguous occupancy prediction."""
    unseen = set(points).difference(summons)
    occupied_tiles = set()
    unlabelled = set()
    for row in rows:
        tile = row["row"], row["col"]
        if tile in summons:
            continue
        if tile not in unseen or row.get("p_empty") is None:
            return None
        unseen.remove(tile)
        occupied = row.get("occupied", True)
        confidence = 1 - row["p_empty"] if occupied else row["p_empty"]
        if not occupancy <= confidence <= 1:
            return None
        if occupied:
            occupied_tiles.add(tile)
            if not row.get("operator"):
                unlabelled.add(tile)
    # A tall sprite can fill the cell above its own feet even at high
    # occupancy confidence. Use the HUD count to disambiguate the pair.
    if any((r - 1, c) in occupied_tiles for r, c in unlabelled):
        return None
    return len(occupied_tiles) if points and not unseen and len(occupied_tiles) <= cap else None


def deployment_rows(model, reader, image, stage, points, params, *, view="normal", field="normal"):
    # ReadScreen and Holdings can share an image. MaaFW may reuse its buffer on the next frame.
    key = (stage, view, field, tuple(sorted(points.items())))
    cached = getattr(reader, "field_frame", None)
    if cached is not None and cached[0] == key and np.array_equal(image, cached[1]):
        return cached[2]
    # The default tile list omits some device-dependent tiles on M03 and M04.
    rows = field_rows(model, image, stage, points, params, view=view, field=field, include_empty=True, all_points=True)
    # Low-confidence tiles borrow from recent frames of the same unchanged board.
    if getattr(reader, "field_fusion", None) is None:
        reader.field_fusion = FieldFusion()
    rows = reader.field_fusion.fuse(key, rows, params)
    reader.field_frame = key, image.copy(), rows
    return rows


def other_operator(identity, carrier_id):
    """Golden and normal forms are the same operator."""
    return bool(carrier_id and identity.get("id") and identity["id"][:-2] != carrier_id[:-2])


def field_observation(model, reader, image, stage, points, saved_ids, expected, params, saved_facings=None,
                      *, view="normal", field="normal", summons=frozenset(), reviewed=None, board=None, rows=None,
                      uncertain_tiles: set[tuple[int, int]] | None = None):
    """Return occupied tiles and resolved identities. A supplied set collects tiles that may be empty."""
    reader.field_image = image  # the frame behind this read, for ledger disagreements
    # Tiles whose operator carries equipment: another operator there is confirmed on the detail panel.
    carriers = getattr(reader, "ledger_carriers", {})
    occupancy = params.get("occupancy", FIELD_CONFIDENCE)
    if rows is None:
        rows = field_rows(model, image, stage, points, params, view=view, field=field)
    occupied = [row for row in rows if row.get("occupied", True)]
    report_field(reader, occupied, stage, points, params, view=view, board=board, expected=expected)
    # The HUD deployment count excludes summons, which the model sees as occupied tiles.
    # Tracked summon tiles are left to the caller, which inspects them separately.
    candidates = {}
    uncertain = set()
    seen = set()
    for row in rows:
        tile = row["row"], row["col"]
        if tile not in points or tile in seen:
            return None
        seen.add(tile)
        if tile in summons:
            continue
        empty = row.get("p_empty", 0 if row.get("occupied", True) else 1)
        if empty is None:
            uncertain.add(tile)
        elif row.get("occupied", True) and 1 - empty >= occupancy:
            candidates[tile] = row
        elif empty < occupancy:
            uncertain.add(tile)
    # Only a full board scan can inspect ambiguous cells. The shop view cannot tap them.
    if len(candidates) != expected and uncertain_tiles is None:
        return None
    if len(candidates) + len(uncertain) + len(seen.intersection(summons)) < expected:
        return None
    assist = not model.is_validated(stage)
    facings, pieces = {}, {}
    for tile, row in candidates.items():
        # A new position on an assist map needs explicit occupancy evidence.
        # Its identity is obtained from the detail panel, never from a displaced UID.
        if assist and tile not in saved_ids and "p_empty" not in row:
            return None
        direction = row.get("dir")
        score = row.get("dir_confidence") or 0
        threshold = params["direction"]
        if (saved_facings or {}).get(tile) == direction:
            threshold = params.get("corroboratedDirection", threshold)
        facing = direction if direction in ("RIGHT", "LEFT", "UP", "DOWN") and score >= threshold else None
        facings[tile] = facing
        if not confident_identity(row, params["identity"]):
            cached = reviewed_identity(reader, row, reviewed, f"board:{tile[0]},{tile[1]}", image, view, points[tile])
            if cached and not other_operator(cached, carriers.get(tile)):
                pieces[tile] = dict(row=tile[0], col=tile[1], facing=facing, dirConfidence=score, **cached)
                continue
        if not confident_identity(row, params.get("corroboratedIdentity", params["identity"])):
            continue
        key = f"board:{tile[0]},{tile[1]}"
        identity = field_identity(reader, row, key)
        if not identity:
            identity = template_review(reader, row, reviewed, key, image, view, points[tile])
        if not identity or other_operator(identity, carriers.get(tile)):
            continue
        if isinstance(reviewed, ReviewHints) and reviewed.golden_bases.get(tile) == identity["id"]:
            # A golden operator cannot downgrade in place. Require the same
            # visible operator and a trusted tile, never a resume-scan hint.
            saved = saved_ids.get(tile)
            if (not saved or reader.ledger_ids.get(key) != saved or not confident_operator(row, params["identity"])
                    or not facing or (saved_facings or {}).get(tile) != facing):
                continue
            identity = dict(identity, id=saved, candidateIds=[saved], source="ledger")
        if assist and saved_ids.get(tile) != identity["id"]:
            continue
        if row["confidence"] < params["identity"] and (
                assist or saved_ids.get(tile) != identity["id"] or facing is None or (saved_facings or {}).get(tile) != facing
                or row.get("tier_confidence", 0) < FIELD_CONFIDENCE):
            continue
        pieces[tile] = dict(row=tile[0], col=tile[1], facing=facing, dirConfidence=score, **identity)
    if len(candidates) < expected:
        uncertain_tiles.update(uncertain)
        facings.update(dict.fromkeys(sorted(uncertain)))
    elif len(candidates) > expected:
        # Extra occupied tiles can be summons or map devices. Inspect only unresolved identities.
        if len(pieces) > expected:
            return None
        uncertain_tiles.update(candidates.keys() - pieces.keys())
    return facings, pieces
