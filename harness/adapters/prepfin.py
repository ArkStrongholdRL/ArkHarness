"""Upstream AlphaArk's `sh_env prepfin`: swaps, layer plan and placement at the end of a prep, in a process of its own.

Its switches, rule data and placement format never reach ArkGuardRL-Core or another policy.
"""
import json
import os
import re
import subprocess
import sys
import threading
import time
from functools import cache
from queue import Empty, Queue

from ..catalog import GAME_DATA
from ..engine import SOURCE
from .alpha_v040_assets import BOSS_RULES, BUFFS, ECON, ENGINE, LAYERS, PLACEMENT

ITEM_UIDS = 1_000_000  # Equipment the screen shows without a UID.
MIRROR = {"LEFT": "RIGHT", "RIGHT": "LEFT"}


class PrepError(RuntimeError):
    """The prep end has no usable answer. The caller keeps its own layout."""


@cache
def table(name):
    return json.loads((GAME_DATA / f"{name}.json").read_bytes())


def flies(key):
    enemy = table("enemies")[key]
    return enemy["isFlyEnemy"] if type(enemy.get("isFlyEnemy")) is bool else (enemy.get("stats") or {}).get("motion") == "FLY"


@cache
def round_picks(template, first_half):
    """Every enemy draw of a round and the kinds it puts on the screen."""
    enemies, factions = table("enemies"), table("factions")
    slots = factions["generation"]["placeholders"]
    shown = [(s.get("key") or s.get("enemyKey"), s.get("tag")) for s in table("waves")[template]["spawns"]
             if s and (s.get("action") or "SPAWN").upper() == "SPAWN"]

    def attached(row):
        return [k for k in (x if isinstance(x, str) else x.get("key") for x in row or ()) if k in enemies] or [None]

    out = []
    for entry in factions["entries"].values():
        if bool(entry.get("firstHalf")) != first_half or entry["key"] not in enemies:
            continue
        for normal in attached(entry.get("N")):
            for elite in attached(entry.get("E")):
                new = dict(special=entry["key"], elite=elite, normal=normal)
                kinds = set()
                for key, tag in shown:
                    slot = None if tag in ("boss", "part") else slots.get(key)
                    if slot and new[slot["cls"]]:
                        key = new[slot["cls"]]
                        if flies(key) != slot["fly"]:
                            continue
                    if tag != "part" and key in enemies and key != "enemy_9012_acloon":
                        kinds.add(key)
                fly = entry["fly"] if type(entry.get("fly")) is bool else flies(entry["key"])
                out.append((frozenset(kinds), dict(type=entry["type"], key=entry["key"], normal=normal, elite=elite,
                                                   fly=fly, firstHalf=first_half)))
    return out


def find_pick(mode, rnd, boss, kinds):
    """The draw behind the enemies shown. Bounties can add kinds, so the largest draw inside them is next best."""
    config = table("config")["modes"][mode]["rounds"][str(rnd)]
    template = config["template"]
    if boss:
        template = (config.get("bossTemplates") or {}).get(boss)
        if not mode.startswith("mode_multi") and f"{template}_s" in table("waves"):
            template += "_s"
    if not template:
        raise PrepError(f"round {rnd}: no wave template")
    picks = round_picks(template, rnd <= table("factions")["generation"]["firstHalfMaxRound"])
    exact = [pick for shown, pick in picks if shown == kinds]
    inside = [(len(shown), pick) for shown, pick in picks if shown < kinds]
    if not exact and not inside and not boss:
        raise PrepError(f"round {rnd}: no wave fits the enemies shown")
    pick = exact[0] if exact else max(inside, key=lambda x: x[0])[1] if inside else picks[0][1]
    return dict(pick, round=rnd)


def mirrored(row, col, direction):
    """Upstream always lays out the left half of a shared leader field."""
    return row, 20 - col, MIRROR.get(direction, direction)


def request(state, gd, mode, *, stats, links):
    """The seat as prepjson.rs reads it. What the screen and the ledger do not know stays out."""
    match, own = state["match"], state["self"]
    rnd, shop = match["round"], own["shop"]
    right = own.get("deployField") == "bossRight"
    hidden = rnd == table("config")["modes"][mode]["hiddenRound"]
    boss = rnd == table("config")["modes"][mode]["bossRound"] or hidden
    leader = match.get("hiddenBossId" if hidden else "bossId") if boss else None
    if boss and not leader:
        raise PrepError("leader round without its leader")
    uids = iter(range(ITEM_UIDS, 2 * ITEM_UIDS))

    def piece(p):
        if not p or not p.get("id"):
            return None
        out = dict(u=p["uid"], k=p["kind"], id=p["id"], br=p.get("boughtRound") or 0, meta=p.get("meta") or {})
        if p["kind"] == "chess":
            out["pc"] = 3 if gd.is_golden(p["id"]) else 1
            known = p.get("itemUids") or ()
            out["it"] = [dict(u=known[i] if i < len(known) and known[i] else next(uids), k="item", id=item)
                         for i, item in enumerate(p.get("items") or ())]
        if p["kind"] == "token":
            out.update(n=p.get("count") or 1, o=p.get("ownerUid"))
        if p.get("dir"):
            out["d"] = p["dir"]
        return out

    board = []
    for p in own["board"]:
        cell = p["row"], p["col"], p.get("dir")
        row, col, direction = mirrored(*cell) if right else cell
        board.append([f"{row},{col}", piece(dict(p, dir=direction))])
    bonds = [b for b in own.get("bonds") or () if b.get("bondId")]
    seat = dict(
        round=rnd, band=own["bandId"], lp=own["lp"], funds=own.get("funds") or 0, stage=match["stageId"],
        bossId=match.get("bossId"), hiddenBossId=match.get("hiddenBossId"), boss=boss, hidden=hidden,
        pair=boss and mode.startswith("mode_multi"),
        disabled=match.get("disabledBonds") or [],
        picks=[None] * rnd + [find_pick(mode, rnd, leader, {e["enemyKey"] for e in own.get("nextEnemies") or ()})],
        shop=dict(level=shop["level"], upgradePrice=shop.get("upgradePrice") or 0, frozen=bool(shop.get("frozen")),
                  freeRefreshes=shop.get("freeRefreshes") or 0,
                  slots=[dict(kind=s["kind"], id=s["id"], basePrice=s["price"], frozen=bool(s.get("frozen")),
                              sold=bool(s.get("sold")))
                         if s and s.get("id") and s.get("price") is not None else None
                         for s in shop.get("slots") or ()]),
        hand=[piece(p) for p in own["hand"]], temp=[piece(p) for p in own.get("temp") or ()], board=board,
        bounties=[dict(id=f"bounty:s{i}", card=b.get("card"), roundsLeft=b.get("roundsLeft") or 1)
                  for i, b in enumerate(own.get("bounties") or ())],
        layers={b["bondId"]: b["layers"] for b in bonds if b.get("layers")},
        econLinks=links,
        bonds={b["bondId"]: dict(count=b["count"], active=b["active"], tier=b["tier"], layers=b.get("layers") or 0)
               for b in bonds if b.get("count") is not None},
        cap=own["deployCap"])
    if own.get("diy"):
        seat["diy"] = [[gd.tier_of(slot), p["charId"], p["skillIndex"], p.get("uniEquipId"), slot]
                       for slot, p in own["diy"].items()]
    return dict(st=seat, us={key: stats.get(key) or 0 for key in ("refreshes", "buys", "sells", "steps")})


def granted(seat, check):
    """Members and places the screen counts beyond the pieces' own. True when there was anything to add."""
    bonus = {}
    for line in check["bonds"]:
        found = re.match(r"(\w+): ([\d.]+) /", line)
        if found and (more := seat["bonds"][found[1]]["count"] - float(found[2])) > 0:
            bonus[found[1]] = more
    if bonus:
        seat["bondCountBonus"] = bonus
    if check["cap"]:
        seat["capBonus"] = -check["cap"]
    return bool(bonus or check["cap"])


def switches(files, multi):
    """env.sh of the release, on this repository's V3_1_2 data. prepfin sets what the network itself needs."""
    econ = SOURCE / "training/econ"
    return {
        "ECON_VERSION": "act3autochess@V3_1_2", "SH_DATA_DIR": GAME_DATA, "SH_TABLES": SOURCE / "engine/tables_v3_1_2.json",
        "SH_ECON_DIR": econ, "SH_LOADOUT": econ / "versions/v3_1_2/loadout.json", "SH_SIMDATA": SOURCE / "data/simdata_v3_1_2_diy_p1.json",
        "SH_DIY": SOURCE / "engine/diy_v3_1_2_all.json", "ECON_DIY": 1, "ECON_DIY_POOL": "all", "ECON_DIY_TIERS": 5,
        "ECON_MODE": "mode_multi_abyss" if multi else "mode_single_20", "SH_ENEMY_BUFFS": files / BUFFS[multi],
        **({"SH_BOSSRULES": files / BOSS_RULES} if multi else {}),
        "ECON_REAL": 1, "ECON_REAL_PICK": "all", "ECON_PHI": 0, "ECON_SALT": 0, "ECON_NOHUNT": 1, "ECON_PICK_METRIC": "mean",
        "ECON_REAL_RW": 1, "ECON_COMP": 0, "ECON_REAL_TB_MODE": "linear", "ECON_REAL_TB_FA": 0.5, "ECON_REAL_TB_HC": 0.5,
        "ECON_MORPHFEAT": 1, "ECON_LINEUP14": 1, "ECON_POTENTIAL": 1, "ECON_CULTIVATE": "6=3,*=0", "ECON_GEN_MODE": "b",
        "SH_EQUIP_BAN": "chess_item_5_06:chess_", "SH_REAL_FIXES": "all",
        "SH_ITEM_ROW": 1, "SH_NO_AUTOSELL": 1, "SH_OFFER_LOCK": 1, "ECON_OFFER_WAIT": 1, "ECON_NO_ITEM_SELL": 1,
    }


class PrepFin:
    """One line of JSON each way. A late answer would shift every later one, so a timeout ends the process.

    Loading is the exception: it goes on for the next round."""

    def __init__(self, files, multi):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("SH_", "ECON_"))}
        env.update({k: str(v) for k, v in switches(files, multi).items()})
        command = [files / ENGINE, "prepfin", files / ECON, files / PLACEMENT, files / LAYERS[multi]]
        self.ready = False
        self.lines = Queue()
        self.process = subprocess.Popen(list(map(str, command)), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                                        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
        threading.Thread(target=self._read, daemon=True, name="prepfin").start()

    def _read(self):
        for line in self.process.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def _line(self, timeout):
        try:
            line = self.lines.get(timeout=timeout)
        except Empty:
            if self.ready:
                self.close()
            raise PrepError(f"no answer within {timeout:.1f} s") from None
        if line is None:
            self.close()
            raise PrepError("the process ended")
        return json.loads(line)

    def ask(self, query, timeout):
        deadline = time.monotonic() + timeout
        if not self.ready:
            hello = self._line(timeout)
            if not hello.get("ready"):
                self.close()
                raise PrepError(f"not ready: {hello.get('missing')}")
            self.ready = True
            if time.monotonic() >= deadline:
                raise PrepError("loaded too late")
        try:
            self.process.stdin.write(json.dumps(query) + "\n")
            self.process.stdin.flush()
        except OSError as error:
            self.close()
            raise PrepError(f"the process ended: {error}") from error
        answer = self._line(max(0, deadline - time.monotonic()))
        if "error" in answer:
            raise PrepError(answer["error"])
        return answer

    @property
    def alive(self):
        return self.process.poll() is None

    def close(self):
        self.process.kill()
        self.process.wait()
