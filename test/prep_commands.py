"""Check model translations and route their outputs through the production graph."""
from types import SimpleNamespace

from harness.decision import DecisionBackend, LocalPolicyBackend
from harness.core.actions import ACT
from harness.adapters.local.encoder import Encoder
from harness.screen.live_bridge import dispatch
from harness.strong import StrongBackend
from .execution_routes import offline


class Port:
    def __init__(self):
        self.tasker = offline()

    def __getattr__(self, name):
        if name.startswith("io_"):
            return lambda *args: self.calls.append(name[3:])
        raise AttributeError(name)

    def check(self, command, expected, *, purchase_merge=False):
        self.calls = []
        facts = dict(command=command["name"], previous=None, confirm=False, moveVisits=0,
                     purchaseMerge=purchase_merge, expanded=True)
        terminal = dispatch(self, "Prep.Decide", facts)
        target = {"buy": "Prep.ShopNext", "level": "Prep.ShopNext", "freeze": "Prep.FrozenNext",
                  "move": "Prep.BoardNext", "sell": "Live.Yield", "equip": "Live.Yield", "ready": "Live.Yield"}
        if self.calls != expected.split() or terminal != target[command["name"]]:
            raise ValueError((command, self.calls, terminal))


def main():
    port = Port()
    state = {"self": dict(hand=[{"uid": 21}], temp=[{"uid": 30}], board=[], shop=dict(frozen=True))}
    base = DecisionBackend()
    strong = StrongBackend(None)
    for verb, args, expected, method in [
        ("g.buy", dict(slot=3), dict(name="buy", slot=3), "buy"),
        ("g.sell", dict(uid=21), dict(name="sell", uid=21), "sell"),
        ("g.levelUp", {}, dict(name="level"), "level"),
        ("g.freeze", {}, dict(name="freeze", frozen=False), "freeze"),
        ("g.move", dict(uid=21, to={"area": "board", "row": 9, "col": 4}),
         dict(name="move", uid=21, to={"area": "board", "row": 9, "col": 4}), "move"),
        ("g.equip", dict(itemUid=30, targetUid=21), dict(name="equip", itemUid=30, targetUid=21), "equip"),
        ("g.ready", {}, dict(name="ready"), "ready battle"),
    ]:
        raw = dict(t=verb, **args)
        command = strong.decode(dict(action=raw), state)
        if command != expected or raw["t"] != verb:
            raise ValueError(command)
        port.check(command, "decide " + method)
        if verb == "g.buy":
            port.check(command, "decide buy", purchase_merge=True)
    if base.prep_command(ACT["SELL"], {}, state) != dict(name="sell", uid=21):
        raise ValueError("Sale UID translation")
    if base.prep_command(0, {}, state)["name"] != "end":
        raise ValueError("Legacy end lost its planning stage")
    local = LocalPolicyBackend.__new__(LocalPolicyBackend)
    local.beta, local.enc = True, Encoder
    local.policy = SimpleNamespace(spec=dict(act=dict(UPPER_EQUIP=100, UPPER_TARGET=150, END=0)))
    selected = local.prep_command(110, {}, state)
    equipped = local.target_command(150, state, selected["itemUid"])
    if equipped != dict(name="equip", itemUid=30, targetUid=21):
        raise ValueError(equipped)
    print("Preparation command translation and dispatch passed")


if __name__ == "__main__":
    main()
