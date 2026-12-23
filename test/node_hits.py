"""Check which Pipeline nodes hit on each test set screenshot. No device.

Cases live in test/recognition/test_*.json, screenshots in the test/ArkHarnessTestset submodule. Every node named
anywhere in a file is checked on every image of that file, so a node missing from "hits" must not hit.
"""
import argparse
import json
import sys
from pathlib import Path

import numpy as np
from maa.custom_recognition import CustomRecognition
from maa.resource import Resource
from maa.tasker import Tasker
from PIL import Image

from harness.paths import ASSETS
from harness.screen.native import OfflineController

TEST = Path(__file__).resolve().parent
TESTSET = TEST / "ArkHarnessTestset"
OVERLAYS = {"ADB": (), "Win32": ("resource_pc",), "macOS": ("resource_macos",)}
FETCH = "git submodule update --init --checkout test/ArkHarnessTestset"
OCR = ASSETS / "resource/model/ocr"


class Probe(CustomRecognition):
    """Evaluate nodes on the current frame inside one task. Nothing is clicked."""
    nodes, results, error = (), {}, None

    def analyze(self, context, argv):
        try:
            self.results = {}
            for name in self.nodes:
                if context.get_node_data(name) is None:
                    raise ValueError(f"unknown node {name}")
                detail = context.run_recognition(name, argv.image)
                self.results[name] = list(detail.box) if detail is not None and detail.hit else None
        except Exception as error:  # Exceptions do not cross the native callback.
            self.error = error
        return (0, 0, 1, 1)


def load(controller_name):
    resource, probe = Resource(), Probe()
    assert resource.post_ocr_model(OCR).wait().succeeded, OCR
    for name in ("resource", *OVERLAYS[controller_name]):
        if (images := ASSETS / name / "image").is_dir():
            assert resource.post_image(images).wait().succeeded, images
        assert resource.post_pipeline(ASSETS / name / "pipeline").wait().succeeded, name
    resource.register_custom_recognition("Probe", probe)
    controller = OfflineController(np.zeros((720, 1280, 3), np.uint8))
    controller.set_screenshot_use_raw_size(True)
    assert controller.post_connection().wait().succeeded
    tasker = Tasker()
    assert tasker.bind(resource, controller)
    return tasker, controller, probe


def inside(box, area):
    return (box[0] >= area[0] and box[1] >= area[1]
            and box[0] + box[2] <= area[0] + area[2] and box[1] + box[3] <= area[1] + area[3])


def check(runtime, image, nodes, hits):
    tasker, controller, probe = runtime
    with Image.open(image) as source:
        controller.image = np.asarray(source.convert("RGB"))[:, :, ::-1].copy()
    if controller.image.shape != (720, 1280, 3):
        return [f"expected 1280 x 720, got {controller.image.shape}"]
    probe.nodes, probe.results, probe.error = nodes, {}, None
    job = tasker.post_task("Replay.Probe", {"Replay.Probe": {
        "recognition": "Custom", "custom_recognition": "Probe", "pre_delay": 0, "post_delay": 0}}).wait()
    if probe.error:
        return [str(probe.error)]
    if not job.succeeded or set(probe.results) != set(nodes):
        return ["the probe task did not run"]
    problems = []
    for name, box in probe.results.items():
        if name not in hits:
            if box:
                problems.append(f"{name} must not hit, got {box}")
        elif not box:
            problems.append(f"{name} did not hit")
        elif hits[name] and not inside(box, hits[name]):
            problems.append(f"{name} box {box} is outside {hits[name]}")
    return problems


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("files", nargs="*", type=Path, help="Case files (default: all)")
    parser.add_argument("--require", action="store_true", help="Fail instead of skipping when the test set or OCR model is missing")
    args = parser.parse_args()
    if not any(TESTSET.glob("*/*/*/*.png")):
        print(f"skip: test set not checked out ({FETCH})")
        return int(args.require)
    # Without the model every OCR node reports a miss, which reads like a recognition bug.
    if not all((OCR / name).is_file() for name in ("det.onnx", "rec.onnx", "keys.txt")):
        print("skip: OCR model missing (python tools/fetch_ocr.py)")
        return int(args.require)
    runtimes, count, failures = {}, 0, []
    for path in args.files or sorted((TEST / "recognition").glob("test_*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        config = data["configs"]
        cases = [(case["image"], {hit["node"]: hit.get("box") for hit in
                                  (h if isinstance(h, dict) else {"node": h} for h in case["hits"])})
                 for case in data["cases"]]
        nodes = sorted({name for _, hits in cases for name in hits})
        assert nodes, f"{path.name} names no node"
        name = config["controller"]
        runtime = runtimes.get(name) or runtimes.setdefault(name, load(name))
        for image, hits in cases:
            count += 1
            source = TESTSET / name / config["resource"] / config["imageRoot"] / image
            problems = check(runtime, source, nodes, hits) if source.is_file() else ["missing screenshot"]
            failures += [f"{path.name} {image}: {problem}" for problem in problems]
    print(*failures, f"{count} screenshots, {len(failures)} problems", sep="\n")
    return int(bool(failures) or not count)


if __name__ == "__main__":
    sys.exit(main())
