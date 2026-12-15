"""Replay a solo and a joint bounty screenshot without connecting a device."""

import sys
from pathlib import Path

import numpy as np
from PIL import Image

from harness.catalog import NEWSIM_DATA_DIR
from harness.config import settings
from harness.screen.capture import session
from harness.screen.flow import execute
from harness.screen.native import OfflineController
from harness.screen.read import read_screen


class Replay(OfflineController):
    def touch_down(self, contact, x, y, pressure):
        self.clicks.append((x, y))
        return True

    def touch_up(self, contact):
        return True


def main(solo, joint):
    controller = Replay(np.zeros((720, 1280, 3), dtype=np.uint8))
    controller.set_screenshot_use_raw_size(True)
    controller.post_connection().wait()
    catalog = settings("paths").newsim_engine / NEWSIM_DATA_DIR
    screen = session(controller=controller, catalog=catalog, log_dir=Path("debug/bounty-roi").resolve())
    for path, ids, taken in [(solo, [19, 12, 21], []), (joint, [13, 5, 3, 1, 17, 6], [2])]:
        controller.image = np.asarray(Image.open(path).convert("RGB"))[:, :, ::-1].copy()
        state = read_screen(screen.tasker, screen.reader)
        cards = (state["match"]["sp"] or {}).get("cards", [])
        if [c and c["id"] for c in cards] != [f"enemyeffect_b_{i}" for i in ids]:
            raise ValueError((path, cards))
        if [c["idx"] for c in cards if c["soldOut"]] != taken:
            raise ValueError(cards)
        for i, card in enumerate(cards):
            if card["soldOut"]:
                continue
            controller.clicks = []
            row, col = divmod(i, 3)
            x = 317 + 342 * col
            y = 338 + 297 * row if path == joint else 483
            # Solo center already has its confirmation open in the recorded frame. Elsewhere the static frame never
            # shows the button the card click would open, so the flow must stop after that one click, not tap blind.
            opened = path == solo and i == 1
            try:
                execute(screen.tasker, screen.reader.slots, "select-bounty", catalog, None, 4000,
                        slot=i, expected_round=9, expected_id=card["id"], inspection_reader=screen.reader,
                        draft_card=card, draft_entry="Bounty.MultiSelect" if path == joint else "Bounty.Select")
            except RuntimeError:
                if opened:
                    raise
            else:
                if not opened:
                    raise ValueError((path, i, "submitted without a visible confirmation"))
            if len(controller.clicks) != 1:
                raise ValueError((path, i, controller.clicks))
            cx, cy = controller.clicks[0]
            if opened and (abs(cx - x) > 110 or abs(cy - y) > 30):
                raise ValueError((path, i, controller.clicks))
        print(path, len(cards), "slots passed")


if __name__ == "__main__":
    root = Path("logs/live/r4/maa/on_error")
    main(*(sys.argv[1:] or [root / "2026.12.09-20.50.41.799_Bounty.ClickSlot.png",
                           root / "2026.12.10-01.07.23.929_Bounty.MultiClick.png"]))
