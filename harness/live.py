"""Main loop of the live harness (GOAL-live E): the policy plays 卫戍协议 solo regulation 10–20.

Set live options in config.yaml, then run python -m harness.live.

State machine on harness.screen.flow.observe_screen: briefing → squad (both through flow `enter-layout`: the bond group
by rules.bond_group, the commander by the band rule) → [bounty] → preparation (prep start: holdings scan + rules +
legacy focus; policy loop; END flow: battle-mark command, legacy layout / equipment via the Node sidecar, rules
resolveTemp, legacy's free hand slot, ready) → battle → settlement → next round / match end.

Safety, in three tiers. Hard guards stay hard: price / funds / expected card and operator are verified before any click, and
an `unknown` screen is retried briefly, then the loop stops clicking, saves its state and exits with a report; decisions the
harness cannot carry out yet raise Unsupported (no guessing). Post-conditions are soft: when a check after a click, a scan or
a bookkeeping comparison fails, the loop never repeats the same action blindly: it marks what the action may have touched
as dirty, observes, re-reads and decides again (at most RETRY_LIMIT times per round and kind, then it stops with the
reason). Bookkeeping that disagrees with a screen-verified action is corrected by re-reading, not by stopping.

Logs (not committed): logs/live/<game>/decisions.jsonl (one row per decision: time, screen, ScreenState, ctx, obs hash,
legal actions, action, executor receipts, ms), screenshots on stops, state.json (resume after a restart: the loop
continues from the current screen; holdings are refreshed for the areas affected by round events).
"""

import hashlib
import json
import random
import argparse
import sys
import time
import traceback
from collections import defaultdict
from copy import copy
from dataclasses import replace
from pathlib import Path

import numpy as np

from .catalog import NEWSIM_CATALOG, NEWSIM_DATA_DIR, NEWSIM_VERSION, load
from .bond_derive import (can_derive_bonds, derive_bonds, disabled_addon_bonds, disabled_bonds_from_choice,
                          fill_unread_bonds, merge_disabled_bonds)
from .shop_derive import refresh_price, upgrade_price
from .checkpoint import GameState, load_checkpoint, restore_track, save_checkpoint, snapshot_holdings
from .encode.encoder import ACT, HAND, OWNED, TEMP, Ctx, Encoder, action_name
from .encode.plan import Plan
from .encode.ppo20_encoder import PPO20Encoder
from .encode.ppo20_contract import NEWSIM_DATA_ID
from .execution import (EQUIPMENT_MUTATIONS, INCOME_DOLL_EFFECTS, PROJECTION_IMMEDIATE, EquipmentDragUncleared,
                        PROJECTION_NEXT_ROUND, PROJECTIONS, SaleNotSent, device_action,
                        equipment_execution, mask_unverified_prep_actions, recover_action)
from .config import CONFIG, settings
from .policy import CKPT, Policy
from .prep_holdings import AREAS, ITEM_GRANTS, prep_read_details, prep_read_plan, scheduled_rack_slot
from .rules import Rules
from .sidecar import Sidecar, SidecarError
from .track import Track
from .wave import resolve_leader_names

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT / "logs" / "live"
TIMEOUT_MS = 180_000
UNKNOWN_RETRIES = 4
LIVE_MODES = {f"mode_single_{level}" for level in range(10, 21)}


class Stop(RuntimeError):
    """The loop must stop clicking (unknown screen, unverifiable state)."""


class Unsupported(Stop):
    """A decision whose executor is not wired yet."""


class Retry(RuntimeError):
    """A soft check failed in a way a fresh read can fix: the loop observes and decides again instead of stopping.

    Bounded per round (RETRY_LIMIT); beyond that the failure becomes a Stop with the original reason.
    """


RETRY_LIMIT = 2
# The match transition (end, briefing, squad, strategy) and the battle waits: a failed executor there gets its own budget,
# per game, so the preparation budget ("executor") is never spent on them.
BOUNDARY_RETRY_LIMIT = 3
BOUNDARY_SCREENS = ("matchEnded", "briefing", "squadSelection", "strategySelection")
MATCH_START_SCREENS = ("briefing", "squadSelection", "strategySelection")


class Live:

    _fresh_opening = False
    _prep_timer = None
    _next_prep_read = None
    _sale_shop_view = None
    _match_start_owed = False  # the match end was logged and the next match start has not completed yet

    def __init__(self, a):
        self.a = a
        self.hud = None
        self.mode = a.mode
        self.log_dir = LOGS
        self.resume_doc = self.read_checkpoint() if a.start == "resume" else None
        if a.start == "resume" and self.resume_doc is None:
            raise Stop(f"No saved match found in {self.log_dir}")
        requested = a.policy.resolve() if a.policy else None
        saved_policy = Path(self.resume_doc.get("policy", CKPT)).resolve() if self.resume_doc else None
        if requested is not None and saved_policy is not None and requested != saved_policy:
            raise Stop(f"Saved match uses {saved_policy}. Set live.policy to null to resume with it")
        paths = settings("paths")
        self.models_dir = paths.models
        live_ckpt = self.models_dir / "P14-model-81M.pt"
        default_policy = live_ckpt if live_ckpt.is_file() else CKPT.resolve()
        self.policy = Policy(ckpt=requested or saved_policy or default_policy, threads=4)
        self.beta = self.policy.spec.get("upperEquip") is True
        self.newsim = self.policy.spec["dataId"] == NEWSIM_DATA_ID
        self.newsim_engine = paths.newsim_engine if self.newsim else None
        if self.newsim and self.newsim_engine is None:
            raise Stop("Set paths.newsim_engine to the V3_1_1 engine and run python -m harness.catalog")
        self.gd = load(NEWSIM_CATALOG) if self.newsim else load()
        self.configure_encoder()
        self.check_policy_width()
        self.rules = Rules(self.gd)
        self.track = Track(self.gd, legacy_equip_snapshot=False)
        self.rng = random.Random(a.seed)
        self.state = GameState()
        self.initial_holding_ids = dict(a.holding_ids)
        self.force_holdings_scan = bool(getattr(a, "rescan_holdings", False))
        self._retries: dict = {}  # (round, key) -> soft failures so far
        self._shop_open = False  # the expanded shop was verified and nothing since may have collapsed it
        self._prep_chain = False  # the last iteration acted in preparation, so the next one may skip the observe
        self._refreshed_shop: tuple[int, int, int] | None = None  # game, round, confirmed funds
        self._connect()
        self.sc = Sidecar(str(self.newsim_engine), version=NEWSIM_VERSION) if self.newsim else Sidecar()
        try:
            self.engine_info = self.sc.request("capabilities", {})
            expected_version = (self.gd.raw.get("config", {}).get("version") or {}).get("id")
            if expected_version and self.engine_info["version"] != expected_version:
                raise Stop(f"Sidecar version {self.engine_info['version']} differs from catalog {expected_version}")
        except Exception:
            self.sc.close()
            raise

    # ---------- device ----------
    def _connect(self):
        from maa.define import MaaAdbInputMethodEnum

        from .screen.capture import ADB_ADDRESS, ADB_PATH, MUMU_PATH, session
        from .screen.read import CATALOG, read_json
        self.catalog_dir = self.newsim_engine / NEWSIM_DATA_DIR if self.newsim else CATALOG
        screen = session(ADB_PATH, ADB_ADDRESS,
                         input_methods=MaaAdbInputMethodEnum.Maatouch,
                         mumu=MUMU_PATH if self.a.use_mumu else None, catalog=self.catalog_dir)
        self.controller, self.tasker, self.reader = screen.controller, screen.tasker, screen.reader
        self.slots = self.reader.slots
        self.stages = read_json(self.catalog_dir / "stages.json")
        if self.a.stage:  # the terrain template is covered once operators stand on the board; name the map by hand
            if self.a.stage not in self.stages:
                raise Stop(f"unknown --stage {self.a.stage}")
            self.state.stage_id = self.reader.stage_hint = self.a.stage

    def board_calibration(self, stage_id):
        from .screen.deploy import read_board
        if not isinstance(stage_id, str) or stage_id not in self.stages:
            raise Stop(f"stage is not identified: {stage_id} (no unique terrain match; pass --stage if the stage is known)")
        if self.state.round is not None and self.state.round in (self.gd.boss_round, self.gd.hidden_round):
            board = self.leader_calibration(stage_id)
            if board is None:
                raise Stop(f"no solo leader preparation calibration for {stage_id}")
            return board
        directory = ROOT / "calib"
        for name in (f"board_{stage_id}.json", f"board.{stage_id.rsplit('_', 1)[-1]}.json", "board.json"):
            path = directory / name
            if path.is_file():
                board = read_board(path)
                if board.get("stageId") == stage_id:
                    return board
        raise Stop(f"no board calibration for {stage_id}")

    def leader_calibration(self, stage_id):
        from .screen.deploy import read_board

        if stage_id not in self.stages:
            return None
        path = ROOT / "calib" / f"board.{stage_id.rsplit('_', 1)[-1]}.bossLeft.json"
        if path.is_file():
            board = read_board(path)
            if board["stageId"] == stage_id and board.get("deployField") == "bossLeft":
                return board
        return None

    # ---------- logging / resume ----------
    def game_checkpoints(self):
        return sorted(((int(directory.name[4:]), directory) for directory in self.log_dir.glob("game*")
                       if directory.is_dir() and directory.name[4:].isdigit()), reverse=True)

    def game_dir(self):
        d = self.log_dir / f"game{self.state.game:02d}"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def log(self, row: dict):
        row = {"t": time.time(), "mode": self.mode, **row}
        with open(self.game_dir() / "decisions.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
        print(json.dumps({k: row[k] for k in row if k in ("screen", "round", "decision", "action", "result", "error")},
                         ensure_ascii=False, default=str), flush=True)

    def save(self):
        save_checkpoint(self.game_dir() / "state.json", self.state, self.track, self.policy.checkpoint)

    def read_checkpoint(self):
        for _, directory in self.game_checkpoints():
            path = directory / "state.json"
            if path.exists():
                return load_checkpoint(path)
        return None

    def resume(self, doc):
        saved = dict(doc["state"])
        if pager := saved.pop("pending_pager", None):
            saved.setdefault("pending_equipment_reward", {**pager, "kind": "chess", "effect": "use_equip_spe_goods_first_bond"})
        if stage := getattr(self.a, "stage", None):
            saved["stage_id"] = stage
        self.state = GameState(**saved)
        self.reader.stage_hint = self.state.stage_id
        self.reader.deploy_cap_floor = self.state.deploy_cap_floor
        kind = (self.state.pending_equipment_reward or {}).get("kind")
        self.reader.reward_kind_hint = None if kind == "command" else kind
        if self.state.mode_id is not None:
            self.use_mode(self.state.mode_id)
        if restore_track(self.track, doc):
            if self.state.holdings_round is None:
                self.mark_holdings_dirty("hand", "temp", "board")
        else:
            self.state.prep_round = None
            self.state.start_uids = []
        if action := recover_action(self.state):
            self.save()
            self.log({"screen": "resume", "round": self.state.round, "decision": "interrupted action", "result": action})
        print(f"resumed game {self.state.game} round {self.state.round}", flush=True)

    def screenshot(self, name):
        try:
            from PIL import Image
            from .screen.capture import capture
            img = capture(self.controller)
            Image.fromarray(img[:, :, ::-1]).save(self.game_dir() / f"{name}-{int(time.time())}.png")
        except Exception as e:  # noqa: BLE001 — a failed screenshot must not hide the stop reason
            print(f"screenshot failed: {e}", flush=True)

    # ---------- screen ----------
    def observe(self):
        from .screen.flow import CENTER_ROI, observe_snapshot, wait_stable
        from .screen.state import LIVE_SCREENS
        for k in range(UNKNOWN_RETRIES):
            self._observation = observe_snapshot(self.tasker)
            if self._observation["screen"] in LIVE_SCREENS:
                return LIVE_SCREENS[self._observation["screen"]]
            # Back off until the centre of the frame is still (at most the old fixed 1.5 * (k + 1) s), then read again.
            try:
                wait_stable(self.tasker, CENTER_ROI, target=CENTER_ROI, timeout_ms=int(1500 * (k + 1)))
            except RuntimeError:  # the wait node did not run: keep the fixed backoff
                time.sleep(1.5 * (k + 1))
        return "unknown"

    def read(self):
        from .screen.read import read_screen
        self.reader.shop_level_hint = None if self.state.shop_level_uncertain else self.state.shop_level
        self.reader.band_id_hint = None if self.state.command_price_unknown else self.state.band_id
        self.reader.visi_disabled_hint = "visiShip" in (self.state.addon_disabled_bonds or ())
        state = read_screen(self.tasker, self.reader)
        if stage := state["match"].get("stageId"):
            self.state.stage_id = self.reader.stage_hint = stage
        elif self.state.stage_id and state["match"].get("round") is not None:
            # The terrain template is covered by operators standing on it; the map cannot change inside a match.
            state["match"]["stageId"] = self.state.stage_id
        own = state["self"]
        shop = own["shop"]
        if self.reader.shop_level_hint is None and shop.get("slots") and type(shop.get("level")) is int:
            level, rnd = shop["level"], state["match"]["round"]
            if self.state.shop_level_uncertain and self.state.shop_level is not None and level not in (
                self.state.shop_level, self.state.shop_level + 1,
            ):
                raise RuntimeError(f"Unexpected shop level {level} after an interrupted upgrade from {self.state.shop_level}")
            if self.state.shop_level_uncertain and self.state.shop_level is not None and self.state.shop_level != level:
                self.state.shop_level_round = rnd
            self.state.shop_level = self.reader.shop_level_hint = level
            self.state.shop_level_uncertain = False
        if (self.state.tracked_deploy_count_round is not None
                and self.state.tracked_deploy_count_round == state["match"]["round"]
                and not self.state.pending_board_merges
                and "board" not in self.state.dirty_areas and own["deployCount"] is not None):
            remaining = own["deployCap"] - own["deployCount"]
            own["deployCount"] = self.track.deployed_chess_count()
            own["deployCap"] = own["deployCount"] + remaining
        return state

    def flow(self, action, **kw):
        from .screen.flow import execute
        return execute(self.tasker, self.slots, action, self.catalog_dir, kw.pop("bond", None), TIMEOUT_MS, **kw)

    def acting(self) -> bool:
        return self.mode in ("confirm", "auto")

    def can_inspect_panels(self) -> bool:
        return self.acting() or self.a.inspect_panels

    def configure_encoder(self):
        self.enc = PPO20Encoder(self.gd, self.policy.spec) if self.beta else Encoder(self.gd)
        self.plan = Plan(self.gd, self.enc.vocab.bond_ids, pair=self.beta)

    def check_policy_width(self):
        if self.enc.dim + self.plan.width != self.policy.dim or self.enc.A != self.policy.actions:
            raise Stop("The policy checkpoint input or action width does not match the live encoder")

    def use_mode(self, mode_id):
        if mode_id not in LIVE_MODES:
            raise Stop(f"Harness supports regulation 10–20; screen reports {mode_id or 'unreadable mode'}")
        if self.beta and mode_id != "mode_single_20":
            raise Stop("PPO20 requires regulation 20")
        if mode_id != self.gd.mode_id:
            self.gd = self.gd.for_mode(mode_id)
            self.configure_encoder()
            self.rules = Rules(self.gd)
            self.track.gd = self.gd
            self.check_policy_width()
        self.state.mode_id = mode_id

    def probe(self) -> dict:
        """Check the real device and available prerequisites with zero input."""
        snapshot = self.flow("observe")
        result = {"screen": snapshot, "supportedRegulation": [20, 20] if self.beta else [10, 20],
                  "engine": {key: self.engine_info[key] for key in (
                      "version", "normalRehearsal", "normalLayout", "enginePath", "dataPack", "botSha256", "directModel"
                  ) if key in self.engine_info},
                  "screenCatalog": str(self.catalog_dir),
                  "shopPortraitTemplates": sum(map(len, self.reader.shop_portrait_ids.values())),
                  "leaderLayout": {"giant": "boss9", "mobile": "blue-gate"},
                  "policy": {"checkpoint": str(self.policy.checkpoint), "device": "cpu",
                             "dataId": self.policy.spec["dataId"], "obs": self.policy.dim,
                             "actions": self.policy.actions}}
        if snapshot["screen"] == "preparation":
            state = self.read()
            stage = state["match"].get("stageId")
            result.update({"mode": state["config"].get("modeId"), "stage": stage,
                           "funds": state["self"].get("funds")})
            try:
                result["calibration"] = self.board_calibration(stage)["stageId"]
            except Stop as error:
                result["calibrationError"] = str(error)
            result["modeSupported"] = (result["mode"] == "mode_single_20" if self.beta
                                       else result["mode"] in LIVE_MODES)
        return result

    # ---------- state assembly ----------
    def screen_state(self, s: dict, *, include_overflow: bool = False, preparation: bool = False) -> dict:
        """The ScreenState the policy sees: the screen read + bookkeeping (holdings, band, group) + rebuilt preview."""
        st = json.loads(json.dumps(s))
        S, M = st["self"], st["match"]
        if self.state.mode_id and not st["config"].get("modeId"):
            st["config"]["modeId"] = self.state.mode_id
        t = self.track.to_screen(include_overflow=include_overflow)["self"]
        S["hand"], S["temp"], S["board"] = t["hand"], t["temp"], t["board"]
        S["bandId"] = S.get("bandId") or self.state.band_id
        S["playerId"] = S.get("playerId") or "ai_0"
        if self.state.bond_choice:
            M["bondChoice"] = self.state.bond_choice
        derived_disabled = disabled_bonds_from_choice(M.get("bondChoice"))
        if derived_disabled is not None and not M.get("disabledBonds"):
            M["disabledBonds"] = derived_disabled  # solo: the group not picked; the screen's own reading wins
        if self.state.addon_disabled_bonds:
            M["disabledBonds"] = merge_disabled_bonds(M.get("disabledBonds"), self.state.addon_disabled_bonds)
        M["bossId"] = M.get("bossId") or self.state.boss_id
        M["hiddenBossId"] = M.get("hiddenBossId") or self.state.hidden_boss_id
        M["spRound"] = bool(M.get("spRound"))
        S.setdefault("personalChoice", None)
        shop = S["shop"]
        if shop.get("upgradePrice") is None:  # unread: the mode's price table at the level's history (shop_derive)
            shop["upgradePrice"] = upgrade_price(self.gd, shop.get("level"), self.state.shop_level_round, M.get("round"))
        if shop.get("refreshPrice") is None:
            shop["refreshPrice"] = refresh_price(self.gd, self.state.tactic_free_refreshes)
        if shop.get("frozen") is not None:  # the shop freeze holds every unsold card (engine setShopSlot)
            for slot in shop.get("slots") or []:
                if slot and not slot.get("sold") and slot.get("frozen") is None:
                    slot["frozen"] = shop["frozen"]
        if preparation and S.get("canReady") is None and M.get("round") is not None:
            S["canReady"] = True  # the preparation phase: the engine's canReady, when the screen did not read it
        if S["shop"].get("refreshPrice") == 0 and self.state.tactic_free_refreshes:
            S["shop"]["freeRefreshes"] = self.state.tactic_free_refreshes
        if self.state.preview is not None and self.state.preview_round == M.get("round"):
            S["nextEnemies"] = [{k: e[k] for k in ("enemyKey", "count", "fly", "elite", "boss", "gate")} for e in self.state.preview]
        S["nextEnemies"] = S.get("nextEnemies") or []
        S["bounties"] = self.track.active_bounties(M["round"]) if M.get("round") else []
        # Bond counts the screen did not read come from the board and hand (engine truth in bonds_truth.mjs). A DIY
        # operator's bonds are hidden from the catalog and the screen, so the whole block then keeps the screen's reading.
        if can_derive_bonds(S["board"], list(S["hand"]) + list(S["temp"]), self.gd):
            S["bonds"] = fill_unread_bonds(S["bonds"], derive_bonds(S["board"], self.gd, S["hand"]))
        S["botSelf"] = self.state.bot_self
        if self.beta:
            S["policyPlan"] = self.plan.plan_of(st)
            st["config"]["upperEquipPolicy"] = True
        return st

    def preview(self, s: dict):
        """Once per round: the enemy kinds from the preview panel → the full preview rebuilt from the template."""
        rnd = s["match"]["round"]
        if self.state.preview_round == rnd:
            return
        leader = rnd in (self.gd.boss_round, self.gd.hidden_round)
        bounties = self.track.active_bounties(rnd)
        options = {"inspection_reader": self.reader, "expected_round": rnd}
        r = self.flow("inspect-enemies", scroll_preview=leader or bool(bounties), **options)
        kinds = r.get("kinds") or []
        ambiguous = r.get("ambiguousEnemyNames") or {}
        panel_match = (r.get("inspection") or {}).get("match", {})
        if leader:
            hidden = rnd == self.gd.hidden_round
            key = "hiddenBossId" if hidden else "bossId"
            boss_id = panel_match.get(key) or (self.state.hidden_boss_id if hidden else self.state.boss_id)
            kinds, ambiguous, boss_id = resolve_leader_names(self.gd, rnd, kinds, ambiguous, boss_id)
        else:
            boss_id = self.state.boss_id or s["match"].get("bossId")
        if ambiguous:
            raise Stop(f"ambiguous enemy names in the preview: {ambiguous}")
        if leader:
            if not boss_id:
                raise Stop("The leader name was not verified in the enemy preview")
            if hidden:
                self.state.hidden_boss_id = boss_id
            else:
                self.state.boss_id = boss_id
        state = {"config": {"modeId": self.gd.mode_id}}
        inputs = {"round": rnd, "bossId": boss_id, "bounties": bounties,
                  "factions": s["match"].get("factions")}
        try:
            p = self.sc.request("preview", state, kinds=kinds, **inputs)
        except SidecarError as error:
            if bounties or not str(error).startswith("preview: no template pick matches"):
                raise
            extra = self.flow("inspect-enemies", scroll_preview=True, **options)
            kinds = sorted(set(kinds) | set(extra.get("kinds") or []))
            p = self.sc.request("preview", state, kinds=kinds, **inputs)
        if p.get("approx"):
            print("preview: approximate match (kinds outside the template; bounty bookkeeping?)", flush=True)
        self.state.preview, self.state.preview_round = p["preview"], rnd
        if leader:
            self.state.leader_template = p.get("templateId")

    def encode(self, st: dict, kind: str, *, selected_uid=None, training_mask=None):
        new = sorted({u for u in self._uids()} - set(self.state.start_uids)) if kind in {"prep", "target"} else []
        ctx = Ctx(kind=kind, actions=self.state.actions, freezes=self.state.freezes, lp0=self.state.lp0 or 0,
                  new_uids=set(new), sold_bases=set(self.state.sold_bases))
        obs = np.zeros(self.enc.dim + self.plan.width, np.float32)
        for e, pe in zip(st["self"]["nextEnemies"], self.state.preview or []):
            e["t"] = pe.get("t", 0)  # the rebuilt spawn time (template)
        plan = self.plan.plan_of(st)
        options = {"plan": plan, "selected_uid": selected_uid, "training_mask": training_mask} if self.beta else {}
        _, mask = self.enc.encode(st, ctx, obs[: self.enc.dim], **options)
        obs[self.enc.dim:] = self.plan.obs(st, plan)
        vals = {}
        if kind == "card":
            for i, c in enumerate((st["match"].get("sp") or {}).get("cards") or []):
                if c and c.get("kind") == "bounty":
                    vals[("card", i)] = self.sc.request("killChance", st, card=c)["p"]
        self.enc.fill_kill_chance(obs, kind, st, vals)
        return obs, mask, ctx

    def _uids(self):
        return {p.uid for p in [*self.track.hand, *self.track.temp, *self.track.board.values()] if p is not None}

    def preferred_prep_action(self, st, mask):
        return None

    def policy_action_name(self, action):
        if self.beta:
            starts = self.policy.spec["act"]
            if action >= starts["UPPER_TARGET"]:
                return f"upper_target{action - starts['UPPER_TARGET']}"
            if action >= starts["UPPER_EQUIP"]:
                return f"upper_equip{action - starts['UPPER_EQUIP']}"
        return action_name(action)

    def decide(self, st, kind, *, only: slice | None = None, selected_uid=None):
        failed_layers = [b["bondId"] for b in (st["self"].get("bonds") or []) if b.get("layerReadFailed")]
        if failed_layers:
            self.soft_fail("bond-layers", f"Unverified bond layers: {', '.join(failed_layers)}")
        self._retries.pop((self.state.round, "bond-layers"), None)
        t0 = time.perf_counter()
        training_mask = np.zeros(self.enc.A, np.uint8) if self.beta else None
        obs, mask, ctx = self.encode(st, kind, selected_uid=selected_uid, training_mask=training_mask)
        masked = []
        preferred = None
        if kind == "prep" and only is None:
            masked = mask_unverified_prep_actions(
                mask, st["self"], self.state.blocked_board_sales, self.state.blocked_hand_sales)
            if self.beta:
                start = self.policy.spec["act"]["UPPER_EQUIP"]
                for i in np.flatnonzero(self.enc.rows(obs, "upperItem")[:, 0]):
                    if not mask[start + i]:
                        reason = ("requires two prep actions" if ctx.actions + 2 > self.enc.max_actions
                                  else "no verified rack source and executable target")
                        masked.append({"action": self.policy_action_name(start + i), "reason": reason})
        elif self.beta and kind == "target":
            start = self.policy.spec["act"]["UPPER_TARGET"]
            masked.extend(
                {"action": self.policy_action_name(start + i), "reason": "live execution or overlay restriction"}
                for i in np.flatnonzero(self.enc.rows(obs, "upperTarget")[:, 0]) if not mask[start + i]
            )
        if training_mask is not None:
            mask &= training_mask
        if kind == "prep" and only is None:
            preferred = self.preferred_prep_action(st, mask)
        if only is not None:
            allowed = np.zeros_like(mask)
            allowed[only] = mask[only]
            mask = allowed
            if not mask.any():
                raise Stop("No visible reward can be taken")
        capture = [] if self.hud is not None else None
        if preferred is not None:
            a = preferred
        elif capture is None:
            a = int(self.policy.act(obs[None], mask[None])[0])
        else:
            a = int(self.policy.act(obs[None], mask[None], capture=capture)[0])
        if self.hud is not None:
            if kind == "card" and self.hud.danmaku_control and only is None and preferred is None:
                a = self.hud.await_card_vote(st["match"]["round"], st, mask, capture, a)
            self.hud.decision(self.state.game, st, kind, self.enc, self.plan, obs, mask, capture, a)
        legal = [self.policy_action_name(i) for i in np.nonzero(mask)[0]]
        row = {"screen": kind, "round": st["match"]["round"],
               "decision": kind if preferred is None else "buy income doll", "action": self.policy_action_name(a),
               "actionId": a, "itemUid": selected_uid,
               "dataId": self.policy.spec["dataId"],
               "overrides": bool(getattr(self.a, "overrides", False)),
               "legal": legal, "obsHash": hashlib.sha1(obs.tobytes()).hexdigest()[:12], "ctx": {**ctx.__dict__, "masked": masked},
               "state": st, "inferMs": round((time.perf_counter() - t0) * 1000, 1)}
        if training_mask is not None:
            row["trainingLegalActionIds"] = np.flatnonzero(training_mask).tolist()
            row["executableActionIds"] = np.flatnonzero(mask).tolist()
        return a, row

    # ---------- match start ----------
    def new_match(self, *, restart=False):
        """From the 卫戍协议 entrance: briefing → bond group (rules) → commander (band rule) → round 1 preparation."""
        if not self.acting():
            raise Stop("observe mode does not start a match; open one by hand")
        from .screen.briefing import inspect_briefing
        if restart:
            screen = self.flow("observe")["screen"]
            if screen == "matchCompleted":
                screen = self.flow("return-home")["after"]["screen"]
            if screen == "gameHome":
                self.flow("open-entrance")
            self.flow("interrupt-match", confirm_interrupt=True)
        self.flow("enter-layout", stop_at="briefing")
        b = inspect_briefing(self.tasker, self.reader)
        if b.get("modeId"):
            self.use_mode(b["modeId"])
        groups = (b.get("bondChoice") or {}).get("groups") or b.get("groups")
        if not groups or len(groups) != 2:
            raise Stop(f"briefing groups not read: {b}")
        cfg = {"modeId": self.gd.mode_id, "difficulty": self.gd.difficulty, "lastRound": self.gd.last_round,
               "bossRound": self.gd.boss_round, "hiddenRound": self.gd.hidden_round}
        addon_off = disabled_addon_bonds(b.get("enabledAddonBonds"), self.gd)
        s = {"config": cfg, "match": {"round": 0, "disabledBonds": merge_disabled_bonds(b.get("disabledBonds"), addon_off),
                                     "bossId": b.get("bossId"),
                                     "bondChoice": {"groups": groups, "picked": None}}, "self": {"hand": [], "temp": [], "board": [], "bonds": []}}
        opening = self.opening_bond_choice(s, b.get("previewSelected"))
        group = opening["group"]
        s["match"]["bondChoice"]["picked"] = group
        s["match"]["disabledBonds"] = opening["disabledBonds"]
        band, passive, bw = self.opening_commander_options(s)
        name = (self.gd.band(band) or {}).get("name")
        if not name:
            name = next(iter(passive), None)
        if not name:
            raise Stop("No catalog commander is available")
        r = self.flow("enter-layout", bond_group=group, expected_groups=groups, commander=name,
                      commander_fallbacks=self.opening_commander_fallbacks(passive))
        selected = r["commander"]["commander"]
        if selected != name or not band:
            band = passive[selected]
        game = max((index for index, _ in self.game_checkpoints()), default=-1) + 1
        self.state = GameState(game=game, band_id=band, command_price_unknown=False,
                               bond_choice={"groups": groups, "picked": group},
                               addon_disabled_bonds=addon_off, shop_level=1, shop_level_round=1,
                               lp0=self.gd.start_lp(band), boss_id=b.get("bossId"), mode_id=self.gd.mode_id)
        self.reader.stage_hint = None
        self.reader.deploy_cap_floor = 0
        self.reader.reward_kind_hint = None
        self.track = Track(self.gd, legacy_equip_snapshot=False)
        self.log({"screen": "briefing", "decision": "match start",
                  "action": {"group": group, "priorityBond": opening["bond"], "band": band, "weights": bw,
                             "disabledAddon": addon_off},
                  "result": r})
        self.save()
        self._fresh_opening = True
        self._match_start_owed = False
        if self.hud is not None:
            self.hud.phase(self.state.game, 1, "new_game", "新对局")

    def opening_bond_choice(self, state, highlighted):
        return self.rules.opening_bond_choice(state, highlighted)

    def opening_commander_options(self, state):
        weights = self.rules.band_weights(state)
        band = weights.get("forced") or self.rules.band_pick(weights, self.rng)
        scores = dict(weights["pairs"])
        passive = {}
        for key in sorted(self.gd.band_ids(), key=lambda key: scores.get(key, 1), reverse=True):
            info = self.gd.band(key)
            skills = info.get("skills") or []
            if scores.get(key, 1) > 0 and skills and all(skill.get("type") == "PASSIVE" for skill in skills):
                passive[info["name"]] = key
        return band, passive, weights

    def opening_commander_fallbacks(self, options):
        return tuple(options) if self.mode == "auto" else ()

    # ---------- combat drafts ----------
    def draft(self, *, tactic=False):
        entered_at = time.perf_counter()
        kind = "tactic" if tactic else "bounty"
        screen = "tacticSelection" if tactic else "specialSelection"
        s = self.read()
        if s["config"].get("modeId") is not None:
            self.use_mode(s["config"]["modeId"])
        if s["match"].get("round") is None:
            if self.state.round is None:
                raise Stop(f"The {kind} draft covers the round HUD and the previous round is unknown")
            s["match"]["round"] = self.state.round + 1
        self.start_prep_timer(s["match"]["round"], entered_at)
        self.apply_round_promotions(s["match"]["round"])
        s["match"]["stageId"] = self.state.stage_id
        st = self.screen_state(s)
        cards = (st["match"].get("sp") or {}).get("cards") or []
        if not any(cards) or (tactic and not all(cards)):
            self.soft_fail(kind, f"The {kind} cards could not be read")
        a, row = self.decide(st, "card")
        i = a - ACT["CARD"]
        if not self.acting():
            self.log({**row, "result": "observe: not picked"})
            return self.wait_change(screen)
        card = cards[i]
        buffs = self.gd.raw.get("effects", {}).get(card["id"], {}).get("buffs", []) if tactic else []
        keys = {buff["key"] for buff in buffs}
        areas = ()
        if "single_special_choice_gain_bond_chess" in keys:
            areas = ("hand", "board", "temp")
        elif "global_special_choice_gain_equip" in keys:
            areas = ("temp",)
        with device_action(self.state, self.save, kind, areas):
            rec = self.flow(f"select-{kind}", slot=card["idx"], expected_id=card["id"], expected_round=st["match"]["round"])
            if tactic:
                grant = self.read_single_tactic_grant(st, buffs)
                if grant is None:
                    if ((bond := self.single_tactic_grant_bond(buffs))
                            and not self.force_holdings_scan and "board" not in self.state.dirty_areas
                            and self.state.holdings_round == rec["round"] - 1
                            and not self.grant_can_merge_on_board(bond)):
                        areas = ("hand", "temp")
                    self.mark_holdings_dirty(*areas)
                else:
                    rec["handGrant"] = grant
                    self.note_track_gifts()
                for buff in buffs:
                    count = buff.get("bb", {}).get("count", 1)
                    if buff["key"] == "global_special_choice_refresh_free":
                        self.state.tactic_free_refreshes += count
                    elif buff["key"] == "single_special_choice_gloden_char_chess":
                        self.state.tactic_upgrades["chess"] = count
                    elif buff["key"] == "single_special_choice_gloden_equip_chess":
                        self.state.tactic_upgrades["item"] = count
            else:
                self.track.record_bounty(rec)
            self.state.round = rec["round"]
        self.log({**row, "decision": "tactic draft" if tactic else row["decision"], "result": rec})

    @staticmethod
    def single_tactic_grant_bond(buffs):
        if (len(buffs) != 1 or buffs[0]["key"] != "single_special_choice_gain_bond_chess"
                or buffs[0].get("bb", {}).get("count") != 1):
            return None
        return (buffs[0].get("bbStr") or {}).get("bond")

    def read_single_tactic_grant(self, st, buffs):
        """Record one direct recruitment from its predicted hand slot."""
        match = st["match"]
        rnd = match["round"]
        bond = self.single_tactic_grant_bond(buffs)
        if self.state.holdings_round != rnd - 1 or not bond:
            return None
        deployed = self.track.deployed_chess_count()
        plan = prep_read_plan(self.track, self.state.band_id, rnd, self.state.holdings_round, deployed)
        if "hand" in plan:
            return None
        return self.read_direct_hand_gain(st, bond=bond)

    def read_direct_hand_gain(self, st, *, bond=None, sale=None, shop_view=None):
        from .screen.hand import read_hand
        from .screen.shop import set_shop_open

        rnd, stage = st["match"]["round"], st["match"]["stageId"]
        cap = (self.gd.stage(stage) or {}).get("options", {}).get("characterLimit")
        slot = self.track._handslot("chess")
        if self.force_holdings_scan or {"hand", "board"}.intersection(self.state.dirty_areas) or cap is None:
            return None
        if any(piece and piece.kind != "item" for piece in self.track.temp[TEMP:]):
            return None
        candidates = self.grant_merge_candidates(bond)
        if slot < 0 and not candidates:
            return None
        try:
            view = sale["after"] if sale is not None else shop_view or set_shop_open(self.tasker, False)["after"]
            self._shop_open = False
            merge_slots = {loc["idx"] for sources in candidates.values() for loc in sources
                           if loc["area"] == "hand"}
            slots = [slot] if slot >= 0 else sorted(merge_slots) or [HAND - 1]
            read = read_hand(self.tasker, self.reader, slots, skip_bare=True)
            if (read["round"], read["stageId"], read["funds"]) != (rnd, stage, view["funds"]):
                return None
            remaining = max(cap, self.state.deploy_cap_floor) - self.track.deployed_chess_count()
            observed = read["slots"][0]
            if slot >= 0 and read["remaining"] == remaining and observed["status"] == "occupied":
                if grant := self.record_hand_grant(st, observed["id"], slot, bond, sale is not None):
                    return grant
            return self.read_grant_merge(st, read, candidates, remaining, slot, sale is not None)
        except RuntimeError:
            return None

    def record_hand_grant(self, st, cid, slot, bond, sale):
        operator = self.gd.chess(cid)
        if (not operator or self.gd.is_golden(cid)
                or bond is not None and bond not in (operator.get("bonds") or ())
                or self.track._completes_chess_merge(cid)):
            return None
        effects = [self.gd.garrison(gid) or {} for gid in operator.get("garrisonIds") or ()]
        on_gain = [effect for effect in effects if effect.get("eventType") == "SERVER_GAIN"]
        if any(effect.get("effectType") not in ITEM_GRANTS for effect in on_gain):
            return None
        self.track._acquire_chess(cid, "sell" if sale else "choice", st)
        if on_gain:
            self.mark_holdings_dirty("temp")
        return {"id": cid, "handSlot": slot}

    def grant_merge_candidates(self, bond):
        candidates = {}
        for loc in self.track._chess_locs():
            cid = self.gd.base_id_of(loc["piece"].id)
            operator = self.gd.chess(cid) or {}
            if cid in candidates or bond and bond not in (operator.get("bonds") or ()):
                continue
            if sources := self.track.merge_chess_sources(cid):
                candidates[cid] = sources
        return candidates

    def grant_can_merge_on_board(self, bond=None):
        return any(loc["area"] == "board" for sources in self.grant_merge_candidates(bond).values()
                   for loc in sources)

    def read_grant_merge(self, st, read, candidates, remaining, slot, sale):
        from .screen.board_read import inspect_board_positions
        from .screen.hand import read_hand

        hud = (read["round"], read["funds"], read["remaining"])
        observed = {row["screenSlot"]: row for row in read["slots"]}
        for cid, sources in candidates.items():
            elite = self.gd.golden_id_of(cid)
            tiles = {tuple(map(int, loc["key"].split(","))): loc["piece"].dir
                     for loc in sources if loc["area"] == "board"}
            if read["remaining"] != remaining + max(0, len(tiles) - 1):
                continue
            slots = {loc["idx"] for loc in sources if loc["area"] == "hand"}
            if slot >= 0:
                slots.add(slot)
            if missing := slots - observed.keys():
                extra = read_hand(self.tasker, self.reader, sorted(missing), skip_bare=True)
                if (extra["round"], extra["funds"], extra["remaining"], extra["stageId"]) != (*hud, read["stageId"]):
                    return None
                observed.update((row["screenSlot"], row) for row in extra["slots"])
            hand_target = None if tiles else max(slots, default=None)
            if not tiles and hand_target is None:
                continue
            if any(observed[i]["id"] != elite if i == hand_target else observed[i]["status"] != "empty" for i in slots):
                continue
            target = None
            if tiles:
                board = self.board_calibration(read["stageId"])
                visible = inspect_board_positions(self.tasker, self.reader, board, list(tiles), hud)
                matched = [point for point, piece in visible.items() if piece and piece["id"] == elite]
                if len(matched) != 1 or any(piece for point, piece in visible.items() if point not in matched):
                    continue
                target = matched[0]
            equipped = any(loc["piece"].items for loc in sources)
            gained = self.track._acquire_chess(cid, "sell" if sale else "choice", st)
            if target is not None:
                self.track.move(gained.uid, target, tiles[target])
            if equipped:
                self.mark_holdings_dirty("temp")
            return {"id": elite, "handSlot": hand_target, "merged": True, "tile": target}
        return None

    def supply(self):
        entered_at = time.perf_counter()
        if not self.acting():
            return self.wait_change("equipmentSelection")
        s = self.read()
        offers = s.get("equipmentOffers") or []
        if not offers:
            self.soft_fail("supply", "No equipment offer could be identified")
        rnd = s["match"]["round"]
        if rnd is None and self.state.round is not None:
            rnd = self.state.round + 1
        if rnd is None:
            raise Stop("The supply draft covers the round HUD and no previous round is saved")
        self.start_prep_timer(rnd, entered_at)
        self.apply_round_promotions(rnd)
        offer = max(offers, key=lambda card: (
            not (card["kind"] or "").startswith("consume_on_equip"), card["tier"] or 0, -card["idx"],
        ))
        with device_action(self.state, self.save, "supply", ("temp",)):
            receipt = self.flow("select-equipment", slot=offer["idx"], expected_id=offer["id"], expected_round=rnd)
            self.state.round = receipt["round"]
            self.mark_holdings_dirty("temp")
        self.log({"screen": "equipmentSelection", "round": rnd, "decision": "supply draft", "result": receipt})

    # ---------- soft failures ----------
    def _spend_retry(self, key) -> int:
        slot = (self.state.round, key)
        self._retries[slot] = self._retries.get(slot, 0) + 1
        return self._retries[slot]

    def soft_fail(self, key, reason):
        """Verification could not be satisfied: re-read and decide again (bounded), instead of stopping the match."""
        used = self._spend_retry(key)
        if used > RETRY_LIMIT:
            raise Stop(f"{reason} (still failing after {RETRY_LIMIT} re-reads)")
        self._shop_open = self._prep_chain = False
        raise Retry(f"{reason} (re-read {used}/{RETRY_LIMIT})")

    def uncertain_receipt(self, receipt, action, st):
        """The click was verified on screen but bookkeeping disagrees: trust the screen, mark the area for a re-read."""
        self.note_uncertain_action(action, st)
        return {**receipt, "bookkeeping": "uncertain; affected holdings are re-read before the next decision"}

    # ---------- preparation ----------
    def mark_holdings_dirty(self, *areas):
        self.state.dirty_areas = sorted(set(self.state.dirty_areas).union(areas))

    def note_track_gifts(self):
        for _, effect, _ in self.track.unpredicted + self.track.guessed:
            self.mark_holdings_dirty("temp" if effect in ITEM_GRANTS else "hand")

    def chess_gain_areas(self, chess_id):
        areas = {"hand"}
        chess = self.gd.chess(chess_id) or {}
        effects = [self.gd.garrison(gid) or {} for gid in chess.get("garrisonIds") or []]
        if any(e.get("eventType") == "SERVER_GAIN"
               and (e.get("effectKey") or e.get("effectType")) in ITEM_GRANTS for e in effects):
            areas.add("temp")
        if self.track._completes_chess_merge(chess_id):
            for loc in self.track._chess_locs():
                if loc["piece"].id == chess_id:
                    if loc["area"] == "board":
                        areas.add("board")
                    if loc["piece"].items:
                        areas.add("temp")
        return tuple(sorted(areas))

    def note_uncertain_action(self, action, st):
        self.mark_holdings_dirty(*self.action_areas(action, st))

    def action_areas(self, action, st):
        if ACT["BUY"] <= action < ACT["SELL"]:
            slots = st["self"]["shop"].get("slots") or []
            index = action - ACT["BUY"]
            offer = slots[index] if index < len(slots) else None
            if not offer or not offer.get("id"):
                return ()
            if offer["kind"] == "item":
                return ("temp",)
            return self.chess_gain_areas(offer["id"])
        if ACT["SELL"] <= action < ACT["REWARD"]:
            piece, area, _ = self.owned(action - ACT["SELL"])
            if piece:
                return (area, "temp") if piece.get("items") and area != "temp" else (area,)
        return ()

    def tactic_chess_purchase(self, chess_id):
        if chess_id and self.state.tactic_upgrades.get("chess") and not self.gd.is_golden(chess_id):
            return self.gd.golden_id_of(chess_id)
        return None

    def apply_confirmed_gain(self, action, st, chess_id):
        purchased_chess_id = self.tactic_chess_purchase(chess_id) if ACT["BUY"] <= action < ACT["SELL"] else None
        acquired_id = purchased_chess_id or chess_id
        consumed = self.track.merge_chess_sources(acquired_id) if acquired_id else []
        sources = {loc["key"]: loc["piece"].dir for loc in consumed if loc["area"] == "board"}
        hand_slots = [loc["idx"] for loc in consumed if loc["area"] == "hand"]
        before = snapshot_holdings(self.track) if len(sources) > 1 else None
        if not self.track.apply(action, st, after_buy=self.apply_tactic_purchase, purchased_chess_id=purchased_chess_id):
            return False
        if purchased_chess_id:
            self.state.tactic_upgrades["chess"] -= 1
        if before is not None or sources and hand_slots:
            self.state.pending_board_merges.append(
                {"id": self.gd.golden_id_of(chess_id), "sources": sources, "before": before, "handSlots": hand_slots})
        return True

    def apply_tactic_purchase(self, piece):
        remaining = self.state.tactic_upgrades.get(piece.kind, 0)
        if not remaining or self.gd.is_golden(piece.id):
            return
        if piece.kind == "chess":
            upgraded = self.gd.golden_id_of(piece.id)
        else:
            item = self.gd.item(piece.id) or {}
            upgraded = item.get("upgradeChessId") or item.get("goldenId")
            if not self.gd.item(upgraded):
                return
            self.mark_holdings_dirty("temp")
        if upgraded:
            piece.id = upgraded
            self.track._recompute()
            self.state.tactic_upgrades[piece.kind] = remaining - 1

    def reconcile_unmerged_purchase(self, pending, board, tiles, hud, count):
        from .screen.board_read import inspect_board_positions
        from .screen.hand import read_hand

        elite = pending["id"]
        base = self.gd.base_id_of(elite)
        rnd, funds, remaining = hud
        track = copy(self.track)
        if before := pending.get("before"):
            restore_track(track, {"track": before})
            track._uid = max(track._uid, self.track._uid)
        else:
            # Older checkpoints kept the predicted board but no pre-purchase holdings.
            track.board = track.board.copy()
            track.hand = track.hand.copy()
        slot = track._handslot("chess")
        if slot < 0:
            raise RuntimeError(f"No hand slot available to reconcile the acquisition of {base}")
        observed = inspect_board_positions(self.tasker, self.reader, board, tiles, hud)
        identities = {f"{tile[0]},{tile[1]}": (observed.get(tile) or {}).get("id") for tile in tiles}
        if any(cid not in (base, elite) for cid in identities.values()) or elite not in identities.values():
            raise RuntimeError(f"Could not identify both source operators and an existing elite: {identities}")
        hand = read_hand(self.tasker, self.reader, [slot])
        acquired = hand["slots"][0]
        if ((hand["round"], hand["funds"], hand["remaining"], hand["stageId"]) !=
                (rnd, funds, remaining, board["stageId"])
                or acquired["status"] != "occupied" or acquired["id"] not in (base, elite)):
            raise RuntimeError(f"Could not confirm {base} in hand slot {slot} after the purchase")

        for key, cid in identities.items():
            piece = track.board.get(key)
            if piece is not None:
                track.board[key] = replace(piece, id=cid)
            else:
                track.board[key] = track._new("chess", cid, dir=pending["sources"][key])
        if track.deployed_chess_count() != count:
            raise RuntimeError(f"Reconciled deployment count still differs after the acquisition of {base}")
        track.hand[slot] = track._new("chess", acquired["id"], bought=rnd)
        self.track = track
        return {"board": identities, "handSlot": slot, "handId": acquired["id"]}

    def recover_untracked_merge(self, s, deployed, shop_view):
        from .screen.board_read import inspect_board_positions
        from .screen.shop import set_shop_open

        if ("hand" not in self.state.dirty_areas
                or self.track.deployed_chess_count() - deployed != 1):
            return None, shop_view
        match, own = s["match"], s["self"]
        if any(type(own.get(field)) is not int for field in ("funds", "deployCap")):
            return None, shop_view
        pairs = defaultdict(list)
        for key, piece in self.track.board.items():
            if piece.kind == "chess" and not self.gd.is_golden(piece.id):
                pairs[self.gd.base_id_of(piece.id)].append(key)
        candidates = []
        token_owners = {piece.owner for piece in (*self.track.board.values(), *self.track.hand, *self.track.temp)
                        if piece and piece.kind == "token"}
        for base, keys in pairs.items():
            elite = self.gd.golden_id_of(base)
            if len(keys) != 2 or not elite or self.gd.merge_count(base) != 3:
                continue
            if (any(self.track.board[key].items or self.track.board[key].uid in token_owners for key in keys)
                    or self.track._placeable_tokens(elite)):
                continue
            candidates.append((elite, keys))
        if not candidates:
            return None, shop_view
        board = self.board_calibration(match["stageId"])
        hud = (match["round"], own["funds"], own["deployCap"] - deployed)
        outcome = None
        if shop_view is None:
            shop_view = set_shop_open(self.tasker, False)["after"]
        self._shop_open = False
        try:
            for elite, keys in candidates:
                tiles = [tuple(map(int, key.split(","))) for key in keys]
                visible = inspect_board_positions(self.tasker, self.reader, board, tiles, hud)
                if not all(tile in visible for tile in tiles):
                    continue
                occupied = [key for key, tile in zip(keys, tiles) if (visible[tile] or {}).get("id") == elite]
                empty = [key for key, tile in zip(keys, tiles) if visible[tile] is None]
                if len(occupied) == len(empty) == 1:
                    outcome = (elite, occupied[0], empty[0])
                    break
        except RuntimeError:
            pass  # A full holdings scan handles an unreadable tile.
        if outcome is None:
            return None, shop_view
        elite, occupied, empty = outcome
        self.track.board[occupied] = self.track._new("chess", elite, dir=self.track.board[occupied].dir)
        del self.track.board[empty]
        return {"id": elite, "observed": occupied, "cleared": empty}, shop_view

    def verify_board_merges(self, s):
        from .screen.board_read import find_board_piece, inspect_board_positions
        from .screen.shop import set_shop_open

        own, match = s["self"], s["match"]
        fields = (match["round"], own["funds"], own["deployCap"], own["deployCount"])
        if any(type(value) is not int for value in fields):
            raise RuntimeError("Preparation HUD could not anchor a merged board operator")
        rnd, funds, cap, count = fields
        pending_merges = self.state.pending_board_merges
        if (not self.state.dirty_areas and count == self.track.deployed_chess_count()
                and all(len(merge["sources"]) == 1 and all(
                    key in self.track.board and self.track.board[key].id == merge["id"]
                    for key in merge["sources"]
                ) for merge in pending_merges)):
            ids = [merge["id"] for merge in pending_merges]
            pending_merges.clear()
            self.save()
            self.log({"screen": "preparation", "round": rnd, "decision": "board merge",
                      "result": {"ids": ids, "source": "acquisition receipt", "deployCount": count}})
            return None
        board = self.board_calibration(match["stageId"])
        close_started = time.perf_counter()
        shop_view = set_shop_open(self.tasker, False)["after"]
        close_shop_ms = round((time.perf_counter() - close_started) * 1000)
        self._shop_open = False
        for pending in self.state.pending_board_merges[:]:
            check_started = time.perf_counter()
            sources, chess_id = pending["sources"], pending["id"]
            predicted = [key for key in sources if key in self.track.board and self.track.board[key].id == chess_id]
            if len(predicted) != 1 or any(key in self.track.board for key in sources if key != predicted[0]):
                raise RuntimeError(f"Cannot isolate the predicted merge of {chess_id}")
            old_key = predicted[0]
            keys = [old_key, *(key for key in sources if key != old_key)]
            tiles = [tuple(map(int, key.split(","))) for key in keys]
            hud = (rnd, funds, cap - count)
            tracked_count = self.track.deployed_chess_count()
            if (len(sources) > 1 and count == tracked_count + len(sources) - 1
                    and len(self.state.pending_board_merges) == 1):
                result = self.reconcile_unmerged_purchase(pending, board, tiles, hud, count)
                self.state.pending_board_merges.remove(pending)
                self.state.tracked_deploy_count_round = None
                self.save()
                self.log({"screen": "preparation", "round": rnd, "decision": "board merge reconciled",
                          "result": result})
                continue
            if count != tracked_count:
                raise RuntimeError(f"Deployment count {count} cannot be reconciled with the pending merge of {chess_id}")
            if hand_slots := pending.get("handSlots"):
                visible = inspect_board_positions(self.tasker, self.reader, board, tiles, hud, merged_id=chess_id)
                tile = next((point for point in tiles if (visible.get(point) or {}).get("id") == chess_id), None)
                if tile is None:
                    self.mark_holdings_dirty("hand", "board", "temp")
                    self.state.pending_board_merges.remove(pending)
                    self.save()
                    self.log({"screen": "preparation", "round": rnd, "decision": "board merge needs holdings refresh",
                              "result": {"id": chess_id, "handSlots": hand_slots}})
                    continue
            else:
                tile = find_board_piece(self.tasker, self.reader, board, tiles, chess_id, hud)
            check_ms = round((time.perf_counter() - check_started) * 1000)
            key = f"{tile[0]},{tile[1]}"
            piece = self.track.board[old_key]
            if key != old_key:
                self.track.move(piece.uid, tile, sources[key])
            self.state.pending_board_merges.remove(pending)
            self.save()
            self.log({"screen": "preparation", "round": rnd, "decision": "board merge",
                      "result": {"id": chess_id, "predicted": old_key, "observed": key,
                                 "closeShopMs": close_shop_ms, "checkMs": check_ms}})
        return shop_view

    def board_ledger(self, rnd):
        layout = {tuple(map(int, tile.split(","))): (self.name(piece.id), piece.dir)
                  for tile, piece in self.track.board.items()}
        step = self.state.layout_step
        if step and step["round"] == rnd and step["target"] is not None:
            layout.setdefault(tuple(step["target"]), (self.name(step["id"]), None))
        return layout

    def apply_round_promotions(self, rnd):
        if type(rnd) is not int:
            return
        promotions = self.track.apply_due_promotions(rnd)
        if promotions:
            self.save()
            self.log({"screen": "preparation", "round": rnd, "decision": "Doctor Projection", "result": promotions})

    def refresh_holdings(self, s, board, *, shop_view=None):
        """Carry the ledger into prep and read only areas affected by unknown changes."""
        from .screen.holdings import reconcile_holdings, scan_holdings

        rnd = s["match"]["round"]
        funds = s["self"]["funds"]
        shop = s["self"]["shop"]
        if (shop_view is None and self._shop_open and type(funds) is int
                and (shop.get("slots") or shop.get("rewardPending"))):
            shop_view = {"round": rnd, "funds": funds, "expanded": True}
        previous = self.state.holdings_round or self.state.preview_round
        deployed = s["self"].get("deployCount")
        if self._fresh_opening and rnd == 1 and deployed == 0 and previous is None:
            # Start from the empty ledger and let the normal grant rules select any areas to read.
            previous = 0
        plan, grants = prep_read_details(self.track, self.state.band_id, rnd, previous, deployed,
                                        force=self.force_holdings_scan)
        if (grants == 1 and not self.state.dirty_areas and not self.initial_holding_ids
                and plan == {"hand": "operator grant at prep start", "temp": "a merge could return equipped items",
                             "board": "fielded operator could merge"}):
            from .screen.shop import set_shop_open

            original_view = set_shop_open(self.tasker, False)
            try:
                gain = self.read_direct_hand_gain(s, shop_view=original_view["after"])
                if gain is not None:
                    self.track.replenish_summons()
                    self.state.holdings_round = previous = rnd
                    self.save()
                    plan.clear()
                    self.log({"screen": "preparation", "round": rnd, "decision": "prep operator grant", "result": gain})
            finally:
                shop_view = original_view["after"]
                if original_view["before"]["expanded"]:
                    shop_view = set_shop_open(self.tasker, True)["after"]
                self._shop_open = shop_view["expanded"]
        for area in self.state.dirty_areas:
            plan[area] = "uncertain change in this area"
        for slot in self.initial_holding_ids:
            area = slot.partition(":")[0]
            if area in AREAS:
                plan.setdefault(area, "verify supplied holding ID")
        if set(plan) == set(AREAS) and not self.force_holdings_scan:
            reasons = ", ".join(f"{area}={plan[area]}" for area in AREAS)
            raise Stop(f"Round {rnd}: automatic full holdings scan blocked ({reasons})")
        if previous == rnd - 1 and "board" not in plan:
            self.track.replenish_summons()
        scan_ms = 0
        rack_slots = None
        if plan:
            scheduled = None
            if plan.get("temp") == "scheduled fixed equipment":
                scheduled = scheduled_rack_slot(self.track, self.state.band_id, rnd)
                if scheduled is not None:
                    rack_slots = [scheduled[0]]
            discover_board = self.force_holdings_scan or self.state.holdings_round is None
            layout = self.board_ledger(rnd) if "board" in plan else None
            known_summons = tuple(i for i, p in enumerate(self.track.hand) if p and p.kind == "token")
            allow_full = self.force_holdings_scan
            self.force_holdings_scan = False  # Consume the explicit request before input, even on failure.
            scan = scan_holdings(self.tasker, self.reader, board, areas=set(plan), rack_slots=rack_slots,
                                 allow_full=allow_full,
                                 known_layout=None if discover_board else layout, known_summons=known_summons,
                                 search_board=tuple(layout) if discover_board and layout is not None else None,
                                 shop_view=shop_view, keep_shop_open=shop_view is not None)
            if view := scan.get("shopView"):
                self._shop_open = view["expanded"]
            if scheduled is not None:
                observed = scan["temp"][0]
                if observed.get("id") != scheduled[1]:
                    self.mark_holdings_dirty("temp")
                    rack_slots = None
                    plan["temp"] = "fixed equipment did not match predicted slot"
                    rack = scan_holdings(self.tasker, self.reader, board, areas={"temp"}, shop_view=view)
                    if (rack["round"], rack["funds"]) != (scan["round"], scan["funds"]):
                        self.soft_fail("holdings", "preparation round or funds changed during rack refresh")
                    scan.update(temp=rack["temp"], rackSlots=None, totalMs=scan["totalMs"] + rack["totalMs"])
            if (scan["round"], scan["funds"]) != (rnd, s["self"]["funds"]):
                self.soft_fail("holdings", "preparation round or funds changed during holdings refresh")
            rec = reconcile_holdings(self.track, scan, deploy_cap=s["self"]["deployCap"],
                                     confirmed_ids=self.initial_holding_ids)
            if rec["issues"]:
                self.log({"screen": "preparation", "round": rnd, "decision": "calibration", "result": rec})
                self.soft_fail("reconcile", f"holdings did not reconcile: {rec['issues']}")
            if "board" in plan:
                self.state.layout_step = None
            scan_ms += scan["totalMs"]
        self.initial_holding_ids.clear()
        self.force_holdings_scan = False
        self.state.dirty_areas.clear()
        self.state.holdings_round = rnd
        self._fresh_opening = False
        self.track.guessed.clear()
        self.track.unpredicted.clear()
        return {"scanMs": scan_ms, "boardSource": "screen" if "board" in plan else "track",
                "facingSource": scan["facingSource"] if "board" in plan else "track", "reads": plan,
                **({"rackSlots": rack_slots} if rack_slots is not None else {})}

    def prep_start(self, s, *, shop_view=None):
        """Refresh holdings, run prep-start rules and determine the legacy focus."""
        start = time.perf_counter()
        rnd = s["match"]["round"]
        board = self.board_calibration(s["match"]["stageId"])
        holdings = self.refresh_holdings(s, board, shop_view=shop_view)
        self.state.actions, self.state.freezes, self.state.sold_bases = 0, 0, []
        self.state.blocked_board_sales.clear()
        self.state.blocked_hand_sales.clear()
        self.state.start_uids = sorted(self._uids())
        self.save()
        preview_start = time.perf_counter()
        self.preview(s)
        preview_ms = round((time.perf_counter() - preview_start) * 1000)
        st = self.screen_state(s)
        cmd = self.rules.command_start(st)
        if cmd and "effectId" in cmd:
            raise Unsupported(f"prep-start command {cmd['effectId']} (active command executor not wired)")
        if self.acting() and not self.beta and not any(s["self"]["shop"].get(key) for key in ("rewardOffer", "rewardPending")):
            for operation in self.rules.pager(st):
                carrier = self.track._loc_by_uid(operation["carrier"])
                if carrier and carrier["area"] == "board":
                    self.apply_equipment({"item": operation["item"], "target": operation["carrier"]}, board, rnd)
                    self.finish_reward(self.read())
                    st = self.screen_state(self.read())
        self.state.bot_self = self.sc.request("selfPlan", st)["botSelf"]
        self.state.prep_round = rnd
        self.log({"screen": "preparation", "round": rnd, "decision": "prep start",
                  "result": {**holdings, "previewMs": preview_ms, "prepMs": round((time.perf_counter() - start) * 1000),
                             "botSelf": self.state.bot_self}})
        self.save()

    def recover_preparation_layout(self, s):
        from .layout_recovery import recover_layout_batch, recover_layout_step

        step, baseline = self.state.layout_step, self.state.layout_before
        rnd, stage = s["match"]["round"], s["match"]["stageId"]
        count = s["self"].get("deployCount")
        board = self.board_calibration(stage)
        pending = step if step and "uid" in step else None
        scope = pending or baseline or step
        if scope.get("stageId") == stage and type(rnd) is int and (
            type(scope.get("round")) is int and scope["round"] < rnd
            or self.force_holdings_scan and getattr(self.a, "rescan_holdings", False)
        ):
            self.state.layout_step = self.state.layout_before = None
            self.state.prep_round = self.state.holdings_round = None
            self.state.tracked_deploy_count_round = None
            self.mark_holdings_dirty("hand", "temp", "board")
            self.save()
            self.log({"screen": "preparation", "round": rnd, "decision": "layout superseded",
                      "result": {"savedRound": scope["round"], "stageId": stage}})
            return
        if baseline is not None and ("board" in self.state.dirty_areas
                                     or count != self.track.deployed_chess_count()):
            result = recover_layout_batch(self.tasker, self.reader, board, self.track, baseline, s, pending)
            decision = "layout recovery"
        elif pending:
            result = recover_layout_step(self.tasker, self.reader, board, self.track, pending, s, baseline)
            decision = "layout step recovery"
        else:
            result = None
        self.state.layout_step = self.state.layout_before = None
        self.save()
        if result is not None:
            self.log({"screen": "preparation", "round": rnd, "decision": decision, "result": result})

    def start_prep_timer(self, rnd, entered_at):
        key = (self.state.game, rnd)
        if type(rnd) is int and (self._prep_timer is None or self._prep_timer[0] != key):
            self._prep_timer = (key, entered_at)

    def refresh_dirty_holdings(self, s, *, shop_view=None):
        rnd = s["match"]["round"]
        holdings = self.refresh_holdings(s, self.board_calibration(s["match"]["stageId"]), shop_view=shop_view)
        self.log({"screen": "preparation", "round": rnd, "decision": "holdings refresh", "result": holdings})
        self.save()

    def prep(self):
        entered_at = time.perf_counter()
        if not self.can_inspect_panels():
            raise Stop("Full preparation input requires opening the holdings and enemy panels")
        from .screen.shop import set_shop_open
        chained, self._prep_chain = self._prep_chain, False
        followup, self._next_prep_read = self._next_prep_read, None
        sale_view, self._sale_shop_view = self._sale_shop_view, None
        shop_view = None
        if (chained and sale_view and not self.state.pending_board_merges
                and {"hand", "board"}.intersection(self.state.dirty_areas)):
            closed = self.read()
            own = closed["self"]
            if (own.get("canReady") and not own["shop"].get("slots")
                    and own.get("deployCount") == self.track.deployed_chess_count()
                    and (closed["match"]["round"], own["funds"]) == (sale_view["round"], sale_view["funds"])):
                self.refresh_dirty_holdings(closed, shop_view=sale_view)
        if not self._shop_open:
            if (self.acting() and self.state.round is not None and "temp" in self.state.dirty_areas
                    and {"board", "hand"}.intersection(self.state.dirty_areas)):
                from .screen.equip_choice import cancel_equipment_replacement
                if cancel_equipment_replacement(self.tasker, self.state.round):
                    self.log({"screen": "preparation", "round": self.state.round,
                              "decision": "equipment replacement cancelled on recovery"})
            shop_view = set_shop_open(self.tasker, True)
            self._shop_open = True
        reuse = chained and followup and (
            shop_view is None or sale_view and (shop_view["after"]["round"], shop_view["after"]["funds"])
            == (sale_view["round"], sale_view["funds"])
        )
        s = self.read_preparation(followup) if reuse else self.read()
        rnd = s["match"]["round"]
        self.start_prep_timer(rnd, entered_at)
        if chained and (rnd is None or rnd != self.state.round or s["self"].get("funds") is None):
            self._shop_open = False  # not provably the same expanded preparation: observe again, no input sent
            return
        if shop_view is not None and rnd != shop_view["after"]["round"]:
            self.soft_fail("round", "the preparation round changed while opening the shop")
        self.state.round = rnd
        self.use_mode(s["config"].get("modeId"))
        self.verify_refreshed_shop(s)
        if s["self"]["shop"].get("levelPreview"):
            if not self.acting() or not self.state.shop_level_uncertain:
                self.soft_fail("shop-level", "A shop upgrade preview is open without a saved upgrade to recover")
            self.reader.shop_level_hint = self.state.shop_level
            with device_action(self.state, self.save, "level"):
                result = self.execute_action(ACT["LEVEL"], s)
            self.log({"screen": "prep", "round": rnd, "decision": "shop level recovery", "result": result})
            return
        self.apply_round_promotions(rnd)
        if self.state.layout_step or self.state.layout_before:
            self.recover_preparation_layout(s)
        if self.state.pending_equipment_reward and self.acting():
            self.finish_reward(s)
            s = self.read()
        if s["self"]["shop"].get("rewardOffer") or s["self"]["shop"].get("rewardPending"):
            receipt = self.finish_reward(s)
            if (receipt and receipt.get("rewardClaimed") and self._shop_open and self.state.pending_board_merges
                    and (receipt["round"], receipt["fundsAfter"]) == (rnd, s["self"]["funds"])):
                self._prep_chain = True  # The merge needs a fresh deployment count from the expanded shop.
            elif (receipt and receipt.get("rewardClaimed") and self._shop_open and self.gd.mode
                    and not (self.state.dirty_areas or self.state.pending_board_merges or self.force_holdings_scan)
                    and (receipt["round"], receipt["fundsAfter"]) == (rnd, s["self"]["funds"])
                    and s["self"]["deployCount"] == self.track.deployed_chess_count()):
                self._next_prep_read = (s, True)
                self._prep_chain = True
            if not self.acting() and not self.a.once:
                return self.wait_change("preparation", rnd)
            return
        collapsed = self.verify_board_merges(s) if self.state.pending_board_merges else None
        deployed = s["self"].get("deployCount")
        tracked = self.track.deployed_chess_count()
        if self.state.prep_round == rnd and "board" not in self.state.dirty_areas and type(deployed) is int and deployed != tracked:
            merge, collapsed = self.recover_untracked_merge(s, deployed, collapsed)
            if merge is None:
                self.mark_holdings_dirty("board", "hand", "temp")
            self.save()
            self.log({"screen": "preparation", "round": rnd, "decision": "deployment count recovery",
                      "result": {"observed": deployed, "tracked": tracked, "merge": merge}})
        if rnd in (self.gd.boss_round, self.gd.hidden_round):
            stage = s["match"]["stageId"]
            calibration = self.leader_calibration(stage)
            if not calibration or not calibration["views"].get("drag"):
                raise Stop(f"Round {rnd}: missing leader drag calibration for {stage}")
        if self.state.lp0 is None:
            self.state.band_id = self.state.band_id or self.command_band()
            self.state.lp0 = self.gd.start_lp(self.state.band_id)
        if self.state.prep_round != rnd:
            self.prep_start(s, shop_view=collapsed)
            s = self.read()
            if s["match"]["round"] != rnd:
                self.soft_fail("round", "the preparation round changed before the policy decision")
            shop = s["self"]["shop"]
            if not (s["self"].get("canReady") and (shop.get("slots") or shop.get("levelPreview"))):
                set_shop_open(self.tasker, True)
                s = self.read()
                if s["match"]["round"] != rnd:
                    self.soft_fail("round", "the preparation round changed while reopening the shop")
            self._shop_open = True
        elif self.force_holdings_scan or self.initial_holding_ids or self.state.dirty_areas:
            self.refresh_dirty_holdings(s, shop_view=collapsed)
        if collapsed and not self._shop_open:
            reopened = set_shop_open(self.tasker, True)["after"]
            if (reopened["round"], reopened["funds"]) != (rnd, s["self"]["funds"]):
                self.soft_fail("round", "preparation changed while reopening the shop")
            self._shop_open = True
        if self.acting() and not self.beta and self.equip_income_dolls(s):
            if self.state.dirty_areas:
                return
            s = self.read()
        st = self.screen_state(s, preparation=True)
        a, row = self.decide(st, "prep")
        if self.beta and a >= self.policy.spec["act"]["UPPER_EQUIP"]:
            return self.upper_equipment(a, st, row)
        if not self.acting():
            self.log({**row, "result": "observe: not executed"})
            if self.a.once:
                return
            return self.wait_change("preparation", rnd)
        if a == ACT["END"]:
            if self.mode == "confirm":
                input(f"round {rnd}: END flow next (layout, equipment, temp, ready). Enter to continue, Ctrl+C to stop: ")
            return self.end_flow(st, row)
        try:
            with device_action(self.state, self.save, action_name(a), self.action_areas(a, st)):
                receipt = self.execute_action(a, st, refresh_observation=s) if a == ACT["REFRESH"] else self.execute_action(a, st)
                self.note_track_gifts()
                self.state.actions += 1
                if a == ACT["FREEZE"]:
                    self.state.freezes += 1
        except SaleNotSent as error:
            self.log({**row, "error": str(error)})
            return
        refreshed = receipt.pop("shopObservation", None)
        self.log({**row, "result": receipt})
        self._next_prep_read = self.preparation_followup(s, a, receipt, refreshed=refreshed)
        if ACT["SELL"] <= a < ACT["REWARD"]:
            self._sale_shop_view = {**receipt["after"], "expanded": False}
        self._prep_chain = True

    def upper_equipment(self, action, st, row):
        starts = self.policy.spec["act"]
        owned = self.enc.owned(st["self"])
        source = owned[action - starts["UPPER_EQUIP"]]
        uid = source["uid"]
        rnd = st["match"]["round"]
        self.log({**row, "itemUid": uid, "result": "selected"})
        actions = self.state.actions
        self.state.actions += 1
        try:
            if self.acting():
                fresh = self.read()
                shop = fresh["self"]["shop"]
                if (fresh["match"]["round"] != rnd or self.state.dirty_areas
                        or shop.get("rewardOffer") or shop.get("rewardPending")
                        or fresh["self"].get("deployCount") != st["self"].get("deployCount")):
                    self.log({"screen": "target", "round": rnd, "itemUid": uid, "result": "selection expired"})
                    return
                st = self.screen_state(fresh, preparation=True)
            target_action, target_row = self.decide(st, "target", selected_uid=uid)
            self.state.actions += 1
            if target_action == starts["END"]:
                self.log({**target_row, "result": "cancelled"})
                if not self.acting() and not self.a.once:
                    return self.wait_change("preparation", rnd)
                return
            target = self.enc.owned(st["self"])[target_action - starts["UPPER_TARGET"]]
            if not self.acting():
                self.log({**target_row, "targetUid": target["uid"], "result": "observe: not executed"})
                if not self.a.once:
                    return self.wait_change("preparation", rnd)
                return
            if self.mode == "confirm":
                input(f"round {rnd}: equip {self.name(source['id'])} on {self.name(target['id'])}. Enter to continue, Ctrl+C to stop: ")
            current_source = self.track._loc_by_uid(uid)
            current_target = self.track._loc_by_uid(target["uid"])
            if (not current_source or not current_target or current_source["piece"].id != source["id"]
                    or current_target["piece"].id != target["id"] or len(current_target["piece"].items) >= 2):
                self.log({**target_row, "targetUid": target["uid"], "result": "holdings changed"})
                return
            board = self.board_calibration(st["match"]["stageId"])
            receipt = self.apply_equipment({"item": uid, "target": target["uid"]}, board, rnd)
            self.log({**target_row, "targetUid": target["uid"], "result": receipt})
        finally:
            if self.acting():
                self.save()
            else:
                self.state.actions = actions

    def preparation_followup(self, s, action, receipt, *, refreshed=None):
        """Carry a verified observation across consecutive actions in the same preparation."""
        if (self.state.dirty_areas or self.state.pending_board_merges
                or self.state.pending_equipment_reward or self.force_holdings_scan):
            return None
        own = s["self"]
        shop = own["shop"]
        slots = shop.get("slots")
        if not slots or shop.get("rewardPending") or shop.get("rewardOffer"):
            return None
        rnd = s["match"]["round"]
        if ACT["SELL"] <= action < ACT["SELL"] + HAND and "handSlot" in receipt and not receipt.get("handGrant"):
            before, after = receipt["before"], receipt["after"]
            if ((before["round"], before["funds"], after["round"]) == (rnd, own["funds"], rnd)
                    and own["deployCount"] == self.track.deployed_chess_count()):
                return {**s, "self": {**own, "funds": after["funds"]}}, False
        if not self._shop_open:
            return None
        if action == ACT["REFRESH"]:
            if receipt.get("clicked") and receipt["after"]["round"] == rnd and self.gd.mode:
                return (refreshed, False) if refreshed is not None else (s, True)
            return None
        if action == ACT["FREEZE"]:
            after = receipt["after"]
            if after["round"] != rnd or after["funds"] != own["funds"]:
                return None
            return {**s, "self": {**own, "shop": {**shop, "frozen": after["frozen"]}}}, False
        if not ACT["BUY"] <= action < ACT["SELL"] or receipt.get("sold") is not True:
            return None
        index = action - ACT["BUY"]
        card = slots[index]
        if (not card or receipt["round"] != rnd or receipt["shopLevel"] != shop["level"]
                or receipt["fundsBefore"] != own["funds"] or receipt.get("rewardOpened")
                or own["deployCount"] != self.track.deployed_chess_count()
                or (receipt["kind"], receipt["id"]) != (card["kind"], card["id"])):
            return None
        if card["kind"] == "chess":
            chess = self.gd.chess(card["id"]) or {}
            if any((self.gd.garrison(gid) or {}).get("eventType") == "SERVER_GAIN"
                   for gid in chess.get("garrisonIds") or ()):
                return None
        elif card["kind"] != "item" or not self.gd.item(card["id"]):
            return None
        from .screen.read import unread_fields

        sold = {"kind": card["kind"], "id": None, "price": None, "sold": True, "frozen": None}
        slots = slots.copy()
        slots[index] = sold
        prefix = f"self.shop.slots[{index}]"
        unread = {name for name in s["unread"] if not name.startswith(prefix)}
        unread.update(unread_fields(sold, prefix))
        return {**s, "unread": sorted(unread),
                "self": {**own, "funds": receipt["fundsAfter"], "shop": {**shop, "slots": slots}}}, False

    def read_preparation(self, followup):
        previous, refreshed = followup
        if not refreshed:
            return previous
        from .screen.read import read_screen

        try:
            return read_screen(self.tasker, self.reader, shop_update=(previous, self.gd.mode))
        except RuntimeError:
            return self.read()

    def verify_refreshed_shop(self, s):
        if self._refreshed_shop is None:
            return
        rnd = s["match"]["round"]
        game, refreshed_round, funds = self._refreshed_shop
        if (game, refreshed_round) == (self.state.game, rnd):
            own = s["self"]
            if own.get("funds") != funds:
                self.soft_fail("refresh-slots", f"Shop balance after refresh reads {own.get('funds')}, expected {funds}")
            slots = own["shop"]["slots"]
            if not any(card is not None for card in slots or []):
                self.soft_fail("refresh-slots", "Shop slots could not be read after refresh")
            sold = [i for i, card in enumerate(slots, 1) if card is not None and card["sold"]]
            if sold:
                self.soft_fail("refresh-slots", f"Shop still shows sold slots after refresh: {sold}")
        self._retries.pop((rnd, "refresh-slots"), None)
        self._refreshed_shop = None

    def command_band(self):
        from .screen.command import inspect_command
        c = inspect_command(self.tasker, self.catalog_dir)
        if not c.get("bandId"):
            raise Stop("band not known and not readable from the command panel")
        return c["bandId"]

    def owned(self, i):
        """Owned row i in the encoder's order (hand 0-9, temp 10-14, board in reading order)."""
        t = self.track.to_screen()["self"]
        rows = (t["hand"] + [None] * HAND)[:HAND] + (t["temp"] + [None] * TEMP)[:TEMP] + t["board"]
        return rows[i] if i < len(rows) else None, ("hand" if i < HAND else "temp" if i < HAND + TEMP else "board"), i

    def name(self, pid):
        rec = self.gd.chess(pid) or self.gd.item(pid) or self.gd.token(pid) or {}
        return rec.get("name") or pid

    def sell_owned(self, p, area, index, stage_id, round_number):
        if area == "hand":
            from .screen.hand_sale import sell_hand
            self._shop_open = False
            return sell_hand(self.tasker, self.slots, index, self.name(p["id"]),
                             expected_round=round_number, by_balance=True)
        if area == "board":
            from .screen.sell import sell_board
            self._shop_open = False
            return sell_board(self.tasker, self.slots, self.board_calibration(stage_id), self.name(p["id"]),
                              p["row"], p["col"], expected_round=round_number, stage_confirmed=True, by_balance=True)
        raise Unsupported(f"operator {p['uid']} has no verified sale position")

    def resolve_visible(self, operations, round_number, stage_id):
        from .screen.equip import destroy_item

        receipts = []
        for operation, uid, *args in operations:
            loc = self.track._loc_by_uid(uid)
            if operation == "move":
                area, idx = args
                if loc is None or loc["area"] != area or loc.get("idx") != idx:
                    raise Unsupported(f"automatic overflow refill for UID {uid} did not reconcile")
                continue
            if loc is None:
                raise Unsupported(f"{operation} for UID {uid} requires a visible source")
            index = loc.get("idx")
            if operation == "destroy" and loc["area"] == "temp" and loc["piece"].kind == "item":
                replacement = next((p.id for p in self.track.temp[TEMP:] if p and p.kind == "item"), None)
                with device_action(self.state, self.save, "destroy", ("temp",)):
                    receipt = destroy_item(self.tasker, self.reader, index, self.name(loc["piece"].id),
                                           expected_round=round_number, replacement_id=replacement)
                    self.track.destroy(uid)
            elif operation == "sell" and loc["piece"].kind == "chess":
                if loc["area"] == "board":
                    board_index, p = next((i, p) for i, p in enumerate(self.track.to_screen()["self"]["board"])
                                          if p["uid"] == uid)
                    index = HAND + TEMP + board_index
                elif loc["area"] == "hand":
                    p = self.track.to_screen()["self"]["hand"][index]
                else:
                    raise Unsupported(f"sale for UID {uid} requires hand or board")
                area = loc["area"]
                with device_action(self.state, self.save, "sell", (area, "temp") if p.get("items") else (area,)):
                    receipt = self.sell_owned(p, area, index, stage_id, round_number)
                    if not self.track._sell(index):
                        raise Stop(f"sale completed but bookkeeping rejected UID {uid}")
                    if p.get("items"):
                        self.mark_holdings_dirty("temp")
                    if area == "board":
                        self.state.tracked_deploy_count_round = round_number
            else:
                raise Unsupported(f"unsupported visible overflow action {operation} for UID {uid}")
            receipts.append({"op": operation, "uid": uid, "receipt": receipt})
            if self.state.dirty_areas:
                break
        return receipts

    def execute_action(self, a, st, *, refresh_observation=None):
        from .screen import shop
        sh = st["self"]["shop"]
        rnd = st["match"]["round"]
        if ACT["BUY"] <= a < ACT["SELL"]:
            i = a - ACT["BUY"]
            slots = sh.get("slots") or []
            sl = slots[i] if i < len(slots) else None
            if not sl or not sl.get("id") or type(sl.get("price")) is not int:
                raise Stop(f"buy slot {i} does not have a verified ID and price")
            item = (self.gd.item(sl["id"]) or {}) if sl.get("kind") == "item" else {}
            consume_equip = (item.get("kind") or "").startswith("consume_on_equip")
            # These items take effect when equipped. A plain purchase just fills a known rack slot.
            predictable_rack_slot = (consume_equip and not self.state.tactic_upgrades.get("item")
                                     and self.track._handslot("item") >= 0
                                     and not any(self.track.temp[TEMP:])
                                     and not self.track._completes_item_merge(sl["id"])
                                     and self.track._item_fusion_partner(sl["id"]) is None)
            merge = (sl.get("kind") == "chess" and not self.tactic_chess_purchase(sl["id"])
                     and self.track._completes_chess_merge(sl["id"]))
            r = shop.buy_slot(self.tasker, self.reader, i, expected_id=sl.get("id"), expected_price=sl.get("price"),
                              expected_round=rnd, merge=merge)
            if not self.apply_confirmed_gain(a, st, sl["id"] if sl["kind"] == "chess" else None):
                r = self.uncertain_receipt(r, a, st)
            if consume_equip and not predictable_rack_slot:
                self.mark_holdings_dirty("temp")
            if self.hud is not None:
                self.hud.confirmed(a)
            return r
        if ACT["SELL"] <= a < ACT["REWARD"]:
            p, area, i = self.owned(a - ACT["SELL"])
            if not p or p["kind"] != "chess":
                raise Stop(f"sell row {a - ACT['SELL']} is not an operator in the bookkeeping")
            try:
                r = self.sell_owned(p, area, i, st["match"]["stageId"], rnd)
            except SaleNotSent:
                if area == "board":
                    self.state.blocked_board_sales.append([p["uid"], p["row"], p["col"]])
                elif area == "hand":
                    self.state.blocked_hand_sales.append([p["uid"], i])
                raise
            self.state.sold_bases.append(self.gd.base_id_of(p["id"]))
            if not self.track.apply(a, st):
                r = self.uncertain_receipt(r, a, st)
            elif (event := ("sell", "SERVER_MOST_BOND", p["id"])) in self.track.unpredicted:
                if grant := self.read_direct_hand_gain(st, sale=r):
                    self.track.unpredicted.remove(event)
                    r["handGrant"] = grant
                else:
                    if self.grant_can_merge_on_board():
                        self.mark_holdings_dirty("board", "temp")
                    self.state.tracked_deploy_count_round = None
            if p.get("items"):
                self.mark_holdings_dirty("temp")
            if area == "board" and not self.track.unpredicted:
                self.state.tracked_deploy_count_round = rnd
            return r
        if a in (ACT["REFRESH"], ACT["LEVEL"], ACT["FREEZE"]):
            followup = (refresh_observation, self.gd.mode) if refresh_observation is not None and self.gd.mode else None
            r = shop.change_shop(self.tasker, self.reader, {ACT["REFRESH"]: "refresh", ACT["LEVEL"]: "level", ACT["FREEZE"]: "freeze"}[a],
                                 frozen=True if a == ACT["FREEZE"] else None, refresh_observation=followup)
            self.track.apply(a, st)
            if a == ACT["LEVEL"] and r["clicked"]:
                self.state.shop_level = self.reader.shop_level_hint = r["after"]["level"]
                self.state.shop_level_uncertain = False
                self.state.shop_level_round = r["after"]["round"]  # verified receipt: level + 1 in this round
            if a == ACT["REFRESH"] and r["clicked"]:
                self._refreshed_shop = (self.state.game, rnd, r["after"]["funds"])
                if r["before"]["funds"] == r["after"]["funds"]:
                    self.state.tactic_free_refreshes = max(self.state.tactic_free_refreshes - 1, 0)
                if self.hud is not None:
                    self.hud.confirmed(a)
            return r
        if ACT["REWARD"] <= a < ACT["PERSONAL"]:
            raise Unsupported("reward pick (read / select chain not wired)")
        if ACT["PERSONAL"] <= a < ACT["CARD"]:
            raise Unsupported("personal choice (read / select chain not wired)")
        raise Stop(f"unexpected prep action {action_name(a)}")

    def equip_income_dolls(self, s):
        """Equip verified economy dolls before the next policy decision."""
        items = [p for p in self.track.temp[:TEMP] if p and p.kind == "item"
                 and self.rules.effect_key(p.id) in INCOME_DOLL_EFFECTS]
        if not items:
            return False
        carrier = next((p for p in (*self.track.board.values(), *self.track.hand)
                        if p and p.kind == "chess" and len(p.items) < 2), None)
        if carrier is None:
            return False
        rnd = s["match"]["round"]
        board = self.board_calibration(s["match"]["stageId"])
        for item in items:
            receipt = self.apply_equipment({"item": item.uid, "target": carrier.uid}, board, rnd)
            self.log({"screen": "prep", "round": rnd, "decision": "equip income doll", "result": receipt})
            if self.state.dirty_areas:
                break
        return True

    def apply_equipment(self, operation, board, rnd):
        from .screen.equip import equipment_funds_match, equip_to_board, equip_to_hand, verify_equipment_receipt
        from .screen.equip_choice import choose_equipment_dialog

        item_uid, target_uid = operation["item"], operation["target"]
        source, target = self.track._loc_by_uid(item_uid), self.track._loc_by_uid(target_uid)
        if (source is None or source["area"] != "temp" or source["idx"] >= TEMP
                or target is None or target["area"] not in {"board", "hand"}):
            raise Unsupported("equipment requires a visible rack source and operator")
        item, carrier = source["piece"], target["piece"]
        name = self.name(item.id)
        replace = None
        if len(carrier.items) >= 2:
            requested = operation.get("replace")
            replace = next((it for it in carrier.items if it.uid == requested), None) if requested is not None else carrier.items[0]
            if replace is None or sum(self.name(it.id) == self.name(replace.id) for it in carrier.items) != 1:
                raise Unsupported("The equipment to replace is not uniquely identified")
        record = self.gd.item(item.id) or {}
        kind = record.get("kind") or ""
        params = record.get("params") or {}
        execution = equipment_execution(record)
        effect = execution.effect
        projection = effect in PROJECTIONS
        if projection and (carrier.kind != "chess" or self.gd.is_golden(carrier.id)
                           or not self.gd.golden_id_of(carrier.id)):
            raise Unsupported("Doctor Projection requires an operator that can be promoted")
        reward_kind, gain_range, consumes = execution.reward, execution.gain_range, execution.consumes
        if kind.startswith("consume_on_equip") and not execution.supported:
            raise Unsupported(f"equipment effect for {name}")
        if effect == "equip_tier_recr_gift" and (self.gd.chess(carrier.id) or {}).get("chessType") == "DIY":
            raise Unsupported("Beacon cannot be equipped to a custom operator")
        dirty = execution.dirty
        promotion_round = rnd + 1 if effect == PROJECTION_NEXT_ROUND else None
        expected_gain = 0 if (consumes or projection) and not reward_kind and gain_range is None else None
        if gain_range and gain_range[0] == gain_range[1] and gain_range[0] > 0:
            expected_gain, gain_range = gain_range[0], None
        areas = tuple(sorted({"temp", target["area"], *dirty}))
        opens_dialog = bool(reward_kind or replace)
        if reward_kind == "command":
            self.state.command_price_unknown = True
        with device_action(self.state, self.save, "equip", areas):
            if target["area"] == "board":
                row, col = map(int, target["key"].split(","))
                receipt = equip_to_board(self.tasker, self.reader, board, source["idx"], name,
                                         row, col, self.name(carrier.id), expected_round=rnd,
                                         opens_choice=opens_dialog, expected_gain=expected_gain, gain_range=gain_range)
            else:
                receipt = equip_to_hand(self.tasker, self.slots, source["idx"], target["idx"], name,
                                        reader=self.reader, expected_round=rnd, opens_choice=opens_dialog,
                                        expected_gain=expected_gain, gain_range=gain_range)
            if replace:
                choice = choose_equipment_dialog(self.tasker, ("替换装备", "装备替换", "请选择要替换的装备"),
                                                 {self.name(replace.id): replace.id}, rnd,
                                                 replace_on=self.name(carrier.id))
                receipt["replaced"] = replace.id
                if not reward_kind:
                    receipt["after"] = {key: choice[key] for key in ("round", "funds")}
                    if not equipment_funds_match(choice["funds"] - receipt["before"]["funds"], expected_gain, gain_range):
                        raise RuntimeError("Equipment replacement did not produce the expected funds change")
                    verify_equipment_receipt(self.tasker, self.reader, receipt)
                if consumes:
                    carrier.items.remove(replace)
            if reward_kind:
                self.state.pending_equipment_reward = {"item": item_uid, "target": target_uid, "kind": reward_kind,
                                                       "effect": effect, "rackSlot": source["idx"]}
                self.reader.reward_kind_hint = None if reward_kind == "command" else reward_kind
            elif consumes:
                if not self.track.destroy(item_uid):
                    self.mark_holdings_dirty(*(areas if projection else ("temp",)))
                elif effect == PROJECTION_IMMEDIATE:
                    receipt["promotedTo"] = self.track.promote(carrier)
                if effect == "equip_use_deploy":
                    self.state.deploy_cap_floor = self.reader.deploy_cap_floor = max(
                        self.state.deploy_cap_floor, params.get("count", 9))
                self.mark_holdings_dirty(*dirty)
                receipt["consumed"] = True
                receipt["replan"] = effect in EQUIPMENT_MUTATIONS or effect == PROJECTION_IMMEDIATE
            elif not self.track.equip(item_uid, target_uid, replace_uid=replace.uid if replace else None,
                                      promotion_round=promotion_round):
                self.mark_holdings_dirty(*areas)
            elif promotion_round is not None:
                receipt["promotionRound"] = promotion_round
            if (receipt.get("slotAfter") or {}).get("status") == "occupied":
                self.mark_holdings_dirty("temp")
        return {"item": item_uid, "target": target_uid, **receipt}

    def finish_command_reward(self, pending, rnd):
        from .screen.command import command_choice_names, inspect_command
        from .screen.equip_choice import choose_equipment_dialog

        with device_action(self.state, self.save, "command reward", ("temp",)):
            options = command_choice_names(self.catalog_dir)
            receipt = choose_equipment_dialog(self.tasker, ("更换指令", "选择指令", "指令选择"), options, rnd)
            actual = inspect_command(self.tasker, self.catalog_dir)
            if actual["round"] != rnd or actual["effectId"] != receipt["id"]:
                raise RuntimeError("The selected command could not be verified in its details")
            if not self.track.destroy(pending["item"]):
                self.mark_holdings_dirty("temp")
            self.state.pending_equipment_reward = None
        self.log({"screen": "prep", "round": rnd, "decision": "command reward", "result": {**pending, **receipt}})

    def finish_reward(self, s):
        from .screen.holdings import reconcile_holdings, scan_holdings
        from .screen.read import shop_reward_choices
        from .screen.shop import pick_reward

        pending = self.state.pending_equipment_reward
        reward_kind = pending["kind"] if pending else "chess"
        rnd = s["match"]["round"] or self.state.round
        if reward_kind == "command":
            return self.finish_command_reward(pending, rnd)
        def visible_choices(screen, min_cards=3):
            shop = screen["self"]["shop"]
            phase = bool(shop.get("rewardPending"))
            return shop_reward_choices(shop.get("slots") or [], min_cards=1 if phase else min_cards,
                                       kind=reward_kind, reward_phase=phase)

        choices = visible_choices(s)
        if (pending or s["self"]["shop"].get("rewardPending")) and not choices:
            # Reward controls can change before the cards finish sliding into place.
            from .screen.flow import SHOP_CARDS_ROI, wait_stable
            deadline = time.monotonic() + 3
            while not choices and time.monotonic() < deadline:
                # Read only once the card row is still (it slides in after the click); at most up to the 3 s deadline.
                left_ms = max(1, int((deadline - time.monotonic()) * 1000))
                try:
                    wait_stable(self.tasker, SHOP_CARDS_ROI, target=SHOP_CARDS_ROI, timeout_ms=left_ms)
                except RuntimeError:  # the wait node did not run: keep the fixed poll
                    time.sleep(0.15)
                s = self.read()
                current_round = s["match"]["round"]
                if current_round is not None and current_round != rnd:
                    raise Stop("The round changed while waiting for the shop reward")
                if current_round == rnd:
                    choices = visible_choices(s)
            if pending and not choices and s["match"]["round"] == rnd:
                choices = visible_choices(s, min_cards=1)
        if not choices:
            paid = [card for card in s["self"]["shop"].get("slots") or []
                    if card and card.get("id") and (card.get("price") or 0) > 0]
            if (pending and not s["self"]["shop"].get("rewardPending")
                    and s["match"]["round"] == rnd and len(paid) >= 2):
                return self.reconcile_closed_equipment_reward(pending, s)
            raise RuntimeError(f"No {reward_kind} reward was verified in the expanded shop")
        areas = {"hand"} & set(self.state.dirty_areas)
        layout = None
        if (not pending and "board" in self.state.dirty_areas
                and s["self"]["deployCount"] == self.track.deployed_chess_count()):
            areas.add("board")
            layout = self.board_ledger(rnd)
        if not pending and areas:
            board = self.board_calibration(s["match"]["stageId"])
            scan = scan_holdings(self.tasker, self.reader, board, areas=areas, known_layout=layout)
            if (scan["round"], scan["funds"]) != (rnd, s["self"]["funds"]):
                raise Stop("Preparation changed while checking holdings for the reward")
            checked = reconcile_holdings(self.track, scan, deploy_cap=s["self"]["deployCap"])
            if checked["issues"]:
                raise Stop(f"Reward holdings did not reconcile: {checked['issues']}")
            self.state.dirty_areas = [area for area in self.state.dirty_areas if area not in areas]
        st = self.screen_state(s)
        st["self"]["shop"].update(slots=[], rewardOffer={"slots": [offer for _, offer in choices]})
        action, row = self.decide(st, "prep", only=slice(ACT["REWARD"], ACT["PERSONAL"]))
        slot, offer = choices[action - ACT["REWARD"]]
        effect = pending.get("effect") if pending else None
        decision = ("pager reward" if effect == "use_equip_spe_goods_first_bond" else
                    "equipment reward" if pending else "recruitment reward")
        if not self.acting():
            self.log({**row, "decision": decision, "result": "observe: not executed"})
            return
        gain_areas = self.chess_gain_areas(offer["id"]) if reward_kind == "chess" else ("temp",)
        beacon = effect == "equip_tier_recr_gift"
        areas = ("board", "hand", "temp") if beacon else (*gain_areas, "temp") if pending else gain_areas
        with device_action(self.state, self.save, decision, areas):
            receipt = pick_reward(self.tasker, self.reader, slot, expected_id=offer["id"], expected_round=rnd,
                                  kind=reward_kind)
            if pending and not self.track.destroy(pending["item"]):
                self.mark_holdings_dirty("temp")
            if beacon:
                self.track.destroy_chess(pending["target"])
                self.mark_holdings_dirty(*areas)
            elif (not pending and "board" in self.state.dirty_areas
                    or not self.apply_confirmed_gain(action, st, offer["id"] if reward_kind == "chess" else None)):
                self.mark_holdings_dirty(*gain_areas)
            if reward_kind == "item":
                self.mark_holdings_dirty("temp")
            self.state.pending_equipment_reward = None
            self.reader.reward_kind_hint = None
            self.note_track_gifts()
        self.log({**row, "decision": decision, "result": {**(pending or {}), "receipt": receipt}})
        return receipt

    def reconcile_closed_equipment_reward(self, pending, s):
        from .screen.equip import verify_rack_source

        loc = self.track._loc_by_uid(pending["item"])
        if loc is None or loc["area"] != "temp":
            raise RuntimeError("The pending reward item has no known rack slot")
        rnd, funds = s["match"]["round"], s["self"]["funds"]
        receipt = {"itemSlot": pending.get("rackSlot", loc["idx"]), "name": self.name(loc["piece"].id),
                   "after": {"round": rnd, "funds": funds}}
        verify_rack_source(self.tasker, self.reader, receipt)
        self.track.destroy(pending["item"])
        if pending.get("effect") == "equip_tier_recr_gift":
            self.track.destroy_chess(pending["target"])
        areas = ("temp",) if pending["kind"] == "item" else ("board", "hand", "temp")
        self.mark_holdings_dirty(*areas)
        self.state.pending_equipment_reward = None
        self.reader.reward_kind_hint = None
        self.save()
        self.log({"screen": "prep", "round": rnd, "decision": "equipment reward already closed", "result": receipt})

    def boss_clock(self, rnd):
        from .screen.boss_timing import BossTiming

        if rnd not in (self.gd.boss_round, self.gd.hidden_round):
            return None
        data = self.state.boss_timing
        if data is None or data["round"] != rnd:
            data = {"round": rnd, "modeId": self.state.mode_id,
                    "template": self.state.leader_template,
                    "bossId": self.state.hidden_boss_id if rnd == self.gd.hidden_round else self.state.boss_id}
            self.state.boss_timing = data

        def report(phase):
            result = {"phase": phase, **data}
            if phase == "end":
                started, ended = data.get("startedAt"), data["endedAt"]
                zero_at = data.get("zeroAt")
                result["reachedZero"] = True if zero_at is not None else None
                if zero_at is not None:
                    result["secondsAfterZero"] = round(ended - zero_at, 3)
                if started is not None:
                    result["wallSeconds"] = round(ended - started, 3)
                start_timer, end_timer = data.get("startTimer"), data.get("endTimer")
                if end_timer is None and ended - data.get("lastTimerAt", 0) <= 1.5:
                    end_timer = data["lastTimer"]
                    result["endTimerFromPreviousFrame"] = end_timer
                if end_timer is not None and end_timer > 0 and zero_at is None:
                    result["reachedZero"] = False
                    if start_timer is not None:
                        result["countdownSeconds"] = start_timer - end_timer
                        result["killRemaining"] = end_timer if data.get("outcome") == "cleared" else None
                if data.get("endLife") is None and ended - data.get("lastLifeAt", 0) <= 1.5:
                    result["endLifeFromPreviousFrame"] = data["lastLife"]
            self.log({"screen": "battle", "round": rnd, "decision": "boss timing", "result": result})
            self.save()

        return BossTiming(data, report)

    def ready_battle(self, replay_state):
        with device_action(self.state, self.save, "ready"):
            rnd = self.state.round
            timing = self.boss_clock(rnd)
            row = {"screen": "preparation", "round": rnd, "decision": "starting battle"}
            if self._prep_timer is not None and self._prep_timer[0] == (self.state.game, rnd):
                row["result"] = {"activePrepMs": round((time.perf_counter() - self._prep_timer[1]) * 1000)}
            if self.a.save_battle_layout:
                row["battleLayout"] = {
                    "stageId": self.state.stage_id,
                    "board": self.track.to_screen()["self"]["board"],
                }
                if self.state.layout_rng and self.state.layout_rng["round"] == rnd:
                    row["battleLayout"].update({
                        key: self.state.layout_rng[key] for key in ("rngState", "rngStateAfter")
                    })
            self.log(row)
            receipt = self.flow("ready-battle", **({"boss_timing": timing} if timing is not None else {}))
            self.state.prep_round = None
        if self.hud is not None:
            self.hud.phase(self.state.game, rnd, "battle", f"第 {rnd} 回合开战")
        if timing is not None:
            state = self.screen_state(replay_state, include_overflow=True)
            self.log({"screen": "battle", "round": rnd, "decision": "boss replay input", "state": state})
        return receipt

    def plan_end(self, st, receipts):
        """Make room for the sidecar's chosen formation using verified visible operations."""
        from .layout import calibrated_layout_tiles

        match = st["match"]
        stage, rnd = match["stageId"], match["round"]
        options = {}
        if getattr(self.a, "normal_layout", False) and rnd not in (self.gd.boss_round, self.gd.hidden_round):
            calibrated = calibrated_layout_tiles(self.board_calibration(stage))
            options["normalLayout"] = {"calibratedTiles": sorted(calibrated)}
        for _ in range(len(self._uids()) + 1):
            plan = self.sc.request("end", st, **options)
            rng = {key: plan[key] for key in ("rngState", "rngStateAfter") if key in plan}
            if rng:
                self.state.layout_rng = {"round": rnd, "stageId": stage, **rng}
                self.save()
            room = next((op for op in plan["ops"] if op["op"] in {"sell", "destroy"}), None)
            if room is None:
                return st, plan
            actions = self.resolve_visible([(room["op"], room["uid"])], rnd, stage)
            receipts.setdefault("makeRoom", []).extend(actions)
            self.log({"screen": "prep", "round": rnd, "decision": "make room", **rng, "result": actions})
            observed = self.read()
            if (observed["match"]["round"], observed["match"]["stageId"]) != (rnd, stage):
                raise RuntimeError("Preparation changed while making room for the layout")
            if self.state.dirty_areas:
                self.refresh_holdings(observed, self.board_calibration(stage))
            st = self.screen_state(observed)
        raise RuntimeError("The layout continued to request room after all visible sources were considered")

    def choose_leader_layout(self, screen, projected, board, state):
        from .layout import calibrated_layout_tiles, plan_layout

        calibrated = calibrated_layout_tiles(board)
        own = {**screen["self"], **{key: projected[key] for key in ("board", "hand", "temp", "bonds")}}
        report = self.sc.request("leaderLayout", {**screen, "self": own},
                                 template=state["bossTemplate"], calibratedTiles=sorted(calibrated),
                                 facings=self.leader_facing_overrides(state))
        placements = report.pop("board", None)
        if report["status"] != "selected" or placements is None:
            return None, report
        candidate = {"board": placements}
        try:
            plan_layout(self.track, state, candidate, calibrated)
        except ValueError as error:
            return None, {**report, "status": "layout_preflight_failed", "reason": str(error)}
        return candidate, report

    def leader_facing_overrides(self, state):
        """Fixed facings for mobile leader candidates, keyed by operator UID."""
        return {}

    def end_flow(self, st, row):
        """END: battle-mark command, legacy layout + equipment (sidecar), resolveTemp (rules), free hand slot, ready."""
        from .layout import build_layout_state, calibrated_layout_tiles, plan_layout
        from .screen.layout import execute_layout
        rnd = st["match"]["round"]
        cmd = self.rules.command_end(st)
        if cmd and "effectId" in cmd:
            raise Unsupported(f"battle-mark command {cmd['effectId']} (active command executor not wired)")
        receipts = {}
        st, r = self.plan_end(st, receipts)
        receipts["sidecar"] = {
            "ops": r["ops"], "ms": r.get("ms"),
            **{key: r[key] for key in ("rngState", "rngStateAfter") if key in r},
        }
        board = self.board_calibration(st["match"]["stageId"])
        final = [p for p in r["board"] if p["kind"] == "chess"]
        projected_uids = [p["uid"] for p in final if self.track._loc_by_uid(p["uid"]) is None]
        if projected_uids:
            for operation in r["ops"]:
                if operation["op"] != "equip":
                    continue
                source = self.track._loc_by_uid(operation["item"])
                target = self.track._loc_by_uid(operation["target"])
                if (source is None or source["area"] != "temp" or target is None
                        or target["area"] not in {"hand", "board"} or target["piece"].kind != "chess"):
                    continue
                item_id = source["piece"].id
                effect = next((buff.get("key") for buff in (self.gd.item(item_id) or {}).get("buffs") or []), None)
                if ("hand" not in EQUIPMENT_MUTATIONS.get(effect, ())
                        and self.rules.effect_key(item_id) != "use_equip_reward_char_chess"):
                    continue
                # A generated operator only has a real UID after the equipment resolves on the device.
                receipts["equipment"] = [self.apply_equipment(operation, board, rnd)]
                self.log({**row, "result": receipts})
                return
            raise Stop(f"Projected operators {projected_uids} have no executable recruitment equipment")
        result = {"board": [{"uid": p["uid"], "to": [p["row"], p["col"]], "dir": p["dir"]} for p in final]}
        leader = board.get("deployField") == "bossLeft"
        bonds = r.get("bonds") if leader else None
        state = build_layout_state(self.track, st, [p["uid"] for p in final],
                                   boss_template=self.state.leader_template, tracked_bonds=bonds,
                                   require_bonds=bonds is not None)
        if leader:
            if bonds is None:
                raise Stop("Leader layout requires the projected bond state")
            else:
                planned_items = {p["uid"]: p.get("items", []) for p in final}
                for profile in state["pieces"]:
                    profile["items"] = planned_items[profile["uid"]]
                strict, report = self.choose_leader_layout(st, r, board, state)
                if strict is None:
                    self.log({"screen": "preparation", "round": rnd, "decision": "leader layout", "result": report})
                    raise Stop(f"{report['source']} layout unavailable: {report['status']}")
                result, receipts["leaderModel"] = strict, report
            self.log({"screen": "preparation", "round": rnd, "decision": "leader layout",
                      "result": receipts["leaderModel"]})
        elif r.get("normalLayout") is not None:
            normal = dict(r["normalLayout"])
            placements = normal.pop("board", None)
            direct = normal.get("source") == "direct-student"
            adopted = False
            if placements is not None:
                candidate = {"board": placements}
                preflight_started = time.perf_counter()
                try:
                    plan_layout(self.track, state, candidate, calibrated_layout_tiles(board))
                except ValueError as error:
                    normal.update(source="sidecar", executionFallback=str(error))
                else:
                    result = candidate
                    adopted = True
                if direct:
                    normal["preflightMs"] = round((time.perf_counter() - preflight_started) * 1000, 1)
            if direct and not adopted:
                normal["attemptedSource"] = "direct-student"
                normal["executionSource"] = "sidecar" if normal["fallbackAllowed"] else "aborted"
                normal.setdefault("executionFallback", normal.get("reason"))
                normal["rejectedLayout"] = placements
                normal["observedHoldings"] = snapshot_holdings(self.track)
                normal["projectedHoldings"] = {key: r[key] for key in ("board", "hand", "temp")}
            receipts["normalLayout"] = normal
            self.log({"screen": "preparation", "round": rnd, "decision": "normal layout", "result": normal})
            if not adopted and normal.get("fallbackAllowed") is False:
                reason = normal.get("executionFallback") or normal.get("reason")
                raise Stop(f"Normal rule layout unavailable and fallback violates a map rule: {reason}")

        def remember_step(step):
            self.state.layout_step = {"round": rnd, "stageId": board["stageId"], "uid": step.uid,
                                      "id": self.track._loc_by_uid(step.uid)["piece"].id,
                                      "source": step.source, "target": step.target, "handSlot": step.hand_slot}
            self.save()

        def commit_step():
            self.state.layout_step = None
            self.save()

        layout_started = time.perf_counter()
        with device_action(self.state, self.save, "layout"):
            self.state.layout_before = {"round": rnd, "stageId": board["stageId"],
                                        "holdings": snapshot_holdings(self.track)}
            receipts["layout"] = execute_layout(self.tasker, self.reader, board, self.track, st, state, result,
                                                operator_names={p["uid"]: self.name(p["id"]) for p in final},
                                                before_step=remember_step, on_step=commit_step)
            self.state.layout_before = None
        if receipts.get("normalLayout", {}).get("model"):
            receipts["normalLayout"]["executionMs"] = round((time.perf_counter() - layout_started) * 1000, 1)
        for operation in r["ops"]:
            if operation["op"] == "equip":
                try:
                    receipt = self.apply_equipment(operation, board, rnd)
                except Unsupported as error:
                    if self.mode != "auto":
                        raise
                    receipts.setdefault("skippedEquipment", []).append({**operation, "reason": str(error)})
                    continue
                receipts.setdefault("equipment", []).append(receipt)
                if self.state.pending_equipment_reward:
                    self.log({**row, "result": receipts})
                    self.finish_reward(self.read())
                    return  # Replan with the newly acquired operator.
                if receipt.get("replan") or self.state.dirty_areas:
                    self.log({**row, "result": receipts})
                    return
        self.place_summons(board, [p for p in r["board"] if p["kind"] == "token"], rnd, receipts)
        st2 = self.screen_state(self.read(), include_overflow=True)
        res = self.rules.resolve_temp(st2)
        if res:
            receipts["temp"] = self.resolve_visible(res, rnd, st["match"]["stageId"])
            if self.state.dirty_areas:
                self.log({**row, "result": receipts})
                return
            st2 = self.screen_state(self.read(), include_overflow=True)
        tail = self.sc.request("tail", st2, ops=[])
        if tail["ops"]:
            receipts["tail"] = self.resolve_visible([(o["op"], o["uid"]) for o in tail["ops"]],
                                                    rnd, st["match"]["stageId"])
            if self.state.dirty_areas:
                self.log({**row, "result": receipts})
                return
        for action in receipts.get("tail", []):
            if after := action["receipt"].get("after"):
                st2["self"]["funds"] = after["funds"]
        receipts["ready"] = self.ready_battle(st2)
        self.log({**row, "result": receipts})

    def place_summons(self, board, planned, rnd, receipts):
        if not planned:
            return
        from .layout import as_tile
        from .layout_recovery import matches_piece
        from .screen.board_read import inspect_board_positions
        from .screen.deploy import deploy, deployment_tiles
        from .screen.shop import set_shop_open

        field = board.get("deployField", "normal")
        stage = self.reader.stages[board["stageId"]]
        legal_tiles = deployment_tiles(stage, field, include_changed=False)
        device_tiles = {tuple(device["pos"]): device["name"] for device in stage.get("devices", [])
                        if field == "normal" and device.get("active", True) and not device.get("hidden")
                        and device.get("pos") and device.get("name")}
        calibrated_tiles = set.intersection(*({tuple(cell[:2]) for cell in board["views"][view]["groundCenters"]}
                                              for view in ("normal", "drag")))
        # Establish the settled board view after the last facing swipe, even if every summon is skipped.
        view = set_shop_open(self.tasker, False)["after"]
        self._shop_open = False
        s = None
        verified_owners = set()
        for target in planned:
            tile = (target["row"], target["col"])
            owner_uid = target.get("ownerUid")
            owner = self.track._loc_by_uid(owner_uid)
            stack = next(((i, p) for i, p in enumerate(self.track.hand)
                          if p and p.kind == "token" and p.id == target["id"] and p.owner == owner_uid), None)
            if tile in device_tiles:
                receipts.setdefault("skippedSummons", []).append({**target, "reason": f"Destination has {device_tiles[tile]}"})
                continue
            if tile not in legal_tiles or tile not in calibrated_tiles:
                receipts.setdefault("skippedSummons", []).append({**target, "reason": "Destination is not calibrated"})
                continue
            if not owner or owner["area"] != "board" or stack is None:
                receipts.setdefault("skippedSummons", []).append({**target, "reason": "No matching deployed owner or hand stack"})
                continue
            slot, summon = stack
            if s is None:
                s = self.read()
                own = s["self"]
                funds, cap, count = (own.get(key) for key in ("funds", "deployCap", "deployCount"))
                if ((s["match"]["round"], funds) != (view["round"], view["funds"]) or view["round"] != rnd
                        or s["match"]["stageId"] != board["stageId"]
                        or any(type(value) is not int for value in (funds, cap, count))
                        or count != self.track.deployed_chess_count()):
                    raise RuntimeError("The preparation HUD did not match the summon placement")
            legal = self.sc.request("validateSummon", self.screen_state(s), uid=summon.uid,
                                    ownerUid=owner_uid, to=list(tile), dir=target["dir"])
            if not legal["legal"]:
                receipts.setdefault("skippedSummons", []).append({**target, "reason": legal["reason"]})
                continue
            owner_tile = as_tile(owner["key"])
            owner_key = (owner_uid, owner_tile, owner["piece"].id)
            check_owner = owner_key not in verified_owners
            tiles = [owner_tile, tile] if check_owner else [tile]
            visible = inspect_board_positions(self.tasker, self.reader, board, tiles,
                                              (rnd, funds, cap - count), include_devices=True)
            if visible[tile] is not None:
                reason = f"Destination occupied by {visible[tile].get('name') or 'another piece'}"
                receipts.setdefault("skippedSummons", []).append({**target, "reason": reason})
                continue
            if check_owner:
                if not matches_piece(visible[owner_tile], owner["piece"]):
                    raise RuntimeError("The summon owner did not match the board")
                verified_owners.add(owner_key)
            step = {"round": rnd, "stageId": board["stageId"], "uid": summon.uid, "id": summon.id,
                    "source": None, "target": tile, "handSlot": slot}
            with device_action(self.state, self.save, "deploy summon"):
                self.state.layout_step = step
                self.save()
                receipt = deploy(self.tasker, self.reader.slots, board, self.reader.stages, slot, self.name(summon.id),
                                 *tile, target["dir"], expected_round=rnd, stage_confirmed=True, summon=True)
                step["verifiedFacing"] = receipt["facing"]
                self.save()
                placed = inspect_board_positions(self.tasker, self.reader, board, [tile],
                                                 (rnd, funds, receipt["remainingAfter"]))
                if not matches_piece(placed[tile], summon) or not self.track.move(summon.uid, tile, receipt["facing"]):
                    raise RuntimeError("The summon was not verified at the destination after release")
                self.state.layout_step = None
            receipts.setdefault("summons", []).append({**receipt, "ownerUid": owner_uid, "targetVerified": True})

    # ---------- waiting ----------
    def wait_change(self, screen, rnd=None, timeout=600):
        t0 = time.time()
        while time.time() - t0 < timeout:
            time.sleep(3)
            s = self.observe()
            if s != screen:
                return
            if rnd is not None and screen == "preparation":
                try:
                    if self.read()["match"]["round"] != rnd:
                        return
                except RuntimeError:
                    pass
        raise Stop(f"screen {screen} did not change in {timeout} s")

    # ---------- main ----------
    def recover_match(self, screen):
        # Title and event navigation are only entered after this match reported a timeout.
        if not self.acting() or not self.state.round or (screen != "disconnect" and not self.state.reconnecting):
            raise Stop(f"Cannot match {screen} to an interrupted saved match")
        if self._spend_retry("reconnect") > RETRY_LIMIT:
            raise Stop("Reconnect retry limit reached")
        self.state.reconnecting = True
        self.mark_holdings_dirty("hand", "temp", "board")
        self.save()
        try:
            receipt = self.flow("recover-match", expected_round=self.state.round)
        except RuntimeError as error:
            raise Retry(f"Reconnection did not return to the match: {error}") from error
        self.state.reconnecting = False
        self.save()
        self.log({"screen": screen, "round": self.state.round, "decision": "reconnect", "result": receipt})

    def run(self, games: int | None):
        done = 0
        loop = getattr(self.a, "loop", False)
        if self.a.start == "resume" and self.resume_doc is not None:
            self.resume(self.resume_doc)
        while games is None or done < games:
            pending = self.state.pending_equipment_reward or {}
            in_wait = False  # the battle wait is running: a failure there is a boundary failure
            if pending.get("kind") == "command" and self.acting():
                screen = "equipmentReward"
            elif self._prep_chain:
                screen = "preparation"  # prep() re-reads the screen and falls back to an observe if it is not the same round
            else:
                screen = self.observe()
                self._shop_open = False
            try:
                if screen == "unknown":
                    # Transition frames settle on their own: observe again (no input is sent), within the boundary budget.
                    used = self._spend_retry(("boundary", self.state.game))
                    if used <= BOUNDARY_RETRY_LIMIT:
                        raise Retry(f"screen not recognized (boundary re-read {used}/{BOUNDARY_RETRY_LIMIT})")
                    raise Stop("screen not recognized")
                if screen == "preparation":
                    if self.prep() or self.a.once:
                        return 0
                elif screen == "equipmentReward":
                    self.finish_command_reward(pending, self.state.round)
                elif loop and screen in {"gameHome", "entrance"} and not self.state.reconnecting:
                    self.new_match()
                elif screen == "entrance" and not self.state.reconnecting:
                    raise Stop("At the event entrance. Start a new match with --new.")
                elif screen in ("disconnect", "title", "gameHome", "entrance"):
                    self.recover_match(screen)
                elif screen in {"enemyPreview", "matchInfo", "commandDetails", "bondDetail", "directionPicker"} and self.can_inspect_panels():
                    self.flow("close-panel")
                elif screen == "operatorDetails" and self.can_inspect_panels():
                    from .screen.shop import set_shop_open
                    set_shop_open(self.tasker, True)
                elif screen == "specialSelection":
                    self.draft()
                elif screen == "tacticSelection":
                    self.draft(tactic=True)
                elif screen == "equipmentSelection":
                    self.supply()
                elif screen in ("battle", "settlement"):
                    observed_round = getattr(self, "_observation", {}).get("round")
                    rnd = observed_round if observed_round is not None else self.state.round
                    if self.hud is not None and rnd is not None:
                        label = "开战" if screen == "battle" else "结算"
                        self.hud.phase(self.state.game, rnd, screen, f"第 {rnd} 回合{label}")
                    if self.acting():
                        if observed_round is not None:
                            self.state.round = observed_round
                        in_wait = True
                        timing = self.boss_clock(self.state.round)
                        self.log({"screen": screen, "round": self.state.round, "decision": "waiting for battle result"})
                        receipt = self.flow("wait-battle", battle_round=self.state.round,
                                            **({"boss_timing": timing} if timing is not None else {}))
                        if self.hud is not None and receipt["after"]["screen"] != "disconnect":
                            self.hud.phase(self.state.game, rnd, "settlement", f"第 {rnd} 回合结算")
                        in_wait = False
                    else:
                        self.wait_change(screen)
                elif screen in MATCH_START_SCREENS and self._match_start_owed:
                    # A match start failed part way: the same entry sequence again, from the screen it stopped on
                    self.new_match()
                elif screen in ("briefing", "squadSelection"):
                    raise Stop(f"{screen} reached outside a match start (started by hand?)")
                elif screen == "matchEnded":
                    if not self._match_start_owed:  # a retry after a failed start must not count the game twice
                        final = self.flow("observe")
                        outcome = final.get("result")
                        if self.state.boss_timing and self.state.boss_timing["round"] == self.state.round:
                            self.boss_clock(self.state.round).finish(final)
                        self.screenshot("match-end")
                        if self.acting():
                            self.flow("return-home")
                        self.log({"screen": screen, "round": self.state.round, "decision": "match end", "result": outcome})
                        done += 1
                        self._match_start_owed = True
                    if games is None or done < games:
                        self.new_match(restart=not loop)
                else:
                    raise Unsupported(f"screen {screen}")
            except Retry as e:
                self.log({"screen": screen, "decision": "retry", "error": str(e)})
                print(f"RETRY: {e}", flush=True)
                continue
            except Stop as e:
                self.screenshot("stop")
                self.save()
                self.log({"screen": screen, "decision": "stop", "error": str(e)})
                print(f"STOP: {e}", flush=True)
                return 2
            except (RuntimeError, ValueError) as e:
                # An executor's verification failed. Never repeat the same action blindly: the next iteration observes,
                # re-reads (areas touched by an unverified action are marked dirty) and decides again. Bounded per round.
                retryable = not isinstance(e, EquipmentDragUncleared)
                if (retryable and screen in ("preparation", "specialSelection", "tacticSelection",
                                             "equipmentSelection", "equipmentReward")
                        and self._spend_retry("executor") <= RETRY_LIMIT):
                    self.screenshot("retry")
                    self.log({"screen": screen, "decision": "executor retry", "error": f"{type(e).__name__}: {e}"})
                    print(f"RETRY after executor error: {e}", flush=True)
                    self._shop_open = self._prep_chain = False
                    continue
                if (retryable and (screen in BOUNDARY_SCREENS or in_wait)
                        and self._spend_retry(("boundary", self.state.game)) <= BOUNDARY_RETRY_LIMIT):
                    # Observe again; any settlement is handled by the next round's holdings plan.
                    self.screenshot("retry")
                    self.log({"screen": screen, "decision": "boundary retry", "error": f"{type(e).__name__}: {e}"})
                    print(f"RETRY after boundary error: {e}", flush=True)
                    self._shop_open = self._prep_chain = False
                    continue
                self.screenshot("error")
                self.save()
                self.log({"screen": screen, "decision": "executor error", "error": f"{type(e).__name__}: {e}",
                          "trace": traceback.format_exc(limit=4)})
                print(f"STOP after executor error: {e}", flush=True)
                return 3
        return 0


def validate_live_settings(options):
    error = None
    if options.games < 1:
        error = "games must be positive"
    elif any(not isinstance(entry, str) or not entry.strip()
             for pair in options.holding_ids.items() for entry in pair):
        error = "holding_ids must map slot strings to ID strings"
    elif getattr(options, "loop", False) and options.mode != "auto":
        error = "loop requires auto mode"
    elif options.probe and (options.mode != "observe" or options.start != "current"
                            or options.inspect_panels or options.once or options.holding_ids
                            or options.rescan_holdings):
        error = "probe requires observe mode on the current screen without other actions"
    elif options.start in {"new", "restart"} and options.mode == "observe":
        error = "new and restart require confirm or auto mode"
    elif (options.once or options.inspect_panels) and options.mode != "observe":
        error = "once and inspect_panels require observe mode"
    elif options.once and not options.inspect_panels:
        error = "once requires inspect_panels"
    if error:
        raise SystemExit(f"{CONFIG}: live: {error}")


def main(live_type=None):
    parser = argparse.ArgumentParser(description="Run the live ArkHarness using config.yaml.")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--new", dest="start", action="store_const", const="new",
                       help="start a new match from the event entrance")
    modes.add_argument("--resume", dest="start", action="store_const", const="resume",
                       help="resume from the latest saved match")
    modes.add_argument("--restart", dest="start", action="store_const", const="restart",
                       help="return to the event entrance and start a new match")
    parser.add_argument("--loop", action="store_true",
                        help="keep starting new matches after settlement until stopped (auto mode)")
    parser.set_defaults(start="current")
    launch = parser.parse_args()
    a = settings("live")
    a.start = launch.start
    a.loop = launch.loop
    validate_live_settings(a)
    if not a.overrides:
        live_type = Live
    elif live_type is None:
        from .live_overrides import LiveOverrides
        live_type = LiveOverrides
    try:
        live = live_type(a)
    except Stop as error:
        print(f"STOP: {error}", file=sys.stderr)
        raise SystemExit(2) from error
    except (OSError, RuntimeError, ValueError) as error:
        print(f"harness startup: {error}", file=sys.stderr)
        raise SystemExit(3) from error
    try:
        if a.probe:
            print(json.dumps(live.probe(), ensure_ascii=False))
            return
        hud_cfg = settings("hud")
        if hud_cfg.enabled:
            from tools.obs_hud import Hud

            live.hud = Hud(
                room_id=hud_cfg.danmaku_room,
                danmaku_control=hud_cfg.danmaku_control,
                danmaku_wait_seconds=hud_cfg.danmaku_wait_seconds,
            )
        if a.start in {"new", "restart"}:
            live.new_match(restart=a.start == "restart")
        sys.exit(live.run(None if a.loop else a.games))
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except Stop as error:
        print(f"STOP: {error}", file=sys.stderr)
        raise SystemExit(2) from error
    finally:
        if live.hud is not None:
            live.hud.close()
        live.sc.close()


if __name__ == "__main__":
    from .live import main as cli
    cli()
