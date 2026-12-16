"""Replay hand sale OCR without a device."""

import re
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from maa.define import OCRResult, Rect

from harness.catalog import GameData, NEWSIM_CATALOG
from harness.screen.sell import SellRecognition
from harness.screen.hand_sale import HandSaleRecognition
from harness.screen.native import Frame


def main():
    gd = GameData()
    assert gd.sell_price("chess_char_1_17_a") == 1  # 陨星
    assert [gd.sell_price("chess_char_3_04_" + v) for v in "ab"] == [None, None]  # 海沫
    assert [gd.sell_price("chess_char_4_05_" + v) for v in "ab"] == [3, 6]  # 温蒂
    if NEWSIM_CATALOG.exists():
        current = GameData(NEWSIM_CATALOG)
        assert [current.sell_price("chess_char_2_16_" + v) for v in "ab"] == [None, None]  # 宴
        assert [current.sell_price("chess_char_2_21_" + v) for v in "ab"] == [2, 4]  # 铸铁
    button = OCRResult(Rect(619, 280, 44, 23), 0.999997, "出售")
    quote = OCRResult(Rect(679, 230, 30, 18), 0.999576, "+1")
    args = SimpleNamespace(image=np.empty((720, 1280, 3), dtype=np.uint8), custom_recognition_param='"sell"')

    def analyze(quotes, *, name="灰喉", price=None, crop="+", score=0.99):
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

        reader = HandSaleRecognition((450, 550), "灰喉", price)
        with patch.object(Frame, "scene", return_value="preparation"):
            result = reader.analyze(SimpleNamespace(run_recognition=recognize), args)
        assert calls.count("HandSale.Button") == 1
        return result, reader, calls

    result, _, calls = analyze([], price=1, crop="1")
    assert result.detail == {"price": 1} and result.box == (641, 291, 1, 1)
    assert "Board.SellButtonPrice" not in calls
    assert analyze([quote], price=6)[0].detail["price"] == 6
    assert analyze([quote])[0].detail["price"] == 1
    assert analyze([], crop="4")[0].detail["price"] == 4
    assert analyze([], crop="＋ 2")[0].detail == {"price": 2}
    # game21, round 11: the tight crop returned "+1." twice.
    result, _, calls = analyze([], crop="+1.", score=0.791227)
    assert result.detail == {"price": 1} and calls.count("Board.SellButtonPrice") == 1
    assert analyze([], crop="+1.", score=0.50)[0].detail["price"] is None
    for invalid in ("+1.5", "+1..", "1.", "+.1", "+1x"):
        assert analyze([], crop=invalid)[0].detail["price"] is None
    result, reader, _ = analyze([quote], name="风丸", price=1)
    assert result is None and reader.identity_mismatch
    for rows in ([], [OCRResult(quote.box, 0.50, "+1")], [OCRResult(button.box, 1, "+4")],
                 [quote, OCRResult(quote.box, 1, "+3")]):
        result, reader, _ = analyze(rows)
        assert result.detail["price"] is None
    layout = {"boardDetailsButtonROI": [], "priceROIFromButton": [55, -55, 36, 24]}
    for price, text, expected in [(3, "", 3), (None, "+7", 7), (None, "", None)]:
        frame = Mock()
        frame.rows.side_effect = [[SimpleNamespace(text="海沫")], [button]]
        frame.text.return_value = text
        result = SellRecognition(layout, "海沫", price).quote(frame, {})
        assert result.detail["price"] == expected
        assert frame.text.call_count == int(price is None)
    print("Hand and board sales: static prices, dynamic quotes and identity checks passed")


if __name__ == "__main__":
    main()
