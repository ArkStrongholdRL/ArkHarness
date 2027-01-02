"""Read one 1280×720 ArkHarness ScreenState without sending game input."""

import json
import re
import unicodedata
from collections import Counter, defaultdict, deque
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np
from maa.context import Context
from maa.custom_recognition import CustomRecognition
from maa.tasker import Tasker

from .navigation.bounty import BountyCatalog, draft_slots, slot_taken
from ..catalog import GAME_DATA
from ..core.shop_derive import known_upgrade_price
from ..paths import ASSETS
from .capture import save_board_sample
from .vision import Observation, recognize, shop_reward_phase
from .native import CHECK_NUMBER_BELOW, MIN_NAME_SCORE, MIN_NUMBER_SCORE, Frame, completed_data
from .recognition.names import match_name
from .recognition.reward_templates import RewardTemplates
from .recognition.shop_audit import report_shop
from .recognition.shop_controls import shop_controls
from .recognition.shop_memory import PaidShop
from .recognition.shop_ocr import card_name
from .recognition.shop_templates import ShopTemplates
from .session import run as run_task, task_recognition
from .recognition.shop_faces import aligned_shop_positions, card_identity


ROOT = Path(__file__).resolve().parents[2]
SHOP_LEVEL_BADGES = {f"Shop.LevelBadge.{number}": number for number in range(1, 7)}
CATALOG = GAME_DATA
CONFIG_FIELDS = ("modeId", "difficulty", "lastRound", "bossRound", "hiddenRound")
MATCH_FIELDS = ("round", "stageId", "bossId", "hiddenBossId", "disabledBonds", "bondChoice", "spRound", "sp")
SELF_FIELDS = ("playerId", "lp", "funds", "bandId", "canReady", "deployCap", "deployCount",
               "personalChoice", "hand", "temp", "board", "bonds", "nextEnemies")
SHOP_FIELDS = ("level", "maxLevel", "upgradePrice", "refreshPrice", "freeRefreshes", "frozen",
               "slots", "rewardOffer")
CARD_FIELDS = ("idx", "kind", "id", "tier", "coin", "payout", "rounds", "enemyKey", "count",
               "soldOut", "team")
ROMAN = dict(zip(("I", "II", "III", "IV", "V", "VI"), range(1, 7)))
UPGRADE_INDICES = (0, 1, 2)


def clean(text: str) -> str:
    return re.sub(r"\s+", "", text).replace("：", ":")


def shop_frozen(frame: Frame) -> bool | None:
    return {"冻结": False, "解冻": True, "解除冻结": True}.get(clean(frame.text("Shop.FreezeText")))


def shop_reward_choices(slots: list[dict | None], *, reward_phase: bool) -> list[tuple[int, dict]]:
    """Keep original indices. A free row must identify one unambiguous reward kind."""
    if not reward_phase and any(slot is None for slot in slots):
        return []
    choices = [(index, slot) for index, slot in enumerate(slots) if slot is not None and not slot["sold"]]
    if not (1 if reward_phase else 3) <= len(choices) <= 3:
        return []
    kind = choices[0][1]["kind"]
    if kind not in ("item", "chess") or any(card["kind"] != kind or card["price"] != 0 for _, card in choices):
        return []
    identified = [(index, card) for index, card in choices if card["id"]]
    return identified if len({card["id"] for _, card in identified}) == len(identified) else []


def shop_confirm_box(frame: Frame, position: dict) -> tuple | None:
    x, y, width, _ = position["nameROI"]
    left, top, extra, height = frame.attach("Shop.ConfirmBuyText")["aroundName"]
    labels = frame.rows("Shop.ConfirmBuyText", roi=[x + left, y + top, width + extra, height])
    return tuple(labels[0].box) if len(labels) == 1 else None


def integer(text: str, pattern: str = r"([0-9]+)") -> int | None:
    match = re.fullmatch(pattern, clean(text))
    return int(match[1]) if match else None


def screen_integer(frame: Frame, node: str, pattern: str = r"([0-9]+)", **override) -> int | None:
    text = frame.text(node, min_score=MIN_NUMBER_SCORE, confirm_below=CHECK_NUMBER_BELOW, **override)
    if not text and node == "Screen.Funds" and not override:
        # The badge pulses. Bright digits are pale and dim ones saturated, so each state has its own filter.
        text = frame.text("Screen.FundsDim", min_score=MIN_NUMBER_SCORE, confirm_below=CHECK_NUMBER_BELOW)
        if not text and frame.hit("Screen.FundsZero"):
            text = "0"
    return integer(text, pattern)


def shop_card_price(frame: Frame, roi: list[int]) -> int | None:
    node = "Screen.ShopCardPrice"
    price = screen_integer(frame, node, roi=roi)
    if price is not None:
        return price
    # The price badge can sit slightly higher while the rack settles. Only
    # recover a paid price when two shifted crops agree at high confidence.
    x, y, width, height = roi

    def shifted(offset):
        crop = [x, y - round(height * offset), width, height]
        return integer(frame.text(node, roi=crop, min_score=0.95))

    value = shifted(0.15)
    return value if value and value == shifted(0.25) else None


def remaining_deployments(frame: Frame, *, expanded: bool) -> int | None:
    node = "Screen.DeployExpanded" if expanded else "Screen.DeployCollapsed"
    count = screen_integer(frame, node)
    if count is not None:
        return count
    # A sprite behind the translucent HUD can obscure the isolated digit.
    # Read the full label on the same frame, retaining the layout's vertical offset.
    x, y, w, h = frame.roi("Screen.DeployLabel")
    y += frame.roi(node)[1] - frame.roi("Screen.DeployCollapsed")[1]
    text = frame.text("Screen.DeployLabel", roi=[x, y, w, h], min_score=0.95)
    return integer(text, r"剩余可放置角色:([0-9]+)")


def tier(text: str) -> int | None:
    label = clean(unicodedata.normalize("NFKC", text)).upper()
    number = integer(label)
    return number if number in ROMAN.values() else ROMAN.get(label)


def inside(region: list[int], x: int, y: int) -> bool:
    left, top, width, height = region
    return left <= x < left + width and top <= y <= top + height


def upgrade_index(level: int) -> int:
    """Upgrade card position: 0 (left) for levels IV to VI, 1 for II and III, 2 (right) for I."""
    return 2 if level == 1 else 1 if level <= 3 else 0


def shop_upgrade_pending(frame: Frame) -> bool:
    # The plain two-character label is centred at one of three fixed
    # positions. A preview has a longer title, with the suffix shifted.
    return frame.first_hit("Shop.LevelState") == "Shop.UpgradePreview"


def shop_upgrade_index(frame: Frame) -> int | None:
    # A verified free row already matched LEVEL at the appropriate location.
    # Keep the ordinary upgrade confirmation path independent.
    controls = shop_controls(frame)
    if controls.reward is True and controls.level is not None:
        return upgrade_index(controls.level)
    headings = frame.rows("Shop.LevelHeading")
    if len(headings) == 1:
        x, _, width, _ = headings[0].box
        heading_center = x + width // 2
        for index in UPGRADE_INDICES:
            left, _, span, _ = frame.roi(f"Shop.UpgradeHeading.{index}")
            if left - 2 <= heading_center <= left + span + 2:
                return index
    # The upgrade card moves left by one slot as the shop grows from four to six cards.
    indices = [index for index in UPGRADE_INDICES if frame.hit(f"Shop.UpgradeHeading.{index}")]
    return indices[0] if len(indices) == 1 else None


def expanded_shop_level(frame: Frame, reader: "Reader | None" = None) -> int | None:
    if level := SHOP_LEVEL_BADGES.get(frame.first_hit("Shop.LevelBadge")):
        return level
    if (reader is not None and (level := reader.reward_templates.level(frame))
            and shop_reward_phase(frame, reader) is True):
        return level
    index = shop_upgrade_index(frame)
    if level := shop_controls(frame).level:
        return level
    if index is None:
        return None
    # An upgrade flashes the whole card white: no template matches, and every stroke does, so II would read as III.
    # The margin beside the numerals is dark on a settled card, and stays bright as long as the flash can mislead.
    # Wait for the next frame, where the templates can tell them apart.
    if index == 1 and frame.hit("Screen.ShopLevelFlash"):
        frame.shop_in_motion = True
        return None
    # II and III share the same position. A narrow center strip distinguishes their printed strokes.
    if index == 1 and frame.hit("Screen.ShopLevelStroke.Left") and frame.hit("Screen.ShopLevelStroke.Right"):
        # The upgrade flash can light the gap in II above the fixed brightness
        # threshold. Measure stroke and gap brightness on this same badge.
        x, y, _, h = frame.roi("Screen.ShopLevelStroke.Left")
        right, _, w, _ = frame.roi("Screen.ShopLevelStroke.Right")
        columns = frame.image[y:y + h, x:right + w].max(axis=2).mean(axis=0)
        if columns.max() - columns.min() >= 20:
            threshold = max(128, round((columns.max() + columns.min()) / 2))
            return 3 if frame.hit("Screen.ShopLevelStroke.Center", lower=[0, 0, threshold]) else 2
    level = tier(frame.text(f"Screen.ShopLevelGlyph.{index}"))
    if level is None:
        # The wider crop can pick up neighboring strokes on the level III badge.
        level = tier(frame.text(f"Screen.ShopLevelGlyphTight.{index}"))
    return level


def shop_upgrade_price(frame: Frame, *, level: int | None = None) -> int | None:
    index = upgrade_index(level) if level in ROMAN.values() else shop_upgrade_index(frame)
    if index is None:
        return None
    node = f"Screen.UpgradePrice.{index}"
    price = screen_integer(frame, node)
    if price is not None:
        return price
    # The badge rim can overwhelm the free-upgrade zero in the wider confirmation crop.
    if (frame.text(node, min_score=MIN_NUMBER_SCORE) == "0"
            and screen_integer(frame, f"Screen.UpgradePriceTight.{index}") == 0):
        return 0
    return None


def shop_refresh_quote(frame: Frame) -> tuple[int | None, int | None]:
    """Return only the price and remaining uses visible on this frame."""
    price = screen_integer(frame, "Screen.RefreshPrice")
    if price is not None:
        return price, None
    label = frame.text("Shop.FreeRefresh", min_score=MIN_NUMBER_SCORE)
    remaining = integer(label, r"(?i)FREE[x×]([1-9][0-9]*)")
    return (0, remaining) if remaining is not None else (None, None)


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def index_names(rows: dict) -> dict:
    names = defaultdict(list)
    for key, row in rows.items():
        if row.get("name"):
            names[clean(row["name"])].append((key, row))
    return names


def expected_names(names) -> str:
    labels = [r"\s*".join(re.escape(c) if c != ":" else "[:：]" for c in name) for name in sorted(names)]
    return r"^\s*(?:" + "|".join(labels) + r")\s*$" if labels else r"(?!)"


def chess_identity(reader: "Reader", frame: Frame, *, token_panel: bool = False) -> dict:
    identity = catalog_identity(reader, frame, "Board.CarriedName", "chess")
    # A map character can share a name with a shop replacement. The operator
    # panel may only use the replacement slot learned in this match.
    name = identity["name"]
    tokens = reader.tokens.get(name, [])
    if not tokens or (not token_panel and (identity["candidateIds"] or name in reader.stand_in_slots)):
        return identity
    ids = [key for key, _ in tokens]
    token_id = ids[0] if len(ids) == 1 else None
    return {**identity, "kind": "token", "id": token_id, "baseId": token_id, "candidateIds": ids}


class DetailReads:
    """Give an open panel a few more frames while its reading names no single operator."""
    LIMIT = 3

    def __init__(self):
        self.pending = {}

    def settle(self, key, identity: dict, exact: bool) -> dict | None:
        """The reading to use, or None to look at the next frame. The last frames keep the best partial one."""
        count, best = self.pending.pop(key, (0, None))
        if exact or identity.get("kind") == "token":
            return identity
        if best is None or identity["candidateIds"]:
            best = identity
        if count + 1 >= self.LIMIT:
            return best
        self.pending[key] = count + 1, best
        return None


def normalize_item_description(text: str) -> str:
    return clean(unicodedata.normalize("NFKC", text)).replace(",", "").replace("。", "")


def item_description(rows) -> str:
    """Group OCR fragments by line before ordering them from left to right."""
    lines = []
    line_center = line_height = 0
    for row in sorted(rows, key=lambda r: r.box[1] + r.box[3] / 2):
        _, y, _, height = row.box
        center = y + height / 2
        if not lines or center - line_center > min(height, line_height) / 2:
            lines.append([])
            line_center, line_height = center, height
        lines[-1].append(row)
    # The bench can bleed through the translucent panel. A tier badge
    # sometimes reads as a stray glyph far below the last effect line.
    while len(lines) > 1 and len(lines[-1]) == 1:
        tail = lines[-1][0]
        bottom = max(r.box[1] + r.box[3] for r in lines[-2])
        # A sprite can produce several spurious characters in a single box.
        # Use line spacing and confidence, independent of the OCR string length.
        height = max(r.box[3] for r in lines[-2])
        detached = tail.box[1] + tail.box[3] / 2 - bottom > 2 * height
        oversized = tail.box[3] > 2 * height
        if (normalize_item_description(tail.text) not in {"I", "II", "III", "IV", "V", "VI"}
                and not (detached and (oversized or tail.score < MIN_NAME_SCORE))):
            break
        lines.pop()
    text = "".join(row.text for line in lines for row in sorted(line, key=lambda r: r.box[0]))
    return normalize_item_description(text)


@lru_cache(maxsize=1)
def detail_aliases() -> dict[str, str]:
    """Only map unique catalogue appellations on the operator detail panel."""
    from ..catalog import load

    raw = load().raw
    names = {clean(row["name"]) for row in raw["chess"].values() if row.get("name")}
    names.update(clean(row["name"]) for row in raw.get("tokens", {}).values() if row.get("name"))
    # A replacement's displayed name can also be a regular operator's
    # English appellation. Keep the literal name for the match's slot index.
    backups = GAME_DATA / "backups.json"
    if backups.is_file():
        names.update(clean(row["name"]) for row in read_json(backups).get("units", {}).values()
                     if row.get("name") and row.get("standsIn"))
    aliases = defaultdict(set)
    for row in raw["chess"].values():
        alias = clean(row.get("appellation") or "")
        if len(alias) > 1 and alias not in names and row.get("name"):
            aliases[alias].add(clean(row["name"]))
    return {alias: next(iter(targets)) for alias, targets in aliases.items() if len(targets) == 1}


def detail_name(text: str) -> str:
    name = clean(text)
    return detail_aliases().get(name, name)


def full_operator_name(frame: Frame) -> str:
    node = "Board.CarriedName"
    line = frame.text(node, only_rec=True, min_score=0.95)
    if not line:
        x, y, width, height = frame.roi(node)
        inset, pad = round(height / 6), round(height / 12)
        roi = [x + pad, y + inset, width - pad, height - 2 * inset]
        line = frame.text(node, roi=roi, only_rec=True, min_score=0.95)
    return detail_name(line)


def short_operator(frame: Frame, node: str = "Board.CarriedName") -> str | None:
    """Only accept an isolated glyph if two tighter crops agree on an uncertain line."""
    rows = frame.rows(node)
    if any(row.score >= MIN_NAME_SCORE for row in rows):
        return None
    x, y, width, height = frame.roi(node)

    def read(ratio, inset=0):
        crop = [x + inset, y + inset, min(width - inset, round(height * ratio)), height - 2 * inset]
        return clean(frame.text(node, roi=crop, only_rec=True, min_score=0.95))

    first = read(0.88)
    if len(first) == 1 and first == read(1.22):
        return first
    # Reduce background bleed only for a single low-confidence glyph.
    if len(rows) != 1 or len(clean(rows[0].text)) != 1 or rows[0].box[2] > height:
        return None
    inset = max(1, round(height * .05))
    tight = read(.88, inset)
    return tight if len(tight) == 1 and tight == read(.75, inset) else None


def single_operator_matches(frame: Frame, expected: str, names: list[str], reader=None) -> bool:
    """Reject clipped longer names. Never override a different known name."""
    if expected in names or short_operator(frame) == expected:
        line = full_operator_name(frame)
        return not (len(line) > 1 and line.startswith(expected))
    if (reader is None or len(names) != 1 or len(names[0]) != 1
            or names[0] in reader.chess_detail_names):
        return False
    # A translucent teammate badge can change one stroke. Filter it out,
    # then corroborate the exact glyph with the operator's full bond set.
    node = "Board.CarriedName"
    x, y, w, h = frame.roi(node)
    title = frame.text(node, roi=[x, y, min(w, 3 * h), h], only_rec=True,
                       color_filter="OCR.BondLayerText", min_score=.85)
    if clean(title) != expected:
        return False
    rows = frame.rows("Board.OperatorBonds")
    labels = {clean(row.text) for row in rows if row.score >= .95}
    if len(labels) < 2 or len(labels) != len(rows):
        return False
    matches = [key for key, card in reader.shop_catalog["chess"].items() if reader.card_bonds(card) == labels]
    return (len(matches) == 1 and matches[0] not in reader.stand_ins
            and clean(reader.shop_catalog["chess"][matches[0]]["name"]) == expected)


def catalog_identity(reader: "Reader", frame: Frame, node: str, kind: str) -> dict:
    if kind == "chess":
        rows = frame.rows(node, expected=reader.chess_detail_expected)
        names = {detail_name(row.text) for row in rows if row.score >= MIN_NAME_SCORE}
        names.intersection_update(reader.chess_detail_names)
        if not names:
            candidate = short_operator(frame, node)
            if candidate in reader.chess_detail_names:
                names.add(candidate)
        if not names:
            # The regular name crop can give a low score to a single Latin glyph.
            # Confirm it on the tight crop before using the operator level below.
            for row in rows:
                name = clean(row.text)
                if not (re.fullmatch(r"[A-Z]", name) and name in reader.chess_detail_names and row.score >= 0.50):
                    continue
                x, y, width, height = row.box
                confirmed = frame.text(node, roi=[x - 2, y - 2, width + 4, height + 4],
                                       only_rec=True, expected=reader.chess_detail_expected, min_score=0.50)
                if clean(confirmed) == name:
                    names.add(name)
    else:
        names = {clean(row.text) for row in frame.rows(node)} - {""}
    entries = {
        name: [(entity_id, row)
               for entry_kind, entity_id, row in reader.shop_names.get(name, []) if entry_kind == kind]
        for name in names
    }
    matched = {name for name, rows in entries.items() if rows}
    choices = matched or names
    name = next(iter(choices)) if len(choices) == 1 else None
    candidates = entries.get(name, [])
    if len(candidates) > 1:
        if kind == "chess":
            levels = frame.rows("Board.OperatorLevel")
            level = integer(levels[0].text) if len(levels) == 1 and levels[0].score >= 0.9 else None
            exact = [entry for entry in candidates if level is not None and entry[1].get("status", {}).get("level") == level]
            if len(exact) > 1 and name in reader.stand_in_slots:
                # Different slots can share the same replacement name and operator level.
                # Only use the detail panel's bonds when they disambiguate those slots.
                labels = {clean(r.text) for r in frame.rows("Board.OperatorBonds")
                          if r.score >= MIN_NAME_SCORE} & reader.bonds.keys()
                if labels:
                    native = {key: reader.card_bonds(row) for key, row in exact}
                    matches = [(key, row) for key, row in exact if labels <= native[key]]
                    # Equipment may append one bond. Only accept a complete
                    # native set plus a bond foreign to every candidate.
                    if not matches:
                        extras = labels.difference(*native.values())
                        if len(extras) == 1:
                            matches = [(key, row) for key, row in exact if native[key] == labels - extras]
                    exact = matches
        else:
            description = item_description(frame.rows("EquipmentRead.Description"))
            exact = [entry for entry in candidates if description and
                     normalize_item_description(entry[1].get("desc") or "") == description]
        if len(exact) == 1:
            candidates = exact
    ids = sorted({entity_id for entity_id, _ in candidates})
    bases = {row.get("baseId") or entity_id for entity_id, row in candidates}
    identity = {"name": name, "id": ids[0] if len(ids) == 1 else None,
                "baseId": next(iter(bases)) if len(bases) == 1 else None, "candidateIds": ids}
    if kind == "chess" and len(ids) > 1 and len(levels) == 1 and 0.8 <= levels[0].score < 0.9:
        # Weak level evidence can corroborate a tracked hand slot but must
        # never establish a new identity or promotion by itself.
        identity["levelHint"] = integer(levels[0].text)
    if name is None and kind == "chess":
        # Keep what the name crop did read, so an unresolved slot can be diagnosed from the log alone.
        identity["seen"] = [[row.text, round(row.score, 2)] for row in rows[:4]]
    return identity


def unread_fields(value: Any, path: str = "") -> set[str]:
    if value is None:
        return {path}
    if isinstance(value, dict):
        return {missing for key, item in value.items()
                for missing in unread_fields(item, f"{path}.{key}" if path else key)}
    if isinstance(value, list):
        return {missing for index, item in enumerate(value)
                for missing in unread_fields(item, f"{path}[{index}]")}
    return set()


class Reader:
    lp_carried: bool = False
    save_board_samples = True
    shop_report = None
    shop_log_dir = None
    shop_full_frames = False  # diagnostic mode keeps the whole screen behind a shop warning
    mode_id_hint: str | None = None
    stage_hint: str | None = None
    shop_level_hint: int | None = None
    shop_state = None
    right_field_at: tuple[int, str, int] | None = None
    preparation_frame = (None, None)
    field_frame = None
    bench_frame = None
    board_summons = None
    ledger_ids = {}  # "board:row,col" and "hand:slot" -> the id the ledger holds there, during a holdings scan
    deploy_cap_floor: int = 0
    count_from_hud = False  # the last deployCount came from the HUD, not the field model
    reward_kind_hint: str | None = None
    band_id_hint: str | None = None
    visi_disabled_hint: bool = False

    def __init__(self, catalog: Path, slots: dict, *, squad_records=None):
        self.slots = slots
        self.reward_templates = RewardTemplates(slots.get("shop", {}))
        self._bond_layouts = deque(maxlen=4)
        config = read_json(catalog / "config.json")
        self.mode_records = config["modes"]
        self.refresh_base = config.get("economy", {}).get("refreshPrice", 1)
        self.modes = index_names(self.mode_records)
        self.stages = read_json(catalog / "stages.json")
        bonds = read_json(catalog / "bonds.json")
        self.bonds = index_names(bonds)
        self.garrisons = read_json(catalog / "garrisons.json")
        self.bands = read_json(catalog / "bands.json")
        visi = bonds.get("visiShip", {})
        self.visi_discount_bond = next((buff.get("bbStr", {}).get("bond", "visiShip")
                                       for buff in visi.get("buffs", ())
                                       if buff.get("key") == "bond_goods_disc_tier2"), None)
        self.core_bonds = {name: [(key, row) for key, row in entries if row.get("isCore")]
                           for name, entries in self.bonds.items() if any(row.get("isCore") for _, row in entries)}
        self.bosses = index_names(read_json(catalog / "bosses.json"))
        self.tokens = index_names(read_json(catalog / "tokens.json"))
        enemies = read_json(catalog / "enemies.json")
        self.enemies = index_names(enemies)
        self.enemy_abilities = defaultdict(set)
        for key, enemy in enemies.items():
            for ability in enemy.get("abilities") or ():
                text = clean(ability.get("text") or "")
                if text:
                    self.enemy_abilities[text].add(key)
        self.bond_labels = {key: clean(row["name"]) for key, row in bonds.items() if row.get("name")}
        raw_cards = read_json(catalog / "choices.json")["cards"]
        self.bounties = BountyCatalog(raw_cards.get("bounty", []))
        self.tactics = index_names({row["effectId"]: row for row in raw_cards.get("tactic", [])})
        self.cards = index_names({row["effectId"]: row for group in raw_cards.values()
                                  for row in group if row.get("effectId")})
        self.bind_squad(catalog, squad_records)

    def bind_squad(self, catalog, squad_records):
        """Rebuild only the indexes that depend on the chosen policy's squad."""
        self.shop_names = {}
        self.shop_base_names = {"chess": {}, "item": {}}
        self.shop_catalog = {"chess": {}, "item": {}}
        self.offer_names = defaultdict(list)
        self.offer_kinds = {}
        self.shop_by_tier_price = defaultdict(dict)
        for kind, file in (("chess", "chess.json"), ("item", "items.json")):
            records = read_json(catalog / file)
            if kind == "chess" and squad_records:
                records = {**records, **squad_records}
            by_name = index_names(records)
            if kind == "chess":
                self.chess_detail_names = by_name.keys() | self.tokens.keys()
            for name, entries in by_name.items():
                self.shop_names.setdefault(name, []).extend((kind, key, row) for key, row in entries)
                # Keep hidden units in board details, never in shop/recruitment
                # candidates.
                base = [(key, row) for key, row in entries
                        if not row.get("isGolden") and not (kind == "chess" and row.get("isHidden"))]
                if base:
                    self.shop_base_names[kind][name] = base
                for key, row in base:
                    self.shop_catalog[kind][key] = row
                    self.offer_names[name].append((key, row))
                    self.offer_kinds[key] = kind
                    for price in {0, row.get("price")} - {None}:
                        bucket = self.shop_by_tier_price[row.get("tier"), price]
                        bucket.setdefault(name, []).append((key, row))
        # Catalog keys can change between seasons. The model labels use stable character IDs.
        self.templates = ShopTemplates(self.shop_catalog)
        self.face_keys = defaultdict(list)
        for key, row in self.shop_catalog["chess"].items():
            if row.get("charId"):
                self.face_keys[row["charId"]].append(key)
        for key in self.shop_catalog["item"]:
            self.face_keys[key].append(key)
        backups = catalog / "backups.json"
        units = read_json(backups).get("units", {}) if backups.is_file() else {}
        self.stand_in_slots = defaultdict(set)
        self.stand_in_faces = {}
        for face_id, unit in units.items():
            name = clean(unit.get("name") or "")
            if name and name not in self.shop_names and unit.get("standsIn"):
                self.stand_in_slots[name].update(unit["standsIn"])
                if face_id not in self.face_keys:
                    self.stand_in_faces[face_id] = name
        self.chess_detail_names.update(self.stand_in_slots)
        aliases = {key for key, value in detail_aliases().items() if value in self.chess_detail_names}
        self.chess_detail_expected = expected_names(self.chess_detail_names | aliases)
        self.stand_in_names = {}
        self.stand_ins = {}

    def read_mode(self, frame: Frame) -> dict:
        # The regulation is fixed for the match, even when a panel covers the HUD.
        if self.mode_id_hint in self.mode_records:
            return self.mode_records[self.mode_id_hint]
        label = clean(frame.text("Screen.Mode"))
        rows = self.modes.get(label, [])
        if not rows and (match := re.fullmatch(r".{1,2}(规程等级[0-9]+)", label)):
            rows = self.modes.get(match[1], [])
        if not rows:
            # A neighboring regulation number represents a different mode.
            rows = self.modes.get(match_name(label, self.modes, approximate=not any(map(str.isdigit, label))), [])
        return rows[0][1] if len(rows) == 1 else {}

    def resolve_stage(self, frame: Frame, mode: dict | None = None) -> str | None:
        # A single-stage pool resolves the map even when the terrain is obscured.
        pool = (mode or self.mode_records.get(self.mode_id_hint) or {}).get("stages") or ()
        if len(pool) == 1:
            return pool[0]
        return self.stage_hint or frame.stage_id()

    def active_cores(self, mode: dict | None = None) -> set[str]:
        inactive = (mode or self.mode_records.get(self.mode_id_hint) or {}).get("inactiveBondIds") or ()
        return {key for entries in self.core_bonds.values() for key, _ in entries}.difference(inactive)

    def read(self, frame: Frame) -> dict:
        config = dict.fromkeys(CONFIG_FIELDS)
        match = dict.fromkeys(MATCH_FIELDS)
        own = dict.fromkeys(SELF_FIELDS)
        shop = dict.fromkeys(SHOP_FIELDS)
        own["shop"] = shop
        state = {"config": config, "match": match, "self": own}
        scene = frame.scene()
        known_absent = set()
        incomplete = set()

        mode = self.read_mode(frame)
        for key in config:
            config[key] = mode.get(key)
        if scene in ("preparation", "bondDetail", "drag"):
            match["stageId"] = self.resolve_stage(frame, mode)

        if scene in ("preparation", "bondDetail", "enemyPreview", "drag"):
            match["round"] = screen_integer(frame, "Round.Number", r"回合([0-9]+)")
            own["lp"] = integer(frame.text("Screen.Life"))
            schedule = mode.get("rounds", {}).get(str(match["round"]))
            if schedule is not None:
                match["spRound"] = schedule.get("isSpPrepare")
                if match["spRound"] is False:
                    known_absent.add("match.sp")
            if match["round"] is not None and config["hiddenRound"] is not None:
                if match["round"] < config["hiddenRound"]:
                    known_absent.add("match.hiddenBossId")

        if scene in ("preparation", "bondDetail"):
            if scene == "preparation" or frame.hit("Screen.PrepHud"):
                own["canReady"] = True
            own["funds"] = screen_integer(frame, "Screen.Funds")
            expanded = self.read_shop(frame, shop, mode, incomplete, round_no=match["round"])
            if scene == "preparation":
                self.read_deployment(frame, own, match["stageId"], expanded, match["round"], mode)
                if self.save_board_samples:
                    save_board_sample(frame, match["stageId"])
            # No remembered bond value is included in the observation: Core holds them. A different
            # round or settled deployment count on this very frame requires a fresh read.
            # A pending recruitment reward changes nothing about that.
            baseline = frame.bond_baseline
            if (scene != "preparation" or not expanded or shop.get("levelPreview") or baseline is None
                    or baseline[:2] != (match["round"], match["stageId"])
                    or baseline[2] not in (None, own.get("deployCount"))):
                leader = match["round"] is not None and match["round"] in (config["bossRound"], config["hiddenRound"])
                own["bonds"] = self.read_bonds(frame, scene, leader=leader)
                if own["bonds"] is not None:
                    incomplete.add("self.bonds")
        elif scene == "enemyPreview":
            state["enemyKinds"], state["ambiguousEnemyNames"] = self.read_enemy_kinds(frame)
            current_round = match["round"]
            if current_round is not None and current_round in (config["bossRound"], config["hiddenRound"]):
                hidden = current_round == config["hiddenRound"]
                names = {clean(row.text) for row in frame.rows("Screen.LeaderName") if row.score >= MIN_NAME_SCORE}
                leaders = {name: [(key, row) for key, row in candidates if row.get("hidden") is hidden]
                           for name, candidates in self.bosses.items()
                           if any(row.get("hidden") is hidden for _, row in candidates)}
                bosses = {key: data for name in names for key, data in leaders.get(match_name(name, leaders), [])}
                if len(bosses) == 1:
                    key, boss = bosses.popitem()
                    match["hiddenBossId" if hidden else "bossId"] = key
                    if enemy_key := boss.get("enemyKey"):
                        state["enemyKinds"] = sorted({*state["enemyKinds"], enemy_key})
        elif scene == "equipmentSelection":
            state["equipmentOffers"] = [offer[0] for slot, position in enumerate(draft_slots(frame))
                                        if (offer := self.equipment_offer(frame, slot, position))]
        elif scene in ("bountySelection", "tacticSelection"):
            match["round"] = screen_integer(frame, "Round.Number", r"回合([0-9]+)")
            match["spRound"] = True
            kind = "tactic" if scene == "tacticSelection" else "bounty"
            read_offer = self.tactic_offer if kind == "tactic" else self.bounties.offer
            positions = draft_slots(frame)
            offers = [read_offer(frame, position) for position in positions]
            if any(offers):
                cards = [None] * len(offers)
                for slot, offer in enumerate(offers):
                    if offer:
                        data, _ = offer
                        card = {field: data.get(field) for field in CARD_FIELDS}
                        cards[slot] = {**card, "idx": slot, "kind": kind, "id": data["effectId"],
                                       "soldOut": slot_taken(frame, positions[slot])}
                match["sp"] = {"cards": cards, "taken": None}
            if not offers or not all(offers):
                incomplete.add("match.sp.cards")
        elif scene is None:
            self.read_panels(frame, match, incomplete, mode)

        state["unread"] = sorted((unread_fields(state) | incomplete) - known_absent)
        return state

    def tactic_offer(self, frame: Frame, position: dict) -> tuple[dict, tuple] | None:
        rows = sorted(frame.rows(position["title"]), key=lambda row: (row.box[1], row.box[0]))
        if not rows:
            return None
        name = clean("".join(row.text for row in rows))
        candidates = self.tactics.get(name, [])
        if len(candidates) != 1:
            return None
        return candidates[0][1], tuple(rows[0].box)

    def equipment_offer(self, frame: Frame, slot: int, position: dict) -> tuple[dict, tuple] | None:
        if slot_taken(frame, position):
            return None
        rows = sorted(frame.rows(position["title"]), key=lambda row: (row.box[1], row.box[0]))
        if not rows:
            return None
        name = clean("".join(row.text for row in rows))
        items = [(key, data) for kind, key, data in self.shop_names.get(name, ())
                 if kind == "item" and not data.get("isGolden")]
        if len(items) != 1:
            return None
        key, item = items[0]
        return {"idx": slot, "id": key, "name": name, "tier": item.get("tier"), "kind": item.get("kind")}, tuple(rows[0].box)

    def bond_boxes(self, frame: Frame, *, leader: bool = False) -> list[list[int]]:
        if leader:
            return frame.bond_boxes(leader=True)
        # Match the white lettering, ignoring the animated map behind the strip.
        # Only reuse positions. Names and stack counts still come from this frame.
        x, y, w, h = frame.roi("Screen.BondNameRow")
        row = frame.image[y:y + h, x:x + w]
        if row.shape != (h, w, 3):
            return frame.bond_boxes()
        lettering = np.maximum(row.min(axis=2), 120).astype(np.int16)
        for template, boxes in self._bond_layouts:
            if template.shape == lettering.shape and np.max(np.abs(template - lettering)) <= 18:
                return boxes
        boxes = frame.bond_boxes()
        if boxes and lettering.max() >= 160:
            self._bond_layouts.appendleft((lettering, boxes))
        return boxes

    def read_bonds(self, frame: Frame, scene: str, *, leader: bool = False) -> list[dict] | None:
        detail = scene == "bondDetail"
        prefix = "Leader" if leader else "Screen"
        if detail:
            records = [(frame.text("Screen.BondDetailName", min_score=MIN_NAME_SCORE), None)]
        else:
            records = [(frame.text(f"{prefix}.BondName", roi=box, min_score=MIN_NAME_SCORE), box)
                       for box in self.bond_boxes(frame, leader=leader)]
        bonds = []
        for name, box in records:
            entries = self.bonds.get(match_name(clean(name), self.bonds), [])
            bond_id, bond = entries[0] if len(entries) == 1 else (None, {})
            layers, unverified = None, False
            if bond.get("noStack"):
                layers = 0
            elif bond_id is not None:
                if detail:
                    layers = integer(frame.text("Screen.BondDetailLayers"), r"层数([0-9]+)")
                else:
                    value = frame.bond_layers(prefix, name, box)
                    layers, unverified = integer(value or ""), value is None
            members = frame.text("Screen.BondMembers") if detail else ""
            member = re.match(r"(\d+)/(\d+)(尚未激活|已激活)", clean(members))
            active = member[3] == "已激活" if member else None
            bonds.append({
                "bondId": bond_id,
                "count": int(member[1]) if member else None,
                "active": active,
                "tier": 0 if active is False else None,
                "layers": layers,
            })
            if unverified:
                bonds[-1]["layerReadFailed"] = True
        return bonds or None

    def read_deployment(self, frame: Frame, own: dict, stage_id: str | None, expanded: bool,
                        rnd=None, mode=None) -> None:
        stage = self.stages.get(stage_id, {})
        cap = stage.get("options", {}).get("characterLimit")
        if cap is None:
            return
        cap = max(cap, self.deploy_cap_floor)
        own["deployCap"] = cap
        mode = mode or self.mode_records.get(self.mode_id_hint, {})
        leader = rnd is not None and rnd in (mode.get("bossRound"), mode.get("hiddenRound"))
        field = "normal"
        if leader:
            # The field is fixed during a preparation. A later overlay can
            # obscure the base, and the entry snapshot can predate its reveal.
            key = (self.shop_state.game, stage_id, rnd) if self.shop_state is not None else None
            right = frame.hit("Screen.BossRight")
            if right and key is not None:
                self.right_field_at = key
            field = "bossRight" if right or (key is not None and self.right_field_at == key) else "bossLeft"
        own["deployField"] = field
        own["deployCount"] = self.count_field(frame, stage_id, cap, expanded, field)
        self.count_from_hud = own["deployCount"] is None
        if self.count_from_hud:
            remaining = remaining_deployments(frame, expanded=expanded)
            if remaining is not None and 0 <= remaining <= cap:
                own["deployCount"] = cap - remaining

    def count_field(self, frame, stage, cap, expanded, field):
        from .board.field import deployment_count, deployment_rows, recognizer
        from .board_read import board_points
        from .deploy import deployment_tiles, read_board
        view = "shopExpanded" if expanded else "normal"
        suffix = "" if field == "normal" else "." + field
        path = ASSETS / "calib" / f"board.{stage.rsplit('_', 1)[-1]}{suffix}.json"
        if not path.is_file():
            return None
        board = read_board(path)
        if board.get("stageId") != stage or view not in board["views"]:
            return None
        tiles = deployment_tiles(self.stages[stage], field)
        points = board_points(board, tiles, view=view)
        model = recognizer()
        if not points or points.keys() != tiles or model is None:
            return None
        params = frame.data("BoardRead.Anchor")["recognition"]["param"]["custom_recognition_param"]
        rows = deployment_rows(model, self, frame.image, stage, points, params, view=view, field=field)
        frame.field_rows = rows
        summons = self.board_summons() if self.board_summons else ()
        return deployment_count(rows, points, cap, summons, params["occupancy"])

    def read_enemy_kinds(self, frame: Frame) -> tuple[list[str], dict[str, list[str]]]:
        kinds = set()
        ambiguous = {}
        for row in frame.rows("Screen.EnemyNames"):
            if row.score < MIN_NAME_SCORE:
                continue
            text = clean(row.text).lstrip("•·∙-")
            label = match_name(text, self.enemies)
            candidates = self.enemies.get(label, [])
            if len(candidates) == 1:
                kinds.add(candidates[0][0])
            elif candidates:
                ambiguous[label] = sorted(key for key, _ in candidates)
            elif len(ability_keys := self.enemy_abilities.get(text, ())) == 1:
                kinds.update(ability_keys)
        return sorted(kinds), ambiguous

    @staticmethod
    def panel_rows(frame: Frame) -> list:
        """Text rows of a panel. A caller that knows the layout (the briefing page) sets `frame.text_rois` and pays for
        those areas only; everything else keeps the single full-screen pass."""
        rois = getattr(frame, "text_rois", None)
        if not rois:
            return frame.rows("Screen.FullText")
        return [row for roi in rois for row in frame.rows("Screen.FullText", roi=roi)]

    def read_panels(self, frame: Frame, match: dict, incomplete: set[str], mode: dict | None = None) -> None:
        rows = self.panel_rows(frame)
        briefing = any("确认本局信息" in clean(row.text) for row in rows)
        summary = briefing or any("附加盟约" == clean(row.text) for row in rows)
        if summary:
            bosses = frame.attach("Panel.MatchInfoTitle")["bossRegion"]
            layout = frame.attach("Screen.EnabledBond")
            core, (split_x, split_y), around = layout["bondRegion"], layout["groupSplit"], layout["aroundName"]
            for row in rows:
                x, y, _, _ = row.box
                if row.score < MIN_NAME_SCORE or not inside(bosses, x, y):
                    continue
                candidates = self.bosses.get(match_name(clean(row.text), self.bosses), [])
                ordinary = [key for key, data in candidates if data.get("hidden") is False]
                if len(ordinary) == 1:
                    match["bossId"] = ordinary[0]
            detected = []
            enabled = set()
            groups = [[], []]
            for row in rows:
                x, y, width, _ = row.box
                if row.score < MIN_NAME_SCORE or not inside(core, x, y):
                    continue
                candidates = self.core_bonds.get(match_name(clean(row.text), self.core_bonds), [])
                if len(candidates) != 1:
                    continue
                key = candidates[0][0]
                detected.append(key)
                center = x + width // 2
                if briefing:
                    # Row first, then left to right: OCR box heights jitter by a pixel or two within one printed row.
                    groups[int(center >= split_x)].append((0 if y < split_y else 1, center, key))
                if frame.hit("Screen.EnabledBond", roi=[max(0, center + around[0]), y + around[1], around[2], around[3]]):
                    enabled.add(key)
            cores = self.active_cores(mode)
            if cores and len(detected) == len(cores) and set(detected) == cores:
                if briefing and all(len(group) * 2 == len(cores) for group in groups):
                    group_ids = [[key for _, _, key in sorted(group)] for group in groups]
                    match["bondChoice"] = {"groups": group_ids, "picked": None}
                    if any(set(group) == enabled for group in group_ids):
                        match["disabledBonds"] = [key for key in detected if key not in enabled]
                elif not briefing and len(enabled) * 2 == len(cores):
                    match["disabledBonds"] = [key for key in detected if key not in enabled]
            return

        if not any("机变" in row.text for row in rows):
            return
        cards = []
        for row in sorted(rows, key=lambda item: (item.box[0], item.box[1])):
            entry = self.cards.get(clean(row.text), [])
            if len(entry) != 1:
                continue
            key, data = entry[0]
            card = {field: data.get(field) for field in CARD_FIELDS}
            card["id"] = key
            cards.append(card)
        if cards:
            match["spRound"] = True
            match["sp"] = {"cards": cards, "taken": None}
            incomplete.add("match.sp.cards")

    def control_price(self, frame: Frame, action: str, level: int | None, round_no: int | None,
                      mode: dict | None = None) -> int | None:
        if action == "refresh":
            price, _ = shop_refresh_quote(frame)
            if price is not None or self.shop_state is None:
                return price
            if self.shop_state.tactic_free_refreshes:
                return 0
            return self.refresh_base if type(self.refresh_base) is int and self.refresh_base >= 0 else None
        mode = mode or self.mode_records.get(self.mode_id_hint, {})
        price = known_upgrade_price(mode, self.shop_state, level, round_no)
        return price if price is not None else shop_upgrade_price(frame, level=level)

    def read_shop_update(self, frame: Frame, previous: dict, mode: dict, *,
                         allow_reward: bool = False) -> dict | None:
        if not frame.hit("Rest.Text") or not frame.hit("Shop.Expanded"):
            return None
        rnd = screen_integer(frame, "Round.Number", r"回合([0-9]+)")
        funds = screen_integer(frame, "Screen.Funds")
        if rnd != previous["match"]["round"] or funds is None:
            return None
        # Keep the map and regulation context, never replay a previous seat as
        # fresh measurements. Life is visible on the same preparation HUD.
        own = dict.fromkeys(SELF_FIELDS)
        own.update(funds=funds, lp=integer(frame.text("Screen.Life")), canReady=True)
        self.read_deployment(frame, own, previous["match"].get("stageId"), True, rnd, mode)
        if (own["deployCount"] is None
                or not allow_reward and own["deployCount"] != previous["self"]["deployCount"]):
            return None
        shop = own["shop"] = dict.fromkeys(SHOP_FIELDS)
        incomplete = set()
        self.read_shop(frame, shop, mode, incomplete, round_no=rnd)
        if not shop.get("slots") or (not allow_reward and (
                shop.get("rewardPhase") is not False or shop.get("rewardOffer")
                or shop.get("level") != previous["self"]["shop"].get("level"))):
            return None
        unread = {key for key in previous["unread"] if not key.startswith("self.")}
        unread.update(unread_fields(own, "self") | incomplete)
        return {"config": previous["config"], "match": dict(previous["match"], round=rnd),
                "self": own, "unread": sorted(unread)}

    def read_shop(self, frame: Frame, shop: dict, mode: dict, incomplete: set[str], *,
                  round_no: int | None = None) -> bool:
        expanded = frame.hit("Shop.Expanded")
        if report := getattr(self, "report_recognition", None):
            report("view", expanded=expanded)
        shop["level"] = self.shop_level_hint
        if shop["level"] is None:
            shop["level"] = expanded_shop_level(frame, self) if expanded else tier(frame.text("Screen.ShopLevelCollapsed"))
        shop["maxLevel"] = mode.get("maxShopLevel")
        if not expanded:
            return False
        if shop_upgrade_pending(frame):
            shop["levelPreview"] = True
            return True
        shop["upgradePrice"] = self.control_price(frame, "level", shop["level"], round_no, mode)
        shop["refreshPrice"], shop["freeRefreshes"] = shop_refresh_quote(frame)
        # Only shortcut a clear offer to freeze. The action still reads the
        # actual button, including both variants of the unfreeze label.
        shop["frozen"] = False if frame.hit("Shop.FreezeLabel") else shop_frozen(frame)
        if shop["frozen"] is None and frame.hit("Shop.FreezeEnabledColor"):
            # Detection can join the snowflake icon to the text. Read the
            # complete label without detection, only for this observation.
            label = frame.text("Shop.FreezeText", only_rec=True, min_score=.93)
            if clean(label) == "冻结":
                shop["frozen"] = False
        phase = shop_reward_phase(frame, self)
        shop["rewardPhase"] = phase
        if phase is True:
            shop["rewardPending"] = True
        output = self.read_shop_row(frame, mode, shop["level"], phase, round_no=round_no)
        if output is None:
            return True
        if any(value is None for value in output):
            incomplete.add("self.shop.slots")
        shop["slots"] = output
        choices = shop_reward_choices(output, reward_phase=phase is True)
        if choices:
            shop["rewardOffer"] = {"slots": [card for _, card in choices]}
        return True

    def read_shop_row(self, frame: Frame, mode: dict, level: int | None, phase: bool | None, *,
                      round_no: int | None = None) -> list[dict | None] | None:
        frame.shop_evidence = {}
        positions = self.shop_positions(mode, level, image=frame.image)
        if positions is None:
            frame.shop_in_motion = True
            return None
        if not positions:
            return None
        paid = phase is False
        row = getattr(frame, "paid_shop", None)
        known = row.project(self, frame, mode, round_no, level, positions) if paid and row else {}
        return self.read_shop_slots(frame, positions, reward_phase=phase is True,
                                    paid_mode=mode if paid else None, known=known)

    def read_shop_slots(self, frame: Frame, positions: list[dict], *, reward_kind: str | None = None,
                        reward_phase: bool = False, paid_mode: dict | None = None,
                        known: dict[int, dict] | None = None) -> list[dict | None]:
        output = [None] * len(positions)
        for position in positions:
            index = position["engineIndex"]
            if known and index in known:
                card = known[index]
                evidence = {"source": "ledger"}
                if not card.get("sold") and card.get("price") is None:
                    # Discounts can change independently of the portrait.
                    price = shop_card_price(frame, position["priceROI"])
                    card["price"] = evidence["price"] = price
                frame.shop_evidence[str(index)] = evidence
                output[index] = card
            else:
                output[index] = self.read_shop_slot(frame, position, reward_kind=reward_kind,
                                                    reward_phase=reward_phase, paid_mode=paid_mode,
                                                    positions=positions)
        if report := getattr(self, "report_recognition", None):
            cells = []
            for pos in positions:
                index = pos["engineIndex"]
                card = output[index] or {}
                raw = getattr(frame, "shop_evidence", {}).get(str(index), {})
                item = self.shop_catalog.get(card.get("kind"), {}).get(card.get("id")) or {}
                cells.append(dict(point=pos["center"], name=raw.get("text") if raw.get("source") == "ocr"
                                  else item.get("name"), sold=card.get("sold"), price=card.get("price"),
                                  source=raw.get("source")))
            report("recognition", source="shop", cells=cells)
        return output

    def shop_positions(self, mode: dict, level: int | None, *, image=None) -> list[dict] | None:
        shop = self.slots.get("shop", {})
        level_key = str(level)
        layout_key = shop.get("layoutAliases", {}).get(level_key, level_key)
        positions = shop.get("layouts", {}).get(layout_key, [])
        expected = mode.get("shopSlots", {}).get(level_key)
        if not expected or len(positions) != sum(Counter(expected).values()):
            return []
        indices = {row["engineIndex"] for row in positions}
        return aligned_shop_positions(image, positions) if indices == set(range(len(positions))) else []

    def shop_face_roi(self, position: dict, *, reward: bool = False) -> list[int]:
        shop = self.slots["shop"]
        left, top, width, height = shop["classifierROI"]
        if reward:
            top += shop["rewardOffsetY"]
        return [position["center"][0] + left, top, width, height]

    def fixed_shop_price(self, kind: str, key: str | None, mode: dict | None) -> int | None:
        row = self.shop_catalog[kind].get(key)
        if not mode or not row:
            return None
        band_known = self.band_id_hint in self.bands
        if kind == "item":
            # 天空盒 can set a pending discount, and “追随者们” can draft its command.
            if not band_known or self.band_id_hint in {"band_price", "band_random"}:
                return None
            price = row.get("price")
            return price if type(price) is int and price >= 0 else None

        bonds = row.get("bonds") or ()
        if (not self.visi_disabled_hint and "visiShip" not in (mode.get("inactiveBondIds") or ())
                and (not self.visi_discount_bond or not bonds or self.visi_discount_bond in bonds)):
            return None  # 远见's discount can persist after its bond deactivates.
        if (not band_known or self.band_id_hint in {"band_kjerag", "band_random"}) and (not bonds or "kjeragShip" in bonds):
            return None
        override = (mode.get("economy", {}).get("chessPrice") or {}).get(str(row["tier"]), {}).get("normal")
        price = override if type(override) is int and override >= 0 else row.get("price")
        if type(price) is not int or price < 0:
            return None
        for trait_id in row.get("garrisonIds") or ():
            trait = self.garrisons.get(trait_id)
            if trait is None:
                return None
            if trait.get("eventType") == "SERVER_PRICE" and trait.get("effectKey") == "SERVER_CHESS_PRICE":
                discount = trait.get("bb", {}).get("price")
                if type(discount) is not int:
                    return None
                price = max(0, price - discount)
        return price

    def bind_stand_ins(self, saved: dict[str, str]):
        """Rebuild the detail index for this match, including golden variants."""
        for name in self.stand_in_names.values():
            self.shop_names.pop(name, None)
        self.stand_in_names.clear()
        self.stand_ins = saved
        for key, name in saved.items():
            if key in self.stand_in_slots.get(name, ()) and key in self.shop_catalog["chess"]:
                self._index_stand_in(name, key)

    def _index_stand_in(self, name, key):
        row = self.shop_catalog["chess"][key]
        entries = self.shop_names.setdefault(name, [])
        for entry in self.shop_names[clean(row["name"])]:
            kind, variant, _ = entry
            if kind == "chess" and variant in (key, row.get("goldenId")) and entry not in entries:
                self.stand_in_names[variant] = name
                entries.append(entry)

    def card_bonds(self, row: dict) -> set:
        return {self.bond_labels.get(b) for b in row.get("bonds", ())}

    @staticmethod
    def shop_badge(frame: Frame, position: dict) -> int | None:
        # The tall price strip below the badge makes OCR drop the I in VI.
        left, top, w, h = position["tierROI"]
        badge = [left + 1, top, w - 2, min(h, round(w * .85))]
        level = tier(frame.text("Screen.ShopCardTier", roi=badge))
        if level is None:
            # Paid cards sit slightly lower than reward cards.
            centered = [left + 1, top + (h - w) // 2, w - 2, min(h, w - 2)]
            level = tier(frame.text("Screen.ShopCardTier", roi=centered, min_score=0.90))
        return level or tier(frame.text("Screen.ShopCardTier", roi=position["tierROI"]))

    @staticmethod
    def shop_bond_roi(position: dict) -> list[int]:
        # Bond labels sit directly above the name on both HUD scales.
        x, y, width, height = position["nameROI"]
        return [x - round(width * .025), y - 2 * height - 1, round(width * 1.04), 2 * height - 1]

    def reward_operator(self, frame: Frame, position: dict) -> str | None:
        # An unreadable title alone cannot identify a reward. Require a unique
        # full bond set and a matching tier, without overriding known stand-ins.
        rows = frame.rows("Screen.ShopCardTier", roi=self.shop_bond_roi(position), only_rec=False, threshold=0.0)
        labels = {clean(row.text) for row in rows if row.score >= 0.95}
        if len(labels) < 2 or len(labels) != len(rows) or not labels <= self.bonds.keys():
            return None
        level = self.shop_badge(frame, position)
        if level is None:
            return None
        # A missing label must not turn a longer bond list into a unique match.
        candidates = [key for key, row in self.shop_catalog["chess"].items()
                      if row.get("tier") == level and labels <= self.card_bonds(row)]
        if len(candidates) != 1 or candidates[0] in self.stand_ins:
            return None
        key = candidates[0]
        return key if self.card_bonds(self.shop_catalog["chess"][key]) == labels else None

    def faces_tell_stand_ins(self, frame: Frame) -> bool:
        """Whether every active stand-in has its own portrait class."""
        labels = frame.data("Shop.Face")["recognition"]["param"]["labels"]
        return self.stand_in_slots.keys() <= {name for face, name in self.stand_in_faces.items() if face in labels}

    def stand_in_slot(self, frame: Frame, name: str, position: dict) -> str | None:
        # One backup name can represent multiple operators, even within the same match.
        level = self.shop_badge(frame, position)
        missing_badge = level is None
        if missing_badge and name in self.stand_ins.values():
            # Two wider crops of a dim badge can confirm a known substitute.
            # Do not infer a new mapping from this fallback.
            x, top, w, h = position["tierROI"]
            pad = round(w / 5)
            first = [x - pad, top + round(h * .2), w + 2 * pad, h // 2]
            second = [x - pad, top + h // 8, w + 2 * pad, h - h // 8]
            value = tier(frame.text("Screen.ShopCardTier", roi=first, min_score=.95))
            if value and value == tier(frame.text("Screen.ShopCardTier", roi=second, min_score=.90)):
                level = value
            elif value is None:
                # Trim the price strip and keep the full width of the Roman
                # numeral. Both crops must agree for a known substitute.
                top += round(h * .2)
                narrow = [x + 1, top, w + 2, h // 2]
                wide = [x - 1, top, w + 6, h // 2]
                value = tier(frame.text("Screen.ShopCardTier", roi=narrow, min_score=.93))
                if value and value == tier(frame.text("Screen.ShopCardTier", roi=wide, min_score=.80)):
                    level = value
        _, y, _, height = position["nameROI"]
        roi = self.shop_bond_roi(position)
        rows = frame.rows("Screen.ShopCardTier", roi=roi, only_rec=False)
        labels = {clean(r.text) for r in rows if r.score >= MIN_NAME_SCORE} & self.bonds.keys()
        # A larger detection area helps with isolated one-character labels.
        expanded = [roi[0], roi[1] - height, roi[2], roi[3] + height]
        if not labels:
            rows = frame.rows("Screen.ShopCardTier", roi=expanded, only_rec=False)
            expanded = [roi[0] - 2, y - 3 * height, roi[2] + 4, 3 * height]
            labels = {clean(r.text) for r in rows if r.score >= MIN_NAME_SCORE} & self.bonds.keys()
            if not labels:
                return None
        catalog = self.shop_catalog["chess"]
        candidates = {key: self.card_bonds(catalog[key]) for key in self.stand_in_slots[name]
                      if key in catalog and (level is None or catalog[key].get("tier") == level)}
        slots = [key for key, bonds in candidates.items() if labels <= bonds]
        if level is None:
            # A missed tier badge must not create a new mapping. Require a complete,
            # unique multi-bond match across all tiers and a prior observation.
            if (len(labels) < 2 or len(slots) != 1 or candidates[slots[0]] != labels
                    or self.stand_ins.get(slots[0]) != name):
                return None
        if len(slots) > 1:
            # A single bond may also be a subset of a longer list. Require a
            # unique exact set and corroborate it on a taller crop of this frame.
            slots = [key for key in slots if candidates[key] == labels]
            if len(slots) != 1:
                return None
            check = frame.rows("Screen.ShopCardTier", roi=expanded, only_rec=False, threshold=0.0)
            if (any(r.score < MIN_NAME_SCORE or clean(r.text) not in labels for r in (*rows, *check))
                    or {clean(r.text) for r in check} != labels):
                return None
        if len(slots) != 1:
            return None
        key = slots[0]
        if missing_badge and self.stand_ins.get(key) != name:
            return None
        if self.stand_ins.get(key, name) != name:
            return None
        self.stand_ins[key] = name
        self._index_stand_in(name, key)
        return key

    def template_reward_card(self, frame: Frame, position: dict, evidence: dict) -> dict | None:
        hit = self.reward_templates.match(frame, position)
        if hit is None:
            return None
        evidence.update(source="reward_template", template=hit.template, label=hit.label,
                        similarity=hit.similarity, margin=hit.margin, price=0)
        if not hit.accepted:
            evidence["reason"] = "weak_match"
            return None
        key = self.templates.keys.get(("chess", hit.label))
        if not key or key in self.stand_ins:
            evidence["reason"] = "unresolved_id"
            return None
        return {"kind": "chess", "id": key, "price": 0, "sold": False, "frozen": None}

    def read_shop_slot(self, frame: Frame, position: dict, *, reward_kind: str | None = None,
                       reward_phase: bool = False, paid_mode: dict | None = None,
                       positions: list[dict] | None = None) -> dict | None:
        evidence = {}
        if hasattr(frame, "shop_evidence"):
            frame.shop_evidence[str(position["engineIndex"])] = evidence
        price_roi = position["priceROI"]
        # A cursor on a blank tile can look like equipment. Ignore the empty
        # prefix only after verifying the right-aligned reward layout.
        controls = shop_controls(frame) if reward_phase else None
        count = controls.reward_slots if controls else 0
        if count and positions and position["screenIndex"] < len(positions) - count:
            evidence.update(source="reward_layout")
            sold = True
        else:
            sold = position.get("soldROI") and frame.shop_sold(position["soldROI"])
        if not sold and controls is not None and reward_kind in (None, "chess"):
            # Gold animation can hide the face while leaving the name visible.
            hit = self.templates.operator_card(frame.image, self.shop_face_roi(position, reward=True),
                                               position, self.stand_ins, self.stand_in_faces,
                                               reward=True, offset=controls.offset)
            if hit:
                evidence.update(source="template", template=hit.feature, price=0,
                                similarity=hit.similarity, margin=hit.margin)
                return {"kind": "chess", "id": hit.key, "price": 0, "sold": False, "frozen": None}
        if sold:
            return {"kind": None, "id": None, "price": None, "sold": True, "frozen": None}
        rewards = self.reward_templates
        if reward_phase and rewards.banks and rewards.roi and reward_kind in (None, "chess"):
            # Use the same row evidence for discovery and pre-click verification.
            # An expected kind cannot turn a weak row into a template row.
            if rewards.visible(frame) or rewards.operator_row(frame, positions or [position]):
                if rewards.empty(frame, position):
                    return {"kind": None, "id": None, "price": None, "sold": True, "frozen": None}
                return self.template_reward_card(frame, position, evidence)
        if reward_phase:
            price = 0
        else:
            price = None if paid_mode else shop_card_price(frame, price_roi)
            if price == 0 and not frame.hit("Screen.ShopRewardBadge", roi=price_roi):
                price = None
        face_roi = self.shop_face_roi(position, reward=reward_phase)
        artwork = None
        if paid_mode and not reward_phase and not reward_kind:
            artwork = self.templates.identify(frame.image, face_roi, position.get("kind"), self.stand_ins)
            # Upgrading can insert empty slots ahead of the old item. Only the
            # first live card after that empty prefix can use the item template.
            if positions and position.get("kind") == "chess" and not (artwork and artwork.accepted):
                prefix = positions[:position["screenIndex"]]
                if prefix and all(p.get("soldROI") and frame.shop_sold(p["soldROI"]) for p in prefix):
                    item = self.templates.identify(frame.image, face_roi, "item", self.stand_ins)
                    if item and item.accepted:
                        artwork = item
        elif not paid_mode and reward_kind in (None, "item"):
            # An icon can identify an offer, never its price or the reward phase.
            artwork = self.templates.item_card(frame.image, face_roi, reward_phase)
        kind_hint = reward_kind or position.get("kind")
        matched = artwork is not None and artwork.accepted
        if matched:
            key, raw_name, score = artwork.key, "", None
        else:
            key, raw_name, score = card_identity(frame, position["nameROI"], kind=kind_hint,
                                                 face_roi=face_roi, faces=self.face_keys, stand_ins=self.stand_in_faces)
        # A weak match alone cannot select a card. Independent agreement with
        # the classifier can still avoid a redundant name read.
        agreed = artwork and key == artwork.key and score is not None and score >= .95
        # A dim portrait can classify as a cheap item in a chess slot.
        # Upgrades can also shift real items, so resolve conflicts by name
        # on this frame. Reward rows have a different layout.
        if key and not (matched or agreed):
            kind = self.offer_kinds[key]
            conflict = paid_mode is not None and position.get("kind") not in (None, kind)
            need_name = bool(self.stand_in_slots and kind == "chess")
            if reward_phase and kind == "item" and self.templates.item_icons:
                # Gold flashes can classify as equipment. When artwork did
                # not confirm it, allow the same exact-name check as above.
                need_name = True
            if (need_name and not conflict and paid_mode and not reward_phase
                    and score is not None and score >= .95 and self.faces_tell_stand_ins(frame)):
                # Only a readable price matching a known quote can corroborate a portrait.
                fixed = self.fixed_shop_price(kind, key, paid_mode)
                need_name = fixed is None or shop_card_price(frame, price_roi) != fixed
            if conflict or need_name:
                displayed, confidence = card_name(frame, position["nameROI"], kind_hint)
                # Bloom can swap two portraits of the same kind between the
                # decision and purchase frames. Prefer a unique, exact name.
                matches = self.offer_names.get(displayed, ())
                mismatch = confidence >= .95 and len(matches) == 1 and matches[0][0] != key
                if displayed and (conflict or displayed in self.stand_in_slots or mismatch):
                    key, raw_name, score = None, displayed, None
        name = clean(raw_name)
        if (not key and name and self.stand_in_slots and name not in self.stand_in_slots
                and name not in self.offer_names and position.get("kind") == "chess"):
            # Long stand-in titles can lose the last stroke on dim cards.
            # Require an exact title and the usual tier/bond resolution below.
            x, y, w, h = position["nameROI"]
            pad = round(h / 10)
            title, confidence = card_name(frame, [x - pad, y, w + 2 * pad, h], "chess")
            if confidence >= .95 and title in self.stand_in_slots:
                evidence["rejectedText"] = raw_name
                name, score = title, None
        if key:
            if matched:
                evidence.update(source="template", price=price)
            else:
                evidence.update(source="model", confidence=score, price=price)
            if artwork and artwork.key == key:
                evidence.update(similarity=artwork.similarity, margin=artwork.margin)
                if artwork.feature:
                    evidence["template"] = ("item_" if self.offer_kinds[key] == "item" else "") + artwork.feature
        elif name in self.stand_in_slots:
            # Similar portraits can represent distinct stand-ins. Prefer an
            # exact, confident title when available, then resolve the slot.
            if score is not None:
                title, _ = card_name(frame, position["nameROI"], "chess")
                if title in self.stand_in_slots and title != name:
                    name, score = title, None
            if score is None:
                evidence.update(source="ocr", text=name, price=price)
            else:
                evidence.update(source="model", text=name, confidence=score, price=price)
            key = self.stand_in_slot(frame, name, position)
            if not key:
                return None
        if key:
            kind = self.offer_kinds[key]
            if paid_mode and price != 0:
                price = self.fixed_shop_price(kind, key, paid_mode)
                if price is None:
                    price = shop_card_price(frame, price_roi)
                    evidence["price"] = price
            return {"kind": kind, "id": key, "price": price, "sold": False, "frozen": None}
        evidence.update(source="ocr", text=raw_name, price=price)
        names = self.offer_names
        if name not in names and shop_confirm_box(frame, position):
            detail = {detail_name(row.text) for row in frame.rows("Board.CarriedName") if row.score >= MIN_NAME_SCORE}
            detail.intersection_update(names)
            if len(detail) == 1:
                name = detail.pop()
                evidence.update(source="details", text=name, buttonText=raw_name)
        candidates = names.get(match_name(name, names, approximate=False), [])
        if not candidates and artwork and position.get("kind") == "item" and name:
            # Dim cards lose strokes near the edge of the name strip. A weak icon
            # match needs an exact, unique title from a second crop of this frame.
            x, y, w, h = position["nameROI"]
            title, _ = card_name(frame, [x, y + round(h / 8), w, h], "item")
            exact = names.get(title, ())
            if len(exact) == 1 and exact[0][0] == artwork.key:
                candidates = exact
                evidence.update(text=title, rejectedText=raw_name, similarity=artwork.similarity,
                                margin=artwork.margin)
        if not candidates and reward_phase and reward_kind in (None, "chess"):
            if key := self.reward_operator(frame, position):
                evidence.update(source="bonds", rejectedText=evidence.pop("text"),
                                tier=self.shop_catalog["chess"][key]["tier"])
                return {"kind": "chess", "id": key, "price": 0, "sold": False, "frozen": None}
        # Outside confirmed rewards, preserve the classifier and exact OCR.
        # Never infer a price from art.
        if (not candidates and not reward_phase and reward_kind in (None, "chess")
                and position.get("kind") == "chess"):
            hit = self.templates.operator_card(frame.image, face_roi, position,
                                               self.stand_ins, self.stand_in_faces)
            if hit:
                candidates = [(hit.key, self.shop_catalog["chess"][hit.key])]
                evidence.update(source="template", template=hit.feature, rejectedText=evidence.pop("text"),
                                similarity=hit.similarity, margin=hit.margin)
        if paid_mode and not candidates and name:
            price = shop_card_price(frame, price_roi)
        fuzzy = not candidates and price is not None and bool(name)
        if fuzzy or len({data.get("tier") for _, data in candidates}) > 1:
            level = tier(frame.text("Screen.ShopCardTier", roi=position["tierROI"]))
            evidence["tier"] = level
            if level is None:
                return None
            if fuzzy:
                constrained = self.shop_by_tier_price.get((level, price), {})
                candidates = constrained.get(match_name(name, constrained), [])
            else:
                candidates = [(key, data) for key, data in candidates if data.get("tier") == level]
        key = candidates[0][0] if len(candidates) == 1 else None
        kind = self.offer_kinds.get(key)
        if not candidates and (price != 0 or reward_phase):
            return None
        if paid_mode and key and price is None:
            price = self.fixed_shop_price(kind, key, paid_mode)
            if price is None:
                price = shop_card_price(frame, price_roi)
                evidence["price"] = price
        return {"kind": kind, "id": key, "price": price, "sold": False, "frozen": None}


class ScreenRecognition(CustomRecognition):
    def __init__(self, reader: Reader, *, rack_visible: bool = False,
                 shop_update: tuple[dict, dict] | None = None, paid_shop: PaidShop | None = None,
                 bond_baseline: tuple[int, str, int | None] | None = None):
        super().__init__()
        self.reader = reader
        self.rack_visible = rack_visible
        self.paid_shop = paid_shop
        self.waited_for_phase = False
        self.shop_update = shop_update
        self.bond_baseline = bond_baseline
        self.shop_frame = None

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg):
        hit = (0, 0, 1, 1)
        try:
            frame = Frame(context, argv.image, rack_visible=self.rack_visible)
            frame.bond_baseline = self.bond_baseline
            # Rack controls settle before the cards. Reject a moving row before
            # spending the preparation scene's time budget on HUD and bond OCR.
            level = getattr(self.reader, "shop_level_hint", None)
            if self.rack_visible and level is not None:
                mode = self.reader.mode_records.get(self.reader.mode_id_hint, {})
                if self.reader.shop_positions(mode, level, image=frame.image) is None:
                    return None
            result = recognize(self.reader, frame, shop_update=self.shop_update, paid_shop=self.paid_shop,
                               wait_for_phase=not self.waited_for_phase)
            if result.route == "wait_phase":
                self.waited_for_phase = True
            if result.state is None:
                return None
            # The entry owns the wait. Use the unread fields of this same frame.
            params = json.loads(argv.custom_recognition_param or "null") or {}
            if any(key in result.state.get("unread", ()) for key in params.get("required", ())):
                return None
            return self.AnalyzeResult(hit, self.observation(frame, result))
        except (OSError, RuntimeError, ValueError) as error:
            return self.AnalyzeResult(hit, {"error": str(error)})

    def observation(self, frame: Frame, observation: Observation) -> dict:
        state = observation.state
        result = {"state": state, "lpCarried": observation.route in ("refresh", "reward")}
        if observation.shop_evidence is not None:
            result["shopEvidence"] = observation.shop_evidence
            self.shop_frame = frame.image
            if samples := getattr(self.reader, "rack_samples", None):
                samples.save(samples.capture(frame, state["match"].get("round"),
                                             state["self"].get("funds"), "shop"))
        return result

    def publish(self, result, *, missing_reward=False):
        report_shop(self.reader, result, self.shop_frame, missing_reward=missing_reward)


def read_screen(tasker: Tasker, reader: Reader, *, shop_update: tuple[dict, dict] | None = None,
                entry: str = "ReadScreen", paid_shop: PaidShop | None = None,
                bond_baseline: tuple[int, str, int | None] | None = None) -> dict:
    reader.preparation_frame = (None, None)
    reader.bench_frame = None
    # Screen.PrepObservation evaluates Scene.RackVisible on this very image before Screen.PrepState.
    recognition = ScreenRecognition(reader, rack_visible=entry == "Screen.ReadPreparation",
                                    shop_update=shop_update, paid_shop=paid_shop, bond_baseline=bond_baseline)
    with task_recognition(tasker, "ArkReadScreen", recognition):
        job = run_task(tasker, entry)
    result = completed_data(job.nodes, "Screen.Read", "Screen.PrepObservation", "Screen.RosterObservation")
    if not job.succeeded or result is None or result.get("state") is None:
        raise RuntimeError((result or {}).get("error") or "MaaFramework ReadScreen did not return a ScreenState")
    recognition.publish(result)
    reader.lp_carried = result.get("lpCarried", False)
    if entry == "Screen.ReadPreparation" and recognition.shop_frame is not None:
        # Bind the frame to this observation only. Pixels never enter ScreenState or checkpoints.
        reader.preparation_frame = (result["state"], recognition.shop_frame.copy())
    return result["state"]
