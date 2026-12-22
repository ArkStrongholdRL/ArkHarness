"""MaaFramework adapter for a single already-running Arknights iOS window."""

import ctypes
import signal
import subprocess
import tempfile
import threading
import time
import traceback
from contextlib import contextmanager
from functools import wraps
from math import ceil, hypot
from pathlib import Path

import numpy as np
from PIL import Image
from maa.controller import CustomController, MacOSController
from maa.define import MaaMacOSInputMethodEnum as Input, MaaMacOSPermissionEnum as Permission
from maa.toolkit import Toolkit

from .mac_display import Surface

BUNDLE = "com.hypergryph.arknights"


def prepare_launch(launch, options, *, recording):
    """Only explicit single-match commands may enable input on the iOS client."""
    if launch.start == "current":
        launch.start = "probe"
    if launch.start not in ("probe", "new", "resume"):
        raise SystemExit("Mac 仅支持 --probe、--new 和 --resume。")
    if (options.multi or options.loop or options.restart or options.games != 1
            or options.backend != "local" or options.overrides or recording):
        raise SystemExit("Mac 仅支持本地策略单局，请关闭多人、连打、重开、规则覆盖和录制。")
    if launch.start == "resume" and not options.policy:
        raise SystemExit("续跑需要指定原对局使用的模型。")


def init_appkit():
    # ScreenCaptureKit needs an NSApplication on the main thread in a CLI process.
    ctypes.CDLL("/System/Library/Frameworks/AppKit.framework/AppKit")
    objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
    for func in (objc.objc_getClass, objc.sel_registerName):
        func.argtypes = [ctypes.c_char_p]
        func.restype = ctypes.c_void_p
    objc.objc_msgSend.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    objc.objc_msgSend.restype = ctypes.c_void_p
    objc.objc_msgSend(objc.objc_getClass(b"NSApplication"), objc.sel_registerName(b"sharedApplication"))


def connect_window(*, read_only=True):
    init_appkit()
    permissions = [Permission.ScreenCapture]
    if not read_only:
        permissions.append(Permission.Accessibility)
    for permission in permissions:
        if not Toolkit.macos_check_permission(permission):
            raise RuntimeError(f"缺少 macOS 权限 {permission.name}")
    windows = [w for w in Toolkit.find_desktop_windows()
               if w.class_name == BUNDLE and w.window_name == "明日方舟"]
    if len(windows) != 1:
        raise RuntimeError("请先打开一个明日方舟游戏窗口。")
    native = MacOSController(windows[0].hwnd, input_method=Input.Null if read_only else Input.Gesture)
    if not native.set_screenshot_use_raw_size(True) or not native.post_connection().wait().succeeded:
        raise RuntimeError("无法连接明日方舟窗口。")
    controller = MacGame(native, read_only=read_only, hwnd=windows[0].hwnd)
    if not controller.set_screenshot_use_raw_size(True) or not controller.post_connection().wait().succeeded:
        raise RuntimeError("无法初始化 Mac 控制器。")
    controller.screencap()
    if controller.surface is None:
        raise RuntimeError("无法读取游戏，请检查窗口是否可见且内容为 16:9。")
    return controller


def guarded(method):
    """Fail closed inside a native callback, where Python exceptions cannot propagate."""
    @wraps(method)
    def call(self, *args):
        try:
            return method(self, *args)
        except Exception:
            traceback.print_exc()
            self.stop.set()
            return False
    return call


class MacGame(CustomController):
    def __init__(self, native, *, read_only, hwnd=None):
        super().__init__()
        self.native = native
        self.hwnd = hwnd
        self.fallback_until = 0.
        self.stop = threading.Event()
        self.read_only = read_only
        self.surface = None
        self.held = False

    @contextmanager
    def live_controls(self, stop_event):
        """Use the caller's stop request or install temporary CLI signal handlers."""
        handlers = {}
        if stop_event is not None:
            self.stop = stop_event
        elif threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGINT, signal.SIGTERM):
                handlers[sig] = signal.signal(sig, lambda *_: self.stop.set())
        try:
            yield self.stop
        finally:
            for sig, handler in handlers.items():
                signal.signal(sig, handler)
            if self.held:
                self.touch_up(0)

    def connect(self):
        return self.native.connected

    def request_uuid(self):
        return "arknights-ios-mac"

    def start_app(self, intent):
        return intent == BUNDLE and self.native.connected

    def stop_app(self, intent):
        return False

    def window_frame(self):
        """Capture only the calibrated game window during ScreenCaptureKit timeouts."""
        if self.surface is None or not self.hwnd:
            return None
        size = self.surface.width, self.surface.height
        try:
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "window.png"
                subprocess.run(["/usr/sbin/screencapture", "-x", "-o", "-l", str(self.hwnd), str(path)],
                               check=True, timeout=2, stderr=subprocess.DEVNULL)
                with Image.open(path) as im:
                    if im.size not in (size, (size[0] * 2, size[1] * 2)):
                        raise ValueError("Window size changed during capture")
                    rgb = im.convert("RGB").resize(size, Image.Resampling.BILINEAR)
                    return np.ascontiguousarray(np.asarray(rgb)[:, :, ::-1])
        except (OSError, subprocess.SubprocessError):
            return None

    def screencap(self):
        try:
            # A single failed native request can take five seconds. Avoid
            # queuing more of them while navigating a time-limited scene.
            for attempt in range(3):
                if self.stop.is_set() and not self.held:
                    break
                if attempt:
                    time.sleep(0.1)
                image = self.window_frame() if time.monotonic() < self.fallback_until else None
                if image is None:
                    job = self.native.post_screencap().wait()
                    image = job.get() if job.succeeded else None
                    if image is None and self.hwnd and self.surface:
                        self.fallback_until = time.monotonic() + 60
                        image = self.window_frame()
                if image is None or image.ndim != 3:
                    continue
                try:
                    surface = Surface.detect(image.shape)
                except ValueError:
                    continue
                if self.surface is not None and self.surface != surface:
                    break
                self.surface = surface
                return surface.normalize(image)
        except Exception:
            traceback.print_exc()
        self.surface = None
        self.stop.set()
        # The native callback requires a BGR array even when stopping.
        return np.zeros((720, 1280, 3), dtype=np.uint8)

    def can_start(self):
        return not (self.read_only or self.held or self.stop.is_set() or self.surface is None)

    @guarded
    def touch_down(self, contact, x, y, pressure):
        if contact != 0 or not self.can_start():
            return False
        self.moved = False
        self.last_point = x, y
        self.origin = self.surface.point(x, y)
        self.held = self.native.post_touch_down(*self.origin, contact, pressure).wait().succeeded
        self.since = time.monotonic()
        return self.held

    @guarded
    def touch_move(self, contact, x, y, pressure):
        # Let an in-flight drag finish before GracefulStop stops the tasker.
        if not self.held or contact != 0 or self.surface is None:
            return False
        if not self.moved:
            time.sleep(max(0, self.since + 0.22 - time.monotonic()))
        self.moved = True
        # Keep each move relative to the original contact. A single long
        # jump from the bench can register as a tap on the destination.
        x0, y0 = self.last_point
        steps = max(1, ceil(hypot(x - x0, y - y0) / 200))
        for i in range(1, steps + 1):
            px = x0 + round((x - x0) * i / steps)
            py = y0 + round((y - y0) * i / steps)
            point = self.surface.drag_point(self.origin, px, py)
            if not self.native.post_touch_move(*point, contact, pressure).wait().succeeded:
                return False
            self.last_point = px, py
            if i < steps:
                time.sleep(.1)
        return True

    @guarded
    def touch_up(self, contact):
        if not self.held or contact != 0:
            return False
        time.sleep(max(0, self.since + 0.09 - time.monotonic()))
        ok = self.native.post_touch_up(0).wait().succeeded
        self.held = not ok
        if not ok:
            self.stop.set()
        return ok

    def click(self, x, y):
        return self.touch_down(0, x, y, 1) and self.touch_up(0)

    @guarded
    def swipe(self, x1, y1, x2, y2, duration):
        if not self.can_start():
            return False
        return self.native.post_swipe(*self.surface.point(x1, y1), *self.surface.point(x2, y2),
                                      duration).wait().succeeded

    def key_down(self, keycode):
        return False

    key_up = click_key = key_down

    def input_text(self, text):
        return False
