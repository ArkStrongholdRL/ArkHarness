"""Read calibrated board positions and operator details through MaaFramework."""

import json
import re
from functools import partial

from maa.context import Context
from maa.custom_recognition import CustomRecognition
from maa.tasker import Tasker

from ..planning.layout import MONSTR_PROSTHESIS
from .deploy import deployment_tiles, tile_point
from .native import Frame, completed_data
from .board.field import (ReviewHints, confident_identity, deployment_count, deployment_rows, field_observation, field_rows,
                          recognizer, token_identity)
from .session import RunResult, run as run_task, run_sequence, task_recognition
from .read import DetailReads, Reader, chess_identity, remaining_deployments, screen_integer


class BoardReadRecognition(CustomRecognition):
    def __init__(self, reader: Reader, stage: str, points: dict, *,
                 deploy_cap: int | None = None, field: str = "normal", view: str = "normal"):
        super().__init__()
        self.view = view  # the camera the tile points belong to
        self.reader = reader
        self.stage = stage
        self.points = points
        self.deploy_cap = deploy_cap
        self.allow_missing = False
        self.field = field
        self.leader_round = None
        self.hud = None
        self.inferred_remaining = False
        self.inspected_count = None  # operators found once the detail panels settled every doubtful tile
        self.tile = None
        self.facings = {}
        self.reviewed = None
        self.saved_ids = {}
        self.saved_facings = {}
        self.field_pieces = {}
        self.summons = frozenset()
        self.tokens = {}
        self.uncertain_tiles = set()
        self.board = None
        self.include_hand = False
        self.bare = None
        self.details = DetailReads()
        self.scan_reason = "The preparation board was not visible"

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult | tuple | None:
        if argv.image.shape != (720, 1280, 3):
            return None
        params = json.loads(argv.custom_recognition_param)
        kind = params["kind"] if isinstance(params, dict) else params
        if kind == "needsNormalView":
            return (0, 0, 1, 1) if self.view == "normal" else None
        frame = Frame(context, argv.image)
        if frame.scene() != "preparation" or not frame.hit("Rest.Text"):
            return None
        if kind == "count":
            # The last detail panel may still be open with the shop folded. Locate the count in this frame's own view.
            if (screen_integer(frame, "Round.Number", r"回合([0-9]+)"), screen_integer(frame, "Screen.Funds")) != self.hud[:2]:
                return None
            remaining = remaining_deployments(frame, expanded=frame.hit("Shop.Expanded"))
            return (0, 0, 1, 1) if remaining == self.deploy_cap - self.inspected_count else None
        expanded = self.view == "shopExpanded"
        # Opening details folds the shop by itself, and closing them brings it back.
        if frame.hit("Shop.Expanded") != expanded and (kind != "read" or not expanded):
            return None
        current_round = screen_integer(frame, "Round.Number", r"回合([0-9]+)")
        if self.field != "normal" and self.leader_round != current_round:
            mode = self.reader.read_mode(frame)
            if not mode or current_round is None or current_round not in (mode.get("bossRound"), mode.get("hiddenRound")):
                self.scan_reason = "The configured leader field is outside a leader preparation round"
                return None
            self.leader_round = current_round
        details = frame.hit("Screen.OperatorDetailsVisible")
        hit = (0, 0, 1, 1)
        hud = current_round, screen_integer(frame, "Screen.Funds")
        if None in hud or (self.hud is not None and hud != self.hud[:2]):
            if kind == "field":
                self.scan_reason = f"Preparation HUD read round and funds as {hud}"
            return None
        if kind == "read":
            identity = chess_identity(self.reader, frame, token_panel=not details)
            if not identity.get("candidateIds"):
                # Stage devices can show a name without operator controls.
                # Consume their panel before the empty-tile branch can win.
                if not (self.allow_missing or self.inferred_remaining):
                    return None
                devices = self.reader.stages[self.stage].get("devices", [])
                names = sorted({device["name"] for device in devices if device.get("name")})
                if not names:
                    return None
                name = frame.text("Board.CarriedName", expected="^(?:" + "|".join(map(re.escape, names)) + ")$")
                if name not in names:
                    return None
                identity = {"kind": "device", "name": name, "candidateIds": []}
            elif not details and identity.get("kind") != "token":
                return None
            identity = self.details.settle(self.tile, identity, bool(identity.get("id")) or identity.get("kind") == "device")
            return self.AnalyzeResult(hit, identity) if identity else None
        if details or (self.reader.stage_hint or frame.stage_id()) != self.stage:
            if kind == "field":
                self.scan_reason = "Operator details were still open" if details else "Stage was not recognized"
            return None
        if kind == "field":
            if self.deploy_cap is None:
                # A targeted equipment inspection already has its tile.
                self.hud = (*hud, None)
                self.facings = dict.fromkeys(self.points)
                return hit
            model = recognizer()
            if model is None:
                self.scan_reason = "Field model is not installed"
                return None
            rows = deployment_rows(model, self.reader, argv.image, self.stage, self.points, params, view=self.view,
                                   field=self.field)
            expected = deployment_count(rows, self.points, self.deploy_cap, self.summons, params["occupancy"])
            self.inferred_remaining = expected is not None
            if expected is None:
                remaining = remaining_deployments(frame, expanded=expanded)
                if remaining is None or not 0 <= remaining <= self.deploy_cap:
                    self.scan_reason = f"Uncertain deployment count and invalid HUD remaining {remaining} on {self.stage}"
                    return None
                expected = self.deploy_cap - remaining
            self.uncertain_tiles.clear()
            result = field_observation(model, self.reader, argv.image, self.stage, self.points,
                                       self.saved_ids, expected, params, self.saved_facings, view=self.view,
                                       field=self.field, summons=self.summons, reviewed=self.reviewed, board=self.board, rows=rows,
                                       uncertain_tiles=self.uncertain_tiles)
            if result is None:
                self.scan_reason = f"Field could not reconcile positions for {expected} operators on {self.stage}"
                return None
            self.facings, self.field_pieces = result
            self.tokens = {tile: identity for row in rows
                           if (tile := (row["row"], row["col"])) in self.summons and row.get("summon")
                           and confident_identity(row, params["identity"])
                           and (identity := token_identity(self.reader, row, f"board:{tile[0]},{tile[1]}"))}
            self.hud = (*hud, self.deploy_cap - expected)
            if self.include_hand:
                from .hand import bare_hand
                self.bare = bare_hand(self.reader, argv.image, dict(round=hud[0], funds=hud[1],
                                                                   remaining=self.hud[2], stageId=self.stage),
                                      reviewed=self.reviewed, view=self.view)
            return hit
        if kind == "empty":
            if self.allow_missing and self.tile is not None:
                # The prosthesis has a board sprite but tapping it opens no details.
                x, y = self.points[self.tile]
                if (frame.hit("BoardRead.MonstrProsthesis", roi=[x - 20, y - 36, 48, 60])
                        or frame.hit("BoardRead.MonstrProsthesisTip", roi=[x - 10, y - 47, 24, 48])):
                    token = MONSTR_PROSTHESIS
                    return self.AnalyzeResult(hit, {"kind": "token", "name": "重构体", "id": token,
                                                    "baseId": token, "candidateIds": [token]})
            return hit if self.allow_missing else None
        if kind == "occupiedTarget":
            if self.tile is None or self.allow_missing or self.tile not in self.facings:
                return None
            model = recognizer()
            if model is None:
                return None
            # Use this frame alone. A smoothed field observation can outlive its target.
            rows = field_rows(model, argv.image, self.stage, {self.tile: self.points[self.tile]},
                              params, view=self.view, field=self.field, all_points=True, include_empty=True)
            if deployment_count(rows, {self.tile}, 1, occupancy=params["occupancy"]) != 1:
                return None
            return (*self.points[self.tile], 1, 1)
        if kind == "pick":
            if self.tile is None:
                return None
            return (*self.points[self.tile], 1, 1)
        return None


_ALLOW_EMPTY_INSPECTION = {
    "BoardRead.Pick": {"post_delay": 600},
    "BoardRead.Empty": {"enabled": True},
}


def require_terminal(tasker: Tasker, entry: str, terminal: str, *, allow_empty: bool = False) -> RunResult:
    job = run_task(tasker, entry, _ALLOW_EMPTY_INSPECTION if allow_empty else None)
    terminals = (terminal, "BoardRead.Empty") if allow_empty else (terminal,)
    if not job.finished(*terminals):
        raise RuntimeError(f"{entry} did not reach {terminal}")
    return job


def inspect_board_positions(tasker: Tasker, reader: Reader, board: dict, tiles: list[tuple[int, int]],
                            hud: tuple[int, int, int], *, view: str = "normal") -> dict:
    """Read only the affected tiles supplied by the ledger."""
    field = board.get("deployField", "normal")
    legal = deployment_tiles(reader.stages[board["stageId"]], field)
    if not set(tiles) <= legal:
        raise ValueError("Layout recovery requested a tile outside the deployable field")
    points = {tile: tile_point(board, *tile, view_name=view) for tile in tiles}
    recognition = BoardReadRecognition(reader, board["stageId"], points, field=field, view=view)
    recognition.allow_missing = True
    recognition.hud = hud
    observed = {}
    with task_recognition(tasker, "ArkBoardRead", recognition):
        def inspect_tile(screen_tasks, tile):
            recognition.tile = tile
            job = require_terminal(screen_tasks, "BoardRead.Inspect", "BoardRead.ReadDetails", allow_empty=True)
            identity = completed_data(job.nodes, job.last)
            observed[tile] = None if identity and identity.get("kind") == "device" else identity
        run_sequence(tasker, [partial(inspect_tile, tile=tile) for tile in tiles], name="BoardRead.InspectSequence")
    return observed


def board_points(board: dict, tiles: set[tuple[int, int]], *, view="normal") -> dict:
    """Feet of deployable tiles in the camera used for this frame."""
    calibrated = {tuple(point[:2]) for point in board["views"][view]["groundCenters"]}
    return {tile: tile_point(board, *tile, view_name=view) for tile in sorted(tiles & calibrated)}


def read_board_tiles(tasker: Tasker, reader: Reader, board: dict, *,
                     include_hand: bool = False, reviewed: ReviewHints | dict[str, str] | None = None,
                     saved_ids: dict[tuple[int, int], str] | None = None,
                     saved_facings: dict[tuple[int, int], str] | None = None,
                     board_summons: dict[tuple[int, int], str | None] | None = None,
                     inspect_tiles: set[tuple[int, int]] | None = None, view: str = "normal") -> dict:
    """Read the requested board area using the Pipeline's selected observation source."""
    stage = board["stageId"]
    field = board.get("deployField", "normal")
    tiles = deployment_tiles(reader.stages[stage], field)
    if inspect_tiles is not None:
        tiles &= inspect_tiles
    points = board_points(board, tiles, view=view)
    if not points:
        raise ValueError("No normal deployment tiles have calibration")
    deploy_cap = None if inspect_tiles is not None else max(
        reader.stages[stage]["options"]["characterLimit"], reader.deploy_cap_floor)
    recognition = BoardReadRecognition(reader, stage, points, deploy_cap=deploy_cap, field=field, view=view)
    recognition.include_hand = include_hand
    recognition.board = board
    recognition.reviewed = reviewed
    recognition.saved_ids = saved_ids or {}
    recognition.saved_facings = saved_facings or {}
    recognition.summons = frozenset(board_summons or ())
    pieces = {}
    summon_tiles = set()

    def inspect(screen_tasks, tile):
        recognition.tile = tile
        recognition.allow_missing = tile in summon_tiles or tile in recognition.uncertain_tiles
        job = require_terminal(screen_tasks, "BoardRead.Inspect", "BoardRead.ReadDetails",
                               allow_empty=recognition.allow_missing)
        identity = completed_data(job.nodes, job.last)
        if (job.last == "BoardRead.Empty" and identity is None) or (identity and identity.get("kind") == "device"):
            return
        row, col = tile
        if identity is None:
            raise RuntimeError(f"No operator identity at {tile}")
        pieces[tile] = {"row": row, "col": col, "facing": recognition.facings[tile], "source": "details", **identity}

    with task_recognition(tasker, "ArkBoardRead", recognition):
        try:
            require_terminal(tasker, "BoardRead.Scan", "BoardRead.Anchor")
        except RuntimeError as error:
            raise RuntimeError(f"{error}: {recognition.scan_reason}") from error
        # Summons are outside the HUD count. A saved one the model names again is settled;
        # inspect the other saved positions when no operator occupies the tile.
        for tile, facing in (board_summons or {}).items():
            if tile in points and tile not in recognition.facings:
                recognition.facings[tile] = facing
                if token := recognition.tokens.get(tile):
                    pieces[tile] = {"row": tile[0], "col": tile[1], "facing": facing, "source": "field", **token}
                else:
                    summon_tiles.add(tile)
        pieces.update(recognition.field_pieces)
        run_sequence(tasker, [partial(inspect, tile=tile) for tile in recognition.facings if tile not in pieces],
                     name="BoardRead.InspectCandidates")
    remaining = recognition.hud[2]
    if recognition.uncertain_tiles:
        observed = sum(p.get("kind", "chess") == "chess" for p in pieces.values())
        if observed != deploy_cap - remaining:
            # The HUD count can trail a sale by seconds. Every doubtful tile is settled by now,
            # so wait for a frame whose count agrees with them. Without one, stop as before.
            recognition.inspected_count = observed
            with task_recognition(tasker, "ArkBoardRead", recognition):
                agreed = run_task(tasker, "BoardRead.Recount").finished("BoardRead.CountAgrees")
            if not agreed:
                raise RuntimeError(f"Expected {deploy_cap - remaining} operators, found {observed} after inspecting "
                                   f"uncertain tiles {sorted(recognition.uncertain_tiles)}")
            remaining = deploy_cap - observed
            if recognition.bare is not None:
                recognition.bare["hud"]["remaining"] = remaining
    if recognition.inferred_remaining:
        # Detail reads can identify an untracked token or a replacement on a former summon tile.
        remaining = deploy_cap - sum(p.get("kind", "chess") == "chess" for p in pieces.values())
        if remaining < 0:
            raise RuntimeError("Field operator count exceeds deployment capacity")
        if recognition.bare is not None:
            recognition.bare["hud"]["remaining"] = remaining
    return {"stageId": stage, "round": recognition.hud[0], "funds": recognition.hud[1],
            "remaining": remaining, "pieces": [pieces[t] for t in recognition.facings if t in pieces],
            "fieldIdentities": len(recognition.field_pieces), "bare": recognition.bare,
            "facingSource": "field", "unreadTiles": sorted(tiles - points.keys())}
