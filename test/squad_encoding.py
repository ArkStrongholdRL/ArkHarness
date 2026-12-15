"""Exercise fixed squad slots against the configured engine without a device."""
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import Mock, patch

from harness.adapters.local.backend import LocalPolicyBackend
from harness.adapters.local.encoder import Encoder
from harness.catalog import NEWSIM_CATALOG, NEWSIM_DATA_DIR, NEWSIM_VERSION, load
from harness.config import settings
from harness.core.actions import Ctx
from harness.screen.board.field import field_identity
from harness.screen.device.hud import load_slots
from harness.screen.read import Reader
from harness.sidecar import Sidecar


class SquadEncoding(TestCase):
    def test_fixed_slots(self):
        names = LocalPolicyBackend(SimpleNamespace(spec={"dataId": "test"})).capabilities.squad_picks
        path = settings("paths").newsim_engine
        engine = Sidecar(str(path), version=NEWSIM_VERSION)
        try:
            records = engine.request("squadCatalog", {}, names=names)["records"]
            second = engine.request("squadCatalog", {}, names=["", names[1]])["records"]
        finally:
            engine.close()
            engine.p.communicate()
        self.assertEqual(set(second), {"chess_char_5_diy2_a", "chess_char_5_diy2_b"})
        base = load(NEWSIM_CATALOG)
        gd = base.with_squad(records)
        encoder = Encoder(gd)
        self.assertEqual(encoder.vocab.piece, Encoder(base).vocab.piece)
        reader = Reader(path / NEWSIM_DATA_DIR, load_slots(), squad_records=records)
        reader.portrait_rois = {}
        reader.visi_disabled_hint = True
        reader.band_id_hint = "band_bonus"
        position = next(p for p in reader.shop_positions(gd.mode, 4) if p["kind"] == "chess")
        frame = Mock(shop_evidence={})
        frame.hit.return_value = False
        for i, (name, bond) in enumerate(zip(names, ("yanShip", "victoriaShip"), strict=True), 1):
            key = f"chess_char_5_diy{i}_a"
            self.assertFalse(base.chess(key).get("charId"))
            self.assertEqual(gd.chess(key)["bonds"], [bond])
            self.assertEqual(reader.face_keys[gd.chess(key)["charId"]], [key])
            with patch("harness.screen.read.card_identity", return_value=(None, name, None)):
                paid = reader.read_shop_slot(frame, position, paid_mode=gd.mode)
                reward = reader.read_shop_slot(frame, position, reward_phase=True)
            self.assertEqual((paid["id"], reward["id"], reward["price"]), (key, key, 0))
            golden = field_identity(reader, dict(operator=name, confidence=.99, tier=5, gold=True))
            self.assertEqual(golden["id"], gd.golden_id_of(key))
            shop = dict(level=4, slots=[paid], rewardOffer=dict(slots=[reward]))
            state = {"match": {"round": 9}, "self": {"shop": shop, "funds": 8}}
            obs, _ = encoder.encode(state, Ctx())
            code = encoder.piece_code(key)
            self.assertGreater(code, 0)
            self.assertEqual(obs[encoder.blocks["shop"][0] + 3], code)
            self.assertEqual(obs[encoder.blocks["rewards"][0] + 2], code)


if __name__ == "__main__":
    main()
