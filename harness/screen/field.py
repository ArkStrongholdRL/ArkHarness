"""Translate a normal preparation frame into board observations."""
import importlib.util
from functools import lru_cache

from .read import ROOT, clean


@lru_cache(maxsize=1)
def recognizer():
    folder = ROOT / "integrations" / "field-recognition"
    source, weights, geometry = (folder / name for name in ("field_infer.py", "field_model.pt", "field_geom.json"))
    if not all(path.is_file() for path in (source, weights, geometry)):
        return None
    spec = importlib.util.spec_from_file_location("field_infer", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # Initializing the classifier must not advance the decision policy's CPU RNG.
    import torch
    with torch.random.fork_rng(devices=[]):
        return module.FieldRecognizer(weights, geometry)


def field_observation(model, reader, image, stage, points, layout, saved_ids, expected, params, saved_facings=None):
    cells = sorted(layout) if layout is not None else None
    if cells == [] or (layout and any(name in reader.tokens for name, _ in layout.values())):
        return None
    # MaaFW supplies BGR, the model takes RGB.
    rows = model.recognize(image[:, :, ::-1], stage, cells=cells)
    if report := getattr(reader, "report_recognition", None):
        report("recognition", source="field", stage=stage, expected=expected, thresholds=params,
               cells=[dict(row, point=points[(row["row"], row["col"])])
                      for row in rows if (row["row"], row["col"]) in points])
    if len(rows) != expected:
        return None
    assist = not model.is_validated(stage)
    # On undertrained maps require agreement on occupied tiles, but never
    # supply them to the model during a full scan.
    if assist and {(r["row"], r["col"]) for r in rows} != set(saved_ids):
        return None
    markers, pieces = {}, {}
    for row in rows:
        tile = row["row"], row["col"]
        if tile not in points or tile in markers or row["dir"] not in ("RIGHT", "LEFT", "UP", "DOWN"):
            return None
        if row["dir_confidence"] < params["direction"]:
            if (not assist or row["dir_confidence"] < params["corroboratedDirection"]
                    or (saved_facings or {}).get(tile) != row["dir"]):
                return None
        markers[tile] = (row["dir"],)
        name = clean(row["operator"] or "")
        if not name or row["confidence"] < params["identity"]:
            continue
        if layout is not None and name != clean(layout[tile][0]):
            continue
        ids = [key for kind, key, _ in reader.shop_names.get(name, ()) if kind == "chess"]
        if assist and saved_ids.get(tile) not in ids:
            continue
        exact = ids[0] if len(ids) == 1 else saved_ids.get(tile)
        if exact in ids:
            pieces[tile] = dict(row=tile[0], col=tile[1], facing=row["dir"], name=name, id=exact,
                                candidateIds=ids, confidence=row["confidence"], dirConfidence=row["dir_confidence"])
    return markers, pieces
