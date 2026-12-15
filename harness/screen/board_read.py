"""Read calibrated board positions and operator details through MaaFramework."""

import argparse
import json
import re
from collections import Counter
from functools import partial
from pathlib import Path

from maa.context import Context
from maa.custom_recognition import CustomRecognition
from maa.tasker import Tasker

from ..planning.layout import MONSTR_PROSTHESIS
from .capture import add_session_args, session
from .deploy import FACING_MARKERS, deployment_tiles, field_facing, matches_facing, read_board, tile_point
from .native import Frame, completed_data
from .board.field import field_observation, recognizer
from .session import RunResult, run as run_task, run_sequence, task_recognition
from .read import CATALOG, ROOT, Reader, chess_identity, screen_integer


class BoardReadRecognition(CustomRecognition):
    def __init__(self, reader: Reader, stage: str, points: dict, expected_facings: dict | None = None,
                 verified_up: set | None = None, expected_remaining: int | None = None,
                 deploy_cap: int | None = None, known_layout: dict | None = None, field: str = "normal"):
        super().__init__()
        self.reader = reader
        self.stage = stage
        self.points = points
        self.expected_facings = expected_facings
        self.verified_up = verified_up or set()
        self.expected_remaining = expected_remaining
        self.deploy_cap = deploy_cap
        self.known_layout = known_layout
        self.allow_missing = known_layout is not None
        self.field = field
        self.leader_round = None
        self.hud = None
        self.tile = None
        self.markers = {}
        self.saved_ids = {}
        self.saved_facings = {}
        self.field_pieces = None
        self.include_hand = False
        self.bare = None
        self.scan_reason = "The preparation board was not visible"

    def directions(self, frame: Frame, tile: tuple[int, int]) -> tuple[str, ...]:
        point = self.points[tile]
        visible = tuple(direction for direction in FACING_MARKERS if matches_facing(frame, point, direction))
        if visible:
            return tuple(field_facing(self.field, direction) for direction in visible)
        # A sprite can hide the main arrow while leaving its lower wing or upper tip visible.
        x, y = point
        fragments = (
            ("RIGHT", [x + 24, y + 8, 19, 24], 50),
            ("UP", [x - 16, y - 33, 22, 21], 10),
        )
        return tuple(field_facing(self.field, direction) for direction, roi, count in fragments
                     if frame.hit("Board.FacingMarker", roi=roi, count=count))

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult | tuple | None:
        if argv.image.shape != (720, 1280, 3):
            return None
        params = json.loads(argv.custom_recognition_param)
        kind = params["kind"] if isinstance(params, dict) else params
        if kind == "field":
            # The left leader board shares normal geometry. The right board is mirrored.
            if self.field not in ("normal", "bossLeft") or self.deploy_cap is None or self.expected_remaining is not None:
                return None
            model = recognizer()
            if model is None or not (model.is_validated(self.stage) or self.stage in params.get("assistStages", ())):
                return None
        frame = Frame(context, argv.image)
        if frame.scene() != "preparation" or not frame.hit("Rest.Text") or frame.hit("Shop.Expanded"):
            return None
        current_round = screen_integer(frame, "Round.Number", r"回合([0-9]+)")
        if self.field != "normal" and self.leader_round != current_round:
            mode = self.reader.read_mode(frame)
            if not mode or current_round is None or current_round not in (mode.get("bossRound"), mode.get("hiddenRound")):
                self.scan_reason = "The configured leader field is outside a leader preparation round"
                return None
            self.leader_round = current_round
        board_details = frame.hit("Withdraw.Icon")
        details = board_details or frame.hit("Screen.OperatorDetails") or frame.hit("HandSale.Button")
        hit = (0, 0, 1, 1)
        hud = (
            current_round,
            screen_integer(frame, "Screen.Funds"),
            screen_integer(frame, "Screen.DeployCollapsed"),
        )
        if None in hud or (self.hud is not None and hud != self.hud):
            if kind == "scan":
                self.scan_reason = f"Preparation HUD read round, funds and remaining as {hud}"
            return None
        if kind == "read":
            identity = chess_identity(self.reader, frame)
            if not board_details and identity.get("kind") != "token":
                if not details or not self.allow_missing or identity.get("candidateIds"):
                    return None
                devices = self.reader.stages[self.stage].get("devices", [])
                names = sorted({device["name"] for device in devices if device.get("name")})
                if not names:
                    return None
                name = frame.text("Board.CarriedName", expected="^(?:" + "|".join(map(re.escape, names)) + ")$")
                if name not in names:
                    return None
                identity = {"kind": "device", "name": name, "candidateIds": []}
            return self.AnalyzeResult(hit, identity)
        if details or (self.reader.stage_hint or frame.stage_id()) != self.stage:
            if kind == "scan":
                self.scan_reason = "Operator details were still open" if details else "Stage was not recognized"
            return None
        if kind == "field":
            result = field_observation(model, self.reader, argv.image, self.stage, self.points, self.known_layout,
                                       self.saved_ids, self.deploy_cap - hud[2], params, self.saved_facings)
            if result is None:
                return None
            self.hud = hud
            self.markers, self.field_pieces = result
            if self.include_hand:
                from .hand import bare_hand
                self.bare = bare_hand(self.reader, argv.image, dict(round=hud[0], funds=hud[1],
                                                                   remaining=hud[2], stageId=self.stage))
            return hit
        if kind == "scan":
            if self.expected_remaining is not None and hud[2] != self.expected_remaining:
                self.scan_reason = f"Read {hud[2]} remaining deployments, expected {self.expected_remaining}"
                return None
            self.hud = hud
            if self.known_layout is not None:
                known_chess = sum(name not in self.reader.tokens for name, _ in self.known_layout.values())
                if self.deploy_cap - hud[2] > known_chess:
                    self.scan_reason = (f"HUD reports {self.deploy_cap - hud[2]} operators, but only "
                                        f"{known_chess} operator positions are recorded")
                    return None
                self.markers = {tile: (facing,) for tile, (_, facing) in self.known_layout.items()}
                # A move can leave an operator on its old tile while a deployment
                # stays on the bench. Collect candidates from this same prep frame.
                if self.field == "normal" and self.deploy_cap - hud[2] < known_chess:
                    for tile, point in self.points.items():
                        if tile in self.known_layout:
                            continue
                        seen = tuple(d for d in FACING_MARKERS if matches_facing(frame, point, d))
                        if len(seen) == 1:
                            self.markers[tile] = seen
                return hit
            directions = {tile: self.directions(frame, tile) for tile in self.points}
            if report := getattr(self.reader, "report_recognition", None):
                report("recognition", source="markers", stage=self.stage,
                       cells=[dict(point=self.points[tile], dir=seen[0] if len(seen) == 1 else None)
                              for tile, seen in directions.items() if seen])
            if self.deploy_cap is not None:
                # Idle animations can cover an arrow entirely for part of a cycle.
                self.markers = {tile: tuple(sorted(set(seen).union(self.markers.get(tile, ()))))
                                for tile, seen in directions.items()}
                occupied = [seen for seen in self.markers.values() if seen]
                if len(occupied) != self.deploy_cap - hud[2] or any(len(seen) != 1 for seen in occupied):
                    ambiguous = [tile for tile, seen in self.markers.items() if len(seen) > 1]
                    self.scan_reason = (f"Found {len(occupied)} marked tiles for {self.deploy_cap - hud[2]} "
                                        f"operators, ambiguous arrows at {ambiguous}")
                    return None
            else:
                self.markers = directions
            if self.expected_facings is not None:
                seen = {tile: ds[0] if len(ds) == 1 else None for tile, ds in self.markers.items() if ds}
                missing = self.expected_facings.keys() - seen.keys()
                wrong = any(tile not in self.expected_facings or self.expected_facings[tile] != direction
                            for tile, direction in seen.items())
                hidden = {tile for tile in self.verified_up if self.expected_facings.get(tile) == "UP"}
                if wrong or missing and (not missing <= hidden or self.expected_remaining is None):
                    self.scan_reason = f"Visible arrows disagree with the planned facings: {seen}"
                    return None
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
        if kind == "pick":
            if self.tile is None:
                return None
            if not self.allow_missing and self.field_pieces is None:
                visible = self.directions(frame, self.tile)
                if visible and visible != self.markers[self.tile]:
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
                            hud: tuple[int, int, int]) -> dict:
    """Read only the affected tiles supplied by the ledger."""
    field = board.get("deployField", "normal")
    legal = deployment_tiles(reader.stages[board["stageId"]], field)
    if not set(tiles) <= legal:
        raise ValueError("Layout recovery requested a tile outside the deployable field")
    points = {tile: tile_point(board, *tile, view_name="normal") for tile in tiles}
    recognition = BoardReadRecognition(reader, board["stageId"], points, known_layout={}, field=field)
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


def read_board_tiles(tasker: Tasker, reader: Reader, board: dict, *,
                     include_hand: bool = False, saved_ids: dict[tuple[int, int], str] | None = None,
                     saved_facings: dict[tuple[int, int], str] | None = None,
                     board_summons: dict[tuple[int, int], str | None] | None = None,
                     inspect_tiles: set[tuple[int, int]] | None = None,
                     expected_facings: dict[tuple[int, int], str] | None = None,
                     verified_up: set[tuple[int, int]] | None = None,
                     expected_remaining: int | None = None,
                     known_layout: dict[tuple[int, int], tuple[str, str | None]] | None = None) -> dict:
    """Read the requested board area using the Pipeline's selected observation source."""
    stage = board["stageId"]
    field = board.get("deployField", "normal")
    tiles = deployment_tiles(reader.stages[stage], field)
    if inspect_tiles is not None:
        tiles &= inspect_tiles
    calibrated = {tuple(point[:2]) for point in board["views"]["normal"]["groundCenters"]}
    points = {tile: tile_point(board, *tile, view_name="normal") for tile in sorted(tiles & calibrated)}
    if not points:
        raise ValueError("No normal deployment tiles have calibration")
    deploy_cap = (reader.stages[stage]["options"].get("characterLimit")
                  if inspect_tiles is None and expected_facings is None else None)
    if deploy_cap is not None:
        deploy_cap = max(deploy_cap, reader.deploy_cap_floor)
    if known_layout is not None and (deploy_cap is None or not known_layout.keys() <= points.keys()):
        raise ValueError("The saved layout must use calibrated board tiles")
    recognition = BoardReadRecognition(reader, stage, points, expected_facings, verified_up, expected_remaining,
                                       deploy_cap, known_layout, field)
    recognition.include_hand = include_hand
    recognition.saved_ids = saved_ids or {}
    recognition.saved_facings = saved_facings or {}
    pieces = {}
    summon_tiles = {}

    def inspect(screen_tasks, tile):
        recognition.tile = tile
        recognition.allow_missing = known_layout is not None or tile in summon_tiles
        job = require_terminal(screen_tasks, "BoardRead.Inspect", "BoardRead.ReadDetails",
                               allow_empty=recognition.allow_missing)
        identity = completed_data(job.nodes, job.last)
        if (job.last == "BoardRead.Empty" and identity is None) or (identity and identity.get("kind") == "device"):
            return
        row, col = tile
        if identity is None or (known_layout is not None and tile in known_layout
                                and identity["name"] != known_layout[tile][0]):
            raise RuntimeError(f"The operator at ({row}, {col}) did not match the saved board")
        directions = recognition.markers[tile]
        pieces[tile] = {"row": row, "col": col, "facing": directions[0] if len(directions) == 1 else None,
                        **identity}

    with task_recognition(tasker, "ArkBoardRead", recognition):
        try:
            require_terminal(tasker, "BoardRead.Scan", "BoardRead.Anchor")
        except RuntimeError as error:
            raise RuntimeError(f"{error}: {recognition.scan_reason}") from error
        # A full resume scan discards the saved operator layout. Neither the field
        # model nor the HUD operator count covers summons. Inspect their old tiles
        # as candidates only, without overwriting a newly observed occupant.
        if known_layout is None:
            for tile, facing in (board_summons or {}).items():
                if tile in points and not recognition.markers.get(tile):
                    summon_tiles[tile] = facing
                    recognition.markers[tile] = (facing,)
        candidates = [tile for tile, directions in recognition.markers.items()
                      if directions and (inspect_tiles is None or tile in inspect_tiles)]
        pieces.update(recognition.field_pieces or {})
        run_sequence(tasker, [partial(inspect, tile=tile) for tile in candidates if tile not in pieces],
                     name="BoardRead.InspectCandidates")
        if known_layout is not None:
            # An arrow only proposes a location. Require a matching operator
            # from a missing saved tile before accepting a relocation.
            missing = Counter((name, recognition.saved_ids.get(tile)) for tile, (name, _) in known_layout.items()
                              if tile not in pieces and name not in reader.tokens)
            for tile, piece in pieces.items():
                if tile in known_layout:
                    continue
                name, exact = piece["name"], piece.get("id")
                key = (name, exact) if missing[name, exact] else (name, None)
                if piece.get("kind", "chess") != "chess" or not exact or not missing[key]:
                    raise RuntimeError(f"Unexpected operator at {tile} outside the saved board: {name}")
                missing[key] -= 1
            expected = deploy_cap - recognition.hud[2]
            chess_count = sum(p.get("kind", "chess") == "chess" for p in pieces.values())
            if chess_count != expected:
                unread = [tile for tile in candidates if tile not in pieces]
                raise RuntimeError(f"Read {chess_count} saved board operators but HUD reports {expected}; "
                                   f"unread saved tiles: {unread}")
    ordered = [pieces[tile] for tile in candidates if tile in pieces]
    scanned_markers = ({(p["row"], p["col"]): (p["facing"],) for p in ordered}
                       if known_layout is not None or summon_tiles else recognition.markers)
    facing_source = "track" if known_layout is not None or any(p["facing"] is None for p in ordered) else "markers"
    return {"stageId": stage, "round": recognition.hud[0], "funds": recognition.hud[1],
            "remaining": recognition.hud[2], "pieces": ordered,
            "fieldIdentities": len(recognition.field_pieces or {}), "bare": recognition.bare,
            "facingSource": "field" if recognition.field_pieces is not None else facing_source,
            "markedTiles": [tile for tile, directions in scanned_markers.items() if directions],
            "facings": [{"row": row, "col": col, "facing": directions[0] if len(directions) == 1 else None}
                        for (row, col), directions in scanned_markers.items() if directions],
            "scannedTiles": list(points), "unreadTiles": sorted(tiles - calibrated)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--board", type=Path, default=ROOT / "calib/board.json")
    add_session_args(parser, catalog=CATALOG)
    args = parser.parse_args()
    try:
        screen_session = session(args.adb, args.address, args.ocr_resource, catalog=args.catalog)
        tasker, reader = screen_session.tasker, screen_session.reader
        result = read_board_tiles(tasker, reader, read_board(args.board))
        print(json.dumps(result, ensure_ascii=False))
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
