"""Replay screenshots with the live recognizers and a device-free Maa context."""

import argparse
import json
from collections import defaultdict
from pathlib import Path
from time import perf_counter

import numpy as np
from maa.custom_recognition import CustomRecognition
from PIL import Image

from harness.catalog import NEWSIM_DATA_DIR
from harness.config import settings
from harness.screen.capture import session
from harness.screen.device.hud import load_slots
from harness.screen.native import Frame, OfflineController
from harness.screen.read import Reader
from harness.screen.recognition.shop_memory import PaidShop
from harness.screen.session import run, task_recognition
from harness.screen.vision import recognize


def cases(source):
    if source.suffix != ".jsonl":
        yield {"image": source.name}
        return
    for line in source.read_text(encoding="utf-8").splitlines():
        if line.strip():
            yield json.loads(line)


def load_image(path, *, shop=False):
    with Image.open(path) as image:
        pixels = np.asarray(image.convert("RGB"))[:, :, ::-1].copy()
    if shop and pixels.shape == (310, 1280, 3):
        # Archived shop strips start at y=410. Only run the card row reader.
        return np.pad(pixels, ((410, 0), (0, 0), (0, 0)))
    if pixels.shape != (720, 1280, 3):
        raise ValueError(f"{path}: unexpected image dimensions {pixels.shape}")
    return pixels


def differences(expected, actual, path="$", *, exact=False):
    """Subset labels for objects, strict length/order for arrays. Null must be present."""
    if isinstance(expected, dict) and isinstance(actual, dict):
        for key, value in expected.items():
            if key not in actual:
                yield f"{path}.{key}: missing"
            else:
                yield from differences(value, actual[key], f"{path}.{key}", exact=exact)
        if exact:
            for key in actual.keys() - expected.keys():
                yield f"{path}.{key}: unexpected"
    elif isinstance(expected, list) and isinstance(actual, list):
        if len(actual) != len(expected):
            yield f"{path}: expected {len(expected)} entries, got {len(actual)}"
        for i, (a, b) in enumerate(zip(expected, actual)):
            yield from differences(a, b, f"{path}[{i}]", exact=exact)
    elif type(expected) is not type(actual) or expected != actual:
        yield f"{path}: expected {str(expected)[:100]}, got {str(actual)[:100]}"


def latency(values):
    p50, p95 = np.percentile(values, [50, 95])
    return dict(n=len(values), p50=round(float(p50), 2), p95=round(float(p95), 2))


def read_frame(context, reader, image, case, previous, paid_shop, *, reuse, roster):
    profile = case.get("profile", "screen")
    if profile == "shop":
        frame = Frame(context, image)
        mode = reader.mode_records[case["mode"]]
        slots = reader.read_shop_row(frame, mode, case["level"], case["rewardPhase"])
        if slots is None and not getattr(frame, "shop_in_motion", False):
            raise ValueError("No calibrated slots for this mode and level")
        return dict(route="motion" if slots is None else "shop", slots=slots, shopEvidence=frame.shop_evidence)

    guarded = profile in ("prep", "refresh", "paid")
    if guarded and not Frame(context, image).hit("Scene.RackVisible"):
        return dict(route="no_rack", state=None)
    frame = Frame(context, image, rack_visible=guarded and reuse)
    update = None
    if profile in ("refresh", "reward"):
        update = previous, reader.mode_records[case["mode"]]
    observation = recognize(reader, frame, shop_update=update, paid_shop=paid_shop,
                            reward=profile == "reward", include_roster=roster)
    result = dict(route=observation.route, state=observation.state)
    if roster:
        result["roster"] = observation.roster
    if observation.shop_evidence is not None:
        result["shopEvidence"] = observation.shop_evidence
    return result


def make_reader(case, slots):
    reader = Reader(settings("paths").newsim_engine / NEWSIM_DATA_DIR, slots)
    reader.save_board_samples = False
    reader.mode_id_hint = case.get("mode")
    reader.stage_hint = case.get("stage")
    reader.band_id_hint = case.get("band")
    reader.shop_level_hint = case.get("level")
    reader.visi_disabled_hint = case.get("visiDisabled", False)
    reader.reward_kind_hint = case.get("rewardKind")
    if reader.mode_id_hint and reader.mode_id_hint not in reader.mode_records:
        raise ValueError(f"Unknown mode {reader.mode_id_hint!r}")
    return reader


def replay_case(context, args, slots, case, totals):
    root = args.source.parent
    unknown = case.keys() - {"profile", "image", "mode", "stage", "band", "level", "visiDisabled",
                             "rewardKind", "rewardPhase", "expect", "previous", "paidImage"}
    if unknown:
        raise ValueError(f"Unknown manifest fields: {sorted(unknown)}")
    profile = case.get("profile", "screen")
    if profile not in ("screen", "prep", "refresh", "paid", "reward", "shop"):
        raise ValueError(f"Unknown profile {profile!r}")
    image = load_image(root / case["image"], shop=profile == "shop")
    previous = case.get("previous")
    if isinstance(previous, str):
        previous = json.loads((root / previous).read_text(encoding="utf-8"))
    if profile in ("refresh", "reward", "paid") and not previous:
        raise ValueError(f"{profile} requires previous ScreenState")
    prior_image = load_image(root / case["paidImage"]) if profile == "paid" else None
    if profile == "shop" and type(case.get("rewardPhase")) is not bool:
        raise ValueError("Shop strips require an explicit boolean rewardPhase")
    expected = case.get("expect", {})
    if not isinstance(expected, dict):
        raise ValueError("expect must be a JSON object")
    if "expect" in case and not expected:
        raise ValueError("Omit expect for an unlabeled frame")
    variants = ["current"]
    if args.compare and profile in ("prep", "refresh", "paid"):
        variants.append("withoutReuse")
    timings = defaultdict(list)
    errors = set()
    first = None
    for iteration in range(-args.warmup, args.repeat):
        # Alternate order and isolate all frame, fusion and identity caches.
        outputs = {}
        for variant in variants[::(-1 if iteration % 2 else 1)]:
            reader = make_reader(case, slots)
            paid = None
            if prior_image is not None:
                paid = PaidShop.capture(reader, 0, previous, prior_image)
                if paid is None:
                    raise ValueError("Invalid previous paid shop")
            start = perf_counter()
            output = read_frame(context, reader, image, case, previous, paid,
                                reuse=variant == "current", roster=args.roster)
            ms = (perf_counter() - start) * 1000
            if iteration >= 0:
                timings[variant].append(ms)
                totals[f"{profile}.{output['route']}.{variant}"].append(ms)
                outputs[variant] = json.loads(json.dumps(output, ensure_ascii=False, allow_nan=False))
        if iteration < 0:
            continue
        current = outputs["current"]
        errors.update(differences(expected, current))
        if current["route"] in ("no_rack", "motion", "wait_phase", "wait_reward") and "route" not in expected:
            errors.add(f"Unexpected incomplete observation: {current['route']}")
        if first is None:
            first = current
        else:
            errors.update(differences(first, current, "repeat", exact=True))
        if "withoutReuse" in outputs:
            errors.update(differences(outputs["withoutReuse"], current, "comparison", exact=True))
    times = {key: latency(values) for key, values in timings.items()}
    return dict(image=case["image"], profile=profile, labeled=bool(expected), result=first,
                errors=sorted(errors), ms=times)


def replay(context, args):
    records = []
    totals = defaultdict(list)
    slots = load_slots()
    for index, case in enumerate(cases(args.source), 1):
        try:
            record = replay_case(context, args, slots, case, totals)
        except Exception as error:
            raise ValueError(f"{args.source} case {index}: {error}") from error
        records.append(record)
        print(f"{index} {record['image']} {record['result']['route']} {record['ms']} errors={len(record['errors'])}")
        for error in record["errors"][:10]:
            print(f"  {error}")
    if not records:
        raise ValueError("Empty replay manifest")
    return dict(cases=records, ms={key: latency(values) for key, values in totals.items()},
                labeled=sum(c["labeled"] for c in records), failed=sum(bool(c["errors"]) for c in records))


class Replay(CustomRecognition):
    def __init__(self, args):
        super().__init__()
        self.args = args
        self.error = self.report = None

    def analyze(self, context, argv):
        try:
            self.report = replay(context, self.args)
        except Exception as error:
            self.error = error
        return (0, 0, 1, 1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="1280x720 screenshot or JSONL manifest")
    parser.add_argument("--report", type=Path, help="write results, field differences and timings as JSON")
    parser.add_argument("--compare", action="store_true", help="also run guarded frames without HUD reuse")
    parser.add_argument("--roster", action="store_true", help="include board, hand and equipment evidence")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--warmup", type=int, default=0, help="unmeasured iterations per image")
    args = parser.parse_args()
    if args.repeat < 1 or args.warmup < 0:
        parser.error("repeat must be positive and warmup nonnegative")
    pad = OfflineController(np.zeros((720, 1280, 3), np.uint8))
    pad.set_screenshot_use_raw_size(True)
    pad.post_connection().wait()
    tasker = session(controller=pad, log_dir=Path("debug/vision-replay").resolve()).tasker
    probe = Replay(args)
    with task_recognition(tasker, "ArkReadScreen", probe):
        job = run(tasker, "ReadScreen")
    if probe.error:
        raise probe.error
    if not job.finished("Screen.Read") or not probe.report:
        raise RuntimeError(job.names)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(probe.report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in probe.report.items() if k != "cases"}))
    return int(bool(probe.report["failed"]))


if __name__ == "__main__":
    raise SystemExit(main())
