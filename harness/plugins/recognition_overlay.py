"""Windows-only, click-through display of the latest MaaFW observations."""
import ctypes as C
import logging
import os
import time
from ctypes import wintypes as W
from threading import Event, Thread

LOG = logging.getLogger(__name__)
KEY = "#010203"
ARROWS = {"RIGHT": "→", "LEFT": "←", "UP": "↑", "DOWN": "↓"}


def labels(data):
    source = data["source"]
    for cell in data["cells"]:
        x, y = cell["point"]
        arrow = ARROWS.get(cell.get("dir"), "?")
        if source == "shop":
            if cell.get("sold"):
                continue
            name, price = cell.get("name"), cell.get("price")
            text = (name or "未识别") + (f"  {price}金" if price is not None else "")
            yield x, y, text, not name
        elif source == "markers":
            yield x, y, arrow, arrow == "?"
        else:
            limits = data["thresholds"]
            name, confidence = cell.get("operator"), cell["confidence"]
            weak = not name or confidence < limits["identity"] or cell["dir_confidence"] < limits["direction"]
            yield x, y, f"{name or '未知'} {arrow}\n{confidence:.0%}  ·  {cell['dir_confidence']:.0%}", weak


def viewport(width, height, margins):
    left, top, right, bottom = margins
    width, height = width - left - right, height - top - bottom
    scale = min(width / 1280, height / 720)
    return left + (width - scale * 1280) / 2, top + (height - scale * 720) / 2, scale


class RecognitionOverlay:
    def __init__(self):
        self.latest = None
        self.stop = Event()
        self.worker = Thread(target=self._run, name="RecognitionOverlay", daemon=True)
        self.worker.start()

    def on_event(self, event):
        self.latest = (time.monotonic(), event.data()) if event.kind == "recognition" else None

    def close(self):
        self.stop.set()
        self.worker.join(timeout=1)

    def _run(self):
        try:
            import tkinter as tk
            user = C.windll.user32
            user.SetThreadDpiAwarenessContext(C.c_void_p(-4))
            root = tk.Tk()
            root.withdraw()
            root.overrideredirect(True)
            root.attributes("-transparentcolor", KEY, "-topmost", True)
            canvas = tk.Canvas(root, bg=KEY, highlightthickness=0, bd=0)
            canvas.pack(fill="both", expand=True)
            root.update_idletasks()
            hwnd = W.HWND(user.GetParent(W.HWND(root.winfo_id())))
            # WS_EX_LAYERED | TRANSPARENT | NOACTIVATE | TOOLWINDOW
            user.SetWindowLongW(hwnd, -20, user.GetWindowLongW(hwnd, -20) | 0x080800A0)
            try:
                self._display(user, root, hwnd, canvas)
            finally:
                root.destroy()
        except Exception:
            LOG.exception("Recognition overlay stopped")

    def _display(self, user, root, hwnd, canvas):
        from ..screen.win32 import TARGET, window_pid
        token = os.environ.get(TARGET)
        target = tuple(map(int, token.split(":"))) if token else None
        margins = (0, 0, 0, 0)
        first = last = None
        pressed = False
        print("识别叠层已开启。校准时将鼠标移到游戏画面左上、右下，分别按 Ctrl+Alt+F8。", flush=True)
        while not self.stop.wait(0.04):
            root.update()
            handle = user.GetForegroundWindow()
            window = W.HWND(handle)
            rect, origin = W.RECT(), W.POINT()
            if not handle or not user.GetClientRect(window, C.byref(rect)) or not user.ClientToScreen(window, C.byref(origin)):
                root.withdraw()
                last = None
                continue
            identity = (handle, window_pid(window))
            w, h = rect.right, rect.bottom
            title = C.create_unicode_buffer(256)
            user.GetWindowTextW(window, title, len(title))
            down = all(user.GetAsyncKeyState(k) & 0x8000 for k in (0x11, 0x12, 0x77))
            if down and not pressed:
                point = W.POINT()
                user.GetCursorPos(C.byref(point))
                x, y = point.x - origin.x, point.y - origin.y
                if 0 <= x < w and 0 <= y < h:
                    if first is None or first[0] != identity:
                        first = identity, x, y
                        print("已记录画面左上角，请移到右下角再按 Ctrl+Alt+F8。", flush=True)
                    else:
                        _, x0, y0 = first
                        first = None
                        if x - x0 > 160 and y - y0 > 90 and abs((x-x0)/(y-y0) - 16/9) < .08:
                            target, margins = identity, (x0, y0, w-x, h-y)
                            print("识别叠层校准完成。", flush=True)
                        else:
                            print("所选区域不是 16:9，请重新校准。", flush=True)
            pressed = down
            if target is None and any(k in title.value.lower() for k in ("modavd", "mumu模拟器", "mumu player")):
                if title.value.lower() == "modavd" or title.value.lower().startswith(("mumu模拟器", "mumu player")):
                    target = identity
            item = self.latest
            if identity != target or not item or time.monotonic() - item[0] > 3 or user.IsIconic(window):
                if last is not None:
                    root.withdraw()
                    last = None
                continue
            key = item[0], origin.x, origin.y, w, h, margins
            if last == key:
                continue
            last = key
            left, top, scale = viewport(w, h, margins)
            if scale <= 0:
                root.withdraw()
                continue
            canvas.delete("all")
            for x, y, text, weak in labels(item[1]):
                tag = canvas.create_text(left+x*scale, top+y*scale, text=text, justify="center",
                                         font=("Microsoft YaHei UI", -max(10, round(13*scale)), "bold"),
                                         fill="#ffbd59" if weak else "#64ffe0")
                a, b, c, d = canvas.bbox(tag)
                bg = canvas.create_rectangle(a-4, b-2, c+4, d+2, fill="#091521", outline="")
                canvas.tag_lower(bg, tag)
            root.deiconify()
            user.SetWindowPos(hwnd, -1, origin.x, origin.y, w, h, 0x0010)
