"""Exercise the shipped ONNX classifier and replay locally available shop warnings."""

from pathlib import Path
from unittest.mock import patch

from maa.custom_recognition import CustomRecognition

import numpy as np
from PIL import Image

from harness.catalog import NEWSIM_DATA_DIR
from harness.config import settings
from harness.screen.device.hud import load_slots
from harness.screen.read import Reader
from harness.screen.recognition.shop_faces import card_identity
from harness.screen.capture import session
from harness.screen.native import Frame, OfflineController
from harness.screen.session import run, task_recognition
from tools.shop_samples import labeled_faces


# Screen order. A dash is an empty slot.
CASES = [
    ("game04", "r8-1797157029929867900", 4, True, "- - - 贝洛内 铃兰 圣聆初雪"),
    ("game01", "r11-1797148789849741200", 6, True, "- - - 夕 锏 克莱门莎"),
    ("game04", "r6-1797156812898010300", 3, True, "- - 斥罪 水月 安洁莉娜"),
    ("game03", "r12-1797155067344296100", 4, True, "- - - 黍 鸿雪 圣聆初雪"),
    ("game21", "r7-1797301914844814600", 3, False, "萨尔贡浓茶 乌啾 旅骨 安哲拉 卡达"),
    ("game22", "r7-1797305355630557800", 3, False, "歌利亚头盔 乌啾 夏栎 水灯心 慕斯"),
    ("game11", "r4-1797170704693191200", 2, False, "锡人 源石溶剂 折桠 卡达 褐果"),
]


def pc_faces(context):
    # Scale only the artwork from the repository fixture. Leave the name strip blank.
    with patch("harness.screen.device.hud.PC", True):
        reader = Reader(settings("paths").newsim_engine / NEWSIM_DATA_DIR, load_slots())
    mode = reader.mode_records["mode_single_20"]
    pos = next(p for p in reader.shop_positions(mode, 1) if p["engineIndex"] == 1)
    assert reader.shop_face_roi(pos) == [859, 555, 97, 94]
    assert reader.shop_face_roi(pos, reward=True) == [859, 562, 97, 94]
    with Image.open("samples/boss-right/shopExpanded.png") as source:
        for x, name in ((204, "蜂鸣器"), (528, "复奏")):
            art = source.crop((x - 38, 548, x + 70, 640)).convert("RGB").resize((97, 83))
            image = np.zeros((720, 1280, 3), np.uint8)
            image[562:645, 859:956] = np.asarray(art)[:, :, ::-1]
            for reward in (False, True):
                frame = Frame(context, image)
                frame.shop_evidence = {}
                card = reader.read_shop_slot(frame, pos, reward_phase=reward, paid_mode=None if reward else mode)
                assert frame.shop_evidence["1"]["source"] == "model", frame.shop_evidence
                assert reader.shop_catalog[card["kind"]][card["id"]]["name"] == name, card


def replay(context):
    pc_faces(context)
    image = np.zeros((720, 1280, 3), np.uint8)
    # A blank card must reach OCR even when no model labels are eligible.
    label = Frame(context, image).data("Shop.Face")["recognition"]["param"]["labels"][1]
    for faces in ({}, {label: ["key"]}):
        assert card_identity(Frame(context, image), [420, 600, 120, 23], ["杰克"],
                             face_roi=[490, 540, 108, 104], faces=faces) == (None, "", None)

    def classify_portrait(image, roi):
        result = Frame(context, image).node("Shop.Face", enabled=True, roi=roi)
        if result and result.hit:
            return result.best_result.label, result.best_result.score

    if classify_portrait(image, [490, 540, 108, 104]):
        raise ValueError("Background accepted as a character")
    with patch("harness.screen.device.hud.PC", False):
        reader = Reader(settings("paths").newsim_engine / NEWSIM_DATA_DIR, load_slots())
    mode = reader.mode_records["mode_single_20"]
    # Keep the real name strip but give the classifier a blank input.
    with Image.open("samples/boss-right/shopExpanded.png") as source:
        fallback = np.asarray(source.convert("RGB"))[:, :, ::-1].copy()
    pos = reader.shop_positions(mode, 2)[1]
    x, y, w, h = reader.shop_face_roi(pos)
    fallback[y:y+h, x:x+w] = 0
    frame = Frame(context, fallback)
    frame.shop_evidence = {}
    card = reader.read_shop_slot(frame, pos, paid_mode=mode)
    evidence = frame.shop_evidence[str(pos["engineIndex"])]
    assert evidence["source"] == "ocr" and evidence["text"] == "复奏" and "tier" not in evidence, evidence
    assert reader.shop_catalog[card["kind"]][card["id"]]["name"] == "复奏"
    # Check for false positives on known portraits with synthetic bloom.
    for im, label in labeled_faces():
        art = np.asarray(im, dtype=np.float32)
        gold = np.clip(art + [140, 78, 18], 0, 255).astype(np.uint8)
        crop = np.full((104, 108, 3), 34, np.uint8)
        x = 48 if label.startswith("char_") else 0
        for pixels in (art, gold):
            crop[8:8 + len(art), x:x + art.shape[1]] = pixels[:, :, ::-1]
            prediction = classify_portrait(crop, [0, 0, 108, 104])
            if (not prediction and pixels is art) or (prediction and label != prediction[0]):
                raise ValueError((label, prediction))
    cases = cards = negatives = 0
    for game, stem, level, reward, labels in CASES:
        path = Path("logs/live/lifted") / game / "shop-issues" / (stem + ".png")
        if not path.is_file():
            continue
        with Image.open(path) as im:
            image[410:] = np.asarray(im.convert("RGB"))[:, :, ::-1]
        cases += 1
        for pos, name in zip(reader.shop_positions(mode, level), labels.split(), strict=True):
            prediction = classify_portrait(image, reader.shop_face_roi(pos, reward=reward))
            f = Frame(context, image)
            f.shop_evidence = {}
            if name == "-":
                if prediction is not None:
                    raise ValueError((stem, name, prediction))
                negatives += 1
                continue
            if not prediction or prediction[1] < .8:
                raise ValueError((stem, name, prediction))
            card = reader.read_shop_slot(f, pos, reward_phase=reward, paid_mode=None if reward else mode)
            evidence = f.shop_evidence[str(pos["engineIndex"])]
            if (not card or evidence.get("source") != "model"
                    or reader.shop_catalog[card["kind"]][card["id"]]["name"] != name):
                raise ValueError((stem, name, prediction, card, evidence))
            if game == "game11" and card["price"] != {"锡人": 3, "源石溶剂": 1}.get(name, 2):
                raise ValueError((name, card))
            cards += 1
    print(f"Shop model loaded. Local replay: {cases}/{len(CASES)} frames, {cards} cards, {negatives} negatives")


class Replay(CustomRecognition):
    error = None

    def analyze(self, context, argv):
        try:
            replay(context)
        except Exception as error:
            self.error = error
        return (0, 0, 1, 1)


def main():
    pad = OfflineController(np.zeros((720, 1280, 3), np.uint8))
    pad.set_screenshot_use_raw_size(True)
    pad.post_connection().wait()
    tasker = session(controller=pad, log_dir=Path("debug/shop-faces").resolve()).tasker
    probe = Replay()
    with task_recognition(tasker, "ArkReadScreen", probe):
        job = run(tasker, "ReadScreen")
    if probe.error:
        raise probe.error
    if not job.finished("Screen.Read"):
        raise ValueError(job.names)


if __name__ == "__main__":
    main()
