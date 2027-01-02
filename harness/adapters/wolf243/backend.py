"""Master-Wolf 6-243. The local Python process owns inference and the pinned encoder."""
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import queue
import subprocess
import threading
from types import SimpleNamespace

from ...core.actions import HAND, TEMP, owned
from ...core.errors import Stop
from ...core.execution import equipment_execution
from ..contract import INPUTS, SHOP_COMMANDS, Capabilities
from ..economy import EXCLUDED, EconomyBackend, engine_state, full_hand_reward
from ..profiles import BAND

DIGEST = "7240b7a474ff1e6635cb95e078fd13cb40af58d195c235a9dd6b995d8ff86d98"
MODES = {"mode_single_20": "solo", "mode_multi_abyss": "pressure"}


def cell(row, col):
    x, y = col - 3, 12 - row
    if not (0 <= x < 7 and 0 <= y < 4):
        raise Stop(f"Wolf 棋盘坐标越界 ({row}, {col})")
    return [x, y]


def position(xy):
    x, y = xy
    return dict(row=12 - y, col=x + 3)


def wave(data, own, match, mode):
    counts = Counter()
    for row in own.get("nextEnemies") or ():
        if row and row.get("enemyKey") and (row.get("count") or 0) > 0:
            counts[row["enemyKey"]] += int(row["count"])
    if not counts:
        for bounty in own.get("bounties") or ():
            card = bounty["card"]
            if card.get("enemyKey") and card.get("count"):
                counts[card["enemyKey"]] += int(card["count"])

    # Supply routes only when the visible stage information identifies a single template.
    rnd = match["round"]
    boss = match.get("hiddenBossId" if rnd == 15 else "bossId")
    templates = [w for w in data["waves"].values()
                 if any(u.get("modeId") == mode and u.get("round") == rnd
                        and (not u.get("bossId") or u["bossId"] == boss) for u in w.get("usedBy", ()))]
    result = dict(counts=dict(counts), routes=[])
    if not counts or len(templates) != 1:
        return result
    template = templates[0]
    indices = set()
    for key in counts.keys() & data["enemies"].keys():
        slots = set()
        for entry in data["factions"]["entries"].values():
            for kind in ("N", "E"):
                if any(r.get("key") == key for r in entry.get(kind, ())):
                    slots.add(kind)
            if entry.get("key") == key:
                slots.add("S")
        if data["enemies"][key].get("isFlyEnemy"):
            slots = {s + "F" for s in slots}
        direct = [s for s in template["spawns"] if not s.get("slot") and s.get("key") == key]
        possible = [s for s in template["spawns"] if s.get("slot") in slots]
        if (direct and not possible) or (not direct and len(slots) == 1):
            indices.update(s["routeIndex"] for s in direct + possible if "routeIndex" in s)
    result.update(template=template["id"], routes=[r for i, r in enumerate(template["routes"]) if i in indices])
    return result


class WolfBackend(EconomyBackend):
    update = 243
    digest = DIGEST
    graph_hashes = {
        "economy.onnx": "70feab2ec9af93f0df5beb335e55e533aee37162c623e253e1dbd596881701b7",
        "placement.onnx": "cccf81b7656de046764432d31021c8ec25aecfdda196960fd4f8f22d3302087f",
    }
    refill_policy = None
    result_key = "wolf243"
    log_subdir = "wolf6-243"
    capabilities = Capabilities(
        "wolf6-243", INPUTS + ("deployTiles",), (), SHOP_COMMANDS + ("move", "equip", "destroy", "end"),
        commander="fixed", bond_group="rules", reward_slots=6, supply="model", regulation=(20, 20),
        squad_picks=("莫菲丝", "维什戴尔"),
        extra_squad_pool={"维什戴尔": dict(charId="char_1035_wisdel", skill=2, module="uniequip_002_wisdel")})

    def __init__(self, path):
        super().__init__(SimpleNamespace(checkpoint=Path(path).resolve()))
        self.child = None
        self.device = None

    def configure(self, gd):
        super().configure(gd)
        self.ensure(gd.mode_id)

    def commander_options(self, state, game, rules, seed):
        if not self.gd.band_allowed(BAND):
            raise Stop(f"{self.log_subdir} 仅支持复奏，当前模式不可选")
        return BAND, {self.gd.band(BAND)["name"]: BAND}, {"source": self.log_subdir}

    def probe_info(self):
        return dict(backend=self.log_subdir, checkpoint=str(self.checkpoint_ref()), device=self.device)

    def ensure(self, mode):
        if self.child and self.mode == mode and self.child.poll() is None:
            return
        self.close()
        if mode not in MODES:
            raise Stop(f"{self.log_subdir} 仅支持单人 20 和联机终极模拟，当前模式为 {mode}")
        checkpoint = self.checkpoint_ref()
        home = checkpoint.parent
        python = home / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        prefix = f"WOLF{self.update}"
        python = Path(os.environ.get(prefix + "_PYTHON") or python)
        script = home / f"engine{self.update}/run.py"
        if not python.is_file() or not script.is_file() or not checkpoint.is_file():
            raise Stop(f"请按 docs/{self.result_key}/README.md 安装独立的 Master-Wolf 环境")
        if hashlib.sha256(checkpoint.read_bytes()).hexdigest() != self.digest:
            raise Stop(f"{self.log_subdir} 推理权重校验失败")
        self.mode = mode
        env = {k: v for k, v in os.environ.items()
               if k.upper() not in {"PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV", "PYTHONEXECUTABLE"}}
        args = [str(python), "-X", "utf8", "-B", "-u", str(script), "--stdio", "--mode", MODES[mode]]
        expected = checkpoint
        if folder := os.environ.get(prefix + "_ONNX"):
            folder = Path(folder).resolve()
            for name, digest in self.graph_hashes.items():
                graph = folder / name
                if not graph.is_file() or hashlib.sha256(graph.read_bytes()).hexdigest() != digest:
                    raise Stop(f"{self.log_subdir} ONNX 校验失败，检查 {graph}")
            args.extend(["--onnx", str(folder)])
            expected = folder / "economy.onnx"
        proc = self.child = subprocess.Popen(
            args, cwd=home, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, encoding="utf8")
        responses = self.responses = queue.Queue()

        def read():
            try:
                for line in proc.stdout:
                    responses.put(line)
            finally:
                responses.put(None)

        threading.Thread(target=read, daemon=True).start()
        try:
            status = self.call("status", {})
            if (status.get("update") != self.update or status.get("beam_width") != 16 or status.get("policyAbi") != "wolf-v4"
                    or status.get("refillPolicy") != self.refill_policy
                    or Path(status.get("checkpoint") or "").resolve() != expected):
                raise Stop(f"{self.log_subdir} 推理协议、模型版本或束宽不符")
            self.device = status["device"]
        except Exception:
            self.close()
            raise

    def call(self, op, state):
        try:
            self.child.stdin.write(json.dumps(dict(state, op=op), ensure_ascii=False, allow_nan=False) + "\n")
            self.child.stdin.flush()
            line = self.responses.get(timeout=60 if op == "status" else 15)
            if not line:
                raise Stop(f"{self.log_subdir} 推理进程已退出")
            msg = json.loads(line)
        except (queue.Empty, OSError, ValueError) as exc:
            self.close()
            raise Stop(f"{self.log_subdir} {op} 通信失败或超时") from exc
        if "error" in msg:
            raise Stop(f"{self.log_subdir} {op}: {msg['error']}")
        return msg["result"]

    def close(self):
        if self.child:
            proc, self.child = self.child, None
            try:
                proc.stdin.close()
                proc.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                proc.kill()
                proc.wait()
            proc.stdout.close()

    def obj(self, piece):
        item = piece.get("kind") == "item"
        lookup = self.gd.item if item else self.gd.chess
        record = lookup(piece["id"])
        if not record:
            raise Stop(f"未知干员或装备 {piece['id']}")
        base = lookup(record.get("baseId") or piece["id"]) or record
        return dict(name=base["name"], elite=bool(record.get("isGolden")), kind="equipment" if item else "operator")

    def encode(self, st, phase, opts):
        mode = (st.get("config") or {}).get("modeId") or self.gd.mode_id
        self.ensure(mode)
        match, own = st["match"], st["self"]
        shop = own.get("shop") or {}
        if own.get("bandId") not in (None, "", BAND):
            raise Stop(f"{self.log_subdir} 仅支持复奏")
        rnd = match["round"]
        enemies = wave(self.gd.raw, own, match, mode)
        stats = opts.get("stats") or {}
        q = dict(round=rnd, level=shop.get("level") or 1, money=own.get("funds") or 0, hp=own.get("lp") or 0,
                 map=(match.get("stageId") or "").removeprefix("act3autochess_"), boss=match.get("bossId"),
                 hidden_boss=match.get("hiddenBossId"), enemies=sum(enemies["counts"].values()), wave=enemies,
                 enemy_types=[v for v in match.get("factions") or () if isinstance(v, str)],
                 bans=match.get("disabledBonds") or [], seed=rnd * 1009 + stats.get("steps", 0),
                 layers={b["bondId"]: b["layers"] for b in own.get("bonds") or ()
                         if b and b.get("bondId") and b.get("layers") is not None},
                 frozen=bool(shop.get("frozen")), free=shop.get("freeRefreshes") or int(shop.get("refreshPrice") == 0),
                 upgrade=shop["upgradePrice"] if shop.get("upgradePrice") is not None else 999,
                 cap=own.get("deployCap") or 8, band=BAND, fielded=opts.get("fielded", []),
                 benched=[], froze=opts.get("frozen", False), bench=[], bag=[], board=[], summons=[],
                 unknown_bench=[], unknown_bag=[], shop=[], promo=phase == "offer", **stats)
        if own.get("deployTiles") is not None:
            q["tiles"] = [cell(*map(int, key.split(","))) + [kind == "ranged"]
                          for key, kind in own["deployTiles"].items()]
        areas = (("board", "board", own.get("board") or []), ("hand", "bench", (own.get("hand") or [])[:HAND]),
                 ("temp", "bag", (own.get("temp") or [])[:TEMP]))
        owners = {p["uid"] for _, _, row in areas for p in row if p and p.get("kind") == "chess"}
        for area, target, row in areas:
            for i, p in enumerate(row):
                if not p:
                    continue
                loc = dict(cell=cell(p["row"], p["col"]), dir=p.get("dir") or "RIGHT") if area == "board" else dict(slot=i)
                if p.get("kind") == "token":
                    if p.get("ownerUid") in owners:
                        q["summons"].append(dict(owner=p["ownerUid"], token=p["id"], count=p.get("count") or 1, **loc))
                    elif area == "hand":
                        q["unknown_bench"].append(i)
                    else:
                        raise Stop("场上召唤物归属不明确")
                elif not p.get("id") and area != "board":
                    q["unknown_" + target].append(i)
                else:
                    items = [self.obj(dict(id=x, kind="item")) for x in p.get("items") or () if x]
                    q[target].append(dict(self.obj(p), uid=p["uid"], items=items,
                                          bought_round=p.get("boughtRound") or rnd, **loc))
        if phase in ("econ", "offer"):
            cards = (shop.get("rewardOffer") or {}) if q["promo"] else shop
            for i, p in enumerate(cards.get("slots") or ()):
                if p and p.get("id") and not p.get("sold"):
                    q["shop"].append(dict(self.obj(p), price=p.get("price"), idx=len(q["shop"]), physical=i))
        q["width"] = max(1, len(q["shop"]))
        if phase == "card":
            sp = match.get("sp") or {}
            cards, taken = sp.get("cards") or [], sp.get("taken") or {}
            q["refs"] = [i for i, x in enumerate(cards) if x and not x.get("sold") and not x.get("taken")
                         and not x.get("soldOut") and taken.get(str(x.get("idx", i))) is None]
            q["cards"] = [cards[i] for i in q["refs"]]
        return q

    def can_replace(self, own, action):
        # LiveRewardMixin currently selects the old item by display name, not by rarity.
        # Remove the name check when the dialog can address the requested slot directly.
        slot = action.get("replace_slot")
        if slot is None:
            return True
        # Equip uses UIDs directly. Summons can put an operator beyond the 12 sale slots.
        visible = ((own.get("hand") or [])[:HAND], (own.get("temp") or [])[:TEMP], own.get("board") or [])
        pieces = {p["uid"]: p for area in visible for p in area if p and p.get("uid") is not None}
        source, target = pieces.get(action["item"]), pieces.get(action["target"])
        if not source or not target:
            return False
        if equipment_execution(self.gd.item(source["id"])).consumes:
            return True
        names = [self.gd.item(i)["name"] for i in target.get("items") or () if i]
        return 0 <= slot < len(names) and names.count(names[slot]) == 1

    def choose(self, st, phase, *, make_room=False, **opts):
        q = self.encode(engine_state(st) if phase == "econ" else st, phase, opts)
        own = st["self"]
        hand = (own.get("hand") or [])[:HAND]
        if phase == "offer" and len(hand) == HAND and all(hand):
            forced = full_hand_reward(own)
            if forced:
                return forced
        result = self.call("card" if phase == "card" else "rank", q)
        mandatory = None
        for row in result["ranked"]:
            action = row.copy()
            kind = action["kind"]
            # A refused recruit can only resume through a sale or a move.
            if make_room and kind not in ("sell", "field", "field_token", "bench"):
                continue
            # decode(sell) needs a public action index. Keep walking the original ranking.
            if kind == "sell" and not any(p and p.get("uid") == action["uid"] for p in owned(own)):
                continue
            if phase in ("offer", "card") and kind != phase:
                continue
            card = None
            if kind in ("offer", "buy"):
                action["idx"] = q["shop"][action["idx"]]["physical"]
                shop = own["shop"]
                card = (shop["rewardOffer"] if kind == "offer" else shop)["slots"][action["idx"]]
            elif kind == "card":
                card = q["cards"][action["idx"]]
                action["idx"] = q["refs"][action["idx"]]
            elif kind == "equip":
                if not self.can_replace(own, action):
                    continue
            elif kind == "field":
                pos = self.call("layout", dict(q, field_uid=action["uid"]))["plan"][0]["cell"]
                action["to"] = dict(area="board", **position(pos))
            elif kind == "field_token":
                slot = action["slot"]
                token = hand[slot] if 0 <= slot < len(hand) else None
                if not token or (token.get("ownerUid"), token.get("id")) != (action["owner"], action["token"]):
                    raise Stop("召唤物槽位与当前画面不符")
                action.update(kind="field", uid=token["uid"], to=dict(area="board", **position(action["cell"])))
            elif kind == "bench":
                slot = next((i for i in range(HAND) if i >= len(hand) or not hand[i]), None)
                if slot is None:
                    if make_room:
                        continue
                    raise Stop("待部署区没有空位")
                action["to"] = dict(area="hand", idx=slot)
            elif kind not in ("refresh", "level", "sell", "end", "freeze", "destroy"):
                continue
            # A compulsory free choice may leave only a die. Never buy it or change slot numbers.
            if card and (card.get("id") or "").startswith(EXCLUDED):
                if kind != "buy" and mandatory is None:
                    mandatory = action
                continue
            break
        else:
            if make_room:
                raise Stop(f"{self.log_subdir} 免费招募被拒，且没有可出售或移动的候选动作")
            if mandatory is None:
                raise Stop(f"{self.log_subdir} {phase} 没有可执行的动作")
            action = mandatory
        return dict(value=result["value"], action=action, count=len(result["ranked"]), probability=None,
                    decisionSource=self.log_subdir)

    def plan_end(self, st, *, seconds=1.0):
        q = self.encode(st, "layout", {})
        result = self.call("layout", q)
        pieces = {p["uid"]: p for p in st["self"]["board"] if p and p["kind"] == "chess"}
        if sorted(p["uid"] for p in result["plan"]) != sorted(pieces):
            raise Stop(f"{self.log_subdir} 最终阵型干员不完整")
        board = [dict(pieces[p["uid"]], dir=p["dir"].upper(), **position(p["cell"])) for p in result["plan"]]
        for p in result.get("summons", ()):
            board.append(dict(kind="token", id=p["token"], ownerUid=p["owner"],
                              dir=p["dir"].upper(), **position(p["cell"])))
        return dict(board=board, ops=[], adapterLayout=dict(source=self.log_subdir, beam=16,
                                                            enemyCounts=q["wave"]["counts"]))
