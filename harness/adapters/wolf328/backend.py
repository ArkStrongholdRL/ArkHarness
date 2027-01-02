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
        self.pending_move = None

    def decide(self, st, kind, *, ctx, state, **kwargs):
        if self.turn != (state.game, st["match"]["round"]):
            self.refilling = False
        elif self.pending_move is not None:
            # EconomyBackend records a proposed move. Only keep it if the next view confirms it.
            area, uid = self.pending_move
            if not any(p and p.get("uid") == uid for p in st["self"].get(area) or ()):
                (self.fielded if area == "board" else self.benched).discard(uid)
        self.pending_move = None
        result = super().decide(st, kind, ctx=ctx, state=state, **kwargs)
        if result.command["name"] == "move":
            self.pending_move = result.command["to"]["area"], result.command["uid"]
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
