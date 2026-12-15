"""One frozen board for review. Never calibrate the player's roster from this frame."""
import base64
import io
import sys
import time

from .recognition_overlay import ARROWS, field_label


class ManualBoard:
    def __init__(self, seen, review, stage, rnd, limits):
        self.image = seen.image
        self.scene, self.view = seen.scene, seen.view or "normal"
        self.stage = seen.detected_stage or stage
        self.round = ((seen.state or {}).get("match") or {}).get("round") or rnd
        self.review, self.limits = review, limits
        self.stamp = time.time_ns()
        self.rows = self.last = None

    def update(self, observer):
        from ..screen.board.field import field_rows, recognizer, report_field
        from ..screen.board_read import board_points
        from ..screen.deploy import deployment_tiles, field_facing
        if self.last is not None and self.review.clicks.empty() and self.review.edits.empty():
            return
        if not self.stage:
            self.stage = self.review.select_stage(observer.game, observer.stage_choices())
            if not self.stage:
                self.show(observer, ["请选择协防地图"])
                return
        if self.rows is None:
            self.board = observer.board(self.stage, rnd=self.round)
            if not self.board or self.view not in self.board["views"]:
                self.show(observer, ["缺少此视角的地图校准"])
                return
            self.field = self.board.get("deployField", "normal")
            tiles = deployment_tiles(observer.reader.stages[self.stage], self.field)
            self.points = board_points(self.board, tiles, view=self.view)
            model = recognizer()
            if not model:
                self.show(observer, ["未加载战场模型"])
                return
            self.rows = field_rows(model, self.image, self.stage, self.points, self.limits,
                                   field=self.field, view=self.view)
        rows = [r for r in self.rows if r.get("occupied", True) and (r["row"], r["col"]) in self.points]
        self.review.update((self.stamp, self.round, self.stage, self.field), rows, frame=self.stamp)
        if observer.samples:
            # The assist board shares the sample format; its frozen frame is the frame every label is made on.
            reads = {("field", (r["row"], r["col"])): r for r in rows}
            episodes = {key: self.review.occupants.episode(key[1]) for key in reads}
            context = dict(kind="assist", stamp=self.stamp, game=observer.game, round=self.round, stage=self.stage,
                           mirrored=self.field == "bossRight")
            observer.samples.capture(observer.publish, context, self.view, self.image, reads, episodes,
                                     self.review.annotations, frame=self.stamp)
        cells, pieces, labels, truth = [], [], [], []
        for raw in rows:
            pos = raw["row"], raw["col"]
            cell = self.review.corrected(raw, pos)
            cells.append(cell)
            manual = {}
            if pos in self.review.empty:
                manual["occupied"] = False
            if pos in self.review.names:
                manual["operator"] = self.review.names[pos]
            if self.review.facing(pos):
                manual["dir"] = self.review.facing(pos)
            if manual:
                truth.append(dict(row=pos[0], col=pos[1], source="player", **manual))
            if not self.review.on_board(raw):
                continue
            direction = manual.get("dir", raw.get("dir"))
            arrow = ARROWS.get(field_facing(self.field, direction), "?")
            if not self.review.facing(pos) and raw.get("dir_confidence", 0) < self.limits["direction"]:
                arrow = "?"
            labels.append(f"({pos[0]},{pos[1]}) {field_label(cell)}{arrow}")
            if piece := observer.piece(cell):
                pieces.append(dict(piece, row=pos[0], col=pos[1], dir=direction))
        report_field(observer.reader, cells, self.stage, self.points, self.limits, board=self.board, view=self.view)
        self.show(observer, ["   ".join(labels[i:i+2]) for i in range(0, len(labels), 2)] or ["未识别到场上干员"])
        if observer.events.wants("manual_board") and truth != self.last:
            frame = None
            if self.last is None:
                from PIL import Image
                buffer = io.BytesIO()
                Image.fromarray(self.image[:, :, ::-1]).save(buffer, "PNG", compress_level=2)
                frame = base64.b64encode(buffer.getvalue()).decode()
            observer.publish("manual_board", stamp=self.stamp, scene=self.scene, stage=self.stage,
                             roundNumber=self.round, view=self.view, fieldRows=self.rows, board=pieces, truth=truth,
                             frame=frame)
        self.last = truth

    def show(self, observer, lines):
        stage = (self.stage or "?").split("_")[-1].upper()
        title = f"协防快照  ·  {stage}  ·  第 {self.round or '?'} 回合"
        print("[观战]", title, *lines, file=sys.stderr, flush=True)
        observer.publish("status", lines=[title, *lines, "自动观战已暂停", "Ctrl+Alt+F9 重拍  /  Ctrl+Alt+F10 返回"])
