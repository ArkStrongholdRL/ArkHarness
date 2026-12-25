"""MaaFW live session, observation encoding and model instruction adapters."""

import json
import os
import re
import sys
import time
import traceback
from contextlib import nullcontext
from importlib import metadata
from types import SimpleNamespace
from uuid import uuid4
from pathlib import Path

if __name__ == "__main__":
    from .launch import parse_launch

    launch = parse_launch(live=True)
    from .live import main as cli
    raise SystemExit(cli(launch=launch))

from .adb import claim_device, require_online
from .catalog import GAME_DATA, load
from .core.bond_derive import (can_derive_bonds, derive_bonds, disabled_bonds_from_choice,
                               fill_unread_bonds, merge_disabled_bonds)
from .runtime.shop_commands import ShopCommands
from .core.shop_derive import known_upgrade_price, refresh_price
from .core.checkpoint import GameState, latest_session, load_checkpoint, match_ended, restore_track, save_checkpoint
from .adapters.alpha_layout import prepare
from .adapters.profiles import LOG_DIRS
from .adapters.mcp import McpDecisionBackend
from .decision import checkpoint_backend, create_decision_backend, default_policy, resolve_policy
from .core.actions import HAND, TEMP, Ctx
from .core.execution import PrepCutoff, SceneBoundary, device_action, recover_action, SaleNotSent
from .config import ALLIANCE_KEY_ENV, ALLIANCE_KEY_PATTERN, CONFIG, settings
from .paths import ASSETS
from .core.errors import CardNotConfirmed, Stop
from .core.events import Events
from .core.modes import MULTI_MODES
from .runtime.end_turn import LiveEndTurnMixin
from .runtime.ledger import LiveLedgerMixin
from .runtime.opening import LiveOpeningMixin
from .runtime.rewards import LiveRewardMixin
from .planning.rules import Rules
from .core.track import Track
from .core.wave import resolve_leader_names
from .engine import SOLO, engine_for, squad

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT / "logs" / "live"
TIMEOUT_MS = 180_000
LIVE_MODES = {f"mode_single_{level}": level for level in range(1, 21)}


class Live(LiveLedgerMixin, LiveEndTurnMixin, LiveOpeningMixin, LiveRewardMixin, ShopCommands):

    SEED = 0
    _fresh_opening = False
    _prep_timer = None
    _saw_battle = False  # this process watched the battle before the current preparation
    _match_start_owed = False  # the match end was logged and the next match start has not completed yet

    def __init__(self, a):
        self.a = a
        self.events = Events()
        self.choice_source = None
        self.primary_poll = None
        self.mode = a.mode
        backend_name = getattr(a, "backend", None) or "local"
        paths = settings("paths")
        requested = resolve_policy(a.policy, paths.models) if a.policy and backend_name == "local" else None
        if backend_name == "local" and requested is None and a.start != "resume":
            requested = default_policy(paths)
        if requested:
            print(f"正在加载模型 {requested.name}…", file=sys.stderr, flush=True)
        explicit = checkpoint_backend(requested) if requested else None
        self.log_dir = LOGS / explicit.log_subdir if explicit else LOGS
        self.resume_doc = None
        if backend_name in ("mcp", "endpoint"):
            self.log_dir = LOGS / McpDecisionBackend.log_subdir
            if a.start == "resume":
                sources = [self.log_dir, *(LOGS / name for name in LOG_DIRS)]
                source, self.resume_doc = latest_session(sources, multi=a.multi)
                if source and source.parent.parent != self.log_dir:
                    state = self.resume_doc["state"]
                    state["game"] = max(state["game"], max((i for i, _ in self.game_checkpoints()), default=-1) + 1)
                    print(f"MCP 接管 {source.parent.parent.name}/{source.parent.name}，原存档保留。", flush=True)
        elif backend_name == "local" and requested is None and a.start == "resume":
            latest, self.resume_doc = latest_session((LOGS / name for name in LOG_DIRS), multi=a.multi)
            if latest:
                self.log_dir = latest.parent.parent
        elif a.start == "resume":
            self.resume_doc = self.read_checkpoint()
        if backend_name == "local" and explicit is None and self.resume_doc is None:
            explicit = checkpoint_backend(default_policy(paths))
            self.log_dir = LOGS / explicit.log_subdir
        if a.start == "resume":
            require_online(settings("device"))
        saved_policy = None
        if self.resume_doc and backend_name == "local":
            saved_policy = resolve_policy(Path(self.resume_doc.get("policy", paths.fallback_policy)), paths.models)
        if backend_name == "local" and requested is not None and saved_policy is not None and requested != saved_policy:
            raise Stop(f"Saved match uses {saved_policy}. Select the saved weight to resume.")
        self.models_dir = paths.models
        if backend_name == "local":
            self.backend = explicit or checkpoint_backend(saved_policy)
        else:
            self.backend = create_decision_backend(
                backend=backend_name,
                mcp_handler=getattr(a, "mcp_handler", None),
                mcp_command=getattr(a, "mcp_command", None),
                mcp_url=getattr(a, "mcp_url", None),
                mcp_tool=getattr(a, "mcp_tool", "decide_action"),
                endpoint_url=getattr(a, "endpoint_url", None),
                endpoint_model=getattr(a, "endpoint_model", None),
                endpoint_key_env=getattr(a, "endpoint_key_env", None),
                endpoint_format=getattr(a, "endpoint_format", "openai"),
            )
        self.gd = load()
        self.state = GameState()
        if a.start == "attach":
            self.state.game = max((i for i, _ in self.game_checkpoints()), default=-1) + 1
        self._shop_open = False  # the expanded shop was verified and nothing since may have collapsed it
        self._bonds_stale = False  # equipment was worn since the bond bar was last read
        prepare()
        names = self.backend.capabilities.squad_picks
        # The screen names the mode later. A wrong guess here only leaves one more mode in memory.
        saved_mode = self.resume_doc and self.resume_doc["state"].get("mode_id")
        self.squad_records, self.squad_loadouts = squad(names, saved_mode or ("mode_multi_abyss" if a.multi else SOLO))
        self.gd = self.gd.with_squad(self.squad_records)
        self.configure_encoder()
        self.check_policy_width()
        self.rules = Rules(self.gd)
        self.track = Track(self.gd, legacy_equip_snapshot=False)
        if hasattr(self.backend, "on_transcript"):
            self.backend.on_transcript = self.write_transcript
        print("正在连接设备并初始化识别…", file=sys.stderr, flush=True)
        self._connect()
        print("设备已连接，正在识别当前界面…", file=sys.stderr, flush=True)

    # ---------- device ----------
    def _connect(self):
        from maa.define import MaaAdbInputMethodEnum

        from .screen.capture import ADB_ADDRESS, ADB_PATH, MUMU_PATH, session
        from .screen.read import read_json
        self.catalog_dir = GAME_DATA
        screen = session(ADB_PATH, ADB_ADDRESS, read_only=self.mode == "observe",
                         input_methods=MaaAdbInputMethodEnum.Maatouch,
                         mumu=MUMU_PATH if self.a.use_mumu else None, catalog=self.catalog_dir,
                         squad_records=self.squad_records, log_dir=self.log_dir / "maa", save_on_error=True)
        self.controller, self.tasker, self.reader = screen.controller, screen.tasker, screen.reader
        self.reader.shop_report = self.log
        self.reader.shop_log_dir = self.game_dir
        self.reader.board_summons = lambda: {tuple(map(int, key.split(","))) for key, piece in self.track.board.items()
                                             if piece.kind == "token"}
        if self.a.save_battle_layout:
            from .screen.rack_samples import RackSamples
            self.reader.rack_samples = RackSamples(self)
        self.slots = self.reader.slots
        self.stages = read_json(self.catalog_dir / "stages.json")

    def overlay_board(self):
        """The calibration of the board on screen, or None before a stage has been read. Display only."""
        stage = ((getattr(self, "observed", None) or {}).get("match") or {}).get("stageId")
        try:
            return self.board_calibration(stage)
        except Stop:
            return None

    def board_calibration(self, stage_id):
        from .screen.deploy import read_board
        if not isinstance(stage_id, str) or stage_id not in self.stages:
            raise Stop(f"stage is not identified: {stage_id} (no unique terrain match)")
        if self.state.round is not None and self.state.round in (self.gd.boss_round, self.gd.hidden_round):
            board = self.leader_calibration(stage_id)
            if board is None:
                raise Stop(f"no leader preparation calibration for {stage_id}")
            return board
        directory = ASSETS / "calib"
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
        field = "bossRight" if getattr(self, "_observation", {}).get("bossRight") else "bossLeft"
        path = ASSETS / "calib" / f"board.{stage_id.rsplit('_', 1)[-1]}.{field}.json"
        if path.is_file():
            board = read_board(path)
            if board["stageId"] == stage_id and board.get("deployField") == field:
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

    def write_transcript(self, record):
        with open(self.game_dir() / "transcript.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

    def publish(self, kind, command_id=None, **data):
        self.events.emit(kind, self.state.game, self.state.round, command_id, **data)

    def report_incident(self, error, screenshot=None):
        stop = getattr(self, "stop_event", None)
        if not self.events.wants("incident") or (stop and stop.is_set()):
            return
        import traceback
        from dataclasses import asdict
        from .core.checkpoint import snapshot_holdings

        try:
            snapshot = dict(state=asdict(self.state), track=snapshot_holdings(self.track))
        except Exception:
            snapshot = {}
        self.publish("incident", error=str(error), traceback="".join(traceback.format_exception(error)),
                     screen=getattr(self, "facts", {}).get("screen"), screenshot=screenshot,
                     start=self.a.start, **snapshot)

    def log(self, row: dict):
        row = {"t": time.time(), "mode": self.mode, **row}
        with open(self.game_dir() / "decisions.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
        if "commandId" in row and "result" in row:
            self.events.emit("receipt", self.state.game, row.get("round", self.state.round), row["commandId"],
                             action=row.get("actionId"), result=row["result"])
        else:
            self.publish("diagnostic", row=row)
        print(json.dumps({k: row[k] for k in row if k in ("screen", "round", "decision", "action", "result", "error", "fieldCheck", "screenshot")},
                         ensure_ascii=False, default=str), flush=True)

    def save(self):
        save_checkpoint(self.game_dir() / "state.json", self.state, self.track, self.backend.checkpoint_ref())

    def read_checkpoint(self):
        strict = settings("device").controller == "macos"
        for _, directory in self.game_checkpoints():
            path = directory / "state.json"
            if path.exists():
                if strict and match_ended(directory):
                    break
                return load_checkpoint(path)
        if strict:
            raise Stop("未找到可以继续的本地对局。")
        return None

    def resume(self, doc):
        saved = dict(doc["state"])
        # A previous agent's end command is not authorization for a new MCP session.
        # Preserve the interrupted layout for reconciliation before the next decision.
        if isinstance(getattr(self, "backend", None), McpDecisionBackend):
            saved.pop("end_round", None)
        for key in ("blocked_level_offer", "blocked_board_sales", "blocked_hand_sales", "bot_self", "layout_rng"):
            saved.pop(key, None)
        if pager := saved.pop("pending_pager", None):
            saved.setdefault("pending_equipment_reward", {**pager, "kind": "chess", "effect": "use_equip_spe_goods_first_bond"})
        if stage := getattr(self.a, "stage", None):
            saved["stage_id"] = stage
        saved.pop("tracked_deploy_count_round", None)
        saved.pop("dirty_rack_slot", None)
        pending_pairs = saved.pop("pending_board_merges", None)
        # A legacy checkpoint may contain a speculative elite. Keep the last
        # observed UIDs and equipment as hints until the roster is rebuilt.
        if pending_pairs and len(pending_pairs) == 1 and pending_pairs[0].get("before"):
            doc = {**doc, "track": pending_pairs[0]["before"]}
        if saved.pop("pending_sale_grant", None) is not None or pending_pairs:
            saved["dirty_areas"] = sorted(set(saved.get("dirty_areas", ())) | {"hand", "board", "temp"})
            saved["dirty_rack_slots"] = []
            saved["dirty_hand_slots"] = []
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

    def stop_frame(self):
        """Prefer a device failure frame, otherwise retain the last cached device image in on_error."""
        try:
            from datetime import datetime
            from PIL import Image
            since = getattr(self, "_step_started", None)  # before the first step, older files belong to past runs
            folder = self.log_dir / "maa" / "on_error"
            recent = []
            if since is not None:
                for path in folder.glob("*.png"):
                    try:
                        modified = path.stat().st_mtime
                    except OSError:
                        continue
                    if modified >= since:
                        recent.append((modified, path))
            for _, path in sorted(recent, reverse=True):
                try:
                    with Image.open(path) as image:
                        if image.size == (4, 4):  # ArkLive's data-only routing controller
                            continue
                        image.verify()
                    return path.relative_to(self.log_dir).as_posix()
                except (OSError, SyntaxError):
                    continue
            image = self.controller.cached_image
            if image is None or image.size == 0 or image.shape[:2] == (4, 4):
                return None
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"{datetime.now():%Y.%m.%d-%H.%M.%S.%f}_DeviceCache.png"
            Image.fromarray(image[:, :, ::-1]).save(path, compress_level=1)
            return path.relative_to(self.log_dir).as_posix()
        except Exception as e:  # noqa: BLE001 — a missing frame must not hide the stop reason
            print(f"stop frame unavailable: {e}", flush=True)
            return None

    # ---------- screen ----------
    def observe(self):
        from .screen.flow import observe_snapshot
        from .screen.state import LIVE_SCREENS
        self._observation = observe_snapshot(self.tasker)
        screen = self._observation["screen"]
        return LIVE_SCREENS.get(screen, "transition" if screen == "transition" else "unknown")

    def read(self, *, screen_tasks=None, entry="ReadScreen", shop_update=None):
        state = self.read_observation(screen_tasks=screen_tasks, entry=entry, shop_update=shop_update)
        self.apply_observation(state)
        return state

    def read_observation(self, *, screen_tasks=None, entry="ReadScreen", shop_update=None):
        tasker = self.tasker if screen_tasks is None else screen_tasks
        from .screen.read import read_screen
        self.reader.shop_level_hint = None if self.state.shop_level_uncertain else self.state.shop_level
        self.reader.shop_state = self.state
        self.reader.band_id_hint = None if self.state.command_price_unknown else self.state.band_id
        disabled = (self.state.incomplete_bonds if self.state.mode_id in MULTI_MODES
                    else self.state.addon_disabled_bonds)
        self.reader.visi_disabled_hint = "visiShip" in (disabled or ())
        return read_screen(tasker, self.reader, entry=entry, shop_update=shop_update)

    def apply_observation(self, state):
        if stage := state["match"].get("stageId"):
            self.state.stage_id = self.reader.stage_hint = stage
        elif self.state.stage_id and state["match"].get("round") is not None:
            # The terrain template is covered by operators standing on it; the map cannot change inside a match.
            state["match"]["stageId"] = self.state.stage_id
        own = state["self"]
        shop = own["shop"]
        if (self.reader.shop_level_hint is None and not shop.get("levelPreview")
                and shop.get("slots") and type(shop.get("level")) is int):
            level, rnd = shop["level"], state["match"]["round"]
            if self.state.shop_level_uncertain and self.state.shop_level is not None and level not in (
                self.state.shop_level, self.state.shop_level + 1,
            ):
                raise RuntimeError(f"Unexpected shop level {level} after an interrupted upgrade from {self.state.shop_level}")
            if self.state.shop_level_uncertain and self.state.shop_level is not None and self.state.shop_level != level:
                self.state.shop_level_round = self.state.pending_upgrade_round or rnd
            self.note_upgrade_result(rnd, level, own.get("funds"))
            self.state.shop_level = self.reader.shop_level_hint = level
            self.state.shop_level_uncertain = False
            self.state.pending_upgrade_round = None

    def flow(self, action, *, screen_tasks=None, **kw):
        from .screen.flow import execute
        tasker = self.tasker if screen_tasks is None else screen_tasks
        return execute(tasker, self.slots, action, self.catalog_dir, kw.pop("bond", None), TIMEOUT_MS, **kw)

    def configure_encoder(self):
        self.backend.configure(self.gd)

    def check_policy_width(self):
        self.backend.check_width()

    def supports_mode(self, mode_id):
        low, high = self.backend.capabilities.regulation
        level = LIVE_MODES.get(mode_id)
        return mode_id in MULTI_MODES or (level is not None and low <= level <= high)

    def use_mode(self, mode_id):
        if not mode_id:
            raise Stop("尚未识别本局规程，且没有可用的模式记录")
        if mode_id not in LIVE_MODES and mode_id not in MULTI_MODES:
            raise Stop(f"Harness supports regulation 1–20 or joint modes; screen reports {mode_id}")
        # Keep existing sessions on 10–20 resumable. Lower levels are opt-in per adapter.
        if mode_id in LIVE_MODES and LIVE_MODES[mode_id] < 10 and not self.supports_mode(mode_id):
            low, high = self.backend.capabilities.regulation
            raise Stop(f"Adapter supports regulation {low}–{high}; screen reports {mode_id}")
        if mode_id != self.gd.mode_id:
            self.gd = self.gd.for_mode(mode_id)
            self.configure_encoder()
            self.rules = Rules(self.gd)
            self.track.gd = self.gd
            self.check_policy_width()
        self.state.mode_id = mode_id
        self.reader.mode_id_hint = mode_id
        stages = self.gd.mode.get("stages") or ()
        if len(stages) == 1:
            self.reader.stage_hint = self.state.stage_id = stages[0]

    def probe(self) -> dict:
        """Check the real device and available prerequisites with zero input."""
        if settings("device").controller == "macos":
            from .screen.flow import observe_snapshot
            snapshot = observe_snapshot(self.tasker)
            if self.controller.stop.is_set():
                raise Stop("无法读取游戏窗口，请检查窗口尺寸和屏幕录制权限。")
            if snapshot["screen"] == "unknown":
                print("已连接游戏，未识别到卫戍协议界面。请切换到个人模拟入口后再检查。", file=sys.stderr)
        else:
            snapshot = self.flow("observe")
        result = {"screen": snapshot, "supportedRegulation": list(self.backend.capabilities.regulation),
                  "adapter": self.backend.capabilities.describe(),
                  "engine": {"core": metadata.version("arkguardrl-core"),
                             "gameData": self.gd.raw["config"]["version"]["id"]},
                  "screenCatalog": str(self.catalog_dir),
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
            result["modeSupported"] = self.supports_mode(result["mode"])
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
        S["deployCount"] = self.track.deployed_chess_count()
        if virtual := self.deferred():
            for i, piece in enumerate(S["hand"]):
                if piece and piece["uid"] in virtual:
                    row, col, direction = virtual[piece["uid"]]
                    S["board"].append(dict(piece, row=row, col=col, dir=direction))
                    S["hand"][i] = None
            S["deployCount"] += len(virtual)
            holdings_changed = True  # the screen's bond counts do not include them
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
            if self.state.incomplete_bonds is not None:
                M["disabledBonds"] = self.state.incomplete_bonds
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
        if (self.track.unknown_rack and self.track._handslot("item") < 0
                and not (shop.get("rewardPending") or shop.get("rewardOffer"))):
            for offer in shop.get("slots") or ():
                if offer and offer.get("kind") == "item":
                    offer["sold"] = True
        for row, (game, rnd, held) in list(self._full_rows.items()):
            count = sum(map(bool, S[row][:TEMP if row == "temp" else HAND]))
            if (game, rnd) != (self.state.game, M.get("round")) or count < held:
                del self._full_rows[row]
                continue
            if shop.get("rewardPending") or shop.get("rewardOffer"):
                continue  # A refused paid purchase must not mark free choices as sold.
            self._full_rows[row] = (game, rnd, count)
            for offer in shop.get("slots") or ():
                if offer and offer.get("kind") == ("item" if row == "temp" else "chess"):
                    offer["sold"] = True
        if loadouts := getattr(self, "squad_loadouts", None):
            # An adapter can request a banned or unavailable operator. Only expose observed slots.
            rows = (S["hand"], S["board"], S["temp"], shop.get("slots"), (shop.get("rewardOffer") or {}).get("slots"))
            seen = {self.gd.base_id_of(p["id"]) for row in rows for p in row or () if p and p.get("id")}
            S["diy"] = {key: pick for key, pick in loadouts.items() if key in seen}
        if shop.get("upgradePrice") is None:
            shop["upgradePrice"] = known_upgrade_price(self.gd.mode, self.state, shop.get("level"), M.get("round"))
        if refused := self.refused_upgrade_price(M.get("round"), shop.get("level"), S.get("funds"), shop["upgradePrice"]):
            shop["upgradePrice"] = max(shop["upgradePrice"] or 0, refused)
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
        return st

    def io_preview(self):
        rnd = self.state.round
        self._preview_start = time.perf_counter()
        self._bounties = self.track.active_bounties(rnd)
        self.facts.update(leaderPreview=rnd in (self.gd.boss_round, self.gd.hidden_round),
                          bountyPreview=bool(self._bounties))

    def io_preview_panel(self, scroll):
        self._panel = self.flow("inspect-enemies", scroll_preview=scroll, inspection_reader=self.reader,
                                expected_round=self.state.round)

    def io_preview_encode(self):
        rnd = self.state.round
        leader = self.facts["leaderPreview"]
        r, s, bounties = self._panel, self.observed, self._bounties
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
        factions = s["match"].get("factions")
        p = engine_for(self.gd.mode_id).preview(rnd, kinds, boss_id, bounties, factions, partial=True)
        if p["preview"] is None:
            self.log({"screen": "preparation", "round": rnd, "decision": "enemy preview skipped",
                      "result": {"reason": "no template pick matches", "kinds": kinds}})
            self.state.preview, self.state.preview_round = [], rnd
            return
        self.state.preview, self.state.preview_round = p["preview"], rnd
        self.log({"screen": "preparation", "round": rnd, "decision": "enemy preview",
                  "result": {"kinds": kinds, "ambiguousNames": ambiguous, "template": p["templateId"],
                             "enemyCounts": [(e["enemyKey"], e["count"]) for e in p["preview"]],
                             "approx": bool(p.get("approx")), "partial": bool(p.get("partial")),
                             "factionFallback": bool(p.get("factionFallback")), "factions": factions}})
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
        command_id = uuid4().hex
        rnd = st["match"].get("round")
        self.events.emit("observation", self.state.game, rnd, command_id, state=st, phase=kind)
        telemetry = {} if self.events.wants("decision") or self.choice_source else None
        view = self.backend.model_view(st, self.state)
        prediction = self.backend.decide(
            view, kind, ctx=self._ctx(kind), preview=self.state.preview, state=self.state,
            save=self.save, telemetry=telemetry,
            overrides=bool(getattr(self.a, "overrides", False)),
            preferred_fn=self.preferred_prep_action, only=only, selected_uid=selected_uid,
        )
        action, row = prediction
        self.command = prediction.command
        if self.command["name"] == "end":
            self.model_state = view
        row["commandId"] = command_id
        caps = self.backend.capabilities
        if self.choice_source and "cardVote" in caps.controls and telemetry.get("voteActions"):
            original = action
            action, source = self.choice_source.choose(st, telemetry, original)
            self.command = self.backend.card_command(action)
            row.update(proposedActionId=original, actionId=action, action=self.backend.action_name(action),
                       decisionSource=source)
        row["command"] = self.command
        public = {key: value for key, value in (telemetry or {}).items() if key in caps.outputs}
        self.events.emit("decision", self.state.game, rnd, command_id, phase=kind, state=st,
                         action=action, command=self.command, telemetry=public)
        return action, row

    # ---------- match start ----------
    def start_prep_timer(self, rnd, entered_at):
        key = (self.state.game, rnd)
        if type(rnd) is not int or str(rnd) not in self.gd.mode["rounds"]:
            return
        if self._prep_timer is None or self._prep_timer[0] != key:
            self._prep_timer = (key, entered_at)
        if self.state.mode_id in MULTI_MODES:
            seconds = self.gd.mode["rounds"][str(rnd)]["prepTime"]
            previous = self.state.prep_expires_at
            # Joined mid-preparation (resume or reconnect) with no saved expiry: the time left is unknown.
            if not (self._saw_battle or self._fresh_opening) and (self.state.clock_round != rnd or previous is None):
                self.state.disarm_prep_clock()
                return
            self.state.arm_prep_clock(rnd, self._prep_timer[1], seconds)
            if previous != self.state.prep_expires_at:
                self.save()

    def io_read(self, entry, bonds=False):
        self.facts["screen"] = "preparation"
        self._prep_start = time.perf_counter()
        update = (self.observed, self.gd.mode, bonds) if entry in ("Screen.ReadShopUpdate", "Screen.ReadRefreshedShop") else None
        self.observed = s = self.read(entry=entry, shop_update=update)
        if bonds or update is None:
            self._bonds_stale = False
        rnd = s["match"]["round"]
        self.state.round = rnd
        if self.state.mode_id is None:
            self.use_mode(s["config"].get("modeId"))
        self.start_prep_timer(rnd, self._prep_start)
        self.apply_round_promotions(rnd)
        if entry in ("Screen.ReadShopUpdate", "Screen.ReadRefreshedShop"):
            self._shop_open = True  # both of its observations require the open rack
        self.settle_purchase(s)  # this read shows a click made before the cutoff, so record it first
        self.state.check_prep_time("read")
        shop = s["self"]["shop"]
        pending = self.state.pending_mimic_recruit or {}
        self._collapsed = None
        self.facts.update(
            expanded=self._shop_open, levelPreview=bool(shop.get("levelPreview")), upgradePending=self.state.shop_level_uncertain,
            upgradeCurrent=self.state.pending_upgrade_round is not None and self.state.pending_upgrade_round == rnd,
            layout=bool(self.state.layout_step or self.state.layout_before),
            mimic=bool(pending), mimicKnown=bool(pending.get("id")), mimicCurrent=pending.get("round") == rnd,
            untracked=self.state.holdings_round is None and not self._fresh_opening,
            rewardVisible=bool(shop.get("rewardOffer")), rewardPending=bool(shop.get("rewardPending")),
            equipmentReward=bool(self.state.pending_equipment_reward), paidShop=shop.get("rewardPhase") is False,
        )

    def io_ledger(self):
        rnd = self.state.round
        if self.state.end_round != rnd:
            self.state.end_round = None
        self.facts.update(ending=self.state.end_round == rnd, started=self.state.prep_round == rnd,
                          previewed=self.state.preview_round == rnd, noBand=not self.state.band_id,
                          noLp=self.state.lp0 is None, boardDirty="board" in self.state.dirty_areas,
                          dirty=bool(self.state.dirty_areas or self.track.hand_refill_slots()),
                          rackRefill=self.track.rack_needs_refill())

    def io_commander(self):
        self.state.band_id = self.command_band()

    def io_lp(self):
        if self.state.lp0 is None:
            self.state.lp0 = self.gd.start_lp(self.state.band_id)

    def io_holdings(self):
        board = self.board_calibration(self.observed["match"]["stageId"])
        self._holdings = self.refresh_holdings(self.observed, board, shop_view=self._collapsed, read_plan=self._read_plan)
        if not self.facts["holdingsApplied"]:
            return
        self.state.actions, self.state.freezes, self.state.sold_bases = 0, 0, []
        self.state.start_uids = sorted(self._uids())
        self._preview_ms = 0
        self.save()

    def io_preview_elapsed(self):
        self._preview_ms = round((time.perf_counter() - self._preview_start) * 1000)

    def io_plan(self):
        rnd = self.state.round
        self.facts["expanded"] = self._shop_open
        self.state.prep_round = rnd
        self.log({"screen": "preparation", "round": rnd, "decision": "prep start",
                  "result": {**self._holdings, "previewMs": self._preview_ms,
                             "prepMs": round((time.perf_counter() - self._prep_start) * 1000)}})
        self.save()

    def io_dirty(self, force=False):
        self.refresh_dirty_holdings(self.observed, shop_view=self._collapsed, force=force)
        self.facts["expanded"] = self._shop_open
        if force:
            self.facts["fullScan"] = self.facts["holdingsApplied"]

    def io_rack_refill(self):
        self.mark_rack_slots(None)
        self.facts["dirty"] = True

    def io_board_observation(self):
        # Reuse offers and the receipt's balance, never the image from before the move or sale.
        self.reader.preparation_frame = (None, None)
        self.facts.update(screen="preparation", dirty=bool(self.state.dirty_areas or self.track.hand_refill_slots()),
                          rackRefill=self.track.rack_needs_refill())
        self._bonds_stale = True  # the move may have been made with the shop open, so nothing reread the bond bar
        self.observed["self"]["deployCount"] = self.track.deployed_chess_count()

    def preparation_view(self, *, holdings_changed=False):
        st = self.screen_state(self.observed, preparation=True,
                               holdings_changed=holdings_changed or self._bonds_stale)
        if "deployTiles" in self.backend.capabilities.inputs:
            from .planning.layout import calibrated_layout_tiles, layout_tiles, tile_key
            stage = st["match"]["stageId"]
            board = self.board_calibration(stage)
            st["self"]["deployField"] = board.get("deployField", "normal")
            tiles = layout_tiles(self.stages[stage], st["self"]["deployField"])
            calibrated = {tile_key(tile) for tile in calibrated_layout_tiles(board)}
            st["self"]["deployTiles"] = {key: kind for key, kind in tiles.items() if key in calibrated}
        return st

    def io_field_window(self):
        self.facts.update(pendingField=bool(self.deferred()), fieldDue=self.low_prep_time(),
                          handFull=all(self.track.hand))

    def io_flush_field(self, reason):
        self.log({"screen": "preparation", "round": self.state.round, "decision": "field pending",
                  "reason": reason, "deferred": sorted(self.deferred()),
                  "estimatedSecondsLeft": self.state.prep_seconds_left()})
        self.flush_deferred()
        self.facts.update(expanded=self._shop_open, handRefill=bool(self.track.hand_refill_slots()))

    def io_decide(self):
        self.state.check_prep_time("decide")
        self.model_state = st = self.preparation_view(holdings_changed=not self._shop_open)
        self.action, self.row = self.decide(st, "prep")
        history = self.state.move_history
        name = self.command["name"]
        if history and history[-1]["round"] != self.state.round:
            history.clear()
        if name in ("move", "g.move"):
            position = {**self.track.move_position(),
                        "deferred": sorted([uid, *tile] for uid, tile in self.deferred().items())}
            self._move_request = {"round": self.state.round, "position": position,
                                  "uid": self.command["uid"], "to": self.command["to"],
                                  "dir": self.command.get("dir")}
            visits = history.count(self._move_request)
        else:
            history.clear()
            visits = 0
        self.facts.update(command=name, moveVisits=visits)

    def io_move_cycle(self):
        self.command = {"name": "ready"}
        self.row.update(decision="move cycle", proposedCommand=self.row["command"],
                        proposedAction=self.row.get("action"), command=self.command, action="ready")
        self.row["proposedActionId"] = self.row.pop("actionId", None)
        self.facts.update(command="ready")

    def io_target(self):
        uid = self.command["itemUid"]
        self.log({**self.row, "itemUid": uid, "result": "selected"})
        self.state.actions += 1
        action, self.row = self.decide(self.model_state, "target", selected_uid=uid)
        self.facts.update(cancel=self.command["name"] == "cancel", command=self.command["name"])

    def io_cancel(self):
        self._receipt("cancelled")

    def io_confirm(self):
        input(f"round {self.state.round}: {self.command}. Enter to continue: ")

    def _receipt(self, result):
        self.state.actions += 1
        self.save()
        self.log({**self.row, "result": result})

    def io_ready(self):
        self.flush_deferred()
        self.log({**self.row, "result": self.ready_battle(self.model_state)})
        self.facts["screen"] = "battle"

    def io_destroy(self):
        self._receipt([self.remove_visible("destroy", self.command["uid"], self.state.round,
                                           self.model_state["match"]["stageId"])])

    def io_equip(self):
        operation = {"item": self.command["itemUid"], "target": self.command["targetUid"]}
        if "replaceSlot" in self.command:
            carrier = self.track._loc_by_uid(operation["target"])["piece"]
            operation["replace"] = carrier.items[self.command["replaceSlot"]].uid
        board = self.board_calibration(self.model_state["match"]["stageId"])
        receipt = self.apply_equipment(operation, board, self.state.round)
        equipment = self._equipment
        blockers = self._shop_read_blockers()
        kept = equipment.execution.attaches and equipment.replace is None and not blockers
        if not kept:
            receipt["reread"] = blockers or ["consumed or replaced"]
        self._receipt(receipt)
        # Wearing an item leaves the offers and funds alone. Only the bond counts move, and the ledger has those.
        self.facts["shopKept"] = kept
        self._bonds_stale = self._bonds_stale or kept

    def io_move(self):
        if self.defer_move():
            self.state.move_history.append(self._move_request)
            del self.state.move_history[:-12]
            self._receipt({"deferred": True, "uid": self.command["uid"], "to": self.command["to"]})
            return
        virtual, to = self.deferred(), self.command.get("to") or {}
        if self.command["uid"] in virtual or any(
                (row, col) == (to.get("row"), to.get("col")) for row, col, _ in virtual.values()):
            self.flush_deferred()  # this move needs the screen to match what the policy saw
        receipt = self.execute_move(self.command)
        self.state.move_history.append(self._move_request)
        del self.state.move_history[:-12]
        self._receipt(receipt)

    def execute_move(self, command):
        from .screen.board.layout import execute_model_move
        board = self.board_calibration(self.observed["match"]["stageId"])
        chained = getattr(self.state, "_board_open", False)  # the previous input was a move: skip navigation
        with device_action(self.state, self.save, "layout", ("hand", "board")):
            receipt = execute_model_move(self.tasker, self.reader, board, self.track, command, self.state.round,
                                         on_placement=self.log_placement, chained=chained)
            self._shop_open = False
        self.state._board_open = True
        return receipt

    # ---------- deferred fielding ----------
    # Fielding only switches bonds on; it moves no layers. So during preparation an operator is fielded on paper:
    # the ledger keeps it in the hand, as on screen, the policy's view shows it on the board, and the end-turn layout
    # drags it once, straight to its final tile.
    def deferred(self) -> dict:
        data = self.state.deferred_field
        if not data or data["round"] != self.state.round:
            return {}
        held = {piece.uid for piece in self.track.hand if piece}
        return {int(uid): tile for uid, tile in data["units"].items() if int(uid) in held}

    def low_prep_time(self) -> bool:
        left = self.state.prep_seconds_left()
        if left is None:
            return self.state.mode_id in MULTI_MODES  # a timed round with an unknown clock: field right away
        # The first recognized prep frame can lag the server by a full transition.
        # Move queued operators earlier without ending the turn or shortening the input deadline.
        return left <= 25 + 3 * len(self.deferred())

    def defer_move(self) -> bool:
        """Apply a move to the policy's view only, when nothing on screen has to change for it."""
        uid, to = self.command["uid"], self.command.get("to") or {}
        loc = self.track._loc_by_uid(uid)
        if not loc or loc["area"] != "hand" or loc["piece"].kind != "chess":
            return False
        virtual = self.deferred()
        if to.get("area") == "hand" and uid in virtual:
            del virtual[uid]
        elif to.get("area") == "board" and f"{to['row']},{to['col']}" not in self.track.board:
            piece = loc["piece"]
            if uid not in virtual and (
                    self.low_prep_time()
                    or self.track._placeable_tokens(piece.id)  # fielding a summoner puts its summons in the hand
                    or not (self.gd.chess(piece.id) or {}).get("bonds")):  # its bonds cannot be derived
                return False
            target = (to["row"], to["col"])
            holder = next((other for other, (row, col, _) in virtual.items()
                           if other != uid and (row, col) == target), None)
            if holder is not None:  # swap with another deferred operator, or send it back to the hand
                if uid in virtual:
                    virtual[holder] = virtual[uid]
                else:
                    del virtual[holder]
            virtual[uid] = [*target, self.command.get("dir") or "RIGHT"]
        else:
            return False
        self.state.deferred_field = {"round": self.state.round,
                                     "units": {str(key): tile for key, tile in virtual.items()}}
        self.save()
        return True

    def flush_deferred(self):
        """Field on screen what has only been fielded on paper."""
        for uid, (row, col, direction) in self.deferred().items():
            self.execute_move({"name": "move", "uid": uid, "to": {"area": "board", "row": row, "col": col},
                               "dir": direction})
        self.observed["self"]["deployCount"] = self.track.deployed_chess_count()

    def io_end(self):
        self.begin_end(self.model_state, self.row)

    def io_end_resume(self):
        self.begin_end(self.backend.model_view(self.preparation_view(), self.state),
                      {"screen": "prep", "round": self.state.round, "decision": "end recovery"})

    def command_band(self):
        from .screen.command import identify_commander
        band = identify_commander(self.tasker)
        if not band:
            raise Stop("No commander portrait matched on the preparation HUD")
        return band

    def owned(self, i):
        """Owned row i in the encoder's order (hand 0-9, temp 10-14, board in reading order)."""
        t = self.track.to_screen()["self"]
        rows = (t["hand"] + [None] * HAND)[:HAND] + (t["temp"] + [None] * TEMP)[:TEMP] + t["board"]
        return rows[i] if i < len(rows) else None, ("hand" if i < HAND else "temp" if i < HAND + TEMP else "board"), i

    def name(self, pid):
        rec = self.gd.chess(pid) or self.gd.item(pid) or self.gd.token(pid) or {}
        return rec.get("name") or pid

    # ---------- waiting ----------
    def io_snapshot(self):
        self._shop_open = False
        entered_at = time.perf_counter()
        screen = self.observe()
        self._snapshot_at = entered_at
        if screen == "preparation":
            self.start_prep_timer(self._observation.get("round"), entered_at)
        self.facts.update(screen=screen, opening=bool(self.state.pending_opening), noBand=not self.state.band_id,
                          jointOpening=(self.state.pending_opening or {}).get("modeId") in MULTI_MODES,
                          noMode=self.state.mode_id is None, reconnecting=self.state.reconnecting,
                          counted=self._match_start_owed, ownTurn=self._observation.get("ownTurn", False))

    def io_stop(self, reason):
        raise Stop(f"{reason} ({self.facts.get('screen')}, round {self.state.round})")

    def io_interrupt(self):
        self.flow("interrupt-match", confirm_interrupt=True)
        self.facts["start"] = "new"

    def io_multi_launch(self, entry):
        from .screen.flow import navigate_event_entrance
        navigate_event_entrance(self.tasker, entry, multiplayer=True)
        self.facts["screen"] = "entrance"

    def io_begin(self):
        if self.facts["start"] == "resume" and settings("device").controller == "macos":
            raise Stop("游戏入口没有可恢复的对局。若要开始新局，请使用 --new。")
        self._match_start_owed = True
        self.facts.update(start="current", loop=self.a.loop)

    def io_phase_entry(self, entry, override=None):
        from .screen.session import run
        if entry == "Multi.PrivateOpen" and self.a.room != "manual":
            self.enter_room()
        if entry == "Multi.PrivateOpen" and self.a.search:
            entry = "Multi.PrivateSearch"
        result = run(self.tasker, entry, override)
        self.facts["phaseNode"] = result.last
        if result.last == "Scene.MultiRestrictionNotice":
            raise Stop("游戏提示将限制联合模拟，已停止匹配，请查看游戏内通知")
        if not result.succeeded or result.last == "Observe.UnexpectedScreen":
            if (result.last == "Observe.UnexpectedScreen" and "Entry.OpenTerminal" in result.names
                    and "Entry.OpenRequestedEvent" not in result.names):
                raise Stop("从主页打开终端后未识别到「卫戍协议」入口或可处理的弹窗")
            raise Stop(f"Could not enter {entry}")

    def enter_room(self):
        """Create or join an alliance room. A room or briefing already on screen passes straight through."""
        from .screen.session import run
        branch = {"create": "Scene.CreateAlliance", "join": "Scene.JoinAlliance"}[self.a.room]
        result = run(self.tasker, "Multi.RoomOpen", {branch: {"enabled": True}})
        if not result.finished("Lifecycle.PrivateRoom", "Lifecycle.Briefing"):
            action = "创建" if self.a.room == "create" else "加入"
            raise Stop(f"{action}同盟后未进入房间（密钥无效、房间已满或界面异常），停在 {result.last or 'Multi.RoomOpen'}")

    def io_flow(self, command):
        self.flow(command)

    def io_recover(self):
        self.state.reconnecting = True
        self._saw_battle = self._fresh_opening = False
        self.save()
        receipt = self.flow("recover-match", expected_round=self.state.round)
        self.state.reconnecting = False
        self.save()
        self.log({"screen": self.facts["screen"], "round": self.state.round,
                  "decision": "reconnect", "result": receipt})

    def io_phase(self):
        screen = self.facts["screen"]
        rnd = self._observation.get("round") or self.state.round
        self.state.round = rnd
        self.publish("phase", phase=screen, observed=True,
                     leader=rnd is not None and rnd in (self.gd.boss_round, self.gd.hidden_round))

    def io_battle(self):
        self._saw_battle = True
        self.state.disarm_prep_clock()
        rnd = self.state.round
        self.log({"screen": self.facts["screen"], "round": rnd, "decision": "waiting for battle result"})
        from .screen.flow import wait_battle_result
        receipt = wait_battle_result(self.tasker, self.slots["buttons"], rnd, TIMEOUT_MS, self.boss_clock(rnd))
        if receipt is None:
            self.save()
            return
        self.publish("phase", phase=receipt["after"]["screen"], battleEnded=True)
        # The battle exit already identified the screen, so preparation needs no second snapshot.
        self._battle_exit = receipt["after"], time.perf_counter()
        self.facts["afterBattle"] = receipt["after"]["screen"] == "preparation"

    def io_after_battle(self):
        self._shop_open = False
        self._observation, self._snapshot_at = self._battle_exit
        self.start_prep_timer(self._observation.get("round"), self._snapshot_at)
        self.facts.update(afterBattle=False, screen="preparation")

    def io_result(self):
        final = self._observation
        outcome = final.get("result")
        if self.state.boss_timing and self.state.boss_timing["round"] == self.state.round:
            self.boss_clock(self.state.round).finish(final)
        self.screenshot("match-end")
        self.log({"screen": "matchEnded", "round": self.state.round, "decision": "match end", "result": outcome})
        self._completed += 1
        self._match_start_owed = True
        # A finite batch may start another match only after a counted result.
        # io_begin restores the usual reconnect behavior for the new match.
        limit = self._games is not None and self._completed >= self._games
        self.facts.update(limit=limit, loop=not limit, start="current")
        self.publish("match_result", result=outcome)

    def io_watch(self, entry, message=None):
        from .screen.live_bridge import wait_for_entry
        if message:
            print(message, flush=True)
        wait_for_entry(self.tasker, entry, self.facts["screen"], self.state.round or self._observation.get("round"))

    def _can_checkpoint(self):
        return self.facts["start"] != "attach" and (
            self.a.start != "resume" or self.resume_doc is not None or self.state.mode_id or self.state.round
        )

    def run(self, games: int | None, *, stop_event=None):
        from .screen.board.layout import LayoutUnverified
        from .screen.deploy import DirectionPickerMissing
        from .screen.live_bridge import dispatch
        layout_recoveries, sale_recoveries, card_recoveries = {}, {}, {}
        self.stop_event = stop_event
        if stop_event is not None:
            from .screen.device.stopper import stop_on
            # Stop inside the running step instead of waiting for it to end; a drag in progress finishes first.
            self._stopper = stop_on(self.tasker, stop_event)
        if self.resume_doc is not None:
            self.resume(self.resume_doc)
            if self.primary_poll and not self.state.pending_opening:
                self.primary_poll.start()
        self._games, self._completed = games, 0
        self.facts = dict(start=self.a.start, hasCheckpoint=self.resume_doc is not None,
                          loop=self.a.loop, multi=self.a.multi,
                          confirm=self.mode == "confirm",
                          limit=False, previous=None, collected=False, fullScan=False, layoutInterrupted=False,
                          afterBattle=False, blind=False, ownTurn=False)
        try:
            while self.facts["previous"] != "Live.Done":
                if stop_event is not None and stop_event.is_set():
                    print("已在任务边界停止", flush=True)
                    return 0
                pending = self.state.pending_equipment_reward or {}
                self.facts.update(screen="unknown", rewardKind=pending.get("kind"), rewardEffect=pending.get("effect"))
                self._step_started = time.time()
                try:
                    self.facts["previous"] = dispatch(self, "Live.Step", self.facts)
                except LayoutUnverified as error:
                    # Never replay a gesture. Return to the scene dispatcher with
                    # the interrupted step intact so Recovery can reconcile it.
                    step = self.state.layout_step
                    key = (self.state.game, self.state.round)
                    attempts = layout_recoveries.get(key, 0)
                    if (not step or step["round"] != self.state.round or self.state.pending_action
                            or attempts >= 2 or (stop_event is not None and stop_event.is_set())):
                        raise
                    missing_picker = (isinstance(error.__cause__, DirectionPickerMissing)
                                      and step["target"] is not None and step["source"] != step["target"]
                                      and self.state.end_round == self.state.round)
                    if not (self.a.lenient or missing_picker):
                        raise
                    layout_recoveries[key] = attempts + 1
                    # A placement can exchange operators, but cannot change the equipment rack.
                    self.mark_holdings_dirty("board", "hand")
                    self.track.reviews.clear()
                    self.log({"screen": "preparation", "round": self.state.round, "decision": "layout interrupted",
                              "error": str(error), "result": {"attempt": attempts + 1, "uid": step["uid"]}})
                    self.facts.update(previous=None, collected=False, layoutInterrupted=True)
                except CardNotConfirmed as error:
                    # Nothing was chosen: read the cards again, or move on if the turn has ended.
                    key = (self.state.game, self.state.round)
                    attempts = card_recoveries.get(key, 0)
                    if attempts >= 2 or (stop_event is not None and stop_event.is_set()):
                        raise
                    card_recoveries[key] = attempts + 1
                    self.log({"screen": "specialSelection", "round": self.state.round, "decision": "card not taken",
                              "error": str(error), "result": {"attempt": attempts + 1}})
                    self.facts.update(previous=None, collected=False)
                except SaleNotSent as error:
                    # Nothing was sold: reread what the ledger got wrong and decide again.
                    key = (self.state.game, self.state.round)
                    attempts = sale_recoveries.get(key, 0)
                    if (not self.a.lenient or attempts >= 2
                            or (stop_event is not None and stop_event.is_set())):
                        raise
                    sale_recoveries[key] = attempts + 1
                    self.log({"screen": "preparation", "round": self.state.round, "decision": "sale skipped",
                              "error": str(error), "result": {"attempt": attempts + 1}})
                    self.facts.update(previous=None, collected=False)
                except PrepCutoff as cutoff:
                    if self.facts["previous"] == "PrepCutoff":
                        raise Stop(f"Preparation recovery was interrupted: {cutoff}") from cutoff
                    self.facts.update(previous="PrepCutoff", sceneChanged=isinstance(cutoff, SceneBoundary))
                    pending = sorted(self.deferred())
                    self.state.deferred_field = None
                    # On timeout the game can field units from the bench on its own.
                    self.mark_holdings_dirty("hand", "board")
                    self.state.round = self.state.clock_round or self.state.round
                    self.state.prep_round = self.state.end_round = None
                    self.save()
                    row = {"screen": "preparation", "round": self.state.round,
                           "decision": "prep cutoff", "skipped": str(cutoff), "deferred": pending,
                           "reason": "scene changed" if self.facts["sceneChanged"] else "local deadline",
                           "estimatedSecondsLeft": self.state.prep_seconds_left()}
                    if self.a.save_battle_layout:
                        row["battleLayout"] = {"stageId": self.state.stage_id,
                                               "board": self.track.to_screen()["self"]["board"]}
                    self.log(row)
            return 0
        except (RuntimeError, ValueError) as error:
            if stop_event is not None and stop_event.is_set():
                # The step failed because the user stopped it, not because of the game.
                if self._can_checkpoint():
                    self.save()
                print("已停止", flush=True)
                return 0
            screenshot = self.stop_frame()
            # A failed entrance probe has no match state to checkpoint.
            if self._can_checkpoint():
                self.save()
            self.log({"screen": self.facts["screen"], "decision": "stop", "error": str(error),
                      "screenshot": screenshot})
            self.report_incident(error, screenshot)
            print(f"STOP: {error}", flush=True)
            return 2


def validate_live_settings(options):
    error = None
    if options.games < 1:
        error = "games must be positive"
    elif getattr(options, "loop", False) and options.mode == "confirm":
        error = "loop requires auto mode"
    elif options.start in {"new", "restart", "attach"} and options.mode == "observe":
        error = "new, restart and attach require confirm or auto mode"
    if error:
        raise SystemExit(f"{CONFIG}: live: {error}")


def main(live_type=None, *, launch=None, stop_event=None):
    if launch is None:
        from .launch import parse_launch
        launch = parse_launch(live=True)
        if launch.config and launch.config.expanduser().resolve() != CONFIG.resolve():
            raise SystemExit("Select --config before importing harness.live")
    a = settings("live")
    if getattr(launch, "mcp_handler", None):
        a.mcp_handler = launch.mcp_handler
    if launch.backend is not None:
        a.backend = launch.backend
    for key in ("commander", "bond"):
        if getattr(launch, key, None):
            setattr(a, key, getattr(launch, key))
    device = settings("device")
    if device.controller == "macos":
        if sys.platform != "darwin":
            raise SystemExit("macos 控制器需要 Apple Silicon Mac。")
        from .screen.device.macos import prepare_launch
        prepare_launch(launch, a, recording=settings("recording").enabled)
    a.start = "restart" if launch.start == "new" and a.restart else launch.start
    if launch.start == "probe":
        a.mode, a.loop, a.start = "observe", False, "current"
    elif launch.start == "attach":
        a.loop, a.games = False, 1
        a.attach_stage = getattr(launch, "attach_stage", None)
    elif launch.start == "entrance":
        a.loop = False
    validate_live_settings(a)
    from .screen.board.field import outdated_model
    if outdated_model():
        raise SystemExit("场上识别模型是旧版，与当前程序不匹配。源码运行请执行 uv run tools/setup_workspace.py 更新。")
    if a.room != "manual":
        if not a.multi or settings("device").controller == "macos":
            raise SystemExit(f"{CONFIG}: live.room requires live.multi and an Android or PC controller")
        if a.room == "join" and not re.fullmatch(ALLIANCE_KEY_PATTERN, os.environ.get(ALLIANCE_KEY_ENV, "")):
            raise SystemExit(f"加入同盟需要有效密钥：通过环境变量 {ALLIANCE_KEY_ENV} 传入")
    if launch.start == "observe" or (a.mode == "observe" and launch.start != "probe"):
        # A person plays; the harness only reads the screen. Nothing below (engine, policy, live loop) runs.
        require_online(settings("device"))
        from .observe import run
        return run(stop_event)
    with claim_device(device, LOGS) if launch.start != "probe" else nullcontext():
        pending = _run_session(device, a, live_type, launch, stop_event)
    if pending:  # Release device ownership before the babysitter launches a replacement.
        from .plugins.babysitter import babysit
        agent = settings("doctor").agent
        raise SystemExit(babysit("claude" if agent == "local" else agent, *pending, launch, stop_event))


def _run_session(device, a, live_type, launch, stop_event):
    if a.start != "resume":
        require_online(device)
    if launch.start == "entrance":
        from maa.define import MaaAdbInputMethodEnum

        from .screen.capture import MUMU_PATH, session
        from .screen.flow import navigate_event_entrance

        try:
            screen = session(input_methods=MaaAdbInputMethodEnum.Maatouch,
                             mumu=MUMU_PATH if a.use_mumu else None, log_dir=LOGS / "maa", save_on_error=True)
            entry = "Entry.LaunchMultiEntrance" if a.multi else "Entry.LaunchSoloEntrance"
            navigate_event_entrance(screen.tasker, entry, multiplayer=a.multi)
        except (OSError, RuntimeError, ValueError) as error:
            print(f"STOP: {error}", file=sys.stderr)
            raise SystemExit(2) from error
        print("Opened joint simulation" if a.multi else "Opened solo simulation")
        return
    if live_type is None and not a.overrides:
        live_type = Live
    elif live_type is None:
        from .live_overrides import LiveOverrides
        live_type = LiveOverrides
    try:
        live = live_type(a)
    except Exception as error:
        if launch.start != "probe" and settings("doctor").enabled and not (stop_event and stop_event.is_set()):
            from .plugins.doctor import startup_incident
            startup_incident(LOGS, error, a.start)
        if isinstance(error, Stop):
            print(f"STOP: {error}", file=sys.stderr)
            raise SystemExit(2) from error
        if not isinstance(error, (OSError, RuntimeError, ValueError)):
            raise
        print(f"harness startup: {error}", file=sys.stderr)
        raise SystemExit(3) from error
    pending = None  # (error,) once the run has stopped and a babysitter should take over
    babysitting = (settings("doctor").babysit and launch.start != "probe" and a.mode == "auto"
                   and not getattr(launch, "mcp_handler", None))
    try:
        if launch.start == "probe":
            print(json.dumps(live.probe(), ensure_ascii=False))
            return
        from .plugins import attach
        routes = getattr(live.backend, "primary_routes", ())
        hooks = SimpleNamespace(publish=live.publish, add_node_sink=live.tasker.add_context_sink,
                                reader=live.reader, board_on_screen=live.overlay_board)
        live.choice_source, live.primary_poll = attach(live.events, live.log_dir, routes,
                                                       recognition_overlay=a.recognition_overlay, hooks=hooks)
        if live.events.wants("recognition"):
            live.reader.report_recognition = live.publish  # Raw reads go out only while someone listens.
        live.publish("capabilities", manifest=live.backend.capabilities.describe())
        controls = live.controller.live_controls(stop_event) if device.controller == "macos" else nullcontext(stop_event)
        with controls as stop_event:
            code = live.run(None if a.loop else a.games, stop_event=stop_event)
        if code == 2 and babysitting and not (stop_event and stop_event.is_set()):
            pending = (None,)
        else:
            sys.exit(code)
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except Exception as error:
        if not (stop_event and stop_event.is_set()):
            screenshot = live.stop_frame()
            if screenshot:
                print(f"停机现场 {live.log_dir / screenshot}", file=sys.stderr, flush=True)
            live.report_incident(error, screenshot)
        if babysitting and not (stop_event and stop_event.is_set()):
            traceback.print_exc()
            pending = (error,)
        elif not isinstance(error, Stop):
            raise
        else:
            print(f"STOP: {error}", file=sys.stderr)
            raise SystemExit(2) from error
    finally:
        live.events.close()
        live.backend.close()
        from maa.tasker import Tasker
        Tasker.flush_plugins()  # A recorder plugin buffers events; the stop it should explain is in that tail.
    if pending:
        return live.log_dir, live.game_dir(), pending[0]
