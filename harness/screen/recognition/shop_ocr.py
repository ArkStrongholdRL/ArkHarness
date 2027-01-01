"""Same-frame operator OCR using the global recognizer with a restricted CTC alphabet."""

import os
from functools import lru_cache

import numpy as np
from PIL import Image

from ...catalog import operator_names
from ...paths import ASSETS
from ..native import MIN_NAME_SCORE


@lru_cache(maxsize=1)
def _recognizer():
    import onnxruntime as ort

    root = ASSETS / "resource/model/ocr"
    keys = (root / "keys.txt").read_text(encoding="utf-8").splitlines()
    chars = set("".join(operator_names()))
    # The CTC blank and trailing space stay available in both modes.
    mask = np.array([0, *(0 if k in chars else -1e4 for k in keys), 0], dtype=np.float32)
    options = ort.SessionOptions()
    # Short CPU bursts share the host with the game. Let workers sleep between crops.
    options.intra_op_num_threads = min(6, os.cpu_count() or 1)
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    options.log_severity_level = 3  # char_mask is deliberately overridable, not a constant initializer.
    session = ort.InferenceSession(str(root / "rec.onnx"), options, providers=["CPUExecutionProvider"])
    return session, ["", *keys, " "], mask


def _decode(crop):
    # Preserve the glyph scale. Shop names fit a narrower padded input than general text.
    height, width = crop.shape[:2]
    scaled = min(320, max(1, round(48 * width / height)))
    resized = Image.fromarray(crop).resize((scaled, 48), Image.Resampling.BILINEAR)
    padded = 256 if scaled <= 256 else 320
    tensor = np.zeros((1, 3, 48, padded), dtype=np.float32)
    tensor[0, :, :, :scaled] = np.asarray(resized, dtype=np.float32).transpose(2, 0, 1) / 127.5 - 1
    session, alphabet, mask = _recognizer()
    inputs = {session.get_inputs()[0].name: tensor, "char_mask": mask}
    probs = session.run(None, inputs)[0][0]
    # CTC collapses adjacent repeats before discarding blanks.
    ids = probs.argmax(axis=1)
    steps = np.flatnonzero((ids != 0) & (np.diff(ids, prepend=0) != 0))
    if not len(steps):
        return "", 0.0
    text = "".join(alphabet[i] for i in ids[steps]).replace(" ", "")
    return text, float(probs[steps, ids[steps]].mean())


def recover_operator(frame, roi):
    node = frame.data("Screen.ShopCardName")
    for offset in (node["attach"]["tightOffset"], node["recognition"]["param"]["roi_offset"]):
        x, y, w, h = (a + b for a, b in zip(roi, offset, strict=True))
        if x < 0 or y < 0 or x + w > frame.image.shape[1] or y + h > frame.image.shape[0] or min(w, h) <= 0:
            continue
        name, score = _decode(frame.image[y:y+h, x:x+w])
        if score >= MIN_NAME_SCORE and name in operator_names():
            return name
    return ""
