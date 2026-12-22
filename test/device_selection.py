"""Offline routing checks. Substitute native modules without opening a device."""

import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from harness import config
from harness.adb import require_online
from harness.screen import capture


class DeviceSelection(TestCase):
    def session(self, device, **kwargs):
        with patch.object(capture, "_device", device), patch.object(capture, "configure_tasker"):
            return capture.session(resource_path=None, **kwargs).controller

    def test_old_config_still_defaults_to_adb(self):
        legacy = dict(adb="adb.exe", address="127.0.0.1:16384", mumu="MuMu", ocr_provider="cpu")
        with patch.object(config, "_read_config", return_value={"device": legacy}):
            self.assertEqual(config.settings("device").controller, "adb")
        with patch.object(config, "_read_config", return_value={"device": {"controller": "macos"}}):
            mac = config.settings("device")
            self.assertEqual((mac.controller, mac.ocr_provider), ("macos", "cpu"))

    def test_android_controllers_keep_their_existing_path(self):
        with patch.object(capture, "connect") as adb:
            for kind in ("adb", "modavd"):
                self.assertIs(self.session(SimpleNamespace(controller=kind)), adb.return_value)
            self.assertEqual(adb.call_count, 2)

    def test_win32_and_ipc_do_not_load_macos_or_adb(self):
        direct, ipc = Mock(), Mock()
        modules = {"harness.screen.device.win32": direct, "harness.screen.device.ipc": ipc,
                   "harness.screen.device.macos": None}
        with patch.dict(sys.modules, modules), patch.object(capture, "connect") as adb:
            device = SimpleNamespace(controller="win32", win32_input="seize", win32_ipc=False)
            require_online(device)
            self.assertIs(self.session(device), direct.connect_window.return_value)
            direct.connect_window.assert_called_once_with("seize")
            device.win32_ipc = True
            self.assertIs(self.session(device), ipc.connect_game.return_value)
            ipc.connect_game.assert_called_once_with("seize")
            adb.assert_not_called()

    def test_macos_defaults_to_read_only_and_respects_offline_controller(self):
        mac = Mock()
        device = SimpleNamespace(controller="macos")
        with (patch.dict(sys.modules, {"harness.screen.device.macos": mac}),
              patch.object(capture, "connect") as adb, patch.object(sys, "platform", "darwin")):
            require_online(device)
            self.assertIs(self.session(device, controller=self), self)
            mac.connect_window.assert_not_called()
            self.assertIs(self.session(device), mac.connect_window.return_value)
            mac.connect_window.assert_called_once_with(read_only=True)
            self.session(device, read_only=False)
            mac.connect_window.assert_called_with(read_only=False)
            adb.assert_not_called()

    def test_macos_on_windows_fails_before_loading_native_code(self):
        with patch.object(sys, "platform", "win32"), patch.dict(sys.modules, {"harness.screen.device.macos": None}):
            with self.assertRaisesRegex(RuntimeError, "Apple Silicon"):
                self.session(SimpleNamespace(controller="macos"))
