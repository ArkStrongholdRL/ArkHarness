"""Windows-only, click-through display of the latest MaaFW observations."""
import ctypes as C
import json
import logging
import os
from ctypes import wintypes as W
from dataclasses import dataclass
from functools import lru_cache
from threading import Event, Thread

from PIL import Image, ImageDraw, ImageFont

LOG = logging.getLogger(__name__)
ARROWS = {"RIGHT": "→", "LEFT": "←", "UP": "↑", "DOWN": "↓"}
# The shop panel lifts the camera: board tiles and hand slots move between these two views.
EXPANDED, NORMAL = "shopExpanded", "normal"
HAND_CONFIDENCE = 0.8
FIELD_NAME_FLOOR = 0.2
# Field points are feet. Hand rectangles are relative to slot centres at 1280×720.
BOXES = {"field": "feet", "hand": (0, -4, 84, 100)}
# Observe-mode notes (guides, forecast, prompts) sit at the left edge, under the round and life counters.
NOTES_AT = (16, 96)


def top1(cell):
    """The model's best guess, even below its naming threshold."""
    return cell.get("operator") or next((name for name, _ in cell.get("top") or ()), None)


def field_label(cell):
    if cell.get("playerName"):
        return cell["playerName"] + "*"
    return (top1(cell) or "?") if cell.get("confidence", 0) >= FIELD_NAME_FLOOR else "?"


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
            if not cell.get("occupied", True):
                continue
            if source == "field" and not cell.get("playerName") and (
                    1 - cell.get("p_empty", 0) < data["thresholds"].get("occupancy", 0)):
                if cell.get("reviewing"):
                    yield points, "?", True, BOXES[source]
                continue
            limit = data["thresholds"]["identity"] if source == "field" else HAND_CONFIDENCE
            name = field_label(cell) if source == "field" else top1(cell)
            # A board marker carries its facing: "feet:RIGHT". The bare style name means no facing was read.
            box = BOXES[source]
            if source == "field" and cell.get("dir") in ARROWS:
                box = f"{box}:{cell['dir']}"
            if cell.get("playerName"):
                yield points, cell["playerName"] + "*", False, box
            else:
                yield points, name or "?", not name or cell["confidence"] < limit, box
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


# Palette. Reads use lilac, a hue the game UI never uses, so the overlay never passes for game UI;
# uncertain reads and prompts that need the player use amber.
INK = (13, 18, 24, 228)
SHADOW = (8, 10, 14, 200)
HAIRLINE = (255, 255, 255, 28)
TEXT = (244, 246, 248, 255)
MUTED = (170, 180, 190, 255)
FAINT = (120, 132, 144, 255)
SURE = (185, 166, 255, 255)
UNSURE = (255, 182, 72, 255)
BUTTON = (28, 37, 48, 255)
PANEL_WIDTH = 268


@lru_cache(maxsize=16)
def font(size, bold=True):
    return ImageFont.truetype(os.path.join(os.environ["WINDIR"], "Fonts", "msyhbd.ttc" if bold else "msyh.ttc"), size)


def _fit(draw, text, face, width):
    while len(text) > 1 and draw.textlength(text, font=face) > width:
        text = text[:-2] + "…"
    return text


def _triangle(draw, cx, cy, r, facing, fill):
    tips = {"RIGHT": [(cx + r, cy), (cx - r, cy - r), (cx - r, cy + r)],
            "LEFT": [(cx - r, cy), (cx + r, cy - r), (cx + r, cy + r)],
            "UP": [(cx, cy - r), (cx - r, cy + r), (cx + r, cy + r)],
            "DOWN": [(cx, cy + r), (cx - r, cy - r), (cx + r, cy - r)]}
    draw.polygon(tips[facing], fill=fill)


def _chip(draw, cx, top, text, sure, s, facing=None):
    """A name tag: a colour bar for certainty, the name (two lines: name and a muted detail), then the facing."""
    name, _, detail = text.partition("\n")
    face, small = font(max(9, round(13*s))), font(max(8, round(11*s)), bold=False)
    if not sure:
        name += " ?"
    pad, bar, line = round(9*s), max(2, round(4*s)), round(21*s)
    width = max(draw.textlength(name, font=face), draw.textlength(detail, font=small) if detail else 0)
    width += pad + round(7*s) + (round(14*s) if facing else 0)
    height = line + (round(15*s) if detail else 0)
    left = round(cx - width/2)
    draw.rounded_rectangle((left, top, left + width, top + height), radius=round(5*s), fill=INK)
    draw.rounded_rectangle((left, top, left + bar, top + height), radius=max(1, bar//2), fill=SURE if sure else UNSURE)
    draw.text((left + pad, top + line/2), name, font=face, fill=TEXT if sure else UNSURE, anchor="lm")
    if facing:
        _triangle(draw, left + pad + draw.textlength(name, font=face) + round(9*s), top + line/2, 4.5*s, facing, MUTED)
    if detail:
        draw.text((left + pad, top + line + round(5*s)), detail, font=small, fill=MUTED, anchor="lm")


def _diamond(draw, cx, cy, sure, s):
    w, h = 20*s, 8.5*s
    points = [(cx, cy - h), (cx + w, cy), (cx, cy + h), (cx - w, cy)]
    draw.polygon(points, outline=SHADOW, width=max(3, round(5*s)))
    draw.polygon(points, outline=SURE if sure else UNSURE, width=max(1, round(2*s)))


def _brackets(draw, box, sure, s):
    left, top, right, bottom = box
    arm = 11*s
    for x, y, dx, dy in ((left, top, 1, 1), (right, top, -1, 1), (left, bottom, 1, -1), (right, bottom, -1, -1)):
        for width, color in ((max(3, round(5*s)), SHADOW), (max(1, round(2*s)), SURE if sure else UNSURE)):
            draw.line([(x, y + dy*arm), (x, y), (x + dx*arm, y)], fill=color, width=width)


def _card(draw, x, y, s, card):
    """The observe panel: header, alerts, the loss forecast, matching guides and prompts, in that order."""
    width, pad = round(PANEL_WIDTH*s), round(12*s)
    f13, f12, f11, f10 = font(round(13*s)), font(round(12*s), False), font(round(11*s), False), font(round(10*s), False)
    rows = []  # (height, painter)
    header = card.get("header")
    if header:
        def paint(top, header=header):
            tag = (x + round(10*s), top + round(3*s), x + round(46*s), top + round(21*s))
            draw.rounded_rectangle(tag, radius=round(4*s), fill=(185, 166, 255, 40))
            draw.text(((tag[0] + tag[2])/2, top + round(12*s)), "观战", font=font(round(11*s)), fill=SURE, anchor="mm")
            text = _fit(draw, header, f12, width - round(60*s))
            draw.text((x + round(54*s), top + round(12*s)), text, font=f12, fill=MUTED, anchor="lm")
        rows.append((round(26*s), paint, False))
    for alert in card.get("alerts") or ():
        rows.append((round(26*s), lambda top, a=alert: draw.text(
            (x + pad, top + round(13*s)), _fit(draw, a, f12, width - 2*pad), font=f12, fill=UNSURE, anchor="lm"), True))
    forecast = card.get("forecast")
    if forecast and "loss" in forecast:
        def paint(top, f=forecast):
            draw.text((x + pad, top + round(14*s)), "预计扣血", font=f11, fill=FAINT, anchor="lm")
            big = "出局" if f.get("defeated") else str(f["loss"])
            draw.text((x + pad, top + round(37*s)), big, font=font(round(26*s)), fill=TEXT, anchor="lm")
            after = x + pad + draw.textlength(big, font=font(round(26*s))) + round(10*s)
            draw.text((after, top + round(41*s)), f"漏怪 {f['leaks']}", font=f12, fill=MUTED, anchor="lm")
            draw.text((x + width - pad, top + round(41*s)), "按当前棋子自动布阵估算", font=f10, fill=FAINT, anchor="rm")
        rows.append((round(54*s), paint, True))
    elif forecast:
        rows.append((round(28*s), lambda top, f=forecast: draw.text(
            (x + pad, top + round(14*s)), _fit(draw, f["note"], f12, width - 2*pad), font=f12, fill=UNSURE,
            anchor="lm"), True))
    guides = card.get("guides") or ()
    if guides:
        rows.append((round(22*s), lambda top: draw.text((x + pad, top + round(12*s)), "匹配攻略", font=f11, fill=FAINT,
                                                        anchor="lm"), True))
        for guide in guides[:3]:
            def paint(top, g=guide):
                count = f"缺 {len(g['missing'])}" if g["missing"] else "已齐"
                draw.text((x + width - pad, top + round(10*s)), count, font=font(round(11*s)),
                          fill=UNSURE if g["missing"] else SURE, anchor="rm")
                room = width - 2*pad - draw.textlength(count, font=font(round(11*s))) - round(8*s)
                draw.text((x + pad, top + round(10*s)), _fit(draw, g["title"], f13, room), font=f13, fill=TEXT, anchor="lm")
                detail = "、".join(g["missing"]) if g["missing"] else "、".join(g.get("bonds") or ())
                if detail:
                    draw.text((x + pad, top + round(28*s)), _fit(draw, detail, f11, width - 2*pad), font=f11,
                              fill=FAINT, anchor="lm")
            rows.append((round(40*s), paint, False))
    for prompt in card.get("prompts") or ():
        rows.append((round(26*s), lambda top, p=prompt: draw.text(
            (x + pad, top + round(13*s)), _fit(draw, p, f12, width - 2*pad), font=f12, fill=UNSURE, anchor="lm"), True))
    if card.get("hint"):
        rows.append((round(22*s), lambda top: draw.text((x + pad, top + round(11*s)), card["hint"], font=f10, fill=FAINT,
                                                        anchor="lm"), True))
    if not rows:
        return
    height = sum(h for h, _, _ in rows) + round(14*s)
    draw.rounded_rectangle((x, y, x + width, y + height), radius=round(8*s), fill=INK)
    top = y + round(7*s)
    for index, (h, paint, rule) in enumerate(rows):
        if rule and index:
            draw.line((x + round(10*s), top, x + width - round(10*s), top), fill=HAIRLINE)
        paint(top)
        top += h


def render(items, w, h, margins):
    left, top, scale = viewport(w, h, margins)
    image = Image.new("RGBA", (w, h))
    draw = ImageDraw.Draw(image)
    for x, y, text, weak, box in items:
        at = round(left + x*scale), round(top + y*scale)
        if box == "card":
            _card(draw, *at, scale, json.loads(text))
        elif box == "panel":
            _plain(draw, *at, scale, text)
        elif isinstance(box, str) and box.startswith("feet"):
            facing = box.partition(":")[2] or None
            _diamond(draw, *at, not weak, scale)
            _chip(draw, at[0], at[1] + round(12*scale), text, not weak, scale, facing)
        elif box:
            dx, dy, bw, bh = box
            cx, cy = left + (x + dx)*scale, top + (y + dy)*scale
            bounds = (cx - bw*scale/2, cy - bh*scale/2, cx + bw*scale/2, cy + bh*scale/2)
            _brackets(draw, bounds, not weak, scale)
            _chip(draw, round(cx), round(bounds[3] - 12*scale), text, not weak, scale)
        else:
            # The label style while the harness plays: the chip sits on the read point, detail on a second line.
            _chip(draw, at[0], at[1] - round(14*scale), text, not weak, scale)
    return image


def _plain(draw, x, y, s, text):
    """Notes without structure: muted lines on the panel ground."""
    style = dict(font=font(max(9, round(12*s)), False), anchor="la", align="left", spacing=round(5*s))
    a, b, c, d = draw.multiline_textbbox((x, y), text, **style)
    draw.rounded_rectangle((a - round(10*s), b - round(8*s), c + round(10*s), d + round(8*s)), radius=round(8*s), fill=INK)
    draw.multiline_text((x, y), text, fill=TEXT, **style)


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


BUTTONS = {"UP": (78, 46), "LEFT": (34, 90), "RIGHT": (122, 90), "DOWN": (78, 134), "skip": (78, 90)}


@dataclass(frozen=True)
class StagePrompt:
    game: int
    stages: tuple

    def buttons(self):
        for i, stage in enumerate(self.stages):
            x, y = 4 + 50*(i % 3), 26 + 32*(i // 3)
            yield stage, (x, y, x+46, y+28)


@dataclass(frozen=True)
class FacingMenu:
    occupants: tuple
    opened: bool = False

    def buttons(self):
        yield "close" if self.opened else "open", (2, 2, 154, 30)
        if self.opened:
            for i, occupant in enumerate(self.occupants):
                x, y = 2 + 78*(i % 2), 34 + 31*(i // 2)
                yield occupant, (x, y, x+74, y+29)


@dataclass(frozen=True)
class IdentityPrompt:
    key: tuple
    position: tuple
    candidates: tuple

    @property
    def location(self):
        if len(self.position) == 1:
            return f"手牌 {self.position[0]+1} 号位"
        return f"战场 ({self.position[0]},{self.position[1]})"

    def buttons(self):
        for i, (name, _) in enumerate(self.candidates):
            yield name, (4, 28 + 31*i, 176, 56 + 31*i)
        y = 28 + 31*len(self.candidates)
        yield "skip", (4, y, 88, y+28)
        yield "empty", (92, y, 176, y+28)


def wheel_hit(x, y, prompt=None):
    if isinstance(prompt, (StagePrompt, FacingMenu, IdentityPrompt)):
        return next((stage for stage, (l, t, r, b) in prompt.buttons() if l <= x <= r and t <= y <= b), None)
    return next((key for key, (cx, cy) in BUTTONS.items() if (x-cx)**2 + (y-cy)**2 <= 20**2), None)


def wheel_image(prompt, scale):
    if isinstance(prompt, IdentityPrompt):
        height = 60 + 31*len(prompt.candidates)
        image = Image.new("RGBA", (180, height), INK)
        draw = ImageDraw.Draw(image)
        draw.text((90, 14), f"{prompt.location} · 选干员", anchor="mm", font=font(13), fill=UNSURE)
        scores = dict(prompt.candidates)
        for name, rect in prompt.buttons():
            draw.rounded_rectangle(rect, 5, fill=BUTTON)
            y = rect[1]+14
            if name in ("skip", "empty"):
                draw.text((rect[0]+42, y), "跳过" if name == "skip" else "此处为空",
                          anchor="mm", font=font(12), fill=TEXT)
            else:
                draw.text((12, y), name, anchor="lm", font=font(13), fill=SURE)
                draw.text((168, y), f"{scores[name]:.1%}", anchor="rm", font=font(12), fill=TEXT)
        return image.resize((max(1, round(180*scale)), max(1, round(height*scale))), Image.Resampling.LANCZOS)
    if isinstance(prompt, FacingMenu):
        buttons = list(prompt.buttons())
        height = buttons[-1][1][3]+2
        image = Image.new("RGBA", (156, height), INK)
        draw = ImageDraw.Draw(image)
        for key, rect in buttons:
            draw.rounded_rectangle(rect, 5, fill=BUTTON)
            if isinstance(key, str):
                draw.text((78, 16), "选择干员 · 收起" if prompt.opened else "选择朝向  ›",
                          anchor="mm", font=font(13), fill=SURE)
            else:
                draw.multiline_text((rect[0]+37, rect[1]+14), f"{key.name}\n({key.row},{key.col})",
                                    anchor="mm", align="center", spacing=0, font=font(11), fill=TEXT)
        return image.resize((max(1, round(156*scale)), max(1, round(height*scale))), Image.Resampling.LANCZOS)
    if isinstance(prompt, StagePrompt):
        height = 26 + 32*((len(prompt.stages)+2)//3)
        image = Image.new("RGBA", (156, height), INK)
        draw = ImageDraw.Draw(image)
        draw.text((78, 13), "选择本局地图", anchor="mm", font=font(13), fill=UNSURE)
        for stage, rect in prompt.buttons():
            draw.rounded_rectangle(rect, 5, fill=BUTTON)
            draw.text((rect[0]+23, rect[1]+14), stage.split("_")[-1].upper(), anchor="mm",
                      font=font(13), fill=SURE)
        return image.resize((max(1, round(156*scale)), max(1, round(height*scale))), Image.Resampling.LANCZOS)
    image = Image.new("RGBA", (156, 158))
    draw = ImageDraw.Draw(image)
    draw.ellipse((11, 23, 145, 157), fill=INK, outline=(185, 166, 255, 90))
    draw.rounded_rectangle((0, 0, 155, 24), 6, fill=INK)
    draw.text((78, 12), f"{prompt.name} ({prompt.row},{prompt.col}) 朝向", anchor="mm", font=font(13), fill=UNSURE)
    for key, (x, y) in BUTTONS.items():
        draw.ellipse((x-20, y-20, x+20, y+20), fill=BUTTON)
        draw.text((x, y), ARROWS.get(key, "跳过"), anchor="mm", font=font(13 if key == "skip" else 23),
                  fill=TEXT if key == "skip" else SURE)
    return image.resize((max(1, round(156*scale)), max(1, round(158*scale))), Image.Resampling.LANCZOS)


class RecognitionOverlay:
    # Replaced, never mutated: the display thread reads `latest` while events arrive.
    layers = {}
    view = NORMAL
    inspecting = False
    notes = ()
    status = ()
    panel = None   # The structured notes: alerts, forecast and guides.
    header = None  # The structured status: scene, round, stage, life, funds and prompts.
    latest = ()
    style = "label"

    def __init__(self, controller, *, style="label", review=None):
        from .overlay_target import EmulatorWindow, GameWindow
        self.target = GameWindow() if controller == "win32" else EmulatorWindow(controller)
        self.style = style
        self.review = review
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
            data = event.data()
            self.notes, self.panel = tuple(data["lines"]), data.get("panel")
        elif event.kind == "status":
            data = event.data()
            self.status = tuple(data["lines"])
            self.header = {key: data[key] for key in ("header", "prompts", "hint") if key in data} or None
        elif event.kind == "match_result" or (event.kind == "phase" and event.data().get("phase") != "preparation"):
            self.layers = {}
        else:
            return
        self.latest = () if self.inspecting else visible(self.layers, self.view) + self.card()

    def card(self):
        """The left panel: structured when the observer sends structure, plain lines otherwise."""
        if self.panel is None and self.header is None:
            lines = self.status + self.notes
            return ((*NOTES_AT, "\n".join(lines), False, "panel"),) if lines else ()
        card = {**(self.header or {}), **(self.panel or {})}
        if self.panel is None and self.notes:
            card["alerts"] = list(self.notes)
        return ((*NOTES_AT, json.dumps(card, ensure_ascii=False, sort_keys=True), False, "card"),)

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
            wheel = None
            try:
                if self.review:
                    # A separate non-activating SS_NOTIFY popup. Only the wheel accepts mouse input.
                    wheel = W.HWND(user.CreateWindowExW(0x08080088, "STATIC", "ArkHarness direction", 0x80000100,
                                                       0, 0, 0, 0, None, None, None, None))
                    if not wheel:
                        raise C.WinError()
                self._display(user, hwnd, wheel)
            finally:
                if wheel:
                    user.DestroyWindow(wheel)
                user.DestroyWindow(hwnd)
        except Exception:
            LOG.exception("Recognition overlay stopped")

    def _display(self, user, hwnd, wheel=None):
        last_key = position = None
        shown = pressed = answered = None
        shortcut = None
        visible = False
        msg = W.MSG()
        while not self.stop.wait(0.04):
            while user.PeekMessageW(C.byref(msg), None, 0, 0, 1):
                if wheel and msg.hWnd == wheel.value and msg.message in (0x201, 0x202):
                    if shown:
                        prompt, _, _, scale = shown
                        hit = wheel_hit(C.c_short(msg.lParam).value / scale,
                                        C.c_short(msg.lParam >> 16).value / scale, prompt)
                        if msg.message == 0x201:
                            pressed = (prompt, hit)
                            user.SetCapture(wheel)
                        else:
                            user.ReleaseCapture()
                            active = self.review.manual or self.review
                            if hit and pressed and pressed[0] is prompt and pressed[1] == hit and prompt is active.pending:
                                active.clicks.put((prompt, None if hit == "skip" else hit))
                                answered = prompt
                            pressed = None
                    continue
                user.DispatchMessageW(C.byref(msg))
            client = self.target.locate(user)
            items = self.latest
            margins = self.target.margins
            if wheel:
                # Same foreground-only polling as emulator calibration. Never send keys to the game.
                key = None
                if client and all(user.GetAsyncKeyState(k) & 0x8000 for k in (0x11, 0x12)):
                    if user.GetAsyncKeyState(0x78) & 0x8000:
                        key = "scan"
                    elif user.GetAsyncKeyState(0x79) & 0x8000:
                        key = "resume"
                if key and key != shortcut:
                    self.review.requests.put(key)
                shortcut = key
                prompt = (self.review.manual or self.review).pending
                geometry = viewport(client.width, client.height, margins) if client else None
                if not geometry or geometry[2] <= 0 or not items or not prompt or prompt is answered:
                    if shown:
                        if pressed:
                            user.ReleaseCapture()
                        shown = pressed = None
                        user.ShowWindow(wheel, 0)
                else:
                    left, top, scale = geometry
                    x, y = client.x + round(left + 12*scale), client.y + round(top + 374*scale)
                    if not shown or shown[0] is not prompt or shown[1:] != (x, y, scale):
                        present(user, wheel, W.POINT(x, y), wheel_image(prompt, scale))
                        shown = prompt, x, y, scale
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
