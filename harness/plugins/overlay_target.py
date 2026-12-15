"""Window selection and physical client coordinates for the recognition overlay."""
import ctypes as C
from ctypes import wintypes as W
from dataclasses import dataclass

from ..screen.device.win32 import near_widescreen, selected_window, window_pid


@dataclass(frozen=True)
class Client:
    identity: tuple[int, int]
    x: int
    y: int
    width: int
    height: int


def process_name(pid):
    kernel = C.windll.kernel32
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        path, size = C.create_unicode_buffer(520), W.DWORD(520)
        ok = kernel.QueryFullProcessImageNameW(handle, 0, path, C.byref(size))
        return path.value.rsplit("\\", 1)[-1].lower() if ok else ""
    finally:
        kernel.CloseHandle(handle)


def child_margins(user, client, class_name):
    """Margins of a child window's client area inside the parent client, or None."""
    child = user.FindWindowExW(W.HWND(client.identity[0]), None, class_name, None)
    if not child:
        return None
    rect, origin = W.RECT(), W.POINT()
    if not user.GetClientRect(child, C.byref(rect)) or not user.ClientToScreen(child, C.byref(origin)):
        return None
    left, top = origin.x - client.x, origin.y - client.y
    right, bottom = client.width - left - rect.right, client.height - top - rect.bottom
    return (left, top, right, bottom) if min(left, top, right, bottom) >= 0 else None


def foreground(user):
    handle = user.GetForegroundWindow()
    window = W.HWND(handle)
    if not handle or user.IsIconic(window) or not user.IsWindowVisible(window):
        return None
    rect, origin = W.RECT(), W.POINT()
    if not user.GetClientRect(window, C.byref(rect)) or not user.ClientToScreen(window, C.byref(origin)):
        return None
    if rect.right <= 0 or rect.bottom <= 0:
        return None
    return Client((handle, window_pid(window)), origin.x, origin.y, rect.right, rect.bottom)


class GameWindow:
    """Win32 FramePool captures the client area of this exact HWND/PID pair."""

    margins = (0, 0, 0, 0)

    def __init__(self):
        self.identity = selected_window()

    def locate(self, user):
        client = foreground(user)
        if client and client.identity == self.identity and near_widescreen(client.width, client.height):
            return client
        return None


class EmulatorWindow:
    """Follow the player window, excluding any calibrated chrome around the game."""

    def __init__(self, controller):
        self.controller = controller
        self.identity = self.first = None
        self.margins = (0, 0, 0, 0)
        self.pressed = False
        print("识别叠层校准：鼠标移到游戏画面左上、右下，分别按 Ctrl+Alt+F8。", flush=True)

    def locate(self, user):
        client = foreground(user)
        down = all(user.GetAsyncKeyState(k) & 0x8000 for k in (0x11, 0x12, 0x77))
        tapped = down and not self.pressed
        self.pressed = down
        if not client:
            return None
        if tapped:
            point = W.POINT()
            if user.GetCursorPos(C.byref(point)):
                self.calibrate(client, point.x - client.x, point.y - client.y)
        if self.identity is None:
            title = C.create_unicode_buffer(256)
            user.GetWindowTextW(W.HWND(client.identity[0]), title, len(title))
            name = title.value.lower()
            if self.controller == "modavd":
                # The ModAVD window is only the manager UI. The game renders in qemu's own
                # top-level window, inside a "subWin" child below the toolbar.
                if process_name(client.identity[1]).startswith("qemu-system"):
                    self.identity = client.identity
                    self.margins = child_margins(user, client, "subWin") or self.margins
            elif self.controller == "adb" and name.startswith(("mumu模拟器", "mumu player", "mumu 模拟器")):
                self.identity = client.identity
        return client if client.identity == self.identity else None

    def calibrate(self, client, x, y):
        if not (0 <= x < client.width and 0 <= y < client.height):
            return
        if self.first is None or self.first[0] != client:
            self.first = client, x, y
            print("已记录画面左上角，请移到右下角再按 Ctrl+Alt+F8。", flush=True)
            return
        _, x0, y0 = self.first
        self.first = None
        if x - x0 > 160 and y - y0 > 90 and abs((x - x0) / (y - y0) - 16 / 9) < .08:
            self.identity = client.identity
            self.margins = (x0, y0, client.width - x, client.height - y)
            print("识别叠层校准完成。", flush=True)
        else:
            print("所选区域与 16:9 不符，请重新校准。", flush=True)
