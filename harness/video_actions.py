"""Find preparation actions in a local 16:9 replay and export reviewed labels."""

import argparse
import hashlib
import json
import math
import os
import subprocess
from collections import Counter
from pathlib import Path

import numpy as np
from maa.custom_recognition import CustomRecognition

from .screen.capture import session
from .screen.native import Frame, OfflineController, completed_data
from .screen.read import CATALOG, clean, read_json, screen_integer
from .screen.session import run, task_recognition
from .video_briefing import sample_frame
from .video_observation import COLUMNS, observation_coverage, read_identity, read_round, read_shop_observation, same_visible_shop


FPS = 10
WIDTH, HEIGHT = 640, 360
REFERENCE_ROI = (1178, 667, 1230, 685)
KINDS = ("buy", "refresh", "upgrade")


def crop(image, x1, y1, x2, y2):
    return image[y1 // 2:y2 // 2, x1 // 2:x2 // 2]


def runs(mask, max_gap=1):
    points = np.flatnonzero(mask)
    return [group for group in np.split(points, np.flatnonzero(np.diff(points) > max_gap) + 1)
            if group.size]


class ReplayOCR(CustomRecognition):
    def __init__(self, reader):
        super().__init__()
        self.reader = reader
        self.labels = {}
        for kind, items in reader.shop_base_names.items():
            for name, rows in items.items():
                self.labels.setdefault(name, []).extend((kind, key) for key, _ in rows)
        self.roi = None
        self.empty_column = None
        self.payment_column = None
        self.observe_shop = False
        self.origin_hint = None

    def analyze(self, context, argv):
        frame = Frame(context, argv.image)
        if self.observe_shop:
            return self.AnalyzeResult((0, 0, 1, 1), read_shop_observation(frame, self.labels, self.origin_hint))
        if self.empty_column is not None:
            x = COLUMNS[self.empty_column]
            empty = (frame.hit("VideoActions.NormalShop") and
                     frame.hit("VideoActions.EmptySlot", roi=[x - 75, 568, 139, 105]))
            return self.AnalyzeResult((0, 0, 1, 1), {"empty": empty})
        if self.payment_column is not None:
            x = COLUMNS[self.payment_column]
            reward = frame.hit("VideoActions.RewardShop")
            price_options = {} if reward else {"color_filter": "OCR.GoldText"}
            return self.AnalyzeResult((0, 0, 1, 1), {
                "funds": screen_integer(frame, "Screen.Funds", roi=[1187, 535, 34, 23]),
                "price": screen_integer(frame, "Screen.ShopCardPrice", roi=[x + 11, 536, 25, 23], **price_options),
                "confirmation": frame.hit("Shop.ConfirmBuyText", roi=[x - 72, 648, 131, 48]),
                "rewardShop": reward,
            })
        roi = self.roi
        if roi is None:
            if not frame.hit("VideoActions.ShopOpen"):
                return None
            return self.AnalyzeResult((0, 0, 1, 1), {
                "shop": True, "stageId": frame.stage_id(), "modeId": self.reader.read_mode(frame).get("modeId"),
            })
        return self.AnalyzeResult((0, 0, 1, 1), {
            **read_identity(frame, self.labels, roi), "round": read_round(frame),
            "normalShop": frame.hit("VideoActions.NormalShop"),
        })


def observe(dev, image):
    dev.controller.image = image
    result = run(dev.tasker, "VideoActions.Read")
    if not result.succeeded:
        raise RuntimeError("MaaFramework could not read the replay frame")
    return completed_data(result.nodes, "VideoActions.Observe")


def frame_features(image):
    r, g, b = crop(image, 1136, 90, 1250, 120).astype(np.int16).transpose(2, 0, 1)
    ready = ((r > 145) & (g < 90) & (b > g + 15) & (r > g + 80)).mean()
    cards = [crop(image, x - 48, 565, x + 48, 696)[::4, ::4].reshape(-1, 3) for x in COLUMNS]
    return ready, np.asarray(cards)


def decode_features(video, start, stop, dev, shop_reference):
    command = ["ffmpeg", "-nostdin", "-v", "error", "-ss", str(start), "-i", str(video), "-an"]
    if stop is not None:
        command += ["-t", str(stop - start)]
    command += ["-vf", f"fps={FPS}:start_time=0,scale={WIDTH}:{HEIGHT}",
                "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"]
    ref = None
    ref_time = None
    reference = None
    stats, cards, patches = [], [], []
    with subprocess.Popen(command, stdout=subprocess.PIPE) as process:
        try:
            for index, data in enumerate(iter(lambda: process.stdout.read(WIDTH * HEIGHT * 3), b"")):
                if len(data) != WIDTH * HEIGHT * 3:
                    raise RuntimeError("FFmpeg returned an incomplete replay frame")
                image = np.frombuffer(data, dtype=np.uint8).reshape(HEIGHT, WIDTH, 3)
                ready, sprites = frame_features(image)
                rgb_patch = crop(image, *REFERENCE_ROI).mean(axis=2)
                stats.append(ready)
                cards.append(sprites)
                patches.append(rgb_patch)
                timestamp = start + index / FPS
                if ref is not None:
                    continue
                if shop_reference is not None:
                    if timestamp >= shop_reference:
                        frame = sample_frame(video, timestamp)
                        observation = observe(dev, frame) if frame is not None else None
                        if not observation:
                            raise ValueError("The shop reference frame must show the expanded shop")
                        ref, ref_time = rgb_patch, timestamp
                        reference = observation
                elif index % FPS == 0 and ready > .30 and (sprites.mean(axis=(1, 2)) > 103).sum() >= 3:
                    # Only OCR a plausible preparation frame when seeking the shop reference.
                    frame = sample_frame(video, timestamp)
                    observation = observe(dev, frame) if frame is not None else None
                    if observation:
                        ref, ref_time = rgb_patch, timestamp
                        reference = observation
            if process.wait() != 0:
                raise RuntimeError("FFmpeg could not decode the replay")
        finally:
            if process.poll() is None:
                process.terminate()
    if ref is None or not stats:
        raise RuntimeError("No open shop reference found. Pass --shop-reference with a visible expanded shop time.")
    distances = np.abs(np.asarray(patches) - ref).mean(axis=(1, 2))
    return np.asarray(stats), np.asarray(cards, dtype=np.int16), distances, ref_time, reference


def shop_candidates(cards, shop, add):
    channels = cards.mean(axis=2)
    brightness = channels.mean(axis=2)
    red, green, blue = channels.transpose(2, 0, 1)
    cyan = (brightness > 66) & (green - red > 42) & (blue - red > 38) & shop[:, None]
    sold = (brightness < 62) & (blue - red > 13) & (green - red < 14) & shop[:, None]
    active = (brightness > 75) & (green - red < 35) & shop[:, None]
    left = np.where(np.any(brightness > 102, axis=1), np.argmax(brightness > 102, axis=1), -1)
    for col in range(1, len(COLUMNS)):
        for group in runs(cyan[:, col], 2):
            begin, end = int(group[0]), int(group[-1])
            before = np.flatnonzero(active[max(0, begin - 25):begin, col])
            if before.size == 0:
                continue
            previous = max(0, begin - 25) + int(before[-1])
            window = sold[end + 1:end + 7, col]
            later = np.flatnonzero(window[:-1] & window[1:])
            after = end + 1 + int(later[0]) if later.size else end + 2
            origin = left[previous]
            if (after + 1 >= len(shop) or not 0 <= origin < col or left[after] != origin
                    or not np.all(shop[previous:after + 2])):
                continue
            rivals = cyan[begin:after + 2].copy()
            rivals[:, col] = False
            if np.any(rivals):
                continue
            # Balance fallback needs a short, isolated interaction with a visible change in the selected slot.
            changed = np.abs(cards[after] - cards[previous]).mean(axis=(1, 2)) > 22
            balance_candidate = bool(changed[col] and after - begin <= 8)
            requires_reward = np.count_nonzero(changed[origin + 1:]) > 1
            if later.size or balance_candidate:
                retry = after + 1
                if later.size:
                    for i in range(after + 2, min(after + 5, len(shop))):
                        if not sold[i, col] or left[i] != origin or np.any(cyan[i]):
                            break
                        retry = i
                add("buy", after, previous, end, after + 1, "selected_shop_slot", column=col,
                    screenSlot=int(col - origin - 1), emptyCandidate=bool(later.size),
                    balanceCandidate=balance_candidate, requiresReward=bool(requires_reward), empty_retry=retry,
                    shopOrigin=int(origin))

    change = np.abs(cards[8:] - cards[:-8]).mean(axis=(2, 3))
    stable = np.abs(cards[3:] - cards[:-3]).mean(axis=(2, 3)) < 15
    center = np.arange(7, len(shop) - 7)
    pre, post = center - 4, center + 4
    fixed = shop[pre - 3] & shop[pre] & shop[post] & shop[post + 3] & (left[pre] == left[post]) & (left[pre] >= 0)
    changed = (fixed[:, None] & (change[pre] > 23) & stable[pre - 3] & stable[post]
               & (active[pre] | sold[pre]) & active[post]
               & (np.arange(len(COLUMNS)) > left[pre, None]))
    changed &= changed.sum(axis=1, keepdims=True) >= 2
    # Spending the remaining funds dims other cards without replacing their artwork.
    frame_indices, columns = np.nonzero(changed)
    if frame_indices.size:
        before_cards = cards[pre[frame_indices], columns].reshape(frame_indices.size, -1).astype(np.float32)
        after_cards = cards[post[frame_indices], columns].reshape(frame_indices.size, -1).astype(np.float32)
        for patterns in (before_cards, after_cards):
            patterns -= patterns.mean(axis=1, keepdims=True)
            patterns /= np.maximum(np.linalg.norm(patterns, axis=1, keepdims=True), 1)
        changed[frame_indices, columns] = (before_cards * after_cards).sum(axis=1) < .90
    score = (change[pre] * changed).sum(axis=1) * (changed.sum(axis=1) >= 2)
    for group in runs(score > 0, FPS):
        i = int(center[group[np.argmax(score[group])]])
        add("refresh", i, i - 4, i, i + 5, "multiple_visible_offers_changed", shopOrigin=int(left[i - 4]))

    center = np.arange(3, len(shop) - 6)
    moved = (shop[center - 3] & shop[center - 1] & shop[center + 3] & shop[center + 6]
             & (left[center - 3] == left[center - 1]) & (left[center + 3] == left[center + 6])
             & (left[center - 1] > left[center + 3]) & (left[center + 3] >= 0))
    # The purple upgrade card flashes pink-white on completion, including same-width upgrades.
    upgrade_card = np.clip(left, 0, len(COLUMNS) - 1)
    i = np.arange(len(shop))
    special = (red[i, upgrade_card] - green[i, upgrade_card]) > 18
    saturated = (blue[i, upgrade_card] - green[i, upgrade_card]) > 14
    flash = shop & (left >= 0) & special & saturated & (brightness[i, upgrade_card] > 210)
    rough = flash.copy()
    rough[center[moved]] = True
    for group in runs(rough, 8):
        begin = int(group[0])
        end = int(group[-1])
        if end - begin > FPS:
            continue
        before = max(0, begin - 5)
        while before < begin - 1 and not shop[before]:
            before += 1
        add("upgrade", begin, before, begin, min(end + 7, len(shop) - 1),
            "shop_level_card_shift_or_flash", shopOrigin=int(left[before]))


def detect(stats, cards, distances, start):
    if len(stats) < 16:
        return []
    candidates = []

    def add(action, time, before, during, after, cue, *, empty_retry=None, **extra):
        stamp = lambda i: round(start + int(i) / FPS, 3)
        if empty_retry is not None:
            extra["emptyRetrySeconds"] = stamp(empty_retry)
        candidates.append({"action": action, "timeSeconds": stamp(time),
                           "beforeSeconds": stamp(before), "duringSeconds": stamp(during),
                           "afterSeconds": stamp(after), "candidateCue": cue, **extra})

    shop = (distances < 22) & (stats > .22)
    shop_candidates(cards, shop, add)
    candidates.sort(key=lambda row: (row["timeSeconds"], KINDS.index(row["action"])))
    return candidates


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def purchase_evidence(dev, ocr, video, row):
    if row["emptyCandidate"]:
        ocr.empty_column = row["column"]
        try:
            for timestamp in dict.fromkeys((row["afterSeconds"], row["emptyRetrySeconds"])):
                frame = sample_frame(video, timestamp)
                if frame is not None and (observe(dev, frame) or {}).get("empty"):
                    return {"emptySlotSeconds": timestamp, "afterSeconds": timestamp}
        finally:
            ocr.empty_column = None
    if not row["balanceCandidate"] or not row["suggestion"].get("id"):
        return None
    times = (row["beforeSeconds"], row["duringSeconds"], row["timeSeconds"], row["afterSeconds"])
    ocr.payment_column = row["column"]
    try:
        reads = []
        for timestamp in times:
            frame = sample_frame(video, timestamp)
            reads.append((observe(dev, frame) or {}) if frame is not None else {})
    finally:
        ocr.payment_column = None
    before, selected, paid, settled = reads
    price, initial, remaining = before.get("price"), before.get("funds"), paid.get("funds")
    reward_opened = all(view.get("rewardShop") and view.get("price") == 0 for view in (paid, settled))
    if (type(price) is int and price > 0 and type(initial) is int and type(remaining) is int
            and initial == selected.get("funds") and remaining == settled.get("funds")
            and price == selected.get("price") and (not row["requiresReward"] or reward_opened)
            and selected.get("confirmation") is True and not paid.get("confirmation") and not settled.get("confirmation")
            and initial - remaining == price):
        return {"balanceEvidence": {"price": price, "fundsBefore": initial, "fundsAfter": remaining,
                                    "seconds": row["afterSeconds"], "rewardOpened": reward_opened}}
    return None


def pre_action_observation(dev, ocr, video, row, image, earliest):
    before = row["beforeSeconds"]
    if image is None or before >= row["duringSeconds"]:
        return None
    ocr.observe_shop = True
    ocr.origin_hint = row["shopOrigin"]
    try:
        initial = observe(dev, image)
        if initial is None:
            return None
        current = {"seconds": before, **initial, "coverage": observation_coverage(initial)}
        if current["coverage"]["shopContextComplete"]:
            return current
        for offset in (.1, .2):
            timestamp = round(before - offset, 3)
            if timestamp < earliest:
                break
            earlier = sample_frame(video, timestamp)
            if earlier is None:
                continue
            value = observe(dev, earlier)
            if value is None or not same_visible_shop(initial, value):
                continue
            coverage = observation_coverage(value)
            if len(coverage["missing"]) < len(current["coverage"]["missing"]):
                current = {"seconds": timestamp, **value, "coverage": coverage}
            if coverage["shopContextComplete"]:
                break
        return current
    finally:
        ocr.observe_shop = False


def scan(args):
    video = args.video.resolve(strict=True)
    match_context = {}
    if args.briefing:
        briefing = read_json(args.briefing)
        if briefing["source"] != video.name or briefing["scene"] != "multiplayerBriefing":
            raise ValueError("The briefing must come from the same multiplayer replay")
        match_context = {key: briefing["match"].get(key) for key in ("bossId", "disabledBonds")}
    args.out_dir.mkdir(parents=True, exist_ok=True)
    controller = OfflineController(np.zeros((720, 1280, 3), dtype=np.uint8))
    if not controller.set_screenshot_use_raw_size(True) or not controller.post_connection().wait().succeeded:
        raise RuntimeError("Could not initialize the offline replay controller")
    dev = session(controller=controller, catalog=CATALOG, log_dir=args.out_dir / "mfw")
    ocr = ReplayOCR(dev.reader)
    with task_recognition(dev.tasker, "ArkVideoActions", ocr):
        stats, cards, distances, ref, reference = decode_features(video, args.start, args.stop, dev, args.shop_reference)
        candidates = []
        previous_purchase = args.start
        for row in detect(stats, cards, distances, args.start):
            t = row["beforeSeconds"] if row["action"] == "buy" else row["duringSeconds"]
            if row["action"] == "buy":
                ocr.roi = [COLUMNS[row["column"]] - 79, 662, 143, 46]
            else:
                ocr.roi = [0, 0, 1, 1]
            frame = sample_frame(video, t)
            row["suggestion"] = (observe(dev, frame) or {}) if frame is not None else {}
            if row["action"] == "buy":
                if not row["suggestion"].get("normalShop"):
                    continue
                evidence = purchase_evidence(dev, ocr, video, row)
                if not evidence:
                    continue
                row.update(evidence)
                del row["emptyCandidate"], row["balanceCandidate"], row["requiresReward"], row["emptyRetrySeconds"]
            before = row["beforeSeconds"]
            image = frame if t == before else sample_frame(video, before)
            observation = pre_action_observation(dev, ocr, video, row, image, previous_purchase)
            if observation is not None:
                row["observation"] = observation
            if row["action"] == "buy":
                previous_purchase = row["afterSeconds"]
            row["candidateId"] = len(candidates) + 1
            candidates.append(row)

    match_context.update(stageId=reference["stageId"], modeId=reference["modeId"])
    data = {"source": video.name, "stageId": reference["stageId"], "matchContext": match_context,
            "samplingFps": FPS, "startSeconds": args.start,
            "endSeconds": round(args.start + len(stats) / FPS, 3), "shopReferenceSeconds": ref,
            "candidates": candidates}
    candidate_path = args.out_dir / "candidates.json"
    write_json(candidate_path, data)
    template = Path(__file__).with_name("video_action_review.html").read_text(encoding="utf-8")
    try:
        data["videoPath"] = Path(os.path.relpath(video, args.out_dir.resolve())).as_posix()
    except ValueError:  # On Windows the input and output may be on different drives.
        data["videoPath"] = None
    data["identities"] = ocr.labels
    data["candidateHash"] = hashlib.sha256(candidate_path.read_bytes()).hexdigest()
    safe_data = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    (args.out_dir / "review.html").write_text(template.replace("__REPLAY_DATA__", safe_data), encoding="utf-8")
    print(json.dumps({"candidates": dict(Counter(row["action"] for row in candidates)),
                      "review": str(args.out_dir / "review.html")}, ensure_ascii=False))


def export(args):
    content = args.candidates.read_bytes()
    source = json.loads(content)
    reviewed = json.loads(args.review.read_text(encoding="utf-8"))
    if (reviewed.get("source") != source["source"]
            or reviewed.get("candidateHash") != hashlib.sha256(content).hexdigest()):
        raise ValueError("Review source does not match the candidate replay")
    chess = read_json(CATALOG / "chess.json")
    items = read_json(CATALOG / "items.json")
    candidates = {row["candidateId"]: row for row in source["candidates"]}
    seen = set()
    events = []
    for label in reviewed["approved"]:
        cid = label["candidateId"]
        row = candidates.get(cid)
        if not row or cid in seen:
            raise ValueError(f"Unknown or repeated candidate {cid}")
        seen.add(cid)
        action = row["action"]
        if action not in KINDS:
            raise ValueError(f"Candidate {cid} is outside the supported training actions")
        timestamp, rnd = label["timeSeconds"], label["round"]
        if (type(timestamp) not in (int, float) or not math.isfinite(timestamp)
                or not row["beforeSeconds"] <= timestamp <= row["afterSeconds"]
                or type(rnd) is not int or rnd < 1):
            raise ValueError(f"Candidate {cid} needs a valid time within its evidence and a round")
        event = {"timeSeconds": timestamp, "round": rnd, "action": action}
        if action == "buy":
            name = label["name"]
            key = label["id"]
            if not isinstance(name, str) or not isinstance(key, str):
                raise ValueError(f"Candidate {cid} needs an exact name and catalog ID")
            record = chess.get(key) or items.get(key)
            if not record or record.get("isGolden") or clean(record.get("name") or "") != name:
                raise ValueError(f"Candidate {cid} has a name and catalog ID that do not match")
            slot = label["screenSlot"]
            empty_time = row.get("emptySlotSeconds")
            balance = row.get("balanceEvidence")
            if type(slot) is not int or not 0 <= slot < 6 or slot != row.get("screenSlot"):
                raise ValueError(f"Candidate {cid} needs the same shop slot")
            if isinstance(balance, dict):
                initial, remaining, price = (balance.get(k) for k in ("fundsBefore", "fundsAfter", "price"))
                if (any(type(n) is not int for n in (initial, remaining, price)) or remaining < 0
                        or price <= 0 or initial - remaining != price or key != row["suggestion"].get("id")):
                    raise ValueError(f"Candidate {cid} needs a verified price and matching deduction for that card")
            proof_time = balance.get("seconds") if isinstance(balance, dict) else empty_time
            if (type(proof_time) not in (int, float) or not row["duringSeconds"] < proof_time <= row["afterSeconds"]
                    or timestamp > proof_time):
                raise ValueError(f"Candidate {cid} needs a later empty slot or deduction")
            event.update(name=name, id=key, screenSlot=slot, kind="chess" if key in chess else "item")
        if action == "upgrade":
            level = label["fromLevel"]
            if type(level) is not int or not 1 <= level < 6:
                raise ValueError(f"Candidate {cid} needs the level before upgrading")
            event.update(fromLevel=level, toLevel=level + 1)
        event["evidence"] = {key: row[key] for key in ("beforeSeconds", "duringSeconds", "afterSeconds")}
        if action == "buy":
            event["evidence"].update({"balanceEvidence": balance} if balance else {"emptySlotSeconds": empty_time})
        attach_observation(event, row.get("observation"))
        events.append(event)
    events.sort(key=lambda row: row["timeSeconds"])
    args.out.parent.mkdir(parents=True, exist_ok=True)
    counts = Counter(event["observationStatus"] for event in events)
    write_json(args.out, {"format": "video_shop_demonstrations_v1",
                          "source": source["source"], "stageId": source.get("stageId"),
                          "matchContext": source.get("matchContext", {}),
                          "observationCounts": dict(counts),
                          "sequenceIsComplete": False,
                          "counts": dict(Counter(e["action"] for e in events)), "events": events})
    print(f"{len(events)} reviewed actions -> {args.out}")


def attach_observation(event, observation):
    if observation is None or observation["seconds"] >= event["timeSeconds"]:
        event.update(observation=None, observationStatus="missing")
        return
    own = observation["self"]
    shop = own["shop"]
    conflicts = []
    price = None
    if observation["round"] is not None and observation["round"] != event["round"]:
        conflicts.append("round")
    if event["action"] == "buy" and shop["slots"] is not None:
        index = event["screenSlot"]
        if index >= len(shop["slots"]):
            conflicts.append("shopSlot")
        else:
            target = shop["slots"][index]
            if target is not None and (target["sold"] or target["id"] != event["id"]):
                conflicts.append("card")
            if target is not None:
                price = target["price"]
        deduction = event.get("evidence", {}).get("balanceEvidence")
        if deduction and (price not in (None, deduction["price"])
                          or own["funds"] not in (None, deduction["fundsBefore"])):
            conflicts.append("deduction")
    if event["action"] == "upgrade" and shop["level"] not in (None, event["fromLevel"]):
        conflicts.append("shopLevel")
    if event["action"] in ("refresh", "upgrade"):
        price = shop["refreshPrice" if event["action"] == "refresh" else "upgradePrice"]
    if price is not None and own["funds"] is not None and price > own["funds"]:
        conflicts.append("unaffordable")
    event["observation"] = observation
    event["observationStatus"] = ("conflict" if conflicts else
                                  "shop_complete" if observation["coverage"]["shopContextComplete"] else "partial")
    if conflicts:
        event["observationConflicts"] = conflicts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    read = commands.add_parser("scan")
    read.add_argument("video", type=Path)
    read.add_argument("--out-dir", type=Path, required=True, help="Candidate JSON and local review HTML")
    read.add_argument("--start", type=float, default=0, help="Video time in seconds")
    read.add_argument("--stop", type=float, help="End time in seconds, or end of file")
    read.add_argument("--shop-reference", type=float, help="Time of a visible open shop if auto-calibration fails")
    read.add_argument("--briefing", type=Path, help="Optional briefing JSON from the same replay")
    save = commands.add_parser("export")
    save.add_argument("candidates", type=Path)
    save.add_argument("review", type=Path)
    save.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "scan":
            if (not math.isfinite(args.start) or args.start < 0
                    or (args.stop is not None and (not math.isfinite(args.stop) or args.stop <= args.start))):
                raise ValueError("Require 0 <= start < stop")
            if args.shop_reference is not None and (not math.isfinite(args.shop_reference) or args.shop_reference < args.start
                    or (args.stop is not None and args.shop_reference >= args.stop)):
                raise ValueError("Shop reference time is outside the scan interval")
            scan(args)
        else:
            export(args)
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
