"""Web launcher: the Svelte page in assets/ui inside the system WebView. macOS only for now.

The page calls Api through pywebview. A match runs in a worker subprocess, so the window
never blocks on it and a crash there cannot take the window down.
"""

import contextlib
import fcntl
import io
import json
import os
import queue
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path
from time import strftime

import yaml

from harness.paths import ASSETS
from tools.launcher import ROOT, SETTINGS, TOKEN_FILE, github_token, local_version, monitor_worker, saved_match

PROBE_TIMEOUT = 60
TITLES = {"--probe": "正在检查连接", "--new": "正在开始新局", "--resume": "正在继续对局"}


def require_permissions(control):
    """Let macOS ask for missing permissions. It lists the app that started this process, not Python."""
    from maa.define import MaaMacOSPermissionEnum as Permission
    from maa.toolkit import Toolkit

    needed = [("屏幕录制", Permission.ScreenCapture)] + [("辅助功能", Permission.Accessibility)] * control
    missing = [(name, permission) for name, permission in needed if not Toolkit.macos_check_permission(permission)]
    if missing:
        name, permission = missing[0]
        Toolkit.macos_request_permission(permission)
        Toolkit.macos_reveal_permission_settings(permission)
        raise SystemExit(f"STOP: 缺少「{name}」权限。请在系统设置中允许 ArkHarness，再退出并重新打开启动器。")


def worker():
    from harness.launch import parse_launch

    launch = parse_launch(live=True)
    require_permissions(launch.start != "probe")
    from harness.live import main

    if launch.start == "probe":
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            main(launch=launch)
        name = json.loads(output.getvalue().splitlines()[-1])["screen"]["screen"]
        print("连接成功  ·  " + ("未识别当前界面" if name == "unknown" else f"当前界面 {name}"), flush=True)
        return
    stopped = threading.Event()

    def listen():
        os.read(sys.stdin.fileno(), 1)  # A line from the launcher, or EOF when it is gone.
        stopped.set()

    threading.Thread(target=listen, daemon=True).start()
    main(launch=launch, stop_event=stopped)


def spawn(flag):
    return subprocess.Popen(
        [sys.executable, "-B", "-X", "utf8", "-u", "-m", "tools.launcher_app", "--worker", "--config", SETTINGS, flag],
        cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        encoding="utf8", errors="replace",
    )


def load_config():
    source = ROOT / "config.yaml"
    cfg = yaml.safe_load((source if source.exists() else ROOT / "config_example.yaml").read_text(encoding="utf-8-sig"))
    if SETTINGS.exists():
        saved = yaml.safe_load(SETTINGS.read_text(encoding="utf-8-sig"))["live"]
        cfg["live"].update({key: saved[key] for key in ("policy", "commander", "bond") if key in saved})
    # The only combination harness.screen.device.macos.prepare_launch accepts.
    cfg["device"] = {"controller": "macos"}
    cfg["live"].update(mode="auto", backend="local", games=1, multi=False, room="manual", loop=False, restart=False,
                       overrides=False, use_mumu=False, recognition_overlay=False, observe_record=False)
    cfg["recording"] = {"enabled": False}
    return cfg


class Api:
    """Public methods are callable from the page, each on its own thread."""

    def __init__(self):
        from harness.adapters.profiles import installed_profiles

        self._profiles = installed_profiles(ROOT)
        self._lock = threading.RLock()
        self._lines, self._seq = [], 0
        self._facts = {}
        self._proc = None
        self._probing = self._stopping = self._failed = False
        self._status = "就绪"
        self._saved = None, False  # (model, whether it has an unfinished match)
        self._closing = False
        self._window = None
        self._ready = threading.Event()

    def init(self):
        from harness.adapters.profiles import routes_for
        from harness.catalog import NEWSIM_CATALOG, load
        from harness.screen.commander import available_portraits

        gd = load(NEWSIM_CATALOG)
        portraits = available_portraits(gd.band(key)["name"] for key in gd.band_ids())
        profiles = []
        for name, profile in self._profiles.items():
            targets = {key: routes for key, routes in profile.openings(gd).items() if gd.band(key)["name"] in portraits}
            profiles.append(dict(name=name, commanders=[
                dict(key=key or "", name=gd.band(key)["name"] if key else "自动",
                     bonds=[dict(key=b, name=gd.bond(b)["name"]) for b in routes_for(targets, key)])
                for key in (None, *targets)
            ]))
        live = load_config()["live"]
        policy = Path(live["policy"] or "").name
        chosen = next((p for p in profiles if Path(self._profiles[p["name"]].path).name == policy), profiles[0])
        commander = next((c for c in chosen["commanders"] if live.get("commander") in (c["key"], c["name"])),
                         chosen["commanders"][0])
        bond = next((b["key"] for b in commander["bonds"] if live.get("bond") in (b["key"], b["name"])), "")
        token = TOKEN_FILE.read_text(encoding="utf-8").strip() if TOKEN_FILE.is_file() else ""
        return dict(version=local_version(), token=token, profiles=profiles,
                    selected=dict(model=chosen["name"], commander=commander["key"], bond=bond))

    def ready(self):
        if not self._ready.is_set():
            self._log("启动器已就绪。请打开《明日方舟》，停在「卫戍协议 → 个人模拟」入口。", "accent")
            self._log("首次使用请先看「设备」页的权限说明，再点「检查连接」。")
            self._ready.set()

    def poll(self, seen, model):
        with self._lock:
            if self._proc is None and self._saved[0] != model:
                self._saved = model, saved_match(self._profiles[model], False)
            return dict(saved=self._saved[1], seq=self._seq, lines=[line for line in self._lines if line["seq"] > seen],
                        running=self._proc is not None, probing=self._probing, stopping=self._stopping,
                        status=self._status, failed=self._failed, facts=self._facts)

    def start(self, flag, selection, confirmed=False):
        with self._lock:
            if self._proc or self._closing or flag not in TITLES:
                return None
            profile = self._profiles[selection["model"]]
            if flag == "--new" and not confirmed and saved_match(profile, False):
                return "confirm"
            cfg = load_config()
            cfg["live"].update(policy=profile.path, commander=selection["commander"] or None,
                               bond=selection["bond"] or None)
            try:
                tmp = SETTINGS.with_suffix(".tmp")
                tmp.write_text(yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True), encoding="utf-8")
                tmp.replace(SETTINGS)
                self._proc = proc = spawn(flag)
            except OSError as error:
                self._log(f"启动失败：{error}", "error")
                return None
            self._probing, self._stopping, self._failed = flag == "--probe", False, False
            self._status = TITLES[flag]
            if not self._probing:
                self._facts = {}
            self._log(f"{TITLES[flag]}  ·  {selection['model']}", "accent")
        threading.Thread(target=self._watch, args=(proc, self._probing), daemon=True).start()
        return None

    def stop(self):
        """Ask the match to stop after its current action. A second call kills it."""
        with self._lock:
            proc = self._proc
            if proc is None:
                return
            if self._probing or self._stopping:
                proc.kill()
            else:
                with contextlib.suppress(OSError):
                    proc.stdin.write("stop\n")
                    proc.stdin.flush()
                self._log("等待当前操作结束，请勿操作游戏。再点一次会强制停止。")
            self._stopping = True
            self._status = "正在停止"

    def open_token_page(self):
        webbrowser.open("https://github.com/settings/personal-access-tokens/new")

    def check_update(self, manual=True, token=None):
        from tools.updater import latest

        if token is not None:
            TOKEN_FILE.write_text(token.strip(), encoding="utf-8")

        try:
            release = latest(local_version(), github_token())
        except Exception as error:
            if manual:
                self._log(f"检查更新失败：{error}", "error")
            return
        if release:
            self._log(f"发现新版本 {release['tag_name']}（当前 {local_version()}）：{release['html_url']}", "accent")
            if manual:
                webbrowser.open(release["html_url"])
        elif manual:
            self._log(f"已是最新版本 {local_version()}。", "accent")

    def open_logs(self):
        subprocess.run(["open", ROOT / "logs"], check=False)

    def _log(self, text, tag=""):
        if text.startswith(("STOP:", "Traceback", "harness startup:", "运行停止")):
            tag = "error"
        with self._lock:
            self._seq += 1
            self._lines.append(dict(seq=self._seq, time=strftime("%H:%M:%S"), text=text.rstrip(), tag=tag))
            del self._lines[:-450]

    def _watch(self, proc, probing):
        messages = queue.Queue()
        threading.Thread(target=monitor_worker, args=(proc, messages, False, probing), daemon=True).start()
        timer = threading.Timer(PROBE_TIMEOUT, proc.kill)
        timer.daemon = True
        if probing:
            timer.start()
        while not isinstance(item := messages.get(), tuple):
            if isinstance(item, dict):
                with self._lock:
                    if item.get("round") not in (None, self._facts.get("round")):
                        self._log(f"第 {item['round']} 回合", "round")
                    self._facts = {**self._facts, **item}
            else:
                self._log("当前模型没有可继续的存档。" if "No saved match found" in item else item)
        timer.cancel()
        code = item[0]
        with contextlib.suppress(OSError):
            proc.stdin.close()
        with self._lock:
            self._failed = code != 0 and not self._stopping
            if self._stopping:
                self._status = "已停止"
            elif probing:
                self._status = "检查通过" if code == 0 else "连接失败"
            else:
                self._status = "已结束" if code == 0 else "运行失败"
            self._log(f"{self._status}（{code}）", "error" if self._failed else "accent")
            self._proc = None
            self._saved = None, False
        if self._closing:
            self._window.destroy()

    def _on_closing(self):
        """Keep the window until the match has stopped. Closing it again forces the stop."""
        if self._proc is None:
            return True
        self._closing = True
        threading.Thread(target=self.stop, daemon=True).start()
        return False


def run_gui(smoke=False):
    import webview

    SETTINGS.parent.mkdir(exist_ok=True)
    (ROOT / "logs").mkdir(exist_ok=True)
    page = ASSETS / "ui/index.html"
    lock = (SETTINGS.parent / "launcher.lock").open("a+b")
    problem = api = None
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        problem = "此目录的启动器已经打开。"
    if not page.is_file():
        problem = "缺少界面文件。源码运行请先在 ui 目录执行 npm ci 和 npm run build。"
    if not problem:
        api = Api()
        if not api._profiles:
            problem = "没有找到模型，请重新解压完整的安装包。"
    if problem:
        if smoke:
            raise SystemExit(problem)
        webview.create_window("ArkHarness", html=f"<body style='font:15px -apple-system;padding:24px'>{problem}",
                              width=460, height=160)
        webview.start()
        return 1
    api._window = webview.create_window("ArkHarness  ·  卫戍协议", str(page), js_api=api, width=1010, height=680,
                                        min_size=(1010, 680), background_color="#0d131a", hidden=smoke)
    api._window.events.closing += api._on_closing

    def background():
        if smoke:
            api._ready.wait(60)
            api._window.destroy()
        elif api._ready.wait(60):
            api.check_update(False)

    webview.start(background)
    if smoke and not api._ready.is_set():
        print("The launcher page did not load", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        del sys.argv[1]
        worker()
    else:
        code = run_gui("--smoke" in sys.argv)
        sys.stdout.flush()
        # A page call still in flight when the window closes waits forever on a non-daemon pywebview thread.
        os._exit(code)
