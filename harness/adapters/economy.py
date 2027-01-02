"""Shared protocol for policies scoring ArkGuardRL-Core economy candidates."""
import time

from ..catalog import load
from ..core.actions import ACT, HAND, TEMP, action_name, owned
from ..core.errors import Stop
from ..engine import engine_for, engine_view, mode_of
from .layout import layout
from .contract import DecisionBackend, Prediction

MOVE, EQUIP, COMMAND, DESTROY = 200, 201, 202, 203
# Equipping 投机骰子 forces an unsupported command draft. Skip acquisition too.
EXCLUDED = ("chess_item_5_06",)


def engine_state(st):
    """The native engine expects a null slot for a sold card. Preserve the screen's slot numbers."""
    own = st["self"]
    shop = own.get("shop") or {}
    slots = shop.get("slots")
    if not slots:
        return st
    # Operator cards stay visible with a full hand: the engine rules out buying them, and the policy
    # must see a card that would complete a merge to choose a sale for it.
    full = {"item"} if sum(map(bool, (own.get("temp") or [])[:TEMP])) == TEMP else set()
    # An unread price is not a free offer. It also produces non-finite native policy features.
    slots = [slot if slot and not slot.get("sold") and slot.get("price") is not None
             and slot.get("kind") not in full else None for slot in slots]
    return {**st, "self": {**own, "shop": {**shop, "slots": slots}}}


def full_hand_reward(own):
    """Resolve a mandatory free recruit when the engine rules out every slot."""
    shop = own.get("shop") or {}
    slots = (shop.get("rewardOffer") or {}).get("slots") or []
    choices = [(i, card) for i, card in enumerate(slots) if card]
    if (not shop.get("rewardPending") or not shop.get("rewardPhase") or not choices
            or any(card.get("sold") or card.get("kind") != "chess" or card.get("price") != 0
                   or not card.get("id") for _, card in choices)):
        return None
    gd = load()
    if not all(gd.chess(card["id"]) for _, card in choices):
        return None
    # Prefer an immediate merge, then another copy. The ledger queues overflow.
    def priority(choice):
        cid = choice[1]["id"]
        copies = sum(1 for piece in owned(own) if piece and piece["kind"] == "chess" and piece["id"] == cid)
        need = gd.merge_count(cid)
        return bool(need > 1 and copies + 1 >= need and gd.golden_id_of(cid)), copies

    index, _ = max(choices, key=priority)
    return dict(action=dict(kind="offer", idx=index), count=len(choices), value=None, probability=None,
                fallback="full hand recruitment")


def only_moving_pieces(inputs, actions):
    """Mask every candidate but sales and moves: the game has no room for the pending recruit."""
    keep = [i for i, action in enumerate(actions) if action["kind"] in ("sell", "field", "bench")]
    if not keep:
        raise Stop("手牌已满，游戏拒绝了免费招募，且没有可出售或移动的候选动作")
    rows = {name: inputs[name][keep] for name in ("ptr", "cd", "ct", "cy", "ca", "cb", "ci")}
    return {**inputs, **rows}, [actions[i] for i in keep]


def cap_layers(inputs):
    """Core encodes bond layers up to 999; these networks were trained with a cap of 300."""
    import numpy as np

    tf = np.array(inputs["tf"], np.float32)
    bonds = np.asarray(inputs["ti"])[:, 0] == 3  # bond tokens; column 3 is layers / 100
    tf[bonds, 3] = np.minimum(tf[bonds, 3], 3)
    return {**inputs, "tf": tf}


def predict(net, st, phase, *, extend=None, make_room=False, **options):
    engine = engine_for(mode_of(st))
    view = engine_view(engine_state(st))
    excluded = list(EXCLUDED)
    own = st["self"]
    hand = (own.get("hand") or [])[:HAND]
    # The pager grants a recruit immediately. A beacon frees its target's slot first.
    beacons = {}
    if phase == "econ" and len(hand) == HAND and all(hand):
        gd = load()
        for piece in own.get("temp") or ():
            if not piece:
                continue
            item = gd.item(piece["id"]) or {}
            effect = (item.get("buffs") or [{}])[0].get("key")
            if effect == "use_equip_spe_goods_first_bond":
                excluded.append(piece["id"])
            elif effect == "equip_tier_recr_gift":
                beacons[piece["uid"]] = piece["id"]

    def decide():
        inputs, actions = engine.inputs(view, phase, exclude=excluded, **options)
        inputs = cap_layers(inputs)
        if extend is not None:
            inputs, actions = extend(inputs, actions)
        if make_room:
            inputs, actions = only_moving_pieces(inputs, actions)
        best, probability, value = net.choose(inputs)
        return dict(value=value, probability=probability, count=len(actions), action=actions[best])

    try:
        result = decide()
    except RuntimeError as error:
        if (phase == "offer" and str(error) == "no executable offer candidate"
                and len(hand) == HAND and all(hand) and (reward := full_hand_reward(own))):
            return reward
        raise
    action = result.get("action") or {}
    if (action.get("kind") == "equip" and action["item"] in beacons
            and not any(p["uid"] == action["target"] for p in hand)):
        excluded.extend(beacons.values())
        return decide()
    return result


def decode(choice, own):
    kind = choice["kind"]
    if kind == "clickCommand":
        return COMMAND, dict(name=kind, bandId=choice["bandId"], cost=choice["cost"])
    if kind == "command":
        return COMMAND, {"name": kind, "effectId": choice["effectId"], "targetUid": choice["targetUid"]}
    if kind in ("field", "bench"):
        return MOVE, dict(name="move", uid=choice["uid"], to=choice["to"], dir="RIGHT")
    if kind == "equip":
        command = dict(name=kind, itemUid=choice["item"], targetUid=choice["target"])
        if choice.get("replace_slot") is not None:
            command["replaceSlot"] = choice["replace_slot"]
        return EQUIP, command
    if kind == "destroy":
        return DESTROY, dict(name=kind, uid=choice["uid"])
    if kind == "sell":
        i = next(i for i, piece in enumerate(owned(own)) if piece and piece["uid"] == choice["uid"])
        return ACT["SELL"] + i, dict(name=kind, uid=choice["uid"])
    if kind in ("offer", "buy", "card"):
        name = "reward" if kind == "offer" else kind
        return ACT[name.upper()] + choice["idx"], dict(name=name, slot=choice["idx"])
    if kind == "freeze":
        return ACT["FREEZE"], dict(name=kind, frozen=True)
    if kind in ("end", "refresh", "level"):
        return ACT[kind.upper()], dict(name=kind)
    raise Stop(f"Unsupported economy action {choice}")


def command_choice(offer, target, source):
    return {"action": {"kind": "command", "effectId": offer["effectId"], "targetUid": target["uid"]},
            "decisionSource": source, "probability": None}


class EconomyBackend(DecisionBackend):
    """Keep turn statistics and decode the selected candidate, independently of the policy."""
    result_key = "economy"

    def __init__(self, policy):
        self.policy = policy
        self.turn = None

    def plan_end(self, st, *, seconds=1.0):
        # Keep reserves in rehearsal. Core places summons without changing the policy's roster or gear.
        return layout(engine_state(st), fill=False, factory=self.placement, seconds=seconds)

    def reward_deployment(self, st):
        """Use the placement model's extra operator, leaving existing units in place."""
        from ..planning.layout import as_tile, permits, piece_features
        own = st["self"]
        if not own.get("deployCap") or own["deployCount"] >= own["deployCap"]:
            return None
        occupied = {(p["row"], p["col"]) for p in own["board"]}
        tiles = own.get("deployTiles") or {}
        hand = {p["uid"] for p in own["hand"] if p}
        for p in layout(st, fill=True, factory=self.placement)["board"]:
            if p.get("uid") not in hand:
                continue
            record = self.gd.chess(p["id"])
            if not record or record.get("chessType") == "DIY" and not record.get("position"):
                continue
            profile = piece_features(record)
            free = [t for t in map(as_tile, tiles) if t not in occupied and permits(tiles, profile, t)]
            if free:
                row, col = min(free, key=lambda t: abs(t[0] - p["row"]) + abs(t[1] - p["col"]))
                return dict(name="move", uid=p["uid"], to=dict(area="board", row=row, col=col), dir=p["dir"])
        return None

    def checkpoint_ref(self):
        return self.policy.checkpoint

    def action_name(self, action):
        return {MOVE: "move", EQUIP: "equip", COMMAND: "command", DESTROY: "destroy"}.get(action) or action_name(action)

    def choose(self, st, phase, **options):
        raise NotImplementedError

    def decide(self, st, kind, *, ctx, state, telemetry=None, **kwargs):
        started = time.perf_counter()
        rnd, own = st["match"]["round"], st["self"]
        if self.turn != (state.game, rnd):
            self.turn = state.game, rnd
            self.fielded, self.benched = set(), set()
        phase = {"prep": "econ", "card": "card", "reward": "offer"}[kind]
        view = state.session.view() if state.session else None
        stats = view["stats"] if view and view["state"]["match"]["round"] == rnd else {}
        result = self.choose(st, phase, stats=dict(stats, steps=ctx.actions), frozen=bool(ctx.freezes),
                             fielded=sorted(self.fielded), benched=sorted(self.benched),
                             **({"make_room": True} if kwargs.get("make_room") else {}))
        choice = result["action"]
        action, command = decode(choice, own)
        op = choice["kind"]
        if op in ("field", "bench"):
            (self.fielded if op == "field" else self.benched).add(choice["uid"])
        if telemetry is not None and result["probability"] is not None:
            telemetry["selectedProbability"] = result["probability"]
        row = {"screen": kind, "round": rnd, "decision": kind, "actionId": action, "action": self.action_name(action),
               "state": st, self.result_key: result, "inferMs": round((time.perf_counter() - started) * 1000, 1)}
        if "decisionSource" in result:
            row["decisionSource"] = result["decisionSource"]
        return Prediction(action, row, command)
