"""Translate a normal preparation frame into board observations."""
import importlib.util
from functools import lru_cache

from ..read import ROOT, clean


FIELD_CONFIDENCE = 0.8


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


def field_observation(model, reader, image, stage, points, layout, saved_ids, expected, params, saved_facings=None):
    cells = sorted(layout) if layout is not None and len(layout) == expected else None
    if cells == [] or (layout and any(name in reader.tokens for name, _ in layout.values())):
        return None
    # MaaFW supplies BGR, the model takes RGB.
    rows = model.recognize(image[:, :, ::-1], stage, cells=cells)
    if report := getattr(reader, "report_recognition", None):
        report("recognition", source="field", stage=stage, expected=expected, thresholds=params,
               cells=[dict(row, point=points[(row["row"], row["col"])])
                      for row in rows if (row["row"], row["col"]) in points])
    occupancy = params.get("occupancy", FIELD_CONFIDENCE)
    rows = [row for row in rows if 1 - row.get("p_empty", 0) >= occupancy]
    if len(rows) != expected:
        return None
    assist = not model.is_validated(stage)
    markers, pieces = {}, {}
    for row in rows:
        tile = row["row"], row["col"]
        if tile not in points or tile in markers or row["dir"] not in ("RIGHT", "LEFT", "UP", "DOWN"):
            return None
        # A new position on an assist map needs explicit occupancy evidence.
        # Its identity is obtained from the detail panel, never from a displaced UID.
        if assist and tile not in saved_ids and "p_empty" not in row:
            return None
        if row["dir_confidence"] < params["direction"]:
            if (not assist or row["dir_confidence"] < params["corroboratedDirection"]
                    or (saved_facings or {}).get(tile) != row["dir"]):
                return None
        markers[tile] = (row["dir"],)
        if not confident_operator(row, params["identity"]):
            continue
        name = clean(row["operator"])
        if layout is not None and (tile not in layout or name != clean(layout[tile][0])):
            continue
        ids = [key for kind, key, _ in reader.shop_names.get(name, ()) if kind == "chess"]
        if assist and saved_ids.get(tile) not in ids:
            continue
        exact = ids[0] if len(ids) == 1 else saved_ids.get(tile)
        if exact in ids:
            pieces[tile] = dict(row=tile[0], col=tile[1], facing=row["dir"], name=name, id=exact,
                                candidateIds=ids, confidence=row["confidence"], dirConfidence=row["dir_confidence"])
    return markers, pieces
