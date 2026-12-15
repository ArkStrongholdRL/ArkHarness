"""Live inference for hyouv/strong v0.7.0. No screen or device operations."""

import hashlib
import json
import math
import sys
import time
from dataclasses import replace
from pathlib import Path

import numpy as np
import torch

from ..core.bond_derive import _thresholds
from ..catalog import NEWSIM_DATA_DIR
from ..config import settings
from .contract import Capabilities, DecisionBackend, INPUTS, Prediction, SHOP_COMMANDS
from ..core.actions import ACT, action_name, owned as owned_slots
from ..core.errors import Stop, Unsupported
from ..core.shop_derive import known_upgrade_price, refresh_price

from . import STRONG_WEIGHT as WEIGHT

DIGEST = "bd28ad0c503fab8b85bde8fdfa4b4f419704d31aa0ecce0b2c632011a35cc6ac"


def live_catalog(rl, training_dir, live_dir):
    """Keep learned embedding indices while using live rules and live operator IDs."""
    trained = rl.get_catalog()
    current = rl.get_catalog(live_dir)
    for field in ("bond_ids", "band_ids", "stage_to_idx", "item_to_idx", "faction_ids"):
        if getattr(trained, field) != getattr(current, field):
            raise ValueError(f"Strong requires an explicit mapping for {field}")

    def identities(folder):
        rows = json.loads((folder / "chess.json").read_text(encoding="utf-8"))
        return {key: (row.get("charId") or key, bool(row.get("isGolden"))) for key, row in rows.items()}

    old_keys = {identity: key for key, identity in identities(training_dir).items()}
    indices = trained.entity_to_idx.copy()
    for key, identity in identities(live_dir).items():
        # New operators have no trained vector. Never borrow an unrelated
        # operator's embedding just because its old numeric ID was reused.
        indices[key] = trained.entity_idx(old_keys.get(identity))
    chess = {key: replace(meta, entity_idx=indices[key]) for key, meta in current.chess_meta.items()}
    items = {key: replace(meta, entity_idx=trained.entity_idx(key)) for key, meta in current.item_meta.items()}
    return replace(current, entity_to_idx=indices, num_entities=trained.num_entities,
                   chess_meta=chess, item_meta=items)


class StrongPolicy:
    def __init__(self, ckpt):
        paths = settings("paths")
        source = paths.newsim_engine.parent / "hyouv-strong-v070"
        if not (source / "stronghold_rl/model.py").is_file():
            raise FileNotFoundError(f"Clone hyouv/strong v0.7.0 at {source}")
        if hashlib.sha256(ckpt.read_bytes()).hexdigest() != DIGEST:
            raise ValueError(f"Unexpected hyouv/strong v0.7.0 weight digest for {ckpt}")
        sys.path.insert(0, str(source))
        try:
            import stronghold_rl as rl
            from stronghold_rl.catalog import DATA_DIR
            from stronghold_rl.codec import BOSS_IDX
        finally:
            sys.path.pop(0)
        torch.set_num_threads(4)
        data = torch.load(ckpt, map_location="cpu", weights_only=True)
        self.catalog = live_catalog(rl, DATA_DIR, paths.newsim_engine / NEWSIM_DATA_DIR)
        self.net = rl.StrongholdPolicyNet(catalog=self.catalog, config=rl.PolicyConfig.from_dict(data["config"]))
        self.net.entity_bond_table[0].zero_()
        self.net.load_state_dict(data["state_dict"], strict=True)
        self.net.eval()
        self.encode_frame = rl.encode_frame
        self.boss_idx = BOSS_IDX
        self.source = source
        self.checkpoint = ckpt

    @torch.inference_mode()
    def predict(self, frame, steps=0):
        encoded = self.encode_frame(frame, catalog=self.catalog, prep_steps=steps)
        pub = frame["pub"]
        # The briefing reveals that a hidden boss exists, but not its identity.
        if (frame["phase"] in ("INFO_CHECK", "BAND_DRAFT") and pub.get("modeId") == "mode_single_20"
                and pub.get("hiddenRound") and pub.get("hasHiddenBossPool")):
            encoded.cont_feats[self.boss_idx, 3] = 1.0
        result = self.net.act_single(encoded, deterministic=True)
        return {"action": frame["actions"][result["action_key"]], "logProb": result["log_prob"],
                "value": result["value"], "tuple": list(result["action_tuple"])}

    def opening(self, state, phase, actions):
        pub = {**state.get("config", {}), **state.get("match", {})}
        return self.predict(dict(pub=pub, own=state["self"], phase=phase, actions=actions))["action"]


# IDs used only for dispatch and HUD labels. The network sees its native action tree.
EXTRA = {"g.move": 200, "g.equip": 201, "g.destroy": 202, "g.command": 203, "g.commandChoice": 204}
SIMPLE = {"g.ready": 0, "g.refresh": 1, "g.levelUp": 2, "g.freeze": 3}


def live_id(action, owned, kind):
    t = action["t"]
    if t in SIMPLE:
        return SIMPLE[t]
    if t in EXTRA:
        return EXTRA[t]
    if t == "g.buy":
        return ACT["BUY"] + action["slot"]
    if t == "g.reward":
        return ACT["REWARD"] + action["idx"]
    if t == "g.choice":
        return ACT["CARD" if kind == "card" else "PERSONAL"] + action["idx"]
    if t == "g.sell":
        for i, piece in enumerate(owned):
            if piece and piece["uid"] == action["uid"]:
                return ACT["SELL"] + i
    raise Unsupported(f"Unmapped strong action {action}")


class StrongBackend(DecisionBackend):
    newsim = beta = True

    def __init__(self, policy):
        self.policy = policy

    log_subdir = "strong"
    capabilities = Capabilities(
        "strong", INPUTS + ("strongFrame", "commandDraft", "bandIds", "bondChoice"),
        ("selectedProbability",), SHOP_COMMANDS + ("move", "equip", "destroy", "ready", "command", "commandChoice"),
        commander="model", bond_group="model", reward_slots=6, supply="model",
        self_plan=False, regulation=(20, 20))

    def opening_bond_choice(self, state, highlighted, rules):
        match = state["match"]
        groups = match["bondChoice"]["groups"]
        # The unhighlighted group is only disabled in the UI preview.
        base = set(match["disabledBonds"]).difference(*groups)
        info = {**state, "match": {**match, "disabledBonds": sorted(base)}}
        actions = [dict(t="g.bondGroup", idx=i) for i in range(len(groups))]
        actions.append(dict(t="g.infoReady"))
        choice = self.policy.opening(info, "INFO_CHECK", actions)
        group = highlighted if choice["t"] == "g.infoReady" else choice["idx"]
        if group not in (0, 1):
            raise Stop("Cannot resolve the selected briefing group")
        return {"group": group, "bond": None, "disabledBonds": sorted(base.union(groups[1 - group]))}

    def commander_options(self, state, game, rules, seed, rng):
        allowed = self.gd.band_ids()
        actions = [dict(t="g.band", bandId=key) for key in allowed]
        band = self.policy.opening(state, "BAND_DRAFT", actions)["bandId"]
        return band, {self.gd.band(band)["name"]: band}, {"source": "strong", "allowed": allowed, "pairs": []}

    def command_draft(self, st, options):
        costs = {skill["effectId"]: skill.get("cost") for band in self.gd.raw["bands"].values()
                 for skill in band.get("skills") or []}
        st["self"]["commandDraft"] = {"cards": [
            {**card, "cost": costs.get(card["effectId"])} for card in options]}

    def decorate_screen_state(self, st, state):
        """Fill fields covered by the draft panel before candidate generation and encoding."""
        gd, own, match = self.gd, st["self"], st["match"]
        shop, rnd = own["shop"], match.get("round")
        economy = gd.raw["config"]["economy"]
        if shop.get("level") is None and not state.shop_level_uncertain:
            shop["level"] = state.shop_level
        if shop.get("maxLevel") is None:
            shop["maxLevel"] = gd.mode["maxShopLevel"]
        if shop.get("upgradePrice") is None:
            shop["upgradePrice"] = known_upgrade_price(gd.mode, state, shop.get("level"), rnd)
        if shop.get("refreshPrice") is None:
            shop["refreshPrice"] = refresh_price(gd, state.tactic_free_refreshes)
        if shop.get("freeRefreshes") is None:
            shop["freeRefreshes"] = state.tactic_free_refreshes if shop["refreshPrice"] == 0 else 0
        if own.get("deployCount") is None:
            own["deployCount"] = sum(1 for p in own["board"] if p and p["kind"] == "chess")
        if own.get("deployCap") is None:
            stage = gd.stage(match.get("stageId")) or {}
            cap = (stage.get("options") or {}).get("characterLimit") or economy["deployCap"]
            own["deployCap"] = max(cap, state.deploy_cap_floor)
        # SP_DRAFT follows startRound. Base income excludes hidden bonuses and carryover.
        if own.get("funds") is None and match.get("sp") and isinstance(rnd, int):
            income = economy.get("income") or []
            if 0 < rnd < len(income):
                own["funds"] = income[rnd]
                own["fundsSource"] = "baseIncome"

    def checkpoint_ref(self):
        return self.policy.checkpoint

    def probe_info(self):
        return {"backend": "hyouv/strong-v0.7.0", "checkpoint": str(self.checkpoint_ref()), "device": "cpu"}

    def action_name(self, action):
        for name, index in EXTRA.items():
            if action == index:
                return name
        return action_name(action)

    def decode(self, prediction, state):
        params = dict(prediction["action"])
        verb = params.pop("t")
        name = "level" if verb == "g.levelUp" else verb.removeprefix("g.")
        if name in ("choice", "reward", "commandChoice"):
            return dict(name="card" if name == "choice" else name, slot=params["idx"])
        if name == "freeze":
            params["frozen"] = not state["self"]["shop"].get("frozen")
        if "replaceSlot" in prediction:
            params["replaceSlot"] = prediction["replaceSlot"]
        return dict(name=name, **params)

    def frame(self, st, kind, sc):
        pub = {**st["config"], **st["match"]}
        own = st["self"].copy()
        phase = "SP_DRAFT" if kind == "card" else "PREP"
        data = sc.request("strongFrame", st, source=str(self.policy.source), phase=phase)
        # Keep privateView slot indices aligned with actionsFor, including null slots.
        own.update(data["holdings"])
        own["bonds"] = [{**bond, "thresholds": _thresholds(self.gd.bond(bond["bondId"]) or {})}
                        for bond in own.get("bonds") or []]
        for field in ("command", "effects", "stashCount"):
            if data.get(field) is not None:
                own[field] = data[field]
        actions = data["actions"]
        if kind == "card":
            cards = [{**c, "idx": i} for i, c in enumerate(pub["sp"]["cards"]) if c]
            pub["sp"] = {**pub["sp"], "cards": cards}
            actions = [dict(t="g.choice", idx=c["idx"]) for c in cards if not c.get("soldOut")]
        elif kind == "command":
            actions = [dict(t="g.commandChoice", idx=i) for i in range(len(own["commandDraft"]["cards"]))]
        elif kind == "reward":
            # The modal exposes only its own visible slots.
            actions = [a for a in actions if a["t"] == "g.reward"]
        if not actions:
            raise Unsupported(f"Strong has no legal action on {kind}")
        return dict(pub=pub, own=own, phase=phase, actions=actions, detail=data["detail"])

    def decide(self, st, kind, *, ctx, sc, state, telemetry=None, preview=None, **kwargs):
        start = time.perf_counter()
        if kind == "command":
            self.command_draft(st, st["self"]["commandDraft"]["cards"])
        frame = self.frame(st, kind, sc)
        if preview:
            frame["own"]["nextEnemies"] = [
                {**entry, **enemy} for entry, enemy in zip(preview, st["self"]["nextEnemies"])
            ] if len(preview) == len(st["self"]["nextEnemies"]) else st["self"]["nextEnemies"]
        prediction = self.policy.predict(frame, ctx.actions)
        action = prediction["action"]
        owned = owned_slots(st["self"])
        a = live_id(action, owned, kind)
        if "replaceUid" in action:
            target = next(p for p in frame["own"]["board"] + frame["own"]["hand"]
                          if p and p["uid"] == action["targetUid"])
            prediction["replaceSlot"] = next(i for i, it in enumerate(target["items"])
                                             if it["uid"] == action["replaceUid"])
        legal = sorted({live_id(candidate, owned, kind) for candidate in frame["actions"]})
        if telemetry is not None:
            log_prob = prediction.get("logProb")
            if log_prob is not None and math.isfinite(log_prob) and log_prob <= 0:
                telemetry["selectedProbability"] = math.exp(log_prob)
        row = {"screen": kind, "round": st["match"]["round"], "decision": kind,
               "action": self.action_name(a), "actionId": a, "strong": prediction, "state": st,
               "legal": [self.action_name(i) for i in legal], "ctx": ctx.__dict__,
               "inferMs": round((time.perf_counter() - start) * 1000, 1)}
        return Prediction(a, row, self.decode(prediction, st))
