"""Live inference for hyouv/strong v0.7.0. No screen or device operations."""

import hashlib
import sys
import time
from pathlib import Path

import numpy as np
import torch

from .config import settings
from .decision import DecisionBackend
from .encode.encoder import ACT, Encoder, action_name
from .ledger import Unsupported
from .policy import Policy

WEIGHT = "distill_run02_abyss_best.pt"
DIGEST = "bd28ad0c503fab8b85bde8fdfa4b4f419704d31aa0ecce0b2c632011a35cc6ac"


def live_policy(ckpt: Path):
    return StrongPolicy(ckpt) if ckpt.name == WEIGHT else Policy(ckpt=ckpt)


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
        finally:
            sys.path.pop(0)
        torch.set_num_threads(4)
        data = torch.load(ckpt, map_location="cpu", weights_only=True)
        self.net = rl.StrongholdPolicyNet(config=rl.PolicyConfig.from_dict(data["config"]))
        self.net.load_state_dict(data["state_dict"], strict=True)
        self.net.eval()
        self.encode_frame = rl.encode_frame
        self.source = source
        self.checkpoint = ckpt

    @torch.inference_mode()
    def predict(self, frame, steps=0):
        encoded = self.encode_frame(frame, prep_steps=steps)
        result = self.net.act_single(encoded, deterministic=True)
        return {"action": frame["actions"][result["action_key"]], "logProb": result["log_prob"],
                "value": result["value"], "tuple": list(result["action_tuple"])}

    def opening(self, state, phase, actions):
        pub = {**state.get("config", {}), **state.get("match", {})}
        return self.predict(dict(pub=pub, own=state.get("self", {}), phase=phase, actions=actions))["action"]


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

    def configure(self, gd):
        self.enc = Encoder(gd, len(gd.band_ids()), v8=True)

    def checkpoint_ref(self):
        return self.policy.checkpoint

    def probe_info(self):
        return {"backend": "hyouv/strong-v0.7.0", "checkpoint": str(self.checkpoint_ref()), "device": "cpu"}

    def action_name(self, action):
        for name, index in EXTRA.items():
            if action == index:
                return name
        return action_name(action)

    def frame(self, st, kind, sc):
        pub = {**st["config"], **st["match"]}
        own = st["self"].copy()
        phase = "SP_DRAFT" if kind == "card" else "PREP"
        data = sc.request("strongFrame", st, source=str(self.policy.source), phase=phase)
        pieces = {p["uid"]: p for p in data["pieces"]}
        for area in ("hand", "temp", "board"):
            own[area] = [pieces[p["uid"]] if p else None for p in own.get(area) or []]
        for field in ("command", "effects"):
            if data.get(field) is not None:
                own[field] = data[field]
        actions = data["actions"]
        if kind == "card":
            cards = [{**c, "idx": i} for i, c in enumerate(pub["sp"]["cards"]) if c]
            pub["sp"] = {**pub["sp"], "cards": cards}
            actions = [dict(t="g.choice", idx=c["idx"]) for c in cards if not c.get("soldOut")]
        elif kind == "reward":
            # The modal exposes only its own visible slots.
            actions = [a for a in actions if a["t"] == "g.reward"]
        if not actions:
            raise Unsupported(f"Strong has no legal action on {kind}")
        return dict(pub=pub, own=own, phase=phase, actions=actions, detail=data["detail"])

    def decide(self, st, kind, *, ctx, sc, state, hud=None, preview=None, **kwargs):
        start = time.perf_counter()
        frame = self.frame(st, kind, sc)
        if preview:
            frame["own"]["nextEnemies"] = [
                {**entry, **enemy} for entry, enemy in zip(preview, st["self"]["nextEnemies"])
            ] if len(preview) == len(st["self"]["nextEnemies"]) else st["self"]["nextEnemies"]
        prediction = self.policy.predict(frame, ctx.actions)
        action = prediction["action"]
        owned = self.enc.owned(st["self"])
        a = live_id(action, owned, kind)
        if "replaceUid" in action:
            target = next(p for p in frame["own"]["board"] + frame["own"]["hand"]
                          if p and p["uid"] == action["targetUid"])
            prediction["replaceSlot"] = next(i for i, it in enumerate(target["items"])
                                             if it["uid"] == action["replaceUid"])
        legal = sorted({live_id(candidate, owned, kind) for candidate in frame["actions"]})
        if hud is not None:
            mask = np.zeros(max(EXTRA.values()) + 1, np.uint8)
            mask[legal] = 1
            hud.decision(state.game, st, kind, self.enc, None, np.zeros(self.enc.dim + 1), mask, [], a)
        return a, {"screen": kind, "round": st["match"]["round"], "decision": kind,
                   "action": self.action_name(a), "actionId": a, "strong": prediction, "state": st,
                   "legal": [self.action_name(i) for i in legal], "ctx": ctx.__dict__,
                   "inferMs": round((time.perf_counter() - start) * 1000, 1)}
