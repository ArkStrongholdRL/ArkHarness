"""Replay home navigation with one ignored tap, or an unknown screen after the tap."""
from pathlib import Path

import numpy as np
from PIL import Image

from harness.screen.capture import session
from harness.screen.native import OfflineController
from harness.screen.session import run


def frame(name, x, y):
    image = np.zeros((720, 1280, 3), dtype=np.uint8)
    patch = np.asarray(Image.open(Path("resource/image/entry") / name).convert("RGB"))
    h, w = patch.shape[:2]
    image[y:y+h, x:x+w] = patch[:, :, ::-1]
    return image


class HomeController(OfflineController):
    def touch_down(self, contact, x, y, pressure):
        self.taps.append((x, y))
        return True

    def touch_up(self, contact):
        self.image = next(self.frames, np.zeros_like(self.image))
        return True


def replay(home):
    controller = HomeController(home)
    controller.set_screenshot_use_raw_size(True)
    assert controller.post_connection().wait().succeeded
    tasker = session(controller=controller, log_dir=Path("debug/terminal-replay").resolve()).tasker
    for recover in (True, False):
        controller.image = home
        controller.taps = []
        controller.frames = iter([home, frame("protocol.png", 950, 200)] if recover else [])
        job = run(tasker, "Replay.Home", {
            "Replay.Home": {"next": ["Entry.OpenTerminal"], "timeout": 1500},
            "Entry.OpenTerminal": {"timeout": 1500},
            "Entry.OpenRequestedEvent": {"next": ["Replay.Done"]},
            "Replay.Done": {"recognition": "DirectHit"},
        })
        print(job.names, controller.taps)
        if recover:
            assert job.finished("Replay.Done")
            assert controller.taps[:2] == [(961, 164)] * 2 and len(controller.taps) == 3
        else:
            assert job.last == "Observe.UnexpectedScreen"
            assert controller.taps == [(961, 164)]


if __name__ == "__main__":
    replay(frame("terminal.png", 908, 125))
