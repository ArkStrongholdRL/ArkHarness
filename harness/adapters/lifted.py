"""ArkGuardRL Lifted BC. Shares the dynamic upper encoder and equipment commands."""

import hashlib
from dataclasses import replace

from ..core.errors import Stop
from .local.backend import LocalPolicyBackend
from .local.policy import Policy
from .local.ppo20_contract import NEWSIM_DATA_ID
from .profiles import BAND, FUZOU_HASHES, PROFILES, ROUTES, checkpoint_name

SHA256 = "036c55ba599611a670e5e4cd43f8295fe362e094df7ec66ebc75fae4a3a8b800"
CHECKPOINT_ROUTES = ("ursusShip", "lethaniaShip")


class LiftedPolicy(Policy):
    def __init__(self, ckpt, **kwargs):
        # Verify the source identity before anything is loaded: the checkpoint itself, or for ONNX the
        # checkpoint hash recorded at export (the export record also pins the ONNX file's own hash).
        record = self.sidecar(ckpt) if ckpt.with_suffix(".onnx").is_file() else None
        if record is not None:
            digest = record.get("sha256")
        else:
            with ckpt.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
        name = checkpoint_name(ckpt)
        if digest != FUZOU_HASHES.get(name, SHA256):
            raise ValueError(f"Unexpected ArkGuardRL checkpoint hash for {ckpt.name}")
        if name in FUZOU_HASHES:
            kwargs["dynamic_engine"] = ckpt.parent.parent / "engine"
        super().__init__(ckpt, **kwargs)

    def validate_dynamic(self):
        spec = self.spec
        upper = spec["dynamicUpper"]
        commands = spec.get("commandActions") or {}
        if (spec.get("dataId") != NEWSIM_DATA_ID or spec.get("version") != 3
                or spec.get("dim") != 6185 or spec.get("actions") != 263
                or len(spec.get("bonds", [])) != 26 or spec.get("upperEquip") is not True
                or upper.get("version") != "dynamic-upper-v1" or upper.get("baseActions") != 175
                or tuple(upper.get("order", ())) != CHECKPOINT_ROUTES
                or (commands.get("action0"), commands.get("count")) != (189, 74)):
            raise ValueError("Lifted requires the 6185 × 263 dynamic-upper-v1 training contract")


class LiftedBackend(LocalPolicyBackend):
    primary_routes = ROUTES

    def __init__(self, policy, *, gd=None):
        super().__init__(policy)
        self.log_subdir = "lifted"
        name = checkpoint_name(getattr(policy, "checkpoint", None))
        if name in FUZOU_HASHES:
            profile = PROFILES[name]
            self.log_subdir = profile.log_dir
            self.primary_routes = profile.choices[BAND]
        self.engine_options.update(boss10_budget=16, allow_direct=False)
        self.capabilities = replace(self.capabilities, adapter="lifted", commander="fixed",
                                    bond_group="ordered", regulation=(20, 20),
                                    controls=(*self.capabilities.controls, "primaryVote"))
        if gd is not None:
            self.configure(gd)
            self.check_width()

    def probe_info(self):
        return {**super().probe_info(), "backend": "lifted", "commander": BAND,
                "routes": list(self.primary_routes), "secondary": "paired"}

    def primary_order(self, vote):
        counts = (vote or {}).get("counts", {})
        return sorted(self.primary_routes, key=lambda key: -counts.get(key, 0))

    def decorate_screen_state(self, st, state):
        super().decorate_screen_state(st, state)
        st["config"]["primaryOrder"] = self.primary_order(state.primary_vote)

    def opening_bond_choice(self, state, highlighted, rules, *, vote=None):
        match = state["match"]
        groups = match["bondChoice"]["groups"]
        # The unselected group in the preview changes when we select the other group.
        fixed = set(match.get("disabledBonds") or []).difference(*groups)
        choices = (highlighted, 1 - highlighted) if highlighted in (0, 1) else (0, 1)
        for bond in self.primary_order(vote):
            for i in choices:
                disabled = sorted(fixed.union(groups[1 - i]))
                if bond not in disabled and not rules.bond_unavailable(bond, disabled):
                    return {"group": i, "bond": bond, "disabledBonds": disabled}
        raise Stop("No preferred Lifted opening route is available")

    def commander_options(self, state, game, rules, seed, rng):
        name = self.gd.band(BAND)["name"]
        return BAND, {name: BAND}, {"source": "lifted", "forced": BAND, "allowed": [BAND]}

    def action_name(self, action):
        spec = self.policy.spec
        upper = spec["dynamicUpper"]
        command = spec["commandActions"]["action0"]
        if action >= command:
            return f"command{action - command}"
        if action >= upper["lineupAction0"]:
            return f"lineup{action - upper['lineupAction0']}"
        if action >= upper["baseActions"]:
            return f"primary_{upper['bonds'][action - upper['baseActions']]}"
        return super().action_name(action)
