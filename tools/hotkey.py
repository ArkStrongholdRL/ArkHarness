"""A Windows global key watcher served by its own message loop.

In Win32 foreground (Seize) mode the game owns focus and the mouse, so the launcher
needs a key it can see from anywhere. RegisterHotKey cannot take bare F12 (Windows
reserves it for debuggers, ERROR_HOTKEY_ALREADY_REGISTERED), so this uses a low-level
keyboard hook instead. The key still reaches the focused window.

The hook runs on a private thread and the callback runs there too: hand off to Tk
through a queue, never touch widgets directly. Keep the callback fast; Windows drops
hooks that stall.
"""

import ctypes
import threading
from ctypes import wintypes

WH_KEYBOARD_LL, HC_ACTION = 13, 0
WM_KEYDOWN, WM_SYSKEYDOWN, WM_QUIT, WM_USER = 0x0100, 0x0104, 0x0012, 0x0400
VK_F12 = 0x7B
LRESULT = ctypes.c_ssize_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32.SetWindowsHookExW.argtypes = (ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD)
user32.SetWindowsHookExW.restype = wintypes.HHOOK
user32.CallNextHookEx.argtypes = (wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
user32.CallNextHookEx.restype = LRESULT
user32.UnhookWindowsHookEx.argtypes = (wintypes.HHOOK,)
user32.PostThreadMessageW.argtypes = (wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
kernel32.GetModuleHandleW.restype = wintypes.HMODULE


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = (
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    )


class GlobalHotkey:
    def __init__(self, vk, callback):
        self.vk, self.callback = vk, callback
        self.thread = None
        self.thread_id = None
        self.ready = threading.Event()
        self.ok = False
        self.down = False
        self.proc = HOOKPROC(self._hook)  # keep a reference for the hook's lifetime

    def start(self, timeout=2):
        """Install the hook. Returns False when Windows refuses it."""
        self.thread = threading.Thread(target=self._run, name="global-hotkey", daemon=True)
        self.thread.start()
        self.ready.wait(timeout)
        return self.ok

    def _hook(self, code, wparam, lparam):
        if code == HC_ACTION:
            key = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
            if key.vkCode == self.vk:
                pressed = wparam in (WM_KEYDOWN, WM_SYSKEYDOWN)
                if pressed and not self.down:  # ignore auto-repeat
                    self.callback()
                self.down = pressed
        return user32.CallNextHookEx(None, code, wparam, lparam)

    def _run(self):
        msg = wintypes.MSG()
        self.thread_id = kernel32.GetCurrentThreadId()
        # Create this thread's message queue before anyone posts WM_QUIT to it.
        user32.PeekMessageW(ctypes.byref(msg), None, WM_USER, WM_USER, 0)
        hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self.proc, kernel32.GetModuleHandleW(None), 0)
        self.ok = bool(hook)
        self.ready.set()
        if not hook:
            return
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                pass  # low-level hooks are called from inside GetMessageW
        finally:
            user32.UnhookWindowsHookEx(hook)

    def stop(self):
        if self.thread and self.thread.is_alive() and self.thread_id:
            user32.PostThreadMessageW(self.thread_id, WM_QUIT, 0, 0)
            self.thread.join(1)
        self.thread = None
