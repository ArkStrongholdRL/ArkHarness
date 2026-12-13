"""PPO20 observations from live ScreenState and the matching training catalog."""

import math
import re
from collections import Counter

from ...core.bond_derive import _granted_by_morph
from ...core.execution import MIMIC_RECRUIT, PROJECTIONS, equipment_execution, mimic_recruitment
from ...core.track import rightmost_free
from .encoder import Encoder, HAND, TEMP, num
from .ppo20_contract import validate_checkpoint_spec

PAGER = "use_equip_spe_goods_first_bond"
RECRUITMENT = {PAGER, "use_equip_reward_special_goods_char_chess",
               "use_equip_reward_char_chess_with_same_bond", "use_equip_reward_char_chess_bond_layer"}
TRANSFORM = {"char_chess_transformation_equip", "equip_use_change_bond"}
COMBINATION = re.compile(r"another|merge|combination")
SYNERGY_ROLES = ("src", "mod", "sellGrow", "sellFixed", "sellLayer", "giver")


def is_upper(item):
    if item.get("itemType") != "EQUIP":
        return False
    effects = [b["key"] for b in item.get("buffs") or []]
    return bool((item.get("kind") or "").startswith("consume_on_equip")
                or PROJECTIONS.intersection(effects) or TRANSFORM.intersection(effects)
                or item.get("giveBondId") is not None or item.get("canGiveBond")
                or any(COMBINATION.search(key) for key in effects))


class PPO20Encoder(Encoder):
    def __init__(self, gd, spec, *, dynamic_upper=False):
        if not dynamic_upper:
            validate_checkpoint_spec(spec)
        super().__init__(gd, spec["blocks"]["bands"]["count"], v8=True)
        if self.vocab.data_id != spec["dataId"]:
            raise ValueError(f"PPO20 checkpoint catalog {spec['dataId']} differs from {self.vocab.data_id}")
        for name in ("piece", "enemy", "band", "boss", "bond"):
            if len(getattr(self.vocab, name)) + 1 != spec["vocab"][name]:
                raise ValueError(f"PPO20 {name} vocabulary size differs from the live catalog")
        if self.vocab.bond_ids != spec["bonds"]:
            raise ValueError("PPO20 bond order differs from the live catalog")
        blocks = {name: (b["offset"], b["count"], b["width"]) for name, b in spec["blocks"].items()}
        if any(blocks.get(name) != shape for name, shape in self.blocks.items()):
            raise ValueError("PPO20 base observation blocks differ from the live encoder")
        self.blocks = blocks
        self.dim = blocks["plan"][0]
        self.A = spec["actions"]
        self.act = spec["act"]
        self.max_actions = spec["limits"]["MAX_PREP_ACTIONS"]
        self.synergy = {}
        self.default_skills = {}
        self.visible = []
        for identifier, chess in gd.raw["chess"].items():
            if chess.get("isGolden"):
                continue
            if (chess.get("visible") and not (chess.get("isDiy") or chess.get("isHidden"))
                    and type(chess.get("tier")) is int):
                self.visible.append((identifier, chess))
            if identifier in self.vocab.piece:
                self.synergy[identifier] = self.synergy_roles(chess)
                self.default_skills[identifier] = self.default_skill(chess)

    def default_skill(self, chess):
        normal = chess.get("skills") or [chess.get("skill") or {}]
        elite = self.gd.chess(chess.get("goldenId")) or {}
        elite_indices = {s["index"] for s in elite.get("skills") or [] if type(s.get("index")) is int}
        indices = {s["index"] for s in normal if type(s.get("index")) is int}
        if elite_indices:
            indices &= elite_indices
        default = next((s["index"] for s in normal if s.get("isDefault") and type(s.get("index")) is int),
                       (chess.get("skill") or {}).get("index"))
        return default if default in indices else min(indices, default=default)

    def rows(self, obs, name):
        offset, count, width = self.blocks[name]
        return obs[offset:offset + count * width].reshape(count, width)

    @staticmethod
    def equipment(item, own, round_number, boss_round):
        buffs = {buff["key"]: buff.get("bb") or {} for buff in item.get("buffs") or []}
        cap = (num(buffs["equip_use_deploy"].get("count")) - own["deployCap"]
               if "equip_use_deploy" in buffs and own.get("deployCap") is not None else 0)
        return (
            1, (item.get("kind") or "").startswith("consume_on_equip"),
            bool(PROJECTIONS.intersection(buffs)), "equip_round_start_upgrade_char" in buffs,
            bool(RECRUITMENT.intersection(buffs)), max(0, cap) / 3,
            bool(TRANSFORM.intersection(buffs)), bool(item.get("canGiveBond") or item.get("giveBondId")),
            any(COMBINATION.search(key) for key in buffs), bool(item.get("isGolden")),
            max(0, boss_round - round_number) / 15, any(re.search(r"coin|fund", key) for key in buffs),
            any(re.search(r"layer|stack", key) for key in buffs),
            any(re.search(r"refresh|reward", key) for key in buffs),
            num(item.get("price")) / 6, num(item.get("tier")) / 6,
        )

    def synergy_roles(self, chess):
        roles = set()
        for identifier in chess.get("garrisonIds") or []:
            trait = self.gd.garrison(identifier) or {}
            desc = trait.get("desc") or ""
            if "ADD_BOND" in (trait.get("effectType") or "") or re.search(r"层数[+＋]|叠加.*层|转化.*层数", desc):
                roles.add("src")
            for role, pattern in zip(SYNERGY_ROLES[1:], (
                r"提升盟约层数时|叠层上限", r"售出价格[+＋]", r"售出价格为",
                r"等同于其售出价格", r"身前一格干员获得特质",
            )):
                if re.search(pattern, desc):
                    roles.add(role)
        return roles

    @staticmethod
    def fill_item_synergy(row, item, round_number, boss_round):
        buffs = {b["key"]: b.get("bb") or {} for b in item.get("buffs") or []}
        income = num(buffs.get("gain_coin_when_round_start", {}).get("count"))
        next_income = num(buffs.get("use_equip_gain_coin_when_next_round_start", {}).get("count"))
        price = num(item.get("price"))
        row[10:16] = (
            income / 3, next_income / 3,
            (income > 0 and boss_round - round_number >= 5) or (next_income > 0 and round_number < boss_round),
            min(1, math.ceil(price / income) / 10) if income > 0 and price > 0 else 0,
            item.get("itemType") == "EQUIP", bool(item.get("giveBondId")),
        )

    def fill_chess_synergy(self, row, chess, identifier, held, counts, plan, own):
        base = self.gd.base_id_of(identifier)
        roles = self.synergy.get(base, ())
        src, mod, grow, fixed, layer, giver = (r in roles for r in SYNERGY_ROLES)
        partners = 0
        if mod:
            partners += counts["src"] - int(src and base in held)
        if src:
            partners += counts["mod"] - int(mod and base in held)
        if layer:
            partners += counts["sellPrice"]
        if grow or fixed:
            partners += counts["sellLayer"]
        bonds = chess.get("bonds") or []
        row[:10] = (src, mod, grow, fixed, layer, min(partners, 6) / 3,
                    plan.get("P") in bonds, plan.get("S") in bonds, bool(chess.get("diyFor")), giver)
        loadouts = own.get("loadouts") or {}
        loadout = loadouts.get(identifier) or loadouts.get(base) or {}
        index = loadout.get("skillIndex")
        if index is None:
            index = self.default_skills.get(base)
        if index is None:
            index = (chess.get("backup") or {}).get("skillIndex", 0)
        skills = chess.get("skills") or []
        if type(index) is int and 0 <= index < len(skills):
            skill = skills[index]
            cost = num(skill.get("spCost"))
            if skill.get("skillType") != "PASSIVE" and cost > 0:
                if skill.get("spType") == "INCREASE_WITH_TIME":
                    row[16] = min(1, cost / 60)
                elif skill.get("spType") == "INCREASE_WHEN_ATTACK":
                    stats = chess.get("stats") or {}
                    interval = (stats.get("bat") or 1) / max(0.01, (stats.get("aspd") or 100) / 100)
                    row[16] = min(1, cost * interval / 60)

    def piece_bonds(self, identifier, worn):
        base = self.gd.chess(identifier).get("bonds") or []
        return list(dict.fromkeys([*base, *_granted_by_morph(self.gd, worn)]))

    @staticmethod
    def worn_ids(target):
        return [item["id"] if isinstance(item, dict) else item for item in target.get("items") or []]

    def equipment_slots(self, identifier):
        config = self.gd.raw.get("config") or {}
        economy = config.get("economy") or {}
        for slots in ((self.gd.chess(identifier) or {}).get("equipSlotNum"), economy.get("equipPerChess")):
            if type(slots) is int and slots > 0:
                return slots
        return 2

    def fill_target(self, row, item, target, index, own, copies, plan, disabled):
        gd = self.gd
        identifier = target["id"]
        chess = gd.chess(identifier)
        base = gd.base_id_of(identifier)
        gold = gd.chess(chess.get("goldenId") or chess.get("upgradeChessId"))
        worn = self.worn_ids(target)
        bonds = self.piece_bonds(identifier, worn)
        primary, secondary = plan.get("P"), plan.get("S")
        first = next((b for b in own.get("bonds") or [] if bonds and b.get("bondId") == bonds[0]), {})
        full = len(worn) >= self.equipment_slots(identifier)
        replaced = worn[0] if full else None
        remaining = worn[1:] if full else worn
        gains = set(self.piece_bonds(identifier, [*remaining, item["id"]])) - set(bonds)
        level = (own.get("shop") or {}).get("level") or 0
        effects = {b["key"] for b in item.get("buffs") or []}
        offer_bonds = self.piece_bonds(identifier, remaining)
        if PAGER in effects:
            offer_bonds = offer_bonds[:1]
        candidates = []
        if RECRUITMENT.intersection(effects):
            for cid, rec in self.visible:
                recruit_bonds = rec.get("bonds") or []
                core = [b for b in recruit_bonds if (gd.bond(b) or {}).get("isCore")]
                relevant = core or recruit_bonds
                excluded = gd.regulation_bond_draw and relevant and all(b in disabled for b in relevant)
                if rec["tier"] <= level and not excluded and any(b in offer_bonds for b in recruit_bonds):
                    candidates.append((cid, recruit_bonds))
        stats = chess.get("stats") or {}
        promoted = (gold or {}).get("stats") or {}
        row[:] = (
            1, self.piece_code(item["id"]), self.piece_code(identifier), (chess.get("tier") or 0) / 6,
            gd.is_golden(chess.get("chessId") or identifier), index >= HAND + TEMP,
            min(copies[base], 6) / 6, max(0, (gd.merge_count(base) or 3) - copies[base]) / 6,
            ((promoted.get("atk") or 0) - (stats.get("atk") or 0)) / 3000 if gold else 0,
            ((promoted.get("maxHp") or 0) - (stats.get("maxHp") or 0)) / 10000 if gold else 0,
            primary in bonds, secondary in bonds, (first.get("count") or 0) / 9, (first.get("layers") or 0) / 100,
            len(worn) / 6, full, self.piece_code(worn[0]) if worn else 0,
            self.piece_code(worn[1]) if len(worn) > 1 else 0,
            any((gd.item(w) or {}).get("giveBondId") == primary and primary for w in worn),
            len(gains) / 3, primary in gains, secondary in gains, level / 6, (own.get("deployCount") or 0) / 9,
            bool(candidates and primary in offer_bonds), bool(candidates and secondary in offer_bonds),
            len(candidates) / 32, sum(copies[cid] + 1 == (gd.merge_count(cid) or 3) for cid, _ in candidates) / 8,
            sum(cid not in copies and primary in bs for cid, bs in candidates) / 16,
            self.piece_code(replaced), bool(replaced and is_upper(gd.item(replaced) or {})),
        )

    def encode(self, s, ctx, obs=None, mask=None, *, plan=None, selected_uid=None, training_mask=None):
        obs, mask = super().encode(s, ctx, obs, mask)
        _, own = self.views(s)
        owned = self.owned(own)
        shop = own["shop"]
        plan = plan or {}
        round_number = s["match"].get("round") or 0
        boss_round = self.gd.boss_round or 14
        enemies = own.get("nextEnemies") or []
        enemy_count = sum(e.get("count") or 0 for e in enemies)
        if enemy_count:
            flying_count = sum(e.get("count") or 0 for e in enemies if e.get("fly"))
            self.rows(obs, "global")[0, 36] = flying_count / enemy_count
        copies = Counter()
        for piece in owned:
            if piece and piece["kind"] == "chess":
                copies[self.gd.base_id_of(piece["id"])] += 3 if piece["golden"] else 1
        counts = Counter()
        for identifier in copies:
            roles = self.synergy.get(identifier, set())
            counts.update(roles)
            counts["sellPrice"] += bool(roles.intersection({"sellGrow", "sellFixed"}))
        disabled = set(s["match"].get("disabledBonds") or []) | self.gd.mode_inactive_bonds
        for name, pieces, equipment in (
            ("v8Shop", shop.get("slots") or [], "equipShop"),
            ("v8Owned", owned, None),
            ("v8Rewards", (shop.get("rewardOffer") or {}).get("slots") or [], "equipReward"),
        ):
            rows = self.rows(obs, name)
            for i, piece in enumerate(pieces[:len(rows)]):
                if not piece or not piece.get("id") or piece.get("sold"):
                    continue
                identifier = piece["id"]
                if piece["kind"] == "item":
                    item = self.gd.item(identifier)
                    if item:
                        self.fill_item_synergy(rows[i], item, round_number, boss_round)
                        if equipment and is_upper(item):
                            self.rows(obs, equipment)[i] = self.equipment(item, own, round_number, boss_round)
                elif chess := self.gd.chess(identifier):
                    self.fill_chess_synergy(rows[i], chess, identifier, copies, counts, plan, s["self"])

        if ctx.kind == "target":
            mask.fill(0)
            mask[self.act["END"]] = 1
        if training_mask is not None:
            training_mask[:] = mask
        upper = self.rows(obs, "upperItem")
        for i, piece in enumerate(owned):
            item = self.gd.item(piece["id"]) if piece and piece.get("kind") == "item" else None
            if not item or not is_upper(item):
                continue
            upper[i, :16] = self.equipment(item, own, round_number, boss_round)
            upper[i, 16] = self.piece_code(piece["id"])
            selected = selected_uid is not None and selected_uid == piece.get("uid")
            upper[i, 17] = selected
            if ctx.kind == "prep" and ctx.actions + 2 <= self.max_actions:
                legal_targets = list(self.target_rows(owned, item))
                action = self.act["UPPER_EQUIP"] + i
                if training_mask is not None:
                    training_mask[action] = bool(legal_targets)
                mask[action] = bool(self.targets(owned, i, s, legal_targets))
            if ctx.kind == "target" and selected and ctx.actions < self.max_actions:
                target_rows = self.rows(obs, "upperTarget")
                legal_targets = list(self.target_rows(owned, item))
                for j in legal_targets:
                    self.fill_target(target_rows[j], item, owned[j], j, own, copies, plan, disabled)
                    if training_mask is not None:
                        training_mask[self.act["UPPER_TARGET"] + j] = 1
                for j in self.targets(owned, i, s, legal_targets):
                    mask[self.act["UPPER_TARGET"] + j] = 1
        return obs, mask

    def target_rows(self, owned, item):
        effects = {b["key"] for b in item.get("buffs") or []}
        config = self.gd.raw.get("config") or {}
        rules = (config.get("version") or {}).get("rules") or {}
        for i, target in enumerate(owned):
            if not target or target.get("kind") != "chess":
                continue
            if rules.get("benchEquip") is False and i < HAND + TEMP:
                continue
            identifier = target["id"]
            chess = self.gd.chess(identifier)
            if not chess:
                continue
            if PROJECTIONS.intersection(effects) and self.gd.is_golden(identifier):
                continue
            is_diy = chess.get("isDiy") is True or isinstance(chess.get("diyFor"), str)
            no_diy = item.get("noDiy") is True or re.search(
                r"无法装备给自[编选]干员", f"{item.get('desc') or ''} {item.get('descRaw') or ''}")
            if is_diy and no_diy:
                continue
            yield i

    def targets(self, owned, source, state, legal_targets):
        piece = owned[source]
        if not HAND <= source < HAND + TEMP or not piece or piece.get("kind") != "item":
            return []
        item = self.gd.item(piece["id"]) or {}
        if not is_upper(item):
            return []
        execution = equipment_execution(item)
        if not execution.supported:
            return []
        hand_slot = rightmost_free(owned[:HAND])
        if execution.reward == "chess" and hand_slot < 0:
            return []
        effect = execution.effect
        if effect == "equip_use_deploy" and (state["self"].get("deployCap") or 0) >= (item.get("params") or {}).get("count", 9):
            return []
        targets = []
        if effect == MIMIC_RECRUIT:
            own = state["self"]
            owned_ids = [p["id"] for area in ("hand", "temp", "board")
                         for p in (own.get(area) or []) if p and p["kind"] == "chess"]
        for i in legal_targets:
            target = owned[i]
            if HAND <= i < HAND + TEMP:
                continue
            identifier = target["id"]
            chess = self.gd.chess(identifier)
            if chess.get("chessType") == "DIY" or len(self.worn_ids(target)) >= min(2, self.equipment_slots(identifier)):
                continue
            if effect in PROJECTIONS and (self.gd.is_golden(identifier) or not self.gd.golden_id_of(identifier)):
                continue
            if effect == MIMIC_RECRUIT and mimic_recruitment(self.gd, owned_ids, identifier, hand_slot) is None:
                continue
            if effect == "use_equip_spe_goods_first_bond" and not chess.get("bonds"):
                continue
            targets.append(i)
        return targets
