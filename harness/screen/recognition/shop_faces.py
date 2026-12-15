"""Decode a shop card from the classifier or its OCR fallback."""

from maa.define import OCRResult, OrRecognitionResult

from ..native import MIN_NAME_SCORE


def card_identity(frame, name_roi, expected, *, face_roi, faces):
    nodes = {}
    labels = frame.data("Shop.Face")["recognition"]["param"]["labels"]
    allowed = [i for i, label in enumerate(labels) if i and len(faces.get(label, ())) == 1]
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
