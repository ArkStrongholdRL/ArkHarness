"""Bind shop card ROIs and decode MaaFW classification, template and OCR results."""

import re
from base64 import b64decode, b64encode
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from maa.define import OCRResult, OrRecognitionResult
from PIL import Image

from ..native import MIN_NAME_SCORE


def classifier_roi(rois):
    """Both artwork windows must match the geometry used by the ONNX model."""
    item, chess = rois.get("item"), rois.get("chess")
    if item and item[2:] == [76, 92] and chess == [item[0] + 48, item[1], 60, 70]:
        return [item[0], item[1], 108, 92]


def card_identity(frame, rois, cards, name_roi, expected, *, faces, reward=False):
    """Bind calibrated candidates. Pipeline Or controls the recognition order."""
    if not rois:
        return None, frame.text("Screen.ShopCardName", roi=name_roi, min_score=MIN_NAME_SCORE,
                                expected=expected, fallback_unfiltered=True), None
    nodes = {}
    for kind, (left, top, width, height) in rois.items():
        search = [left - 5, top - 5, width + 10, height + 10]
        for key, template in cards[kind].items():
            nodes[f"Shop.Portrait.{key}"] = {"recognition": "TemplateMatch", "template": template,
                                            "roi": search, "threshold": 0.94}
    if nodes:
        nodes["Shop.CardPortrait"] = {"enabled": True, "recognition": "Or", "any_of": list(nodes)}
    if face_roi := classifier_roi(rois):
        node = "Shop.RewardFace" if reward else "Shop.Face"
        labels = frame.data(node)["recognition"]["param"]["labels"]
        allowed = [i for i, label in enumerate(labels) if i and len(faces.get(label, ())) == 1]
        if allowed:
            nodes[node] = {"enabled": True, "roi": face_roi, "expected": allowed}
    nodes["Screen.ShopCardName"] = {"roi": name_roi, "expected": expected}
    result = frame.context.run_recognition("Shop.CardIdentity", frame.image, nodes)
    if result and isinstance(result.best_result, OrRecognitionResult):
        for child in result.best_result.sub_results:
            if child.name in ("Shop.Face", "Shop.RewardFace") and child.hit:
                prediction = child.best_result
                return faces[prediction.label][0], "", prediction.score
            if child.name == "Shop.CardPortrait" and child.hit:
                hit = next(item for item in child.best_result.sub_results if item.hit)
                return hit.name.removeprefix("Shop.Portrait."), "", None
            if child.name == "Screen.ShopCardName":
                rows = child.filtered_results or child.all_results
                if rows and isinstance(rows[0], OCRResult) and rows[0].score >= MIN_NAME_SCORE:
                    return None, rows[0].text.strip(), None
    return None, "", None


def _crop(image: np.ndarray, roi: list[int] | None) -> np.ndarray | None:
    if not isinstance(roi, list) or len(roi) != 4 or any(type(value) is not int for value in roi):
        return None
    x, y, width, height = roi
    rows, cols = image.shape[:2]
    if width <= 0 or height <= 0 or x < 0 or y < 0 or x + width > cols or y + height > rows:
        return None
    return image[y:y + height, x:x + width]


def encode_portrait(image: np.ndarray, roi: list[int]) -> str | None:
    art = _crop(image, roi)
    if art is None:
        return None
    with BytesIO() as buffer:
        Image.fromarray(art[:, :, ::-1]).save(buffer, format="PNG")
        return b64encode(buffer.getvalue()).decode("ascii")


def save_portraits(folder: Path, portraits: dict[str, str]) -> None:
    """Publish each complete template once. Collection failures leave the read result usable."""
    for card_id, png in portraits.items():
        if re.fullmatch(r"[a-zA-Z0-9_]+", card_id) is None:
            continue
        destination = folder / f"{card_id}.png"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(dir=folder) as directory:
                pending = Path(directory) / destination.name
                pending.write_bytes(b64decode(png))
                destination.hardlink_to(pending)
        except OSError:
            continue
