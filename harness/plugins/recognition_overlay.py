"""Windows-only, click-through display of the latest MaaFW observations."""
import ctypes as C
import logging
import os
from ctypes import wintypes as W
from functools import lru_cache
from threading import Event, Thread

from PIL import Image, ImageDraw, ImageFont

LOG = logging.getLogger(__name__)
ARROWS = {"RIGHT": "→", "LEFT": "←", "UP": "↑", "DOWN": "↓"}
# The shop panel lifts the camera: board tiles and hand slots move between these two views.
EXPANDED, NORMAL = "shopExpanded", "normal"
HAND_CONFIDENCE = 0.8
# Observe mode draws a box around each read, relative to its point: (dx, dy, width, height) at 1280×720.
BOXES = {"field": (0, -40, 60, 84), "hand": (0, -4, 84, 100)}
# Observe-mode notes (guides, forecast, prompts) sit at the left edge, under the round and life counters.
NOTES_AT = (16, 96)


def top1(cell):
    """The model's best guess, even below its naming threshold."""
    return cell.get("operator") or next((name for name, _ in cell.get("top") or ()), None)


def frame_view(data, current):
    """The camera of the frame an event was read from. Shop cards are only read while the shop is open."""
    return EXPANDED if data["source"] == "shop" else data.get("view", current)


def labels(data, view=NORMAL, style="label"):
    """Yield (points per view, text, weak, box). A cell is redrawn at the point of the view on screen.

    "label" spells out names and confidences while the harness plays; "box" frames each top-1 name for observers.
    """
    source = data["source"]
    for cell in data["cells"]:
        points = tuple(sorted((name, tuple(point)) for name, point in
                              (cell.get("points") or {view: cell["point"]}).items()))
        if style == "box" and source in BOXES:
            limit = data["thresholds"]["identity"] if source == "field" else HAND_CONFIDENCE
            name = top1(cell)
            yield points, name or "?", not name or cell["confidence"] < limit, BOXES[source]
            continue
        for item in _text_labels(source, data, cell):
            yield (points, *item, None)


def _text_labels(source, data, cell):
    """(text, weak) for the label style used while the harness plays."""
    if source == "shop":
        if not cell.get("sold"):
            name, price = cell.get("name"), cell.get("price")
            yield (name or "未识别") + (f"  {price}金" if price is not None else ""), not name
    elif source == "hand":
        name, confidence = cell.get("operator"), cell["confidence"]
        yield f"{name or '未知'}\n{confidence:.0%}", not name or confidence < HAND_CONFIDENCE
    else:
        limits = data["thresholds"]
        arrow = ARROWS.get(cell.get("dir"), "?")
        name, confidence = cell.get("operator"), cell["confidence"]
        weak = not name or confidence < limits["identity"] or cell["dir_confidence"] < limits["direction"]
        yield f"{name or '未知'} {arrow}\n{confidence:.0%}  ·  {cell['dir_confidence']:.0%}", weak


def visible(layers, view):
    return tuple(sorted((*dict(points)[view], text, weak, box) for items in layers.values()
                        for points, text, weak, box in items if view in dict(points)))


def viewport(width, height, margins):
    left, top, right, bottom = margins
    width, height = width - left - right, height - top - bottom
    scale = min(width / 1280, height / 720)
    return left + (width - scale * 1280) / 2, top + (height - scale * 720) / 2, scale


@lru_cache(maxsize=8)
def font(size):
    return ImageFont.truetype(os.path.join(os.environ["WINDIR"], "Fonts", "msyhbd.ttc"), size)


def render(items, w, h, margins):
    left, top, scale = viewport(w, h, margins)
    image = Image.new("RGBA", (w, h))
    draw = ImageDraw.Draw(image)
    style = dict(font=font(max(10, round(13*scale))), anchor="mm", align="center", spacing=1)
    for x, y, text, weak, box in items:
        color = "#ffbd59" if weak else "#64ffe0"
        at = round(left + x*scale), round(top + y*scale)
        if box == "panel":
            note = dict(style, anchor="la", align="left", spacing=4)
            a, b, c, d = draw.multiline_textbbox(at, text, **note)
            draw.rounded_rectangle((a-8, b-6, c+8, d+6), radius=6, fill="#091521e6")
            draw.multiline_text(at, text, fill="#e8f1f8", **note)
            continue
        if box:
            dx, dy, bw, bh = box
            cx, cy = left + (x + dx)*scale, top + (y + dy)*scale
            draw.rectangle((cx - bw*scale/2, cy - bh*scale/2, cx + bw*scale/2, cy + bh*scale/2),
                           outline=color, width=max(1, round(2*scale)))
            at = round(cx), round(cy - bh*scale/2)  # The name sits on the box's top edge.
        a, b, c, d = draw.multiline_textbbox(at, text, **style)
        draw.rounded_rectangle((a-4, b-2, c+4, d+2), radius=4, fill="#091521")
        draw.multiline_text(at, text, fill=color, **style)
    return image


def present(user, hwnd, origin, image):
    """Upload a top-down BGRA bitmap without reading the desktop or taking focus."""
    gdi = C.windll.gdi32
    gdi.CreateCompatibleDC.restype = W.HDC
    gdi.CreateDIBSection.restype = W.HBITMAP
    gdi.SelectObject.restype = W.HGDIOBJ
    dc = W.HDC(gdi.CreateCompatibleDC(None))
    w, h = image.size
    header = (W.DWORD * 10)(40, w, -h, (32 << 16) | 1)
    bits = C.c_void_p()
    bitmap = W.HBITMAP(gdi.CreateDIBSection(dc, header, 0, C.byref(bits), None, 0))
    previous = None
    try:
        if not bitmap or not bits:
            raise C.WinError()
        previous = W.HGDIOBJ(gdi.SelectObject(dc, bitmap))
        C.memmove(bits, image.tobytes("raw", "BGRA"), w*h*4)
        blend = (C.c_ubyte * 4)(0, 0, 255, 1)
        if not user.UpdateLayeredWindow(hwnd, None, C.byref(origin), C.byref(W.SIZE(w, h)),
                                        dc, C.byref(W.POINT()), 0, blend, 2):
            raise C.WinError()
        user.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE
    finally:
        if previous:
            gdi.SelectObject(dc, previous)
        gdi.DeleteObject(bitmap)
        gdi.DeleteDC(dc)


class RecognitionOverlay:
    # Replaced, never mutated: the display thread reads `latest` while events arrive.
    layers = {}
    view = NORMAL
    inspecting = False
    notes = ()
    latest = ()
    style = "label"

    def __init__(self, controller, *, style="label"):
        from .overlay_target import EmulatorWindow, GameWindow
        self.target = GameWindow() if controller == "win32" else EmulatorWindow(controller)
        self.style = style
        self.latest = ()
        self.stop = Event()
        self.worker = Thread(target=self._run, name="RecognitionOverlay", daemon=True)
        self.worker.start()

    def on_event(self, event):
        if event.kind == "recognition":
            data = event.data()
            # Each source keeps its latest read; compare what the player sees, ignoring detection order.
            self.view = frame_view(data, self.view)
            self.inspecting = False  # Reads happen only with the operator panel closed.
            self.layers = {**self.layers, data["source"]: tuple(sorted(labels(data, self.view, self.style)))}
        elif event.kind == "view":
            self.view = EXPANDED if event.data()["expanded"] else NORMAL
        elif event.kind == "inspect":
            self.inspecting = event.data()["open"]
        elif event.kind == "notes":
            self.notes = tuple(event.data()["lines"])
        elif event.kind == "match_result" or (event.kind == "phase" and event.data().get("phase") != "preparation"):
            self.layers = {}
        else:
            return
        notes = ((*NOTES_AT, "\n".join(self.notes), False, "panel"),) if self.notes else ()
        self.latest = () if self.inspecting else visible(self.layers, self.view) + notes

    def close(self):
        self.stop.set()
        self.worker.join(timeout=1)

    def _run(self):
        try:
            user = C.WinDLL("user32")
            user.GetForegroundWindow.restype = W.HWND
            user.SetThreadDpiAwarenessContext(C.c_void_p(-4))
            user.CreateWindowExW.restype = W.HWND
            # WS_EX_LAYERED | TRANSPARENT | NOACTIVATE | TOOLWINDOW | TOPMOST
            hwnd = W.HWND(user.CreateWindowExW(0x080800A8, "STATIC", "ArkHarness overlay", 0x80000000,
                                               0, 0, 0, 0, None, None, None, None))
            if not hwnd:
                raise C.WinError()
            try:
                self._display(user, hwnd)
            finally:
                user.DestroyWindow(hwnd)
        except Exception:
            LOG.exception("Recognition overlay stopped")

    def _display(self, user, hwnd):
        last_key = position = None
        visible = False
        msg = W.MSG()
        while not self.stop.wait(0.04):
            while user.PeekMessageW(C.byref(msg), None, 0, 0, 1):
                user.DispatchMessageW(C.byref(msg))
            client = self.target.locate(user)
            items = self.latest
            margins = self.target.margins
            if not client or not items or viewport(client.width, client.height, margins)[2] <= 0:
                if visible:
                    user.ShowWindow(hwnd, 0)
                    visible = False
                continue
            key = items, client.width, client.height, margins
            if key != last_key:
                image = render(*key)
                present(user, hwnd, W.POINT(client.x, client.y), image)
                last_key = key
            else:
                if position != (client.x, client.y):
                    # SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE
                    user.SetWindowPos(hwnd, None, client.x, client.y, 0, 0, 0x15)
                if not visible:
                    user.ShowWindow(hwnd, 4)  # Reuse the layered bitmap without activating it.
            position = client.x, client.y
            visible = True
