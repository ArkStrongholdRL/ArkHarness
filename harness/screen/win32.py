"""Windows game window discovery and experimental MaaFramework transport."""

import ctypes
import os
from ctypes import wintypes

TARGET = "ARK_HARNESS_WINDOW"
user = ctypes.windll.user32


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

    from .capture import capture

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
    methods = MaaWin32InputMethodEnum
    mouse, keyboard = {
        "seize": (methods.Seize, methods.Seize),
        "anchored_touch": (methods.AnchoredTouch, methods.Null),
    }[input_method]
    controller = Win32Controller(hwnd, MaaWin32ScreencapMethodEnum.FramePool, mouse, keyboard)
    if (
        not controller.set_screenshot_target_long_side(1280)
        or not controller.post_connection().wait().succeeded
    ):
        raise RuntimeError("Win32 连接失败，请检查游戏窗口和权限。")
    image = capture(controller)
    if image.max() < 5:
        raise RuntimeError("Win32 截图为黑屏，请确认游戏画面正常、未最小化。")
    print(
        f"Win32 已连接  ·  {rect.right} × {rect.bottom} → 1280 × 720  ·  FramePool / {mouse.name}", flush=True
    )
    return controller
