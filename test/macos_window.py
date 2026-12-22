"""Geometry tests and input guards. No OS window or permissions needed."""

import sys
from unittest import TestCase, skipUnless
from unittest.mock import Mock

import numpy as np

from harness.screen.device.mac_display import Surface


class WindowGeometry(TestCase):
    def test_only_content_is_captured_and_targeted(self):
        image = np.zeros((748, 1280, 3), np.uint8)
        image[:28] = 255
        surface = Surface.detect(image.shape)
        self.assertEqual(surface.point(0, 0), (0, 28))
        self.assertEqual(surface.point(1279, 719), (1279, 747))
        self.assertFalse(surface.normalize(image).any())
        self.assertEqual(surface.drag_point((100, 128), 720, 392), (563, 360))

    def test_scaled_window_and_invalid_geometry(self):
        surface = Surface.detect((695, 1185, 3))
        self.assertEqual(surface.normalize(np.zeros((695, 1185, 3), np.uint8)).shape, (720, 1280, 3))
        with self.assertRaises(ValueError):
            surface.point(1280, 0)
        for shape in ((180, 320, 3), (800, 1280, 3), (720, 1280, 4)):
            with self.assertRaises(ValueError):
                Surface.detect(shape)

    @skipUnless(sys.platform == "darwin", "Requires MaaFramework macOS bindings")
    def test_read_only_and_resize_cannot_send_input(self):
        from harness.screen.device.macos import MacGame
        native = Mock()
        job = native.post_screencap.return_value.wait.return_value
        job.get.side_effect = [np.zeros((748, 1280, 3), np.uint8), np.zeros((695, 1185, 3), np.uint8)]
        game = MacGame(native, read_only=True)
        game.screencap()
        self.assertFalse(game.click(0, 0))
        self.assertFalse(game.swipe(5, 5, 10, 10, 100))
        game.read_only = False
        game.screencap()
        self.assertTrue(game.stop.is_set())
        self.assertFalse(game.click(0, 0))
        native.post_touch_down.assert_not_called()
        native.post_swipe.assert_not_called()

    @skipUnless(sys.platform == "darwin", "Requires MaaFramework macOS bindings")
    def test_default_probe_and_single_match_guards(self):
        from types import SimpleNamespace
        from harness.screen.device.macos import prepare_launch
        options = SimpleNamespace(multi=False, loop=False, restart=False, games=1,
                                  backend="local", overrides=False, policy="local.onnx")
        for start, expected in (("current", "probe"), ("probe", "probe"), ("new", "new"), ("resume", "resume")):
            launch = SimpleNamespace(start=start)
            prepare_launch(launch, options, recording=False)
            self.assertEqual(launch.start, expected)
        with self.assertRaises(SystemExit):
            prepare_launch(SimpleNamespace(start="entrance"), options, recording=False)
        options.multi = True
        with self.assertRaises(SystemExit):
            prepare_launch(SimpleNamespace(start="new"), options, recording=False)
