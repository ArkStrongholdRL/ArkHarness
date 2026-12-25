"""AlphaArk v0.3.2 decisions and layouts, computed in process by ArkGuardRL-Core."""
import hashlib
import time
from pathlib import Path

from ..catalog import GAME_DATA
from ..core.actions import ACT, action_name, owned
from ..core.errors import Stop
from ..core.opening import group_options
from ..engine import SOURCE, check_weight, enemy_scale, engine_view, layout, mode_of
from .contract import Capabilities, DecisionBackend, INPUTS, Prediction, SHOP_COMMANDS
from .alpha_assets import RELEASE
from .profiles import BAND, ALPHA_MULTI, ALPHA_BANDS

MOVE, EQUIP = 200, 201
# Equipping 投机骰子 forces an unsupported command draft. Skip acquisition too.
EXCLUDED = ("chess_item_5_06",)


class AlphaPolicy:
    def __init__(self, checkpoint):
        self.checkpoint = Path(checkpoint).resolve()
        self.alpha_multi = self.checkpoint.name == ALPHA_MULTI
        if self.alpha_multi:
            import tempfile
            self.cache = tempfile.TemporaryDirectory(prefix="alpha-multi-")
        else:
            check_weight(self.checkpoint)
            check_weight(self.checkpoint.with_name(self.checkpoint.name + ".json"))
        self.loaded = None

    def materialize(self, band):
        import zipfile
        if band not in ALPHA_BANDS or band == "band_gain":
            raise Stop(f"Unsupported AlphaArk commander: {band}")
        dest = Path(self.cache.name) / band
        if dest.exists():
            return dest
        with zipfile.ZipFile(self.checkpoint) as archive:
            raw = archive.read("base.bin")
            if band != BAND:
                delta = archive.read(band + ".xor")
                raw = (int.from_bytes(raw, "little") ^ int.from_bytes(delta, "little")).to_bytes(len(raw), "little")
            spec = archive.read(band + ".json")
        if tuple(hashlib.sha256(v).hexdigest() for v in (raw, spec)) != ALPHA_BANDS[band][1:]:
            raise Stop(f"Invalid AlphaArk commander weights: {band}")
        dest.with_suffix(".json").write_bytes(spec)
        dest.write_bytes(raw)
        return dest

    def engine(self, st):
        """The engine of this commander and mode. A match keeps both, so only the latest stays loaded."""
        from arkguardrl_core.live import LiveEngine
        band = st["self"].get("bandId") if self.alpha_multi else BAND
        key = band, mode_of(st)
        if self.loaded is None or self.loaded[0] != key:
            self.loaded = None
            net = self.materialize(band) if self.alpha_multi else self.checkpoint
            self.loaded = key, LiveEngine(SOURCE, GAME_DATA, net, mode=key[1])
        return self.loaded[1]

    def predict(self, st, phase, **options):
        return self.engine(st).decide(engine_view(st), phase, enemyScale=enemy_scale(st), exclude=EXCLUDED, **options)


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
        SHOP_COMMANDS + ("move", "equip", "end"), commander="fixed", bond_group="model",
        reward_slots=6, supply="model", regulation=(20, 20),
        squad_picks=("赤刃明霄陈", "莫菲丝"))

    def __init__(self, policy):
        self.policy = policy
        self.turn = None

    def plan_end(self, st):
        return layout(st)  # The net fields, benches and equips by itself.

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
        return {MOVE: "move", EQUIP: "equip"}.get(action) or action_name(action)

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
        # A teammate can hold the default first, so every other supported commander backs it up.
        others = ([key for key in ALPHA_BANDS if key not in (band, "band_gain") and self.gd.band_allowed(key)]
                  if self.policy.alpha_multi and not chosen else [])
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
        phase = {"prep": "econ", "card": "card", "reward": "offer"}[kind]
        result = self.policy.predict(st, phase, stats=dict(self.counts, steps=ctx.actions),
                                     frozen=bool(ctx.freezes), fielded=sorted(self.fielded), benched=sorted(self.benched))
        choice = result["action"]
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
