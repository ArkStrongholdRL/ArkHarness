"""Read calibrated board positions and operator details through MaaFramework."""

import argparse
import json
import logging
import re
from functools import partial
from pathlib import Path

from maa.context import Context
from maa.custom_recognition import CustomRecognition
from maa.tasker import Tasker

from ..layout import MONSTR_PROSTHESIS
from .capture import add_session_args, session
from .deploy import FACING_MARKERS, deployment_tiles, matches_facing, read_board, tile_point
from .native import Frame, completed_data
from .session import RunResult, run as run_task, run_sequence, task_recognition
from .read import CATALOG, ROOT, Reader, chess_identity, screen_integer


LOG = logging.getLogger(__name__)


class BoardReadRecognition(CustomRecognition):
    def __init__(self, reader: Reader, stage: str, points: dict, expected_facings: dict | None = None,
                 verified_up: set | None = None, expected_remaining: int | None = None,
                 deploy_cap: int | None = None, known_layout: dict | None = None, field: str = "normal",
                 discover: bool = False):
        super().__init__()
        self.reader = reader
        self.stage = stage
        self.points = points
        self.expected_facings = expected_facings
        self.verified_up = verified_up or set()
        self.expected_remaining = expected_remaining
        self.deploy_cap = deploy_cap
        self.known_layout = known_layout
        self.discover = discover
        self.allow_missing = known_layout is not None or discover
        self.field = field
        self.leader_round = None
        self.hud = None
        self.tile = None
        self.markers = {}
        self.occupancy_model = None
        self.occupancy_scores = {}
        self.scan_reason = "The preparation board was not visible"

    def directions(self, frame: Frame, tile: tuple[int, int], *, partial: bool = True) -> tuple[str, ...]:
        point = self.points[tile]
        visible = tuple(direction for direction in FACING_MARKERS if matches_facing(frame, point, direction))
        if visible or not partial:
            return visible
        # A sprite can hide the main arrow while leaving its lower wing or upper tip visible.
        x, y = point
        fragments = (
            ("RIGHT", [x + 24, y + 8, 19, 24], 50),
            ("UP", [x - 16, y - 33, 22, 21], 10),
        )
        return tuple(direction for direction, roi, count in fragments
                     if frame.hit("Board.FacingMarker", roi=roi, count=count))

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult | tuple | None:
        if argv.image.shape != (720, 1280, 3):
            return None
        frame = Frame(context, argv.image)
        if frame.scene() != "preparation" or not frame.hit("ArkRestText") or frame.hit("Shop.Expanded"):
            return None
        kind = json.loads(argv.custom_recognition_param)
        current_round = screen_integer(frame, "ArkRoundNumber", r"回合([0-9]+)")
        if self.field != "normal" and self.leader_round != current_round:
            mode = self.reader.read_mode(frame)
            if not mode or current_round is None or current_round not in (mode.get("bossRound"), mode.get("hiddenRound")):
                self.scan_reason = "The configured leader field is outside a leader preparation round"
                return None
            self.leader_round = current_round
        board_details = frame.hit("Withdraw.Icon")
        details = board_details or frame.hit("Screen.OperatorDetails") or frame.hit("HandSale.Button")
        hit = (0, 0, 1, 1)
        if kind == "reset":
            return hit if details else None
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
        if kind == "mergeCandidates":
            marked = [tile for tile in self.points if self.directions(frame, tile, partial=False)]
            return self.AnalyzeResult(hit, {"marked": marked})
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
                return hit
            directions = {tile: self.directions(frame, tile) for tile in self.points}
            if self.occupancy_model is not None:
                from .occupancy import board_occupancy

                try:
                    self.occupancy_scores = board_occupancy(argv.image, self.points, self.occupancy_model)
                except (OSError, RuntimeError, ValueError):
                    self.occupancy_scores = {}
                    LOG.warning("Board occupancy model could not read this frame", exc_info=True)
            if self.deploy_cap is not None and not self.discover:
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
            if not self.allow_missing:
                visible = self.directions(frame, self.tile)
                if visible and visible != self.markers[self.tile]:
                    return None
            return (*self.points[self.tile], 1, 1)
        return None


_ALLOW_EMPTY_INSPECTION = {
    "BoardRead.Pick": {"next": ["BoardRead.ReadDetails", "BoardRead.Empty"], "post_delay": 600},
}


def require_terminal(tasker: Tasker, entry: str, terminal: str, *, allow_empty: bool = False) -> RunResult:
    job = run_task(tasker, entry, _ALLOW_EMPTY_INSPECTION if allow_empty else None)
    terminals = (terminal, "BoardRead.Empty") if allow_empty else (terminal,)
    if not job.finished(*terminals):
        raise RuntimeError(f"{entry} did not reach {terminal}")
    return job


def find_board_piece(tasker: Tasker, reader: Reader, board: dict, tiles: list[tuple[int, int]],
                     expected_id: str, expected_hud: tuple[int, int, int]) -> tuple[int, int]:
    """Read a newly merged elite at one of the tiles occupied by its consumed copies."""
    points = {tile: tile_point(board, *tile, view_name="normal") for tile in tiles}
    recognition = BoardReadRecognition(reader, board["stageId"], points, known_layout={},
                                       field=board.get("deployField", "normal"))
    recognition.hud = expected_hud
    survivor = None
    with task_recognition(tasker, "ArkBoardRead", recognition):
        job = run_task(tasker, "BoardRead.MergeCandidates")
        hints = completed_data(job.nodes, "BoardRead.MergeMarkers")
        if hints is not None:
            marked = {tuple(tile) for tile in hints["marked"]}
            tiles = sorted(tiles, key=lambda tile: tile not in marked)
        def inspect_tile(screen_tasks, tile):
            nonlocal survivor
            if survivor is not None:
                return
            recognition.tile = tile
            job = run_task(screen_tasks, "BoardRead.Inspect", _ALLOW_EMPTY_INSPECTION)
            if not job.finished("BoardRead.ReadDetails"):
                if "BoardRead.ReadDetails" in job.names:
                    raise RuntimeError("MFW did not read board details for BoardRead.Inspect")
                return
            identity = completed_data(job.nodes, "BoardRead.ReadDetails")
            if identity and expected_id in identity["candidateIds"]:
                survivor = tile
        run_sequence(tasker, [partial(inspect_tile, tile=tile) for tile in tiles], name="BoardRead.InspectSequence")
    if survivor is not None:
        return survivor
    raise RuntimeError(f"Merged operator {expected_id} was not found at any consumed tile: {tiles}")


def inspect_board_positions(tasker: Tasker, reader: Reader, board: dict, tiles: list[tuple[int, int]],
                            hud: tuple[int, int, int], *, include_devices: bool = False,
                            merged_id: str | None = None) -> dict:
    """Probe affected tiles, stopping at a confirmed sole merge survivor when requested."""
    field = board.get("deployField", "normal")
    legal = deployment_tiles(reader.stages[board["stageId"]], field)
    if not set(tiles) <= legal:
        raise ValueError("Layout recovery requested a tile outside the deployable field")
    points = {tile: tile_point(board, *tile, view_name="normal") for tile in tiles}
    recognition = BoardReadRecognition(reader, board["stageId"], points, known_layout={}, field=field)
    recognition.hud = hud
    observed = {}
    with task_recognition(tasker, "ArkBoardRead", recognition):
        if merged_id is not None and len(tiles) > 1:
            job = run_task(tasker, "BoardRead.MergeCandidates")
            hints = completed_data(job.nodes, "BoardRead.MergeMarkers")
            if hints is not None and len(hints["marked"]) == 1:
                survivor = tuple(hints["marked"][0])
                tiles = [survivor, *(tile for tile in tiles if tile != survivor)]
        found_merge = False

        def inspect_tile(screen_tasks, tile):
            nonlocal found_merge
            if found_merge:
                return
            recognition.tile = tile
            job = require_terminal(screen_tasks, "BoardRead.Inspect", "BoardRead.ReadDetails", allow_empty=True)
            identity = completed_data(job.nodes, job.last)
            observed[tile] = None if not include_devices and identity and identity.get("kind") == "device" else identity
            if merged_id is not None and identity and identity.get("id") == merged_id:
                found_merge = True
        run_sequence(tasker, [partial(inspect_tile, tile=tile) for tile in tiles], name="BoardRead.InspectSequence")
    return observed


def read_board_tiles(tasker: Tasker, reader: Reader, board: dict, *,
                     inspect_tiles: set[tuple[int, int]] | None = None,
                     expected_facings: dict[tuple[int, int], str] | None = None,
                     verified_up: set[tuple[int, int]] | None = None,
                     expected_remaining: int | None = None,
                     known_layout: dict[tuple[int, int], tuple[str, str | None]] | None = None,
                     search_hints: tuple[tuple[int, int], ...] | None = None,
                     occupancy_model: Path | None = None,
                     allow_full: bool = False) -> dict:
    """With a live ledger, verify occupant identities and carry its facing values forward."""
    stage = board["stageId"]
    field = board.get("deployField", "normal")
    tiles = deployment_tiles(reader.stages[stage], field)
    if search_hints is not None and not allow_full:
        tiles &= set(search_hints)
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
                                       deploy_cap, known_layout, field, discover=search_hints is not None)
    if search_hints is not None and field == "normal" and known_layout is None:
        recognition.occupancy_model = occupancy_model
    pieces = {}

    def inspect(screen_tasks, tile):
        recognition.tile = tile
        job = require_terminal(screen_tasks, "BoardRead.Inspect", "BoardRead.ReadDetails",
                               allow_empty=recognition.allow_missing)
        identity = completed_data(job.nodes, job.last)
        if (job.last == "BoardRead.Empty" and identity is None) or (identity and identity.get("kind") == "device"):
            return
        row, col = tile
        if identity is None or (known_layout is not None and identity["name"] != known_layout[tile][0]):
            raise RuntimeError(f"The operator at ({row}, {col}) did not match the saved board")
        directions = recognition.markers[tile]
        pieces[tile] = {"row": row, "col": col, "facing": directions[0] if len(directions) == 1 else None,
                        **identity}

    with task_recognition(tasker, "ArkBoardRead", recognition):
        try:
            require_terminal(tasker, "BoardRead.Scan", "BoardRead.Anchor")
        except RuntimeError as error:
            raise RuntimeError(f"{error}: {recognition.scan_reason}") from error
        candidates = [tile for tile, directions in recognition.markers.items()
                      if directions and (inspect_tiles is None or tile in inspect_tiles)]
        if search_hints is not None:
            candidates = list(dict.fromkeys([*candidates, *(tile for tile in search_hints if tile in points)]))
            scored = recognition.occupancy_scores
            occupied = (tile for tile in sorted(scored, key=scored.get, reverse=True) if scored[tile] >= 0.9)
            candidates = list(dict.fromkeys([*candidates, *occupied]))
        run_sequence(tasker, [partial(inspect, tile=tile) for tile in candidates], name="BoardRead.InspectCandidates")
        if recognition.allow_missing:
            expected = deploy_cap - recognition.hud[2]
            missing = [tile for tile in candidates if tile not in pieces]
            chess_count = sum(p.get("kind", "chess") == "chess" for p in pieces.values())
            if allow_full and search_hints is not None and chess_count < expected:
                def search(screen_tasks, tile):
                    nonlocal chess_count
                    if chess_count >= expected:
                        return
                    candidates.append(tile)
                    inspect(screen_tasks, tile)
                    if tile in pieces and pieces[tile].get("kind", "chess") == "chess":
                        chess_count += 1
                remaining_tiles = points.keys() - set(candidates)
                if recognition.occupancy_scores:
                    remaining_tiles = sorted(remaining_tiles, key=recognition.occupancy_scores.get, reverse=True)
                run_sequence(tasker, [partial(search, tile=tile) for tile in remaining_tiles],
                             name="BoardRead.RecoverPositions")
            if chess_count != expected:
                unread = [tile for tile in missing if tile not in pieces]
                raise RuntimeError(f"Read {chess_count} saved board operators but HUD reports {expected}; "
                                   f"unread saved tiles: {unread}")
    ordered = [pieces[tile] for tile in candidates if tile in pieces]
    scanned_markers = ({(p["row"], p["col"]): (p["facing"],) for p in ordered}
                       if recognition.allow_missing else recognition.markers)
    return {"stageId": stage, "round": recognition.hud[0], "funds": recognition.hud[1],
            "remaining": recognition.hud[2], "pieces": ordered,
            "facingSource": "track" if known_layout is not None or any(p["facing"] is None for p in ordered)
            else "markers",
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
