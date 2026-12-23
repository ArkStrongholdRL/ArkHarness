"""Exercise startup observation, popup routing and terminal navigation without a device."""
from pathlib import Path

import numpy as np
from PIL import Image

from harness.screen.capture import PC_RESOURCE, session
from harness.screen.flow import observe_snapshot
from harness.screen.native import OfflineController
from harness.screen.session import run


def frame(name, x, y):
    image = np.zeros((720, 1280, 3), dtype=np.uint8)
    patch = np.asarray(Image.open(Path("assets/resource/image/entry") / name).convert("RGB"))
    h, w = patch.shape[:2]
    image[y:y+h, x:x+w] = patch[:, :, ::-1]
    return image


def pc_home_popups(tasker, controller, entrance, destination):
    assert tasker.resource.post_bundle(PC_RESOURCE).wait().succeeded
    # Match the PC scale using the shipped title, plus the original failure frame when available.
    daily = np.zeros_like(entrance)
    with Image.open("assets/resource/image/entry/daily.png") as icon:
        daily[36:155, 590:690] = np.asarray(icon.convert("RGB").resize((100, 119)))[:, :, ::-1]
    close = frame("close.png", 1130, 81)
    news = close | frame("news.png", 575, 120)
    captures = Path("samples/debug-captures/navigation")

    def screenshot(name):
        with Image.open(captures / name) as image:
            return np.asarray(image.convert("RGB"))[:, :, ::-1].copy()

    cases = [(daily, [news, entrance], ["Entry.DailySupply", "Entry.Announcement"])]
    if (captures / "pc-calendar.png").is_file():
        supply = screenshot("pc-daily.png") if (captures / "pc-daily.png").is_file() else daily
        cases.append((supply, [screenshot("pc-calendar.png"), news, entrance],
                      ["Entry.DailySupply", "Entry.Calendar", "Entry.Announcement"]))
    for image, following, expected in cases:
        controller.image, controller.taps, controller.frames = image, [], iter(following)
        job = run(tasker, "Entry.NavigateSoloEntrance", {
            "Entry.Navigate": {"timeout": 800}, "Entry.HomeRoute": {"timeout": 5000},
            "Lifecycle.Entrance": destination,
        })
        assert job.finished("Lifecycle.Entrance"), job.names
        assert [n for n in job.names if n in expected] == expected, job.names
        assert len(controller.taps) == len(expected) and controller.taps[0] == (640, 612)
        for (x, y), node in zip(controller.taps[1:], expected[1:]):
            cx = 1158 if node == "Entry.Calendar" else 1148
            assert abs(x - cx) <= 6 and abs(y - 99) <= 6, controller.taps
    controller.image, controller.taps = close, []
    probe = run(tasker, "Replay.Popup", {
        "Replay.Popup": {"next": ["Entry.Calendar", "Entry.Announcement", "Replay.Unknown"]},
        "Replay.Unknown": {},
    })
    assert probe.finished("Replay.Unknown") and not controller.taps

    # A visible close icon and title can coexist with a blocking network overlay.
    if (captures / "pc-announcement.png").is_file():
        news = screenshot("pc-announcement.png")
    busy = news | frame("daily.png", 440, 420)
    overrides = {
        "Entry.NetworkFeedback": {"recognition": "TemplateMatch", "template": "entry/daily.png",
                                  "roi": [430, 410, 140, 155]},
        "Entry.AnnouncementLoading": {"timeout": 1600},
        "Entry.Navigate": {"timeout": 900}, "Entry.HomeRoute": {"timeout": 1500},
        "Lifecycle.Entrance": destination, "Entry.SavedMatch": destination,
    }
    controller.image, controller.taps, controller.frames = busy, [], iter([entrance])
    job = run(tasker, "Entry.ResumeEntrance", overrides)
    assert job.finished("Observe.UnexpectedScreen") and not controller.taps, job.names
    controller.image, controller.taps, controller.frames = busy, [], iter([entrance])
    controller.loading_frames = iter([busy, busy, busy, busy, news])
    job = run(tasker, "Entry.ResumeEntrance", overrides)
    assert job.finished("Entry.SavedMatch") and len(controller.taps) == 1, job.names
    assert job.names.index("Entry.NetworkIdle") < job.names.index("Entry.Announcement")


class HomeController(OfflineController):
    def screencap(self):
        if hasattr(self, "loading_frames"):
            self.image = next(self.loading_frames, self.image)
        return self.image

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
    pc_home_popups(tasker, controller, entrance, destination)


if __name__ == "__main__":
    replay(frame("terminal.png", 908, 125))
