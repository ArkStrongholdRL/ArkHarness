"""Passive full-frame equipment samples. No device calls or post-action reads."""
import json
import logging
from time import time_ns

from PIL import Image

log = logging.getLogger(__name__)


class RackSamples:
    def __init__(self, live):
        self.live = live
        self.last_shop = None

    def capture(self, frame, rnd, funds, source, *, slot=None, name=None):
        try:
            live = self.live
            if frame.image.shape != (720, 1280, 3) or rnd is None or live.state.round != rnd:
                return None
            temp = live.track.to_screen()["self"]["temp"][:5]
            if source == "shop" and not any(p and p["kind"] == "item" for p in temp):
                return None
            dirty = "temp" in live.state.dirty_areas
            key = (live.state.game, rnd, dirty, tuple((p["uid"], p["id"]) if p else None for p in temp))
            if source == "shop" and key == self.last_shop:
                return None
            if (not frame.hit("Shop.Expanded") or frame.hit("Equip.DragHint")
                    or frame.hit("Shop.DismissibleDetails")):
                return None
            # The boss rounds pan the camera. Record where the rack is in this frame, as the Pipeline branches do.
            shift = -229 if frame.hit("Screen.BossRight") else 41 if frame.hit("Screen.BossLeft") else 0
            meta = dict(schema=1, rackShift=shift, capturedNs=time_ns(), game=live.state.game, round=rnd, funds=funds,
                        mode=live.state.mode_id, stage=live.state.stage_id, source=source,
                        centers=[[x + shift, y] for x, y in
                                 live.reader.slots["equipment"]["centersByView"]["shopExpanded"]],
                        state={"self": {"temp": temp}}, tempSource="ledger", tempDirty=dirty,
                        itemSlot=slot, intendedName=name)
            return live.game_dir() / "rack-samples", frame.image.copy(), meta, key
        except Exception:
            log.exception("Skipping equipment sample")
            return None

    def save(self, sample, observations=()):
        if sample is None:
            return
        try:
            folder, image, meta, key = sample
            observed = {v["screenSlot"]: v for v in observations}
            meta["slots"] = []
            for i, piece in enumerate(meta["state"]["self"]["temp"]):
                row = observed.get(i) or {}
                empty = row.get("status") == "empty" and row.get("source") != "rack_occupancy"
                from_icon = row.get("source") == "ledger_icon"  # no name was read, so it is no label for training
                exact = not from_icon and row.get("status") == "occupied" and bool(row.get("id"))
                item_id = row.get("id") if exact else None
                ledger_id = piece["id"] if piece else None
                status = ("empty" if empty else "ocr_exact" if exact else
                          "ledger_icon" if from_icon else
                          "ocr_ambiguous" if row.get("status") == "occupied" else "unverified")
                meta["slots"].append(dict(screenSlot=i, status=status, itemId=item_id,
                                          ledgerId=ledger_id, observation=row or None,
                                          conflict=(ledger_id != item_id) if exact or empty else None))
            folder.mkdir(exist_ok=True)
            stem = f"r{meta['round']}-{meta['capturedNs']}-{meta['source']}"
            meta["image"] = stem + ".png"
            payload = json.dumps(meta, ensure_ascii=False, indent=2)
            Image.fromarray(image[:, :, ::-1]).save(folder / meta["image"], compress_level=1)
            tmp = folder / (stem + ".tmp")
            tmp.write_text(payload, encoding="utf8")
            tmp.replace(folder / (stem + ".json"))
            if meta["source"] == "shop":
                self.last_shop = key
        except Exception:
            log.exception("Could not save equipment sample")
