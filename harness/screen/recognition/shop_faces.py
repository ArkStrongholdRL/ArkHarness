"""Decode a shop card from the classifier or its OCR fallback."""

import numpy as np
from maa.define import OCRResult, OrRecognitionResult

from ..native import MIN_NAME_SCORE


def displaced_price_row(image, positions):
    """Two or more price badges moving together put the whole row outside its calibrated ROIs."""
    # At 720p the rim is 32 x 24 with a dark inset. Sample the four
    # extremities, leaving the digit itself out of the scene recognition.
    dx, up, down = 40, 12, 90
    votes = np.zeros((up + down + 1, 2 * dx + 1), dtype=np.uint8)
    for pos in positions:
        x, y, w, h = pos["priceROI"]
        cx, cy = x + w // 2, y + h // 2
        crop = image[cy-up-12:cy+down+13, cx-dx-16:cx+dx+17]
        if crop.shape[:2] != (votes.shape[0] + 24, votes.shape[1] + 32):
            continue
        b, g, r = crop.astype(np.int16).transpose(2, 0, 1)
        gold = (r > 105) & (g > 55) & (r > g) & (b * 2 < g)
        # Unaffordable cards use a neutral gray rim and a lighter inset.
        gray = (g > 125) & (abs(r - g) < 8) & (abs(b - g) < 8)
        rim = gold | gray
        dark = (g < 90) & (r < 90)
        votes += (rim[12:-12, :-32] & rim[12:-12, 32:]
                  & rim[:-24, 16:-16] & rim[24:, 16:-16]
                  & dark[12:-12, 6:-26] & dark[12:-12, 26:-6])
    # Allow one badge half-height for different layouts and the raised reward artwork.
    aligned = votes[:2 * up + 1, dx - up:dx + up + 1]
    return bool(votes.max() >= 2 and votes.max() > aligned.max())


def allowed_faces(frame, faces):
    labels = frame.data("Shop.Face")["recognition"]["param"]["labels"]
    return [i for i, label in enumerate(labels) if i and len(faces.get(label, ())) == 1]


def portrait_identity(frame, roi, faces):
    allowed = allowed_faces(frame, faces)
    if allowed:
        result = frame.node("Shop.Face", enabled=True, roi=roi, expected=allowed)
        if result and result.hit and result.best_result is not None:
            prediction = result.best_result
            return faces[prediction.label][0], prediction.score
    return None, None


def card_identity(frame, name_roi, expected, *, face_roi, faces):
    nodes = {}
    allowed = allowed_faces(frame, faces)
    if allowed:
        nodes["Shop.Face"] = {"enabled": True, "roi": face_roi, "expected": allowed}
    else:
        # A disabled Or child can otherwise behave like DirectHit.
        nodes["Shop.CardIdentity"] = {"any_of": ["Screen.ShopCardName"]}
    nodes["Screen.ShopCardName"] = {"roi": name_roi, "expected": expected}
    result = frame.context.run_recognition("Shop.CardIdentity", frame.image, nodes)
    if result and isinstance(result.best_result, OrRecognitionResult):
        for child in result.best_result.sub_results:
            if child.name == "Shop.Face" and child.hit and child.best_result is not None:
                prediction = child.best_result
                return faces[prediction.label][0], "", prediction.score
            if child.name == "Screen.ShopCardName":
                rows = child.filtered_results or child.all_results
                if rows and isinstance(rows[0], OCRResult) and rows[0].score >= MIN_NAME_SCORE:
                    return None, rows[0].text.strip(), None
    return None, "", None
