"""Siracusa V23 economy decisions with the Harness placement generator."""
import json
from dataclasses import replace
from pathlib import Path

from ..core.errors import Stop
from ..core.opening import group_options
from .alpha import AlphaBackend, AlphaPolicy
from .alpha_assets import read_weight
from .alpha_nets import DecisionNet
from .siracusa_assets import BAND, BOND, DIGESTS, SPEC, WEIGHT


class SiracusaPolicy(AlphaPolicy):
    alpha_multi = False

    def __init__(self, checkpoint):
        self.checkpoint = Path(checkpoint).resolve()
        data = read_weight(self.checkpoint, DIGESTS[WEIGHT])
        meta = json.loads(read_weight(self.checkpoint.with_name(SPEC), DIGESTS[SPEC]))
        # V23 carries a separate suzuran.* head. DecisionNet binds only the economy graph's tensors.
        self.economy = DecisionNet(data, json.dumps(meta["spec"]))

    def net(self, st):
        if st["self"].get("bandId") != BAND:
            raise Stop("Siracusa V23 需要铃兰指挥官")
        return self.economy


class SiracusaBackend(AlphaBackend):
    log_subdir = "siracusa-ai"
    capabilities = replace(AlphaBackend.capabilities, adapter="siracusa-ai", squad_picks=())

    def probe_info(self):
        return dict(backend="JayziLi/siracusa-ai-v23", checkpoint=str(self.checkpoint_ref()), device="cpu")

    def opening_bond_choice(self, state, highlighted, rules):
        _, options = group_options(state["match"], BOND)
        choice = next((option for option in options if option["group"] == highlighted), options[0])
        return {**choice, "bond": BOND}

    def commander_options(self, state, game, rules, seed):
        return BAND, {self.gd.band(BAND)["name"]: BAND}, {"source": self.log_subdir}
