"""Windows-only, click-through display of the latest MaaFW observations."""
import ctypes as C
import json
import logging
import os
from ctypes import wintypes as W
from dataclasses import dataclass, replace
from functools import lru_cache
from threading import Event, Thread

from PIL import Image, ImageDraw, ImageFont

LOG = logging.getLogger(__name__)
ARROWS = {"RIGHT": "→", "LEFT": "←", "UP": "↑", "DOWN": "↓"}
# The shop panel lifts the camera: board tiles and hand slots move between these two views.
EXPANDED, NORMAL = "shopExpanded", "normal"
HAND_CONFIDENCE = 0.6
FIELD_NAME_FLOOR = 0.2
# Field points are feet. Hand rectangles are relative to slot centres at 1280×720.
BOXES = {"field": "feet", "hand": (0, -4, 84, 100)}
# Observe-mode notes (guides, forecast, prompts) sit at the left edge, under the round and life counters.
NOTES_AT = (16, 96)
# The panel header's buttons, in 1280x720 game coordinates: hide the board markers and collapse the panel.
CARD_BUTTONS = {"markers": (268, 115), "collapse": (294, 115)}


def top1(cell):
    """The model's best guess, even below its naming threshold."""
    return cell.get("operator") or next((name for name, _ in cell.get("top") or ()), None)


def named(cell):
    """The name the model stands by: an operator, a substitute or a summoned unit."""
    return cell.get("operator") or cell.get("substitute") or cell.get("summon")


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
                if cell.get("ask"):
                    yield points, "?", True, BOXES[source]
                continue
            limit = data["thresholds"]["identity"] if source == "field" else HAND_CONFIDENCE
            name = field_label(cell) if source == "field" else top1(cell)
            # A board marker carries its facing: "feet:RIGHT". The bare style name means no facing was read.
            box = BOXES[source]
            if source == "field" and cell.get("dir") in ARROWS:
                box = f"{box}:{cell['dir']}"
            gold = GOLD_MARK if cell.get("gold") else ""
            if cell.get("playerName"):
                yield points, cell["playerName"] + "*" + gold, False, box
            else:
                yield points, (name or "?") + gold, not name or cell["confidence"] < limit, box
            continue
        for item in _text_labels(source, data, cell):
            yield (points, *item, None)


def targets(data):
    """Yield (points per view, source, position, top names, ref) for each cell the player may correct.

    ref names the frame and occupant the chip shows; the chip's edits carry it back to the observer.
    """
    source = data["source"]
    if source not in BOXES:
        return
    for cell in data["cells"]:
        if cell.get("ask"):
            points = tuple(sorted((name, tuple(point)) for name, point in
                                  (cell.get("points") or {NORMAL: cell["point"]}).items()))
            position = (cell["row"], cell["col"]) if source == "field" else (cell["slot"],)
            yield (points, source, position, tuple((name, score) for name, score in (cell.get("top") or ())[:3]),
                   tuple(cell.get("ref") or ()))


def hit_rect(source, x, y):
    """The clickable area of a chip, in 1280x720 game coordinates."""
    if source == "button":
        return x - 12, y - 11, x + 12, y + 11
    if source == "field":
        return x - 46, y - 10, x + 46, y + 36
    dx, dy, w, h = BOXES["hand"]
    bottom = y + dy + h/2
    return x - w/2, bottom - 26, x + w/2, bottom + 4


def _text_labels(source, data, cell):
    """(text, weak) for the label style used while the harness plays."""
    gold = GOLD_MARK if cell.get("gold") else ""
    if source == "shop":
        if not cell.get("sold"):
            name, price = cell.get("name"), cell.get("price")
            yield (name or "未识别") + (f"  {price}金币" if price is not None else ""), not name
    elif source == "hand":
        name, confidence = named(cell), cell["confidence"]
        yield f"{name or '未知'}{gold}\n{confidence:.0%}", not name or confidence < HAND_CONFIDENCE
    else:
        limits = data["thresholds"]
        arrow = ARROWS.get(cell.get("dir"), "?")
        name, confidence = named(cell), cell["confidence"]
        weak = not name or confidence < limits["identity"] or cell["dir_confidence"] < limits["direction"]
        yield f"{name or '未知'} {arrow}{gold}\n{confidence:.0%}  ·  {cell['dir_confidence']:.0%}", weak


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
GOLD = (255, 205, 80, 255)
GOLD_MARK = "\u2605"  # Ends a chip name for a golden piece; the chip draws it as a 金 badge.
PANEL_WIDTH = 296
PROMPT_AT = (12, 374)  # The clickable prompt window, in 1280x720 game coordinates.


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
    gold = name.endswith(GOLD_MARK)
    name = name.removesuffix(GOLD_MARK)
    face, small = font(max(9, round(13*s))), font(max(8, round(11*s)), bold=False)
    if not sure:
        name += " ?"
    pad, bar, line = round(9*s), max(2, round(4*s)), round(21*s)
    badge = round(17*s) if gold else 0
    width = max(draw.textlength(name, font=face) + badge, draw.textlength(detail, font=small) if detail else 0)
    width += pad + round(7*s) + (round(14*s) if facing else 0)
    height = line + (round(15*s) if detail else 0)
    left = round(cx - width/2)
    draw.rounded_rectangle((left, top, left + width, top + height), radius=round(5*s), fill=INK)
    draw.rounded_rectangle((left, top, left + bar, top + height), radius=max(1, bar//2), fill=SURE if sure else UNSURE)
    draw.text((left + pad, top + line/2), name, font=face, fill=TEXT if sure else UNSURE, anchor="lm")
    after = left + pad + draw.textlength(name, font=face)
    if gold:
        mark = (after + round(4*s), top + line/2 - round(7*s), after + round(18*s), top + line/2 + round(7*s))
        draw.rounded_rectangle(mark, radius=round(3*s), fill=GOLD)
        draw.text(((mark[0] + mark[2])/2, top + line/2), "金", font=font(max(8, round(10*s))), fill=INK, anchor="mm")
        after += badge
    if facing:
        _triangle(draw, after + round(9*s), top + line/2, 4.5*s, facing, MUTED)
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
    header, markers, collapsed = card.get("header"), card.get("markers", True), card.get("collapsed", False)

    def paint(top):
        tag = (x + round(10*s), top + round(3*s), x + round(46*s), top + round(21*s))
        draw.rounded_rectangle(tag, radius=round(4*s), fill=(185, 166, 255, 40))
        draw.text(((tag[0] + tag[2])/2, top + round(12*s)), "观战", font=font(round(11*s)), fill=SURE, anchor="mm")
        if header:
            text = _fit(draw, header, f12, width - round(116*s))
            draw.text((x + round(54*s), top + round(12*s)), text, font=f12, fill=MUTED, anchor="lm")
        cy = top + round(12*s)
        for key, (bx, _) in CARD_BUTTONS.items():
            cx = x + (bx - NOTES_AT[0])*s
            draw.rounded_rectangle((cx - 11*s, cy - 10*s, cx + 11*s, cy + 10*s), radius=round(4*s), fill=BUTTON)
            if key == "markers":
                r, color = 6*s, SURE if markers else FAINT
                points = [(cx, cy - r), (cx + r, cy), (cx, cy + r), (cx - r, cy)]
                draw.polygon(points, fill=color) if markers else draw.polygon(points, outline=color, width=max(1, round(1.5*s)))
            else:
                _triangle(draw, cx, cy, 4.5*s, "RIGHT" if collapsed else "DOWN", MUTED)
    rows.append((round(26*s), paint, False))
    if collapsed:
        card = {}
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


def arrange(items, collapsed, markers):
    """The panel's toggles: a collapsed card keeps its header; hidden markers leave only the card."""
    shown = []
    for item in items:
        if item[4] == "card":
            card = dict(json.loads(item[2]), collapsed=collapsed, markers=markers)
            shown.append((*item[:2], json.dumps(card, ensure_ascii=False, sort_keys=True), *item[3:]))
        elif markers or item[4] == "panel":
            shown.append(item)
    return tuple(shown)


def _plain(draw, x, y, s, text):
    """Notes without structure: muted lines on the panel ground."""
    style = dict(font=font(max(9, round(12*s)), False), anchor="la", align="left", spacing=round(5*s))
    a, b, c, d = draw.multiline_textbbox((x, y), text, **style)
    draw.rounded_rectangle((a - round(10*s), b - round(8*s), c + round(10*s), d + round(8*s)), radius=round(8*s), fill=INK)
    draw.multiline_text((x, y), text, fill=TEXT, **style)


def _inside(rect, x, y):
    left, top, right, bottom = rect
    return left <= x <= right and top <= y <= bottom


def hit_image(spots, w, h, geometry, menu=None):
    """Nearly transparent rectangles over the correctable chips: alpha 1 still takes the click.

    The chip whose menu is open gets an amber ring, so the menu points at its cell.
    """
    left, top, scale = geometry
    image = Image.new("RGBA", (w, h))
    draw = ImageDraw.Draw(image)
    for x, y, source, position, _, _ in spots:
        l, t, r, b = hit_rect(source, x, y)
        box = (left + l*scale, top + t*scale, left + r*scale, top + b*scale)
        draw.rectangle(box, fill=(0, 0, 0, 1))
        if menu and (menu.source, menu.position) == (source, position):
            draw.rounded_rectangle(box, radius=round(6*scale), outline=UNSURE, width=max(2, round(2*scale)))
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


@dataclass(frozen=True)
class StagePrompt:
    game: int
    stages: tuple

    def buttons(self):
        for i, stage in enumerate(self.stages):
            x, y = 4 + 50*(i % 3), 26 + 32*(i // 3)
            yield stage, (x, y, x+46, y+28)


@dataclass(frozen=True)
class CellMenu:
    """The correction menu of one chip: top names with scores, facing (board cells), gold, tier, empty, undo."""
    source: str
    position: tuple
    names: tuple  # ((name, score), ...)
    at: tuple  # The chip's read point, in 1280x720 game coordinates.
    ref: tuple = ()  # The frame and occupant the chip showed when the menu opened.
    chosen: tuple = ()  # (kind, value) picked while this menu is open

    @property
    def title(self):
        if self.source == "hand":
            return f"手牌 {self.position[0] + 1} 号位"
        return f"战场 ({self.position[0]},{self.position[1]})"

    def buttons(self):
        y = 26
        for name, _ in self.names:
            yield ("operator", name), (4, y, 136, y + 26)
            y += 29
        if self.source == "field":
            for i, facing in enumerate(("LEFT", "UP", "DOWN", "RIGHT")):
                yield ("dir", facing), (4 + 33*i, y, 34 + 33*i, y + 26)
            y += 29
        yield ("gold", False), (4, y, 68, y + 24)
        yield ("gold", True), (72, y, 136, y + 24)
        y += 27
        for i in range(6):
            yield ("tier", i + 1), (4 + 22*i, y, 23 + 22*i, y + 24)
        y += 27
        yield ("empty", None), (4, y, 52, y + 26)
        yield ("undo", None), (55, y, 93, y + 26)
        yield ("close", None), (96, y, 136, y + 26)

    @property
    def height(self):
        return 26 + 29*len(self.names) + (29 if self.source == "field" else 0) + 27 + 27 + 30


MENU_WIDTH = 140


def menu_origin(menu):
    """Beside the chip, kept inside the game frame (1280x720 coordinates)."""
    x, y = menu.at
    left = x + 52 if x + 52 + MENU_WIDTH <= 1272 else x - 52 - MENU_WIDTH
    return left, min(max(8, y - 30), 712 - menu.height)


def wheel_hit(x, y, prompt):
    return next((key for key, (l, t, r, b) in prompt.buttons() if l <= x <= r and t <= y <= b), None)


def wheel_image(prompt, scale):
    def scaled(image):
        w, h = image.size
        return image.resize((max(1, round(w*scale)), max(1, round(h*scale))), Image.Resampling.LANCZOS)
    if isinstance(prompt, CellMenu):
        image = Image.new("RGBA", (MENU_WIDTH, prompt.height), INK)
        draw = ImageDraw.Draw(image)
        draw.text((MENU_WIDTH/2, 13), f"{prompt.title} · 修正", anchor="mm", font=font(12), fill=UNSURE)
        scores = dict(prompt.names)
        for (kind, value), rect in prompt.buttons():
            chosen = (kind, value) in prompt.chosen
            draw.rounded_rectangle(rect, 5, fill=(64, 56, 104, 255) if chosen else BUTTON)
            cx, cy = (rect[0] + rect[2])/2, (rect[1] + rect[3])/2
            if kind == "operator":
                draw.text((rect[2] - 6, cy), f"{scores[value]:.0%}", anchor="rm", font=font(10, False), fill=MUTED)
                draw.text((rect[0] + 8, cy), _fit(draw, value, font(13), 88), anchor="lm", font=font(13), fill=SURE)
            elif kind == "dir":
                draw.text((cx, cy), ARROWS[value], anchor="mm", font=font(16), fill=SURE)
            elif kind == "gold":
                draw.text((cx, cy), "金" if value else "普通", anchor="mm", font=font(12), fill=GOLD if value else TEXT)
            elif kind == "tier":
                draw.text((cx, cy), "ⅠⅡⅢⅣⅤⅥ"[value - 1], anchor="mm", font=font(12), fill=TEXT)
            else:
                draw.text((cx, cy), {"empty": "空位", "undo": "撤销", "close": "关闭"}[kind], anchor="mm",
                          font=font(12), fill=TEXT)
        return scaled(image)
    if isinstance(prompt, StagePrompt):
        height = 26 + 32*((len(prompt.stages)+2)//3)
        image = Image.new("RGBA", (156, height), INK)
        draw = ImageDraw.Draw(image)
        draw.text((78, 13), "选择本局地图", anchor="mm", font=font(13), fill=UNSURE)
        for stage, rect in prompt.buttons():
            draw.rounded_rectangle(rect, 5, fill=BUTTON)
            draw.text((rect[0]+23, rect[1]+14), stage.split("_")[-1].upper(), anchor="mm",
                      font=font(13), fill=SURE)
        return scaled(image)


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
    spots = {}      # Correctable cells per source, as read.
    clickable = ()  # (x, y, source, position, names) of the correctable cells on screen now.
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
            self.spots = {**self.spots, data["source"]: tuple(sorted(targets(data)))}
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
            self.layers = self.spots = {}
        else:
            return
        self.latest = () if self.inspecting else visible(self.layers, self.view) + self.card()
        self.clickable = () if self.inspecting else tuple(sorted(
            (*dict(points)[self.view], source, position, names, ref) for spots in self.spots.values()
            for points, source, position, names, ref in spots if self.view in dict(points)))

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
            wheel = hits = None
            try:
                if self.review:
                    # Non-activating SS_NOTIFY popups. Only these accept mouse input: the hit layer where its
                    # pixels are not fully transparent (the correctable chips), and the prompt or menu.
                    hits = W.HWND(user.CreateWindowExW(0x08080088, "STATIC", "ArkHarness chips", 0x80000100,
                                                      0, 0, 0, 0, None, None, None, None))
                    wheel = W.HWND(user.CreateWindowExW(0x08080088, "STATIC", "ArkHarness prompt", 0x80000100,
                                                       0, 0, 0, 0, None, None, None, None))
                    if not wheel or not hits:
                        raise C.WinError()
                self._display(user, hwnd, wheel, hits)
            finally:
                for popup in (wheel, hits):
                    if popup:
                        user.DestroyWindow(popup)
                user.DestroyWindow(hwnd)
        except Exception:
            LOG.exception("Recognition overlay stopped")

    def _display(self, user, hwnd, wheel=None, hits=None):
        last_key = position = hit_key = None
        shown = pressed = answered = menu = None
        collapsed, markers = False, True
        shortcut = None
        visible = False
        msg = W.MSG()
        while not self.stop.wait(0.04):
            client = self.target.locate(user)
            items, margins = self.latest, self.target.margins
            card = any(item[4] == "card" for item in items)
            if card:
                items = arrange(items, collapsed, markers)
            spots = (self.clickable if markers else ()) + (tuple(
                (*at, "button", key, (), ()) for key, at in CARD_BUTTONS.items()) if card and wheel else ())
            geometry = viewport(client.width, client.height, margins) if client else None
            if geometry and geometry[2] <= 0:
                geometry = None
            while user.PeekMessageW(C.byref(msg), None, 0, 0, 1):
                popup = msg.hWnd and msg.hWnd in (wheel.value if wheel else None, hits.value if hits else None)
                if not popup or msg.message not in (0x201, 0x202):
                    user.DispatchMessageW(C.byref(msg))
                    continue
                x, y = C.c_short(msg.lParam).value, C.c_short(msg.lParam >> 16).value
                if msg.hWnd == hits.value:
                    hit = None
                    if geometry:
                        left, top, scale = geometry
                        gx, gy = (x - left) / scale, (y - top) / scale
                        # Neighbouring chips can overlap when the shop is open: take the nearest read point.
                        under = [spot for spot in spots if _inside(hit_rect(spot[2], *spot[:2]), gx, gy)]
                        hit = min(under, key=lambda spot: (spot[0] - gx)**2 + (spot[1] - gy)**2, default=None)
                    target = hits, hit
                else:
                    target = wheel, (shown[0], wheel_hit(x / shown[3], y / shown[3], shown[0])) if shown else None
                if msg.message == 0x201:
                    pressed = target
                    user.SetCapture(msg.hWnd)
                    continue
                user.ReleaseCapture()
                if pressed != target or target[1] is None:
                    pressed = None
                    continue
                pressed = None
                active = self.review.manual or self.review
                if target[0] is hits and target[1][2] == "button":
                    if target[1][3] == "collapse":
                        collapsed = not collapsed
                    else:
                        markers, menu = not markers, None
                    continue
                if target[0] is hits:
                    sx, sy, source, where, names, ref = target[1]
                    same = menu and (menu.source, menu.position) == (source, where)
                    menu = None if same else CellMenu(source, where, names, (sx, sy), ref)
                    if menu:
                        active.edits.put((source, where, "open", None, ref))  # Pins the frame this chip shows.
                    continue
                prompt, choice = target[1]
                if choice is None:
                    continue
                if isinstance(prompt, CellMenu):
                    kind, value = choice
                    if kind != "close":
                        active.edits.put((prompt.source, prompt.position, kind, value, prompt.ref))
                    if kind in ("close", "empty"):
                        menu = None
                    elif kind == "undo":
                        menu = replace(prompt, chosen=())
                    else:  # Stays open: name, facing, gold and tier can all be set from one menu.
                        menu = replace(prompt, chosen=tuple(c for c in prompt.chosen if c[0] != kind) + (choice,))
                elif prompt is active.pending:
                    active.clicks.put((prompt, choice))
                    answered = prompt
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
                if menu and not any((s[2], s[3]) == (menu.source, menu.position) for s in spots):
                    menu = None  # The cell is gone or no longer correctable.
                stage = (self.review.manual or self.review).pending
                prompt = stage if stage is not None and stage is not answered else menu
                if not geometry or not items or prompt is None:
                    if shown:
                        if pressed and pressed[0] is wheel:
                            user.ReleaseCapture()
                            pressed = None
                        shown = None
                        user.ShowWindow(wheel, 0)
                else:
                    left, top, scale = geometry
                    ox, oy = PROMPT_AT if prompt is stage else menu_origin(prompt)
                    x, y = client.x + round(left + ox*scale), client.y + round(top + oy*scale)
                    if not shown or shown[0] != prompt or shown[1:] != (x, y, scale):
                        present(user, wheel, W.POINT(x, y), wheel_image(prompt, scale))
                        # SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE, above the hit layer.
                        user.SetWindowPos(wheel, W.HWND(-1), 0, 0, 0, 0, 0x13)
                        shown = prompt, x, y, scale
                key = (spots, menu and menu.position, client.x, client.y, client.width, client.height, margins) \
                    if geometry and items and spots else None
                if key != hit_key:
                    if key:
                        present(user, hits, W.POINT(client.x, client.y),
                                hit_image(spots, client.width, client.height, geometry, menu))
                    else:
                        user.ShowWindow(hits, 0)
                    hit_key = key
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
