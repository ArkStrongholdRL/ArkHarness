"""Temporary ranking for legacy Placement. Remove when Core ships prep_positional for live layouts."""
from ..core.bond_derive import piece_bonds
from ..planning.layout import as_tile, permits, piece_features, tile_key
from .alpha_layout import evaluate

FRONT = {"UP": (1, 0), "RIGHT": (0, 1), "DOWN": (-1, 0), "LEFT": (0, -1)}
COPY = "SERVER_FRONT_SAME_EFFECT_PREP_FIN"
TRIGGER = {"SERVER_TRIGGER_ANOTHER", "SERVER_TRIGGER_FRONT_COUNT"}
POSITION = {"SERVER_ADD_BOND_POSITION", "SERVER_ADD_BOND_POSITION_COUNT_SELL_PRICE"}


def tile(p):
    return p["row"], p["col"]


def offset(p, direction, n):
    dr, dc = FRONT[direction]
    return p["row"] + n * dr, p["col"] + n * dc


def distance(a, b):
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


class Traits:
    """Score only the marginal prep benefit. Never project grants into the live state."""

    def __init__(self, gd, st, board, session):
        own, config, rnd = st["self"], st.get("config") or {}, st["match"]["round"]
        last = max(config.get("lastRound") or gd.last_round, config.get("hiddenRound", gd.hidden_round) or 0)
        self.records = {u: gd.chess(p["id"]) for u, p in board.items()}
        self.bonds = {u: piece_bonds(gd, p["id"], p.get("items") or []) for u, p in board.items()}
        self.active = {b["bondId"] for b in own.get("bonds") or () if b.get("active")}
        self.effects = {}
        self.sources = {}
        self.row_effects = {}
        for u, record in self.records.items():
            for key in record.get("garrisonIds") or ():
                effect = gd.garrison(key)
                event, kind = effect["eventType"], effect["effectKey"]
                if event == "SERVER_PREP_START" and rnd >= last:
                    continue
                self.effects.setdefault((u, event), []).append(effect)
                if ((event == "SERVER_PREP_START" and kind in TRIGGER)
                        or (event == "SERVER_PREP_FIN" and kind == COPY) or kind in POSITION):
                    self.sources[u] = effect
                if event == "SERVER_PREP_FIN" and effect["bbStr"].get("add_method") == "same_row":
                    self.row_effects[u] = effect

        view = session.view() if session else None
        stats = view["stats"] if view and view["state"]["match"]["round"] == rnd else {}
        self.repeat = own.get("investRepeat") or 1
        for b in own.get("bonds") or ():
            if (session and b["bondId"] == "investShip" and b.get("active") and not b.get("layerReadFailed")
                    and type(b.get("layers")) is int and b["layers"] >= 0):
                self.repeat = session.invest_repeat(b["layers"])
        self.refreshes = stats.get("refreshes", own.get("refreshCount")) or 0
        # Purchases are a proxy when the view does not expose gains from all sources.
        self.counts = {
            "shoplv": (own.get("shop") or {}).get("level") or 0,
            "hand_count": sum(1 for p in own["hand"] if p and p["kind"] == "chess"),
            "round_gain_char": own.get("roundGainChar", stats.get("buys")) or 0,
        }

    def value(self, effect, u, board, cells):
        kind, bb, text = effect["effectKey"], effect["bb"], effect["bbStr"]
        count = bb.get("count", 1)
        gain = effect["eventType"] == "SERVER_GAIN"
        if kind in POSITION:
            other = cells.get(offset(board[u], board[u]["dir"], -1 if text["dir"] == "behind" else 1))
            return sum(len(self.active.intersection(self.bonds[v])) *
                       (self.records[v]["sellPrice"] * bb["multi"] if "multi" in bb else count)
                       for v in (u, other) if v is not None)
        if kind.startswith("SERVER_GAIN_FREE_REFRESH") or kind == "SERVER_GAIN_SPECIAL_REFRESH_BOND_CHAR":
            return 4 * count
        if kind in {"SERVER_GAIN_EQUIP", "SERVER_POOL_EQUIP", "SERVER_GAIN_RANDOM_EQUIP",
                    "SERVER_GAIN_RANDOM_EQUIP_CHESS_IN_POOL"}:
            return 6 * count
        if kind == "SERVER_ADD_BOND_CHESS_ALL":
            return count * sum(1 if b in self.active else 0.5 if gain else 0 for b in self.bonds[u])
        bonds = text.get("bond", "").split(",")
        if kind == "SERVER_ADD_REFRESH_CNT_MULTIPLIER_BOND_LAYER":
            count = min(bb["max_layer"], self.refreshes * bb["multiplier"])
        elif kind == "SERVER_ADD_BOND_METHOD":
            method = text["add_method"]
            if method == "same_row":
                n = sum(p["row"] == board[u]["row"] for p in board.values())
            elif method == "same_bond_diff_lv":
                n = len({r["tier"] for v, r in self.records.items() if bonds[0] in self.bonds[v]})
            else:
                n = self.counts.get(method, 0)
            count = min(n * bb["multi"], bb.get("max", float("inf")))
        elif kind == "SERVER_ADD_BOND_ACTIVATED_MOST_LAYER":
            return count if self.active else 0
        elif kind not in {"SERVER_ADD_BOND", "SERVER_ADD_BOND_UPGRADE_LAYER"}:
            return 0
        return count * sum(gain or b in self.active for b in bonds)

    def score(self, board):
        cells = {tile(p): u for u, p in board.items()}
        scores = {u: self.value(a, u, board, cells) for u, a in self.row_effects.items()}
        for u, effect in self.sources.items():
            kind = effect["effectKey"]
            if kind in POSITION:
                scores[u] = self.value(effect, u, board, cells)
                continue
            if kind in TRIGGER:
                scores[u] = self.repeat * sum(
                    self.value(a, v, board, cells)
                    for n in range(1, effect["bb"].get("count", 1) + 1)
                    if (v := cells.get(offset(board[u], board[u]["dir"], n))) is not None
                    for a in self.effects.get((v, effect["bbStr"]["event"]), ()))
                continue
            # A chain copies the first non-copy trait, applied at the original caster.
            scores[u] = 0
            seen = {u}
            v = u
            for _ in range(8):
                v = cells.get(offset(board[v], board[v]["dir"], 1))
                if v is None or v in seen:
                    break
                seen.add(v)
                effects = self.effects.get((v, "SERVER_PREP_FIN"), ())
                if not any(a["effectKey"] == COPY for a in effects):
                    scores[u] = sum(self.value(a, u if a["effectKey"] in POSITION or
                                               a["bbStr"].get("add_method") == "same_row" else v, board, cells)
                                    for a in effects)
                    break
        return scores


def summons(gd, tiles, board, tokens):
    """Reserve fixed cells, then keep or repair range-bound summons in the owner's rotated grid."""
    occupied = {tile(p) for p in board.values()}
    result = tokens.copy()
    for p in tokens:
        record = gd.token(p["id"])
        if "uid" in p or not record.get("ownerRange"):
            if tile(p) in occupied:
                return None
            occupied.add(tile(p))
    for i, p in enumerate(tokens):
        if "uid" in p or not gd.token(p["id"]).get("ownerRange"):
            continue
        owner = board.get(p.get("ownerUid"))
        if owner is None:
            return None
        dr, dc = FRONT[owner["dir"]]
        profile = piece_features(gd.token(p["id"]))
        choices = [(owner["row"] + r * dc + c * dr, owner["col"] + c * dc - r * dr)
                   for r, c in gd.chess(owner["id"]).get("rangeGrid") or ()]
        free = (t for t in choices if t not in occupied and permits(tiles, profile, t))
        dest = min(free, key=lambda t: distance(tile(p), t), default=None)
        if dest is None:
            return None
        occupied.add(dest)
        result[i] = dict(p, row=dest[0], col=dest[1])
    return result


def candidates(board, u, effect, tiles, profiles, locked):
    p = board[u]
    cells = {tile(q): v for v, q in board.items()}
    for direction in FRONT:
        if direction != p["dir"]:
            yield (False, 1, 0), {**board, u: dict(p, dir=direction)}
    for direction in FRONT:
        for n in range(1, effect["bb"].get("count", 1) + 1):
            for v, q in board.items():
                if u == v:
                    continue
                for step, mover, dest in ((2, v, offset(p, direction, n)), (3, u, offset(q, direction, -n))):
                    partner = cells.get(dest)
                    if partner in (u, v) or mover in locked or partner in locked:
                        continue
                    origin = tile(board[mover])
                    if not permits(tiles, profiles[mover], dest):
                        continue
                    trial = board.copy()
                    if partner is not None:
                        if not permits(tiles, profiles[partner], origin):
                            continue
                        trial[partner] = dict(board[partner], row=origin[0], col=origin[1])
                    trial[mover] = dict(board[mover], row=dest[0], col=dest[1])
                    trial[u] = dict(trial[u], dir=direction)
                    # Prefer keeping ranged operators on high ground over vacating it for a shorter swap.
                    loses_high = (tiles[tile_key(origin)] != tiles[tile_key(dest)] and
                                  (tiles[tile_key(origin)] == "ranged" or partner is not None))
                    stage = step if direction == p["dir"] else 4
                    yield (loses_high, stage, distance(origin, dest)), trial


def forecast(st, pieces):
    # Use existing UIDs only. A split stack without individual identities cannot be replayed exactly.
    own = st["self"]
    stacks = [p for p in (*own["hand"], *own["board"]) if p and p["kind"] == "token"]
    rows = []
    for p in pieces:
        if "uid" in p:
            rows.append(p)
            continue
        stack = next((q for q in stacks if q["id"] == p["id"] and q.get("ownerUid") == p["ownerUid"]), None)
        if not stack:
            return None
        stacks.remove(stack)
        rows.append(dict(stack, **p, count=1))
    seat = dict(own, board=rows, hand=[None] * len(own["hand"]), temp=[None] * len(own.get("temp", ())))
    result = evaluate({**st, "self": seat}, fixed=True)
    if {(u, as_tile(t), d) for u, _, t, d, _ in result["board"]} != {
            (p["uid"], tile(p), p["dir"]) for p in rows if p["kind"] == "chess"}:
        return None
    return {k: result[k] for k in ("loss", "leaks")}


def adjust(gd, st, plan, session):
    own, rnd = st["self"], st["match"]["round"]
    tiles = own.get("deployTiles")
    if not tiles:
        return
    board = {p["uid"]: p for p in plan["board"] if p["kind"] == "chess"}
    tokens = [p for p in plan["board"] if p["kind"] == "token"]
    locked = {p.get("ownerUid") for p in tokens if "uid" in p}
    traits = Traits(gd, st, board, session)
    sources = [u for u, a in traits.sources.items() if a["effectKey"] not in POSITION and u not in locked]
    if not sources:
        return
    profiles = {u: piece_features(r) for u, r in traits.records.items()}
    if any(not permits(tiles, profiles[u], tile(p)) for u, p in board.items()):
        return
    changes = []
    summary = plan["adapterLayout"]["positional"] = {"changes": changes, "reverted": False}
    scores = traits.score(board)
    for u in sources:
        effect = traits.sources[u]
        # A second pass can fill the elite trigger's second cell after the first swap.
        for _ in range(effect["bb"].get("count", 1)):
            choices = []
            for cost, trial in candidates(board, u, effect, tiles, profiles, locked):
                new = traits.score(trial)
                if new[u] <= scores[u] or any(new[v] < scores[v] for v in scores):
                    continue
                placed = summons(gd, tiles, trial, tokens)
                if placed is not None:
                    choices.append((cost, trial, new, placed))
            if not choices:
                break
            best = max(new[u] for _, _, new, _ in choices)
            threshold = scores[u] + (best - scores[u]) * 0.5

            def priority(choice, source=u):
                (loses_high, step, travel), _, values, _ = choice
                return loses_high, step, -values[source], travel

            cost, board, new, tokens = min((c for c in choices if c[2][u] > threshold), key=priority)
            p = board[u]
            front = [offset(p, p["dir"], n) for n in range(1, effect["bb"].get("count", 1) + 1)]
            changes.append({"uid": u, "targets": [v for v, q in board.items() if tile(q) in front],
                            "before": scores[u], "after": new[u], "step": cost[1]})
            scores = new
    if not changes:
        return
    candidate = [*board.values(), *tokens]
    config = st.get("config") or {}
    leaders = (config.get("bossRound", gd.boss_round), config.get("hiddenRound", gd.hidden_round))
    if rnd not in leaders and own.get("nextEnemies"):
        try:
            before, after = forecast(st, plan["board"]), forecast(st, candidate)
        except RuntimeError as exc:
            summary["forecastError"] = str(exc)
        else:
            summary.update(baseFight=before, adjustedFight=after)
            if before and after and any(after[k] > before[k] + 1 for k in before):
                summary["reverted"] = True
                return
    plan["board"] = candidate
    plan["adapterLayout"]["changed"] = True
