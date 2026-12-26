"""ArkGuardRL solo regulation 20: one network per core bond. ArkGuardRL-Core lists the actions and the inputs.

The files come from the training checkpoints with their weights inside: inputs of one state, outputs (logits, value).
"""
from functools import partial
from pathlib import Path

import numpy as np
import onnxruntime as ort

from ..core.actions import owned
from ..core.errors import Stop
from ..core.opening import group_options
from .economy import EconomyBackend, predict
from .contract import Capabilities, INPUTS, SHOP_COMMANDS
from .solo20_assets import SOLO20

# Position + 1 in Core's BONDS is the network's bond input.
CORES = ("yanShip", "sargonShip", "victoriaShip", "kjeragShip", "egirShip", "siracusaShip", "kazimierzShip", "ursusShip",
         "iberiaShip", "lethaniaShip")


# Extra income the engine's inputs leave out: these dolls vanish once equipped. Item → (coins every round, coins next round).
DOLLS = {"chess_item_2_05_e_a": (1, 0), "chess_item_2_05_e_b": (2, 0), "chess_item_2_07_e_a": (0, 2), "chess_item_2_07_e_b": (0, 4)}
USE, FUNDS = 12, 42  # The candidate type of a skill, and the column of the funds in `cd`. The price follows it.
FORESIGHT, INVESTOR = 16, 18  # Core's BONDS position + 1


class Solo20Policy:
    def __init__(self, checkpoint):
        self.checkpoint = Path(checkpoint).resolve()
        if not self.checkpoint.is_file():
            raise Stop(f"缺少模型文件 {self.checkpoint}")
        _, self.bond, _, self.squad = SOLO20[self.checkpoint.name]
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        self.session = ort.InferenceSession(str(self.checkpoint), options, providers=["CPUExecutionProvider"])
        if self.session.get_modelmeta().custom_metadata_map.get("core") != self.bond:
            raise Stop(f"{self.checkpoint.name} 不是 {self.bond} 的模型")
        self.types = {x.name: np.float32 if "float" in x.type else np.int64 for x in self.session.get_inputs()}
        self.income = self.due = 0

    @staticmethod
    def extend(inputs, actions, offer):
        """Encode a skill like training did, using end-of-prep funds and the target's sell row."""
        if "targets" in offer:
            uses = [(t["uid"], dict(kind="command", effectId=offer["effectId"], targetUid=t["uid"]))
                    for t in offer["targets"]]
        else:
            uses = [(None, dict(kind="clickCommand", bandId=offer["bandId"], cost=offer["currentCost"]))]
        kinds, out = [a["kind"] for a in actions], list(actions)
        end, sales = kinds.index("end"), {a["uid"]: i for i, a in enumerate(actions) if a["kind"] == "sell"}
        funds = max(1.0, float(inputs["cd"][end, FUNDS]) * 20)
        rows = {name: [np.asarray(inputs[name])] for name in ("ct", "cy", "ca", "cb", "ci", "cd", "ptr")}
        for uid, use in uses:
            source = end if uid is None else sales.get(uid)
            if source is None:
                continue
            for row in rows.values():
                row.append(row[0][source:source + 1].copy())
            rows["ct"][-1][:] = USE
            rows["cd"][-1][:] = rows["cd"][0][end]
            rows["cd"][-1][0, FUNDS + 1] = offer["currentCost"] / funds
            out.append(use)
        return {**inputs, **{name: np.concatenate(row) for name, row in rows.items()}}, out

    def choose(self, inputs):
        ti, tf = inputs["ti"][:, :17], np.array(inputs["tf"], np.float32)
        tf[0, 30:32] = self.income / 3, self.due / 5
        active = (ti[:, 0] == 3) & (tf[:, 1] > 0)
        layers = tf[:, 3] * 100
        tf[:, 11] = np.where(active & (ti[:, 1] == FORESIGHT), layers.round() % 10 / 10, tf[:, 11])
        tf[:, 12] = np.where(active & (ti[:, 1] == INVESTOR), layers >= 99.9, tf[:, 12])
        feed = {**inputs, "ti": ti, "tf": tf, "core": np.array(CORES.index(self.bond) + 1)}
        logits, value = self.session.run(None, {name: np.asarray(feed[name], kind) for name, kind in self.types.items()})
        if not np.isfinite(logits).all():
            raise RuntimeError("The decision network's output is not finite")
        best = int(logits.argmax())
        return best, float(1 / np.exp(logits.astype(np.float64) - logits[best]).sum()), float(value)


class Solo20Backend(EconomyBackend):
    result_key = "solo20"

    def __init__(self, policy):
        super().__init__(policy)
        self.log_subdir = policy.checkpoint.stem
        self.income, self.due, self.worn = {}, {}, None
        self.capabilities = Capabilities(
            "solo20", INPUTS + ("deployTiles", "bondChoice", "activeCommand"), ("selectedProbability",),
            SHOP_COMMANDS + ("move", "equip", "command", "clickCommand", "end"), commander="fixed", bond_group="model",
            reward_slots=6, supply="model", regulation=(1, 20), squad_picks=policy.squad)

    def probe_info(self):
        return {"backend": "ArkGuardRL/solo20", "checkpoint": str(self.checkpoint_ref()), "device": "cpu"}

    def choose(self, st, phase, **options):
        own = st["self"]
        if own.get("bandId") and own["bandId"] not in self.capabilities.targets:
            raise Stop(f"{self.log_subdir} 不支持指挥官 {own['bandId']}")
        offer = own.get("activeCommand") if phase == "econ" else None
        extend = partial(self.policy.extend, offer=offer) if offer else None
        return predict(self.policy, st, phase, extend=extend, **options)

    def decide(self, st, kind, *, ctx, state, **kwargs):
        """Keep the dolls' income by game. An equip counts once its doll has left the hand and the equipment row."""
        rnd, pieces = st["match"]["round"], {p["uid"]: p["id"] for p in owned(st["self"]) if p}
        if self.worn and self.worn[0] == state.game and self.worn[2] not in pieces:
            _, when, _, item = self.worn
            every, once = DOLLS[item]
            self.income[state.game] = self.income.get(state.game, 0) + every
            self.due[state.game, when] = self.due.get((state.game, when), 0) + once
        self.worn = None
        self.policy.income, self.policy.due = self.income.get(state.game, 0), self.due.get((state.game, rnd), 0)
        prediction = super().decide(st, kind, ctx=ctx, state=state, **kwargs)
        choice = prediction.row[self.result_key]["action"]
        if choice["kind"] == "equip" and pieces.get(choice["item"]) in DOLLS:
            self.worn = state.game, rnd, choice["item"], pieces[choice["item"]]
        return prediction

    def opening_bond_choice(self, state, highlighted, rules):
        """The group that leaves the network's bond open. A briefing that disables it in both groups stops here."""
        _, options = group_options(state["match"], self.policy.bond)
        return {**next((o for o in options if o["group"] == highlighted), options[0]), "bond": self.policy.bond}

    def commander_options(self, state, game, rules, seed):
        band = state["self"].get("bandId") or SOLO20[self.policy.checkpoint.name][2][0]
        return band, {self.gd.band(band)["name"]: band}, {"source": "solo20"}
