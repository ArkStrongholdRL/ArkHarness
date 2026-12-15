"""Feed the recognition overlay from MaaFW node events. Display only: nothing here steers a task.

The shop panel tilts the camera, so its button clicks are published as they finish instead of waiting
for the next screen read. Each deployment starts from a board frame (Board.Begin); the field model
reads that frame on a worker thread so the drag is never delayed.
"""

import logging
from queue import Full, Queue
from threading import Thread

from maa.context import ContextEventSink

from .native import recognition_data

LOG = logging.getLogger(__name__)
SHOP_BUTTONS = {"Scene.OpenRack": True, "Scene.FoldShop": False}
# Clicks that open an operator's detail panel, and actions after which it is gone again.
PANEL_OPENERS = {"BoardRead.Pick", "Hand.Pick", "HandSale.Open", "Board.OpenSellDetails", "Withdraw.Pick"}
PANEL_CLOSERS = {"Scene.CloseOperator", "BoardRead.ReadDetails", "Hand.ReadDetails", "Hand.CloseToken",
                 "HandSale.Dismiss", "HandSale.Click", "Board.ClickSell", "Withdraw.Click"}


class OverlayWatch(ContextEventSink):
    def __init__(self, reader, publish, board_of):
        super().__init__()
        self.reader, self.publish, self.board_of = reader, publish, board_of
        self.frames = Queue(maxsize=1)
        Thread(target=self._preview, name="deploy-preview", daemon=True).start()

    def on_raw_notification(self, context, msg, details):
        try:
            name = details.get("name")
            if msg == "Node.Action.Starting" and name in PANEL_OPENERS:
                self.publish("inspect", open=True)  # Hide before the panel covers the board.
            elif msg == "Node.Action.Succeeded" and name in PANEL_CLOSERS:
                self.publish("inspect", open=False)
            elif msg == "Node.Action.Succeeded":
                expanded = SHOP_BUTTONS.get(name)
                if name == "Shop.SwitchView":
                    switch = next(recognition_data(context.tasker.get_recognition_detail(details["reco_id"])), None)
                    expanded = None if switch is None else not switch["before"]["expanded"]
                if expanded is not None:
                    self.publish("view", expanded=expanded)
            elif msg == "Node.Recognition.Succeeded" and name == "Board.Begin":
                # The newest screenshot is the one Board.Begin just matched; the drag captures nothing new.
                params = context.get_node_data("BoardRead.Anchor")["recognition"]["param"]["custom_recognition_param"]
                self.publish("view", expanded=False)
                try:
                    self.frames.put_nowait((context.tasker.controller.cached_image, params))
                except Full:
                    pass  # The previous deployment is still being read; skip this frame.
        except Exception:
            LOG.debug("Overlay event ignored", exc_info=True)

    def _preview(self):
        while True:
            try:
                self.read(*self.frames.get())
            except Exception:
                LOG.debug("Deployment preview skipped", exc_info=True)

    def read(self, image, params):
        from .board.field import field_rows, recognizer, report_field
        from .board_read import board_points
        from .deploy import deployment_tiles
        model, board = recognizer(), self.board_of()
        if model is None or board is None:
            return
        if image.shape != (720, 1280, 3):
            from .device.win32 import normalize_frame  # Win32 captures can be a few rows off.
            image = normalize_frame(image)
        stage, field = board["stageId"], board.get("deployField", "normal")
        points = board_points(board, deployment_tiles(self.reader.stages[stage], field))
        rows = field_rows(model, image, stage, points, params, field=field)
        report_field(self.reader, rows, stage, points, params, board=board)
