"""Exercise Windows launcher controls with a stub worker and no device."""

import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import yaml

from harness.live import Live
from harness.screen import win32
from tools import launcher


def descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from descendants(child)


def exercise(window):
    window.withdraw()
    widgets = list(descendants(window))
    buttons = {w["text"]: w for w in widgets if isinstance(w, (tk.Button, tk.Radiobutton))}
    console = next(w for w in widgets if isinstance(w, tk.Text))
    original = subprocess.Popen
    flags = []
    targets = []

    def stub(args, **options):
        assert args[-2] == launcher.SETTINGS
        flags.append(args[-1])
        targets.append(options["env"].get(win32.TARGET))
        command = "import sys; assert sys.stdin.readline().strip() == 'stop'; print('worker OK')"
        return original([sys.executable, "-c", command], **options)

    with patch.object(subprocess, "Popen", stub):
        for title in ("Strong", "联合模拟", "连续开局"):
            buttons[title].invoke()
        for title in ("检查连接", "开始新局", "继续存档", "检查连接"):
            if len(flags) == 3:
                buttons["Win32（实验）"].invoke()
                buttons["检查连接"].invoke()
                assert len(flags) == 3
                for field in widgets:
                    if isinstance(field, tk.Entry) and not isinstance(field, ttk.Combobox):
                        field.delete(0, "end")
                        field.insert(0, "missing")
                buttons["刷新"].invoke()
                next(w for w in widgets if isinstance(w, ttk.Combobox)).current(0)
            buttons[title].invoke()
            window.update_idletasks()
            assert buttons["开始新局"]["state"] == "disabled"
            assert not buttons["开始新局"].winfo_manager()
            assert buttons["停止"].winfo_manager() == "grid"
            buttons["停止"].invoke()
            assert buttons["停止"]["state"] == "disabled"
            deadline = time.monotonic() + 5
            while buttons["开始新局"]["state"] == "disabled":
                assert time.monotonic() < deadline
                window.update()
                time.sleep(0.02)
            assert buttons["开始新局"].winfo_manager() == "grid"
            assert not buttons["停止"].winfo_manager()
        assert flags == ["--probe", "--new", "--resume", "--probe"]
        assert targets == [None, None, None, "123:456"]
        assert console.get("1.0", "end").count("worker OK") == 4
        assert launcher.load_config()["device"]["controller"] == "win32"
        assert "123:456" not in launcher.SETTINGS.read_text(encoding="utf8")
        live = launcher.load_config()["live"]
        assert live["multi"] and live["loop"] and live["policy"] == launcher.MODELS["Strong"]
    window.destroy()


def check_registry(root):
    import winreg

    folder = root / "模拟器 MuMu"
    adb = folder / "nx_main/adb.exe"
    adb.parent.mkdir(parents=True)
    adb.touch()
    key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\MuMuPlayer"

    def query(_handle, name):
        if name not in values:
            raise FileNotFoundError(name)
        return values[name], winreg.REG_SZ

    with (
        patch.object(winreg, "OpenKey", side_effect=[PermissionError(), MagicMock()]) as opened,
        patch.object(winreg, "QueryValueEx", side_effect=query),
    ):
        values = {"InstallLocation": str(root / "old"), "DisplayIcon": f'"{folder}/nx_main/MuMu.ico",0'}
        assert launcher.find_mumu("") == str(folder)
        opened.assert_called_with(winreg.HKEY_LOCAL_MACHINE, key, 0, winreg.KEY_READ | winreg.KEY_WOW64_32KEY)
        opened.side_effect = None
        values = {"UninstallString": f'"{folder}/uninstall.exe" /S'}
        assert launcher.find_mumu("") == str(folder)
        opened.reset_mock()
        assert launcher.find_mumu(str(folder)) == str(folder)
        opened.assert_not_called()
        opened.side_effect = FileNotFoundError()
        assert launcher.find_mumu("missing") == "missing"


def main():
    stop = threading.Event()
    stop.set()
    args = SimpleNamespace(start="new", loop=False, multi=False)
    live = SimpleNamespace(a=args, acting=lambda: True, mode="auto", resume_doc=None)
    assert Live.run(live, 1, stop_event=stop) == 0
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        check_registry(root)
        (root / "public").mkdir()
        shutil.copyfile(launcher.ROOT / "public/hero.png", root / "public/hero.png")
        model = root / launcher.MODELS["Strong"]
        model.parent.mkdir(parents=True)
        model.touch()
        config = yaml.safe_load((launcher.ROOT / "config_example.yaml").read_text(encoding="utf8"))
        config["device"].update(mumu=folder, adb=sys.executable)
        config["live"].update(policy=None, multi=False, loop=False)
        (root / "config.yaml").write_text(yaml.safe_dump(config), encoding="utf8")
        with (
            patch.object(launcher, "ROOT", root),
            patch.object(launcher, "SETTINGS", root / "config/launcher.yaml"),
            patch.object(launcher, "find_mumu", lambda current: current),
            patch.object(win32, "windows", return_value={"测试窗口": "123:456"}),
            patch.object(tk.Tk, "mainloop", exercise),
        ):
            launcher.run_gui()
    print("Launcher settings, worker flags, logs and graceful stop passed")


if __name__ == "__main__":
    main()
