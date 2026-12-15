"""Translate a preparation frame into board observations in its original view."""
import importlib.util
from copy import copy
from functools import lru_cache

import numpy as np

from ..read import ROOT, clean


FIELD_CONFIDENCE = 0.8
# Camera views shared by the board and hand calibrations; the shop panel switches between them.
CAMERA_VIEWS = ("normal", "shopExpanded")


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


def confident_operator(row, threshold=FIELD_CONFIDENCE):
    """Identity confidence is conditional on the tile being occupied."""
    return (bool(row.get("operator")) and row["confidence"] >= threshold
            and 1 - row.get("p_empty", 0) >= FIELD_CONFIDENCE)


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
        if not confident_operator(row):
            unsure.add(tile)
            continue
        if piece is None:
            diffs.append({"tile": list(tile), "kind": "extra", "operator": row["operator"]})
            continue
        if piece.get("kind") == "chess":
            name = name_of(piece["id"])
            if clean(row["operator"]) != clean(name):
                diffs.append({"tile": list(tile), "kind": "name", "expected": name,
                              "got": row["operator"], "confidence": row["confidence"]})
                continue
        if piece.get("dir"):
            if row["dir_confidence"] < FIELD_CONFIDENCE:
                unsure.add(tile)
            elif row["dir"] != piece["dir"]:
                diffs.append({"tile": list(tile), "kind": "dir", "expected": piece["dir"],
                              "got": row["dir"], "confidence": row["dir_confidence"]})
    return len(expected), sorted(unsure), diffs


@lru_cache(maxsize=1)
def recognizer():
    folder = ROOT / "integrations" / "field-recognition"
    names = ("field_infer.py", "field_model.onnx", "field_geom.json", "field_meta.json")
    source, weights, geometry, vocabulary = (folder / name for name in names)
    if not all(path.is_file() for path in (source, weights, geometry, vocabulary)):
        return None
    spec = importlib.util.spec_from_file_location("field_infer", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.FieldRecognizer(str(weights), str(geometry))


def field_identity(reader, row):
    """Resolve visible variants by name, tier and golden status, never by position."""
    name = clean(row["operator"])
    entries = [(key, data) for kind, key, data in reader.shop_names.get(name, ()) if kind == "chess"]
    if len(entries) > 1:
        if (type(row.get("gold")) is not bool or not row.get("tier")
                or row.get("tier_confidence", 1) < FIELD_CONFIDENCE):
            return None
        entries = [(key, data) for key, data in entries
                   if data.get("tier") == row["tier"] and bool(data.get("isGolden")) == row["gold"]]
    if len(entries) != 1:
        return None
    exact, data = entries[0]
    if ("gold" in row and "isGolden" in data and row["gold"] != data["isGolden"]
            or "tier" in row and "tier" in data and row["tier"] != data["tier"]):
        return None
    return dict(name=name, id=exact, candidateIds=[exact], confidence=row["confidence"])


def reviewed_identity(reader, row, reviewed, key):
    """Reuse an exact detail read only on an occupied, compatible position."""
    exact = (reviewed or {}).get(key)
    if not exact or 1 - row.get("p_empty", 1) < FIELD_CONFIDENCE:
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
    count = 0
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
        count += int(occupied)
    return count if points and not unseen and 0 <= count <= cap else None


def deployment_rows(model, reader, image, stage, points, params, *, view="normal", field="normal"):
    # ReadScreen and Holdings can share an image. MaaFW may reuse its buffer on the next frame.
    key = (stage, view, field, tuple(sorted(points.items())))
    cached = getattr(reader, "field_frame", None)
    if cached is not None and cached[0] == key and np.array_equal(image, cached[1]):
        return cached[2]
    # The default tile list omits some device-dependent tiles on M03 and M04.
    rows = field_rows(model, image, stage, points, params, view=view, field=field, include_empty=True, all_points=True)
    reader.field_frame = key, image.copy(), rows
    return rows


def field_observation(model, reader, image, stage, points, saved_ids, expected, params, saved_facings=None,
                      *, view="normal", field="normal", summons=frozenset(), reviewed=None, board=None, rows=None):
    occupancy = params.get("occupancy", FIELD_CONFIDENCE)
    if rows is None:
        rows = field_rows(model, image, stage, points, params, view=view, field=field)
    rows = [row for row in rows if row.get("occupied", True)]
    report_field(reader, rows, stage, points, params, view=view, board=board, expected=expected)
    # The HUD deployment count excludes summons, which the model sees as occupied tiles.
    # Tracked summon tiles are left to the caller, which inspects them separately.
    rows = [row for row in rows if 1 - row.get("p_empty", 0) >= occupancy
            and (row["row"], row["col"]) not in summons]
    if len(rows) != expected:
        return None
    assist = not model.is_validated(stage)
    facings, pieces = {}, {}
    for row in rows:
        tile = row["row"], row["col"]
        if tile not in points or tile in facings or row["dir"] not in ("RIGHT", "LEFT", "UP", "DOWN"):
            return None
        # A new position on an assist map needs explicit occupancy evidence.
        # Its identity is obtained from the detail panel, never from a displaced UID.
        if assist and tile not in saved_ids and "p_empty" not in row:
            return None
        if row["dir_confidence"] < params["direction"]:
            if (row["dir_confidence"] < params.get("corroboratedDirection", params["direction"])
                    or (saved_facings or {}).get(tile) != row["dir"]):
                return None
        facings[tile] = row["dir"]
        if not confident_operator(row, params["identity"]):
            cached = reviewed_identity(reader, row, reviewed, f"board:{tile[0]},{tile[1]}")
            if cached:
                pieces[tile] = dict(row=tile[0], col=tile[1], facing=row["dir"],
                                    dirConfidence=row["dir_confidence"], **cached)
                continue
        if not confident_operator(row, params.get("corroboratedIdentity", params["identity"])):
            continue
        identity = field_identity(reader, row)
        if not identity or assist and saved_ids.get(tile) != identity["id"]:
            continue
        if row["confidence"] < params["identity"] and (
                assist or saved_ids.get(tile) != identity["id"] or (saved_facings or {}).get(tile) != row["dir"]
                or row.get("tier_confidence", 0) < params["identity"]):
            continue
        pieces[tile] = dict(row=tile[0], col=tile[1], facing=row["dir"],
                            dirConfidence=row["dir_confidence"], **identity)
    return facings, pieces
