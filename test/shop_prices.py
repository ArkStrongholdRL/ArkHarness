"""Offline pricing checks for normal offers, rewards, discounts and level changes."""

from unittest.mock import Mock, patch

from harness.catalog import NEWSIM_DATA_DIR
from harness.config import settings
from harness.core.checkpoint import GameState
from harness.screen.device.hud import load_slots
from harness.screen.read import Reader
from harness.screen.shop import ShopLevelNotSent, submit_shop_control


def check_control_receipts():
    shop = {"level": None, "refreshPrice": 1, "upgradePrice": 8}
    state = {"match": {"round": 5}, "self": {"funds": 7, "shop": shop}}
    with patch("harness.screen.shop.run_task") as run:
        run.return_value.finished.return_value = True
        receipt = submit_shop_control(None, "refresh", state)
        assert receipt["after"] == {"round": 5, "level": None, "funds": 6}
        try:
            submit_shop_control(None, "level", state)
        except ShopLevelNotSent:
            pass
        else:
            raise AssertionError("Upgrade requires a known card position")
        run.assert_called_once_with(None, "Shop.RequestRefresh")
        state["self"]["funds"] = None
        assert submit_shop_control(None, "refresh", state)["after"]["funds"] is None
        shop["level"] = 2
        state["self"]["funds"] = 9
        receipt = submit_shop_control(None, "level", state)
        assert receipt["before"]["level"] == 2
        assert receipt["after"] == {"round": 5, "level": 3, "funds": 1}


def check_price_sources(reader, mode):
    state = reader.shop_state = GameState(shop_level=2, shop_level_round=2, band_id='band_bonus',
                                           command_price_unknown=False)
    frame = object()
    with (patch("harness.screen.read.shop_upgrade_price", return_value=3) as upgrade_ocr,
          patch("harness.screen.read.shop_refresh_price", return_value=1) as refresh_ocr):
        def price(level, rnd=4):
            return reader.control_price(frame, "level", level, rnd, mode)

        assert price(2) == 6
        assert price(6, None) == 0
        refresh_ocr.return_value = 0
        assert reader.control_price(frame, "refresh", 2, 4) == 0
        refresh_ocr.assert_called_once_with(frame)
        refresh_ocr.reset_mock()
        refresh_ocr.return_value = 1
        state.tactic_free_refreshes = 2
        assert reader.control_price(frame, "refresh", 2, 4) == 0
        state.shop_level_uncertain = True
        state.pending_upgrade_round = 4
        assert price(3) == mode["upgradePrices"][2]
        assert price(2) == 6
        upgrade_ocr.assert_not_called()
        refresh_ocr.assert_not_called()
        state.pending_upgrade_round = None
        assert price(3) == 3
        state.band_id = "band_sargon"
        assert price(2) == 3
        state.band_id = "band_bonus"
        state.command_price_unknown = True
        assert price(2) == 3
        assert upgrade_ocr.call_count == 3
        reader.shop_state = None
        assert reader.control_price(frame, "refresh", 2, 4) == 1
        refresh_ocr.assert_called_once_with(frame)
    print("price sources: ok")


def main():
    check_control_receipts()
    reader = Reader(settings("paths").newsim_engine / NEWSIM_DATA_DIR, load_slots())
    mode = reader.mode_records["mode_single_20"]
    check_price_sources(reader, mode)
    reader.band_id_hint = "band_bonus"
    reader.visi_disabled_hint = True
    positions = reader.shop_positions(mode, 5)
    item = next(p for p in positions if p["kind"] == "item")
    chess = next(p for p in positions if p["kind"] == "chess")
    frame = Mock()
    frame.hit.return_value = frame.shop_sold.return_value = False
    frame.shop_evidence = {}
    with (patch("harness.screen.read.card_identity") as identity,
          patch("harness.screen.read.shop_confirm_box", return_value=None),
          patch("harness.screen.read.screen_integer", return_value=1) as ocr):
        identity.return_value = (None, "哈洛德", None)
        assert reader.read_shop_slot(frame, chess, paid_mode=mode)["price"] == 3
        assert reader.read_shop_slot(frame, item, reward_phase=True)["price"] == 0
        key = next(k for k, row in reader.shop_catalog["item"].items() if row.get("price") == 2)
        identity.return_value = (key, "", .99)
        assert reader.read_shop_slot(frame, item, paid_mode=mode)["price"] == 2
        ocr.assert_not_called()
        reader.band_id_hint = "band_price"
        assert reader.read_shop_slot(frame, item, paid_mode=mode)["price"] == 1
        ocr.assert_called_once_with(frame, "Screen.ShopCardPrice", roi=item["priceROI"])
        frame.text.assert_not_called()
        frame.shop_sold.return_value = True
        identity.reset_mock()
        sold = reader.read_shop_slot(frame, chess, paid_mode=mode)
        assert sold["sold"] and sold["id"] is None and sold["price"] is None
        identity.assert_not_called()
    print("Fixed, reward and dynamic shop prices passed")


if __name__ == "__main__":
    main()
