"""AlphaArk checkpoints and their opening and action choices."""
import hashlib
import zipfile
from pathlib import Path

from ...core.errors import Stop
from ...core.opening import group_options
from ...planning.commands import CLICK_BANDS
from ...planning.rules import chess_command_target
from ..contract import INPUTS, SHOP_COMMANDS, Capabilities
from ..economy import EconomyBackend, command_choice, predict
from ..networks import DecisionNet, read_weight
from ..profiles import ALPHA_BANDS, ALPHA_MULTI, BAND, PROFILES
from .assets import DIGESTS, RELEASE


class AlphaPolicy:
    def __init__(self, checkpoint):
        self.checkpoint = Path(checkpoint).resolve()
        self.alpha_multi = self.checkpoint.name == ALPHA_MULTI
        self.loaded = None
        if not self.alpha_multi:
            spec = self.checkpoint.with_name(self.checkpoint.name + ".json")
            self.loaded = BAND, DecisionNet(read_weight(self.checkpoint, DIGESTS[self.checkpoint.name]),
                                            read_weight(spec, DIGESTS[spec.name]))

    def unpack(self, band):
        """A commander's weights: the base's bytes XOR its own difference."""
        if band in CLICK_BANDS:
            band = BAND  # Share only the network. Core needs the actual commander.
        if band not in ALPHA_BANDS:
            raise Stop(f"Unsupported AlphaArk commander: {band}")
        with zipfile.ZipFile(self.checkpoint) as archive:
            raw = archive.read("base.bin")
            if band != BAND:
                delta = archive.read(band + ".xor")
                raw = (int.from_bytes(raw, "little") ^ int.from_bytes(delta, "little")).to_bytes(len(raw), "little")
            spec = archive.read(band + ".json")
        if tuple(hashlib.sha256(v).hexdigest() for v in (raw, spec)) != ALPHA_BANDS[band][1:]:
            raise Stop(f"Invalid AlphaArk commander weights: {band}")
        return raw, spec

    def net(self, st):
        """The network of this commander. A match keeps it, so only the latest stays loaded."""
        band = st["self"].get("bandId") if self.alpha_multi else BAND
        if self.loaded is None or self.loaded[0] != band:
            self.loaded = band, DecisionNet(*self.unpack(band))
        return self.loaded[1]

    def predict(self, st, phase, **options):
        return predict(self.net(st), st, phase, **options)


def should_click(own, offer, choice):
    """Choose whether to spend an available command before the network's action."""
    band, cost, shop = offer["bandId"], offer["currentCost"], own["shop"]
    slots = [s for s in shop.get("slots") or () if s and not s.get("sold") and s.get("id")]
    refresh = choice["kind"] == "refresh" and shop.get("refreshPrice") == 1
    if band == "band_price":
        return any(s["kind"] == "item" and (s.get("price") or 0) > 0 for s in slots)
    if band == "band_fund":
        return True
    if band == "band_support":
        return refresh
    if band == "band_high":
        return refresh and bool(own["board"]) and own["funds"] > cost
    if band == "band_equipment":
        return refresh and any(s["kind"] == "item" for s in slots)
    if band in ("band_rich", "band_closeout"):
        cards = [s for s in slots if s["kind"] == "chess"]
        return bool(cards) and cost <= sum(s.get("price") or 0 for s in cards)
    return band in ("band_kazimier", "band_ursus") and cost <= 2


class AlphaBackend(EconomyBackend):
    result_key = "alphaArk"
    log_subdir = "alpha-ark"
    capabilities = Capabilities(
        "alpha-ark", INPUTS + ("deployTiles", "bondChoice", "activeCommand"), ("selectedProbability",),
        SHOP_COMMANDS + ("move", "equip", "command", "clickCommand", "end"), commander="fixed", bond_group="model",
        reward_slots=6, supply="model", regulation=PROFILES[ALPHA_MULTI].levels,
        squad_picks=("赤刃明霄陈", "莫菲丝"))

    def choose(self, st, phase, **options):
        own = st["self"]
        # A command cannot make room for a recruit.
        offer = own.get("activeCommand") if phase == "econ" and not options.get("make_room") else None
        if offer and "targets" in offer and own.get("bandId") in (self.capabilities.targets or {}):
            target = chess_command_target(self.gd, own, offer["targets"])
            return command_choice(offer, target, "command_start")
        result = self.policy.predict(st, phase, **options)
        if (offer and self.policy.alpha_multi and own.get("bandId") in CLICK_BANDS
                and should_click(own, offer, result["action"])):
            return {"action": {"kind": "clickCommand", "bandId": offer["bandId"], "cost": offer["currentCost"]},
                    "probability": None, "decisionSource": "click_command"}
        return result

    def probe_info(self):
        return {"backend": f"Archettto/alpha-ark-{RELEASE}", "checkpoint": str(self.checkpoint_ref()), "device": "cpu"}

    def opening_bond_choice(self, state, highlighted, rules):
        _, options = group_options(state["match"])
        if self.policy.alpha_multi and not state["self"].get("bandId"):
            state = {**state, "self": dict(state["self"], bandId=BAND)}

        def value(option):
            match = {**state["match"], "disabledBonds": option["disabledBonds"],
                     "bondChoice": {**state["match"]["bondChoice"], "picked": option["group"]}}
            view = {**state, "match": match}
            return self.policy.predict(view, "diy", stats=dict(steps=0, buys=0, sells=0, refreshes=0))["value"]

        return {**max(options, key=value), "bond": None}

    def commander_options(self, state, game, rules, seed):
        chosen = state["self"].get("bandId")
        band = (chosen or BAND) if self.policy.alpha_multi else BAND
        # The default can be locked, or a teammate can hold it first, so every other supported commander backs it up.
        # A configured commander drops them in apply_target_commander.
        others = ([key for key in ALPHA_BANDS if key != band and self.gd.band_allowed(key)]
                  if self.policy.alpha_multi else [])
        return band, {self.gd.band(key)["name"]: key for key in (band, *others)}, {"source": "alpha-ark"}
