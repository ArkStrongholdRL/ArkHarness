"""Run as python -m test.adapter_contract. No device, engine or external handler."""
import json
import sys
from types import SimpleNamespace

from harness.core.actions import ACT, Ctx
from harness.core.errors import Stop
from harness.adapters.profiles import routes_for
from harness.decision import create_decision_backend
from harness.live import Rules, load


def main():
    gd = load()
    Rules(gd)
    mcp = create_decision_backend(backend="mcp", mcp_handler=lambda payload: {"action": "freeze"})
    mcp.configure(gd)
    result = mcp.decide({"match": {"round": 1}, "self": {"shop": {"frozen": True}}}, "prep", ctx=Ctx())
    if result.command != {"name": "freeze", "frozen": False}:
        raise ValueError(result)
    leaked = set(sys.modules).intersection({
        "harness.adapters.local.encoder", "harness.adapters.local.policy", "harness.adapters.strong", "harness.adapters.local"})
    if leaked:
        raise ValueError(leaked)

    from harness.adapters.strong import StrongBackend
    strong = StrongBackend(SimpleNamespace())
    manifest = json.loads(json.dumps(strong.capabilities.describe()))
    if (manifest["opening"] != dict(commander="model", bondGroup="model", squadPicks=[]) or manifest["controls"]
            or manifest["outputs"] != ["selectedProbability"]):
        raise ValueError(manifest)
    if "harness.adapters.local.encoder" in sys.modules:
        raise ValueError("Strong imported the PPO encoder")
    for verb, name in [("choice", "card"), ("commandChoice", "commandChoice"), ("reward", "reward")]:
        action = dict(t="g." + verb, idx=3)
        if strong.decode(dict(action=action), {}) != dict(name=name, slot=3):
            raise ValueError(action)

    from harness.adapters.local import LocalPolicyBackend
    from harness.adapters.lifted import LiftedBackend
    lifted = LiftedBackend(SimpleNamespace(spec={"dataId": "test"}))
    if set(lifted.capabilities.controls) != {"cardVote", "primaryVote"}:
        raise ValueError(lifted.capabilities)
    from dataclasses import replace
    targets = {"band_bonus": ("ursusShip", "yanShip"), "band_jesica": ("yanShip",)}
    caps = replace(lifted.capabilities, targets=targets)
    assert caps.describe()["opening"]["commanders"]["band_jesica"] == ["yanShip"]
    assert routes_for(targets, None) == ("yanShip",)
    caps.validate_opening("band_bonus", "ursusShip")
    for key, route in [(None, "ursusShip"), ("band_jesica", "ursusShip"), ("band_gain", None)]:
        try:
            caps.validate_opening(key, route)
        except Stop:
            continue
        raise AssertionError((key, route))
    ppo = LocalPolicyBackend(SimpleNamespace(spec={"dataId": "test"}))
    r4 = LocalPolicyBackend(SimpleNamespace(spec={"dataId": "test", "upperEquip": True,
                                                  "dynamicUpper": {}, "limits": {"REWARDS": 6}}))
    for adapter in (lifted, r4, ppo, strong, mcp):
        expected = [] if adapter in (strong, mcp) else ["赤刃明霄陈", "莫菲丝"]
        if adapter.capabilities.describe()["opening"]["squadPicks"] != expected:
            raise ValueError(adapter.capabilities)
    for adapter, slot in [(ppo, 1), (mcp, 1), (r4, 4), (strong, 4)]:
        st = {"self": {"shop": {"slots": []}}}
        first, last = dict(id="a"), dict(id="b")
        kind, only, slots = adapter.reward_view(st, [(0, first), (4, last)])
        offers = st["self"]["shop"]["rewardOffer"]["slots"]
        if (slots[slot] != 4 or offers[slot] != last or only.start != ACT["REWARD"]
                or kind != ("prep" if slot == 1 else "reward")):
            raise ValueError((kind, slots, offers))
    print("Adapter imports, capabilities, native draft commands and reward slot mappings passed")


if __name__ == "__main__":
    main()
