"""Exercise Windows launcher controls with a stub worker and no device."""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import urllib.request
from pathlib import Path
from tkinter import ttk
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
import yaml

from harness.adb import check_endpoint, require_online
from harness.adapters import STRONG_WEIGHT
from harness.adapters.profiles import PROFILES
from harness.live import Live
from harness.screen.device import win32
from tools import launcher
from tools.launcher_log import display_line, status_update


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
    probes = []
    worker_urls = []

    def stub(args, **options):
        assert args[-2] == launcher.SETTINGS
        flags.append(args[-1])
        targets.append(options["env"].get(win32.TARGET))
        worker_urls.append(options["env"].get("ARK_HARNESS_AGENT_WORKER"))
        if args[-1] == "--probe":
            child = original([sys._base_executable, "-c", "import time; time.sleep(8)"], **options)
            probes.append(child)
            return child
        command = "import sys; assert sys.stdin.readline().strip() == 'stop'; print('worker OK')"
        if worker_urls[-1]:
            command = (
                "import os; from tools.agent_bridge import decision_client; "
                "decision_client(os.environ['ARK_HARNESS_AGENT_WORKER'])({'round': 1}); "
            ) + command
        return original([sys.executable, "-c", command], **options)

    devices = {"emulator-5554": ["AVD", sys.executable, None, None]}
    launch, resume = buttons["开始新局"], buttons["继续对局"]
    commander = next(w for w in widgets if w.winfo_name() == "commander")
    bond = next(w for w in widgets if w.winfo_name() == "bond")
    assert commander["values"] == ("自动", "复奏")
    assert "谢拉格" in bond["values"]
    buttons["R4"].invoke()
    assert commander["values"] == ("自动", "杰西卡", "华法琳", "复奏")
    commander.set("华法琳")
    commander.event_generate("<<ComboboxSelected>>")
    bond.set("叙拉古")
    buttons["复奏"].invoke()
    assert commander.get() == bond.get() == "自动"
    assert bond["values"] == ("自动", "乌萨斯", "莱塔尼亚", "叙拉古", "维多利亚", "炎")
    buttons["联合模拟"].invoke()
    for label in ("复奏β", "复奏"):
        buttons[label].invoke()
        assert buttons["联合模拟"]["state"] == "normal"
        assert commander["values"] == ("自动",)
    buttons["个人模拟"].invoke()
    buttons["Strong"].invoke()
    assert "杰西卡" in commander["values"] and "铃兰" not in commander["values"]
    buttons["Lifted"].invoke()
    assert int(launch.grid_info()["columnspan"]) == 2 and launch["bg"] == launcher.JADE
    assert not resume.winfo_manager()
    game = launcher.ROOT / "logs/live/strong/game00"
    game.mkdir(parents=True)
    (game / "state.json").write_text("{}", encoding="utf8")
    buttons["Strong"].invoke()
    assert resume.winfo_manager() == "grid" and resume["bg"] == launcher.JADE
    assert int(launch.grid_info()["columnspan"]) == 1 and launch["bg"] == launcher.RAISED
    (game / "decisions.jsonl").write_text('{"decision": "match end"}\n', encoding="utf8")
    buttons["Lifted"].invoke()
    buttons["Strong"].invoke()
    assert not resume.winfo_manager() and launch["bg"] == launcher.JADE
    with patch.object(subprocess, "Popen", stub), patch("tools.adb_discovery.scan", return_value=devices):
        tabs ={w["text"]: w for w in widgets if isinstance(w, tk.Button)}
        assert not tabs["MCP"].winfo_manager()
        buttons["MCP"].invoke()
        assert tabs["MCP"].winfo_manager() == "grid"
        buttons["Strong"].invoke()
        assert not tabs["MCP"].winfo_manager()
        buttons["MCP"].invoke()
        tabs["设备"].invoke()
        buttons["ModAVD Extras"].invoke()
        buttons["检查连接"].invoke()
        assert not flags and "modavd_extras.dll" in console.get("1.0", "end")
        buttons["ADB"].invoke()
        combo = next(w for w in widgets if isinstance(w, ttk.Combobox) and w not in (commander, bond))
        deadline = time.monotonic() + 2
        while not combo.get().startswith("emulator-5554"):
            assert time.monotonic() < deadline
            window.update()
            time.sleep(0.02)
        manual = next(w for w in widgets if isinstance(w, tk.Entry) and w.get() == "emulator-5554").master.master
        assert not manual.winfo_manager()
        buttons["手动配置"].invoke()
        assert manual.winfo_manager() and buttons["手动配置"]["text"] == "收起配置"
        buttons["手动配置"].invoke()
        assert not manual.winfo_manager()
        devices["emulator-5554"][2] = "D:/ModAVD"
        buttons["ModAVD Extras"].invoke()
        deadline = time.monotonic() + 2
        while not combo.get().startswith("emulator-5554"):
            assert time.monotonic() < deadline
            window.update()
            time.sleep(0.02)
        assert not manual.winfo_manager()
        assert buttons["手动配置"].winfo_manager()
        tabs["MCP"].invoke()
        with patch.object(window, "clipboard_clear"), patch.object(window, "clipboard_append") as copy:
            buttons["复制 Prompt"].invoke()
            prompt = copy.call_args.args[0]
            assert "每回合" in prompt and "guide_context" in prompt and "move" in prompt
            assert "http://127.0.0.1:" not in prompt and "next_decision" in prompt
            assert "agent_mcp.py" in prompt and "pythonw.exe" not in prompt
        assert not {"Agent", "HTTP", "stdio", "保存并使用 MCP"}.intersection(buttons)
        assert not any(isinstance(w, tk.Entry) for w in descendants(buttons["复制 Prompt"].master))
        assert any(isinstance(w, tk.Entry) and w.get() == "emulator-5554" for w in widgets)
        buttons["MuMu"].invoke()
        deadline = time.monotonic() + 2
        while not manual.winfo_manager():  # No MuMu instance found: the manual fields open.
            assert time.monotonic() < deadline
            window.update()
            time.sleep(0.02)
        assert not buttons["手动配置"].winfo_manager()
        devices["emulator-5554"][3] = str(launcher.ROOT)
        buttons["ADB"].invoke()
        buttons["MuMu"].invoke()
        deadline = time.monotonic() + 2
        while not combo.get().startswith("emulator-5554"):
            assert time.monotonic() < deadline
            window.update()
            time.sleep(0.02)
        assert not manual.winfo_manager() and buttons["手动配置"].winfo_manager()
        assert any(isinstance(w, tk.Entry) and w.get() == str(launcher.ROOT) for w in widgets)
        for title in ("Strong", "联合模拟", "连续开局"):
            buttons[title].invoke()
        for title in ("检查连接", "开始新局", "继续对局", "检查连接"):
            if len(flags) == 3:
                buttons["Win32（实验）"].invoke()
                pc = next(w for w in widgets if isinstance(w, ttk.Combobox) and w not in (combo, commander, bond))
                assert pc.get() == "测试窗口"
                buttons["显示全部窗口"].invoke()
                assert "其他窗口" in pc["values"]
                buttons["显示全部窗口"].invoke()
                assert "其他窗口" not in pc["values"]
                buttons["后台（实验）"].invoke()
                win32.windows.return_value = {"测试窗口": "123:456", "另一个游戏": "234:567"}
                pc.set("")
                buttons["刷新"].invoke()
                assert pc.get() == "请选择游戏窗口"
                buttons["检查连接"].invoke()
                assert len(flags) == 3
                for field in widgets:
                    if isinstance(field, tk.Entry) and not isinstance(field, ttk.Combobox):
                        field.delete(0, "end")
                        field.insert(0, "missing")
                buttons["刷新"].invoke()
                pc.current(0)
            buttons[title].invoke()
            window.update_idletasks()
            banner = next(w for w in widgets if hasattr(w, "art_size"))
            assert banner.compact == (title != "检查连接")
            if banner.compact:
                assert banner.image.height() == round(banner.image.width() * 114 / 1193)
            assert buttons["开始新局"]["state"] == "disabled"
            for box in (w for w in widgets if isinstance(w, ttk.Combobox)):
                style = ttk.Style(window)
                assert box.instate(["disabled"])
                assert style.lookup("TCombobox", "fieldbackground", box.state()) == launcher.FIELD
                assert style.lookup("TCombobox", "foreground", box.state()) == launcher.DISABLED
            assert not buttons["继续对局"].winfo_manager() and not buttons["开始新局"].winfo_manager()
            assert buttons["停止"].winfo_manager() == "grid"
            buttons["停止"].invoke()
            if title == "检查连接":
                assert buttons["检查连接"]["state"] == "normal"
            else:
                assert buttons["停止"]["state"] == "disabled"
            deadline = time.monotonic() + 5
            while buttons["开始新局"]["state"] == "disabled":
                assert time.monotonic() < deadline
                window.update()
                time.sleep(0.02)
            assert buttons["开始新局"].winfo_manager() == "grid"
            assert combo.instate(["readonly", "!disabled"])
            assert style.lookup("TCombobox", "foreground", combo.state()) == launcher.INK
            assert not buttons["停止"].winfo_manager()
        assert flags == ["--probe", "--new", "--resume", "--probe"]
        assert targets == [None, None, None, "123:456"]
        assert console.get("1.0", "end").count("worker OK") == 2
        with patch.object(launcher, "PROBE_TIMEOUT_MS", 200):
            buttons["检查连接"].invoke()
            deadline = time.monotonic() + 2
            while buttons["检查连接"]["state"] == "disabled":
                assert time.monotonic() < deadline
                window.update()
                time.sleep(0.02)
        assert "检查连接超时" in console.get("1.0", "end")
        assert all(child.wait(timeout=1) != 0 for child in probes)
        assert launcher.load_config()["device"]["controller"] == "win32"
        assert launcher.load_config()["device"]["win32_input"] == "window_pos"
        assert "123:456" not in launcher.SETTINGS.read_text(encoding="utf8")
        live = launcher.load_config()["live"]
        assert live["backend"] == "local" and not live["use_mumu"]
        assert live["multi"] and live["loop"] and live["policy"] == PROFILES[STRONG_WEIGHT].path
        assert live["commander"] is None and live["bond"] is None
        buttons["MCP"].invoke()
        session = launcher.SETTINGS.with_name("agent-session.json")
        session.unlink(missing_ok=True)
        buttons["继续对局"].invoke()
        if not worker_urls[-1] or flags[-1] != "--resume" or not session.exists():
            raise ValueError("MCP resume must start the worker before the first agent connects")
        url = json.loads(launcher.SETTINGS.with_name("agent-session.json").read_text("utf8"))
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}', timeout=2) as response:
            assert json.load(response)["result"]["tools"]
        request = b'{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"next_decision"}}'
        with patch.object(window, "clipboard_clear"), patch.object(window, "clipboard_append") as copy:
            buttons["复制 Prompt"].invoke()
            if not copy.called or json.loads(session.read_text("utf8")) != url:
                raise ValueError("Copying the prompt must preserve a running session")
        with opener.open(url, request.replace(b'"next_decision"', b'"next_decision","arguments":{"wait":3}'), timeout=4) as response:
            if json.loads(json.load(response)["result"]["content"][0]["text"])["round"] != 1:
                raise ValueError("Agent did not receive the pending turn")
        buttons["停止"].invoke()
        deadline = time.monotonic() + 4
        while buttons["开始新局"]["state"] == "disabled":
            if time.monotonic() > deadline:
                raise TimeoutError("Stopping the MCP worker timed out")
            window.update()
            time.sleep(0.02)
        with patch.object(window, "clipboard_clear"), patch.object(window, "clipboard_append"):
            buttons["复制 Prompt"].invoke()
        with opener.open(url, request, timeout=2) as response:
            assert "idle" in json.load(response)["result"]["content"][0]["text"]

        def start_match():
            body = b'{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"start_match","arguments":{"mode":"new"}}}'
            with opener.open(url, body, timeout=5) as response:
                return json.load(response)["result"]

        if not start_match().get("isError") or flags[-1] != "--resume":
            raise ValueError("Agent must not launch a game")
        buttons["个人模拟"].invoke()
        commander.set("杰西卡")
        commander.event_generate("<<ComboboxSelected>>")
        bond.set("乌萨斯")
        buttons["开始新局"].invoke()
        saved = launcher.load_config()["live"]
        assert flags[-1] == "--new" and saved["backend"] == "mcp"
        assert (saved["commander"], saved["bond"]) == ("band_jesica", "ursusShip")
        with opener.open(url, request.replace(b'"next_decision"', b'"next_decision","arguments":{"wait":3}'), timeout=4) as response:
            assert json.loads(json.load(response)["result"]["content"][0]["text"])["round"] == 1
        assert worker_urls[-1] and worker_urls[-1] != url
        saved_text = launcher.SETTINGS.read_text(encoding="utf8")
        assert url not in saved_text and worker_urls[-1] not in saved_text
        buttons["停止"].invoke()
        deadline = time.monotonic() + 4
        while buttons["开始新局"]["state"] == "disabled":
            assert time.monotonic() < deadline
            window.update()
            time.sleep(0.02)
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


def check_prewarm(root):
    """The waiting worker must import the latest game code and settings only on demand."""
    for package in ("tools", "harness"):
        (root / package).mkdir()
        (root / package / "__init__.py").touch()
    for file in ("tools/launcher.py", "harness/launch.py", "harness/paths.py"):
        shutil.copyfile(launcher.ROOT / file, root / file)
    with patch.object(launcher, "ROOT", root):
        child = launcher.spawn_worker(["--warm"], os.environ.copy())
    try:
        assert "ONNX Runtime" in child.stdout.readline()
        (root / "harness/live.py").write_text(
            "import os, sys\n"
            "def main(*, launch, stop_event):\n"
            "    assert 'onnxruntime' in sys.modules and launch.start == 'new'\n"
            "    assert launch.config.read_text() == 'fresh'\n"
            "    assert os.environ['ARK_HARNESS_CONFIG'] == str(launch.config)\n"
            "    assert stop_event.wait(3)\n"
            "    print('reused', os.getpid())\n",
            encoding="utf8",
        )
        (root / "config").mkdir()
        (root / "config/launcher.yaml").write_text("fresh")
        output, _ = child.communicate(json.dumps(["--new", None]) + "\nstop\n", timeout=10)
        assert child.returncode == 0 and "reused" in output, output
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
        (root / "config/launcher.yaml").unlink(missing_ok=True)


def check_log_display():
    def render(decision, result=None, **fields):
        line = json.dumps(dict(round=2, decision=decision, result=result, **fields)) + "\n"
        assert display_line(line, dev=True) == line
        return display_line(line, dev=False)

    receipt = {"id": "chess_char_1_09_a", "fundsBefore": 2, "fundsAfter": 0, "merge": True}
    assert render("prep", receipt, action="buy0") == "第 2 回合 · 购买 卡达 · 资金 2 → 0 · 触发合成"
    assert render("recruitment reward", {"receipt": receipt}) == "第 2 回合 · 招募奖励 · 卡达"
    counts = [["enemy_1131_sbeast", 2]] * 2
    assert render("enemy preview", {"enemyCounts": counts}) == "第 2 回合 · 敌情 · 变异沙地兽 ×4"
    move = {"name": "卡达", "row": 9, "col": 3, "facing": "RIGHT"}
    assert render("prep", move, action="g.move") == "第 2 回合 · 部署 卡达 至 (9, 3)，朝右"
    assert render("deployment") is None
    assert "timeout" in render("deployment", error="timeout")
    for line in ("正在启动游戏", "{broken", '{"status":"ok"}'):
        assert display_line(line, dev=False) == line
        assert status_update(line) is None
    line = json.dumps(dict(round=2, decision="prep", result=move, action="g.move"))
    assert display_line(line, dev=False, prefix=False) == "部署 卡达 至 (9, 3)，朝右"
    assert status_update(line) == {"round": 2}
    line = json.dumps(dict(round=3, decision="prep", result=receipt, action="buy0"))
    assert status_update(line) == {"round": 3, "funds": 0}
    line = json.dumps(dict(decision="enemy preview", result={"enemyCounts": counts}))
    assert status_update(line) == {"enemies": "变异沙地兽 ×4"}
    start = status_update(json.dumps(dict(decision="match start", action={})))
    assert start == dict(round=None, funds=None, enemies=None, band=None, bond=None)


def check_adb_preflight():
    device = SimpleNamespace(controller="modavd", address="127.0.0.1:20001", adb="adb.exe")

    def reply(text):
        return subprocess.CompletedProcess([], 0, stdout=text, stderr="")

    with patch("harness.adb.subprocess.run") as run, patch("harness.adb.check_endpoint") as endpoint:
        require_online(SimpleNamespace(controller="win32"))
        assert not run.called
        run.side_effect = [reply("127.0.0.1:20001\tdevice\n"), reply("1\n")]
        require_online(device)
        assert run.call_args_list[0].args[0] == ["adb.exe", "devices"]
        assert not endpoint.called
        run.side_effect = [reply("other\tdevice"), reply("connected"), reply("device"), reply("1")]
        require_online(device)
        endpoint.assert_called_once_with(device.address)
        assert run.call_args_list[-3].args[0] == ["adb.exe", "connect", device.address]
        for responses, expected in (
            ([reply(f"{device.address}\toffline")], "未上线"),
            ([reply(f"{device.address}\tunauthorized")], "未授权"),
            ([reply(f"{device.address}\tdevice"), reply("0")], "尚未启动完成"),
            ([subprocess.TimeoutExpired("adb", 3)], "超时"),
        ):
            run.side_effect = responses
            try:
                require_online(device)
            except SystemExit as exc:
                assert expected in str(exc)
            else:
                raise AssertionError(expected)


def check_win32():
    assert win32.game_window("UnityWndClass", "明日方舟")
    assert win32.game_window("UnityWndClass", "ARKNIGHTS")
    assert not win32.game_window("Chrome_WidgetWin_1", "明日方舟")
    assert not win32.game_window("UnityWndClass", "Other")
    assert win32.near_widescreen(1366, 768) and win32.near_widescreen(1280, 724)
    assert not win32.near_widescreen(1280, 800) and not win32.near_widescreen(0, 0)
    frame = np.zeros((724, 1280, 3), dtype=np.uint8)
    normalized = win32.normalize_frame(frame)
    assert normalized.shape == (720, 1280, 3)
    assert win32.normalize_frame(normalized) is normalized


def check_worker_disconnect():
    import io
    import queue

    release = threading.Event()
    stopped = threading.Event()

    def lines():
        for _ in range(2):
            yield "[ERR][MaaNS::ControllerNS::ControllerAgent::handle_screencap] controller screencap failed\n"
        stopped.set()
        release.wait(4)  # A descendant still holds the write handle.

    pipe = MagicMock()
    pipe.__enter__.return_value = pipe
    pipe.__iter__.return_value = lines()
    child = SimpleNamespace(stdin=io.StringIO(), stdout=pipe, wait=lambda: 0 if stopped.wait(2) else 1)
    output = queue.Queue()
    try:
        launcher.monitor_worker(child, output, False, False)
        assert child.stdin.getvalue() == "stop\n"
        assert list(output.queue)[-1] == (0, True)
        assert not pipe.__exit__.called
    finally:
        release.set()


def main():
    check_worker_disconnect()
    check_win32()
    check_adb_preflight()
    check_log_display()
    with socket.socket() as endpoint:
        endpoint.bind(("127.0.0.1", 0))
        address = f"127.0.0.1:{endpoint.getsockname()[1]}"
        try:
            check_endpoint(address)
        except SystemExit as exc:
            assert address in str(exc) and "ADB" in str(exc)
        else:
            raise AssertionError("Offline emulator accepted")
        endpoint.listen()
        check_endpoint(address)
    check_endpoint("emulator-5554")
    stop = threading.Event()
    stop.set()
    args = SimpleNamespace(start="new", loop=False, multi=False)
    tasker = SimpleNamespace(add_context_sink=lambda sink: None, post_stop=lambda: None)
    live = SimpleNamespace(a=args, mode="auto", resume_doc=None, tasker=tasker)
    assert Live.run(live, 1, stop_event=stop) == 0
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        check_prewarm(root)
        check_registry(root)
        (root / "public").mkdir()
        shutil.copyfile(launcher.ROOT / "assets/public/hero.png", root / "public/hero.png")
        shutil.copyfile(launcher.ROOT / "assets/public/hero-compact.png", root / "public/hero-compact.png")
        shutil.copyfile(launcher.ROOT / "assets/public/arkharness.ico", root / "public/arkharness.ico")
        for profile in PROFILES.values():
            model = root / profile.path
            model.parent.mkdir(parents=True, exist_ok=True)
            model.touch()
        config = yaml.safe_load((launcher.ROOT / "config_example.yaml").read_text(encoding="utf8"))
        config["device"].update(mumu=folder, adb=sys.executable)
        config["live"].update(policy=None, multi=False, loop=False)
        (root / "config.yaml").write_text(yaml.safe_dump(config), encoding="utf8")
        with (
            patch.object(launcher, "ROOT", root),
            patch.object(launcher, "SETTINGS", root / "config/launcher.yaml"),
            patch.object(launcher, "find_mumu", lambda current: current),
            patch.object(launcher, "is_admin", return_value=True),
            patch.object(win32, "windows", return_value={"测试窗口": "123:456"},
                         side_effect=lambda show_all: {"其他窗口": "111:222"} if show_all else win32.windows.return_value),
            patch.object(tk.Tk, "mainloop", exercise),
        ):
            launcher.run_gui(prewarm=False)
    print("Launcher settings, worker flags, logs and graceful stop passed")


if __name__ == "__main__":
    main()
