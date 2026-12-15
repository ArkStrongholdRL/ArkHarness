"""Session-local rendezvous for a single game window. Never persist the IPC token."""
import _winapi
import ctypes
import json
import os
import re

SIZE = 512


def mapping_name(target, method):
    if not re.fullmatch(r"[1-9]\d*:[1-9]\d*", target) or method not in ("seize", "window_pos", "anchored_touch"):
        raise ValueError("无效的 Win32 IPC 窗口或输入方式")
    return rf"Local\ArkHarness.Win32.{target}.{method}"


def descriptor(target, method):
    # Open read-only across the UAC boundary. Never create the provider's mapping here.
    read = 4  # FILE_MAP_READ
    try:
        handle = _winapi.OpenFileMapping(read, False, mapping_name(target, method))
    except FileNotFoundError:
        return None
    try:
        view = _winapi.MapViewOfFile(handle, read, 0, 0, SIZE)
        try:
            raw = ctypes.string_at(view, SIZE).rstrip(b"\0")
        finally:
            _winapi.UnmapViewOfFile(view)
    finally:
        _winapi.CloseHandle(handle)
    if not raw:
        return None
    data = json.loads(raw)
    if (not re.fullmatch(r"tcp://127\.0\.0\.1:\d{1,5}", data["endpoint"])
            or not re.fullmatch(r"[0-9a-f]{64}", data["token"])):
        raise ValueError("Win32 IPC 连接信息无效")
    return raw.decode("ascii")


def connect_game(method):
    from .win32 import TARGET, windows

    target = os.environ.get(TARGET)
    if not target:
        games = list(windows().values())
        if len(games) != 1:
            raise RuntimeError("Win32 IPC 请只打开一个明日方舟 PC 游戏窗口")
        target = games[0]
    return connect(target, method)


def connect(target, method):
    from maa.controller import IpcController

    connection = descriptor(target, method)
    if not connection:
        flag = {"window_pos": " --background", "anchored_touch": " --anchored-touch"}.get(method, "")
        raise RuntimeError(f"Win32 IPC 未就绪，请在管理员终端运行 python -m tools.win32_provider{flag}")
    controller = IpcController(connection)
    if not controller.set_screenshot_use_raw_size(True) or not controller.post_connection().wait().succeeded:
        raise RuntimeError("Win32 IPC 连接失败，请确认没有其他任务正在使用该窗口。")
    print("Win32 IPC 已连接  ·  1280 × 720", flush=True)
    return controller
