"""AlphaArk v0.4.0: its own network, its own inputs and upstream's prep end. Nothing here is shared with v0.3.2.

Core lists the candidates and the common inputs. What only this network reads is added here: the pool, layers above 300,
who faces whom and which cards were bought. Teammates cannot be read off the screen, so that input is left out, as upstream allows.
"""
import json
import time
from pathlib import Path

import numpy as np
import onnxruntime as ort

from ...core.actions import TEMP
from ...core.errors import Stop
from ...core.modes import MULTI_MODES
from ...core.opening import group_options
from ...engine import SOURCE, engine_for, engine_view, mode_of
from ..contract import INPUTS, SHOP_COMMANDS, Capabilities
from ..economy import EconomyBackend, predict
from ..profiles import BAND
from .prepfin import PrepError, PrepFin, granted, mirrored, request

# Position + 1 is the network's bond input.
BONDS = ("yanShip", "sargonShip", "victoriaShip", "kjeragShip", "egirShip", "siracusaShip", "kazimierzShip", "ursusShip",
         "iberiaShip", "lethaniaShip", "preciShip", "swiftShip", "skillfulShip", "steadShip", "deputShip", "visiShip",
         "miraShip", "investShip", "raidShip", "indomShip", "maniShip", "emptyShip", "soloShip", "suntShip", "docShip",
         "arcaneShip")
GLOBAL, UNIT, SHOP, BOND = 0, 1, 2, 3  # Token types
COLUMNS, LAYERS, SOLD, SLOT = 12, 3, 5, 5
LINKS, FACES, FACED = 28, 17, 18  # Links in all, this operator faces another, another faces it
MIN_SECONDS, TRIAL_SECONDS = 1.0, 2.0
# Upstream publishes enemy buffs and layer tables for solo 20 and co-op abyss only. Solo 15-19 run the same waves with
# weaker enemies, so they are rehearsed against those of 20.
PREP_MODES = (*(f"mode_single_{level}" for level in range(15, 21)), "mode_multi_abyss")


class AlphaV040Policy:
    def __init__(self, checkpoint):
        self.checkpoint = Path(checkpoint).resolve()
        if not self.checkpoint.is_file():
            raise Stop(f"缺少模型文件 {self.checkpoint}")
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        self.session = ort.InferenceSession(str(self.checkpoint), options, providers=["CPUExecutionProvider"])
        self.types = {x.name: np.float32 if "float" in x.type else np.int64 for x in self.session.get_inputs()}
        vocab = json.loads((SOURCE / "training/econ/versions/v3_1_2/full/vocab.json").read_bytes())
        self.chess = vocab["chess"]

    def pool_left(self, ti, tf, gd, multi):
        """The share of each operator's copies not in this seat's hands. Teammates' copies are unknown and count as left."""
        bases, own = {}, {}
        for i in np.flatnonzero(np.isin(ti[:, 0], (UNIT, SHOP)) & (ti[:, 1] > 0)):
            cid = self.chess[ti[i, 1] - 1]
            bases[i] = base = gd.base_id_of(cid)
            if ti[i, 0] == UNIT:
                own[base] = own.get(base, 0) + (3 if gd.is_golden(cid) else 1)
        left = np.zeros(len(ti), np.float32)
        factor = gd.raw["config"]["economy"]["coopPoolMultiplier"] if multi else 1
        for i, base in bases.items():
            if ti[i, 0] == SHOP and tf[i, SOLD] or (gd.chess(base) or {}).get("chessType") == "DIY":
                continue
            cap = gd.pool_copies(base) * factor
            left[i] = min(1, max(0, (cap - own.get(base, 0)) / cap)) if cap > 0 else 0
        return left

    @staticmethod
    def add_links(ti, tf, own, links):
        """Links of sold operators count too: upstream never drops them and trained on them."""
        def chess(pieces):  # A piece not recognised yet has no kind, and no token from Core.
            return [p for p in pieces if p and p.get("kind") == "chess"]

        board = sorted(chess(own["board"]), key=lambda p: (-p["row"], p["col"]))
        uids = [p["uid"] for p in (*board, *chess(own["hand"]), *chess((own.get("temp") or [])[TEMP:]))]
        tf[ti[:, 0] == GLOBAL, LINKS] = len(links) / 3
        for column, side in ((FACES, 0), (FACED, 1)):
            tf[ti[:, 0] == UNIT, column] = np.isin(uids, [link[side] for link in links])

    @staticmethod
    def add_sold(ti, tf, st, phase, options):
        """Describe the bought cards, which Core takes as empty slots. Its candidates stay as they are, so none can be bought."""
        slots = (st["self"].get("shop") or {}).get("slots") or []
        sold = [i for i, slot in enumerate(slots) if slot and slot.get("sold") and slot.get("id")]
        if not sold:
            return
        slots = [dict(slot, sold=False) if i in sold else slot for i, slot in enumerate(slots)]
        view = engine_view({**st, "self": {**st["self"], "shop": {**st["self"]["shop"], "slots": slots}}})
        shown, _ = engine_for(mode_of(st)).inputs(view, phase, **options)
        rows = (ti[:, 0] == SHOP) & np.isin(ti[:, SLOT] - 1, sold)
        ti[rows], tf[rows] = shown["ti"][rows, :COLUMNS], shown["tf"][rows]
        tf[rows, SOLD] = 1

    def predict(self, st, phase, gd, *, links=(), make_room=False, **options):
        layers = {b.get("bondId"): b.get("layers") or 0 for b in st["self"].get("bonds") or ()}

        def extend(inputs, actions):
            ti, tf = np.array(inputs["ti"][:, :COLUMNS]), np.array(inputs["tf"], np.float32)
            # Core stops at 300 layers, this network reads up to 999.
            for i in np.flatnonzero((ti[:, 0] == BOND) & (tf[:, LAYERS] >= 3)):
                tf[i, LAYERS] = min(9.99, max(3, layers.get(BONDS[ti[i, 1] - 1], 0) / 100))
            self.add_links(ti, tf, st["self"], links)
            self.add_sold(ti, tf, st, phase, options)
            return {**inputs, "ti": ti, "tf": tf, "tp": self.pool_left(ti, tf, gd, mode_of(st) in MULTI_MODES)}, actions

        return predict(self, st, phase, extend=extend, make_room=make_room, **options)

    def choose(self, inputs):
        logits, value = self.session.run(None, {k: np.asarray(inputs[k], kind) for k, kind in self.types.items()})
        if not (np.isfinite(logits).all() and np.isfinite(value)):
            raise RuntimeError("The decision network's output is not finite")
        best = int(logits.argmax())
        return best, float(1 / np.exp(logits.astype(np.float64) - logits[best]).sum()), float(value)


def legal(answer, own, board):
    """Check the answer against the screen before anything moves."""
    held = {p["uid"] for p in (*own["board"], *own["hand"]) if p and p["kind"] == "chess"}
    fielded = [p for p in board if p["kind"] == "chess"]
    cells = [(p["row"], p["col"]) for p in board]
    tiles = own.get("deployTiles") or {}
    if answer["check"] != {"bonds": [], "cap": 0}:
        return f"state differs: {answer['check']}"
    if not held.issuperset(p["uid"] for p in fielded) or len({p["uid"] for p in fielded}) != len(fielded):
        return "unknown operator"
    if len(fielded) > own["deployCap"]:
        return "too many operators"
    if len(set(cells)) != len(cells) or any(f"{row},{col}" not in tiles for row, col in cells):
        return "tile taken or not deployable"
    return None


class AlphaV040Backend(EconomyBackend):
    result_key = "alphaArk"
    log_subdir = "alpha-ark-v040"
    capabilities = Capabilities(
        "alpha-ark-v040", INPUTS + ("deployTiles", "bondChoice"), ("selectedProbability",),
        SHOP_COMMANDS + ("move", "equip", "end"), commander="fixed", bond_group="model",
        reward_slots=6, supply="model", regulation=(15, 20), squad_picks=("赤刃明霄陈", "莫菲丝"))

    def __init__(self, policy):
        super().__init__(policy)
        self.prep = self.mode = None
        self.stats, self.links, self.game = {}, [], None
        self.shop, self.shelf = [], None

    def process(self, st):
        mode = mode_of(st)
        if mode not in PREP_MODES:
            raise PrepError(f"no rules for {mode}")
        if self.prep is None or not self.prep.alive or self.mode != mode:
            self.close()
            self.prep, self.mode = PrepFin(self.policy.checkpoint.parent, mode in MULTI_MODES), mode
        return self.prep

    def decide(self, st, kind, *, state, **kwargs):
        if state.game != self.game:
            self.game, self.links, self.shelf = state.game, [], None
        return super().decide(st, kind, state=state, **kwargs)

    def recall(self, st):
        """The screen shows that a card was bought, not which one. It is the card last seen in that slot this round."""
        shop = st["self"].get("shop") or {}
        if not shop.get("slots"):
            return st
        size, old = len(shop["slots"]), self.shop
        rnd, level = self.shelf or (None, 0)
        self.shop, self.shelf = [None] * size, (st["match"]["round"], shop["level"])
        if rnd == self.shelf[0] and level <= shop["level"] <= level + 1 and len(old) <= size:
            # The item slot, last in the list, is leftmost on screen. An upgrade adds slots on the left of the row.
            for i, slot in enumerate(old):
                self.shop[((i + 1) % len(old) + size - len(old) - 1) % size] = slot
        slots = []
        for i, slot in enumerate(shop["slots"]):
            if slot and slot.get("sold"):
                slot = dict(self.shop[i], sold=True) if self.shop[i] else slot
            else:
                self.shop[i] = slot if slot and slot.get("id") and slot.get("price") is not None else None
            slots.append(slot)
        return {**st, "self": {**st["self"], "shop": {**shop, "slots": slots}}}

    def choose(self, st, phase, **options):
        self.stats = options.get("stats") or {}
        try:
            self.process(st)  # It loads its data while the shop is played.
        except (OSError, PrepError):
            pass  # plan_end reports it and falls back.
        return self.policy.predict(self.recall(st), phase, self.gd, links=self.links, **options)

    def finish(self, st, seconds):
        """Upstream's swaps, layer plan and placement, as this harness lays out a board."""
        own = st["self"]
        prep = self.process(st)
        query = request(st, self.gd, self.mode,
                        stats=dict(self.stats, steps=(self.stats.get("steps") or 0) + 1), links=self.links)
        query["trial"] = seconds >= TRIAL_SECONDS
        deadline = time.monotonic() + max(MIN_SECONDS, seconds)
        answer = prep.ask(query, deadline - time.monotonic())
        if granted(query["st"], answer["check"]):
            answer = prep.ask(query, max(0.1, deadline - time.monotonic()))
        pieces = {p["uid"]: p for p in (*own["board"], *own["hand"]) if p}
        board = []
        for uid, tile, direction, kind, key, owner in answer["board"]:
            row, col = map(int, tile.split(","))
            if own.get("deployField") == "bossRight":
                row, col, direction = mirrored(row, col, direction)
            if kind == "chess":
                board.append(dict(pieces.get(uid) or dict(uid=uid, kind=kind, id=key), row=row, col=col, dir=direction))
            elif kind == "token":
                board.append(dict(kind=kind, id=key, ownerUid=owner, row=row, col=col, dir=direction))
        if reason := legal(answer, own, board):
            raise PrepError(reason)
        self.links = answer["links"]
        trial = (answer.get("lc") or {}).get("tr")
        return dict(board=board, ops=[], adapterLayout=dict(source="prepfin-v0.4.0", fallback=None, swaps=answer["swaps"],
                                                            links=self.links, trial=trial, ms=answer["ms"]))

    def plan_end(self, st, *, seconds=1.0):
        started = time.monotonic()
        try:
            return self.finish(self.recall(st), seconds)
        except (PrepError, OSError, KeyError, TypeError, ValueError) as error:
            result = super().plan_end(st, seconds=max(0, seconds - (time.monotonic() - started)))
            result["adapterLayout"]["prepfinError"] = f"{type(error).__name__}: {error}"
            return result

    def close(self):
        if self.prep is not None:
            self.prep.close()
            self.prep = None

    def probe_info(self):
        return {"backend": "Archettto/alpha-ark-v0.4.0", "checkpoint": str(self.checkpoint_ref()), "device": "cpu"}

    def opening_bond_choice(self, state, highlighted, rules):
        _, options = group_options(state["match"])
        if not state["self"].get("bandId"):
            state = {**state, "self": dict(state["self"], bandId=BAND)}

        def value(option):
            match = {**state["match"], "disabledBonds": option["disabledBonds"],
                     "bondChoice": {**state["match"]["bondChoice"], "picked": option["group"]}}
            stats = dict(steps=0, buys=0, sells=0, refreshes=0)
            return self.policy.predict({**state, "match": match}, "diy", self.gd, stats=stats)["value"]

        return {**max(options, key=value), "bond": None}

    def commander_options(self, state, game, rules, seed):
        return BAND, {self.gd.band(BAND)["name"]: BAND}, {"source": "alpha-ark-v040"}
