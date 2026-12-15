"""Read one 1280×720 ArkHarness ScreenState without sending game input."""

import argparse
import json
import logging
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import numpy as np
from maa.context import Context
from maa.custom_recognition import CustomRecognition
from maa.tasker import Tasker
from PIL import Image

from .navigation.bounty import MULTI_SLOTS, SLOTS as BOUNTY_SLOTS, BountyCatalog
from ..catalog import NEWSIM_VERSION
from ..config import settings
from ..core.shop_derive import known_upgrade_price
from .capture import add_session_args, save_board_sample, session
from .native import CHECK_NUMBER_BELOW, MIN_NAME_SCORE, MIN_NUMBER_SCORE, Frame, OfflineController, completed_data
from .recognition.names import match_name
from .recognition.shop_audit import report_shop
from .session import run as run_task, task_recognition
from .recognition.shop_portraits import card_identity, encode_portrait, save_portraits


ROOT = Path(__file__).resolve().parents[2]
LOGGER = logging.getLogger(__name__)
SHOP_TIER_BADGES = {f"Shop.CardTier.{number}": number for number in range(1, 7)}
SHOP_LEVEL_BADGES = {f"Shop.LevelBadge.{number}": number for number in range(1, 7)}
SHOP_PORTRAITS = ROOT / "resource/image/portrait"
CATALOG = settings("paths").catalog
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


def shop_reward_phase(frame: Frame) -> bool | None:
    """Classify the freeze button on an already verified expanded shop."""
    if frame.hit("Shop.FreezeDisabledColor"):
        return True
    if frame.hit("Shop.FreezeEnabledColor"):
        return False
    return None


def shop_reward_choices(slots: list[dict | None], *, min_cards: int = 3,
                        kind: str = "chess", reward_phase: bool = False) -> list[tuple[int, dict]]:
    """Identify free rewards of the expected kind and their engine slots."""
    if not reward_phase and any(slot is None for slot in slots):
        return []
    choices = [(index, slot) for index, slot in enumerate(slots) if slot is not None and not slot["sold"]]
    if reward_phase:
        if any((card["price"] or 0) > 0 or (card["kind"] == kind and card["price"] is None)
               for _, card in choices):
            return []
        choices = [(index, card) for index, card in choices if card["kind"] == kind and card["price"] == 0]
    if not min_cards <= len(choices) <= 3 or any(card["kind"] != kind or card["price"] != 0
                                                 for _, card in choices):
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
    if not text and node == "Screen.Funds" and not override and frame.hit("Screen.FundsZero"):
        text = "0"
    return integer(text, pattern)


def tier(text: str) -> int | None:
    label = clean(unicodedata.normalize("NFKC", text)).upper()
    number = integer(label)
    return number if number in ROMAN.values() else ROMAN.get(label)


def shop_card_tier(frame: Frame, roi: list[int]) -> int | None:
    x, y, width, _ = roi
    # The badge slides horizontally while the shop opens.
    search = [x - 6, y + 2, width + 12, 24]
    badge = frame.first_hit("Shop.CardTierBadge", overrides={name: {"roi": search} for name in SHOP_TIER_BADGES})
    return SHOP_TIER_BADGES.get(badge) or tier(frame.text("Screen.ShopCardTier", roi=roi))


def inside(region: list[int], x: int, y: int) -> bool:
    left, top, width, height = region
    return left <= x < left + width and top <= y <= top + height


def upgrade_index(level: int) -> int:
    """Upgrade card position: 0 (left) for levels IV to VI, 1 for II and III, 2 (right) for I."""
    return 2 if level == 1 else 1 if level <= 3 else 0


def shop_upgrade_index(frame: Frame) -> int | None:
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


def expanded_shop_level(frame: Frame) -> int | None:
    if level := SHOP_LEVEL_BADGES.get(frame.first_hit("Shop.LevelBadge")):
        return level
    index = shop_upgrade_index(frame)
    if index is None:
        return None
    # II and III share the same position. A narrow center strip distinguishes their printed strokes.
    if index == 1 and frame.hit("Screen.ShopLevelStroke.Left") and frame.hit("Screen.ShopLevelStroke.Right"):
        return 3 if frame.hit("Screen.ShopLevelStroke.Center") else 2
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


def shop_refresh_price(frame: Frame) -> int | None:
    price = screen_integer(frame, "Screen.RefreshPrice")
    return 0 if price is None and frame.hit("Shop.FreeRefresh") else price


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


def chess_identity(reader: "Reader", frame: Frame) -> dict:
    identity = catalog_identity(reader, frame, "Board.CarriedName", "chess")
    if not identity["candidateIds"]:
        tokens = reader.tokens.get(identity["name"], [])
        if tokens:
            ids = [key for key, _ in tokens]
            token_id = ids[0] if len(ids) == 1 else None
            return {**identity, "kind": "token", "id": token_id, "baseId": token_id,
                    "candidateIds": ids}
    return identity


def normalize_item_description(text: str) -> str:
    return clean(unicodedata.normalize("NFKC", text)).replace(",", "").replace("。", "")


def item_description(rows) -> str:
    """Group OCR fragments by line before ordering them from left to right."""
    lines = []
    for row in sorted(rows, key=lambda r: r.box[1] + r.box[3] / 2):
        _, y, _, height = row.box
        center = y + height / 2
        if not lines or center - line_center > min(height, line_height) / 2:
            lines.append([])
            line_center, line_height = center, height
        lines[-1].append(row)
    text = "".join(row.text for line in lines for row in sorted(line, key=lambda r: r.box[0]))
    return normalize_item_description(text)


def catalog_identity(reader: "Reader", frame: Frame, node: str, kind: str) -> dict:
    if kind == "chess":
        rows = frame.rows(node, expected=reader.chess_detail_expected)
        names = {clean(row.text) for row in rows if row.score >= MIN_NAME_SCORE}
        names.intersection_update(reader.chess_detail_names)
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
        else:
            description = item_description(frame.rows("EquipmentRead.Description"))
            exact = [entry for entry in candidates if description and
                     normalize_item_description(entry[1].get("desc") or "") == description]
        if len(exact) == 1:
            candidates = exact
    ids = sorted({entity_id for entity_id, _ in candidates})
    bases = {row.get("baseId") or entity_id for entity_id, row in candidates}
    return {"name": name, "id": ids[0] if len(ids) == 1 else None,
            "baseId": next(iter(bases)) if len(bases) == 1 else None, "candidateIds": ids}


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
    shop_report = None
    shop_log_dir = None
    mode_id_hint: str | None = None
    stage_hint: str | None = None
    shop_level_hint: int | None = None
    shop_state = None
    deploy_cap_floor: int = 0
    reward_kind_hint: str | None = None
    band_id_hint: str | None = None
    visi_disabled_hint: bool = False

    def __init__(self, catalog: Path, slots: dict):
        self.slots = slots
        # Fixed-scale templates and the resizable ONNX input have separate calibrations.
        self.portrait_rois = slots.get("shop", {}).get("portraits") or {}
        config = read_json(catalog / "config.json")
        self.mode_records = config["modes"]
        self.refresh_base = config.get("economy", {}).get("refreshPrice", 1)
        self.modes = index_names(self.mode_records)
        is_newsim = (config.get("version") or {}).get("id") == NEWSIM_VERSION
        self.portrait_folder = SHOP_PORTRAITS / "newsim" if is_newsim else SHOP_PORTRAITS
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
        self.shop_names = {}
        self.shop_base_names = {"chess": {}, "item": {}}
        self.shop_catalog = {"chess": {}, "item": {}}
        self.offer_names = defaultdict(list)
        self.offer_kinds = {}
        self.shop_by_tier_price = defaultdict(dict)
        for kind, file in (("chess", "chess.json"), ("item", "items.json")):
            by_name = index_names(read_json(catalog / file))
            if kind == "chess":
                self.chess_detail_names = by_name.keys() | self.tokens.keys()
                self.chess_detail_expected = expected_names(self.chess_detail_names)
            for name, entries in by_name.items():
                self.shop_names.setdefault(name, []).extend((kind, key, row) for key, row in entries)
                # Keep hidden units in board details, never in shop/recruitment
                # candidates. Legacy portraits can duplicate a visible operator.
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
        self.face_keys = defaultdict(list)
        for key, row in self.shop_catalog["chess"].items():
            if row.get("charId"):
                self.face_keys[row["charId"]].append(key)
        for key in self.shop_catalog["item"]:
            self.face_keys[key].append(key)
        self.offer_expected = expected_names(self.offer_names)
        self.shop_name_expected = {kind: expected_names(names) for kind, names in self.shop_base_names.items()}
        raw_cards = read_json(catalog / "choices.json")["cards"]
        self.bounties = BountyCatalog(raw_cards.get("bounty", []))
        self.tactics = index_names({row["effectId"]: row for row in raw_cards.get("tactic", [])})
        self.cards = index_names({row["effectId"]: row for group in raw_cards.values()
                                  for row in group if row.get("effectId")})
        self.legacy_portraits = {}
        if self.portrait_rois and is_newsim and (CATALOG / "chess.json").is_file():
            legacy_chess = defaultdict(list)
            for key, row in read_json(CATALOG / "chess.json").items():
                if not row.get("isGolden") and row.get("charId"):
                    legacy_chess[row["charId"], row.get("name"), row.get("tier")].append(key)
            for key, row in self.shop_catalog["chess"].items():
                matches = legacy_chess[row.get("charId"), row.get("name"), row.get("tier")]
                if len(matches) == 1:
                    self.legacy_portraits[key] = matches[0]
            legacy_items_path = CATALOG / "items.json"
            legacy_items = read_json(legacy_items_path) if legacy_items_path.is_file() else {}
            for key, row in self.shop_catalog["item"].items():
                old = legacy_items.get(key)
                if old and all(row.get(field) == old.get(field) for field in ("name", "tier")):
                    self.legacy_portraits[key] = key
        self.refresh_portraits()

    def refresh_portraits(self):
        self.shop_portrait_ids = defaultdict(dict)
        if not self.portrait_rois:
            return
        legacy = {p.stem for p in SHOP_PORTRAITS.glob("*.png")}
        current = {p.stem for p in self.portrait_folder.glob("*.png")}
        for kind, rows in self.shop_catalog.items():
            for key, row in rows.items():
                paths = self.shop_portrait_ids[kind, row.get("tier")]
                if key in current:
                    template = self.portrait_folder / f"{key}.png"
                    paths[key] = template.relative_to(SHOP_PORTRAITS.parent).as_posix()
                elif (old := self.legacy_portraits.get(key)) in legacy:
                    paths[key] = f"portrait/{old}.png"

    def save_shop_portraits(self, portraits):
        save_portraits(self.portrait_folder, portraits)
        self.refresh_portraits()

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
        # Regulations 1–4 have one map and no distinct M01 landmark template.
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
                self.read_deployment(frame, own, match["stageId"], expanded)
                save_board_sample(frame, match["stageId"])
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
            state["equipmentOffers"] = [offer[0] for slot in range(len(BOUNTY_SLOTS))
                                        if (offer := self.equipment_offer(frame, slot))]
        elif scene in ("bountySelection", "tacticSelection"):
            match["round"] = screen_integer(frame, "Round.Number", r"回合([0-9]+)")
            match["spRound"] = True
            kind = "tactic" if scene == "tacticSelection" else "bounty"
            read_offer = self.tactic_offer if kind == "tactic" else self.bounties.offer
            multi = kind == "bounty" and frame.hit("Bounty.MultiTurn")
            offers = [read_offer(frame, slot) for slot in range(MULTI_SLOTS if multi else len(BOUNTY_SLOTS))]
            if any(offers):
                cards = [None] * len(offers)
                for slot, offer in enumerate(offers):
                    if offer:
                        data, _ = offer
                        card = {field: data.get(field) for field in CARD_FIELDS}
                        cards[slot] = {**card, "idx": slot, "kind": kind, "id": data["effectId"],
                                       "soldOut": multi and frame.hit(f"Bounty.MultiTaken{slot}")}
                match["sp"] = {"cards": cards, "taken": None}
            if not all(offers):
                incomplete.add("match.sp.cards")
        elif scene is None:
            self.read_panels(frame, match, incomplete, mode)

        state["unread"] = sorted((unread_fields(state) | incomplete) - known_absent)
        return state

    def tactic_offer(self, frame: Frame, slot: int) -> tuple[dict, tuple] | None:
        suffix = BOUNTY_SLOTS[slot]
        rows = sorted(frame.rows(f"Bounty.Name{suffix}"), key=lambda row: (row.box[1], row.box[0]))
        name = clean("".join(row.text for row in rows))
        candidates = self.tactics.get(name, [])
        if len(candidates) != 1:
            return None
        return candidates[0][1], tuple(rows[0].box)

    def equipment_offer(self, frame: Frame, slot: int) -> tuple[dict, tuple] | None:
        suffix = BOUNTY_SLOTS[slot]
        rows = sorted(frame.rows(f"Bounty.Name{suffix}"), key=lambda row: (row.box[1], row.box[0]))
        if not rows:
            return None
        name = clean("".join(row.text for row in rows))
        items = [(key, data) for kind, key, data in self.shop_names.get(name, ())
                 if kind == "item" and not data.get("isGolden")]
        if len(items) != 1:
            return None
        key, item = items[0]
        return {"idx": slot, "id": key, "name": name, "tier": item.get("tier"), "kind": item.get("kind")}, tuple(rows[0].box)

    def read_bonds(self, frame: Frame, scene: str, *, leader: bool = False) -> list[dict] | None:
        detail = scene == "bondDetail"
        prefix = "Leader" if leader else "Screen"
        if detail:
            records = [(frame.text("Screen.BondDetailName", min_score=MIN_NAME_SCORE), None)]
        else:
            records = [(frame.text(f"{prefix}.BondName", roi=box, min_score=MIN_NAME_SCORE), box)
                       for box in frame.bond_boxes(leader=leader)]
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

    def read_deployment(self, frame: Frame, own: dict, stage_id: str | None, expanded: bool) -> None:
        stage = self.stages.get(stage_id, {})
        cap = stage.get("options", {}).get("characterLimit")
        if cap is None:
            return
        cap = max(cap, self.deploy_cap_floor)
        # The limit is the stage's catalog value, so it does not depend on the remaining-count OCR succeeding.
        own["deployCap"] = cap
        remaining = screen_integer(frame, "Screen.DeployExpanded" if expanded else "Screen.DeployCollapsed")
        if remaining is not None and 0 <= remaining <= cap:
            own["deployCount"] = cap - remaining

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
            if self.shop_state is not None:
                free = self.shop_state.tactic_free_refreshes
                if type(free) is int and free > 0:
                    return 0
                if free == 0 and type(self.refresh_base) is int and self.refresh_base >= 0:
                    return self.refresh_base
            return shop_refresh_price(frame)
        mode = mode or self.mode_records.get(self.mode_id_hint, {})
        price = known_upgrade_price(mode, self.shop_state, level, round_no)
        return price if price is not None else shop_upgrade_price(frame, level=level)

    def read_shop(self, frame: Frame, shop: dict, mode: dict, incomplete: set[str], *,
                  round_no: int | None = None, verified_level: int | None = None) -> bool:
        expanded = frame.hit("Shop.Expanded")
        shop["level"] = verified_level if verified_level is not None else self.shop_level_hint
        if shop["level"] is None:
            shop["level"] = expanded_shop_level(frame) if expanded else tier(frame.text("Screen.ShopLevelCollapsed"))
        shop["maxLevel"] = mode.get("maxShopLevel")
        if not expanded:
            return False
        if frame.hit("Shop.ConfirmLevelText"):
            shop["levelPreview"] = True
            return True
        frame.shop_evidence = {}
        shop["upgradePrice"] = self.control_price(frame, "level", shop["level"], round_no, mode)
        shop["refreshPrice"] = self.control_price(frame, "refresh", shop["level"], round_no)
        shop["frozen"] = shop_frozen(frame)
        phase = shop_reward_phase(frame)
        shop["rewardPhase"] = phase
        if phase is True:
            shop["rewardPending"] = True
        positions = self.shop_positions(mode, shop["level"])
        if not positions:
            return True
        output = self.read_shop_slots(frame, positions, reward_kind=self.reward_kind_hint, reward_phase=phase is True,
                                      paid_mode=mode if phase is False and self.reward_kind_hint is None else None)
        if any(value is None for value in output):
            incomplete.add("self.shop.slots")
        shop["slots"] = output
        choices = shop_reward_choices(output, min_cards=1 if phase else 3, kind=self.reward_kind_hint or "chess",
                                      reward_phase=phase is True)
        if choices:
            shop["rewardOffer"] = {"slots": [card for _, card in choices]}
        return True

    def read_shop_slots(self, frame: Frame, positions: list[dict], *, reward_kind: str | None = None,
                        reward_phase: bool = False, paid_mode: dict | None = None) -> list[dict | None]:
        output = [None] * len(positions)
        for position in positions:
            output[position["engineIndex"]] = self.read_shop_slot(frame, position, reward_kind=reward_kind,
                                                                reward_phase=reward_phase, paid_mode=paid_mode)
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

    def shop_positions(self, mode: dict, level: int | None) -> list[dict]:
        shop = self.slots.get("shop", {})
        level_key = str(level)
        layout_key = shop.get("layoutAliases", {}).get(level_key, level_key)
        positions = shop.get("layouts", {}).get(layout_key, [])
        expected = mode.get("shopSlots", {}).get(level_key)
        if not expected or len(positions) != sum(Counter(expected).values()):
            return []
        indices = {row["engineIndex"] for row in positions}
        return positions if indices == set(range(len(positions))) else []

    def portrait_roi(self, position: dict, kind: str) -> list[int]:
        left, top, width, height = self.portrait_rois[kind]
        return [position["center"][0] + left, top, width, height]

    def shop_face_roi(self, position: dict, *, reward: bool = False) -> list[int]:
        shop = self.slots["shop"]
        left, top, width, height = shop["classifierROI"]
        if reward:
            top += shop["rewardOffsetY"]
        return [position["center"][0] + left, top, width, height]

    def shop_portraits(self, frame: Frame, shop: dict, known: frozenset[str], *, mode=None) -> dict[str, str]:
        slots = shop.get("slots")
        if (not slots or frame.scene() != "preparation"
                or frame.hit("Shop.ConfirmLevelText")):
            return {}
        phase = shop["rewardPhase"] if "rewardPhase" in shop else shop_reward_phase(frame)
        if phase is None or (phase is False and (shop.get("rewardPending") or shop.get("rewardOffer"))):
            return {}
        if all(not card or card["sold"] or not card.get("id") or card["id"] in known for card in slots):
            return {}
        positions = self.shop_positions(mode or self.read_mode(frame), shop["level"])
        if phase and any(shop_confirm_box(frame, position) for position in positions):
            return {}
        portraits = {}
        for position in positions:
            card = slots[position["engineIndex"]]
            if not card or card["sold"] or (key := card["id"]) is None:
                continue
            if key in known or key in portraits or (not phase and shop_confirm_box(frame, position)):
                continue
            if card["kind"] not in self.portrait_rois or (phase and card["price"] != 0):
                continue
            badge = "Screen.ShopRewardBadge" if phase else "Shop.PortraitLit"
            if not frame.hit(badge, roi=position["priceROI"]):
                continue
            name = clean(frame.text("Screen.ShopCardName", roi=position["nameROI"], min_score=MIN_NAME_SCORE,
                                    expected=self.shop_name_expected[card["kind"]]))
            exact = self.shop_base_names.get(card["kind"], {}).get(name, ())
            if len(exact) == 1 and exact[0][0] == key:
                if png := encode_portrait(frame.image, self.portrait_roi(position, card["kind"])):
                    portraits[key] = png
        return portraits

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

    def read_shop_slot(self, frame: Frame, position: dict, *, reward_kind: str | None = None,
                       reward_phase: bool = False, paid_mode: dict | None = None) -> dict | None:
        evidence = {}
        if hasattr(frame, "shop_evidence"):
            frame.shop_evidence[str(position["engineIndex"])] = evidence
        price_roi = position["priceROI"]
        if position.get("soldROI") and frame.hit("Screen.ShopSold", roi=position["soldROI"]):
            return {"kind": None, "id": None, "price": None, "sold": True, "frozen": None}
        if reward_phase:
            price = 0
        else:
            price = None if paid_mode else screen_integer(frame, "Screen.ShopCardPrice", roi=price_roi)
            if price == 0 and not frame.hit("Screen.ShopRewardBadge", roi=price_roi):
                price = None
        rois = {k: self.portrait_roi(position, k) for k in self.portrait_rois}
        level = shop_card_tier(frame, position["tierROI"]) if rois else None
        portraits = {k: self.shop_portrait_ids.get((k, level), {}) for k in rois}
        key, raw_name, score = card_identity(
            frame, rois, portraits, position["nameROI"], self.offer_expected,
            face_roi=self.shop_face_roi(position, reward=reward_phase), faces=self.face_keys)
        if score is not None:
            evidence.update(source="model", confidence=score)
        elif rois:
            evidence["tier"] = level
        if key:
            kind = self.offer_kinds[key]
            evidence.setdefault("source", "portrait")
            evidence["price"] = price
            if paid_mode and price != 0:
                price = self.fixed_shop_price(kind, key, paid_mode)
                if price is None:
                    price = screen_integer(frame, "Screen.ShopCardPrice", roi=price_roi)
                    evidence["price"] = price
            return {"kind": kind, "id": key, "price": price, "sold": False, "frozen": None}
        evidence.update(source="ocr", text=raw_name, price=price)
        name = clean(raw_name)
        names = self.offer_names
        if name not in names and shop_confirm_box(frame, position):
            detail = {clean(row.text) for row in frame.rows("Board.CarriedName") if row.score >= MIN_NAME_SCORE}
            detail.intersection_update(names)
            if len(detail) == 1:
                name = detail.pop()
        candidates = names.get(match_name(name, names, approximate=False), [])
        if paid_mode and not candidates and name:
            price = screen_integer(frame, "Screen.ShopCardPrice", roi=price_roi)
        fuzzy = not candidates and price is not None and bool(name)
        if not rois and (fuzzy or len({data.get("tier") for _, data in candidates}) > 1):
            level = tier(frame.text("Screen.ShopCardTier", roi=position["tierROI"]))
            evidence["tier"] = level
        if fuzzy:
            if level is not None:
                constrained = self.shop_by_tier_price.get((level, price), {})
                candidates = constrained.get(match_name(name, constrained), [])
        if len({data.get("tier") for _, data in candidates}) > 1:
            if level is None:
                return None
            candidates = [(key, data) for key, data in candidates if data.get("tier") == level]
        key = candidates[0][0] if len(candidates) == 1 else None
        kind = self.offer_kinds.get(key)
        if rois:
            if key is None:
                LOGGER.warning("Shop card unresolved: screen slot=%s kind=%s tier=%s templates=%d OCR name=%r",
                               position["screenIndex"], kind, level, sum(map(len, portraits.values())), name)
            else:
                LOGGER.debug("Shop card read by OCR: screen slot=%s name=%r id=%s",
                             position["screenIndex"], name, key)
        if not candidates and (price != 0 or reward_phase):
            return None
        if paid_mode and key and price is None:
            price = self.fixed_shop_price(kind, key, paid_mode)
            if price is None:
                price = screen_integer(frame, "Screen.ShopCardPrice", roi=price_roi)
                evidence["price"] = price
        return {"kind": kind, "id": key, "price": price, "sold": False, "frozen": None}


class ScreenRecognition(CustomRecognition):
    def __init__(self, reader: Reader, *,
                 shop_update: tuple[dict, dict] | None = None):
        super().__init__()
        self.reader = reader
        self.known_portraits = (frozenset(key for group in reader.shop_portrait_ids.values() for key in group)
                                if reader.portrait_rois else None)
        self.shop_update = shop_update
        self.shop_frame = None

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg):
        hit = (0, 0, 1, 1)
        if argv.image.shape != (720, 1280, 3):
            return self.AnalyzeResult(hit, {"error": f"Expected a 1280×720 BGR screenshot, got {argv.image.shape}"})
        try:
            frame = Frame(context, argv.image)
            state = self.read_shop_update(frame, *self.shop_update) if self.shop_update else self.reader.read(frame)
            if state is None:
                return self.AnalyzeResult(hit, {"error": "The refreshed shop could not be anchored to preparation"})
            return self.AnalyzeResult(hit, self.observation(frame, state))
        except (OSError, RuntimeError, ValueError) as error:
            return self.AnalyzeResult(hit, {"error": str(error)})

    def observation(self, frame: Frame, state: dict, *, mode=None, collect=True) -> dict:
        result = {"state": state}
        if hasattr(frame, "shop_evidence"):
            result["shopEvidence"] = frame.shop_evidence
            self.shop_frame = frame.image
            if samples := getattr(self.reader, "rack_samples", None):
                samples.save(samples.capture(frame, state["match"].get("round"),
                                             state["self"].get("funds"), "shop"))
        if collect and self.known_portraits is not None:
            portraits = self.reader.shop_portraits(frame, state["self"]["shop"], self.known_portraits, mode=mode)
            if portraits:
                result["portraits"] = portraits
        return result

    def read_shop_update(self, frame: Frame, previous: dict, mode: dict, *,
                         hud: tuple[int, int] | None = None,
                         verified_level: int | None = None, allow_reward: bool = False) -> dict | None:
        if not frame.hit("Rest.Text") or not frame.hit("Shop.Expanded"):
            return None
        if hud is None:
            rnd = screen_integer(frame, "Round.Number", r"回合([0-9]+)")
            funds = screen_integer(frame, "Screen.Funds")
        else:
            rnd, funds = hud
        if rnd != previous["match"]["round"] or funds is None:
            return None
        own = dict(previous["self"], funds=funds, deployCount=None)
        self.reader.read_deployment(frame, own, previous["match"].get("stageId"), expanded=True)
        if (own["deployCount"] is None
                or not allow_reward and own["deployCount"] != previous["self"]["deployCount"]):
            return None
        shop = own["shop"] = dict.fromkeys(SHOP_FIELDS)
        incomplete = set()
        self.reader.read_shop(frame, shop, mode, incomplete, round_no=rnd, verified_level=verified_level)
        if not shop.get("slots") or (not allow_reward and (shop.get("rewardPending") or shop.get("rewardOffer"))):
            return None
        affected = ("self.shop", "self.funds")
        unread = {key for key in previous["unread"] if not key.startswith(affected)}
        unread.update(unread_fields(shop, "self.shop") | incomplete)
        return {**previous, "self": own, "unread": sorted(unread)}


    def publish(self, result, *, missing_reward=False):
        report_shop(self.reader, result, self.shop_frame, missing_reward=missing_reward)
        if not missing_reward and result and (portraits := result.get("portraits")):
            self.reader.save_shop_portraits(portraits)


def read_screen(tasker: Tasker, reader: Reader, *, shop_update: tuple[dict, dict] | None = None,
                entry: str = "ReadScreen") -> dict:
    recognition = ScreenRecognition(reader, shop_update=shop_update)
    with task_recognition(tasker, "ArkReadScreen", recognition):
        job = run_task(tasker, entry)
    result = completed_data(job.nodes, "Screen.Read", "Screen.PrepObservation", "Screen.RosterObservation")
    if not job.succeeded or result is None or result.get("state") is None:
        raise RuntimeError((result or {}).get("error") or "MaaFramework ReadScreen did not return a ScreenState")
    recognition.publish(result)
    return result["state"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--png", type=Path, help="Read a saved screenshot without connecting to MuMu")
    source.add_argument("--live", action="store_true", help="Read one screenshot from MuMu in memory")
    add_session_args(parser, catalog=CATALOG)
    args = parser.parse_args()
    try:
        controller = None
        if not args.live:
            with Image.open(args.png) as image:
                if image.size != (1280, 720):
                    raise ValueError(f"Expected 1280×720 PNG, got {image.width}×{image.height}")
                frame = np.ascontiguousarray(np.asarray(image.convert("RGB"))[:, :, ::-1])
            controller = OfflineController(frame)
            if not controller.set_screenshot_use_raw_size(True) or not controller.post_connection().wait().succeeded:
                raise RuntimeError("Could not initialize offline screenshot controller")
        screen_session = session(args.adb, args.address, args.ocr_resource, controller=controller, catalog=args.catalog)
        tasker, reader = screen_session.tasker, screen_session.reader
        print(json.dumps(read_screen(tasker, reader), ensure_ascii=False))
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
