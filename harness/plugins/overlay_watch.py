"""Feed the recognition overlay from MaaFW node events, through the node-event hook. Display only: nothing here
steers a task.

The shop panel tilts the camera, so its button clicks are published as they finish instead of waiting
for the next screen read. Each deployment starts from a board frame (Board.Begin): the field and the
hand are read from it. The frame that shows the direction picker comes after the drop, so the hand is
read again there. The models run on a worker thread so the drag is never delayed.
"""

import logging
from queue import Full, Queue
from threading import Thread

from maa.context import ContextEventSink

from ..screen.native import recognition_data

LOG = logging.getLogger(__name__)
SHOP_BUTTONS = {"Scene.OpenRack": True, "Scene.FoldShop": False}
# The pickup node tells which camera a drag started from; the game returns to it.
PICKUPS = {"Board.PickHand": "normal", "Board.PickHandOpen": "shopExpanded"}
# Recognitions on the frame after a drop; the picker covers part of the board, never the hand.
DROPPED = {"Board.ChooseFacing", "Board.PlacementWithoutSwipe"}
# Clicks that open an operator's detail panel, and actions after which it is gone again.
PANEL_OPENERS = {"BoardRead.Pick", "Hand.Pick", "HandSale.Open", "Board.OpenSellDetails", "Withdraw.Pick",
                 "Board.OpenSellDetailsExpanded", "Withdraw.PickExpanded"}
PANEL_CLOSERS = {"Scene.CloseOperator", "BoardRead.ReadDetails", "Hand.ReadDetails", "Hand.CloseToken",
                 "HandSale.Dismiss", "HandSale.Click", "Board.ClickSell", "Withdraw.Click"}


class OverlayWatch(ContextEventSink):
    def __init__(self, reader, publish, board_of):
        super().__init__()
        self.reader, self.publish, self.board_of = reader, publish, board_of
        self.frames = Queue(maxsize=3)
        self.view = "normal"
        Thread(target=self._preview, name="deploy-preview", daemon=True).start()

    def on_raw_notification(self, context, msg, details):
        try:
            name = details.get("name")
            if msg == "Node.Action.Starting" and name in PANEL_OPENERS:
                self.publish("inspect", open=True)  # Hide before the panel covers the board.
            elif msg == "Node.Action.Succeeded" and name in PICKUPS:
                self.view = PICKUPS[name]
                self.publish("view", expanded=self.view == "shopExpanded")
            elif msg == "Node.Action.Succeeded" and name in PANEL_CLOSERS:
                self.publish("inspect", open=False)
            elif msg == "Node.Action.Succeeded":
                expanded = SHOP_BUTTONS.get(name)
                if name == "Shop.SwitchView":
                    switch = next(recognition_data(context.tasker.get_recognition_detail(details["reco_id"])), None)
                    expanded = None if switch is None else not switch["before"]["expanded"]
                if expanded is not None:
                    self.publish("view", expanded=expanded)
            elif msg == "Node.Recognition.Succeeded" and (name == "Board.Begin" or name in DROPPED):
                # The newest screenshot is the one this recognition just matched.
                params, view = None, self.view
                if name == "Board.Begin":
                    params = context.get_node_data("BoardRead.Anchor")["recognition"]["param"]["custom_recognition_param"]
                    view = "normal"
                    self.publish("view", expanded=False)
                try:
                    self.frames.put_nowait((context.tasker.controller.cached_image, params, view))
                except Full:
                    pass  # Earlier frames are still being read; skip this one.
        except Exception:
            LOG.debug("Overlay event ignored", exc_info=True)

    def _preview(self):
        while True:
            try:
                self.read(*self.frames.get())
            except Exception:
                LOG.debug("Deployment preview skipped", exc_info=True)

    def read(self, image, params, view):
        """Read the hand, and the field too when board thresholds are given."""
        from ..screen.board.field import field_rows, recognizer, report_field
        from ..screen.board_read import board_points
        from ..screen.deploy import deployment_tiles
        from ..screen.hand import report_bench
        model = recognizer()
        if model is None:
            return
        if image.shape != (720, 1280, 3):
            from ..screen.device.win32 import normalize_frame  # Win32 captures can be a few rows off.
            image = normalize_frame(image)
        report_bench(self.reader, model.recognize_bench(image[:, :, ::-1], include_empty=True, view=view), view)
        board = self.board_of() if params is not None else None
        if board is None:
            return
        stage, field = board["stageId"], board.get("deployField", "normal")
        points = board_points(board, deployment_tiles(self.reader.stages[stage], field))
        rows = field_rows(model, image, stage, points, params, field=field)
        report_field(self.reader, rows, stage, points, params, board=board)
