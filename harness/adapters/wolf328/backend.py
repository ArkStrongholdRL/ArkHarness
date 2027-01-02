"""Wolf6.4-328 uses the same live observations as 243, with a final fill-only pass."""
from dataclasses import replace

from ...core.errors import Stop
from ..wolf243.backend import WolfBackend


class Wolf328Backend(WolfBackend):
    update = 328
    digest = "bb072fa21233a36a46e9faba8f8b66b2ae143bc9278716fc8991766bdabf5026"
    graph_hashes = {
        "economy.onnx": "d4282e89686a827976dd8142278be49992770daf37278283bef6b92bcea02f21",
        "placement.onnx": "697fa77f97acfe6d2b1b1b52c260d888ffa7abdc67b8dbfdb36650e44ece940b",
    }
    refill_policy = "2A-v1"
    result_key = "wolf328"
    log_subdir = "wolf6.4-328"
    capabilities = replace(WolfBackend.capabilities, adapter=log_subdir)

    def __init__(self, path):
        super().__init__(path)
        self.refilling = False

    def decide(self, st, kind, *, ctx, state, **kwargs):
        # GameState.policy_plan is saved atomically with the move receipt. A new
        # backend may be resuming this preparation before begin_end has run.
        rnd = st["match"]["round"]
        scope = dict(model=self.log_subdir, game=state.game, round=rnd)
        plan = getattr(state, "policy_plan", None)
        if not isinstance(plan, dict) or any(plan.get(k) != v for k, v in scope.items()):
            state.policy_plan = plan = dict(scope, refilling=False, fielded=[], benched=[])

        self.turn = state.game, rnd
        self.refilling = plan["refilling"]
        self.fielded, self.benched = set(plan["fielded"]), set(plan["benched"])
        # Reward/card views do not confirm a drag. Check the next preparation
        # view, including after an interrupted or deferred move.
        if kind == "prep" and (pending := plan.pop("pending", None)):
            area, uid = pending["area"], pending["uid"]
            if any(p and p.get("uid") == uid for p in st["self"].get(area) or ()):
                (self.fielded if area == "board" else self.benched).add(uid)
                plan.update(fielded=sorted(self.fielded), benched=sorted(self.benched))

        # EconomyBackend also masks its proposed move. Persist only the intent
        # until the next view, never the speculative addition to those sets.
        try:
            result = super().decide(st, kind, ctx=ctx, state=state, **kwargs)
        finally:
            plan["refilling"] = self.refilling
        if result.command["name"] == "move":
            plan["pending"] = dict(area=result.command["to"]["area"], uid=result.command["uid"])
        return result

    def encode(self, st, phase, opts):
        q = super().encode(st, phase, opts)
        q["benched"] = opts.get("benched", [])
        if opts.get("refill"):
            q["refill"] = True
        return q

    def choose(self, st, phase, *, make_room=False, **opts):
        if phase != "econ" or make_room:
            return super().choose(st, phase, make_room=make_room, **opts)
        if not self.refilling:
            result = super().choose(st, phase, **opts)
            if result["action"]["kind"] != "end":
                return result
            self.refilling = True

        # The engine rechecks deploy cap, hand and terrain after each observed move.
        result = super().choose(st, phase, refill=True, **opts)
        if result["action"]["kind"] not in ("field", "end"):
            raise Stop("Wolf6.4-328 补员阶段返回了非法动作")
        result["refill"] = True
        return result
