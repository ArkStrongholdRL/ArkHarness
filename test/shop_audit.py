"""Offline checks for shop diagnostics."""

from copy import deepcopy
from pathlib import Path

from harness.catalog import NEWSIM_DATA_DIR
from harness.config import settings
from harness.screen.read import Reader, read_json
from harness.screen.recognition.shop_audit import report_shop


def main():
    reader = Reader(settings("paths").newsim_engine / NEWSIM_DATA_DIR, read_json(Path("calib/slots.json")))
    warnings = []
    reader.shop_report = warnings.append
    shop = dict(level=1, refreshPrice=1, upgradePrice=5, frozen=False, slots=[
        dict(kind="chess", id="chess_char_1_05_a", price=2, sold=False),
        dict(sold=True), dict(sold=True), dict(sold=True)])
    state = dict(config=dict(modeId="mode_single_20"), match=dict(round=1), self=dict(shop=shop, funds=4))
    result = dict(state=state, shopEvidence={"0": dict(source="portrait", tier=1)})
    report_shop(reader, result)
    shop.update(rewardPhase=True, slots=[dict(shop["slots"][0], price=0), None, None, None])
    report_shop(reader, result)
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
