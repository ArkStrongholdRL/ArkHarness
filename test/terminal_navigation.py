"""Exercise startup observation, popup routing and terminal navigation without a device."""
from pathlib import Path

import numpy as np
from PIL import Image

from harness.screen.capture import session
from harness.screen.flow import observe_snapshot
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
    close = frame("close.png", 1190, 48)
    calendar = close | frame("calendar.png", 82, 82)
    news = close | frame("news.png", 570, 90)
    for image in (calendar, news, frame("daily.png", 580, 36), frame("protocol.png", 950, 200)):
        controller.image, controller.taps = image, []
        assert observe_snapshot(tasker)["screen"] == "gameHome"
        assert not controller.taps
        # A navigable popup is not a completed return to the home screen.
        probe = run(tasker, "Replay.Home", {
            "Replay.Home": {"next": ["Scene.Home", "Replay.NotHome"]}, "Replay.NotHome": {}
        })
        assert probe.finished("Replay.NotHome"), probe.names
    entrance = frame("start.png", 600, 640)
    destination = {"recognition": "TemplateMatch", "template": "entry/start.png", "roi": [590, 635, 100, 85]}
    controller.image, controller.taps = news, []
    controller.frames = iter([calendar, entrance])
    job = run(tasker, "Entry.ResumeEntrance", {
        "Entry.HomeRoute": {"timeout": 1500}, "Lifecycle.Entrance": destination, "Entry.SavedMatch": destination,
    })
    assert job.finished("Entry.SavedMatch") and len(controller.taps) == 2, job.names
    assert job.names.index("Entry.Announcement") < job.names.index("Entry.Calendar")
    for recover in (True, False):
        controller.image = home
        controller.taps = []
        controller.frames = iter([home, frame("protocol.png", 950, 200), entrance] if recover else [])
        job = run(tasker, "Entry.NavigateSoloEntrance", {
            "Entry.HomeRoute": {"timeout": 1500},
            "Lifecycle.Entrance": destination,
        })
        print(job.names, controller.taps)
        if recover:
            assert job.finished("Lifecycle.Entrance")
            assert controller.taps[:2] == [(961, 164)] * 2 and len(controller.taps) == 3
        else:
            assert job.last == "Observe.UnexpectedScreen"
            assert controller.taps == [(961, 164)]


if __name__ == "__main__":
    replay(frame("terminal.png", 908, 125))
