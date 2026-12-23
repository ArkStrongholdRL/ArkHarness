"""Decode a shop card from the classifier or its OCR fallback."""

import numpy as np
from maa.define import OCRResult, OrRecognitionResult

from ..native import MIN_NAME_SCORE


def aligned_shop_positions(image, positions):
    """Return aligned crops, or None when only the bottom of the card row is visible."""
    if image is None or len(positions) < 3:
        return positions
    centers = np.array([slot["center"][0] for slot in positions])
    radius = int(np.median(np.diff(centers))) // 4
    midpoints = (centers[1:] + centers[:-1]) // 2
    if radius < 1 or midpoints[0] < radius or midpoints[-1] + radius >= image.shape[1]:
        return positions
    top = positions[0]["tierROI"][1]
    bottom = positions[0]["nameROI"][1]
    # Only sample the strips around inter-card gaps. Each gap has a pair of
    # long, parallel edges, with the same displacement across the entire row.
    offsets = np.arange(-radius, radius + 1)
    x = midpoints[:, None] + offsets
    pixels = image[top:bottom:3, x].astype(np.int16)
    edges = np.abs(np.diff(pixels, axis=2)).max(axis=3) >= 18
    # The controls appear before the cards. A repeated gutter at the bottom
    # with no corresponding edges at the top means the cards are still rising.
    upper, _, lower = np.array_split(edges, 3)
    coverage = np.median(lower.mean(axis=0), axis=0)
    rims = offsets[:-1][coverage >= 0.75]
    if len(rims) < 2 or not radius // 8 <= rims[-1] - rims[0] <= radius // 2:
        return positions
    # A late reroll frame can already fill most of the upper third while
    # the name and tier are still below their ROIs. Require the same gutters
    # to reach the top of the tier strip before publishing the row.
    top_edges = upper[:3, :, coverage >= 0.75]
    if (np.median(upper.mean(axis=0), axis=0).max() < 0.25
            or np.median(top_edges.mean(axis=0), axis=0).max() < 0.5):
        return None
    if rims[0] <= 0 <= rims[-1]:
        return positions
    shift = round((int(rims[0]) + int(rims[-1]) + 1) / 2)
    return [{key: [value[0] + shift, *value[1:]] if key == "center" or key.endswith("ROI") else value
             for key, value in slot.items()} for slot in positions]


def card_identity(frame, name_roi, expected, *, face_roi, faces, stand_ins=None):
    nodes = {}
    labels = frame.data("Shop.Face")["recognition"]["param"]["labels"]
    allowed = [i for i, label in enumerate(labels)
               if i and (len(faces.get(label, ())) == 1 or (stand_ins and label in stand_ins))]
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
                # A stand-in label describes the portrait, not a unique shop ID.
                if stand_ins and prediction.label in stand_ins:
                    return None, stand_ins[prediction.label], prediction.score
                return faces[prediction.label][0], "", prediction.score
            if child.name == "Screen.ShopCardName":
                rows = child.filtered_results or child.all_results
                if rows and isinstance(rows[0], OCRResult) and rows[0].score >= MIN_NAME_SCORE:
                    return None, rows[0].text.strip(), None
    return None, "", None
