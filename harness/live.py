"""Main loop of the live harness (GOAL-live E): the policy plays 卫戍协议 solo regulation 10–20.

Set live options in config.yaml, then run python -m harness.live.

State machine on harness.screen.flow.observe_screen: briefing → squad (both through flow `enter-layout`: the bond group
by rules.bond_group, the commander by the band rule) → [bounty] → preparation (prep start: holdings scan + rules +
legacy focus; policy loop; END flow: battle-mark command, legacy layout / equipment via the Node sidecar, rules
resolveTemp, legacy's free hand slot, ready) → battle → settlement → next round / match end.

MaaFramework recognizes the current screen and executes screen-specific actions. When an operation fails, the loop
observes again and dispatches from the current screen. Interrupted actions mark affected holdings for a fresh read.

Logs (not committed): logs/live/<game>/decisions.jsonl (one row per decision: time, screen, ScreenState, ctx, obs hash,
legal actions, action, executor receipts, ms), screenshots on stops, state.json (resume after a restart: the loop
continues from the current screen; holdings are refreshed for the areas affected by round events).
"""

import json
import random
import argparse
import sys
import time
from collections import defaultdict
from pathlib import Path

from .catalog import NEWSIM_CATALOG, NEWSIM_DATA_DIR, NEWSIM_VERSION, load
from .bond_derive import (can_derive_bonds, derive_bonds, disabled_bonds_from_choice,
                          fill_unread_bonds, merge_disabled_bonds)
from .shop_derive import refresh_price, upgrade_price
from .checkpoint import GameState, load_checkpoint, restore_track, save_checkpoint, snapshot_holdings
from .decision import create_decision_backend
from .encode.encoder import ACT, HAND, OWNED, TEMP, Ctx
from .execution import device_action, recover_action
from .config import CONFIG, settings
from .end_turn import LiveEndTurnMixin
from .ledger import LiveLedgerMixin, Retry, Stop, Unsupported
from .opening import LiveOpeningMixin, MULTI_MODES, NEWSIM_COMMANDER_SOURCE, NEWSIM_TRAINING_COMMANDERS
from .rewards import LiveRewardMixin
from .policy import CKPT
from .strong import StrongPolicy, live_policy
from .prep_holdings import AREAS, ITEM_GRANTS, prep_read_details, prep_read_plan, scheduled_rack_slot
from .rules import Rules
from .sidecar import Sidecar, SidecarError
from .track import Track
from .wave import resolve_leader_names

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT / "logs" / "live"
TIMEOUT_MS = 180_000
LIVE_MODES = {f"mode_single_{level}" for level in range(10, 21)}


OPENING_ENTRY_SCREENS = ("unknown", "title", "gameHome", "multiEntrance", "entrance", "difficultySelection", "briefing")
MATCH_START_SCREENS = ("briefing", "squadSelection", "strategySelection")


class Live(LiveLedgerMixin, LiveEndTurnMixin, LiveOpeningMixin, LiveRewardMixin):

    _fresh_opening = False
    _prep_timer = None
    _match_start_owed = False  # the match end was logged and the next match start has not completed yet

    @property
    def policy(self):
        return getattr(self.backend, "policy", None)

    @property
    def enc(self):
        return getattr(self.backend, "enc", None)

    @property
    def plan(self):
        return getattr(self.backend, "plan", None)

    @property
    def beta(self) -> bool:
        return self.backend.beta

    @property
    def dynamic_upper(self) -> bool:
        return self.backend.dynamic_upper

    @property
    def newsim(self) -> bool:
        return self.backend.newsim

    def __init__(self, a):
        self.a = a
        self.hud = None
        self.mode = a.mode
        backend_name = getattr(a, "backend", None) or "local"
        requested = a.policy.resolve() if a.policy and backend_name == "local" else None
        explicit_policy = live_policy(requested) if requested else None
        is_dynamic_upper = "dynamicUpper" in getattr(explicit_policy, "spec", {})
        self.log_dir = LOGS / "r4" if is_dynamic_upper else LOGS
        if isinstance(explicit_policy, StrongPolicy):
            self.log_dir = LOGS / "strong"
        self.resume_doc = self.read_checkpoint() if a.start == "resume" else None
        if a.start == "resume" and self.resume_doc is None:
            raise Stop(f"No saved match found in {self.log_dir}")
        saved_policy = Path(self.resume_doc.get("policy", CKPT)).resolve() if self.resume_doc else None
        if backend_name == "local" and requested is not None and saved_policy is not None and requested != saved_policy:
            hint = "Select the saved R4 weight" if is_dynamic_upper else "Set live.policy to null to resume with it"
            raise Stop(f"Saved match uses {saved_policy}. {hint}")
        paths = settings("paths")
        self.models_dir = paths.models
        live_ckpt = self.models_dir / "P14-model-81M.pt"
        default_policy = live_ckpt if live_ckpt.is_file() else CKPT.resolve()
        policy = explicit_policy or (live_policy(saved_policy or default_policy)
                                     if backend_name == "local" else None)
        self.backend = create_decision_backend(
            policy,
            backend=backend_name,
            mcp_handler=getattr(a, "mcp_handler", None),
            mcp_command=getattr(a, "mcp_command", None),
            mcp_url=getattr(a, "mcp_url", None),
            mcp_tool=getattr(a, "mcp_tool", "decide_action"),
            newsim=bool(getattr(a, "newsim", False)),
        )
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
        self._shop_open = False  # the expanded shop was verified and nothing since may have collapsed it
        self.sc = (Sidecar(str(self.newsim_engine), version=NEWSIM_VERSION, dynamic_upper=self.dynamic_upper)
                   if self.newsim else Sidecar())
        try:
            self.engine_info = self.sc.request("capabilities", {})
            expected_version = (self.gd.raw.get("config", {}).get("version") or {}).get("id")
            if expected_version and self.engine_info["version"] != expected_version:
                raise Stop(f"Sidecar version {self.engine_info['version']} differs from catalog {expected_version}")
            if self.dynamic_upper:
                self.sc.request("dynamicContract", {}, contract=self.policy.spec)
            self._connect()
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
                         mumu=MUMU_PATH if self.a.use_mumu else None, catalog=self.catalog_dir,
                         log_dir=self.log_dir / "maa", save_on_error=True)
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
        save_checkpoint(self.game_dir() / "state.json", self.state, self.track, self.backend.checkpoint_ref())

    def read_checkpoint(self):
        for _, directory in self.game_checkpoints():
            path = directory / "state.json"
            if path.exists():
                return load_checkpoint(path)
        return None

    def resume(self, doc):
        saved = dict(doc["state"])
        for key in ("blocked_level_offer", "blocked_board_sales", "blocked_hand_sales"):
            saved.pop(key, None)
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
        if not restore_track(self.track, doc):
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
            path = self.game_dir() / f"{name}-{time.time_ns()}.png"
            Image.fromarray(img[:, :, ::-1]).save(path)
            return path.name
        except Exception as e:  # noqa: BLE001 — a failed screenshot must not hide the stop reason
            print(f"screenshot failed: {e}", flush=True)
            return None

    # ---------- screen ----------
    def observe(self):
        from .screen.flow import observe_snapshot
        from .screen.state import LIVE_SCREENS
        self._observation = observe_snapshot(self.tasker)
        return LIVE_SCREENS.get(self._observation["screen"], "unknown")

    def read(self, *, screen_tasks=None):
        tasker = self.tasker if screen_tasks is None else screen_tasks
        from .screen.read import read_screen
        self.reader.shop_level_hint = None if self.state.shop_level_uncertain else self.state.shop_level
        self.reader.band_id_hint = None if self.state.command_price_unknown else self.state.band_id
        state = read_screen(tasker, self.reader)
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

    def flow(self, action, *, screen_tasks=None, **kw):
        from .screen.flow import execute
        tasker = self.tasker if screen_tasks is None else screen_tasks
        return execute(tasker, self.slots, action, self.catalog_dir, kw.pop("bond", None), TIMEOUT_MS, **kw)

    def acting(self) -> bool:
        return self.mode in ("confirm", "auto")

    def can_inspect_panels(self) -> bool:
        return self.acting() or self.a.inspect_panels

    def configure_encoder(self):
        self.backend.configure(self.gd)

    def check_policy_width(self):
        self.backend.check_width()

    def use_mode(self, mode_id):
        if mode_id not in LIVE_MODES and mode_id not in MULTI_MODES:
            raise Stop(f"Harness supports regulation 10–20 or joint modes; screen reports {mode_id or 'unreadable mode'}")
        if mode_id != self.gd.mode_id:
            self.gd = self.gd.for_mode(mode_id)
            self.configure_encoder()
            self.rules = Rules(self.gd)
            self.track.gd = self.gd
            self.check_policy_width()
        self.state.mode_id = mode_id
        self.reader.mode_id_hint = mode_id

    def probe(self) -> dict:
        """Check the real device and available prerequisites with zero input."""
        snapshot = self.flow("observe")
        result = {"screen": snapshot, "supportedRegulation": [20, 20] if self.beta else [10, 20],
                  "engine": {key: self.engine_info[key] for key in (
                      "version", "normalRehearsal", "normalLayout", "enginePath", "dataPack", "botSha256", "directModel"
                  ) if key in self.engine_info},
                  "screenCatalog": str(self.catalog_dir),
                  "shopPortraitTemplates": sum(map(len, self.reader.shop_portrait_ids.values())),
                  "leaderLayout": self.engine_info.get("leaderLayout", {"giant": "boss9", "mobile": "blue-gate"}),
                  "policy": self.backend.probe_info()}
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
    def screen_state(self, s: dict, *, include_overflow: bool = False, preparation: bool = False,
                     holdings_changed: bool = False) -> dict:
        """The ScreenState the policy sees: the screen read + bookkeeping (holdings, band, group) + rebuilt preview."""
        st = json.loads(json.dumps(s))
        S, M = st["self"], st["match"]
        if self.state.mode_id and not st["config"].get("modeId"):
            st["config"]["modeId"] = self.state.mode_id
        t = self.track.to_screen(include_overflow=include_overflow)["self"]
        S["hand"], S["temp"], S["board"] = t["hand"], t["temp"], t["board"]
        S["bandId"] = S.get("bandId") or self.state.band_id
        S["playerId"] = S.get("playerId") or "ai_0"
        if st["config"].get("modeId") in MULTI_MODES:
            static = self.gd.mode_inactive_bonds
            incomplete = self.state.incomplete_bonds
            drawn = sorted(set(incomplete) - static) if incomplete is not None else None
            M["bondChoice"] = None
            M["drawnDisabledBonds"] = drawn
            M["disabledBonds"] = sorted(static.union(drawn or []))
        else:
            if self.state.bond_choice:
                M["bondChoice"] = self.state.bond_choice
            derived_disabled = disabled_bonds_from_choice(M.get("bondChoice"))
            if derived_disabled is not None and not M.get("disabledBonds"):
                M["disabledBonds"] = derived_disabled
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
            if holdings_changed:
                S["bonds"] = [
                    {"bondId": bond["bondId"], "layers": bond["layers"]}
                    for bond in S["bonds"] or [] if bond.get("bondId") and bond.get("layers") is not None
                ]
            S["bonds"] = fill_unread_bonds(S["bonds"], derive_bonds(S["board"], self.gd, S["hand"]))
        S["botSelf"] = self.state.bot_self
        self.backend.decorate_screen_state(st, self.state)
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
        if ambiguous and leader:
            self.log({"screen": "preparation", "round": rnd, "decision": "enemy preview skipped",
                      "result": {"reason": "ambiguous enemy names", "ambiguous": ambiguous}})
            self.state.preview, self.state.preview_round = [], rnd
            return
        if leader:
            if not boss_id:
                self.log({"screen": "preparation", "round": rnd, "decision": "enemy preview skipped",
                          "result": {"reason": "leader name not verified"}})
                self.state.preview, self.state.preview_round = [], rnd
                return
            if hidden:
                self.state.hidden_boss_id = boss_id
            else:
                self.state.boss_id = boss_id
        state = {"config": {"modeId": self.gd.mode_id}}
        inputs = {"round": rnd, "bossId": boss_id, "bounties": bounties,
                  "factions": s["match"].get("factions")}
        try:
            p = self.sc.request("preview", state, kinds=kinds, allowPartial=True, **inputs)
        except SidecarError as error:
            if str(error).startswith("preview: no template pick matches"):
                self.log({"screen": "preparation", "round": rnd, "decision": "enemy preview skipped",
                          "result": {"reason": str(error), "kinds": kinds}})
                self.state.preview, self.state.preview_round = [], rnd
                return
            raise
        self.state.preview, self.state.preview_round = p["preview"], rnd
        self.log({"screen": "preparation", "round": rnd, "decision": "enemy preview",
                  "result": {"kinds": kinds, "ambiguousNames": ambiguous, "template": p["templateId"],
                             "enemyCounts": [(e["enemyKey"], e["count"]) for e in p["preview"]],
                             "approx": bool(p.get("approx")), "partial": bool(p.get("partial")),
                             "factionFallback": bool(p.get("factionFallback")), "factions": inputs["factions"]}})
        if leader:
            self.state.leader_template = p.get("templateId")

    def _ctx(self, kind: str) -> Ctx:
        new = self._uids() - set(self.state.start_uids) if kind in {"prep", "target", "reward"} else set()
        return Ctx(kind=kind, actions=self.state.actions, freezes=self.state.freezes, lp0=self.state.lp0 or 0,
                   new_uids=new, sold_bases=set(self.state.sold_bases))

    def _uids(self):
        return {p.uid for p in [*self.track.hand, *self.track.temp, *self.track.board.values()] if p is not None}

    def preferred_prep_action(self, st, mask):
        return None

    def policy_action_name(self, action):
        return self.backend.action_name(action)

    def decide(self, st, kind, *, only: slice | None = None, selected_uid=None):
        return self.backend.decide(
            st, kind, ctx=self._ctx(kind), preview=self.state.preview, sc=self.sc, state=self.state,
            acting=self.acting(), save=self.save, hud=self.hud,
            overrides=bool(getattr(self.a, "overrides", False)),
            preferred_fn=self.preferred_prep_action, only=only, selected_uid=selected_uid,
        )

    # ---------- match start ----------
    def prep_start(self, s, *, shop_view=None):
        """Refresh holdings, run prep-start rules and determine the legacy focus."""
        start = time.perf_counter()
        rnd = s["match"]["round"]
        board = self.board_calibration(s["match"]["stageId"])
        holdings = self.refresh_holdings(s, board, shop_view=shop_view)
        self.state.actions, self.state.freezes, self.state.sold_bases = 0, 0, []
        self.state.start_uids = sorted(self._uids())
        self.save()
        preview_start = time.perf_counter()
        self.preview(s)
        preview_ms = round((time.perf_counter() - preview_start) * 1000)
        st = self.screen_state(s)
        strong = isinstance(self.policy, StrongPolicy)
        cmd = None if strong else self.rules.command_start(st)
        if cmd and "effectId" in cmd:
            raise Unsupported(f"prep-start command {cmd['effectId']} (active command executor not wired)")
        if (self.acting() and not self.beta and self.track._handslot("chess") >= 0
                and not any(s["self"]["shop"].get(key) for key in ("rewardOffer", "rewardPending"))):
            for operation in self.rules.pager(st):
                carrier = self.track._loc_by_uid(operation["carrier"])
                if carrier and carrier["area"] == "board":
                    self.apply_equipment({"item": operation["item"], "target": operation["carrier"]}, board, rnd)
                    self.finish_reward(self.read())
                    st = self.screen_state(self.read())
        self.backend.ensure_plan(st, ctx=self._ctx("prep"), preview=self.state.preview,
                                 sc=self.sc, state=self.state, acting=self.acting(), save=self.save)
        self.state.bot_self = None if strong else self.sc.request("selfPlan", st)["botSelf"]
        self.state.prep_round = rnd
        self.log({"screen": "preparation", "round": rnd, "decision": "prep start",
                  "result": {**holdings, "previewMs": preview_ms, "prepMs": round((time.perf_counter() - start) * 1000),
                             "botSelf": self.state.bot_self}})
        self.save()

    def start_prep_timer(self, rnd, entered_at):
        key = (self.state.game, rnd)
        if type(rnd) is int and (self._prep_timer is None or self._prep_timer[0] != key):
            self._prep_timer = (key, entered_at)

    def prep(self):
        entered_at = time.perf_counter()
        if not self.can_inspect_panels():
            raise Stop("Full preparation input requires opening the holdings and enemy panels")
        from .screen.shop import set_shop_open
        shop_view = None
        if not self._shop_open:
            if (self.acting() and self.state.round is not None and "temp" in self.state.dirty_areas
                    and {"board", "hand"}.intersection(self.state.dirty_areas)):
                from .screen.equip_choice import cancel_equipment_replacement
                if cancel_equipment_replacement(self.tasker, self.state.round):
                    self.log({"screen": "preparation", "round": self.state.round,
                              "decision": "equipment replacement cancelled on recovery"})
            shop_view = set_shop_open(self.tasker, True)
            self._shop_open = True
        s = self.read()
        rnd = s["match"]["round"]
        self.start_prep_timer(rnd, entered_at)
        if shop_view is not None and rnd != shop_view["after"]["round"]:
            raise Retry("the preparation round changed while opening the shop")
        self.state.round = rnd
        self.use_mode(s["config"].get("modeId"))
        if s["self"]["shop"].get("levelPreview"):
            if not self.acting() or not self.state.shop_level_uncertain:
                raise Retry("A shop upgrade preview is open without a saved upgrade to recover")
            self.reader.shop_level_hint = self.state.shop_level
            with device_action(self.state, self.save, "level"):
                result = self.execute_action(ACT["LEVEL"], s)
            self.log({"screen": "prep", "round": rnd, "decision": "shop level recovery", "result": result})
            return
        self.apply_round_promotions(rnd)
        if self.state.pending_sale_grant is not None:
            self.finish_sale_grant(s)
            return
        if self.state.layout_step or self.state.layout_before:
            self.recover_preparation_layout(s)
        if self.state.end_round is not None and self.state.end_round != rnd:
            self.state.end_round = None
        if self.state.pending_mimic_recruit:
            self.finish_mimic_recruit(s)
            return
        if self.state.pending_equipment_reward and self.acting():
            self.finish_reward(s)
            s = self.read()
        if s["self"]["shop"].get("rewardOffer") or s["self"]["shop"].get("rewardPending"):
            self.finish_reward(s)
            if not self.acting() and not self.a.once:
                return self.wait_change("preparation", rnd)
            return
        collapsed = None
        if self.state.pending_board_merges:
            self.finish_board_merges(s["match"]["stageId"])
        if self.state.end_round == rnd:
            if not self.acting():
                return self.wait_change("preparation", rnd) if not self.a.once else None
            if self.state.dirty_areas:
                self.refresh_dirty_holdings(s, shop_view=collapsed)
                s = self.read()
            st = self.screen_state(s, preparation=True)
            return self.end_flow(st, {"screen": "prep", "round": rnd, "decision": "end recovery"})
        deployed = s["self"].get("deployCount")
        tracked = self.track.deployed_chess_count()
        if self.state.prep_round == rnd and "board" not in self.state.dirty_areas and type(deployed) is int and deployed != tracked:
            merge, collapsed = self.recover_untracked_merge(s, deployed, collapsed)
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
            # The upper policy's prep-start path inspects panels and holdings without
            # changing stock. Reopening the shop already verifies the round and funds.
            own = s["self"]
            reusable = (self.beta and own["shop"].get("slots")
                        and own.get("deployCount") == self.track.deployed_chess_count()
                        and not self.state.dirty_areas)
            if reusable:
                reopened = set_shop_open(self.tasker, True)["after"]
                reusable = (reopened["round"], reopened["funds"]) == (rnd, own["funds"])
            if not reusable:
                s = self.read()
            if s["match"]["round"] != rnd:
                raise Retry("the preparation round changed before the policy decision")
            shop = s["self"]["shop"]
            if not (s["self"].get("canReady") and (shop.get("slots") or shop.get("levelPreview"))):
                set_shop_open(self.tasker, True)
                s = self.read()
                if s["match"]["round"] != rnd:
                    raise Retry("the preparation round changed while reopening the shop")
            self._shop_open = True
        elif self.initial_holding_ids or self.state.dirty_areas:
            self.refresh_dirty_holdings(s, shop_view=collapsed)
        if collapsed and not self._shop_open:
            reopened = set_shop_open(self.tasker, True)["after"]
            if (reopened["round"], reopened["funds"]) != (rnd, s["self"]["funds"]):
                raise Retry("preparation changed while reopening the shop")
            self._shop_open = True
        if self.acting() and not self.beta and self.equip_income_dolls(s):
            if self.state.dirty_areas:
                return
            s = self.read()
        st = self.screen_state(s, preparation=True)
        a, row = self.decide(st, "prep")
        if self.beta and "strong" not in row and a >= self.policy.spec["act"]["UPPER_EQUIP"]:
            return self.upper_equipment(a, st, row, s)
        if not self.acting():
            self.log({**row, "result": "observe: not executed"})
            if self.a.once:
                return
            return self.wait_change("preparation", rnd)
        if "strong" in row and row["strong"]["action"]["t"] in (
                "g.move", "g.equip", "g.destroy", "g.ready", "g.command", "g.commandChoice"):
            return self.execute_strong(st, row)
        if a == ACT["END"]:
            if self.mode == "confirm":
                input(f"round {rnd}: END flow next (layout, equipment, temp, ready). Enter to continue, Ctrl+C to stop: ")
            return self.end_flow(st, row)
        with device_action(self.state, self.save, self.policy_action_name(a), self.action_areas(a, st)):
            receipt = self.execute_action(a, st)
            self.note_track_gifts()
            self.state.actions += 1
            if a == ACT["FREEZE"]:
                self.state.freezes += 1
        receipt.pop("shopObservation", None)
        self.log({**row, "result": receipt})

    def execute_strong(self, st, row):
        prediction = row["strong"]
        action = prediction["action"]
        kind, rnd, stage = action["t"], row["round"], st["match"]["stageId"]
        if self.mode == "confirm":
            input(f"round {rnd}: {action}. Enter to continue, Ctrl+C to stop: ")
        self._shop_open = False
        if kind == "g.ready":
            receipt = self.ready_battle(st)
        elif kind == "g.destroy":
            receipt = self.resolve_visible([("destroy", action["uid"])], rnd, stage)
        elif kind == "g.equip":
            operation = {"item": action["itemUid"], "target": action["targetUid"]}
            if "replaceSlot" in prediction:
                carrier = self.track._loc_by_uid(action["targetUid"])["piece"]
                operation["replace"] = carrier.items[prediction["replaceSlot"]].uid
            receipt = self.apply_equipment(operation, self.board_calibration(stage), rnd)
        elif kind == "g.move":
            from .screen.layout import execute_model_move

            board = self.board_calibration(stage)
            with device_action(self.state, self.save, "layout", ("hand", "board")):
                receipt = execute_model_move(self.tasker, self.reader, board, self.track, action, rnd)
                self.state.tracked_deploy_count_round = rnd
        else:
            raise Unsupported(f"No MaaFW task for {action}")
        if kind != "g.ready":
            self.state.actions += 1
            self.save()
        self.log({**row, "result": receipt})

    def upper_equipment(self, action, st, row, observation):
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
                shop = st["self"]["shop"]
                if (self.state.dirty_areas or shop.get("rewardOffer") or shop.get("rewardPending")):
                    self.log({"screen": "target", "round": rnd, "itemUid": uid, "result": "selection expired"})
                    return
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
            self.log({"screen": "target", "round": rnd, "decision": "submit equipment task",
                      "itemUid": uid, "targetUid": target["uid"]})
            receipt = self.apply_equipment({"item": uid, "target": target["uid"]}, board, rnd)
            self.log({**target_row, "targetUid": target["uid"], "result": receipt})
        finally:
            if self.acting():
                self.save()
            else:
                self.state.actions = actions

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

    def sell_owned(self, p, area, index, stage_id, round_number, *, screen_tasks=None):
        tasker = self.tasker if screen_tasks is None else screen_tasks
        if area == "hand":
            from .screen.hand_sale import sell_hand
            self._shop_open = False
            return sell_hand(tasker, self.slots, index, self.name(p["id"]),
                             expected_round=round_number, by_balance=True)
        if area == "board":
            from .screen.sell import sell_board
            self._shop_open = False
            return sell_board(tasker, self.slots, self.board_calibration(stage_id), self.name(p["id"]),
                              p["row"], p["col"], expected_round=round_number, stage_confirmed=True, by_balance=True)
        raise Unsupported(f"operator {p['uid']} has no verified sale position")

    def resolve_visible(self, operations, round_number, stage_id, *, screen_tasks=None):
        from .screen.equip import destroy_item

        tasker = self.tasker if screen_tasks is None else screen_tasks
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
                with device_action(self.state, self.save, "destroy", ("temp",)):
                    receipt = destroy_item(tasker, self.reader, index, self.name(loc["piece"].id),
                                           expected_round=round_number)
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
                    receipt = self.sell_owned(p, area, index, stage_id, round_number, screen_tasks=screen_tasks)
                    if not self.track._sell(index):
                        raise Stop(f"sale completed but bookkeeping rejected UID {uid}")
                    if p.get("items"):
                        self.mark_holdings_dirty("temp")
                    if ("sell", "SERVER_MOST_BOND", p["id"]) in self.track.unpredicted:
                        self.state.pending_sale_grant = round_number
                        self.state.tracked_deploy_count_round = None
                    elif area == "board":
                        self.state.tracked_deploy_count_round = round_number
            else:
                raise Unsupported(f"unsupported visible overflow action {operation} for UID {uid}")
            receipts.append({"op": operation, "uid": uid, "receipt": receipt})
            if self.state.pending_sale_grant is not None or self.state.dirty_areas:
                break
        return receipts

    def execute_action(self, a, st):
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
            r = self.sell_owned(p, area, i, st["match"]["stageId"], rnd)
            self.state.sold_bases.append(self.gd.base_id_of(p["id"]))
            if not self.track.apply(a, st):
                r = self.uncertain_receipt(r, a, st)
            elif (event := ("sell", "SERVER_MOST_BOND", p["id"])) in self.track.unpredicted:
                if grant := self.read_direct_hand_gain(st, sale=True, shop_view=r["after"]):
                    self.track.unpredicted.remove(event)
                    r["handGrant"] = grant
                else:
                    self.mark_unknown_sale_grant()
            if p.get("items"):
                self.mark_holdings_dirty("temp")
            if area == "board" and not self.track.unpredicted:
                self.state.tracked_deploy_count_round = rnd
            return r
        if a in (ACT["REFRESH"], ACT["LEVEL"], ACT["FREEZE"]):
            r = shop.change_shop(self.tasker, self.reader, {ACT["REFRESH"]: "refresh", ACT["LEVEL"]: "level", ACT["FREEZE"]: "freeze"}[a],
                                 frozen=(not sh.get("frozen") if isinstance(self.policy, StrongPolicy) else True)
                                 if a == ACT["FREEZE"] else None)
            self.track.apply(a, st)
            if a == ACT["LEVEL"] and r["clicked"]:
                self.state.shop_level = self.reader.shop_level_hint = r["after"]["level"]
                self.state.shop_level_uncertain = False
                self.state.shop_level_round = r["after"]["round"]  # verified receipt: level + 1 in this round
            if a == ACT["REFRESH"] and r["clicked"]:
                if r["before"]["funds"] == r["after"]["funds"]:
                    self.state.tactic_free_refreshes = max(self.state.tactic_free_refreshes - 1, 0)
                if self.hud is not None:
                    self.hud.confirmed(a)
            return r
        if ACT["REWARD"] <= a < ACT["PERSONAL"]:
            raise Unsupported("reward pick (read / select chain not wired)")
        if ACT["PERSONAL"] <= a < ACT["CARD"]:
            raise Unsupported("personal choice (read / select chain not wired)")
        raise Stop(f"unexpected prep action {self.policy_action_name(a)}")

    # ---------- waiting ----------
    def wait_change(self, screen, rnd=None, timeout=600):
        t0 = time.time()
        while time.time() - t0 < timeout:
            time.sleep(3)
            s = self.observe()
            if s != screen:
                return
            if rnd is not None and screen == "preparation":
                observed_round = self._observation.get("round")
                if observed_round is not None and observed_round != rnd:
                    return
        raise Retry(f"screen {screen} did not change in {timeout} s")

    # ---------- main ----------
    def run(self, games: int | None):
        done = 0
        loop = getattr(self.a, "loop", False)
        if self.a.start == "resume" and self.resume_doc is not None:
            self.resume(self.resume_doc)
        start_new = self.a.start in {"new", "restart"}
        restart = self.a.start == "restart"
        returning_home = False
        while returning_home or games is None or done < games:
            screen = "unknown"
            try:
                if restart:
                    self.restart_match()
                    restart = False
                pending = self.state.pending_equipment_reward or {}
                if pending.get("kind") == "command" and self.acting():
                    screen = "equipmentReward"
                else:
                    screen = self.observe()
                    self._shop_open = False
                if screen not in {"battle", "readyWaiting", "unknown"}:
                    self.stop_boss_recording()
                if start_new and not restart and getattr(self.a, "multi", False) and screen in {"unknown", "title", "gameHome", "entrance"}:
                    from .screen.flow import navigate_event_entrance

                    try:
                        navigate_event_entrance(self.tasker, multiplayer=True, launch=screen == "unknown")
                    except RuntimeError as error:
                        raise Stop(str(error)) from error
                    screen = "entrance"
                if screen == "unknown" and not start_new:
                    raise Retry("screen not recognized")
                if returning_home and screen != "matchEnded":
                    if screen not in {"gameHome", "entrance"}:
                        raise Stop(f"Result exit stopped on {screen}")
                    returning_home = False
                    if games is not None and done >= games:
                        return 0
                if start_new:
                    start_new = False
                    if screen not in OPENING_ENTRY_SCREENS and not (getattr(self.a, "multi", False) and screen == "privateRoom"):
                        raise Stop(f"Start a new match from the event entrance or briefing; observed {screen}")
                    self._match_start_owed = True
                    self.new_match(launch=(screen == "unknown"))
                elif (getattr(self.a, "multi", False) and screen in {"privateRoom", "briefing"}
                      and (self.state.mode_id is None or (self._match_start_owed and not self.state.pending_opening))):
                    self.new_multi_match()
                elif self.state.pending_opening and screen in (*MATCH_START_SCREENS, "preparation"):
                    self.finish_opening(screen)
                elif (getattr(self.a, "multi", False) and self.state.mode_id is None
                      and screen in {"strategySelection", "squadSelection", "preparation"}):
                    self.attach_multi_opening(screen)
                elif self._match_start_owed and screen in OPENING_ENTRY_SCREENS:
                    self.new_match()
                elif self._match_start_owed and screen in (*MATCH_START_SCREENS, "preparation"):
                    raise Stop(f"Saved opening is unavailable on {screen}")
                elif screen == "preparation":
                    if self.prep() or self.a.once:
                        return 0
                elif screen == "equipmentReward":
                    self.finish_command_reward(pending, self.state.round)
                elif (self.a.start == "resume" and not done and not self._match_start_owed
                      and screen in {"title", "gameHome", "entrance"}):
                    self.recover_match(screen, resume_saved=True)
                elif loop and screen in OPENING_ENTRY_SCREENS and not self.state.reconnecting:
                    self._match_start_owed = True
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
                elif screen in ("battle", "readyWaiting", "settlement"):
                    observed_round = getattr(self, "_observation", {}).get("round")
                    rnd = observed_round if observed_round is not None else self.state.round
                    if self.hud is not None and rnd is not None:
                        label = {"battle": "开战", "readyWaiting": "等待队友", "settlement": "结算"}[screen]
                        self.hud.phase(self.state.game, rnd, screen, f"第 {rnd} 回合{label}")
                    if self.acting():
                        if observed_round is not None:
                            self.state.round = observed_round
                        timing = self.boss_clock(self.state.round)
                        if screen == "battle" and timing is not None:
                            self.start_boss_recording(self.state.round)
                        self.log({"screen": screen, "round": self.state.round, "decision": "waiting for battle result"})
                        receipt = self.flow("wait-battle", battle_round=self.state.round,
                                            **({"boss_timing": timing} if timing is not None else {}))
                        self.stop_boss_recording()
                        if self.hud is not None and receipt["after"]["screen"] != "disconnect":
                            self.hud.phase(self.state.game, rnd, "settlement", f"第 {rnd} 回合结算")
                    else:
                        self.wait_change(screen)
                elif screen in MATCH_START_SCREENS:
                    raise Stop(f"{screen} reached outside a match start (started by hand?)")
                elif screen == "matchEnded":
                    if not self._match_start_owed:  # a retry after a failed start must not count the game twice
                        final = self.flow("observe")
                        outcome = final.get("result")
                        if self.state.boss_timing and self.state.boss_timing["round"] == self.state.round:
                            self.boss_clock(self.state.round).finish(final)
                        self.screenshot("match-end")
                        self.log({"screen": screen, "round": self.state.round, "decision": "match end", "result": outcome})
                        done += 1
                        self._match_start_owed = True
                        result = (outcome or {}).get("outcome")
                        if self.hud is not None and result in {"completed", "interrupted"}:
                            self.hud.record_result(won=result == "completed", game=self.state.game)
                    if self.acting():
                        returning_home = True
                        self.flow("return-home")
                    elif games is None or done < games:
                        raise Stop("observe mode does not start a match; open one by hand")
                else:
                    raise Unsupported(f"screen {screen}")
            except Stop as e:
                screenshot = self.screenshot("stop")
                self.save()
                self.log({"screen": screen, "decision": "stop", "error": str(e), "screenshot": screenshot})
                print(f"STOP: {e}", flush=True)
                return 2
            except (RuntimeError, ValueError) as e:
                self._shop_open = False
                self.log({"screen": screen, "round": self.state.round, "decision": "retry",
                          "error": f"{type(e).__name__}: {e}"})
                print(f"RETRY: {e}", flush=True)
        return 0


def validate_live_settings(options):
    error = None
    if options.games < 1:
        error = "games must be positive"
    elif options.rescan_holdings or options.board_occupancy_model is not None:
        error = "live holdings reads require tracked positions"
    elif options.entrance_only and (options.start == "resume" or options.loop or options.restart or options.probe):
        error = "entrance_only cannot be combined with resume, loop, restart or probe"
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
    parser.add_argument("--backend", choices=("local", "mcp"), default=None,
                        help="override live.backend (local policy inference or MCP tool call)")
    parser.set_defaults(start="current")
    launch = parser.parse_args()
    a = settings("live")
    if launch.backend is not None:
        a.backend = launch.backend
    a.start = "restart" if launch.start == "new" and a.restart else launch.start
    validate_live_settings(a)
    if a.entrance_only:
        from maa.define import MaaAdbInputMethodEnum

        from .screen.capture import MUMU_PATH, session
        from .screen.flow import navigate_event_entrance

        try:
            screen = session(input_methods=MaaAdbInputMethodEnum.Maatouch,
                             mumu=MUMU_PATH if a.use_mumu else None, log_dir=LOGS / "maa", save_on_error=True)
            navigate_event_entrance(screen.tasker, multiplayer=a.multi, launch=True)
        except (OSError, RuntimeError, ValueError) as error:
            print(f"STOP: {error}", file=sys.stderr)
            raise SystemExit(2) from error
        print("Opened joint simulation" if a.multi else "Opened solo simulation")
        return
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
                log_dir=live.log_dir,
            )
        sys.exit(live.run(None if a.loop else a.games))
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except Stop as error:
        print(f"STOP: {error}", file=sys.stderr)
        raise SystemExit(2) from error
    finally:
        live.stop_boss_recording()
        if live.hud is not None:
            live.hud.close()
        live.backend.close()
        live.sc.close()


if __name__ == "__main__":
    from .live import main as cli
    cli()
