"""Shared PPO and dynamic upper training features, action space and decoding."""
import math
import hashlib
import time

import numpy as np

from ..contract import Capabilities, DecisionBackend, INPUTS, Prediction, SHOP_COMMANDS
from ...core.actions import ACT, Ctx, action_name as base_action_name
from .dynamic_upper import encode_dynamic
from .encoder import Encoder, FC
from .plan import Plan
from .ppo20_contract import NEWSIM_DATA_ID
from .ppo20_encoder import PPO20Encoder
from ...core.execution import mask_unverified_prep_actions
from ...core.errors import Retry, Stop
from ...core.modes import MULTI_MODES
from .policy import Policy


def ranked_actions(logits, mask):
    legal = np.flatnonzero(mask)
    scores = logits[legal].astype(np.float64)
    finite = np.isfinite(scores)
    legal, scores = legal[finite], scores[finite]
    if not legal.size:
        return []
    weights = np.exp(scores - scores.max())
    probabilities = weights / weights.sum()
    order = np.argsort(-probabilities, kind="stable")
    return [(int(legal[i]), float(probabilities[i])) for i in order]


class LocalPolicyBackend(DecisionBackend):
    """Local PyTorch policy + feature encoder backend."""

    def __init__(self, policy: Policy, *, gd=None):
        self.policy = policy
        self.beta = policy.spec.get("upperEquip") is True
        self.dynamic_upper = "dynamicUpper" in policy.spec
        self.engine_options = {"dynamic_upper": self.dynamic_upper}
        self.newsim = policy.spec["dataId"] == NEWSIM_DATA_ID
        self.log_subdir = "r4" if self.dynamic_upper else ""
        self.capabilities = Capabilities(
            "r4" if self.dynamic_upper else "ppo",
            INPUTS + ("actionContext", "previewTimes", "bondChoice"),
            ("actionProbabilities", "winProbability", "primaryBond", "bountyChances"),
            SHOP_COMMANDS + ("end",) + (("selectEquipment", "equip", "cancel") if self.beta else ()),
            commander="rotation" if self.newsim else "rules", bond_group="rules", controls=("cardVote",),
            squad_picks=("赤刃明霄陈", "莫菲丝"),
            reward_slots=policy.spec["limits"]["REWARDS"] if self.dynamic_upper else None,
            supply="model" if self.dynamic_upper else "rules", regulation=(20, 20) if self.beta else (1, 20))
        self.enc = None
        self.plan = None
        if gd is not None:
            self.configure(gd)
            self.check_width()

    def configure(self, gd) -> None:
        super().configure(gd)
        self.enc = (PPO20Encoder(gd, self.policy.spec, dynamic_upper=self.dynamic_upper)
                    if self.beta else Encoder(gd))
        self.plan = Plan(gd, self.enc.vocab.bond_ids, pair=self.beta)

    def bind_engine(self, sc):
        if self.dynamic_upper:
            sc.request("dynamicContract", {}, contract=self.policy.spec)

    def check_width(self) -> None:
        if self.dynamic_upper:
            return  # The native sidecar validates the complete training contract at startup.
        if self.enc.dim + self.plan.width != self.policy.dim or self.enc.A != self.policy.actions:
            raise Stop("The policy checkpoint input or action width does not match the live encoder")

    def checkpoint_ref(self):
        return self.policy.checkpoint

    def probe_info(self) -> dict:
        return {
            "backend": "local",
            "checkpoint": str(self.policy.checkpoint),
            "device": "cpu",
            "dataId": self.policy.spec["dataId"],
            "obs": self.policy.dim,
            "actions": self.policy.actions,
        }

    def decorate_screen_state(self, st: dict, state) -> None:
        S = st["self"]
        if self.beta:
            S["policyPlan"] = state.policy_plan if self.dynamic_upper else self.plan.plan_of(st)
            st["config"]["upperEquipPolicy"] = True
        if self.dynamic_upper:
            st["config"]["dynamicUpperPolicy"] = True

    def action_name(self, action: int) -> str:
        if self.beta:
            starts = self.policy.spec["act"]
            if action >= starts["UPPER_TARGET"]:
                return f"upper_target{action - starts['UPPER_TARGET']}"
            if action >= starts["UPPER_EQUIP"]:
                return f"upper_equip{action - starts['UPPER_EQUIP']}"
        return base_action_name(action)

    def prep_command(self, action, row, state):
        if self.beta and action >= self.policy.spec["act"]["UPPER_EQUIP"]:
            slot = action - self.policy.spec["act"]["UPPER_EQUIP"]
            return dict(name="selectEquipment", itemUid=self.enc.owned(state["self"])[slot]["uid"])
        return super().prep_command(action, row, state)

    def target_command(self, action, state, item_uid):
        starts = self.policy.spec["act"]
        if action == starts["END"]:
            return dict(name="cancel")
        target = self.enc.owned(state["self"])[action - starts["UPPER_TARGET"]]
        return dict(name="equip", itemUid=item_uid, targetUid=target["uid"])

    def encode_upper(self, st: dict, ctx: Ctx, *, sc, state, acting: bool, save,
                     selected_uid=None, training_mask=None):
        bond_choice = st["match"].get("bondChoice") or {}
        in_multi = (st.get("config") or {}).get("modeId") in MULTI_MODES
        plan_ready = (isinstance(st["match"].get("drawnDisabledBonds"), list) if in_multi
                      else bond_choice.get("picked") is not None and isinstance(st["match"].get("disabledBonds"), list))
        obs, mask, training, plan = encode_dynamic(
            sc, self.enc, self.policy.spec, st, ctx, selected_uid=selected_uid,
            plan_ready=plan_ready,
        )
        if training_mask is not None:
            training_mask[:] = training
        if plan != state.policy_plan:
            state.policy_plan = plan
            st["self"]["policyPlan"] = plan
            if acting:
                save()
        return obs, mask, ctx

    def encode(self, st: dict, ctx: Ctx, *, preview, sc, state, acting: bool, save,
               selected_uid=None, training_mask=None):
        for e, pe in zip(st["self"]["nextEnemies"], preview or []):
            e["t"] = pe.get("t", 0)  # the rebuilt spawn time (template)
        if self.dynamic_upper:
            return self.encode_upper(st, ctx, sc=sc, state=state, acting=acting, save=save,
                                     selected_uid=selected_uid, training_mask=training_mask)
        obs = np.zeros(self.enc.dim + self.plan.width, np.float32)
        plan = self.plan.plan_of(st)
        options = {"plan": plan, "selected_uid": selected_uid, "training_mask": training_mask} if self.beta else {}
        _, mask = self.enc.encode(st, ctx, obs[: self.enc.dim], **options)
        obs[self.enc.dim:] = self.plan.obs(st, plan)
        vals = {}
        if ctx.kind == "card":
            for i, c in enumerate((st["match"].get("sp") or {}).get("cards") or []):
                if c and c.get("kind") == "bounty":
                    vals[("card", i)] = sc.request("killChance", st, card=c)["p"]
        self.enc.fill_kill_chance(obs, ctx.kind, st, vals)
        return obs, mask, ctx

    def ensure_plan(self, st: dict, *, ctx: Ctx, preview, sc, state, acting: bool, save) -> None:
        if self.dynamic_upper and state.policy_plan is None:
            self.encode(st, ctx, preview=preview, sc=sc, state=state, acting=acting, save=save)

    def report(self, telemetry, st, obs, mask, capture, vote):
        if capture:
            telemetry["actionProbabilities"] = ranked_actions(capture[0][0], mask)
        if len(capture) > 1:
            value = float(np.asarray(capture[1]).reshape(-1)[0])
            if math.isfinite(value):
                telemetry["winProbability"] = 1 / (1 + math.exp(-max(-10, min(10, value))))
        if vote:
            telemetry["voteActions"] = np.flatnonzero(mask).tolist()
        plan = obs[self.enc.dim:]
        if self.dynamic_upper:
            primary = (st["self"].get("policyPlan") or {}).get("P")
            if primary:
                telemetry["primaryBond"] = primary
        elif len(plan) and plan[0] and self.plan.bond_ids:
            index = plan[1:1 + len(self.plan.bond_ids)].argmax()
            telemetry["primaryBond"] = self.plan.bond_ids[index]
        cards = (st["match"].get("sp") or {}).get("cards") or []
        if cards and "cards" in self.enc.blocks:
            start = self.enc.blocks["cards"][0]
            telemetry["bountyChances"] = [
                float(obs[start + i * FC + 10]) if card and card.get("kind") == "bounty" else None
                for i, card in enumerate(cards)]

    def decide(self, st: dict, kind: str, *, ctx: Ctx, preview, sc, state, acting: bool, save,
               telemetry=None, overrides: bool = False, preferred_fn=None,
               only: slice | None = None, selected_uid: str | None = None):
        failed_layers = [b["bondId"] for b in (st["self"].get("bonds") or []) if b.get("layerReadFailed")]
        if failed_layers:
            raise Retry(f"Unverified bond layers: {', '.join(failed_layers)}")
        t0 = time.perf_counter()
        training_mask = np.zeros(self.enc.A, np.uint8) if self.beta else None
        obs, mask, ctx = self.encode(st, ctx, preview=preview, sc=sc, state=state, acting=acting, save=save,
                                     selected_uid=selected_uid, training_mask=training_mask)
        masked = []
        preferred = None
        if kind == "prep" and only is None:
            masked = mask_unverified_prep_actions(mask, st["self"])
            if self.beta:
                start = self.policy.spec["act"]["UPPER_EQUIP"]
                for i in np.flatnonzero(self.enc.rows(obs, "upperItem")[:, 0]):
                    if not mask[start + i]:
                        reason = ("requires two prep actions" if ctx.actions + 2 > self.enc.max_actions
                                  else "no verified rack source and executable target")
                        masked.append({"action": self.action_name(start + i), "reason": reason})
        elif self.beta and kind == "target":
            start = self.policy.spec["act"]["UPPER_TARGET"]
            masked.extend(
                {"action": self.action_name(start + i), "reason": "live execution or overlay restriction"}
                for i in np.flatnonzero(self.enc.rows(obs, "upperTarget")[:, 0]) if not mask[start + i]
            )
        if training_mask is not None:
            mask &= training_mask
        if kind == "prep" and only is None and preferred_fn is not None:
            preferred = preferred_fn(st, mask)
        if only is not None:
            allowed = np.zeros_like(mask)
            allowed[only] = mask[only]
            mask = allowed
            if not mask.any():
                raise Stop("No visible reward can be taken")
        if self.dynamic_upper and not mask.any():
            raise Stop(f"No executable {self.capabilities.adapter} action for {kind}")
        capture = [] if telemetry is not None else None
        if preferred is not None:
            a = preferred
        elif capture is None:
            a = int(self.policy.act(obs[None], mask[None])[0])
        else:
            a = int(self.policy.act(obs[None], mask[None], capture=capture)[0])
        if telemetry is not None:
            self.report(telemetry, st, obs, mask, capture,
                        vote=kind == "card" and only is None and preferred is None)
        legal = [self.action_name(i) for i in np.nonzero(mask)[0]]
        row = {
            "screen": kind,
            "round": st["match"]["round"],
            "decision": kind if preferred is None else "buy income doll",
            "action": self.action_name(a),
            "actionId": a,
            "itemUid": selected_uid,
            "dataId": self.policy.spec["dataId"],
            "overrides": bool(overrides),
            "legal": legal,
            "obsHash": hashlib.sha1(obs.tobytes()).hexdigest()[:12],
            "ctx": {**ctx.__dict__, "masked": masked},
            "state": st,
            "inferMs": round((time.perf_counter() - t0) * 1000, 1),
        }
        if training_mask is not None:
            row["trainingLegalActionIds"] = np.flatnonzero(training_mask).tolist()
            row["executableActionIds"] = np.flatnonzero(mask).tolist()
        if kind == "target":
            command = self.target_command(a, st, selected_uid)
        elif kind == "card":
            command = self.card_command(a)
        elif kind == "reward" or only is not None:
            command = dict(name="reward", slot=a - ACT["REWARD"])
        else:
            command = self.prep_command(a, row, st)
        return Prediction(a, row, command)
