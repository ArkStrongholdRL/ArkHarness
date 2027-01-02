"""Desktop settings and console-free live worker."""

import os
import re
import sys
import threading
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SETTINGS = ROOT / "config/launcher.yaml"
ANSI_COLOR = re.compile(r"\x1b\[[0-9;]*m")


def is_admin():
    import ctypes

    return bool(ctypes.windll.shell32.IsUserAnAdmin())


TOKEN_FILE = ROOT / "config/github_token"
BETA_FILE = ROOT / "config/beta"


def saved_match(profile, multi):
    """Whether --resume would find an unfinished match, mirroring Live's checkpoint lookup."""
    from harness.adapters.profiles import AUTO_PROFILE, LOG_DIRS
    from harness.core.checkpoint import latest_session, match_ended

    logs = ROOT / "logs/live"
    if profile is None or profile == AUTO_PROFILE:
        sources = [logs / profile.log_dir] if profile else [logs / "mcp", *(logs / name for name in LOG_DIRS)]
        path, _ = latest_session(sources, multi=multi)
    else:
        # A launcher model is an explicit policy: Live reads the newest game in its own folder.
        folder = logs / profile.log_dir
        games = [d for d in folder.glob("game*") if d.name[4:].isdigit() and (d / "state.json").is_file()]
        path = max(games, key=lambda d: int(d.name[4:]), default=None)
        path = path and path / "state.json"
    return path is not None and not match_ended(path.parent)


def local_version():
    import tomllib

    return "v" + tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]


def beta_channel():
    """Whether to offer pre-releases. Until the user decides, only to those who run one."""
    from tools.updater import prerelease

    try:
        return BETA_FILE.read_text(encoding="ascii").strip() == "1"
    except (OSError, ValueError):
        return prerelease(local_version())


def github_token():
    try:
        saved = TOKEN_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        saved = ""
    return saved or os.environ.get("GITHUB_TOKEN", "")


def worker(agent_url=None):
    from harness.launch import parse_launch

    launch = parse_launch(live=True)
    if agent_url:
        from tools.agent_bridge import decision_client

        launch.mcp_handler = decision_client(agent_url)
        if not launch.mcp_handler({"waitForAgent": True}).get("started"):
            return
    if launch.start == "probe":
        from harness.adb import require_online
        from harness.config import settings

        device = settings("device")
        require_online(device)
        print("正在检查设备和游戏画面，可随时取消。", flush=True)
        from maa.define import MaaAdbInputMethodEnum

        from harness.screen.capture import session
        from harness.screen.flow import observe_snapshot

        try:
            screen = session(
                input_methods=MaaAdbInputMethodEnum.Maatouch,
                mumu=device.mumu if settings("live").use_mumu else None,
                log_dir=ROOT / "logs/probe",
            )
            name = observe_snapshot(screen.tasker)["screen"]
            print("连接成功  ·  " + ("未识别当前界面" if name == "unknown" else f"当前界面 {name}"))
        except (RuntimeError, OSError, ValueError) as exc:
            raise SystemExit(f"连接失败  ·  {exc}") from exc
        return
    stopped = threading.Event()

    def listen():
        os.read(sys.stdin.fileno(), 1)
        stopped.set()

    threading.Thread(target=listen, daemon=True).start()
    from harness.live import main

    main(launch=launch, stop_event=stopped)


def mumu_roots():
    import winreg

    uninstall = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\MuMuPlayer"
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive, uninstall, 0, winreg.KEY_READ | view) as key:
                    for name in ("InstallLocation", "DisplayIcon", "UninstallString"):
                        try:
                            raw, kind = winreg.QueryValueEx(key, name)
                        except OSError:
                            continue
                        if kind not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
                            continue
                        value = os.path.expandvars(raw.strip())
                        # Only extract the path. Never run the uninstall command.
                        if value.startswith('"'):
                            value = value[1:].partition('"')[0]
                        elif name == "DisplayIcon":
                            value = value.split(",")[0]
                        path = Path(value)
                        if not path.is_absolute():
                            continue
                        folder = path if name == "InstallLocation" else path.parent
                        yield folder.parent if folder.name.lower() == "nx_main" else folder
            except OSError:
                continue


def find_mumu(current):
    if current and (Path(current) / "nx_main/adb.exe").is_file():
        return current
    for folder in mumu_roots():
        if (folder / "nx_main/adb.exe").is_file():
            return str(folder)
    return current


def load_config():
    saved = SETTINGS.exists()
    source = ROOT / "config.yaml"
    if not source.exists():
        source = ROOT / "config_example.yaml"
    cfg = yaml.safe_load(source.read_text(encoding="utf-8-sig"))
    if saved:
        previous = yaml.safe_load(SETTINGS.read_text(encoding="utf-8-sig"))
        if source.name == "config_example.yaml" and "doctor" in previous:
            cfg["doctor"] = previous["doctor"]
        for section, keys in (
            ("device", ("mumu", "modavd", "adb", "address", "controller", "win32_input", "win32_ipc")),
            (
                "live",
                ("policy", "commander", "bond", "route", "regulation", "multi", "room", "search", "loop", "backend", "web_room", "use_mumu", "save_battle_layout", "recognition_overlay", "observe_record"),
            ),
        ):
            for key in keys:
                if key in previous[section]:
                    cfg[section][key] = previous[section][key]
    d = cfg["device"]
    if d.get("controller", "adb") != "adb" or not cfg["live"]["use_mumu"]:
        return cfg
    d["mumu"] = find_mumu(d["mumu"] if saved else "") or d["mumu"]
    bundled = Path(d["mumu"]) / "nx_main/adb.exe"
    if not Path(d["adb"]).is_file() or (not saved and bundled.is_file()):
        d["adb"] = str(bundled)
    return cfg


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        del sys.argv[1]
        worker(os.environ.pop("ARK_HARNESS_AGENT_WORKER", None))
    else:
        from tools.bootstrap import main

        sys.exit(main())
