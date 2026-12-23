"""Offline checks for shop diagnostics."""

import json
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
from PIL import Image

from harness.catalog import NEWSIM_DATA_DIR
from harness.config import settings
from harness.screen.read import Reader, read_json
from harness.screen.recognition.shop_audit import report_shop


def main():
    reader = Reader(settings("paths").newsim_engine / NEWSIM_DATA_DIR, read_json(Path("assets/calib/slots.json")))
    warnings = []
    reader.shop_report = warnings.append
    shop = dict(level=1, refreshPrice=1, upgradePrice=5, frozen=False, slots=[
        dict(kind="chess", id="chess_char_1_05_a", price=2, sold=False),
        dict(sold=True), dict(sold=True), dict(sold=True)])
    state = dict(config=dict(modeId="mode_single_20"), match=dict(round=1), self=dict(shop=shop, funds=4))
    result = dict(state=state, shopEvidence={"0": dict(source="model", tier=1)})
    report_shop(reader, result)
    shop.update(rewardPhase=True, slots=[dict(shop["slots"][0], price=0), None, None, None])
    with TemporaryDirectory() as temp, patch("harness.screen.recognition.shop_audit.ROOT", Path(temp)):
        image = np.zeros((720, 1280, 3), np.uint8)
        image[:, :, 2] = 255
        report_shop(reader, result, image)
        folder = Path(temp) / "samples/shop-ocr"
        assert not folder.exists()
        key = shop["slots"][0]["id"]
        result["shopEvidence"]["0"] = dict(source="ocr", text=reader.shop_catalog["chess"][key]["name"])
        report_shop(reader, result, image)
        report_shop(reader, result, image)
        meta, = folder.glob("*.json")
        sample = json.loads(meta.read_bytes())
        assert sample["reward"] and sample["candidateId"] == key
        assert sample["ocr"]["text"] == result["shopEvidence"]["0"]["text"]
        with Image.open(meta.with_suffix(".png")) as crop:
            assert crop.size == (108, 104) and crop.getpixel((0, 0)) == (255, 0, 0)
    if warnings:
        raise ValueError(warnings)
    shop.update(rewardPhase=False, upgradePrice=55, refreshPrice=None)
    shop["slots"][0]["price"] = -1
    result["shopEvidence"]["0"] = dict(source="ocr", tier=6, text="wrong")
    before = deepcopy(result)
    report_shop(reader, result)
    issues = warnings[0]["result"]["issues"]
    if result != before or [r.get("field") for r in issues[:2]] != ["refreshPrice", "upgradePrice"]:
        raise ValueError(issues)
    card = next(r for r in issues if r.get("slot") == 0)
    if card["screenSlot"] != 1 or set(card["issues"]) != {"tier", "price", "name"}:
        raise ValueError(issues)
    print("Shop diagnostics passed")


if __name__ == "__main__":
    main()
