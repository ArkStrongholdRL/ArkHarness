"""Replay hand sale OCR without a device."""

import re
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from maa.define import OCRResult, Rect

from harness.screen.hand_sale import HandSaleRecognition
from harness.screen.native import Frame


def main():
    button = OCRResult(Rect(619, 280, 44, 23), 0.999997, "出售")
    quote = OCRResult(Rect(679, 230, 30, 18), 0.999576, "+1")
    args = SimpleNamespace(image=np.empty((720, 1280, 3), dtype=np.uint8), custom_recognition_param='"sell"')

    def analyze(quotes, *, name="灰喉", expected=None, crop="+", score=0.99):
        calls = []

        def recognize(node, image, overrides=None):
            calls.append(node)
            if node == "HandSale.Button":
                return SimpleNamespace(filtered_results=[button], all_results=[button, *quotes])
            if node == "Board.CarriedName":
                return SimpleNamespace(filtered_results=[OCRResult(Rect(14, 181, 49, 30), 0.999983, name)])
            if node == "Board.SellButtonPrice":
                assert overrides[node]["roi"] == [674, 222, 58, 34]
                match = re.fullmatch(overrides[node]["expected"], crop)
                return SimpleNamespace(filtered_results=[OCRResult(quote.box, score, crop)] if match else [])
            assert node in ("Rest.Text", "Shop.Expanded")
            return SimpleNamespace(hit=node == "Rest.Text")

        reader = HandSaleRecognition((450, 550), "灰喉", expected)
        with patch.object(Frame, "scene", return_value="preparation"):
            result = reader.analyze(SimpleNamespace(run_recognition=recognize), args)
        assert calls.count("HandSale.Button") == 1
        return result, reader, calls

    result, _, calls = analyze([quote])
    assert result.detail == {"price": 1} and result.box == (641, 291, 1, 1)
    assert "Board.SellButtonPrice" not in calls
    assert analyze([], crop="＋ 2")[0].detail == {"price": 2}
    # game21, round 11: the tight crop returned "+1." twice.
    result, _, calls = analyze([], crop="+1.", score=0.791227)
    assert result.detail == {"price": 1} and calls.count("Board.SellButtonPrice") == 1
    assert analyze([], crop="+1.", score=0.50)[0] is None
    assert analyze([], crop="+1.", expected=2)[0] is None
    for invalid in ("+1.5", "+1..", "1.", "+.1", "+1x"):
        assert analyze([], crop=invalid)[0] is None
    result, reader, _ = analyze([quote], name="风丸")
    assert result is None and reader.identity_mismatch
    result, reader, _ = analyze([quote], expected=2)
    assert result is None and "expected sale price 2" in reader.reason.lower()
    for rows in ([], [OCRResult(quote.box, 0.50, "+1")], [OCRResult(button.box, 1, "+4")],
                 [quote, OCRResult(quote.box, 1, "+3")]):
        result, reader, _ = analyze(rows)
        assert result is None and "无法读出" in reader.reason
    print("Hand sale quote, crop fallback, operator and price guards passed")


if __name__ == "__main__":
    main()
