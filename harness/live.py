"""MaaFW live session, observation encoding and model instruction adapters."""

import json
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
from .core.bond_derive import can_derive_bonds, derive_bonds, fill_unread_bonds
from .runtime.shop_commands import ShopCommands
from .core.shop_derive import known_level_round, known_upgrade_price, refresh_price
from .core.checkpoint import GameState, latest_session, load_checkpoint, match_ended, restore_device, save_checkpoint
from .adapters.layout import prepare
from .adapters.profiles import AUTO_PROFILE, LOG_DIRS
from .adapters.mcp.backend import McpDecisionBackend
from .decision import OpeningRouter, checkpoint_backend, create_decision_backend, default_policy, resolve_policy
from .core.actions import ACT, HAND, TEMP, Ctx
from .core.execution import PrepCutoff, SceneBoundary, device_action, recover_action, SaleNotSent, SaleOpenFailed
from .config import CONFIG, settings
from .paths import ASSETS
from .core.errors import BoardReadMissed, CardNotConfirmed, HoldingsFundsChanged, Stop, SubmittedMoveRejected
from .core.events import Events
from .core.modes import MULTI_MODES
from .runtime.end_turn import REHEARSAL_SECONDS, LiveEndTurnMixin
from .runtime.holdings import LiveHoldingsMixin
from .runtime.opening import LiveOpeningMixin
from .runtime.rewards import LiveRewardMixin
from .planning.rules import Rules
from .core.track import Track, position
from .core.wave import resolve_leader_names
from .engine import MatchSession, engine_for, squad

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT / "logs" / "live"
TIMEOUT_MS = 180_000
LIVE_MODES = {f"mode_single_{level}": level for level in range(1, 21)}


class Live(LiveHoldingsMixin, LiveEndTurnMixin, LiveOpeningMixin, LiveRewardMixin, ShopCommands):

    SEED = 0
    _fresh_opening = False
    _prep_timer = None
    _presale_counts = None  # (round, HUD counts a sale from the expanded shop may leave on screen)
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
        automatic = requested is not None and requested.name == AUTO_PROFILE.path
        explicit = checkpoint_backend(requested) if requested and not automatic else None
        self.log_dir = LOGS / explicit.log_subdir if explicit else LOGS
        if automatic:
            self.log_dir = LOGS / AUTO_PROFILE.log_dir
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
        elif backend_name == "local" and (requested is None or automatic) and a.start == "resume":
            sources = [self.log_dir] if automatic else [LOGS / name for name in LOG_DIRS]
            latest, self.resume_doc = latest_session(sources, multi=a.multi)
            if latest:
                self.log_dir = latest.parent.parent
                automatic = self.log_dir == LOGS / AUTO_PROFILE.log_dir
        elif a.start == "resume":
            self.resume_doc = self.read_checkpoint()
        if backend_name == "local" and not automatic and explicit is None and self.resume_doc is None:
            explicit = checkpoint_backend(default_policy(paths))
            self.log_dir = LOGS / explicit.log_subdir
        if a.start == "resume":
            require_online(settings("device"))
        saved_policy = None
        if self.resume_doc and backend_name == "local":
            saved_policy = resolve_policy(Path(self.resume_doc.get("policy", paths.fallback_policy)), paths.models)
        if explicit and saved_policy is not None and requested != saved_policy:
            raise Stop(f"Saved match uses {saved_policy}. Select the saved weight to resume.")
        self.models_dir = paths.models
        self.router = OpeningRouter(paths.models, a.route) if automatic else None
        if self.router:
            self.backend = self.router.initial(saved_policy)
        elif backend_name == "local":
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
        if not a.multi and a.start in ("new", "restart") and isinstance(a.regulation, int):
            low, high = self.regulation_range()
            if not low <= a.regulation <= high:
                raise Stop(f"当前模型支持规程 {low}–{high}，请更换模型或调整新局难度。")
        self.state = GameState()
        if a.start == "attach":
            self.state.game = max((i for i, _ in self.game_checkpoints()), default=-1) + 1
        self._shop_open = False  # the expanded shop was verified and nothing since may have collapsed it
        prepare(self.backend.placement)
        if hasattr(self.backend, "on_transcript"):
            self.backend.on_transcript = self.write_transcript
        print("正在连接设备并初始化识别…", file=sys.stderr, flush=True)
        self._connect()
        print("设备已连接，正在识别当前界面…", file=sys.stderr, flush=True)

    # ---------- device ----------
    def _connect(self):
        from .screen.capture import live_session
        from .screen.device.hud import load_slots
        from .screen.live_bridge import dispatch
        from .screen.read import Reader, read_json
        from .screen.session import alliance_key_available
        self.catalog_dir = GAME_DATA
        screen = live_session(self.log_dir / "maa", use_mumu=self.a.use_mumu, read_only=self.mode == "observe")
        self.controller, self.tasker = screen.controller, screen.tasker
        self.facts = dict(start=self.a.start, multi=self.a.multi, room=self.a.room, search=self.a.search,
                          hasAllianceKey=alliance_key_available(), controller=settings("device").controller,
                          hasCheckpoint=self.resume_doc is not None)
        dispatch(self, "Session.Configure", self.facts)
        saved_mode = self.resume_doc and self.resume_doc["state"].get("mode_id")
        self.configure_squad(load(), saved_mode or self._mode_hint)
        self.track = Track(self.gd)
        self.reader = Reader(self.catalog_dir, load_slots(), squad_records=self.squad_records)
        self.reader.current_deployed = self._current_deployed
        self.reader.bind_stand_ins(self.state.stand_ins)
        self.reader.shop_report = self.log
        self.reader.shop_log_dir = self.game_dir
        self.reader.shop_full_frames = settings("doctor").enabled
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
        # Use the same side as the preparation reader, even if the initial
        # snapshot missed the base or a decision panel replaced that snapshot.
        key = (self.state.game, stage_id, self.state.round)
        seen_right = getattr(self.reader, "right_field_at", None) == key
        field = "bossRight" if seen_right or getattr(self, "_observation", {}).get("bossRight") else "bossLeft"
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

        try:
            snapshot = dict(state=asdict(self.state), track=self.track.to_screen(include_overflow=True)["self"])
        except Exception:
            snapshot = {}
        self.publish("incident", error=str(error), traceback="".join(traceback.format_exception(error)),
                     screen=getattr(self, "facts", {}).get("screen"), screenshot=screenshot,
                     start=self.a.start, **snapshot)

    def log(self, row: dict):
        row = {"t": time.time(), "mode": self.mode, "round": self.state.round, **row}
        if row.get("state"):
            row["gameData"] = self.gd.raw["config"]["version"]["id"]
        with open(self.game_dir() / "decisions.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
        if "result" in row and self.events.wants("step_frame"):
            self.publish_step_frame(row)
        if "commandId" in row and "result" in row:
            self.events.emit("receipt", self.state.game, row.get("round", self.state.round), row["commandId"],
                             action=row.get("actionId"), result=row["result"])
        else:
            self.publish("diagnostic", row=row)
        print(json.dumps({k: row[k] for k in row if k in ("screen", "round", "decision", "action", "result", "error", "fieldCheck", "screenshot")},
                         ensure_ascii=False, default=str), flush=True)

    def publish_step_frame(self, row):
        """A finished step with the last frame the device already captured."""
        from base64 import b64encode

        try:
            image = self.controller.cached_image
        except RuntimeError:  # nothing captured yet, as when a resume records the interrupted action
            return
        step = {key: row[key] for key in ("decision", "screen", "action", "command", "result") if key in row}
        self.events.emit("step_frame", self.state.game, row.get("round", self.state.round), row=step,
                         shape=image.shape, bgr=b64encode(image.tobytes()).decode("ascii"))

    def save(self):
        save_checkpoint(self.game_dir() / "state.json", self.state, self.track, self.backend.checkpoint_ref())

    def read_checkpoint(self):
        for _, directory in self.game_checkpoints():
            path = directory / "state.json"
            if path.exists():
                return None if match_ended(directory) else load_checkpoint(path)
        return None

    def resume(self, doc):
        saved = dict(doc["state"])
        # A previous agent's end command is not authorization for a new MCP session.
        # Preserve the interrupted layout for reconciliation before the next decision.
        if isinstance(getattr(self, "backend", None), McpDecisionBackend):
            saved.pop("end_round", None)
        if stage := getattr(self.a, "stage", None):
            saved["stage_id"] = stage
        # An interruption may have refilled different slots. Reread the affected row.
        saved.pop("dirty_rack_slots", None)
        if legacy := saved.pop("dirty_areas", None):
            saved["device_recovery"] = legacy
        deferred = saved.pop("deferred_field", None)
        self.state = GameState(**saved)
        self.invalidate_shop_level()
        if deferred:
            self.mark_holdings_dirty("hand", "board")
        checkpoint = doc.get("liveSession")
        if checkpoint is not None:
            self.state.session = MatchSession(engine_for(self.state.mode_id).restore_session, checkpoint)
        elif self.state.reward_input:
            self.state.reward_input = None
            self.mark_holdings_dirty("hand", "board", "temp")
        self.reader.bind_stand_ins(self.state.stand_ins)
        self.reader.stage_hint = self.state.stage_id
        self.reader.deploy_cap_floor = self.state.deploy_cap_floor
        kind = (self.state.pending_equipment_reward or {}).get("kind")
        self.reader.reward_kind_hint = None if kind == "command" else kind
        if self.state.mode_id is not None:
            self.use_mode(self.state.mode_id)
        self.track = Track(self.gd, self.state.session)
        restore_device(self.track, doc)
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

    def read(self, *, screen_tasks=None, entry="ReadScreen"):
        state = self.read_observation(screen_tasks=screen_tasks, entry=entry)
        self.apply_observation(state)
        return state

    def bond_baseline(self):
        """Core's bonds stand for this round: (round, stage, deployed count). None means read them from the screen.

        Positions Core still needs, like where a merge landed, do not make its bonds unknown. They do leave the
        deployed count unsettled, so the count is then not compared.
        """
        state = self.state
        if (not state.session or not state.stage_id or not state.round
                or state.round != state.prep_round or state.round != state.holdings_round
                or state.reconnecting or state.pending_action or state.layout_before or state.layout_step
                or state.reward_input or state.pending_equipment_reward or state.device_recovery):
            return None
        view = state.session.view()
        if (view["state"]["match"]["round"] != state.round or view["state"]["self"].get("bonds") is None
                or any(k == "/self/bonds" or k.startswith("/self/bonds/") for k in view["needs"])):
            return None
        count = None if "board" in state.holding_needs else self.track.deployed_chess_count()
        return state.round, state.stage_id, count

    def read_observation(self, *, screen_tasks=None, entry="ReadScreen"):
        tasker = self.tasker if screen_tasks is None else screen_tasks
        from .screen.read import read_screen
        self.reader.shop_level_hint = None if self.state.shop_level_uncertain else self.state.shop_level
        self.reader.shop_state = self.state
        self.reader.band_id_hint = None if self.state.command_price_unknown else self.state.band_id
        disabled = self._discount_bonds()
        self.reader.visi_disabled_hint = "visiShip" in (disabled or ())
        if entry != "Screen.ReadPreparation":
            self._paid_shop = None
            return read_screen(tasker, self.reader, entry=entry)

        from .screen.recognition.shop_memory import PaidShop
        previous = self.facts.get("previous")
        row, self._paid_shop = self._paid_shop, None
        # Equipment and reward panels can interrupt a frozen row. PaidShop
        # still matches each surviving portrait before using its identity.
        if row and (self.state.pending_action or self.state.reconnecting
                    or self.state.prep_round != self.state.round or row.round != self.state.round
                    or row.game != self.state.game or row.mode != self.state.mode_id
                    or not row.frozen and (previous != "Prep.ShopNext" or self.state.pending_equipment_reward)):
            row = None
        baseline = self.bond_baseline()
        update = None
        # A refresh actually sent to the client has already cleared the row.
        # If a reward intercepted the request, keep the frozen offers separate.
        if previous == "Prep.RefreshNext" and row is None and baseline:
            # A reroll can use the compact HUD path when the physical roster is settled.
            own = self.observed["self"]
            if (not self.facts.get("movedSinceRead") and not self.state.shop_level_uncertain
                    and baseline[2] is not None and own.get("deployCount") == baseline[2]
                    and own["shop"].get("rewardPhase") is False):
                update = (self.observed, self.gd.mode)
        state = read_screen(tasker, self.reader, entry=entry, shop_update=update, paid_shop=row,
                            bond_baseline=baseline)
        shop = state["self"]["shop"]
        if shop.get("rewardPhase") is True:
            # Recruitment can interrupt the same purchase several times.
            self._paid_shop = row
        else:
            observation, image = self.reader.preparation_frame
            if observation is state:
                self._paid_shop = PaidShop.capture(self.reader, self.state.game, state, image)
        return state

    def apply_observation(self, state):
        if stage := state["match"].get("stageId"):
            if self.state.holdings_round is not None and self.state.stage_id and self.state.stage_id != stage:
                self.mark_holdings_dirty("board", "hand", "temp")
            self.state.stage_id = self.reader.stage_hint = stage
        elif self.state.stage_id and state["match"].get("round") is not None:
            # The terrain template is covered by operators standing on it; the map cannot change inside a match.
            state["match"]["stageId"] = self.state.stage_id
        own = state["self"]
        shop = own["shop"]
        if (self.reader.shop_level_hint is None and not shop.get("levelPreview")
                and shop.get("slots") and type(shop.get("level")) is int):
            # Prep.Upgrade owns the dialog. A stale price estimate cannot veto the visible shelf.
            level = shop["level"]
            self.state.shop_level_round = known_level_round(self.state, level)
            self.state.shop_level = self.reader.shop_level_hint = level
            self.state.shop_level_uncertain = False
            self.state.pending_upgrade_round = None

    def flow(self, action, *, screen_tasks=None, **kw):
        from .screen.flow import execute
        tasker = self.tasker if screen_tasks is None else screen_tasks
        if action == "ready-battle":
            kw["retry_ready"] = bool(kw.get("expected_round"))
        return execute(tasker, self.slots, action, self.catalog_dir, kw.pop("bond", None), TIMEOUT_MS, **kw)

    def configure_squad(self, catalog, mode_hint=None):
        caps = self.backend.capabilities
        self.squad_records, self.squad_loadouts = squad(
            caps.squad_picks, mode_hint or catalog.mode_id, extra_pool=caps.extra_squad_pool)
        self.configure_catalog(catalog.with_squad(self.squad_records))

    def configure_catalog(self, gd):
        self.gd = gd
        self.backend.configure(self.gd)
        self.backend.check_width()
        self.rules = Rules(self.gd)

    def route_opening(self, disabled, band=None):
        if not self.router:
            return
        backend = self.router.choose(self.gd, disabled, band, LIVE_MODES.get(self.gd.mode_id))
        if backend is not self.backend:
            self.backend = backend
            prepare(backend.placement)
            self.configure_squad(load().for_mode(self.gd.mode_id))
            self.reader.bind_squad(self.catalog_dir, self.squad_records)
            self.track.gd = self.gd
            self.publish("capabilities", manifest=backend.capabilities.describe())
        print(f"自动路由选用 {backend.checkpoint_ref().name}", flush=True)

    def regulation_range(self):
        """The router changes models when the briefing shows a regulation this one does not support."""
        router = getattr(self, "router", None)
        return router.regulation if router else self.backend.capabilities.regulation

    def supports_mode(self, mode_id):
        low, high = self.regulation_range()
        return mode_id in MULTI_MODES or low <= LIVE_MODES.get(mode_id, -1) <= high

    def io_unsupported_mode(self):
        low, high = self.regulation_range()
        raise Stop(f"Adapter supports regulation {low}–{high}; screen reports {self.facts['observedMode']}")

    def use_mode(self, mode_id):
        from .screen.live_bridge import dispatch
        if not mode_id:
            raise Stop("尚未识别本局规程，且没有可用的模式记录")
        self.facts.update(observedMode=mode_id, regulation=LIVE_MODES.get(mode_id),
                          modeSupported=self.supports_mode(mode_id), observedMulti=mode_id in MULTI_MODES)
        dispatch(self, "Session.BindMode", {**self.facts, "multi": self.facts["observedMulti"]})
        if mode_id != self.gd.mode_id:
            self.configure_catalog(self.gd.for_mode(mode_id))
            self.track.gd = self.gd
        self.state.mode_id = mode_id
        self.reader.mode_id_hint = mode_id
        stages = self.gd.mode.get("stages") or ()
        if len(stages) == 1:
            self.reader.stage_hint = self.state.stage_id = stages[0]

    def probe(self) -> dict:
        """Check the real device and available prerequisites with zero input."""
        from .screen.flow import observe_snapshot
        snapshot = observe_snapshot(self.tasker)
        stop = getattr(self.controller, "stop", None)
        if hasattr(stop, "is_set") and stop.is_set():
            raise Stop("无法读取游戏窗口，请检查窗口尺寸和屏幕录制权限。")
        if snapshot["screen"] == "unknown":
            print("已连接游戏，未识别到卫戍协议界面。", file=sys.stderr)
        result = {"screen": snapshot, "supportedRegulation": list(self.regulation_range()),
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
    def ledger_view(self):
        """Read-only evidence at the decision boundary, before sending any input."""
        view = self.state.session.view() if self.state.session else None
        return dict(needs=view["needs"] if view else None, dirty=sorted(self.state.dirty_areas),
                    stats=dict(view["stats"], steps=self.state.actions) if view else {},
                    ledgerRound=view["state"]["match"]["round"] if view else None)

    def screen_state(self, s: dict, *, include_overflow: bool = False, preparation: bool = False,
                     holdings_changed: bool = False, holdings=None) -> dict:
        """Build the policy input from the current screen, Core view and enemy preview."""
        st = json.loads(json.dumps(s))
        S, M = st["self"], st["match"]
        if self.state.mode_id and not st["config"].get("modeId"):
            st["config"]["modeId"] = self.state.mode_id
        t = self.track.to_screen(include_overflow=include_overflow)["self"]
        if holdings:
            t.update(holdings)
        S["hand"], S["temp"], S["board"] = t["hand"], t["temp"], t["board"]
        virtual = self.deferred() if preparation else None
        if virtual:
            for i, piece in enumerate(S["hand"]):
                if piece and i in virtual:
                    row, col, direction = virtual[i]
                    S["board"].append(dict(piece, row=row, col=col, dir=direction))
                    S["hand"][i] = None
            S["deployCount"] = self.track.deployed_chess_count() + len(virtual)
            holdings_changed = True
        S["bandId"] = S.get("bandId") or self.state.band_id
        S["playerId"] = S.get("playerId") or "ai_0"
        self._match_bonds(M)
        M["bossId"] = M.get("bossId") or self.state.boss_id
        M["hiddenBossId"] = M.get("hiddenBossId") or self.state.hidden_boss_id
        M["spRound"] = bool(M.get("spRound"))
        S.setdefault("personalChoice", None)
        shop = S["shop"]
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
            # Pool configuration is independent of the operators visible in this frame.
            clicks = self.state.pending_squad_clicks
            if self.state.session is not None:
                S["diy"] = self.state.simulated_seat.get("diy") or {}
            elif clicks is None:
                # Attach has no selection receipt. Keep the adapter's slot IDs and
                # exclude known bans only from the initial pool, never from recognition.
                disabled = self.gd.mode_inactive_bonds.union(M.get("disabledBonds") or ())
                S["diy"] = {key: pick for key, pick in loadouts.items()
                            if not self.rules.plan.excluded(self.squad_records[key], disabled)}
            else:
                S["diy"] = {key: pick for i, (key, pick) in enumerate(loadouts.items(), 1) if i in clicks}
        if shop.get("upgradePrice") is None:
            shop["upgradePrice"] = known_upgrade_price(self.gd.mode, self.state, shop.get("level"), M.get("round"))
        if shop.get("refreshPrice") is None:
            shop["refreshPrice"] = refresh_price(self.gd, self.state.tactic_free_refreshes)
        if shop.get("frozen") is not None:  # the shop freeze holds every unsold card (engine setShopSlot)
            for slot in shop.get("slots") or []:
                if slot and not slot.get("sold") and slot.get("frozen") is None:
                    slot["frozen"] = shop["frozen"]
        if preparation and S.get("canReady") is None and M.get("round") is not None:
            S["canReady"] = True  # the preparation phase: the engine's canReady, when the screen did not read it
        if shop.get("refreshPrice") == 0 and shop.get("freeRefreshes") is None and self.state.tactic_free_refreshes:
            shop["freeRefreshes"] = self.state.tactic_free_refreshes
        if self.state.preview is not None and self.state.preview_round == M.get("round"):
            S["nextEnemies"] = [{k: e[k] for k in ("enemyKey", "count", "fly", "elite", "boss", "gate")} for e in self.state.preview]
        S["nextEnemies"] = S.get("nextEnemies") or []
        S["bounties"] = self.track.active_bounties(M["round"]) if M.get("round") else []
        # Virtual placements are policy-only. Core projects the actual occupied cells.
        projection = self.state.session.view()["state"] if self.state.session else None
        projected_bonds = None
        if (projection and not holdings and projection["match"]["round"] == M.get("round")
                and not self.state.device_recovery):
            projected_bonds = projection["self"].get("bonds")
        if projected_bonds is not None and not virtual:
            S["bonds"] = [dict(bond) for bond in projected_bonds]
        elif can_derive_bonds(S["board"], list(S["hand"]) + list(S["temp"]), self.gd):
            if virtual and S.get("bonds") is None:
                S["bonds"] = projected_bonds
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
        return Ctx(kind=kind, actions=self.state.actions, freezes=self.state.freezes, lp0=self.state.lp0 or 0,
                   sold_bases=set(self.state.sold_bases))

    def preferred_prep_action(self, st, mask):
        return None

    def policy_action_name(self, action):
        return self.backend.action_name(action)

    def decide(self, st, kind, *, only: slice | None = None, selected_uid=None, make_room=False):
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
            **({"make_room": True} if make_room else {}),
        )
        action, row = prediction
        self.command = prediction.command
        if (kind == "prep" and only is None and self.mode == "auto"
                and "end" in self.backend.capabilities.commands
                and self.command["name"] in {"buy", "sell", "refresh", "level", "freeze", "clickCommand"}):
            remaining = self.state.prep_seconds_left()
            shop = st["self"]["shop"]
            # A leader fight decides the match, so trading stops early enough to compare its formations.
            leader = rnd in (self.gd.boss_round, self.gd.hidden_round)
            if (remaining is not None and remaining <= self.deploy_reserve() + leader * REHEARSAL_SECONDS
                    and not (shop.get("rewardOffer") or shop.get("rewardPending") or shop.get("rewardPhase"))):
                # Use the normal end plan so deployment and equipment still run.
                self.command = {"name": "end"}
                row.update(proposedActionId=action, proposedAction=row.get("action"),
                           proposedCommand=prediction.command, decisionSource="deployment reserve",
                           prepSecondsLeft=round(remaining, 2), action="end", actionId=ACT["END"])
                action = ACT["END"]
        if self.command["name"] == "end":
            self.model_state = view
        row["commandId"] = command_id
        if kind == "prep":
            row["ledger"] = self.ledger_view()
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
        """Use the first preparation timestamp and the configured schedule, never HUD countdown OCR."""
        key = (self.state.game, rnd)
        schedule = self.gd.mode["rounds"].get(str(rnd))
        if type(rnd) is not int or not schedule:
            return
        if self._prep_timer is None or self._prep_timer[0] != key:
            self._prep_timer = (key, entered_at)
        if self.state.mode_id is None:
            return
        previous = self.state.prep_expires_at
        self.state.arm_prep_clock(rnd, self._prep_timer[1], schedule.get(self._clock_field))
        if previous != self.state.prep_expires_at:
            self.save()

    def io_read(self, entry):
        self.facts["screen"] = "preparation"
        self._prep_start = time.perf_counter()
        self.observed = s = self.read(entry=entry)
        rnd = s["match"]["round"]
        own = s["self"]
        view = self.state.session.view()["state"] if self.state.session else None
        read = {"decision": "screen read", "round": rnd, "lp": own.get("lp"), "funds": own.get("funds"),
                "lpCarried": self.reader.lp_carried,
                "projectedFunds": view["self"].get("funds") if view and view["match"]["round"] == rnd else None}
        if self.state.prep_round != rnd:
            read["bonds"] = own.get("bonds")
        if self.events.wants("prep_frame") and rnd and self.state.prep_round != rnd:
            observation, image = self.reader.preparation_frame
            if observation is s and image is not None:
                from base64 import b64encode
                read["frameId"] = uuid4().hex
                self.events.emit("prep_frame", self.state.game, rnd, read["frameId"],
                                 shape=image.shape, bgr=b64encode(image.tobytes()).decode("ascii"))
        self.log(read)
        self.observe_trade(s)
        # Screen.PrepObservation also opens a collapsed shop after a sale.
        if entry == "Screen.ReadPreparation":
            self._shop_open = True
            self.facts["movedSinceRead"] = False
        if self.state.deferred_field and self.state.deferred_field["round"] != rnd:
            self.state.deferred_field = None
        self.state.round = rnd
        if self.state.mode_id is None:
            self.use_mode(s["config"].get("modeId"))
        self.start_prep_timer(rnd, self._prep_start)
        self.state.check_prep_time("read")
        self.reconcile_reward_entry(s)
        shop = s["self"]["shop"]
        self._collapsed = None
        self.facts.update(
            expanded=self._shop_open, levelPreview=bool(shop.get("levelPreview")), upgradePending=self.state.shop_level_uncertain,
            upgradeCurrent=self.state.pending_upgrade_round is not None and self.state.pending_upgrade_round == rnd,
            layout=bool(self.state.layout_step or self.state.layout_before),
            untracked=self.state.holdings_round is None and not self._fresh_opening,
            rewardDirty=self.reward_holdings_dirty(),
            rewardVisible=bool(shop.get("rewardOffer")), rewardPending=bool(shop.get("rewardPending")),
            equipmentReward=bool(self.state.pending_equipment_reward), paidShop=shop.get("rewardPhase") is False,
        )

    def _current_deployed(self, rnd, shown):
        """A sale from the expanded shop may leave the HUD count from before it on screen."""
        if self._presale_counts and not self.state.device_recovery:
            sold_round, counts = self._presale_counts
            if sold_round == rnd and shown in counts:
                return self.track.deployed_chess_count()
        return shown

    def io_ledger(self):
        rnd = self.state.round
        if rnd is not None and self.state.end_round != rnd:
            self.state.end_round = None
        deployed = self.observed["self"].get("deployCount")
        if self.reader.count_from_hud and self._presale_counts and not self.state.device_recovery:
            sold_round, counts = self._presale_counts
            if deployed == self.track.deployed_chess_count():
                self._presale_counts = None  # the HUD caught up
            elif sold_round == rnd and deployed in counts:
                deployed = self.observed["self"]["deployCount"] = self.track.deployed_chess_count()
        self.facts.update(ending=rnd is not None and self.state.end_round == rnd,
                          started=rnd is not None and self.state.prep_round == rnd,
                          previewed=rnd is not None and self.state.preview_round == rnd, noBand=not self.state.band_id,
                          noLp=self.state.lp0 is None, boardDirty="board" in self.state.dirty_areas,
                          dirty=bool(self.state.dirty_areas),
                          deployDelta=type(deployed) is int and deployed != self.track.deployed_chess_count())

    def io_commander(self):
        self.state.band_id = self.command_band()

    def io_lp(self):
        if self.state.lp0 is None:
            self.state.lp0 = self.gd.start_lp(self.state.band_id)

    def io_holdings(self):
        board = self.board_calibration(self.observed["match"]["stageId"])
        self._holdings = self.refresh_holdings(self.observed, board, shop_view=self._collapsed)
        if not self.facts["holdingsApplied"]:
            return
        self.state.actions, self.state.freezes, self.state.sold_bases = 0, 0, []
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

    def io_dirty(self, force=False, *areas):
        self.refresh_dirty_holdings(self.observed, shop_view=self._collapsed, force=force, areas=areas)
        self.facts["expanded"] = self._shop_open
        self.facts["rackOnly"] = (
            set(self.state.dirty_areas) == {"temp"} and not self.state.pending_equipment_reward
            and self.state.prep_round == self.state.round and self.track.deployed_chess_count() > 0
            and self.track.deployed_chess_count() == self.observed["self"].get("deployCount"))
        if force:
            self.facts["fullScan"] = self.facts["holdingsApplied"]

    def io_rack_ready(self):
        # Keep the unread rack dirty. A known deployed team can still fight.
        self.log({"screen": "preparation", "round": self.state.round,
                  "decision": "ready with unresolved equipment"})
        self.ready_battle(self.observed)
        self.facts["screen"] = "battle"

    def io_board_observation(self):
        # Keep the observed offers intact after a move.
        self.facts["screen"] = "preparation"
        self.facts["movedSinceRead"] = True
        self.observed["self"]["deployCount"] = self.track.deployed_chess_count()

    def preparation_view(self, *, holdings_changed=False):
        st = self.screen_state(self.observed, preparation=True, holdings_changed=holdings_changed)
        if "activeCommand" in self.backend.capabilities.inputs and (offer := self.active_command(st)):
            st["self"]["activeCommand"] = offer
        self.add_deploy_tiles(st)
        return st

    def add_deploy_tiles(self, st):
        """The tiles a move may name, for the backends that choose coordinates."""
        if "deployTiles" in self.backend.capabilities.inputs:
            from .planning.layout import calibrated_layout_tiles, layout_tiles, tile_key
            stage = st["match"]["stageId"]
            board = self.board_calibration(stage)
            st["self"]["deployField"] = board.get("deployField", "normal")
            tiles = layout_tiles(self.stages[stage], st["self"]["deployField"])
            calibrated = {tile_key(tile) for tile in calibrated_layout_tiles(board)}
            st["self"]["deployTiles"] = {key: kind for key, kind in tiles.items() if key in calibrated}

    def active_command(self, st):
        """Offer a tap or legal target UIDs. The pipeline binds the portrait when submitting."""
        from .planning.commands import CLICK_BANDS, DRAG_BANDS, click_offer
        state, own, rnd = self.state, st["self"], st["match"]["round"]
        if (own.get("bandId") != state.band_id or rnd != state.round
                or state.active_command_round == rnd or state.dirty_areas or state.pending_action
                or state.reward_input or state.pending_equipment_reward
                or state.reconnecting):
            return None
        view = state.session.view().get("command") if state.session else None
        if not view or not view["usable"]:
            return None
        if state.band_id in CLICK_BANDS and "clickCommand" in self.backend.capabilities.commands:
            return click_offer(self.gd, own, state, view)
        if state.band_id in DRAG_BANDS and view["targets"]:
            return {key: view[key] for key in ("effectId", "targets", "currentCost")}
        return None

    def io_field_window(self):
        pending = self.deferred()
        if self.state.deferred_field and len(pending) != len(self.state.deferred_field["units"]):
            self.set_deferred(pending)
        self.facts.update(pendingField=bool(pending), fieldDue=self.low_prep_time(len(pending)),
                          handFull=all(self.track.hand))

    def io_flush_field(self, reason):
        self.log({"screen": "preparation", "round": self.state.round, "decision": "field pending",
                  "reason": reason, "deferred": sorted(self.deferred()),
                  "estimatedSecondsLeft": self.state.prep_seconds_left()})
        self.flush_deferred()

    def io_decide(self):
        self.state.check_prep_time("decide")
        # A local purchase can reopen the shop after a move without a new HUD read.
        changed = not self._shop_open or self.facts.get("movedSinceRead", False)
        self.model_state = st = self.preparation_view(holdings_changed=changed)
        self.action, self.row = self.decide(st, "prep")
        history = self.state.move_history
        name = self.command["name"]
        if name in ("buy", "g.buy", "sell", "g.sell") and self.deferred():
            # Trade rules use physical slots, deployed count and active bonds.
            self.model_state = self.screen_state(self.observed, holdings_changed=True)
        if history and history[-1]["round"] != self.state.round:
            history.clear()
        if name in ("move", "g.move"):
            self.bind_move()
            visits = history.count(self._move_request)
        else:
            history.clear()
            visits = 0
        self.facts.update(command=name, moveVisits=visits)

    def bind_move(self):
        loc = self.track._loc_by_uid(self.command["uid"])
        self._move_request = {"round": self.state.round, "position": self.track.move_position(),
                              "from": position(loc) if loc else None, "to": self.command["to"],
                              "dir": self.command.get("dir"),
                              "deferred": sorted([slot, *tile] for slot, tile in self.deferred().items())}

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

    def io_click_command(self):
        from .planning.commands import CLICK_BANDS, GRANT_BANDS
        from .screen.command import click_command
        state, band = self.state, self.command["bandId"]
        offer = self.model_state["self"].get("activeCommand") or {}
        if (band not in CLICK_BANDS or band != state.band_id or offer.get("bandId") != band
                or offer.get("currentCost") != self.command["cost"] or state.round != self.model_state["match"]["round"]
                or state.active_command_round == state.round):
            raise Stop("点击指令已失效")
        areas = ("hand", "board", "temp") if band in GRANT_BANDS else ()
        if areas:
            self.flush_deferred()
        # Keep the reservation on interruption. Only a definite skip can be
        # reconsidered after another purchase in this round.
        state.active_command_round = state.round
        with device_action(state, self.save, "clickCommand", areas):
            receipt = click_command(self.tasker, band)
            state.active_command_round = None
            if receipt["submitted"]:
                self._paid_shop = None
                self._issue(dict(op="command", price=offer["currentCost"]), affected=areas)
            else:
                state.click_skipped_round = state.round
        self._receipt(receipt)

    def io_use_command(self):
        from .planning.commands import DRAG_BANDS
        from .screen.command import drag_command
        rnd, uid = self.state.round, self.command["targetUid"]
        band = self.state.band_id
        own = self.model_state["self"]
        offer = own.get("activeCommand")
        if (band not in DRAG_BANDS or own.get("bandId") != band or not offer
                or offer.get("effectId") != self.command["effectId"]
                or not any(t["uid"] == uid for t in offer["targets"])
                or self.model_state["match"]["round"] != rnd or self.state.active_command_round == rnd):
            raise Stop("主动指令或目标已失效")
        if band != "band_gain":
            # The target may be replaced. Its planned placement cannot outlive it.
            self.flush_deferred()
        target = self.track._loc_by_uid(uid)
        if not target or target["area"] not in ("board", "hand") or target["piece"].kind != "chess":
            raise Stop("主动指令或目标已失效")
        piece = target["piece"]
        areas = ("hand", "board", "temp")
        board = self.board_calibration(self.model_state["match"]["stageId"])
        self.state.active_command_round = rnd
        with device_action(self.state, self.save, "command", areas):
            receipt = drag_command(self.tasker, self.slots, board, target, band)
            self._shop_open = False
            self._paid_shop = None
            if receipt["submitted"]:
                self._issue(dict(op="command", target=position(target), effectId=offer["effectId"]))
        self._receipt(dict(receipt, targetUid=uid, operatorName=self.name(piece.id)))

    def io_equip(self):
        operation = {"item": self.command["itemUid"], "target": self.command["targetUid"]}
        if "replaceSlot" in self.command:
            operation["replaceSlot"] = self.command["replaceSlot"]
        board = self.board_calibration(self.model_state["match"]["stageId"])
        self._receipt(self.apply_equipment(operation, board, self.state.round,
                                           funds=self.model_state["self"].get("funds")))

    def io_move(self):
        if self.defer_move():
            receipt = {"deferred": True, "uid": self.command["uid"], "to": self.command["to"]}
        else:
            # Queued operators stay in the hand unless this move would touch them.
            if self.disturbs_queue():
                self.flush_deferred()
            receipt = self.execute_move(self.command)
        self.state.move_history.append(self._move_request)
        del self.state.move_history[:-12]
        self._receipt(receipt)

    def execute_move(self, command):
        from .screen.board.layout import execute_model_move
        board = self.board_calibration(self.observed["match"]["stageId"])
        with device_action(self.state, self.save, "layout", ("hand", "board")):
            receipt = execute_model_move(self.tasker, self.reader, board, self.track, command, self.state.round,
                                         on_placement=self.log_placement)
            self._shop_open = self.facts["expanded"] = receipt.get("expanded", False)
        return receipt

    # ---------- deferred fielding ----------
    # Keep physical slots in Track until the end plan can drag directly to the final tile.
    def deferred(self) -> dict:
        data = self.state.deferred_field
        if not data or data["round"] != self.state.round:
            return {}
        hand, board = self.track.hand, self.track.board
        return {slot: tile for slot, tile in data["units"].items()
                if hand[slot] and hand[slot].kind == "chess" and f"{tile[0]},{tile[1]}" not in board}

    def low_prep_time(self, pending: int) -> bool:
        left = self.state.prep_seconds_left()
        if left is None:
            return self._clock_field in self.gd.mode["rounds"].get(str(self.state.round), {})
        # The first recognized prep frame can lag the server by a full transition.
        # Move queued operators earlier without ending the turn or shortening the input deadline.
        return left <= self.deploy_reserve() + 3 * pending

    def move_keeps(self, loc, to, slots, *, vacates=False) -> bool:
        """Ask Core whether a hand move leaves temp and these other hand slots alone."""
        preview = self.state.session.fork()
        before = preview.view()["state"]["self"]
        result = preview.issue({"op": "move", "from": position(loc), "to": to,
                                "dir": self.command.get("dir") or "RIGHT"})
        after = preview.view()["state"]["self"]
        return (result["applied"] and before["temp"] == after["temp"]
                and not (vacates and after["hand"][loc["idx"]] is not None)
                and all(after["hand"][i] == before["hand"][i] for i in slots if i != loc["idx"]))

    def disturbs_queue(self) -> bool:
        """Whether a real move would touch an operator that is only fielded on paper."""
        virtual = self.deferred()
        if not virtual:
            return False
        to = self.command.get("to") or {}
        loc = self.track._loc_by_uid(self.command["uid"])
        if (not loc or loc["area"] != "hand" or loc["idx"] in virtual or to.get("area") != "board"
                or f"{to['row']},{to['col']}" in self.track.board
                or any((row, col) == (to["row"], to["col"]) for row, col, _ in virtual.values())
                or self.low_prep_time(len(virtual))):
            return True
        return not self.move_keeps(loc, to, virtual)

    def defer_move(self) -> bool:
        """Apply a move to the policy's view only, when nothing on screen has to change for it."""
        uid, to = self.command["uid"], self.command.get("to") or {}
        loc = self.track._loc_by_uid(uid)
        if not loc or loc["area"] != "hand" or loc["piece"].kind != "chess":
            return False
        slot, virtual = loc["idx"], self.deferred()
        if to.get("area") == "hand" and slot in virtual:
            target = self.track.hand[to["idx"]]
            if target and to["idx"] not in virtual:
                return False
            del virtual[slot]
        elif to.get("area") == "board" and f"{to['row']},{to['col']}" not in self.track.board:
            if slot not in virtual:
                if self.low_prep_time(len(virtual)) or not (self.gd.chess(loc["piece"].id) or {}).get("bonds"):
                    return False
                # A deferred drag must leave all other physical slots untouched.
                if not self.move_keeps(loc, to, range(len(self.track.hand)), vacates=True):
                    return False
            target = (to["row"], to["col"])
            holder = next((other for other, (row, col, _) in virtual.items()
                           if other != slot and (row, col) == target), None)
            if holder is None and slot not in virtual:
                cap = self.observed["self"].get("deployCap")
                if type(cap) is not int or self.track.deployed_chess_count() + len(virtual) >= cap:
                    return False
            if holder is not None:  # swap with another deferred operator, or send it back to the hand
                if slot in virtual:
                    virtual[holder] = virtual[slot]
                else:
                    del virtual[holder]
            virtual[slot] = [*target, self.command.get("dir") or "RIGHT"]
        else:
            return False
        self.set_deferred(virtual)
        return True

    def set_deferred(self, virtual):
        self.state.deferred_field = {"round": self.state.round, "units": virtual} if virtual else None

    def flush_deferred(self):
        """Field on screen what has only been fielded on paper."""
        pending = self.deferred()
        if not pending:
            return
        for slot, (row, col, direction) in pending.items():
            self.execute_move({"name": "move", "uid": self.track.hand[slot].uid,
                               "to": {"area": "board", "row": row, "col": col},
                               "dir": direction})
        self.state.deferred_field = None
        self.facts["movedSinceRead"] = True
        self.observed["self"]["deployCount"] = self.track.deployed_chess_count()

    def io_end(self):
        self.begin_end(self.model_state, self.row)

    def io_end_resume(self):
        self.begin_end(self.backend.model_view(self.preparation_view(), self.state),
                      {"screen": "prep", "round": self.state.round, "decision": "end recovery"})

    def command_band(self):
        from .screen.command import identify_commander
        band = identify_commander(self.tasker, navigate=True)
        if not band:
            raise Stop("备战界面未识别到指挥官头像。请关闭遮挡头像的界面后重试，部分指挥官暂不支持识别")
        return band

    def owned(self, i):
        """Owned row i in the encoder's order (hand 0-9, temp 10-14, board in reading order)."""
        t = self.track.to_screen()["self"]
        rows = (t["hand"] + [None] * HAND)[:HAND] + (t["temp"] + [None] * TEMP)[:TEMP] + t["board"]
        return rows[i] if i < len(rows) else None, ("hand" if i < HAND else "temp" if i < HAND + TEMP else "board"), i

    def name(self, pid):
        name = getattr(getattr(self, "reader", None), "stand_in_names", {}).get(pid)
        if name:
            return name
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
                          counted=self._match_start_owed)

    def io_stop(self, reason):
        raise Stop(f"{reason} ({self.facts.get('screen')}, round {self.state.round})")

    def io_interrupt(self):
        self.flow("interrupt-match", confirm_interrupt=True)
        self.facts["start"] = "new"

    def io_phase_screen(self, name):
        self.facts["screen"] = name

    def io_begin(self):
        self._match_start_owed = True
        self.facts.update(start="current", loop=self.a.loop)

    def io_phase_entry(self, entry, override=None):
        from .screen.flow import PHASE_ERRORS
        from .screen.session import run
        result = run(self.tasker, entry, override)
        self.facts["phaseNode"] = result.last
        if message := PHASE_ERRORS.get(result.last):
            raise Stop(message)
        if not result.succeeded or result.last == "Observe.UnexpectedScreen":
            if (result.last == "Observe.UnexpectedScreen" and "Entry.OpenTerminal" in result.names
                    and "Entry.OpenRequestedEvent" not in result.names):
                raise Stop("从主页打开终端后未识别到「卫戍协议」入口或可处理的弹窗")
            raise Stop(f"Could not enter {entry}")
        return result

    def io_flow(self, command):
        self.flow(command)

    def invalidate_shop_level(self):
        # The shop may have changed while disconnected. Keep pending upgrade
        # routing, but let the next ordinary expanded shop establish the tier.
        self.state.shop_level = self.reader.shop_level_hint = None
        self.state.shop_level_round = None
        self._paid_shop = None

    def io_recover(self):
        self.invalidate_trade()
        self.invalidate_shop_level()
        self.mark_holdings_dirty("board", "hand", "temp")
        self.state.reconnecting = True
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
        from .core.execution import EquipmentDragCancelled
        from .screen.board.layout import LayoutUnverified
        from .screen.deploy import DirectionPickerMissing
        from .screen.withdraw import WithdrawMismatch
        from .screen.live_bridge import dispatch
        motion_attempts, sale_recoveries, card_recoveries = {}, {}, {}
        last_funds_change = None
        last_board_miss = None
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
        self.facts.update(loop=self.a.loop,
                          confirm=self.mode == "confirm", auto=self.mode == "auto",
                          limit=False, previous=None, collected=False, fullScan=False,
                          afterBattle=False, lenient=self.a.lenient)
        try:
            while self.facts["previous"] != "Live.Done":
                if stop_event is not None and stop_event.is_set():
                    print("已在任务边界停止", flush=True)
                    return 0
                pending = self.state.pending_equipment_reward or {}
                self.facts.update(screen="unknown", rewardKind=pending.get("kind"), rewardEffect=pending.get("effect"))
                # Keep the device failure frame available during data-only recovery dispatch.
                if self.facts["previous"] not in ("MotionInterrupted", "Draft.NotConfirmed"):
                    self._step_started = time.time()
                try:
                    self.facts["previous"] = dispatch(self, "Live.Step", self.facts)
                except HoldingsFundsChanged as error:
                    # Each trade or consumable can animate the balance. A fresh
                    # observation is allowed only once without another action.
                    state = self.state
                    key = (state.game, state.round, state.actions)
                    if (last_funds_change == key or self.facts["screen"] != "preparation"
                            or state.pending_action or state.pending_equipment_reward
                            or state.layout_step or state.layout_before
                            or (state.round is not None and state.end_round == state.round)):
                        raise
                    last_funds_change = key
                    self.invalidate_trade()
                    self._paid_shop = None
                    self.reader.preparation_frame = (None, None)
                    self.facts.update(previous=None, collected=False, fullScan=False)
                    self.log({"screen": "preparation", "round": state.round, "decision": "discard holdings scan",
                              "error": str(error)})
                except (WithdrawMismatch, EquipmentDragCancelled, SubmittedMoveRejected,
                        DirectionPickerMissing, LayoutUnverified) as error:
                    # Report the interrupted input. The next Live.Step chooses its recovery route.
                    state, step = self.state, self.state.layout_step
                    cause = error.__cause__ if isinstance(error, LayoutUnverified) else error
                    group = type(cause) if isinstance(cause, (WithdrawMismatch, EquipmentDragCancelled)) else "move"
                    key = state.game, state.round, group
                    motion_attempts[key] = motion_attempts.get(key, 0) + 1
                    self.facts.update(
                        previous="MotionInterrupted", motionError=str(error), motionAttempt=motion_attempts[key],
                        motionType=type(error).__name__, motionCause=type(cause).__name__,
                        pendingAction=bool(state.pending_action), equipmentReward=bool(state.pending_equipment_reward),
                        layoutPending=bool(step),
                        layoutCurrent=bool(step and state.round is not None and step["round"] == state.round),
                        ending=state.round is not None and state.end_round == state.round,
                        rackDirty="temp" in state.dirty_areas, lenient=self.a.lenient,
                    )
                except CardNotConfirmed as error:
                    key = self.state.game, self.state.round
                    card_recoveries[key] = card_recoveries.get(key, 0) + 1
                    self.facts.update(previous="Draft.NotConfirmed", draftError=str(error),
                                      draftAttempt=card_recoveries[key], collected=False)
                except SaleNotSent as error:
                    # Nothing was sold: reread what the ledger got wrong and decide again.
                    key = (self.state.game, self.state.round)
                    attempts = sale_recoveries.get(key, 0)
                    # A failed details click never reached the sale button. Let
                    # the next decision consume a fresh hand, never replay the sale.
                    if ((not self.a.lenient and not isinstance(error, SaleOpenFailed)) or attempts >= 2
                            or (stop_event is not None and stop_event.is_set())):
                        raise
                    sale_recoveries[key] = attempts + 1
                    self.invalidate_trade()
                    self._paid_shop = None
                    self.reader.preparation_frame = (None, None)
                    self.log({"screen": "preparation", "round": self.state.round, "decision": "sale skipped",
                              "error": str(error), "result": {"attempt": attempts + 1}})
                    self.facts.update(previous=None, collected=False)
                except BoardReadMissed as error:
                    # Only reads were in flight, as a manual resume would assume. Read the board again once.
                    state = self.state
                    key = (state.game, state.round, state.actions)
                    if (last_board_miss == key or state.pending_action or state.layout_step
                            or (stop_event is not None and stop_event.is_set())):
                        raise
                    last_board_miss = key
                    self.mark_holdings_dirty("board", why=str(error))
                    self.reader.preparation_frame = (None, None)
                    self.log({"screen": "preparation", "round": state.round, "decision": "board reread",
                              "error": str(error)})
                    self.facts.update(previous=None, collected=False, fullScan=False)
                except PrepCutoff as cutoff:
                    if self.facts["previous"] == "PrepCutoff":
                        raise Stop(f"Preparation recovery was interrupted: {cutoff}") from cutoff
                    self.facts.update(previous="PrepCutoff", sceneChanged=isinstance(cutoff, SceneBoundary))
                    self.note_end_duration()
                    # On timeout the game can field units from the bench on its own.
                    self.mark_holdings_dirty("hand", "board")
                    self.state.deferred_field = None
                    self.state.round = self.state.clock_round or self.state.round
                    self.state.prep_round = self.state.end_round = None
                    self.save()
                    row = {"screen": "preparation", "round": self.state.round,
                           "decision": "prep cutoff", "skipped": str(cutoff),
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
    from .screen.device import prepare_device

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
    for key in ("commander", "bond", "regulation"):
        if getattr(launch, key, None):
            setattr(a, key, getattr(launch, key))
    device = settings("device")
    prepare_device(device, launch, a, recording=settings("recording").enabled)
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
        from .screen.capture import live_session
        from .screen.flow import navigate_event_entrance

        try:
            screen = live_session(LOGS / "maa", use_mumu=a.use_mumu)
            navigate_event_entrance(screen.tasker, multiplayer=a.multi)
        except (OSError, RuntimeError, ValueError) as error:
            print(f"STOP: {error}", file=sys.stderr)
            raise SystemExit(2) from error
        print("Opened simulation entrance")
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
        controls = getattr(live.controller, "live_controls", nullcontext)
        with controls(stop_event) as stop_event:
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
        (live.router or live.backend).close()
        from maa.tasker import Tasker
        Tasker.flush_plugins()  # A recorder plugin buffers events; the stop it should explain is in that tail.
    if pending:
        return live.log_dir, live.game_dir(), pending[0]
