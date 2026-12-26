"""AlphaArk v0.3.2 decisions: ArkGuardRL-Core lists the actions and the networks' inputs, the networks choose."""
import hashlib
import time
import zipfile
from pathlib import Path

from ..catalog import load
from ..core.actions import ACT, HAND, TEMP, action_name, owned
from ..core.errors import Stop
from ..core.opening import group_options
from ..engine import enemy_scale, engine_for, engine_view, mode_of
from .contract import Capabilities, DecisionBackend, INPUTS, Prediction, SHOP_COMMANDS
from .alpha_assets import RELEASE, read_weight
from .alpha_layout import layout
from .alpha_nets import DecisionNet
from .profiles import BAND, ALPHA_MULTI, ALPHA_BANDS, CLICK_BANDS

MOVE, EQUIP, COMMAND = 200, 201, 202
# Equipping 投机骰子 forces an unsupported command draft. Skip acquisition too.
EXCLUDED = ("chess_item_5_06",)


def engine_state(st):
    """The native engine expects a null slot for a sold card. Preserve the screen's slot numbers."""
    own = st["self"]
    shop = own.get("shop") or {}
    slots = shop.get("slots")
    if not slots:
        return st
    # A purchase needs space before the client can merge identical copies.
    full = {kind for kind, row, size in (("chess", "hand", HAND), ("item", "temp", TEMP))
            if sum(map(bool, (own.get(row) or [])[:size])) == size}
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


class AlphaPolicy:
    def __init__(self, checkpoint):
        self.checkpoint = Path(checkpoint).resolve()
        self.alpha_multi = self.checkpoint.name == ALPHA_MULTI
        self.loaded = None if self.alpha_multi else (BAND, DecisionNet(
            read_weight(self.checkpoint), read_weight(self.checkpoint.with_name(self.checkpoint.name + ".json"))))

    def unpack(self, band):
        """A commander's weights: the base's bytes XOR its own difference."""
        if band in CLICK_BANDS:
            band = BAND  # Only the network is shared. Core still gets the actual commander.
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
        scale = enemy_scale(st)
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
            inputs, actions = engine.inputs(view, phase, enemyScale=scale, exclude=excluded, **options)
            best, probability, value = self.net(st).choose(inputs)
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
    if kind in ("field", "bench"):
        return MOVE, dict(name="move", uid=choice["uid"], to=choice["to"], dir="RIGHT")
    if kind == "equip":
        return EQUIP, dict(name=kind, itemUid=choice["item"], targetUid=choice["target"])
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
    raise Stop(f"Unsupported AlphaArk action {choice}")


class AlphaBackend(DecisionBackend):
    log_subdir = "alpha-ark"
    capabilities = Capabilities(
        "alpha-ark", INPUTS + ("deployTiles", "bondChoice"), ("selectedProbability",),
        SHOP_COMMANDS + ("move", "equip", "command", "clickCommand", "end"), commander="fixed", bond_group="model",
        reward_slots=6, supply="model", regulation=(20, 20),
        squad_picks=("赤刃明霄陈", "莫菲丝"))

    def __init__(self, policy):
        self.policy = policy
        self.turn = None

    def configure(self, gd):
        super().configure(gd)
        from ..planning.rules import Rules
        self.rules = Rules(gd)

    def gain_command(self, st, state):
        # Core's live candidates exclude active commands.
        own, rnd = st["self"], st["match"]["round"]
        if (not self.policy.alpha_multi or own.get("bandId") != "band_gain"
                or state.active_command_round == rnd or state.dirty_areas or state.pending_purchase
                or state.pending_equipment_reward or state.pending_mimic_recruit or state.reconnecting):
            return None
        command = self.rules.sync_command(st, None)
        view = {**st, "self": dict(own, command=command)}
        use = self.rules.command_start(view)
        if use and "effectId" in use:
            return dict(name="command", effectId=use["effectId"], targetUid=use["target"]["uid"])
        return None

    def plan_end(self, st):
        return layout(engine_state(st))  # The net fields, benches and equips by itself.

    def reward_deployment(self, st):
        """Use the placement model's extra operator, leaving existing units in place."""
        from ..planning.layout import as_tile, permits, piece_features
        own = st["self"]
        if not own.get("deployCap") or own["deployCount"] >= own["deployCap"]:
            return None
        occupied = {(p["row"], p["col"]) for p in own["board"]}
        tiles = own.get("deployTiles") or {}
        hand = {p["uid"] for p in own["hand"] if p}
        for p in layout(st, fill=True)["board"]:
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

    def probe_info(self):
        return {"backend": f"Archettto/alpha-ark-{RELEASE}", "checkpoint": str(self.checkpoint_ref()), "device": "cpu"}

    def action_name(self, action):
        return {MOVE: "move", EQUIP: "equip", COMMAND: "command"}.get(action) or action_name(action)

    def opening_bond_choice(self, state, highlighted, rules):
        _, options = group_options(state["match"])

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

    def purchase_failed(self, game, rnd):
        if self.turn == (game, rnd) and self.counts["buys"]:
            self.counts["buys"] -= 1

    def decide(self, st, kind, *, ctx, state, telemetry=None, **kwargs):
        started = time.perf_counter()
        rnd, own = st["match"]["round"], st["self"]
        if self.turn != (state.game, rnd):
            self.turn = state.game, rnd
            self.counts = dict(buys=0, sells=0, refreshes=0)
            self.fielded, self.benched = set(), set()
        if kind == "prep" and (command := self.gain_command(st, state)):
            row = dict(screen=kind, round=rnd, decision=kind, actionId=COMMAND, action="command",
                       decisionSource="command_start", state=st)
            return Prediction(COMMAND, row, command)
        phase = {"prep": "econ", "card": "card", "reward": "offer"}[kind]
        result = self.policy.predict(st, phase, stats=dict(self.counts, steps=ctx.actions),
                                     frozen=bool(ctx.freezes), fielded=sorted(self.fielded), benched=sorted(self.benched))
        choice = result["action"]
        if kind == "prep" and self.policy.alpha_multi and own.get("bandId") in CLICK_BANDS:
            from ..planning.commands import click_choice
            if command := click_choice(self.gd, st, state, choice):
                row = dict(screen=kind, round=rnd, decision=kind, actionId=COMMAND, action="command",
                           decisionSource="click_command", state=st, alphaArk=result)
                return Prediction(COMMAND, row, command)
        action, command = decode(choice, own)
        op = choice["kind"]
        if op in ("field", "bench"):
            (self.fielded if op == "field" else self.benched).add(choice["uid"])
        elif op in ("buy", "sell", "refresh"):
            self.counts[{"buy": "buys", "sell": "sells", "refresh": "refreshes"}[op]] += 1
        if telemetry is not None:
            telemetry["selectedProbability"] = result["probability"]
        row = dict(screen=kind, round=rnd, decision=kind, actionId=action, action=self.action_name(action),
                   state=st, alphaArk=result, inferMs=round((time.perf_counter() - started) * 1000, 1))
        return Prediction(action, row, command)
