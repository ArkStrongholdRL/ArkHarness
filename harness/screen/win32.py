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


def windows():
    """Map display names to process-bound handles, scoped to one launcher session."""
    result = {}

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(handle, _):
        hwnd = wintypes.HWND(handle)
        if user.IsWindowVisible(hwnd) and user.GetWindowTextLengthW(hwnd):
            pid = window_pid(hwnd)
            title = ctypes.create_unicode_buffer(256)
            if pid and pid != os.getpid() and user.GetWindowTextW(hwnd, title, len(title)):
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


def connect_window():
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
        or not rect.bottom
        or rect.right * 9 != rect.bottom * 16
    ):
        raise RuntimeError(f"游戏客户区为 {rect.right} × {rect.bottom}，请将游戏设为 16:9 窗口模式。")
    method = MaaWin32InputMethodEnum.PostMessage
    controller = Win32Controller(hwnd, MaaWin32ScreencapMethodEnum.FramePool, method, method)
    if (
        not controller.set_screenshot_target_long_side(1280)
        or not controller.post_connection().wait().succeeded
    ):
        raise RuntimeError("Win32 连接失败，请检查游戏窗口和权限。")
    image = capture(controller)
    if image.max() < 5:
        raise RuntimeError("Win32 截图为黑屏，请确认游戏画面正常、未最小化。")
    print(
        f"Win32 已连接  ·  {rect.right} × {rect.bottom} → 1280 × 720  ·  FramePool / PostMessage", flush=True
    )
    return controller
