"""Exercise the Windows input wrapper without connecting to the game."""

import sys
import unittest
from unittest.mock import Mock, patch

if sys.platform == "win32":
    from harness.screen.device import win32


@unittest.skipUnless(sys.platform == "win32", "Win32 input")
class PointerParking(unittest.TestCase):
    def setUp(self):
        self.hwnd = win32.wintypes.HWND(123)
        api = patch.object(win32, "user")
        self.user = api.start()
        self.addCleanup(api.stop)

        def rect(hwnd, out):
            out._obj.right, out._obj.bottom = 1920, 1080
            return True

        self.user.GetClientRect.side_effect = rect
        self.user.GetAsyncKeyState.return_value = 0

    def test_foreground_only_while_game_has_focus_and_mouse_is_up(self):
        def screen(hwnd, point):
            point._obj.x += 100
            point._obj.y += 50
            return True

        self.user.ClientToScreen.side_effect = screen
        self.user.GetForegroundWindow.return_value = 456
        win32.park_pointer(self.hwnd, "seize")
        self.user.GetForegroundWindow.return_value = 123
        self.user.GetAsyncKeyState.return_value = 0x8000
        win32.park_pointer(self.hwnd, "seize")
        self.user.SetCursorPos.assert_not_called()
        self.user.GetAsyncKeyState.return_value = 0
        win32.park_pointer(self.hwnd, "seize")
        self.user.SetCursorPos.assert_called_once_with(112, 590)

    def controller(self, mode):
        inner = Mock()
        inner.post_screencap.return_value.wait.return_value.get.return_value.shape = (720, 1280, 3)
        return win32.window_input(inner, self.hwnd, mode), inner

    def test_background_drag_and_click(self):
        for mode in ("anchored_touch", "window_pos"):
            with self.subTest(mode=mode):
                self.user.reset_mock()
                pad, inner = self.controller(mode)
                pad.touch_down(0, 7, 8, 1)
                pad.touch_move(0, 9, 10, 1)
                pad.screencap()
                pad.touch_up(0)
                pad.click(10, 20)
                self.user.PostMessageW.assert_not_called()
                pad.screencap()
                pad.screencap()
                self.user.PostMessageW.assert_called_once_with(self.hwnd, 0x0200, 0, 12 | (540 << 16))
                self.user.SetCursorPos.assert_not_called()
                self.assertEqual(inner.post_screencap.call_count, 3)

    def test_no_parking_on_failed_release_or_partial_drag(self):
        pad, inner = self.controller("anchored_touch")
        pad.touch_down(0, 7, 8, 1)
        pad.touch_down(1, 10, 20, 1)
        pad.touch_up(1)
        inner.post_touch_up.return_value.wait.return_value.succeeded = False
        self.assertFalse(pad.touch_up(0))
        pad.screencap()
        self.user.PostMessageW.assert_not_called()
        pad.inactive()
        inner.post_inactive.assert_called_once()
