"""Siracusa V23 economy and Suzuran decisions with the Harness placement generator."""
import hashlib
import json
import math
from pathlib import Path

import numpy as np

from ...catalog import load
from ...core.errors import Stop
from ...core.opening import group_options
from ..contract import INPUTS, SHOP_COMMANDS, Capabilities
from ..economy import EconomyBackend, command_choice, predict
from ..networks import DecisionNet, read_weight, tensor_offsets
from ..profiles import PROFILES
from .assets import BAND, BOND, COMMAND_VOCAB_SHA256, DIGESTS, SPEC, WEIGHT


class SuzuranNet:
    """V23 scores each legal operator and one extra option to wait or pass."""

    def __init__(self, data, shapes):
        self.weights = {}
        for name, shape, start in tensor_offsets(shapes):
            if name.startswith(("suzuran.encode.", "suzuran.actor.")):
                values = np.frombuffer(data, "<f4", count=math.prod(shape), offset=4 * start)
                self.weights[name.removeprefix("suzuran.")] = values.reshape(shape).copy()

        # The sorted V3_1_1 vocabulary used for training is identical in V3_1_2.
        # A change of order would silently assign trained columns to different operators.
        gd = load()
        gains = {key: g["effectKey"] for key, g in gd.raw["garrisons"].items() if g["eventType"] == "SERVER_GAIN"}
        kinds = sorted({c["baseId"] for c in gd.raw["chess"].values() if gains.keys() & set(c.get("garrisonIds") or [])})
        effects = sorted(set(gains.values()))
        vocabulary = "\n".join(kinds + effects).encode()
        if hashlib.sha256(vocabulary).hexdigest() != COMMAND_VOCAB_SHA256:
            raise Stop("Siracusa V23 的铃兰指令特征与当前游戏数据不匹配")
        self.columns = {}
        for key, c in gd.raw["chess"].items():
            keys = [gains[g] for g in c.get("garrisonIds") or [] if g in gains]
            if keys:
                self.columns[key] = [14 + kinds.index(c["baseId"]), *(14 + len(kinds) + effects.index(k) for k in keys)]

    def features(self, st, targets, closing):
        gd, own = load(), st["self"]
        roster = own.get("bonds") or ()
        active = {b["bondId"] for b in roster if b.get("active")}
        layers = {b["bondId"]: b.get("layers") or 0 for b in roster}
        field = {p["uid"] for p in own["board"] if p}
        pieces = {p["uid"]: p["id"] for row in ("board", "hand") for p in own[row] if p}
        x = np.zeros((len(targets) + 1, self.weights["encode.0.weight"].shape[1]), dtype=np.float32)
        x[:, :7] = (st["match"]["round"] / 15, not closing, own["shop"]["level"] / 5, own["funds"] / 20,
                    own["lp"] / 20, BOND in active, layers.get(BOND, 0) / 150)
        x[-1, 7] = 1
        for row, target in enumerate(targets):
            uid = target["uid"]
            key = pieces[uid]
            chess = gd.chess(key)
            bonds = chess["bonds"]
            x[row, 8:14] = (uid in field, chess["isGolden"], chess["tier"] / 6, BOND in bonds,
                            len(active.intersection(bonds)) / 3, sum(layers.get(b, 0) for b in bonds) / 300)
            x[row, self.columns[key]] = 1
        return x

    def scores(self, features):
        def linear(layer, x):
            return x @ self.weights[layer + ".weight"].T + self.weights[layer + ".bias"]

        hidden = np.tanh(linear("encode.0", features))
        encoded = np.tanh(linear("encode.2", hidden))
        context = np.broadcast_to(encoded.mean(axis=0), encoded.shape)
        joint = np.concatenate((encoded, context), axis=1)
        scores = linear("actor.2", np.tanh(linear("actor.0", joint))).ravel()
        if not np.isfinite(scores).all():
            raise Stop("Siracusa V23 铃兰指令分数无效")
        return scores


def v23_inputs(inputs, round_no, hidden_round):
    """Apply the OPS15 goal and blind-core encoding to Core's economy tokens."""
    ti, tf = inputs["ti"].copy(), inputs["tf"].copy()
    tf[(ti[:, 0] == 3) & (ti[:, 1] == 6), 11] = 1
    if len(ti) and ti[0, 0] == 0:
        ti[0, 5] = int(hidden_round is not None and round_no >= hidden_round)
    return {**inputs, "ti": ti, "tf": tf}


class SiracusaPolicy:
    def __init__(self, checkpoint):
        self.checkpoint = Path(checkpoint).resolve()
        data = read_weight(self.checkpoint, DIGESTS[WEIGHT])
        meta = json.loads(read_weight(self.checkpoint.with_name(SPEC), DIGESTS[SPEC]))
        self.economy = DecisionNet(data, json.dumps(meta["spec"]))
        self.suzuran = SuzuranNet(data, meta["spec"]["tensors"])

    def predict(self, st, phase, **options):
        if st["self"].get("bandId") != BAND:
            raise Stop("Siracusa V23 需要铃兰指挥官")

        def extend(inputs, actions):
            return v23_inputs(inputs, st["match"]["round"], st["config"].get("hiddenRound")), actions

        return predict(self.economy, st, phase, extend=extend, **options)


class SiracusaBackend(EconomyBackend):
    log_subdir = "siracusa-ai"
    result_key = "siracusa"
    capabilities = Capabilities(
        "siracusa-ai", INPUTS + ("deployTiles", "bondChoice", "activeCommand"), ("selectedProbability",),
        SHOP_COMMANDS + ("move", "equip", "command", "end"), commander="fixed", bond_group="fixed",
        reward_slots=6, supply="model", regulation=PROFILES[WEIGHT].levels)
    _wait_turn = None

    def choose(self, st, phase, **options):
        # A command cannot make room for a recruit.
        offer = st["self"].get("activeCommand") if phase == "econ" and not options.get("make_room") else None
        if offer and (target := self.command_target(st, offer["targets"], closing=False)):
            return command_choice(offer, target, "command_start")
        result = self.policy.predict(st, phase, **options)
        if (offer and result["action"]["kind"] == "end"
                and (target := self.command_target(st, offer["targets"], closing=True))):
            return command_choice(offer, target, "command_close")
        return result

    def command_target(self, st, targets, *, closing):
        # Ask on the first eligible decision. A wait requests one more choice at the end of shopping.
        if closing != (self._wait_turn == self.turn):
            return None
        own = st["self"]
        if None in (own.get("funds"), own.get("lp"), own["shop"].get("level")):
            return None
        net = self.policy.suzuran
        index = int(net.scores(net.features(st, targets, closing)).argmax())
        if index < len(targets):
            return targets[index]
        self._wait_turn = self.turn
        return None

    def probe_info(self):
        return {"backend": "JayziLi/siracusa-ai-v23", "checkpoint": str(self.checkpoint_ref()), "device": "cpu"}

    def opening_bond_choice(self, state, highlighted, rules):
        _, options = group_options(state["match"], BOND)
        choice = next((option for option in options if option["group"] == highlighted), options[0])
        return {**choice, "bond": BOND}

    def commander_options(self, state, game, rules, seed):
        return BAND, {self.gd.band(BAND)["name"]: BAND}, {"source": self.log_subdir}
