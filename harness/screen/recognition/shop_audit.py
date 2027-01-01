"""Compare one expanded-shop observation with its calibrated layout and catalog."""

import json
import logging
from hashlib import sha256
from time import time_ns

from PIL import Image

from .names import normalized_name
from ...config import ROOT


def save_ocr_sample(image, roi, evidence, card, reward):
    """Keep model misses for manual labeling, never as verified training labels."""
    x, y, w, h = roi
    crop = image[y:y + h, x:x + w, ::-1]
    if crop.shape != (h, w, 3) or not crop.size:
        return
    folder = ROOT / "samples/shop-ocr"
    stem = sha256(crop.tobytes()).hexdigest()
    meta = folder / f"{stem}.json"
    if meta.exists():
        return
    try:
        folder.mkdir(parents=True, exist_ok=True)
        Image.fromarray(crop).save(folder / f"{stem}.png", compress_level=1)
        detail = dict(roi=roi, reward=reward, ocr=evidence, candidateId=(card or {}).get("id"))
        meta.write_text(json.dumps(detail, ensure_ascii=False), encoding="utf-8")
    except OSError as error:
        logging.getLogger(__name__).warning("Cannot save shop OCR sample: %s", error)


def report_shop(reader, result, image=None, *, missing_reward=False):
    log = getattr(reader, "shop_report", None)
    if not log or not result or "shopEvidence" not in result:
        return
    state = result["state"]
    own = state["self"]
    shop = own["shop"]
    mode_id = state["config"].get("modeId") or reader.mode_id_hint
    mode = reader.mode_records.get(mode_id, {})
    level = shop.get("level")
    positions = reader.shop_positions(mode, level, image=image)
    if positions is None:
        return
    slots = shop.get("slots") or []
    reward = bool(shop.get("rewardPhase") or shop.get("rewardOffer"))
    issues = []

    def check_number(field, value, maximum=None):
        if type(value) is not int or value < 0 or (maximum is not None and value > maximum):
            issues.append(dict(field=field, observed=value, maximum=maximum))

    check_number("funds", own.get("funds"))
    if missing_reward:
        issues.append(dict(field="rewardOffer", observed="unreadable"))
    if not positions or len(slots) != len(positions):
        issues.append(dict(field="layout", slotCount=len(slots), calibrated=len(positions)))
    if not reward:
        if shop.get("frozen") is None:
            issues.append(dict(field="frozen", observed=None))
        check_number("refreshPrice", shop.get("refreshPrice"), reader.refresh_base)
        prices = mode.get("upgradePrices") or []
        if type(level) is int and 1 <= level < mode.get("maxShopLevel", 6):
            check_number("upgradePrice", shop.get("upgradePrice"), prices[level - 1] if level <= len(prices) else None)

    for pos in positions:
        i = pos["engineIndex"]
        card = slots[i] if i < len(slots) else None
        # The free selection panel uses only part of the regular shop row.
        raw = result["shopEvidence"].get(str(i), {})
        if (card and card.get("sold")) or (reward and not card and not raw.get("text") and raw.get("price") is None):
            continue
        if image is not None and raw.get("source") == "ocr" and (raw.get("text") or card):
            save_ocr_sample(image, reader.shop_face_roi(pos, reward=reward), raw, card, reward)
        kind = (card or {}).get("kind")
        key = (card or {}).get("id")
        row = reader.shop_catalog.get(kind, {}).get(key)
        price = (card or {}).get("price")
        errors = []
        if not row:
            errors.append("unreadable" if not key else "unknownId")
        expected_kind = reader.reward_kind_hint if reward else None
        if card and expected_kind and kind != expected_kind:
            errors.append("kind")
        if card and (type(price) is not int or price < 0 or (reward and price != 0)):
            errors.append("price")
        fixed = None
        if row:
            if raw.get("tier") is not None and raw["tier"] != row.get("tier"):
                errors.append("tier")
            if raw.get("text") and normalized_name(raw["text"]) not in {
                    normalized_name(row["name"]), normalized_name(reader.stand_in_names.get(key, ""))}:
                errors.append("name")
            fixed = reader.fixed_shop_price(kind, key, mode) if not reward else None
            if fixed is not None and type(price) is int and price >= 0 and price != fixed:
                errors.append("fixedPrice")
        if errors:
            issues.append(dict(slot=i, screenSlot=pos["screenIndex"], issues=errors, raw=raw, card=card,
                               expectedKind=expected_kind, fixedPrice=fixed,
                               catalogName=row and row["name"], catalogTier=row and row.get("tier"),
                               nameROI=pos["nameROI"], priceROI=pos["priceROI"]))
    if issues:
        rnd = state["match"].get("round")
        detail = dict(modeId=mode_id, level=level, reward=reward, issues=issues)
        if image is not None and reader.shop_log_dir:
            try:
                folder = reader.shop_log_dir() / "shop-issues"
                folder.mkdir(exist_ok=True)
                path = folder / f"r{rnd}-{time_ns()}.png"
                kept = image if reader.shop_full_frames else image[410:720]
                Image.fromarray(kept[:, :, ::-1]).save(path, compress_level=1)
                detail["image"] = str(path)
            except OSError as error:
                detail["imageError"] = str(error)
        log(dict(screen="preparation", round=rnd, decision="shop observation warning", result=detail))
