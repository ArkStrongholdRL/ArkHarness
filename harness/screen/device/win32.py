"""Windows game window discovery and experimental MaaFramework transport."""

import ctypes
import sys
import time
import os
from ctypes import wintypes

TARGET = "ARK_HARNESS_WINDOW"
user = ctypes.windll.user32
user.GetForegroundWindow.restype = wintypes.HWND


def window_pid(hwnd):
    pid = wintypes.DWORD()
    user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def game_window(class_name, title):
    return class_name == "UnityWndClass" and ("明日方舟" in title or "arknights" in title.casefold())


def windows(show_all=False):
    """Map display names to process-bound handles, scoped to one launcher session."""
    result = {}

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(handle, _):
        hwnd = wintypes.HWND(handle)
        if user.IsWindowVisible(hwnd) and user.GetWindowTextLengthW(hwnd):
            pid = window_pid(hwnd)
            title = ctypes.create_unicode_buffer(256)
            if pid and pid != os.getpid() and user.GetWindowTextW(hwnd, title, len(title)):
                cls = ctypes.create_unicode_buffer(256)
                user.GetClassNameW(hwnd, cls, len(cls))
                if not show_all and not game_window(cls.value, title.value):
                    return True
                result[f"{title.value}  ·  {handle:X}"] = f"{handle}:{pid}"
        return True

    user.EnumWindows(visit, 0)
    return result


def selected_window():
    """Return the window and process selected by the launcher for this run."""
    token = os.environ.get(TARGET, "")
    handle, _, pid = token.partition(":")
    if not handle.isdecimal() or not pid.isdecimal() or not int(handle) or not int(pid):
        raise ValueError("请在启动器中选择游戏窗口。")
    return int(handle), int(pid)


def near_widescreen(width, height):
    return width > 0 and height > 0 and abs(width * 9 - height * 16) * 100 <= height * 16


def normalize_frame(image):
    # Maa keeps the aspect ratio. Align the few extra/missing rows to the
    # recognition grid without another capture or any change to the window.
    if image.shape == (720, 1280, 3):
        return image
    height, width = image.shape[:2]
    if width != 1280 or abs(height - 720) > 8 or image.shape[2:] != (3,):
        raise RuntimeError(f"Win32 截图为 {width} × {height}，请将游戏设为 16:9 窗口模式。")
    import numpy as np
    from PIL import Image

    return np.array(Image.fromarray(image).resize((1280, 720), Image.Resampling.BILINEAR))


def connect_window(input_method):
    from maa.controller import Win32Controller
    from maa.define import MaaWin32InputMethodEnum, MaaWin32ScreencapMethodEnum

    user.SetProcessDPIAware()
    handle, pid = selected_window()
    hwnd = wintypes.HWND(handle)
    if window_pid(hwnd) != pid or not user.IsWindowVisible(hwnd) or user.IsIconic(hwnd):
        raise RuntimeError("窗口已关闭、变更或最小化，请恢复窗口后重新选择。")
    rect = wintypes.RECT()
    if (
        not user.GetClientRect(hwnd, ctypes.byref(rect))
        or not near_widescreen(rect.right, rect.bottom)
    ):
        raise RuntimeError(f"游戏客户区为 {rect.right} × {rect.bottom}，请将游戏设为 16:9 窗口模式。")
    methods, screens = MaaWin32InputMethodEnum, MaaWin32ScreencapMethodEnum
    # The client places clicks by the real cursor, so plain window messages are ignored. WindowPos moves the
    # window under the cursor instead; FramePool then sees a moving window, so that method pairs with PrintWindow.
    screencap, mouse, keyboard = {
        "seize": (screens.FramePool, methods.Seize, methods.Seize),
        "window_pos": (screens.PrintWindow, methods.PostMessageWithWindowPos, methods.Null),
        # AnchoredTouch dims occluded windows to alpha 1 during a drag. FramePool then returns black.
        "anchored_touch": (screens.PrintWindow, methods.AnchoredTouch, methods.Null),
        # Observe mode reads while a person plays: no input method at all.
        "observe": (screens.FramePool, methods.Null, methods.Null),
    }[input_method]
    controller = Win32Controller(hwnd, screencap, mouse, keyboard)
    if input_method != "observe":
        if not controller.set_screenshot_target_long_side(1280):
            raise RuntimeError("Win32 输入坐标初始化失败")
        controller = window_input(controller, hwnd, input_method)
    if (
        not controller.set_screenshot_target_long_side(1280)
        or not controller.post_connection().wait().succeeded
    ):
        raise RuntimeError("Win32 连接失败，请检查游戏窗口和权限。")
    frame = controller.post_screencap().wait()
    if not frame.succeeded:
        raise RuntimeError("Win32 截图失败，请检查窗口和权限。")
    image = normalize_frame(frame.get())
    if image.max() < 5:
        raise RuntimeError("Win32 截图为黑屏，请确认游戏画面正常、未最小化。")
    print(
        f"Win32 已连接  ·  {rect.right} × {rect.bottom} → 1280 × 720  ·  {screencap.name} / {mouse.name}", flush=True
    )
    return controller


def park_pointer(hwnd, method) -> bool | str:
    """Move off the HUD without issuing another touch or changing keyboard focus.

    True: a move was sent. False: nothing left to do. A string says why the pointer could not be moved.
    """
    rect = wintypes.RECT()
    if not user.GetClientRect(hwnd, ctypes.byref(rect)) or rect.right <= 0 or rect.bottom <= 0:
        return "读不到游戏窗口大小"
    # Left edge, halfway down the client. Win32 uses client pixels, not the 720p capture grid.
    point = wintypes.POINT(rect.right // 160, rect.bottom // 2)
    if method == "seize":
        if user.GetForegroundWindow() != hwnd.value:
            return "游戏窗口不在前台"
        cursor = wintypes.POINT()
        if not user.GetCursorPos(ctypes.byref(cursor)) or not user.ScreenToClient(hwnd, ctypes.byref(cursor)):
            return "读不到指针位置"
        # Leave the desktop alone and tolerate small movements around the parking point.
        if not (0 <= cursor.x < rect.right and 0 <= cursor.y < rect.bottom):
            return False
        if cursor.x <= 2 * point.x and abs(cursor.y - point.y) <= rect.bottom // 24:
            return False
        if any(user.GetAsyncKeyState(k) & 0x8000 for k in (1, 2, 4, 5, 6)):
            return "鼠标按键处于按下状态"
        if user.ClientToScreen(hwnd, ctypes.byref(point)) and user.SetCursorPos(point.x, point.y):
            return True
        return "系统拒绝移动指针"
    elif method in ("anchored_touch", "window_pos"):
        # Background input must never move the desktop cursor or a window.
        sent = user.PostMessageW(hwnd, 0x0200, 0, point.x | (point.y << 16))  # WM_MOUSEMOVE
        return True if sent else "移动消息发送失败"
    return False


def window_input(inner, hwnd, method):
    import time

    from maa.controller import CustomController
    from maa.define import MaaControllerFeatureEnum

    class WindowInput(CustomController):
        """Check the foreground pointer before capture. Background input parks once per release."""

        # PostMessageWithWindowPos drops presses shorter than a game frame.
        HOLD = 0.06 if method == "window_pos" else 0
        RELEASE_GRACE = 0.08
        CURSOR_FRAME = 0.034
        PARK_ATTEMPTS = 5

        def __init__(self, inner):
            super().__init__()
            self.inner, self.pressed = inner, 0.0
            self.held = set()
            self.park_after = 0.0  # Park once on the first capture after start.
            self.park_tries = 0

        def connect(self):
            return self.inner.post_connection().wait().succeeded

        def request_uuid(self):
            return self.inner.uuid or "paced-win32"

        def get_features(self):
            return (MaaControllerFeatureEnum.UseMouseDownAndUpInsteadOfClick
                    | MaaControllerFeatureEnum.UseKeyboardDownAndUpInsteadOfClick)

        def start_app(self, intent):
            return False

        def stop_app(self, intent):
            return False

        def screencap(self):
            # Park only after the harness released its own touch. Idle waits, such as copying the alliance key
            # from the room, keep the user's pointer.
            if not self.held and self.park_after is not None:
                # Pipeline post_delay normally covers the entire release grace period.
                remaining = self.park_after - time.monotonic()
                if remaining > 0:
                    time.sleep(remaining)
                self.park()
            return normalize_frame(self.inner.post_screencap().wait().get())

        def park(self):
            """A desktop move is read back on the next capture. Failures retry, then report once."""
            result = park_pointer(hwnd, method)
            self.park_tries += 1
            if result is False or (result is True and method != "seize"):
                self.park_after = None
            elif self.park_tries >= self.PARK_ATTEMPTS:
                self.park_after = None
                reason = "移动后指针仍在原处" if result is True else result
                print(f"指针未能移开，可能挡住识别区域：{reason}", file=sys.stderr, flush=True)
            if result is True:
                # Unity renders its own pointer into the captured frame.
                time.sleep(self.CURSOR_FRAME)

        def click(self, x, y):
            return self.touch_down(0, x, y, 0) and self.touch_up(0)

        def swipe(self, x1, y1, x2, y2, duration):
            if not self.touch_down(0, x1, y1, 0):
                return False
            steps = max(2, duration // 40)
            for i in range(1, steps + 1):
                time.sleep(duration / steps / 1000)
                self.touch_move(0, x1 + (x2 - x1) * i // steps, y1 + (y2 - y1) * i // steps, 0)
            return self.touch_up(0)

        def touch_down(self, contact, x, y, pressure):
            ok = self.inner.post_touch_down(x, y, contact, pressure).wait().succeeded
            if ok:
                self.held.add(contact)
                self.park_after = None
                self.park_tries = 0
                self.pressed = time.monotonic()
            return ok

        def touch_move(self, contact, x, y, pressure):
            return self.inner.post_touch_move(x, y, contact, pressure).wait().succeeded

        def touch_up(self, contact):
            if self.HOLD:
                time.sleep(max(0.0, self.pressed + self.HOLD - time.monotonic()))
            ok = self.inner.post_touch_up(contact).wait().succeeded
            if ok and contact in self.held:
                self.held.remove(contact)
                if not self.held:
                    self.park_after = time.monotonic() + self.RELEASE_GRACE
            return ok

        def inactive(self):
            ok = self.inner.post_inactive().wait().succeeded
            if ok:
                self.held.clear()
                self.park_after = None
            return ok

        def click_key(self, keycode):
            return self.inner.post_click_key(keycode).wait().succeeded

        def input_text(self, text):
            return self.inner.post_input_text(text).wait().succeeded

        def key_down(self, keycode):
            return self.inner.post_key_down(keycode).wait().succeeded

        def key_up(self, keycode):
            return self.inner.post_key_up(keycode).wait().succeeded

        def scroll(self, dx, dy):
            return self.inner.post_scroll(dx, dy).wait().succeeded

    return WindowInput(inner)
