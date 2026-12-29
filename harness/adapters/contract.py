"""Public adapter contract. Fields name capabilities, never training feature offsets."""
from copy import deepcopy
from dataclasses import dataclass, replace
from ..core.actions import ACT, action_name, owned
from ..core.errors import Stop
from .alpha_layout import layout
from .profiles import PROFILES, checkpoint_name, routes_for


@dataclass(frozen=True)
class Capabilities:
    adapter: str
    inputs: tuple[str, ...]
    outputs: tuple[str, ...]
    commands: tuple[str, ...]
    commander: str
    bond_group: str
    controls: tuple[str, ...] = ()
    reward_slots: int | None = None
    supply: str = "rules"
    regulation: tuple[int, int] = (10, 20)
    squad_picks: tuple[str, ...] = ()
    solo_draft: bool = False
    targets: dict[str, tuple[str, ...]] | None = None

    def validate_opening(self, commander, bond):
        if self.targets is None:
            return
        if commander and commander not in self.targets:
            raise Stop(f"{self.adapter} 不支持指挥官 {commander}")
        if bond and bond not in routes_for(self.targets, commander):
            raise Stop(f"{self.adapter} 不支持该开局组合 {commander or '自动'} / {bond}")

    def describe(self):
        opening = dict(commander=self.commander, bondGroup=self.bond_group, squadPicks=list(self.squad_picks))
        if self.solo_draft:
            opening["soloDraft"] = True
        if self.targets is not None:
            opening["commanders"] = {key: list(bonds) for key, bonds in self.targets.items()}
        return dict(adapter=self.adapter, inputs=list(self.inputs), outputs=list(self.outputs),
                    commands=list(self.commands), controls=list(self.controls),
                    opening=opening,
                    rewardSlots=self.reward_slots, supply=self.supply, regulation=list(self.regulation))


INPUTS = ("match", "shop", "hand", "temp", "board", "bonds", "disabledBonds", "nextEnemies")
SHOP_COMMANDS = ("buy", "sell", "level", "refresh", "freeze", "card", "reward")


@dataclass
class Prediction:
    action: int
    row: dict
    command: dict

    def __iter__(self):
        # Keep the public action, log-row unpacking protocol.
        yield self.action
        yield self.row


def indexed_command(action, state):
    """Translate the legacy integer protocol shared by checkpoint and MCP clients."""
    name = action_name(action).rstrip("0123456789")
    if name == "sell":
        piece = owned(state["self"])[action - ACT["SELL"]]
        if not piece:
            raise Stop("Empty sale source")
        return dict(name=name, uid=piece["uid"])
    if name == "buy":
        return dict(name=name, slot=action - ACT["BUY"])
    if name == "freeze":
        return dict(name=name, frozen=True)
    return dict(name=name)


class DecisionBackend:
    log_subdir = ""
    capabilities: Capabilities

    @property
    def profile(self):
        checkpoint = getattr(getattr(self, "policy", None), "checkpoint", None)
        return PROFILES.get(checkpoint_name(checkpoint))

    @property
    def placement(self):
        profile = self.profile
        return profile.placement if profile else None

    def configure(self, gd):
        self.gd = gd
        profile = self.profile
        if profile:
            self.capabilities = replace(self.capabilities, targets=profile.openings(gd))

    def check_width(self):
        pass

    def decorate_screen_state(self, st, state):
        pass

    def plan_end(self, st, *, seconds=1.0):
        """Fill the free places from the hand, hand out the passive equipment and place everyone."""
        return layout(st, fill=True, factory=self.placement, seconds=seconds)

    def action_name(self, action):
        return action_name(action)

    def prep_command(self, action, row, state):
        return indexed_command(action, state)

    def purchase_failed(self, game, rnd):
        """A purchase this adapter chose did not go through."""

    def checkpoint_ref(self):
        from ..config import settings
        return settings("paths").fallback_policy.resolve()

    def close(self):
        pass

    def probe_info(self):
        return {"backend": type(self).__name__}

    def opening_bond_choice(self, state, highlighted, rules):
        return rules.opening_bond_choice(state, highlighted)

    def choose_opening(self, phase, state, options):
        """Return one zero-based index for a solo draft advertised by solo_draft."""
        raise NotImplementedError(phase)

    def commander_options(self, state, game, rules, seed):
        from .opening import rule_commander
        return rule_commander(self.gd, game, seed)

    def model_view(self, st, state):
        view = deepcopy(st)
        self.decorate_screen_state(view, state)
        return view

    def reward_view(self, st, choices):
        capacity = self.capabilities.reward_slots
        slots = [None] * (capacity or len(choices))
        screen_slots = {}
        for i, (slot, offer) in enumerate(choices):
            index = i if capacity is None else slot
            if not 0 <= index < len(slots):
                raise Stop(f"Reward slot {slot} is outside the adapter action space")
            slots[index] = offer
            screen_slots[index] = slot
        st["self"]["shop"].update(slots=[], rewardOffer={"slots": slots})
        return ("reward" if capacity else "prep"), slice(ACT["REWARD"], ACT["PERSONAL"]), screen_slots

    def card_command(self, action):
        return dict(name="card", slot=action - ACT["CARD"])

    def decide(self, st, kind, **kwargs) -> Prediction:
        raise NotImplementedError
