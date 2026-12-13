"""Extract the first 10-core / 16-addon multiplayer briefing from a local 16:9 video."""

import argparse
import json
import subprocess
from collections import Counter
from pathlib import Path

import numpy as np
from maa.custom_recognition import CustomRecognition

from ...screen.capture import session
from ...screen.native import Frame, MIN_NAME_SCORE, OfflineController, completed_data
from ...screen.read import CATALOG, clean
from ...screen.session import run, task_recognition


WIDTH, HEIGHT = 1280, 720
ROWS = (("core", 217, 10), ("addon", 406, 10), ("addon", 536, 6))
MIN_VOTES = 2
MAX_SAMPLES = 12


class VideoBriefing(CustomRecognition):
    def __init__(self, reader):
        super().__init__()
        self.bonds = reader.bonds
        self.bosses = reader.bosses

    def analyze(self, context, argv):
        frame = Frame(context, argv.image)
        if not frame.hit("VideoBriefing.CoreHeading") or not frame.hit("VideoBriefing.AddonHeading"):
            return None
        observed = []
        for section, icon_y, slot_count in ROWS:
            labels = frame.rows("Screen.FullText", roi=[78, icon_y + 34, 785, 31])
            for index in range(slot_count):
                x = round(117 + 77.4 * index)
                names = {clean(row.text) for row in labels if row.score >= MIN_NAME_SCORE
                         and abs(row.box[0] + row.box[2] / 2 - x) < 30}
                ids = {key for name in names for key, data in self.bonds.get(name, ())
                       if data.get("isCore") == (section == "core")}
                roi = [x - 22, icon_y - 22, 44, 44]
                enabled = frame.hit("Screen.EnabledBond", roi=roi, count=350)
                disabled = frame.hit("VideoBriefing.DisabledBond", roi=roi)
                observed.append([next(iter(ids)), disabled] if len(ids) == 1 and enabled != disabled else None)
        if sum(value is not None for value in observed) < 18:
            return None  # Headers can still be visible with the rows scrolled away.
        boss_ids = {key for row in frame.rows("Screen.FullText", roi=[994, 328, 198, 35])
                    if row.score >= MIN_NAME_SCORE
                    for key, data in self.bosses.get(clean(row.text), ()) if data.get("hidden") is False}
        return self.AnalyzeResult((0, 0, 1, 1), {
            "bonds": observed, "bossId": next(iter(boss_ids)) if len(boss_ids) == 1 else None,
        })


def sample_frame(video: Path, seconds: int) -> np.ndarray | None:
    command = [
        "ffmpeg", "-nostdin", "-v", "error", "-ss", str(seconds), "-i", str(video), "-map", "0:v:0",
        "-frames:v", "1", "-vf", f"scale={WIDTH}:{HEIGHT}", "-pix_fmt", "bgr24", "-f", "rawvideo", "pipe:1",
    ]
    result = subprocess.run(command, check=True, capture_output=True)
    if not result.stdout:
        return None
    return np.frombuffer(result.stdout, dtype=np.uint8).reshape(HEIGHT, WIDTH, 3)


def consensus(counts: Counter):
    if len(counts) != 1:
        return None
    value, count = counts.most_common(1)[0]
    return value if count >= MIN_VOTES else None


def extract(video: Path, start: int, stop: int, step: int, log_dir: Path) -> dict:
    controller = OfflineController(np.zeros((HEIGHT, WIDTH, 3), dtype=np.uint8))
    if not controller.set_screenshot_use_raw_size(True) or not controller.post_connection().wait().succeeded:
        raise RuntimeError("Could not initialize the video frame controller")
    dev = session(controller=controller, catalog=CATALOG, log_dir=log_dir)
    slots = [Counter() for _, _, count in ROWS for _ in range(count)]
    bosses = Counter()
    timestamps = []
    with task_recognition(dev.tasker, "ArkVideoBriefing", VideoBriefing(dev.reader)):
        for timestamp in range(start, stop, step):
            image = sample_frame(video, timestamp)
            if image is None:
                break
            controller.image = image
            job = run(dev.tasker, "VideoBriefing.Read")
            detail = completed_data(job.nodes, "VideoBriefing.Detect")
            if detail is None:
                if timestamps and timestamp - timestamps[-1] >= 3 * step:
                    break
                continue
            timestamps.append(timestamp)
            for votes, observation in zip(slots, detail["bonds"], strict=True):
                if observation is not None:
                    votes[tuple(observation)] += 1
            if detail["bossId"]:
                bosses[detail["bossId"]] += 1
            if len(timestamps) == MAX_SAMPLES or all(consensus(votes) is not None for votes in slots):
                break
    resolved = [consensus(votes) for votes in slots]
    ids = {value[0] for value in resolved if value is not None}
    unknown = [index for index, value in enumerate(resolved) if value is None]
    disabled = None
    if len(ids) == len(slots):
        disabled = [value[0] for value in resolved if value[1]]
    return {
        "source": video.name, "scene": "multiplayerBriefing", "sampleTimesSeconds": timestamps,
        "match": {"disabledBonds": disabled, "bossId": consensus(bosses)},
        "unresolvedSlots": unknown, "duplicateIds": len(ids) != len(slots) - len(unknown),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path)
    parser.add_argument("--start", type=int, default=0)
    parser.add_argument("--stop", type=int, default=180)
    parser.add_argument("--step", type=int, default=2)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.step < 1 or not 0 <= args.start < args.stop:
        parser.error("Require 0 <= start < stop and step >= 1")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    try:
        result = extract(args.video, args.start, args.stop, args.step, Path("debug/ups_replay/mfw"))
    except (OSError, RuntimeError, subprocess.CalledProcessError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    if not result["sampleTimesSeconds"]:
        parser.exit(1, "No multiplayer briefing found in the sampled interval\n")
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(args.out)


if __name__ == "__main__":
    main()
