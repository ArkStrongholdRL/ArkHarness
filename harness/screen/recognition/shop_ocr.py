"""Same-frame shop OCR using the global recognizer with a restricted CTC alphabet."""

import json
import os
from functools import lru_cache

import numpy as np
from PIL import Image

from ...catalog import GAME_DATA, operator_names
from ...paths import ASSETS
from ..native import MIN_NAME_SCORE


@lru_cache(maxsize=1)
def _recognizer():
    import onnxruntime as ort

    root = ASSETS / "resource/model/ocr"
    keys = (root / "keys.txt").read_text(encoding="utf-8").splitlines()
    items = json.loads((GAME_DATA / "items.json").read_bytes())
    names = {
        "chess": operator_names(),
        "item": frozenset(row["name"] for row in items.values() if row.get("name")),
    }
    masks = {}
    for kind, titles in names.items():
        chars = set("".join(titles))
        # The CTC blank and trailing space stay available in both modes.
        masks[kind] = np.array([0, *(0 if k in chars else -1e4 for k in keys), 0], dtype=np.float32)
    options = ort.SessionOptions()
    # Short CPU bursts share the host with the game. Let workers sleep between crops.
    options.intra_op_num_threads = min(6, os.cpu_count() or 1)
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    options.log_severity_level = 3  # char_mask is deliberately overridable, not a constant initializer.
    session = ort.InferenceSession(str(root / "rec.onnx"), options, providers=["CPUExecutionProvider"])
    return session, ["", *keys, " "], masks, names


def _read(image, roi, offset, session, alphabet, mask):
    x, y, w, h = (a + b for a, b in zip(roi, offset, strict=True))
    if x < 0 or y < 0 or x + w > image.shape[1] or y + h > image.shape[0] or min(w, h) <= 0:
        return "", 0.0
    crop = image[y:y+h, x:x+w]
    # Preserve the glyph scale. Shop names fit a narrower padded input than general text.
    scaled = min(320, max(1, round(48 * w / h)))
    resized = Image.fromarray(crop).resize((scaled, 48), Image.Resampling.BILINEAR)
    padded = 256 if scaled <= 256 else 320
    tensor = np.zeros((1, 3, 48, padded), dtype=np.float32)
    tensor[0, :, :, :scaled] = np.asarray(resized, dtype=np.float32).transpose(2, 0, 1) / 127.5 - 1
    inputs = {session.get_inputs()[0].name: tensor, "char_mask": mask}
    probs = session.run(None, inputs)[0][0]
    # CTC collapses adjacent repeats before discarding blanks.
    ids = probs.argmax(axis=1)
    steps = np.flatnonzero((ids != 0) & (np.diff(ids, prepend=0) != 0))
    if not len(steps):
        return "", 0.0
    text = "".join(alphabet[i] for i in ids[steps]).replace(" ", "")
    return text, float(probs[steps, ids[steps]].mean())


def card_name(frame, roi, kind=None):
    """Slot type is a hint only. Upgrades and reward rows can shift items into chess slots."""
    node = frame.data("Screen.ShopCardName")
    layout = node["attach"]
    offsets = (layout["tightOffset"], node["recognition"]["param"]["roi_offset"])
    groups = ("item", "chess") if kind == "item" else ("chess", "item")
    session, alphabet, masks, names = _recognizer()
    fallback = ("", 0.0)
    for group in groups:
        for offset in offsets:
            name, score = _read(frame.image, roi, offset, session, alphabet, masks[group])
            if not name or score < MIN_NAME_SCORE:
                continue
            if name in names[group]:
                return name, score
            # Preserve a non-exact reading for the existing tier/price disambiguation.
            if not fallback[0]:
                fallback = name, score
    # A rising card may still have its baseline below the usual strip.
    if fallback[0]:
        name, score = _read(frame.image, roi, layout["lowerOffset"], session, alphabet, masks[groups[0]])
        if score >= MIN_NAME_SCORE and name in names[groups[0]]:
            return name, score
    return fallback
