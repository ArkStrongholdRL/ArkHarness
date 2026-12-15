"""Run production battle routing with deterministic recognition inputs, without OCR or a device."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from maa.custom_recognition import CustomRecognition
from maa.resource import Resource
from maa.tasker import Tasker
from PIL import Image

from harness.screen.native import OfflineController, recognition_data


class Replay(OfflineController):
    def touch_down(self, contact, x, y, pressure):
        self.clicks.append((x, y))
        return True

    def touch_up(self, contact):
        self.visible = {"Supply.Screen"}
        return True


class Signals(CustomRecognition):
    def analyze(self, context, argv):
        name = json.loads(argv.custom_recognition_param)
        if name == "Observe.Snapshot":
            return self.AnalyzeResult((0, 0, 1, 1), {"snapshot": {"screen": "fixture"}})
        if name in self.controller.visible:
            return (10, 10, 4, 4)


def main():
    cases = json.loads(Path(__file__).with_name("battle_cases.json").read_text())
    nodes = {}
    for path in Path("resource/pipeline").glob("*.json"):
        nodes.update(json.loads(path.read_text(encoding="utf-8-sig")))
    leaves = {
        "Live.StopRequested", "Battle.JointDefense", "Battle.InProgress", "Battle.LeaderActive",
        "Battle.MultiReadyWaiting", "Rest.Active", "Battle.LaterRound", "Observe.Snapshot",
        "Bounty.Screen", "Supply.Screen", "Tactic.Screen", "Result.EndPanel", "Result.HomeButton",
        "Recovery.Notice", "Screen.MatchInfoPanel", "Screen.MatchInfoCross", "Screen.EnemyPanel",
        "Screen.EnemyPreviewButton", "Rest.Text", "Withdraw.Icon", "HandSale.Button",
    }
    for name in leaves:
        nodes[name].update(recognition="Custom", custom_recognition="Signals", custom_recognition_param=name)
    for name, node in nodes.items():
        if node.get("on_error") == ["Battle.WaitExpired"]:
            node.update(timeout=200, rate_limit=20, pre_delay=0, post_delay=0)

    controller = Replay(np.zeros((720, 1280, 3), dtype=np.uint8))
    controller.set_screenshot_use_raw_size(True)
    assert controller.post_connection().wait().succeeded
    resource = Resource()
    signals = Signals()
    signals.controller = controller
    resource.register_custom_recognition("Signals", signals)
    nodes["Replay.Probe"] = {"next": ["Screen.BossRight", "Replay.Miss"], "post_delay": 0}
    nodes["Replay.Miss"] = {"post_delay": 0}
    assert resource.post_image(Path("resource/image").resolve()).wait().succeeded
    with TemporaryDirectory() as folder:
        path = Path(folder) / "battle.json"
        path.write_text(json.dumps(nodes), encoding="utf-8")
        assert resource.post_pipeline(path).wait().succeeded
    tasker = Tasker()
    assert tasker.bind(resource, controller)
    for visible, expected in cases:
        controller.visible = set(visible)
        controller.clicks = []
        controller.image.fill(0)
        if "Multi.Spectating" in visible:
            controller.image[598:634, 482:797] = (200, 200, 0)
        job = tasker.post_task("Battle.WaitBattle").wait()
        steps = job.get().nodes
        names = [step.name for step in steps if step.name]
        assert names == ["Battle.WaitBattle", *expected], (visible, names)
        assert len(controller.clicks) == expected.count("Scene.CloseMatchInfo"), controller.clicks
        if expected[-1].startswith("Scene."):
            assert job.succeeded and list(recognition_data(steps[-1].recognition)) == [
                {"snapshot": {"screen": "fixture"}}
            ], names
    print(f"{len(cases)} battle node cases passed")
    for sample in ("normal", "shopExpanded", "drag", "drag2"):
        with Image.open(f"samples/boss-right/{sample}.png") as image:
            controller.image = np.asarray(image.convert("RGB"))[:, :, ::-1].copy()
        job = tasker.post_task("Replay.Probe").wait()
        step = job.get().nodes[-1]
        assert job.succeeded and step.name == "Screen.BossRight", sample
        expected_xy = [737, 306] if sample == "shopExpanded" else [796, 390]
        assert list(step.recognition.best_result.box[:2]) == expected_xy, sample
    controller.image.fill(0)
    job = tasker.post_task("Replay.Probe").wait()
    assert job.succeeded and job.get().nodes[-1].name == "Replay.Miss"
    print("5 template cases passed")


if __name__ == "__main__":
    main()
